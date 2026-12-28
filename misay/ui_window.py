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
import os
import subprocess
import sys
import urllib.parse
import webbrowser
from ctypes import byref, c_uint32
from pathlib import Path
from typing import List, Optional

from misay.paths import get_data_dir, get_icon_path, get_ui_window_state_path, is_frozen
from misay.proc_utils import popen_hidden

APP_USER_MODEL_ID = "Misay.RemoteBridge.App"
WINDOW_TITLE = "Misay 小米遥控器语音桥"
DEFAULT_WIDTH = 1120
DEFAULT_HEIGHT = 820
MIN_SIZE = (900, 640)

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
    """Return True when running on Windows with pywebview importable."""
    if sys.platform != "win32":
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
    """Fallback: open URL in a chromeless Edge/Chrome app window or default browser."""
    log = logger or logging.getLogger("misay.ui")
    if sys.platform == "win32":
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


def focus_existing_ui_window() -> bool:
    """Bring an already-open native Misay UI window to the foreground."""
    hwnd = _read_validated_ui_hwnd()
    if not hwnd:
        return False
    try:
        user32 = ctypes.windll.user32  # type: ignore[attr-defined]
        if user32.IsIconic(hwnd):
            user32.ShowWindow(hwnd, _SW_RESTORE)
        else:
            user32.ShowWindow(hwnd, _SW_SHOW)
        user32.SetForegroundWindow(hwnd)
        return True
    except Exception:
        return False


def close_existing_ui_window() -> None:
    """Gracefully ask any open native Misay UI window to close."""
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
    """Spawn the dedicated native --ui window subprocess."""
    log = logger or logging.getLogger("misay.ui")
    cmd = build_ui_launch_command(url)
    try:
        popen_hidden(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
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
        fh = logging.FileHandler(log_path, encoding="utf-8")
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

    try:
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
                _apply_native_window_branding(window, ico_path, log)

            if hasattr(window.events, "before_show"):
                window.events.before_show += _on_branding
            if hasattr(window.events, "shown"):
                window.events.shown += _on_branding
            if hasattr(window.events, "closed"):
                window.events.closed += lambda *_args: _clear_ui_window_state(os.getpid())

            try:
                webview.start(
                    gui="edgechromium",
                    private_mode=False,
                    storage_path=str(storage_dir),
                    debug=False,
                )
            finally:
                _clear_ui_window_state(os.getpid())
            return 0
        except Exception as exc:
            log.warning("Native WebView2 UI unavailable (%r); falling back to browser app window", exc)
            open_browser_app_window(url, logger=log)
            return 0
    finally:
        _close_ui_logger(log)
