import json

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app import config, pipeline, worker
from app.db import engine, init_db
from app.main import app
from app.models import Chapter, ChapterStatus, Progress, Series


@pytest.fixture
def client():
    init_db()
    with Session(engine) as s:
        series = Series(title="T", start_url="http://x/1")
        s.add(series)
        s.commit()
        s.refresh(series)
        sid = series.id
        s.add(Progress(series_id=sid))
        script = {"panels": [{"cast": [], "bubbles": []}]}
        s.add(Chapter(series_id=sid, number=1, url="u1", text="t", status=ChapterStatus.ready, script=script, strips=["a"]))
        s.add(Chapter(series_id=sid, number=2, url="u2", text="t", status=ChapterStatus.scripted, script=script))
        s.add(Chapter(series_id=sid, number=3, url="u3", text="t", status=ChapterStatus.fetched))
        s.add(Chapter(series_id=sid, number=4, url="u4"))
        s.commit()
    panels = config.chapter_dir(sid, 1) / "panels"
    panels.mkdir(parents=True, exist_ok=True)
    (panels / "000.png").write_bytes(b"x")
    yield TestClient(app), sid
    TestClient(app).delete(f"/api/series/{sid}")


def statuses(c, sid):
    return {ch["number"]: ch["status"] for ch in c.get(f"/api/series/{sid}").json()["chapters"]}


def test_redraw_keeps_script_and_removes_panels(client):
    c, sid = client
    r = c.post(f"/api/series/{sid}/chapters/actions", json={"numbers": [1, 3], "action": "redraw"}).json()
    assert r["results"] == {"1": "redraw", "3": "skipped (no script)"}
    assert statuses(c, sid)[1] == "scripted"
    panel = config.chapter_dir(sid, 1) / "panels" / "000.png"
    assert not panel.exists()
    assert [v["url"] is not None for v in c.get(f"/api/series/{sid}/chapters/1").json()["panels"][0]["versions"]] == [True]
    assert c.get(f"/api/series/{sid}/chapters/1").json()["script"] is not None


def test_rescript_resets_to_fetched(client):
    c, sid = client
    c.post(f"/api/series/{sid}/chapters/actions", json={"numbers": [1, 2, 4], "action": "rescript"})
    st = statuses(c, sid)
    assert st[1] == st[2] == "fetched" and st[4] == "pending"
    assert c.get(f"/api/series/{sid}/chapters/1").json()["script"] is None


def test_delete_removes_rows_and_files(client):
    c, sid = client
    c.post(f"/api/series/{sid}/chapters/actions", json={"numbers": [1, 2], "action": "delete"})
    assert sorted(statuses(c, sid)) == [3, 4]
    assert not config.chapter_dir(sid, 1).exists()


def test_bad_action(client):
    c, sid = client
    assert c.post(f"/api/series/{sid}/chapters/actions", json={"numbers": [1], "action": "nuke"}).status_code == 400


def test_regenerate_bible_resets_dependent_work_and_clears_retry(client):
    c, sid = client
    look = config.look_dir(sid, "old_v1")
    look.mkdir(parents=True)
    (look / "face.png").write_bytes(b"x")
    with Session(engine) as session:
        series = session.get(Series, sid)
        series.bible = {"characters": [{"id": "old", "looks": [{"id": "old_v1"}]}]}
        session.add(series)
        session.commit()
    worker._backoff[f"bible:{sid}"] = float("inf")
    with Session(engine) as session:
        first = pipeline.get_chapter(session, sid, 1)
        worker._backoff[f"script:{first.id}"] = float("inf")
    worker.state["claude_error"] = "previous failure"
    try:
        assert c.post(f"/api/series/{sid}/bible/regenerate").status_code == 200
        series = c.get(f"/api/series/{sid}").json()
        assert series["bible"] is None
        assert {ch["number"]: ch["status"] for ch in series["chapters"]} == {
            1: "fetched", 2: "fetched", 3: "fetched", 4: "pending",
        }
        assert c.get(f"/api/series/{sid}/chapters/1").json()["script"] is None
        assert not config.chapter_dir(sid, 1).exists()
        assert not (look / "face.png").exists()
        assert len(list((look / "versions").glob("face-*.png"))) == 1
        assert f"bible:{sid}" not in worker._backoff
        assert f"script:{first.id}" not in worker._backoff
        assert worker.state["claude_error"] is None
    finally:
        worker._backoff.pop(f"bible:{sid}", None)
        worker._backoff.pop(f"script:{first.id}", None)
        worker.state["claude_error"] = None


def test_regenerate_bible_can_retry_without_existing_bible(client):
    c, sid = client
    worker._backoff[f"bible:{sid}"] = float("inf")
    assert c.post(f"/api/series/{sid}/bible/regenerate").status_code == 200
    assert f"bible:{sid}" not in worker._backoff
    assert c.post("/api/series/999999/bible/regenerate").status_code == 404


def test_adding_same_novel_twice_makes_a_numbered_copy(client, monkeypatch):
    from app import scraper

    c, sid = client

    async def fake_fetch(url):
        return scraper.ChapterPage(url=url, title="T", text="t", next_url=None)

    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    copy = c.post("/api/series", json={"url": "http://x/1"}).json()
    try:
        assert copy["id"] != sid
        assert copy["title"] == "T (2)"
        assert c.get(f"/api/series/{copy['id']}").json()["chapters"][0]["status"] == "fetched"
    finally:
        c.delete(f"/api/series/{copy['id']}")


def test_rename_series(client):
    c, sid = client
    assert c.patch(f"/api/series/{sid}", json={"title": "  Dark style  "}).json()["title"] == "Dark style"
    assert c.get(f"/api/series/{sid}").json()["title"] == "Dark style"
    assert c.patch(f"/api/series/{sid}", json={"title": " "}).status_code == 400
    assert c.patch("/api/series/999999", json={"title": "x"}).status_code == 404


def test_series_theme(client):
    c, sid = client
    themes = {t["id"] for t in c.get("/api/themes").json()}
    assert {"default", "exiled_heavy_knight"} <= themes
    assert c.get(f"/api/series/{sid}").json()["theme"] == "default"
    assert c.patch(f"/api/series/{sid}", json={"theme": "exiled_heavy_knight"}).json()["theme"] == "exiled_heavy_knight"
    assert c.get(f"/api/series/{sid}").json()["theme"] == "exiled_heavy_knight"
    assert c.patch(f"/api/series/{sid}", json={"theme": "nope"}).status_code == 400
    assert c.post("/api/series", json={"url": "http://x", "theme": "nope"}).status_code == 400
    c.patch(f"/api/series/{sid}", json={"theme": "default"})


def test_model_settings_validate_choices(client, monkeypatch, tmp_path):
    from app import comfy, settings

    c, _ = client
    monkeypatch.setattr(settings, "_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "_settings", dict(settings._settings))

    async def installed():
        return ["local.safetensors"]

    async def checkpoints():
        return ["draw.safetensors"]

    monkeypatch.setattr(comfy, "text_models", installed)
    monkeypatch.setattr(comfy, "image_models", checkpoints)
    assert c.put("/api/text-model", json={"text_model": "missing.safetensors"}).status_code == 400
    assert c.put("/api/text-model", json={"text_model": "local.safetensors"}).status_code == 200
    assert c.put("/api/claude-model", json={"model": "unlisted"}).status_code == 400
    assert c.put("/api/claude-model", json={"model": "sonnet"}).status_code == 200
    assert c.put("/api/claude-effort", json={"effort": "unlisted"}).status_code == 400
    assert c.put("/api/claude-effort", json={"effort": "high"}).json() == {"claude_effort": "high"}
    assert c.put("/api/claude-effort", json={"effort": "default"}).status_code == 200
    assert c.put("/api/image-model", json={"model": "absent.safetensors"}).status_code == 400
    assert c.put("/api/image-model", json={"model": "draw.safetensors"}).status_code == 200
    assert c.get("/api/status").json()["claude_model"] == "sonnet"
    assert c.get("/api/status").json()["claude_effort"] == "default"
    assert json.loads((tmp_path / "settings.json").read_text())["claude_effort"] == "default"
    assert c.get("/api/status").json()["image_model"] == "draw.safetensors"
    assert c.get("/api/text-models").json()["claude_models"] == ["opus", "sonnet", "haiku"]


def test_download_and_remove_only_catalog_models(client, monkeypatch):
    from app import model_downloads, settings

    c, _ = client
    model = model_downloads.CATALOG["qwen3.5-2b"]
    calls = []
    monkeypatch.setattr(model_downloads, "start", lambda name: calls.append(("start", name)))
    monkeypatch.setattr(model_downloads, "remove", lambda name: calls.append(("remove", name)))
    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": "claude"})
    assert c.post("/api/local-models/unknown/download").status_code == 404
    assert c.post("/api/local-models/qwen3.5-2b/download").status_code == 202
    assert c.delete("/api/local-models/unknown").status_code == 404
    settings._settings["text_model"] = model.filename
    assert c.delete("/api/local-models/qwen3.5-2b").status_code == 409
    settings._settings["text_model"] = "claude"
    assert c.delete("/api/local-models/qwen3.5-2b").status_code == 200
    assert calls == [("start", "qwen3.5-2b"), ("remove", "qwen3.5-2b")]


def test_removing_existing_comfy_model_requires_switching_first(client, monkeypatch, tmp_path):
    from app import comfy, settings

    c, _ = client
    monkeypatch.setattr(config, "COMFY_HOME", tmp_path)
    monkeypatch.setattr(settings, "_settings", {**settings._settings, "text_model": "my_model.safetensors"})
    model_dir = tmp_path / "models" / "text_encoders"
    model_dir.mkdir(parents=True)
    model = model_dir / "my_model.safetensors"
    model.write_bytes(b"model")

    async def installed():
        return [model.name]

    monkeypatch.setattr(comfy, "text_models", installed)
    assert c.post("/api/text-model/remove", json={"filename": model.name}).status_code == 409
    assert model.exists()
    settings._settings["text_model"] = "claude"
    assert c.post("/api/text-model/remove", json={"filename": "../my_model.safetensors"}).status_code == 400
    assert c.post("/api/text-model/remove", json={"filename": model.name}).status_code == 200
    assert not model.exists()


def _with_bible(sid):
    bible = {
        "style": {"description": "old style", "positive_prefix": "a", "negative": "b"},
        "characters": [{"id": "hero", "name": "Hero", "role": "main", "gender": "m",
                        "looks": [{"id": "hero_v1", "reason": "r", "appearance_tags": "x", "outfit_tags": "y"}]}],
        "locations": [],
    }
    with Session(engine) as session:
        series = session.get(Series, sid)
        series.bible = bible
        session.add(series)
        session.commit()
    return bible


def test_bible_edits_keep_versions_that_can_be_swapped_and_deleted(client):
    c, sid = client
    bible = _with_bible(sid)
    edited = json.loads(json.dumps(bible))
    edited["style"]["description"] = "new style"
    edited["characters"][0]["looks"][0]["appearance_tags"] = "z"
    assert c.put(f"/api/series/{sid}/bible", json=edited).status_code == 200
    history = c.get(f"/api/series/{sid}").json()["history"]
    assert set(history) == {"style", "look:hero_v1"}
    assert history["style"][0]["value"]["style"]["description"] == "old style"

    assert c.post(f"/api/series/{sid}/history/look:hero_v1/0/use").status_code == 200
    s = c.get(f"/api/series/{sid}").json()
    assert s["bible"]["characters"][0]["looks"][0]["appearance_tags"] == "x"
    assert s["history"]["look:hero_v1"][0]["value"]["appearance_tags"] == "z"

    assert c.delete(f"/api/series/{sid}/history/style/0").status_code == 200
    assert "style" not in c.get(f"/api/series/{sid}").json()["history"]
    assert c.delete(f"/api/series/{sid}/history/style/0").status_code == 404


def test_look_pictures_regenerate_into_versions(client):
    c, sid = client
    _with_bible(sid)
    face, body = pipeline.ref_paths(sid, "hero_v1")
    face.parent.mkdir(parents=True, exist_ok=True)
    face.write_bytes(b"old face")
    body.write_bytes(b"old body")

    assert c.post(f"/api/series/{sid}/looks/hero_v1/refs/draw?part=face").json()["ref_requests"] == ["hero_v1"]
    assert not face.exists() and body.exists()
    ref = c.get(f"/api/series/{sid}").json()["refs"]["hero_v1"]
    assert ref["face"]["url"] is None and len(ref["face"]["versions"]) == 1
    name = ref["face"]["versions"][0]["name"]

    face.write_bytes(b"new face")  # as if the worker drew it
    assert c.post(f"/api/series/{sid}/looks/hero_v1/refs/face/versions/{name}/use").status_code == 200
    assert face.read_bytes() == b"old face"
    assert (face.parent / "versions" / name).read_bytes() == b"new face"
    assert c.post(f"/api/series/{sid}/looks/hero_v1/refs/face/versions/body-1.png/use").status_code == 404
    assert c.delete(f"/api/series/{sid}/looks/hero_v1/refs/face/versions/{name}").status_code == 200
    assert c.get(f"/api/series/{sid}").json()["refs"]["hero_v1"]["face"]["versions"] == []


def test_panel_regenerate_and_swap_reletter_the_chapter(client):
    c, sid = client
    panel = config.chapter_dir(sid, 1) / "panels" / "000.png"
    assert c.post(f"/api/series/{sid}/chapters/1/panels/0/regenerate").status_code == 200
    ch = c.get(f"/api/series/{sid}/chapters/1").json()
    assert ch["status"] == "scripted" and ch["requested"]
    assert ch["panels"][0]["url"] is None
    name = ch["panels"][0]["versions"][0]["name"]

    panel.write_bytes(b"new")
    with Session(engine) as session:
        chapter = pipeline.get_chapter(session, sid, 1)
        chapter.status, chapter.requested = ChapterStatus.ready, False
        session.add(chapter)
        session.commit()
    assert c.post(f"/api/series/{sid}/chapters/1/panels/0/versions/{name}/use").status_code == 200
    ch = c.get(f"/api/series/{sid}/chapters/1").json()
    assert ch["status"] == "rendered" and ch["requested"]
    assert panel.read_bytes() == b"x"
    assert c.post(f"/api/series/{sid}/chapters/1/panels/5/regenerate").status_code == 404


def test_redraw_panels_of_a_place(client):
    c, sid = client
    bible = _with_bible(sid)
    bible["locations"] = [{"id": "camp", "name": "Camp", "tags": "outdoors", "lightings": [{"id": "night", "tags": "n"}]},
                          {"id": "road", "name": "Road", "tags": "outdoors", "lightings": [{"id": "day", "tags": "d"}]}]
    script = {"scenes": [{"id": "s1", "location": "camp", "lighting": "night"}, {"id": "s2", "location": "road", "lighting": "day"}],
              "panels": [{"scene": "s1", "cast": []}, {"scene": "s2", "cast": []}, {"scene": "s1", "cast": []}]}
    with Session(engine) as session:
        series = session.get(Series, sid)
        series.bible = bible
        ch = session.exec(__import__("sqlmodel").select(Chapter).where(Chapter.series_id == sid, Chapter.number == 1)).one()
        ch.script = script
        session.add(series)
        session.add(ch)
        session.commit()
    panels = config.chapter_dir(sid, 1) / "panels"
    for i in range(3):
        (panels / f"{i:03d}.png").write_bytes(b"x")
    assert c.post(f"/api/series/{sid}/locations/camp/lightings/night/redraw-panels").json() == {"redrawn": {"1": 2}}
    assert not (panels / "000.png").exists() and (panels / "001.png").exists() and not (panels / "002.png").exists()
    assert statuses(c, sid)[1] == "scripted"
    assert c.post(f"/api/series/{sid}/locations/camp/lightings/day/redraw-panels").status_code == 404
