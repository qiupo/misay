"""misay — Xiaomi Bluetooth remote (4S / 2 / 2 Pro) wireless microphone & shortcut bridge for Windows and macOS."""

from __future__ import annotations

import os
import sys

__version__ = "1.1.2"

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
    if sys.platform == "darwin":
        cur_dyld = os.environ.get("DYLD_FALLBACK_LIBRARY_PATH", "")
        dyld_parts = cur_dyld.split(os.pathsep) if cur_dyld else []
        if lib_dir not in dyld_parts:
            os.environ["DYLD_FALLBACK_LIBRARY_PATH"] = (
                lib_dir + os.pathsep + cur_dyld if cur_dyld else lib_dir
            )


def _find_macos_libusb_candidates() -> list[str]:
    candidates: list[str] = []
    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = str(getattr(sys, "_MEIPASS"))
        candidates.extend(
            [
                os.path.join(meipass, "libusb-1.0.dylib"),
                os.path.join(meipass, "libusb_package", "libusb-1.0.dylib"),
            ]
        )
    try:
        import libusb_package

        lib_path = str(libusb_package.get_library_path())
        if lib_path:
            candidates.append(lib_path)
    except Exception:
        pass
    candidates.extend(
        [
            "/opt/homebrew/lib/libusb-1.0.dylib",
            "/usr/local/lib/libusb-1.0.dylib",
        ]
    )
    return candidates


def ensure_libusb_dll() -> None:
    """Ensure libusb-1.0 is discoverable on Windows and macOS (source and frozen builds)."""
    global _LIBUSB_INITIALIZED
    if _LIBUSB_INITIALIZED:
        return

    if getattr(sys, "frozen", False) and hasattr(sys, "_MEIPASS"):
        meipass = str(getattr(sys, "_MEIPASS"))
        _add_dll_dir(meipass)
        _add_dll_dir(os.path.join(meipass, "libusb_package"))

    if sys.platform == "darwin":
        for cand in _find_macos_libusb_candidates():
            if cand and os.path.isfile(cand):
                _add_dll_dir(os.path.dirname(cand))
                try:
                    import usb1

                    usb1.loadLibrary(cand)
                except Exception:
                    pass
                break
        _LIBUSB_INITIALIZED = True
        return

    try:
        import libusb_package

        lib_path = str(libusb_package.get_library_path())
        _add_dll_dir(os.path.dirname(lib_path))
    except Exception:
        pass

    _LIBUSB_INITIALIZED = True
