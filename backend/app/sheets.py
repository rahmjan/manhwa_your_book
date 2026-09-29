"""Character sheets: every look gets a face sheet and a body sheet with three views each.

All views of one sheet are drawn in a single image, which keeps the character the same
across views, and an OpenPose ControlNet holds every character to the same fixed layout:
each view sits in the same place and shape for every character. The views are then cut
out of the sheet to be used as IP-Adapter references.

  face sheet: front, three-quarter, side (head and shoulders)
  body sheet: front, side, back (full body, standing, arms slightly away from the body)
"""

import math
import zlib
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFilter, ImageOps

# COCO-18 keypoints, the order OpenPose ControlNets are trained on.
(NOSE, NECK, R_SHOULDER, R_ELBOW, R_WRIST, L_SHOULDER, L_ELBOW, L_WRIST, R_HIP, R_KNEE, R_ANKLE,
 L_HIP, L_KNEE, L_ANKLE, R_EYE, L_EYE, R_EAR, L_EAR) = range(18)

# Limbs and colors exactly as controlnet_aux draws them (1-based keypoint pairs).
_LIMBS = [(2, 3), (2, 6), (3, 4), (4, 5), (6, 7), (7, 8), (2, 9), (9, 10), (10, 11), (2, 12), (12, 13),
          (13, 14), (2, 1), (1, 15), (15, 17), (1, 16), (16, 18)]
_COLORS = [(255, 0, 0), (255, 85, 0), (255, 170, 0), (255, 255, 0), (170, 255, 0), (85, 255, 0), (0, 255, 0),
           (0, 255, 85), (0, 255, 170), (0, 255, 255), (0, 170, 255), (0, 85, 255), (0, 0, 255), (85, 0, 255),
           (170, 0, 255), (255, 0, 255), (255, 0, 85), (255, 0, 85)]

Pose = dict[int, tuple[float, float]]  # keypoint -> (x, y) as fractions of the view's cell


@dataclass(frozen=True)
class Sheet:
    width: int
    height: int
    views: tuple[str, ...]
    poses: tuple[Pose, ...]
    # Region cut out per view, as fractions of the view's cell: (x0, y0, x1, y1).
    crops: tuple[tuple[float, float, float, float], ...]
    # Horizontal band per cell the figure may be painted in (x0, x1); the gaps stay white,
    # which leaves no room for extra figures or a busy background.
    band: tuple[float, float] = (0.0, 1.0)

    @property
    def cell_width(self) -> int:
        return self.width // len(self.views)


# Full body, standing, arms held a little away from the body so the hands stay empty and visible.
_BODY_FRONT: Pose = {
    NOSE: (0.50, 0.14), R_EYE: (0.45, 0.12), L_EYE: (0.55, 0.12), R_EAR: (0.40, 0.13), L_EAR: (0.60, 0.13),
    NECK: (0.50, 0.21), R_SHOULDER: (0.36, 0.215), L_SHOULDER: (0.64, 0.215),
    R_ELBOW: (0.31, 0.35), L_ELBOW: (0.69, 0.35), R_WRIST: (0.28, 0.47), L_WRIST: (0.72, 0.47),
    R_HIP: (0.43, 0.50), L_HIP: (0.57, 0.50), R_KNEE: (0.43, 0.70), L_KNEE: (0.57, 0.70),
    R_ANKLE: (0.43, 0.90), L_ANKLE: (0.57, 0.90),
}
_BODY_SIDE: Pose = {
    NOSE: (0.62, 0.14), R_EYE: (0.57, 0.12), R_EAR: (0.46, 0.13),
    NECK: (0.49, 0.21), R_SHOULDER: (0.48, 0.215), L_SHOULDER: (0.52, 0.215),
    R_ELBOW: (0.47, 0.35), L_ELBOW: (0.53, 0.35), R_WRIST: (0.50, 0.47), L_WRIST: (0.56, 0.47),
    R_HIP: (0.48, 0.50), L_HIP: (0.52, 0.50), R_KNEE: (0.49, 0.70), L_KNEE: (0.53, 0.70),
    R_ANKLE: (0.47, 0.90), L_ANKLE: (0.53, 0.90),
}
# From behind: no face keypoints, and the character's right side is on the image's right.
_BODY_BACK: Pose = {
    R_EAR: (0.60, 0.13), L_EAR: (0.40, 0.13),
    NECK: (0.50, 0.21), R_SHOULDER: (0.64, 0.215), L_SHOULDER: (0.36, 0.215),
    R_ELBOW: (0.69, 0.35), L_ELBOW: (0.31, 0.35), R_WRIST: (0.72, 0.47), L_WRIST: (0.28, 0.47),
    R_HIP: (0.57, 0.50), L_HIP: (0.43, 0.50), R_KNEE: (0.57, 0.70), L_KNEE: (0.43, 0.70),
    R_ANKLE: (0.57, 0.90), L_ANKLE: (0.43, 0.90),
}
_WHOLE = (0.0, 0.0, 1.0, 1.0)


def _widen(pose: Pose, factor: float) -> Pose:
    """Spread a pose horizontally around the cell's center (to fill a narrower cell)."""
    return {k: (0.5 + (x - 0.5) * factor, y) for k, (x, y) in pose.items()}


# Narrow cells: empty space between the views gets filled with extra figures.
BODY = Sheet(1008, 768, ("front", "side", "back"),
             tuple(_widen(p, 384 / 336) for p in (_BODY_FRONT, _BODY_SIDE, _BODY_BACK)), (_WHOLE,) * 3,
             band=(0.12, 0.88))

# The face sheet is the body sheet's heads enlarged (see face_init), so its poses are the body
# poses under the same zoom; the image to repaint and the pose guide then agree exactly.
# Zoom is measured on the head (ear to ear), not the skeleton: anime heads are big for their bodies.
FACE_W, FACE_H, FACE_ZOOM = 1344, 576, 2.1
FACE_VIEWS = ("front", "three_quarter", "side")
# Body view each face view is cut from; the three-quarter head is turned from the front one.
FACE_SOURCES = ("front", "front", "side")
_HEAD = (NOSE, R_EYE, L_EYE, R_EAR, L_EAR)
_BUST = (*_HEAD, NECK, R_SHOULDER, L_SHOULDER)


def _zoom(pose: Pose, nose_at: tuple[float, float]) -> Pose:
    """A body-cell pose's head and shoulders in a face cell, with the nose moved to `nose_at`."""
    bx, by = pose[NOSE]
    sx = BODY.cell_width * FACE_ZOOM / (FACE_W // len(FACE_VIEWS))
    sy = BODY.height * FACE_ZOOM / FACE_H
    return {k: (nose_at[0] + (x - bx) * sx, nose_at[1] + (y - by) * sy) for k, (x, y) in pose.items() if k in _BUST}


def _turn(front: Pose, side: Pose, t: float) -> Pose:
    """A head turned part of the way from `front` to `side`; the far eye closes in on the nose."""
    out = {k: (front[k][0] + (side[k][0] - front[k][0]) * t, front[k][1] + (side[k][1] - front[k][1]) * t)
           for k in front if k in side}
    nx, ny = out[NOSE]
    fx, fy = front[NOSE]
    out[L_EYE] = (nx + (front[L_EYE][0] - fx) * (1 - t), ny + front[L_EYE][1] - fy)
    return out


def _head_square(pose: Pose, size: float) -> tuple[float, float, float, float]:
    """Crop (cell fractions) of a square around the head, `size` wide as a fraction of the cell."""
    cx = sum(pose[k][0] for k in _HEAD if k in pose) / sum(k in pose for k in _HEAD)
    cy = pose[NOSE][1] - 0.08
    h = size * (FACE_W // len(FACE_VIEWS)) / FACE_H
    return (cx - size / 2, cy - h / 2, cx + size / 2, cy + h / 2)


_face_front = _zoom(BODY.poses[0], (0.50, 0.44))
_face_side = _zoom(BODY.poses[1], (0.64, 0.44))
_face_poses = (_face_front, _turn(_face_front, _face_side, 0.5), _face_side)
# Crops: tight squares around the head, as the face IP-Adapter wants the face, not the shoulders.
FACE = Sheet(FACE_W, FACE_H, FACE_VIEWS, _face_poses, tuple(_head_square(p, 0.72) for p in _face_poses),
             band=(0.05, 0.95))
CANVAS_GRAY = (128, 128, 128)
# Creatures from three sides, without a pose guide: wide cells so a four-legged creature fits, the
# gaps between them kept white. (Objects are drawn once: their views look alike and just repeat.)
OBJECT = Sheet(1536, 640, ("front", "side", "back"), (), (_WHOLE,) * 3, band=(0.04, 0.96))


def face_init(body: Path, out: Path) -> Path:
    """The face sheet's starting image: each view's head and shoulders cut from the body sheet
    and enlarged by FACE_ZOOM, the nose where the face pose has it.

    Repainting this (instead of drawing the face sheet from scratch) carries the body sheet's
    hair, outfit, colors and build over to the faces.
    """
    canvas = Image.new("RGB", (FACE.width, FACE.height), CANVAS_GRAY)
    fw, bw = FACE.cell_width, BODY.cell_width
    pad = BODY.height // 4  # the heads' surroundings may reach past the sheet's edge
    with Image.open(body) as im:
        im = ImageOps.expand(im.convert("RGB"), border=pad, fill=CANVAS_GRAY)
        for i, (fpose, source) in enumerate(zip(FACE.poses, FACE_SOURCES)):
            j = BODY.views.index(source)
            nose_x, nose_y = (j + BODY.poses[j][NOSE][0]) * bw + pad, BODY.poses[j][NOSE][1] * BODY.height + pad
            left = nose_x - fpose[NOSE][0] * fw / FACE_ZOOM
            top = nose_y - fpose[NOSE][1] * FACE.height / FACE_ZOOM
            box = (round(left), round(top), round(left + fw / FACE_ZOOM), round(top + FACE.height / FACE_ZOOM))
            canvas.paste(im.crop(box).resize((fw, FACE.height), Image.Resampling.LANCZOS), (i * fw, 0))
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    return out


def _head_boxes() -> list[tuple[int, int, tuple[int, int, int, int]]]:
    """(face view, body view, box in the body sheet) for each face view cut from a body view: the
    body-sheet region face_init enlarged into that face cell."""
    fw, bw = FACE.cell_width, BODY.cell_width
    out = []
    for i, (fpose, source) in enumerate(zip(FACE.poses, FACE_SOURCES)):
        if FACE.views[i] != source:  # the three-quarter view is turned: it has no place on the body
            continue
        j = BODY.views.index(source)
        nose_x, nose_y = (j + BODY.poses[j][NOSE][0]) * bw, BODY.poses[j][NOSE][1] * BODY.height
        left = nose_x - fpose[NOSE][0] * fw / FACE_ZOOM
        top = nose_y - fpose[NOSE][1] * FACE.height / FACE_ZOOM
        out.append((i, j, (round(left), round(top), round(left + fw / FACE_ZOOM), round(top + FACE.height / FACE_ZOOM))))
    return out


# The head in a face cell (fractions of the cell), around hair and face down to the chin: center y,
# radius x, radius y. Centered on the head's keypoints.
_HEAD_ELLIPSE = (0.33, 0.28, 0.26)


def heads_to_body(body: Path, face: Path, out: Path) -> Path:
    """The body sheet with the face sheet's front and side heads shrunk back onto it (the reverse of
    face_init), so the whole figure has the face drawn for the face sheet: the body sheet's own
    small heads come out as someone else. Only the head is pasted, not the face sheet's background
    around it; a repaint to blend it in smeared the small faces, a soft edge is enough."""
    fw = FACE.cell_width
    with Image.open(body) as b, Image.open(face) as f:
        canvas, face_im = b.convert("RGB"), f.convert("RGB")
    for i, _, box in _head_boxes():
        w, h = box[2] - box[0], box[3] - box[1]
        cell = face_im.crop((i * fw, 0, (i + 1) * fw, FACE.height)).resize((w, h), Image.Resampling.LANCZOS)
        pose = FACE.poses[i]
        cx = sum(pose[k][0] for k in _HEAD if k in pose) / sum(k in pose for k in _HEAD)
        cy, rx, ry = _HEAD_ELLIPSE
        head = Image.new("L", (w, h), 0)
        ImageDraw.Draw(head).ellipse((round((cx - rx) * w), round((cy - ry) * h),
                                      round((cx + rx) * w), round((cy + ry) * h)), fill=255)
        # What differs from the face sheet's background (its color at the cell's top corners).
        a = np.asarray(cell, np.float32)
        bg = np.median(np.concatenate([a[:6, :6].reshape(-1, 3), a[:6, -6:].reshape(-1, 3)]), axis=0)
        drawn = Image.fromarray(((np.abs(a - bg).max(axis=2) > 24) * 255).astype(np.uint8))
        drawn = drawn.filter(ImageFilter.MaxFilter(5)).filter(ImageFilter.MinFilter(3))
        mask = ImageChops.multiply(head, drawn).filter(ImageFilter.GaussianBlur(max(1.0, w / 120)))
        canvas.paste(cell, box[:2], mask)
    out.parent.mkdir(parents=True, exist_ok=True)
    canvas.save(out)
    return out


def draw_pose(sheet: Sheet, out_dir: Path) -> Path:
    """The sheet's OpenPose skeletons (one per view) on black, like controlnet_aux renders them."""
    out = out_dir / f"pose_{sheet.width}x{sheet.height}_{zlib.crc32(repr(sheet.poses).encode()):08x}.png"
    if out.exists():
        return out
    canvas = np.zeros((sheet.height, sheet.width, 3), np.uint8)
    cw = sheet.cell_width
    for i, pose in enumerate(sheet.poses):
        pts = {k: (i * cw + x * cw, y * sheet.height) for k, (x, y) in pose.items()}
        for (a, b), color in zip(_LIMBS, _COLORS):
            if a - 1 not in pts or b - 1 not in pts:
                continue
            (x1, y1), (x2, y2) = pts[a - 1], pts[b - 1]
            length = math.hypot(x1 - x2, y1 - y2)
            angle = math.degrees(math.atan2(y1 - y2, x1 - x2))
            poly = cv2.ellipse2Poly((int((x1 + x2) / 2), int((y1 + y2) / 2)), (int(length / 2), 4), int(angle), 0, 360, 1)
            cv2.fillConvexPoly(canvas, poly, [int(c * 0.6) for c in color])
        for k, (x, y) in pts.items():
            cv2.circle(canvas, (int(x), int(y)), 4, _COLORS[k], thickness=-1)
    out.parent.mkdir(parents=True, exist_ok=True)
    Image.fromarray(canvas).save(out)
    return out


def draw_mask(sheet: Sheet, out_dir: Path) -> Path:
    """White where the sheet's figures may be painted (one soft-edged band per view)."""
    out = out_dir / f"mask_{sheet.width}x{sheet.height}_{sheet.band[0]}_{sheet.band[1]}.png"
    if out.exists():
        return out
    cw, margin = sheet.cell_width, sheet.height // 48
    mask = Image.new("L", (sheet.width, sheet.height), 0)
    for i in range(len(sheet.views)):
        x0, x1 = int((i + sheet.band[0]) * cw), int((i + sheet.band[1]) * cw)
        mask.paste(255, (x0, margin, x1, sheet.height - margin))
    out.parent.mkdir(parents=True, exist_ok=True)
    mask.filter(ImageFilter.GaussianBlur(margin / 2)).save(out)
    return out


# Where a single object may be painted, as fractions of the picture (x0, y0, x1, y1): a tall band a
# long weapon stands in (lying down, it came out as a row of swords), or a box in the middle. On a
# plain background the image model otherwise lays out a row of variations of the object.
OBJECT_SIZE = (1216, 832)
OBJECT_LONG = (0.40, 0.03, 0.60, 0.97)
OBJECT_COMPACT = (0.28, 0.14, 0.72, 0.86)


def draw_box_mask(width: int, height: int, box: tuple[float, float, float, float], out_dir: Path) -> Path:
    """White (soft-edged) inside `box`, where a single object may be painted."""
    out = out_dir / f"box_{width}x{height}_{'_'.join(map(str, box))}.png"
    if out.exists():
        return out
    mask = Image.new("L", (width, height), 0)
    mask.paste(255, (int(box[0] * width), int(box[1] * height), int(box[2] * width), int(box[3] * height)))
    out.parent.mkdir(parents=True, exist_ok=True)
    mask.filter(ImageFilter.GaussianBlur(height / 64)).save(out)
    return out


def draw_strengths(sheet: Sheet, strengths: tuple[float, ...], out_dir: Path,
                   below: tuple[float, ...] | None = None, from_y: float = 0.62) -> Path:
    """Per-view repaint strength (0..1 as gray levels), for Differential Diffusion; `below`: the
    strength per view under `from_y` (a face sheet's clothes, repainted less than the heads)."""
    below = below or strengths
    out = out_dir / (f"strength_{sheet.width}x{sheet.height}_{'_'.join(map(str, strengths))}"
                     f"{'' if below == strengths else '_' + '_'.join(map(str, below)) + f'_{from_y}'}.png")
    if out.exists():
        return out
    mask = Image.new("L", (sheet.width, sheet.height), 0)
    split = round(from_y * sheet.height)
    for i, (strength, lower) in enumerate(zip(strengths, below)):
        mask.paste(round(255 * strength), (i * sheet.cell_width, 0, (i + 1) * sheet.cell_width, split))
        mask.paste(round(255 * lower), (i * sheet.cell_width, split, (i + 1) * sheet.cell_width, sheet.height))
    out.parent.mkdir(parents=True, exist_ok=True)
    mask.filter(ImageFilter.GaussianBlur(sheet.cell_width / 16)).save(out)
    return out


def is_sheet(path: Path, sheet: Sheet) -> bool:
    with Image.open(path) as im:
        return im.size == (sheet.width, sheet.height)


def views(path: Path, sheet: Sheet) -> dict[str, Path]:
    """The sheet's views as separate images, cut out once per sheet version.

    An image drawn before sheets existed (a single view) stands in for every view.
    """
    if not is_sheet(path, sheet):
        return dict.fromkeys(sheet.views, path)
    # Keyed by the sheet's mtime: swapping in an earlier version must not reuse newer crops.
    stamp = path.stat().st_mtime_ns
    d = path.parent / "views"
    out = {v: d / f"{path.stem}_{v}_{stamp}.png" for v in sheet.views}
    if not all(p.exists() for p in out.values()):
        d.mkdir(exist_ok=True)
        for old in d.glob(f"{path.stem}_*.png"):
            old.unlink()
        cw = sheet.cell_width
        with Image.open(path) as im:
            for i, (v, (x0, y0, x1, y1)) in enumerate(zip(sheet.views, sheet.crops)):
                box = (int(i * cw + x0 * cw), int(y0 * sheet.height), int(i * cw + x1 * cw), int(y1 * sheet.height))
                im.crop(box).save(out[v])
    return out
