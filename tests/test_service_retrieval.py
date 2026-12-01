import json

import httpx
import pytest
from fastapi.testclient import TestClient

from agent.models import Plan, ToolCall
from agent.service import AgentService
from apps.api.main import create_app
from context.embedding_smoke import DOCUMENTS, QUERY
from context.index import ContextIndex


class RetrievalPlanner:
    seen_request = ""

    def plan(self, request):
        self.seen_request = request
        return Plan(
            summary="Read the example",
            acceptance_criteria=["Read successfully"],
            tool_calls=[
                ToolCall(name="read_file", arguments={"path": "example.txt"})
            ],
        )

    def finalize(self, request, plan, observations):
        return observations[-1].message


def test_service_defaults_to_local_embedding_and_passes_vector_only_hit():
    index = ContextIndex.from_documents({"policy.md": "refnd polcy"})
    assert index.search("refund policy", mode="keyword").matches == []
    planner = RetrievalPlanner()

    record = AgentService(
        planner=planner, context_index=index
    ).submit("refund policy")

    assert record.status == "succeeded"
    assert record.retrieval_mode == "local_hash_embedding"
    assert record.context_sources == ["policy.md"]
    assert "refnd polcy" in planner.seen_request


@pytest.mark.parametrize(
    ("mode", "result_mode"),
    [
        ("keyword", "keyword_fallback"),
        ("embedding", "local_hash_embedding"),
        ("hybrid", "hybrid"),
    ],
)
def test_service_can_explicitly_choose_retrieval_mode(mode, result_mode):
    service = AgentService(
        planner=RetrievalPlanner(),
        context_index=ContextIndex.from_documents({"policy.md": "refund policy"}),
        retrieval_mode=mode,
    )

    record = service.submit("refund policy")

    assert record.status == "succeeded"
    assert record.retrieval_mode == result_mode
    assert record.context_sources == ["policy.md"]


def test_service_rejects_unknown_retrieval_mode():
    with pytest.raises(ValueError, match="retrieval mode"):
        AgentService(retrieval_mode="unknown")


def test_service_requires_provider_for_vector_mode_but_allows_keyword():
    index = ContextIndex.from_documents(
        {"policy.md": "refund policy"}, embedding_provider=None
    )
    with pytest.raises(ValueError, match="embedding provider"):
        AgentService(context_index=index)

    record = AgentService(
        planner=RetrievalPlanner(), context_index=index, retrieval_mode="keyword"
    ).submit("refund policy")
    assert record.status == "succeeded"
    assert record.retrieval_mode == "keyword_fallback"


@pytest.fixture
def embedding_service_env(tmp_path, monkeypatch):
    manifest = tmp_path / "public-documents.json"
    manifest.write_text(json.dumps(DOCUMENTS), encoding="utf-8")
    monkeypatch.setenv("SAFE_DESK_EMBEDDING_DOCUMENTS", str(manifest))
    monkeypatch.setenv("SAFE_DESK_EMBEDDING_KEY", "fixture-key")
    monkeypatch.setenv("SAFE_DESK_EMBEDDING_BASE_URL", "https://embedding.example/api/v1")
    monkeypatch.setenv("SAFE_DESK_EMBEDDING_MODEL", "fixture-model")
    monkeypatch.setenv("SAFE_DESK_EMBEDDING_PROTOCOL", "dashscope")
    monkeypatch.setenv("SAFE_DESK_MODEL", "mock")
    return manifest


@pytest.mark.parametrize("query_error", [None, "HTTP 503", "invalid vector"])
def test_tasks_use_remote_hybrid_for_only_selected_documents(
    embedding_service_env, tmp_path, monkeypatch, query_error,
):
    batches = []

    def handle(_, request):
        assert request.url.path == "/api/v1/services/embeddings/text-embedding/text-embedding"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        texts = json.loads(request.content)["input"]["texts"]
        batches.append(texts)
        if texts == [QUERY]:
            if query_error == "HTTP 503":
                return httpx.Response(503, json={"message": "fixture-key"})
            if query_error == "invalid vector":
                return httpx.Response(200, json={"output": {"embeddings": [
                    {"index": 0, "embedding": [10**400, 0]},
                ]}})
        return httpx.Response(200, json={"output": {"embeddings": [
            {"index": i, "embedding": [1, 0] if text in (DOCUMENTS["refund.md"], QUERY) else [0, 1]}
            for i, text in reversed(list(enumerate(texts)))
        ]}})

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", handle)
    with TestClient(create_app(
        settings_path=tmp_path / "settings.json", evaluation_db=tmp_path / "eval.sqlite3",
    )) as client:
        reply = client.post("/tasks", json={"task": QUERY})

    assert batches == [list(DOCUMENTS.values()), [QUERY]]
    assert reply.status_code == 201
    record = reply.json()
    assert record["retrieval_provider"] == "api:fixture-model"
    if query_error:
        assert record["status"] == "failed"
        assert record["plan"] is None
        assert record["context_sources"] == []
        assert query_error in record["report"]
        assert "fixture-key" not in record["report"]
    else:
        assert record["retrieval_mode"] == "hybrid"
        assert record["context_sources"][0] == "refund.md"


def test_embedding_credentials_alone_keep_service_offline(embedding_service_env, monkeypatch):
    monkeypatch.delenv("SAFE_DESK_EMBEDDING_DOCUMENTS")

    def unexpected_request(*args):
        pytest.fail("The service called the Embedding API without a document manifest")

    monkeypatch.setattr(httpx.HTTPTransport, "handle_request", unexpected_request)
    service = AgentService.from_environment()
    assert service.retrieval_mode == "embedding"
    assert service.context_index.search(QUERY, mode="embedding").mode == "local_hash_embedding"


def test_remote_embedding_requires_its_own_key(embedding_service_env, monkeypatch):
    monkeypatch.delenv("SAFE_DESK_EMBEDDING_KEY")
    monkeypatch.setenv("DASHSCOPE_API_KEY", "unrelated-key")

    with pytest.raises(ValueError, match="SAFE_DESK_EMBEDDING_KEY"):
        AgentService.from_environment()
