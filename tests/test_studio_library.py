import hashlib

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient


def test_drive_recommendation_avoids_c_and_requires_manual_choice():
    from studio.library import Drive, recommend_root

    c = Drive("C:\\", 80 * 1024**3)
    e = Drive("E:\\", 20 * 1024**3)
    assert recommend_root([c, e]) == "E:\\SafeDesk素材库"
    assert recommend_root([c]) is None
    assert recommend_root([c, Drive("D:\\", 0)]) is None
    assert recommend_root([c, Drive("D:\\", e.free_bytes, writable=False),
                           Drive("F:\\", e.free_bytes, fixed=False)]) is None


@pytest.fixture
def client_factory(tmp_path):
    from apps.api.studio import register_studio

    def make(*, allowed_origin=None, port=None):
        app = FastAPI()
        register_studio(app, tmp_path / "settings" / "studio.json", allowed_origin=allowed_origin)
        return TestClient(app, base_url=f"http://127.0.0.1:{port or 80}")

    return make


def test_canvas_origin_is_allowed_only_for_same_origin_read_and_upload_preflight(client_factory):
    client = client_factory(allowed_origin="http://127.0.0.1:19371")

    response = client.get("/studio/library", headers={"Origin": "http://127.0.0.1:19371"})
    assert response.status_code == 200
    assert response.headers["access-control-allow-origin"] == "http://127.0.0.1:19371"
    assert response.headers["vary"] == "Origin"

    preflight = client.options("/studio/assets/upload", headers={
        "Origin": "http://127.0.0.1:19371",
        "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "content-type,x-studio-upload",
    })
    assert preflight.status_code == 204
    assert "POST" in preflight.headers["access-control-allow-methods"]


def test_studio_cross_origin_write_rejects_unconfigured_or_non_loopback_sources(client_factory):
    from apps.api.studio import register_studio

    client = client_factory(allowed_origin="http://127.0.0.1:19371")
    wrong_origin = client.get("/studio/library", headers={"Origin": "http://localhost:19371"})
    assert wrong_origin.status_code == 403

    wrong_host = client.get("/studio/library", headers={"Host": "example.com"})
    assert wrong_host.status_code == 403

    wrong_content_type = client.post(
        "/studio/projects", headers={"Origin": "http://127.0.0.1:19371", "Content-Type": "text/plain"},
        content='{"title":"不应创建"}',
    )
    assert wrong_content_type.status_code == 403

    app = FastAPI()
    register_studio(app, ".tmp/non-loopback-studio-settings.json")
    remote_client = TestClient(app, client=("192.168.1.20", 43120))
    assert remote_client.get("/studio/library").status_code == 403


def test_canvas_origin_can_upload_material_with_exact_origin_cors_headers(client_factory, tmp_path):
    origin = "http://127.0.0.1:19371"
    client = client_factory(allowed_origin=origin)
    _, _, shot = setup_library(client, tmp_path / "library")

    response = client.post(
        "/studio/assets/upload",
        headers={"Origin": origin, "X-Studio-Upload": "1"},
        data={"parent_id": shot["id"], "stage": "reference"},
        files={"file": ("from-canvas.png", b"image-bytes", "image/png")},
    )

    assert response.status_code == 201, response.text
    assert response.headers["access-control-allow-origin"] == origin
    assert response.json()["filename"] == "from-canvas.png"

    rejected = client.post(
        "/studio/assets/upload",
        headers={"Origin": "http://localhost:19371", "X-Studio-Upload": "1"},
        data={"parent_id": shot["id"], "stage": "reference"},
        files={"file": ("rejected.png", b"image-bytes", "image/png")},
    )
    assert rejected.status_code == 403


def post(client, route, **fields):
    response = client.post("/studio/" + route, json=fields)
    assert response.status_code < 300, response.text
    return response.json()


def setup_library(client, root):
    post(client, "library", root=str(root))
    project = post(client, "projects", title="雨夜来信")
    episode = post(client, "episodes", parent_id=project["id"], number=1, title="第一集")
    shot = post(client, "shots", parent_id=episode["id"], number=1, title="雨夜回头")
    return project, episode, shot


def test_material_search_combines_filename_and_shot_metadata(client_factory, tmp_path):
    client = client_factory()
    project, _, shot = setup_library(client, tmp_path / "library")
    uploaded = client.post("/studio/assets/upload", headers={"X-Studio-Upload": "1"},
                           data={"parent_id": shot["id"], "stage": "image"},
                           files={"file": ("月色雨夜.png", b"example", "image/png")})
    assert uploaded.status_code == 201
    found = client.get("/studio/assets", params={"q": "月色雨夜", "project_id": project["id"]})
    assert found.status_code == 200
    assert found.headers["X-DIGI-Retrieval"] == "hybrid-local-hash"
    assert [row["id"] for row in found.json()] == [uploaded.json()["id"]]
    outside = client.get("/studio/assets", params={"q": "月色雨夜", "project_id": "other"})
    assert outside.json() == []


def archive_preview(client, shot=None, **extra):
    payload = dict(
        instruction="把这些归到第一集第一个镜头，二采放大",
        stage="reference",
        files=[{"name": "第一张.png", "size": 3}, {"name": "第二张.jpg", "size": 4}],
    )
    return client.post("/studio/archive/preview", json={**payload, **extra})


def archive_confirm(client, plan_id, uploads):
    return client.post("/studio/archive/confirm", headers={"X-Studio-Upload": "1"},
                       data={"plan_id": plan_id}, files=[("files", file) for file in uploads])


def test_chat_archive_previews_without_writing_then_confirms_once(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    _, _, shot = setup_library(client, root)
    target = root / shot["path"] / "03_二采放大"
    response = archive_preview(client)
    assert response.status_code == 200, response.text
    plan = response.json()
    assert plan["shot_id"] == shot["id"]
    assert plan["stage"] == "upscale"
    assert [file["name"] for file in plan["files"]] == ["第一张.png", "第二张.jpg"]
    assert list(target.iterdir()) == []
    assert client.get("/studio/assets").json() == []
    uploads = [("第一张.png", b"one", "image/png"), ("第二张.jpg", b"four", "image/jpeg")]
    changed = [uploads[1], uploads[0]]
    assert archive_confirm(client, plan["id"], changed).status_code == 409
    assert list(target.iterdir()) == []
    result = archive_confirm(client, plan["id"], uploads)
    assert result.status_code == 200, result.text
    rows = result.json()["assets"]
    assert [row["filename"] for row in rows] == ["第一张.png", "第二张.jpg"]
    assert [(root / row["path"]).read_bytes() for row in rows] == [b"one", b"four"]
    assert archive_confirm(client, plan["id"], uploads).json() == result.json()
    assert client.get("/studio/assets").json() == rows


def test_chat_archive_does_not_guess_which_project_or_ignore_extra_instruction(client_factory, tmp_path):
    client = client_factory()
    project, _, _ = setup_library(client, tmp_path / "library")
    other = post(client, "projects", title="另一个项目")
    episode = post(client, "episodes", parent_id=other["id"], number=1, title="第一集")
    post(client, "shots", parent_id=episode["id"], number=1, title="另一个镜头")
    assert archive_preview(client).status_code == 409
    assert archive_preview(client, project_id=project["id"]).status_code == 200
    assert archive_preview(client, instruction="不要归到第一集第一个镜头").status_code == 422
    assert archive_preview(client, instruction="归到第一集第一个镜头，第三张主选").status_code == 422
    assert client.get("/studio/assets").json() == []


def test_archive_history_survives_reload_and_can_undo_and_restore(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    setup_library(client, root)
    plan = archive_preview(client).json()
    uploads = [("第一张.png", b"one", "image/png"), ("第二张.jpg", b"four", "image/jpeg")]
    rows = archive_confirm(client, plan["id"], uploads).json()["assets"]
    client = client_factory()
    history = client.get("/studio/archive/history").json()
    assert history[0]["id"] == plan["id"]
    assert history[0]["state"] == "archived"
    assert post(client, f"archive/{plan['id']}/undo")["state"] == "undone"
    assert client.get("/studio/assets").json() == []
    assert all(not (root / row["path"]).exists() for row in rows)
    assert post(client, f"archive/{plan['id']}/restore")["state"] == "archived"
    assert client.get("/studio/assets").json() == rows
    assert [(root / row["path"]).read_bytes() for row in rows] == [b"one", b"four"]


def test_interrupted_archive_undo_recovers_from_partial_file_move(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    setup_library(client, root)
    plan = archive_preview(client).json()
    rows = archive_confirm(client, plan["id"], [("第一张.png", b"one", "image/png"),
                         ("第二张.jpg", b"four", "image/jpeg")]).json()["assets"]
    first = root / rows[0]["path"]
    recovery = root / ".di-gi-recovery" / plan["id"] / rows[0]["id"] / first.name
    recovery.parent.mkdir(parents=True)
    first.rename(recovery)  # Process exited after one move, before SQLite commit.
    client = client_factory()
    assert post(client, f"archive/{plan['id']}/undo")["state"] == "undone"
    assert post(client, f"archive/{plan['id']}/restore")["state"] == "archived"
    assert [(root / row["path"]).read_bytes() for row in rows] == [b"one", b"four"]


def test_confirmation_cannot_claim_undone_archive_is_active(client_factory, tmp_path):
    client = client_factory()
    setup_library(client, tmp_path / "library")
    plan = archive_preview(client).json()
    uploads = [("第一张.png", b"one", "image/png"), ("第二张.jpg", b"four", "image/jpeg")]
    assert archive_confirm(client, plan["id"], uploads).status_code == 200
    post(client, f"archive/{plan['id']}/undo")
    assert archive_confirm(client, plan["id"], uploads).status_code == 409


def test_archive_undo_rejects_changed_files_without_partial_changes(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    setup_library(client, root)
    plan = archive_preview(client).json()
    rows = archive_confirm(client, plan["id"], [("第一张.png", b"one", "image/png"),
                         ("第二张.jpg", b"four", "image/jpeg")]).json()["assets"]
    (root / rows[1]["path"]).write_bytes(b"edited")
    assert client.post(f"/studio/archive/{plan['id']}/undo", json={}).status_code == 409
    assert client.get("/studio/assets").json() == rows
    assert (root / rows[0]["path"]).read_bytes() == b"one"
    assert (root / rows[1]["path"]).read_bytes() == b"edited"


def test_chat_archive_cleans_up_if_final_verification_fails(client_factory, tmp_path, monkeypatch):
    from studio import archive
    from studio.library import LibraryError

    client = client_factory()
    root = tmp_path / "library"
    _, _, shot = setup_library(client, root)
    plan = archive_preview(client).json()

    def reject(root, conn, rows):
        assert len(rows) == 2
        assert all((root / row["path"]).is_file() for row in rows)
        raise LibraryError(409, "实测核验未通过")

    monkeypatch.setattr(archive, "verify_archive", reject)
    uploads = [("第一张.png", b"one", "image/png"), ("第二张.jpg", b"four", "image/jpeg")]
    rejected = archive_confirm(client, plan["id"], uploads)
    assert rejected.status_code == 409, rejected.text
    assert list((root / shot["path"] / "03_二采放大").iterdir()) == []
    assert client.get("/studio/assets").json() == []
    monkeypatch.undo()
    assert archive_confirm(client, plan["id"], uploads).status_code == 200


def test_upload_archives_file_under_selected_shot_with_source(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    _, _, shot = setup_library(client, root)
    local = tmp_path / "参考.jpg"
    local.write_bytes(b"reference")
    source = post(client, "assets", parent_id=shot["id"], source=str(local), stage="reference")
    payload = b"new image from browser"
    response = client.post(
        "/studio/assets/upload", headers={"X-Studio-Upload": "1"},
        data={"parent_id": shot["id"], "stage": "upscale", "source_asset_id": source["id"]},
        files={"file": ("放大图.webp", payload, "image/webp")},
    )
    assert response.status_code == 201, response.text
    asset = response.json()
    assert asset["filename"] == "放大图.webp"
    assert asset["source_asset_id"] == source["id"]
    assert asset["sha256"] == hashlib.sha256(payload).hexdigest()
    assert asset["size_bytes"] == len(payload)
    assert (root / asset["path"]).parent == root / shot["path"] / "03_二采放大"
    assert (root / asset["path"]).read_bytes() == payload
    assert client.get("/studio/assets", params={"parent_id": shot["id"]}).json()[-1] == asset


def test_upload_rejects_cross_origin_unmarked_and_unsupported_files(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    _, _, shot = setup_library(client, root)
    data = {"parent_id": shot["id"], "stage": "reference"}
    for headers in ({}, {"X-Studio-Upload": "1", "Origin": "https://remote.example"}):
        response = client.post("/studio/assets/upload", headers=headers, data=data,
                               files={"file": ("参考.png", b"sample", "image/png")})
        assert response.status_code == 403
    response = client.post("/studio/assets/upload", headers={"X-Studio-Upload": "1"}, data=data,
                           files={"file": ("invalid.exe", b"sample", "application/octet-stream")})
    assert response.status_code == 422
    assert list((root / shot["path"] / "01_参考素材").iterdir()) == []


def test_numbered_directories_are_idempotent(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "素材库"
    project, episode, shot = setup_library(client, root)
    again = post(client, "shots", parent_id=episode["id"], number=1, title="另一个名字")
    assert again == shot
    expected = root / "001_雨夜来信" / "02_剧集素材" / "E001_第一集" / "S001_雨夜回头"
    assert expected.relative_to(root).as_posix() == shot["path"]
    assert sorted(p.name for p in expected.iterdir()) == [
        "01_参考素材", "02_生成底图", "03_二采放大", "04_生成视频"
    ]
    assert list(expected.parent.glob("S001_*")) == [expected]
    assert (root / project["path"] / "01_项目资料" / "02_分镜表").is_dir()


def test_import_preserves_same_name_assets_and_lineage_after_reopen(client_factory, tmp_path):
    root = tmp_path / "library"
    client = client_factory()
    _, episode, shot = setup_library(client, root)
    second = post(client, "shots", parent_id=episode["id"], number=2, title="同一雨夜")
    assets = []
    for index in range(2):
        source = tmp_path / f"source-{index}" / "frame.png"
        source.parent.mkdir()
        payload = f"sample image {index}".encode()
        source.write_bytes(payload)
        result = post(client, "assets", parent_id=shot["id"], source=str(source), stage="image")
        assert result["sha256"] == hashlib.sha256(payload).hexdigest()
        assert (root / result["path"]).read_bytes() == source.read_bytes() == payload
        assets.append(result)
    assert assets[0]["path"] != assets[1]["path"]
    source = tmp_path / "upscale.png"
    source.write_bytes(b"upscaled sample")
    derived = post(client, "assets", parent_id=shot["id"], source=str(source),
                   stage="upscale", source_asset_id=assets[1]["id"])
    reopened = client_factory()
    assert reopened.get("/studio/library").json()["status"] == "ready"
    tree = reopened.get("/studio/items").json()
    assert {x["id"] for x in tree if x["kind"] == "shot"} == {shot["id"], second["id"]}
    found = {a["id"]: a for a in reopened.get("/studio/assets").json()}
    assert all(found[a["id"]]["available"] for a in [*assets, derived])
    assert found[derived["id"]]["source_asset_id"] == assets[1]["id"]
    (root / assets[0]["path"]).rename(root / "renamed.png")
    assert not reopened.get("/studio/assets").json()[0]["available"]


def test_offline_library_is_not_recreated(client_factory, tmp_path):
    root = tmp_path / "library"
    setup_library(client_factory(), root)
    root.rename(tmp_path / "offline")
    client = client_factory()
    assert client.get("/studio/library").json()["status"] == "offline"
    assert client.get("/studio/items").status_code == 409
    assert client.post("/studio/library", json={"root": str(root)}).status_code == 409
    assert not root.exists()
    root.mkdir()
    other_settings = tmp_path / "other.json"
    from studio.library import StudioLibrary
    replacement = StudioLibrary(other_settings)
    assert replacement.configure(str(root))["status"] == "ready"
    assert client.get("/studio/library").json()["status"] == "offline"


def test_write_routes_reject_foreign_origin_and_non_local_host(client_factory):
    client = client_factory()
    for headers in ({"Origin": "https://remote.example"}, {"Host": "remote.example"}):
        response = client.post("/studio/library", json={"root": "unused"}, headers=headers)
        assert response.status_code == 403
    response = client.post("/studio/library", content='{"root": "unused"}',
                           headers={"Content-Type": "text/plain"})
    assert response.status_code == 403


def test_import_rejects_source_relationship_from_another_shot(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    _, episode, shot = setup_library(client, root)
    second = post(client, "shots", parent_id=episode["id"], number=2, title="同一雨夜")
    source = tmp_path / "frame.png"
    source.write_bytes(b"sample")
    asset = post(client, "assets", parent_id=shot["id"], source=str(source), stage="image")
    response = client.post("/studio/assets", json={
        "parent_id": second["id"], "source": str(source), "stage": "upscale", "source_asset_id": asset["id"],
    })
    assert response.status_code == 422
    assert list((root / second["path"] / "03_二采放大").iterdir()) == []
    assert client.get("/studio/assets", params={"parent_id": second["id"]}).json() == []


def test_folder_picker_prefills_without_creating_library(client_factory, tmp_path, monkeypatch):
    import apps.api.studio as studio_api

    client = client_factory()
    chosen = tmp_path / "chosen"
    chosen.mkdir()
    monkeypatch.setattr(studio_api, "pick_folder", lambda *args: str(chosen))
    assert post(client, "library/pick-folder") == {"root": str(chosen)}
    assert list(chosen.iterdir()) == []
    assert client.get("/studio/library").json()["status"] == "unconfigured"

    (chosen / "existing.txt").write_text("keep me", encoding="utf-8")
    suggested = chosen / "SafeDesk素材库"
    assert post(client, "library/pick-folder") == {"root": str(suggested)}
    assert not suggested.exists()

    monkeypatch.setattr(studio_api, "pick_folder", lambda *args: None)
    assert post(client, "library/pick-folder") == {"root": None}
    assert client.get("/studio/library").json()["status"] == "unconfigured"


def test_folder_picker_explains_write_denied_without_creating_library(client_factory, tmp_path, monkeypatch):
    import apps.api.studio as studio_api

    monkeypatch.setattr(studio_api, "pick_folder", lambda *args: str(tmp_path))
    monkeypatch.setattr(studio_api, "can_create_library_at", lambda root: False, raising=False)
    with client_factory() as client:
        response = client.post("/studio/library/pick-folder", json={})
        assert response.status_code == 403
        assert "推荐位置" in response.json()["detail"]
    assert not (tmp_path / "SafeDesk素材库").exists()


def test_canvas_layout_defaults_and_persists_across_client_restart(client_factory, tmp_path):
    client = client_factory()
    root = tmp_path / "library"
    project, episode, shot = setup_library(client, root)
    image = tmp_path / "keyframe.png"
    image.write_bytes(b"image")
    asset = post(client, "assets", parent_id=shot["id"], source=str(image), stage="image")

    initial = client.get("/studio/canvas")
    assert initial.status_code == 200, initial.text
    assert initial.json() == {"positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 1}}

    layout = {
        "positions": {
            "item-" + project["id"]: {"x": 20, "y": 30},
            "item-" + shot["id"]: {"x": 420, "y": 180},
            "asset-" + asset["id"]: {"x": 800, "y": 190},
        },
        "viewport": {"x": -14, "y": 9, "zoom": 0.8},
    }
    saved = client.put("/studio/canvas", json=layout)
    assert saved.status_code == 200, saved.text
    assert saved.json() == layout

    restarted = client_factory()
    assert restarted.get("/studio/canvas").json() == layout


def test_canvas_rejects_unknown_nodes_and_invalid_viewport(client_factory, tmp_path):
    client = client_factory()
    setup_library(client, tmp_path / "library")
    unknown = client.put("/studio/canvas", json={
        "positions": {"item-" + "f" * 32: {"x": 10, "y": 10}},
        "viewport": {"x": 0, "y": 0, "zoom": 1},
    })
    assert unknown.status_code == 422

    invalid_zoom = client.put("/studio/canvas", json={
        "positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 0},
    })
    assert invalid_zoom.status_code == 422


def test_canvas_media_route_serves_only_imported_assets(client_factory, tmp_path):
    client = client_factory()
    _, _, shot = setup_library(client, tmp_path / "library")
    image = tmp_path / "frame.png"
    image.write_bytes(b"verified image bytes")
    asset = post(client, "assets", parent_id=shot["id"], source=str(image), stage="image")

    response = client.get(f"/studio/assets/{asset['id']}/content")
    assert response.status_code == 200, response.text
    assert response.content == b"verified image bytes"
    assert response.headers["content-type"] == "image/png"
    assert client.get("/studio/assets/" + "f" * 32 + "/content").status_code == 404


def test_canvas_layout_write_rejects_remote_origin(client_factory, tmp_path):
    client = client_factory()
    setup_library(client, tmp_path / "library")
    response = client.put(
        "/studio/canvas",
        json={"positions": {}, "viewport": {"x": 0, "y": 0, "zoom": 1}},
        headers={"Origin": "https://remote.example"},
    )
    assert response.status_code == 403

    invalid_media = client.put(
        "/studio/canvas", content="{}", headers={"Content-Type": "text/plain"},
    )
    assert invalid_media.status_code == 403


def test_studio_page_exposes_canvas_and_bundled_local_assets(client_factory):
    client = client_factory()
    page = client.get("/studio")
    assert page.status_code == 200
    assert 'id="open-canvas"' in page.text
    assert 'id="canvas-root"' in page.text
    assert "/studio/canvas.bundle.js" in page.text
    assert "/studio/canvas.bundle.css" in page.text
    assert client.get("/studio/canvas.bundle.js").status_code == 200
    assert client.get("/studio/canvas.bundle.css").status_code == 200
