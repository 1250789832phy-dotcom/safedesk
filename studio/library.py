import ctypes
import json
import os
import re
import shutil
import stat
from dataclasses import dataclass
from pathlib import Path, PurePosixPath, PureWindowsPath
from tempfile import NamedTemporaryFile, TemporaryDirectory
from threading import RLock

MIN_RECOMMENDED_BYTES = 5 * 1024**3
LIBRARY_FOLDER = "SafeDesk素材库"
PROJECT_FOLDERS = (
    "00_待归档", "01_项目资料/01_剧本", "01_项目资料/02_分镜表", "02_剧集素材", "03_导出交付"
)
STAGES = {
    "reference": "01_参考素材",
    "image": "02_生成底图",
    "upscale": "03_二采放大",
    "video": "04_生成视频",
}


class LibraryError(Exception):
    def __init__(self, status, message):
        super().__init__(message)
        self.status = status


@dataclass(frozen=True)
class Drive:
    root: str
    free_bytes: int
    writable: bool = True
    fixed: bool = True


def recommend_root(drives):
    candidates = [
        drive for drive in drives
        if drive.fixed and drive.writable and drive.free_bytes >= MIN_RECOMMENDED_BYTES
        and re.fullmatch(r"[a-zA-Z]:", PureWindowsPath(drive.root).drive)
        and PureWindowsPath(drive.root).drive.upper() != "C:"
    ]
    if not candidates:
        return None
    best = min(candidates, key=lambda drive: (-drive.free_bytes, drive.root.upper()))
    return str(PureWindowsPath(best.root) / LIBRARY_FOLDER)


def discover_drives():
    if os.name != "nt":
        return []
    drives = []
    kernel = ctypes.windll.kernel32
    mask = kernel.GetLogicalDrives()
    for index in range(26):
        if index == 2 or not (mask & (1 << index)):
            continue
        root = chr(65 + index) + ":\\"
        if kernel.GetDriveTypeW(ctypes.c_wchar_p(root)) != 3:  # DRIVE_FIXED
            continue
        try:
            free = shutil.disk_usage(root).free
        except OSError:
            continue
        if free >= MIN_RECOMMENDED_BYTES and can_create_library_at(Path(root) / LIBRARY_FOLDER):
            drives.append(Drive(root, free))
    return drives


def safe_component(value, limit=48):
    return re.sub(r'[<>:"/\\|?*\x00-\x1f]', "_", value).strip(" .")[:limit].rstrip(" .") or "未命名"


def require_plain(path):
    """Reject symlinks and Windows reparse points, including directory junctions."""
    try:
        info = path.lstat()
    except FileNotFoundError:
        return
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & 0x400:
        raise LibraryError(409, "素材库路径包含链接或挂载点，请使用实际目录。")


def can_create_library_at(root):
    """Probe permissions using a temporary directory, without creating the library."""
    try:
        for part in (*reversed(root.parents), root):
            require_plain(part)
        parent = root if root.is_dir() else root.parent
        if root.exists() and not root.is_dir():
            return False
        with TemporaryDirectory(dir=parent, prefix=".safedesk-write-probe-") as directory:
            (Path(directory) / "probe").write_text("ok", encoding="utf-8")
        return True
    except (LibraryError, OSError):
        return False


def recommend_fallback_root(parent):
    if os.name != "nt" or parent is None or not parent.is_absolute():
        return None
    if not re.fullmatch(r"[a-zA-Z]:", parent.drive) or parent.drive.upper() == "C:":
        return None
    if ctypes.windll.kernel32.GetDriveTypeW(ctypes.c_wchar_p(parent.anchor)) != 3:
        return None
    target = parent / LIBRARY_FOLDER
    try:
        if shutil.disk_usage(parent).free < MIN_RECOMMENDED_BYTES:
            return None
        if target.is_dir() and any(target.iterdir()):
            return None
        return str(target) if can_create_library_at(target) else None
    except OSError:
        return None


def managed_path(root, relative):
    rel = PurePosixPath(relative)
    if rel.is_absolute() or not rel.parts or any(
        part == ".." or re.search(r'[<>:"\\|?*\x00-\x1f]', part) or part.endswith((" ", "."))
        for part in rel.parts
    ):
        raise LibraryError(409, "素材路径不在素材库内。")
    current = root
    for part in rel.parts:
        current = current / part
        require_plain(current)
    return current


class StudioLibrary:
    def __init__(self, settings_path, *, recommendation_parent=None):
        self.settings_path = Path(settings_path)
        self.recommendation_parent = recommendation_parent
        self.lock = RLock()

    def _configuration(self):
        try:
            data = json.loads(self.settings_path.read_text(encoding="utf-8"))
            root, library_id = Path(data["root"]), data["library_id"]
            if not root.is_absolute() or not isinstance(library_id, str) or not library_id:
                raise ValueError
            return root, library_id
        except FileNotFoundError:
            return None
        except (ValueError, KeyError, TypeError):
            raise LibraryError(409, "素材库配置无法读取，请恢复原配置。") from None

    def _save(self, root, library_id):
        self.settings_path.parent.mkdir(parents=True, exist_ok=True)
        temporary = None
        try:
            with NamedTemporaryFile(dir=self.settings_path.parent, delete=False) as handle:
                temporary = Path(handle.name)
                handle.write(json.dumps(
                    {"root": str(root), "library_id": library_id}, ensure_ascii=False
                ).encode("utf-8"))
                handle.flush()
                os.fsync(handle.fileno())
            temporary.replace(self.settings_path)
        finally:
            if temporary is not None:
                temporary.unlink(missing_ok=True)

    @staticmethod
    def _store(root):
        from studio.store import StudioStore

        # Refuse redirected ancestors too; checking only the final folder would
        # miss a drive or parent directory replaced by a junction.
        for part in (*reversed(root.parents), root):
            require_plain(part)
        for filename in (StudioStore.DB_NAME, *(StudioStore.DB_NAME + ext for ext in ("-journal", "-wal", "-shm"))):
            managed_path(root, filename)
        return StudioStore(root)

    def status(self):
        with self.lock:
            configured = self._configuration()
            if configured is None:
                return {"status": "unconfigured", "root": None,
                        "recommended_root": (recommend_root(discover_drives())
                                             or recommend_fallback_root(self.recommendation_parent))}
            root, library_id = configured
            try:
                online = self._store(root).matches(library_id)
            except (LibraryError, OSError):
                online = False
            return {"status": "ready" if online else "offline", "root": str(root),
                    "recommended_root": None}

    def configure(self, value):
        root = Path(value)
        if (not root.is_absolute() or root == root.parent or ".." in root.parts
                or root.drive.startswith(("\\\\", "//"))):
            raise LibraryError(422, "请选择本机磁盘上的一个素材库目录。")
        # Windows normalizes trailing dots/spaces during file operations.
        if any(part.endswith((" ", ".")) for part in root.parts[1:]):
            raise LibraryError(422, "素材库目录名称不能以空格或点结尾。")
        with self.lock:
            configured = self._configuration()
            if configured is not None:
                if root != configured[0]:
                    raise LibraryError(409, "已经配置素材库；更换目录需要迁移原素材库。")
                self.open()
                return self.status()
            store = self._store(root)
            root.mkdir(parents=True, exist_ok=True)
            library_id = store.identity()
            if library_id is None:
                if any(root.iterdir()):
                    raise LibraryError(409, "请选择一个新建或空的目录。")
                library_id = store.initialize()
            self._save(root, library_id)
            return self.status()

    def open(self):
        with self.lock:
            configured = self._configuration()
            if configured is None:
                raise LibraryError(409, "请先配置素材库。")
            root, library_id = configured
            store = self._store(root)
            if not store.matches(library_id):
                raise LibraryError(409, "素材库离线，请检查原磁盘与目录。")
            return store
