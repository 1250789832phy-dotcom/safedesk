import json

import httpx
from openai import OpenAI
import pytest

from agent.models import Plan, TaskStatus, ToolCall, ToolResult
from agent.service import AgentService
from agent.tools import ToolRegistry


class CandidatePlanner:
    def __init__(self, candidate, native=False, tool_name=None):
        self.candidate = candidate
        self.supports_function_calling = native
        self.calls = 0
        self.tool_name = tool_name or (None if native else "list_tasks")

    def plan(self, request):
        self.calls += 1
        return Plan(summary="private planner material", acceptance_criteria=["planner says yes"],
                    tool_calls=[ToolCall(name=self.tool_name)])

    def finalize(self, request, plan, results):
        return self.candidate

    def respond_with_tools(self, request, schemas, history):
        self.calls += 1
        if self.tool_name and history is None:
            return {
                "function_calls": [{"name": self.tool_name, "call_id": "test_call"}],
                "output_items": [{"type": "function_call", "arguments": "{}"}],
            }
        return {"text": self.candidate}


@pytest.mark.parametrize("native", [False, True])
@pytest.mark.parametrize("candidate", ["All tests passed.", "测试已全部通过。"])
def test_missing_test_evidence_blocks_both_paths(native, candidate):
    planner = CandidatePlanner(candidate, native)
    service = AgentService(planner=planner)
    record = service.submit("Give me a status update", idempotency_key="once")

    assert record.status == TaskStatus.BLOCKED
    assert record.verification.decision == "insufficient_evidence"
    assert record.candidate_report == candidate
    assert record.report != candidate
    assert all(result.ok for result in record.trace)
    assert service.submit("different", idempotency_key="once") == record
    assert planner.calls == 1


@pytest.mark.parametrize("native", [False, True])
def test_verifier_receives_real_test_evidence_and_owns_the_decision(native, monkeypatch):
    planner = CandidatePlanner("All tests passed.", native, tool_name="run_tests")
    tools = ToolRegistry()
    monkeypatch.setattr(tools, "_run_tests", lambda *_: {
        "returncode": 0, "stdout": "8 passed in 0.02s", "stderr": "",
    })
    observed = []

    class Decline:
        def verify(self, request, candidate, evidence, *, timeout_seconds):
            observed.append((request, candidate, evidence, timeout_seconds))
            evidence[0].ok = False
            return {"decision": "fail", "reason": "The answer missed a requested detail."}

    record = AgentService(planner=planner, tools=tools, verifier=Decline()).submit(
        "Run tests and explain the result"
    )
    assert record.status == TaskStatus.FAILED
    assert record.verification.decision == "fail"
    assert record.verification.reason == "The answer missed a requested detail."
    assert record.trace[0].ok
    assert len(observed) == 1
    assert observed[0][0:2] == ("Run tests and explain the result", "All tests passed.")
    assert observed[0][2][0].data["returncode"] == 0
    assert observed[0][3] > 0


@pytest.mark.parametrize(
    ("mode", "expected_status", "decision"),
    [
        ("invalid", TaskStatus.FAILED, "error"),
        ("raises", TaskStatus.FAILED, "error"),
        ("late", TaskStatus.BLOCKED, "timeout"),
        ("no_evidence", TaskStatus.BLOCKED, "insufficient_evidence"),
    ],
)
def test_verification_failures_stop_without_retries(mode, expected_status, decision):
    now = [0.0]
    seen = []
    planner = CandidatePlanner("Task report", native=True)

    class Stub:
        def verify(self, request, candidate, evidence, *, timeout_seconds):
            seen.append(timeout_seconds)
            if mode == "raises":
                raise RuntimeError("secret-value")
            if mode == "late":
                now[0] = 60.0
            if mode == "invalid":
                return {"decision": "maybe", "reason": "malformed"}
            if mode == "no_evidence":
                return {"decision": "insufficient_evidence", "reason": "Missing proof"}
            return {"decision": "pass", "reason": "Found evidence"}

    record = AgentService(planner=planner, verifier=Stub(), clock=lambda: now[0]).submit("Check")
    assert record.status == expected_status
    assert record.verification.decision == decision
    assert record.candidate_report == "Task report"
    assert "secret-value" not in record.model_dump_json()
    assert seen == [60.0]
    assert planner.calls == 1


def test_default_rules_accept_real_test_evidence_and_deny_write_claim(monkeypatch):
    tools = ToolRegistry()
    monkeypatch.setattr(tools, "_run_tests", lambda *_: {
        "returncode": 0, "stdout": "8 passed", "stderr": "",
    })
    passing = AgentService(
        planner=CandidatePlanner("All tests passed.", True, "run_tests"), tools=tools,
    ).submit("Run tests")
    assert passing.status == TaskStatus.SUCCEEDED
    assert passing.verification.decision == "pass"

    writing = AgentService(planner=CandidatePlanner("已修改 example.py。", True)).submit("Do it")
    assert writing.status == TaskStatus.BLOCKED
    assert writing.verification.decision == "insufficient_evidence"


@pytest.mark.parametrize("protocol", ["responses", "chat_completions"])
def test_model_verifier_uses_one_fresh_tool_free_request(protocol):
    from agent.verifier import ModelVerifier

    received = []
    verdict = '{"decision":"pass","reason":"Evidence supports the answer"}'
    def handler(request):
        received.append(json.loads(request.content))
        if protocol == "responses":
            response = {"status": "completed", "output": [
                {"type": "message", "role": "assistant", "content": [
                    {"type": "output_text", "text": verdict, "annotations": []}
                ]}
            ]}
        else:
            response = {"choices": [
                {"index": 0, "finish_reason": "stop", "message": {
                    "role": "assistant", "content": verdict,
                }}
            ]}
        return httpx.Response(200, json=response)

    with OpenAI(api_key="key-example", base_url="https://example.invalid/v1",
                http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        verifier = ModelVerifier(client, "independent-model", protocol, "key-example")
        record = AgentService(planner=CandidatePlanner("candidate"), verifier=verifier).submit(
            "public requirement"
        )

    assert record.status == TaskStatus.SUCCEEDED
    assert record.verification.decision == "pass"
    assert len(received) == 1
    assert "tools" not in received[0]
    assert received[0]["model"] == "independent-model"
    assert "public requirement" in str(received[0])
    assert "list_tasks" in str(received[0])
    assert "private planner material" not in str(received[0])
    assert "planner says yes" not in str(received[0])


@pytest.mark.parametrize(
    ("answer", "status"),
    [
        ('The log contains "all tests passed" as an example.', TaskStatus.SUCCEEDED),
        ("The requested tests were not run.", TaskStatus.BLOCKED),
    ],
)
def test_offline_verifier_distinguishes_quoted_claims_and_an_unmet_test_request(answer, status):
    request = "Explain the log" if status == TaskStatus.SUCCEEDED else "Please run the unit tests"
    record = AgentService(planner=CandidatePlanner(answer, True)).submit(request)
    assert record.status == status


def test_verdict_is_visible_over_task_api(tmp_path):
    from fastapi.testclient import TestClient
    from apps.api.main import create_app

    service = AgentService(planner=CandidatePlanner("All tests passed.", True))
    with TestClient(create_app(service, evaluation_db=tmp_path / "eval.sqlite3")) as client:
        result = client.post("/tasks", json={"task": "Status please"}).raise_for_status().json()
        details = client.get(f"/tasks/{result['task_id']}").raise_for_status().json()
    assert result["status"] == "blocked"
    assert details["verification"]["decision"] == "insufficient_evidence"
    assert details["candidate_report"] == "All tests passed."


@pytest.mark.parametrize(
    ("response_mode", "decision"),
    [("timeout", "timeout"), ("upstream", "error"), ("malformed", "error"), ("filtered", "error")],
)
def test_model_returns_no_success_or_retry_on_bad_upstream_response(response_mode, decision):
    from agent.verifier import ModelVerifier

    invoked = []
    def handler(request):
        invoked.append(request)
        if response_mode == "timeout":
            raise httpx.ReadTimeout("sensitive-upstream-error", request=request)
        if response_mode == "upstream":
            return httpx.Response(503, json={"error": {"message": "sensitive-upstream-error"}})
        return httpx.Response(200, json={"choices": [{
            "index": 0,
            "finish_reason": "content_filter" if response_mode == "filtered" else "stop",
            "message": {"role": "assistant", "content": '{"decision":"pass"}'},
        }]})

    with OpenAI(api_key="key-example", base_url="https://example.invalid/v1",
                http_client=httpx.Client(transport=httpx.MockTransport(handler))) as client:
        verifier = ModelVerifier(client, "verify-model", "chat_completions", "key-example")
        result = AgentService(planner=CandidatePlanner("Done", True), verifier=verifier).submit("Read")
    assert result.verification.decision == decision
    assert result.status != TaskStatus.SUCCEEDED
    assert len(invoked) == verifier.model_calls == 1
    assert "sensitive-upstream-error" not in result.model_dump_json()


def test_configured_verifier_with_missing_key_fails_closed(monkeypatch):
    monkeypatch.setenv("SAFE_DESK_MODEL", "mock")
    monkeypatch.setenv("SAFE_DESK_VERIFIER_MODEL", "verify-model")
    monkeypatch.delenv("SAFE_DESK_VERIFIER_API_KEY", raising=False)
    service = AgentService.from_environment()
    service.planner = CandidatePlanner("Candidate", True)
    result = service.submit("Explain scope")
    assert result.status == TaskStatus.FAILED
    assert result.verification.decision == "error"
