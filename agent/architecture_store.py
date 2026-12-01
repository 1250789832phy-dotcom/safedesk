"""SQLite queue with capability matching, fenced leases and durable checkpoints."""
from contextlib import closing, contextmanager
from dataclasses import dataclass
import json
from pathlib import Path
import sqlite3
from uuid import uuid4


class LeaseLost(RuntimeError):
    """A worker no longer owns this task."""


@dataclass(frozen=True)
class Lease:
    task_id: str
    token: str
    mode: str
    skill: str
    attempt: int
    payload: dict
    checkpoint: dict | None


def encode(value):
    return json.dumps(value, ensure_ascii=False, sort_keys=True, separators=(",", ":"))


class ArchitectureStore:
    def __init__(self, db: Path):
        self.db = Path(db)
        self.db.parent.mkdir(parents=True, exist_ok=True)
        with self.connect() as conn:
            conn.execute("""
            CREATE TABLE IF NOT EXISTS architecture_tasks (
                seq INTEGER PRIMARY KEY, id TEXT UNIQUE NOT NULL, mode TEXT NOT NULL,
                skill TEXT NOT NULL, payload TEXT NOT NULL, status TEXT NOT NULL,
                worker TEXT, token TEXT, lease_until REAL, attempts INTEGER NOT NULL DEFAULT 0,
                checkpoint TEXT, result TEXT
            )
            """)

    @contextmanager
    def connect(self):
        with closing(sqlite3.connect(self.db, timeout=5)) as conn, conn:
            conn.row_factory = sqlite3.Row
            yield conn

    def enqueue(self, payload, *, mode, skill):
        task_id = uuid4().hex
        with self.connect() as conn:
            conn.execute(
                "INSERT INTO architecture_tasks(id,mode,skill,payload,status) VALUES (?,?,?,?,'queued')",
                (task_id, mode, skill, encode(payload)),
            )
        return task_id

    def claim(self, worker, skills, *, now, ttl):
        skills = sorted(set(skills))
        if not skills:
            return None
        marks = ",".join("?" for _ in skills)
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            timestamp = now() if callable(now) else now
            conn.execute(
                """UPDATE architecture_tasks SET status='blocked', result=?, token=NULL
                   WHERE status='running' AND lease_until<=? AND attempts>=2""",
                (encode({"status": "blocked", "verification": {"decision": "timeout", "reason": "Lease recovery exhausted."}}), timestamp),
            )
            row = conn.execute(
                f"""SELECT * FROM architecture_tasks WHERE skill IN ({marks})
                   AND (status='queued' OR (status='running' AND lease_until<=?)) ORDER BY seq LIMIT 1""",
                (*skills, timestamp),
            ).fetchone()
            if row is None:
                return None
            token = uuid4().hex
            conn.execute(
                """UPDATE architecture_tasks SET status='running', worker=?, token=?, lease_until=?,
                   attempts=attempts+1 WHERE id=?""",
                (worker, token, timestamp + ttl, row["id"]),
            )
            return Lease(row["id"], token, row["mode"], row["skill"], row["attempts"] + 1,
                         json.loads(row["payload"]), json.loads(row["checkpoint"]) if row["checkpoint"] else None)

    def checkpoint(self, lease, snapshot, *, now):
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            timestamp = now() if callable(now) else now
            updated = conn.execute(
                """UPDATE architecture_tasks SET checkpoint=? WHERE id=? AND token=?
                   AND status='running' AND lease_until>?""",
                (encode(snapshot), lease.task_id, lease.token, timestamp),
            )
            if not updated.rowcount:
                raise LeaseLost(lease.task_id)

    def finish(self, lease, status, result, *, now):
        if status not in {"blocked", "failed", "succeeded"}:
            raise ValueError("Invalid terminal status.")
        with self.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            timestamp = now() if callable(now) else now
            updated = conn.execute(
                """UPDATE architecture_tasks SET status=?, result=?, token=NULL WHERE id=? AND token=?
                   AND status='running' AND lease_until>?""",
                (status, encode(result), lease.task_id, lease.token, timestamp),
            )
            if not updated.rowcount:
                raise LeaseLost(lease.task_id)

    def get(self, task_id):
        with self.connect() as conn:
            row = conn.execute(
                "SELECT id,mode,skill,status,attempts,result FROM architecture_tasks WHERE id=?",
                (task_id,),
            ).fetchone()
        if row is None:
            return None
        result = dict(row)
        result["result"] = json.loads(result["result"]) if row["result"] else None
        return result
