"""Win32 SendInput keyboard/media injector and Xiaomi 4S Consumer Control decoder."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import POINTER, Structure, Union, c_int32, c_uint16, c_uint32, c_uint64, c_void_p, sizeof
from typing import Dict, List, Optional, Set, Tuple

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

    def __init__(self, logger: Optional[logging.Logger] = None, sticky_timeout_s: float = 1.4) -> None:
        self.logger = logger or logging.getLogger("misay.input")
        self._lock = threading.Lock()
        self._held_voice_keys: List[str] = []
        self._held_button_keys: Dict[str, List[str]] = {}
        self._sticky_timeout_s: float = float(sticky_timeout_s)
        self._sticky_modifiers: List[str] = []
        self._sticky_timer: Optional[threading.Timer] = None
        self._sticky_gen: int = 0
        self.paused: bool = False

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

        sticky = parse_sticky_action(keys)
        release_pause = False
        with self._lock:
            if sticky is not None:
                mods, trigger = sticky
                if self._sticky_modifiers and self._sticky_modifiers != mods:
                    self._release_sticky_locked("switch_sticky")
                if not self._sticky_modifiers:
                    for m in mods:
                        if self._send_key(m, False):
                            self._sticky_modifiers.append(m)
                    self.logger.info("Sticky combo started: mods=%s trigger=%s", self._sticky_modifiers, trigger)
                self._tap_single_locked(trigger)
                self._arm_sticky_timer_locked()
                return

            if self._sticky_modifiers:
                if len(keys) == 1 and keys[0].lower() in STICKY_CONFIRM_KEYS:
                    self._release_sticky_locked("confirm_key")
                    return
                if len(keys) == 1 and keys[0].lower() in STICKY_CANCEL_KEYS:
                    self._tap_single_locked(keys[0])
                    self._release_sticky_locked("cancel_key")
                    return
                if len(keys) == 1 and keys[0].lower() in STICKY_NAV_KEYS:
                    if self._send_key(keys[0], False):
                        self._held_button_keys[token] = [keys[0]]
                    self._arm_sticky_timer_locked()
                    return
                self._release_sticky_locked("other_key")
                release_pause = True

        if release_pause:
            time.sleep(0.02)

        if len(keys) == 1:
            with self._lock:
                if self._send_key(keys[0], False):
                    self._held_button_keys[token] = [keys[0]]
        else:
            self.tap_combo(keys)

    def on_button_release(self, token: str) -> None:
        with self._lock:
            held = self._held_button_keys.pop(token, None)
            if held:
                for k in reversed(held):
                    self._send_key(k, True)
                if self._sticky_modifiers and len(held) == 1 and held[0].lower() in STICKY_NAV_KEYS:
                    self._arm_sticky_timer_locked()

    def release_all_held(self) -> None:
        with self._lock:
            self._release_sticky_locked("release_all_held")
            for k in reversed(self._held_voice_keys):
                self._send_key(k, True)
            self._held_voice_keys.clear()
            for _, held in list(self._held_button_keys.items()):
                for k in reversed(held):
                    self._send_key(k, True)
            self._held_button_keys.clear()
