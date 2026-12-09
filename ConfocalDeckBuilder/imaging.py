"""Pure image helpers: display window, merge, ROI crop, scale bar. No GUI imports."""
import colorsys
import math
import re
from pathlib import Path

import numpy as np
from PIL import Image, ImageChops, ImageDraw, ImageFont


def apply_window(img, lo, hi):
    """Stretch lo..hi to 0..255 on an RGB image. hi <= lo is treated as lo + 1."""
    lo = max(0, min(254, int(lo)))
    hi = max(lo + 1, min(255, int(hi)))
    lut = [max(0, min(255, round((v - lo) / (hi - lo) * 255))) for v in range(256)]
    return img.convert("RGB").point(lut * 3)


TINTS = {"blue": (0, 0, 255), "green": (0, 255, 0), "red": (255, 0, 0), "gray": (255, 255, 255)}
_HUES = {"red": 0.0, "green": 120.0, "blue": 240.0}


def band_for_emission(start_nm):
    """Display band for an emission start wavelength; None means transmitted light (TL)."""
    if start_nm is None:
        return None
    if start_nm < 490:
        return "blue"
    if start_nm < 560:
        return "green"
    return "red" if start_nm < 640 else "gray"


def band_for_rgb(color):
    """Band whose tint is nearest by hue; near-equal R, G, B is gray."""
    h, s, _ = colorsys.rgb_to_hsv(*(c / 255 for c in color[:3]))
    if s < 0.25:
        return "gray"
    deg = h * 360
    return min(_HUES, key=lambda b: min(abs(deg - _HUES[b]), 360 - abs(deg - _HUES[b])))


def auto_window(arr, lo_pct=0.5, hi_pct=99.8):
    """Percentile display window (lo, hi) with hi > lo guaranteed."""
    lo, hi = np.percentile(arr, [lo_pct, hi_pct])
    lo, hi = int(math.floor(lo)), int(math.ceil(hi))
    return lo, max(hi, lo + 1)


def tint(arr, lo, hi, color):
    """Window an intensity array (uint8/uint16) lo..hi onto 0..1 and colour it; returns RGB."""
    arr = np.asarray(arr)
    hi = max(int(hi), int(lo) + 1)
    top = max(int(arr.max()), hi, 255) if arr.size else 255
    lut = np.clip((np.arange(top + 1, dtype=np.float64) - lo) / (hi - lo), 0, 1)
    lut = np.rint(lut[:, None] * np.array(color[:3], dtype=np.float64)).astype(np.uint8)
    return Image.fromarray(lut[arr])


def intensity_and_color(img):
    """Max over RGB bands, plus the normalized colour of the brightest 0.1 % of pixels."""
    rgb = np.asarray(img.convert("RGB"))
    arr = rgb.max(axis=2)
    k = max(1, arr.size // 1000)
    idx = np.argpartition(arr.ravel(), -k)[-k:]
    mean = rgb.reshape(-1, 3)[idx].mean(axis=0)
    if mean.max() <= 0:
        return arr, (255, 255, 255)
    return arr, tuple(int(round(v)) for v in mean / mean.max() * 255)


def merge(channels):
    """Additive merge of RGB channel images, clipped at 255."""
    if not channels:
        return Image.new("RGB", (1, 1))
    out = channels[0].convert("RGB")
    for c in channels[1:]:
        out = ImageChops.add(out, c.convert("RGB"))
    return out


composite = merge


def clamp_roi(roi):
    """Keep a square (x, y, size) ROI, given as fractions of the width, inside the image."""
    x, y, s = roi
    s = max(0.0, min(1.0, s))
    return (max(0.0, min(1.0 - s, x)), max(0.0, min(1.0 - s, y)), s)


def roi_centered(cx, cy, side):
    """Square ROI of the given side centred on (cx, cy), all as fractions of the width, clamped."""
    return clamp_roi((cx - side / 2, cy - side / 2, side))


def roi_side_fraction(size_um, um_per_px, width_px):
    """ROI side as a fraction of the width; um_per_px None means size_um is already pixels."""
    px = size_um if um_per_px is None else size_um / um_per_px
    return max(0.0, min(1.0, px / width_px))


def grid_cells(n, left, top, avail_w, avail_h, gap):
    """(x, y, side) per panel: 2 columns for n <= 4, else 3; largest square, centred vertically."""
    if n <= 0:
        return []
    cols = 2 if n <= 4 else 3
    rows = math.ceil(n / cols)
    side = min((avail_w - gap * (cols - 1)) / cols, (avail_h - gap * (rows - 1)) / rows)
    y0 = top + (avail_h - (rows * side + (rows - 1) * gap)) / 2
    return [(left + (i % cols) * (side + gap), y0 + (i // cols) * (side + gap), side) for i in range(n)]


def _crop_array(arr, roi):
    x, y, s = clamp_roi(roi)
    h, w = arr.shape[:2]
    side = max(1, min(round(s * w), h, w))
    px = max(0, min(w - side, round(x * w)))
    py = max(0, min(h - side, round(y * h)))
    return arr[py:py + side, px:px + side]


def crop_roi(img, roi):
    if roi is None:
        return img
    if isinstance(img, np.ndarray):
        return _crop_array(img, roi)
    x, y, s = clamp_roi(roi)
    w, h = img.size
    px, py, ps = round(x * w), round(y * h), max(1, round(s * w))
    return img.crop((px, py, min(w, px + ps), min(h, py + ps)))


def parse_um_per_pixel(txt_path):
    """Read 'N [um/pixel]' from the "X Dimension" line of the scope's sidecar text file."""
    try:
        text = Path(txt_path).read_text(errors="ignore")
    except OSError:
        return None
    for line in text.splitlines():
        if "X Dimension" in line:
            m = re.search(r"([\d.]+)\s*\[um/pixel\]", line)
            return float(m.group(1)) if m else None
    return None


def scale_bar_length_um(um_per_px, width_px):
    """1/2/5 x 10^n micrometres closest to 20% of the image width."""
    target = 0.2 * um_per_px * width_px
    exp = math.floor(math.log10(target))
    cands = [m * 10 ** e for e in (exp - 1, exp, exp + 1) for m in (1, 2, 5)]
    best = min(cands, key=lambda c: abs(c - target))
    return int(best) if best >= 1 else best


def load_font(px, bold=False):
    names = ["Arial Bold.ttf", "arialbd.ttf", "DejaVuSans-Bold.ttf"] if bold else ["Arial.ttf", "arial.ttf", "DejaVuSans.ttf"]
    for n in names:
        try:
            return ImageFont.truetype(n, px)
        except OSError:
            continue
    return ImageFont.load_default()


def draw_scale_bar(img, um_per_px):
    """Return a copy with a white bar and label at the bottom-left."""
    out = img.convert("RGB").copy()
    w, h = out.size
    um = scale_bar_length_um(um_per_px, w)
    bar_px = max(2, round(um / um_per_px))
    bar_h = max(3, h // 120)
    margin = max(6, w // 40)
    font_px = max(10, h // 36)
    font = load_font(font_px)
    d = ImageDraw.Draw(out)
    y1 = h - margin
    d.rectangle((margin, y1 - bar_h, margin + bar_px, y1), fill=(255, 255, 255))
    label = f"{um:g} µm"
    d.text((margin, y1 - bar_h - 4), label, fill=(255, 255, 255), font=font, anchor="ls",
           stroke_width=max(1, font_px // 12), stroke_fill=(0, 0, 0))
    return out
