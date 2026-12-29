"""Windows system power, shutdown, and console display-state monitor."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
import uuid
from typing import Callable, Optional

DISPLAY_STATE_OFF = 0
DISPLAY_STATE_ON = 1
DISPLAY_STATE_DIMMED = 2

GUID_CONSOLE_DISPLAY_STATE_BYTES = uuid.UUID(
    "{6FE69556-704A-47A0-8F24-C28D936FDA47}"
).bytes_le

_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_QUERYENDSESSION = 0x0011
_WM_ENDSESSION = 0x0016
_WM_POWERBROADCAST = 0x0218

_PBT_APMSUSPEND = 0x0004
_PBT_APMRESUMESUSPEND = 0x0007
_PBT_APMRESUMEAUTOMATIC = 0x0012
_PBT_POWERSETTINGCHANGE = 0x8013

_DEVICE_NOTIFY_WINDOW_HANDLE = 0x00000000
_WS_OVERLAPPED = 0x00000000


def parse_console_display_state(
    guid_bytes: bytes, data_len: int, data_val: int
) -> Optional[int]:
    """Decode a POWERBROADCAST_SETTING payload for GUID_CONSOLE_DISPLAY_STATE.

    Returns 0 (off), 1 (on), 2 (dimmed), or None if the GUID or payload does not match.
    """
    if guid_bytes != GUID_CONSOLE_DISPLAY_STATE_BYTES:
        return None
    if data_len < 1:
        return None
    val = int(data_val)
    if val in (DISPLAY_STATE_OFF, DISPLAY_STATE_ON, DISPLAY_STATE_DIMMED):
        return val
    return None


class SystemPowerMonitor:
    """Listens for OS suspend/resume, shutdown, and display power state transitions.

    On Windows, runs a hidden top-level WS_OVERLAPPED window (not HWND_MESSAGE, because
    broadcast messages such as WM_POWERBROADCAST and WM_ENDSESSION are not delivered to
    message-only windows). Safe no-op on non-Windows platforms.
    """

    def __init__(
        self,
        on_suspend: Optional[Callable[[], None]] = None,
        on_resume: Optional[Callable[[], None]] = None,
        on_shutdown: Optional[Callable[[], None]] = None,
        on_display_state: Optional[Callable[[int], None]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self._on_suspend = on_suspend
        self._on_resume = on_resume
        self._on_shutdown = on_shutdown
        self._on_display_state = on_display_state
        self.logger = logger or logging.getLogger("misay.power")

        self._lock = threading.Lock()
        self._display_state: Optional[int] = None
        self._suspended = False
        self._shutdown_called = False
        self._hwnd: Optional[int] = None
        self._thread: Optional[threading.Thread] = None
        self._ready = threading.Event()
        self._started = False
        self._stopping = False
        self._wndproc_ref = None
        self._cls_name = f"MisayPowerMonitorWindow_{os.getpid()}_{id(self)}"

    @property
    def display_state(self) -> Optional[int]:
        with self._lock:
            return self._display_state

    @property
    def hwnd(self) -> Optional[int]:
        with self._lock:
            return self._hwnd

    def _safe_call(self, label: str, fn: Optional[Callable[[], None]]) -> None:
        if fn is None:
            return
        try:
            fn()
        except Exception as exc:
            self.logger.warning("Power monitor callback %s failed: %r", label, exc)

    def start(self) -> bool:
        if sys.platform != "win32":
            return False
        with self._lock:
            if self._started:
                return self._hwnd is not None
            self._started = True
            self._stopping = False
            self._ready.clear()
        t = threading.Thread(
            target=self._run_win32_loop,
            name="misay-power-monitor",
            daemon=True,
        )
        self._thread = t
        t.start()
        self._ready.wait(timeout=2.0)
        return self._hwnd is not None

    def stop(self) -> None:
        if sys.platform != "win32":
            return
        with self._lock:
            if not self._started:
                return
            self._stopping = True
            hwnd = self._hwnd
            t = self._thread
        if hwnd:
            try:
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostMessageW.restype = ctypes.c_int
                u32.PostMessageW.argtypes = [
                    ctypes.c_void_p,
                    ctypes.c_uint32,
                    ctypes.c_size_t,
                    ctypes.c_ssize_t,
                ]
                u32.PostMessageW(ctypes.c_void_p(hwnd), _WM_CLOSE, 0, 0)
            except Exception:
                pass
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        with self._lock:
            self._started = False
            self._hwnd = None
            self._thread = None

    def _run_win32_loop(self) -> None:
        c_void_p = ctypes.c_void_p
        c_uint32 = ctypes.c_uint32
        c_int32 = ctypes.c_int32
        c_int = ctypes.c_int
        c_wchar_p = ctypes.c_wchar_p
        LRESULT = ctypes.c_ssize_t
        WPARAM = ctypes.c_size_t
        LPARAM = ctypes.c_ssize_t

        class _GUID(ctypes.Structure):
            _fields_ = [
                ("Data1", c_uint32),
                ("Data2", ctypes.c_uint16),
                ("Data3", ctypes.c_uint16),
                ("Data4", ctypes.c_ubyte * 8),
            ]

        class _POINT(ctypes.Structure):
            _fields_ = [("x", c_int32), ("y", c_int32)]

        class _MSG(ctypes.Structure):
            _fields_ = [
                ("hwnd", c_void_p),
                ("message", c_uint32),
                ("wParam", WPARAM),
                ("lParam", LPARAM),
                ("time", c_uint32),
                ("pt", _POINT),
            ]

        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, c_void_p, c_uint32, WPARAM, LPARAM)

        class _WNDCLASSEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", c_uint32),
                ("style", c_uint32),
                ("lpfnWndProc", WNDPROC),
                ("cbClsExtra", c_int32),
                ("cbWndExtra", c_int32),
                ("hInstance", c_void_p),
                ("hIcon", c_void_p),
                ("hCursor", c_void_p),
                ("hbrBackground", c_void_p),
                ("lpszMenuName", c_wchar_p),
                ("lpszClassName", c_wchar_p),
                ("hIconSm", c_void_p),
            ]

        u32 = ctypes.WinDLL("user32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        k32.GetModuleHandleW.restype = c_void_p
        k32.GetModuleHandleW.argtypes = [c_wchar_p]

        u32.DefWindowProcW.restype = LRESULT
        u32.DefWindowProcW.argtypes = [c_void_p, c_uint32, WPARAM, LPARAM]

        u32.RegisterClassExW.restype = ctypes.c_uint16
        u32.RegisterClassExW.argtypes = [ctypes.POINTER(_WNDCLASSEXW)]

        u32.UnregisterClassW.restype = c_int
        u32.UnregisterClassW.argtypes = [c_wchar_p, c_void_p]

        u32.CreateWindowExW.restype = c_void_p
        u32.CreateWindowExW.argtypes = [
            c_uint32,
            c_wchar_p,
            c_wchar_p,
            c_uint32,
            c_int,
            c_int,
            c_int,
            c_int,
            c_void_p,
            c_void_p,
            c_void_p,
            c_void_p,
        ]

        u32.DestroyWindow.restype = c_int
        u32.DestroyWindow.argtypes = [c_void_p]

        u32.PostMessageW.restype = c_int
        u32.PostMessageW.argtypes = [c_void_p, c_uint32, WPARAM, LPARAM]

        u32.GetMessageW.restype = c_int
        u32.GetMessageW.argtypes = [ctypes.POINTER(_MSG), c_void_p, c_uint32, c_uint32]

        u32.TranslateMessage.restype = c_int
        u32.TranslateMessage.argtypes = [ctypes.POINTER(_MSG)]

        u32.DispatchMessageW.restype = LRESULT
        u32.DispatchMessageW.argtypes = [ctypes.POINTER(_MSG)]

        u32.PostQuitMessage.restype = None
        u32.PostQuitMessage.argtypes = [c_int]

        u32.RegisterPowerSettingNotification.restype = c_void_p
        u32.RegisterPowerSettingNotification.argtypes = [
            c_void_p,
            ctypes.POINTER(_GUID),
            c_uint32,
        ]

        u32.UnregisterPowerSettingNotification.restype = c_int
        u32.UnregisterPowerSettingNotification.argtypes = [c_void_p]

        notify_handle = {"val": None}

        def _wndproc(hwnd, msg, wparam, lparam):
            try:
                if msg == _WM_POWERBROADCAST:
                    event = int(wparam)
                    if event == _PBT_POWERSETTINGCHANGE and lparam:
                        hdr = ctypes.string_at(lparam, 20)
                        guid_bytes = hdr[:16]
                        data_len = int.from_bytes(hdr[16:20], "little")
                        data_val = -1
                        if data_len >= 4:
                            raw_val = ctypes.string_at(lparam + 20, 4)
                            data_val = int.from_bytes(raw_val, "little")
                        elif data_len >= 1:
                            raw_val = ctypes.string_at(lparam + 20, 1)
                            data_val = int(raw_val[0])
                        state = parse_console_display_state(guid_bytes, data_len, data_val)
                        if state is not None:
                            with self._lock:
                                prev = self._display_state
                                self._display_state = state
                            if prev != state:
                                label = {
                                    DISPLAY_STATE_OFF: "off",
                                    DISPLAY_STATE_ON: "on",
                                    DISPLAY_STATE_DIMMED: "dimmed",
                                }.get(state, str(state))
                                self.logger.info("Console display state changed: %s -> %s", prev, label)
                                if self._on_display_state is not None:
                                    try:
                                        self._on_display_state(state)
                                    except Exception as exc:
                                        self.logger.warning("on_display_state callback failed: %r", exc)
                        return 1
                    if event == _PBT_APMSUSPEND:
                        with self._lock:
                            self._suspended = True
                        self.logger.info("System suspend detected (PBT_APMSUSPEND); tearing down BLE")
                        self._safe_call("on_suspend", self._on_suspend)
                        return 1
                    if event in (_PBT_APMRESUMEAUTOMATIC, _PBT_APMRESUMESUSPEND):
                        should_resume = False
                        with self._lock:
                            if self._suspended:
                                self._suspended = False
                                should_resume = True
                        if should_resume:
                            self.logger.info("System resume detected (0x%X); resuming BLE", event)
                            threading.Thread(
                                target=lambda: self._safe_call("on_resume", self._on_resume),
                                name="misay-power-resume",
                                daemon=True,
                            ).start()
                        return 1
                elif msg == _WM_QUERYENDSESSION:
                    return 1
                elif msg == _WM_ENDSESSION:
                    if wparam:
                        should_shutdown = False
                        with self._lock:
                            if not self._shutdown_called:
                                self._shutdown_called = True
                                should_shutdown = True
                        if should_shutdown:
                            self.logger.info("System shutdown/logoff detected (WM_ENDSESSION); stopping BLE")
                            self._safe_call("on_shutdown", self._on_shutdown)
                    return 0
                elif msg == _WM_CLOSE:
                    if hwnd:
                        u32.DestroyWindow(hwnd)
                    return 0
                elif msg == _WM_DESTROY:
                    h_notif = notify_handle.get("val")
                    if h_notif:
                        try:
                            u32.UnregisterPowerSettingNotification(c_void_p(h_notif))
                        except Exception:
                            pass
                        notify_handle["val"] = None
                    u32.PostQuitMessage(0)
                    return 0
            except Exception as exc:
                self.logger.warning("SystemPowerMonitor WndProc error (msg=0x%X): %r", msg, exc)
            return u32.DefWindowProcW(hwnd, msg, wparam, lparam)

        wndproc_cb = WNDPROC(_wndproc)
        self._wndproc_ref = wndproc_cb

        hinst = k32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = ctypes.sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = wndproc_cb
        wc.hInstance = hinst
        wc.lpszClassName = self._cls_name

        atom = u32.RegisterClassExW(ctypes.byref(wc))
        if not atom:
            err = ctypes.get_last_error()
            self.logger.warning("RegisterClassExW failed for SystemPowerMonitor: err=%d", err)
            self._ready.set()
            return

        hwnd = u32.CreateWindowExW(
            0,
            self._cls_name,
            "MisayPowerMonitor",
            _WS_OVERLAPPED,
            0,
            0,
            0,
            0,
            None,
            None,
            hinst,
            None,
        )
        if not hwnd:
            err = ctypes.get_last_error()
            self.logger.warning("CreateWindowExW failed for SystemPowerMonitor: err=%d", err)
            u32.UnregisterClassW(self._cls_name, hinst)
            self._ready.set()
            return

        guid = _GUID.from_buffer_copy(GUID_CONSOLE_DISPLAY_STATE_BYTES)
        h_notif = u32.RegisterPowerSettingNotification(
            c_void_p(hwnd),
            ctypes.byref(guid),
            _DEVICE_NOTIFY_WINDOW_HANDLE,
        )
        if h_notif:
            notify_handle["val"] = h_notif
        else:
            self.logger.warning(
                "RegisterPowerSettingNotification failed: err=%d", ctypes.get_last_error()
            )

        with self._lock:
            self._hwnd = int(hwnd)
        self.logger.info(
            "SystemPowerMonitor active (hwnd=0x%X, display_notify=%s)",
            int(hwnd),
            bool(h_notif),
        )
        self._ready.set()

        try:
            msg = _MSG()
            while True:
                ret = u32.GetMessageW(ctypes.byref(msg), None, 0, 0)
                if ret <= 0:
                    break
                u32.TranslateMessage(ctypes.byref(msg))
                u32.DispatchMessageW(ctypes.byref(msg))
        finally:
            if notify_handle.get("val"):
                try:
                    u32.UnregisterPowerSettingNotification(c_void_p(notify_handle["val"]))
                except Exception:
                    pass
                notify_handle["val"] = None
            try:
                u32.UnregisterClassW(self._cls_name, hinst)
            except Exception:
                pass
            with self._lock:
                self._hwnd = None
