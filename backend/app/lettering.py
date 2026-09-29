"""Speech bubbles, narration boxes, and stitching panels into webtoon strips.

Narration / system boxes go in the gutter above a panel (webtoon style).
Speech-type bubbles are placed in the emptiest part of the image: low edge
density, away from detected faces, in reading order (top to bottom), near their
speaker, with the tail pointing at the speaker.
Overlays (a system window or hologram the panel shows) are pasted in first, in the
emptiest spot, blended so their background disappears; bubbles avoid them.
"""

import subprocess
import textwrap
from functools import lru_cache
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont

from . import config

GUTTER = 60
MAX_STRIP_H = 6000
MARGIN = 20
BG = (255, 255, 255)
INK = (20, 20, 20)
SYSTEM_BG = (18, 38, 70)
SYSTEM_FG = (140, 220, 255)
GUTTER_TYPES = ("narration", "system")
OVERLAY_SIZE = 0.5  # an overlay's longer side, as a share of the panel's width


# ---- fonts / text -------------------------------------------------------------------

@lru_cache
def _font_path(pattern: str) -> str | None:
    try:
        return subprocess.run(
            ["fc-match", "-f", "%{file}", pattern], capture_output=True, text=True, check=True
        ).stdout or None
    except (OSError, subprocess.CalledProcessError):
        return None


@lru_cache
def font(size: int, style: str = "sans:bold") -> ImageFont.FreeTypeFont:
    path = _font_path(style)
    if path:
        f = ImageFont.truetype(path, size)
        if path.endswith("[wght].ttf"):
            try:
                f.set_variation_by_axes([700 if "bold" in style else 500])
            except OSError:
                pass
        return f
    return ImageFont.load_default(size)


def _wrap(text: str, width_chars: int) -> str:
    return "\n".join(textwrap.wrap(text, width_chars)) or text


_probe = ImageDraw.Draw(Image.new("RGB", (1, 1)))


def _text_box(text: str, f) -> tuple[int, int]:
    l, t, r, b = _probe.multiline_textbbox((0, 0), text, font=f, align="center", spacing=6)
    return int(r - l + 0.5), int(b - t + 0.5)


def _centered_text(d: ImageDraw.ImageDraw, box, text: str, f, fill) -> None:
    """Text whose ink is centered in `box`. Drawn at the box's corner plus padding, it sat low and
    left: fonts start their ink below and right of the point they are drawn at."""
    l, t, r, b = _probe.multiline_textbbox((0, 0), text, font=f, align="center", spacing=6)
    cx, cy = (box[0] + box[2]) / 2, (box[1] + box[3]) / 2
    d.multiline_text((round(cx - (l + r) / 2), round(cy - (t + b) / 2)), text, font=f, fill=fill,
                     align="center", spacing=6)


# ---- where is the empty space? --------------------------------------------------------

@lru_cache
def _face_detector():
    path = config.ANIME_FACE_CASCADE
    return cv2.CascadeClassifier(str(path)) if path.exists() else None


def detect_faces(img: Image.Image) -> list[tuple[int, int, int, int]]:
    det = _face_detector()
    if det is None:
        return []
    gray = cv2.equalizeHist(np.asarray(img.convert("L")))
    found = det.detectMultiScale(gray, scaleFactor=1.1, minNeighbors=4, minSize=(40, 40))
    return [tuple(int(v) for v in f) for f in found]


def busy_map(img: Image.Image, faces) -> np.ndarray:
    """Per-pixel 'please don't cover this' cost in [0, ~4]."""
    g = np.asarray(img.convert("L"), dtype=np.float32) / 255
    gy, gx = np.gradient(g)
    edges = np.hypot(gx, gy)
    edges = cv2.blur(edges, (15, 15))
    edges /= max(float(np.percentile(edges, 95)), 1e-6)
    cost = np.clip(edges, 0, 1.5)
    for x, y, w, h in faces:
        px, py = int(w * 0.25), int(h * 0.25)
        cost[max(0, y - py): y + h + py, max(0, x - px): x + w + px] += 3.0
    return cost


class Placer:
    def __init__(self, img: Image.Image):
        self.w, self.h = img.size
        self.faces = detect_faces(img)
        cost = busy_map(img, self.faces)
        self.integral = cv2.integral(cost.astype(np.float64))
        self.placed: list[tuple[int, int, int, int]] = []  # bubbles
        self.reserved: list[tuple[int, int, int, int]] = []  # overlays: kept free, but not read
        self.min_y = MARGIN

    def _mean_cost(self, xs, ys, bw, bh):
        I = self.integral
        s = I[ys + bh, xs + bw] - I[ys, xs + bw] - I[ys + bh, xs] + I[ys, xs]
        return s / (bw * bh)

    def place(self, bw: int, bh: int, target_x: float | None) -> tuple[int, int] | None:
        """Best free spot for a bw x bh box, or None if it doesn't fit anywhere."""
        if bw > self.w - 2 * MARGIN or bh > self.h - 2 * MARGIN:
            return None
        spot = self._search(bw, bh, target_x, self.min_y)
        if spot:  # otherwise reading order can't be kept inside the panel
            x, y = spot
            self.placed.append((x, y, x + bw, y + bh))
            self.min_y = y + bh // 3  # next bubble reads after this one
        return spot

    def reserve(self, bw: int, bh: int) -> tuple[int, int] | None:
        """Best free spot for something that isn't read in order (an overlay)."""
        if bw > self.w - 2 * MARGIN or bh > self.h - 2 * MARGIN:
            return None
        spot = self._search(bw, bh, None, MARGIN)
        if spot:
            self.reserved.append((spot[0], spot[1], spot[0] + bw, spot[1] + bh))
        return spot

    def _search(self, bw, bh, target_x, min_y):
        step = 12
        xs = np.arange(MARGIN, self.w - bw - MARGIN + 1, step)
        ys = np.arange(min(min_y, self.h - bh - MARGIN), self.h - bh - MARGIN + 1, step)
        X, Y = np.meshgrid(xs, ys)
        X, Y = X.ravel(), Y.ravel()
        if not len(X):
            return None
        cost = self._mean_cost(X, Y, bw, bh)
        cost += 0.5 * (Y / self.h)  # prefer the top: webtoons read downward
        if target_x is not None:
            cost += 0.4 * np.abs((X + bw / 2) / self.w - target_x)
        for x0, y0, x1, y1 in self.placed + self.reserved:
            hit = (X < x1 + 8) & (X + bw > x0 - 8) & (Y < y1 + 8) & (Y + bh > y0 - 8)
            cost[hit] = np.inf
        k = int(np.argmin(cost))
        return None if np.isinf(cost[k]) else (int(X[k]), int(Y[k]))

    def speaker_point(self, target_x: float) -> tuple[int, int]:
        """Where a tail should point: the face nearest the speaker's region, else mid-body."""
        tx = target_x * self.w
        if self.faces:
            fx, fy, fw, fh = min(self.faces, key=lambda f: abs(f[0] + f[2] / 2 - tx))
            if abs(fx + fw / 2 - tx) < self.w * 0.3:
                return int(fx + fw / 2), int(fy + fh * 0.8)
        return int(tx), int(self.h * 0.45)


# ---- drawing ------------------------------------------------------------------------------

def _gutter_box(text: str, kind: str, width: int) -> Image.Image:
    f = font(26, "sans:italic" if kind == "narration" else "sans:bold")
    wrapped = _wrap(text, 40)
    tw, th = _text_box(wrapped, f)
    pad = 22
    img = Image.new("RGB", (width, th + pad * 2 + 20), BG)
    d = ImageDraw.Draw(img)
    x0 = (width - tw) // 2 - pad
    box = (x0, 10, x0 + tw + pad * 2, 10 + th + pad * 2)
    if kind == "system":
        d.rounded_rectangle(box, 10, fill=SYSTEM_BG, outline=SYSTEM_FG, width=3)
        fg = SYSTEM_FG
    else:
        d.rectangle(box, fill=(250, 246, 232), outline=INK, width=2)
        fg = INK
    _centered_text(d, box, wrapped, f, fg)
    return img


def _gutter_speech(text: str, width: int) -> Image.Image:
    """A bubble that didn't fit inside the panel goes in the gutter above it."""
    f = font(28)
    wrapped = _wrap(text, 40)
    tw, th = _text_box(wrapped, f)
    pad_x, pad_y = 30, 20
    img = Image.new("RGB", (width, th + pad_y * 2 + 20), BG)
    d = ImageDraw.Draw(img)
    x0 = (width - tw) // 2 - pad_x
    box = (x0, 10, x0 + tw + pad_x * 2, 10 + th + pad_y * 2)
    d.rounded_rectangle(box, 40, fill=BG, outline=INK, width=3)
    _centered_text(d, box, wrapped, f, INK)
    return img


def _bubble_layout(bubble: dict, wrap: int = 22):
    kind = bubble["type"]
    if kind == "sfx":
        f = font(56)
        wrapped = _wrap(bubble["text"], 14)
        l, t, r, b = _sfx_box(wrapped, f)
        return f, wrapped, r - l, b - t, 0, 0
    shout = kind == "shout"
    f = font(34 if shout else 26 if kind == "whisper" else 28)
    wrapped = _wrap(bubble["text"].upper() if shout else bubble["text"], wrap)
    tw, th = _text_box(wrapped, f)
    if kind == "thought":
        return f, wrapped, tw, th, 30, 22
    # an ellipse needs ~sqrt(2) more room than its text box
    return f, wrapped, tw, th, int(tw * 0.22) + 26, int(th * 0.25) + 22


SFX_STROKE = 4


def _sfx_box(text: str, f) -> tuple[int, int, int, int]:
    """Where sound-effect text is inked, outline included, relative to where it is drawn."""
    return tuple(int(v) for v in _probe.multiline_textbbox((0, 0), text, font=f, spacing=6,
                                                          stroke_width=SFX_STROKE))


def _tail(d: ImageDraw.ImageDraw, box, target, fill, outline):
    x0, y0, x1, y1 = box
    cx, cy = (x0 + x1) / 2, (y0 + y1) / 2
    vx, vy = target[0] - cx, target[1] - cy
    dist = max((vx * vx + vy * vy) ** 0.5, 1)
    ux, uy = vx / dist, vy / dist
    rx, ry = (x1 - x0) / 2, (y1 - y0) / 2
    # distance from the center to the ellipse edge in the target's direction
    t = 1 / max(((ux / rx) ** 2 + (uy / ry) ** 2) ** 0.5, 1e-6)
    ex, ey = cx + ux * t, cy + uy * t
    length = min(70, max(30, dist - t - 20))
    tip = (ex + ux * length, ey + uy * length)
    nx, ny = -uy * 14, ux * 14
    bx, by = ex - ux * 18, ey - uy * 18
    d.polygon([(bx + nx, by + ny), (bx - nx, by - ny), tip], fill=fill, outline=outline, width=3)


def _draw_bubble(img: Image.Image, placer: Placer, bubble: dict, speaker_x: dict[str, float]) -> bool:
    """Draw a bubble inside the panel; False if there is no room for it."""
    kind = bubble["type"]
    wide = img.width > img.height
    f, wrapped, tw, th, pad_x, pad_y = _bubble_layout(bubble, 30 if wide else 22)
    targets = [speaker_x[s] for s in bubble.get("speakers") or [] if s in speaker_x]
    target_x = sum(targets) / len(targets) if targets else None
    w, h = tw + pad_x * 2, th + pad_y * 2
    d = ImageDraw.Draw(img)
    spot = placer.place(w, h + (40 if targets else 0), target_x)
    if spot is None:
        return False
    x, y = spot

    if kind == "sfx":
        # Drawn so its ink (outline and the font's top offset included) fills the reserved box;
        # drawn at the box's corner it spilled below it, under the next bubble.
        l, t, _, _ = _sfx_box(wrapped, f)
        d.multiline_text((x - l, y - t), wrapped, font=f, fill=(255, 230, 60), spacing=6,
                         stroke_width=SFX_STROKE, stroke_fill=INK)
        return True

    box = (x, y, x + w, y + h)
    outline = (120, 120, 120) if kind in ("thought", "whisper") else INK
    width = 5 if kind == "shout" else 3
    if kind == "thought":
        d.rounded_rectangle(box, 30, fill=BG, outline=outline, width=width)
        if targets:  # trail of small circles from the bubble edge toward the thinker
            px, py = placer.speaker_point(targets[0])
            cx, cy = x + w / 2, y + h / 2
            vx, vy = px - cx, py - cy
            dist = max((vx * vx + vy * vy) ** 0.5, 1)
            ux, uy = vx / dist, vy / dist
            edge = min(w / 2 / max(abs(ux), 1e-6), h / 2 / max(abs(uy), 1e-6))
            for k, r in enumerate((10, 7, 5)):
                t = edge + 16 + 24 * k
                ex, ey = cx + ux * t, cy + uy * t
                d.ellipse((ex - r, ey - r, ex + r, ey + r), fill=BG, outline=outline, width=2)
    else:
        for tx in targets:
            _tail(d, box, placer.speaker_point(tx), BG, outline)
        d.ellipse(box, fill=BG, outline=outline, width=width)
    _centered_text(d, box, wrapped, f, INK)
    return True


def overlay_cutout(path: Path) -> Image.Image:
    """An overlay picture on black, cropped to what is drawn on it.

    The background color (the border's median) becomes black and what glows brighter than it is
    stretched back to full range, so "screen" blending leaves the panel showing through around it.
    """
    a = np.asarray(Image.open(path).convert("RGB"), dtype=np.float32)
    border = np.concatenate([a[:8].reshape(-1, 3), a[-8:].reshape(-1, 3), a[:, :8].reshape(-1, 3),
                             a[:, -8:].reshape(-1, 3)])
    bg = np.median(border, axis=0)
    a = np.clip((a - bg) / np.maximum(255 - bg, 1) * 255, 0, 255).astype(np.uint8)
    im = Image.fromarray(a)
    ys, xs = np.nonzero(a.max(axis=2) > 24)
    if len(xs):
        pad = 16
        im = im.crop((max(0, xs.min() - pad), max(0, ys.min() - pad),
                      min(im.width, xs.max() + pad), min(im.height, ys.max() + pad)))
    return im


def paste_overlay(img: Image.Image, placer: Placer, path: Path) -> bool:
    """Blend an overlay into the panel's emptiest spot ("screen": its black stays see-through)."""
    over = overlay_cutout(path)
    scale = OVERLAY_SIZE * img.width / max(over.size)
    over = over.resize((max(1, round(over.width * scale)), max(1, round(over.height * scale))), Image.LANCZOS)
    spot = placer.reserve(*over.size)
    if spot is None:
        return False
    box = (*spot, spot[0] + over.width, spot[1] + over.height)
    img.paste(ImageChops.screen(img.crop(box), over), box)
    return True


def letter_panel(src: Path, panel: dict, speaker_x: dict[str, float] | None = None,
                 overlays: list[Path] = (), width: int = config.STRIP_WIDTH) -> Image.Image:
    """speaker_x: character id -> horizontal position (0..1) of that character in the panel.
    overlays: pictures of system windows or holograms to paste over the panel."""
    img = Image.open(src).convert("RGB")
    img = img.resize((width, round(img.height * width / img.width)), Image.LANCZOS)
    # Gutter boxes keep reading order: before any in-panel bubble → above the
    # panel, after one → below it.
    above, below = [], []
    placer = None
    if overlays:
        placer = Placer(img)  # found on the panel as drawn: overlays stay off faces too
        for path in overlays:
            paste_overlay(img, placer, path)
    for b in panel.get("bubbles", []):
        gutter = below if placer and placer.placed else above
        if b["type"] in GUTTER_TYPES:
            gutter.append(_gutter_box(b["text"], b["type"], width))
            continue
        placer = placer or Placer(img)
        if below or not _draw_bubble(img, placer, b, speaker_x or {}):
            gutter = below if placer.placed else above
            gutter.append(_gutter_speech(b["text"], width))
    parts = above + [img] + below
    out = Image.new("RGB", (width, sum(p.height for p in parts)), BG)
    y = 0
    for p in parts:
        out.paste(p, (0, y))
        y += p.height
    return out


def stitch(panels: list[Image.Image], out_dir: Path, width: int = config.STRIP_WIDTH) -> list[str]:
    """Stack lettered panels vertically; split into strips of <= MAX_STRIP_H px."""
    out_dir.mkdir(parents=True, exist_ok=True)
    for old in out_dir.glob("strip_*.webp"):
        old.unlink()
    strips, batch, h = [], [], 0

    def flush():
        nonlocal batch, h
        if not batch:
            return
        canvas = Image.new("RGB", (width, h), BG)
        y = 0
        for p in batch:
            canvas.paste(p, (0, y))
            y += p.height + GUTTER
        name = f"strip_{len(strips):03d}.webp"
        canvas.save(out_dir / name, "WEBP", quality=88)
        strips.append(name)
        batch, h = [], 0

    for p in panels:
        if batch and h + p.height > MAX_STRIP_H:
            flush()
        batch.append(p)
        h += p.height + GUTTER
    flush()
    return strips
