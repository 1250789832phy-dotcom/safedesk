from agent.changes import ChangeManager
from agent.service import AgentService


def test_tasks_and_idempotency_survive_restart(tmp_path):
    state_db = tmp_path / "state.sqlite3"
    first = AgentService(state_db=state_db)
    record = first.submit("Read example.txt", idempotency_key="read-example")
    assert record.status == "succeeded"

    restarted = AgentService(state_db=state_db)
    assert restarted.get(record.task_id) == record
    assert restarted.list() == [record]
    assert restarted.submit("Run tests", idempotency_key="read-example") == record


def test_rollback_survives_restart_and_preserves_intervening_edits(tmp_path):
    workspace = tmp_path / "workspace"
    workspace.mkdir()
    target = workspace / "example.txt"
    target.write_text("before", encoding="utf-8")
    state_db = tmp_path / "state.sqlite3"
    backups = tmp_path / "backups"

    first = ChangeManager(workspace, backups, state_db=state_db)
    pending = first.propose("example.txt", "after")
    applied = first.apply(pending.confirmation_token, confirmed=True)
    assert applied.applied

    restarted = ChangeManager(workspace, backups, state_db=state_db)
    target.write_text("user edit", encoding="utf-8")
    assert restarted.rollback(applied.change_id).error_category == "file_changed"
    assert target.read_text(encoding="utf-8") == "user edit"
    target.write_text("after", encoding="utf-8")
    assert restarted.rollback(applied.change_id).rolled_back
    assert target.read_text(encoding="utf-8") == "before"

    again = ChangeManager(workspace, backups, state_db=state_db)
    assert again.rollback(applied.change_id).error_category == "already_rolled_back"


def test_rollback_keeps_original_line_endings(tmp_path):
    target = tmp_path / "example.txt"
    target.write_bytes(b"before\r\n")
    db = tmp_path / "state.sqlite3"
    first = ChangeManager(tmp_path, tmp_path / "backups", state_db=db)
    proposal = first.propose("example.txt", "after\n")
    applied = first.apply(proposal.confirmation_token, confirmed=True)
    assert applied.applied

    restarted = ChangeManager(tmp_path, tmp_path / "backups", state_db=db)
    target.write_bytes(b"after\r\n")
    assert restarted.rollback(applied.change_id).error_category == "file_changed"
    target.write_bytes(b"after\n")
    assert restarted.rollback(applied.change_id).rolled_back
    assert target.read_bytes() == b"before\r\n"
