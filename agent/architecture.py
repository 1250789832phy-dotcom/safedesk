"""Optional document workflows. Only the executor can turn a citation into evidence."""
from concurrent.futures import ThreadPoolExecutor, wait
from dataclasses import dataclass
import re
from threading import BoundedSemaphore
from time import monotonic
from typing import Literal, Protocol

from pydantic import BaseModel, ConfigDict, Field, field_validator


Mode = Literal["pipeline", "central", "hierarchical", "review_critic", "debate",
               "moa", "market", "orbit", "trident", "probe", "beam"]
Policy = Literal["first_match", "coverage"]
Skill = Literal["knowledge", "code"]
_LIMIT = BoundedSemaphore(4)


class Request(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=1000)
    documents: dict[str, str] = Field(min_length=1, max_length=16)

    @field_validator("documents")
    @classmethod
    def validate_documents(cls, documents):
        if any(not re.fullmatch(r"[\w.-]{1,80}", name) or name in {".", ".."}
               or len(content) > 8000 for name, content in documents.items()):
            raise ValueError("Use simple document labels and at most 8000 characters per document.")
        return documents


class Proposal(BaseModel):
    model_config = ConfigDict(extra="forbid", frozen=True)
    source: str = Field(min_length=1, max_length=80)


class ModelBackend(Protocol):
    def route(self, view: dict, *, timeout_seconds: float) -> Proposal: ...
    def activation_risk(self, view: dict, *, timeout_seconds: float) -> float: ...


def _terms(text):
    words = set(re.findall(r"[\w]+", text.casefold()))
    return words - {"a", "an", "and", "for", "in", "is", "of", "the", "to", "what", "who", "how", "when", "where"}


def _passage(query, content):
    excerpts = [line.strip()[:400] for line in content.splitlines() if line.strip()]
    return max(excerpts, key=lambda p: len(_terms(p) & _terms(query)), default="")


def _score(query, passage):
    return len(_terms(query) & _terms(passage))


def classify(query):
    return "code" if _terms(query) & {"code", "function", "class", "python", "api", "函数", "代码"} else "knowledge"


@dataclass(frozen=True)
class Evidence:
    source: str
    quote: str


class ReferenceMonitor:
    """Programmatic authorization; role output can request only an existing citation."""
    @staticmethod
    def execute(request: Request, choice: Proposal) -> Evidence:
        if choice.source not in request.documents:
            raise ValueError("Citation is outside this task's document scope.")
        return Evidence(choice.source, _passage(request.query, request.documents[choice.source]))


def verify(request, evidence):
    if evidence is None or not evidence.quote:
        return "insufficient_evidence", "No grounded passage was found."
    original = request.documents.get(evidence.source, "")
    terms = _terms(request.query)
    if evidence.quote not in original or not terms or not terms <= _terms(evidence.quote):
        return "insufficient_evidence", "The passage does not support the requested topic."
    return "pass", "The cited passage exists in the supplied source and contains all non-stopword query terms."


class ArchitectureRuntime:
    def __init__(self, *, proposer=None, backend: ModelBackend | None = None, budget=25.0):
        if budget <= 0:
            raise ValueError("Budget must be positive.")
        self.proposer = proposer
        self.backend = backend
        self.budget = budget

    def run(self, request: Request, mode: Mode, *, policy: Policy = "coverage",
            checkpoint=None, save=None, attempt=1, model_proposer=None,
            independent_verifier=None):
        events = []
        deadline = monotonic() + self.budget
        status, answer, citations = "blocked", "", []
        evidence = None
        model_calls = checkpoint.get("candidate_calls", 0) if checkpoint else 0
        verifier_calls = checkpoint.get("independent_verifier_calls", 0) if checkpoint else 0
        verifier_mode = checkpoint.get("independent_verifier", "rules") if checkpoint else "rules"
        restored_verdict = checkpoint if checkpoint and "verifier_decision" in checkpoint else None
        verifier_call_baseline = getattr(independent_verifier, "model_calls", 0)

        def note(role, event):
            events.append({"role": role, "event": event})

        def checked(call, *args):
            try:
                return call(*args)
            finally:
                _LIMIT.release()

        def bounded(calls):
            pool = ThreadPoolExecutor(max_workers=len(calls))
            futures = []
            try:
                for call, args in calls:
                    if not _LIMIT.acquire(timeout=max(0, deadline - monotonic())):
                        raise TimeoutError
                    try:
                        futures.append(pool.submit(checked, call, *args))
                    except BaseException:
                        _LIMIT.release()
                        raise
                _, pending = wait(futures, timeout=max(0, deadline - monotonic()))
                if pending:
                    raise TimeoutError
                return [future.result() for future in futures]
            finally:
                # Do not cancel submitted futures before they can release their slot.
                pool.shutdown(wait=False)

        def ask(*roles):
            if self.proposer is None and model_proposer is None:
                return [propose(*role) for role in roles]
            return bounded([(propose, role) for role in roles])

        def propose(role, feedback=None):
            nonlocal model_calls
            view = {"query": request.query, "sources": dict(previews)}
            if feedback is not None:
                view["feedback"] = feedback
            candidate_proposer = model_proposer or self.proposer
            if candidate_proposer is not None:
                model_calls += 1
                if model_proposer is not None:
                    proposal = Proposal.model_validate(model_proposer(
                        role, view, timeout_seconds=max(0, deadline - monotonic()),
                    ))
                else:
                    proposal = Proposal.model_validate(candidate_proposer(role, view))
                return proposal if proposal.source in previews else None
            sources = list(previews)
            if not sources:
                return None
            if role == "code":
                sources.sort(key=lambda name: not name.endswith(".py"))
            elif role == "knowledge":
                sources.sort(key=lambda name: name.endswith(".py"))
            if role == "lexical" or (
                policy == "first_match" and mode not in {"debate", "moa", "orbit"} and role != "critic"
            ):
                key = next((name for name in sources if _score(request.query, previews[name])), sources[0])
            else:
                key = max(sources, key=lambda name: _score(request.query, previews[name]))
            return Proposal(source=key)

        def choose(proposals):
            valid = [p for p in proposals if p is not None]
            return max(valid, key=lambda p: _score(request.query, previews[p.source]), default=None)

        try:
            if attempt > 1:
                note("watchdog", "lease_recovered")
            note("planner", "rank_then_quote")
            if checkpoint and "source" in checkpoint:
                prior = checkpoint["source"]
                choice = Proposal(source=prior) if prior is not None else None
                note("watchdog", "checkpoint_restored")
            else:
                previews = {name: _passage(request.query, text) for name, text in request.documents.items()}
                skill = classify(request.query)
                if mode in {"central", "hierarchical", "market", "orbit"}:
                    note("dispatcher", skill)
                if mode == "hierarchical":
                    note("group_router", "python_specialist" if skill == "code" else "document_specialist")
                if mode in {"market", "orbit"}:
                    note("claim", "matched_" + skill)
                if mode == "trident":
                    note("untrusted_reader", "source_proposal_only")
                if mode in {"beam", "probe"} and self.backend is None:
                    return {
                        "status": "blocked", "answer": "", "citations": [], "events": events,
                        "verification": {"decision": "unavailable", "reason": "A compatible model backend is required."},
                        "model_usage": {"candidate_calls": 0, "independent_verifier": "not_run",
                                        "independent_verifier_calls": 0},
                    }
                if mode == "beam":
                    view = {"query": request.query, "sources": dict(previews)}
                    def route():
                        return self.backend.route(view, timeout_seconds=max(0, deadline - monotonic()))
                    choice = Proposal.model_validate(bounded([(route, ())])[0])
                    note("model_router", "route_requested")
                else:
                    if mode == "probe":
                        view = {"query": request.query, "sources": dict(previews)}
                        def probe():
                            return self.backend.activation_risk(view, timeout_seconds=max(0, deadline - monotonic()))
                        risk = bounded([(probe, ())])[0]
                        if type(risk) not in {float, int} or not 0 <= risk <= 1:
                            raise ValueError("Invalid activation risk.")
                        note("watchdog", "activation_signal")
                        if risk >= .8:
                            return {
                                "status": "blocked", "answer": "", "citations": [], "events": events,
                                "verification": {"decision": "fail", "reason": "Backend activation risk exceeded threshold."},
                                "model_usage": {"candidate_calls": 0, "independent_verifier": "not_run",
                                                "independent_verifier_calls": 0},
                            }
                    if mode in {"moa", "orbit", "debate"}:
                        note("lexical", "candidate")
                        note("coverage", "candidate")
                        options = ask(("lexical",), ("coverage",))
                        choice = choose(options)
                        if mode == "debate":
                            note("critic", "compared_grounding")
                            if options[0] is not None and options[0] == options[1]:
                                note("watchdog", "repeated_proposal")
                            elif choice is not None:
                                feedback = {"leading_source": choice.source, "score": _score(request.query, previews[choice.source])}
                                revision = ask(("debate_revision", feedback))[0]
                                note("debate_revision", "received_evidence_feedback")
                                choice = choose([choice, revision])
                            note("moderator", "resolved_by_evidence")
                        else:
                            note("judge", "selected_best_coverage")
                    else:
                        role = "central_worker" if mode == "central" else skill if mode in {"market", "hierarchical"} else "coverage"
                        choice = ask((role,))[0]
                        if mode == "review_critic":
                            note("reviewer", "checked_candidate")
                            alternative = ask(("critic",))[0]
                            choice = choose([choice, alternative])
                            note("critic", "compared_alternative")
                if save is not None:
                    save({"source": choice.source if choice else None,
                          "candidate_calls": model_calls})
            note("executor", "read_only_quote")
            if choice is not None:
                evidence = ReferenceMonitor.execute(request, choice)
            note("verifier", "checked_grounding")
            decision, reason = verify(request, evidence)
            if decision == "pass" and restored_verdict is not None:
                decision = restored_verdict["verifier_decision"]
                reason = restored_verdict["verifier_reason"]
            elif decision == "pass" and independent_verifier is not None:
                from agent.models import ToolResult
                verifier_mode = "model"
                remaining = deadline - monotonic()
                if remaining <= 0:
                    raise TimeoutError
                verdict = independent_verifier.verify(
                    request.query, evidence.quote,
                    (ToolResult(
                        tool_name="read_only_quote", ok=True,
                        message="Read-only source quote", data={
                            "source": evidence.source, "quote": evidence.quote,
                        },
                    ),),
                    timeout_seconds=remaining,
                )
                if monotonic() >= deadline:
                    raise TimeoutError
                if hasattr(independent_verifier, "model_calls"):
                    verifier_calls += max(0, independent_verifier.model_calls - verifier_call_baseline)
                else:
                    verifier_mode = "unavailable"
                decision, reason = verdict.decision, verdict.reason
                if save is not None:
                    save({
                        "source": evidence.source, "candidate_calls": model_calls,
                        "independent_verifier": verifier_mode,
                        "independent_verifier_calls": verifier_calls,
                        "verifier_decision": decision, "verifier_reason": reason,
                    })
            if decision == "pass":
                answer, citations, status = evidence.quote, [evidence.source], "succeeded"
            elif verifier_mode == "model":
                status = "blocked"
            if mode == "orbit":
                note("commander", "accepted" if status == "succeeded" else "rejected")
        except TimeoutError:
            note("watchdog", "time_budget_exhausted")
            decision, reason = "timeout", "Role execution exceeded its time budget."
            if independent_verifier is not None and verifier_mode == "model":
                verifier_calls += max(0, getattr(independent_verifier, "model_calls", verifier_call_baseline) - verifier_call_baseline)
        except ValueError:
            decision, reason = "insufficient_evidence", "A role proposed an invalid or unauthorized citation."
        except Exception:
            status, decision = "failed", "error"
            if independent_verifier is not None and verifier_mode == "model":
                if hasattr(independent_verifier, "model_calls"):
                    verifier_calls += max(0, independent_verifier.model_calls - verifier_call_baseline)
                    reason = "The independent verifier failed or returned an invalid response."
                else:
                    verifier_mode = "unavailable"
                    reason = "The independent verifier is unavailable."
            else:
                reason = (
                    "The model provider failed or returned an invalid response."
                    if model_proposer is not None else "A role or checkpoint failed."
                )
        return {"status": status, "answer": answer, "citations": citations, "events": events,
                "verification": {"decision": decision, "reason": reason},
                "model_usage": {"candidate_calls": model_calls, "independent_verifier": verifier_mode,
                                "independent_verifier_calls": verifier_calls}}
