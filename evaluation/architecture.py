"""Human-curated, versioned architecture regressions and manual promotion."""
import json
from pathlib import Path
from uuid import uuid4

from agent.architecture import ArchitectureRuntime, Request
from agent.architecture_store import ArchitectureStore, encode
from agent.models import ToolResult
from agent.verifier import RuleVerifier


class ArchitectureEvaluation:
    def __init__(self, db: Path):
        self.store = ArchitectureStore(db)
        with self.store.connect() as conn:
            conn.executescript("""
                CREATE TABLE IF NOT EXISTS architecture_feedback(
                    id TEXT PRIMARY KEY, status TEXT NOT NULL, decision TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS architecture_cases(
                    version INTEGER PRIMARY KEY, feedback_id TEXT NOT NULL UNIQUE,
                    fixture TEXT NOT NULL, expected TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS architecture_runs(
                    id TEXT PRIMARY KEY, version INTEGER NOT NULL, policy TEXT NOT NULL,
                    results TEXT NOT NULL);
                CREATE TABLE IF NOT EXISTS architecture_config(
                    id INTEGER PRIMARY KEY CHECK(id=1), policy TEXT NOT NULL);
                INSERT OR IGNORE INTO architecture_config VALUES(1,'first_match');
            """)

    def capture(self, task_id, result):
        status = result.get("status")
        if status not in {"failed", "blocked", "succeeded"}:
            return
        decision = (result.get("verification") or {}).get("decision")
        if decision not in {"pass", "fail", "timeout", "error", "insufficient_evidence", "unavailable"}:
            decision = "unavailable"
        with self.store.connect() as conn:
            conn.execute("INSERT OR IGNORE INTO architecture_feedback VALUES(?,?,?)",
                         (task_id, status, decision))

    def feedback(self):
        with self.store.connect() as conn:
            return [dict(row) for row in conn.execute(
                "SELECT id,status,decision FROM architecture_feedback ORDER BY rowid DESC LIMIT 100"
            )]

    def curate(self, task_id, fixture: Request, expected, *, approved):
        if not approved or expected not in fixture.documents:
            raise ValueError("Approval and an expected source in the supplied fixture are required.")
        return self._add_case(task_id, fixture.model_dump_json(), expected)

    def curate_verifier(self, task_id, request, candidate, recorded_test_exit, expected, *, approved):
        if not approved:
            raise ValueError("Human approval is required.")
        return self._add_case(task_id, encode({
            "kind": "verifier", "request": request, "candidate": candidate, "exit": recorded_test_exit,
        }), expected)

    def _add_case(self, task_id, raw, expected):
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            if conn.execute("SELECT 1 FROM architecture_feedback WHERE id=?", (task_id,)).fetchone() is None:
                raise KeyError(task_id)
            previous = conn.execute("SELECT * FROM architecture_cases WHERE feedback_id=?", (task_id,)).fetchone()
            if previous is not None:
                if previous["fixture"] != raw or previous["expected"] != expected:
                    raise ValueError("A curated case is immutable.")
                return previous["version"]
            count = conn.execute("SELECT COUNT(*) FROM architecture_cases").fetchone()[0]
            if count >= 100:
                raise ValueError("The local regression suite is full.")
            return conn.execute("INSERT INTO architecture_cases(feedback_id,fixture,expected) VALUES(?,?,?)",
                                (task_id, raw, expected)).lastrowid

    def run(self, version, policy):
        if policy not in {"first_match", "coverage"}:
            raise ValueError("Unknown ranking policy.")
        with self.store.connect() as conn:
            cases = conn.execute(
                "SELECT * FROM architecture_cases WHERE version<=? ORDER BY version", (version,)
            ).fetchall()
        if not cases or cases[-1]["version"] != version:
            raise KeyError(version)
        runtime = ArchitectureRuntime()
        results = {}
        for case in cases:
            fixture = json.loads(case["fixture"])
            if fixture.get("kind") == "verifier":
                code = fixture["exit"]
                evidence = () if code is None else (ToolResult(
                    tool_name="run_tests", ok=code == 0, message="Curated fixture", data={"returncode": code},
                ),)
                observed = RuleVerifier().verify(
                    fixture["request"], fixture["candidate"], evidence, timeout_seconds=1,
                ).decision
                passed = observed == case["expected"]
            else:
                output = runtime.run(Request.model_validate(fixture), "pipeline", policy=policy)
                if output["verification"]["decision"] in {"timeout", "error", "unavailable"}:
                    raise RuntimeError("Evaluation infrastructure interrupted the run.")
                passed = output["citations"] == [case["expected"]]
            results[str(case["version"])] = passed
        run_id = uuid4().hex
        with self.store.connect() as conn:
            conn.execute("INSERT INTO architecture_runs VALUES(?,?,?,?)",
                         (run_id, version, policy, encode(results)))
        return {"id": run_id, "version": version, "policy": policy, "cases": results, "passed": sum(results.values())}

    def active_policy(self):
        with self.store.connect() as conn:
            return conn.execute("SELECT policy FROM architecture_config WHERE id=1").fetchone()[0]

    def promote(self, baseline_id, candidate_id, *, approved):
        if not approved:
            raise ValueError("Human approval is required.")
        with self.store.connect() as conn:
            conn.execute("BEGIN IMMEDIATE")
            def select(run_id):
                row = conn.execute("SELECT * FROM architecture_runs WHERE id=?", (run_id,)).fetchone()
                if row is None:
                    raise KeyError(run_id)
                return row

            before, after = select(baseline_id), select(candidate_id)
            current = conn.execute("SELECT policy FROM architecture_config WHERE id=1").fetchone()[0]
            latest = conn.execute("SELECT MAX(version) FROM architecture_cases").fetchone()[0]
            left, right = json.loads(before["results"]), json.loads(after["results"])
            if (before["policy"] == after["policy"] or before["policy"] != current or before["version"] != latest or after["version"] != latest
                    or left.keys() != right.keys() or sum(right.values()) <= sum(left.values())
                    or any(passed and not right[key] for key, passed in left.items())):
                raise ValueError("Promotion needs the latest common dataset, improvement and no regressions against the active policy.")
            conn.execute("UPDATE architecture_config SET policy=? WHERE id=1", (after["policy"],))
            return after["policy"]
