import asyncio
from datetime import UTC, datetime, timedelta

from PIL import Image
from sqlmodel import Session, select

from app import claude_cli, scraper, worker
from app.db import engine, init_db
from app.models import Chapter, ChapterStatus, Progress, Series

BIBLE = {"title": "T", "style": {"description": "", "positive_prefix": "", "negative": ""},
         "characters": [], "locations": []}
SCRIPT = {"chapter_title": "c", "summary": "s", "panels": [],
          "bible_update": {"new_characters": [], "new_looks": [], "new_locations": []}}


def _run_claude_lane(monkeypatch, current: int) -> tuple[int, dict]:
    async def fake_fetch(url):
        n = int(url.rsplit("/", 1)[1])
        return scraper.ChapterPage(url=url, title=f"ch{n}", text="text", next_url=f"http://novel/{n + 1}")

    calls = []

    async def fake_ask(system, prompt, schema, model=None, effort="default"):
        calls.append(schema)
        return dict(BIBLE) if schema.get("required", [None])[0] == "title" else dict(SCRIPT)

    monkeypatch.setattr(scraper, "fetch", fake_fetch)
    monkeypatch.setattr(claude_cli, "ask_json", fake_ask)
    monkeypatch.setattr(worker, "FETCH_DELAY", 0)

    init_db()
    with Session(engine) as s:
        series = Series(title="W", start_url="http://novel/1")
        s.add(series)
        s.commit()
        s.refresh(series)
        s.add(Progress(series_id=series.id, chapter_number=current))
        s.commit()
        sid = series.id

    async def drive():
        for _ in range(200):
            with Session(engine) as s:
                if not await worker._claude_step(s, s.get(Series, sid)):
                    return

    asyncio.run(drive())
    with Session(engine) as s:
        rows = s.exec(select(Chapter).where(Chapter.series_id == sid)).all()
        fetched = max(c.number for c in rows if c.status != ChapterStatus.pending)
        scripted = sorted(c.number for c in rows if c.status == ChapterStatus.scripted)
    return fetched, {"scripted": scripted, "claude_calls": len(calls)}


def _small_window(monkeypatch):
    from app import settings

    monkeypatch.setitem(settings._settings, "bible_chapters", 3)
    monkeypatch.setitem(settings._settings, "script_ahead", 2)
    monkeypatch.setitem(settings._settings, "next_context_chapters", 3)


def test_window_from_chapter_1(monkeypatch):
    _small_window(monkeypatch)
    fetched, info = _run_claude_lane(monkeypatch, current=1)
    assert fetched == 6  # chapters 1..3 + 3 of following context
    assert info["scripted"] == [1, 2, 3]
    assert info["claude_calls"] == 4  # bible + 3 scripts


def test_window_moves_with_reading(monkeypatch):
    _small_window(monkeypatch)
    fetched, info = _run_claude_lane(monkeypatch, current=2)
    assert fetched == 7
    assert info["scripted"] == [1, 2, 3, 4]


def test_bible_chapters_are_fetched_even_past_the_window(monkeypatch):
    from app import settings

    monkeypatch.setitem(settings._settings, "bible_chapters", 10)
    fetched, info = _run_claude_lane(monkeypatch, current=1)
    assert fetched == 10
    assert info["scripted"] == [1, 2, 3]



def test_bible_waits_for_first_chapters(monkeypatch):
    from app import pipeline, settings

    init_db()
    monkeypatch.setitem(settings._settings, "bible_chapters", 3)
    with Session(engine) as session:
        s = Series(title="t", start_url="u")
        session.add(s)
        session.commit()
        for n in (1, 2):
            session.add(Chapter(series_id=s.id, number=n, url=f"u{n}", next_url=f"u{n + 1}",
                                status=ChapterStatus.fetched))
        session.commit()
        assert not pipeline.bible_context_ready(session, s.id)  # ch3 not known yet
        session.add(Chapter(series_id=s.id, number=3, url="u3"))
        session.commit()
        assert not pipeline.bible_context_ready(session, s.id)  # ch3 still pending
        ch3 = pipeline.get_chapter(session, s.id, 3)
        ch3.status = ChapterStatus.fetched
        session.add(Chapter(series_id=s.id, number=4, url="u4"))  # beyond the bible window
        session.commit()
        assert pipeline.bible_context_ready(session, s.id)
        assert [c.number for c in pipeline.bible_chapters(session, s.id)] == [1, 2, 3]


def test_local_model_json_is_parsed(monkeypatch):
    from app import comfy, llm, settings

    async def fake_generate(model, system, prompt, max_length=16384, temperature=0.4):
        assert "Use exactly this structure" in system
        return '```json\n{"title": "T", "style": {}, "characters": [], "locations": []}\n```'

    monkeypatch.setattr(comfy, "generate_text", fake_generate)
    monkeypatch.setitem(settings._settings, "text_model", "qwen35_4b.safetensors")
    out = asyncio.run(llm.ask_json("sys", "prompt", {"required": ["title", "style"]}))
    assert out["title"] == "T"


def test_claude_model_setting_is_used(monkeypatch):
    from app import llm, settings

    async def fake_ask(system, prompt, schema, model=None, effort="default"):
        assert model == "haiku"
        assert effort == "high"
        return {"title": "T"}

    monkeypatch.setattr(claude_cli, "ask_json", fake_ask)
    monkeypatch.setitem(settings._settings, "text_model", "claude")
    monkeypatch.setitem(settings._settings, "claude_model", "haiku")
    monkeypatch.setitem(settings._settings, "claude_effort", "high")
    assert asyncio.run(llm.ask_json("sys", "prompt", {}))["title"] == "T"


def test_starting_text_retries_bible_immediately(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "_PAUSED_FILE", tmp_path / "paused.json")
    monkeypatch.setitem(worker.paused, "claude", True)
    worker._backoff["bible:7"] = float("inf")
    worker.state["claude_error"] = "previous failure"
    try:
        asyncio.run(worker.set_paused("claude", False))
        assert not worker.paused["claude"]
        assert not worker._blocked("bible:7")
        assert worker.state["claude_error"] is None
    finally:
        worker._backoff.pop("bible:7", None)
        worker.paused["claude"] = False


def test_stopping_text_cancels_active_generation(monkeypatch, tmp_path):
    monkeypatch.setattr(worker, "_PAUSED_FILE", tmp_path / "paused.json")
    monkeypatch.setattr(worker, "_ticks", {})

    async def drive():
        started = asyncio.Event()

        async def generate():
            started.set()
            await asyncio.Future()

        tick = asyncio.create_task(generate())
        worker._ticks["claude"] = tick
        await started.wait()
        await worker.set_paused("claude", True)
        assert tick.cancelled()
        assert worker.paused["claude"]
        await worker.set_paused("claude", False)
        assert not worker.paused["claude"]

    asyncio.run(drive())


def test_chapter_settings_are_changeable(monkeypatch, tmp_path):
    from fastapi.testclient import TestClient

    from app import settings
    from app.main import app

    monkeypatch.setattr(settings, "_FILE", tmp_path / "settings.json")
    monkeypatch.setattr(settings, "_settings", {**settings._settings})
    monkeypatch.setitem(settings._settings, "draw_ahead", 1)
    draw_ahead = 1
    client = TestClient(app)
    assert client.put("/api/chapter-settings", json={"next_context_chapters": 11}).status_code == 400
    assert client.put("/api/chapter-settings", json={"bible_chapters": 0}).status_code == 400
    assert client.put("/api/chapter-settings", json={"nonsense": 1}).status_code == 400
    # an invalid value leaves the valid ones in the same request unapplied
    assert client.put("/api/chapter-settings", json={"draw_ahead": 2, "script_ahead": 99}).status_code == 400
    assert client.put("/api/chapter-settings", json={"next_context_chapters": 5}).status_code == 200
    status = client.get("/api/status").json()
    assert status["chapter_settings"]["next_context_chapters"] == 5
    assert status["chapter_settings"]["draw_ahead"] == draw_ahead
    assert status["chapter_limits"]["bible_chapters"] == [1, 20]


def test_manual_mode_only_scripts_requested_chapters(monkeypatch):
    from app import settings

    _small_window(monkeypatch)
    monkeypatch.setitem(settings._settings, "auto_generate", False)
    fetched, info = _run_claude_lane(monkeypatch, current=1)
    assert fetched == 3  # only the bible chapters
    assert info["scripted"] == []
    assert info["claude_calls"] == 1  # bible only

    with Session(engine) as s:
        sid = max(s.exec(select(Series.id)).all())
        ch = s.exec(select(Chapter).where(Chapter.series_id == sid, Chapter.number == 3)).one()
        ch.requested = True
        s.add(ch)
        s.commit()

    async def drive():
        for _ in range(50):
            with Session(engine) as s:
                if not await worker._claude_step(s, s.get(Series, sid)):
                    return

    asyncio.run(drive())
    with Session(engine) as s:
        rows = s.exec(select(Chapter).where(Chapter.series_id == sid)).all()
        assert sorted(c.number for c in rows if c.status == ChapterStatus.scripted) == [3]
        assert max(c.number for c in rows if c.status != ChapterStatus.pending) == 6  # + following context


def test_requested_chapter_is_scripted_outside_the_window(monkeypatch):
    from app import settings

    _small_window(monkeypatch)
    monkeypatch.setitem(settings._settings, "script_ahead", 0)
    monkeypatch.setitem(settings._settings, "bible_chapters", 1)
    _, info = _run_claude_lane(monkeypatch, current=1)
    assert info["scripted"] == [1]
    with Session(engine) as s:
        sid = max(s.exec(select(Series.id)).all())
        s.add(Chapter(series_id=sid, number=99, url="x", requested=True, status=ChapterStatus.fetched,
                      text="t"))
        s.commit()
        assert worker._requested(s, sid) == [99]


def test_requested_pictures_are_drawn_without_any_chapter(monkeypatch):
    from app import comfy, pipeline, settings

    monkeypatch.setitem(settings._settings, "auto_generate", False)
    drawn = []

    async def fake_render(job, out):
        drawn.append(out.name)
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height)).save(out)
        return out

    async def has_node(name):
        return True

    async def models(folder):
        return []

    monkeypatch.setattr(comfy, "render", fake_render)
    monkeypatch.setattr(comfy, "has_node", has_node)
    monkeypatch.setattr(comfy, "models", models)
    look = {"id": "hero_v1", "reason": "", "appearance_tags": "boy", "outfit_tags": "robe"}
    bible = {**BIBLE, "characters": [{"id": "hero", "name": "Hero", "role": "main", "gender": "male",
                                      "looks": [look]}]}
    init_db()
    with Session(engine) as s:
        series = Series(title="R", start_url="http://novel/1", bible=bible, ref_requests=["hero_v1", "gone"])
        s.add(series)
        s.commit()
        sid = series.id

    async def drive():
        steps = 0
        while steps < 10:
            with Session(engine) as s:
                if not await worker._gpu_step(s, s.get(Series, sid)):
                    return steps
            steps += 1

    assert asyncio.run(drive()) == 2
    assert drawn == ["body.png", "face.png"]
    assert all(p.exists() for p in pipeline.ref_paths(sid, "hero_v1"))
    with Session(engine) as s:
        assert s.get(Series, sid).ref_requests == []


def test_glossary_pictures_wait_until_nothing_else_is_drawn(monkeypatch):
    """Entry pictures no chapter needs are drawn only when the GPU is idle, for the series read last."""
    from app import comfy, pipeline

    drawn = []

    async def fake_render(job, out):
        drawn.append(out.stem)
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8)).save(out)

    async def has_node(name):
        return True

    monkeypatch.setattr(comfy, "render", fake_render)
    monkeypatch.setattr(comfy, "has_node", has_node)
    init_db()
    bible = {**BIBLE, "items": [{"id": "ring", "name": "Ring", "tags": "ring"}]}
    with Session(engine) as s:
        series = Series(title="G", start_url="http://novel/1", bible=bible)
        s.add(series)
        s.commit()
        s.refresh(series)
        s.add(Progress(series_id=series.id, chapter_number=1, updated_at=datetime.now(UTC) + timedelta(days=1)))
        s.commit()
        sid = series.id
        assert asyncio.run(worker._gpu_step(s, series)) is False  # no chapter, no requests
        assert asyncio.run(worker._gpu_backfill(s)) is True and drawn == ["ring"]
        assert pipeline.entry_path(sid, "items", "ring").exists()
        assert asyncio.run(worker._gpu_backfill(s)) is False
