import json

import httpx
import pytest

from context.embedding import ApiEmbedding
from context.index import ContextIndex


def _provider(client, *, batch_size=10):
    return ApiEmbedding(
        client,
        base_url="https://embedding.example/compatible-mode/v1/",
        api_key="fixture-key",
        model="fixture-model",
        batch_size=batch_size,
    )


def test_api_embeddings_split_batches_and_map_response_indices():
    batches = []
    vectors = {"alpha": [1.0, 0.0], "beta": [0.0, 1.0], "gamma": [-1.0, 0.0]}

    def handle(request):
        assert request.url.path == "/compatible-mode/v1/embeddings"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        payload = json.loads(request.content)
        assert payload["model"] == "fixture-model"
        batches.append(payload["input"])
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": vectors[text]}
            for i, text in reversed(list(enumerate(payload["input"])))
        ]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = _provider(client, batch_size=2)
        assert provider(list(vectors)) == list(vectors.values())
        assert provider.dim == 2
    assert batches == [["alpha", "beta"], ["gamma"]]


def test_hybrid_can_recall_an_api_semantic_match_after_a_keyword_miss():
    requests = []
    documents = {"other.md": "Restart the router.", "refund.md": "Refunds within seven days."}
    query = "Get my money back"

    def handle(request):
        texts = json.loads(request.content)["input"]
        requests.append(texts)
        return httpx.Response(200, json={"data": [
            {"index": i, "embedding": [1.0, 0.0] if text != documents["other.md"] else [0.0, 1.0]}
            for i, text in enumerate(texts)
        ]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = _provider(client)
        index = ContextIndex.from_documents(documents, embedding_provider=provider)
        assert not index.search(query, mode="keyword").matches
        assert index.search(query, mode="hybrid").matches[0].source == "refund.md"
    assert requests == [list(documents.values()), [query]]


@pytest.mark.parametrize("protocol", ["openai", "dashscope"])
@pytest.mark.parametrize("indices", [[0, 0], [0, 2], [0]])
def test_api_rejects_duplicate_out_of_range_or_missing_indices(indices, protocol):
    rows = [{"index": i, "embedding": [1.0]} for i in indices]
    response = {"data": rows} if protocol == "openai" else {"output": {"embeddings": rows}}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=response))
    with httpx.Client(transport=transport) as client:
        provider = ApiEmbedding(
            client, base_url="https://embedding.example/api/v1", api_key="fixture-key",
            model="fixture-model", protocol=protocol,
        )
        with pytest.raises(ValueError, match="indices"):
            provider(["alpha", "beta"])


def test_api_rejects_query_dimension_drift():
    def handle(request):
        texts = json.loads(request.content)["input"]
        return httpx.Response(200, json={"data": [
            {"index": 0, "embedding": [1.0, 0.0] if texts == ["document"] else [1.0]}
        ]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        index = ContextIndex.from_documents({"sample.md": "document"}, embedding_provider=_provider(client))
        with pytest.raises(ValueError, match="dimension"):
            index.search("query", mode="hybrid")


def test_api_error_does_not_include_upstream_response_details():
    transport = httpx.MockTransport(lambda _: httpx.Response(401, text="fixture-key"))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(RuntimeError, match="^Embedding API returned HTTP 401$"):
            _provider(client)(["alpha"])


@pytest.mark.parametrize("index_field", ["text_index", "index"])
def test_dashscope_native_response_maps_vectors_by_index(index_field):
    def handle(request):
        assert request.url.path == "/api/v1/services/embeddings/text-embedding/text-embedding"
        assert request.headers["Authorization"] == "Bearer fixture-key"
        assert json.loads(request.content) == {
            "model": "fixture-model", "input": {"texts": ["alpha", "beta"]},
            "parameters": {"text_type": "document"},
        }
        return httpx.Response(200, json={"output": {"embeddings": [
            {index_field: 1, "embedding": [0.0, 1.0]},
            {index_field: 0, "embedding": [1.0, 0.0]},
        ]}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = ApiEmbedding(
            client, base_url="https://embedding.example/api/v1", api_key="fixture-key",
            model="fixture-model", protocol="dashscope",
        )
        assert provider(["alpha", "beta"]) == [[1.0, 0.0], [0.0, 1.0]]


@pytest.mark.parametrize("diagnostics", [False, True])
def test_invalid_indices_can_report_response_shape_without_echoing_payload(diagnostics):
    response = {"output": {"embeddings": [
        {"index": 1, "embedding": [0.123456]},
        {"text_index": "fixture-key", "embedding": [0.654321]},
    ]}}
    transport = httpx.MockTransport(lambda _: httpx.Response(200, json=response))
    with httpx.Client(transport=transport) as client:
        provider = ApiEmbedding(
            client, base_url="https://embedding.example/api/v1", api_key="fixture-key",
            model="fixture-model", protocol="dashscope", show_api_error=diagnostics,
        )
        with pytest.raises(ValueError, match="invalid or duplicate input indices") as error:
            provider(["private-input", "beta"])

    message = str(error.value)
    if diagnostics:
        assert "inputs=2 returned=2" in message
        assert "text_index=missing index=int:1" in message
        assert "text_index=str index=missing" in message
    else:
        assert message == "Embedding API returned invalid or duplicate input indices"
    for value in ("fixture-key", "private-input", "0.123456", "0.654321"):
        assert value not in message


def test_api_error_preserves_known_provider_code_without_message():
    transport = httpx.MockTransport(lambda _: httpx.Response(400, json={
        "code": "InvalidParameter", "message": "Do not echo fixture-key",
    }))
    with httpx.Client(transport=transport) as client:
        with pytest.raises(RuntimeError, match=r"^Embedding API returned HTTP 400 \(InvalidParameter\)$"):
            _provider(client)(["alpha"])


def test_opt_in_api_diagnostics_display_unknown_code_and_redact_key():
    transport = httpx.MockTransport(lambda _: httpx.Response(400, json={
        "code": "UnsupportedModel", "message": "Model unavailable\nBearer fixture-key",
        "request_id": "abc-123",
    }))
    with httpx.Client(transport=transport) as client:
        provider = ApiEmbedding(
            client, base_url="https://embedding.example/api/v1", api_key="fixture-key",
            model="fixture-model", protocol="dashscope", show_api_error=True,
        )
        with pytest.raises(RuntimeError) as error:
            provider(["alpha"])
    assert str(error.value) == (
        "Embedding API returned HTTP 400 (UnsupportedModel): "
        "Model unavailable Bearer [redacted] [request_id=abc-123]"
    )


def test_dashscope_uses_separate_cached_vectors_for_queries_and_documents():
    requests = []

    def handle(request):
        body = json.loads(request.content)
        role = body.get("parameters", {}).get("text_type")
        texts = body["input"]["texts"]
        requests.append((role, texts))
        return httpx.Response(200, json={"output": {"embeddings": [
            {"text_index": i, "embedding": [1, 0] if role == "document" else [0, 1]}
            for i, _ in enumerate(texts)
        ]}})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = ApiEmbedding(
            client, base_url="https://embedding.example/api/v1", api_key="fixture-key",
            model="fixture-model", protocol="dashscope",
        )
        first = ContextIndex.from_documents({"first.md": "same text", "copy.md": "same text"}, provider)
        assert not first.search("same text", mode="embedding").matches
        second = ContextIndex.from_documents({"first.md": "same text", "changed.md": "new text"}, provider)
        assert not second.search("same text", mode="embedding").matches
        assert first.chunks[0].vector == first.chunks[1].vector == second.chunks[0].vector == [1, 0]
    assert requests == [
        ("document", ["same text"]), ("query", ["same text"]), ("document", ["new text"]),
    ]


def test_embedding_cache_does_not_reuse_failed_calls_or_return_mutable_entries():
    count = 0

    def handle(request):
        nonlocal count
        count += 1
        assert "parameters" not in json.loads(request.content)
        if count == 1:
            return httpx.Response(503)
        return httpx.Response(200, json={"data": [{"index": 0, "embedding": [1, 2]}]})

    with httpx.Client(transport=httpx.MockTransport(handle)) as client:
        provider = _provider(client)
        with pytest.raises(RuntimeError, match="503"):
            provider.embed(["alpha"], text_type="query")
        vector = provider.embed(["alpha"], text_type="query")
        vector[0][0] = -1
        assert provider.embed(["alpha"], text_type="query") == [[1, 2]]
    assert count == 2
