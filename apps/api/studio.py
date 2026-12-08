import mimetypes
import sqlite3
from pathlib import Path
from threading import Lock
from typing import Annotated, Literal

from fastapi import APIRouter, File, Form, HTTPException, Query, Request, Response, UploadFile
from fastapi.responses import FileResponse, JSONResponse
from pydantic import BaseModel, ConfigDict, Field

from studio.archive import ArchivePlans, MAX_BATCH_BYTES, MAX_BATCH_FILES
from studio.folder_picker import pick_folder
from studio.library import LIBRARY_FOLDER, LibraryError, StudioLibrary, can_create_library_at
from studio.search import material_matches


class StudioInput(BaseModel):
    model_config = ConfigDict(extra="forbid")


class LibraryInput(StudioInput):
    root: str = Field(min_length=1, max_length=1024)


class ProjectInput(StudioInput):
    title: str = Field(min_length=1, max_length=120)


class NumberedInput(ProjectInput):
    parent_id: str = Field(min_length=1, max_length=64)
    number: int = Field(ge=1, le=999, strict=True)


AssetStage = Literal["reference", "image", "upscale", "video"]
MAX_UPLOAD_BYTES = 512 * 1024**2


class AssetInput(StudioInput):
    parent_id: str = Field(min_length=1, max_length=64)
    source: str = Field(min_length=1, max_length=1024)
    stage: AssetStage
    source_asset_id: str | None = Field(default=None, min_length=1, max_length=64)


class ArchiveFile(StudioInput):
    name: str = Field(min_length=1, max_length=255)
    size: int = Field(gt=0, le=MAX_BATCH_BYTES, strict=True)


class ArchivePreview(StudioInput):
    instruction: str = Field(min_length=1, max_length=240)
    project_id: str | None = Field(default=None, min_length=1, max_length=64)
    stage: AssetStage
    files: list[ArchiveFile] = Field(min_length=1, max_length=MAX_BATCH_FILES)


class CanvasPosition(StudioInput):
    x: float = Field(ge=-1_000_000, le=1_000_000)
    y: float = Field(ge=-1_000_000, le=1_000_000)


class CanvasViewport(StudioInput):
    x: float = Field(ge=-1_000_000, le=1_000_000)
    y: float = Field(ge=-1_000_000, le=1_000_000)
    zoom: float = Field(gt=0.01, le=4)


class CanvasInput(StudioInput):
    positions: dict[str, CanvasPosition] = Field(max_length=5000)
    viewport: CanvasViewport


def register_studio(app, settings_path, *, recommendation_parent=None, allowed_origin=None):
    library = StudioLibrary(settings_path, recommendation_parent=recommendation_parent)
    picker_lock = Lock()
    archive = ArchivePlans()
    router = APIRouter(prefix="/studio", tags=["studio"])

    @app.middleware("http")
    async def local_studio_only(request: Request, call_next):
        studio_route = request.url.path == "/studio" or request.url.path.startswith("/studio/")
        if not studio_route:
            return await call_next(request)
        host = request.url.hostname
        media_type = request.headers.get("content-type", "").split(";", 1)[0].strip().lower()
        is_batch = request.url.path == "/studio/archive/confirm"
        is_upload = request.method == "POST" and (is_batch or request.url.path == "/studio/assets/upload")
        allowed_write = (media_type == "multipart/form-data" and request.headers.get("x-studio-upload") == "1"
                         if is_upload else media_type == "application/json")
        request_origin = request.headers.get("origin")
        cross_origin = request_origin is not None and request_origin != f"{request.url.scheme}://{request.url.netloc}"
        integration_origin = cross_origin and allowed_origin is not None and request_origin == allowed_origin
        if (
            host not in {"localhost", "127.0.0.1", "::1"}
            or request.client is None
            or request.client.host not in {"127.0.0.1", "::1", "testclient"}
            or (cross_origin and not integration_origin)
            or (request.method in {"POST", "PUT", "PATCH", "DELETE"} and not allowed_write)
        ):
            return JSONResponse(status_code=403, content={"detail": "仅允许本机同源访问素材库。"})
        if is_upload:
            length = request.headers.get("content-length", "")
            if not length.isascii() or not length.isdecimal():
                return JSONResponse(status_code=411, content={"detail": "无法获取文件大小，请重新选择文件。"})
            if len(length) > 10 or int(length) > MAX_UPLOAD_BYTES + 64 * 1024:
                limit = "整批素材合计" if is_batch else "单个素材"
                return JSONResponse(status_code=413, content={"detail": f"{limit}最大为 512 MB。"})
        if request.method == "OPTIONS" and integration_origin:
            method = request.headers.get("access-control-request-method", "").upper()
            headers = {value.strip().lower() for value in
                       request.headers.get("access-control-request-headers", "").split(",") if value.strip()}
            if method not in {"GET", "POST", "PUT"} or not headers.issubset({"content-type", "x-studio-upload"}):
                return JSONResponse(status_code=403, content={"detail": "不允许此本机跨源请求。"})
            response = JSONResponse(status_code=204, content=None)
            response.headers["Access-Control-Allow-Methods"] = "GET, POST, PUT, OPTIONS"
            response.headers["Access-Control-Allow-Headers"] = "Content-Type, X-Studio-Upload"
        else:
            response = await call_next(request)
        if integration_origin:
            response.headers["Access-Control-Allow-Origin"] = allowed_origin
            response.headers["Vary"] = "Origin"
        response.headers["Cache-Control"] = "no-store"
        return response

    def run(operation):
        try:
            return operation()
        except LibraryError as error:
            raise HTTPException(error.status, str(error)) from None
        except PermissionError:
            raise HTTPException(403, "当前目录没有写入权限，请使用推荐位置或另选可写文件夹。") from None
        except (OSError, sqlite3.Error):
            raise HTTPException(409, "素材库操作失败，请检查磁盘空间、目录权限与文件占用。") from None

    @router.get("", include_in_schema=False)
    def studio_page():
        return FileResponse(Path(__file__).resolve().parents[1] / "web" / "studio.html")

    @router.get("/canvas.bundle.js", include_in_schema=False)
    def studio_canvas_script():
        return FileResponse(Path(__file__).resolve().parents[1] / "web" / "canvas.bundle.js",
                            media_type="text/javascript")

    @router.get("/canvas.bundle.css", include_in_schema=False)
    def studio_canvas_styles():
        return FileResponse(Path(__file__).resolve().parents[1] / "web" / "canvas.bundle.css",
                            media_type="text/css")

    @router.get("/library")
    def get_library():
        return run(library.status)

    @router.post("/library")
    def set_library(body: LibraryInput):
        return run(lambda: library.configure(body.root))

    @router.post("/library/pick-folder")
    def choose_library_folder():
        if not picker_lock.acquire(blocking=False):
            raise HTTPException(409, "文件夹选择窗口已经打开。")
        try:
            chosen = pick_folder()
        except NotImplementedError:
            raise HTTPException(501, "当前系统不支持此选择器，请手动填写本地路径。") from None
        except OSError:
            raise HTTPException(503, "无法打开 Windows 文件夹选择窗口，请手动填写本地路径。") from None
        finally:
            picker_lock.release()
        if chosen is None:
            return {"root": None}
        path = Path(chosen)
        if not path.is_absolute() or path.drive.startswith(("\\\\", "//")):
            raise HTTPException(422, "请选择本机磁盘上的文件夹。")
        try:
            if not path.is_dir():
                raise HTTPException(422, "请选择现有文件夹，或先在选择窗口里新建文件夹。")
            use_directly = path != path.parent and (
                path.name.casefold() == LIBRARY_FOLDER.casefold() or next(path.iterdir(), None) is None
            )
        except PermissionError:
            raise HTTPException(403, "无法读取所选文件夹，请使用页面推荐位置或选择其他文件夹。") from None
        root = path if use_directly else path / LIBRARY_FOLDER
        if not can_create_library_at(root):
            raise HTTPException(403, "所选位置无法创建素材库。请使用页面推荐位置，或进入有写入权限的子文件夹。")
        return {"root": str(root)}

    @router.post("/projects", status_code=201)
    def create_project(body: ProjectInput):
        return run(lambda: library.open().create_item("project", body.title))

    @router.post("/episodes", status_code=201)
    def create_episode(body: NumberedInput):
        return run(lambda: library.open().create_item(
            "episode", body.title, parent_id=body.parent_id, number=body.number
        ))

    @router.post("/shots", status_code=201)
    def create_shot(body: NumberedInput):
        return run(lambda: library.open().create_item(
            "shot", body.title, parent_id=body.parent_id, number=body.number
        ))

    @router.get("/items")
    def list_items():
        return run(lambda: library.open().items())

    @router.get("/assets")
    def list_assets(
        response: Response, parent_id: str | None = None,
        q: Annotated[str, Query(max_length=200)] = "",
        project_id: Annotated[str | None, Query(max_length=64)] = None,
    ):
        store = run(library.open)
        rows = run(lambda: store.assets(parent_id))
        if not q.strip() and not project_id:
            return rows
        if q.strip():
            response.headers["X-DIGI-Retrieval"] = "hybrid-local-hash"
        return material_matches(rows, run(store.items), q, project_id)

    @router.get("/assets/{asset_id}/content")
    def get_asset_content(asset_id: str):
        path = run(lambda: library.open().asset_file(asset_id))
        return FileResponse(path, media_type=mimetypes.guess_type(path.name)[0] or "application/octet-stream")

    @router.get("/canvas")
    def get_canvas_layout():
        return run(lambda: library.open().canvas_layout())

    @router.put("/canvas")
    def save_canvas_layout(body: CanvasInput):
        store = run(library.open)
        known_ids = {"item-" + row["id"] for row in store.items()}
        known_ids.update("asset-" + row["id"] for row in store.assets())
        if not set(body.positions).issubset(known_ids):
            raise HTTPException(422, "画布包含不属于当前素材库的节点，请刷新后重试。")
        return run(lambda: store.save_canvas_layout(
            {node_id: point.model_dump() for node_id, point in body.positions.items()},
            body.viewport.model_dump(),
        ))

    @router.post("/assets", status_code=201)
    def import_asset(body: AssetInput):
        return run(lambda: library.open().import_asset(**body.model_dump()))

    @router.post("/assets/upload", status_code=201)
    def upload_asset(
        file: Annotated[UploadFile, File()],
        parent_id: Annotated[str, Form(min_length=1, max_length=64)],
        stage: Annotated[AssetStage, Form()],
        source_asset_id: Annotated[str | None, Form(min_length=1, max_length=64)] = None,
    ):
        if file.size is not None and file.size > MAX_UPLOAD_BYTES:
            raise HTTPException(413, "单个素材最大为 512 MB。")
        return run(lambda: library.open().import_file(
            parent_id, file.filename or "", file.file, stage, source_asset_id,
        ))

    @router.post("/archive/preview")
    def preview_archive(body: ArchivePreview):
        return run(lambda: archive.preview(
            library.open(), body.instruction, body.project_id, body.stage,
            ((file.name, file.size) for file in body.files),
        ))

    @router.post("/archive/confirm")
    def confirm_archive(
        files: Annotated[list[UploadFile], File(min_length=1, max_length=MAX_BATCH_FILES)],
        plan_id: Annotated[str, Form(pattern=r"^[a-f0-9]{32}$")],
    ):
        return run(lambda: archive.confirm(library.open(), plan_id, files))

    @router.get("/archive/history")
    def archive_history():
        return run(lambda: library.open().archive_history())

    @router.post("/archive/{plan_id}/undo")
    def undo_archive(plan_id: str):
        return run(lambda: library.open().change_archive_state(plan_id))

    @router.post("/archive/{plan_id}/restore")
    def restore_archive(plan_id: str):
        return run(lambda: library.open().change_archive_state(plan_id, restore=True))

    app.include_router(router)
