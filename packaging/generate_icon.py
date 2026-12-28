#!/usr/bin/env python3
"""Generate multi-resolution Misay Windows icon (resources/misay.ico)."""

from __future__ import annotations

from pathlib import Path

from PIL import Image, ImageDraw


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


def main() -> int:
    root = Path(__file__).resolve().parent.parent
    out_dir = root / "resources"
    out_dir.mkdir(parents=True, exist_ok=True)
    out_path = out_dir / "misay.ico"
    base = draw_icon(512)
    sizes = [(16, 16), (24, 24), (32, 32), (48, 48), (64, 64), (128, 128), (256, 256)]
    base.save(out_path, format="ICO", sizes=sizes)
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
