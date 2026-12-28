"""Win32 SendInput keyboard/media injector and Xiaomi 4S Consumer Control decoder."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import POINTER, Structure, Union, c_int32, c_uint16, c_uint32, c_uint64, c_void_p, sizeof
from dataclasses import dataclass
from typing import Callable, Dict, List, Optional, Set, Tuple

# Exact 24-bit Consumer Control bit -> Usage mapping from Xiaomi 2717:32B8 0x2A4B Report Map (rid=0xF1).
CONSUMER_BIT_TO_USAGE: List[int] = [
    0x00B5,  # bit 0:  Scan Next Track
    0x00B6,  # bit 1:  Scan Previous Track
    0x00B7,  # bit 2:  Stop
    0x00CD,  # bit 3:  Play/Pause
    0x00E2,  # bit 4:  Mute
    0x00E5,  # bit 5:  Bass Boost
    0x00E7,  # bit 6:  Loudness
    0x00E9,  # bit 7:  Volume Increment
    0x00EA,  # bit 8:  Volume Decrement
    0x0152,  # bit 9:  Bass Increment
    0x0153,  # bit 10: Bass Decrement
    0x0154,  # bit 11: Treble Increment
    0x0155,  # bit 12: Treble Decrement
    0x0183,  # bit 13: AL Consumer Control Configuration
    0x018A,  # bit 14: AL Email Reader
    0x0192,  # bit 15: AL Calculator
    0x0194,  # bit 16: AL Local Machine Browser
    0x0221,  # bit 17: AC Search
    0x0223,  # bit 18: AC Home
    0x0224,  # bit 19: AC Back
    0x0225,  # bit 20: AC Forward
    0x0226,  # bit 21: AC Stop
    0x0227,  # bit 22: AC Refresh
    0x022A,  # bit 23: AC Bookmarks
]


def decode_consumer_report(raw: bytes) -> Set[int]:
    """Decode a 3-byte little-endian Consumer Control bitmask (rid=241) into usage IDs."""
    mask = 0
    for i, b in enumerate(raw[:3]):
        mask |= int(b) << (8 * i)
    usages: Set[int] = set()
    for bit, usage in enumerate(CONSUMER_BIT_TO_USAGE):
        if mask & (1 << bit):
            usages.add(usage)
    return usages


# Virtual-Key map
VK_MAP: Dict[str, int] = {
    "lctrl": 0xA2,
    "ctrl": 0xA2,
    "rctrl": 0xA3,
    "lalt": 0xA4,
    "alt": 0xA4,
    "ralt": 0xA5,
    "lshift": 0xA0,
    "shift": 0xA0,
    "rshift": 0xA1,
    "lwin": 0x5B,
    "win": 0x5B,
    "rwin": 0x5C,
    "up": 0x26,
    "down": 0x28,
    "left": 0x25,
    "right": 0x27,
    "home": 0x24,
    "end": 0x23,
    "pageup": 0x21,
    "pagedown": 0x22,
    "enter": 0x0D,
    "esc": 0x1B,
    "tab": 0x09,
    "space": 0x20,
    "backspace": 0x08,
    "insert": 0x2D,
    "delete": 0x2E,
    "apps": 0x5D,
    "capslock": 0x14,
    "pause": 0x13,
    "printscreen": 0x2C,
    "numlock": 0x90,
    "semicolon": 0xBA,
    "equal": 0xBB,
    "comma": 0xBC,
    "minus": 0xBD,
    "period": 0xBE,
    "slash": 0xBF,
    "grave": 0xC0,
    "lbracket": 0xDB,
    "backslash": 0xDC,
    "rbracket": 0xDD,
    "quote": 0xDE,
    "vol_mute": 0xAD,
    "vol_down": 0xAE,
    "vol_up": 0xAF,
    "next_track": 0xB0,
    "prev_track": 0xB1,
    "stop_media": 0xB2,
    "play_pause": 0xB3,
}
for _c in range(ord("a"), ord("z") + 1):
    VK_MAP[chr(_c)] = ord(chr(_c).upper())
for _d in range(0, 10):
    VK_MAP[str(_d)] = ord(str(_d))
for _fn in range(1, 25):
    VK_MAP[f"f{_fn}"] = 0x6F + _fn

EXTENDED_VKS: Set[int] = {
    0xA3,  # RCONTROL
    0xA5,  # RMENU (Right Alt)
    0x5B,  # LWIN
    0x5C,  # RWIN
    0x25,  # LEFT
    0x26,  # UP
    0x27,  # RIGHT
    0x28,  # DOWN
    0x21,  # PRIOR (Page Up)
    0x22,  # NEXT (Page Down)
    0x23,  # END
    0x24,  # HOME
    0x2D,  # INSERT
    0x2E,  # DELETE
    0x5D,  # APPS
}

MEDIA_VKS: Set[int] = {0xAD, 0xAE, 0xAF, 0xB0, 0xB1, 0xB2, 0xB3}

STICKY_NAV_KEYS: Set[str] = {"up", "down", "left", "right", "tab"}
STICKY_CONFIRM_KEYS: Set[str] = {"enter"}
STICKY_CANCEL_KEYS: Set[str] = {"esc"}

MODIFIER_KEY_FAMILY: Dict[str, str] = {
    "lctrl": "ctrl",
    "rctrl": "ctrl",
    "ctrl": "ctrl",
    "lalt": "alt",
    "ralt": "alt",
    "alt": "alt",
    "lshift": "shift",
    "rshift": "shift",
    "shift": "shift",
    "lwin": "win",
    "rwin": "win",
    "win": "win",
}

ARROW_KEYS: Set[str] = {"up", "down", "left", "right"}
PAGE_KEYS: Set[str] = {"pageup", "pagedown"}
EDIT_REPEAT_KEYS: Set[str] = {"backspace", "delete"}
VOLUME_REPEAT_KEYS: Set[str] = {"vol_up", "vol_down"}
ZOOM_KEYS: Set[str] = {"equal", "minus"}
PRINTABLE_REPEAT_KEYS: Set[str] = (
    {chr(c) for c in range(ord("a"), ord("z") + 1)}
    | {str(d) for d in range(0, 10)}
    | {
        "semicolon",
        "equal",
        "comma",
        "minus",
        "period",
        "slash",
        "grave",
        "lbracket",
        "backslash",
        "rbracket",
        "quote",
    }
)


@dataclass(frozen=True)
class ButtonBehavior:
    kind: str  # none | sticky | hold_repeat | tap_repeat | mod_hold_repeat | hold_once | tap_once
    mods: Tuple[str, ...] = ()
    trigger: str = ""
    delay_s: float = 0.0
    interval_s: float = 0.0
    badge: str = ""
    detail: str = ""


def parse_sticky_action(keys: List[str]) -> Optional[Tuple[List[str], str]]:
    """Parse ['sticky:lalt+tab'] -> (['lalt'], 'tab'), or return None."""
    if len(keys) != 1:
        return None
    raw = str(keys[0]).strip().lower()
    if not raw.startswith("sticky:"):
        return None
    parts = [p.strip() for p in raw[len("sticky:"):].split("+") if p.strip()]
    if len(parts) < 2 or any(p not in VK_MAP for p in parts):
        return None
    return parts[:-1], parts[-1]


def classify_button_behavior(keys: List[str]) -> ButtonBehavior:
    """Classify the press/long-press behavior for a mapped button action."""
    if not keys:
        return ButtonBehavior(kind="none", badge="已禁用", detail="无动作")

    sticky = parse_sticky_action(keys)
    if sticky is not None:
        mods, trigger = sticky
        return ButtonBehavior(
            kind="sticky",
            mods=tuple(mods),
            trigger=trigger,
            delay_s=0.42,
            interval_s=0.24,
            badge="连按/长按连切",
            detail="点按或长按连续切换窗口，松手后保留 1.4 秒供方向键微调或 OK 确认",
        )

    if len(keys) == 1:
        k = str(keys[0]).strip().lower()
        if k not in VK_MAP:
            return ButtonBehavior(kind="none", badge="未知按键", detail=f"未识别键名：{k}")
        if k in ARROW_KEYS:
            return ButtonBehavior(
                kind="hold_repeat",
                trigger=k,
                delay_s=0.35,
                interval_s=0.06,
                badge="长按连发",
                detail="短按移动一步，长按 0.35 秒后持续连续移动/滚动（保持按下状态，兼容视频长按倍速）",
            )
        if k in EDIT_REPEAT_KEYS:
            return ButtonBehavior(
                kind="hold_repeat",
                trigger=k,
                delay_s=0.35,
                interval_s=0.06,
                badge="长按连删",
                detail="短按删一字，长按 0.35 秒后持续连续删除",
            )
        if k in PAGE_KEYS:
            return ButtonBehavior(
                kind="hold_repeat",
                trigger=k,
                delay_s=0.40,
                interval_s=0.16,
                badge="长按连翻",
                detail="短按翻一页，长按 0.4 秒后匀速连续翻页",
            )
        if k == "tab":
            return ButtonBehavior(
                kind="hold_repeat",
                trigger=k,
                delay_s=0.40,
                interval_s=0.12,
                badge="长按连发",
                detail="短按切换焦点，长按 0.4 秒后连续切换",
            )
        if k in VOLUME_REPEAT_KEYS:
            return ButtonBehavior(
                kind="tap_repeat",
                trigger=k,
                delay_s=0.35,
                interval_s=0.075,
                badge="长按调音",
                detail="短按微调一格，长按 0.35 秒后平滑连续调节音量",
            )
        if k in PRINTABLE_REPEAT_KEYS:
            return ButtonBehavior(
                kind="hold_repeat",
                trigger=k,
                delay_s=0.40,
                interval_s=0.065,
                badge="长按连发",
                detail="短按单次输入，长按 0.4 秒后模拟键盘自动连发",
            )
        if k == "space":
            return ButtonBehavior(
                kind="hold_once",
                trigger=k,
                badge="按住保持",
                detail="短按空格/播放暂停，长按保持按下不误连发（兼容视频长按倍速与临时开麦）",
            )
        if k in MODIFIER_KEY_FAMILY:
            return ButtonBehavior(
                kind="hold_once",
                trigger=k,
                badge="按住保持",
                detail="按住期间保持修饰键按下，松手立即释放",
            )
        return ButtonBehavior(
            kind="hold_once",
            trigger=k,
            badge="单次防误触",
            detail="按下触发一次，长按不连发，避免误确认或反复开关",
        )

    norm = [str(k).strip().lower() for k in keys if str(k).strip()]
    if len(norm) >= 2:
        mods = norm[:-1]
        trigger = norm[-1]
        if (
            all(m in MODIFIER_KEY_FAMILY for m in mods)
            and trigger in VK_MAP
            and trigger not in MODIFIER_KEY_FAMILY
        ):
            fams = {MODIFIER_KEY_FAMILY[m] for m in mods}
            if trigger == "tab" and fams in ({"alt"}, {"alt", "shift"}, {"ctrl"}, {"ctrl", "shift"}):
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger="tab",
                    delay_s=0.42,
                    interval_s=0.24,
                    badge="长按连切·松手进",
                    detail="短按秒切上一个窗口/标签，长按保持修饰键连续切换，松手立即切入",
                )
            if trigger == "tab" and fams == {"shift"}:
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger="tab",
                    delay_s=0.40,
                    interval_s=0.12,
                    badge="长按连发",
                    detail="短按反向切换一项，长按连续反向切换",
                )
            if trigger in ARROW_KEYS and fams <= {"ctrl", "shift"} and bool(fams):
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger=trigger,
                    delay_s=0.35,
                    interval_s=0.07,
                    badge="长按连发",
                    detail="按住修饰键连续方向移动或扩选",
                )
            if trigger in PAGE_KEYS and fams <= {"ctrl", "shift"} and bool(fams):
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger=trigger,
                    delay_s=0.40,
                    interval_s=0.18,
                    badge="长按连切",
                    detail="按住修饰键匀速连续切换标签或翻页",
                )
            if trigger in EDIT_REPEAT_KEYS and fams == {"ctrl"}:
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger=trigger,
                    delay_s=0.38,
                    interval_s=0.11,
                    badge="长按连删",
                    detail="按住 Ctrl 连续按词删除",
                )
            if trigger in ZOOM_KEYS and fams == {"ctrl"}:
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger=trigger,
                    delay_s=0.40,
                    interval_s=0.14,
                    badge="长按缩放",
                    detail="短按缩放一档，长按连续缩放",
                )
            if (fams == {"ctrl"} and trigger in {"z", "y"}) or (fams == {"ctrl", "shift"} and trigger == "z"):
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger=trigger,
                    delay_s=0.48,
                    interval_s=0.16,
                    badge="长按连撤",
                    detail="短按撤销/重做一步，长按 0.48 秒后匀速连续撤销/重做",
                )

    return ButtonBehavior(
        kind="tap_once",
        badge="单次防误触",
        detail="组合快捷键触发一次，长按不连发，避免误关闭或反复开关",
    )


def describe_button_mappings_behavior(mappings: Dict[str, List[str]]) -> Dict[str, Dict[str, str]]:
    """Return UI-friendly long-press behavior metadata for every mapped button token."""
    out: Dict[str, Dict[str, str]] = {}
    for tok, keys in mappings.items():
        beh = classify_button_behavior(keys)
        out[tok] = {"kind": beh.kind, "badge": beh.badge, "detail": beh.detail}
    return out

INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0

if sys.platform == "win32":
    ULONG_PTR = c_uint64 if sizeof(c_void_p) == 8 else c_uint32

    class _MOUSEINPUT(Structure):
        _fields_ = [
            ("dx", c_int32),
            ("dy", c_int32),
            ("mouseData", c_uint32),
            ("dwFlags", c_uint32),
            ("time", c_uint32),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _KEYBDINPUT(Structure):
        _fields_ = [
            ("wVk", c_uint16),
            ("wScan", c_uint16),
            ("dwFlags", c_uint32),
            ("time", c_uint32),
            ("dwExtraInfo", ULONG_PTR),
        ]

    class _HARDWAREINPUT(Structure):
        _fields_ = [
            ("uMsg", c_uint32),
            ("wParamL", c_uint16),
            ("wParamH", c_uint16),
        ]

    class _INPUT_UNION(Union):
        _fields_ = [
            ("mi", _MOUSEINPUT),
            ("ki", _KEYBDINPUT),
            ("hi", _HARDWAREINPUT),
        ]

    class _INPUT(Structure):
        _fields_ = [
            ("type", c_uint32),
            ("u", _INPUT_UNION),
        ]

    if sizeof(c_void_p) == 8:
        assert sizeof(_INPUT) == 40, f"Unexpected x64 sizeof(INPUT)={sizeof(_INPUT)}"

    _user32 = ctypes.WinDLL("user32", use_last_error=True)
    _user32.SendInput.restype = c_uint32
    _user32.SendInput.argtypes = [c_uint32, POINTER(_INPUT), c_int32]
    _user32.MapVirtualKeyW.restype = c_uint32
    _user32.MapVirtualKeyW.argtypes = [c_uint32, c_uint32]
else:
    _INPUT = None  # type: ignore[assignment]
    _user32 = None


def _build_key_input(vk: int, is_up: bool):
    """Build Win32 KEYBDINPUT preserving both wVk and wScan without KEYEVENTF_SCANCODE.

    IME global hooks (WeType Ctrl+Win, Doubao/Typeless Right Alt) inspect wVk via
    WH_KEYBOARD_LL and need exact left/right virtual-key codes alongside hardware scan codes.
    """
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    flags = KEYEVENTF_KEYUP if is_up else 0
    if vk in MEDIA_VKS:
        inp.u.ki.wVk = vk
        inp.u.ki.wScan = 0
        inp.u.ki.dwFlags = flags
    else:
        sc = _user32.MapVirtualKeyW(vk, MAPVK_VK_TO_VSC)
        if vk in EXTENDED_VKS:
            flags |= KEYEVENTF_EXTENDEDKEY
        inp.u.ki.wVk = vk
        inp.u.ki.wScan = sc & 0xFF
        inp.u.ki.dwFlags = flags
    inp.u.ki.time = 0
    inp.u.ki.dwExtraInfo = 0
    return inp


class InputInjector:
    """Thread-safe SendInput dispatcher that guarantees held modifiers are always released."""

    def __init__(
        self,
        logger: Optional[logging.Logger] = None,
        sticky_timeout_s: float = 1.4,
        repeat_scale: float = 1.0,
        max_repeat_s: float = 30.0,
    ) -> None:
        self.logger = logger or logging.getLogger("misay.input")
        self._lock = threading.Lock()
        self._held_voice_keys: List[str] = []
        self._held_button_keys: Dict[str, List[str]] = {}
        self._sticky_timeout_s: float = float(sticky_timeout_s)
        self._repeat_scale: float = max(0.01, float(repeat_scale))
        self._max_repeat_s: float = max(0.05, float(max_repeat_s))
        self._repeat_stops: Dict[str, threading.Event] = {}
        self._sticky_repeat_tokens: Set[str] = set()
        self._sticky_modifiers: List[str] = []
        self._sticky_timer: Optional[threading.Timer] = None
        self._sticky_gen: int = 0
        self.paused: bool = False

    def _stop_repeat_locked(self, token: str) -> None:
        stop_evt = self._repeat_stops.pop(token, None)
        if stop_evt is not None:
            stop_evt.set()
        self._sticky_repeat_tokens.discard(token)

    def _stop_all_repeats_locked(self) -> None:
        for stop_evt in list(self._repeat_stops.values()):
            stop_evt.set()
        self._repeat_stops.clear()
        self._sticky_repeat_tokens.clear()

    def _release_button_keys_locked(self, token: str) -> Optional[List[str]]:
        held = self._held_button_keys.pop(token, None)
        if held:
            for k in reversed(held):
                self._send_key(k, True)
        return held

    def _start_repeat_locked(
        self,
        token: str,
        delay_s: float,
        interval_s: float,
        tick_locked_fn: Callable[[], bool],
        sticky_bound: bool = False,
    ) -> None:
        self._stop_repeat_locked(token)
        stop_evt = threading.Event()
        self._repeat_stops[token] = stop_evt
        if sticky_bound:
            self._sticky_repeat_tokens.add(token)
        d = delay_s * self._repeat_scale
        iv = interval_s * self._repeat_scale
        t = threading.Thread(
            target=self._repeat_worker,
            args=(token, stop_evt, d, iv, tick_locked_fn),
            name=f"misay-repeat-{token}",
            daemon=True,
        )
        t.start()

    def _repeat_worker(
        self,
        token: str,
        stop_evt: threading.Event,
        delay_s: float,
        interval_s: float,
        tick_locked_fn: Callable[[], bool],
    ) -> None:
        started = time.monotonic()
        if stop_evt.wait(delay_s):
            return
        while not stop_evt.is_set():
            if (time.monotonic() - started) >= self._max_repeat_s:
                self.logger.warning(
                    "Repeat watchdog: token=%s exceeded %.1fs; releasing",
                    token,
                    self._max_repeat_s,
                )
                self.on_button_release(token)
                return
            with self._lock:
                if (
                    stop_evt.is_set()
                    or self.paused
                    or self._repeat_stops.get(token) is not stop_evt
                ):
                    return
                keep_going = tick_locked_fn()
                if not keep_going:
                    self._stop_repeat_locked(token)
                    return
            if stop_evt.wait(interval_s):
                return

    def _arm_sticky_timer_locked(self) -> None:
        if self._sticky_timer is not None:
            self._sticky_timer.cancel()
        self._sticky_gen += 1
        gen = self._sticky_gen
        t = threading.Timer(self._sticky_timeout_s, self._on_sticky_timeout, args=(gen,))
        t.daemon = True
        self._sticky_timer = t
        t.start()

    def _release_sticky_locked(self, reason: str) -> None:
        if self._sticky_timer is not None:
            self._sticky_timer.cancel()
            self._sticky_timer = None
        self._sticky_gen += 1
        for tok in list(self._sticky_repeat_tokens):
            self._stop_repeat_locked(tok)
            self._release_button_keys_locked(tok)
        self._sticky_repeat_tokens.clear()
        if self._sticky_modifiers:
            self.logger.info("Sticky combo released (%s): %s", reason, self._sticky_modifiers)
            for k in reversed(self._sticky_modifiers):
                self._send_key(k, True)
            self._sticky_modifiers.clear()

    def _on_sticky_timeout(self, gen: int) -> None:
        with self._lock:
            if gen == self._sticky_gen and self._sticky_modifiers:
                self._release_sticky_locked("timeout")

    def _tap_single_locked(self, key_name: str, hold_ms: int = 20) -> None:
        if self._send_key(key_name, False):
            if hold_ms > 0:
                time.sleep(hold_ms / 1000.0)
            self._send_key(key_name, True)

    def _send_key(self, key_name: str, is_up: bool) -> bool:
        vk = VK_MAP.get(key_name.lower())
        if vk is None:
            self.logger.warning("Unknown key name in mapping: %r", key_name)
            return False
        if sys.platform != "win32":
            self.logger.debug("[non-win32] key=%s up=%s", key_name, is_up)
            return True
        inp = _build_key_input(vk, is_up)
        sent = _user32.SendInput(1, ctypes.byref(inp), sizeof(_INPUT))
        if sent != 1:
            self.logger.warning(
                "SendInput failed for key=%r up=%s err=%d", key_name, is_up, ctypes.get_last_error()
            )
            return False
        return True

    def tap_combo(self, keys: List[str], hold_ms: int = 25) -> None:
        if not keys or self.paused:
            return
        with self._lock:
            pressed = []
            for k in keys:
                if self._send_key(k, False):
                    pressed.append(k)
            if hold_ms > 0:
                time.sleep(hold_ms / 1000.0)
            for k in reversed(pressed):
                self._send_key(k, True)

    def on_voice_start(self, preset: Dict) -> None:
        if self.paused:
            return
        with self._lock:
            if self._sticky_modifiers:
                self._release_sticky_locked("voice_start")
            self._stop_all_repeats_locked()
            for tok in list(self._held_button_keys.keys()):
                self._release_button_keys_locked(tok)
        mode = preset.get("mode", "audio_only")
        keys = list(preset.get("keys") or [])
        if mode == "audio_only" or not keys:
            return
        if mode == "tap":
            self.logger.info("Voice start tap combo: %s", keys)
            self.tap_combo(keys)
        elif mode == "hold":
            self.logger.info("Voice start hold combo: %s", keys)
            with self._lock:
                for k in reversed(self._held_voice_keys):
                    self._send_key(k, True)
                self._held_voice_keys.clear()
                for k in keys:
                    if self._send_key(k, False):
                        self._held_voice_keys.append(k)

    def on_voice_stop(self, preset: Dict) -> None:
        mode = preset.get("mode", "audio_only")
        keys = list(preset.get("keys") or [])
        if mode == "hold":
            with self._lock:
                if self._held_voice_keys:
                    self.logger.info("Voice stop release combo: %s", self._held_voice_keys)
                    for k in reversed(self._held_voice_keys):
                        self._send_key(k, True)
                    self._held_voice_keys.clear()
        elif mode == "tap" and preset.get("tap_stop") and keys and not self.paused:
            self.logger.info("Voice stop tap combo: %s", keys)
            self.tap_combo(keys)

    def on_button_press(self, token: str, mappings: Dict[str, List[str]]) -> None:
        if self.paused:
            return
        keys = mappings.get(token)
        if not keys:
            return

        beh = classify_button_behavior(keys)
        if beh.kind == "none":
            return

        release_pause = False
        with self._lock:
            if beh.kind == "sticky":
                mods = list(beh.mods)
                trigger = beh.trigger
                if self._sticky_modifiers and self._sticky_modifiers != mods:
                    self._release_sticky_locked("switch_sticky")
                if not self._sticky_modifiers:
                    for m in mods:
                        if self._send_key(m, False):
                            self._sticky_modifiers.append(m)
                    self.logger.info("Sticky combo started: mods=%s trigger=%s", self._sticky_modifiers, trigger)
                self._tap_single_locked(trigger)
                self._arm_sticky_timer_locked()

                def _sticky_tick() -> bool:
                    if self._sticky_modifiers != mods:
                        return False
                    self._tap_single_locked(trigger, hold_ms=15)
                    self._arm_sticky_timer_locked()
                    return True

                self._start_repeat_locked(
                    token, beh.delay_s, beh.interval_s, _sticky_tick, sticky_bound=True
                )
                return

            if self._sticky_modifiers:
                if len(keys) == 1 and keys[0].lower() in STICKY_CONFIRM_KEYS:
                    self._release_sticky_locked("confirm_key")
                    return
                if len(keys) == 1 and keys[0].lower() in STICKY_CANCEL_KEYS:
                    for tok in list(self._sticky_repeat_tokens):
                        self._stop_repeat_locked(tok)
                        self._release_button_keys_locked(tok)
                    self._sticky_repeat_tokens.clear()
                    self._tap_single_locked(keys[0])
                    self._release_sticky_locked("cancel_key")
                    return
                if len(keys) == 1 and keys[0].lower() in STICKY_NAV_KEYS:
                    nav_key = keys[0].lower()
                    self._stop_repeat_locked(token)
                    self._release_button_keys_locked(token)
                    if self._send_key(nav_key, False):
                        self._held_button_keys[token] = [nav_key]
                        self._arm_sticky_timer_locked()

                        def _nav_tick() -> bool:
                            if not self._sticky_modifiers or token not in self._held_button_keys:
                                return False
                            self._send_key(nav_key, False)
                            self._arm_sticky_timer_locked()
                            return True

                        self._start_repeat_locked(
                            token, 0.35, 0.14, _nav_tick, sticky_bound=True
                        )
                    return
                self._release_sticky_locked("other_key")
                release_pause = True

        if release_pause:
            time.sleep(0.02)

        if beh.kind == "tap_once":
            if not self.paused:
                self.tap_combo(keys)
            return

        with self._lock:
            if self.paused:
                return
            self._stop_repeat_locked(token)
            self._release_button_keys_locked(token)

            if beh.kind == "hold_once":
                if self._send_key(beh.trigger, False):
                    self._held_button_keys[token] = [beh.trigger]
                return

            if beh.kind == "hold_repeat":
                if self._send_key(beh.trigger, False):
                    self._held_button_keys[token] = [beh.trigger]
                    trig = beh.trigger

                    def _hold_tick() -> bool:
                        if token not in self._held_button_keys:
                            return False
                        self._send_key(trig, False)
                        return True

                    self._start_repeat_locked(token, beh.delay_s, beh.interval_s, _hold_tick)
                return

            if beh.kind == "tap_repeat":
                trig = beh.trigger
                self._tap_single_locked(trig, hold_ms=15)

                def _tap_tick() -> bool:
                    self._tap_single_locked(trig, hold_ms=15)
                    return True

                self._start_repeat_locked(token, beh.delay_s, beh.interval_s, _tap_tick)
                return

            if beh.kind == "mod_hold_repeat":
                pressed_mods: List[str] = []
                for m in beh.mods:
                    if self._send_key(m, False):
                        pressed_mods.append(m)
                if pressed_mods:
                    self._held_button_keys[token] = pressed_mods
                trig = beh.trigger
                self._tap_single_locked(trig, hold_ms=15)
                if pressed_mods:
                    def _mod_tick() -> bool:
                        if token not in self._held_button_keys:
                            return False
                        self._tap_single_locked(trig, hold_ms=15)
                        return True

                    self._start_repeat_locked(token, beh.delay_s, beh.interval_s, _mod_tick)
                return

    def on_button_release(self, token: str) -> None:
        with self._lock:
            was_sticky_token = token in self._sticky_repeat_tokens
            self._stop_repeat_locked(token)
            held = self._release_button_keys_locked(token)
            if self._sticky_modifiers and (
                was_sticky_token
                or (held and len(held) == 1 and held[0].lower() in STICKY_NAV_KEYS)
            ):
                self._arm_sticky_timer_locked()

    def release_all_held(self) -> None:
        with self._lock:
            self._release_sticky_locked("release_all_held")
            self._stop_all_repeats_locked()
            for k in reversed(self._held_voice_keys):
                self._send_key(k, True)
            self._held_voice_keys.clear()
            for _, held in list(self._held_button_keys.items()):
                for k in reversed(held):
                    self._send_key(k, True)
            self._held_button_keys.clear()
