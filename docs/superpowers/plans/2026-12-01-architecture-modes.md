# Architecture Modes Implementation Plan

Goal: implement and validate optional SafeDesk workflows while preserving /tasks.
Architecture: SQLite lease and checkpoints, deterministic policy and routing, separate verification, local regression workflow.
Tech stack: Python, FastAPI, SQLite, pytest.
Global constraints: existing local changes preserved; no new dependency; bounded read-only lab; no automatic repair on verification failure.

- [ ] Test lease fencing, expired work recovery and durable checkpoints; implement ArchitectureStore in agent/architecture_store.py.
- [ ] Test independent checks, route separation, parallel proposals, budget, repetition and invalid plans; implement ArchitectureRuntime and role protocols in agent/architecture.py.
- [ ] Test curated cases and promotion gates; implement ArchitectureEvaluation in evaluation/architecture.py.
- [ ] Test local API, default route stability and denied cross-origin requests; wire apps/api/architecture.py into the existing FastAPI app.
- [ ] Run targeted and full pytest, offline evaluation without writing the tracked report, and git diff --check. Document mode coverage and limits. No commit or push without authorization.

Commands: .venv/Scripts/python.exe -m pytest -p no:cacheprovider -q tests/test_architecture.py and .venv/Scripts/python.exe -m pytest -p no:cacheprovider -q.
