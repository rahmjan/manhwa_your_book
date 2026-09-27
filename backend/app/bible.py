"""Series bible helpers: look lookups and append-only updates.

Looks are immutable. A changed character gets a new look (based_on the old one);
existing looks are never modified, so already-drawn references stay valid.
"""

import copy
import logging
import re

from .schemas import CATEGORIES

log = logging.getLogger(__name__)


def looks(bible: dict) -> dict[str, tuple[dict, dict]]:
    """look id -> (character, look)"""
    return {lk["id"]: (c, lk) for c in bible.get("characters", []) for lk in c.get("looks", [])}


def latest_look(character: dict) -> dict:
    return character["looks"][-1]


def apply_update(bible: dict, update: dict | None, chapter_no: int) -> dict:
    """Return a new bible with additions from a script's bible_update."""
    bible = copy.deepcopy(bible)
    if not update:
        return bible
    chars = {c["id"]: c for c in bible.setdefault("characters", [])}
    known_looks = looks(bible)

    for c in update.get("new_characters") or []:
        if c["id"] in chars:
            # Claude re-declared a known character: only take looks we don't have.
            for lk in c.get("looks", []):
                if lk["id"] not in known_looks:
                    update.setdefault("new_looks", []).append({"character_id": c["id"], "look": lk})
            continue
        c["first_chapter"] = chapter_no
        for lk in c.get("looks", []):
            lk["first_chapter"] = chapter_no
        bible["characters"].append(c)
        chars[c["id"]] = c
        known_looks.update({lk["id"]: (c, lk) for lk in c.get("looks", [])})

    for item in update.get("new_looks") or []:
        c, lk = chars.get(item["character_id"]), item["look"]
        if c is None:
            log.warning("new look %s for unknown character %s", lk["id"], item["character_id"])
            continue
        if lk["id"] in known_looks:
            continue  # never overwrite an existing look
        if lk.get("based_on") not in known_looks:
            lk["based_on"] = latest_look(c)["id"]
        lk["first_chapter"] = chapter_no
        c["looks"].append(lk)
        known_looks[lk["id"]] = (c, lk)

    locs = {l["id"] for l in bible.setdefault("locations", [])}
    bible["locations"] += [l for l in update.get("new_locations") or [] if l["id"] not in locs]
    slug_lightings(bible)
    known_entries = entries(bible)
    for category in CATEGORIES:
        for e in update.get(f"new_{category}") or []:
            e["id"] = _slug(e.get("id") or e.get("name", ""))
            if e["id"] not in known_entries:
                bible.setdefault(category, []).append({**e, "first_chapter": chapter_no})
                known_entries[e["id"]] = (category, e)
    terms = {g["term"] for g in bible.setdefault("glossary", [])}
    bible["glossary"] += [g for g in update.get("new_glossary") or [] if g["term"] not in terms]
    return bible


# ---- entries: items, abilities, factions, races, monsters, ... ----------------------------

def entries(bible: dict) -> dict[str, tuple[str, dict]]:
    """entry id -> (category, entry); ids are unique across categories (the first one wins)."""
    out: dict[str, tuple[str, dict]] = {}
    for category in CATEGORIES:
        for e in bible.get(category) or []:
            out.setdefault(e["id"], (category, e))
    return out


# Abilities get a picture only when using them shows something of its own (see schemas.PICTURE);
# entries written before the flag existed default to this.
PICTURE_DEFAULT = {"abilities": False}


def has_picture(category: str, entry: dict) -> bool:
    return bool(entry.get("picture", PICTURE_DEFAULT.get(category, True)))


# Entries a panel draws like its cast: in their own region, from their bible picture.
CREATURE_CATEGORIES = ("monsters", "animals")


def is_overlay(category: str, entry: dict) -> bool:
    """A system window or hologram: pasted over panels by the letterer, not drawn in them."""
    return category == "others" and bool(entry.get("overlay"))


def smallest_first(bible: dict, ids: list[str]) -> list[str]:
    """These entry ids and all their parts, every part before what it is part of."""
    known = entries(bible)
    out: list[str] = []
    visiting: set[str] = set()  # parts that (by mistake) contain each other are drawn once

    def add(eid: str) -> None:
        if eid not in known or eid in out or eid in visiting:
            return
        visiting.add(eid)
        for part in known[eid][1].get("parts") or []:
            add(part)
        out.append(eid)

    for eid in ids:
        add(eid)
    return out


def slug_entries(bible: dict) -> dict:
    """Entry ids become file names of their pictures: keep them to [a-z0-9_]."""
    for category in CATEGORIES:
        for e in bible.get(category) or []:
            e["id"] = _slug(e.get("id") or e.get("name", ""))
    return bible


def normalize_panels(bible: dict, panels: list[dict]) -> list[dict]:
    """Make every cast member point at a real look id, and every panel entry at a bible entry.

    Accepts a bare character id (→ its latest look) and drops unknown ids.
    """
    known = looks(bible)
    chars = {c["id"]: c for c in bible.get("characters", [])}
    known_entries = entries(bible)
    for p in panels:
        p["entries"] = [eid for eid in p.get("entries") or [] if eid in known_entries]
        p["creatures"] = [c for c in p.get("creatures") or []
                          if known_entries.get(c.get("entry", ""), ("",))[0] in CREATURE_CATEGORIES]
        cast = []
        for member in p.get("cast", []):
            lid = member.get("look", "")
            if lid not in known and lid in chars:
                member["look"] = latest_look(chars[lid])["id"]
            if member["look"] in known:
                member["character"] = known[member["look"]][0]["id"]
                cast.append(member)
            else:
                log.warning("dropping unknown look %r from panel", lid)
        p["cast"] = cast
    return panels


# ---- places and lights --------------------------------------------------------------

def _slug(text: str) -> str:
    return re.sub(r"[^a-z0-9_]+", "_", text.lower()).strip("_") or "default"


def set_key(location_id: str, lighting_id: str) -> str:
    """A location in one light: what one location sheet shows."""
    return f"{location_id}/{lighting_id}"


def sets(bible: dict) -> dict[str, tuple[dict, dict]]:
    """set key -> (location, lighting)"""
    return {set_key(loc["id"], lt["id"]): (loc, lt)
            for loc in bible.get("locations", []) for lt in loc.get("lightings") or []}


def slug_lightings(bible: dict) -> dict:
    """Lighting ids become file names of location sheets: keep them to [a-z0-9_]."""
    for loc in bible.get("locations", []):
        for lt in loc.get("lightings") or []:
            lt["id"] = _slug(lt.get("id", ""))
    return bible


def apply_scenes(bible: dict, scenes: list[dict]) -> dict:
    """Return a new bible where every scene's lighting is one of its location's lightings.

    A lighting the location already has keeps the bible's tags (scenes in the same light share
    one location sheet); a new one is added from the scene. Scenes get slug ids to match.
    """
    bible = copy.deepcopy(bible)
    locs = {loc["id"]: loc for loc in bible.get("locations", [])}
    for scene in scenes:
        loc = locs.get(scene.get("location", ""))
        if loc is None:
            log.warning("scene %s is in unknown location %r", scene.get("id"), scene.get("location"))
            continue
        scene["lighting"] = _slug(scene.get("lighting", ""))
        lightings = loc.setdefault("lightings", [])
        if scene["lighting"] not in {lt["id"] for lt in lightings}:
            lightings.append({"id": scene["lighting"], "tags": scene.get("lighting_tags", "")})
    return bible


def panel_place(bible: dict, script: dict, panel: dict) -> tuple[dict | None, dict | None]:
    """(location, lighting) a panel is drawn in; scripts from before scenes only have a location."""
    locs = {loc["id"]: loc for loc in bible.get("locations", [])}
    scene = next((s for s in script.get("scenes") or [] if s["id"] == panel.get("scene")), None)
    if scene is None:
        return locs.get(panel.get("location") or ""), None
    loc = locs.get(scene["location"])
    lighting = next((lt for lt in (loc or {}).get("lightings") or [] if lt["id"] == scene["lighting"]), None)
    return loc, lighting or {"id": scene["lighting"], "tags": scene.get("lighting_tags", "")}


def normalize_scenes(script: dict) -> dict:
    """Every panel points at a real scene: an unknown id continues the panel before it."""
    ids = [s["id"] for s in script.get("scenes") or []]
    current = ids[0] if ids else None
    for p in script.get("panels", []):
        if p.get("scene") in ids:
            current = p["scene"]
        elif current:
            log.warning("panel scene %r unknown; using %s", p.get("scene"), current)
            p["scene"] = current
    return script
