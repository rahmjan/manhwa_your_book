import asyncio

from PIL import Image

from app import bible as bible_mod
from app import comfy, pipeline, settings, sheets
from app.models import Chapter, Series


def _bible():
    return {
        "style": {"positive_prefix": "masterpiece", "negative": "lowres"},
        "characters": [{"id": "leylin", "name": "Leylin", "gender": "male",
                        "looks": [{"id": "leylin_v1", "appearance_tags": "1boy, brown hair", "outfit_tags": "tunic"}]}],
        "locations": [{"id": "carriage", "name": "Carriage", "tags": "wooden plank walls",
                       "lightings": [{"id": "day", "tags": "sunlight through plank gaps"}]}],
    }


def test_scene_lightings_are_shared_and_new_ones_added():
    scenes = [{"id": "s1", "location": "carriage", "lighting": "day", "lighting_tags": "different words"},
              {"id": "s2", "location": "carriage", "lighting": "Late Night", "lighting_tags": "moonlight"},
              {"id": "s3", "location": "nowhere", "lighting": "day", "lighting_tags": ""}]
    b = bible_mod.apply_scenes(_bible(), scenes)
    lightings = b["locations"][0]["lightings"]
    assert lightings == [{"id": "day", "tags": "sunlight through plank gaps"}, {"id": "late_night", "tags": "moonlight"}]
    assert scenes[1]["lighting"] == "late_night"
    assert set(bible_mod.sets(b)) == {"carriage/day", "carriage/late_night"}


def test_panel_place_uses_the_bible_lighting():
    b = _bible()
    script = {"scenes": [{"id": "s1", "location": "carriage", "lighting": "day", "lighting_tags": "ignored"}]}
    loc, lighting = bible_mod.panel_place(b, script, {"scene": "s1"})
    assert loc["id"] == "carriage" and lighting["tags"] == "sunlight through plank gaps"
    # Scripts from before scenes name the location directly.
    assert bible_mod.panel_place(b, {}, {"location": "carriage"}) == (b["locations"][0], None)


def test_unknown_panel_scenes_continue_the_previous_scene():
    script = {"scenes": [{"id": "s1"}, {"id": "s2"}],
              "panels": [{"scene": "x"}, {"scene": "s2"}, {"scene": "s9"}, {}]}
    assert [p["scene"] for p in bible_mod.normalize_scenes(script)["panels"]] == ["s1", "s2", "s2", "s2"]


def _chapter(panels):
    return Chapter(series_id=77, number=1, url="u", script={
        "scenes": [{"id": "s1", "location": "carriage", "lighting": "day", "lighting_tags": ""}], "panels": panels})


def test_panels_are_drawn_in_their_scene(monkeypatch):
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")
    series = Series(id=77, title="t", start_url="u", bible=_bible())
    cast = [{"look": "leylin_v1", "position": "center", "pose": "sitting"}]
    ch = _chapter([{"shot": "wide", "scene": "s1", "cast": [], "art_prompt": "high angle"},
                   {"shot": "close-up", "scene": "s1", "cast": cast, "art_prompt": "face focus"}])
    assert pipeline.sets_needed(series, [ch]) == ["carriage/day"]

    job = pipeline.panel_job(series, ch, 0)
    assert "wooden plank walls" in job.positive and "sunlight through plank gaps" in job.positive
    assert job.init_image is None and not job.refs  # no location sheet yet

    plate = pipeline.set_path(77, "carriage/day")
    plate.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", pipeline.SET_SIZE).save(plate)
    wide, close = pipeline.panel_job(series, ch, 0), pipeline.panel_job(series, ch, 1)
    assert wide.init_image and Image.open(wide.init_image).size == (wide.width, wide.height)
    assert wide.denoise == pipeline.SET_DENOISE
    assert [r.weight for r in wide.refs] == [pipeline.SET_WEIGHT["wide"]]
    assert close.init_image is None and close.refs[-1].images == [plate]
    assert close.refs[-1].weight == pipeline.SET_WEIGHT["close-up"]


def test_drawing_goes_from_the_smallest_pieces_up(monkeypatch):
    """Parts before entries, entries before the look and place that show them."""
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")
    drawn = []

    async def fake_render(job, out):
        drawn.append((out.relative_to(pipeline.config.series_dir(78)).as_posix(), job))
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height), (128, 128, 128)).save(out)

    async def no_models(kind):
        return []

    monkeypatch.setattr(comfy, "render", fake_render)
    monkeypatch.setattr(comfy, "models", no_models)
    bible = _bible()
    bible["materials"] = [{"id": "star_iron", "name": "Star iron", "tags": "dark metal"}]
    bible["races"] = [{"id": "elf", "name": "Elf", "tags": "pointy ears"}]
    bible["factions"] = [{"id": "order", "name": "Order", "tags": "white robe", "parts": ["elf"]}]
    bible["items"] = [{"id": "banner", "name": "Banner", "tags": "banner, crest", "parts": ["star_iron"]}]
    bible["characters"][0]["looks"][0]["entries"] = ["order"]
    bible["locations"][0]["entries"] = ["banner"]
    series = Series(id=78, title="t", start_url="u", bible=bible)

    async def draw_all():
        while await pipeline.draw_next_reference(series, ["leylin_v1"], use_refs=True):
            pass
        while await pipeline.draw_next_set(series, ["carriage/day"]):
            pass

    asyncio.run(draw_all())
    order = [path for path, _ in drawn]
    assert order == ["entries/races/elf.png", "entries/factions/order.png", "looks/leylin_v1/body.png",
                     "looks/leylin_v1/face.png", "entries/materials/star_iron.png", "entries/items/banner.png",
                     "locations/carriage/day.png"]
    jobs = dict(drawn)
    assert "pointy ears" in jobs["entries/factions/order.png"].positive  # a part's tags carry up
    body = jobs["looks/leylin_v1/body.png"]
    # A faction brings its race, not its uniform: the look's outfit says what the person wears.
    assert "white robe" not in body.positive and "pointy ears" in body.positive
    assert [r.images for r in body.refs] == [[pipeline.config.series_dir(78) / "entries/races/elf.png"]]
    assert "dark metal" in jobs["locations/carriage/day.png"].positive
    # An object is drawn once, inside a box that leaves no room for copies of it.
    banner = jobs["entries/items/banner.png"]
    assert (banner.width, banner.height) == sheets.OBJECT_SIZE and banner.canvas_mask is not None


def test_entry_pictures_plain_objects_and_abilities_in_use(monkeypatch):
    """Objects are plain unless their tags say otherwise; only abilities with a look get a picture,
    showing their owner using them."""
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")
    drawn = {}

    async def fake_render(job, out):
        drawn[out.stem] = job
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height), (128, 128, 128)).save(out)

    monkeypatch.setattr(comfy, "render", fake_render)
    bible = _bible()
    bible["style"].update(positive_prefix="masterpiece, detailed eyes", setting_tags="medieval, european fantasy")
    bible["items"] = [{"id": "sword", "name": "Sword", "tags": "sword, plain steel blade"},
                      {"id": "gem", "name": "Gem", "tags": "gem, glowing"}]
    bible["abilities"] = [{"id": "breathing", "name": "Breathing", "tags": "black sweat"},
                          {"id": "vision", "name": "Vision", "tags": "blue wireframe", "owner": "leylin",
                           "picture": True}]
    series = Series(id=79, title="t", start_url="u", bible=bible)

    async def draw_all():
        while await pipeline.draw_next_entry(series, ["sword", "gem", "breathing", "vision"]):
            pass

    asyncio.run(draw_all())
    assert set(drawn) == {"sword", "gem", "vision"}  # a breathing method has no picture of its own
    sword, gem, vision = drawn["sword"], drawn["gem"], drawn["vision"]
    assert "detailed eyes" not in sword.positive and "fantasy" not in sword.positive
    assert "ornate" in sword.negative and "glowing" in sword.negative
    assert "glowing" not in gem.negative  # asked for by its tags
    assert "1boy" in vision.positive and "brown hair" in vision.positive and "blue wireframe" in vision.positive


def test_creatures_are_drawn_like_cast_and_overlays_left_to_the_letterer(monkeypatch):
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")
    bible = _bible()
    bible["monsters"] = [{"id": "wolf", "name": "Wolf", "tags": "black wolf, red eyes"}]
    bible["others"] = [{"id": "window", "name": "Window", "tags": "blue system window", "overlay": True}]
    series = Series(id=80, title="t", start_url="u", bible=bible)
    sheet = pipeline.entry_path(80, "monsters", "wolf")
    sheet.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (sheets.OBJECT.width, sheets.OBJECT.height)).save(sheet)
    panels = bible_mod.normalize_panels(bible, [{
        "shot": "medium", "scene": "s1", "art_prompt": "",
        "cast": [{"look": "leylin_v1", "position": "left", "pose": "standing"}],
        "creatures": [{"entry": "wolf", "position": "right", "pose": "snarling"},
                      {"entry": "window", "position": "center", "pose": ""}],  # not a creature: dropped
        "entries": ["wolf", "window"]}])
    assert [c["entry"] for c in panels[0]["creatures"]] == ["wolf"]
    ch = _chapter(panels)
    assert "wolf" in pipeline.entries_needed(series, [ch])

    job = pipeline.panel_job(series, ch, 0)
    assert "black wolf" in job.positive and "snarling" in job.positive
    assert "solo" not in job.positive  # the boy isn't alone
    assert "blue system window" not in job.positive  # pasted over the panel instead
    wolf_ref = job.refs[-1]
    assert wolf_ref.weight == pipeline.CREATURE_WEIGHT and wolf_ref.mask is not None
    assert wolf_ref.images == [sheets.views(sheet, sheets.OBJECT)["front"]]
    assert len(job.regions) == 2  # the boy's and the wolf's

    window = pipeline.entry_path(80, "others", "window")
    window.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (8, 8)).save(window)
    assert pipeline.panel_overlays(series, panels[0]) == [window]


def test_overlay_pictures_glow(monkeypatch):
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")
    drawn = {}

    async def fake_render(job, out):
        drawn[out.stem] = job
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height), (128, 128, 128)).save(out)

    monkeypatch.setattr(comfy, "render", fake_render)
    bible = _bible()
    bible["others"] = [{"id": "window", "name": "Window", "tags": "blue system window", "overlay": True},
                       {"id": "seal", "name": "Seal", "tags": "red seal"}]
    series = Series(id=81, title="t", start_url="u", bible=bible)

    async def draw_all():
        while await pipeline.draw_next_entry(series, ["window", "seal"]):
            pass

    asyncio.run(draw_all())
    assert "glowing" in drawn["window"].positive and "glowing" not in drawn["seal"].positive


ANIMA = comfy.Design("anima-turbo-v1.1.safetensors", "qwen_3_06b_base.safetensors", "stable_diffusion",
                     "qwen_image_vae.safetensors", dict(comfy.DISTILLED_SAMPLING))


def test_design_model_draws_things_and_places_in_sentences(monkeypatch):
    """With a design model, objects and overlays are described in sentences and drawn with it;
    figures and abilities in use stay with the checkpoint (their sheets feed the references)."""
    drawn = {}

    async def fake_render(job, out):
        drawn[out.stem] = job
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height), (128, 128, 128)).save(out)

    async def design_model(place=False):
        return ANIMA

    monkeypatch.setattr(comfy, "render", fake_render)
    monkeypatch.setattr(comfy, "design_model", design_model)
    bible = _bible()
    bible["items"] = [{"id": "bottle", "name": "Bessita's 'Medicine' Bottle", "tags": "bottle, cork stopper"}]
    bible["others"] = [{"id": "window", "name": "Window", "tags": "blue system window", "overlay": True}]
    bible["abilities"] = [{"id": "vision", "name": "Vision", "tags": "blue wireframe", "owner": "leylin",
                           "picture": True}]
    bible["locations"] = [{"id": "carriage_interior", "name": "Carriage Interior",
                           "tags": "indoors, small wooden room, benches", "lightings": [{"id": "day", "tags": "sunlight"}]}]
    series = Series(id=82, title="t", start_url="u", bible=bible)

    async def draw_all():
        while await pipeline.draw_next_entry(series, ["bottle", "window", "vision"]):
            pass
        while await pipeline.draw_next_set(series, ["carriage_interior/day"]):
            pass

    asyncio.run(draw_all())
    bottle, window, vision, place = drawn["bottle"], drawn["window"], drawn["vision"], drawn["day"]
    assert bottle.design is ANIMA and window.design is ANIMA and place.design is ANIMA
    assert vision.design is None  # drawn with its owner's face reference
    assert "One single bottle only (Bessitas Medicine Bottle)" in bottle.positive
    assert "black background" in window.positive
    assert "inside of a carriage" in place.positive and "sunlight" in place.positive


def test_design_workflow():
    job = comfy.Job(positive="p", negative="n", width=1216, height=832, seed=1, design=ANIMA)
    nodes = comfy.build_workflow(job, {})
    kinds = [n["class_type"] for n in nodes.values()]
    assert kinds[:3] == ["UNETLoader", "CLIPLoader", "VAELoader"] and "CheckpointLoaderSimple" not in kinds
    sampler = next(n for n in nodes.values() if n["class_type"] == "KSampler")["inputs"]
    assert sampler["steps"] == 10 and sampler["cfg"] == 1.0


def test_cut_out_sheets_are_recognised(tmp_path):
    from PIL import ImageDraw
    full, cut = tmp_path / "full.png", tmp_path / "cut.png"
    Image.new("RGB", (400, 300), (60, 40, 30)).save(full)
    im = Image.new("RGB", (400, 300), "white")
    ImageDraw.Draw(im).rectangle((40, 30, 360, 270), fill=(60, 40, 30))
    im.save(cut)
    assert not pipeline.cut_out(full) and pipeline.cut_out(cut)


def test_automatic_design_model_prefers_full_model_for_places(monkeypatch):
    async def installed():
        return {"anima-turbo-v1.1.safetensors": ANIMA,
                "anima-aesthetic-v1.1.safetensors": comfy.Design("anima-aesthetic-v1.1.safetensors", "te", "t", "v",
                                                                 dict(comfy.BASE_SAMPLING["anima"])),
                "z-anime-distill-8step-fp8.safetensors": comfy.Design("z-anime-distill-8step-fp8.safetensors", "te",
                                                                      "lumina2", "v", dict(comfy.DISTILLED_SAMPLING))}
    monkeypatch.setattr(comfy, "design_models", installed)
    monkeypatch.setitem(settings._settings, "design_model", "auto")
    assert asyncio.run(comfy.design_model(place=True)).unet == "anima-aesthetic-v1.1.safetensors"
    assert asyncio.run(comfy.design_model()).unet == "anima-turbo-v1.1.safetensors"
    monkeypatch.setitem(settings._settings, "design_model", "z-anime-distill-8step-fp8.safetensors")
    assert asyncio.run(comfy.design_model(place=True)).unet == "z-anime-distill-8step-fp8.safetensors"
    monkeypatch.setitem(settings._settings, "design_model", "")
    assert asyncio.run(comfy.design_model()) is None


def test_collages_are_recognised(tmp_path):
    from PIL import ImageDraw
    rng = __import__("random").Random(1)
    one, split = tmp_path / "one.png", tmp_path / "split.png"
    im = Image.new("RGB", (300, 400), (90, 70, 60))
    d = ImageDraw.Draw(im)
    for _ in range(200):  # busy picture, no line across
        x, y = rng.randrange(300), rng.randrange(400)
        d.ellipse((x, y, x + 20, y + 20), fill=(rng.randrange(256), 40, 40))
    im.save(one)
    d.rectangle((0, 198, 300, 201), fill="black")  # a gutter
    d.rectangle((0, 202, 300, 400), fill=(200, 180, 160))
    im.save(split)
    assert not pipeline.collage(one) and pipeline.collage(split)


def test_faction_figures_take_their_members_sex():
    bible = {"characters": [
        {"id": "a", "gender": "male", "looks": [{"id": "a_v1", "appearance_tags": "1boy", "entries": ["guard"]}]},
        {"id": "b", "gender": "male", "looks": [{"id": "b_v1", "appearance_tags": "1boy", "entries": ["guard"]}]},
        {"id": "c", "gender": "female", "looks": [{"id": "c_v1", "appearance_tags": "1girl", "entries": ["guild"]}]},
        {"id": "d", "gender": "male", "looks": [{"id": "d_v1", "appearance_tags": "1boy", "entries": ["guild"]}]},
    ]}
    assert pipeline.members_sex(bible, "guard") == "boy"
    assert pipeline.members_sex(bible, "guild") is None  # no majority
    assert pipeline.members_sex(bible, "nobody") is None


def test_dark_or_cut_out_sheets_are_drawn_again_and_the_best_kept(monkeypatch):
    shades = iter([5, 250, 90])  # too dark, blank white, fine
    drawn = []

    async def fake_render(job, out):
        drawn.append(job.seed)
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (64, 48), (next(shades),) * 3).save(out)

    monkeypatch.setattr(comfy, "render", fake_render)
    bible = _bible()
    bible["locations"] = [{"id": "room", "name": "Room", "tags": "indoors", "lightings": [{"id": "night", "tags": "dark"}]}]
    series = Series(id=83, title="t", start_url="u", bible=bible)
    asyncio.run(pipeline.draw_next_set(series, ["room/night"]))
    path = pipeline.set_path(83, "room/night")
    assert len(drawn) == 3 and drawn[1] == drawn[0] + 1
    assert Image.open(path).getpixel((0, 0))[0] == 90 and not list(path.parent.glob("*-try*"))


def test_wide_panels_with_people_are_laid_out_by_the_design_model_first(monkeypatch):
    drawn = []

    async def fake_render(job, out):
        drawn.append((out.parent.name, out.stem, job.design is not None, job.init_image, job.denoise))
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height), (128, 128, 128)).save(out)

    async def design_model(place=False):
        return ANIMA

    monkeypatch.setattr(comfy, "render", fake_render)
    monkeypatch.setattr(comfy, "design_model", design_model)
    series = Series(id=84, title="t", start_url="u", bible=_bible())
    ch = Chapter(series_id=84, number=1, url="u", script={"panels": [
        {"shot": "close-up", "cast": [{"look": "leylin_v1", "position": "center", "pose": "smiling"}], "art_prompt": "x"},
        {"shot": "wide", "cast": [{"look": "leylin_v1", "position": "center", "pose": "lying on floor"}],
         "art_prompt": "high angle"},
    ]})
    class Session:
        def add(self, obj): pass
        def commit(self): pass
        def refresh(self, obj): pass

    asyncio.run(pipeline.render_next_panel(Session(), series, ch))  # the layout, before any panel
    assert drawn[0][:3] == ("layouts", "001", True)
    while ch.status != "rendered":
        asyncio.run(pipeline.render_next_panel(Session(), series, ch))
    wide = next(d for d in drawn if d[:2] == ("panels", "001"))
    assert not wide[2] and wide[3] == pipeline.layout_path(ch, 1) and wide[4] == pipeline.LAYOUT_DENOISE
    close = next(d for d in drawn if d[:2] == ("panels", "000"))
    assert close[3] is None  # other shots are drawn in one go


def test_other_lightings_of_a_place_are_its_brightest_sheet_relit(monkeypatch):
    drawn = []

    async def fake_render(job, out):
        drawn.append((out.stem, job))
        out.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (job.width, job.height), (200, 180, 150) if out.stem == "day" else (10, 10, 20)).save(out)

    monkeypatch.setattr(comfy, "render", fake_render)
    bible = _bible()
    bible["locations"][0]["lightings"] = [{"id": "night", "tags": "night, moonlight through plank gaps"},
                                          {"id": "day", "tags": "daytime, sunlight through plank gaps"}]
    series = Series(id=85, title="t", start_url="u", bible=bible)

    async def draw(keys):
        while await pipeline.draw_next_set(series, keys):
            pass

    asyncio.run(draw(["carriage/night"]))
    # Only the night is needed, but the day is drawn first: darkening a picture works, brightening doesn't.
    assert [name for name, _ in drawn] == ["day", "night"]
    day, night = drawn[0][1], drawn[1][1]
    assert day.init_image is None
    assert night.init_image and night.denoise == pipeline.RELIGHT_DENOISE and len(drawn) == 2  # dark is fine
    graded = Image.open(night.init_image).getpixel((0, 0))
    assert graded[2] > graded[0] and sum(graded) < sum((200, 180, 150)) / 2  # darker and bluer
    assert pipeline.set_base(series, "carriage/day") == pipeline.set_path(85, "carriage/night")


def test_panels_follow_the_earlier_panels_of_their_scene(monkeypatch):
    monkeypatch.setitem(settings._settings, "image_model", "Illustrious-XL-v0.1.safetensors")
    series = Series(id=86, title="t", start_url="u", bible=_bible())
    solo = [{"look": "leylin_v1", "position": "center", "pose": "sitting"}]
    ch = Chapter(series_id=86, number=1, url="u", script={
        "scenes": [{"id": "s1", "location": "carriage", "lighting": "day"},
                   {"id": "s2", "location": "carriage", "lighting": "day"}],
        "panels": [{"shot": "medium", "scene": "s1", "cast": solo, "art_prompt": "a"},
                   {"shot": "medium", "scene": "s2", "cast": solo, "art_prompt": "b"},
                   {"shot": "close-up", "scene": "s1", "cast": solo, "art_prompt": "c"}]})
    for i in range(2):
        path = pipeline.panel_path(ch, i)
        path.parent.mkdir(parents=True, exist_ok=True)
        Image.new("RGB", (8, 8)).save(path)
    face, _ = pipeline.ref_paths(86, "leylin_v1")
    face.parent.mkdir(parents=True, exist_ok=True)
    Image.new("RGB", (sheets.FACE.width, sheets.FACE.height)).save(face)
    assert pipeline.earlier_panel(ch, 2, "leylin_v1") == pipeline.panel_path(ch, 0)  # not s2's panel
    assert pipeline.earlier_panel(ch, 0, "leylin_v1") is None
    refs = pipeline.panel_job(series, ch, 2).refs
    assert [r.images for r in refs if not r.face] == [[pipeline.panel_path(ch, 0)]]
    assert refs[-1].weight == pipeline.CONTINUITY_WEIGHT


def test_panels_with_more_faces_than_people_are_drawn_again(monkeypatch, tmp_path):
    from app import lettering
    path = tmp_path / "p.png"
    Image.new("RGB", (832, 1216), (90, 90, 90)).save(path)
    monkeypatch.setattr(lettering, "detect_faces", lambda im: [(0, 0, 200, 200), (300, 300, 200, 200), (0, 0, 40, 40)])
    solo = {"shot": "close-up", "cast": [{"look": "a"}]}
    assert pipeline.panel_faults(solo, path) == ["more faces than people"]  # the small one doesn't count
    assert not pipeline.panel_faults({**solo, "extras": [{"tags": "1girl"}]}, path)
    assert not pipeline.panel_faults({**solo, "shot": "wide"}, path)


def test_lettering_a_chapter_with_a_panel_missing_draws_it_first():
    ch = Chapter(series_id=87, number=1, url="u", status="rendered",
                 script={"panels": [{"shot": "medium", "cast": [], "bubbles": []}]})

    class Session:
        def add(self, obj): pass
        def commit(self): pass
        def refresh(self, obj): pass

    pipeline.letter(Session(), Series(id=87, title="t", start_url="u", bible=_bible()), ch)
    assert ch.status == "scripted"
