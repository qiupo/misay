#!/usr/bin/env python3
"""Build clean Misay.app (PyInstaller) on macOS with ad-hoc code signing."""

from __future__ import annotations

import shutil
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

DIST_DIR = ROOT / "dist"


def stage_resources() -> None:
    subprocess.check_call([sys.executable, str(ROOT / "packaging" / "generate_icon.py")])


def verify_clean_dist(app_dir: Path) -> None:
    """Fail the build if proprietary third-party blobs leak into Misay.app."""
    forbidden = []
    for p in app_dir.rglob("*"):
        if not p.is_file():
            continue
        low = p.name.lower()
        if (
            low.endswith(".dat")
            or ("vbcable" in low and low.endswith(".zip"))
            or ("blackhole" in low and low.endswith(".pkg"))
        ):
            forbidden.append(str(p.relative_to(app_dir)))
    if forbidden:
        raise RuntimeError(f"Proprietary binary leaked into macOS bundle: {forbidden}")


def ensure_pyinstaller() -> None:
    try:
        import PyInstaller  # noqa: F401
        return
    except ImportError:
        pass
    print("Installing pyinstaller==6.22.3 ...")
    subprocess.check_call(
        [sys.executable, "-m", "pip", "install", "--disable-pip-version-check", "pyinstaller==6.22.3"]
    )


def main() -> int:
    if sys.platform != "darwin":
        print("packaging/build_macos.py must be run on macOS", file=sys.stderr)
        return 2
    stage_resources()
    ensure_pyinstaller()

    spec = ROOT / "packaging" / "misay_macos.spec"
    print("=== RUNNING PYINSTALLER (macOS) ===")
    subprocess.check_call(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(spec)],
        cwd=str(ROOT),
    )

    app_path = DIST_DIR / "Misay.app"
    bin_path = app_path / "Contents" / "MacOS" / "Misay"
    if not bin_path.is_file():
        raise FileNotFoundError(f"Expected built app binary missing: {bin_path}")
    verify_clean_dist(app_path)

    if shutil.which("codesign"):
        print("=== AD-HOC SIGNING Misay.app ===")
        subprocess.check_call(["codesign", "--force", "--deep", "--sign", "-", str(app_path)])

    print(f"MACOS_BUILD_SUCCESS: {app_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
