import json
import os

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.service import AgentService
from apps.api.main import create_app
from context.index import ContextIndex


CONFIG = {
    "base_url": "https://embedding.example/api/v1",
    "model": "fixture-model",
    "protocol": "dashscope",
    "api_key": "fixture-private-key",
}
HEADERS = {"X-SafeDesk-Settings": "1"}
QUERY = "How can I get my money back?"


@pytest.fixture
def setup(tmp_path, monkeypatch):
    monkeypatch.delenv("SAFE_DESK_EMBEDDING_DOCUMENTS", raising=False)
    batches = []

    def upstream(_, request):
        assert request.url.host == "embedding.example"
        assert request.headers["Authorization"] == "Bearer fixture-private-key"
        body = json.loads(request.content)
        texts = body["input"]["texts"]
        batches.append(texts)
        if body["model"] == "broken":
            return httpx.Response(503, json={"message": "fixture-private-key"})
        rows = [
            {"index": i, "embedding": [1, 0] if "refund" in text.lower() or text == QUERY else [0, 1]}
            for i, text in enumerate(texts)
        ]
        return httpx.Response(200, json={"output": {"embeddings": rows}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", upstream)
    if os.name != "nt":
        import agent.settings

        def fixture_protect(value, *, decrypt=False):
            return value[::-1]

        monkeypatch.setattr(agent.settings, "protect_key", fixture_protect)

    def app():
        service = AgentService(context_index=ContextIndex.from_documents({"local.md": "local policy"}))
        return TestClient(create_app(
            service, settings_path=tmp_path / "model-settings.json",
            evaluation_db=tmp_path / "eval.sqlite3",
        ), base_url="http://127.0.0.1")

    return app, batches, tmp_path / "embedding-settings.json"


def test_probe_requires_local_settings_header_and_does_not_activate(setup):
    app, batches, path = setup
    with app() as client:
        denied = client.post("/settings/embedding/test", headers={
            **HEADERS, "Origin": "https://other.example",
        }, json=CONFIG)
        assert denied.status_code == 403
        reply = client.post("/settings/embedding/test", headers=HEADERS, json=CONFIG)
        assert reply.status_code == 200
        assert reply.json() == {"ok": True, "dimensions": 2}
        assert client.get("/settings/embedding").json()["source"] == "local"
    assert len(batches) == 1 and len(batches[0]) == 1
    assert not path.exists()


def test_save_uses_public_documents_and_restores_on_restart(setup):
    app, batches, path = setup
    with app() as client:
        reply = client.put("/settings/embedding", headers=HEADERS, json=CONFIG)
        assert reply.status_code == 200
        assert reply.json()["has_api_key"] is True
        assert CONFIG["api_key"] not in reply.text
        assert reply.headers["cache-control"] == "no-store"
    manifest = json.loads(open("examples/embedding-public-samples.json", encoding="utf-8").read())
    assert batches == [list(manifest.values())]
    assert CONFIG["api_key"] not in path.read_text(encoding="utf-8")
    with app() as client:
        record = client.post("/tasks", json={"task": QUERY}).json()
        assert record["retrieval_mode"] == "hybrid"
        assert record["retrieval_provider"] == "api:fixture-model"
        assert record["context_sources"][0] == "refund.md"


def test_failed_build_leaves_previous_index_and_saved_settings_intact(setup):
    app, _, path = setup
    with app() as client:
        assert client.put("/settings/embedding", headers=HEADERS, json=CONFIG).status_code == 200
        stored = path.read_bytes()
        reply = client.put("/settings/embedding", headers=HEADERS, json={**CONFIG, "model": "broken"})
        assert reply.status_code == 502
        assert CONFIG["api_key"] not in reply.text
        assert path.read_bytes() == stored
        status = client.get("/settings/embedding").json()
        assert status["model"] == "fixture-model"
        assert client.post("/tasks", json={"task": QUERY}).json()["context_sources"][0] == "refund.md"


def test_saved_key_cannot_be_reused_for_another_url(setup):
    app, batches, _ = setup
    with app() as client:
        assert client.put("/settings/embedding", headers=HEADERS, json=CONFIG).status_code == 200
        reply = client.post("/settings/embedding/test", headers=HEADERS, json={
            **CONFIG, "api_key": "", "base_url": "https://other.example/api/v1",
        })
        assert reply.status_code == 400
        assert len(batches) == 1



def test_forget_disables_remote_retrieval_across_restart(setup):
    app, batches, path = setup
    with app() as client:
        assert client.put("/settings/embedding", headers=HEADERS, json=CONFIG).status_code == 200
        assert client.delete("/settings/embedding").status_code == 403
        response = client.delete("/settings/embedding", headers=HEADERS)
        assert response.status_code == 200
        assert response.json()["source"] == "local"
        assert response.json()["has_api_key"] is False
        assert client.post("/tasks", json={"task": QUERY}).json()["retrieval_provider"] == "local_hash_embedding"
    assert not path.exists()
    with app() as client:
        assert client.get("/settings/embedding").json()["source"] == "local"
    assert len(batches) == 1


def test_startup_index_failure_allows_retry_with_saved_key(setup, monkeypatch):
    app, _, path = setup
    with app() as client:
        assert client.put("/settings/embedding", headers=HEADERS, json=CONFIG).status_code == 200
    stored = path.read_bytes()
    with monkeypatch.context() as scoped:
        scoped.setattr(httpx.HTTPTransport, "handle_request", lambda *_: httpx.Response(503))
        client = app()
    with client:
        status = client.get("/settings/embedding").json()
        assert status["source"] == "local"
        assert status["load_error"] is True
        assert status["has_api_key"] is True
        assert status["model"] == CONFIG["model"]
        assert path.read_bytes() == stored
        assert client.put(
            "/settings/embedding", headers=HEADERS, json={**CONFIG, "api_key": ""},
        ).status_code == 200
        assert client.get("/settings/embedding").json()["source"] == "saved"
