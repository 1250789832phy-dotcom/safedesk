from evaluation.run import run_evaluation


def test_evaluation_records_all_required_cases_and_real_outcomes():
    report = run_evaluation()

    assert len(report["cases"]) >= 6
    assert all(
        {"input", "expected", "actual", "passed", "failure_layer",
         "duration_ms", "model_calls", "cost"}
        <= case.keys()
        for case in report["cases"]
    )
    assert {case["id"] for case in report["cases"]} >= {
        "read_only",
        "clarification",
        "rag_hit",
        "rag_miss",
        "tool_rejection",
        "test_failure",
    }
    assert all(case["cost"] == "unknown" for case in report["cases"])


def test_evaluation_does_not_claim_mock_results_are_real_model_calls():
    report = run_evaluation()

    assert report["mode"] == "mock"
    assert all(case["model_calls"] == 0 for case in report["cases"])
    assert all(case["passed"] for case in report["cases"])


def test_eval_checks_grounded_answer_and_exercises_unknown_tool_in_all_modes():
    from agent.planner import MockPlanner

    report = run_evaluation(planner=MockPlanner())
    cases = {case["id"]: case for case in report["cases"]}
    assert cases["rag_hit"]["actual"]["status"] == "succeeded"
    assert "7 天内" in cases["rag_hit"]["actual"]["report"]
    assert cases["tool_rejection"]["actual"]["tool_errors"] == ["unknown_tool"]
    assert report["passed"] == 6


def test_failed_planning_is_attributed_even_without_a_tool_call():
    class BrokenPlanner:
        def plan(self, request):
            raise RuntimeError("upstream unavailable")

    case = run_evaluation(planner=BrokenPlanner())["cases"][0]
    assert not case["passed"]
    assert case["failure_layer"] == "planner"


def test_eval_cli_keeps_report_on_exit_one(monkeypatch, tmp_path):
    import json
    from evaluation import run

    bad_report = {"passed": 5, "failed": 1, "cases": []}
    monkeypatch.setattr(run, "__file__", str(tmp_path / "evaluation" / "run.py"))
    monkeypatch.setattr(run, "run_evaluation", lambda *, use_environment: bad_report)
    assert run.main() == 1
    assert json.loads((tmp_path / "data" / "evaluation.json").read_text()) == bad_report


def test_eval_cli_can_write_a_separate_ci_report(monkeypatch, tmp_path):
    import json
    from evaluation import run

    snapshot = tmp_path / "data" / "evaluation.json"
    snapshot.parent.mkdir()
    snapshot.write_text("checked-in snapshot", encoding="utf-8")
    live_report = tmp_path / "runner" / "evaluation.json"
    report = {"passed": 5, "failed": 1}
    monkeypatch.setattr(run, "__file__", str(tmp_path / "evaluation" / "run.py"))
    monkeypatch.setenv("SAFE_DESK_EVALUATION_REPORT", str(live_report))
    monkeypatch.setattr(run, "run_evaluation", lambda *, use_environment: report)

    assert run.main() == 1
    assert json.loads(live_report.read_text(encoding="utf-8")) == report
    assert snapshot.read_text(encoding="utf-8") == "checked-in snapshot"


def test_eval_rejects_question_only_hit():
    from agent.models import TaskRecord, TaskStatus
    from evaluation.run import _matches

    hit = TaskRecord(
        task_id="test-hit", request="退款 7 天规则", status=TaskStatus.SUCCEEDED,
        retrieval_mode="keyword_fallback", context_sources=["rules.md"],
        report="您是问是否需要在 7 天内申请退款吗？",
    )
    assert not _matches("rag_hit", hit)


def test_eval_rejects_file_citation_on_miss():
    from agent.models import TaskRecord, TaskStatus
    from evaluation.run import _matches

    miss = TaskRecord(
        task_id="test-miss", request="unknown", status=TaskStatus.SUCCEEDED,
        retrieval_mode="keyword_fallback", report="Source: invented.md:1",
    )
    assert not _matches("rag_miss", miss)


def test_eval_cli_supports_non_utf8_windows_stdout(monkeypatch, tmp_path):
    import io
    from contextlib import redirect_stdout
    from evaluation import run

    report = {"passed": 1, "failed": 0, "cases": [{"report": "退款须在 7 天内申请"}]}
    monkeypatch.setattr(run, "__file__", str(tmp_path / "evaluation" / "run.py"))
    monkeypatch.setattr(run, "run_evaluation", lambda *, use_environment: report)
    with io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as console:
        with redirect_stdout(console):
            assert run.main() == 0
    assert "退款" in (tmp_path / "data" / "evaluation.json").read_text(encoding="utf-8")
