"""Build the service's remote index from an explicitly selected document manifest."""

import json
import os
from pathlib import Path

from context.embedding import ApiEmbedding
from context.index import ContextIndex


def remote_index_from_environment() -> ContextIndex | None:
    manifest = os.getenv("SAFE_DESK_EMBEDDING_DOCUMENTS", "").strip()
    if not manifest:
        return None

    config = {}
    for field, variable in (
        ("base_url", "SAFE_DESK_EMBEDDING_BASE_URL"),
        ("api_key", "SAFE_DESK_EMBEDDING_KEY"),
        ("model", "SAFE_DESK_EMBEDDING_MODEL"),
    ):
        value = os.getenv(variable, "").strip()
        if not value:
            raise ValueError(f"Remote retrieval requires {variable}")
        config[field] = value
    provider = ApiEmbedding(
        **config, protocol=os.getenv("SAFE_DESK_EMBEDDING_PROTOCOL", "openai").strip(),
    )

    try:
        documents = json.loads(Path(manifest).read_text(encoding="utf-8-sig"))
    except (OSError, ValueError):
        raise ValueError("SAFE_DESK_EMBEDDING_DOCUMENTS must point to a readable JSON file") from None
    if not isinstance(documents, dict) or not documents or any(
        not name.strip() or not isinstance(text, str) or not text.strip()
        for name, text in documents.items()
    ):
        raise ValueError("Embedding document JSON must map source names to non-empty text")
    return ContextIndex.from_documents(documents, embedding_provider=provider)
