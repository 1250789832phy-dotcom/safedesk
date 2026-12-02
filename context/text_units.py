"""Shared lexical units for retrieval and reranking."""

import re


def _units(text: str) -> set[str]:
    folded = text.casefold()
    compact = "".join(folded.split())
    if re.search(r"[\u4e00-\u9fff]", compact):
        return {
            compact[index : index + 2] for index in range(len(compact) - 1)
        } | set(re.findall(r"[a-z0-9]+", compact))
    return set(re.findall(r"\w+", folded))
