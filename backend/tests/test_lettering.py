import numpy as np
from PIL import Image, ImageDraw

from app import lettering
from app.lettering import letter_panel, stitch


def _busy_bottom_panel(path, size=(832, 1216)):
    """Flat sky on top, noisy detail in the lower 60%."""
    img = Image.new("RGB", size, (120, 170, 220))
    rng = np.random.default_rng(0)
    noise = rng.integers(0, 255, (int(size[1] * 0.6), size[0], 3), dtype=np.uint8)
    img.paste(Image.fromarray(noise), (0, size[1] - noise.shape[0]))
    img.save(path)
    return path


def _spy_places(monkeypatch):
    boxes = []
    orig = lettering.Placer.place

    def spy(self, bw, bh, target_x):
        spot = orig(self, bw, bh, target_x)
        if spot:
            boxes.append((spot[0], spot[1], spot[0] + bw, spot[1] + bh))
        return spot

    monkeypatch.setattr(lettering.Placer, "place", spy)
    return boxes


def test_letter_and_stitch(tmp_path):
    src = _busy_bottom_panel(tmp_path / "p.png")
    panel = {"bubbles": [
        {"type": "narration", "speakers": [], "text": "The carriage rattled along the road."},
        {"type": "system", "speakers": [], "text": "[Beep! Danger Alert!]"},
        {"type": "speech", "speakers": ["leylin"], "text": "My head really hurts..."},
        {"type": "thought", "speakers": ["leylin"], "text": "Is this reincarnation?"},
        {"type": "shout", "speakers": ["angelia"], "text": "Hurry up!"},
    ]}
    lettered = letter_panel(src, panel, {"leylin": 0.3, "angelia": 0.7})
    assert lettered.width == 800 and lettered.height > 1169
    strips = stitch([lettered] * 6, tmp_path / "out")
    assert len(strips) >= 2
    assert all((tmp_path / "out" / s).exists() for s in strips)


def test_bubbles_go_to_empty_space_in_reading_order(tmp_path, monkeypatch):
    boxes = _spy_places(monkeypatch)
    src = _busy_bottom_panel(tmp_path / "p.png")
    letter_panel(src, {"bubbles": [
        {"type": "speech", "speakers": ["a"], "text": "Leylin, this is our family's heirloom."},
        {"type": "speech", "speakers": ["b"], "text": "Be the pride of the Farlier family!"},
        {"type": "thought", "speakers": ["a"], "text": "So this is the ring."},
    ]}, {"a": 0.25, "b": 0.75})
    assert len(boxes) == 3
    h = 1216 * 800 // 832
    for x0, y0, x1, y1 in boxes:
        assert y1 < h * 0.45, "bubble should sit in the flat top area"
    for i, a in enumerate(boxes):
        for b in boxes[i + 1:]:
            assert not (a[0] < b[2] and b[0] < a[2] and a[1] < b[3] and b[1] < a[3]), "bubbles overlap"
    tops = [b[1] for b in boxes]
    assert tops == sorted(tops), "reading order is top to bottom"


def test_bubble_near_its_speaker(tmp_path, monkeypatch):
    boxes = _spy_places(monkeypatch)
    src = tmp_path / "flat.png"
    Image.new("RGB", (832, 1216), (200, 200, 200)).save(src)
    letter_panel(src, {"bubbles": [{"type": "speech", "speakers": ["b"], "text": "Over here."}]}, {"b": 0.8})
    (x0, _, x1, _), = boxes
    assert (x0 + x1) / 2 > 400


def test_overflow_goes_to_gutter_in_order(tmp_path):
    src = tmp_path / "wide.png"
    img = Image.new("RGB", (1216, 832), (200, 200, 200))
    ImageDraw.Draw(img).rectangle((0, 300, 1216, 832), fill=(10, 10, 10))
    img.save(src)
    long = "Leylin, this is our family's heirloom, a Magus's promise. With it you may enter any academy."
    out = letter_panel(src, {"bubbles": [{"type": "speech", "speakers": [], "text": long}] * 4})
    panel_h = 832 * 800 // 1216
    assert out.height > panel_h  # some bubbles moved into a gutter


def test_overlays_are_blended_into_empty_space_and_bubbles_avoid_them(tmp_path, monkeypatch):
    src = _busy_bottom_panel(tmp_path / "p.png")
    # A cyan window on black: black must vanish, the window must land in the flat sky.
    over = Image.new("RGB", (1216, 832))
    ImageDraw.Draw(over).rectangle((400, 200, 800, 600), fill=(0, 200, 255))
    over.save(tmp_path / "window.png")
    boxes = _spy_places(monkeypatch)
    reserved = []
    orig = lettering.Placer.reserve

    def spy(self, bw, bh):
        spot = orig(self, bw, bh)
        reserved.append((spot[0], spot[1], spot[0] + bw, spot[1] + bh))
        return spot

    monkeypatch.setattr(lettering.Placer, "reserve", spy)
    panel = {"bubbles": [{"type": "speech", "speakers": [], "text": "What is this window?"}]}
    out = letter_panel(src, panel, {}, overlays=[tmp_path / "window.png"])
    (x0, y0, x1, y1), = reserved
    assert y1 < out.height * 0.4  # the sky, not the busy ground
    assert x1 - x0 == round(lettering.OVERLAY_SIZE * out.width)  # cropped to the window, then scaled
    r, g, b = out.getpixel(((x0 + x1) // 2, (y0 + y1) // 2))
    assert b > 240 and g > 200  # screen blend: the window shows over the sky
    for bx0, by0, bx1, by1 in boxes:  # the bubble doesn't cover it
        assert bx1 <= x0 or bx0 >= x1 or by1 <= y0 or by0 >= y1


def test_overlay_cutout_takes_out_a_gray_background(tmp_path):
    over = Image.new("RGB", (400, 300), (128, 128, 128))
    ImageDraw.Draw(over).rectangle((150, 100, 250, 200), fill=(128, 200, 255))
    over.save(tmp_path / "o.png")
    cut = lettering.overlay_cutout(tmp_path / "o.png")
    assert cut.size == (100 + 32, 100 + 32)  # cropped to the window, with padding
    assert cut.getpixel((0, 0)) == (0, 0, 0)  # the background is black: see-through when screened
    r, g, b = cut.getpixel((cut.width // 2, cut.height // 2))
    assert r == 0 and 130 < g < 150 and b == 255  # the glow is stretched back to full range


def test_sfx_ink_stays_in_its_box():
    from PIL import Image as _Image

    from app import lettering as L
    f, wrapped, tw, th, _, _ = L._bubble_layout({"type": "sfx", "text": "Clatter... clatter"})
    img = _Image.new("RGB", (tw + 200, th + 200), "white")
    d = L.ImageDraw.Draw(img)
    l, t, _, _ = L._sfx_box(wrapped, f)
    d.multiline_text((100 - l, 100 - t), wrapped, font=f, fill=(255, 230, 60), spacing=6,
                     stroke_width=L.SFX_STROKE, stroke_fill=L.INK)
    box = _Image.eval(img.convert("L"), lambda v: 255 if v < 250 else 0).getbbox()
    assert box[0] >= 99 and box[1] >= 99 and box[2] <= 100 + tw + 1 and box[3] <= 100 + th + 1


def test_bubble_text_is_centered(tmp_path, monkeypatch):
    boxes = _spy_places(monkeypatch)
    src = tmp_path / "flat.png"
    Image.new("RGB", (832, 1216), (90, 90, 90)).save(src)
    for kind in ("thought", "speech", "shout"):
        boxes.clear()
        out = np.asarray(letter_panel(src, {"bubbles": [{"type": kind, "speakers": [], "text": "My head really hurts..."}]},
                                      {}).convert("L"))
        x0, y0, x1, y1 = boxes[0]
        inset = 14 if kind == "thought" else (x1 - x0) // 5
        inner = out[y0 + 10:y1 - 10, x0 + inset:x1 - inset]
        ys, xs = np.nonzero(inner < 100)
        text_cx = x0 + inset + (xs.min() + xs.max()) / 2
        text_cy = y0 + 10 + (ys.min() + ys.max()) / 2
        assert abs(text_cx - (x0 + x1) / 2) <= 2, kind
        assert abs(text_cy - (y0 + y1) / 2) <= 2, kind
