"""macOS platform helpers: POSIX flock single-instance locks, Accessibility TCC, LaunchAgent."""

from __future__ import annotations

import ctypes
import os
import plistlib
import sys
import threading
from pathlib import Path
from typing import List, Optional

from misay.proc_utils import run_hidden

try:
    import fcntl
except ImportError:
    fcntl = None  # type: ignore[assignment]

LAUNCH_AGENT_LABEL = "com.misay.remotebridge"
_DEFAULT_LAUNCHD_PATH = "/opt/homebrew/bin:/usr/local/bin:/usr/bin:/bin:/usr/sbin:/sbin"


class PosixFileLock:
    """Exclusive non-blocking flock wrapper kept open for process lifetime."""

    def __init__(self, path: Path, fh) -> None:
        self.path = path
        self._fh = fh
        self._closed = False
        self._lock = threading.Lock()

    def release(self) -> None:
        with self._lock:
            if self._closed:
                return
            self._closed = True
            try:
                if fcntl is not None:
                    fcntl.flock(self._fh.fileno(), fcntl.LOCK_UN)
            except OSError:
                pass
            try:
                self._fh.close()
            except OSError:
                pass

    def __enter__(self) -> "PosixFileLock":
        return self

    def __exit__(self, *_exc) -> None:
        self.release()


def acquire_posix_lock(lock_path: Path) -> Optional[PosixFileLock]:
    """Acquire a non-blocking exclusive flock on lock_path, or return None if held."""
    if fcntl is None:
        return None
    lock_path = Path(lock_path)
    try:
        lock_path.parent.mkdir(parents=True, exist_ok=True)
        fh = lock_path.open("a+", encoding="utf-8")
    except OSError:
        return None
    try:
        fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
    except (BlockingIOError, OSError):
        try:
            fh.close()
        except OSError:
            pass
        return None
    try:
        fh.seek(0)
        fh.truncate()
        fh.write(f"{os.getpid()}\n")
        fh.flush()
    except OSError:
        pass
    return PosixFileLock(lock_path, fh)


def is_posix_lock_held(lock_path: Path) -> bool:
    """Return True if another process currently holds an exclusive flock on lock_path."""
    if fcntl is None:
        return False
    lock_path = Path(lock_path)
    if not lock_path.exists():
        return False
    try:
        fh = lock_path.open("r+", encoding="utf-8")
    except OSError:
        return False
    try:
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return True
        except OSError:
            return False
        try:
            fcntl.flock(fh.fileno(), fcntl.LOCK_UN)
        except OSError:
            pass
        return False
    finally:
        try:
            fh.close()
        except OSError:
            pass


def is_accessibility_trusted(prompt: bool = False) -> bool:
    """Check (and optionally prompt for) macOS Accessibility TCC trust."""
    if sys.platform != "darwin":
        return True
    if prompt:
        try:
            from ApplicationServices import (  # type: ignore[import-not-found]
                AXIsProcessTrustedWithOptions,
                kAXTrustedCheckOptionPrompt,
            )

            return bool(AXIsProcessTrustedWithOptions({kAXTrustedCheckOptionPrompt: True}))
        except Exception:
            pass
    try:
        app_svc = ctypes.CDLL(
            "/System/Library/Frameworks/ApplicationServices.framework/ApplicationServices"
        )
        if prompt:
            cf = ctypes.CDLL(
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
            )
            cf.CFDictionaryCreate.restype = ctypes.c_void_p
            cf.CFDictionaryCreate.argtypes = [
                ctypes.c_void_p,
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.POINTER(ctypes.c_void_p),
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
            ]
            cf.CFRelease.argtypes = [ctypes.c_void_p]
            key_ptr = ctypes.c_void_p.in_dll(app_svc, "kAXTrustedCheckOptionPrompt")
            true_ptr = ctypes.c_void_p.in_dll(cf, "kCFBooleanTrue")
            keys = (ctypes.c_void_p * 1)(key_ptr)
            vals = (ctypes.c_void_p * 1)(true_ptr)
            kcb = ctypes.addressof(ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryKeyCallBacks"))
            vcb = ctypes.addressof(ctypes.c_void_p.in_dll(cf, "kCFTypeDictionaryValueCallBacks"))
            opts = cf.CFDictionaryCreate(None, keys, vals, 1, kcb, vcb)
            try:
                app_svc.AXIsProcessTrustedWithOptions.restype = ctypes.c_bool
                app_svc.AXIsProcessTrustedWithOptions.argtypes = [ctypes.c_void_p]
                return bool(app_svc.AXIsProcessTrustedWithOptions(opts))
            finally:
                if opts:
                    cf.CFRelease(opts)
        app_svc.AXIsProcessTrusted.restype = ctypes.c_bool
        app_svc.AXIsProcessTrusted.argtypes = []
        return bool(app_svc.AXIsProcessTrusted())
    except Exception:
        return False


def macos_process_image_basename(pid: int) -> str:
    """Return lowercased executable basename for pid via libSystem proc_pidpath, or ''."""
    if sys.platform != "darwin" or pid <= 0:
        return ""
    try:
        libsys = ctypes.CDLL("/usr/lib/libSystem.B.dylib")
        libsys.proc_pidpath.restype = ctypes.c_int
        libsys.proc_pidpath.argtypes = [ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        buf = ctypes.create_string_buffer(4096)
        n = libsys.proc_pidpath(int(pid), buf, 4096)
        if n > 0 and buf.value:
            return os.path.basename(buf.value.decode("utf-8", errors="replace")).lower()
    except Exception:
        pass
    return ""


def open_macos_privacy_settings(pane: str = "Privacy_Accessibility") -> bool:
    """Open macOS System Settings Privacy pane."""
    if sys.platform != "darwin":
        return False
    allowed_pane = str(pane or "Privacy_Accessibility").strip() or "Privacy_Accessibility"
    url = f"x-apple.systempreferences:com.apple.preference.security?{allowed_pane}"
    try:
        res = run_hidden(["/usr/bin/open", url], capture_output=True, timeout=10)
        return res.returncode == 0
    except Exception:
        return False


def get_launch_agent_path(home_dir: Optional[Path] = None) -> Path:
    base = Path(home_dir) if home_dir is not None else Path.home()
    return base / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"


def macos_autostart_status(plist_path: Optional[Path] = None) -> bool:
    target = Path(plist_path) if plist_path is not None else get_launch_agent_path()
    return target.is_file()


def macos_install_autostart(
    program_args: List[str],
    work_dir: str,
    plist_path: Optional[Path] = None,
) -> Path:
    """Atomically write LaunchAgent plist for login autostart (no bootout)."""
    target = Path(plist_path) if plist_path is not None else get_launch_agent_path()
    target.parent.mkdir(parents=True, exist_ok=True)
    payload = {
        "Label": LAUNCH_AGENT_LABEL,
        "ProgramArguments": [str(a) for a in program_args],
        "WorkingDirectory": str(work_dir),
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False},
        "ProcessType": "Interactive",
        "EnvironmentVariables": {"PATH": _DEFAULT_LAUNCHD_PATH},
    }
    raw = plistlib.dumps(payload, fmt=plistlib.FMT_XML)
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(raw)
        os.replace(tmp, target)
    except Exception:
        tmp.unlink(missing_ok=True)
        raise
    return target


def macos_remove_autostart(plist_path: Optional[Path] = None) -> None:
    """Remove LaunchAgent plist without calling launchctl bootout on self."""
    target = Path(plist_path) if plist_path is not None else get_launch_agent_path()
    target.unlink(missing_ok=True)
