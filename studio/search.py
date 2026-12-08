"""Search available media by local metadata without uploading any files."""

from pathlib import PurePosixPath

from context.index import Chunk, ContextIndex
from studio.library import STAGES


def material_matches(assets, items, query, project_id):
    by_id = {item["id"]: item for item in items}
    rows = {}
    chunks = []
    for asset in assets:
        if not asset["available"]:
            continue
        shot = by_id.get(asset["parent_id"], {})
        episode = by_id.get(shot.get("parent_id"), {})
        project = by_id.get(episode.get("parent_id"), {})
        if project_id and project.get("id") != project_id:
            continue
        rows[asset["id"]] = asset
        if query.strip():
            metadata = "\n".join((
                PurePosixPath(asset["filename"]).stem,
                project.get("title", ""), episode.get("title", ""), shot.get("title", ""),
                f"第{episode.get('number', '')}集 第{shot.get('number', '')}个镜头",
                STAGES[asset["stage"]], asset["stage"],
            ))
            chunks.append(Chunk(asset["id"], 1, 1, None, metadata))
    if not query.strip():
        return list(rows.values())
    matches = ContextIndex(chunks).search(query.strip(), mode="hybrid", limit=100).matches
    return [rows[match.source] for match in matches]
