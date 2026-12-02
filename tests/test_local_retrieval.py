import math

import pytest

from context import index as retrieval
from context.index import ContextIndex


def test_hash_embedding_deterministic():
    vector = retrieval._hash_embedding("Refund policy 退款")

    assert vector == retrieval._hash_embedding("Refund policy 退款")
    assert len(vector) == 256
    assert math.isclose(sum(value * value for value in vector), 1.0)
    assert vector == retrieval._hash_embedding("REFUND POLICY 退款")
    assert vector != retrieval._hash_embedding("router reboot")
    assert retrieval._hash_embedding("ab") != retrieval._hash_embedding("ba")


def test_hash_embedding_empty_and_custom_dimension():
    assert retrieval._hash_embedding("") == [0.0] * 256
    assert len(retrieval._hash_embedding("sample", dim=16)) == 16
    with pytest.raises(ValueError, match="positive"):
        retrieval._hash_embedding("sample", dim=0)


def test_all_factories_enable_local_embedding(tmp_path):
    text = "refund policy"
    (tmp_path / "policy.md").write_text(text, encoding="utf-8")
    chunk = retrieval.Chunk("policy.md", 1, 1, None, text)
    indexes = [
        ContextIndex([chunk]),
        ContextIndex.from_documents({"policy.md": text}),
        ContextIndex.from_project(tmp_path),
    ]

    for index in indexes:
        assert len(index.chunks[0].vector or []) == 256
        result = index.search(text, mode="embedding")
        assert result.mode == "local_hash_embedding"
        assert result.matches[0].source == "policy.md"


@pytest.mark.parametrize("mode", ["embedding", "hybrid"])
def test_embeddings_are_batched_in_chunk_order_and_queries_use_one_item(mode):
    calls = []
    vectors = {
        "# Refunds\nMoney back": [1.0, 0.0],
        "# Shipping\nTrack a parcel": [0.0, 1.0],
        "Warranty details": [-1.0, 0.0],
        "return a purchase": [1.0, 0.0],
    }

    def embed(texts):
        calls.append(texts)
        if isinstance(texts, str):
            return vectors[texts]
        return [vectors[text] for text in texts]

    index = ContextIndex.from_documents(
        {
            "policy.md": "# Refunds\nMoney back\n\n# Shipping\nTrack a parcel",
            "warranty.md": "Warranty details",
        },
        embedding_provider=embed,
    )

    assert calls == [
        ["# Refunds\nMoney back", "# Shipping\nTrack a parcel", "Warranty details"]
    ]
    assert [chunk.vector for chunk in index.chunks] == [
        [1.0, 0.0], [0.0, 1.0], [-1.0, 0.0]
    ]
    result = index.search("return a purchase", mode=mode)
    assert calls[-1:] == [["return a purchase"]]
    assert result.matches[0].heading == "Refunds"


def test_empty_index_does_not_call_embedding_provider():
    def embed(_):
        pytest.fail("empty index should not request embeddings")

    index = ContextIndex.from_documents({"empty.md": ""}, embedding_provider=embed)
    assert index.chunks == []


@pytest.mark.parametrize("count", [1, 3])
def test_index_rejects_wrong_number_of_vectors(count):
    with pytest.raises(ValueError, match=rf"returned {count} vectors for 2 inputs"):
        ContextIndex.from_documents(
            {"a.md": "alpha", "b.md": "beta"},
            embedding_provider=lambda _: [[1.0]] * count,
        )


@pytest.mark.parametrize("count", [0, 2])
def test_search_rejects_wrong_number_of_vectors(count):
    with pytest.raises(ValueError, match=rf"returned {count} vectors for 1 inputs"):
        ContextIndex.from_documents(
            {}, embedding_provider=lambda _: [[1.0]] * count
        ).search("alpha", mode="embedding")


def test_hybrid_search_finds_chunk():
    index = ContextIndex.from_documents(
        {"keyword.md": "refund policy", "vector.md": "refnd polcy"}
    )

    keyword = index.search("refund policy")
    result = index.search("refund policy", mode="hybrid")

    assert [chunk.source for chunk in keyword.matches] == ["keyword.md"]
    assert retrieval._cosine(
        index.embedding_provider(["refund policy"])[0], index.chunks[1].vector
    ) > 0
    assert result.mode == "hybrid"
    assert {chunk.source for chunk in result.matches} == {"keyword.md", "vector.md"}


def test_hybrid_ranking_normalizes_keyword_score_and_limits_results():
    documents = {
        "keyword.md": "alpha beta opposite",
        "mixed.md": "alpha near",
    }
    documents.update({f"vector-{n}.md": f"near-{n}" for n in range(7)})
    index = ContextIndex.from_documents(
        documents,
        embedding_provider=lambda texts: [
            [-1.0, 0.0] if "opposite" in text else [1.0, 0.0] for text in texts
        ],
    )

    result = index.search("alpha beta", mode="hybrid")

    assert result.mode == "hybrid"
    # Mixed evidence scores .75; full keywords/opposite vector and vector-only tie .5.
    assert [chunk.source for chunk in result.matches[:2]] == [
        "mixed.md", "keyword.md"
    ]
    assert len(result.matches) == 5


@pytest.mark.parametrize("mode", ["embedding", "hybrid"])
def test_explicit_none_disables_vector_modes(mode):
    index = ContextIndex.from_documents({"a.md": "alpha"}, embedding_provider=None)
    assert index.chunks[0].vector is None
    with pytest.raises(ValueError, match="embedding provider"):
        index.search("alpha", mode=mode)


def test_hybrid_does_not_invent_matches_for_empty_query():
    index = ContextIndex.from_documents({"a.md": "alpha"})
    assert index.search("", mode="hybrid").matches == []


def test_hybrid_filters_vector_only_matches_below_configured_threshold():
    index = ContextIndex.from_documents(
        {"below.md": "below", "boundary.md": "boundary", "keyword.md": "refund policy"},
        embedding_provider=lambda texts: [
            {
                "q": [1.0, 0.0],
                "below": [0.2, 0.9797958971132712],
                "boundary": [0.25, 0.9682458365518543],
                "refund policy": [0.0, 1.0],
            }[text]
            for text in texts
        ],
    )

    result = index.search("q", mode="hybrid", similarity_threshold=0.25)

    assert {chunk.source for chunk in result.matches} == {"boundary.md"}


def test_hybrid_keywords_bypass_similarity_threshold():
    index = ContextIndex.from_documents(
        {"keyword.md": "refund policy"},
        embedding_provider=lambda texts: [[-1.0, 0.0] if text == "refund policy" else [1.0, 0.0] for text in texts],
    )

    assert [chunk.source for chunk in index.search(
        "refund policy", mode="hybrid", similarity_threshold=0.99
    ).matches] == ["keyword.md"]


def test_chinese_bigram_keyword_recall_and_shared_units():
    from context.text_units import _units

    assert _units(" 退款 政策 ") == {"退款", "款政", "政策"}
    index = ContextIndex.from_documents(
        {"policy.md": "七天内可以申请退款", "other.md": "物流查询方式"},
        embedding_provider=lambda texts: [[1.0, 0.0] for _ in texts],
    )

    assert [chunk.source for chunk in index.search("申请退款", mode="hybrid").matches][0] == "policy.md"


def test_english_keyword_units_keep_word_boundaries():
    from context.text_units import _units

    assert _units("Refund policy") == {"refund", "policy"}


@pytest.mark.parametrize(
    "vectors", [[[1.0], [1.0, 0.0]], [[], [1.0]], [[1.0, 0.0], [0.0, 1.0, 0.0]]]
)
def test_ragged_or_empty_vectors_are_rejected(vectors):
    with pytest.raises(ValueError, match="inconsistent dimensions"):
        ContextIndex.from_documents(
            {"a.md": "alpha", "b.md": "beta"},
            embedding_provider=lambda _: vectors,
        )
