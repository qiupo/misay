"""Shared Pillow app icon generator for Misay (runtime and packaging)."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
from pathlib import Path

from PIL import Image, ImageDraw

ICON_SIZES = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]


def draw_icon(size: int = 256) -> Image.Image:
    img = Image.new("RGBA", (size, size), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)
    pad = int(size * 0.06)
    rad = int(size * 0.24)
    # Deep teal rounded square badge
    draw.rounded_rectangle((pad, pad, size - pad, size - pad), radius=rad, fill="#0f766e")
    # Inner subtle highlight ring
    draw.rounded_rectangle(
        (pad + 6, pad + 6, size - pad - 6, size - pad - 6),
        radius=max(4, rad - 4),
        outline=(255, 255, 255, 48),
        width=max(2, size // 64),
    )
    # Microphone capsule
    w = size
    draw.rounded_rectangle(
        (int(w * 0.37), int(w * 0.19), int(w * 0.63), int(w * 0.56)),
        radius=int(w * 0.13),
        fill="#ffffff",
    )
    # U-cradle arc
    stroke = max(3, int(w * 0.065))
    draw.arc(
        (int(w * 0.25), int(w * 0.31), int(w * 0.75), int(w * 0.68)),
        start=0,
        end=180,
        fill="#ffffff",
        width=stroke,
    )
    # Stand stem & base
    draw.line((int(w * 0.50), int(w * 0.66), int(w * 0.50), int(w * 0.80)), fill="#ffffff", width=stroke)
    draw.line((int(w * 0.36), int(w * 0.80), int(w * 0.64), int(w * 0.80)), fill="#ffffff", width=stroke)
    return img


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
                img_s = base.resize((s, s), Image.LANCZOS)
                img_s.save(iconset / f"icon_{s}x{s}.png", format="PNG")
                img_2x = base.resize((s * 2, s * 2), Image.LANCZOS)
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
