import asyncio
import logging
import shutil
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path

import httpx
from fastapi import Depends, FastAPI, HTTPException
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from sqlmodel import Session, select

from . import bible as bible_mod
from . import comfy, config, model_downloads, ollama, pipeline, settings, themes, versions, worker
from .db import get_session, init_db
from .models import Chapter, ChapterStatus, Progress, Series

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s")


@asynccontextmanager
async def lifespan(app: FastAPI):
    init_db()
    task = asyncio.create_task(worker.run())
    yield
    task.cancel()


app = FastAPI(title="Manhwa Your Book", lifespan=lifespan)


@app.middleware("http")
async def no_stale_html(request, call_next):
    """index.html and API responses must never be cached, or a new frontend build
    won't show up; hashed /assets/* files can be cached forever."""
    response = await call_next(request)
    if not request.url.path.startswith(("/assets/", "/media/")):
        response.headers["Cache-Control"] = "no-cache"
    return response


class NewSeries(BaseModel):
    url: str
    description: str = ""  # empty: scraped from the novel's page
    theme: str = themes.DEFAULT


class SeriesPatch(BaseModel):
    title: str | None = None
    theme: str | None = None  # applies to panels and location sheets drawn from now on


class ProgressIn(BaseModel):
    chapter_number: int
    scroll: float = 0.0


def _series_or_404(session: Session, series_id: int) -> Series:
    series = session.get(Series, series_id)
    if not series:
        raise HTTPException(404, "series not found")
    return series


def _chapter_or_404(session: Session, series_id: int, number: int) -> Chapter:
    ch = session.exec(
        select(Chapter).where(Chapter.series_id == series_id, Chapter.number == number)
    ).first()
    if not ch:
        raise HTTPException(404, "chapter not found")
    return ch


def _progress(session: Session, series_id: int) -> Progress:
    return session.get(Progress, series_id) or Progress(series_id=series_id)


@app.get("/api/status")
async def status():
    return {
        "worker": worker.state,
        "progress": comfy.progress,
        "ollama_live": ollama.live_output,
        "ollama_last": ollama.last_response,
        "paused": worker.paused,
        "text_model": settings.get("text_model"),
        "claude_model": settings.get("claude_model"),
        "claude_effort": settings.get("claude_effort"),
        "image_model": settings.get("image_model"),
        "design_model": settings.get("design_model"),
        "chapter_settings": {k: settings.get(k) for k in settings.CHAPTER_LIMITS},
        "chapter_limits": settings.CHAPTER_LIMITS,
        "auto_generate": settings.get("auto_generate"),
    }


@app.put("/api/worker/{lane}")
async def set_lane(lane: str, running: bool):
    """Start or stop a lane: claude (fetch + scripts) or gpu (ComfyUI drawing)."""
    if lane not in worker.LANES:
        raise HTTPException(404, f"lane must be one of {worker.LANES}")
    await worker.set_paused(lane, not running)
    return {"paused": worker.paused}


@app.get("/api/text-models")
async def text_models():
    """Claude CLI plus the LLM files in ComfyUI's models/text_encoders (if ComfyUI is up)."""
    try:
        local = await comfy.text_models()
    except Exception:
        local = []
    return {"selected": settings.get("text_model"), "options": [settings.CLAUDE, *local],
            "claude_models": settings.CLAUDE_MODELS}


class TextModelIn(BaseModel):
    text_model: str


@app.put("/api/text-model")
async def set_text_model(body: TextModelIn):
    if body.text_model.startswith(settings.OLLAMA_PREFIX):
        name = body.text_model[len(settings.OLLAMA_PREFIX):]
        try:
            installed = await ollama.models()
        except httpx.HTTPError as e:
            raise HTTPException(503, f"Ollama model list unavailable: {e}") from e
        if name not in installed:
            raise HTTPException(400, "model is not installed in Ollama")
    elif body.text_model != settings.CLAUDE:
        try:
            local = await comfy.text_models()
        except httpx.HTTPError as e:
            raise HTTPException(503, f"ComfyUI model list unavailable: {e}") from e
        if body.text_model not in local:
            raise HTTPException(400, "model is not installed in ComfyUI")
    settings.set("text_model", body.text_model)
    worker.retry_text()
    return {"text_model": body.text_model}


@app.get("/api/ollama/models")
async def ollama_models():
    try:
        return await ollama.catalog()
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Ollama model list unavailable: {e}") from e


@app.post("/api/ollama/models/{name:path}/download", status_code=202)
async def download_ollama_model(name: str):
    if name not in ollama.CATALOG:
        raise HTTPException(404, "model is not in the supported catalog")
    try:
        installed = await ollama.models()
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Ollama is unavailable: {e}") from e
    if ollama.installed_name(name, installed):
        raise HTTPException(409, "model is already installed in Ollama")
    try:
        ollama.start_pull(name)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.delete("/api/ollama/models/{name:path}")
async def delete_ollama_model(name: str):
    if settings.get("text_model") == f"{settings.OLLAMA_PREFIX}{name}":
        raise HTTPException(409, "model is the selected text model; choose another one first")
    if (task := ollama._tasks.get(name)) and not task.done():
        raise HTTPException(409, "model is still downloading")
    if (ollama.live_output or {}).get("model") == name:
        raise HTTPException(409, "model is generating text right now")
    try:
        installed = await ollama.models()
        if name not in installed:
            raise HTTPException(404, "model is not installed in Ollama")
        await ollama.delete(name)
    except httpx.HTTPError as e:
        raise HTTPException(503, f"Ollama is unavailable: {e}") from e
    return {"ok": True}


class ClaudeModelIn(BaseModel):
    model: str


@app.put("/api/claude-model")
def set_claude_model(body: ClaudeModelIn):
    if body.model not in settings.CLAUDE_MODELS:
        raise HTTPException(400, f"Claude model must be one of {settings.CLAUDE_MODELS}")
    settings.set("claude_model", body.model)
    worker.retry_text()
    return {"claude_model": body.model}


class ClaudeEffortIn(BaseModel):
    effort: str


@app.put("/api/claude-effort")
def set_claude_effort(body: ClaudeEffortIn):
    if body.effort not in settings.CLAUDE_EFFORTS:
        raise HTTPException(400, f"Claude effort must be one of {settings.CLAUDE_EFFORTS}")
    settings.set("claude_effort", body.effort)
    worker.retry_text()
    return {"claude_effort": body.effort}


@app.put("/api/chapter-settings")
def set_chapter_settings(body: dict[str, int]):
    """Change any of the chapter settings (how much is read, fetched, scripted and drawn)."""
    for key, value in body.items():
        if key not in settings.CHAPTER_LIMITS:
            raise HTTPException(400, f"unknown chapter setting {key!r}")
        low, high = settings.CHAPTER_LIMITS[key]
        if not low <= value <= high:
            raise HTTPException(400, f"{key} must be {low}-{high}")
    for key, value in body.items():
        settings.set(key, value)
    worker.wake.set()
    return {k: settings.get(k) for k in settings.CHAPTER_LIMITS}


class AutoGenerateIn(BaseModel):
    enabled: bool


@app.put("/api/auto-generate")
def set_auto_generate(body: AutoGenerateIn):
    """Off: only chapters requested from the UI are scripted and drawn."""
    settings.set("auto_generate", body.enabled)
    worker.wake.set()
    return {"auto_generate": body.enabled}


class ImageModelIn(BaseModel):
    model: str


@app.get("/api/image-models")
async def image_models():
    return {"options": await comfy.image_models()}


@app.put("/api/image-model")
async def set_image_model(body: ImageModelIn):
    try:
        installed = await comfy.image_models()
    except httpx.HTTPError as e:
        raise HTTPException(503, f"ComfyUI checkpoint list unavailable: {e}") from e
    if body.model not in installed:
        raise HTTPException(400, "checkpoint is not installed in ComfyUI")
    settings.set("image_model", body.model)
    worker.wake.set()
    return {"image_model": body.model}


@app.get("/api/design-models")
async def design_models():
    """Models for places and things: "auto", "" (the drawing checkpoint), or an installed one."""
    installed = await comfy.design_models()
    auto = {}
    if installed:
        with settings.override("design_model", settings.AUTO):
            auto = {"places": (await comfy.design_model(place=True)).unet, "things": (await comfy.design_model()).unet}
    return {"options": list(installed), "auto": auto}


@app.put("/api/design-model")
async def set_design_model(body: ImageModelIn):
    if body.model not in (settings.AUTO, ""):
        try:
            installed = await comfy.design_models()
        except httpx.HTTPError as e:
            raise HTTPException(503, f"ComfyUI model list unavailable: {e}") from e
        if body.model not in installed:
            raise HTTPException(400, "model is not installed in ComfyUI")
    settings.set("design_model", body.model)
    worker.wake.set()
    return {"design_model": body.model}


@app.get("/api/local-models")
def local_models():
    return model_downloads.list_models()


def _check_model_removal(filename: str) -> None:
    if settings.get("text_model") == filename:
        raise HTTPException(409, "Select another text generator before removing this model")
    if worker.state["claude"] is not None:
        raise HTTPException(409, "Stop text generation before removing a model")


@app.post("/api/local-models/{model_id}/download", status_code=202)
async def download_local_model(model_id: str):
    if model_id not in model_downloads.CATALOG:
        raise HTTPException(404, "model is not in the supported catalog")
    try:
        model_downloads.start(model_id)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


@app.delete("/api/local-models/{model_id}")
def remove_local_model(model_id: str):
    if model_id not in model_downloads.CATALOG:
        raise HTTPException(404, "model is not in the supported catalog")
    model = model_downloads.CATALOG[model_id]
    _check_model_removal(model.filename)
    try:
        model_downloads.remove(model_id)
    except ValueError as e:
        raise HTTPException(409, str(e)) from e
    return {"ok": True}


class RemoveTextModelIn(BaseModel):
    filename: str


@app.post("/api/text-model/remove")
async def remove_installed_text_model(body: RemoveTextModelIn):
    filename = body.filename
    if Path(filename).name != filename or not filename.endswith(".safetensors"):
        raise HTTPException(400, "Only top-level ComfyUI safetensors text models can be removed")
    root = config.COMFY_HOME / "models" / "text_encoders"
    path = root / filename
    if path.is_symlink() or not path.is_file() or path.resolve().parent != root.resolve():
        raise HTTPException(404, "local model file not found")
    try:
        installed = await comfy.text_models()
    except httpx.HTTPError as e:
        raise HTTPException(503, f"ComfyUI model list unavailable: {e}") from e
    if filename not in installed:
        raise HTTPException(404, "model is not listed by ComfyUI")
    _check_model_removal(filename)
    if filename in (model.filename for model in model_downloads.CATALOG.values()):
        try:
            model_id = next(model.id for model in model_downloads.CATALOG.values() if model.filename == filename)
            model_downloads.remove(model_id)
        except ValueError as e:
            raise HTTPException(409, str(e)) from e
    else:
        path.unlink()
    return {"ok": True}


@app.get("/api/themes")
def list_themes():
    return [{"id": key, "name": t.name, "description": t.description} for key, t in themes.THEMES.items()]


@app.get("/api/series")
def list_series(session: Session = Depends(get_session)):
    out = []
    for s in session.exec(select(Series).order_by(Series.created_at.desc())).all():
        p = _progress(session, s.id)
        out.append({"id": s.id, "title": s.title, "chapter": p.chapter_number, "has_bible": s.bible is not None})
    return out


@app.post("/api/series")
async def add_series(body: NewSeries, session: Session = Depends(get_session)):
    if body.theme not in themes.THEMES:
        raise HTTPException(400, f"unknown theme {body.theme!r}")
    series = await pipeline.create_series(session, body.url, body.description.strip(), body.theme)
    if not session.get(Progress, series.id):
        session.add(Progress(series_id=series.id))
        session.commit()
    worker.wake.set()
    return {"id": series.id, "title": series.title}


@app.get("/api/series/{series_id}")
def get_series(series_id: int, session: Session = Depends(get_session)):
    series = _series_or_404(session, series_id)
    chapters = session.exec(
        select(Chapter).where(Chapter.series_id == series_id).order_by(Chapter.number)
    ).all()
    refs = {}
    for lid in bible_mod.looks(series.bible or {}):
        face, body = pipeline.ref_paths(series_id, lid)
        refs[lid] = {"face": _image(series_id, face), "body": _image(series_id, body)}
    sets = {key: _image(series_id, pipeline.set_path(series_id, key)) for key in bible_mod.sets(series.bible or {})}
    entries = {eid: _image(series_id, pipeline.entry_path(series_id, category, eid))
               for eid, (category, _) in bible_mod.entries(series.bible or {}).items()}
    return {
        "id": series.id,
        "title": series.title,
        "start_url": series.start_url,
        "description": series.description,
        "theme": series.theme,
        "bible_chapters": settings.get("bible_chapters"),
        "text_model": settings.get("text_model"),
        "bible": series.bible,
        "look_requests": series.look_requests or [],
        "ref_requests": series.ref_requests or [],
        "refs": refs,
        "set_requests": series.set_requests or [],
        "sets": sets,
        "entry_requests": series.entry_requests or [],
        "entries": entries,
        "history": series.bible_history or {},
        "progress": _progress(session, series_id).model_dump(),
        "chapters": [
            {"number": c.number, "title": c.title, "status": c.status, "error": c.error,
             "requested": c.requested}
            for c in chapters
        ],
    }


@app.patch("/api/series/{series_id}")
def patch_series(series_id: int, body: SeriesPatch, session: Session = Depends(get_session)):
    series = _series_or_404(session, series_id)
    if body.title is not None:
        title = body.title.strip()
        if not title:
            raise HTTPException(400, "title must not be empty")
        series.title = title
    if body.theme is not None:
        if body.theme not in themes.THEMES:
            raise HTTPException(400, f"unknown theme {body.theme!r}")
        series.theme = body.theme
    session.add(series)
    session.commit()
    return {"id": series.id, "title": series.title, "theme": series.theme}


@app.put("/api/series/{series_id}/bible")
def put_bible(series_id: int, bible: dict, session: Session = Depends(get_session)):
    series = _series_or_404(session, series_id)
    series.bible_history = versions.record(series.bible_history, series.bible, bible)
    added = [eid for eid in bible_mod.entries(bible) if eid not in bible_mod.entries(series.bible or {})]
    series.bible = bible
    session.add(series)
    session.commit()
    if added:  # entries added by hand get their picture like generated ones
        _request_entries(session, series, added)
    return {"ok": True}


@app.post("/api/series/{series_id}/history/{key}/{index}/use")
def use_bible_version(series_id: int, key: str, index: int, session: Session = Depends(get_session)):
    """Swap a bible item (style, character or look description) with an earlier version."""
    series = _series_or_404(session, series_id)
    try:
        series.bible, series.bible_history = versions.restore(series.bible or {}, series.bible_history or {}, key, index)
    except KeyError as e:
        raise HTTPException(404, "version not found") from e
    session.add(series)
    session.commit()
    return {"ok": True}


@app.delete("/api/series/{series_id}/history/{key}/{index}")
def delete_bible_version(series_id: int, key: str, index: int, session: Session = Depends(get_session)):
    series = _series_or_404(session, series_id)
    try:
        series.bible_history = versions.forget(series.bible_history or {}, key, index)
    except KeyError as e:
        raise HTTPException(404, "version not found") from e
    session.add(series)
    session.commit()
    return {"ok": True}


@app.post("/api/series/{series_id}/bible/regenerate")
async def regenerate_bible(series_id: int, session: Session = Depends(get_session)):
    """Rebuild the bible; scripts and art derived from it must be regenerated too."""
    series = _series_or_404(session, series_id)
    chapter_ids = []
    async with worker.suspend_running():
        for ch in session.exec(select(Chapter).where(Chapter.series_id == series_id)).all():
            if ch.script is not None:
                chapter_ids.append(ch.id)
                ch.script, ch.strips, ch.status, ch.error = None, None, ChapterStatus.fetched, None
                session.add(ch)
                shutil.rmtree(config.chapter_dir(series_id, ch.number), ignore_errors=True)
        # Keep the old character pictures as earlier versions (looks usually keep their ids).
        for lid in bible_mod.looks(series.bible or {}):
            for ref in pipeline.ref_paths(series_id, lid):
                versions.archive(ref)
        for key in bible_mod.sets(series.bible or {}):
            versions.archive(pipeline.set_path(series_id, key))
        for eid, (category, _) in bible_mod.entries(series.bible or {}).items():
            versions.archive(pipeline.entry_path(series_id, category, eid))
        series.bible_history = versions.record(series.bible_history, series.bible, None)
        series.bible, series.look_requests, series.ref_requests, series.set_requests = None, None, None, None
        series.entry_requests = None
        session.add(series)
        session.commit()
    worker.retry_bible(series_id, chapter_ids)
    return {"ok": True}


@app.post("/api/series/{series_id}/looks/{look_id}/regenerate")
def regenerate_look(series_id: int, look_id: str, session: Session = Depends(get_session)):
    """Queue a redesign of one look from the chapter where it was first described."""
    series = _series_or_404(session, series_id)
    if look_id not in bible_mod.looks(series.bible or {}):
        raise HTTPException(404, "look not found")
    if look_id not in (series.look_requests or []):
        series.look_requests = [*(series.look_requests or []), look_id]
        session.add(series)
        session.commit()
    worker.retry_look(series_id, look_id)
    return {"look_requests": series.look_requests}


# The face sheet is painted from the body sheet, so a new body needs a new face too.
REF_PARTS = {"face": ("face",), "body": ("body", "face"), "all": ("face", "body")}


def _media_url(series_id: int, path: Path) -> str:
    rel = path.relative_to(config.series_dir(series_id)).as_posix()
    return f"/media/{series_id}/{rel}?{path.stat().st_mtime_ns}"


def _image(series_id: int, path: Path) -> dict:
    """Current image (url or None) and its earlier versions, newest first."""
    return {
        "url": _media_url(series_id, path) if path.exists() else None,
        "versions": [{"name": v.name, "url": _media_url(series_id, v)} for v in versions.list_versions(path)],
    }


def _ref_path(series: Series, look_id: str, part: str) -> Path:
    if look_id not in bible_mod.looks(series.bible or {}):
        raise HTTPException(404, "look not found")
    if part not in ("face", "body"):
        raise HTTPException(400, "part must be face or body")
    face, body = pipeline.ref_paths(series.id, look_id)
    return face if part == "face" else body


def _request_refs(session: Session, series: Series, look_ids: list[str]) -> None:
    series.ref_requests = [*(series.ref_requests or []), *(l for l in look_ids if l not in (series.ref_requests or []))]
    session.add(series)
    session.commit()
    worker._backoff.pop(f"refs:{series.id}", None)
    worker.wake.set()


@app.post("/api/series/{series_id}/refs/draw")
def draw_refs(series_id: int, redraw: bool = False, session: Session = Depends(get_session)):
    """Draw every missing entry picture, character and location sheet now; redraw=true first keeps
    the current ones as versions."""
    series = _series_or_404(session, series_id)
    lids = list(bible_mod.looks(series.bible or {}))
    keys = list(bible_mod.sets(series.bible or {}))
    known_entries = bible_mod.entries(series.bible or {})
    if redraw:
        for eid, (category, _) in known_entries.items():
            versions.archive(pipeline.entry_path(series_id, category, eid))
        for lid in lids:
            for ref in pipeline.ref_paths(series_id, lid):
                versions.archive(ref)
        for key in keys:
            versions.archive(pipeline.set_path(series_id, key))
    _request_entries(session, series, list(known_entries))
    _request_refs(session, series, lids)
    _request_sets(session, series, keys)
    return {"entry_requests": series.entry_requests, "ref_requests": series.ref_requests,
            "set_requests": series.set_requests}


def _entry_path(series: Series, entry_id: str) -> Path:
    if entry_id not in (known := bible_mod.entries(series.bible or {})):
        raise HTTPException(404, "entry not found")
    return pipeline.entry_path(series.id, known[entry_id][0], entry_id)


def _request_entries(session: Session, series: Series, ids: list[str]) -> None:
    series.entry_requests = [*(series.entry_requests or []),
                             *(e for e in ids if e not in (series.entry_requests or []))]
    session.add(series)
    session.commit()
    worker._backoff.pop(f"entries:{series.id}", None)
    worker.wake.set()


@app.post("/api/series/{series_id}/entries/{entry_id}/draw")
def draw_entry(series_id: int, entry_id: str, redraw: bool = True, session: Session = Depends(get_session)):
    """Draw an entry's picture; redraw=true keeps the current image as a version first."""
    series = _series_or_404(session, series_id)
    path = _entry_path(series, entry_id)
    if redraw:
        versions.archive(path)
    _request_entries(session, series, [entry_id])
    return {"entry_requests": series.entry_requests}


@app.post("/api/series/{series_id}/entries/{entry_id}/versions/{name}/use")
def use_entry_version(series_id: int, entry_id: str, name: str, session: Session = Depends(get_session)):
    _version_op(versions.swap, _entry_path(_series_or_404(session, series_id), entry_id), name)
    return {"ok": True}


@app.delete("/api/series/{series_id}/entries/{entry_id}/versions/{name}")
def delete_entry_version(series_id: int, entry_id: str, name: str, session: Session = Depends(get_session)):
    _version_op(versions.delete, _entry_path(_series_or_404(session, series_id), entry_id), name)
    return {"ok": True}


def _set_path(series: Series, location_id: str, lighting_id: str) -> tuple[str, Path]:
    key = bible_mod.set_key(location_id, lighting_id)
    if key not in bible_mod.sets(series.bible or {}):
        raise HTTPException(404, "location lighting not found")
    return key, pipeline.set_path(series.id, key)


@app.post("/api/series/{series_id}/locations/{location_id}/lightings/{lighting_id}/redraw-panels")
def redraw_set_panels(series_id: int, location_id: str, lighting_id: str, session: Session = Depends(get_session)):
    """Draw again every drawn panel set in this place and light (after its sheet changed); the
    current panels are kept as versions."""
    series = _series_or_404(session, series_id)
    key, _ = _set_path(series, location_id, lighting_id)
    redrawn = {}
    for ch in session.exec(select(Chapter).where(Chapter.series_id == series_id)).all():
        if not ch.script:
            continue
        here = [i for i, p in enumerate(ch.script["panels"])
                if (place := bible_mod.panel_place(series.bible, ch.script, p))[0] and place[1]
                and bible_mod.set_key(place[0]["id"], place[1]["id"]) == key and pipeline.panel_path(ch, i).exists()]
        for i in here:
            versions.archive(pipeline.panel_path(ch, i))
            pipeline.layout_path(ch, i).unlink(missing_ok=True)
        if here:
            _needs_reletter(session, ch, ChapterStatus.scripted)
            redrawn[ch.number] = len(here)
    return {"redrawn": redrawn}


def _request_sets(session: Session, series: Series, keys: list[str]) -> None:
    series.set_requests = [*(series.set_requests or []), *(k for k in keys if k not in (series.set_requests or []))]
    session.add(series)
    session.commit()
    worker._backoff.pop(f"sets:{series.id}", None)
    worker.wake.set()


@app.post("/api/series/{series_id}/locations/{location_id}/lightings/{lighting_id}/draw")
def draw_set(series_id: int, location_id: str, lighting_id: str, redraw: bool = True,
             session: Session = Depends(get_session)):
    """Draw a location sheet; redraw=true keeps the current image as a version first."""
    series = _series_or_404(session, series_id)
    key, path = _set_path(series, location_id, lighting_id)
    if redraw:
        versions.archive(path)
    _request_sets(session, series, [key])
    return {"set_requests": series.set_requests}


@app.post("/api/series/{series_id}/locations/{location_id}/lightings/{lighting_id}/versions/{name}/use")
def use_set_version(series_id: int, location_id: str, lighting_id: str, name: str,
                    session: Session = Depends(get_session)):
    _, path = _set_path(_series_or_404(session, series_id), location_id, lighting_id)
    _version_op(versions.swap, path, name)
    return {"ok": True}


@app.delete("/api/series/{series_id}/locations/{location_id}/lightings/{lighting_id}/versions/{name}")
def delete_set_version(series_id: int, location_id: str, lighting_id: str, name: str,
                       session: Session = Depends(get_session)):
    _, path = _set_path(_series_or_404(session, series_id), location_id, lighting_id)
    _version_op(versions.delete, path, name)
    return {"ok": True}


@app.post("/api/series/{series_id}/looks/{look_id}/refs/draw")
def draw_look_refs(series_id: int, look_id: str, part: str = "all", redraw: bool = True,
                   session: Session = Depends(get_session)):
    """Draw a look's face and/or body; redraw=true keeps the current image as a version first."""
    series = _series_or_404(session, series_id)
    if part not in REF_PARTS:
        raise HTTPException(400, "part must be all, face or body")
    if redraw:
        for p in REF_PARTS[part]:
            versions.archive(_ref_path(series, look_id, p))
    else:
        _ref_path(series, look_id, "face")  # 404 for unknown looks
    _request_refs(session, series, [look_id])
    return {"ref_requests": series.ref_requests}


@app.post("/api/series/{series_id}/looks/{look_id}/refs/{part}/versions/{name}/use")
def use_ref_version(series_id: int, look_id: str, part: str, name: str, session: Session = Depends(get_session)):
    path = _ref_path(_series_or_404(session, series_id), look_id, part)
    _version_op(versions.swap, path, name)
    return {"ok": True}


@app.delete("/api/series/{series_id}/looks/{look_id}/refs/{part}/versions/{name}")
def delete_ref_version(series_id: int, look_id: str, part: str, name: str, session: Session = Depends(get_session)):
    path = _ref_path(_series_or_404(session, series_id), look_id, part)
    _version_op(versions.delete, path, name)
    return {"ok": True}


def _version_op(op, path: Path, name: str) -> None:
    try:
        op(path, name)
    except (ValueError, FileNotFoundError) as e:
        raise HTTPException(404, "version not found") from e


def _panel(session: Session, series_id: int, number: int, index: int) -> tuple[Chapter, Path]:
    ch = _chapter_or_404(session, series_id, number)
    if not ch.script or not 0 <= index < len(ch.script["panels"]):
        raise HTTPException(404, "panel not found")
    return ch, pipeline.panel_path(ch, index)


def _needs_reletter(session: Session, ch: Chapter, status: ChapterStatus) -> None:
    """Send a chapter back to `status` (if it got further) and finish it even outside the window."""
    order = list(ChapterStatus)
    if order.index(ch.status) > order.index(status) and ch.status != ChapterStatus.failed:
        ch.status = status
    ch.requested, ch.error = True, None
    session.add(ch)
    session.commit()
    worker._backoff.pop(f"gpu:{ch.id}", None)
    worker.wake.set()


@app.post("/api/series/{series_id}/chapters/{number}/panels/{index}/regenerate")
def regenerate_panel(series_id: int, number: int, index: int, session: Session = Depends(get_session)):
    """Draw one panel again; the current one is kept as a version."""
    ch, path = _panel(session, series_id, number, index)
    versions.archive(path)
    pipeline.layout_path(ch, index).unlink(missing_ok=True)  # a new layout too
    _needs_reletter(session, ch, ChapterStatus.scripted)
    return {"ok": True}


@app.post("/api/series/{series_id}/chapters/{number}/panels/{index}/versions/{name}/use")
def use_panel_version(series_id: int, number: int, index: int, name: str, session: Session = Depends(get_session)):
    ch, path = _panel(session, series_id, number, index)
    _version_op(versions.swap, path, name)
    if ch.status == ChapterStatus.ready:
        _needs_reletter(session, ch, ChapterStatus.rendered)
    return {"ok": True}


@app.delete("/api/series/{series_id}/chapters/{number}/panels/{index}/versions/{name}")
def delete_panel_version(series_id: int, number: int, index: int, name: str, session: Session = Depends(get_session)):
    _, path = _panel(session, series_id, number, index)
    _version_op(versions.delete, path, name)
    return {"ok": True}


@app.get("/api/series/{series_id}/chapters/{number}")
def get_chapter(series_id: int, number: int, session: Session = Depends(get_session)):
    ch = _chapter_or_404(session, series_id, number)
    return {
        "number": ch.number,
        "title": ch.title,
        "status": ch.status,
        "error": ch.error,
        "script": ch.script,
        "strips": [f"/media/{series_id}/ch{number:04d}/{s}" for s in ch.strips or []],
        # Raw drawn panels (no speech bubbles yet), also while the chapter is still being drawn.
        # One entry per script panel (url None until drawn) with its earlier versions.
        "panels": [_image(series_id, pipeline.panel_path(ch, i))
                   for i in range(len(ch.script["panels"]) if ch.script else 0)],
        "has_next": bool(ch.next_url),
        "requested": ch.requested,
        "text": ch.text,
    }


@app.put("/api/series/{series_id}/progress")
def put_progress(series_id: int, body: ProgressIn, session: Session = Depends(get_session)):
    _series_or_404(session, series_id)
    p = _progress(session, series_id)
    moved = p.chapter_number != body.chapter_number
    p.chapter_number, p.scroll, p.updated_at = body.chapter_number, body.scroll, datetime.now(UTC)
    session.add(p)
    session.commit()
    if moved:
        worker.wake.set()
    return {"ok": True}


CHAPTER_ACTIONS = ("delete", "rescript", "redraw", "reletter", "generate")


def _apply_action(session: Session, ch: Chapter, action: str) -> str:
    """Reset one chapter. Returns what happened (for the UI)."""
    d = config.chapter_dir(ch.series_id, ch.number)
    if action == "delete":
        # The worker re-fetches it (from the previous chapter's link) if it's in the window.
        shutil.rmtree(d, ignore_errors=True)
        session.delete(ch)
        return "deleted"
    if action == "generate":
        if ch.status == ChapterStatus.ready:
            return "skipped (already ready)"
    elif action == "rescript":
        if ch.status == ChapterStatus.pending:
            return "skipped (not fetched)"
        shutil.rmtree(d, ignore_errors=True)
        ch.status, ch.script, ch.strips = ChapterStatus.fetched, None, None
    elif action == "redraw":
        if not ch.script:
            return "skipped (no script)"
        # Current panels become earlier versions; lettered strips are rebuilt.
        for i in range(len(ch.script["panels"])):
            versions.archive(pipeline.panel_path(ch, i))
        for f in d.glob("*"):
            if f.is_file():
                f.unlink()
        shutil.rmtree(d / "layouts", ignore_errors=True)
        ch.status, ch.strips = ChapterStatus.scripted, None
    elif action == "reletter":
        if ch.status not in (ChapterStatus.rendered, ChapterStatus.ready):
            return "skipped (not drawn)"
        ch.status = ChapterStatus.rendered
    ch.error = None
    ch.requested = True  # finish it even outside the reading window
    session.add(ch)
    return action


class ChapterActionIn(BaseModel):
    numbers: list[int]
    action: str


@app.post("/api/series/{series_id}/chapters/actions")
def chapter_actions(series_id: int, body: ChapterActionIn, session: Session = Depends(get_session)):
    """Bulk: delete (remove everything), rescript (new Claude script + redraw),
    redraw (new panels from the same script), reletter (redo bubbles only),
    generate (script + draw now, needed when automatic generation is off)."""
    if body.action not in CHAPTER_ACTIONS:
        raise HTTPException(400, f"action must be one of {CHAPTER_ACTIONS}")
    _series_or_404(session, series_id)
    results = {}
    for n in sorted(set(body.numbers)):
        ch = pipeline.get_chapter(session, series_id, n)
        results[n] = _apply_action(session, ch, body.action) if ch else "not found"
    session.commit()
    worker.wake.set()
    return {"results": results}


@app.post("/api/series/{series_id}/chapters/{number}/regenerate")
def regenerate(series_id: int, number: int, step: str = "redraw", session: Session = Depends(get_session)):
    """Single-chapter shortcut for the reader: step = rescript | redraw | reletter."""
    if step not in CHAPTER_ACTIONS[1:]:
        raise HTTPException(400, "step must be rescript, redraw, reletter or generate")
    result = _apply_action(session, _chapter_or_404(session, series_id, number), step)
    session.commit()
    worker.wake.set()
    return {"result": result}


@app.delete("/api/series/{series_id}")
async def delete_series(series_id: int, session: Session = Depends(get_session)):
    series = _series_or_404(session, series_id)
    async with worker.suspend_running():
        for ch in session.exec(select(Chapter).where(Chapter.series_id == series_id)).all():
            session.delete(ch)
        if p := session.get(Progress, series_id):
            session.delete(p)
        session.delete(series)
        session.commit()
        shutil.rmtree(config.series_dir(series_id), ignore_errors=True)
    return {"ok": True}


config.DATA_DIR.joinpath("series").mkdir(parents=True, exist_ok=True)
app.mount("/media", StaticFiles(directory=config.DATA_DIR / "series"), name="media")

_dist = config.ROOT / "frontend" / "dist"
if _dist.exists():
    app.mount("/", StaticFiles(directory=_dist, html=True), name="frontend")
