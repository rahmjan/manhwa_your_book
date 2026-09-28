"""Background work in two independent lanes.

Claude lane: write scripts up to script_ahead past the chapter being read (in
  order, each with context_chapters before and next_context_chapters after as
  context), fetching only the novel chapters those scripts read. Queued look
  redesigns go before scripts.
GPU lane: for the chapter being read and the next draw_ahead, draw from the
  smallest pieces up: entry pictures (parts first), character references (body,
  then face), location sheets, and then panels, one image per step, always the
  earliest chapter first; then letter + stitch.
Chapters requested from the UI are generated up to ready in both lanes, even
outside the window; with auto_generate off, they are the only ones.
"""

import asyncio
import json
import logging
import time
from contextlib import asynccontextmanager

from sqlmodel import Session, select

from . import bible as bible_mod
from . import claude_cli, comfy, config, pipeline, settings
from .db import engine
from .models import Chapter, ChapterStatus, Progress, Series

log = logging.getLogger(__name__)

wake = asyncio.Event()
_backoff: dict[str, float] = {}  # key -> unix time when retry is allowed
state = {"claude": None, "gpu": None, "comfy": False, "claude_error": None, "gpu_error": None,
         "since": {"claude": None, "gpu": None}}  # lane -> unix time its current job started
LANES = ("claude", "gpu")
_PAUSED_FILE = config.DATA_DIR / "paused.json"
# Lanes stopped from the UI; kept across restarts.
paused: dict[str, bool] = {lane: False for lane in LANES}
if _PAUSED_FILE.exists():
    paused.update(json.loads(_PAUSED_FILE.read_text()))
_ticks: dict[str, asyncio.Task] = {}  # lane -> its running step, cancelled on stop
_mutating = False
_mutation_lock = asyncio.Lock()
FETCH_DELAY = 1.0  # be polite to novel sites


def _doing(lane: str, what: str | None) -> None:
    if state[lane] != what:
        state[lane] = what
        state["since"][lane] = time.time() if what else None


def gpu_doing(what: str) -> None:
    _doing("gpu", what)


def _blocked(key: str) -> bool:
    return _backoff.get(key, 0) > time.time()


def _fail(key: str, seconds: float) -> None:
    _backoff[key] = time.time() + seconds


def _current(session: Session, series: Series) -> int:
    prog = session.get(Progress, series.id)
    return prog.chapter_number if prog else 1


def _chapters(session: Session, series_id: int) -> list[Chapter]:
    return list(session.exec(
        select(Chapter).where(Chapter.series_id == series_id).order_by(Chapter.number)
    ).all())


def _record_error(session: Session, ch: Chapter, key: str, e: Exception, seconds: float) -> None:
    log.exception("step failed for %s", key)
    ch.error = f"{type(e).__name__}: {e}"[:1000]
    session.add(ch)
    session.commit()
    _fail(key, seconds)


def _clear_error(session: Session, ch: Chapter) -> None:
    if ch.error:
        ch.error = None
        session.add(ch)
        session.commit()


# ---- Claude lane ---------------------------------------------------------------------

async def _fetch_step(session: Session, series: Series, upto: int) -> bool:
    """Fetch the earliest unfetched chapter <= upto. True if something changed.

    Also recreates rows for deleted chapters (gaps) from the previous chapter's
    next link, and chapter 1 from the series start URL.
    """
    chapters = _chapters(session, series.id)
    if not chapters or chapters[0].number != 1:
        first = Chapter(series_id=series.id, number=1, url=series.start_url)
        session.add(first)
        session.commit()
        return True
    prev = None
    for ch in chapters:
        if ch.number > upto:
            return False
        if prev and ch.number != prev.number + 1:
            if prev.status == ChapterStatus.pending or not prev.next_url:
                return False
            pipeline.ensure_next_stub(session, prev)
            return True
        if ch.status == ChapterStatus.pending:
            if _blocked(f"fetch:{ch.id}"):
                return False
            _doing("claude", f"fetching ch{ch.number}")
            try:
                await pipeline.fetch(session, ch)
                _clear_error(session, ch)
            except Exception as e:
                _record_error(session, ch, f"fetch:{ch.id}", e, 5 * 60)
                return False
            await asyncio.sleep(FETCH_DELAY)
            return True
        prev = ch
    if prev.number < upto and prev.next_url:
        pipeline.ensure_next_stub(session, prev)
        return True
    return False


def _requested(session: Session, series_id: int) -> list[int]:
    return list(session.exec(
        select(Chapter.number).where(Chapter.series_id == series_id, Chapter.requested)
    ).all())


async def _claude_step(session: Session, series: Series) -> bool:
    # Automatic generation scripts a window past the chapter being read; requested
    # chapters are scripted either way.
    cur = _current(session, series)
    script_upto = cur + settings.get("script_ahead") if settings.get("auto_generate") else 0
    last = max([script_upto, *_requested(session, series.id)])
    fetch_upto = max(last + settings.get("next_context_chapters") if last else 0, settings.get("bible_chapters"))
    if await _fetch_step(session, series, fetch_upto):
        return True
    if _blocked("claude"):
        return False

    chapters = _chapters(session, series.id)
    try:
        if series.bible is None:
            if not pipeline.bible_context_ready(session, series.id) or _blocked(f"bible:{series.id}"):
                return False
            _doing("claude", "designing series bible")
            await pipeline.build_bible(session, series, lambda what: _doing("claude", what))
            state["claude_error"] = None
            return True

        for lid in series.look_requests or []:
            key = f"look:{series.id}:{lid}"
            if _blocked(key):
                continue
            _doing("claude", f"redesigning look {lid}")
            try:
                await pipeline.regenerate_look(session, series, lid)
            except claude_cli.ClaudeUnavailable:
                raise
            except Exception as e:
                log.exception("look %s failed", lid)
                _fail(key, 5 * 60)
                state["claude_error"] = f"redesigning {lid} failed: {str(e).strip()[:300] or type(e).__name__}"
                return False
            state["claude_error"] = None
            return True

        # Scripts are written strictly in order: each one reads the previous scripts.
        for ch in chapters:
            if ch.number > script_upto and not ch.requested:
                continue
            if ch.status == ChapterStatus.pending:
                return False
            if ch.status != ChapterStatus.fetched:
                continue
            if _blocked(f"script:{ch.id}") or not pipeline.next_context_ready(session, ch):
                return False
            _doing("claude", f"writing script ch{ch.number}")
            try:
                await pipeline.script(session, series, ch)
            except claude_cli.ClaudeUnavailable:
                raise
            except Exception as e:
                _record_error(session, ch, f"script:{ch.id}", e, 5 * 60)
                return False
            _clear_error(session, ch)
            state["claude_error"] = None
            return True
    except claude_cli.ClaudeUnavailable as e:
        log.warning("Claude unavailable, pausing: %s", e)
        state["claude_error"] = str(e)
        _fail("claude", 10 * 60 if "limit" in str(e).lower() else 60)
    except Exception as e:
        log.exception("bible failed")
        _fail(f"bible:{series.id}", 5 * 60)
        retry = time.strftime("%H:%M", time.localtime(time.time() + 5 * 60))
        first_line = str(e).strip().splitlines()[0] if str(e).strip() else type(e).__name__
        advice = (" Stop drawing and choose Claude (CLI) or a quantized local text model."
                  if "out of memory" in first_line.lower() else "")
        state["claude_error"] = f"series bible failed, retrying at {retry}: {first_line[:300]}{advice}"
    return False


# ---- GPU lane ------------------------------------------------------------------------------

async def _gpu_step(session: Session, series: Series) -> bool:
    if not series.bible:
        return False
    use_refs = await comfy.has_node("IPAdapterAdvanced")
    if series.entry_requests:
        # Entry pictures (new ones, or asked for from the UI) go first: characters and places use them.
        known_entries = bible_mod.entries(series.bible)
        ids = [eid for eid in series.entry_requests
               if eid in known_entries and bible_mod.has_picture(*known_entries[eid])]
        key = f"entries:{series.id}"
        if ids and not _blocked(key):
            try:
                if await pipeline.draw_next_entry(series, ids, gpu_doing):
                    state["gpu_error"] = None
                    return True
            except Exception as e:
                log.exception("drawing entry pictures failed")
                state["gpu_error"] = f"drawing {ids[0]} failed: {str(e).strip()[:300] or type(e).__name__}"
                _fail(key, 60)
                return False
        if not _blocked(key):
            session.refresh(series)
            series.entry_requests = [
                eid for eid in series.entry_requests or []
                if eid in known_entries and bible_mod.has_picture(*known_entries[eid])
                and not pipeline.entry_path(series.id, known_entries[eid][0], eid).exists()]
            session.add(series)
            session.commit()
    if series.ref_requests:
        # Character pictures asked for from the UI go first, whether or not a chapter needs them.
        known = bible_mod.looks(series.bible)
        lids = [lid for lid in series.ref_requests if lid in known]
        key = f"refs:{series.id}"
        if lids and not _blocked(key):
            try:
                if await pipeline.draw_next_reference(series, lids, use_refs, gpu_doing):
                    state["gpu_error"] = None
                    return True
            except Exception as e:
                log.exception("drawing references failed")
                state["gpu_error"] = f"drawing {lids[0]} failed: {str(e).strip()[:300] or type(e).__name__}"
                _fail(key, 60)
                return False
        if not _blocked(key):
            session.refresh(series)  # the UI may have queued more meanwhile
            series.ref_requests = [lid for lid in series.ref_requests or []
                                   if lid in known and not all(p.exists() for p in pipeline.ref_paths(series.id, lid))]
            session.add(series)
            session.commit()
    if series.set_requests:
        # Location sheets asked for from the UI, likewise.
        known_sets = bible_mod.sets(series.bible)
        keys = [k for k in series.set_requests if k in known_sets]
        key = f"sets:{series.id}"
        if keys and not _blocked(key):
            try:
                if await pipeline.draw_next_set(series, keys, gpu_doing):
                    state["gpu_error"] = None
                    return True
            except Exception as e:
                log.exception("drawing location sheets failed")
                state["gpu_error"] = f"drawing {keys[0]} failed: {str(e).strip()[:300] or type(e).__name__}"
                _fail(key, 60)
                return False
        if not _blocked(key):
            session.refresh(series)
            series.set_requests = [k for k in series.set_requests or []
                                   if k in known_sets and not pipeline.set_path(series.id, k).exists()]
            session.add(series)
            session.commit()
    cur = _current(session, series)
    window = range(cur, cur + settings.get("draw_ahead") + 1) if settings.get("auto_generate") else []
    numbers = sorted({*window, *_requested(session, series.id)})
    if not numbers:
        return False
    for n in numbers:
        ch = pipeline.get_chapter(session, series.id, n)
        if ch is None or ch.status in (ChapterStatus.pending, ChapterStatus.fetched, ChapterStatus.ready):
            continue  # not scripted yet, or done
        key = f"gpu:{ch.id}"
        if _blocked(key):
            return False
        try:
            if ch.status == ChapterStatus.scripted:
                def doing(what: str, n=n):
                    _doing("gpu", f"{what} for ch{n}")
                if await pipeline.draw_next_entry(series, pipeline.entries_needed(series, [ch]), doing):
                    return True
                if use_refs and await pipeline.draw_next_reference(series, pipeline.looks_needed(series, [ch]),
                                                                   doing=doing):
                    return True
                if await pipeline.draw_next_set(series, pipeline.sets_needed(series, [ch]), doing):
                    return True
                panels = ch.script["panels"]
                done = sum(pipeline.panel_path(ch, i).exists() for i in range(len(panels)))
                _doing("gpu", f"drawing ch{n}, panel {min(done + 1, len(panels))}/{len(panels)}")
                await pipeline.render_next_panel(session, series, ch)
            elif ch.status == ChapterStatus.rendered:
                _doing("gpu", f"lettering ch{n}")
                pipeline.letter(session, series, ch)
            _clear_error(session, ch)
            return True
        except Exception as e:
            _record_error(session, ch, key, e, 60)
            return False
    return False


# ---- loops -----------------------------------------------------------------------------------

async def set_paused(lane: str, value: bool) -> None:
    """Stop (cancelling the job in progress) or restart a lane."""
    paused[lane] = value
    _PAUSED_FILE.write_text(json.dumps(paused))
    if value:
        if (tick := _ticks.get(lane)) and not tick.done():
            tick.cancel()
            await asyncio.gather(tick, return_exceptions=True)
        _doing(lane, None)
        if lane == "gpu":
            await comfy.free_memory()
    elif lane == "claude":
        retry_text()
    wake.set()


def retry_text() -> None:
    _backoff.pop("claude", None)
    for key in list(_backoff):
        if key.startswith("bible:"):
            _backoff.pop(key)
    state["claude_error"] = None
    wake.set()


@asynccontextmanager
async def suspend_running():
    """Keep both lanes idle while a series and its generated files are reset."""
    global _mutating
    async with _mutation_lock:
        _mutating = True
        try:
            await cancel_running()
            yield
        finally:
            _mutating = False
            wake.set()


async def cancel_running() -> None:
    """Abort in-flight steps and wait until they cannot write any more output."""
    active = [tick for tick in _ticks.values() if not tick.done()]
    for tick in active:
        tick.cancel()
    if active:
        await asyncio.gather(*active, return_exceptions=True)


def retry_look(series_id: int, look_id: str) -> None:
    _backoff.pop(f"look:{series_id}:{look_id}", None)
    wake.set()


def retry_bible(series_id: int, chapter_ids: list[int]) -> None:
    _backoff.pop(f"bible:{series_id}", None)
    for chapter_id in chapter_ids:
        _backoff.pop(f"script:{chapter_id}", None)
        _backoff.pop(f"gpu:{chapter_id}", None)
    state["claude_error"] = None
    wake.set()


async def _tick(step) -> bool:
    with Session(engine) as session:
        for series in session.exec(select(Series)).all():
            if await step(session, series):
                return True
    return False


async def _gpu_backfill(session: Session) -> bool:
    """When nothing is waiting to be read: the pictures of the other bible entries (the glossary on
    the series page) of the series read last. Chapters draw the entries they show themselves."""
    prog = session.exec(select(Progress).order_by(Progress.updated_at.desc())).first()
    series = prog and session.get(Series, prog.series_id)
    if not series or not series.bible or _blocked(f"entries:{series.id}"):
        return False
    missing = [eid for eid, (category, e) in bible_mod.entries(series.bible).items()
               if bible_mod.has_picture(category, e) and not pipeline.entry_path(series.id, category, eid).exists()]
    try:
        return await pipeline.draw_next_entry(series, missing, lambda what: _doing("gpu", f"{what} (glossary)"))
    except Exception as e:
        log.exception("drawing entry pictures failed")
        state["gpu_error"] = f"drawing glossary pictures failed: {str(e).strip()[:300] or type(e).__name__}"
        _fail(f"entries:{series.id}", 5 * 60)
        return False


async def _gpu_tick() -> bool:
    if await _tick(_gpu_step):
        return True
    with Session(engine) as session:
        return await _gpu_backfill(session)


async def _lane(name: str, tick_fn, needs_comfy: bool) -> None:
    """Run tick_fn (one step of work; True if it did something) until stopped."""
    log.info("%s lane started", name)
    comfy.lane.set(name)  # ComfyUI progress of this lane's prompts is reported under its name
    while True:
        busy = False
        try:
            if needs_comfy:
                state["comfy"] = await comfy.is_up()
            if not paused[name] and not _mutating and (not needs_comfy or state["comfy"]):
                tick = _ticks[name] = asyncio.create_task(tick_fn())
                await asyncio.wait({tick})
                if tick.cancelled():
                    log.info("%s lane stopped", name)
                else:
                    busy = tick.result()
        except Exception:
            log.exception("%s lane tick crashed", name)
        if not busy:
            _doing(name, None)
            wake.clear()
            try:
                await asyncio.wait_for(wake.wait(), timeout=15)
            except TimeoutError:
                pass


async def run() -> None:
    log.info("worker: chapter settings %s", {k: settings.get(k) for k in settings.CHAPTER_LIMITS})
    await asyncio.gather(
        _lane("claude", lambda: _tick(_claude_step), needs_comfy=False),
        _lane("gpu", _gpu_tick, needs_comfy=True),
    )
