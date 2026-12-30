# -*- mode: python ; coding: utf-8 -*-
"""PyInstaller spec for clean, self-contained Misay macOS app bundle (Misay.app)."""

import os
import sys
from pathlib import Path
from PyInstaller.utils.hooks import collect_all, collect_data_files, collect_submodules

ROOT = Path(SPECPATH).resolve().parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from misay import __version__

datas = [
    (str(ROOT / "misay" / "web_ui"), "misay/web_ui"),
    (str(ROOT / "misay" / "plugins" / "firmware" / "_template.py"), "misay/plugins/firmware"),
    (str(ROOT / "misay" / "plugins" / "remotes" / "_template.py"), "misay/plugins/remotes"),
]
for icon_name in ("misay.ico", "misay.png", "misay.icns"):
    p = ROOT / "resources" / icon_name
    if p.is_file():
        datas.append((str(p), "resources"))

binaries = []
_libusb_candidates = []
try:
    import libusb_package

    _lp = str(libusb_package.get_library_path())
    if _lp:
        _libusb_candidates.append(_lp)
except Exception:
    pass
_libusb_candidates.extend(
    ["/opt/homebrew/lib/libusb-1.0.dylib", "/usr/local/lib/libusb-1.0.dylib"]
)
for dylib in dict.fromkeys(_libusb_candidates):
    if dylib and os.path.isfile(dylib):
        binaries.append((dylib, "."))
        break

hiddenimports = [
    "pystray._darwin",
    "sounddevice",
    "cffi",
    "cryptography",
    "misay.mac_platform",
    "misay.mac_ble_corebluetooth",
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
    "misay.vbcable_manager",
    "misay.audio_policy",
    "misay.proc_utils",
    "misay.paths",
    "misay.diagnostics",
]
hiddenimports += collect_submodules("misay.plugins")

for pkg in ("av", "_sounddevice_data", "webview", "bleak"):
    try:
        d, b, h = collect_all(pkg)
        datas += d
        binaries += b
        hiddenimports += h
    except Exception as exc:
        print(f"WARNING: {pkg} hook failed: {exc}")

datas += collect_data_files("bumble")
hiddenimports += collect_submodules("bumble")

icns_path = ROOT / "resources" / "misay.icns"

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
    icon=str(icns_path) if icns_path.is_file() else None,
)

coll = COLLECT(
    exe,
    a.binaries,
    a.datas,
    strip=False,
    upx=False,
    name="Misay",
)

app = BUNDLE(
    coll,
    name="Misay.app",
    icon=str(icns_path) if icns_path.is_file() else None,
    bundle_identifier="com.misay.remotebridge",
    info_plist={
        "CFBundleDisplayName": "Misay",
        "CFBundleShortVersionString": __version__,
        "LSUIElement": True,
        "NSHighResolutionCapable": True,
        "NSBluetoothAlwaysUsageDescription": "Misay 需要使用蓝牙来扫描并连接小米蓝牙语音遥控器（4S / 2 / 2 Pro）。",
        "NSAppleEventsUsageDescription": "Misay 仅在安装 BlackHole 2ch 虚拟麦克风驱动时需要调用管理员授权。",
    },
)
