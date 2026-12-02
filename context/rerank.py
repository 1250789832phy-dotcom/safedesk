from context.index import Chunk
from context.text_units import _units


def rerank_chunks(query: str, candidates: list[Chunk]) -> list[Chunk]:
    """Prefer literal phrases and word coverage, keeping recall order on ties."""
    phrase = " ".join(query.casefold().split())
    terms = _units(query)
    if not terms:
        return candidates.copy()

    def score(chunk: Chunk) -> tuple[bool, int]:
        heading = " ".join((chunk.heading or "").casefold().split())
        text = " ".join(chunk.text.casefold().split())
        words = _units(f"{heading} {text}")
        return phrase in heading or phrase in text, len(terms & words)

    return sorted(candidates, key=score, reverse=True)
