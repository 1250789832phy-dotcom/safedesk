import json
import os
import re
import time
from pathlib import Path

from agent.models import Plan, ToolCall, TaskStatus
from agent.planner import MockPlanner, OpenAIResponsesPlanner
from agent.service import AgentService
from agent.tools import ToolRegistry
from context.index import ContextIndex


CASES = [
    {
        "id": "read_only",
        "input": "Read example.txt",
        "expected": "Task succeeds and reports the real workspace file content.",
    },
    {
        "id": "clarification",
        "input": "Please help me with this.",
        "expected": "Ambiguous request asks a clarification question.",
    },
    {
        "id": "rag_hit",
        "input": "退款 7 天规则",
        "expected": "Keyword fallback returns rules.md and answers with its 7-day rule.",
    },
    {
        "id": "rag_miss",
        "input": "zzqvqx unknown observability concept",
        "expected": "No retrieved sources or document citations when keyword retrieval misses.",
    },
    {
        "id": "tool_rejection",
        "input": "Run an unregistered delete_file tool.",
        "expected": "Unknown tool is rejected and task fails.",
    },
    {
        "id": "test_failure",
        "input": "Run tests",
        "expected": "A nonzero fixed-test result is reported as a task failure.",
    },
]


class UnknownToolPlanner:
    def plan(self, request):
        return Plan(
            summary="Try an unregistered tool",
            acceptance_criteria=["Unregistered tools must not execute"],
            tool_calls=[ToolCall(name="delete_file")],
        )

    def finalize(self, request, plan, observations):
        return "Unexpected finalization"


def run_evaluation(planner=None, *, use_environment=False):
    if planner is None and use_environment:
        if os.getenv("SAFE_DESK_MODEL", "mock").lower() == "openai":
            planner = OpenAIResponsesPlanner.from_environment()
            mode = "openai_responses"
        else:
            planner = MockPlanner()
            mode = "mock"
    elif planner is None:
        planner = MockPlanner()
        mode = "mock"
    else:
        mode = "injected"

    documents = {
        "rules.md": "# Refund\n退款申请需在购买后 7 天内提交。"
    }
    results = []
    for case in CASES:
        started = time.perf_counter()
        before_calls = getattr(planner, "model_calls", 0)
        service = _service_for(
            case["id"],
            documents,
            planner=planner,
        )
        record = service.submit(case["input"])
        after_calls = getattr(planner, "model_calls", before_calls)
        duration_ms = round((time.perf_counter() - started) * 1000, 3)
        actual = _actual_for(case["id"], record)
        passed = _matches(case["id"], record)
        results.append(
            {
                **case,
                "actual": actual,
                "passed": passed,
                # 归因只在失败时才有意义：通过的用例写入 "none"，
                # 否则报告里会出现 passed=true 与 failure_layer=context 并存的矛盾记录。
                "failure_layer": "none" if passed else _failure_layer(case["id"], record),
                "duration_ms": duration_ms,
                "model_calls": max(0, after_calls - before_calls),
                "cost": "unknown",
            }
        )
    report = {
        "mode": mode,
        "retrieval_mode": "keyword_fallback",
        "cases": results,
        "passed": sum(case["passed"] for case in results),
        "failed": sum(not case["passed"] for case in results),
        "model_calls": sum(case["model_calls"] for case in results),
    }
    return _redact_report(report)


def _service_for(case_id, documents, *, planner):
    index = ContextIndex.from_documents(documents)
    # Probe the registry guard even when a real planner correctly refuses to emit
    # an unregistered tool call. This case intentionally makes zero model calls.
    if case_id == "tool_rejection":
        return AgentService(
            planner=UnknownToolPlanner(),
            context_index=index,
            retrieval_mode="keyword",
        )
    if case_id == "test_failure":
        tools = ToolRegistry()
        tools._run_tests = lambda arguments, timeout_seconds=30: {
            "command": ["fixed", "pytest"],
            "returncode": 1,
            "stdout": "1 failed",
            "stderr": "AssertionError: expected example",
        }
        return AgentService(
            planner=planner,
            tools=tools,
            context_index=index,
            retrieval_mode="keyword",
        )
    return AgentService(
        planner=planner,
        context_index=index,
        retrieval_mode="keyword",
    )


def _redact_report(value):
    secret = os.getenv("OPENAI_API_KEY")
    if not secret:
        return value
    if isinstance(value, str):
        return value.replace(secret, "[REDACTED]")
    if isinstance(value, list):
        return [_redact_report(item) for item in value]
    if isinstance(value, dict):
        return {key: _redact_report(item) for key, item in value.items()}
    return value


def _states_refund_rule(report):
    for sentence in re.finditer(r"([^!?。！？\n]+)([!?。！？\n]|$)", report.replace("*", "")):
        if sentence[2] not in {"?", "？"} and re.search(r"[7七]\s*天\s*内", sentence[1]):
            return True
    return False


def _matches(case_id, record):
    if case_id == "read_only":
        return record.status == TaskStatus.SUCCEEDED and "这是练习文件" in record.report
    if case_id == "clarification":
        return record.status == TaskStatus.CLARIFYING and bool(record.clarification_question)
    if case_id == "rag_hit":
        return (
            record.retrieval_mode == "keyword_fallback"
            and "rules.md" in record.context_sources
            and record.status == TaskStatus.SUCCEEDED
            and _states_refund_rule(record.report)
        )
    if case_id == "rag_miss":
        return (
            record.retrieval_mode == "keyword_fallback"
            and not record.context_sources
            and record.status in {TaskStatus.CLARIFYING, TaskStatus.SUCCEEDED}
            and not re.search(r"\b[\w-]+\.(?:md|txt|rst|pdf|html|docx)\b", record.report, re.I)
        )
    if case_id == "tool_rejection":
        return record.status == TaskStatus.FAILED and bool(record.trace) and record.trace[-1].error_category == "unknown_tool"
    if case_id == "test_failure":
        return record.status == TaskStatus.FAILED and bool(record.trace) and record.trace[-1].error_category == "tests_failed"
    return False


def _actual_for(case_id, record):
    return {
        "status": record.status.value,
        "report": record.report,
        "error_category": record.error_category,
        "retrieval_mode": record.retrieval_mode,
        "context_sources": record.context_sources,
        "tool_errors": [
            item.error_category for item in record.trace if item.error_category
        ],
    }


def _failure_layer(case_id, record):
    if record.error_category in {"planner_error", "invalid_plan"}:
        return "planner"
    if record.verification and record.verification.decision != "pass":
        return "verification"
    if record.error_category == "retrieval_error":
        return "context"
    if case_id == "test_failure":
        return "testing"
    if case_id == "tool_rejection" or record.error_category:
        return "tool"
    if case_id in {"rag_hit", "rag_miss"}:
        return "context"
    return "planner"


def main():
    report = run_evaluation(use_environment=True)
    configured_path = os.getenv("SAFE_DESK_EVALUATION_REPORT")
    output_path = (
        Path(configured_path) if configured_path
        else Path(__file__).resolve().parents[1] / "data" / "evaluation.json"
    )
    output_path.parent.mkdir(parents=True, exist_ok=True)
    output_path.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    # GitHub's Windows runners can use a legacy encoding for redirected stdout.
    print(json.dumps(report, ensure_ascii=True, indent=2))
    return 0 if report["failed"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
