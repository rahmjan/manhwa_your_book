from app import versions
from app.bible import apply_update, entries, looks, normalize_panels, smallest_first


def _bible():
    return {
        "style": {},
        "locations": [],
        "characters": [{
            "id": "leylin", "name": "Leylin", "role": "main", "gender": "male",
            "looks": [{"id": "leylin_v1", "based_on": None, "reason": "start",
                       "appearance_tags": "1boy, black hair", "outfit_tags": "brown vest"}],
        }],
    }


def test_new_look_never_edits_old_one():
    b = _bible()
    update = {
        "new_characters": [],
        "new_locations": [],
        "new_looks": [
            {"character_id": "leylin", "look": {"id": "leylin_v2", "based_on": "leylin_v1", "reason": "academy",
                                                "appearance_tags": "1boy, black hair", "outfit_tags": "black robe"}},
            # attempt to overwrite v1 must be ignored
            {"character_id": "leylin", "look": {"id": "leylin_v1", "based_on": None, "reason": "x",
                                                "appearance_tags": "1boy, red hair", "outfit_tags": "armor"}},
        ],
    }
    new = apply_update(b, update, 5)
    lk = looks(new)
    assert lk["leylin_v1"][1]["outfit_tags"] == "brown vest"
    assert lk["leylin_v2"][1]["based_on"] == "leylin_v1"
    assert lk["leylin_v2"][1]["first_chapter"] == 5
    assert looks(b)["leylin_v1"][1]["outfit_tags"] == "brown vest"  # input untouched


def test_redeclared_character_only_adds_new_looks():
    new = apply_update(_bible(), {
        "new_characters": [{
            "id": "leylin", "name": "Leylin", "role": "main", "gender": "male",
            "looks": [
                {"id": "leylin_v1", "based_on": None, "reason": "", "appearance_tags": "CHANGED", "outfit_tags": ""},
                {"id": "leylin_v2", "based_on": "leylin_v1", "reason": "", "appearance_tags": "1boy", "outfit_tags": "robe"},
            ],
        }],
        "new_looks": [], "new_locations": [],
    }, 3)
    lk = looks(new)
    assert lk["leylin_v1"][1]["appearance_tags"] == "1boy, black hair"
    assert "leylin_v2" in lk
    assert len(new["characters"]) == 1


def test_normalize_panels_maps_character_ids_and_drops_unknown():
    panels = [{"cast": [
        {"look": "leylin", "position": "left", "pose": ""},
        {"look": "ghost_v1", "position": "right", "pose": ""},
    ]}]
    out = normalize_panels(_bible(), panels)
    assert out[0]["cast"] == [{"look": "leylin_v1", "position": "left", "pose": "", "character": "leylin"}]


def test_regenerate_look_uses_first_chapter_and_clears_queue(monkeypatch, tmp_path):
    import asyncio

    from sqlmodel import Session

    from app import config, llm, pipeline
    from app.db import engine, init_db
    from app.models import Chapter, ChapterStatus, Series

    init_db()
    seen = {}

    async def fake_ask(system, prompt, schema, temperature=None):
        seen["prompt"] = prompt
        return {"reason": "first appearance", "appearance_tags": "1boy, silver hair", "outfit_tags": "robe"}

    monkeypatch.setattr(llm, "ask_json", fake_ask)
    bible = _bible()
    bible["characters"][0]["looks"][0]["first_chapter"] = 2
    with Session(engine) as s:
        series = Series(title="t", start_url="u", bible=bible, look_requests=["leylin_v1"])
        s.add(series)
        s.commit()
        s.refresh(series)
        s.add(Chapter(series_id=series.id, number=2, url="u2", title="Two", text="He had silver hair.",
                      status=ChapterStatus.fetched))
        s.add(Chapter(series_id=series.id, number=3, url="u3", title="Three", text="He was only 13.",
                      status=ChapterStatus.fetched))
        s.commit()
        face, _ = pipeline.ref_paths(series.id, "leylin_v1")
        face.parent.mkdir(parents=True, exist_ok=True)
        face.write_bytes(b"x")
        asyncio.run(pipeline.regenerate_look(s, series, "leylin_v1"))
        s.refresh(series)
        look = looks(series.bible)["leylin_v1"][1]
        assert look["appearance_tags"] == "1boy, silver hair"
        assert look["first_chapter"] == 2 and look["id"] == "leylin_v1"
        assert series.look_requests == []
        assert not face.exists()
    assert "Chapter 2: Two" in seen["prompt"] and "silver hair" in seen["prompt"]
    assert "Chapter 3: Three (later chapter)" in seen["prompt"] and "only 13" in seen["prompt"]


def _update(**new):
    return {"new_characters": [], "new_looks": [], "new_locations": [], **new}


def test_new_entries_are_added_once_and_panels_keep_only_known_entries():
    chip = {"id": "ai_chip", "name": "A.I. Chip", "description": "Leylin's implant", "owner": "leylin",
            "tags": "microchip, cyan glow", "parts": []}
    b = apply_update(_bible(), _update(new_items=[chip]), 3)
    # the same id again, even in another category, is not new
    b = apply_update(b, _update(new_items=[{**chip, "tags": "changed"}], new_others=[{**chip, "tags": "x"}]), 4)
    assert entries(b)["ai_chip"] == ("items", {**chip, "first_chapter": 3})
    assert "others" not in b or not b["others"]
    b = apply_update(b, _update(new_monsters=[{"id": "Giant Python", "name": "Giant Python", "tags": "snake"}]), 5)
    assert entries(b)["giant_python"][0] == "monsters"
    panels = normalize_panels(b, [{"cast": [], "entries": ["ai_chip", "unknown_sword"]}, {"cast": []}])
    assert panels[0]["entries"] == ["ai_chip"] and panels[1]["entries"] == []


def test_parts_come_before_what_they_are_part_of():
    b = {**_bible(),
         "materials": [{"id": "star_iron", "tags": "dark metal"}],
         "items": [{"id": "sword", "tags": "sword", "parts": ["star_iron", "unknown"]},
                   {"id": "loop_a", "tags": "a", "parts": ["loop_b"]}, {"id": "loop_b", "tags": "b", "parts": ["loop_a"]}],
         "races": [{"id": "elf", "tags": "pointy ears"}],
         "factions": [{"id": "order", "tags": "white robe", "parts": ["elf", "sword"]}]}
    assert smallest_first(b, ["order"]) == ["elf", "star_iron", "sword", "order"]
    assert smallest_first(b, ["sword", "star_iron"]) == ["star_iron", "sword"]
    assert smallest_first(b, ["loop_a"]) == ["loop_b", "loop_a"]


def test_entry_edits_keep_versions():
    old = {**_bible(), "abilities": [{"id": "fireball", "name": "Fireball", "kind": "magic", "tags": "old"}]}
    new = {**old, "abilities": [{**old["abilities"][0], "tags": "new"}]}
    history = versions.record(None, old, new)
    assert history["abilities:fireball"][0]["value"]["tags"] == "old"
    restored, history = versions.restore(new, history, "abilities:fireball", 0)
    assert entries(restored)["fireball"][1]["tags"] == "old"
    assert history["abilities:fireball"][0]["value"]["tags"] == "new"
