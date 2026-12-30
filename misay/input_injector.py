"""Win32 SendInput keyboard/media injector and Xiaomi 4S Consumer Control decoder."""

from __future__ import annotations

import ctypes
import logging
import sys
import threading
import time
from ctypes import POINTER, Structure, Union, c_int32, c_uint16, c_uint32, c_uint64, c_void_p, sizeof
from dataclasses import dataclass
from typing import Any, Callable, Dict, List, Optional, Set, Tuple

from misay.window_focus import (
    FOCUS_MODE_AUTO_INPUT,
    FocusResult,
    Rect,
    WindowFocusHelper,
    _NoopFocusBackend,
)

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
    "lcmd": 0x101,
    "cmd": 0x101,
    "rcmd": 0x102,
    "lopt": 0xA4,
    "opt": 0xA4,
    "ropt": 0xA5,
    "fn": 0xFF,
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
    "lcmd": "cmd",
    "rcmd": "cmd",
    "cmd": "cmd",
    "lopt": "alt",
    "ropt": "alt",
    "opt": "alt",
    "fn": "fn",
}

MAC_KEYCODE_MAP: Dict[str, int] = {
    "a": 0x00, "s": 0x01, "d": 0x02, "f": 0x03, "h": 0x04, "g": 0x05, "z": 0x06, "x": 0x07,
    "c": 0x08, "v": 0x09, "b": 0x0B, "q": 0x0C, "w": 0x0D, "e": 0x0E, "r": 0x0F, "y": 0x10,
    "t": 0x11, "1": 0x12, "2": 0x13, "3": 0x14, "4": 0x15, "6": 0x16, "5": 0x17,
    "equal": 0x18, "9": 0x19, "7": 0x1A, "minus": 0x1B, "8": 0x1C, "0": 0x1D,
    "rbracket": 0x1E, "o": 0x1F, "u": 0x20, "lbracket": 0x21, "i": 0x22, "p": 0x23,
    "enter": 0x24, "l": 0x25, "j": 0x26, "quote": 0x27, "k": 0x28, "semicolon": 0x29,
    "backslash": 0x2A, "comma": 0x2B, "slash": 0x2C, "n": 0x2D, "m": 0x2E, "period": 0x2F,
    "tab": 0x30, "space": 0x31, "grave": 0x32, "backspace": 0x33, "esc": 0x35,
    "rwin": 0x36, "rcmd": 0x36,
    "lwin": 0x37, "win": 0x37, "lcmd": 0x37, "cmd": 0x37,
    "lshift": 0x38, "shift": 0x38, "capslock": 0x39,
    "lalt": 0x3A, "alt": 0x3A, "lopt": 0x3A, "opt": 0x3A,
    "lctrl": 0x3B, "ctrl": 0x3B,
    "rshift": 0x3C, "ralt": 0x3D, "ropt": 0x3D, "rctrl": 0x3E, "fn": 0x3F,
    "f17": 0x40, "f18": 0x4F, "f19": 0x50, "f20": 0x5A,
    "f5": 0x60, "f6": 0x61, "f7": 0x62, "f3": 0x63, "f8": 0x64, "f9": 0x65,
    "f11": 0x67, "f13": 0x69, "f16": 0x6A, "f14": 0x6B, "f10": 0x6D, "apps": 0x6E,
    "f12": 0x6F, "f15": 0x71, "insert": 0x72, "home": 0x73, "pageup": 0x74,
    "delete": 0x75, "f4": 0x76, "end": 0x77, "f2": 0x78, "pagedown": 0x79,
    "f1": 0x7A, "left": 0x7B, "right": 0x7C, "down": 0x7D, "up": 0x7E,
}

# NX_KEYTYPE_* media key codes for macOS NSSystemDefined (type 14, subtype 8) events.
_MAC_NX_MEDIA_MAP: Dict[str, int] = {
    "vol_up": 0,       # NX_KEYTYPE_SOUND_UP
    "vol_down": 1,     # NX_KEYTYPE_SOUND_DOWN
    "vol_mute": 7,     # NX_KEYTYPE_MUTE
    "play_pause": 16,  # NX_KEYTYPE_PLAY
    "next_track": 17,  # NX_KEYTYPE_NEXT
    "prev_track": 18,  # NX_KEYTYPE_PREVIOUS
}

_MAC_MOD_FLAGS: Dict[str, int] = {
    # Standard CGEventFlags + IOKit left/right device masks (NX_DEVICEL*/R*)
    "lctrl": 0x00040000 | 0x00000001,
    "ctrl": 0x00040000 | 0x00000001,
    "rctrl": 0x00040000 | 0x00002000,
    "lshift": 0x00020000 | 0x00000002,
    "shift": 0x00020000 | 0x00000002,
    "rshift": 0x00020000 | 0x00000004,
    "lcmd": 0x00100000 | 0x00000008,
    "cmd": 0x00100000 | 0x00000008,
    "lwin": 0x00100000 | 0x00000008,
    "win": 0x00100000 | 0x00000008,
    "rcmd": 0x00100000 | 0x00000010,
    "rwin": 0x00100000 | 0x00000010,
    "lalt": 0x00080000 | 0x00000020,
    "alt": 0x00080000 | 0x00000020,
    "lopt": 0x00080000 | 0x00000020,
    "opt": 0x00080000 | 0x00000020,
    "ralt": 0x00080000 | 0x00000040,
    "ropt": 0x00080000 | 0x00000040,
    "fn": 0x00800000,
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


_FOCUS_ACTION_MAP: Dict[str, str] = {
    "focus:toggle": "toggle",
    "focus:input": "input",
    "focus:blur": "blur",
}

_SYSTEM_ACTION_MAP: Dict[str, str] = {
    "system:display_sleep": "display_sleep",
}

_MOUSE_ACTION_MAP: Dict[str, str] = {
    "mouse:toggle": "toggle",
    "mouse:semantic": "semantic",
    "mouse:quad": "quad",
    "mouse:glide": "glide",
    "mouse:cycle_layer": "cycle_layer",
}

_MOUSE_ACTION_LABELS: Dict[str, Tuple[str, str]] = {
    "toggle": ("虚空鼠开关", "开启或退出三层融合语义虚空鼠模式"),
    "semantic": ("虚空鼠·磁吸", "进入或切换到 UIA/AX 语义磁吸跳转模式"),
    "quad": ("虚空鼠·四象限", "进入或切换到四象限二分瞬移模式"),
    "glide": ("虚空鼠·微调", "进入或切换到惯性平滑滑屏微调模式"),
    "cycle_layer": ("虚空鼠·切层", "循环切换语义磁吸 / 四象限 / 惯性微调"),
}


def parse_mouse_action(keys: List[str]) -> Optional[str]:
    """Parse ['mouse:toggle'] -> 'toggle', etc., or return None."""
    if len(keys) != 1:
        return None
    raw = str(keys[0]).strip().lower()
    return _MOUSE_ACTION_MAP.get(raw)


def parse_focus_action(keys: List[str]) -> Optional[str]:
    """Parse ['focus:toggle'] -> 'toggle', ['focus:input'] -> 'input', ['focus:blur'] -> 'blur'."""
    if len(keys) != 1:
        return None
    raw = str(keys[0]).strip().lower()
    return _FOCUS_ACTION_MAP.get(raw)


def parse_system_action(keys: List[str]) -> Optional[str]:
    """Parse ['system:display_sleep'] -> 'display_sleep', or return None."""
    if len(keys) != 1:
        return None
    raw = str(keys[0]).strip().lower()
    return _SYSTEM_ACTION_MAP.get(raw)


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

    focus_act = parse_focus_action(keys)
    if focus_act is not None:
        if focus_act == "toggle":
            return ButtonBehavior(
                kind="focus_action",
                trigger="toggle",
                badge="聚焦/失焦",
                detail="单次切换当前窗口输入框聚焦/失焦（如刷视频与写评论切换），长按不连发",
            )
        if focus_act == "input":
            return ButtonBehavior(
                kind="focus_action",
                trigger="input",
                badge="聚焦输入",
                detail="一键聚焦当前窗口主输入框，长按不连发",
            )
        return ButtonBehavior(
            kind="focus_action",
            trigger="blur",
            badge="失焦导航",
            detail="让当前输入框失焦并恢复方向键滚动，长按不连发",
        )

    sys_act = parse_system_action(keys)
    if sys_act == "display_sleep":
        return ButtonBehavior(
            kind="system_action",
            trigger="display_sleep",
            badge="熄屏/亮屏",
            detail="切换关闭或唤醒显示器（亮屏时关闭，熄屏后再触发一次立即亮屏）",
        )

    mouse_act = parse_mouse_action(keys)
    if mouse_act is not None:
        badge, detail = _MOUSE_ACTION_LABELS.get(mouse_act, ("虚空鼠", "语义虚空鼠动作"))
        return ButtonBehavior(
            kind="mouse_action",
            trigger=mouse_act,
            badge=badge,
            detail=detail,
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
                detail="短按移动一步，长按 0.35 秒后持续连续移动/滚动",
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
            if trigger == "tab" and fams in (
                {"alt"},
                {"alt", "shift"},
                {"ctrl"},
                {"ctrl", "shift"},
                {"cmd"},
                {"cmd", "shift"},
            ):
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
            if trigger in ZOOM_KEYS and fams in ({"ctrl"}, {"cmd"}):
                return ButtonBehavior(
                    kind="mod_hold_repeat",
                    mods=tuple(mods),
                    trigger=trigger,
                    delay_s=0.40,
                    interval_s=0.14,
                    badge="长按缩放",
                    detail="短按缩放一档，长按连续缩放",
                )
            if (fams in ({"ctrl"}, {"cmd"}) and trigger in {"z", "y"}) or (
                fams in ({"ctrl", "shift"}, {"cmd", "shift"}) and trigger == "z"
            ):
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


def classify_window_switch_action(keys: List[str]) -> Optional[str]:
    """Classify window switcher actions: 'sticky' | 'mod_hold' | 'persistent' | None."""
    if not keys:
        return None
    beh = classify_button_behavior(keys)
    if beh.kind == "sticky" and beh.trigger == "tab":
        fams = {MODIFIER_KEY_FAMILY[m] for m in beh.mods if m in MODIFIER_KEY_FAMILY}
        if "alt" in fams or "cmd" in fams:
            return "sticky"
        return None
    if beh.kind == "mod_hold_repeat" and beh.trigger == "tab":
        fams = {MODIFIER_KEY_FAMILY[m] for m in beh.mods if m in MODIFIER_KEY_FAMILY}
        if "alt" in fams or "cmd" in fams:
            return "mod_hold"
        return None
    norm = [str(k).strip().lower() for k in keys if str(k).strip()]
    if len(norm) >= 2:
        mods = norm[:-1]
        trigger = norm[-1]
        if (
            trigger == "tab"
            and all(m in MODIFIER_KEY_FAMILY for m in mods)
            and {MODIFIER_KEY_FAMILY[m] for m in mods} in ({"ctrl", "alt"}, {"win"})
        ):
            return "persistent"
    return None


def describe_button_mappings_behavior(mappings: Dict[str, List[str]]) -> Dict[str, Dict[str, str]]:
    """Return UI-friendly long-press behavior metadata for every mapped button token."""
    out: Dict[str, Dict[str, str]] = {}
    for tok, keys in mappings.items():
        beh = classify_button_behavior(keys)
        out[tok] = {"kind": beh.kind, "badge": beh.badge, "detail": beh.detail}
    return out

INPUT_MOUSE = 0
INPUT_KEYBOARD = 1
KEYEVENTF_EXTENDEDKEY = 0x0001
KEYEVENTF_KEYUP = 0x0002
KEYEVENTF_SCANCODE = 0x0008
MAPVK_VK_TO_VSC = 0

MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004
MOUSEEVENTF_RIGHTDOWN = 0x0008
MOUSEEVENTF_RIGHTUP = 0x0010
MOUSEEVENTF_MIDDLEDOWN = 0x0020
MOUSEEVENTF_MIDDLEUP = 0x0040
MOUSEEVENTF_WHEEL = 0x0800
MOUSEEVENTF_VIRTUALDESK = 0x4000
MOUSEEVENTF_ABSOLUTE = 0x8000
WHEEL_DELTA = 120

SM_XVIRTUALSCREEN = 76
SM_YVIRTUALSCREEN = 77
SM_CXVIRTUALSCREEN = 78
SM_CYVIRTUALSCREEN = 79
MONITOR_DEFAULTTONEAREST = 2
_DPI_AWARENESS_CONTEXT_PMV2 = c_void_p(-4)

if sys.platform == "win32":
    ULONG_PTR = c_uint64 if sizeof(c_void_p) == 8 else c_uint32

    class _POINT(Structure):
        _fields_ = [("x", c_int32), ("y", c_int32)]

    class _RECT(Structure):
        _fields_ = [
            ("left", c_int32),
            ("top", c_int32),
            ("right", c_int32),
            ("bottom", c_int32),
        ]

    class _MONITORINFO(Structure):
        _fields_ = [
            ("cbSize", c_uint32),
            ("rcMonitor", _RECT),
            ("rcWork", _RECT),
            ("dwFlags", c_uint32),
        ]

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
    _user32.GetCursorPos.restype = ctypes.c_bool
    _user32.GetCursorPos.argtypes = [POINTER(_POINT)]
    _user32.SetCursorPos.restype = ctypes.c_bool
    _user32.SetCursorPos.argtypes = [c_int32, c_int32]
    _user32.GetSystemMetrics.restype = c_int32
    _user32.GetSystemMetrics.argtypes = [c_int32]
    _user32.MonitorFromPoint.restype = c_void_p
    _user32.MonitorFromPoint.argtypes = [_POINT, c_uint32]
    _user32.GetMonitorInfoW.restype = ctypes.c_bool
    _user32.GetMonitorInfoW.argtypes = [c_void_p, POINTER(_MONITORINFO)]
    if hasattr(_user32, "SetThreadDpiAwarenessContext"):
        _user32.SetThreadDpiAwarenessContext.restype = c_void_p
        _user32.SetThreadDpiAwarenessContext.argtypes = [c_void_p]
else:
    _INPUT = None  # type: ignore[assignment]
    _POINT = None  # type: ignore[assignment]
    _MONITORINFO = None  # type: ignore[assignment]
    _user32 = None


def _build_key_input(vk: int, is_up: bool):
    """Build Win32 KEYBDINPUT preserving both wVk and wScan without KEYEVENTF_SCANCODE.

    IME global hooks (WeType Ctrl+Win, Doubao/Typeless Right Alt) inspect wVk via
    WH_KEYBOARD_LL and need exact left/right virtual-key codes alongside hardware scan codes.
    """
    inp = _INPUT()
    inp.type = INPUT_KEYBOARD
    flags = KEYEVENTF_KEYUP if is_up else 0
    if vk == 0x101:
        vk = 0x5B
    elif vk == 0x102:
        vk = 0x5C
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
        focus_helper: Optional[WindowFocusHelper] = None,
        auto_focus_after_switch: bool = True,
        focus_rules: Optional[List[Dict[str, Any]]] = None,
        display_state_provider: Optional[Callable[[], Optional[int]]] = None,
    ) -> None:
        self.logger = logger or logging.getLogger("misay.input")
        self._lock = threading.Lock()
        self._held_voice_keys: List[str] = []
        self._held_button_keys: Dict[str, List[str]] = {}
        self._mac_held_mods: Set[str] = set()
        self._sticky_timeout_s: float = float(sticky_timeout_s)
        self._repeat_scale: float = max(0.01, float(repeat_scale))
        self._max_repeat_s: float = max(0.05, float(max_repeat_s))
        self._repeat_stops: Dict[str, threading.Event] = {}
        self._sticky_repeat_tokens: Set[str] = set()
        self._sticky_modifiers: List[str] = []
        self._sticky_timer: Optional[threading.Timer] = None
        self._sticky_gen: int = 0
        self._sticky_prev_hwnd: int = 0
        self._sticky_is_window_switch: bool = False
        self._mod_switch_prev_hwnds: Dict[str, int] = {}
        self._persistent_switcher_prev_hwnd: Optional[int] = None
        self._persistent_switcher_armed_at: float = 0.0
        self._focus_gen: int = 0
        self._focus_cancel: Optional[threading.Event] = None
        self._focus_thread: Optional[threading.Thread] = None
        self._last_unfocused_switch: Optional[Tuple[int, float]] = None
        self.auto_focus_after_switch: bool = bool(auto_focus_after_switch)
        self.focus_rules: List[Dict[str, Any]] = list(focus_rules) if focus_rules is not None else []
        self._display_state_provider: Optional[Callable[[], Optional[int]]] = display_state_provider
        self._display_hwnd_provider: Optional[Callable[[], Optional[int]]] = None
        self._display_assumed_off: bool = False
        self._air_mouse: Any = None
        if focus_helper is not None:
            self._focus_helper = focus_helper
        elif type(self)._send_key is InputInjector._send_key:
            self._focus_helper = WindowFocusHelper(logger=self.logger)
        else:
            # Keep subclassed test injectors isolated from the live desktop.
            self._focus_helper = WindowFocusHelper(
                backend=_NoopFocusBackend(), logger=self.logger
            )
        self.paused: bool = False

    def set_display_state_provider(
        self, provider: Optional[Callable[[], Optional[int]]]
    ) -> None:
        self._display_state_provider = provider

    def set_display_hwnd_provider(
        self, provider: Optional[Callable[[], Optional[int]]]
    ) -> None:
        self._display_hwnd_provider = provider

    def set_air_mouse(self, controller: Any) -> None:
        self._air_mouse = controller

    def _is_isolated_test_injector(self) -> bool:
        return type(self)._send_key is not InputInjector._send_key

    def _win32_with_pmv2_dpi(self, fn: Callable[[], Any]) -> Any:
        prev_ctx = None
        setter = getattr(_user32, "SetThreadDpiAwarenessContext", None) if _user32 is not None else None
        if setter is not None:
            try:
                prev_ctx = setter(_DPI_AWARENESS_CONTEXT_PMV2)
            except Exception:
                prev_ctx = None
        try:
            return fn()
        finally:
            if setter is not None and prev_ctx:
                try:
                    setter(prev_ctx)
                except Exception:
                    pass

    def get_cursor_pos(self) -> Tuple[int, int]:
        if self._is_isolated_test_injector():
            return (0, 0)
        if sys.platform == "win32" and _user32 is not None and _POINT is not None:
            def _do() -> Tuple[int, int]:
                pt = _POINT()
                if _user32.GetCursorPos(ctypes.byref(pt)):
                    return (int(pt.x), int(pt.y))
                return (0, 0)

            return self._win32_with_pmv2_dpi(_do)
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                ev = Quartz.CGEventCreate(None)
                if ev is not None:
                    loc = Quartz.CGEventGetLocation(ev)
                    return (int(round(loc.x)), int(round(loc.y)))
            except Exception:
                pass
        return (0, 0)

    def get_virtual_screen_rect(self) -> Rect:
        if self._is_isolated_test_injector():
            return Rect(0, 0, 1920, 1080)
        if sys.platform == "win32" and _user32 is not None:
            def _do() -> Rect:
                vx = int(_user32.GetSystemMetrics(SM_XVIRTUALSCREEN))
                vy = int(_user32.GetSystemMetrics(SM_YVIRTUALSCREEN))
                vw = int(_user32.GetSystemMetrics(SM_CXVIRTUALSCREEN))
                vh = int(_user32.GetSystemMetrics(SM_CYVIRTUALSCREEN))
                if vw <= 0 or vh <= 0:
                    return Rect(0, 0, 1920, 1080)
                return Rect(vx, vy, vx + vw, vy + vh)

            return self._win32_with_pmv2_dpi(_do)
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                b = Quartz.CGDisplayBounds(Quartz.CGMainDisplayID())
                return Rect(
                    int(round(b.origin.x)),
                    int(round(b.origin.y)),
                    int(round(b.origin.x + b.size.width)),
                    int(round(b.origin.y + b.size.height)),
                )
            except Exception:
                pass
        return Rect(0, 0, 1920, 1080)

    def get_active_monitor_rect(
        self, x: Optional[int] = None, y: Optional[int] = None
    ) -> Rect:
        if self._is_isolated_test_injector():
            return Rect(0, 0, 1920, 1080)
        cx, cy = self.get_cursor_pos() if (x is None or y is None) else (int(x), int(y))
        if sys.platform == "win32" and _user32 is not None and _POINT is not None and _MONITORINFO is not None:
            def _do() -> Rect:
                hmon = _user32.MonitorFromPoint(_POINT(cx, cy), MONITOR_DEFAULTTONEAREST)
                if hmon:
                    mi = _MONITORINFO()
                    mi.cbSize = sizeof(_MONITORINFO)
                    if _user32.GetMonitorInfoW(hmon, ctypes.byref(mi)):
                        rc = mi.rcMonitor
                        return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
                return self.get_virtual_screen_rect()

            return self._win32_with_pmv2_dpi(_do)
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                err, ids, count = Quartz.CGGetDisplaysWithPoint((float(cx), float(cy)), 1, None, None)
                did = ids[0] if (err == 0 and count and ids) else Quartz.CGMainDisplayID()
                b = Quartz.CGDisplayBounds(did)
                return Rect(
                    int(round(b.origin.x)),
                    int(round(b.origin.y)),
                    int(round(b.origin.x + b.size.width)),
                    int(round(b.origin.y + b.size.height)),
                )
            except Exception:
                pass
        return Rect(0, 0, 1920, 1080)

    def mouse_move_abs(self, x: int, y: int, *, dragging: bool = False) -> bool:
        if self.paused or self._is_isolated_test_injector():
            return False
        vs = self.get_virtual_screen_rect()
        tx = max(vs.left, min(vs.right - 1, int(round(x))))
        ty = max(vs.top, min(vs.bottom - 1, int(round(y))))
        if sys.platform == "win32" and _user32 is not None and _INPUT is not None:
            def _do() -> bool:
                vw = max(2, vs.width)
                vh = max(2, vs.height)
                nx = int(round(((tx - vs.left) * 65535.0) / float(vw - 1)))
                ny = int(round(((ty - vs.top) * 65535.0) / float(vh - 1)))
                inp = _INPUT()
                inp.type = INPUT_MOUSE
                inp.u.mi.dx = max(0, min(65535, nx))
                inp.u.mi.dy = max(0, min(65535, ny))
                inp.u.mi.dwFlags = MOUSEEVENTF_MOVE | MOUSEEVENTF_ABSOLUTE | MOUSEEVENTF_VIRTUALDESK
                sent = _user32.SendInput(1, ctypes.byref(inp), sizeof(_INPUT))
                if sent != 1:
                    return bool(_user32.SetCursorPos(tx, ty))
                return True

            ok = bool(self._win32_with_pmv2_dpi(_do))
            if ok:
                self._display_assumed_off = False
            return ok
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                pt = (float(tx), float(ty))
                Quartz.CGWarpMouseCursorPosition(pt)
                ev_type = (
                    Quartz.kCGEventLeftMouseDragged
                    if dragging
                    else Quartz.kCGEventMouseMoved
                )
                ev = Quartz.CGEventCreateMouseEvent(None, ev_type, pt, Quartz.kCGMouseButtonLeft)
                if ev is not None:
                    Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                self._display_assumed_off = False
                return True
            except Exception as exc:
                self.logger.debug("macOS mouse_move_abs failed: %r", exc)
                return False
        return False

    def mouse_move_rel(self, dx: int, dy: int, *, dragging: bool = False) -> bool:
        if self.paused or self._is_isolated_test_injector():
            return False
        cx, cy = self.get_cursor_pos()
        return self.mouse_move_abs(cx + int(dx), cy + int(dy), dragging=dragging)

    def mouse_button(self, button: str, is_up: bool) -> bool:
        if self._is_isolated_test_injector():
            return False
        if not is_up and self.paused:
            return False
        btn = str(button).strip().lower()
        if sys.platform == "win32" and _user32 is not None and _INPUT is not None:
            flag_map = {
                ("left", False): MOUSEEVENTF_LEFTDOWN,
                ("left", True): MOUSEEVENTF_LEFTUP,
                ("right", False): MOUSEEVENTF_RIGHTDOWN,
                ("right", True): MOUSEEVENTF_RIGHTUP,
                ("middle", False): MOUSEEVENTF_MIDDLEDOWN,
                ("middle", True): MOUSEEVENTF_MIDDLEUP,
            }
            dw_flag = flag_map.get((btn, bool(is_up)))
            if dw_flag is None:
                return False
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.u.mi.dwFlags = dw_flag
            ok = _user32.SendInput(1, ctypes.byref(inp), sizeof(_INPUT)) == 1
            if ok:
                self._display_assumed_off = False
            return ok
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                cx, cy = self.get_cursor_pos()
                pt = (float(cx), float(cy))
                spec = {
                    "left": (
                        Quartz.kCGEventLeftMouseDown,
                        Quartz.kCGEventLeftMouseUp,
                        Quartz.kCGMouseButtonLeft,
                    ),
                    "right": (
                        Quartz.kCGEventRightMouseDown,
                        Quartz.kCGEventRightMouseUp,
                        Quartz.kCGMouseButtonRight,
                    ),
                    "middle": (
                        Quartz.kCGEventOtherMouseDown,
                        Quartz.kCGEventOtherMouseUp,
                        Quartz.kCGMouseButtonCenter,
                    ),
                }.get(btn)
                if spec is None:
                    return False
                ev_type = spec[1] if is_up else spec[0]
                ev = Quartz.CGEventCreateMouseEvent(None, ev_type, pt, spec[2])
                if ev is None:
                    return False
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                self._display_assumed_off = False
                return True
            except Exception as exc:
                self.logger.debug("macOS mouse_button failed: %r", exc)
                return False
        return False

    def mouse_click(self, button: str = "left", hold_ms: int = 18) -> bool:
        if self.paused or self._is_isolated_test_injector():
            return False
        ok_down = self.mouse_button(button, False)
        if not ok_down:
            return False
        if hold_ms > 0:
            time.sleep(hold_ms / 1000.0)
        return self.mouse_button(button, True)

    def mouse_wheel(self, delta_notches: int) -> bool:
        if self.paused or self._is_isolated_test_injector():
            return False
        notches = int(delta_notches)
        if notches == 0:
            return True
        if sys.platform == "win32" and _user32 is not None and _INPUT is not None:
            inp = _INPUT()
            inp.type = INPUT_MOUSE
            inp.u.mi.mouseData = c_uint32(notches * WHEEL_DELTA).value
            inp.u.mi.dwFlags = MOUSEEVENTF_WHEEL
            ok = _user32.SendInput(1, ctypes.byref(inp), sizeof(_INPUT)) == 1
            if ok:
                self._display_assumed_off = False
            return ok
        if sys.platform == "darwin":
            try:
                import Quartz  # type: ignore[import-not-found]

                ev = Quartz.CGEventCreateScrollWheelEvent(
                    None, Quartz.kCGScrollEventUnitLine, 1, notches * 3
                )
                if ev is None:
                    return False
                Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
                self._display_assumed_off = False
                return True
            except Exception as exc:
                self.logger.debug("macOS mouse_wheel failed: %r", exc)
                return False
        return False

    def _get_display_hwnd(self) -> Optional[int]:
        if self._display_hwnd_provider is None:
            return None
        try:
            hwnd = self._display_hwnd_provider()
            return int(hwnd) if hwnd else None
        except Exception:
            return None

    def list_visible_windows(self) -> List[Dict[str, Any]]:
        if not hasattr(self._focus_helper, "list_visible_windows"):
            return []
        return self._focus_helper.list_visible_windows(
            user_rules=list(self.focus_rules),
            default_auto_focus=self.auto_focus_after_switch,
        )

    def _cancel_pending_focus_locked(self) -> None:
        self._focus_gen += 1
        if self._focus_cancel is not None:
            self._focus_cancel.set()
        self._focus_cancel = None

    def _should_arm_voice_retry(self, res: FocusResult) -> bool:
        return (
            bool(res.target_hwnd)
            and not res.focused_input
            and res.action == "window_only"
            and res.resolved_mode in ("", FOCUS_MODE_AUTO_INPUT)
        )

    def _schedule_focus_recovery_locked(
        self, prev_hwnd: int, reason: str, initial_delay_s: float = 0.0
    ) -> None:
        self._cancel_pending_focus_locked()
        self._last_unfocused_switch = None
        if not self._focus_helper.enabled:
            return
        gen = self._focus_gen
        cancel_evt = threading.Event()
        self._focus_cancel = cancel_evt
        focus_input = self.auto_focus_after_switch
        rules_snap = list(self.focus_rules)

        def _worker() -> None:
            res = self._focus_helper.focus_after_window_switch(
                prev_hwnd,
                focus_input=focus_input,
                focus_rules=rules_snap,
                cancel_event=cancel_evt,
                initial_delay_s=initial_delay_s,
                reason=reason,
            )
            with self._lock:
                if gen == self._focus_gen and not cancel_evt.is_set():
                    if self._should_arm_voice_retry(res):
                        self._last_unfocused_switch = (res.target_hwnd, time.monotonic())
                    elif res.focused_input:
                        self._last_unfocused_switch = None
                if self._focus_thread is threading.current_thread():
                    self._focus_thread = None

        t = threading.Thread(target=_worker, name="misay-focus-recover", daemon=True)
        self._focus_thread = t
        t.start()

    def _run_sync_focus_recovery(
        self, prev_hwnd: int, reason: str, settle_timeout_s: float = 0.35
    ) -> None:
        with self._lock:
            self._cancel_pending_focus_locked()
            self._last_unfocused_switch = None
            enabled = self._focus_helper.enabled
            focus_input = self.auto_focus_after_switch
            rules_snap = list(self.focus_rules)
            gen = self._focus_gen
            cancel_evt = threading.Event()
            self._focus_cancel = cancel_evt
        if not enabled:
            return
        res = self._focus_helper.focus_after_window_switch(
            prev_hwnd,
            focus_input=focus_input,
            focus_rules=rules_snap,
            cancel_event=cancel_evt,
            settle_timeout_s=settle_timeout_s,
            reason=reason,
        )
        with self._lock:
            if gen == self._focus_gen and not cancel_evt.is_set():
                if self._should_arm_voice_retry(res):
                    self._last_unfocused_switch = (res.target_hwnd, time.monotonic())
                elif res.focused_input:
                    self._last_unfocused_switch = None

    def _await_pending_focus(self, timeout_s: float = 0.45) -> None:
        with self._lock:
            t = self._focus_thread
        if t is not None and t is not threading.current_thread() and t.is_alive():
            t.join(timeout=timeout_s)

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

    def _release_sticky_locked(self, reason: str) -> Optional[int]:
        if self._sticky_timer is not None:
            self._sticky_timer.cancel()
            self._sticky_timer = None
        self._sticky_gen += 1
        for tok in list(self._sticky_repeat_tokens):
            self._stop_repeat_locked(tok)
            self._release_button_keys_locked(tok)
        self._sticky_repeat_tokens.clear()
        was_win_switch = self._sticky_is_window_switch
        prev_hwnd = self._sticky_prev_hwnd
        self._sticky_is_window_switch = False
        self._sticky_prev_hwnd = 0
        if self._sticky_modifiers:
            self.logger.info("Sticky combo released (%s): %s", reason, self._sticky_modifiers)
            for k in reversed(self._sticky_modifiers):
                self._send_key(k, True)
            self._sticky_modifiers.clear()
        if was_win_switch and reason in ("confirm_key", "timeout"):
            self._schedule_focus_recovery_locked(prev_hwnd, f"sticky_{reason}")
        return prev_hwnd if was_win_switch else None

    def _on_sticky_timeout(self, gen: int) -> None:
        with self._lock:
            if gen == self._sticky_gen and self._sticky_modifiers:
                self._release_sticky_locked("timeout")

    def _tap_single_locked(self, key_name: str, hold_ms: int = 20) -> None:
        if self._send_key(key_name, False):
            if hold_ms > 0:
                time.sleep(hold_ms / 1000.0)
            self._send_key(key_name, True)

    def _compute_mac_flags(self) -> int:
        flags = 0
        for mod in self._mac_held_mods:
            flags |= _MAC_MOD_FLAGS.get(mod, 0)
        return flags

    def _send_key_macos(self, key_name: str, is_up: bool) -> bool:
        kn = key_name.lower()
        nx_key = _MAC_NX_MEDIA_MAP.get(kn)
        if nx_key is not None:
            try:
                import AppKit  # type: ignore[import-not-found]
                import Quartz  # type: ignore[import-not-found]

                state = 0x0B if is_up else 0x0A
                mod_flags = state << 8
                data1 = (nx_key << 16) | (state << 8)
                ev = AppKit.NSEvent.otherEventWithType_location_modifierFlags_timestamp_windowNumber_context_subtype_data1_data2_(
                    14, (0.0, 0.0), mod_flags, 0.0, 0, None, 8, data1, -1
                )
                if ev is not None:
                    cg_ev = ev.CGEvent()
                    if cg_ev is not None:
                        Quartz.CGEventPost(Quartz.kCGHIDEventTap, cg_ev)
                        return True
            except Exception as exc:
                self.logger.warning("macOS media key post failed (%s up=%s): %r", kn, is_up, exc)
            return False

        keycode = MAC_KEYCODE_MAP.get(kn)
        if keycode is None:
            self.logger.warning("Unknown macOS key name in mapping: %r", key_name)
            return False

        if kn in _MAC_MOD_FLAGS:
            if is_up:
                self._mac_held_mods.discard(kn)
            else:
                self._mac_held_mods.add(kn)
        flags = self._compute_mac_flags()

        try:
            import Quartz  # type: ignore[import-not-found]

            ev = Quartz.CGEventCreateKeyboardEvent(None, keycode, not is_up)
            if ev is None:
                return False
            Quartz.CGEventSetFlags(ev, flags)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, ev)
            return True
        except ImportError:
            pass
        except Exception as exc:
            self.logger.warning("Quartz CGEvent post failed (%s up=%s): %r", kn, is_up, exc)
            return False

        # Fallback: direct CoreGraphics ctypes
        try:
            cg = ctypes.CDLL(
                "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
            )
            cf = ctypes.CDLL(
                "/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation"
            )
            cg.CGEventCreateKeyboardEvent.restype = c_void_p
            cg.CGEventCreateKeyboardEvent.argtypes = [c_void_p, c_uint16, ctypes.c_bool]
            cg.CGEventSetFlags.argtypes = [c_void_p, c_uint64]
            cg.CGEventPost.argtypes = [c_uint32, c_void_p]
            cf.CFRelease.argtypes = [c_void_p]
            ev = cg.CGEventCreateKeyboardEvent(None, keycode, not is_up)
            if not ev:
                return False
            try:
                cg.CGEventSetFlags(ev, flags)
                cg.CGEventPost(0, ev)  # kCGHIDEventTap = 0
                return True
            finally:
                cf.CFRelease(ev)
        except Exception as exc:
            self.logger.warning("CoreGraphics ctypes post failed (%s up=%s): %r", kn, is_up, exc)
            return False

    def _send_key(self, key_name: str, is_up: bool) -> bool:
        if sys.platform == "darwin":
            ok = self._send_key_macos(key_name, is_up)
            if ok:
                self._display_assumed_off = False
            return ok
        vk = VK_MAP.get(key_name.lower())
        if vk is None:
            self.logger.warning("Unknown key name in mapping: %r", key_name)
            return False
        if sys.platform != "win32":
            self.logger.debug("[non-win32] key=%s up=%s", key_name, is_up)
            self._display_assumed_off = False
            return True
        if vk == 0xFF:
            self.logger.warning("Key %r is macOS-only and unsupported on Windows", key_name)
            return False
        inp = _build_key_input(vk, is_up)
        sent = _user32.SendInput(1, ctypes.byref(inp), sizeof(_INPUT))
        if sent != 1:
            self.logger.warning(
                "SendInput failed for key=%r up=%s err=%d", key_name, is_up, ctypes.get_last_error()
            )
            return False
        self._display_assumed_off = False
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
        released_sticky_prev: Optional[int] = None
        with self._lock:
            if self._sticky_modifiers:
                released_sticky_prev = self._release_sticky_locked("voice_start")
            self._persistent_switcher_prev_hwnd = None
            self._persistent_switcher_armed_at = 0.0
            self._stop_all_repeats_locked()
            for tok in list(self._held_button_keys.keys()):
                self._release_button_keys_locked(tok)
        if released_sticky_prev is not None and self._focus_helper.enabled:
            self._run_sync_focus_recovery(released_sticky_prev, "sticky_voice_start")
        else:
            self._await_pending_focus(timeout_s=0.45)
            retry_hwnd: Optional[int] = None
            with self._lock:
                if self.auto_focus_after_switch and self._last_unfocused_switch is not None:
                    hwnd, ts = self._last_unfocused_switch
                    self._last_unfocused_switch = None
                    if (time.monotonic() - ts) <= 4.0:
                        retry_hwnd = hwnd
            if retry_hwnd is not None and self._focus_helper.enabled:
                self._focus_helper.ensure_input_focused(
                    expected_hwnd=retry_hwnd,
                    retry_lazy_uia=False,
                    focus_rules=list(self.focus_rules),
                )
        mode = preset.get("mode", "audio_only")
        keys = list(preset.get("keys") or [])
        if mode == "audio_only" or not keys:
            return
        if mode == "tap":
            self.logger.info("Voice start tap combo: %s", keys)
            self.tap_combo(keys)
        elif mode == "double_tap":
            self.logger.info("Voice start double-tap combo: %s", keys)
            self.tap_combo(keys, hold_ms=25)
            time.sleep(0.065)
            self.tap_combo(keys, hold_ms=25)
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
        elif mode in ("tap", "double_tap") and preset.get("tap_stop") and keys and not self.paused:
            self.logger.info("Voice stop tap combo: %s", keys)
            self.tap_combo(keys)

    def _is_display_asleep(self) -> bool:
        if self._display_state_provider is not None:
            try:
                state = self._display_state_provider()
            except Exception:
                state = None
            if state is not None:
                return int(state) == 0
        if sys.platform == "darwin" and type(self)._send_key is InputInjector._send_key:
            try:
                cg = ctypes.CDLL(
                    "/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics"
                )
                cg.CGMainDisplayID.restype = c_uint32
                cg.CGMainDisplayID.argtypes = []
                cg.CGDisplayIsAsleep.restype = c_uint32
                cg.CGDisplayIsAsleep.argtypes = [c_uint32]
                return bool(cg.CGDisplayIsAsleep(cg.CGMainDisplayID()))
            except Exception:
                pass
        return self._display_assumed_off

    def _send_mouse_nudge(self) -> bool:
        if sys.platform != "win32" or _INPUT is None or _user32 is None:
            return False
        try:
            inp1 = _INPUT()
            inp1.type = 0  # INPUT_MOUSE
            inp1.u.mi.dx = 2
            inp1.u.mi.dy = 0
            inp1.u.mi.dwFlags = 0x0001  # MOUSEEVENTF_MOVE
            s1 = _user32.SendInput(1, ctypes.byref(inp1), sizeof(_INPUT))
            time.sleep(0.03)
            inp2 = _INPUT()
            inp2.type = 0
            inp2.u.mi.dx = -2
            inp2.u.mi.dy = 0
            inp2.u.mi.dwFlags = 0x0001
            s2 = _user32.SendInput(1, ctypes.byref(inp2), sizeof(_INPUT))
            return s1 == 1 and s2 == 1
        except Exception as exc:
            self.logger.warning("Mouse wake nudge failed: %r", exc)
            return False

    def _sleep_display(self) -> bool:
        if sys.platform == "win32":
            try:
                target_hwnd = self._get_display_hwnd() or 0xFFFF
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostMessageW.restype = ctypes.c_int
                u32.PostMessageW.argtypes = [c_void_p, c_uint32, c_uint64, ctypes.c_ssize_t]
                ok = bool(u32.PostMessageW(c_void_p(target_hwnd), 0x0112, 0xF170, 2))
                if ok:
                    self._display_assumed_off = True
                return ok
            except Exception as exc:
                self.logger.warning("display_sleep failed on Windows: %r", exc)
                return False
        if sys.platform == "darwin":
            try:
                from misay.proc_utils import run_hidden

                res = run_hidden(
                    ["/usr/bin/pmset", "displaysleepnow"],
                    capture_output=True,
                    timeout=5,
                )
                ok = res.returncode == 0
                if ok:
                    self._display_assumed_off = True
                return ok
            except Exception as exc:
                self.logger.warning("display_sleep failed on macOS: %r", exc)
                return False
        self.logger.debug("[non-win/mac] display_sleep skipped")
        return False

    def _wake_display(self) -> bool:
        if sys.platform == "win32":
            try:
                target_hwnd = self._get_display_hwnd() or 0xFFFF
                k32 = ctypes.WinDLL("kernel32", use_last_error=True)
                k32.SetThreadExecutionState.restype = c_uint32
                k32.SetThreadExecutionState.argtypes = [c_uint32]
                k32.SetThreadExecutionState(0x00000003)  # ES_SYSTEM_REQUIRED | ES_DISPLAY_REQUIRED
                nudged = self._send_mouse_nudge()
                u32 = ctypes.WinDLL("user32", use_last_error=True)
                u32.PostMessageW.restype = ctypes.c_int
                u32.PostMessageW.argtypes = [c_void_p, c_uint32, c_uint64, ctypes.c_ssize_t]
                posted = bool(u32.PostMessageW(c_void_p(target_hwnd), 0x0112, 0xF170, -1))
                self._display_assumed_off = False
                return nudged or posted
            except Exception as exc:
                self.logger.warning("display_wake failed on Windows: %r", exc)
                return False
        if sys.platform == "darwin":
            try:
                from misay.proc_utils import run_hidden

                res = run_hidden(
                    ["/usr/bin/caffeinate", "-u", "-t", "2"],
                    capture_output=True,
                    timeout=5,
                )
                ok = res.returncode == 0
                if ok:
                    self._display_assumed_off = False
                return ok
            except Exception as exc:
                self.logger.warning("display_wake failed on macOS: %r", exc)
                return False
        self.logger.debug("[non-win/mac] display_wake skipped")
        return False

    def _run_system_action(self, action: str) -> bool:
        # Keep subclassed test injectors isolated from the live host display.
        if type(self)._send_key is not InputInjector._send_key:
            if action == "display_sleep":
                was_asleep = self._is_display_asleep()
                self._display_assumed_off = not was_asleep
                self.logger.debug(
                    "[isolated] system action=display_sleep -> %s",
                    "wake" if was_asleep else "sleep",
                )
                return True
            self.logger.debug("[isolated] system action=%s", action)
            return True
        if action == "display_sleep":
            if self._is_display_asleep():
                self.logger.info("Display is asleep; waking monitor")
                return self._wake_display()
            self.logger.info("Display is awake; turning off monitor")
            return self._sleep_display()
        return False

    def trigger_once(self, keys: List[str], source_token: str = "acoustic") -> bool:
        """Execute a momentary mapped action (used by acoustic gestures)."""
        if self.paused or not keys:
            return False
        beh = classify_button_behavior(keys)
        if beh.kind == "none":
            return False
        if beh.kind == "mouse_action":
            if self._air_mouse is None:
                return False
            with self._lock:
                if self._sticky_modifiers:
                    self._release_sticky_locked("mouse_action")
            return bool(self._air_mouse.handle_action(beh.trigger))
        if beh.kind == "system_action":
            with self._lock:
                if self._sticky_modifiers:
                    self._release_sticky_locked("system_action")
            return self._run_system_action(beh.trigger)
        if beh.kind == "focus_action":
            self.on_button_press(source_token, {source_token: keys})
            return True
        if beh.kind == "sticky":
            self.on_button_press(source_token, {source_token: keys})
            self.on_button_release(source_token)
            return True
        self.tap_combo(keys, hold_ms=25)
        return True

    def on_button_press(self, token: str, mappings: Dict[str, List[str]]) -> None:
        if self.paused:
            return
        keys = mappings.get(token)
        air_mouse = self._air_mouse
        if air_mouse is not None and air_mouse.active:
            if air_mouse.on_remote_button_press(token, keys):
                return
        if not keys:
            return

        beh = classify_button_behavior(keys)
        if beh.kind == "none":
            return

        if beh.kind == "mouse_action":
            if air_mouse is None:
                return
            with self._lock:
                if self._sticky_modifiers:
                    self._release_sticky_locked("mouse_action")
                self._stop_all_repeats_locked()
            air_mouse.handle_action(beh.trigger)
            return

        if beh.kind == "system_action":
            with self._lock:
                if self._sticky_modifiers:
                    self._release_sticky_locked("system_action")
            self._run_system_action(beh.trigger)
            return

        if beh.kind == "focus_action":
            with self._lock:
                if self._sticky_modifiers:
                    self._release_sticky_locked("focus_action")
                self._persistent_switcher_prev_hwnd = None
                self._persistent_switcher_armed_at = 0.0
                self._cancel_pending_focus_locked()
                self._last_unfocused_switch = None
                enabled = self._focus_helper.enabled
                rules_snap = list(self.focus_rules)
                cancel_evt = threading.Event()
                self._focus_cancel = cancel_evt
            if not enabled:
                return
            if beh.trigger == "toggle":
                self._focus_helper.toggle_input_focus(
                    focus_rules=rules_snap, cancel_event=cancel_evt
                )
            elif beh.trigger == "input":
                self._focus_helper.focus_active_input(
                    focus_rules=rules_snap, allow_search=True, cancel_event=cancel_evt
                )
            elif beh.trigger == "blur":
                self._focus_helper.blur_active_input(
                    focus_rules=rules_snap, cancel_event=cancel_evt
                )
            return

        switch_kind = classify_window_switch_action(keys)
        norm_keys = [str(k).strip().lower() for k in keys if str(k).strip()]
        captured_prev_hwnd = (
            self._focus_helper.get_foreground_hwnd()
            if (switch_kind is not None and self._focus_helper.enabled)
            else 0
        )

        release_pause = False
        released_sticky_prev: Optional[int] = None
        persistent_confirm_prev: Optional[int] = None
        should_await_focus = False
        with self._lock:
            if (
                self._persistent_switcher_prev_hwnd is not None
                and (time.monotonic() - self._persistent_switcher_armed_at) > 30.0
            ):
                self._persistent_switcher_prev_hwnd = None
                self._persistent_switcher_armed_at = 0.0

            if beh.kind == "sticky":
                mods = list(beh.mods)
                trigger = beh.trigger
                if self._sticky_modifiers and self._sticky_modifiers != mods:
                    self._release_sticky_locked("switch_sticky")
                if not self._sticky_modifiers:
                    if switch_kind == "sticky":
                        self._cancel_pending_focus_locked()
                        self._sticky_prev_hwnd = captured_prev_hwnd
                        self._sticky_is_window_switch = True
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
                released_sticky_prev = self._release_sticky_locked("other_key")
                release_pause = True
            elif switch_kind == "persistent":
                self._cancel_pending_focus_locked()
                if self._persistent_switcher_prev_hwnd is None:
                    self._persistent_switcher_prev_hwnd = captured_prev_hwnd
                self._persistent_switcher_armed_at = time.monotonic()
            elif self._persistent_switcher_prev_hwnd is not None:
                if (
                    (len(norm_keys) == 1 and norm_keys[0] in STICKY_NAV_KEYS)
                    or norm_keys in (["lshift", "tab"], ["rshift", "tab"], ["shift", "tab"])
                ):
                    self._persistent_switcher_armed_at = time.monotonic()
                elif len(norm_keys) == 1 and norm_keys[0] in ("vol_up", "vol_down", "vol_mute"):
                    pass
                elif len(norm_keys) == 1 and norm_keys[0] in STICKY_CANCEL_KEYS:
                    self._persistent_switcher_prev_hwnd = None
                    self._persistent_switcher_armed_at = 0.0
                elif len(norm_keys) == 1 and norm_keys[0] in STICKY_CONFIRM_KEYS:
                    persistent_confirm_prev = self._persistent_switcher_prev_hwnd
                    self._persistent_switcher_prev_hwnd = None
                    self._persistent_switcher_armed_at = 0.0
                else:
                    self._persistent_switcher_prev_hwnd = None
                    self._persistent_switcher_armed_at = 0.0
            elif switch_kind is None and not (
                len(norm_keys) == 1 and norm_keys[0] in ("vol_up", "vol_down", "vol_mute")
            ):
                should_await_focus = True

        if release_pause:
            if released_sticky_prev is not None and self._focus_helper.enabled:
                self._run_sync_focus_recovery(released_sticky_prev, "sticky_other_key")
            else:
                time.sleep(0.02)
        elif should_await_focus:
            self._await_pending_focus(timeout_s=0.25)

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
                if persistent_confirm_prev is not None:
                    self._schedule_focus_recovery_locked(
                        persistent_confirm_prev, "persistent_confirm", initial_delay_s=0.04
                    )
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
                if switch_kind == "mod_hold":
                    self._cancel_pending_focus_locked()
                pressed_mods: List[str] = []
                for m in beh.mods:
                    if self._send_key(m, False):
                        pressed_mods.append(m)
                if pressed_mods:
                    self._held_button_keys[token] = pressed_mods
                    if switch_kind == "mod_hold":
                        self._mod_switch_prev_hwnds[token] = captured_prev_hwnd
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
        air_mouse = self._air_mouse
        if air_mouse is not None and air_mouse.on_remote_button_release(token):
            return
        with self._lock:
            was_sticky_token = token in self._sticky_repeat_tokens
            self._stop_repeat_locked(token)
            held = self._release_button_keys_locked(token)
            mod_prev = self._mod_switch_prev_hwnds.pop(token, None)
            if mod_prev is not None:
                self._schedule_focus_recovery_locked(mod_prev, "mod_hold_release")
            if self._sticky_modifiers and (
                was_sticky_token
                or (held and len(held) == 1 and held[0].lower() in STICKY_NAV_KEYS)
            ):
                self._arm_sticky_timer_locked()

    def release_all_held(self) -> None:
        air_mouse = self._air_mouse
        if air_mouse is not None:
            try:
                air_mouse.release_all()
            except Exception:
                pass
        with self._lock:
            self._cancel_pending_focus_locked()
            self._mod_switch_prev_hwnds.clear()
            self._persistent_switcher_prev_hwnd = None
            self._persistent_switcher_armed_at = 0.0
            self._last_unfocused_switch = None
            self._release_sticky_locked("release_all_held")
            self._stop_all_repeats_locked()
            for k in reversed(self._held_voice_keys):
                self._send_key(k, True)
            self._held_voice_keys.clear()
            for _, held in list(self._held_button_keys.items()):
                for k in reversed(held):
                    self._send_key(k, True)
            self._held_button_keys.clear()
            self._mac_held_mods.clear()
