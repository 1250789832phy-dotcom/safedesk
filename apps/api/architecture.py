"""Local API for the optional architecture lab. Workers run on demand."""
from pathlib import Path
from time import time
from typing import Literal

from fastapi import APIRouter, HTTPException, Request as HttpRequest, Response
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from agent.architecture import ArchitectureRuntime, Mode, Policy, Request, Skill, classify
from agent.architecture_store import ArchitectureStore, LeaseLost
from evaluation.architecture import ArchitectureEvaluation


class TaskInput(Request):
    mode: Mode
    use_model: bool = False


class WorkerInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    worker: str = Field(min_length=1, max_length=80)
    skills: set[Skill] = Field(min_length=1, max_length=2)


class CurateInput(BaseModel):
    fixture: Request
    expected_source: str = Field(min_length=1, max_length=80)
    approved: bool = False


class VerifierCaseInput(BaseModel):
    model_config = ConfigDict(extra="forbid")
    request: str = Field(min_length=1, max_length=1000)
    candidate: str = Field(min_length=1, max_length=2000)
    recorded_test_exit: int | None = Field(default=None, ge=0, le=255, strict=True)
    expected: Literal["pass", "fail", "insufficient_evidence"]
    approved: bool = False


class EvalInput(BaseModel):
    version: int = Field(ge=1, le=100)
    policy: Policy


class PromoteInput(BaseModel):
    baseline_id: str = Field(min_length=1, max_length=64)
    candidate_id: str = Field(min_length=1, max_length=64)
    approved: bool = False


def register_architecture(
    app, db: Path, service, settings, *, runtime=None,
    configuration_provider=None, model_client_factory=None,
):
    # Initialize on first use so the existing routes work without lab storage.
    runtime = runtime if runtime is not None else ArchitectureRuntime()
    if configuration_provider is None:
        def configuration_provider():
            with settings.lock:
                if settings.mode != "api" or settings.configuration is None:
                    return None
                return settings.configuration.model_copy(deep=True)
    if model_client_factory is None:
        from agent.settings import build_client
        model_client_factory = build_client
    router = APIRouter(prefix="/architecture", tags=["architecture"])

    @app.middleware("http")
    async def local_architecture_only(req: HttpRequest, call_next):
        if not req.url.path.startswith("/architecture/"):
            return await call_next(req)
        origin = req.headers.get("origin")
        same_origin = f"{req.url.scheme}://{req.url.netloc}"
        if (req.url.hostname not in {"127.0.0.1", "localhost", "::1"}
                or req.client is None or req.client.host not in {"127.0.0.1", "::1", "testclient"}
                or (origin is not None and origin != same_origin)):
            return JSONResponse(status_code=403, content={"detail": "Local requests only."},
                                headers={"Cache-Control": "no-store"})
        response = await call_next(req)
        response.headers["Cache-Control"] = "no-store"
        return response

    @router.post("/tasks", status_code=202)
    def submit(body: TaskInput):
        store = ArchitectureStore(db)
        policy = ArchitectureEvaluation(db).active_policy()
        req = body.model_dump(exclude={"mode", "use_model"})
        # Preserve document ordering across a JSON round trip written with sort_keys.
        payload = {"request": req, "order": list(body.documents), "policy": policy,
                   "use_model": body.use_model}
        skill = classify(body.query)
        return {"id": store.enqueue(payload, mode=body.mode, skill=skill), "skill": skill}

    @router.get("/tasks/{task_id}")
    def get_task(task_id: str):
        task = ArchitectureStore(db).get(task_id)
        if task is None:
            raise HTTPException(404, "Task not found.")
        return task

    @router.post("/work")
    def work(body: WorkerInput):
        store = ArchitectureStore(db)
        lease = store.claim(body.worker, body.skills, now=time, ttl=runtime.budget + 10)
        if lease is None:
            return Response(status_code=204)
        raw = lease.payload["request"]
        raw["documents"] = {key: raw["documents"][key] for key in lease.payload["order"]}
        model_client = None
        model_proposer = None
        use_model = lease.payload.get("use_model", False)
        try:
            if use_model:
                configuration = configuration_provider()
                if configuration is None:
                    result = {
                        "status": "failed", "answer": "", "citations": [], "events": [],
                        "verification": {"decision": "unavailable", "reason": "没有已保存的真实模型配置。"},
                        "model_usage": {
                            "candidate_calls": 0,
                            "independent_verifier": "not_run" if service.verifier is not None else "rules",
                            "independent_verifier_calls": 0,
                        },
                    }
                else:
                    from agent.architecture_model import ModelProposalAdapter
                    model_client = model_client_factory(configuration)
                    model_proposer = ModelProposalAdapter(
                        model_client, configuration.model, configuration.protocol,
                    )
            if not use_model or model_proposer is not None:
                result = runtime.run(
                    Request.model_validate(raw), lease.mode, policy=lease.payload["policy"],
                    checkpoint=lease.checkpoint, attempt=lease.attempt,
                    model_proposer=model_proposer,
                    independent_verifier=service.verifier,
                    save=lambda partial: store.checkpoint(lease, partial, now=time),
                )
        except Exception:
            result = {
                "status": "failed", "answer": "", "citations": [], "events": [],
                "verification": {"decision": "error", "reason": "真实模型客户端初始化失败。"},
                "model_usage": {
                    "candidate_calls": 0, "independent_verifier": "not_run",
                    "independent_verifier_calls": 0,
                },
            }
        finally:
            if model_client is not None:
                model_client.close()
        try:
            store.finish(lease, result["status"], result, now=time)
        except LeaseLost:
            raise HTTPException(409, "Worker lease expired.") from None
        return {"task_id": lease.task_id, **result}

    @router.get("/feedback")
    def list_feedback():
        return ArchitectureEvaluation(db).feedback()

    @router.post("/feedback/{task_id}")
    def capture(task_id: str, legacy: bool = False):
        if legacy:
            with settings.lock:
                record = service.get(task_id)
            result = None if record is None else record.model_dump(mode="json")
            feedback_id = "task:" + task_id
        else:
            task = ArchitectureStore(db).get(task_id)
            result = None if task is None else task["result"]
            feedback_id = task_id
        if result is None or result["status"] not in {"failed", "blocked", "succeeded"}:
            raise HTTPException(404, "No completed task to review.")
        ArchitectureEvaluation(db).capture(feedback_id, result)
        return {"id": feedback_id}

    @router.post("/cases")
    def curate(feedback_id: str, body: CurateInput):
        try:
            version = ArchitectureEvaluation(db).curate(
                feedback_id, body.fixture, body.expected_source, approved=body.approved
            )
            return {"version": version}
        except KeyError:
            raise HTTPException(404, "Feedback not found.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    @router.post("/verifier-cases")
    def curate_verifier(feedback_id: str, body: VerifierCaseInput):
        try:
            return {"version": ArchitectureEvaluation(db).curate_verifier(feedback_id, **body.model_dump())}
        except KeyError:
            raise HTTPException(404, "Feedback not found.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    @router.post("/eval")
    def evaluate(body: EvalInput):
        try:
            return ArchitectureEvaluation(db).run(body.version, body.policy)
        except KeyError:
            raise HTTPException(404, "Dataset version not found.") from None
        except RuntimeError as error:
            raise HTTPException(503, str(error)) from None

    @router.post("/promote")
    def promote(body: PromoteInput):
        try:
            policy = ArchitectureEvaluation(db).promote(body.baseline_id, body.candidate_id, approved=body.approved)
            return {"policy": policy}
        except KeyError:
            raise HTTPException(404, "Evaluation run not found.") from None
        except ValueError as error:
            raise HTTPException(409, str(error)) from None

    app.include_router(router)
