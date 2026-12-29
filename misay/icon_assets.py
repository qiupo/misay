"""Shared Pillow app and tray icon generator for Misay ("Graphite & Signal" v2.0)."""

from __future__ import annotations

import math
import os
import shutil
import sys
import tempfile
from pathlib import Path
from typing import Tuple

from PIL import Image, ImageDraw

ICON_VERSION = "2"
ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]

_MASTER = 512.0
_RESAMPLE_LANCZOS = getattr(getattr(Image, "Resampling", Image), "LANCZOS")
_RESAMPLE_BILINEAR = getattr(getattr(Image, "Resampling", Image), "BILINEAR")
_RESAMPLE_BICUBIC = getattr(getattr(Image, "Resampling", Image), "BICUBIC")

_TRAY_ACCENTS = {
    "connected": (0x22, 0xC5, 0x5E, 255),
    "recording": (0xFF, 0x5A, 0x1F, 255),
    "always_on": (0x06, 0xB6, 0xD4, 255),
    "connecting": (0x3B, 0x82, 0xF6, 255),
    "paused": (0xF5, 0x9E, 0x0B, 255),
    "error": (0xF5, 0x9E, 0x0B, 255),
    "scanning": (0x94, 0xA3, 0xB8, 255),
    "starting": (0x94, 0xA3, 0xB8, 255),
    "unconfigured": (0x94, 0xA3, 0xB8, 255),
}


def _lerp_rgb(
    c0: Tuple[int, int, int], c1: Tuple[int, int, int], t: float
) -> Tuple[int, int, int]:
    t = max(0.0, min(1.0, t))
    return (
        int(round(c0[0] + (c1[0] - c0[0]) * t)),
        int(round(c0[1] + (c1[1] - c0[1]) * t)),
        int(round(c0[2] + (c1[2] - c0[2]) * t)),
    )


def _vertical_gradient(
    width: int,
    height: int,
    top_rgb: Tuple[int, int, int],
    bottom_rgb: Tuple[int, int, int],
    mid_rgb: Tuple[int, int, int] | None = None,
    mid_stop: float = 0.52,
) -> Image.Image:
    """Fast 1×height vertical gradient strip resized with BILINEAR."""
    strip = Image.new("RGBA", (1, height))
    px = strip.load()
    denom = max(1, height - 1)
    for y in range(height):
        t = y / denom
        if mid_rgb is not None:
            if t <= mid_stop:
                rgb = _lerp_rgb(top_rgb, mid_rgb, t / max(1e-6, mid_stop))
            else:
                rgb = _lerp_rgb(mid_rgb, bottom_rgb, (t - mid_stop) / max(1e-6, 1.0 - mid_stop))
        else:
            rgb = _lerp_rgb(top_rgb, bottom_rgb, t)
        px[0, y] = (*rgb, 255)
    return strip.resize((width, height), _RESAMPLE_BILINEAR)


def _radial_glow(
    canvas_size: int,
    cx: float,
    cy: float,
    radius: float,
    rgb: Tuple[int, int, int],
    max_alpha: int,
) -> Image.Image:
    """Fast 64×64 radial glow RGBA image resized with BICUBIC."""
    grid = 64
    small = Image.new("RGBA", (grid, grid), (0, 0, 0, 0))
    px = small.load()
    scale = canvas_size / grid
    for gy in range(grid):
        y = (gy + 0.5) * scale
        dy = y - cy
        for gx in range(grid):
            x = (gx + 0.5) * scale
            dx = x - cx
            dist = math.hypot(dx, dy) / max(1e-6, radius)
            if dist < 1.0:
                a = int(round(max_alpha * ((1.0 - dist) ** 2)))
                if a > 0:
                    px[gx, gy] = (*rgb, a)
    return small.resize((canvas_size, canvas_size), _RESAMPLE_BICUBIC)


def _draw_round_arc(
    layer: Image.Image,
    cx: float,
    cy: float,
    r_mid: float,
    start_deg: float,
    end_deg: float,
    stroke_w: float,
    color: Tuple[int, int, int, int],
) -> None:
    """Draw a circular arc with centerline radius r_mid and filled round endcaps."""
    draw = ImageDraw.Draw(layer)
    w = max(1, int(round(stroke_w)))
    r_outer = r_mid + w / 2.0
    bbox = (cx - r_outer, cy - r_outer, cx + r_outer, cy + r_outer)
    draw.arc(bbox, start=start_deg, end=end_deg, fill=color, width=w)
    cap_r = stroke_w / 2.0
    for deg in (start_deg, end_deg):
        rad = math.radians(deg)
        ex = cx + r_mid * math.cos(rad)
        ey = cy + r_mid * math.sin(rad)
        draw.ellipse((ex - cap_r, ey - cap_r, ex + cap_r, ey + cap_r), fill=color)


def _make_squircle_base(
    rs: int,
    top_rgb: Tuple[int, int, int],
    mid_rgb: Tuple[int, int, int] | None,
    bottom_rgb: Tuple[int, int, int],
    rim_color: Tuple[int, int, int, int],
    glow_rgb: Tuple[int, int, int] | None = None,
    glow_max_alpha: int = 0,
) -> Image.Image:
    s = rs / _MASTER
    x0, y0, x1, y1 = 28 * s, 28 * s, 484 * s, 484 * s
    rx = 112 * s

    grad_full = _vertical_gradient(rs, rs, top_rgb, bottom_rgb, mid_rgb=mid_rgb, mid_stop=0.52)
    mask = Image.new("L", (rs, rs), 0)
    ImageDraw.Draw(mask).rounded_rectangle((x0, y0, x1, y1), radius=rx, fill=255)

    img = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    img.paste(grad_full, (0, 0), mask)

    if glow_rgb is not None and glow_max_alpha > 0:
        glow = _radial_glow(rs, 348 * s, 204 * s, 230 * s, glow_rgb, glow_max_alpha)
        glow_clipped = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
        glow_clipped.paste(glow, (0, 0), mask)
        img = Image.alpha_composite(img, glow_clipped)

    rim_layer = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    ImageDraw.Draw(rim_layer).rounded_rectangle(
        (31 * s, 31 * s, 481 * s, 481 * s),
        radius=109 * s,
        outline=rim_color,
        width=max(2, int(round(4 * s))),
    )
    return Image.alpha_composite(img, rim_layer)


def _render_app_icon_canvas(size: int) -> int:
    if size >= 1024:
        return 2048
    if size >= 512:
        return size * 2
    return max(size * 4, 512)


def draw_icon(size: int = 256) -> Image.Image:
    """Render Misay's unified 'Graphite & Signal' v2.0 app icon."""
    rs = _render_app_icon_canvas(size)
    s = rs / _MASTER

    img = _make_squircle_base(
        rs,
        top_rgb=(0x2A, 0x2C, 0x32),
        mid_rgb=(0x1C, 0x1D, 0x20),
        bottom_rgb=(0x12, 0x13, 0x16),
        rim_color=(255, 255, 255, 36),
        glow_rgb=(0xFF, 0x6A, 0x13),
        glow_max_alpha=51,
    )

    # Slim Xiaomi TV 4S remote silhouette with vertical warm aluminum gradient
    rem_mask = Image.new("L", (rs, rs), 0)
    ImageDraw.Draw(rem_mask).rounded_rectangle(
        (122 * s, 84 * s, 266 * s, 428 * s),
        radius=48 * s,
        fill=255,
    )
    rem_grad = _vertical_gradient(rs, rs, (0xFA, 0xF9, 0xF6), (0xEC, 0xE9, 0xE2))
    rem_layer = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    rem_layer.paste(rem_grad, (0, 0), rem_mask)
    img = Image.alpha_composite(img, rem_layer)

    fg = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    d = ImageDraw.Draw(fg)

    # Top mic pinhole pill
    d.rounded_rectangle(
        (180 * s, 114 * s, 208 * s, 122 * s),
        radius=4 * s,
        fill=(0x23, 0x25, 0x2A, 115),
    )
    # Circular D-pad cutout
    cx, cy = 194 * s, 202 * s
    d.ellipse((cx - 44 * s, cy - 44 * s, cx + 44 * s, cy + 44 * s), fill=(0x1C, 0x1D, 0x20, 255))
    # Signal Orange voice core
    d.ellipse((cx - 20 * s, cy - 20 * s, cx + 20 * s, cy + 20 * s), fill=(0xFF, 0x6A, 0x13, 255))
    # 3 horizontal control dots
    for dx in (160, 194, 228):
        d.ellipse(
            ((dx - 9.5) * s, (290 - 9.5) * s, (dx + 9.5) * s, (290 + 9.5) * s),
            fill=(0x23, 0x25, 0x2A, 255),
        )
    # Vertical volume rocker pill
    d.rounded_rectangle(
        (181 * s, 326 * s, 207 * s, 388 * s),
        radius=13 * s,
        fill=(0x23, 0x25, 0x2A, 255),
    )
    img = Image.alpha_composite(img, fg)

    # Subtle specular highlight on the voice core
    spec = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    ImageDraw.Draw(spec).ellipse(
        ((188 - 6) * s, (196 - 6) * s, (188 + 6) * s, (196 + 6) * s),
        fill=(0xFF, 0xA0, 0x62, 115),
    )
    img = Image.alpha_composite(img, spec)

    # Wireless voice wave arcs (centerline radii 124 and 180, round caps)
    inner_arc = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    _draw_round_arc(inner_arc, cx, cy, 124 * s, -34.0, 34.0, 24 * s, (0xFF, 0x6A, 0x13, 255))
    img = Image.alpha_composite(img, inner_arc)

    outer_arc = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    _draw_round_arc(outer_arc, cx, cy, 180 * s, -36.0, 36.0, 24 * s, (0xFF, 0x81, 0x33, 224))
    img = Image.alpha_composite(img, outer_arc)

    return img.resize((size, size), _RESAMPLE_LANCZOS)


def draw_tray_icon(status: str, size: int = 64) -> Image.Image:
    """Render high-contrast simplified tray status icon at 4× supersampling."""
    rs = max(256, size * 4)
    s = rs / _MASTER
    accent = _TRAY_ACCENTS.get(status, _TRAY_ACCENTS["scanning"])
    rim_color = (0xFF, 0x6A, 0x13, 179) if status == "recording" else (255, 255, 255, 56)

    img = _make_squircle_base(
        rs,
        top_rgb=(0x22, 0x24, 0x29),
        mid_rgb=None,
        bottom_rgb=(0x13, 0x14, 0x17),
        rim_color=rim_color,
        glow_rgb=accent[:3] if status in ("recording", "connected", "always_on") else None,
        glow_max_alpha=46 if status == "recording" else 28,
    )

    fg = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    d = ImageDraw.Draw(fg)
    # Bold simplified remote silhouette optimized for 16px/24px legibility
    d.rounded_rectangle(
        (104 * s, 76 * s, 260 * s, 436 * s),
        radius=52 * s,
        fill=(0xFA, 0xF9, 0xF6, 255),
    )
    cx, cy = 182 * s, 206 * s
    # Dark D-pad cutout
    d.ellipse((cx - 46 * s, cy - 46 * s, cx + 46 * s, cy + 46 * s), fill=(0x18, 0x19, 0x1D, 255))
    # Bright status-colored voice core
    d.ellipse((cx - 25 * s, cy - 25 * s, cx + 25 * s, cy + 25 * s), fill=accent)
    # Compact lower rocker hint
    d.rounded_rectangle(
        (162 * s, 314 * s, 202 * s, 386 * s),
        radius=20 * s,
        fill=(0x23, 0x25, 0x2A, 255),
    )
    img = Image.alpha_composite(img, fg)

    inner_arc = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    _draw_round_arc(inner_arc, cx, cy, 134 * s, -36.0, 36.0, 34 * s, accent)
    img = Image.alpha_composite(img, inner_arc)

    outer_arc = Image.new("RGBA", (rs, rs), (0, 0, 0, 0))
    _draw_round_arc(
        outer_arc, cx, cy, 202 * s, -38.0, 38.0, 34 * s, (*accent[:3], 228)
    )
    img = Image.alpha_composite(img, outer_arc)

    return img.resize((size, size), _RESAMPLE_LANCZOS)


def save_ico(out_path: Path) -> Path:
    """Render Misay's multi-resolution ICO atomically to out_path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    base = draw_icon(512)
    try:
        base.save(tmp_path, format="ICO", sizes=ICON_SIZES)
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def save_png(out_path: Path, size: int = 512) -> Path:
    """Render Misay's PNG app icon atomically to out_path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    base = draw_icon(size)
    try:
        base.save(tmp_path, format="PNG")
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path


def save_icns(out_path: Path) -> Path:
    """Render Misay's macOS ICNS app icon atomically to out_path."""
    out_path = Path(out_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = out_path.with_name(f".{out_path.name}.{os.getpid()}.tmp")
    base = draw_icon(1024)
    try:
        try:
            base.save(tmp_path, format="ICNS")
            os.replace(tmp_path, out_path)
            return out_path
        except Exception:
            tmp_path.unlink(missing_ok=True)
            if sys.platform != "darwin" or not shutil.which("iconutil"):
                raise
        with tempfile.TemporaryDirectory() as td:
            iconset = Path(td) / "misay.iconset"
            iconset.mkdir(parents=True, exist_ok=True)
            for s in (16, 32, 128, 256, 512):
                img_s = base.resize((s, s), _RESAMPLE_LANCZOS)
                img_s.save(iconset / f"icon_{s}x{s}.png", format="PNG")
                img_2x = base.resize((s * 2, s * 2), _RESAMPLE_LANCZOS)
                img_2x.save(iconset / f"icon_{s}x{s}@2x.png", format="PNG")
            from misay.proc_utils import run_hidden

            res = run_hidden(
                ["iconutil", "-c", "icns", str(iconset), "-o", str(tmp_path)],
                capture_output=True,
                timeout=30,
            )
            if res.returncode != 0:
                raise RuntimeError(f"iconutil failed: exit={res.returncode}")
        os.replace(tmp_path, out_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise
    return out_path
