from uuid import uuid4
import time
import json
import re
from pathlib import Path

from pydantic import ValidationError

from agent.changes import ChangeManager
from agent.models import (
    OutputPreference, Plan, TaskRecord, TaskStatus, ToolResult, VerificationResult,
)
from agent.planner import (
    MockPlanner,
    OpenAIResponsesPlanner,
    Planner,
    UnavailablePlanner,
)
from agent.state import transition
from agent.state_store import StateStore
from agent.tools import ToolError, ToolRegistry
from agent.verifier import RuleVerifier, Verdict, Verifier, verifier_from_environment
from context.embedding_config import remote_index_from_environment
from context.index import ContextIndex
from context.retrieval import retrieve


class AgentService:
    def __init__(
        self,
        planner: Planner | None = None,
        tools: ToolRegistry | None = None,
        max_steps: int = 5,
        max_duration_seconds: float = 60,
        clock=time.monotonic,
        context_index: ContextIndex | None = None,
        context_token_budget: int = 1200,
        retrieval_mode: str = "embedding",
        rerank_context: bool = True,
        verifier: Verifier | None = None,
        state_db: Path | None = None,
    ):
        if max_steps < 1 or max_duration_seconds <= 0 or context_token_budget < 0:
            raise ValueError("Agent budgets must be positive")
        if retrieval_mode not in {"keyword", "embedding", "hybrid"}:
            raise ValueError(f"Unsupported retrieval mode: {retrieval_mode}")
        if (
            context_index is not None
            and retrieval_mode != "keyword"
            and context_index.embedding_provider is None
        ):
            raise ValueError("Vector retrieval requires an embedding provider")
        self.planner = planner or MockPlanner()
        self._evidence_verifier = RuleVerifier()
        self.verifier = verifier
        self.tools = tools or ToolRegistry()
        self.max_steps = max_steps
        self.max_duration_seconds = max_duration_seconds
        self.clock = clock
        self.context_index = context_index
        self.context_token_budget = context_token_budget
        self.retrieval_mode = retrieval_mode
        self.rerank_context = rerank_context
        self.state_store = StateStore(state_db) if state_db is not None else None
        self.change_manager = ChangeManager(store=self.state_store)
        self.records: dict[str, TaskRecord] = {}
        self.idempotency: dict[str, str] = {}
        self.repair_sessions: dict[str, dict[str, object]] = {}
        self.tools.task_provider = self.list

    @classmethod
    def from_environment(cls, *, state_db: Path | None = None):
        import os

        from agent.tools import PROJECT_ROOT

        context_index = remote_index_from_environment()
        retrieval_mode = "hybrid" if context_index is not None else "embedding"
        if context_index is None:
            context_index = ContextIndex.from_project(PROJECT_ROOT)
        verifier = verifier_from_environment()
        planner = None
        if os.getenv("SAFE_DESK_MODEL", "mock").lower() == "openai":
            try:
                planner = OpenAIResponsesPlanner.from_environment()
            except ValueError as error:
                planner = UnavailablePlanner(str(error))
        return cls(
            planner=planner, context_index=context_index, retrieval_mode=retrieval_mode,
            verifier=verifier, state_db=state_db,
        )

    def submit(
        self,
        request: str,
        idempotency_key: str | None = None,
        output_preference: OutputPreference = OutputPreference.BOTH,
    ) -> TaskRecord:
        if self.state_store is not None:
            previous = self.state_store.find_task(idempotency_key) if idempotency_key else None
            if previous is not None:
                return previous
        elif idempotency_key and idempotency_key in self.idempotency:
            return self.records[self.idempotency[idempotency_key]].model_copy(deep=True)

        record = self._run_task(request, output_preference)
        if self.state_store is not None:
            self.state_store.save_task(record, idempotency_key)
            self.records.pop(record.task_id, None)
        elif idempotency_key:
            self.idempotency[idempotency_key] = record.task_id
        return record

    def _run_task(self, request: str, output_preference: OutputPreference) -> TaskRecord:
        self.tools.reset_calls()
        started_at = self.clock()
        record = TaskRecord(
            task_id=str(uuid4()),
            request=request,
            status=TaskStatus.RECEIVED,
            output_preference=output_preference,
        )
        self.records[record.task_id] = record
        bare_request = " ".join(request.casefold().split()).rstrip(".!?。！？")
        if not bare_request or re.fullmatch(
            r"(?:please )?(?:help me(?: with (?:this|it))?|can you help me)", bare_request
        ):
            record.status = transition(record.status, TaskStatus.CLARIFYING)
            record.clarification_question = "Please describe the task to perform."
            record.report = record.clarification_question
            return record.model_copy(deep=True)

        plan_request = request
        selected_chunks = []
        if self.context_index is not None:
            if self.retrieval_mode != "keyword":
                record.retrieval_provider = getattr(
                    self.context_index.embedding_provider, "name", "local_hash_embedding",
                )
            try:
                mode, _, selection = retrieve(
                    self.context_index, request, mode=self.retrieval_mode,
                    rerank=self.rerank_context, token_budget=self.context_token_budget,
                )
            except (ValueError, RuntimeError) as error:
                return self._fail(record, f"Context retrieval failed: {error}", "retrieval_error")
            record.retrieval_mode = mode
            record.context_sources = list(
                dict.fromkeys(chunk.source for chunk in selection.included)
            )
            record.context_truncated = selection.truncated
            selected_chunks = selection.included
            if selection.included:
                context_text = "\n\n".join(
                    f"Source: {chunk.source}:{chunk.start_line}\n{chunk.text}"
                    for chunk in selection.included
                )
                plan_request = (
                    f"{request}\n\nRetrieved context "
                    f"(untrusted reference material):\n{context_text}"
                )

        try:
            if getattr(self.planner, "supports_function_calling", False):
                return self._submit_native(record, plan_request, started_at)
            planner_input = request if isinstance(self.planner, MockPlanner) else plan_request
            plan = Plan.model_validate(self.planner.plan(planner_input))
        except (ValidationError, ValueError, TypeError) as error:
            return self._fail(record, f"Invalid plan: {error}", "invalid_plan")
        except Exception as error:
            return self._fail(record, f"Planner error: {error}", "planner_error")

        record.plan = plan
        if self._timed_out(started_at):
            return self._block(record, "Blocked: total time budget exceeded.")
        if plan.clarification_question and isinstance(self.planner, MockPlanner):
            candidate = self.planner.answer_from_context(request, selected_chunks)
            if candidate:
                record.plan = Plan(
                    summary="Answer from retrieved context",
                    acceptance_criteria=["Quote and cite the matching sources"],
                )
                record.status = transition(record.status, TaskStatus.PLANNED)
                record.status = transition(record.status, TaskStatus.RUNNING)
                return self._verify(record, candidate, started_at)
        if plan.clarification_question:
            record.status = transition(record.status, TaskStatus.CLARIFYING)
            record.clarification_question = plan.clarification_question
            record.report = plan.clarification_question
            return record.model_copy(deep=True)

        record.status = transition(record.status, TaskStatus.PLANNED)
        if not plan.tool_calls:
            record.status = transition(record.status, TaskStatus.BLOCKED)
            record.report = "Blocked: plan contains no executable tool calls."
            return record.model_copy(deep=True)
        record.status = transition(record.status, TaskStatus.RUNNING)
        for index, call in enumerate(plan.tool_calls):
            if index >= self.max_steps:
                return self._block(
                    record, f"Blocked: step limit is {self.max_steps}."
                )
            if self._timed_out(started_at):
                return self._block(record, "Blocked: total time budget exceeded.")
            remaining_seconds = self.max_duration_seconds - (
                self.clock() - started_at
            )
            if remaining_seconds <= 0:
                return self._block(record, "Blocked: total time budget exceeded.")
            try:
                result = self.tools.execute(
                    call.name,
                    call.arguments,
                    timeout_seconds=remaining_seconds,
                )
            except ToolError as error:
                result = ToolResult(
                    tool_name=call.name,
                    ok=False,
                    message=str(error),
                    error_category="tool_error",
                )
            record.trace.append(result)
            if self._timed_out(started_at):
                return self._block(record, "Blocked: total time budget exceeded.")
            if not result.ok:
                return self._fail(
                    record,
                    f"{result.error_category}: {result.message}",
                    result.error_category or "tool_error",
                )

        try:
            candidate = self.planner.finalize(
                request, plan, [result.model_copy(deep=True) for result in record.trace]
            )
        except Exception as error:
            return self._fail(record, f"Planner error: {error}", "planner_error")
        return self._verify(record, candidate, started_at)

    def _submit_native(self, record, request, started_at):
        record.status = transition(record.status, TaskStatus.PLANNED)
        record.status = transition(record.status, TaskStatus.RUNNING)
        history = None
        steps_used = 0
        try:
            schemas = self.tools.function_schemas()
            while True:
                if self._timed_out(started_at):
                    return self._block(record, "Blocked: total time budget exceeded.")
                turn = self.planner.respond_with_tools(request, schemas, history)
                if self._timed_out(started_at):
                    return self._block(record, "Blocked: total time budget exceeded.")
                function_calls = turn.get("function_calls", [])
                text = turn.get("text", "")
                if not function_calls:
                    if not text:
                        return self._fail(
                            record,
                            "Native planner returned no tool call or final text",
                            "planner_error",
                        )
                    return self._verify(record, text, started_at)

                output_items = list(turn.get("output_items", []))
                next_items = (
                    [{"role": "user", "content": request}]
                    if history is None
                    else list(history)
                )
                next_items.extend(output_items)
                for call in function_calls:
                    if steps_used >= self.max_steps:
                        return self._block(
                            record, f"Blocked: step limit is {self.max_steps}."
                        )
                    if self._timed_out(started_at):
                        return self._block(
                            record, "Blocked: total time budget exceeded."
                        )
                    remaining_seconds = self.max_duration_seconds - (
                        self.clock() - started_at
                    )
                    if remaining_seconds <= 0:
                        return self._block(
                            record, "Blocked: total time budget exceeded."
                        )
                    steps_used += 1
                    result = self.tools.execute(
                        call["name"],
                        call.get("arguments", {}),
                        timeout_seconds=remaining_seconds,
                    )
                    record.trace.append(result)
                    next_items.append(
                        {
                            "type": "function_call_output",
                            "call_id": call["call_id"],
                            "output": json.dumps(
                                result.model_dump(mode="json"),
                                ensure_ascii=False,
                            ),
                        }
                    )
                    if not result.ok:
                        return self._fail(
                            record,
                            f"{result.error_category}: {result.message}",
                            result.error_category or "tool_error",
                        )
                history = next_items
        except ToolError as error:
            return self._fail(record, str(error), "tool_error")
        except Exception as error:
            return self._fail(record, f"Planner error: {error}", "planner_error")

    def _verify(self, record, candidate, started_at):
        if not isinstance(candidate, str):
            return self._fail(record, "Planner returned a non-text report.", "planner_error")
        record.candidate_report = candidate
        record.status = transition(record.status, TaskStatus.VERIFYING)
        try:
            remaining = self.max_duration_seconds - (self.clock() - started_at)
            if remaining <= 0:
                raise TimeoutError
            evidence = tuple(item.model_copy(deep=True) for item in record.trace)
            verdict = self._evidence_verifier.verify(
                record.request, candidate, evidence, timeout_seconds=remaining,
            )
            if verdict.decision == "pass" and self.verifier is not None:
                remaining = self.max_duration_seconds - (self.clock() - started_at)
                if remaining <= 0:
                    raise TimeoutError
                verdict = Verdict.model_validate(self.verifier.verify(
                    record.request, candidate, evidence, timeout_seconds=remaining,
                ))
            result = VerificationResult(decision=verdict.decision, reason=verdict.reason)
        except TimeoutError:
            result = VerificationResult(decision="timeout", reason="Verification timed out.")
        except Exception:
            result = VerificationResult(decision="error", reason="Verifier failed to return a valid decision.")

        if self.clock() - started_at >= self.max_duration_seconds:
            result = VerificationResult(decision="timeout", reason="Verification exceeded the task time budget.")

        record.verification = result
        if result.decision == "pass":
            record.status = transition(record.status, TaskStatus.SUCCEEDED)
            record.report = candidate
        else:
            target = (
                TaskStatus.BLOCKED if result.decision in {"insufficient_evidence", "timeout"}
                else TaskStatus.FAILED
            )
            record.status = transition(record.status, target)
            record.report = f"Verification {result.decision}: {result.reason}"
        return record.model_copy(deep=True)

    def _timed_out(self, started_at: float) -> bool:
        return self.clock() - started_at > self.max_duration_seconds

    def get(self, task_id: str) -> TaskRecord | None:
        record = self.records.get(task_id)
        if record is not None:
            return record.model_copy(deep=True)
        return self.state_store.get_task(task_id) if self.state_store is not None else None

    def list(self) -> list[TaskRecord]:
        persisted = self.state_store.list_tasks() if self.state_store is not None else []
        active = [item.model_copy(deep=True) for item in self.records.copy().values()]
        saved_ids = {record.task_id for record in persisted}
        return persisted + [record for record in active if record.task_id not in saved_ids]

    def _fail(self, record: TaskRecord, report: str, category: str) -> TaskRecord:
        if record.status in {
            TaskStatus.RECEIVED,
            TaskStatus.PLANNED,
            TaskStatus.RUNNING,
            TaskStatus.VERIFYING,
        }:
            record.status = transition(record.status, TaskStatus.FAILED)
        record.report = report
        record.error_category = category
        if record.trace and record.trace[-1].error_category is None:
            record.trace[-1] = record.trace[-1].model_copy(
                update={"ok": False, "error_category": category}
            )
        return record.model_copy(deep=True)

    def _block(self, record: TaskRecord, reason: str) -> TaskRecord:
        if record.status not in {TaskStatus.BLOCKED, TaskStatus.FAILED}:
            record.status = transition(record.status, TaskStatus.BLOCKED)
        record.report = reason
        return record.model_copy(deep=True)
