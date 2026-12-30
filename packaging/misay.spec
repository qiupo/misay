# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for clean, self-contained Misay Windows desktop app (no proprietary blobs)."""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent

datas = [
    (str(ROOT / "misay" / "web_ui"), "misay/web_ui"),
    (str(ROOT / "misay" / "plugins" / "firmware" / "_template.py"), "misay/plugins/firmware"),
    (str(ROOT / "misay" / "plugins" / "remotes" / "_template.py"), "misay/plugins/remotes"),
    (str(ROOT / "resources" / "misay.ico"), "resources"),
]
binaries = []
hiddenimports = [
    "pystray._win32",
    "PIL._tkinter_finder",
    "sounddevice",
    "cffi",
    "cryptography",
    "misay.web_server",
    "misay.ui_window",
    "misay.window_focus",
    "misay.acoustic_gestures",
    "misay.air_mouse",
    "misay.air_mouse_overlay",
    "misay.atvv_protocol",
    "misay.hid_report_map",
    "misay.power_monitor",
    "misay.icon_assets",
    "misay.winusb_manager",
    "misay.win_task_scheduler",
    "misay.vbcable_manager",
    "misay.audio_policy",
    "misay.proc_utils",
    "misay.paths",
    "misay.diagnostics",
]
hiddenimports += collect_submodules("misay.plugins")

# Bundle libusb-1.0.dll directly from libusb_package
try:
    import libusb_package

    libusb_dll = str(libusb_package.get_library_path())
    if os.path.exists(libusb_dll):
        binaries.append((libusb_dll, "."))
        binaries.append((libusb_dll, "libusb_package"))
    hiddenimports += collect_submodules("libusb_package")
except Exception as exc:
    print(f"WARNING: libusb_package hook failed: {exc}")

for pkg in ("av", "_sounddevice_data"):
    d, b, h = collect_all(pkg)
    datas += d
    binaries += b
    hiddenimports += h

# Bundle native Edge WebView2 window stack on Windows (pywebview >= 6.0 + pythonnet >= 3.0.5)
if sys.platform == "win32":
    for pkg in ("webview", "pythonnet", "clr_loader"):
        try:
            d, b, h = collect_all(pkg)
            datas += d
            binaries += b
            hiddenimports += h
        except Exception as exc:
            print(f"WARNING: {pkg} hook failed: {exc}")
    hiddenimports += [
        "clr",
        "webview.platforms.winforms",
        "webview.platforms.edgechromium",
    ]
    try:
        import webview

        wv_loader = Path(webview.__file__).resolve().parent / "lib" / "x64" / "WebView2Loader.dll"
        if wv_loader.is_file():
            binaries.append((str(wv_loader), "webview/lib"))
            binaries.append((str(wv_loader), "."))
    except Exception as exc:
        print(f"WARNING: WebView2Loader.dll copy skipped: {exc}")

datas += collect_data_files("bumble")
hiddenimports += collect_submodules("bumble")

a = Analysis(
    [str(ROOT / "misay" / "__main__.py")],
    pathex=[str(ROOT)],
    binaries=binaries,
    datas=datas,
    hiddenimports=hiddenimports,
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=["pytest", "tkinter.test", "matplotlib", "scipy", "pandas"],
    noarchive=False,
)

pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    [],
    exclude_binaries=True,
    name="Misay",
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    uac_admin=True,
    icon=str(ROOT / "resources" / "misay.ico"),
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Misay",
)
