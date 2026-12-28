#!/usr/bin/env python3
"""Build self-contained Misay.exe (PyInstaller) and Misay-Setup-<version>.exe (Inno Setup 7)."""

from __future__ import annotations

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
VBCABLE_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip"


def stage_resources() -> None:
    RES_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Stage VB-CABLE offline bundle
    vb_dst = RES_DIR / "VBCABLE_Driver_Pack45.zip"
    if not vb_dst.exists() or vb_dst.stat().st_size < 100_000:
        legacy_vb = Path(r"C:\misay\setup\VBCABLE_Driver_Pack45.zip")
        if legacy_vb.exists() and legacy_vb.stat().st_size > 100_000:
            shutil.copy2(legacy_vb, vb_dst)
            print(f"Staged VB-CABLE from {legacy_vb} -> {vb_dst}")
        else:
            print(f"Downloading VB-CABLE from {VBCABLE_URL} ...")
            req = urllib.request.Request(VBCABLE_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(vb_dst, "wb") as f:
                f.write(resp.read())
    print(f"Resource VB-CABLE: {vb_dst} ({vb_dst.stat().st_size:,} bytes)")

    # 2. Stage RTL8851B firmware blob
    fw_dst = RES_DIR / "rtl8851b_bt_fw_rom_patch.dat"
    if not fw_dst.exists() or fw_dst.stat().st_size < 10_000:
        candidates = [
            Path(r"C:\misay\firmware\rtl8851b_bt_fw_rom_patch.dat"),
            Path(
                r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter.inf_amd64_37a34353cb40967d\rtl8851b_bt_fw_rom_patch.dat"
            ),
        ]
        src = next((p for p in candidates if p.exists()), None)
        if src is None:
            raise FileNotFoundError("Could not find rtl8851b_bt_fw_rom_patch.dat to bundle!")
        shutil.copy2(src, fw_dst)
    print(f"Resource Firmware: {fw_dst} ({fw_dst.stat().st_size:,} bytes)")

    # 3. Generate multi-res icon
    subprocess.check_call([sys.executable, str(ROOT / "packaging" / "generate_icon.py")])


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

    exe_path = DIST_DIR / "Misay" / "Misay.exe"
    if not exe_path.exists():
        raise FileNotFoundError(f"Expected built executable missing: {exe_path}")
    print(f"Built {exe_path} ({exe_path.stat().st_size:,} bytes)")

    print("=== COMPILING INNO SETUP INSTALLER ===")
    iscc = ensure_inno_setup()
    iss = ROOT / "packaging" / "misay_installer.iss"
    subprocess.check_call([str(iscc), str(iss)], cwd=str(ROOT))

    installer = DIST_DIR / f"Misay-Setup-{__version__}.exe"
    if not installer.exists():
        raise FileNotFoundError(f"Expected installer missing: {installer}")
    print(f"BUILD_SUCCESS: {installer} ({installer.stat().st_size:,} bytes)")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
