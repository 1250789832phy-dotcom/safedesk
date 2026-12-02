"""Exercise a live Embedding endpoint using three public example texts only."""

import argparse
import os
from getpass import getpass

import httpx

from context.embedding import ApiEmbedding
from context.embedding_samples import DOCUMENTS, QUERY
from context.index import ContextIndex


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--base-url", default=os.getenv("SAFE_DESK_EMBEDDING_BASE_URL"))
    parser.add_argument("--model", default=os.getenv("SAFE_DESK_EMBEDDING_MODEL") or "qwen3.7-text-embedding")
    parser.add_argument("--protocol", choices=("openai", "dashscope"), default="openai")
    parser.add_argument("--prompt-key", action="store_true", help="Read the API key without echoing it")
    parser.add_argument("--show-api-error", action="store_true", help="Show error details and index diagnostics")
    args = parser.parse_args()
    key = os.getenv("SAFE_DESK_EMBEDDING_KEY", "").strip() or os.getenv("DASHSCOPE_API_KEY", "").strip()
    if not args.base_url:
        parser.error("Pass --base-url or set SAFE_DESK_EMBEDDING_BASE_URL")
    if not key and args.prompt_key:
        key = getpass("Embedding API key: ").strip()
    if not key:
        parser.error("Set SAFE_DESK_EMBEDDING_KEY or DASHSCOPE_API_KEY, or use --prompt-key")

    stage = "setup"
    try:
        with httpx.Client(timeout=20.0, trust_env=False) as client:
            provider = ApiEmbedding(
                client, base_url=args.base_url, api_key=key, model=args.model, protocol=args.protocol,
                show_api_error=args.show_api_error,
            )
            stage = "document_batch"
            index = ContextIndex.from_documents(DOCUMENTS, embedding_provider=provider)
            stage = "query"
            keyword = index.search(QUERY, mode="keyword")
            hybrid = index.search(QUERY, mode="hybrid")
    except (ValueError, RuntimeError) as error:
        prefix = f"stage={stage} " if args.show_api_error else ""
        parser.exit(1, f"{prefix}{error}\n")

    keyword_sources = [chunk.source for chunk in keyword.matches]
    hybrid_sources = [chunk.source for chunk in hybrid.matches]
    print(f"provider={provider.name} documents={len(index.chunks)} dimensions={provider.dim}")
    print(f"keyword={keyword_sources} hybrid={hybrid_sources}")
    if keyword_sources or hybrid_sources[:1] != ["refund.md"]:
        parser.exit(1, "API responded, but the refund retrieval case did not pass.\n")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
