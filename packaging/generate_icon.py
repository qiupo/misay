#!/usr/bin/env python3
"""Generate multi-resolution Misay Windows icon (resources/misay.ico)."""

from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from misay.icon_assets import draw_icon, save_ico  # noqa: F401, E402


def main() -> int:
    out_path = save_ico(ROOT / "resources" / "misay.ico")
    print(f"Generated {out_path} ({out_path.stat().st_size} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
