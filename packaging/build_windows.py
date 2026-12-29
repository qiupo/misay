#!/usr/bin/env python3
"""Build clean Misay.exe (PyInstaller) and Misay-Setup-<version>.exe (Inno Setup 7).

No proprietary third-party binaries (VB-CABLE or Realtek firmware blobs) are staged
or bundled into the installer; they are acquired cleanly on the user's machine at runtime.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from misay import __version__

RES_DIR = ROOT / "resources"
DIST_DIR = ROOT / "dist"
BUILD_DIR = ROOT / "build"

INNO_URL = "https://github.com/jrsoftware/issrc/releases/download/is-7_1_1/innosetup-7.1.1-x64.exe"
INNO_ZH_CN_URL = "https://raw.githubusercontent.com/jrsoftware/issrc/main/Files/Languages/ChineseSimplified.isl"


def stage_resources() -> None:
    """Generate Misay's own icon only (no third-party firmware or drivers bundled)."""
    RES_DIR.mkdir(parents=True, exist_ok=True)
    subprocess.check_call([sys.executable, str(ROOT / "packaging" / "generate_icon.py")])


def verify_clean_dist(dist_app_dir: Path, check_webview_bins: bool = True) -> None:
    """Fail the build if proprietary blobs leak in or required WebView2 DLLs are missing."""
    forbidden = []
    for p in dist_app_dir.rglob("*"):
        if not p.is_file():
            continue
        low = p.name.lower()
        if (
            low.endswith(".dat")
            or ("vbcable" in low and low.endswith(".zip"))
            or ("blackhole" in low and low.endswith(".pkg"))
        ):
            forbidden.append(str(p.relative_to(dist_app_dir)))
    if forbidden:
        raise RuntimeError(f"Proprietary binary leaked into dist: {forbidden}")

    if check_webview_bins and sys.platform == "win32":
        try:
            import webview  # noqa: F401
        except ImportError:
            return
        names = {p.name.lower() for p in dist_app_dir.rglob("*") if p.is_file()}
        required = ("webview2loader.dll", "python.runtime.dll")
        missing = [r for r in required if r not in names]
        if missing:
            raise RuntimeError(f"Missing required pywebview runtime binaries in dist: {missing}")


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


def find_iscc() -> Path | None:
    which = shutil.which("iscc")
    if which:
        return Path(which)
    local_app = os.environ.get("LOCALAPPDATA", "")
    candidates = [
        Path(local_app) / "Programs" / "Inno Setup 7" / "ISCC.exe",
        Path(local_app) / "Programs" / "Inno Setup 6" / "ISCC.exe",
        Path(r"C:\Program Files\Inno Setup 7\ISCC.exe"),
        Path(r"C:\Program Files (x86)\Inno Setup 7\ISCC.exe"),
        Path(r"C:\Program Files (x86)\Inno Setup 6\ISCC.exe"),
        Path(r"C:\Program Files\Inno Setup 6\ISCC.exe"),
    ]
    return next((p for p in candidates if p.exists()), None)


def resolve_inno_lang_file(iscc: Path) -> str:
    """Use bundled ChineseSimplified.isl, or download it into build/, or fall back to Default.isl."""
    builtin_isl = iscc.parent / "Languages" / "ChineseSimplified.isl"
    if builtin_isl.exists():
        return r"compiler:Languages\ChineseSimplified.isl"

    BUILD_DIR.mkdir(parents=True, exist_ok=True)
    cached_isl = BUILD_DIR / "ChineseSimplified.isl"
    if not cached_isl.exists() or cached_isl.stat().st_size < 1000:
        try:
            print(f"Downloading ChineseSimplified.isl from {INNO_ZH_CN_URL} ...")
            req = urllib.request.Request(INNO_ZH_CN_URL, headers={"User-Agent": "Misay-Build/1.0"})
            with urllib.request.urlopen(req, timeout=30) as resp:
                cached_isl.write_bytes(resp.read())
        except Exception as exc:
            print(f"WARNING: Could not fetch ChineseSimplified.isl ({exc!r}); using Default.isl")
            return "compiler:Default.isl"
    return str(cached_isl)


def ensure_inno_setup() -> Path:
    iscc = find_iscc()
    if iscc:
        print(f"Found Inno Setup compiler: {iscc}")
        return iscc

    setup_dir = ROOT / "setup"
    setup_dir.mkdir(parents=True, exist_ok=True)
    inno_exe = setup_dir / "innosetup-7.1.1-x64.exe"
    if not inno_exe.exists() or inno_exe.stat().st_size < 1_000_000:
        print(f"Downloading Inno Setup 7 from {INNO_URL} ...")
        req = urllib.request.Request(INNO_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=120) as resp, open(inno_exe, "wb") as f:
            f.write(resp.read())
        print(f"Downloaded {inno_exe} ({inno_exe.stat().st_size:,} bytes)")

    print("Installing Inno Setup 7 silently (current user) ...")
    res = subprocess.run(
        [str(inno_exe), "/VERYSILENT", "/CURRENTUSER", "/NORESTART", "/SUPPRESSMSGBOXES"],
        timeout=120,
    )
    if res.returncode != 0:
        raise RuntimeError(f"Inno Setup silent install failed: exit={res.returncode}")

    iscc = find_iscc()
    if not iscc:
        raise FileNotFoundError("ISCC.exe still not found after installing Inno Setup 7")
    print(f"Installed Inno Setup compiler: {iscc}")
    return iscc


def write_sha256sums(installer_path: Path) -> Path:
    digest = hashlib.sha256(installer_path.read_bytes()).hexdigest()
    sums_path = installer_path.parent / "SHA256SUMS.txt"
    sums_path.write_text(f"{digest}  {installer_path.name}\n", encoding="utf-8")
    return sums_path


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    stage_resources()
    ensure_pyinstaller()

    print("=== RUNNING PYINSTALLER ===")
    spec = ROOT / "packaging" / "misay.spec"
    subprocess.check_call(
        [sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", str(spec)],
        cwd=str(ROOT),
    )

    dist_app_dir = DIST_DIR / "Misay"
    exe_path = dist_app_dir / "Misay.exe"
    if not exe_path.exists():
        raise FileNotFoundError(f"Expected built executable missing: {exe_path}")
    verify_clean_dist(dist_app_dir)
    print(f"Built clean {exe_path} ({exe_path.stat().st_size:,} bytes)")

    print("=== COMPILING INNO SETUP INSTALLER ===")
    iscc = ensure_inno_setup()
    lang_file = resolve_inno_lang_file(iscc)
    iss = ROOT / "packaging" / "misay_installer.iss"
    subprocess.check_call(
        [
            str(iscc),
            f"/DMyAppVersion={__version__}",
            f"/DLangFile={lang_file}",
            str(iss),
        ],
        cwd=str(ROOT),
    )

    installer = DIST_DIR / f"Misay-Setup-{__version__}.exe"
    if not installer.exists():
        raise FileNotFoundError(f"Expected installer missing: {installer}")
    sums_path = write_sha256sums(installer)
    print(f"BUILD_SUCCESS: {installer} ({installer.stat().st_size:,} bytes)")
    print(f"SHA256SUMS: {sums_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
