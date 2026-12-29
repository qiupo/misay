"""Native Edge WebView2 control panel window runner (isolated --ui subprocess).

Keeping WebView2 in a lightweight child process keeps pystray's Win32 message loop
completely independent, releases WebView2 memory when closed, gives the settings window
Misay's own taskbar/titlebar icon (instead of Edge's), and falls back cleanly to Edge
--app mode if pywebview or WebView2 Runtime is unavailable.
"""

from __future__ import annotations

import ctypes
import importlib.util
import json
import logging
from logging.handlers import RotatingFileHandler
import os
import signal
import subprocess
import sys
import threading
import time
import urllib.parse
import webbrowser
from ctypes import byref, c_uint32
from pathlib import Path
from typing import List, Optional

from misay.paths import (
    get_data_dir,
    get_icon_path,
    get_png_icon_path,
    get_ui_window_state_path,
    is_frozen,
)
from misay.proc_utils import popen_hidden

APP_USER_MODEL_ID = "Misay.RemoteBridge.App"
UI_MUTEX_NAME = r"Local\MisayControlPanelUIMutex"
WINDOW_TITLE = "Misay 小米遥控器语音桥"
DEFAULT_WIDTH = 1140
DEFAULT_HEIGHT = 820
MIN_SIZE = (920, 660)

_ERROR_ALREADY_EXISTS = 183
_SYNCHRONIZE = 0x00100000
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_HWND_TOPMOST = ctypes.c_void_p(-1)
_HWND_NOTOPMOST = ctypes.c_void_p(-2)
_SWP_NOMOVE = 0x0002
_SWP_NOSIZE = 0x0001
_SWP_SHOWWINDOW = 0x0040
_WM_CLOSE = 0x0010
_WM_SETICON = 0x0080
_ICON_SMALL = 0
_ICON_BIG = 1
_IMAGE_ICON = 1
_LR_LOADFROMFILE = 0x00000010
_SW_SHOW = 5
_SW_RESTORE = 9

# Keep HICON handles alive for the lifetime of the UI subprocess.
_LOADED_HICONS: List[int] = []
_UI_LAUNCH_LOCK = threading.Lock()
_UI_SUBPROC: Optional[subprocess.Popen] = None
_POSIX_UI_LOCK = None


def _acquire_ui_mutex() -> Optional[int]:
    """Acquire per-session UI window lock so only one control panel window can exist."""
    global _POSIX_UI_LOCK
    if sys.platform != "win32":
        from misay.mac_platform import acquire_posix_lock

        lock = acquire_posix_lock(get_data_dir() / "misay-ui.lock")
        if lock is None:
            return None
        _POSIX_UI_LOCK = lock
        return 1
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.CreateMutexW(None, False, UI_MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == _ERROR_ALREADY_EXISTS:
        k32.CloseHandle(handle)
        return None
    return int(handle)


def _release_ui_mutex(handle: Optional[int]) -> None:
    global _POSIX_UI_LOCK
    if sys.platform != "win32":
        if _POSIX_UI_LOCK is not None:
            _POSIX_UI_LOCK.release()
            _POSIX_UI_LOCK = None
        return
    if sys.platform == "win32" and handle:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle(ctypes.c_void_p(handle))


def _is_ui_mutex_held() -> bool:
    if sys.platform != "win32":
        from misay.mac_platform import is_posix_lock_held

        return is_posix_lock_held(get_data_dir() / "misay-ui.lock")
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenMutexW.restype = ctypes.c_void_p
    k32.OpenMutexW.argtypes = [c_uint32, ctypes.c_int, ctypes.c_wchar_p]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    handle = k32.OpenMutexW(_SYNCHRONIZE, False, UI_MUTEX_NAME)
    if handle:
        k32.CloseHandle(handle)
        return True
    return False


def _process_image_basename(pid: int) -> str:
    if sys.platform != "win32" or pid <= 0:
        return ""
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.OpenProcess.restype = ctypes.c_void_p
    k32.OpenProcess.argtypes = [c_uint32, ctypes.c_int, c_uint32]
    k32.QueryFullProcessImageNameW.argtypes = [
        ctypes.c_void_p, c_uint32, ctypes.c_wchar_p, ctypes.POINTER(c_uint32)
    ]
    k32.CloseHandle.argtypes = [ctypes.c_void_p]
    hproc = k32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not hproc:
        return ""
    try:
        buf = ctypes.create_unicode_buffer(512)
        size = c_uint32(512)
        if k32.QueryFullProcessImageNameW(hproc, 0, buf, byref(size)):
            return os.path.basename(buf.value).lower()
    finally:
        k32.CloseHandle(hproc)
    return ""


def _find_any_misay_ui_hwnd() -> Optional[int]:
    """Fallback EnumWindows lookup for any visible Misay control panel window."""
    if sys.platform != "win32":
        return None
    found = {"hwnd": 0}
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)  # type: ignore[attr-defined]

    def _cb(hwnd, _lparam):
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        title = buf.value.strip()
        if not title.startswith("Misay"):
            return True
        win_pid = c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, byref(win_pid))
        base = _process_image_basename(int(win_pid.value))
        if base in ("misay.exe", "python.exe", "pythonw.exe", "msedge.exe", "chrome.exe") or title == WINDOW_TITLE:
            found["hwnd"] = int(hwnd)
            return False
        return True

    try:
        user32.EnumWindows(EnumProc(_cb), 0)
    except Exception:
        return None
    return found["hwnd"] or None


def set_windows_app_user_model_id() -> None:
    """Bind main tray and UI child processes to a single Misay taskbar identity."""
    if sys.platform != "win32":
        return
    try:
        ctypes.windll.shell32.SetCurrentProcessExplicitAppUserModelID(APP_USER_MODEL_ID)  # type: ignore[attr-defined]
    except Exception:
        pass


def is_allowed_ui_url(url: str) -> bool:
    """Allow only local loopback HTTP control panel URLs."""
    try:
        parsed = urllib.parse.urlparse(url)
    except Exception:
        return False
    if parsed.scheme != "http":
        return False
    if parsed.hostname not in ("127.0.0.1", "localhost"):
        return False
    try:
        port = parsed.port
    except ValueError:
        return False
    return isinstance(port, int) and 1 <= port <= 65535


def can_use_native_ui() -> bool:
    """Return True when running on Windows or macOS with pywebview importable."""
    if sys.platform not in ("win32", "darwin"):
        return False
    try:
        return importlib.util.find_spec("webview") is not None
    except Exception:
        return False


def build_ui_launch_command(url: str) -> List[str]:
    """Build subprocess argv for spawning the native --ui window."""
    if is_frozen():
        return [sys.executable, "--ui", url]
    return [sys.executable, "-m", "misay", "--ui", url]


def open_browser_app_window(url: str, logger: Optional[logging.Logger] = None) -> None:
    """Fallback: open URL in a chromeless Chrome/Edge app window or default browser."""
    log = logger or logging.getLogger("misay.ui")
    if sys.platform == "darwin":
        profile_dir = get_data_dir() / "WebUIProfile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        candidates = [
            "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
            "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
        ]
        for exe in candidates:
            if os.path.exists(exe):
                try:
                    popen_hidden(
                        [
                            exe,
                            f"--app={url}",
                            f"--user-data-dir={profile_dir}",
                            f"--window-size={DEFAULT_WIDTH},{DEFAULT_HEIGHT}",
                            "--disable-features=Translate",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    log.info("Opened fallback macOS app window via %s", exe)
                    return
                except Exception as exc:
                    log.warning("Failed launching %s: %r", exe, exc)
    elif sys.platform == "win32":
        profile_dir = get_data_dir() / "WebUIProfile"
        profile_dir.mkdir(parents=True, exist_ok=True)
        candidates = [
            r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
            r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
        ]
        for exe in candidates:
            if os.path.exists(exe):
                try:
                    popen_hidden(
                        [
                            exe,
                            f"--app={url}",
                            f"--user-data-dir={profile_dir}",
                            f"--window-size={DEFAULT_WIDTH},{DEFAULT_HEIGHT}",
                            "--disable-features=Translate",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    log.info("Opened fallback app window via %s", exe)
                    return
                except Exception as exc:
                    log.warning("Failed launching %s: %r", exe, exc)
    webbrowser.open(url)


def _write_ui_window_state(hwnd: int) -> None:
    p = get_ui_window_state_path()
    try:
        p.parent.mkdir(parents=True, exist_ok=True)
        tmp = p.with_suffix(".tmp")
        tmp.write_text(json.dumps({"pid": os.getpid(), "hwnd": int(hwnd)}), encoding="utf-8")
        os.replace(tmp, p)
    except OSError:
        pass


def _clear_ui_window_state(expected_pid: Optional[int] = None) -> None:
    p = get_ui_window_state_path()
    if not p.exists():
        return
    try:
        if expected_pid is not None:
            info = json.loads(p.read_text(encoding="utf-8"))
            if int(info.get("pid", 0)) != int(expected_pid):
                return
        p.unlink(missing_ok=True)
    except Exception:
        try:
            p.unlink(missing_ok=True)
        except OSError:
            pass


def _read_validated_ui_hwnd() -> Optional[int]:
    if sys.platform != "win32":
        return None
    p = get_ui_window_state_path()
    if not p.exists():
        return None
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
        hwnd = int(info.get("hwnd", 0))
        pid = int(info.get("pid", 0))
    except Exception:
        _clear_ui_window_state()
        return None
    if not hwnd or not pid:
        _clear_ui_window_state()
        return None
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        if not user32.IsWindow(hwnd):
            _clear_ui_window_state()
            return None
        win_pid = c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, byref(win_pid))
        if int(win_pid.value) != pid:
            _clear_ui_window_state()
            return None
        return hwnd
    except Exception:
        return None


def _read_validated_ui_pid_mac() -> Optional[int]:
    if sys.platform != "darwin":
        return None
    p = get_ui_window_state_path()
    if not p.exists():
        return None
    try:
        info = json.loads(p.read_text(encoding="utf-8"))
        pid = int(info.get("pid", 0))
    except Exception:
        _clear_ui_window_state()
        return None
    if pid <= 0:
        _clear_ui_window_state()
        return None
    if not _is_ui_mutex_held():
        _clear_ui_window_state(pid)
        return None
    try:
        os.kill(pid, 0)
    except OSError:
        _clear_ui_window_state(pid)
        return None
    from misay.mac_platform import macos_process_image_basename

    base = macos_process_image_basename(pid)
    if base and not (base.startswith("misay") or base.startswith("python")):
        _clear_ui_window_state(pid)
        return None
    return pid


def focus_existing_ui_window() -> bool:
    """Bring an already-open native Misay UI window to the foreground."""
    if sys.platform == "darwin":
        pid = _read_validated_ui_pid_mac()
        if not pid or pid == os.getpid():
            return False
        try:
            import AppKit  # type: ignore[import-not-found]

            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(pid)
            if app is not None:
                return bool(app.activateWithOptions_(1 << 1))
        except Exception:
            return False
        return False
    hwnd = _read_validated_ui_hwnd() or _find_any_misay_ui_hwnd()
    if not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.SetWindowPos.argtypes = [
            ctypes.c_void_p,
            ctypes.c_void_p,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            ctypes.c_int,
            c_uint32,
        ]
        user32.ShowWindow(hwnd, _SW_RESTORE if user32.IsIconic(hwnd) else _SW_SHOW)
        user32.SetWindowPos(
            hwnd, _HWND_TOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW
        )
        user32.SetWindowPos(
            hwnd, _HWND_NOTOPMOST, 0, 0, 0, 0, _SWP_NOMOVE | _SWP_NOSIZE | _SWP_SHOWWINDOW
        )
        user32.BringWindowToTop(hwnd)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def close_existing_ui_window() -> None:
    """Gracefully ask any open native Misay UI window to close."""
    if sys.platform == "darwin":
        pid = _read_validated_ui_pid_mac()
        if not pid or pid == os.getpid():
            return
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError:
            pass
        finally:
            _clear_ui_window_state(pid)
        return
    hwnd = _read_validated_ui_hwnd()
    if not hwnd:
        return
    try:
        ctypes.windll.user32.PostMessageW(hwnd, _WM_CLOSE, 0, 0)  # type: ignore[attr-defined]
    except Exception:
        pass
    finally:
        _clear_ui_window_state()


def _apply_win32_icon(hwnd: int, ico_path: Path) -> None:
    if sys.platform != "win32" or not hwnd or not ico_path.exists():
        return
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        user32.LoadImageW.restype = ctypes.c_void_p
        user32.LoadImageW.argtypes = [
            ctypes.c_void_p,
            ctypes.c_wchar_p,
            c_uint32,
            ctypes.c_int,
            ctypes.c_int,
            c_uint32,
        ]
        user32.SendMessageW.argtypes = [ctypes.c_void_p, c_uint32, ctypes.c_void_p, ctypes.c_void_p]
        small = user32.LoadImageW(None, str(ico_path), _IMAGE_ICON, 16, 16, _LR_LOADFROMFILE)
        big = user32.LoadImageW(None, str(ico_path), _IMAGE_ICON, 48, 48, _LR_LOADFROMFILE)
        if small:
            _LOADED_HICONS.append(int(small))
            user32.SendMessageW(hwnd, _WM_SETICON, _ICON_SMALL, small)
        if big:
            _LOADED_HICONS.append(int(big))
            user32.SendMessageW(hwnd, _WM_SETICON, _ICON_BIG, big)
    except Exception:
        pass


def _find_own_top_window_hwnd() -> int:
    if sys.platform != "win32":
        return 0
    found = {"hwnd": 0}
    my_pid = os.getpid()
    user32 = ctypes.windll.user32  # type: ignore[attr-defined]
    EnumProc = ctypes.WINFUNCTYPE(ctypes.c_bool, ctypes.c_void_p, ctypes.c_void_p)  # type: ignore[attr-defined]

    def _cb(hwnd, _lparam):
        win_pid = c_uint32(0)
        user32.GetWindowThreadProcessId(hwnd, byref(win_pid))
        if int(win_pid.value) != my_pid:
            return True
        if not user32.IsWindowVisible(hwnd):
            return True
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return True
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        if "Misay" in buf.value:
            found["hwnd"] = int(hwnd)
            return False
        return True

    try:
        user32.EnumWindows(EnumProc(_cb), 0)
    except Exception:
        return 0
    return found["hwnd"]


def _apply_native_window_branding(window, ico_path: Optional[Path], logger: logging.Logger) -> None:
    hwnd = 0
    form = getattr(window, "native", None)
    if form is not None:
        if ico_path is not None and ico_path.exists():
            try:
                import clr  # type: ignore[import-not-found]

                clr.AddReference("System.Drawing")
                from System.Drawing import Icon  # type: ignore[import-not-found]

                form.Icon = Icon(str(ico_path))
            except Exception as exc:
                logger.debug("WinForms Icon assignment skipped: %r", exc)
        try:
            handle = form.Handle
            hwnd = int(handle.ToInt64()) if hasattr(handle, "ToInt64") else int(handle)
        except Exception as exc:
            logger.debug("WinForms Handle read failed: %r", exc)

    if not hwnd:
        hwnd = _find_own_top_window_hwnd()

    if hwnd:
        if ico_path is not None and ico_path.exists():
            _apply_win32_icon(hwnd, ico_path)
        _write_ui_window_state(hwnd)


def launch_ui_subprocess(url: str, logger: Optional[logging.Logger] = None) -> bool:
    """Spawn the dedicated native --ui window subprocess if none is already alive."""
    global _UI_SUBPROC
    log = logger or logging.getLogger("misay.ui")
    with _UI_LAUNCH_LOCK:
        if focus_existing_ui_window():
            log.info("Focused existing native UI window without spawning duplicate")
            return True
        if (_UI_SUBPROC is not None and _UI_SUBPROC.poll() is None) or _is_ui_mutex_held():
            deadline = time.monotonic() + 2.0
            while time.monotonic() < deadline:
                if focus_existing_ui_window():
                    break
                time.sleep(0.1)
            log.info("Native UI subprocess is already starting/running; skipped duplicate launch")
            return True
        cmd = build_ui_launch_command(url)
        try:
            _UI_SUBPROC = popen_hidden(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            log.info("Launched native UI subprocess: %s", cmd[0])
            return True
        except Exception as exc:
            log.warning("Failed launching native UI subprocess: %r", exc)
            return False


def _setup_ui_logger() -> logging.Logger:
    log_path = get_data_dir() / "misay-ui.log"
    logger = logging.getLogger("misay.ui")
    logger.setLevel(logging.INFO)
    for h in list(logger.handlers):
        try:
            h.close()
        except Exception:
            pass
    logger.handlers.clear()
    try:
        fh = RotatingFileHandler(
            log_path, maxBytes=1 * 1024 * 1024, backupCount=1, encoding="utf-8"
        )
        fh.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s"))
        logger.addHandler(fh)
    except OSError:
        logger.addHandler(logging.NullHandler())
    return logger


def _close_ui_logger(logger: logging.Logger) -> None:
    for h in list(logger.handlers):
        try:
            h.flush()
            h.close()
        except Exception:
            pass
    logger.handlers.clear()


def run_ui_window(url: str) -> int:
    """Entry point for `Misay.exe --ui <url>` / `python -m misay --ui <url>`."""
    if not is_allowed_ui_url(url):
        return 2

    set_windows_app_user_model_id()
    log = _setup_ui_logger()

    ui_mutex = None
    try:
        ui_mutex = _acquire_ui_mutex()
        if ui_mutex is None:
            deadline = time.monotonic() + 4.0
            focused = False
            while time.monotonic() < deadline:
                if focus_existing_ui_window():
                    focused = True
                    break
                time.sleep(0.1)
            log.info("UI mutex already held (focused=%s); exiting duplicate launcher.", focused)
            return 0

        if focus_existing_ui_window():
            log.info("Focused existing native UI window; exiting duplicate launcher.")
            return 0

        try:
            import webview  # type: ignore[import-not-found]

            ico_path = get_icon_path()
            storage_dir = get_data_dir() / "WebView2Profile"
            storage_dir.mkdir(parents=True, exist_ok=True)

            window = webview.create_window(
                WINDOW_TITLE,
                url,
                width=DEFAULT_WIDTH,
                height=DEFAULT_HEIGHT,
                min_size=MIN_SIZE,
                resizable=True,
                text_select=True,
            )

            branded = {"done": False}

            def _on_branding(*_args) -> None:
                if branded["done"]:
                    return
                branded["done"] = True
                if sys.platform == "darwin":
                    _write_ui_window_state(os.getpid())
                    try:
                        import AppKit  # type: ignore[import-not-found]

                        ns_app = AppKit.NSApplication.sharedApplication()
                        ns_app.setActivationPolicy_(0)
                        png_path = get_png_icon_path()
                        if png_path is not None and png_path.exists():
                            img = AppKit.NSImage.alloc().initWithContentsOfFile_(str(png_path))
                            if img is not None:
                                ns_app.setApplicationIconImage_(img)
                        ns_app.activateIgnoringOtherApps_(True)
                    except Exception as exc:
                        log.debug("macOS native window branding skipped: %r", exc)
                else:
                    _apply_native_window_branding(window, ico_path, log)

            if hasattr(window.events, "before_show"):
                window.events.before_show += _on_branding
            if hasattr(window.events, "shown"):
                window.events.shown += _on_branding
            if hasattr(window.events, "closed"):
                window.events.closed += lambda *_args: _clear_ui_window_state(os.getpid())

            if sys.platform == "darwin":
                _write_ui_window_state(os.getpid())

            start_kwargs = {
                "private_mode": False,
                "storage_path": str(storage_dir),
                "debug": False,
            }
            if sys.platform == "win32":
                start_kwargs["gui"] = "edgechromium"
            try:
                webview.start(**start_kwargs)
            finally:
                _clear_ui_window_state(os.getpid())
            return 0
        except Exception as exc:
            log.warning("Native WebView2 UI unavailable (%r); falling back to browser app window", exc)
            open_browser_app_window(url, logger=log)
            return 0
    finally:
        _release_ui_mutex(ui_mutex)
        _close_ui_logger(log)
