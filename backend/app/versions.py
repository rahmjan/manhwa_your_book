"""Previous versions of generated images and bible descriptions.

Images: regenerating moves the current file into a sibling versions/ folder
(`face.png` -> `versions/face-<ms>.png`); a version can be swapped back in or deleted.
Descriptions: bible items (style, characters, looks) keep their earlier values in
Series.bible_history, keyed "style", "character:<id>", "look:<id>" or "<category>:<id>" for
entries (e.g. "items:ai_chip").
"""

import copy
import random
import re
import time
import zlib
from datetime import UTC, datetime
from pathlib import Path

from . import bible as bible_mod
from .schemas import CATEGORIES

HISTORY_LIMIT = 30  # per item; the oldest are dropped


# ---- images ---------------------------------------------------------------------------

def versions_dir(path: Path) -> Path:
    return path.parent / "versions"


def list_versions(path: Path) -> list[Path]:
    """Earlier versions of an image, newest first."""
    d = versions_dir(path)
    if not d.is_dir():
        return []
    found = [p for p in d.glob(f"{path.stem}-*{path.suffix}") if p.stem.rpartition("-")[2].isdigit()]
    return sorted(found, key=lambda p: int(p.stem.rpartition("-")[2]), reverse=True)


def archive(path: Path) -> bool:
    """Move the current image into versions/ so it gets drawn again. False if there was none."""
    if not path.exists():
        return False
    d = versions_dir(path)
    d.mkdir(parents=True, exist_ok=True)
    stamp = time.time_ns() // 1_000_000
    while (target := d / f"{path.stem}-{stamp}{path.suffix}").exists():
        stamp += 1
    path.rename(target)
    return True


def _version(path: Path, name: str) -> Path:
    if not re.fullmatch(rf"{re.escape(path.stem)}-\d+{re.escape(path.suffix)}", name):
        raise ValueError("not a version of this image")
    v = versions_dir(path) / name
    if not v.exists():
        raise FileNotFoundError(name)
    return v


def swap(path: Path, name: str) -> None:
    """Make a version current; the current image takes the version's place in the list."""
    v = _version(path, name)
    if path.exists():
        tmp = path.with_suffix(".swap")
        path.rename(tmp)
        v.rename(path)
        tmp.rename(v)
    else:
        v.rename(path)


def delete(path: Path, name: str) -> None:
    _version(path, name).unlink()


def seed(path: Path, key: str) -> int:
    """Stable seed for a first drawing; a random one once it has been regenerated."""
    if list_versions(path):
        return random.randrange(2**32)
    return zlib.crc32(key.encode())


# ---- descriptions -----------------------------------------------------------------------

def items(bible: dict | None) -> dict[str, dict]:
    """Versioned bible items: key -> value."""
    if not bible:
        return {}
    out = {"style": {"synopsis": bible.get("synopsis", ""), "style": bible.get("style", {})}}
    for c in bible.get("characters", []):
        out[f"character:{c['id']}"] = {k: v for k, v in c.items() if k != "looks"}
        for lk in c.get("looks", []):
            out[f"look:{lk['id']}"] = lk
    for category in CATEGORIES:
        for e in bible.get(category) or []:
            out[f"{category}:{e['id']}"] = e
    return out


def record(history: dict | None, old: dict | None, new: dict | None) -> dict:
    """History with the old value of every item that differs in the new bible
    (all of them when new is None, i.e. the bible is being rebuilt)."""
    history = copy.deepcopy(history or {})
    now = datetime.now(UTC).isoformat()
    new_items = items(new)
    for key, value in items(old).items():
        if new is None or (key in new_items and new_items[key] != value):
            history[key] = [{"saved_at": now, "value": copy.deepcopy(value)}, *history.get(key, [])][:HISTORY_LIMIT]
    return history


def _set(bible: dict, key: str, value: dict) -> None:
    kind, _, ident = key.partition(":")
    if kind == "style":
        bible["synopsis"] = value.get("synopsis", "")
        bible["style"] = value.get("style", {})
        return
    if kind == "character":
        for c in bible.get("characters", []):
            if c["id"] == ident:
                looks = c.get("looks", [])
                c.clear()
                c.update(value, looks=looks)
                return
    if kind == "look":
        if found := bible_mod.looks(bible).get(ident):
            look = found[1]
            look.clear()
            look.update(value, id=ident)
            return
    if kind in CATEGORIES:
        for e in bible.get(kind) or []:
            if e["id"] == ident:
                e.clear()
                e.update(value, id=ident)
                return
    raise KeyError(key)


def restore(bible: dict, history: dict, key: str, index: int) -> tuple[dict, dict]:
    """Swap an item's current value with one of its earlier versions."""
    entries = history.get(key) or []
    if not 0 <= index < len(entries) or key not in (current := items(bible)):
        raise KeyError(key)
    bible, history = copy.deepcopy(bible), copy.deepcopy(history)
    old = copy.deepcopy(current[key])
    _set(bible, key, history[key][index]["value"])
    history[key][index] = {"saved_at": datetime.now(UTC).isoformat(), "value": old}
    return bible, history


def forget(history: dict, key: str, index: int) -> dict:
    entries = history.get(key) or []
    if not 0 <= index < len(entries):
        raise KeyError(key)
    history = copy.deepcopy(history)
    del history[key][index]
    if not history[key]:
        del history[key]
    return history
