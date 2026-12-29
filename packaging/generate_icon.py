#!/usr/bin/env python3
"""Generate multi-resolution Misay Windows icon (resources/misay.ico)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from misay.icon_assets import draw_icon, save_icns, save_ico, save_png  # noqa: F401, E402


def main() -> int:
    res_dir = ROOT / "resources"
    ico_path = save_ico(res_dir / "misay.ico")
    print(f"Generated {ico_path} ({ico_path.stat().st_size} bytes)")
    png_path = save_png(res_dir / "misay.png", size=512)
    print(f"Generated {png_path} ({png_path.stat().st_size} bytes)")
    try:
        icns_path = save_icns(res_dir / "misay.icns")
        print(f"Generated {icns_path} ({icns_path.stat().st_size} bytes)")
    except Exception as exc:
        print(f"Skipped misay.icns generation: {exc!r}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
