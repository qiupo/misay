"""3-layer fusion Semantic Air-Mouse controller for Xiaomi 4S remote.

Layers:
1. semantic: UIA / AX interactive control discovery with magnetic directional snapping.
2. quad:     Recursive 4-quadrant / half-plane bisection warp for canvas/games/blind spots.
3. glide:    Precision tap nudge + smooth quadratic acceleration cursor glide.
"""

from __future__ import annotations

import logging
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Sequence, Tuple

from misay.air_mouse_overlay import OverlaySnapshot, _NoopOverlay
from misay.window_focus import (
    UIA_ButtonControlTypeId,
    UIA_CheckBoxControlTypeId,
    UIA_ComboBoxControlTypeId,
    UIA_DataItemControlTypeId,
    UIA_EditControlTypeId,
    UIA_HyperlinkControlTypeId,
    UIA_ListItemControlTypeId,
    UIA_MenuItemControlTypeId,
    UIA_RadioButtonControlTypeId,
    UIA_SliderControlTypeId,
    UIA_SplitButtonControlTypeId,
    UIA_TabItemControlTypeId,
    UIA_TreeItemControlTypeId,
    InteractiveElement,
    Rect,
)

AIR_MOUSE_LAYERS: Tuple[str, ...] = ("semantic", "quad", "glide")

AIR_MOUSE_LAYER_META: Dict[str, Dict[str, str]] = {
    "semantic": {
        "label": "语义磁吸",
        "short_label": "磁吸",
        "desc": "扫描当前窗口的按钮、链接、输入框和标签页，按方向键直接瞬移到目标中心",
    },
    "quad": {
        "label": "四象限二分",
        "short_label": "二分",
        "desc": "屏幕十字框每次缩小一半，4～5 次方向键即可命中 4K 屏任意像素（适合游戏/画布）",
    },
    "glide": {
        "label": "惯性微调",
        "short_label": "微调",
        "desc": "短按精调像素，长按按加速度曲线平滑滑屏，配合 OK 长按稳稳拖拽",
    },
}

DEFAULT_AIR_MOUSE: Dict[str, Any] = {
    "default_layer": "semantic",
    "glide_speed": 1.0,
    "nudge_px": 12,
    "scroll_step": 3,
    "show_overlay": True,
    "auto_exit_seconds": 120,
    "back_exits": True,
}


def _clamp_num(val: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(val, bool):
        return default
    try:
        n = float(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, n))


def sanitize_air_mouse(raw: Any) -> Dict[str, Any]:
    """Validate and clamp air_mouse configuration dict."""
    out = dict(DEFAULT_AIR_MOUSE)
    if not isinstance(raw, dict):
        return out
    layer = str(raw.get("default_layer") or out["default_layer"]).strip().lower()
    if layer in AIR_MOUSE_LAYERS:
        out["default_layer"] = layer
    if "glide_speed" in raw:
        out["glide_speed"] = round(_clamp_num(raw["glide_speed"], out["glide_speed"], 0.5, 2.0), 2)
    if "nudge_px" in raw:
        out["nudge_px"] = int(round(_clamp_num(raw["nudge_px"], out["nudge_px"], 4, 32)))
    if "scroll_step" in raw:
        out["scroll_step"] = int(round(_clamp_num(raw["scroll_step"], out["scroll_step"], 1, 6)))
    if "show_overlay" in raw:
        out["show_overlay"] = bool(raw["show_overlay"])
    if "auto_exit_seconds" in raw:
        out["auto_exit_seconds"] = int(round(_clamp_num(raw["auto_exit_seconds"], out["auto_exit_seconds"], 0, 600)))
    if "back_exits" in raw:
        out["back_exits"] = bool(raw["back_exits"])
    return out


_CONTROL_PRIORITY: Dict[int, int] = {
    UIA_ButtonControlTypeId: 3,
    UIA_HyperlinkControlTypeId: 3,
    UIA_EditControlTypeId: 3,
    UIA_TabItemControlTypeId: 3,
    UIA_MenuItemControlTypeId: 3,
    UIA_SplitButtonControlTypeId: 3,
    UIA_ComboBoxControlTypeId: 2,
    UIA_CheckBoxControlTypeId: 2,
    UIA_RadioButtonControlTypeId: 2,
    UIA_SliderControlTypeId: 2,
    UIA_TreeItemControlTypeId: 2,
    UIA_ListItemControlTypeId: 1,
    UIA_DataItemControlTypeId: 1,
}


def filter_and_dedup_targets(
    elements: Sequence[InteractiveElement],
    window_rect: Rect,
    *,
    max_targets: int = 160,
) -> List[InteractiveElement]:
    """Clip interactive controls to window_rect, drop tiny/huge wrappers, and dedup centers."""
    if window_rect.width <= 0 or window_rect.height <= 0:
        return []
    win_area = float(window_rect.width * window_rect.height)
    candidates: List[InteractiveElement] = []
    for el in elements:
        l = max(window_rect.left, el.rect.left)
        t = max(window_rect.top, el.rect.top)
        r = min(window_rect.right, el.rect.right)
        b = min(window_rect.bottom, el.rect.bottom)
        w = r - l
        h = b - t
        if w < 8 or h < 8:
            continue
        if (w * h) > (win_area * 0.85):
            continue
        candidates.append(
            InteractiveElement(
                control_type=el.control_type,
                name=el.name,
                rect=Rect(l, t, r, b),
                control_kind=el.control_kind,
            )
        )

    # Prefer higher-priority controls, then smaller bounding boxes
    candidates.sort(
        key=lambda e: (-_CONTROL_PRIORITY.get(e.control_type, 0), e.rect.width * e.rect.height)
    )
    kept: List[InteractiveElement] = []
    for cand in candidates:
        cx, cy = cand.rect.center
        duplicate = False
        for ex in kept:
            ex_x, ex_y = ex.rect.center
            if abs(cx - ex_x) <= 14 and abs(cy - ex_y) <= 14:
                duplicate = True
                break
        if not duplicate:
            kept.append(cand)
            if len(kept) >= max_targets:
                break
    return kept


def pick_directional_target(
    origin: Tuple[int, int],
    direction: str,
    targets: Sequence[InteractiveElement],
    current_rect: Optional[Rect] = None,
) -> Optional[InteractiveElement]:
    """Pick the best magnetic target in the given direction ('up'|'down'|'left'|'right')."""
    if not targets:
        return None
    ox, oy = int(origin[0]), int(origin[1])
    dir_key = direction.lower()

    best_cone: Optional[Tuple[float, InteractiveElement]] = None
    best_fallback: Optional[Tuple[float, InteractiveElement]] = None

    for el in targets:
        if current_rect is not None and el.rect == current_rect:
            continue
        tx, ty = el.rect.center
        if abs(tx - ox) <= 8 and abs(ty - oy) <= 8:
            continue

        if dir_key == "right":
            primary = tx - ox
            cross = abs(ty - oy)
            band = (
                (el.rect.top < current_rect.bottom and el.rect.bottom > current_rect.top)
                if current_rect is not None
                else (cross <= 16)
            )
        elif dir_key == "left":
            primary = ox - tx
            cross = abs(ty - oy)
            band = (
                (el.rect.top < current_rect.bottom and el.rect.bottom > current_rect.top)
                if current_rect is not None
                else (cross <= 16)
            )
        elif dir_key == "down":
            primary = ty - oy
            cross = abs(tx - ox)
            band = (
                (el.rect.left < current_rect.right and el.rect.right > current_rect.left)
                if current_rect is not None
                else (cross <= 16)
            )
        elif dir_key == "up":
            primary = oy - ty
            cross = abs(tx - ox)
            band = (
                (el.rect.left < current_rect.right and el.rect.right > current_rect.left)
                if current_rect is not None
                else (cross <= 16)
            )
        else:
            return None

        if primary <= 6:
            continue

        if band or cross <= (primary * 1.35 + 24.0):
            weight = 0.95 if band else 2.2
            score = primary + weight * cross
            if best_cone is None or score < best_cone[0]:
                best_cone = (score, el)

        fb_score = primary + 2.8 * cross
        if best_fallback is None or fb_score < best_fallback[0]:
            best_fallback = (fb_score, el)

    if best_cone is not None:
        return best_cone[1]
    if best_fallback is not None:
        return best_fallback[1]
    return None


def bisect_rect(
    box: Rect,
    direction: str,
    min_size: int = 12,
    clamp_rect: Optional[Rect] = None,
) -> Rect:
    """Halve box toward direction; once axis span would drop below min_size, shift cleanly."""
    l, t, r, b = box.left, box.top, box.right, box.bottom
    w = max(1, r - l)
    h = max(1, b - t)
    d = direction.lower()
    step = max(4, min_size // 2)

    if d == "left":
        nw = w // 2
        if nw >= min_size:
            r = l + nw
        else:
            l -= step
            r -= step
    elif d == "right":
        nw = w - (w // 2)
        if nw >= min_size:
            l = l + (w // 2)
        else:
            l += step
            r += step
    elif d == "up":
        nh = h // 2
        if nh >= min_size:
            b = t + nh
        else:
            t -= step
            b -= step
    elif d == "down":
        nh = h - (h // 2)
        if nh >= min_size:
            t = t + (h // 2)
        else:
            t += step
            b += step

    if clamp_rect is not None and clamp_rect.width > 0 and clamp_rect.height > 0:
        cur_w = max(1, r - l)
        cur_h = max(1, b - t)
        if l < clamp_rect.left:
            l = clamp_rect.left
            r = min(clamp_rect.right, l + cur_w)
        if r > clamp_rect.right:
            r = clamp_rect.right
            l = max(clamp_rect.left, r - cur_w)
        if t < clamp_rect.top:
            t = clamp_rect.top
            b = min(clamp_rect.bottom, t + cur_h)
        if b > clamp_rect.bottom:
            b = clamp_rect.bottom
            t = max(clamp_rect.top, b - cur_h)

    return Rect(int(l), int(t), int(r), int(b))


def compute_glide_speed(held_s: float, speed_scale: float = 1.0) -> float:
    """Return cursor velocity (px/s) for glide hold duration."""
    if held_s < 0.16:
        return 0.0
    scale = max(0.3, min(3.0, float(speed_scale)))
    v_min = 140.0 * scale
    v_max = 1050.0 * scale
    if held_s >= 1.10:
        return v_max
    t = (held_s - 0.16) / (1.10 - 0.16)
    return v_min + (v_max - v_min) * (t * t)


_DIR_TOKENS: Dict[str, str] = {
    "kbd:0x52": "up",
    "kbd:0x51": "down",
    "kbd:0x50": "left",
    "kbd:0x4F": "right",
}
_OK_TOKENS = {"kbd:0x28"}
_MENU_TOKENS = {"kbd:0x65"}
_HOME_TOKENS = {"kbd:0x4A", "cc:0x0223"}
_BACK_TOKENS = {"kbd:0xF1", "cc:0x0224"}
_SCROLL_UP_TOKENS = {"kbd:0x80", "cc:0x00E9"}
_SCROLL_DOWN_TOKENS = {"kbd:0x81", "cc:0x00EA"}

_DIR_VECTORS: Dict[str, Tuple[int, int]] = {
    "up": (0, -1),
    "down": (0, 1),
    "left": (-1, 0),
    "right": (1, 0),
}


class SemanticAirMouseController:
    """Coordinates 3-layer Semantic Air-Mouse state, input hooks, timers, and overlay."""

    def __init__(
        self,
        *,
        config: Optional[Dict[str, Any]] = None,
        focus_helper: Any = None,
        mouse_driver: Any = None,
        overlay: Any = None,
        on_state_change: Optional[Callable[[Dict[str, Any]], None]] = None,
        logger: Optional[logging.Logger] = None,
        long_press_s: float = 0.45,
        semantic_cache_ttl_s: float = 1.5,
        time_fn: Callable[[], float] = time.monotonic,
    ) -> None:
        self.logger = logger or logging.getLogger("misay.airmouse")
        self._cfg: Dict[str, Any] = sanitize_air_mouse(config)
        self._focus_helper = focus_helper
        self._mouse = mouse_driver
        self._overlay = overlay if overlay is not None else _NoopOverlay()
        self.on_state_change = on_state_change
        self._long_press_s = float(long_press_s)
        self._semantic_cache_ttl_s = float(semantic_cache_ttl_s)
        self._time = time_fn

        self._lock = threading.RLock()
        self._active: bool = False
        self._layer: str = str(self._cfg["default_layer"])
        self._dragging: bool = False
        self._monitor_rect: Rect = Rect(0, 0, 1920, 1080)
        self._target_rect: Optional[Rect] = None
        self._target_name: str = ""
        self._hint: str = ""

        # Semantic cache
        self._cached_hwnd: int = 0
        self._cached_win_rect: Rect = Rect(0, 0, 0, 0)
        self._cached_targets: List[InteractiveElement] = []
        self._cached_at: float = 0.0

        # Quad state
        self._quad_box: Optional[Rect] = None
        self._quad_history: List[Rect] = []
        self._quad_needs_reset: bool = False

        # Hold timers & repeat threads
        self._hold_timers: Dict[str, threading.Timer] = {}
        self._hold_fired: set[str] = set()
        self._repeat_stops: Dict[str, threading.Event] = {}

        # Glide worker state
        self._glide_dirs: Dict[str, str] = {}  # token -> direction
        self._glide_started_at: float = 0.0
        self._glide_stop: Optional[threading.Event] = None
        self._glide_thread: Optional[threading.Thread] = None

        # Idle auto-exit watchdog
        self._idle_timer: Optional[threading.Timer] = None
        self._last_activity: float = 0.0

    @property
    def active(self) -> bool:
        with self._lock:
            return self._active

    @property
    def layer(self) -> str:
        with self._lock:
            return self._layer

    @property
    def dragging(self) -> bool:
        with self._lock:
            return self._dragging

    def configure(self, cfg: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        with self._lock:
            self._cfg = sanitize_air_mouse(cfg)
            if not self._active:
                self._layer = str(self._cfg["default_layer"])
            show = bool(self._cfg["show_overlay"])
            active = self._active
        if active:
            if show:
                self._push_overlay()
            else:
                self._overlay.hide()
            self._arm_idle_timer()
        return self.get_state_snapshot()

    def get_config(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._cfg)

    def get_state_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "layer": self._layer,
                "dragging": self._dragging,
                "target_name": self._target_name,
                "target_count": len(self._cached_targets),
                "quad_depth": len(self._quad_history),
                "hint": self._hint,
            }

    def _emit_state(self) -> None:
        cb = self.on_state_change
        if cb is not None:
            try:
                cb(self.get_state_snapshot())
            except Exception:
                pass

    def _get_cursor_and_monitor(self) -> Tuple[Tuple[int, int], Rect]:
        cx, cy = (0, 0)
        mon = Rect(0, 0, 1920, 1080)
        if self._mouse is not None:
            try:
                cx, cy = self._mouse.get_cursor_pos()
                mon = self._mouse.get_active_monitor_rect(cx, cy)
            except Exception:
                pass
        return (int(cx), int(cy)), mon

    def _push_overlay(self) -> None:
        with self._lock:
            if not self._active or not self._cfg.get("show_overlay", True):
                hide = True
                snap = OverlaySnapshot(active=False)
            else:
                hide = False
                cx, cy = self._mouse.get_cursor_pos() if self._mouse is not None else (0, 0)
                snap = OverlaySnapshot(
                    active=True,
                    layer=self._layer,
                    dragging=self._dragging,
                    monitor_rect=self._monitor_rect,
                    target_rect=self._target_rect,
                    target_name=self._target_name,
                    candidates=tuple(el.rect for el in self._cached_targets[:80]),
                    quad_box=self._quad_box,
                    cursor_pos=(int(cx), int(cy)),
                    hint=self._hint,
                    target_count=len(self._cached_targets),
                )
        try:
            if hide:
                self._overlay.hide()
            else:
                self._overlay.update(snap)
        except Exception as exc:
            self.logger.debug("Overlay push failed: %r", exc)

    def _arm_idle_timer(self) -> None:
        with self._lock:
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            timeout_s = int(self._cfg.get("auto_exit_seconds", 120))
            if not self._active or timeout_s <= 0:
                return
            self._last_activity = self._time()

            def _check() -> None:
                with self._lock:
                    if not self._active:
                        return
                    if self._dragging:
                        pass
                    elapsed = self._time() - self._last_activity
                    if elapsed >= timeout_s and not self._dragging:
                        should_exit = True
                    else:
                        should_exit = False
                if should_exit:
                    self.logger.info("Air-mouse idle timeout (%.0fs); exiting", timeout_s)
                    self.exit()
                else:
                    self._arm_idle_timer()

            t = threading.Timer(float(timeout_s), _check)
            t.daemon = True
            self._idle_timer = t
            t.start()

    def _touch_activity(self) -> None:
        with self._lock:
            self._last_activity = self._time()

    def _invalidate_semantic_cache(self) -> None:
        with self._lock:
            self._cached_at = 0.0

    def scan_current_targets(self, *, force: bool = True) -> Dict[str, Any]:
        """Scan interactive UI elements in the foreground window (updates semantic cache)."""
        hwnd = 0
        win_rect = Rect(0, 0, 0, 0)
        targets: List[InteractiveElement] = []
        if self._focus_helper is not None and hasattr(self._focus_helper, "scan_interactive_elements"):
            try:
                cur_hwnd = int(self._focus_helper.get_foreground_hwnd() or 0)
                with self._lock:
                    cache_ok = (
                        not force
                        and self._cached_at > 0
                        and cur_hwnd == self._cached_hwnd
                        and (self._time() - self._cached_at) < self._semantic_cache_ttl_s
                    )
                    if cache_ok:
                        hwnd = self._cached_hwnd
                        win_rect = self._cached_win_rect
                        targets = list(self._cached_targets)
                if not cache_ok:
                    hwnd, win_rect, raw_elems = self._focus_helper.scan_interactive_elements(
                        cur_hwnd, allow_wake=True, max_elements=180
                    )
                    targets = filter_and_dedup_targets(raw_elems, win_rect, max_targets=160)
                    with self._lock:
                        self._cached_hwnd = hwnd
                        self._cached_win_rect = win_rect
                        self._cached_targets = list(targets)
                        self._cached_at = self._time()
            except Exception as exc:
                self.logger.debug("Semantic scan failed: %r", exc)
        return {
            "hwnd": hwnd,
            "window_rect": [win_rect.left, win_rect.top, win_rect.right, win_rect.bottom],
            "count": len(targets),
            "targets": [
                {
                    "name": el.name,
                    "control_type": el.control_type,
                    "control_kind": el.control_kind,
                    "rect": [el.rect.left, el.rect.top, el.rect.right, el.rect.bottom],
                }
                for el in targets[:40]
            ],
        }

    def handle_action(self, action: str) -> bool:
        act = str(action or "").strip().lower()
        if act == "toggle":
            if self.active:
                self.exit()
            else:
                self.enter()
            return True
        if act in AIR_MOUSE_LAYERS:
            if self.active:
                self.set_layer(act)
            else:
                self.enter(layer=act)
            return True
        if act == "cycle_layer":
            if self.active:
                self.cycle_layer()
            else:
                self.enter()
            return True
        return False

    def enter(self, layer: Optional[str] = None) -> Dict[str, Any]:
        target_layer = (
            layer.lower()
            if isinstance(layer, str) and layer.lower() in AIR_MOUSE_LAYERS
            else str(self._cfg.get("default_layer", "semantic"))
        )
        _, mon = self._get_cursor_and_monitor()
        with self._lock:
            self._cancel_controls_locked()
            self._active = True
            self._layer = target_layer
            self._monitor_rect = mon
            self._target_rect = None
            self._target_name = ""
            self._hint = ""
            self._quad_box = mon
            self._quad_history.clear()
            self._quad_needs_reset = False
            self._cached_at = 0.0
        self.logger.info("Air-mouse entered layer=%s mon=%s", target_layer, mon)
        if target_layer == "semantic":
            info = self.scan_current_targets(force=True)
            with self._lock:
                if info["count"] == 0:
                    self._hint = "无语义控件，按主页键切四象限"
        elif target_layer == "quad" and self._mouse is not None:
            cx, cy = mon.center
            self._mouse.mouse_move_abs(cx, cy, dragging=False)
        self._arm_idle_timer()
        self._push_overlay()
        self._emit_state()
        return self.get_state_snapshot()

    def exit(self) -> Dict[str, Any]:
        need_drop = False
        with self._lock:
            was_active = self._active
            if self._dragging:
                need_drop = True
                self._dragging = False
            self._cancel_controls_locked()
            if self._idle_timer is not None:
                self._idle_timer.cancel()
                self._idle_timer = None
            self._active = False
            self._target_rect = None
            self._target_name = ""
            self._hint = ""
            self._quad_box = None
            self._quad_history.clear()
            self._quad_needs_reset = False
        if need_drop and self._mouse is not None:
            try:
                self._mouse.mouse_button("left", True)
            except Exception:
                pass
        try:
            self._overlay.hide()
        except Exception:
            pass
        if was_active:
            self.logger.info("Air-mouse exited")
            self._emit_state()
        return self.get_state_snapshot()

    def set_layer(self, layer: str) -> Dict[str, Any]:
        target_layer = str(layer or "").strip().lower()
        if target_layer not in AIR_MOUSE_LAYERS:
            return self.get_state_snapshot()
        if not self.active:
            return self.enter(layer=target_layer)
        _, mon = self._get_cursor_and_monitor()
        with self._lock:
            self._stop_repeats_locked()
            self._stop_glide_locked()
            self._layer = target_layer
            self._monitor_rect = mon
            self._target_rect = None
            self._target_name = ""
            self._hint = ""
            self._quad_box = mon
            self._quad_history.clear()
            self._quad_needs_reset = False
        self._touch_activity()
        if target_layer == "semantic":
            info = self.scan_current_targets(force=True)
            with self._lock:
                if info["count"] == 0:
                    self._hint = "无语义控件，按主页键切四象限"
        elif target_layer == "quad" and self._mouse is not None:
            cx, cy = mon.center
            self._mouse.mouse_move_abs(cx, cy, dragging=self.dragging)
        self.logger.info("Air-mouse switched layer -> %s", target_layer)
        self._push_overlay()
        self._emit_state()
        return self.get_state_snapshot()

    def cycle_layer(self) -> Dict[str, Any]:
        with self._lock:
            cur = self._layer
        idx = AIR_MOUSE_LAYERS.index(cur) if cur in AIR_MOUSE_LAYERS else 0
        nxt = AIR_MOUSE_LAYERS[(idx + 1) % len(AIR_MOUSE_LAYERS)]
        return self.set_layer(nxt)

    def _cancel_timer_locked(self, token: str) -> None:
        t = self._hold_timers.pop(token, None)
        if t is not None:
            t.cancel()
        self._hold_fired.discard(token)

    def _stop_repeat_locked(self, token: str) -> None:
        ev = self._repeat_stops.pop(token, None)
        if ev is not None:
            ev.set()

    def _stop_repeats_locked(self) -> None:
        for ev in list(self._repeat_stops.values()):
            ev.set()
        self._repeat_stops.clear()

    def _stop_glide_locked(self) -> None:
        self._glide_dirs.clear()
        ev = self._glide_stop
        if ev is not None:
            ev.set()
        self._glide_stop = None
        self._glide_thread = None

    def _cancel_controls_locked(self) -> None:
        for t in list(self._hold_timers.values()):
            t.cancel()
        self._hold_timers.clear()
        self._hold_fired.clear()
        self._stop_repeats_locked()
        self._stop_glide_locked()

    def _arm_hold_timer(self, token: str, on_long_press: Callable[[], None]) -> None:
        with self._lock:
            self._cancel_timer_locked(token)

            def _fire() -> None:
                with self._lock:
                    if not self._active or self._hold_timers.get(token) is not timer:
                        return
                    self._hold_timers.pop(token, None)
                    self._hold_fired.add(token)
                on_long_press()

            timer = threading.Timer(self._long_press_s, _fire)
            timer.daemon = True
            self._hold_timers[token] = timer
            timer.start()

    def _start_repeat(
        self, token: str, delay_s: float, interval_s: float, step_fn: Callable[[], None]
    ) -> None:
        with self._lock:
            self._stop_repeat_locked(token)
            stop_evt = threading.Event()
            self._repeat_stops[token] = stop_evt

        def _worker() -> None:
            if stop_evt.wait(delay_s):
                return
            while not stop_evt.is_set():
                if not self.active:
                    return
                step_fn()
                if stop_evt.wait(interval_s):
                    return

        t = threading.Thread(target=_worker, name=f"misay-am-rep-{token}", daemon=True)
        t.start()

    def _start_glide_worker_locked(self) -> None:
        if self._glide_stop is not None and not self._glide_stop.is_set():
            return
        stop_evt = threading.Event()
        self._glide_stop = stop_evt
        self._glide_started_at = self._time()

        def _worker() -> None:
            last_t = self._time()
            acc_x = 0.0
            acc_y = 0.0
            while not stop_evt.wait(1.0 / 60.0):
                with self._lock:
                    if not self._active or self._layer != "glide" or not self._glide_dirs:
                        return
                    dirs = list(self._glide_dirs.values())
                    started = self._glide_started_at
                    speed_scale = float(self._cfg.get("glide_speed", 1.0))
                    is_dragging = self._dragging
                now = self._time()
                dt = max(0.0, min(0.05, now - last_t))
                last_t = now
                speed = compute_glide_speed(now - started, speed_scale)
                if speed <= 0.0:
                    continue
                vx = 0.0
                vy = 0.0
                for d in dirs:
                    dv = _DIR_VECTORS.get(d)
                    if dv:
                        vx += dv[0]
                        vy += dv[1]
                if vx == 0.0 and vy == 0.0:
                    continue
                mag = (vx * vx + vy * vy) ** 0.5
                acc_x += (vx / mag) * speed * dt
                acc_y += (vy / mag) * speed * dt
                ix = int(acc_x)
                iy = int(acc_y)
                if ix != 0 or iy != 0:
                    acc_x -= ix
                    acc_y -= iy
                    if self._mouse is not None:
                        self._mouse.mouse_move_rel(ix, iy, dragging=is_dragging)

        t = threading.Thread(target=_worker, name="misay-am-glide", daemon=True)
        self._glide_thread = t
        t.start()

    def _step_semantic(self, direction: str) -> None:
        self.scan_current_targets(force=False)
        cx, cy = self._mouse.get_cursor_pos() if self._mouse is not None else (0, 0)
        with self._lock:
            targets = list(self._cached_targets)
            cur_rect = self._target_rect
            nudge_px = int(self._cfg.get("nudge_px", 12))
            is_dragging = self._dragging
        if not targets:
            dv = _DIR_VECTORS.get(direction, (0, 0))
            step = max(24, nudge_px * 3)
            if self._mouse is not None:
                self._mouse.mouse_move_rel(dv[0] * step, dv[1] * step, dragging=is_dragging)
            with self._lock:
                self._target_rect = None
                self._target_name = ""
                self._hint = "当前窗口无语义控件，按主页键切四象限或微调"
            self._push_overlay()
            self._emit_state()
            return
        nxt = pick_directional_target((cx, cy), direction, targets, current_rect=cur_rect)
        if nxt is not None:
            tx, ty = nxt.rect.center
            if self._mouse is not None:
                self._mouse.mouse_move_abs(tx, ty, dragging=is_dragging)
            with self._lock:
                self._target_rect = nxt.rect
                self._target_name = nxt.name
                self._hint = ""
            self._push_overlay()
            self._emit_state()

    def _step_quad(self, direction: str) -> None:
        with self._lock:
            if self._quad_needs_reset or self._quad_box is None:
                self._quad_box = self._monitor_rect
                self._quad_history.clear()
                self._quad_needs_reset = False
            prev_box = self._quad_box
            new_box = bisect_rect(prev_box, direction, min_size=12, clamp_rect=self._monitor_rect)
            if new_box != prev_box:
                self._quad_history.append(prev_box)
                if len(self._quad_history) > 32:
                    self._quad_history.pop(0)
            self._quad_box = new_box
            is_dragging = self._dragging
        cx, cy = new_box.center
        if self._mouse is not None:
            self._mouse.mouse_move_abs(cx, cy, dragging=is_dragging)
        self._push_overlay()
        self._emit_state()

    def _step_glide_tap(self, direction: str) -> None:
        dv = _DIR_VECTORS.get(direction, (0, 0))
        with self._lock:
            step = int(self._cfg.get("nudge_px", 12))
            is_dragging = self._dragging
        if self._mouse is not None:
            self._mouse.mouse_move_rel(dv[0] * step, dv[1] * step, dragging=is_dragging)

    def _step_scroll(self, sign: int) -> None:
        with self._lock:
            step = int(self._cfg.get("scroll_step", 3))
        if self._mouse is not None:
            self._mouse.mouse_wheel(sign * step)
        self._invalidate_semantic_cache()

    def on_remote_button_press(self, token: str, mapped_keys: Optional[List[str]]) -> bool:
        """Intercept remote button presses while Air-Mouse is active. Returns True if consumed."""
        if not self.active:
            return False
        self._touch_activity()

        # Direct mouse:* mappings always work inside Air-Mouse (e.g. toggle off)
        if mapped_keys and len(mapped_keys) == 1:
            mk = str(mapped_keys[0]).strip().lower()
            if mk.startswith("mouse:"):
                return self.handle_action(mk.split(":", 1)[1])

        if token in _DIR_TOKENS:
            direction = _DIR_TOKENS[token]
            layer = self.layer
            if layer == "semantic":
                self._step_semantic(direction)
                self._start_repeat(token, 0.34, 0.14, lambda d=direction: self._step_semantic(d))
            elif layer == "quad":
                self._step_quad(direction)
            else:
                self._step_glide_tap(direction)
                with self._lock:
                    self._glide_dirs[token] = direction
                    if len(self._glide_dirs) == 1:
                        self._glide_started_at = self._time()
                    self._start_glide_worker_locked()
            return True

        if token in _OK_TOKENS:
            with self._lock:
                is_dragging = self._dragging
                if is_dragging:
                    self._dragging = False
                    self._cancel_timer_locked(token)
            if is_dragging:
                if self._mouse is not None:
                    self._mouse.mouse_button("left", True)
                self._invalidate_semantic_cache()
                self._push_overlay()
                self._emit_state()
                return True

            def _start_drag() -> None:
                if self._mouse is not None:
                    self._mouse.mouse_button("left", False)
                with self._lock:
                    if not self._active:
                        should_release = True
                    else:
                        self._dragging = True
                        should_release = False
                if should_release and self._mouse is not None:
                    self._mouse.mouse_button("left", True)
                    return
                self._push_overlay()
                self._emit_state()

            self._arm_hold_timer(token, _start_drag)
            return True

        if token in _MENU_TOKENS:
            self._arm_hold_timer(token, self.cycle_layer)
            return True

        if token in _SCROLL_UP_TOKENS:
            self._step_scroll(1)
            self._start_repeat(token, 0.30, 0.075, lambda: self._step_scroll(1))
            return True

        if token in _SCROLL_DOWN_TOKENS:
            self._step_scroll(-1)
            self._start_repeat(token, 0.30, 0.075, lambda: self._step_scroll(-1))
            return True

        if token in _HOME_TOKENS:
            self._arm_hold_timer(token, self.exit)
            return True

        if token in _BACK_TOKENS:
            with self._lock:
                if self._dragging:
                    self._dragging = False
                    drop = True
                else:
                    drop = False
            if drop:
                if self._mouse is not None:
                    self._mouse.mouse_button("left", True)
                self._push_overlay()
                self._emit_state()
                return True
            if self.layer == "quad":
                with self._lock:
                    prev_box = self._quad_history.pop() if self._quad_history else None
                    if prev_box is not None:
                        self._quad_box = prev_box
                        self._quad_needs_reset = False
                if prev_box is not None:
                    cx, cy = prev_box.center
                    if self._mouse is not None:
                        self._mouse.mouse_move_abs(cx, cy, dragging=False)
                    self._push_overlay()
                    self._emit_state()
                    return True
            if self._cfg.get("back_exits", True):
                self.exit()
                return True
            self._arm_hold_timer(token, self.exit)
            return True

        return False

    def on_remote_button_release(self, token: str) -> bool:
        """Handle button release while Air-Mouse owns the token. Returns True if consumed."""
        with self._lock:
            is_glide_tok = token in self._glide_dirs
            has_timer = token in self._hold_timers
            was_hold_fired = token in self._hold_fired
            has_repeat = token in self._repeat_stops
            was_active = self._active

            if not (was_active or is_glide_tok or has_timer or was_hold_fired or has_repeat):
                return False

            if has_repeat:
                self._stop_repeat_locked(token)
            if is_glide_tok:
                self._glide_dirs.pop(token, None)
                if not self._glide_dirs:
                    self._stop_glide_locked()
            if has_timer:
                t = self._hold_timers.pop(token)
                t.cancel()
            if was_hold_fired:
                self._hold_fired.discard(token)

        consumed = is_glide_tok or has_timer or was_hold_fired or has_repeat
        if not consumed or was_hold_fired or not was_active:
            return consumed

        if token in _OK_TOKENS:
            if self._mouse is not None:
                self._mouse.mouse_click("left")
            self._invalidate_semantic_cache()
            with self._lock:
                if self._layer == "quad":
                    self._quad_needs_reset = True
            self._push_overlay()
            self._emit_state()
            return True

        if token in _MENU_TOKENS:
            if self._mouse is not None:
                self._mouse.mouse_click("right")
            self._invalidate_semantic_cache()
            return True

        if token in _HOME_TOKENS:
            self.cycle_layer()
            return True

        if token in _BACK_TOKENS and not self._cfg.get("back_exits", True):
            if self._mouse is not None and hasattr(self._mouse, "tap_combo"):
                import sys

                combo = ["lcmd", "lbracket"] if sys.platform == "darwin" else ["lalt", "left"]
                self._mouse.tap_combo(combo)
            return True

        return True

    def release_all(self) -> None:
        """Guarantee mouse drag lock is dropped, timers/workers stopped, and overlay hidden."""
        self.exit()

    def stop(self) -> None:
        self.exit()
        try:
            self._overlay.stop()
        except Exception:
            pass
