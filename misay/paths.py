"""Unified frozen/source resource paths and persistent user data directory."""

from __future__ import annotations

import glob
import json
import os
import shutil
import sys
from pathlib import Path
from typing import Optional

LEGACY_DIR = Path(r"C:\misay")
DRIVERSTORE_FW_GLOBS = (
    r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter*\*rtl8851b*.dat",
    r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter*\*rtl8851b*.bin",
    r"C:\Windows\System32\DriverStore\FileRepository\*rtk*\*rtl8851b*.dat",
    r"C:\Windows\System32\DriverStore\FileRepository\*rtk*\*rtl8851b*.bin",
    r"C:\Windows\System32\DriverStore\FileRepository\*realtek*\*rtl8851b*.dat",
    r"C:\Windows\System32\DriverStore\FileRepository\*realtek*\*rtl8851b*.bin",
)
DRIVERSTORE_FW_GLOB = DRIVERSTORE_FW_GLOBS[0]


def is_frozen() -> bool:
    return bool(getattr(sys, "frozen", False))


def resource_path(*parts: str) -> Path:
    if is_frozen() and hasattr(sys, "_MEIPASS"):
        base = Path(getattr(sys, "_MEIPASS"))
    else:
        base = Path(__file__).resolve().parent.parent
    return base.joinpath(*parts)


def get_data_dir() -> Path:
    if sys.platform == "win32":
        local_app = os.environ.get("LOCALAPPDATA")
        base = Path(local_app) / "Misay" if local_app else LEGACY_DIR
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support" / "Misay"
    else:
        base = Path.home() / ".local" / "share" / "misay"
    base.mkdir(parents=True, exist_ok=True)
    return base


def get_config_path() -> Path:
    return get_data_dir() / "config.json"


def get_bond_store_path() -> Path:
    return get_data_dir() / "bonds.json"


def get_log_path() -> Path:
    return get_data_dir() / "misay.log"


def read_log_tail(
    path: Optional[Path] = None, max_lines: int = 150, max_bytes: int = 65536
) -> list[str]:
    """Read up to the last max_lines lines from the tail of a log file in O(1) I/O."""
    if max_lines <= 0:
        return []
    target = path if path is not None else get_log_path()
    if not target.is_file():
        return []
    try:
        with target.open("rb") as f:
            f.seek(0, os.SEEK_END)
            size = f.tell()
            if size <= 0:
                return []
            offset = max(0, size - max(1, int(max_bytes)))
            f.seek(offset, os.SEEK_SET)
            raw = f.read()
    except OSError:
        return []
    text = raw.decode("utf-8", errors="replace")
    if offset > 0:
        nl = text.find("\n")
        if nl >= 0:
            text = text[nl + 1 :]
    return text.splitlines()[-max_lines:]


def get_runtime_path() -> Path:
    return get_data_dir() / "runtime.json"


def get_audio_backup_path() -> Path:
    return get_data_dir() / "audio_defaults_backup.json"


def get_firmware_cache_dir() -> Path:
    cache_dir = get_data_dir() / "firmware" / "rtk"
    cache_dir.mkdir(parents=True, exist_ok=True)
    return cache_dir


def get_ui_window_state_path() -> Path:
    return get_data_dir() / "ui_window.json"


def get_user_plugins_dir(kind: str = "") -> Path:
    """Return %LOCALAPPDATA%\\Misay\\plugins[/<kind>] and ensure subdirs exist."""
    base = get_data_dir() / "plugins"
    (base / "firmware").mkdir(parents=True, exist_ok=True)
    (base / "remotes").mkdir(parents=True, exist_ok=True)
    if kind:
        sub = base / kind
        sub.mkdir(parents=True, exist_ok=True)
        return sub
    return base


def get_default_firmware_path() -> Path:
    cache_dir = get_firmware_cache_dir()
    candidates = [
        cache_dir / "rtl8851b_bt_fw_rom_patch.dat",
        cache_dir / "rtl8851bu_fw.bin",
        resource_path("resources", "rtl8851b_bt_fw_rom_patch.dat"),
        LEGACY_DIR / "firmware" / "rtl8851b_bt_fw_rom_patch.dat",
    ]
    for c in candidates:
        if c.exists():
            return c
    if sys.platform == "win32":
        for pattern in DRIVERSTORE_FW_GLOBS:
            matches = sorted(glob.glob(pattern))
            if matches:
                return Path(matches[0])
    return cache_dir / "rtl8851bu_fw.bin"


def get_bundled_vbcable_zip() -> Optional[Path]:
    candidates = [
        resource_path("resources", "VBCABLE_Driver_Pack45.zip"),
        LEGACY_DIR / "setup" / "VBCABLE_Driver_Pack45.zip",
    ]
    for c in candidates:
        if c.exists() and c.stat().st_size > 100_000:
            return c
    return None


def _ensure_cached_icon(filename: str, generator) -> Optional[Path]:
    p = resource_path("resources", filename)
    if p.exists():
        return p
    from misay.icon_assets import ICON_VERSION

    data_dir = get_data_dir()
    cached = data_dir / filename
    stamp = data_dir / f".{filename}.version"
    try:
        current_ver = stamp.read_text(encoding="utf-8").strip() if stamp.exists() else ""
    except OSError:
        current_ver = ""
    if not cached.exists() or current_ver != ICON_VERSION:
        try:
            generator(cached)
            stamp.write_text(ICON_VERSION, encoding="utf-8")
        except Exception:
            return cached if cached.exists() else None
    return cached if cached.exists() else None


def get_icon_path() -> Optional[Path]:
    from misay.icon_assets import save_ico

    return _ensure_cached_icon("misay.ico", save_ico)


def get_png_icon_path() -> Optional[Path]:
    from misay.icon_assets import save_png

    return _ensure_cached_icon("misay.png", save_png)


def get_icns_icon_path() -> Optional[Path]:
    from misay.icon_assets import save_icns

    return _ensure_cached_icon("misay.icns", save_icns)


def migrate_legacy_data_dir() -> list[str]:
    """One-time copy of legacy user state into the platform data dir."""
    migrated: list[str] = []
    if sys.platform == "win32":
        legacy_dir = LEGACY_DIR
    elif sys.platform == "darwin":
        legacy_dir = Path.home() / ".local" / "share" / "misay"
    else:
        return migrated
    data_dir = get_data_dir()
    if data_dir.resolve() == legacy_dir.resolve():
        return migrated
    if not legacy_dir.is_dir():
        return migrated

    for fname in ("bonds.json", "audio_defaults_backup.json", "config.json"):
        src = legacy_dir / fname
        dst = data_dir / fname
        if src.exists() and not dst.exists():
            try:
                shutil.copy2(src, dst)
                migrated.append(fname)
            except OSError:
                continue

    if "config.json" in migrated:
        cfg_p = data_dir / "config.json"
        try:
            raw = json.loads(cfg_p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                raw["bond_store_path"] = str(get_bond_store_path())
                raw["firmware_path"] = str(get_default_firmware_path())
                cfg_p.write_text(json.dumps(raw, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        except Exception:
            pass
    return migrated
