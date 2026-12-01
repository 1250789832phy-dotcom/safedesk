# Planner and Verifier Implementation Plan

> Steps use checkboxes for tracking.

**Goal:** Require independent, evidence-based acceptance before both task execution paths can succeed.

**Architecture:** A shared AgentService gate hands a standalone Verifier an evidence snapshot. A deterministic guard runs before optional model review; task status never relies on the planner's self-report alone.

**Tech Stack:** Python, Pydantic, FastAPI, existing OpenAI-compatible SDK, pytest.

- [x] Write and run failing tests for unsupported test claims, verdicts, preserved evidence, and no replays.
- [x] Add typed verification results and share the success gate across both execution paths.
- [x] Exercise rule rejection and a tool-free model call using the SDK mock transport, including malformed output and timeout.
- [x] Document env opt-in, evaluation and evidence limitations, then run repository checks.
