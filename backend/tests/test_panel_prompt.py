import pytest

from app import pipeline, settings
from app.models import Chapter, Series


@pytest.fixture(autouse=True)
def _plain_model(monkeypatch):
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")


def test_model_tags(monkeypatch):
    monkeypatch.setitem(settings._settings, "image_model", "NoobAI-XL-v1.1.safetensors")
    assert "newest" in pipeline.model_tags()[0] and "furry" in pipeline.model_tags()[1]


def _series():
    return Series(id=1, title="t", start_url="u", bible={
        "style": {"positive_prefix": "masterpiece, manhwa style", "negative": "lowres",
                  "setting_tags": "medieval", "setting_negative": "jeans"},
        "locations": [{"id": "carriage", "name": "Carriage", "tags": "wooden plank walls"},
                      {"id": "lab", "name": "Lab", "tags": "sci-fi lab", "other_setting": True}],
        "characters": [
            {"id": "leylin", "name": "Leylin", "gender": "male", "age": "13",
             "looks": [{"id": "leylin_v1", "appearance_tags": "1boy, teenage boy, brown hair",
                        "outfit_tags": "travel clothes", "entries": ["elf", "blade"]}]},
            {"id": "george", "name": "George", "gender": "male", "age": "14",
             "looks": [{"id": "george_v1", "appearance_tags": "1boy, teenage boy, blonde hair",
                        "outfit_tags": "noble clothes, two-handed sword, leather belt"}]},
        ],
        "materials": [{"id": "star_iron", "tags": "dark metal"}],
        "items": [{"id": "ai_chip", "name": "A.I. Chip", "tags": "microchip, cyan glow"},
                  {"id": "blade", "name": "Blade", "tags": "sword, runes", "parts": ["star_iron"]}],
        "races": [{"id": "elf", "tags": "pointy ears"}],
    })


def _job(panel):
    ch = Chapter(series_id=1, number=1, url="u", script={"panels": [panel]})
    return pipeline.panel_job(_series(), ch, 0)


def test_count_tags():
    assert pipeline.count_tags(["boy"]) == "1boy, solo"
    assert pipeline.count_tags(["boy", "girl", "boy"]) == "1girl, 2boys"
    assert pipeline.count_tags(["boy", None]) == ""
    assert pipeline.count_tags([]) == ""


def test_panel_counts_come_from_cast_and_extras():
    job = _job({
        "shot": "medium", "location": "carriage",
        "cast": [{"look": "leylin_v1", "position": "left", "pose": "sitting"},
                 {"look": "george_v1", "position": "right", "pose": "laughing"}],
        "extras": [{"tags": "1girl, teenage girl, freckles, voluptuous, running", "position": "center"}],
        "art_prompt": "2girls, oneboy standing center, brown hair, manhwa style, solo focus, candlelight",
    })
    tags = [t.strip(" ()") for t in job.positive.split(",")]
    assert tags[:4] == ["masterpiece", "manhwa style", "medieval", "1girl"]
    assert tags[4] == "2boys"
    assert "2girls" not in tags and "1boy" not in tags and "solo" not in tags
    assert "standing center" in tags and "solo focus" in tags and "candlelight" in tags
    assert tags.count("brown hair") == 1 and tags.count("manhwa style") == 1  # repeats dropped from art
    assert "center side" in tags and "freckles" in tags and "voluptuous" in tags
    assert "wooden plank walls" in tags
    assert "reference sheet" in job.negative and "split screen" in job.negative
    # Each person also has their own region: nobody's hair, clothes or sex is in another's.
    leylin, george, girl = (r.prompt for r in job.regions)
    assert "1boy" in leylin and "brown hair" in leylin and "sitting" in leylin and "blonde" not in leylin
    assert "blonde hair" in george and "brown hair" not in george
    assert "1girl" in girl and "freckles" in girl and "1boy" not in girl
    assert all("wooden plank walls" in r.prompt for r in job.regions)
    masks = [r.mask for r in job.regions]
    assert len(set(masks)) == 3 and all(r.mask in masks for r in job.refs)
    assert "skirt" not in job.negative  # there is a girl


def test_solo_panel_has_no_regions_and_keeps_boys_boys():
    job = _job({"shot": "medium", "location": "carriage", "art_prompt": "",
                "cast": [{"look": "leylin_v1", "position": "left", "pose": "sitting"}]})
    assert not job.regions and "brown hair" in job.positive and "sitting" in job.positive
    assert "left side" not in job.positive
    assert "1girl" in job.negative and "skirt" in job.negative


def test_close_ups_leave_the_place_out():
    cast = [{"look": "leylin_v1", "position": "center", "pose": "smiling"}]
    close = _job({"shot": "close-up", "location": "carriage", "art_prompt": "", "cast": cast})
    wide = _job({"shot": "wide", "location": "carriage", "art_prompt": "", "cast": cast})
    assert "wooden plank walls" not in close.positive and "wooden plank walls" in wide.positive


def test_theme_adds_dark_backdrops(monkeypatch):
    series = _series()
    series.theme = "exiled_heavy_knight"
    ch = Chapter(series_id=1, number=1, url="u", script={"panels": [
        {"shot": "close-up", "location": "carriage", "art_prompt": "",
         "cast": [{"look": "leylin_v1", "position": "center", "pose": "smiling"}]},
        {"shot": "wide", "location": "carriage", "art_prompt": "", "cast": []}]})
    close, wide = pipeline.panel_job(series, ch, 0), pipeline.panel_job(series, ch, 1)
    assert "dark background" in close.positive and "rim lighting" in close.positive
    assert "dark background" not in wide.positive and "high contrast" in wide.positive
    assert "washed out" in close.negative
    assert "dark background" not in _job({"shot": "close-up", "location": "carriage", "art_prompt": "",
                                          "cast": []}).positive  # default theme


def test_panel_keeps_script_counts_when_sex_is_unknown():
    job = _job({"shot": "wide", "location": "carriage", "cast": [],
                "extras": [{"tags": "hooded figure", "position": "center"}], "art_prompt": "1boy, night"})
    assert "1boy" in job.positive and "solo" not in job.positive


def test_panel_setting_and_held_items():
    job = _job({"shot": "medium", "location": "carriage", "art_prompt": "",
                "cast": [{"look": "george_v1", "position": "center", "pose": "holding cup"}]})
    assert "medieval" in job.positive and "jeans" in job.negative
    assert "sword" not in job.positive and "leather belt" in job.positive and "holding cup" in job.positive
    job = _job({"shot": "wide", "location": "lab", "art_prompt": "explosion", "cast": []})
    assert "medieval" not in job.positive and "jeans" not in job.negative


def test_panel_entries_add_their_tags_and_parts():
    job = _job({"shot": "close-up", "location": "carriage", "art_prompt": "", "cast": [],
                "entries": ["ai_chip", "blade", "unknown"]})
    assert "microchip, cyan glow, dark metal, sword, runes" in job.positive
    assert "cyan glow" not in _job({"shot": "close-up", "location": "carriage", "art_prompt": "", "cast": []}).positive


def test_cast_gets_its_looks_entries_without_held_ones():
    job = _job({"shot": "medium", "location": "carriage", "art_prompt": "",
                "cast": [{"look": "leylin_v1", "position": "center", "pose": "standing"}]})
    assert "pointy ears" in job.positive
    assert "sword" not in job.positive and "runes" not in job.positive and "dark metal" not in job.positive


def test_worn_only():
    assert pipeline.worn_only("red dress, small glass bottle, cross blade sword, hair bow") == "red dress, hair bow"


def test_view_angle():
    assert pipeline.view_angle("walking away, from behind") == "back"
    assert pipeline.view_angle("profile, looking up") == "side"
    assert pipeline.view_angle("smiling") == "front"


def test_regions_condition_only_their_mask(tmp_path):
    from pathlib import Path

    from app import comfy

    left, right = Path("l.png"), Path("r.png")
    job = comfy.Job(positive="shared", negative="bad", width=832, height=1216,
                    regions=[comfy.Region("1boy, brown hair", left), comfy.Region("1girl, blonde hair", right)])
    nodes = comfy.build_workflow(job, {left: "l.png", right: "r.png"})
    kinds = [n["class_type"] for n in nodes.values()]
    assert kinds.count("ConditioningSetMask") == 2 and kinds.count("ConditioningCombine") == 2
    sampler = next(n for n in nodes.values() if n["class_type"] == "KSampler")
    assert nodes[sampler["inputs"]["positive"][0]]["class_type"] == "ConditioningCombine"


def test_location_entries_are_things_not_people():
    bible = {"items": [{"id": "banner", "tags": "banner"}], "factions": [{"id": "guards", "tags": "black robe"}]}
    assert pipeline.place_entries(bible, ["guards", "banner", "unknown"]) == ["banner"]


def test_appearance_uses_the_models_hair_tags():
    assert pipeline.appearance("1boy, sparkling golden hair, short hair") == "1boy, blonde hair, short hair"
    assert pipeline.appearance("fair hair, blue eyes") == "light blonde hair, blue eyes"
    assert pipeline.appearance("platinum blonde hair") == "platinum blonde hair"


def test_vehicle_inside_leaves_the_vehicle_out():
    inside = {"id": "carriage_interior", "name": "Carriage Interior", "tags": "indoors, small wooden room"}
    camp = {"id": "caravan_camp", "name": "Camp", "tags": "outdoors, wooden carriages parked in a circle"}
    assert pipeline.vehicle_inside(inside) and not pipeline.vehicle_inside(camp)
    assert pipeline.without_vehicle("motion lines of bouncing carriage, empty carriage, open carriage door behind, "
                                    "inside a horse-drawn carriage, standing at open carriage door") == (
        "motion lines of bouncing, open door behind, standing at open door")


def test_vehicle_inside_panel_prompt():
    series = _series()
    series.bible["locations"][0].update(id="carriage_interior", name="Carriage Interior",
                                        tags="indoors, small wooden room, wooden benches")
    ch = Chapter(series_id=1, number=1, url="u", script={"panels": [{
        "shot": "medium", "location": "carriage_interior", "art_prompt": "medium shot, open carriage door behind",
        "cast": [{"look": "leylin_v1", "position": "center", "pose": "bouncing with the carriage, sitting"}]}]})
    job = pipeline.panel_job(series, ch, 0)
    assert "carriage" not in job.positive and "open door behind" in job.positive
    assert "wagon wheel" in job.negative


def test_close_ups_get_no_body_reference(tmp_path, monkeypatch):
    """A full-figure reference in a close-up makes the model draw a collage of panels."""
    from PIL import Image

    from app import sheets
    face, body = tmp_path / "face.png", tmp_path / "body.png"
    Image.new("RGB", (sheets.FACE.width, sheets.FACE.height)).save(face)
    Image.new("RGB", (sheets.BODY.width, sheets.BODY.height)).save(body)
    monkeypatch.setattr(pipeline, "ref_paths", lambda sid, lid: (face, body))
    for shot, n_refs in (("close-up", 1), ("medium", 2)):
        job = _job({"shot": shot, "location": "carriage", "art_prompt": shot,
                    "cast": [{"look": "leylin_v1", "position": "center", "pose": "thinking"}]})
        assert len(job.refs) == n_refs and job.refs[0].face
        assert ("portrait, upper body" in job.positive) == (shot == "close-up")


def test_panels_without_cast_can_be_drawn_with_the_design_model():
    from app import comfy
    design = comfy.Design("anima-turbo-v1.1.safetensors", "te", "stable_diffusion", "vae", {})
    series = _series()
    series.bible["locations"][0].update(id="carriage_interior", name="Carriage Interior",
                                        tags="indoors, small wooden room, wooden benches")
    ch = Chapter(series_id=1, number=1, url="u", script={"panels": [
        {"shot": "extreme close-up", "location": "carriage_interior", "entries": ["blade"],
         "art_prompt": "blade resting on the carriage floor, dark background"},
        {"shot": "medium", "location": "carriage_interior", "art_prompt": "x",
         "cast": [{"look": "leylin_v1", "position": "center", "pose": "sitting"}]},
    ]})
    job = pipeline.design_panel_job(series, ch, 0, design)
    assert job.design is design and "no humans" in job.positive
    assert "Shown: Blade: dark metal, sword, runes" in job.positive
    assert "the cramped inside of a carriage" in job.positive and "carriage floor" not in job.positive
    assert pipeline.design_panel_job(series, ch, 1, design) is None  # the cast needs its references


def test_close_up_light_leaves_out_where_it_comes_from():
    assert pipeline.light_only("evening, golden sunset light through plank gaps, dust in the air") == (
        "evening, golden sunset light, dust in the air")


def test_solo_panels_negate_a_second_person():
    solo = _job({"shot": "close-up", "location": "carriage", "art_prompt": "x",
                 "cast": [{"look": "leylin_v1", "position": "center", "pose": "smiling"}]})
    two = _job({"shot": "medium", "location": "carriage", "art_prompt": "x",
                "cast": [{"look": "leylin_v1", "position": "left", "pose": "a"},
                         {"look": "george_v1", "position": "right", "pose": "b"}]})
    assert "multiple boys" in solo.negative and "2boys" in solo.negative
    assert "multiple boys" not in two.negative and "3boys" in two.negative and "2boys" not in two.negative


def test_minors_are_never_sexualized():
    series = _series()
    series.bible["characters"].append(
        {"id": "bessita", "name": "Bessita", "gender": "female", "age": "15",
         "looks": [{"id": "bessita_v1", "appearance_tags": "1girl, teenage girl, long hair, voluptuous, large breasts",
                    "outfit_tags": "red tight-fitting dress, low neckline, long sleeves"}]})
    ch = Chapter(series_id=1, number=1, url="u", script={"panels": [{
        "shot": "close-up", "location": "carriage", "art_prompt": "x",
        "cast": [{"look": "bessita_v1", "position": "center", "pose": "hands clasped, cleavage, hand on hip"}]}]})
    job = pipeline.panel_job(series, ch, 0)
    for word in ("voluptuous", "breasts", "low neckline", "tight-fitting", ", cleavage"):
        assert word not in job.positive
    assert "long sleeves" in job.positive and "hand on hip" in job.positive and "cleavage" in job.negative
    assert pipeline.is_minor({"age": "13-14"}) and pipeline.is_minor({"age": "about 14"})
    assert not pipeline.is_minor({"age": "about 45"}) and not pipeline.is_minor({"age": ""})


def test_jewelry_is_left_out_unless_the_panel_shows_it():
    bible = {"characters": [{"id": "l", "name": "L", "gender": "male", "looks": [
        {"id": "l_v1", "appearance_tags": "1boy", "outfit_tags": "tunic, ring on cord necklace, earrings",
         "entries": ["ring"]}]}],
        "items": [{"id": "ring", "name": "Ring", "tags": "ring, black metal band, hung on cord"}]}
    char, look = bible["characters"][0], bible["characters"][0]["looks"][0]
    assert pipeline.look_tags(char, look) == "1boy, tunic, earrings"
    assert pipeline.look_entries(bible, ["ring"]) == []
    assert not pipeline.without_jewelry("silver chain necklace, pendant")


def test_previous_chapters_say_how_everyone_was_last_seen():
    script = {"summary": "s", "panels": [
        {"shot": "wide", "location": "c", "cast": [{"look": "l_v1", "position": "center", "pose": "lying on floor"}],
         "action": "a", "bubbles": []},
        {"shot": "medium", "location": "c", "cast": [{"look": "l_v1", "position": "left", "pose": "bruised, sitting"},
                                                     {"look": "g_v1", "position": "right", "pose": "grinning"}],
         "action": "b", "bubbles": []}]}
    assert pipeline._compact_script(script).endswith("Last seen: l_v1: bruised, sitting; g_v1: grinning")


def test_grown_ups_are_tagged_as_the_image_model_knows_them():
    assert pipeline.appearance("1man, middle-aged man, scar") == "1boy, mature male, adult, scar"
    assert pipeline.appearance("1woman, golden hair") == "1girl, mature female, blonde hair"


def test_hair_colors_nobody_has_are_negated():
    assert pipeline.hair_color("1boy, short messy hair, brown hair") == "brown"
    assert pipeline.hair_color("platinum blonde hair") == "blonde"  # near white: neither is negated
    neg = pipeline.hair_negative(["1boy, brown hair, brown eyes"])
    assert "red hair" in neg and "orange hair" in neg and "white hair" in neg
    assert "brown hair" not in neg and "blonde hair" not in neg and "black hair" not in neg  # close to brown
    both = pipeline.hair_negative(["brown hair", "golden hair"])
    assert "blonde hair" not in both and "red hair" in both
    assert pipeline.hair_negative(["brown hair", "hooded figure"]) == ""  # someone's hair is unknown
    job = _job({"shot": "medium", "location": "carriage", "art_prompt": "",
                "cast": [{"look": "leylin_v1", "position": "center", "pose": "sitting"}]})
    assert "orange hair" in job.negative and "brown hair" not in job.negative
