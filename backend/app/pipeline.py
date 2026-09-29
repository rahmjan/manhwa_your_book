"""Chapter steps. Each step is idempotent and does one unit of work."""

import copy
import json
import logging
import re
import shutil
from datetime import UTC, datetime

import numpy as np
from PIL import Image, ImageOps
from sqlmodel import Session, select

from . import bible as bible_mod
from . import claude_cli, comfy, config, lettering, llm, scraper, schemas, settings, sheets, themes, versions
from .models import Chapter, ChapterStatus, Series

log = logging.getLogger(__name__)


def _touch(session: Session, obj) -> None:
    if isinstance(obj, Chapter):
        obj.updated_at = datetime.now(UTC)
    session.add(obj)
    session.commit()
    session.refresh(obj)


def get_chapter(session: Session, series_id: int, number: int) -> Chapter | None:
    return session.exec(
        select(Chapter).where(Chapter.series_id == series_id, Chapter.number == number)
    ).first()


# ---- fetching ---------------------------------------------------------------------

def _unique_title(session: Session, title: str) -> str:
    """The same novel can be added again (e.g. to try another style); number the copies."""
    taken = set(session.exec(select(Series.title)).all())
    n, candidate = 1, title
    while candidate in taken:
        n += 1
        candidate = f"{title} ({n})"
    return candidate


async def create_series(session: Session, url: str, description: str = "", theme: str = themes.DEFAULT) -> Series:
    """`url` is either a chapter (usually chapter 1) or the novel's info page."""
    page = await scraper.fetch(url)
    if page.first_chapter_url:
        description = description or page.description
        url = page.first_chapter_url
        page = await scraper.fetch(url)
    if not description and page.novel_url:
        try:
            description = await scraper.fetch_description(page.novel_url)
        except Exception as e:  # the blurb is optional; the bible still works from chapters
            log.warning("no description from %s: %s", page.novel_url, e)
    series = Series(title=_unique_title(session, page.novel_title or page.title), start_url=url,
                    description=description, theme=theme if theme in themes.THEMES else themes.DEFAULT)
    _touch(session, series)
    # SQLite reuses ids of deleted series; don't inherit their leftover images.
    shutil.rmtree(config.series_dir(series.id), ignore_errors=True)
    ch = Chapter(
        series_id=series.id, number=1, url=url, title=page.title,
        text=page.text, next_url=page.next_url, status=ChapterStatus.fetched,
    )
    _touch(session, ch)
    return series


def ensure_next_stub(session: Session, ch: Chapter) -> Chapter | None:
    """Create the pending row for the following chapter if we know its URL."""
    nxt = get_chapter(session, ch.series_id, ch.number + 1)
    if nxt or not ch.next_url:
        return nxt
    nxt = Chapter(series_id=ch.series_id, number=ch.number + 1, url=ch.next_url)
    _touch(session, nxt)
    return nxt


async def fetch(session: Session, ch: Chapter) -> None:
    page = await scraper.fetch(ch.url)
    if not page.text:
        raise RuntimeError(f"no chapter text found at {ch.url}")
    ch.title, ch.text, ch.next_url = page.title, page.text, page.next_url
    ch.status = ChapterStatus.fetched
    _touch(session, ch)


# ---- Claude: bible + scripts --------------------------------------------------------

def _compact_script(script: dict) -> str:
    """Script without drawing details: enough for story continuity, far fewer tokens."""
    lines = [f"Summary: {script.get('summary', '')}"]
    for i, p in enumerate(script.get("panels", []), 1):
        cast = ", ".join(f"{m['look']}({m['position']})" for m in p.get("cast", []))
        lines.append(f"{i}. [{p.get('shot')} @ {p.get('location')}] {cast} :: {p.get('action')}")
        for b in p.get("bubbles", []):
            who = "+".join(b.get("speakers") or []) or b["type"]
            lines.append(f"   {who} ({b['type']}): {b['text']}")
    # How everyone was last seen: wounds, clothes and where they are carry into the next chapter.
    last = {m["look"]: m.get("pose", "") for p in script.get("panels", []) for m in p.get("cast", [])}
    if last:
        lines.append("Last seen: " + "; ".join(f"{look}: {pose}" for look, pose in last.items()))
    return "\n".join(lines)


def _chapter_block(ch: Chapter, prefer_script: bool) -> str:
    head = f"### Chapter {ch.number}: {ch.title}"
    if prefer_script and ch.script:
        return f"{head} (script)\n{_compact_script(ch.script)}"
    return f"{head} (novel text)\n{ch.text}"


def context_chapters(session: Session, series_id: int, number: int) -> tuple[list[Chapter], list[Chapter]]:
    rows = session.exec(
        select(Chapter).where(
            Chapter.series_id == series_id,
            Chapter.number >= number - settings.get("context_chapters"),
            Chapter.number <= number + settings.get("next_context_chapters"),
            Chapter.number != number,
        ).order_by(Chapter.number)
    ).all()
    usable = [c for c in rows if c.text or c.script]
    return [c for c in usable if c.number < number], [c for c in usable if c.number > number]


def next_context_ready(session: Session, ch: Chapter) -> bool:
    """True when every following context chapter that exists has been fetched."""
    for k in range(1, settings.get("next_context_chapters") + 1):
        nxt = get_chapter(session, ch.series_id, ch.number + k)
        if nxt is None:
            prev = get_chapter(session, ch.series_id, ch.number + k - 1)
            return prev is not None and prev.status != ChapterStatus.pending and not prev.next_url
        if nxt.status == ChapterStatus.pending:
            return False
    return True


def bible_chapters(session: Session, series_id: int) -> list[Chapter]:
    return list(session.exec(
        select(Chapter).where(Chapter.series_id == series_id, Chapter.number <= settings.get("bible_chapters"))
        .order_by(Chapter.number)
    ).all())


def bible_context_ready(session: Session, series_id: int) -> bool:
    """True when the first bible_chapters chapters are fetched (or the novel is shorter)."""
    chapters = bible_chapters(session, series_id)
    if any(c.status == ChapterStatus.pending for c in chapters):
        return False
    return len(chapters) == settings.get("bible_chapters") or bool(chapters) and not chapters[-1].next_url


def bible_notes_path(series_id: int):
    return config.series_dir(series_id) / "bible_notes.md"


async def _chapter_notes(series: Series, chapters: list[Chapter], progress) -> str:
    """Condense each chapter to visual notes, so a small local model never reads them all at once.

    The notes are also saved next to the series' images, to check what the bible was built from.
    """
    blocks = []
    for c in chapters:
        progress(f"series bible: notes on ch{c.number}/{len(chapters)}")
        notes = await llm.ask_json(claude_cli.load_prompt("bible_notes.md"),
                                   f"Novel: {series.title}\n\n{_chapter_block(c, False)}",
                                   schemas.CHAPTER_NOTES, temperature=llm.FACTUAL)
        blocks.append(f"### Chapter {c.number}: {c.title} (notes)\n{json.dumps(notes, ensure_ascii=False)}")
    progress("series bible: designing from notes")
    opening = "\n\n".join(blocks)
    path = bible_notes_path(series.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(opening + "\n")
    return opening


async def build_bible(session: Session, series: Series, progress=lambda what: None) -> None:
    chapters = bible_chapters(session, series.id)
    ch = chapters[0]
    system = claude_cli.load_prompt("bible.md") + themes.get(series.theme).bible
    if settings.get("text_model").startswith(settings.OLLAMA_PREFIX):
        opening = await _chapter_notes(series, chapters, progress)
        system += ("\nInstead of the full chapter text you get notes taken from each chapter. "
                   "Merge notes about the same person (names and aliases may vary between chapters). "
                   "A trait noted in a later chapter applies from the character's first appearance, "
                   "unless the notes say it changed.\n")
    else:
        opening = "\n\n".join(_chapter_block(c, False) for c in chapters)
    blurb = f"## Description\n{series.description}\n\n" if series.description else ""
    prompt = f"Novel: {series.title}\n\n{blurb}## Opening chapters\n\n{opening}"
    bible = await llm.ask_json(system, prompt, schemas.BIBLE, temperature=llm.FACTUAL)
    numbers = {c.number for c in chapters}
    for c in bible.get("characters", []):
        if c.get("first_chapter") not in numbers:
            c["first_chapter"] = ch.number
        for lk in c.get("looks", []):
            lk["first_chapter"] = c["first_chapter"]
            lk["based_on"] = None
    bible_mod.slug_entries(bible)
    for _, e in bible_mod.entries(bible).values():
        if e.get("first_chapter") not in numbers:
            e["first_chapter"] = ch.number
    series.bible = bible_mod.slug_lightings(bible)
    series.look_requests = None
    # Chapters draw the entries they show; the rest are drawn when the GPU has nothing else to do.
    series.entry_requests = None
    _touch(session, series)


async def regenerate_look(session: Session, series: Series, look_id: str) -> None:
    """Redesign one look from the chapter where it was first described (or added by a script)."""
    known = bible_mod.looks(series.bible)
    if look_id in known:
        char, look = known[look_id]
        n = look.get("first_chapter") or char.get("first_chapter") or 1
        ch = get_chapter(session, series.id, n)
        if ch is None or not ch.text:
            raise RuntimeError(f"chapter {n}, where {look_id} is first described, has no text")
        parts = [
            "## Series bible\n```json\n" + json.dumps(series.bible, ensure_ascii=False) + "\n```",
            f"## Character\n{char['name']} ({char['id']}), {char.get('gender', '')}, {char.get('age', '')}",
            "## Look to redesign\n" + json.dumps(look, ensure_ascii=False),
        ]
        if base := known.get(look.get("based_on") or ""):
            parts.append("## Based on this earlier look\n" + json.dumps(base[1], ensure_ascii=False))
        parts.append(f"## Chapter {ch.number}: {ch.title} (where this look is first described)\n\n{ch.text}")
        # Later chapters often describe traits the first one left out (hair color, age).
        later = session.exec(select(Chapter).where(
            Chapter.series_id == series.id, Chapter.number > n,
            Chapter.number <= n + settings.get("next_context_chapters"),
        ).order_by(Chapter.number)).all()
        parts += [f"## Chapter {c.number}: {c.title} (later chapter)\n\n{c.text}" for c in later if c.text]
        result = await llm.ask_json(claude_cli.load_prompt("look.md"), "\n\n".join(parts), schemas.LOOK_REDESIGN,
                                    temperature=llm.FACTUAL)
    session.refresh(series)  # the queue may have grown (or the bible changed) during the call
    bible = copy.deepcopy(series.bible)
    if look_id in known and (target := bible_mod.looks(bible).get(look_id)):
        target[1].update({k: result[k] for k in schemas.LOOK_REDESIGN["required"]})
        series.bible_history = versions.record(series.bible_history, series.bible, bible)
        series.bible = bible
        for ref in ref_paths(series.id, look_id):
            versions.archive(ref)
        if look_id not in (series.ref_requests or []):
            series.ref_requests = [*(series.ref_requests or []), look_id]  # draw the new look right away
    series.look_requests = [lid for lid in series.look_requests or [] if lid != look_id]
    _touch(session, series)


def _script_prompt(series: Series) -> str:
    return claude_cli.load_prompt("script.md") + themes.get(series.theme).script


def _ollama_context(chapters: list[Chapter], previous: bool) -> str:
    chosen = chapters[-2:] if previous else chapters[:2]
    blocks = []
    for chapter in chosen:
        if previous and chapter.script:
            excerpt = chapter.script.get("summary", "")[:1000]
        else:
            text = chapter.text or ""
            excerpt = text[-1000:] if previous else text[:1000]
        blocks.append(f"Chapter {chapter.number}: {chapter.title}\n{excerpt}")
    return "\n\n".join(blocks) or "(none)"


def _ollama_segments(text: str) -> list[str]:
    words = list(re.finditer(r"\S+", text))
    if not words:
        raise ValueError("cannot write a script without chapter text")
    size = max(1, (len(words) + 3) // 4)
    segments = []
    for index in range(4):
        start = min(index * size, len(words) - 1)
        end = min((index + 1) * size, len(words)) - 1
        segments.append(text[words[start].start():words[end].end()] if end >= start else text)
    return segments


async def _ollama_script(series: Series, ch: Chapter, before: list[Chapter], after: list[Chapter]) -> dict:
    if not ch.text:
        raise ValueError("cannot write a script without chapter text")
    bible = json.dumps(series.bible, ensure_ascii=False)
    prompt = (
        f"## Series bible\n{bible}\n\n"
        f"## Previous chapters (continuity)\n{_ollama_context(before, True)}\n\n"
        f"## Following chapters (foreshadowing only)\n{_ollama_context(after, False)}\n\n"
        f"## TARGET: Chapter {ch.number}: {ch.title}\n{ch.text}"
    )
    plan = await llm.ask_json(
        _script_prompt(series)
        + "\nPlan the entire target chapter as exactly four ordered beats, one per quarter of the text. "
          "Decide all bible updates and scenes now; "
          "the panels will be drawn in four separate batches.",
        prompt, schemas.SCRIPT_PLAN,
    )
    beats = plan.pop("beats")
    if len(beats) != 4:
        raise ValueError(f"Ollama returned {len(beats)} beats instead of four")
    segments = _ollama_segments(ch.text)
    panels = []
    for index, (beat, excerpt) in enumerate(zip(beats, segments, strict=True), 1):
        previous_actions = [panel["action"] for panel in panels[-2:]]
        batch = await llm.ask_json(
            _script_prompt(series)
            + "\nThis is ONE of four panel batches. Write 5-10 panels for only the specified part "
              "of the chapter, in order. Do not repeat events from earlier batches, and do not pad "
              "with events or dialogue the excerpt doesn't have.",
            f"## Series bible\n{bible}\n\n"
            f"## Chapter summary\n{plan['summary']}\n\n"
            f"## New characters, looks and locations\n{json.dumps(plan['bible_update'], ensure_ascii=False)}\n\n"
            f"## Scenes (every panel names one of these)\n{json.dumps(plan.get('scenes', []), ensure_ascii=False)}\n\n"
            f"## Ordered beats\n{json.dumps(beats, ensure_ascii=False)}\n\n"
            f"## Batch {index}/4: {beat}\nAdapt ONLY this excerpt:\n{excerpt}\n\n"
            f"## Last panels of previous batch\n{json.dumps(previous_actions, ensure_ascii=False)}",
            schemas.PANEL_BATCH,
        )
        if not 5 <= len(batch["panels"]) <= 10:
            raise ValueError(f"Ollama returned {len(batch['panels'])} panels for batch {index}; expected 5-10")
        panels.extend(batch["panels"])
    return {**plan, "panels": panels}


async def script(session: Session, series: Series, ch: Chapter) -> None:
    before, after = context_chapters(session, series.id, ch.number)
    if settings.get("text_model").startswith(settings.OLLAMA_PREFIX):
        result = await _ollama_script(series, ch, before, after)
    else:
        parts = [
            "## Series bible\n```json\n" + json.dumps(series.bible, ensure_ascii=False) + "\n```",
            "## Previous chapters (for continuity)\n\n" + ("\n\n".join(_chapter_block(c, True) for c in before) or "(none)"),
            "## Following chapters (for foreshadowing only, do not adapt)\n\n"
            + ("\n\n".join(_chapter_block(c, True) for c in after) or "(none)"),
            f"## TARGET: Chapter {ch.number}: {ch.title}\n\n{ch.text}",
        ]
        result = await llm.ask_json(_script_prompt(series), "\n\n".join(parts), schemas.SCRIPT)
    update = result.pop("bible_update", None)
    series.bible = bible_mod.apply_scenes(bible_mod.apply_update(series.bible, update, ch.number),
                                          result.get("scenes") or [])
    _touch(session, series)
    result["panels"] = bible_mod.normalize_panels(series.bible, result["panels"])
    bible_mod.normalize_scenes(result)
    result["bible_update"] = update  # kept for the UI / debugging
    ch.script = result
    ch.status = ChapterStatus.scripted
    _touch(session, ch)


# ---- GPU: character references --------------------------------------------------------

REF_NEGATIVE = ("multiple boys, multiple girls, sketch, lineart, monochrome, greyscale, text, watermark, "
                "signature, cropped, out of frame, holding, holding weapon, holding sword, weapon, object in hand, "
                "dutch angle, from below, from above, sitting, action pose, fighting, effects, "
                "gradient background, grey background, colored background, detailed background, scenery, "
                "pattern, ornament, border, frame, stained glass, dark background, extra person, crowd, "
                "english text, korean text, chinese text, character name, title")
# One sheet per look and kind; OpenPose fixes where each view is, the same for every character.
FACE_FRAMING = ("multiple views, reference sheet, portrait, upper body, straight-on, profile, from side, "
                "neutral expression, closed mouth, simple background, white background")
BODY_FRAMING = ("multiple views, reference sheet, full body, standing, straight-on, from side, "
                "from behind, arms at sides, empty hands, shoes, simple background, white background")
OPENPOSE_STRENGTH, OPENPOSE_END = 1.0, 0.9
# How much of the enlarged body-sheet heads the face sheet repaints, per view: enough for a
# detailed face, little enough to keep hair, outfit and colors. The three-quarter view starts
# from the front head and needs more to turn.
FACE_DENOISE = (0.65, 0.85, 0.65)
# Below the neck the face sheet keeps the body sheet's clothes: repainted as strongly as the heads,
# the collar, vest and trim changed from one sheet to the other. The turned view needs more.
FACE_TORSO_DENOISE = (0.4, 0.6, 0.4)
# Extra tags some checkpoints are trained with (matched against the checkpoint file name).
MODEL_TAGS = {
    "noobai": ("newest, safe", "nsfw, old, early, furry, anthro, mammal"),
}
# Outfit tags for things that end up in the hands (a sword "at the waist" is usually drawn held).
_HELD_ITEM = re.compile(
    r"\b(?:sword|blade|dagger|knife|katana|rapier|axe|spear|lance|arrow|staff|wand|shield|weapon|"
    r"gun|bottle|vial|flask|potion|book|tome|scroll|cup|goblet|lantern|torch|basket)s?\b", re.I)


# Hair colors in words the image model doesn't know, and its tag for them. "Golden hair" is drawn
# black unless something else in the prompt happens to say gold.
_HAIR_WORDS = [(re.compile(r"\b(?:[a-z]+ )?gold(?:en)? hair\b", re.I), "blonde hair"),
               (re.compile(r"\b(?:fair|flaxen|straw[- ]colored) hair\b", re.I), "light blonde hair"),
               # Grown-ups: there is no "1man" tag, a man is "1boy" and his age "mature male". A scarred
               # knight of about 40 was drawn as a youth.
               (re.compile(r"\b1man\b", re.I), "1boy, mature male"),
               (re.compile(r"\b1woman\b", re.I), "1girl, mature female"),
               (re.compile(r"\b(?:middle[- ]aged|adult|grown) man\b", re.I), "mature male, adult"),
               (re.compile(r"\b(?:middle[- ]aged|adult|grown) woman\b", re.I), "mature female, adult")]


def appearance(tags: str) -> str:
    for pattern, tag in _HAIR_WORDS:
        tags = pattern.sub(tag, tags)
    return _tags_once(tags)


# Tags that sexualize a body. A character under 18 is never drawn with them, whatever the bible says.
_SEXUALIZING = re.compile(
    r"\b(?:voluptuous|curvy|busty|sexy|seductive|sensual|alluring|revealing|skimpy|cleavage|underboob|sideboob|"
    r"(?:large|huge|big|ample|full|medium|small|flat)\s+(?:breasts?|chest|bust)|breasts?|thighs?|"
    r"low[- ]?(?:cut|neckline)|plunging|see-through|lingerie|tight[- ]fitting|form[- ]fitting)\b", re.I)
MINOR_NEGATIVE = "nsfw, cleavage, large breasts, revealing clothes, low neckline, sexy, lingerie"


def is_minor(char: dict) -> bool:
    """True when the character's age (as the bible states it: "15", "13-14", "about 14") is under 18."""
    ages = [int(n) for n in re.findall(r"\d+", str(char.get("age", "")))]
    return bool(ages) and max(ages) < 18


def modest(tags: str) -> str:
    return ", ".join(t for t in _split(tags) if not _SEXUALIZING.search(t))


def look_tags(char: dict, look: dict) -> str:
    """A look's appearance and worn outfit as prompt tags (modest for a minor), without jewelry."""
    tags = _join(appearance(look.get("appearance_tags", "")), without_jewelry(worn_only(look.get("outfit_tags", ""))))
    return modest(tags) if is_minor(char) else tags


# Small jewelry is drawn differently in every picture (a ring on a cord became a chain, a medallion,
# a collar): it is left out of sheets and panels, and drawn only in panels that show it (its entry).
_JEWELRY = re.compile(r"\b(?:necklaces?|pendants?|amulets?|lockets?|medallions?|chains?|rings?|bracelets?|"
                      r"brooch(?:es)?|chokers?|signet|jewel(?:ry|lery)|bangles?|anklets?)\b", re.I)
JEWELRY_NEGATIVE = "necklace, pendant, medallion, chain necklace, jewelry, choker, headband, hairband, circlet"


def without_jewelry(tags: str) -> str:
    return ", ".join(t for t in _split(tags) if not _JEWELRY.search(t))


def is_jewelry(entry: dict) -> bool:
    """True for an item that is a piece of jewelry: what its first tag (its plain word) says."""
    return bool(_JEWELRY.search(next(iter(_split(entry.get("tags", ""))), "")))


def worn_only(tags: str) -> str:
    """Drop outfit tags for weapons and other items a character could hold."""
    return ", ".join(t for t in _split(tags) if not _HELD_ITEM.search(t))


_PERSON_DETAIL = re.compile(r"\b(?:eyes?|face|hair|hands?|fingers|skin)\b", re.I)


def without_person_detail(tags: str) -> str:
    """Style tags without those about people ("detailed eyes"): in a picture without people they give
    things eyes and faces, and a fruit becomes a creature."""
    return ", ".join(t for t in _split(tags) if not _PERSON_DETAIL.search(t))


def plain_era(world: str) -> str:
    """Setting tags for an object: no "fantasy" (it makes every object ornate and strange) and no clothes."""
    return ", ".join(t for t in _split(world) if not re.search(r"\b(?:fantasy|clothes|clothing)\b", t, re.I))


def unasked(tags: str, positive: str) -> str:
    """The tags the positive prompt doesn't ask for, to use as negatives."""
    return ", ".join(t for t in _split(tags) if not re.search(rf"\b{re.escape(t)}\b", positive, re.I))


def setting(style: dict, location: dict | None = None) -> tuple[str, str]:
    """(positive, negative) tags that keep images in the series' world, unless the place is from another."""
    if location and location.get("other_setting"):
        return "", ""
    return style.get("setting_tags", ""), style.get("setting_negative", "")


def _join(*parts: str) -> str:
    return ", ".join(p.strip(" ,") for p in parts if p and p.strip(" ,"))


def _tags_once(*parts: str) -> str:
    """Tags of all parts, each once."""
    return ", ".join(dict.fromkeys(t for p in parts for t in _split(p or "")))


def model_tags() -> tuple[str, str]:
    """(positive, negative) tags the current image model expects."""
    name = settings.get("image_model").lower()
    return next((tags for key, tags in MODEL_TAGS.items() if key in name), ("", ""))


async def _openpose(sheet: sheets.Sheet) -> comfy.Control | None:
    """The sheet's pose guide, or None (prompt-only layout) when the ControlNet isn't installed."""
    if config.COMFY_OPENPOSE not in await comfy.models("controlnet"):
        log.warning("OpenPose ControlNet %s not installed; sheet layout is not fixed", config.COMFY_OPENPOSE)
        return None
    pose = sheets.draw_pose(sheet, config.DATA_DIR / "poses")
    return comfy.Control(pose, config.COMFY_OPENPOSE, OPENPOSE_STRENGTH, OPENPOSE_END)


def ref_paths(series_id: int, look_id: str):
    d = config.look_dir(series_id, look_id)
    return d / "face.png", d / "body.png"


def looks_needed(series: Series, chapters: list[Chapter]) -> list[str]:
    """Look ids used by these chapters' panels (in first-use order), plus bases they derive from."""
    known = bible_mod.looks(series.bible or {})
    out: list[str] = []

    def add(lid: str):
        if lid in out or lid not in known:
            return
        base = known[lid][1].get("based_on")
        if base:
            add(base)
        out.append(lid)

    for ch in chapters:
        for p in (ch.script or {}).get("panels", []):
            for m in p.get("cast", []):
                add(m["look"])
    return out


def _quiet(what: str) -> None:
    pass


async def draw_next_reference(series: Series, look_ids: list[str], use_refs: bool = True, doing=_quiet) -> bool:
    """Draw one missing character sheet (body first, then the face from it). False if none missing.

    `doing` is told what is being drawn (for the status line)."""
    known = bible_mod.looks(series.bible)
    style = series.bible.get("style", {})
    world, world_negative = setting(style)
    model_positive, model_negative = model_tags()
    negative = _join(style.get("negative", ""), model_negative, world_negative, REF_NEGATIVE)
    for lid in look_ids:
        char, look = known[lid]
        # The race, faction and items the look shows are drawn first; the look is built from them.
        if await draw_next_entry(series, look.get("entries") or [], doing):
            return True
        face, body = ref_paths(series.id, lid)
        # Sex tags up front: the sheet tags ("multiple views") otherwise pull toward girls.
        sex = {"boy": "1boy, male focus", "girl": "1girl"}.get(
            _person(look.get("appearance_tags", ""), char.get("gender", "")) or "", "")
        prefix = _join(style.get("positive_prefix", ""), model_positive, sex, world)
        # The outfit (worn items only) keeps the collar and era right in the portraits too.
        person = _join(look_tags(char, look), worn_entry_tags(series.bible, look.get("entries") or []))
        look_negative = _join(negative, sex_negative([_person(look.get("appearance_tags", ""), char.get("gender", ""))],
                                                     person), MINOR_NEGATIVE if is_minor(char) else "",
                              unasked(JEWELRY_NEGATIVE, person))
        if not body.exists():
            refs = []
            for eid in look_entries(series.bible, look.get("entries") or []):
                # A race's figure sheet has the same layout: a light hint of its build. Not a faction's:
                # its colors would override the look's own outfit.
                category = bible_mod.entries(series.bible)[eid][0]
                if use_refs and category == "races" and (fig := entry_path(series.id, category, eid)).exists():
                    refs.append(comfy.Ref([fig], face=False, weight=FIGURE_WEIGHT, end_at=0.5))
            base = look.get("based_on")
            if use_refs and base in known and (base_face := ref_paths(series.id, base)[0]).exists():
                # A later look of the same person: keep the face of the look it is based on.
                refs = [comfy.Ref([sheets.views(base_face, sheets.FACE)["front"]], face=True, weight=0.35, start_at=0.3)]
            log.info("draw body sheet %s", lid)
            doing(f"drawing {lid} body")
            await comfy.render(comfy.Job(
                positive=_join(prefix, BODY_FRAMING, person), negative=look_negative,
                width=sheets.BODY.width, height=sheets.BODY.height, seed=versions.seed(body, lid), refs=refs,
                sampling=comfy.QUALITY_SAMPLING, control=await _openpose(sheets.BODY),
                canvas_mask=sheets.draw_mask(sheets.BODY, config.DATA_DIR / "poses"),
            ), body)
            if face.exists() and sheets.is_sheet(face, sheets.FACE):
                sheets.heads_to_body(body, face, body)  # a body redrawn for a face that is kept
            return True
        if not face.exists():
            log.info("draw face sheet %s", lid)
            doing(f"drawing {lid} face")
            job = comfy.Job(
                positive=_join(prefix, FACE_FRAMING, person), negative=look_negative,
                width=sheets.FACE.width, height=sheets.FACE.height, seed=versions.seed(face, lid),
                sampling=comfy.QUALITY_SAMPLING, control=await _openpose(sheets.FACE),
            )
            if sheets.is_sheet(body, sheets.BODY):
                # Repaint the body sheet's heads, enlarged, so face and body are the same person.
                job.init_image = sheets.face_init(body, face.parent / "views" / "init_face.png")
                job.denoise = max(FACE_DENOISE)
                job.denoise_mask = sheets.draw_strengths(
                    sheets.FACE, tuple(d / job.denoise for d in FACE_DENOISE), config.DATA_DIR / "poses",
                    below=tuple(d / job.denoise for d in FACE_TORSO_DENOISE))
                await comfy.render(job, face)
                # And the face's heads back onto the body: its small heads came out as someone else.
                sheets.heads_to_body(body, face, body)
                return True
            job.canvas_mask = sheets.draw_mask(sheets.FACE, config.DATA_DIR / "poses")  # a body from before sheets
            await comfy.render(job, face)
            return True
    return False



# ---- GPU: location sheets ---------------------------------------------------------------
# Each location is drawn once per lighting, empty, as a wide establishing shot. Panels in that
# place and light take their background from it (see panel_job), so the place stays the same.

SET_SIZE = (1216, 832)
# Weight of the location sheet as a panel's background reference, per shot.
# Kept low: on anime checkpoints the (photo-trained) plus adapter washes a panel out in pastel at
# ~0.4 and above, and together with the character references breaks the image entirely.
SET_WEIGHT = {"establishing": 0.2, "wide": 0.15, "medium": 0.15, "over-the-shoulder": 0.12, "action": 0.12,
              "close-up": 0.1, "extreme close-up": 0.0}
# Wide shots repaint the location sheet: less when empty, more when people must fit in.
SET_DENOISE, SET_DENOISE_WITH_PEOPLE = 0.6, 0.7  # the wide panel size, so wide panels can start from it directly
SET_FRAMING = "scenery, no humans, establishing shot, wide shot, eye level, detailed background"
SET_NEGATIVE = "1girl, 1boy, people, person, crowd, character, text, watermark, signature, speech bubble"


def set_path(series_id: int, key: str):
    location_id, lighting_id = key.split("/")
    return config.series_dir(series_id) / "locations" / bible_mod._slug(location_id) / f"{lighting_id}.png"


def sets_needed(series: Series, chapters: list[Chapter]) -> list[str]:
    """Set keys (location/lighting) these chapters' panels are drawn in, in first-use order."""
    known = bible_mod.sets(series.bible or {})
    out: list[str] = []
    for ch in chapters:
        script = ch.script or {}
        for p in script.get("panels", []):
            loc, lighting = bible_mod.panel_place(series.bible, script, p)
            key = loc and lighting and bible_mod.set_key(loc["id"], lighting["id"])
            if key in known and key not in out:
                out.append(key)
    return out


async def draw_next_set(series: Series, keys: list[str], doing=_quiet) -> bool:
    """Draw one missing location sheet. False if none missing."""
    known = bible_mod.sets(series.bible)
    for key in keys:
        path = set_path(series.id, key)
        if path.exists() or key not in known:
            continue
        loc, lighting = known[key]
        if await draw_next_entry(series, place_entries(series.bible, loc.get("entries") or []), doing):
            return True
        if not set_base(series, key):
            # A place's other lightings are repainted from its first sheet, and darkening a picture
            # works where brightening one doesn't: the brightest lighting is drawn first.
            first = max(loc.get("lightings") or [lighting], key=lambda lt: light_rank(lt.get("tags", "")))
            if light_rank(first.get("tags", "")) > light_rank(lighting.get("tags", "")):
                key, lighting = bible_mod.set_key(loc["id"], first["id"]), first
                path = set_path(series.id, key)
        log.info("draw location sheet %s", key)
        doing(f"drawing {key}")
        job = set_job(series, key, await comfy.design_model(place=True))
        tries = []  # (faults, attempt, file); the first attempt is drawn where the sheet belongs
        for attempt in range(SET_ATTEMPTS):
            out = path if attempt == 0 else path.with_name(f"{path.stem}-try{attempt}.png")
            await comfy.render(job, out)
            # A relit sheet may be dark: its base already shows the place.
            tries.append((sheet_faults(out, dark_ok=job.init_image is not None), attempt, out))
            if not tries[-1][0]:
                break
            log.info("location sheet %s: %s; drawing it again", key, ", ".join(tries[-1][0]))
            job.seed += 1
        best = min(tries, key=lambda t: (len(t[0]), t[1]))[2]
        if best != path:
            best.replace(path)
        for *_, out in tries:
            if out != path:
                out.unlink(missing_ok=True)
        return True
    return False


SET_ATTEMPTS = 3
# Another lighting of a place is its first sheet repainted: graded toward the new light, then redrawn
# this much. At 0.55 the tents, wagons and benches stay where they were and the light is new; at
# 0.7 the place is redesigned.
RELIGHT_DENOISE = 0.55
_DARK_LIGHT = re.compile(r"\b(?:night|midnight|moon\w*|dark\w*|candle\w*|torch\w*|lantern|starlight|"
                         r"dim|pitch[- ]black|underground|cave)\b", re.I)
_LOW_SUN = re.compile(r"\b(?:sunset|sunrise|dusk|dawn|twilight|golden hour|evening|red sky)\b", re.I)
_DAYLIGHT = re.compile(r"\b(?:day\w*|sun\w*|noon|morning|afternoon|bright|clear sky|overcast)\b", re.I)
_WARM_LIGHT = re.compile(r"\b(?:candle\w*|torch\w*|fire\w*|bonfire|lantern|hearth|lamp\w*|ember\w*)\b", re.I)


def light_rank(tags: str) -> int:
    """How bright a lighting is, from its tags: 3 daylight, 2 low sun, 1 other, 0 dark."""
    return 0 if _DARK_LIGHT.search(tags) else 2 if _LOW_SUN.search(tags) else 3 if _DAYLIGHT.search(tags) else 1


def _brightness(path) -> float:
    with Image.open(path) as im:
        return float(np.asarray(im.convert("L")).mean())


def set_base(series: Series, key: str):
    """The sheet another lighting of the same place is repainted from: the brightest one drawn."""
    loc, _ = bible_mod.sets(series.bible)[key]
    drawn = [(light_rank(lt.get("tags", "")), p) for lt in loc.get("lightings") or []
             if bible_mod.set_key(loc["id"], lt["id"]) != key
             and (p := set_path(series.id, bible_mod.set_key(loc["id"], lt["id"]))).exists()]
    return max(drawn, key=lambda d: (d[0], _brightness(d[1])))[1] if drawn else None


# Color the base sheet is multiplied by before it is repainted, per kind of light.
_GRADES = {"dark": (0.25, 0.28, 0.42), "dark_warm": (0.42, 0.3, 0.2), "low_sun": (1.0, 0.72, 0.48)}


def relight_start(base, lighting: dict):
    """The base sheet graded toward a lighting (darker and bluer for night), as the starting image
    for that lighting's sheet; the repaint keeps the place and draws the light."""
    tags = lighting.get("tags", "")
    rank = light_rank(tags)
    kind = ("dark_warm" if _WARM_LIGHT.search(tags) and not re.search(r"\bnight\b", tags, re.I) else "dark") \
        if rank == 0 else "low_sun" if rank == 2 else None
    out = base.parent / "views" / f"relit_{lighting['id']}_{base.stem}_{base.stat().st_mtime_ns}.png"
    if not out.exists():
        out.parent.mkdir(exist_ok=True)
        for old in out.parent.glob(f"relit_{lighting['id']}_*.png"):
            old.unlink()
        with Image.open(base) as im:
            a = np.asarray(im.convert("RGB"), dtype=np.float32) / 255
        if kind:
            a = a * np.array(_GRADES[kind])
        elif rank == 3 and a.mean() < 0.35:
            a = a ** 0.6  # a day repainted from a darker sheet
        Image.fromarray((np.clip(a, 0, 1) * 255).astype(np.uint8)).save(out)
    return out
TOO_DARK = 25  # mean brightness (0-255) below which a sheet doesn't show its place


def sheet_faults(path, dark_ok: bool = False) -> list[str]:
    """What makes a location sheet unusable as the picture of its place."""
    faults = []
    if cut_out(path):
        faults.append("a cut-out on white")
    if not dark_ok and _brightness(path) < TOO_DARK:
        faults.append("too dark")
    return faults


def cut_out(path, band: float = 0.03, share: float = 0.35) -> bool:
    """True when a picture's edges are mostly blank white: the place was drawn as a cut-away
    diorama or a vignette on paper, not as a full background."""
    with Image.open(path) as im:
        a = im.convert("L")
        w, h = a.size
        bw, bh = max(1, int(w * band)), max(1, int(h * band))
        edges = [a.crop(box) for box in ((0, 0, w, bh), (0, h - bh, w, h), (0, 0, bw, h), (w - bw, 0, w, h))]
        white = sum(sum(e.histogram()[235:]) for e in edges)
        return white / sum(e.width * e.height for e in edges) > share


def set_job(series: Series, key: str, design: comfy.Design | None = None) -> comfy.Job:
    loc, lighting = bible_mod.sets(series.bible)[key]
    style = series.bible.get("style", {})
    model_positive, model_negative = model_tags()
    things = place_entries(series.bible, loc.get("entries") or [])
    world, world_negative = setting(style, loc)
    theme = themes.get(series.theme)
    seed = versions.seed(set_path(series.id, key), f"{series.id}:{key}")
    if design:
        job = comfy.Job(positive=design_set_prompt(series.bible, theme, loc, lighting),
                        negative=_join(DESIGN_NEGATIVE, world_negative, "people, person, 1girl, 1boy", SET_DESIGN_NEGATIVE),
                        width=SET_SIZE[0], height=SET_SIZE[1], seed=seed, design=design)
    else:
        job = comfy.Job(
            positive=_join(without_person_detail(style.get("positive_prefix", "")), model_positive, theme.positive,
                           world, SET_FRAMING,
                           place_tags(loc, "establishing"), entry_tags(series.bible, things), lighting.get("tags", "")),
            negative=_join(style.get("negative", ""), model_negative, theme.negative, world_negative, SET_NEGATIVE,
                           VEHICLE_INSIDE_NEGATIVE if vehicle_inside(loc) else ""),
            width=SET_SIZE[0], height=SET_SIZE[1], seed=seed, sampling=comfy.QUALITY_SAMPLING,
        )
    if base := set_base(series, key):
        # The same place in another light: its first sheet, repainted.
        job.init_image, job.denoise = set_start(relight_start(base, lighting), *SET_SIZE), RELIGHT_DENOISE
    return job


# ---- Places and things in sentences (comfy.Design models) --------------------------------
# These models read plain sentences as well as tags: a place or thing is described by its name and
# tags, which the bible already has, in a sentence that says what the picture is.

DESIGN_QUALITY = "masterpiece, best quality, score_7, safe"
# A small room is otherwise often drawn as a cut-away diorama on white (see cut_out).
SET_DESIGN_NEGATIVE = "white background, simple background, border, frame, cutaway, isometric, diorama"
DESIGN_NEGATIVE = ("worst quality, low quality, score_1, score_2, score_3, artist name, blurry, jpeg artifacts, "
                   "text, watermark, signature")


def _place_world(style: dict, loc: dict) -> str:
    """The world a place is in, in words ("medieval, european fantasy"), without clothes."""
    world = setting(style, loc)[0]
    return ", ".join(t for t in _split(world) if not re.search(r"\b(?:clothes|clothing)\b", t, re.I))


def _place_phrase(loc: dict) -> str:
    """What a place is, in words: its name, or for the inside of a vehicle, what these models need
    to draw it ("the inside of a carriage")."""
    name = loc.get("name") or loc["id"].replace("_", " ")
    if vehicle_inside(loc):
        vehicle = (_VEHICLE.search(f"{loc['id'].replace('_', ' ')} {name}") or _VEHICLE.search(loc.get("tags", "")))
        return f"the cramped inside of a {vehicle.group(0).lower()}, seen from inside"
    return name


def design_set_prompt(bible: dict, theme: themes.Theme, loc: dict, lighting: dict) -> str:
    style = bible.get("style", {})
    phrase = _place_phrase(loc)
    what = phrase[0].upper() + phrase[1:] if vehicle_inside(loc) else f"{phrase}, the place itself"
    world = _place_world(style, loc)
    things = entry_tags(bible, place_entries(bible, loc.get("entries") or []))
    return (f"{_tags_once(DESIGN_QUALITY, 'no humans, scenery', without_person_detail(style.get('positive_prefix', '')), theme.positive)}.\n"
            f"{what}{f' ({world})' if world else ''}, as an empty background with no people, the whole place "
            f"clearly visible: "
            f"{_join(place_tags(loc, 'establishing'), things)}. "
            f"Light: {lighting.get('tags', '')}.")


def _plain_word(tags: str) -> str:
    """The first tag, the model's plain word for a thing ("ring", "sword")."""
    return next(iter(_split(tags)), "thing")


def design_entry_prompt(bible: dict, category: str, entry: dict) -> tuple[str, str]:
    """(positive, negative) for a picture of a thing: one of it, whole, on a plain background."""
    style = bible.get("style", {})
    tags = _join(entry_tags(bible, entry.get("parts") or []), entry.get("tags", ""))
    word = _plain_word(entry.get("tags", ""))
    # Quoted words ('Medicine' Bottle) get written into the picture as a caption.
    name = re.sub(r"[\"'‘’“”]", "", entry.get("name") or entry["id"].replace("_", " "))
    rendering = without_person_detail(style.get("positive_prefix", ""))
    if bible_mod.is_overlay(category, entry):
        return (f"{_tags_once(DESIGN_QUALITY, 'no humans, glowing, simple background, black background', rendering)}.\n"
                f"One flat {word} ({name}) seen straight on, glowing on a plain black background: {tags}. "
                f"Nothing else in the picture.",
                _join(DESIGN_NEGATIVE, "white background, gradient background, people, floor, shadow"))
    world = plain_era(setting(style)[0])
    return (f"{_tags_once(DESIGN_QUALITY, 'no humans, still life, simple background, white background', rendering)}.\n"
            f"One single {word} only ({name}){f', {world}' if world else ''}: {tags}. "
            f"The whole {word} is centered and fully in view, on a plain white background, nothing else in the picture.",
            _join(DESIGN_NEGATIVE, "people, hands, multiple views, two, pair, collection",
                  unasked(FANCY_NEGATIVE, tags)))


def set_start(plate, width: int, height: int):
    """The location sheet cropped and scaled to a panel's size, as the panel's starting image."""
    out = plate.parent / "views" / f"{plate.stem}_{width}x{height}_{plate.stat().st_mtime_ns}.png"
    if not out.exists():
        out.parent.mkdir(exist_ok=True)
        for old in out.parent.glob(f"{plate.stem}_{width}x{height}_*.png"):
            old.unlink()
        with Image.open(plate) as im:
            ImageOps.fit(im.convert("RGB"), (width, height), Image.Resampling.LANCZOS).save(out)
    return out


# ---- GPU: entry pictures ------------------------------------------------------------------
# Bible entries (item, ability, faction, race, monster, ...) get a picture, drawn from the smallest
# pieces up: an entry's parts before the entry, entries before the looks, locations and panels that
# show them. Each picture's prompt carries the tags of its parts. An ability or other entry without
# a look of its own (a sword style, a breathing method) gets none: see bible_mod.has_picture.

# Kinds a comfy.Design model draws when one is installed: one thing on a plain background. Figures,
# creatures and abilities in use stay with the checkpoint: their sheets are laid out for the
# character references (OpenPose, IP-Adapter), which only SDXL has.
DESIGN_KINDS = ("object", "single")
ENTRY_SHEET = {"items": "object", "materials": "object", "monsters": "creature", "animals": "creature",
               "races": "figure", "factions": "figure", "abilities": "in_use", "others": "single"}
# One object, painted inside a box (sheets.OBJECT_COMPACT) or a band a long weapon fits: views of
# an object look alike, and on a plain background the model lays out rows of variations anyway.
OBJECT_FRAMING = "no humans, still life, object focus, simple background"
OBJECT_NEGATIVE = ("multiple views, reference sheet, multiple objects, variations, collection, animal, creature, "
                   "monster, eyes, face, tentacles")
_LONG_OBJECT = re.compile(r"\b(?:\w*swords?|spears?|lances?|halberds?|pikes?|polearms?|staffs?|staves|scythes?|"
                          r"bows?|scepters?|rods?)\b", re.I)
# What the image model adds to any object of a fantasy world; left out when the tags ask for it,
# so a sword the text just calls a sword is the common one of its era.
FANCY_NEGATIVE = ("ornate, fantasy weapon, jagged blade, spikes, glowing, magic, gem, jewel, gold trim, filigree, "
                  "runes")
CREATURE_FRAMING = ("no humans, multiple views, reference sheet, full body, from front, from side, from behind, "
                    "simple background, white background")
# An ability is drawn in use, like a faction on a member: its owner (or anyone) with its effect.
ABILITY_FRAMING = "solo, upper body, simple background, dark background"
EFFECT_WEIGHT = 1.2  # more pulls the person toward a girl
ABILITY_NEGATIVE = ("multiple views, reference sheet, multiple boys, multiple girls, text, watermark, signature, "
                    "speech bubble")
# A system window, seal or mark on its own, one of it (in the middle box, like an object). No setting
# tags: "medieval clothes" dresses a hologram of a body as a robed warrior.
OTHER_FRAMING = "no humans, simple background"
OTHER_NEGATIVE = "multiple views, multiple figures, female, breasts, armor, clothes, robe, ornate, weapon"
# An overlay glows on a plain background, which the letterer takes out (lettering.overlay_cutout).
OVERLAY_FRAMING = "no humans, glowing, simple background"
OVERLAY_NEGATIVE = "white background, gradient background, floor, shadow"
ENTRY_NEGATIVE = ("1girl, 1boy, people, person, hands, holding, text, watermark, signature, speech bubble, "
                  "detailed background, scenery")
FIGURE_WEIGHT = 0.2  # a race's or faction's figure sheet as a hint for a character's body sheet


def entry_path(series_id: int, category: str, entry_id: str):
    return config.series_dir(series_id) / "entries" / category / f"{bible_mod._slug(entry_id)}.png"


def entry_tags(bible: dict, ids: list[str]) -> str:
    """Tags of these entries and all their parts, parts first, each tag once."""
    known = bible_mod.entries(bible)
    tags = [t for eid in bible_mod.smallest_first(bible, ids) for t in _split(known[eid][1].get("tags", ""))]
    return ", ".join(dict.fromkeys(tags))


def look_entries(bible: dict, ids: list[str]) -> list[str]:
    """The entries a person is drawn with: their race and worn items. An item that would end up in
    the hands is left out with its parts (it comes from the pose instead), and so is jewelry (see
    without_jewelry). A faction only brings its
    race: its colors and uniform would override the look's own outfit, which already says what the
    person wears."""
    known = bible_mod.entries(bible)
    out = []
    for eid in ids:
        if eid not in known:
            continue
        if known[eid][0] == "factions":
            out += [pid for pid in bible_mod.smallest_first(bible, [eid]) if known[pid][0] == "races"]
        elif not _HELD_ITEM.search(known[eid][1].get("tags", "")) and not is_jewelry(known[eid][1]):
            out.append(eid)
    return list(dict.fromkeys(out))


def worn_entry_tags(bible: dict, ids: list[str]) -> str:
    return entry_tags(bible, look_entries(bible, ids))


def place_entries(bible: dict, ids: list[str]) -> list[str]:
    """The entries of a location that belong in a picture of the place: things, not people. A
    faction or race listed there would put its members (hooded figures, masks) into the empty
    location sheet and onto everyone in its panels."""
    known = bible_mod.entries(bible)
    return [eid for eid in ids if eid in known and ENTRY_SHEET.get(known[eid][0]) != "figure"]


def entries_needed(series: Series, chapters: list[Chapter]) -> list[str]:
    """Entry ids shown by these chapters' panels, by their cast's looks, or in their locations."""
    bible = series.bible or {}
    looks = bible_mod.looks(bible)
    out: list[str] = []
    for ch in chapters:
        script = ch.script or {}
        for p in script.get("panels", []):
            out += p.get("entries") or []
            out += [c["entry"] for c in p.get("creatures") or []]
            for m in p.get("cast", []):
                out += (looks.get(m["look"], ({}, {}))[1]).get("entries") or []
            loc, _ = bible_mod.panel_place(bible, script, p)
            out += place_entries(bible, (loc or {}).get("entries") or [])
    return list(dict.fromkeys(out))


def members_sex(bible: dict, entry_id: str) -> str | None:
    """"boy" or "girl" when most characters whose looks show this entry (a faction's members, a
    race's people) are; a figure drawn without a sex tag is drawn as a girl."""
    people = [_person(look.get("appearance_tags", ""), char.get("gender", ""))
              for char, look in bible_mod.looks(bible).values() if entry_id in (look.get("entries") or [])]
    people = [p for p in people if p]
    if not people:
        return None
    top = max(set(people), key=people.count)
    return top if people.count(top) * 2 > len(people) else None


def ability_user(bible: dict, entry: dict) -> tuple[str, str | None]:
    """Who an ability's picture shows using it: (tags, look id) of its owner as they look now, or
    ("", None) for anyone."""
    owner = next((c for c in bible.get("characters", []) if c["id"] == entry.get("owner")), None)
    if owner is None:
        return "", None
    look = bible_mod.latest_look(owner)
    sex = {"boy": "1boy, male focus", "girl": "1girl"}.get(
        _person(look.get("appearance_tags", ""), owner.get("gender", "")) or "", "")
    return _join(sex, look_tags(owner, look)), look["id"]


async def draw_next_entry(series: Series, ids: list[str], doing=_quiet) -> bool:
    """Draw one missing entry picture, parts first. False if none missing."""
    bible = series.bible
    known = bible_mod.entries(bible)
    style = bible.get("style", {})
    model_positive, model_negative = model_tags()
    world, world_negative = setting(style)
    for eid in bible_mod.smallest_first(bible, ids):
        category, e = known[eid]
        path = entry_path(series.id, category, eid)
        if path.exists() or not bible_mod.has_picture(category, e):
            continue
        kind = ENTRY_SHEET.get(category, "single")
        if kind in DESIGN_KINDS and (design := await comfy.design_model()):
            positive, negative = design_entry_prompt(bible, category, e)
            log.info("draw %s picture %s with %s", category, eid, design.unet)
            doing(f"drawing {eid}")
            await comfy.render(comfy.Job(positive=positive, negative=negative, width=sheets.OBJECT_SIZE[0],
                                         height=sheets.OBJECT_SIZE[1], design=design,
                                         seed=versions.seed(path, f"{series.id}:{category}:{eid}")), path)
            return True
        # The entry's own tags last: parts set up what it is made of, it says what it is.
        tags = _join(entry_tags(bible, e.get("parts") or []), e.get("tags", ""))
        prefix = _join(style.get("positive_prefix", ""), model_positive, world)
        negative = _join(style.get("negative", ""), model_negative, world_negative)
        if kind == "figure":
            sex = {"boy": "1boy, male focus", "girl": "1girl"}.get(_person(tags) or members_sex(bible, eid) or "", "")
            job = comfy.Job(
                positive=_join(prefix, sex, BODY_FRAMING, worn_only(tags)), negative=_join(negative, REF_NEGATIVE),
                width=sheets.BODY.width, height=sheets.BODY.height, control=await _openpose(sheets.BODY),
                canvas_mask=sheets.draw_mask(sheets.BODY, config.DATA_DIR / "poses"),
            )
        elif kind == "object":
            positive = _join(without_person_detail(style.get("positive_prefix", "")), model_positive,
                             plain_era(world), OBJECT_FRAMING, tags)
            box = sheets.OBJECT_LONG if _LONG_OBJECT.search(e.get("tags", "")) else sheets.OBJECT_COMPACT
            job = comfy.Job(
                positive=positive,
                negative=_join(negative, ENTRY_NEGATIVE, OBJECT_NEGATIVE, unasked(FANCY_NEGATIVE, positive)),
                width=sheets.OBJECT_SIZE[0], height=sheets.OBJECT_SIZE[1],
                canvas_mask=sheets.draw_box_mask(*sheets.OBJECT_SIZE, box, config.DATA_DIR / "poses"),
            )
        elif kind == "creature":
            job = comfy.Job(
                positive=_join(prefix, CREATURE_FRAMING, tags), negative=_join(negative, ENTRY_NEGATIVE),
                width=sheets.OBJECT.width, height=sheets.OBJECT.height,
                canvas_mask=sheets.draw_mask(sheets.OBJECT, config.DATA_DIR / "poses"),
            )
        elif kind == "in_use":
            # Weighted, or the person takes over and the effect is barely there.
            user, look_id = ability_user(bible, e)
            positive = _join(prefix, ABILITY_FRAMING, f"({tags}:{EFFECT_WEIGHT})", user)
            job = comfy.Job(
                positive=positive,
                negative=_join(negative, ABILITY_NEGATIVE, sex_negative([_person(user)] if user else [], positive)),
                width=SET_SIZE[0], height=SET_SIZE[1],
            )
            if look_id and (face := ref_paths(series.id, look_id)[0]).exists():
                # The owner's face sheet keeps them who they are; tags alone turn a slight boy into a girl.
                views = sheets.views(face, sheets.FACE)
                job.refs = [comfy.Ref([views["front"], views["three_quarter"]], face=True, weight=0.4)]
        else:
            overlay = bible_mod.is_overlay(category, e)
            positive = _join(without_person_detail(style.get("positive_prefix", "")), model_positive,
                             OVERLAY_FRAMING if overlay else OTHER_FRAMING, tags)
            job = comfy.Job(
                positive=positive,
                negative=_join(style.get("negative", ""), model_negative, ENTRY_NEGATIVE,
                               unasked(OTHER_NEGATIVE, positive), OVERLAY_NEGATIVE if overlay else ""),
                width=sheets.OBJECT_SIZE[0], height=sheets.OBJECT_SIZE[1],
                canvas_mask=sheets.draw_box_mask(*sheets.OBJECT_SIZE, sheets.OBJECT_COMPACT, config.DATA_DIR / "poses"),
            )
        job.seed = versions.seed(path, f"{series.id}:{category}:{eid}")
        job.sampling = comfy.QUALITY_SAMPLING
        log.info("draw %s picture %s", category, eid)
        doing(f"drawing {eid}")
        await comfy.render(job, path)
        return True
    return False


# ---- GPU: panels ------------------------------------------------------------------------

def panel_size(shot: str) -> tuple[int, int]:
    if shot in ("establishing", "wide"):
        return 1216, 832
    return config.PANEL_W, config.PANEL_H


# No (tag:weight) here: weighted negatives burn Illustrious panels into a yellow, scratchy mess.
PANEL_NEGATIVE = ("text, speech bubble, watermark, signature, multiple views, reference sheet, character sheet, "
                  "split screen, multiple panels, collage, comic, 4koma, panel border")
# Style tags that mean a page of panels to the image model ("comic" is the danbooru tag for one);
# a panel is a single picture.
_PAGE_TAG = re.compile(r"\b(?:comic|webtoon|manga|koma|panels?)\b", re.I)


def single_picture(tags: str) -> str:
    return ", ".join(t for t in _split(tags) if not _PAGE_TAG.search(t))

_COUNT_TAG = re.compile(r"\b(?:\d+|one|two|three|four)\s*(?:boy|girl)s?\b|\bmultiple (?:boys|girls)\b|\bsolo\b(?! focus)", re.I)


def _person(tags: str, gender: str = "") -> str | None:
    """"boy", "girl", or None when one person's sex can't be told from their tags or gender."""
    if m := re.search(r"\b1(girl|boy)\b", tags):
        return m.group(1)
    for text in (gender, tags):
        if re.search(r"\b(female|woman|girl)\b", text, re.I):
            return "girl"
        if re.search(r"\b(male|man|boy)\b", text, re.I):
            return "boy"
    return None


def count_tags(people: list[str | None]) -> str:
    """Danbooru people-count tags ("1girl, 2boys"), or "" when anyone's sex is unknown."""
    if not people or None in people:
        return ""
    girls, boys = people.count("girl"), people.count("boy")
    tags = [f"{n}{kind}{'s' if n > 1 else ''}" for n, kind in ((girls, "girl"), (boys, "boy")) if n]
    return ", ".join(tags + (["solo"] if len(people) == 1 else []))


def _split(tags: str) -> list[str]:
    return [t.strip() for t in tags.split(",") if t.strip()]


def _without_counts(tags: str) -> str:
    return ", ".join(t for t in (_COUNT_TAG.sub("", t).strip() for t in _split(tags)) if t)


_BACK = re.compile(r"\b(?:from behind|back view|facing away|back turned)\b", re.I)
_SIDE = re.compile(r"\b(?:from side|profile|side view|looking to the side)\b", re.I)


def view_angle(tags: str) -> str:
    """Which sheet view ("front", "side", "back") fits a panel's pose and camera tags best."""
    return "back" if _BACK.search(tags) else "side" if _SIDE.search(tags) else "front"


_LEGWEAR = re.compile(r"\b(?:pants|trousers|breeches|hose|leggings|slacks)\b", re.I)


def sex_negative(people: list[str | None], positive: str) -> str:
    """Negative tags that keep boys boys, when everyone drawn is a boy.

    Sheet framing, tunics and robes pull young men toward girls: long hair in profile, skirts, bare
    thighs under "breeches". Nothing the positive prompt asks for is negated.
    """
    if not people or any(p != "boy" for p in people):
        return ""
    tags = ["1girl", "female", "breasts", "skirt", "miniskirt"]
    if _LEGWEAR.search(positive):
        tags += ["bare legs", "thighs"]
    if len(people) == 1 and re.search(r"\bshort hair\b", positive, re.I):
        tags.append("long hair")
    return unasked(", ".join(tags), positive)


# How many of a location's tags a panel gets, per shot (None: all). The closer the shot, the less
# of the place is in view; its full list would put doors, benches and walls into every close-up.
PLACE_TAGS = {"establishing": None, "wide": None, "medium": 3, "over-the-shoulder": 3, "action": 3,
              "close-up": 0, "extreme close-up": 0}


def place_tags(loc: dict, shot: str) -> str:
    n = PLACE_TAGS.get(shot, 3)
    tags = _split(without_vehicle(loc.get("tags", "")) if vehicle_inside(loc) else loc.get("tags", ""))
    return ", ".join(tags if n is None else tags[:n])


# Inside a vehicle, its name draws the vehicle itself, from outside, standing in the room ("bouncing
# carriage", "open carriage door behind"). The inside of one is drawn as the small room it is.
_VEHICLE = re.compile(r"\b(?:(?:horse[- ]drawn|wooden|travel(?:ing)?|covered)\s+)*"
                      r"(?:carriage|wagon|cart|coach|stagecoach|caravan)s?(?:'s)?\b", re.I)
_DANGLING = re.compile(r"(?:\s+\b(?:of|in|on|with|from|inside|at|the|a|an|to|by)\b)+$", re.I)
VEHICLE_INSIDE_NEGATIVE = ("wagon wheel, wheels, horse, carriage exterior, outdoors, road, hallway, corridor, "
                           "high ceiling, large room")


def vehicle_inside(loc: dict | None) -> bool:
    """True for the inside of a carriage, wagon or the like: an indoor place named after one."""
    if not loc:
        return False
    name = f"{loc.get('id', '')} {loc.get('name', '')}".replace("_", " ")
    return bool(_VEHICLE.search(name) or _VEHICLE.search(loc.get("tags", ""))) and bool(
        re.search(r"\b(?:indoors|interior|inside)\b", f"{name}, {loc.get('tags', '')}", re.I))


def without_vehicle(tags: str) -> str:
    """Tags with the vehicle's name taken out ("standing at open carriage door" -> "standing at open door")."""
    out = []
    for t in _split(tags):
        t = re.sub(r"\s{2,}", " ", _VEHICLE.sub("", t)).strip()
        t = _DANGLING.sub("", " " + t).strip()
        if t and t.lower() not in ("interior", "inside", "empty"):
            out.append(t)
    return ", ".join(out)


def panel_people(panel: dict) -> list[dict]:
    """Everyone drawn in a panel, cast first, then extras and creatures, each with a position; their
    regions (masks) follow this order."""
    return [*panel.get("cast", []), *(panel.get("extras") or []), *(panel.get("creatures") or [])]


def panel_entries(bible: dict, panel: dict) -> list[str]:
    """The panel's entries whose tags go into its prompt: not its creatures (they have their own
    region) and not overlays (the letterer pastes their picture over the panel)."""
    known = bible_mod.entries(bible)
    creatures = {c["entry"] for c in panel.get("creatures") or []}
    return [eid for eid in panel.get("entries") or []
            if eid in known and eid not in creatures and not bible_mod.is_overlay(*known[eid])]


def panel_overlays(series: Series, panel: dict) -> list:
    """Pictures of the system windows and holograms a panel shows, to paste over it."""
    known = bible_mod.entries(series.bible or {})
    out = []
    for eid in panel.get("entries") or []:
        if eid in known and bible_mod.is_overlay(*known[eid]):
            path = entry_path(series.id, known[eid][0], eid)
            if path.exists():
                out.append(path)
    return out


# A creature's sheet as its reference: a little stronger than a person's body sheet, as nothing else
# (no face reference, no look) tells the model what it looks like.
CREATURE_WEIGHT = 0.35


# How much a person's region prompt weighs against the main prompt there. At 1.0 two-shots often
# lose a person; lower, the main prompt keeps the composition and the region still sorts out who
# has which hair and clothes.
REGION_STRENGTH = 0.5


CLOSE_SHOTS = ("close-up", "extreme close-up")
_LIGHT_SOURCE = re.compile(r"\s+(?:through|from|between|behind|over|across|under|on|off)\s+.*$", re.I)


def light_only(tags: str) -> str:
    """Lighting tags without where the light comes from: in a close-up, "light through plank gaps"
    puts planks in front of the face."""
    return ", ".join(dict.fromkeys(_LIGHT_SOURCE.sub("", t) for t in _split(tags)))
# A face filling a tall panel is otherwise drawn as a grid of faces or a strip of shots.
CLOSE_FRAMING = {"close-up": "portrait, upper body", "extreme close-up": "portrait"}


# Hair colors, and the ones close enough to be drawn for each other (light brown, platinum blonde).
HAIR_COLORS = {"black": "black hair", "brown": "brown hair", "blonde": "blonde hair",
               "red": "red hair, orange hair", "white": "white hair, grey hair, silver hair",
               "pink": "pink hair", "blue": "blue hair", "green": "green hair", "purple": "purple hair"}
_HAIR_NEAR = {"black": {"brown"}, "brown": {"black", "blonde"}, "blonde": {"brown", "white"},
              "white": {"blonde"}}
_HAIR_WORD = {"ginger": "red", "auburn": "red", "orange": "red", "grey": "white", "gray": "white",
              "silver": "white", "platinum": "white", "golden": "blonde", "yellow": "blonde", "blond": "blonde"}


def hair_color(tags: str) -> str | None:
    for m in re.finditer(r"\b(\w+)\s+hair\b", tags, re.I):
        word = m.group(1).lower()
        color = _HAIR_WORD.get(word, word)
        if color in HAIR_COLORS:
            return color
    return None


def hair_negative(persons: list[str]) -> str:
    """The hair colors nobody in the picture has (nor one close to theirs), to negate: brown hair
    drifted to orange and red from panel to panel. Nothing when anyone's hair color is unknown."""
    colors = [hair_color(p) for p in persons]
    if not colors or None in colors:
        return ""
    kept = set(colors).union(*(_HAIR_NEAR.get(c, set()) for c in colors))
    return ", ".join(tags for c, tags in HAIR_COLORS.items() if c not in kept)


def extra_people_negative(people: list[str | None]) -> str:
    """Negative tags for one person more than the panel draws: the same person twice (or a third
    one in a two-shot) is the checkpoint's commonest mistake."""
    if not people or None in people:
        return ""
    boys, girls = people.count("boy"), people.count("girl")
    tags = ["clone", "crowd"]
    if len(people) == 1:
        tags += ["multiple boys"] if boys else ["multiple girls"]
    if boys:
        tags.append(f"{boys + 1}boys")
    if girls:
        tags.append(f"{girls + 1}girls")
    return ", ".join(tags)


# A panel follows the ones before it: the last panel of the same scene that showed a character alone
# is a reference for that character (in their region). Tags and sheets alone gave them other clothes
# in every panel.
# (The face sheet's bust as the clothes reference of close-ups washed them out into pastel.)
CONTINUITY_WEIGHT = 0.25


def earlier_panel(ch: Chapter, i: int, look_id: str):
    """The last drawn panel before panel i, in its scene, that shows only this look. Not a close-up:
    it carries the clothes, and its face-sized details spread (a streak of blood in the hair turned
    the hair orange in the panels after it)."""
    panels = ch.script["panels"]
    here = (panels[i].get("scene"), panels[i].get("location"))  # scripts before scenes had a location
    for j in range(i - 1, -1, -1):
        p = panels[j]
        if (p.get("scene"), p.get("location")) != here:
            continue
        if p.get("shot") in CLOSE_SHOTS:
            continue
        if [m["look"] for m in p.get("cast", [])] == [look_id] and (path := panel_path(ch, j)).exists():
            return path
    return None


def panel_job(series: Series, ch: Chapter, i: int) -> comfy.Job:
    bible = series.bible
    panel = ch.script["panels"][i]
    known = bible_mod.looks(bible)
    style = bible.get("style", {})
    theme = themes.get(series.theme)
    shot = panel.get("shot", "")
    w, h = panel_size(shot)

    cast = panel.get("cast", [])
    extras = panel.get("extras") or []
    creatures = panel.get("creatures") or []
    known_entries = bible_mod.entries(bible)
    masks = comfy.region_masks([m.get("position", "center") for m in panel_people(panel)], w, h,
                               config.series_dir(series.id) / "masks")
    # Counts come from who is actually drawn; the script's own count tags are often wrong.
    people = [_person(known[m["look"]][1].get("appearance_tags", ""), known[m["look"]][0].get("gender", ""))
              for m in cast] + [_person(e.get("tags", "")) for e in extras]
    counts = count_tags(people)
    if creatures:
        # "solo" would drop the creature; without people it is a picture of the creature alone.
        counts = ", ".join(t for t in _split(counts) if t != "solo") if people else "no humans"
    art = panel.get("art_prompt", "")
    if counts:
        art = _without_counts(art)
    # Drop art tags that repeat the style or a cast look; they only add weight to what is already there.
    repeated = {t.lower() for t in _split(style.get("positive_prefix", ""))}
    for m in cast:
        look = known[m["look"]][1]
        repeated |= {t.lower() for t in _split(f"{look.get('appearance_tags', '')}, {look.get('outfit_tags', '')}")}
    art = ", ".join(t for t in _split(art) if t.lower() not in repeated)
    loc, lighting = bible_mod.panel_place(bible, ch.script, panel)
    inside = without_vehicle if vehicle_inside(loc) else (lambda tags: tags)
    art = inside(art)
    world, world_negative = setting(style, loc)
    model_positive, model_negative = model_tags()
    prefix = _join(single_picture(style.get("positive_prefix", "")), model_positive, theme.positive, world)
    backdrop = theme.backdrop.get(shot, "")
    scene = [backdrop]
    if loc:
        scene.append(place_tags(loc, shot))
        if shot in ("establishing", "wide"):
            scene.append(entry_tags(bible, place_entries(bible, loc.get("entries") or [])))
    if lighting:
        scene.append(light_only(lighting.get("tags", "")) if shot in CLOSE_SHOTS else lighting.get("tags", ""))

    persons = []  # each drawn person's tags, in panel_people order
    refs = []
    for m, mask in zip(cast, masks):
        char, look = known[m["look"]]
        # A held item comes from the pose; outfit items would be put in the hands of every panel.
        pose = modest(m.get("pose", "")) if is_minor(char) else m.get("pose", "")
        tags = _join(look_tags(char, look), worn_entry_tags(bible, look.get("entries") or []), inside(pose))
        persons.append(tags)
        face, body = ref_paths(series.id, m["look"])
        angle = view_angle(f"{m.get('pose', '')}, {panel.get('art_prompt', '')}")
        if face.exists():
            views = sheets.views(face, sheets.FACE)
            # Two angles average into a steadier identity than one.
            pick = ["side", "three_quarter"] if angle == "side" else ["front", "three_quarter"]
            refs.append(comfy.Ref(list(dict.fromkeys(views[v] for v in pick)), face=True, weight=0.4, mask=mask))
        if body.exists() and shot not in CLOSE_SHOTS:
            # Not in close-ups: a full figure against "close-up" in a tall panel makes the model
            # split it into a collage of several panels.
            view = sheets.views(body, sheets.BODY)[angle if angle in sheets.BODY.views else "front"]
            refs.append(comfy.Ref([view], face=False, weight=0.25, end_at=0.5, mask=mask))
        if earlier := earlier_panel(ch, i, m["look"]):
            # The character as last drawn in this scene: same clothes, state and light as before.
            refs.append(comfy.Ref([earlier], face=False, weight=CONTINUITY_WEIGHT, end_at=0.6, mask=mask))
    persons += [appearance(inside(e.get("tags", ""))) for e in extras]
    for c, mask in zip(creatures, masks[len(cast) + len(extras):]):
        category, entry = known_entries[c["entry"]]
        persons.append(_join(entry_tags(bible, [c["entry"]]), inside(c.get("pose", ""))))
        sheet = entry_path(series.id, category, c["entry"])
        if sheet.exists():
            angle = view_angle(f"{c.get('pose', '')}, {panel.get('art_prompt', '')}")
            view = sheets.views(sheet, sheets.OBJECT)[angle if angle in sheets.OBJECT.views else "front"]
            refs.append(comfy.Ref([view], face=False, weight=CREATURE_WEIGHT, end_at=0.5, mask=mask))

    # Everyone is in the main prompt, which sets up the composition (regions alone lose a person
    # from a two-shot). With more than one person, each also gets their own region, where their
    # tags outweigh everyone else's, so hair, clothes and sex bleed far less.
    parts = [prefix, counts, CLOSE_FRAMING.get(shot, "") if cast else "", art]
    for m, person in zip(panel_people(panel), persons):
        side = "" if len(persons) == 1 else f"{m.get('position', 'center')} side, "
        parts.append(f"({side}{_without_counts(person) if counts else person})")
    regions = []
    if len(persons) > 1:
        for person, sex, mask in zip(persons, people + [None] * len(creatures), masks):
            own = {"boy": "1boy", "girl": "1girl"}.get(sex or "", "")
            regions.append(comfy.Region(_join(prefix, own, _without_counts(person) if sex else person,
                                              *scene), mask, REGION_STRENGTH))
    parts.append(entry_tags(bible, panel_entries(bible, panel)))
    parts += scene
    positive = _join(*parts)
    job = comfy.Job(
        positive=positive,
        negative=_join(style.get("negative", ""), model_negative, theme.negative, world_negative, PANEL_NEGATIVE,
                       VEHICLE_INSIDE_NEGATIVE if vehicle_inside(loc) else "",
                       "" if creatures else unasked(extra_people_negative(people), positive),
                       MINOR_NEGATIVE if any(is_minor(known[m["look"]][0]) for m in cast) else "",
                       sex_negative(people, _join(positive, *persons)),
                       unasked(JEWELRY_NEGATIVE, _join(positive, *persons)) if cast else "",
                       "" if creatures else unasked(hair_negative(persons), _join(positive, *persons))),
        width=w, height=h,
        seed=versions.seed(panel_path(ch, i), f"{series.id}:{ch.number}:{i}"),
        refs=refs, regions=regions,
    )
    plate = loc and lighting and set_path(series.id, bible_mod.set_key(loc["id"], lighting["id"]))
    if plate and plate.exists():
        # The location sheet carries the place's architecture, materials and light over; the
        # closer the shot, the less of the place is in view and the less it weighs.
        if weight := theme.set_weight.get(shot, SET_WEIGHT.get(shot, 0.3)):
            refs.append(comfy.Ref([plate], face=False, weight=weight, end_at=0.6))
        if shot in ("establishing", "wide"):
            # Wide shots start from the sheet itself: the same place, with room for the people.
            job.init_image = set_start(plate, w, h)
            job.denoise = SET_DENOISE_WITH_PEOPLE if people or creatures else SET_DENOISE
    return job


_CROWD = re.compile(r"\b(?:figures?|people|crowd|silhouettes?|someone|passers?-?by)\b", re.I)


def design_panel_job(series: Series, ch: Chapter, i: int, design: comfy.Design,
                     layout: bool = False) -> comfy.Job | None:
    """A panel without cast or creatures (a close-up of a thing, an empty place, a crowd), drawn with
    the design model, which follows the script's description far better; None for other panels,
    which need the characters' references.

    layout=True: any panel, its cast described by name, look and pose, as the layout the checkpoint
    then repaints with their references (see render_next_panel)."""
    panel = ch.script["panels"][i]
    if (panel.get("cast") or panel.get("creatures")) and not layout:
        return None
    bible = series.bible
    if layout:
        looks = bible_mod.looks(bible)
        known_entries = bible_mod.entries(bible)
        described = [{"position": m.get("position", "center"), "tags": _join(
            f"{m.get('position', 'center')}: {looks[m['look']][0].get('name', '')}",
            look_tags(*looks[m["look"]]),
            modest(m.get("pose", "")) if is_minor(looks[m["look"]][0]) else m.get("pose", ""))}
            for m in panel.get("cast", []) if m["look"] in looks]
        described += [{"position": c.get("position", "center"), "tags": _join(
            f"{c.get('position', 'center')}: {known_entries[c['entry']][1].get('name', c['entry'])}",
            entry_tags(bible, [c["entry"]]), c.get("pose", ""))}
            for c in panel.get("creatures") or [] if c["entry"] in known_entries]
        panel = {**panel, "cast": [], "creatures": [], "extras": described + (panel.get("extras") or [])}
    style = bible.get("style", {})
    theme = themes.get(series.theme)
    shot = panel.get("shot", "")
    w, h = panel_size(shot)
    loc, lighting = bible_mod.panel_place(bible, ch.script, panel)
    world, world_negative = setting(style, loc)
    extras = panel.get("extras") or []
    counts = (count_tags([_person(e.get("tags", "")) for e in extras]) if extras
              else "" if _CROWD.search(panel.get("art_prompt", "")) else "no humans")
    known = bible_mod.entries(bible)
    things = [f"{known[eid][1].get('name') or eid}: {entry_tags(bible, [eid])}" for eid in panel_entries(bible, panel)]
    inside = without_vehicle if vehicle_inside(loc) else (lambda tags: tags)
    art = inside(_without_counts(panel.get("art_prompt", "")))
    text = [f"{art}."]
    if extras:
        text.append("People: " + "; ".join(appearance(inside(e.get("tags", ""))) for e in extras) + ".")
    if things:
        text.append("Shown: " + "; ".join(things) + ".")
    if loc:
        place = place_tags(loc, shot)
        text.append(f"Place: {_place_phrase(loc)}{f' ({_place_world(style, loc)})' if world else ''}"
                    f"{f': {place}' if place else ''}.")
    if backdrop := theme.backdrop.get(shot, ""):
        text.append(f"Background: {backdrop}.")
    if lighting:
        text.append(f"Light: {lighting.get('tags', '')}.")
    rendering = without_person_detail(single_picture(style.get("positive_prefix", "")))
    job = comfy.Job(
        positive=f"{_tags_once(DESIGN_QUALITY, counts, rendering, theme.positive)}.\n" + " ".join(text),
        negative=_join(DESIGN_NEGATIVE, world_negative, "" if extras else "people, person, 1girl, 1boy",
                       "speech bubble, multiple panels, comic, collage"),
        width=w, height=h, design=design,
        seed=versions.seed(panel_path(ch, i), f"{series.id}:{ch.number}:{i}"),
    )
    plate = loc and lighting and set_path(series.id, bible_mod.set_key(loc["id"], lighting["id"]))
    if plate and plate.exists() and shot in ("establishing", "wide"):
        job.init_image = set_start(plate, w, h)
        job.denoise = SET_DENOISE_WITH_PEOPLE if extras else SET_DENOISE
    return job


PANEL_ATTEMPTS = 3
# Wide shots with people: the design model lays the panel out (it follows poses and composition
# far better: someone lying on the floor, a circle of wagons), then the checkpoint repaints it with
# the characters' references. At 0.55 the layout holds and the faces, hair and clothes become the
# characters'; at 0.7 the layout is lost.
LAYOUT_SHOTS = ("establishing", "wide")
LAYOUT_DENOISE = 0.55


def layout_path(ch: Chapter, i: int):
    return config.chapter_dir(ch.series_id, ch.number) / "layouts" / f"{i:03d}.png"


def _needs_layout(panel: dict) -> bool:
    return panel.get("shot") in LAYOUT_SHOTS and bool(panel.get("cast") or panel.get("creatures"))


def collage(path, margin: float = 0.06, step: int = 20, cover: float = 0.8) -> bool:
    """True when a picture is split into panels: a straight line crosses it from edge to edge.

    Measured over a 3-pixel window, so a thin gutter counts as well as a hard cut. Drawn edges
    and horizons rarely cross more than ~70% of the width; a soft cut between two shots crossed
    84% (hair reaching over it), so 80% counts. Now and then a wall's trim does too, and the panel
    is drawn once more.
    """
    with Image.open(path) as im:
        a = np.asarray(im.convert("RGB"), dtype=np.int16)
    for axis in (0, 1):
        n = a.shape[axis]
        d = np.abs(np.take(a, range(3, n), axis=axis) - np.take(a, range(n - 3), axis=axis)).max(axis=2)
        share = (d > step).mean(axis=1 - axis)
        if (share[int(n * margin):int(n * (1 - margin))] > cover).any():
            return True
    return False


def extra_faces(panel: dict, path) -> bool:
    """True when a panel shows more faces than people: the same person twice, or a collage of
    shots of them (tall panels only; a wide shot may have people in the background)."""
    people = len(panel.get("cast", [])) + len(panel.get("extras") or [])
    if not people or panel.get("creatures"):
        return False
    with Image.open(path) as im:
        faces = [f for f in lettering.detect_faces(im) if f[2] >= im.width * 0.12]
    return len(faces) > people


def panel_faults(panel: dict, path) -> list[str]:
    """What makes a drawn panel unusable, so it is drawn again. Wide shots are not checked: a
    horizon crosses them and people stand in the background."""
    if panel.get("shot") in ("establishing", "wide"):
        return []
    faults = []
    if collage(path):
        faults.append("a collage")
    if extra_faces(panel, path):
        faults.append("more faces than people")
    return faults


def panel_path(ch: Chapter, i: int):
    return config.chapter_dir(ch.series_id, ch.number) / "panels" / f"{i:03d}.png"


async def render_next_panel(session: Session, series: Series, ch: Chapter) -> None:
    """Render one missing panel; mark the chapter rendered once none are missing."""
    panels = ch.script["panels"]
    missing = [i for i in range(len(panels)) if not panel_path(ch, i).exists()]
    if missing:
        design = await comfy.design_model()
        # Whatever the design model draws (panels without people, layouts) comes first, together:
        # switching models on every other panel reloads them each time.
        if design and (todo := [i for i in missing if _needs_layout(panels[i]) and not layout_path(ch, i).exists()]):
            i = todo[0]
            log.info("layout s%s ch%s panel %d/%d", series.id, ch.number, i + 1, len(panels))
            await comfy.render(design_panel_job(series, ch, i, design, layout=True), layout_path(ch, i))
            return
        jobs = {i: design and design_panel_job(series, ch, i, design) for i in missing}
        i = next((i for i in missing if jobs[i]), missing[0])
        log.info("render s%s ch%s panel %d/%d", series.id, ch.number, i + 1, len(panels))
        job = jobs[i] or panel_job(series, ch, i)
        if not jobs[i] and _needs_layout(panels[i]) and layout_path(ch, i).exists():
            job.init_image, job.denoise = layout_path(ch, i), LAYOUT_DENOISE
        for attempt in range(PANEL_ATTEMPTS):
            await comfy.render(job, panel_path(ch, i))
            if not (faults := panel_faults(panels[i], panel_path(ch, i))):
                break
            log.info("s%s ch%s panel %d: %s; drawing it again", series.id, ch.number, i + 1, ", ".join(faults))
            job.seed += 1
        if len(missing) > 1:
            return
    ch.status = ChapterStatus.rendered
    _touch(session, ch)


def letter(session: Session, series: Series, ch: Chapter) -> None:
    if not all(panel_path(ch, i).exists() for i in range(len(ch.script["panels"]))):
        # A panel was sent to be drawn again after the chapter was drawn (while it was being lettered).
        ch.status = ChapterStatus.scripted
        _touch(session, ch)
        return
    images = []
    for i, p in enumerate(ch.script["panels"]):
        positions = [m.get("position", "center") for m in panel_people(p)]  # the regions they were drawn in
        speaker_x = {m["character"]: comfy.region_center(k, positions) for k, m in enumerate(p.get("cast", []))}
        images.append(lettering.letter_panel(panel_path(ch, i), p, speaker_x,
                                             overlays=panel_overlays(series, p)))
    ch.strips = lettering.stitch(images, config.chapter_dir(ch.series_id, ch.number))
    ch.status = ChapterStatus.ready
    ch.requested = False
    _touch(session, ch)
