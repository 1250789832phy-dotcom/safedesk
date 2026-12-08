"""Resolve a short archive instruction and confirm the exact plan shown to the user."""

import hashlib
import re
import time
import unicodedata
from dataclasses import dataclass
from pathlib import PurePosixPath, PureWindowsPath
from threading import Lock
from uuid import uuid4

from studio.library import LibraryError, STAGES, managed_path
from studio.store import ASSET_EXTENSIONS


MAX_BATCH_FILES = 64
MAX_BATCH_BYTES = 512 * 1024**2
PLAN_TTL_SECONDS = 15 * 60
MAX_PLANS = 128
STAGE_NAMES = {
    "参考素材": "reference", "生成底图": "image", "底图": "image",
    "二采放大": "upscale", "二采图": "upscale", "生成视频": "video", "视频": "video",
}
_NUM = r"[0-9]{1,3}|[零〇一二两三四五六七八九十百]{1,6}"
_INSTRUCTION = re.compile(
    rf"(?:请\s*)?(?:帮我\s*)?(?:把\s*)?(?:(?:这批|这些)(?:素材|文件|图片|视频)?\s*)?"
    rf"(?:归档到|归到|归入|归档至|整理到|存到|放到|放进|归档|归)?\s*"
    rf"第?\s*(?P<episode>{_NUM})\s*集\s*(?:的\s*|[,、]\s*)?"
    rf"第?\s*(?P<shot>{_NUM})\s*个?\s*镜(?:头)?"
    rf"(?:\s*[,、]?\s*(?:的|类型\s*:|类型\s*是|当作|作为|归为)?\s*"
    rf"(?P<stage>{'|'.join(STAGE_NAMES)}))?\s*[。.!]?"
)
_DIGITS = "零一二三四五六七八九"


def _number(value):
    if value.isascii():
        return int(value)
    value = value.replace("两", "二").replace("〇", "零")
    match = re.fullmatch(r"(?:(?P<h>[一二三四五六七八九])百)?(?P<zero>零)?"
                         r"(?:(?P<t>[一二三四五六七八九])?十)?"
                         r"(?P<ones>[一二三四五六七八九])?", value)
    if not match:
        return 0
    hundred, zero, ten, one = match.groups()
    has_tens = "十" in value
    if (zero and (not hundred or has_tens or not one)
            or hundred and (has_tens and not ten or one and not has_tens and not zero)):
        return 0
    return (_DIGITS.index(hundred or "零") * 100
            + (_DIGITS.index(ten or "一") * 10 if has_tens else 0)
            + _DIGITS.index(one or "零"))


def _resolve(instruction, items, project_id, stage):
    parsed = _INSTRUCTION.fullmatch(unicodedata.normalize("NFKC", instruction).strip())
    if not parsed:
        raise LibraryError(422, "请用类似「把这些归到第一集第一个镜头，二采放大」的指令。一次请选择一个镜头。")
    episode_no, shot_no = (_number(parsed[group]) for group in ("episode", "shot"))
    if not (1 <= episode_no <= 999 and 1 <= shot_no <= 999):
        raise LibraryError(422, "集数和镜头编号应为 1 到 999。")
    by_id = {row["id"]: row for row in items}
    matches = []
    for shot in items:
        if shot["kind"] != "shot" or shot["number"] != shot_no:
            continue
        episode = by_id.get(shot["parent_id"])
        if episode is None or episode["number"] != episode_no:
            continue
        project = by_id.get(episode["parent_id"])
        if project is not None and (not project_id or project["id"] == project_id):
            matches.append((project, episode, shot))
    if len(matches) > 1:
        raise LibraryError(409, "多个项目都有这个镜头，请先在对话归档里选项目。")
    if not matches:
        raise LibraryError(404, f"找不到第 {episode_no} 集第 {shot_no} 个镜头，请核对项目或先创建镜头。")
    return *matches[0], STAGE_NAMES.get(parsed["stage"], stage)


def _check_manifest(files):
    if not 1 <= len(files) <= MAX_BATCH_FILES or sum(size for _, size in files) > MAX_BATCH_BYTES:
        raise LibraryError(413, "一次对话归档最多 64 个文件，合计不超过 512 MB。")
    for name, size in files:
        if (not name or name != PureWindowsPath(name).name
                or PurePosixPath(name).suffix.lower() not in ASSET_EXTENSIONS or size <= 0):
            raise LibraryError(422, "待归档列表含空文件或不支持的素材，请重新选择。")


def verify_archive(root, conn, rows):
    """Check the indexed metadata and the written bytes before committing the batch."""
    for row in rows:
        current = conn.execute("SELECT * FROM assets WHERE id=?", (row["id"],)).fetchone()
        if current is None or dict(current) != row:
            raise LibraryError(409, "归档记录校验失败。")
        path = managed_path(root, row["path"])
        with path.open("rb") as handle:
            if (path.stat().st_size != row["size_bytes"]
                    or hashlib.file_digest(handle, "sha256").hexdigest() != row["sha256"]):
                raise LibraryError(409, "归档文件写入后校验失败。")


@dataclass
class _Plan:
    root: object
    library_id: str
    shot_id: str
    folder: str
    stage: str
    files: tuple
    expires: float
    result: dict | None = None
    running: bool = False


class ArchivePlans:
    def __init__(self):
        self.plans = {}
        self.lock = Lock()

    def preview(self, store, instruction, project_id, stage, files):
        files = tuple(files)
        _check_manifest(files)
        project, episode, shot, stage = _resolve(instruction, store.items(), project_id, stage)
        folder = (PurePosixPath(shot["path"]) / STAGES[stage]).as_posix()
        directory = managed_path(store.root, folder)
        if not directory.is_dir():
            raise LibraryError(409, "镜头素材目录已失联，请恢复目录后继续。")
        plan_id = uuid4().hex
        now = time.monotonic()
        plan = _Plan(store.root, store.identity(), shot["id"], folder, stage, files, now + PLAN_TTL_SECONDS)
        with self.lock:
            self.plans = {key: value for key, value in self.plans.items() if value.running or value.expires > now}
            if len(self.plans) >= MAX_PLANS:
                # Bound memory when the user repeatedly asks for new previews.
                oldest = next((key for key, value in self.plans.items() if not value.running), None)
                if oldest is None:
                    raise LibraryError(409, "归档任务正在处理，请稍后再试。")
                del self.plans[oldest]
            self.plans[plan_id] = plan
        return {
            "id": plan_id, "project": project["title"], "episode": episode["title"], "shot": shot["title"],
            "episode_number": episode["number"], "shot_number": shot["number"], "shot_id": plan.shot_id,
            "stage": stage, "folder": str(directory),
            "files": [{"name": name, "size": size} for name, size in files],
        }

    def confirm(self, store, plan_id, files):
        manifest = tuple((file.filename or "", file.size or 0) for file in files)
        _check_manifest(manifest)
        library_id = store.identity()
        with self.lock:
            plan = self.plans.get(plan_id)
            if plan is None or plan.expires <= time.monotonic():
                raise LibraryError(409, "归档预览已失效，请重新生成预览。")
            if (store.root, library_id) != (plan.root, plan.library_id) or manifest != plan.files:
                raise LibraryError(409, "当前素材库或待归档文件与预览不一致，请重新预览。")
            if plan.result is not None:
                if store.archive_state(plan_id) != "archived":
                    raise LibraryError(409, "本次归档已撤销，请从归档记录恢复或重新规划。")
                return plan.result
            if plan.running:
                raise LibraryError(409, "这批素材正在归档，请稍后查看结果。")
            plan.running = True
        try:
            def verify_and_record(root, conn, rows):
                verify_archive(root, conn, rows)
                store.record_archive(conn, plan_id, rows)

            rows = store.import_files(
                plan.shot_id, [(file.filename, file.file) for file in files], plan.stage,
                expected_folder=plan.folder, verify=verify_and_record,
            )
            result = {"assets": rows}
            with self.lock:
                plan.result = result
            return result
        finally:
            with self.lock:
                plan.running = False
