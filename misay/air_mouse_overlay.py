"""Translucent click-through HUD overlay for the 3-layer Semantic Air-Mouse."""

from __future__ import annotations

import ctypes
import logging
import os
import sys
import threading
from ctypes import POINTER, Structure, byref, c_int, c_int32, c_size_t, c_ssize_t, c_uint8, c_uint16, c_uint32, c_void_p, c_wchar_p, sizeof
from dataclasses import dataclass
from typing import Any, Optional, Tuple

import numpy as np
from PIL import Image, ImageDraw, ImageFont

from misay.window_focus import Rect

OVERLAY_WINDOW_CLASS = "MisayAirMouseOverlay"

_FONT_CACHE: dict[int, Any] = {}


def _load_cjk_font(size: int):
    cached = _FONT_CACHE.get(size)
    if cached is not None:
        return cached
    candidates = [
        r"C:\Windows\Fonts\msyh.ttc",
        r"C:\Windows\Fonts\msyhbd.ttc",
        r"C:\Windows\Fonts\simhei.ttf",
        "/System/Library/Fonts/PingFang.ttc",
        "/System/Library/Fonts/Hiragino Sans GB.ttc",
        "/Library/Fonts/Arial Unicode.ttf",
    ]
    font = None
    for path in candidates:
        if os.path.isfile(path):
            try:
                font = ImageFont.truetype(path, size=size)
                break
            except Exception:
                continue
    if font is None:
        font = ImageFont.load_default()
    _FONT_CACHE[size] = font
    return font


@dataclass(frozen=True)
class OverlaySnapshot:
    active: bool = False
    layer: str = "semantic"  # semantic | quad | glide
    dragging: bool = False
    monitor_rect: Rect = Rect(0, 0, 1920, 1080)
    target_rect: Optional[Rect] = None
    target_name: str = ""
    candidates: Tuple[Rect, ...] = ()
    quad_box: Optional[Rect] = None
    cursor_pos: Tuple[int, int] = (0, 0)
    hint: str = ""
    target_count: int = 0


def _measure_pill(
    draw: ImageDraw.ImageDraw,
    text: str,
    font,
    max_width: int,
) -> Tuple[int, int, Tuple[int, int, int, int], int, int]:
    bbox = draw.textbbox((0, 0), text, font=font)
    tw = max(40, int(bbox[2] - bbox[0]))
    th = max(18, int(bbox[3] - bbox[1]))
    # Left dot center at x0+18, text starts at x0+30, right padding 20px -> tw + 50
    pw = min(max_width, tw + 50)
    ph = max(36, th + 20)
    return pw, ph, bbox, tw, th


def _draw_pill(
    draw: ImageDraw.ImageDraw,
    center_x: int,
    bottom_y: int,
    text: str,
    accent_rgba: Tuple[int, int, int, int],
    max_width: int,
) -> None:
    font = _load_cjk_font(15)
    pw, ph, bbox, _tw, th = _measure_pill(draw, text, font, max_width)
    x0 = max(8, center_x - pw // 2)
    y0 = max(8, bottom_y - ph)
    x1 = x0 + pw
    y1 = y0 + ph

    draw.rounded_rectangle(
        (x0, y0, x1, y1),
        radius=ph // 2,
        fill=(22, 23, 26, 224),
        outline=accent_rgba,
        width=2,
    )
    dot_r = 4
    dot_cx = x0 + 18
    dot_cy = (y0 + y1) // 2
    draw.ellipse((dot_cx - dot_r, dot_cy - dot_r, dot_cx + dot_r, dot_cy + dot_r), fill=accent_rgba)
    text_y = y0 + (ph - th) // 2 - int(bbox[1])
    draw.text(
        (x0 + 30, text_y),
        text,
        font=font,
        fill=(244, 242, 237, 255),
    )


def _pill_text(snapshot: OverlaySnapshot) -> str:
    if snapshot.dragging:
        return "虚空鼠 · 拖拽锁定中 · ↑↓←→移动 · OK放下 · 返回取消"
    if snapshot.layer == "semantic":
        if snapshot.target_name:
            name = snapshot.target_name if len(snapshot.target_name) <= 18 else snapshot.target_name[:17] + "…"
            return f"虚空鼠 · 语义磁吸 · {name} · ↑↓←→跳 · OK点 · 菜单右 · 主页切层 · 返回退"
        if snapshot.target_count > 0:
            return f"虚空鼠 · 语义磁吸 · {snapshot.target_count} 个控件 · ↑↓←→跳 · OK点 · 菜单右 · 主页切层 · 返回退"
        return "虚空鼠 · 语义磁吸（无控件）· ↑↓←→微调 · OK点 · 主页切四象限 · 返回退"
    if snapshot.layer == "quad":
        return "虚空鼠 · 四象限二分 · ↑↓←→缩框 · OK点 · 返回撤销 · 主页切层"
    return "虚空鼠 · 惯性微调 · ↑↓←→移动 · OK点 · 菜单右 · 主页切层 · 返回退"


def render_overlay_image(snapshot: OverlaySnapshot) -> Tuple[Rect, Image.Image]:
    """Render OverlaySnapshot into (screen_dest_rect, RGBA Pillow Image)."""
    mon = snapshot.monitor_rect
    mw = max(64, mon.width)
    mh = max(64, mon.height)
    accent = (34, 163, 90, 235) if snapshot.dragging else (255, 106, 19, 235)
    fill_tint = (34, 163, 90, 40) if snapshot.dragging else (255, 106, 19, 34)
    text = _pill_text(snapshot)

    # Layer 3 (glide): compact floating pill sized dynamically to avoid clipping
    if snapshot.layer == "glide":
        font = _load_cjk_font(15)
        probe_img = Image.new("RGBA", (16, 16), (0, 0, 0, 0))
        probe_draw = ImageDraw.Draw(probe_img)
        max_pill_w = max(360, mw - 48)
        pw, ph, _bbox, _tw, _th = _measure_pill(probe_draw, text, font, max_pill_w)
        canvas_w = pw + 16
        canvas_h = ph + 16
        px = mon.left + (mw - canvas_w) // 2
        py = mon.bottom - canvas_h - 32
        img = Image.new("RGBA", (canvas_w, canvas_h), (0, 0, 0, 0))
        draw = ImageDraw.Draw(img)
        _draw_pill(draw, canvas_w // 2, canvas_h - 8, text, accent, max_width=max_pill_w)
        return Rect(px, py, px + canvas_w, py + canvas_h), img

    img = Image.new("RGBA", (mw, mh), (0, 0, 0, 0))
    draw = ImageDraw.Draw(img)

    if snapshot.layer == "semantic":
        # Subtle dots for interactive target centers (capped at 80)
        for r in snapshot.candidates[:80]:
            cx, cy = r.center
            lx = cx - mon.left
            ly = cy - mon.top
            if 0 <= lx < mw and 0 <= ly < mh:
                draw.ellipse((lx - 3, ly - 3, lx + 3, ly + 3), fill=(255, 106, 19, 110))

        # Crisp highlight box around active snapped control
        tr = snapshot.target_rect
        if tr is not None and tr.width > 0 and tr.height > 0:
            x0 = max(1, tr.left - mon.left - 3)
            y0 = max(1, tr.top - mon.top - 3)
            x1 = min(mw - 2, tr.right - mon.left + 3)
            y1 = min(mh - 2, tr.bottom - mon.top + 3)
            if x1 > x0 and y1 > y0:
                draw.rounded_rectangle(
                    (x0, y0, x1, y1),
                    radius=8,
                    fill=fill_tint,
                    outline=accent,
                    width=3,
                )
                cx = (x0 + x1) // 2
                cy = (y0 + y1) // 2
                draw.ellipse((cx - 4, cy - 4, cx + 4, cy + 4), fill=accent)

    elif snapshot.layer == "quad" and snapshot.quad_box is not None:
        qb = snapshot.quad_box
        x0 = max(0, qb.left - mon.left)
        y0 = max(0, qb.top - mon.top)
        x1 = min(mw, qb.right - mon.left)
        y1 = min(mh, qb.bottom - mon.top)
        dim = (16, 18, 22, 46)
        if y0 > 0:
            draw.rectangle((0, 0, mw, y0), fill=dim)
        if y1 < mh:
            draw.rectangle((0, y1, mw, mh), fill=dim)
        if x0 > 0 and y1 > y0:
            draw.rectangle((0, y0, x0, y1), fill=dim)
        if x1 < mw and y1 > y0:
            draw.rectangle((x1, y0, mw, y1), fill=dim)
        if x1 > x0 and y1 > y0:
            draw.rectangle((x0, y0, x1 - 1, y1 - 1), outline=accent, width=2)
            mx = (x0 + x1) // 2
            my = (y0 + y1) // 2
            # Crosshair split lines
            draw.line((mx, y0, mx, y1), fill=(255, 106, 19, 150), width=1)
            draw.line((x0, my, x1, my), fill=(255, 106, 19, 150), width=1)
            # Subtle dashed quarter guides when box is large enough
            if (x1 - x0) >= 80 and (y1 - y0) >= 80:
                q1x = x0 + (x1 - x0) // 4
                q3x = x0 + ((x1 - x0) * 3) // 4
                q1y = y0 + (y1 - y0) // 4
                q3y = y0 + ((y1 - y0) * 3) // 4
                guide = (255, 106, 19, 70)
                for yy in range(y0, y1, 14):
                    draw.line((q1x, yy, q1x, min(y1, yy + 6)), fill=guide, width=1)
                    draw.line((q3x, yy, q3x, min(y1, yy + 6)), fill=guide, width=1)
                for xx in range(x0, x1, 14):
                    draw.line((xx, q1y, min(x1, xx + 6), q1y), fill=guide, width=1)
                    draw.line((xx, q3y, min(x1, xx + 6), q3y), fill=guide, width=1)
            # Center reticle dot
            draw.ellipse((mx - 5, my - 5, mx + 5, my + 5), fill=accent, outline=(255, 255, 255, 220), width=1)

    _draw_pill(draw, mw // 2, mh - 40, text, accent, max_width=min(max(360, mw - 64), 860))
    return mon, img


def _rgba_to_premultiplied_bgra(img: Image.Image) -> bytes:
    rgba = np.asarray(img.convert("RGBA"), dtype=np.uint8)
    bgra = np.empty_like(rgba)
    alpha = rgba[..., 3:4].astype(np.uint16)
    bgra[..., 0] = (rgba[..., 2:3].astype(np.uint16) * alpha // 255).astype(np.uint8)[..., 0]
    bgra[..., 1] = (rgba[..., 1:2].astype(np.uint16) * alpha // 255).astype(np.uint8)[..., 0]
    bgra[..., 2] = (rgba[..., 0:1].astype(np.uint16) * alpha // 255).astype(np.uint8)[..., 0]
    bgra[..., 3] = rgba[..., 3]
    return bgra.tobytes()


class _NoopOverlay:
    """Headless overlay storing the latest snapshot (tests and non-GUI environments)."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self.last_snapshot: OverlaySnapshot = OverlaySnapshot(active=False)
        self.update_count: int = 0

    def update(self, snapshot: OverlaySnapshot) -> None:
        with self._lock:
            self.last_snapshot = snapshot
            self.update_count += 1

    def hide(self) -> None:
        with self._lock:
            self.last_snapshot = OverlaySnapshot(active=False)
            self.update_count += 1

    def stop(self) -> None:
        self.hide()


_WM_DESTROY = 0x0002
_WM_CLOSE = 0x0010
_WM_APP_UPDATE = 0x8001

_WS_POPUP = 0x80000000
_WS_EX_TOPMOST = 0x00000008
_WS_EX_TRANSPARENT = 0x00000020
_WS_EX_TOOLWINDOW = 0x00000080
_WS_EX_LAYERED = 0x00080000
_WS_EX_NOACTIVATE = 0x08000000

_SW_HIDE = 0
_SW_SHOWNOACTIVATE = 4
_ULW_ALPHA = 0x00000002
_AC_SRC_OVER = 0x00
_AC_SRC_ALPHA = 0x01
_DIB_RGB_COLORS = 0
_BI_RGB = 0
_DPI_PMV2 = c_void_p(-4)


class _Win32LayeredOverlay:
    """Click-through per-pixel-alpha Win32 layered window running on its own thread."""

    def __init__(self, logger: Optional[logging.Logger] = None) -> None:
        self.logger = logger or logging.getLogger("misay.airmouse.overlay")
        self._lock = threading.Lock()
        self._pending: Optional[OverlaySnapshot] = None
        self._hwnd: Optional[int] = None
        self._started = False
        self._stopping = False
        self._ready = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self._wndproc_ref = None
        self._cls_name = OVERLAY_WINDOW_CLASS

    def _ensure_started(self) -> bool:
        with self._lock:
            if self._started:
                return self._hwnd is not None
            if self._stopping:
                return False
            self._started = True
            self._ready.clear()
        t = threading.Thread(
            target=self._run_loop, name="misay-airmouse-overlay", daemon=True
        )
        self._thread = t
        t.start()
        self._ready.wait(timeout=2.0)
        return self._hwnd is not None

    def update(self, snapshot: OverlaySnapshot) -> None:
        if not snapshot.active:
            self.hide()
            return
        if not self._ensure_started():
            return
        with self._lock:
            self._pending = snapshot
            hwnd = self._hwnd
        if hwnd:
            try:
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostMessageW.restype = c_int
                u32.PostMessageW.argtypes = [c_void_p, c_uint32, c_size_t, c_ssize_t]
                u32.PostMessageW(c_void_p(hwnd), _WM_APP_UPDATE, 0, 0)
            except Exception as exc:
                self.logger.debug("Overlay PostMessage update failed: %r", exc)

    def hide(self) -> None:
        with self._lock:
            self._pending = OverlaySnapshot(active=False)
            hwnd = self._hwnd
        if hwnd:
            try:
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostMessageW.restype = c_int
                u32.PostMessageW.argtypes = [c_void_p, c_uint32, c_size_t, c_ssize_t]
                u32.PostMessageW(c_void_p(hwnd), _WM_APP_UPDATE, 0, 0)
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            self._stopping = True
            hwnd = self._hwnd
            t = self._thread
        if hwnd:
            try:
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostMessageW.restype = c_int
                u32.PostMessageW.argtypes = [c_void_p, c_uint32, c_size_t, c_ssize_t]
                u32.PostMessageW(c_void_p(hwnd), _WM_CLOSE, 0, 0)
            except Exception:
                pass
        if t is not None and t is not threading.current_thread():
            t.join(timeout=2.0)
        with self._lock:
            self._started = False
            self._hwnd = None
            self._thread = None

    def _run_loop(self) -> None:
        LRESULT = c_ssize_t
        WPARAM = c_size_t
        LPARAM = c_ssize_t

        class _POINT(Structure):
            _fields_ = [("x", c_int32), ("y", c_int32)]

        class _SIZE(Structure):
            _fields_ = [("cx", c_int32), ("cy", c_int32)]

        class _BLENDFUNCTION(Structure):
            _fields_ = [
                ("BlendOp", c_uint8),
                ("BlendFlags", c_uint8),
                ("SourceConstantAlpha", c_uint8),
                ("AlphaFormat", c_uint8),
            ]

        class _BITMAPINFOHEADER(Structure):
            _fields_ = [
                ("biSize", c_uint32),
                ("biWidth", c_int32),
                ("biHeight", c_int32),
                ("biPlanes", c_uint16),
                ("biBitCount", c_uint16),
                ("biCompression", c_uint32),
                ("biSizeImage", c_uint32),
                ("biXPelsPerMeter", c_int32),
                ("biYPelsPerMeter", c_int32),
                ("biClrUsed", c_uint32),
                ("biClrImportant", c_uint32),
            ]

        class _BITMAPINFO(Structure):
            _fields_ = [("bmiHeader", _BITMAPINFOHEADER), ("bmiColors", c_uint32 * 1)]

        class _MSG(Structure):
            _fields_ = [
                ("hwnd", c_void_p),
                ("message", c_uint32),
                ("wParam", WPARAM),
                ("lParam", LPARAM),
                ("time", c_uint32),
                ("pt", _POINT),
            ]

        WNDPROC = ctypes.WINFUNCTYPE(LRESULT, c_void_p, c_uint32, WPARAM, LPARAM)

        class _WNDCLASSEXW(Structure):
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
        g32 = ctypes.WinDLL("gdi32", use_last_error=True)
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)

        if hasattr(u32, "SetThreadDpiAwarenessContext"):
            u32.SetThreadDpiAwarenessContext.restype = c_void_p
            u32.SetThreadDpiAwarenessContext.argtypes = [c_void_p]
            try:
                u32.SetThreadDpiAwarenessContext(_DPI_PMV2)
            except Exception:
                pass

        k32.GetModuleHandleW.restype = c_void_p
        k32.GetModuleHandleW.argtypes = [c_wchar_p]
        u32.DefWindowProcW.restype = LRESULT
        u32.DefWindowProcW.argtypes = [c_void_p, c_uint32, WPARAM, LPARAM]
        u32.RegisterClassExW.restype = c_uint16
        u32.RegisterClassExW.argtypes = [POINTER(_WNDCLASSEXW)]
        u32.UnregisterClassW.restype = c_int
        u32.UnregisterClassW.argtypes = [c_wchar_p, c_void_p]
        u32.CreateWindowExW.restype = c_void_p
        u32.CreateWindowExW.argtypes = [
            c_uint32, c_wchar_p, c_wchar_p, c_uint32,
            c_int, c_int, c_int, c_int,
            c_void_p, c_void_p, c_void_p, c_void_p,
        ]
        u32.DestroyWindow.restype = c_int
        u32.DestroyWindow.argtypes = [c_void_p]
        u32.ShowWindow.restype = c_int
        u32.ShowWindow.argtypes = [c_void_p, c_int]
        u32.GetDC.restype = c_void_p
        u32.GetDC.argtypes = [c_void_p]
        u32.ReleaseDC.restype = c_int
        u32.ReleaseDC.argtypes = [c_void_p, c_void_p]
        u32.UpdateLayeredWindow.restype = c_int
        u32.UpdateLayeredWindow.argtypes = [
            c_void_p, c_void_p, POINTER(_POINT), POINTER(_SIZE),
            c_void_p, POINTER(_POINT), c_uint32, POINTER(_BLENDFUNCTION), c_uint32,
        ]
        u32.GetMessageW.restype = c_int
        u32.GetMessageW.argtypes = [POINTER(_MSG), c_void_p, c_uint32, c_uint32]
        u32.TranslateMessage.restype = c_int
        u32.TranslateMessage.argtypes = [POINTER(_MSG)]
        u32.DispatchMessageW.restype = LRESULT
        u32.DispatchMessageW.argtypes = [POINTER(_MSG)]
        u32.PostQuitMessage.restype = None
        u32.PostQuitMessage.argtypes = [c_int]

        g32.CreateCompatibleDC.restype = c_void_p
        g32.CreateCompatibleDC.argtypes = [c_void_p]
        g32.DeleteDC.restype = c_int
        g32.DeleteDC.argtypes = [c_void_p]
        g32.CreateDIBSection.restype = c_void_p
        g32.CreateDIBSection.argtypes = [c_void_p, POINTER(_BITMAPINFO), c_uint32, POINTER(c_void_p), c_void_p, c_uint32]
        g32.SelectObject.restype = c_void_p
        g32.SelectObject.argtypes = [c_void_p, c_void_p]
        g32.DeleteObject.restype = c_int
        g32.DeleteObject.argtypes = [c_void_p]

        def _paint_snapshot(hwnd_ptr: c_void_p, snap: OverlaySnapshot) -> None:
            if not snap.active:
                u32.ShowWindow(hwnd_ptr, _SW_HIDE)
                return
            dest_rect, img = render_overlay_image(snap)
            w, h = img.size
            if w <= 0 or h <= 0:
                return
            bgra_bytes = _rgba_to_premultiplied_bgra(img)

            screen_dc = u32.GetDC(None)
            if not screen_dc:
                return
            mem_dc = None
            hbmp = None
            old_obj = None
            try:
                mem_dc = g32.CreateCompatibleDC(screen_dc)
                if not mem_dc:
                    return
                bmi = _BITMAPINFO()
                bmi.bmiHeader.biSize = sizeof(_BITMAPINFOHEADER)
                bmi.bmiHeader.biWidth = w
                bmi.bmiHeader.biHeight = -h  # top-down DIB
                bmi.bmiHeader.biPlanes = 1
                bmi.bmiHeader.biBitCount = 32
                bmi.bmiHeader.biCompression = _BI_RGB
                bits_ptr = c_void_p()
                hbmp = g32.CreateDIBSection(
                    screen_dc, byref(bmi), _DIB_RGB_COLORS, byref(bits_ptr), None, 0
                )
                if not hbmp or not bits_ptr.value:
                    return
                ctypes.memmove(bits_ptr.value, bgra_bytes, len(bgra_bytes))
                old_obj = g32.SelectObject(mem_dc, hbmp)

                pt_dst = _POINT(int(dest_rect.left), int(dest_rect.top))
                sz = _SIZE(int(w), int(h))
                pt_src = _POINT(0, 0)
                blend = _BLENDFUNCTION(_AC_SRC_OVER, 0, 255, _AC_SRC_ALPHA)
                u32.UpdateLayeredWindow(
                    hwnd_ptr, screen_dc, byref(pt_dst), byref(sz),
                    mem_dc, byref(pt_src), 0, byref(blend), _ULW_ALPHA,
                )
                u32.ShowWindow(hwnd_ptr, _SW_SHOWNOACTIVATE)
            finally:
                if mem_dc and old_obj:
                    try:
                        g32.SelectObject(mem_dc, old_obj)
                    except Exception:
                        pass
                if hbmp:
                    try:
                        g32.DeleteObject(hbmp)
                    except Exception:
                        pass
                if mem_dc:
                    try:
                        g32.DeleteDC(mem_dc)
                    except Exception:
                        pass
                try:
                    u32.ReleaseDC(None, screen_dc)
                except Exception:
                    pass

        def _wndproc(hwnd_ptr, msg, wparam, lparam):
            try:
                if msg == _WM_APP_UPDATE:
                    with self._lock:
                        snap = self._pending
                        self._pending = None
                    if snap is not None:
                        _paint_snapshot(hwnd_ptr, snap)
                    return 0
                if msg == _WM_CLOSE:
                    u32.DestroyWindow(hwnd_ptr)
                    return 0
                if msg == _WM_DESTROY:
                    u32.PostQuitMessage(0)
                    return 0
            except Exception as exc:
                self.logger.warning("Overlay wndproc err msg=0x%X: %r", msg, exc)
            return u32.DefWindowProcW(hwnd_ptr, msg, wparam, lparam)

        self._wndproc_ref = WNDPROC(_wndproc)
        hinst = k32.GetModuleHandleW(None)
        wc = _WNDCLASSEXW()
        wc.cbSize = sizeof(_WNDCLASSEXW)
        wc.lpfnWndProc = self._wndproc_ref
        wc.hInstance = hinst
        wc.lpszClassName = self._cls_name

        u32.RegisterClassExW(byref(wc))
        ex_style = (
            _WS_EX_LAYERED
            | _WS_EX_TRANSPARENT
            | _WS_EX_TOPMOST
            | _WS_EX_NOACTIVATE
            | _WS_EX_TOOLWINDOW
        )
        hwnd = u32.CreateWindowExW(
            ex_style, self._cls_name, "MisayAirMouseOverlay", _WS_POPUP,
            0, 0, 1, 1, None, None, hinst, None,
        )
        if not hwnd:
            self.logger.warning("Failed creating Win32 overlay window err=%d", ctypes.get_last_error())
            self._ready.set()
            try:
                u32.UnregisterClassW(self._cls_name, hinst)
            except Exception:
                pass
            return

        with self._lock:
            self._hwnd = int(hwnd)
        self._ready.set()

        # Paint any snapshot that arrived before hwnd creation completed
        with self._lock:
            init_snap = self._pending
            self._pending = None
        if init_snap is not None:
            try:
                _paint_snapshot(hwnd, init_snap)
            except Exception as exc:
                self.logger.warning("Overlay initial paint failed: %r", exc)

        msg = _MSG()
        while u32.GetMessageW(byref(msg), None, 0, 0) > 0:
            u32.TranslateMessage(byref(msg))
            u32.DispatchMessageW(byref(msg))

        with self._lock:
            self._hwnd = None
        try:
            u32.UnregisterClassW(self._cls_name, hinst)
        except Exception:
            pass


def create_air_mouse_overlay(
    logger: Optional[logging.Logger] = None, force_noop: bool = False
):
    """Create platform overlay backend (Win32 layered HUD, safe noop elsewhere)."""
    if force_noop:
        return _NoopOverlay()
    if sys.platform == "win32":
        return _Win32LayeredOverlay(logger=logger)
    return _NoopOverlay()
