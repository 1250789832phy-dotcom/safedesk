import hashlib
import json
import os
import sqlite3
from datetime import datetime, timezone
from contextlib import contextmanager, suppress
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile
from uuid import uuid4

from studio.library import LibraryError, PROJECT_FOLDERS, STAGES, managed_path, safe_component


_SCHEMA = """
CREATE TABLE library (id TEXT PRIMARY KEY NOT NULL);
CREATE TABLE items (
    id TEXT PRIMARY KEY NOT NULL,
    parent_id TEXT REFERENCES items(id),
    kind TEXT NOT NULL CHECK (kind IN ('project', 'episode', 'shot')),
    number INTEGER NOT NULL,
    title TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    UNIQUE (parent_id, number)
);
CREATE UNIQUE INDEX project_number ON items (number) WHERE parent_id IS NULL;
CREATE TABLE assets (
    id TEXT PRIMARY KEY NOT NULL,
    parent_id TEXT NOT NULL REFERENCES items(id),
    stage TEXT NOT NULL,
    filename TEXT NOT NULL,
    path TEXT NOT NULL UNIQUE,
    sha256 TEXT NOT NULL,
    size_bytes INTEGER NOT NULL,
    source_asset_id TEXT REFERENCES assets(id)
);
CREATE INDEX assets_by_shot ON assets (parent_id);
"""

ASSET_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".gif", ".bmp", ".mp4", ".mov", ".webm"}


class StudioStore:
    DB_NAME = ".safedesk-studio.sqlite3"

    def __init__(self, root):
        self.root = root
        self.db = root / self.DB_NAME

    @contextmanager
    def _connect(self, mode="rw"):
        conn = sqlite3.connect(f"{self.db.as_uri()}?mode={mode}", uri=True)
        conn.row_factory = sqlite3.Row
        try:
            conn.execute("PRAGMA foreign_keys=ON")
            with conn:
                yield conn
        finally:
            conn.close()

    def initialize(self):
        library_id = uuid4().hex
        with self.db.open("xb"):
            pass
        try:
            with self._connect() as conn:
                conn.executescript("BEGIN IMMEDIATE;\n" + _SCHEMA)
                conn.execute("INSERT INTO library (id) VALUES (?)", (library_id,))
        except Exception:
            self.db.unlink()
            raise
        return library_id

    def identity(self):
        if not self.db.is_file():
            return None
        try:
            with self._connect("ro") as conn:
                row = conn.execute("SELECT id FROM library").fetchone()
                return row["id"] if row else None
        except sqlite3.Error:
            return None

    def matches(self, library_id):
        return self.identity() == library_id

    def _item(self, conn, item_id, kind):
        row = conn.execute("SELECT * FROM items WHERE id=? AND kind=?", (item_id, kind)).fetchone()
        if row is None:
            raise LibraryError(404, "找不到对应项目、剧集或镜头。")
        if not managed_path(self.root, row["path"]).is_dir():
            raise LibraryError(409, "对应目录已失联，请恢复目录后继续。")
        return row

    def create_item(self, kind, title, *, parent_id=None, number=None):
        title = title.strip()
        if not title:
            raise LibraryError(422, "请填写名称。")
        created = []

        def make_directory(relative):
            folder = managed_path(self.root, relative)
            if not folder.exists():
                folder.mkdir()
                created.append(folder)
            elif folder not in created:
                raise LibraryError(409, "同路径的目录或文件已经存在。")

        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                if kind == "project":
                    number = conn.execute(
                        "SELECT COALESCE(MAX(number), 0) + 1 FROM items WHERE kind='project'"
                    ).fetchone()[0]
                    if number > 999:
                        raise LibraryError(409, "项目编号已用完（001–999）。")
                    relative = PurePosixPath(f"{number:03d}_{safe_component(title)}")
                else:
                    parent = self._item(conn, parent_id, {"episode": "project", "shot": "episode"}[kind])
                    existing = conn.execute(
                        "SELECT * FROM items WHERE parent_id=? AND number=?", (parent_id, number)
                    ).fetchone()
                    if existing:
                        self._item(conn, existing["id"], kind)
                        return dict(existing)
                    relative = PurePosixPath(parent["path"])
                    if kind == "episode":
                        relative /= "02_剧集素材"
                    prefix = {"episode": "E", "shot": "S"}[kind]
                    relative /= f"{prefix}{number:03d}_{safe_component(title)}"

                make_directory(relative)
                subfolders = PROJECT_FOLDERS if kind == "project" else STAGES.values() if kind == "shot" else ()
                for subfolder in subfolders:
                    parts = PurePosixPath(subfolder).parts
                    for count in range(1, len(parts) + 1):
                        make_directory(relative.joinpath(*parts[:count]))
                row = dict(id=uuid4().hex, parent_id=parent_id, kind=kind, number=number, title=title,
                           path=relative.as_posix())
                conn.execute(
                    "INSERT INTO items (id, parent_id, kind, number, title, path) "
                    "VALUES (:id, :parent_id, :kind, :number, :title, :path)", row,
                )
            return row
        except Exception:
            for folder in reversed(created):
                with suppress(OSError):
                    folder.rmdir()
            raise

    def items(self):
        with self._connect("ro") as conn:
            return [dict(row) for row in conn.execute("SELECT * FROM items ORDER BY path")]

    def import_asset(self, parent_id, source, stage, source_asset_id):
        source = Path(source)
        if not source.is_absolute() or source.drive.startswith(("\\\\", "//")):
            raise LibraryError(422, "请选择本机的素材文件。")
        if not source.is_file():
            raise LibraryError(404, "导入文件不存在或无法访问。")
        with source.open("rb") as reader:
            return self.import_file(parent_id, source.name, reader, stage, source_asset_id)

    def import_file(self, parent_id, filename, reader, stage, source_asset_id):
        return self.import_files(parent_id, [(filename, reader)], stage, source_asset_id)[0]

    def import_files(self, parent_id, files, stage, source_asset_id=None, *, expected_folder=None, verify=None):
        staged, published, rows = [], [], []
        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                shot = self._item(conn, parent_id, "shot")
                if source_asset_id is not None and not conn.execute(
                    "SELECT 1 FROM assets WHERE id=? AND parent_id=?", (source_asset_id, parent_id)
                ).fetchone():
                    raise LibraryError(422, "来源素材必须属于同一镜头。")
                relative_dir = PurePosixPath(shot["path"]) / STAGES[stage]
                if expected_folder is not None and relative_dir.as_posix() != expected_folder:
                    raise LibraryError(409, "镜头目录已变更，请重新预览。")
                directory = managed_path(self.root, relative_dir)
                if not directory.is_dir():
                    raise LibraryError(409, "镜头素材目录已失联，请恢复目录后继续。")
                for filename, reader in files:
                    row = self._write_asset(
                        parent_id, filename, reader, stage, source_asset_id,
                        relative_dir, directory, staged, published,
                    )
                    conn.execute(
                        "INSERT INTO assets (id, parent_id, stage, filename, path, sha256, size_bytes, source_asset_id) "
                        "VALUES (:id, :parent_id, :stage, :filename, :path, :sha256, :size_bytes, :source_asset_id)",
                        row,
                    )
                    rows.append(row)
                if verify is not None:
                    verify(self.root, conn, rows)
        except Exception:
            for path in reversed(published):
                with suppress(OSError):
                    path.unlink()
            raise
        finally:
            for path in staged:
                with suppress(OSError):
                    path.unlink(missing_ok=True)
        return [{**row, "available": True} for row in rows]

    def _write_asset(self, parent_id, filename, reader, stage, source_asset_id,
                     relative_dir, directory, staged, published):
        source = PureWindowsPath(filename).name
        extension = PurePosixPath(source).suffix.lower()
        if extension not in ASSET_EXTENSIONS:
            raise LibraryError(422, "支持 PNG、JPEG、WebP、GIF、BMP 图片和 MP4、MOV、WebM 视频。")
        asset_id = uuid4().hex
        name = f"{safe_component(PurePosixPath(source).stem)}_{asset_id[:12]}{extension}"
        relative = relative_dir / name
        destination = managed_path(self.root, relative)
        digest = hashlib.sha256()
        size = 0
        with NamedTemporaryFile(dir=directory, suffix=".partial", delete=False) as writer:
            temporary = Path(writer.name)
            staged.append(temporary)
            while chunk := reader.read(1024 * 1024):
                writer.write(chunk)
                digest.update(chunk)
                size += len(chunk)
            if not size:
                raise LibraryError(422, "素材文件是空的，请重新选择。")
            writer.flush()
            os.fsync(writer.fileno())
        # Publish without replacing an existing asset.
        if os.name == "nt":
            temporary.rename(destination)
        else:
            os.link(temporary, destination)
        published.append(destination)
        return dict(id=asset_id, parent_id=parent_id, stage=stage, filename=source,
                    path=relative.as_posix(), sha256=digest.hexdigest(), size_bytes=size,
                    source_asset_id=source_asset_id)

    def assets(self, parent_id=None):
        with self._connect("ro") as conn:
            if parent_id is None:
                rows = conn.execute("SELECT * FROM assets ORDER BY rowid").fetchall()
            else:
                rows = conn.execute("SELECT * FROM assets WHERE parent_id=? ORDER BY rowid", (parent_id,)).fetchall()
        result = []
        for row in rows:
            try:
                available = managed_path(self.root, row["path"]).is_file()
            except (LibraryError, OSError):
                available = False
            result.append({**dict(row), "available": available})
        return result

    def asset_file(self, asset_id):
        with self._connect("ro") as conn:
            row = conn.execute("SELECT path FROM assets WHERE id=?", (asset_id,)).fetchone()
        if row is None:
            raise LibraryError(404, "找不到这条素材记录。")
        path = managed_path(self.root, row["path"])
        if not path.is_file():
            raise LibraryError(409, "素材文件已失联，请从原位置重新导入。")
        return path

    @staticmethod
    def _ensure_archive_history(conn):
        conn.execute("CREATE TABLE IF NOT EXISTS archive_history ("
                     "id TEXT PRIMARY KEY, created_at TEXT NOT NULL, state TEXT NOT NULL, "
                     "manifest_json TEXT NOT NULL)")

    def record_archive(self, conn, plan_id, rows):
        self._ensure_archive_history(conn)
        conn.execute("INSERT INTO archive_history VALUES (?, ?, 'archived', ?)",
                     (plan_id, datetime.now(timezone.utc).isoformat(), json.dumps(rows, ensure_ascii=False)))

    def archive_history(self):
        with self._connect("ro") as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_history'").fetchone():
                return []
            rows = conn.execute("SELECT * FROM archive_history ORDER BY rowid DESC")
            return [self._archive_record(row) for row in rows]

    def archive_state(self, plan_id):
        with self._connect("ro") as conn:
            if not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='archive_history'").fetchone():
                return None
            row = conn.execute("SELECT state FROM archive_history WHERE id=?", (plan_id,)).fetchone()
            return row["state"] if row else None

    @staticmethod
    def _archive_record(row):
        return {"id": row["id"], "created_at": row["created_at"], "state": row["state"],
                "assets": json.loads(row["manifest_json"])}

    @staticmethod
    def _move_without_replace(source, target):
        if os.name == "nt":
            source.rename(target)
        else:
            os.link(source, target)
            try:
                source.unlink()
            except OSError:
                target.unlink()
                raise

    def change_archive_state(self, plan_id, *, restore=False):
        moved = []
        desired = "archived" if restore else "undone"
        try:
            with self._connect() as conn:
                conn.execute("BEGIN IMMEDIATE")
                self._ensure_archive_history(conn)
                record = conn.execute("SELECT * FROM archive_history WHERE id=?", (plan_id,)).fetchone()
                if record is None:
                    raise LibraryError(404, "找不到这次归档记录。")
                history = self._archive_record(record)
                active = history["state"] == "archived"
                recovery = managed_path(self.root, PurePosixPath(".di-gi-recovery") / plan_id)
                pairs = []
                for row in history["assets"]:
                    original = managed_path(self.root, row["path"])
                    backup = managed_path(self.root, PurePosixPath(".di-gi-recovery") / plan_id / row["id"] / original.name)
                    source, target = (backup, original) if restore else (original, backup)
                    current = conn.execute("SELECT * FROM assets WHERE id=?", (row["id"],)).fetchone()
                    if (not active and current is not None) or (active and (current is None or dict(current) != row)):
                        raise LibraryError(409, "素材索引已变化，无法安全操作。")
                    if source.exists() == target.exists():
                        raise LibraryError(409, "归档文件路径已变化，无法安全操作。")
                    existing = source if source.exists() else target
                    if not existing.is_file():
                        raise LibraryError(409, "归档文件路径已变化，无法安全操作。")
                    with existing.open("rb") as handle:
                        if hashlib.file_digest(handle, "sha256").hexdigest() != row["sha256"]:
                            raise LibraryError(409, "素材内容已修改，无法安全操作。")
                    if not restore and conn.execute("SELECT 1 FROM assets WHERE source_asset_id=?", (row["id"],)).fetchone():
                        raise LibraryError(409, "存在引用本批素材的衍生素材，请先处理引用关系。")
                    if existing == source:
                        pairs.append((source, target))
                if not restore:
                    recovery.mkdir(parents=True, exist_ok=True)
                for source, target in pairs:
                    if restore and not target.parent.is_dir():
                        raise LibraryError(409, "原始归档目录已失联。")
                    if not restore:
                        target.parent.mkdir(exist_ok=True)
                    self._move_without_replace(source, target)
                    moved.append((source, target))
                for row in history["assets"] if history["state"] != desired else []:
                    if restore:
                        conn.execute("INSERT INTO assets (id, parent_id, stage, filename, path, sha256, size_bytes, source_asset_id) "
                                     "VALUES (:id, :parent_id, :stage, :filename, :path, :sha256, :size_bytes, :source_asset_id)", row)
                    else:
                        conn.execute("DELETE FROM assets WHERE id=?", (row["id"],))
                conn.execute("UPDATE archive_history SET state=? WHERE id=?", (desired, plan_id))
                history["state"] = desired
            return history
        except Exception:
            for source, target in reversed(moved):
                # Preserve the remaining recoverable bytes even if one inverse move fails.
                with suppress(OSError):
                    self._move_without_replace(target, source)
            raise

    @staticmethod
    def _ensure_canvas_layout(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS canvas_layout ("
            "id INTEGER PRIMARY KEY CHECK (id = 1), "
            "positions_json TEXT NOT NULL, viewport_json TEXT NOT NULL)"
        )
        conn.execute(
            "INSERT OR IGNORE INTO canvas_layout (id, positions_json, viewport_json) VALUES (1, '{}', '{\"x\":0,\"y\":0,\"zoom\":1}')"
        )

    def canvas_layout(self):
        with self._connect() as conn:
            self._ensure_canvas_layout(conn)
            row = conn.execute(
                "SELECT positions_json, viewport_json FROM canvas_layout WHERE id=1"
            ).fetchone()
        return {"positions": json.loads(row["positions_json"]),
                "viewport": json.loads(row["viewport_json"])}

    def save_canvas_layout(self, positions, viewport):
        positions_json = json.dumps(positions, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        viewport_json = json.dumps(viewport, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        with self._connect() as conn:
            self._ensure_canvas_layout(conn)
            conn.execute(
                "UPDATE canvas_layout SET positions_json=?, viewport_json=? WHERE id=1",
                (positions_json, viewport_json),
            )
        return {"positions": positions, "viewport": viewport}
