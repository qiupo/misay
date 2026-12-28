"""misay — Xiaomi TV 4S Bluetooth remote wireless microphone & shortcut bridge for Windows."""

from __future__ import annotations

import os
import sys

__version__ = "0.4.2"

REPO_OWNER = "qiupo"
REPO_NAME = "misay"
REPO_BRANCH = "main"
REPO_URL = f"https://github.com/{REPO_OWNER}/{REPO_NAME}"
REPO_RAW_BASE = f"https://raw.githubusercontent.com/{REPO_OWNER}/{REPO_NAME}/{REPO_BRANCH}"

_LIBUSB_INITIALIZED = False


def _add_dll_dir(lib_dir: str) -> None:
    if not lib_dir or not os.path.isdir(lib_dir):
        return
    if hasattr(os, "add_dll_directory"):
        try:
            os.add_dll_directory(lib_dir)
        except OSError:
            pass
    cur_path = os.environ.get("PATH", "")
    parts = cur_path.split(os.pathsep) if cur_path else []
    if lib_dir not in parts:
        os.environ["PATH"] = lib_dir + os.pathsep + cur_path


def ensure_libusb_dll() -> None:
    """Ensure libusb-1.0.dll is discoverable in both source and PyInstaller frozen builds."""
    global _LIBUSB_INITIALIZED
    if _LIBUSB_INITIALIZED:
        return

    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = str(getattr(sys, "_MEIPASS"))
        _add_dll_dir(meipass)
        _add_dll_dir(os.path.join(meipass, "libusb_package"))

    try:
        import libusb_package

        lib_path = str(libusb_package.get_library_path())
        _add_dll_dir(os.path.dirname(lib_path))
    except Exception:
        pass

    _LIBUSB_INITIALIZED = True
