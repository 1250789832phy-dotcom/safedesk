import sqlite3
from contextlib import closing, contextmanager
from dataclasses import dataclass
from pathlib import Path

from agent.models import TaskRecord


@dataclass(frozen=True)
class RollbackEntry:
    target: str
    applied_hash: str
    rolled_back: bool = False


class StateStore:
    def __init__(self, path: Path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with self._connect() as conn:
            conn.executescript('''
                CREATE TABLE IF NOT EXISTS task_records (
                    seq INTEGER PRIMARY KEY,
                    task_id TEXT NOT NULL UNIQUE,
                    idempotency_key TEXT UNIQUE,
                    record TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rollback_index (
                    workspace TEXT NOT NULL,
                    change_id TEXT NOT NULL,
                    target TEXT NOT NULL,
                    applied_hash TEXT NOT NULL,
                    rolled_back INTEGER NOT NULL DEFAULT 0,
                    PRIMARY KEY (workspace, change_id)
                );
            ''')

    @contextmanager
    def _connect(self):
        with closing(sqlite3.connect(self.path, timeout=5)) as conn, conn:
            yield conn

    def save_task(self, record: TaskRecord, idempotency_key: str | None):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO task_records(task_id, idempotency_key, record) VALUES (?, ?, ?)",
                (record.task_id, idempotency_key or None, record.model_dump_json()),
            )

    def get_task(self, task_id: str) -> TaskRecord | None:
        with self._connect() as conn:
            row = conn.execute("SELECT record FROM task_records WHERE task_id=?", (task_id,)).fetchone()
        return TaskRecord.model_validate_json(row[0]) if row else None

    def find_task(self, idempotency_key: str) -> TaskRecord | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT record FROM task_records WHERE idempotency_key=?", (idempotency_key,),
            ).fetchone()
        return TaskRecord.model_validate_json(row[0]) if row else None

    def list_tasks(self) -> list[TaskRecord]:
        with self._connect() as conn:
            rows = conn.execute("SELECT record FROM task_records ORDER BY seq").fetchall()
        return [TaskRecord.model_validate_json(row[0]) for row in rows]

    def save_change(self, workspace: Path, change_id: str, change: RollbackEntry):
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO rollback_index(workspace, change_id, target, applied_hash) VALUES (?, ?, ?, ?)",
                (str(workspace), change_id, change.target, change.applied_hash),
            )

    def get_change(self, workspace: Path, change_id: str) -> RollbackEntry | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT target, applied_hash, rolled_back FROM rollback_index WHERE workspace=? AND change_id=?",
                (str(workspace), change_id),
            ).fetchone()
        return RollbackEntry(row[0], row[1], bool(row[2])) if row else None

    def mark_rolled_back(self, workspace: Path, change_id: str):
        with self._connect() as conn:
            conn.execute(
                "UPDATE rollback_index SET rolled_back=1 WHERE workspace=? AND change_id=?",
                (str(workspace), change_id),
            )
