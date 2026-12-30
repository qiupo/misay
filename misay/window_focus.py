"""Post-window-switch foreground activation, per-window policies, and input focus toggle.

After switching windows via the remote (sticky Alt+Tab, Alt+Tab, Ctrl+Alt+Tab,
Win+Tab), Windows sometimes leaves the target window with no keyboard focus, stuck
in Alt menu mode, or focused only on its outer container (common in Electron,
Chromium, and WeChat). Users can also assign per-window rules (`auto_input`,
`window_only`, `off`) so video apps like Douyin keep arrow keys for scrolling
while chat/AI apps like WeChat auto-focus their composer, and trigger on-demand
`focus:toggle` / `focus:input` / `focus:blur` actions from the remote.

4-stage recovery pipeline:
1. Settle: wait for Windows task switcher overlays to close.
2. Policy & Win32 activation: resolve per-window rule (user rules > built-in media
   defaults > global toggle); for `off` return immediately; otherwise exit Alt
   menu mode and activate the top-level window.
3. UIA inspection (+ lazy wake-up): preserve an already-focused editable control
   (or terminals), wake Chromium/Electron UIA via WM_GETOBJECT if needed, and
   score/pick the primary editable input box while excluding omniboxes, sidebars,
   search-only toolbars, read-only documents, and passwords.
4. Focus & safe fallback: try UIA SetFocus (+ Win32 SetFocus on child HWND); if the
   target app ignores it, safely click an interior point inside the input box
   (only if unoccluded and still foreground) and restore the user's cursor. For
   self-drawn GPU apps with zero UIA tree (e.g. Weixin 4.x MMUIRenderSubWindowHW),
   fall back to calibrated relative canvas coordinates.
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
import threading
import time
import uuid
from ctypes import (
    POINTER,
    Structure,
    Union,
    byref,
    c_bool,
    c_int,
    c_int16,
    c_int32,
    c_int64,
    c_uint16,
    c_uint32,
    c_void_p,
    c_wchar_p,
    sizeof,
)
from dataclasses import dataclass
from typing import Any, Dict, Iterator, List, Mapping, Optional, Sequence, Tuple

# ---------------------------------------------------------------------------
# Pure data structures & focus policy constants
# ---------------------------------------------------------------------------

FOCUS_MODE_AUTO_INPUT = "auto_input"
FOCUS_MODE_WINDOW_ONLY = "window_only"
FOCUS_MODE_OFF = "off"
VALID_FOCUS_MODES = (FOCUS_MODE_AUTO_INPUT, FOCUS_MODE_WINDOW_ONLY, FOCUS_MODE_OFF)
VALID_MATCH_TYPES = ("auto", "process", "title")


@dataclass(frozen=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    @property
    def center(self) -> Tuple[int, int]:
        return ((self.left + self.right) // 2, (self.top + self.bottom) // 2)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom


@dataclass(frozen=True)
class GuiThreadInfo:
    flags: int = 0
    hwnd_active: int = 0
    hwnd_focus: int = 0
    hwnd_caret: int = 0
    caret_rect: Rect = Rect(0, 0, 0, 0)


@dataclass(frozen=True)
class FocusCandidate:
    control_type: int
    name: str
    automation_id: str
    class_name: str
    aria_role: str
    rect: Rect
    is_enabled: bool
    is_focusable: bool
    is_offscreen: bool
    is_password: bool
    has_keyboard_focus: bool
    is_read_only: bool
    is_value_pattern_available: bool
    is_text_edit_pattern_available: bool
    native_hwnd: int = 0
    process_name: str = ""
    process_id: int = 0
    handle: Any = None


@dataclass(frozen=True)
class InteractiveElement:
    control_type: int
    name: str
    rect: Rect
    control_kind: str = ""


@dataclass(frozen=True)
class FocusResult:
    ok: bool
    action: str
    target_hwnd: int = 0
    focused_input: bool = False
    resolved_mode: str = ""
    rule_source: str = ""


# ---------------------------------------------------------------------------
# Verified Win32 & UIA COM constants
# ---------------------------------------------------------------------------

CLSID_CUIAutomation = "{FF48DBA4-60EF-4201-AA87-54103EEF594E}"
CLSID_CUIAutomation8 = "{E22AD333-B25F-460C-83D0-0581107395C9}"
IID_IUIAutomation = "{30CBE57D-D9D0-452A-AB13-7AC5AC4825EE}"
IID_IUIAutomation2 = "{34723AFF-0C9D-49D0-9896-7AB52DF8CD8A}"

UIA_ButtonControlTypeId = 50000
UIA_CheckBoxControlTypeId = 50002
UIA_ComboBoxControlTypeId = 50003
UIA_EditControlTypeId = 50004
UIA_HyperlinkControlTypeId = 50005
UIA_ListItemControlTypeId = 50007
UIA_MenuBarControlTypeId = 50010
UIA_MenuItemControlTypeId = 50011
UIA_RadioButtonControlTypeId = 50013
UIA_SliderControlTypeId = 50015
UIA_StatusBarControlTypeId = 50017
UIA_TabItemControlTypeId = 50019
UIA_TextControlTypeId = 50020
UIA_TreeItemControlTypeId = 50023
UIA_CustomControlTypeId = 50025
UIA_GroupControlTypeId = 50026
UIA_DataItemControlTypeId = 50029
UIA_DocumentControlTypeId = 50030
UIA_SplitButtonControlTypeId = 50031
UIA_WindowControlTypeId = 50032
UIA_PaneControlTypeId = 50033
UIA_TitleBarControlTypeId = 50037
UIA_SeparatorControlTypeId = 50038

INTERACTIVE_UIA_CONTROL_TYPES: Tuple[int, ...] = (
    UIA_ButtonControlTypeId,
    UIA_CheckBoxControlTypeId,
    UIA_ComboBoxControlTypeId,
    UIA_EditControlTypeId,
    UIA_HyperlinkControlTypeId,
    UIA_ListItemControlTypeId,
    UIA_MenuItemControlTypeId,
    UIA_RadioButtonControlTypeId,
    UIA_SliderControlTypeId,
    UIA_TabItemControlTypeId,
    UIA_TreeItemControlTypeId,
    UIA_DataItemControlTypeId,
    UIA_SplitButtonControlTypeId,
)

UIA_CONTROL_TYPE_NAMES: Dict[int, str] = {
    UIA_ButtonControlTypeId: "button",
    UIA_CheckBoxControlTypeId: "checkbox",
    UIA_ComboBoxControlTypeId: "combobox",
    UIA_EditControlTypeId: "edit",
    UIA_HyperlinkControlTypeId: "link",
    UIA_ListItemControlTypeId: "listitem",
    UIA_MenuItemControlTypeId: "menuitem",
    UIA_RadioButtonControlTypeId: "radio",
    UIA_SliderControlTypeId: "slider",
    UIA_TabItemControlTypeId: "tab",
    UIA_TreeItemControlTypeId: "treeitem",
    UIA_DataItemControlTypeId: "dataitem",
    UIA_SplitButtonControlTypeId: "splitbutton",
}

UIA_ControlTypePropertyId = 30003
UIA_IsKeyboardFocusablePropertyId = 30009
UIA_IsEnabledPropertyId = 30010
UIA_IsOffscreenPropertyId = 30022
UIA_IsValuePatternAvailablePropertyId = 30043
UIA_ValueIsReadOnlyPropertyId = 30046
UIA_IsTextEditPatternAvailablePropertyId = 30149

TreeScope_Descendants = 4

VT_I4 = 3
VT_BSTR = 8
VT_BOOL = 11
VARIANT_TRUE = -1
VARIANT_FALSE = 0

GUI_INMENUMODE = 0x0004
GUI_SYSTEMMENUMODE = 0x0008
WM_CANCELMODE = 0x001F
WM_GETOBJECT = 0x003D
OBJID_UIA_ROOT = -25
SMTO_ABORTIFHUNG = 0x0002
GA_ROOT = 2

CLSCTX_INPROC_SERVER = 0x1
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106
PROCESS_QUERY_LIMITED_INFORMATION = 0x1000

INPUT_MOUSE = 0
MOUSEEVENTF_MOVE = 0x0001
MOUSEEVENTF_LEFTDOWN = 0x0002
MOUSEEVENTF_LEFTUP = 0x0004

DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2 = c_void_p(-4)

# Verified COM vtable indices (from mingw-w64 uiautomationclient.idl)
_VTBL_RELEASE = 2
_VTBL_UIA_ELEMENT_FROM_HANDLE = 6
_VTBL_UIA_ELEMENT_FROM_POINT = 7
_VTBL_UIA_GET_FOCUSED_ELEMENT = 8
_VTBL_UIA_CREATE_PROPERTY_CONDITION = 23
_VTBL_UIA_CREATE_AND_CONDITION = 25
_VTBL_UIA_CREATE_OR_CONDITION = 28
_VTBL_UIA2_PUT_CONNECTION_TIMEOUT = 61
_VTBL_UIA2_PUT_TRANSACTION_TIMEOUT = 63

_VTBL_ELEM_SET_FOCUS = 3
_VTBL_ELEM_FIND_ALL = 6
_VTBL_ELEM_GET_CURRENT_PROPERTY_VALUE = 10
_VTBL_ELEM_GET_PROCESS_ID = 20
_VTBL_ELEM_GET_CONTROL_TYPE = 21
_VTBL_ELEM_GET_NAME = 23
_VTBL_ELEM_GET_HAS_KEYBOARD_FOCUS = 26
_VTBL_ELEM_GET_IS_KEYBOARD_FOCUSABLE = 27
_VTBL_ELEM_GET_IS_ENABLED = 28
_VTBL_ELEM_GET_AUTOMATION_ID = 29
_VTBL_ELEM_GET_CLASS_NAME = 30
_VTBL_ELEM_GET_IS_PASSWORD = 35
_VTBL_ELEM_GET_NATIVE_WINDOW_HANDLE = 36
_VTBL_ELEM_GET_IS_OFFSCREEN = 38
_VTBL_ELEM_GET_BOUNDING_RECTANGLE = 43
_VTBL_ELEM_GET_ARIA_ROLE = 45

_VTBL_ARR_GET_LENGTH = 3
_VTBL_ARR_GET_ELEMENT = 4

_MAX_UIA_CANDIDATES = 48
_UIA_CONNECTION_TIMEOUT_MS = 350
_UIA_TRANSACTION_TIMEOUT_MS = 500


# ---------------------------------------------------------------------------
# ABI-checked ctypes structures (always defined for offline layout verification)
# ---------------------------------------------------------------------------

_IS_64BIT = sizeof(c_void_p) == 8
_ULONG_PTR = ctypes.c_uint64 if _IS_64BIT else c_uint32


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", ctypes.c_uint8 * 8),
    ]


class _RECT(Structure):
    _fields_ = [
        ("left", c_int32),
        ("top", c_int32),
        ("right", c_int32),
        ("bottom", c_int32),
    ]


class _POINT(Structure):
    _fields_ = [
        ("x", c_int32),
        ("y", c_int32),
    ]


class _GUITHREADINFO(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("flags", c_uint32),
        ("hwndActive", c_void_p),
        ("hwndFocus", c_void_p),
        ("hwndCapture", c_void_p),
        ("hwndMenuOwner", c_void_p),
        ("hwndMoveSize", c_void_p),
        ("hwndCaret", c_void_p),
        ("rcCaret", _RECT),
    ]


class _VARIANT_UNION(Union):
    _fields_ = [
        ("llVal", c_int64),
        ("lVal", c_int32),
        ("boolVal", c_int16),
        ("bstrVal", c_void_p),
        ("punkVal", c_void_p),
        ("_record_pad", c_void_p * 2),
    ]


class _VARIANT(Structure):
    _fields_ = [
        ("vt", c_uint16),
        ("wReserved1", c_uint16),
        ("wReserved2", c_uint16),
        ("wReserved3", c_uint16),
        ("u", _VARIANT_UNION),
    ]


class _MOUSEINPUT(Structure):
    _fields_ = [
        ("dx", c_int32),
        ("dy", c_int32),
        ("mouseData", c_uint32),
        ("dwFlags", c_uint32),
        ("time", c_uint32),
        ("dwExtraInfo", _ULONG_PTR),
    ]


class _KEYBDINPUT(Structure):
    _fields_ = [
        ("wVk", c_uint16),
        ("wScan", c_uint16),
        ("dwFlags", c_uint32),
        ("time", c_uint32),
        ("dwExtraInfo", _ULONG_PTR),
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


assert sizeof(_VARIANT) == (24 if _IS_64BIT else 16), f"Unexpected sizeof(_VARIANT)={sizeof(_VARIANT)}"
assert sizeof(_GUITHREADINFO) == (72 if _IS_64BIT else 48), (
    f"Unexpected sizeof(_GUITHREADINFO)={sizeof(_GUITHREADINFO)}"
)


# ---------------------------------------------------------------------------
# Pure-Python classification, policy resolution, filtering, ranking & geometry
# ---------------------------------------------------------------------------

SWITCHER_WINDOW_CLASSES = {
    "MultitaskingViewFrame",
    "XamlExplorerHostIslandWindow",
    "TaskSwitcherWnd",
    "TaskSwitcherOverlayWnd",
    "TaskListThumbnailWnd",
    "ForegroundStaging",
}

IGNORED_DESKTOP_CLASSES = {
    "Progman",
    "WorkerW",
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "NotifyIconOverflowWindow",
    "MisayAirMouseOverlay",
}

PICKER_EXCLUDED_CLASSES = IGNORED_DESKTOP_CLASSES | SWITCHER_WINDOW_CLASSES | {
    "Windows.UI.Core.CoreWindow",
    "CEF-OSC-WIDGET",
    "Button",
    "IME",
    "MSCTFIME UI",
}

PICKER_EXCLUDED_PROCESSES = {
    "misay.exe",
    "misay",
    "textinputhost.exe",
    "nvidia overlay.exe",
    "searchapp.exe",
    "shellexperiencehost.exe",
    "startmenuexperiencehost.exe",
    "dock",
    "windowserver",
    "controlcenter",
    "systemuiserver",
    "notificationcenter",
    "spotlight",
    "wetype",
}

BUILTIN_WINDOW_ONLY_PROCESSES = {
    "douyin.exe",
    "bilibili.exe",
    "kuaishou.exe",
    "potplayermini64.exe",
    "potplayermini.exe",
    "vlc.exe",
    "mpv.exe",
    "qqlive.exe",
    "qiyi.exe",
    "qyclient.exe",
    "youku.exe",
    "cloudmusic.exe",
    "qqmusic.exe",
    "kugou.exe",
    "kuwo.exe",
    "spotify.exe",
    "explorer.exe",
    "microsoft.photos.exe",
    "photos.exe",
    "snipaste.exe",
    "sumatrapdf.exe",
    "acrobat.exe",
    "foxitpdfreader.exe",
    "iina",
    "quicktime player",
    "music",
    "tv",
    "finder",
    "preview",
}

BUILTIN_WINDOW_ONLY_TITLE_KEYWORDS = (
    "抖音",
    "douyin",
    "tiktok",
    "哔哩哔哩",
    "bilibili",
    "youtube",
    "快手",
    "kuaishou",
    "小红书",
    "xiaohongshu",
    "爱奇艺",
    "腾讯视频",
    "优酷",
    "netflix",
    "twitch",
)

# Relative canvas points for self-drawn GPU apps that expose zero UIA tree.
# Verified on Windows 11 with Weixin 4.x (Qt51514QWindowIcon + MMUIRenderSubWindowHW).
BUILTIN_CANVAS_PROFILES: Dict[str, Dict[str, Any]] = {
    "weixin.exe": {
        "class_prefixes": ("Qt5", "Qt6"),
        "focus_rel_wide": (0.60, 0.88),
        "focus_rel_narrow": (0.45, 0.88),
        "blur_rel_wide": (0.62, 0.045),
        "blur_rel_narrow": (0.45, 0.045),
    },
}

SAFE_BLUR_CONTROL_TYPES = {
    UIA_PaneControlTypeId,
    UIA_WindowControlTypeId,
    UIA_GroupControlTypeId,
    UIA_CustomControlTypeId,
    UIA_TextControlTypeId,
    UIA_StatusBarControlTypeId,
    UIA_SeparatorControlTypeId,
    UIA_TitleBarControlTypeId,
    UIA_DocumentControlTypeId,
}

TERMINAL_PROCESSES = {
    "windowsterminal.exe",
    "cmd.exe",
    "powershell.exe",
    "pwsh.exe",
    "conhost.exe",
    "mintty.exe",
    "alacritty.exe",
    "wezterm-gui.exe",
    "tabby.exe",
    "hyper.exe",
    "terminal",
    "iterm2",
    "warp",
}

TERMINAL_CLASSES = {
    "CASCADIA_HOSTING_WINDOW_CLASS",
    "ConsoleWindowClass",
    "TermControl",
    "VirtualConsoleClass",
}

BROWSER_PROCESSES = {
    "chrome.exe",
    "msedge.exe",
    "brave.exe",
    "firefox.exe",
    "opera.exe",
    "vivaldi.exe",
    "arc.exe",
    "360chrome.exe",
    "qqbrowser.exe",
    "google chrome",
    "safari",
    "firefox",
    "microsoft edge",
    "brave browser",
}

EDITOR_PROCESSES = {
    "notepad.exe",
    "winword.exe",
    "wps.exe",
    "wordpad.exe",
    "notepad++.exe",
    "code.exe",
    "cursor.exe",
    "windsurf.exe",
    "trae.exe",
    "typora.exe",
    "obsidian.exe",
    "code",
    "cursor",
    "textedit",
}

EDITOR_CLASSES = {
    "RichEditD2DPT",
    "RICHEDIT50W",
    "Edit",
    "_WwG",
    "Scintilla",
}

LAZY_UIA_CLASSES_PREFIX = (
    "Chrome_WidgetWin",
    "WeChatMainWndForPC",
    "Qt5",
    "Qt6",
    "ApplicationFrameWindow",
    "MozillaWindowClass",
)

KNOWN_FOCUS_CHILD_CLASSES = (
    "Chrome_RenderWidgetHostHWND",
    "MMUIRenderSubWindowHW",
    "RichEditD2DPT",
    "RICHEDIT50W",
    "Edit",
    "_WwG",
    "Scintilla",
)

_OMNIBOX_KEYWORDS = (
    "address and search bar",
    "地址和搜索栏",
    "omnibox",
    "urlbar",
    "addressbar",
    "view_id_omnibox",
)

_EXPLORER_BAR_KEYWORDS = (
    "address",
    "地址",
    "search",
    "搜索",
)

_CHAT_KEYWORDS = (
    "输入",
    "消息",
    "发送",
    "回复",
    "评论",
    "提问",
    "正文",
    "编辑",
    "message",
    "chat",
    "prompt",
    "ask",
    "reply",
    "comment",
    "compose",
    "editor",
    "textbox",
    "input",
    "textarea",
)

_SEARCH_KEYWORDS = (
    "搜索",
    "查找",
    "筛选",
    "过滤",
    "search",
    "find",
    "filter",
    "query",
)

_EDITABLE_ARIA_ROLES = {"textbox", "searchbox", "combobox"}


def _rule_matches(rule: Mapping[str, Any], proc_low: str, title_low: str) -> bool:
    if not isinstance(rule, Mapping):
        return False
    pattern = str(rule.get("match") or "").strip().lower()
    if not pattern:
        return False
    mtype = str(rule.get("match_type") or "auto").strip().lower()
    if mtype not in VALID_MATCH_TYPES:
        mtype = "auto"

    proc_stem = proc_low[:-4] if proc_low.endswith(".exe") else proc_low

    def _match_proc() -> bool:
        if not proc_low:
            return False
        pat_stem = pattern[:-4] if pattern.endswith(".exe") else pattern
        return (
            pattern == proc_low
            or (bool(proc_stem) and pattern == proc_stem)
            or (bool(pat_stem) and pat_stem == proc_stem)
            or (pattern in proc_low)
        )

    def _match_title() -> bool:
        return bool(title_low) and (pattern in title_low)

    if mtype == "process":
        return _match_proc()
    if mtype == "title":
        return _match_title()
    return _match_proc() or _match_title()


def find_matching_user_rule(
    process_name: str,
    window_title: str,
    user_rules: Sequence[Mapping[str, Any]] = (),
) -> Optional[Mapping[str, Any]]:
    proc_low = (process_name or "").strip().lower()
    title_low = (window_title or "").strip().lower()
    for rule in user_rules or ():
        if _rule_matches(rule, proc_low, title_low):
            mode = str(rule.get("mode") or "").strip().lower()
            if mode in VALID_FOCUS_MODES:
                return rule
    return None


def resolve_window_focus_mode(
    process_name: str,
    window_title: str,
    user_rules: Sequence[Mapping[str, Any]] = (),
    default_auto_focus: bool = True,
) -> Tuple[str, str]:
    """Return (mode, source) for a window: user_rule > builtin_media > default."""
    matched = find_matching_user_rule(process_name, window_title, user_rules)
    if matched is not None:
        return (str(matched["mode"]).strip().lower(), "user_rule")

    proc_low = (process_name or "").strip().lower()
    title_low = (window_title or "").strip().lower()
    if proc_low in BUILTIN_WINDOW_ONLY_PROCESSES:
        return (FOCUS_MODE_WINDOW_ONLY, "builtin_media")
    if title_low and any(kw in title_low for kw in BUILTIN_WINDOW_ONLY_TITLE_KEYWORDS):
        return (FOCUS_MODE_WINDOW_ONLY, "builtin_media")

    return (FOCUS_MODE_AUTO_INPUT if default_auto_focus else FOCUS_MODE_WINDOW_ONLY, "default")


def _validate_rel_point(raw: Any) -> Optional[Tuple[float, float]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    try:
        rx = float(raw[0])
        ry = float(raw[1])
    except (TypeError, ValueError):
        return None
    if isinstance(raw[0], bool) or isinstance(raw[1], bool):
        return None
    if not (0.02 <= rx <= 0.98 and 0.02 <= ry <= 0.98):
        return None
    return (rx, ry)


def _map_rel_point(rel_pt: Tuple[float, float], window_rect: Rect) -> Optional[Tuple[int, int]]:
    if window_rect.width < 40 or window_rect.height < 40:
        return None
    rx, ry = rel_pt
    x = int(round(window_rect.left + window_rect.width * rx))
    y = int(round(window_rect.top + window_rect.height * ry))
    x = max(window_rect.left + 4, min(window_rect.right - 5, x))
    y = max(window_rect.top + 4, min(window_rect.bottom - 5, y))
    return (x, y)


def has_canvas_profile(
    process_name: str,
    class_name: str,
    matched_rule: Optional[Mapping[str, Any]] = None,
) -> bool:
    if matched_rule is not None:
        if (
            _validate_rel_point(matched_rule.get("focus_point")) is not None
            or _validate_rel_point(matched_rule.get("blur_point")) is not None
        ):
            return True
    proc_low = (process_name or "").strip().lower()
    prof = BUILTIN_CANVAS_PROFILES.get(proc_low)
    if prof is None:
        return False
    prefixes = prof.get("class_prefixes") or ()
    return not prefixes or any((class_name or "").startswith(p) for p in prefixes)


def resolve_canvas_point(
    kind: str,
    process_name: str,
    class_name: str,
    window_rect: Rect,
    matched_rule: Optional[Mapping[str, Any]] = None,
) -> Optional[Tuple[int, int]]:
    """Resolve a relative click coordinate for 'focus' or 'blur' on canvas-rendered apps."""
    key = "focus_point" if kind == "focus" else "blur_point"
    if matched_rule is not None:
        rel_pt = _validate_rel_point(matched_rule.get(key))
        if rel_pt is not None:
            return _map_rel_point(rel_pt, window_rect)

    proc_low = (process_name or "").strip().lower()
    prof = BUILTIN_CANVAS_PROFILES.get(proc_low)
    if prof is None:
        return None
    prefixes = prof.get("class_prefixes") or ()
    if prefixes and not any((class_name or "").startswith(p) for p in prefixes):
        return None
    wide = window_rect.width >= 700
    rel_key = f"{kind}_rel_{'wide' if wide else 'narrow'}"
    rel_pt = _validate_rel_point(prof.get(rel_key))
    if rel_pt is None:
        return None
    return _map_rel_point(rel_pt, window_rect)


def is_switcher_window(class_name: str, title: str = "") -> bool:
    cls = (class_name or "").strip()
    if cls in SWITCHER_WINDOW_CLASSES:
        return True
    if cls == "Windows.UI.Core.CoreWindow":
        t = (title or "").strip().lower()
        if "task switching" in t or "任务切换" in t:
            return True
    return False


def is_ignored_desktop_window(class_name: str) -> bool:
    return (class_name or "").strip() in IGNORED_DESKTOP_CLASSES


def is_terminal_window(process_name: str, class_name: str) -> bool:
    if (process_name or "").strip().lower() in TERMINAL_PROCESSES:
        return True
    return (class_name or "").strip() in TERMINAL_CLASSES


def _is_editable_document(cand: FocusCandidate) -> bool:
    # Chromium/Electron RootWebArea reports ro=True with Value+TextEdit patterns available.
    if cand.is_read_only:
        return False
    role = (cand.aria_role or "").strip().lower()
    if role in _EDITABLE_ARIA_ROLES:
        return True
    if cand.is_text_edit_pattern_available:
        return True
    if cand.is_value_pattern_available:
        return True
    if (cand.class_name or "").strip() in EDITOR_CLASSES:
        return True
    if (cand.process_name or "").strip().lower() in EDITOR_PROCESSES:
        return True
    return False


def is_editable_focused_element(cand: FocusCandidate, window_rect: Optional[Rect] = None) -> bool:
    """Return True if the currently focused UIA element is already an editable input."""
    if not cand.is_enabled or cand.is_offscreen or cand.is_password or cand.is_read_only:
        return False
    if cand.control_type == UIA_EditControlTypeId:
        return True
    if cand.control_type == UIA_DocumentControlTypeId:
        return _is_editable_document(cand)
    return False


def _combined_text(cand: FocusCandidate) -> str:
    return " ".join(
        p.strip().lower()
        for p in (cand.name, cand.automation_id, cand.class_name)
        if p and p.strip()
    )


def _has_any_keyword(text: str, keywords: Sequence[str]) -> bool:
    return any(k in text for k in keywords)


def is_excluded_input_candidate(cand: FocusCandidate, window_rect: Rect) -> bool:
    if cand.control_type not in (UIA_EditControlTypeId, UIA_DocumentControlTypeId):
        return True
    if (
        not cand.is_enabled
        or not cand.is_focusable
        or cand.is_offscreen
        or cand.is_password
        or cand.is_read_only
    ):
        return True
    if cand.rect.width < 24 or cand.rect.height < 14:
        return True
    if window_rect.width <= 0 or window_rect.height <= 0:
        return True

    cx, cy = cand.rect.center
    if not window_rect.contains(cx, cy):
        return True

    rel_y = (cy - window_rect.top) / float(window_rect.height)
    rel_w = cand.rect.width / float(window_rect.width)
    rel_h = cand.rect.height / float(window_rect.height)
    proc = (cand.process_name or "").strip().lower()
    text = _combined_text(cand)
    role = (cand.aria_role or "").strip().lower()

    if _has_any_keyword(text, _OMNIBOX_KEYWORDS):
        return True
    if proc in BROWSER_PROCESSES and rel_y < 0.11 and cand.rect.height < 48:
        return True

    if proc == "explorer.exe" and (rel_y < 0.16 or _has_any_keyword(text, _EXPLORER_BAR_KEYWORDS)):
        return True

    if cand.control_type == UIA_DocumentControlTypeId:
        if not _is_editable_document(cand):
            return True
        if (
            proc in BROWSER_PROCESSES
            and (rel_w * rel_h > 0.90 or (rel_w > 0.90 and rel_h > 0.90))
            and not cand.is_value_pattern_available
            and not cand.is_text_edit_pattern_available
            and role != "textbox"
        ):
            return True

    return False


def score_input_candidate(
    cand: FocusCandidate,
    window_rect: Rect,
    *,
    allow_search: bool = False,
) -> Optional[float]:
    """Score a UIA candidate input box inside window_rect, or None if excluded."""
    if is_excluded_input_candidate(cand, window_rect):
        return None

    cx, cy = cand.rect.center
    rel_x = (cx - window_rect.left) / float(window_rect.width)
    rel_y = (cy - window_rect.top) / float(window_rect.height)
    rel_w = cand.rect.width / float(window_rect.width)
    role = (cand.aria_role or "").strip().lower()
    text = _combined_text(cand)

    if cand.control_type == UIA_EditControlTypeId or role == "textbox" or cand.is_text_edit_pattern_available:
        score = 15.0
    else:
        score = 5.0

    if _has_any_keyword(text, _CHAT_KEYWORDS):
        score += 40.0
    elif _has_any_keyword(text, _SEARCH_KEYWORDS):
        if allow_search:
            score -= 10.0
        elif rel_y >= 0.20 and rel_w >= 0.28:
            score -= 15.0
        else:
            score -= 35.0

    if rel_y >= 0.55:
        score += 25.0
    elif 0.25 <= rel_y < 0.55:
        score += 10.0
    elif rel_y <= 0.15:
        score -= 25.0

    if cand.rect.height >= 44:
        score += 20.0
    if cand.rect.width >= 260 or rel_w >= 0.35:
        score += 15.0

    if rel_x < 0.28 and rel_w < 0.30 and rel_y < 0.30:
        score -= 20.0
    elif rel_x >= 0.25 or rel_w >= 0.40:
        score += 15.0

    return score


def pick_best_input_candidate(
    candidates: Sequence[FocusCandidate],
    window_rect: Rect,
    min_score: Optional[float] = None,
    *,
    allow_search: bool = False,
) -> Optional[FocusCandidate]:
    threshold = (0.0 if allow_search else 10.0) if min_score is None else float(min_score)
    best: Optional[FocusCandidate] = None
    best_score: float = threshold
    for cand in candidates:
        sc = score_input_candidate(cand, window_rect, allow_search=allow_search)
        if sc is None:
            continue
        if best is None:
            if sc >= threshold:
                best = cand
                best_score = sc
        elif sc > best_score:
            best = cand
            best_score = sc
    return best


def compute_safe_click_point(cand_rect: Rect, window_rect: Rect) -> Optional[Tuple[int, int]]:
    """Compute an interior click point avoiding right/bottom Send, Emoji, or Clear icons."""
    win_l = window_rect.left + 4
    win_t = window_rect.top + 4
    win_r = window_rect.right - 4
    win_b = window_rect.bottom - 4

    left = max(cand_rect.left, win_l)
    top = max(cand_rect.top, win_t)
    right = min(cand_rect.right, win_r)
    bottom = min(cand_rect.bottom, win_b)
    if right <= left or bottom <= top:
        return None

    w = right - left
    h = bottom - top
    x_off = min(w // 2, max(16, int(w * 0.35)))
    y_off = min(h // 2, max(16, int(h * 0.40))) if h >= 52 else h // 2
    x = max(left, min(right - 1, left + x_off))
    y = max(top, min(bottom - 1, top + y_off))
    return (x, y)


def is_safe_blur_element(
    cand: FocusCandidate,
    window_rect: Rect,
    point: Tuple[int, int],
) -> bool:
    """Return True only if clicking point on cand will safely blur without triggering actions."""
    if cand.control_type not in SAFE_BLUR_CONTROL_TYPES:
        return False
    if cand.control_type == UIA_DocumentControlTypeId and _is_editable_document(cand):
        return False
    if window_rect.width <= 0 or window_rect.height <= 0:
        return False
    px, py = point
    if not window_rect.contains(px, py):
        return False
    rel_x = (px - window_rect.left) / float(window_rect.width)
    rel_y = (py - window_rect.top) / float(window_rect.height)
    # Never click top-right window caption buttons (min/max/close).
    if rel_y < 0.08 and rel_x > 0.78:
        return False
    # Never click browser tab strip.
    proc = (cand.process_name or "").strip().lower()
    if proc in BROWSER_PROCESSES and rel_y < 0.07:
        return False
    return True


def generate_blur_probe_points(
    window_rect: Rect,
    focused_rect: Optional[Rect],
    process_name: str = "",
) -> List[Tuple[int, int]]:
    """Generate candidate neutral interior points strictly outside focused_rect."""
    win_l = window_rect.left + 8
    win_t = window_rect.top + 8
    win_r = window_rect.right - 9
    win_b = window_rect.bottom - 9
    if win_r <= win_l or win_b <= win_t:
        return []

    w = window_rect.width
    h = window_rect.height
    proc_low = (process_name or "").strip().lower()
    is_browser = proc_low in BROWSER_PROCESSES

    raw_points: List[Tuple[int, int]] = [
        # Interior margin points first: avoid Electron drag titlebars (0.045),
        # composer wrappers (adjacent to focused_rect), and center video play/pause (0.50, 0.50).
        (window_rect.left + int(w * 0.20), window_rect.top + int(h * 0.50)),
        (window_rect.left + int(w * 0.82), window_rect.top + int(h * 0.25)),
        (window_rect.left + int(w * 0.12), window_rect.top + int(h * 0.25)),
        (window_rect.left + int(w * 0.50), window_rect.top + int(h * 0.25)),
    ]
    if focused_rect is not None and focused_rect.width > 0 and focused_rect.height > 0:
        # Spots immediately outside the focused box as secondary fallback
        raw_points.extend(
            [
                (focused_rect.left - 32, (focused_rect.top + focused_rect.bottom) // 2),
                ((focused_rect.left + focused_rect.right) // 2, focused_rect.top - 36),
                (focused_rect.left + 24, focused_rect.top - 36),
                (focused_rect.right + 32, (focused_rect.top + focused_rect.bottom) // 2),
            ]
        )

    # General neutral window margins / header spots
    header_ry = 0.14 if is_browser else 0.045
    raw_points.extend(
        [
            (window_rect.left + int(w * 0.50), window_rect.top + int(h * header_ry)),
            (window_rect.left + int(w * 0.30), window_rect.top + int(h * header_ry)),
            (window_rect.left + int(w * 0.03), window_rect.top + int(h * 0.50)),
            (window_rect.left + int(w * 0.97), window_rect.top + int(h * 0.50)),
            (window_rect.left + int(w * 0.08), window_rect.top + int(h * 0.85)),
        ]
    )

    excl = None
    if focused_rect is not None and focused_rect.width > 0 and focused_rect.height > 0:
        excl = Rect(
            focused_rect.left - 4,
            focused_rect.top - 4,
            focused_rect.right + 4,
            focused_rect.bottom + 4,
        )

    out: List[Tuple[int, int]] = []
    for px, py in raw_points:
        if not (win_l <= px <= win_r and win_t <= py <= win_b):
            continue
        rel_x = (px - window_rect.left) / float(w)
        rel_y = (py - window_rect.top) / float(h)
        if rel_y < 0.08 and rel_x > 0.78:
            continue
        if is_browser and rel_y < 0.07:
            continue
        if excl is not None and excl.contains(px, py):
            continue
        if any(abs(px - ox) + abs(py - oy) < 12 for ox, oy in out):
            continue
        out.append((px, py))
    return out


def _sleep_cancellable(seconds: float, cancel_event: Optional[threading.Event]) -> bool:
    """Sleep up to seconds; return True if cancelled."""
    if seconds <= 0:
        return bool(cancel_event is not None and cancel_event.is_set())
    if cancel_event is not None:
        return cancel_event.wait(seconds)
    time.sleep(seconds)
    return False


# ---------------------------------------------------------------------------
# Backends (Noop + Win32/UIA COM ctypes)
# ---------------------------------------------------------------------------


class _NoopFocusBackend:
    enabled = False

    @contextlib.contextmanager
    def dpi_scope(self) -> Iterator[None]:
        yield

    @contextlib.contextmanager
    def uia_session(self) -> Iterator[None]:
        yield

    def get_foreground_hwnd(self) -> int:
        return 0

    def get_window_class(self, hwnd: int) -> str:
        return ""

    def get_window_title(self, hwnd: int) -> str:
        return ""

    def get_window_rect(self, hwnd: int) -> Rect:
        return Rect(0, 0, 0, 0)

    def get_window_process(self, hwnd: int) -> Tuple[int, str]:
        return (0, "")

    def is_minimized(self, hwnd: int) -> bool:
        return False

    def get_gui_thread_info(self, hwnd: int) -> GuiThreadInfo:
        return GuiThreadInfo()

    def cancel_menu_mode(self, hwnd: int) -> None:
        return None

    def activate_window(self, hwnd: int) -> bool:
        return False

    def wake_uia_tree(self, hwnd: int) -> None:
        return None

    def get_focused_element(self) -> Optional[FocusCandidate]:
        return None

    def get_element_at_point(self, x: int, y: int) -> Optional[FocusCandidate]:
        return None

    def find_input_candidates(self, hwnd: int) -> List[FocusCandidate]:
        return []

    def find_interactive_elements(self, hwnd: int, max_elements: int = 180) -> List[InteractiveElement]:
        return []

    def release_candidates(self, candidates: Sequence[FocusCandidate]) -> None:
        return None

    def uia_set_focus(self, cand: FocusCandidate) -> bool:
        return False

    def uia_blur_to_window(self, hwnd: int) -> bool:
        return False

    def focus_child_hwnd(self, top_hwnd: int, child_hwnd: int) -> bool:
        return False

    def focus_known_child_hwnd(self, top_hwnd: int) -> bool:
        return False

    def is_point_in_window(self, x: int, y: int, hwnd: int) -> bool:
        return False

    def safe_click_and_restore(self, x: int, y: int) -> bool:
        return False

    def list_visible_windows(self) -> List[Dict[str, Any]]:
        return []


def _make_guid(guid_str: str) -> _GUID:
    g = _GUID()
    ctypes.memmove(byref(g), uuid.UUID(guid_str).bytes_le, 16)
    return g


def _vtable_fn(obj_ptr: c_void_p, index: int, restype, *argtypes):
    vtable = ctypes.cast(obj_ptr, POINTER(POINTER(c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return fn_type(vtable[index])


def _com_release(obj_ptr: Optional[c_void_p]) -> None:
    if obj_ptr and obj_ptr.value:
        try:
            rel = _vtable_fn(obj_ptr, _VTBL_RELEASE, c_uint32)
            rel(obj_ptr)
        except Exception:
            pass


class _Win32UiaFocusBackend:
    enabled = True

    def __init__(self, logger: Optional[logging.Logger] = None) -> None:
        self.logger = logger or logging.getLogger("misay.focus")
        self._user32 = ctypes.WinDLL("user32", use_last_error=True)
        self._kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
        self._ole32 = ctypes.WinDLL("ole32")
        self._oleaut32 = ctypes.WinDLL("oleaut32")
        self._tls = threading.local()
        self._configure_prototypes()

    def _configure_prototypes(self) -> None:
        u = self._user32
        k = self._kernel32
        o = self._ole32
        oa = self._oleaut32

        u.GetForegroundWindow.restype = c_void_p
        u.GetForegroundWindow.argtypes = []
        u.GetClassNameW.restype = c_int
        u.GetClassNameW.argtypes = [c_void_p, c_wchar_p, c_int]
        u.GetWindowTextLengthW.restype = c_int
        u.GetWindowTextLengthW.argtypes = [c_void_p]
        u.GetWindowTextW.restype = c_int
        u.GetWindowTextW.argtypes = [c_void_p, c_wchar_p, c_int]
        u.GetWindowRect.restype = c_bool
        u.GetWindowRect.argtypes = [c_void_p, POINTER(_RECT)]
        u.GetWindowThreadProcessId.restype = c_uint32
        u.GetWindowThreadProcessId.argtypes = [c_void_p, POINTER(c_uint32)]
        u.IsIconic.restype = c_bool
        u.IsIconic.argtypes = [c_void_p]
        u.IsWindow.restype = c_bool
        u.IsWindow.argtypes = [c_void_p]
        u.IsWindowVisible.restype = c_bool
        u.IsWindowVisible.argtypes = [c_void_p]
        u.IsWindowEnabled.restype = c_bool
        u.IsWindowEnabled.argtypes = [c_void_p]
        u.GetGUIThreadInfo.restype = c_bool
        u.GetGUIThreadInfo.argtypes = [c_uint32, POINTER(_GUITHREADINFO)]
        u.PostMessageW.restype = c_bool
        u.PostMessageW.argtypes = [c_void_p, c_uint32, c_void_p, c_void_p]
        u.SendMessageTimeoutW.restype = c_void_p
        u.SendMessageTimeoutW.argtypes = [
            c_void_p,
            c_uint32,
            c_void_p,
            c_void_p,
            c_uint32,
            c_uint32,
            POINTER(c_void_p),
        ]
        u.AttachThreadInput.restype = c_bool
        u.AttachThreadInput.argtypes = [c_uint32, c_uint32, c_bool]
        u.SetForegroundWindow.restype = c_bool
        u.SetForegroundWindow.argtypes = [c_void_p]
        u.BringWindowToTop.restype = c_bool
        u.BringWindowToTop.argtypes = [c_void_p]
        u.SetFocus.restype = c_void_p
        u.SetFocus.argtypes = [c_void_p]
        u.WindowFromPoint.restype = c_void_p
        u.WindowFromPoint.argtypes = [_POINT]
        u.GetAncestor.restype = c_void_p
        u.GetAncestor.argtypes = [c_void_p, c_uint32]
        u.GetCursorPos.restype = c_bool
        u.GetCursorPos.argtypes = [POINTER(_POINT)]
        u.SetCursorPos.restype = c_bool
        u.SetCursorPos.argtypes = [c_int, c_int]
        u.SendInput.restype = c_uint32
        u.SendInput.argtypes = [c_uint32, POINTER(_INPUT), c_int32]

        if hasattr(u, "SetThreadDpiAwarenessContext"):
            u.SetThreadDpiAwarenessContext.restype = c_void_p
            u.SetThreadDpiAwarenessContext.argtypes = [c_void_p]

        k.GetCurrentThreadId.restype = c_uint32
        k.GetCurrentThreadId.argtypes = []
        k.OpenProcess.restype = c_void_p
        k.OpenProcess.argtypes = [c_uint32, c_bool, c_uint32]
        k.QueryFullProcessImageNameW.restype = c_bool
        k.QueryFullProcessImageNameW.argtypes = [
            c_void_p, c_uint32, c_wchar_p, POINTER(c_uint32)
        ]
        k.CloseHandle.restype = c_bool
        k.CloseHandle.argtypes = [c_void_p]

        o.CoInitializeEx.restype = c_int32
        o.CoInitializeEx.argtypes = [c_void_p, c_uint32]
        o.CoUninitialize.restype = None
        o.CoUninitialize.argtypes = []
        o.CoCreateInstance.restype = c_int32
        o.CoCreateInstance.argtypes = [
            POINTER(_GUID), c_void_p, c_uint32, POINTER(_GUID), POINTER(c_void_p)
        ]

        oa.SysFreeString.restype = None
        oa.SysFreeString.argtypes = [c_void_p]
        oa.VariantClear.restype = c_int32
        oa.VariantClear.argtypes = [POINTER(_VARIANT)]

    @contextlib.contextmanager
    def dpi_scope(self) -> Iterator[None]:
        prev_ctx = None
        setter = getattr(self._user32, "SetThreadDpiAwarenessContext", None)
        if setter is not None:
            try:
                prev_ctx = setter(DPI_AWARENESS_CONTEXT_PER_MONITOR_AWARE_V2)
            except Exception:
                prev_ctx = None
        try:
            yield
        finally:
            if setter is not None and prev_ctx:
                try:
                    setter(prev_ctx)
                except Exception:
                    pass

    @contextlib.contextmanager
    def uia_session(self) -> Iterator[None]:
        depth = getattr(self._tls, "depth", 0)
        if depth > 0:
            self._tls.depth = depth + 1
            try:
                yield
            finally:
                self._tls.depth -= 1
            return

        hr = self._ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
        should_uninit = hr in (0, 1)
        uia_ptr = c_void_p()
        if hr in (0, 1, RPC_E_CHANGED_MODE):
            uia_ptr = self._create_uia()
        self._tls.depth = 1
        self._tls.uia = uia_ptr
        try:
            yield
        finally:
            self._tls.depth = 0
            self._tls.uia = None
            _com_release(uia_ptr)
            if should_uninit:
                try:
                    self._ole32.CoUninitialize()
                except Exception:
                    pass

    def _create_uia(self) -> c_void_p:
        iid = _make_guid(IID_IUIAutomation)
        iid2 = _make_guid(IID_IUIAutomation2)
        for clsid_str in (CLSID_CUIAutomation8, CLSID_CUIAutomation):
            clsid = _make_guid(clsid_str)
            ptr = c_void_p()
            hr = self._ole32.CoCreateInstance(
                byref(clsid), None, CLSCTX_INPROC_SERVER, byref(iid), byref(ptr)
            )
            if hr == 0 and ptr.value:
                ptr2 = c_void_p()
                try:
                    qi = _vtable_fn(ptr, 0, c_int32, POINTER(_GUID), POINTER(c_void_p))
                    if qi(ptr, byref(iid2), byref(ptr2)) == 0 and ptr2.value:
                        put_conn = _vtable_fn(ptr2, _VTBL_UIA2_PUT_CONNECTION_TIMEOUT, c_int32, c_uint32)
                        put_tx = _vtable_fn(ptr2, _VTBL_UIA2_PUT_TRANSACTION_TIMEOUT, c_int32, c_uint32)
                        put_conn(ptr2, _UIA_CONNECTION_TIMEOUT_MS)
                        put_tx(ptr2, _UIA_TRANSACTION_TIMEOUT_MS)
                except Exception:
                    pass
                finally:
                    _com_release(ptr2)
                return ptr
        return c_void_p()

    def _get_uia(self) -> Optional[c_void_p]:
        ptr = getattr(self._tls, "uia", None)
        return ptr if (ptr is not None and ptr.value) else None

    def get_foreground_hwnd(self) -> int:
        try:
            return int(self._user32.GetForegroundWindow() or 0)
        except Exception:
            return 0

    def get_window_class(self, hwnd: int) -> str:
        if not hwnd:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(256)
            n = self._user32.GetClassNameW(c_void_p(hwnd), buf, 256)
            return buf.value if n > 0 else ""
        except Exception:
            return ""

    def get_window_title(self, hwnd: int) -> str:
        if not hwnd:
            return ""
        try:
            length = self._user32.GetWindowTextLengthW(c_void_p(hwnd))
            if length <= 0:
                return ""
            buf = ctypes.create_unicode_buffer(length + 1)
            self._user32.GetWindowTextW(c_void_p(hwnd), buf, length + 1)
            return buf.value
        except Exception:
            return ""

    def get_window_rect(self, hwnd: int) -> Rect:
        if not hwnd:
            return Rect(0, 0, 0, 0)
        rc = _RECT()
        try:
            if self._user32.GetWindowRect(c_void_p(hwnd), byref(rc)):
                return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
        except Exception:
            pass
        return Rect(0, 0, 0, 0)

    def _process_name_for_pid(self, pid: int) -> str:
        if pid <= 0:
            return ""
        hproc = self._kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
        if not hproc:
            return ""
        try:
            buf = ctypes.create_unicode_buffer(512)
            size = c_uint32(512)
            if self._kernel32.QueryFullProcessImageNameW(hproc, 0, buf, byref(size)):
                return os.path.basename(buf.value).lower()
        except Exception:
            pass
        finally:
            self._kernel32.CloseHandle(hproc)
        return ""

    def get_window_process(self, hwnd: int) -> Tuple[int, str]:
        if not hwnd:
            return (0, "")
        pid = c_uint32(0)
        try:
            self._user32.GetWindowThreadProcessId(c_void_p(hwnd), byref(pid))
        except Exception:
            return (0, "")
        pid_i = int(pid.value)
        return (pid_i, self._process_name_for_pid(pid_i))

    def is_minimized(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        try:
            return bool(self._user32.IsIconic(c_void_p(hwnd)))
        except Exception:
            return False

    def get_gui_thread_info(self, hwnd: int) -> GuiThreadInfo:
        if not hwnd:
            return GuiThreadInfo()
        pid = c_uint32(0)
        tid = self._user32.GetWindowThreadProcessId(c_void_p(hwnd), byref(pid))
        if not tid:
            return GuiThreadInfo()
        info = _GUITHREADINFO()
        info.cbSize = sizeof(_GUITHREADINFO)
        try:
            if not self._user32.GetGUIThreadInfo(tid, byref(info)):
                return GuiThreadInfo()
            return GuiThreadInfo(
                flags=int(info.flags),
                hwnd_active=int(info.hwndActive or 0),
                hwnd_focus=int(info.hwndFocus or 0),
                hwnd_caret=int(info.hwndCaret or 0),
                caret_rect=Rect(
                    int(info.rcCaret.left),
                    int(info.rcCaret.top),
                    int(info.rcCaret.right),
                    int(info.rcCaret.bottom),
                ),
            )
        except Exception:
            return GuiThreadInfo()

    def cancel_menu_mode(self, hwnd: int) -> None:
        if not hwnd:
            return
        try:
            self._user32.PostMessageW(c_void_p(hwnd), WM_CANCELMODE, None, None)
        except Exception:
            pass

    def wake_uia_tree(self, hwnd: int) -> None:
        if not hwnd:
            return
        res_obj = c_void_p()
        try:
            self._user32.SendMessageTimeoutW(
                c_void_p(hwnd),
                WM_GETOBJECT,
                None,
                c_void_p(OBJID_UIA_ROOT),
                SMTO_ABORTIFHUNG,
                250,
                byref(res_obj),
            )
        except Exception:
            pass

    def _with_attached_threads(self, target_hwnd: int, fn) -> bool:
        if not target_hwnd or not self._user32.IsWindow(c_void_p(target_hwnd)):
            return False
        cur_tid = self._kernel32.GetCurrentThreadId()
        fg_hwnd = self.get_foreground_hwnd()
        fg_tid = (
            self._user32.GetWindowThreadProcessId(c_void_p(fg_hwnd), None) if fg_hwnd else 0
        )
        tgt_tid = self._user32.GetWindowThreadProcessId(c_void_p(target_hwnd), None)
        attached: List[int] = []
        try:
            for tid in dict.fromkeys((fg_tid, tgt_tid)):
                if tid and tid != cur_tid:
                    if self._user32.AttachThreadInput(cur_tid, tid, True):
                        attached.append(tid)
            return bool(fn())
        except Exception:
            return False
        finally:
            for tid in reversed(attached):
                try:
                    self._user32.AttachThreadInput(cur_tid, tid, False)
                except Exception:
                    pass

    def activate_window(self, hwnd: int) -> bool:
        def _do() -> bool:
            h = c_void_p(hwnd)
            ok = bool(self._user32.SetForegroundWindow(h))
            self._user32.BringWindowToTop(h)
            self._user32.SetFocus(h)
            return ok or self.get_foreground_hwnd() == hwnd

        return self._with_attached_threads(hwnd, _do)

    def focus_child_hwnd(self, top_hwnd: int, child_hwnd: int) -> bool:
        if not child_hwnd or not self._user32.IsWindow(c_void_p(child_hwnd)):
            return False
        return self._with_attached_threads(
            top_hwnd, lambda: bool(self._user32.SetFocus(c_void_p(child_hwnd)))
        )

    def focus_known_child_hwnd(self, top_hwnd: int) -> bool:
        if not top_hwnd:
            return False
        matched: List[int] = []
        enum_proc_t = ctypes.WINFUNCTYPE(c_bool, c_void_p, c_void_p)

        def _cb(child, _lparam) -> bool:
            if not self._user32.IsWindowVisible(child) or not self._user32.IsWindowEnabled(child):
                return True
            ch = int(child or 0)
            cls = self.get_window_class(ch)
            if cls in KNOWN_FOCUS_CHILD_CLASSES:
                matched.append(ch)
                return False
            return True

        try:
            self._user32.EnumChildWindows(c_void_p(top_hwnd), enum_proc_t(_cb), None)
        except Exception:
            return False
        if not matched:
            return False
        return self.focus_child_hwnd(top_hwnd, matched[0])

    # ---- UIA helpers ----

    def _get_bstr_prop(self, elem: c_void_p, slot: int) -> str:
        bstr = c_void_p()
        try:
            fn = _vtable_fn(elem, slot, c_int32, POINTER(c_void_p))
            if fn(elem, byref(bstr)) == 0 and bstr.value:
                return ctypes.wstring_at(bstr.value)
        except Exception:
            pass
        finally:
            if bstr.value:
                self._oleaut32.SysFreeString(bstr)
        return ""

    def _get_i32_prop(self, elem: c_void_p, slot: int, default: int = 0) -> int:
        val = c_int32(default)
        try:
            fn = _vtable_fn(elem, slot, c_int32, POINTER(c_int32))
            if fn(elem, byref(val)) == 0:
                return int(val.value)
        except Exception:
            pass
        return default

    def _get_bool_prop(self, elem: c_void_p, slot: int, default: bool = False) -> bool:
        val = c_int32(1 if default else 0)
        try:
            fn = _vtable_fn(elem, slot, c_int32, POINTER(c_int32))
            if fn(elem, byref(val)) == 0:
                return bool(val.value)
        except Exception:
            pass
        return default

    def _get_variant_bool_prop(self, elem: c_void_p, prop_id: int, default: bool = False) -> bool:
        var = _VARIANT()
        try:
            fn = _vtable_fn(
                elem, _VTBL_ELEM_GET_CURRENT_PROPERTY_VALUE, c_int32, c_int32, POINTER(_VARIANT)
            )
            if fn(elem, prop_id, byref(var)) == 0 and var.vt == VT_BOOL:
                return var.u.boolVal != 0
        except Exception:
            pass
        finally:
            self._oleaut32.VariantClear(byref(var))
        return default

    def _get_rect_prop(self, elem: c_void_p) -> Rect:
        rc = _RECT()
        try:
            fn = _vtable_fn(elem, _VTBL_ELEM_GET_BOUNDING_RECTANGLE, c_int32, POINTER(_RECT))
            if fn(elem, byref(rc)) == 0:
                return Rect(int(rc.left), int(rc.top), int(rc.right), int(rc.bottom))
        except Exception:
            pass
        return Rect(0, 0, 0, 0)

    def _get_hwnd_prop(self, elem: c_void_p) -> int:
        val = c_void_p()
        try:
            fn = _vtable_fn(elem, _VTBL_ELEM_GET_NATIVE_WINDOW_HANDLE, c_int32, POINTER(c_void_p))
            if fn(elem, byref(val)) == 0:
                return int(val.value or 0)
        except Exception:
            pass
        return 0

    def _read_candidate(
        self,
        elem: c_void_p,
        *,
        keep_handle: bool = False,
        process_name: str = "",
    ) -> FocusCandidate:
        pid = self._get_i32_prop(elem, _VTBL_ELEM_GET_PROCESS_ID, 0)
        proc = process_name or self._process_name_for_pid(pid)
        return FocusCandidate(
            control_type=self._get_i32_prop(elem, _VTBL_ELEM_GET_CONTROL_TYPE, 0),
            name=self._get_bstr_prop(elem, _VTBL_ELEM_GET_NAME),
            automation_id=self._get_bstr_prop(elem, _VTBL_ELEM_GET_AUTOMATION_ID),
            class_name=self._get_bstr_prop(elem, _VTBL_ELEM_GET_CLASS_NAME),
            aria_role=self._get_bstr_prop(elem, _VTBL_ELEM_GET_ARIA_ROLE),
            rect=self._get_rect_prop(elem),
            is_enabled=self._get_bool_prop(elem, _VTBL_ELEM_GET_IS_ENABLED, False),
            is_focusable=self._get_bool_prop(elem, _VTBL_ELEM_GET_IS_KEYBOARD_FOCUSABLE, False),
            is_offscreen=self._get_bool_prop(elem, _VTBL_ELEM_GET_IS_OFFSCREEN, False),
            is_password=self._get_bool_prop(elem, _VTBL_ELEM_GET_IS_PASSWORD, False),
            has_keyboard_focus=self._get_bool_prop(elem, _VTBL_ELEM_GET_HAS_KEYBOARD_FOCUS, False),
            is_read_only=self._get_variant_bool_prop(elem, UIA_ValueIsReadOnlyPropertyId, False),
            is_value_pattern_available=self._get_variant_bool_prop(
                elem, UIA_IsValuePatternAvailablePropertyId, False
            ),
            is_text_edit_pattern_available=self._get_variant_bool_prop(
                elem, UIA_IsTextEditPatternAvailablePropertyId, False
            ),
            native_hwnd=self._get_hwnd_prop(elem),
            process_name=proc,
            process_id=pid,
            handle=elem if keep_handle else None,
        )

    def _create_i4_cond(self, uia: c_void_p, prop_id: int, value: int) -> c_void_p:
        var = _VARIANT()
        var.vt = VT_I4
        var.u.lVal = int(value)
        cond = c_void_p()
        fn = _vtable_fn(
            uia, _VTBL_UIA_CREATE_PROPERTY_CONDITION, c_int32, c_int32, _VARIANT, POINTER(c_void_p)
        )
        hr = fn(uia, prop_id, var, byref(cond))
        return cond if (hr == 0 and cond.value) else c_void_p()

    def _create_bool_cond(self, uia: c_void_p, prop_id: int, value: bool) -> c_void_p:
        var = _VARIANT()
        var.vt = VT_BOOL
        var.u.boolVal = VARIANT_TRUE if value else VARIANT_FALSE
        cond = c_void_p()
        fn = _vtable_fn(
            uia, _VTBL_UIA_CREATE_PROPERTY_CONDITION, c_int32, c_int32, _VARIANT, POINTER(c_void_p)
        )
        hr = fn(uia, prop_id, var, byref(cond))
        return cond if (hr == 0 and cond.value) else c_void_p()

    def _combine_cond(self, uia: c_void_p, slot: int, c1: c_void_p, c2: c_void_p) -> c_void_p:
        out = c_void_p()
        fn = _vtable_fn(uia, slot, c_int32, c_void_p, c_void_p, POINTER(c_void_p))
        hr = fn(uia, c1, c2, byref(out))
        return out if (hr == 0 and out.value) else c_void_p()

    def get_focused_element(self) -> Optional[FocusCandidate]:
        uia = self._get_uia()
        if uia is None:
            return None
        elem = c_void_p()
        try:
            fn = _vtable_fn(uia, _VTBL_UIA_GET_FOCUSED_ELEMENT, c_int32, POINTER(c_void_p))
            if fn(uia, byref(elem)) != 0 or not elem.value:
                return None
            return self._read_candidate(elem, keep_handle=False)
        except Exception:
            return None
        finally:
            _com_release(elem)

    def get_element_at_point(self, x: int, y: int) -> Optional[FocusCandidate]:
        uia = self._get_uia()
        if uia is None:
            return None
        elem = c_void_p()
        try:
            fn = _vtable_fn(
                uia, _VTBL_UIA_ELEMENT_FROM_POINT, c_int32, _POINT, POINTER(c_void_p)
            )
            if fn(uia, _POINT(int(x), int(y)), byref(elem)) != 0 or not elem.value:
                return None
            return self._read_candidate(elem, keep_handle=False)
        except Exception:
            return None
        finally:
            _com_release(elem)

    def find_input_candidates(self, hwnd: int) -> List[FocusCandidate]:
        uia = self._get_uia()
        if uia is None or not hwnd:
            return []
        _, proc_name = self.get_window_process(hwnd)
        root = c_void_p()
        c_edit = c_void_p()
        c_doc = c_void_p()
        c_type = c_void_p()
        c_enabled = c_void_p()
        c_focusable = c_void_p()
        c_visible = c_void_p()
        c_a1 = c_void_p()
        c_a2 = c_void_p()
        c_final = c_void_p()
        arr = c_void_p()
        candidates: List[FocusCandidate] = []
        try:
            efh = _vtable_fn(
                uia, _VTBL_UIA_ELEMENT_FROM_HANDLE, c_int32, c_void_p, POINTER(c_void_p)
            )
            if efh(uia, c_void_p(hwnd), byref(root)) != 0 or not root.value:
                return []

            c_edit = self._create_i4_cond(uia, UIA_ControlTypePropertyId, UIA_EditControlTypeId)
            c_doc = self._create_i4_cond(uia, UIA_ControlTypePropertyId, UIA_DocumentControlTypeId)
            c_enabled = self._create_bool_cond(uia, UIA_IsEnabledPropertyId, True)
            c_focusable = self._create_bool_cond(uia, UIA_IsKeyboardFocusablePropertyId, True)
            c_visible = self._create_bool_cond(uia, UIA_IsOffscreenPropertyId, False)
            if not (c_edit.value and c_doc.value and c_enabled.value and c_focusable.value and c_visible.value):
                return []

            c_type = self._combine_cond(uia, _VTBL_UIA_CREATE_OR_CONDITION, c_edit, c_doc)
            c_a1 = self._combine_cond(uia, _VTBL_UIA_CREATE_AND_CONDITION, c_type, c_enabled) if c_type.value else c_void_p()
            c_a2 = self._combine_cond(uia, _VTBL_UIA_CREATE_AND_CONDITION, c_a1, c_focusable) if c_a1.value else c_void_p()
            c_final = self._combine_cond(uia, _VTBL_UIA_CREATE_AND_CONDITION, c_a2, c_visible) if c_a2.value else c_void_p()
            if not c_final.value:
                return []

            find_all = _vtable_fn(
                root, _VTBL_ELEM_FIND_ALL, c_int32, c_int32, c_void_p, POINTER(c_void_p)
            )
            if find_all(root, TreeScope_Descendants, c_final, byref(arr)) != 0 or not arr.value:
                return []

            length = c_int32(0)
            get_len = _vtable_fn(arr, _VTBL_ARR_GET_LENGTH, c_int32, POINTER(c_int32))
            if get_len(arr, byref(length)) != 0:
                return []
            count = min(_MAX_UIA_CANDIDATES, max(0, int(length.value)))
            get_elem = _vtable_fn(arr, _VTBL_ARR_GET_ELEMENT, c_int32, c_int32, POINTER(c_void_p))
            for i in range(count):
                el = c_void_p()
                if get_elem(arr, i, byref(el)) != 0 or not el.value:
                    continue
                try:
                    candidates.append(
                        self._read_candidate(el, keep_handle=True, process_name=proc_name)
                    )
                except Exception:
                    _com_release(el)
            return candidates
        except Exception as exc:
            self.logger.debug("UIA find_input_candidates failed: %r", exc)
            self.release_candidates(candidates)
            return []
        finally:
            for p in (arr, c_final, c_a2, c_a1, c_visible, c_focusable, c_enabled, c_type, c_doc, c_edit, root):
                _com_release(p)

    def release_candidates(self, candidates: Sequence[FocusCandidate]) -> None:
        for cand in candidates:
            if isinstance(cand.handle, c_void_p):
                _com_release(cand.handle)

    def find_interactive_elements(
        self, hwnd: int, max_elements: int = 180
    ) -> List[InteractiveElement]:
        uia = self._get_uia()
        if uia is None or not hwnd or max_elements <= 0:
            return []
        root = c_void_p()
        arr = c_void_p()
        to_release: List[c_void_p] = []
        elements: List[InteractiveElement] = []
        try:
            efh = _vtable_fn(
                uia, _VTBL_UIA_ELEMENT_FROM_HANDLE, c_int32, c_void_p, POINTER(c_void_p)
            )
            if efh(uia, c_void_p(hwnd), byref(root)) != 0 or not root.value:
                return []

            c_type_or = c_void_p()
            for ct in INTERACTIVE_UIA_CONTROL_TYPES:
                cond = self._create_i4_cond(uia, UIA_ControlTypePropertyId, ct)
                if not cond.value:
                    continue
                to_release.append(cond)
                if not c_type_or.value:
                    c_type_or = cond
                else:
                    combined = self._combine_cond(uia, _VTBL_UIA_CREATE_OR_CONDITION, c_type_or, cond)
                    if not combined.value:
                        continue
                    to_release.append(combined)
                    c_type_or = combined

            c_enabled = self._create_bool_cond(uia, UIA_IsEnabledPropertyId, True)
            if c_enabled.value:
                to_release.append(c_enabled)
            c_visible = self._create_bool_cond(uia, UIA_IsOffscreenPropertyId, False)
            if c_visible.value:
                to_release.append(c_visible)

            if not (c_type_or.value and c_enabled.value and c_visible.value):
                return []

            c_a1 = self._combine_cond(uia, _VTBL_UIA_CREATE_AND_CONDITION, c_type_or, c_enabled)
            if not c_a1.value:
                return []
            to_release.append(c_a1)
            c_final = self._combine_cond(uia, _VTBL_UIA_CREATE_AND_CONDITION, c_a1, c_visible)
            if not c_final.value:
                return []
            to_release.append(c_final)

            find_all = _vtable_fn(
                root, _VTBL_ELEM_FIND_ALL, c_int32, c_int32, c_void_p, POINTER(c_void_p)
            )
            if find_all(root, TreeScope_Descendants, c_final, byref(arr)) != 0 or not arr.value:
                return []

            length = c_int32(0)
            get_len = _vtable_fn(arr, _VTBL_ARR_GET_LENGTH, c_int32, POINTER(c_int32))
            if get_len(arr, byref(length)) != 0:
                return []

            count = min(int(max_elements), max(0, int(length.value)))
            get_elem = _vtable_fn(arr, _VTBL_ARR_GET_ELEMENT, c_int32, c_int32, POINTER(c_void_p))
            for i in range(count):
                el = c_void_p()
                if get_elem(arr, i, byref(el)) != 0 or not el.value:
                    continue
                try:
                    rect = self._get_rect_prop(el)
                    if rect.width <= 0 or rect.height <= 0:
                        continue
                    ctype = self._get_i32_prop(el, _VTBL_ELEM_GET_CONTROL_TYPE, 0)
                    name = self._get_bstr_prop(el, _VTBL_ELEM_GET_NAME).strip()
                    if len(name) > 80:
                        name = name[:79] + "…"
                    elements.append(
                        InteractiveElement(
                            control_type=ctype,
                            name=name,
                            rect=rect,
                            control_kind=UIA_CONTROL_TYPE_NAMES.get(ctype, "control"),
                        )
                    )
                except Exception:
                    pass
                finally:
                    _com_release(el)
            return elements
        except Exception as exc:
            self.logger.debug("UIA find_interactive_elements failed: %r", exc)
            return []
        finally:
            _com_release(arr)
            for p in reversed(to_release):
                _com_release(p)
            _com_release(root)

    def uia_set_focus(self, cand: FocusCandidate) -> bool:
        elem = cand.handle
        if not isinstance(elem, c_void_p) or not elem.value:
            return False
        try:
            fn = _vtable_fn(elem, _VTBL_ELEM_SET_FOCUS, c_int32)
            return fn(elem) == 0
        except Exception:
            return False

    def uia_blur_to_window(self, hwnd: int) -> bool:
        ok = False
        uia = self._get_uia()
        if uia is not None and hwnd:
            root = c_void_p()
            try:
                efh = _vtable_fn(
                    uia, _VTBL_UIA_ELEMENT_FROM_HANDLE, c_int32, c_void_p, POINTER(c_void_p)
                )
                if efh(uia, c_void_p(hwnd), byref(root)) == 0 and root.value:
                    sf = _vtable_fn(root, _VTBL_ELEM_SET_FOCUS, c_int32)
                    ok = sf(root) == 0
            except Exception:
                pass
            finally:
                _com_release(root)
        if hwnd:
            win_ok = self._with_attached_threads(
                hwnd, lambda: bool(self._user32.SetFocus(c_void_p(hwnd)))
            )
            ok = ok or win_ok
        return ok

    def is_point_in_window(self, x: int, y: int, hwnd: int) -> bool:
        if not hwnd:
            return False
        try:
            hit = self._user32.WindowFromPoint(_POINT(int(x), int(y)))
            if not hit:
                return False
            root = self._user32.GetAncestor(hit, GA_ROOT)
            return int(root or hit) == int(hwnd)
        except Exception:
            return False

    def safe_click_and_restore(self, x: int, y: int) -> bool:
        orig = _POINT()
        has_orig = bool(self._user32.GetCursorPos(byref(orig)))
        try:
            if not self._user32.SetCursorPos(int(x), int(y)):
                return False
            time.sleep(0.010)
            down = _INPUT()
            down.type = INPUT_MOUSE
            down.u.mi.dwFlags = MOUSEEVENTF_LEFTDOWN
            up = _INPUT()
            up.type = INPUT_MOUSE
            up.u.mi.dwFlags = MOUSEEVENTF_LEFTUP
            if self._user32.SendInput(1, byref(down), sizeof(_INPUT)) != 1:
                return False
            time.sleep(0.015)
            self._user32.SendInput(1, byref(up), sizeof(_INPUT))
            time.sleep(0.015)
            return True
        except Exception as exc:
            self.logger.debug("safe_click_and_restore failed: %r", exc)
            return False
        finally:
            if has_orig:
                try:
                    self._user32.SetCursorPos(int(orig.x), int(orig.y))
                except Exception:
                    pass

    def list_visible_windows(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        my_pid = os.getpid()
        enum_proc_t = ctypes.WINFUNCTYPE(c_bool, c_void_p, c_void_p)

        def _cb(hwnd, _lparam) -> bool:
            h = int(hwnd or 0)
            if not h or not self._user32.IsWindowVisible(hwnd):
                return True
            cls = self.get_window_class(h)
            if cls in PICKER_EXCLUDED_CLASSES:
                return True
            title = self.get_window_title(h).strip()
            if not title or is_switcher_window(cls, title):
                return True
            pid = c_uint32(0)
            self._user32.GetWindowThreadProcessId(hwnd, byref(pid))
            pid_i = int(pid.value)
            if pid_i == my_pid:
                return True
            proc = self._process_name_for_pid(pid_i)
            if proc in PICKER_EXCLUDED_PROCESSES:
                return True
            if proc == "misay.exe" and "misay" in title.lower():
                return True
            results.append(
                {
                    "hwnd": h,
                    "pid": pid_i,
                    "process": proc,
                    "class": cls,
                    "title": title,
                    "minimized": bool(self._user32.IsIconic(hwnd)),
                }
            )
            return True

        try:
            self._user32.EnumWindows(enum_proc_t(_cb), None)
        except Exception as exc:
            self.logger.debug("list_visible_windows failed: %r", exc)
        return results


class _MacAccessibilityFocusBackend:
    enabled = True

    def __init__(self, logger: Optional[logging.Logger] = None) -> None:
        self.logger = logger or logging.getLogger("misay.focus.mac")

    def _trusted(self) -> bool:
        from misay.mac_platform import is_accessibility_trusted

        return is_accessibility_trusted(prompt=False)

    @contextlib.contextmanager
    def dpi_scope(self) -> Iterator[None]:
        yield

    @contextlib.contextmanager
    def uia_session(self) -> Iterator[None]:
        yield

    def _frontmost_app(self):
        try:
            import AppKit  # type: ignore[import-not-found]

            return AppKit.NSWorkspace.sharedWorkspace().frontmostApplication()
        except Exception:
            return None

    def _ax_app(self, pid: int):
        if pid <= 0 or not self._trusted():
            return None
        try:
            from ApplicationServices import AXUIElementCreateApplication  # type: ignore[import-not-found]

            return AXUIElementCreateApplication(int(pid))
        except Exception:
            return None

    def _ax_get(self, elem, attr: str):
        if elem is None:
            return None
        try:
            from ApplicationServices import AXUIElementCopyAttributeValue  # type: ignore[import-not-found]

            err, val = AXUIElementCopyAttributeValue(elem, attr, None)
            if err == 0:
                return val
        except Exception:
            pass
        return None

    def _ax_set(self, elem, attr: str, value) -> bool:
        if elem is None:
            return False
        try:
            from ApplicationServices import AXUIElementSetAttributeValue  # type: ignore[import-not-found]

            return int(AXUIElementSetAttributeValue(elem, attr, value)) == 0
        except Exception:
            return False

    def _ax_rect(self, elem) -> Rect:
        try:
            from ApplicationServices import (  # type: ignore[import-not-found]
                AXValueGetValue,
                kAXValueCGPointType,
                kAXValueCGSizeType,
            )

            pos_v = self._ax_get(elem, "AXPosition")
            size_v = self._ax_get(elem, "AXSize")
            if pos_v is None or size_v is None:
                return Rect(0, 0, 0, 0)
            ok_p, pt = AXValueGetValue(pos_v, kAXValueCGPointType, None)
            ok_s, sz = AXValueGetValue(size_v, kAXValueCGSizeType, None)
            if not ok_p or not ok_s:
                return Rect(0, 0, 0, 0)
            x, y = int(round(pt.x)), int(round(pt.y))
            w, h = int(round(sz.width)), int(round(sz.height))
            return Rect(x, y, x + max(0, w), y + max(0, h))
        except Exception:
            return Rect(0, 0, 0, 0)

    def _ax_to_candidate(self, elem, pid: int, proc_name: str, *, focused: bool = False) -> Optional[FocusCandidate]:
        role = str(self._ax_get(elem, "AXRole") or "")
        if role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox"):
            ctype = UIA_EditControlTypeId
        elif role == "AXWebArea":
            ctype = UIA_DocumentControlTypeId
        else:
            ctype = UIA_PaneControlTypeId
        subrole = str(self._ax_get(elem, "AXSubrole") or "")
        title = str(self._ax_get(elem, "AXTitle") or self._ax_get(elem, "AXDescription") or "")
        enabled = bool(self._ax_get(elem, "AXEnabled") if self._ax_get(elem, "AXEnabled") is not None else True)
        rect = self._ax_rect(elem)
        return FocusCandidate(
            control_type=ctype,
            name=title,
            automation_id="",
            class_name=role,
            aria_role="textbox" if ctype == UIA_EditControlTypeId else "",
            rect=rect,
            is_enabled=enabled,
            is_focusable=True,
            is_offscreen=False,
            is_password=("secure" in subrole.lower()),
            has_keyboard_focus=bool(focused or self._ax_get(elem, "AXFocused")),
            is_read_only=False,
            is_value_pattern_available=(ctype == UIA_EditControlTypeId),
            is_text_edit_pattern_available=(ctype == UIA_EditControlTypeId),
            native_hwnd=0,
            process_name=proc_name,
            process_id=pid,
            handle=elem,
        )

    def get_foreground_hwnd(self) -> int:
        app = self._frontmost_app()
        if app is None:
            return 0
        try:
            return int(app.processIdentifier())
        except Exception:
            return 0

    def get_window_class(self, hwnd: int) -> str:
        return "AXWindow" if hwnd else ""

    def get_window_title(self, hwnd: int) -> str:
        if not hwnd:
            return ""
        if self._trusted():
            ax_app = self._ax_app(hwnd)
            win = self._ax_get(ax_app, "AXFocusedWindow")
            if win is not None:
                title = str(self._ax_get(win, "AXTitle") or "").strip()
                if title:
                    return title
        for w in self.list_visible_windows():
            if int(w.get("pid") or 0) == int(hwnd):
                return str(w.get("title") or "")
        return ""

    def get_window_rect(self, hwnd: int) -> Rect:
        if not hwnd or not self._trusted():
            return Rect(0, 0, 0, 0)
        ax_app = self._ax_app(hwnd)
        win = self._ax_get(ax_app, "AXFocusedWindow")
        return self._ax_rect(win) if win is not None else Rect(0, 0, 0, 0)

    def get_window_process(self, hwnd: int) -> Tuple[int, str]:
        if not hwnd:
            return (0, "")
        try:
            import AppKit  # type: ignore[import-not-found]

            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(hwnd))
            if app is not None:
                return (int(hwnd), str(app.localizedName() or "").strip().lower())
        except Exception:
            pass
        return (int(hwnd), "")

    def is_minimized(self, hwnd: int) -> bool:
        return False

    def get_gui_thread_info(self, hwnd: int) -> GuiThreadInfo:
        return GuiThreadInfo(hwnd_active=hwnd, hwnd_focus=hwnd) if hwnd else GuiThreadInfo()

    def cancel_menu_mode(self, hwnd: int) -> None:
        return None

    def activate_window(self, hwnd: int) -> bool:
        if not hwnd:
            return False
        try:
            import AppKit  # type: ignore[import-not-found]

            app = AppKit.NSRunningApplication.runningApplicationWithProcessIdentifier_(int(hwnd))
            if app is not None:
                return bool(app.activateWithOptions_(1 << 1))
        except Exception:
            pass
        return False

    def wake_uia_tree(self, hwnd: int) -> None:
        ax_app = self._ax_app(hwnd)
        if ax_app is not None:
            self._ax_set(ax_app, "AXManualAccessibility", True)

    def get_focused_element(self) -> Optional[FocusCandidate]:
        pid = self.get_foreground_hwnd()
        if not pid or not self._trusted():
            return None
        _, proc = self.get_window_process(pid)
        ax_app = self._ax_app(pid)
        el = self._ax_get(ax_app, "AXFocusedUIElement")
        if el is None:
            return None
        return self._ax_to_candidate(el, pid, proc, focused=True)

    def get_element_at_point(self, x: int, y: int) -> Optional[FocusCandidate]:
        return None

    def find_input_candidates(self, hwnd: int) -> List[FocusCandidate]:
        if not hwnd or not self._trusted():
            return []
        _, proc = self.get_window_process(hwnd)
        ax_app = self._ax_app(hwnd)
        root_win = self._ax_get(ax_app, "AXFocusedWindow")
        if root_win is None:
            wins = self._ax_get(ax_app, "AXWindows")
            if wins:
                root_win = wins[0]
        if root_win is None:
            return []
        out: List[FocusCandidate] = []
        queue = [root_win]
        visited = 0
        while queue and len(out) < _MAX_UIA_CANDIDATES and visited < 300:
            cur = queue.pop(0)
            visited += 1
            role = str(self._ax_get(cur, "AXRole") or "")
            if role in ("AXTextField", "AXTextArea", "AXSearchField", "AXComboBox", "AXWebArea"):
                cand = self._ax_to_candidate(cur, hwnd, proc)
                if cand is not None:
                    out.append(cand)
            children = self._ax_get(cur, "AXChildren")
            if children:
                for ch in list(children)[:40]:
                    queue.append(ch)
        return out

    def find_interactive_elements(
        self, hwnd: int, max_elements: int = 180
    ) -> List[InteractiveElement]:
        if not hwnd or not self._trusted() or max_elements <= 0:
            return []
        ax_app = self._ax_app(hwnd)
        root_win = self._ax_get(ax_app, "AXFocusedWindow")
        if root_win is None:
            wins = self._ax_get(ax_app, "AXWindows")
            if wins:
                root_win = wins[0]
        if root_win is None:
            return []
        role_map = {
            "AXButton": (UIA_ButtonControlTypeId, "button"),
            "AXLink": (UIA_HyperlinkControlTypeId, "link"),
            "AXTextField": (UIA_EditControlTypeId, "edit"),
            "AXTextArea": (UIA_EditControlTypeId, "edit"),
            "AXSearchField": (UIA_EditControlTypeId, "edit"),
            "AXCheckBox": (UIA_CheckBoxControlTypeId, "checkbox"),
            "AXRadioButton": (UIA_RadioButtonControlTypeId, "radio"),
            "AXPopUpButton": (UIA_ComboBoxControlTypeId, "combobox"),
            "AXComboBox": (UIA_ComboBoxControlTypeId, "combobox"),
            "AXMenuItem": (UIA_MenuItemControlTypeId, "menuitem"),
            "AXMenuButton": (UIA_SplitButtonControlTypeId, "splitbutton"),
            "AXTab": (UIA_TabItemControlTypeId, "tab"),
            "AXSlider": (UIA_SliderControlTypeId, "slider"),
            "AXDisclosureTriangle": (UIA_TreeItemControlTypeId, "treeitem"),
        }
        out: List[InteractiveElement] = []
        queue = [root_win]
        visited = 0
        while queue and len(out) < max_elements and visited < 500:
            cur = queue.pop(0)
            visited += 1
            role = str(self._ax_get(cur, "AXRole") or "")
            mapped = role_map.get(role)
            if mapped is not None:
                enabled = self._ax_get(cur, "AXEnabled")
                if enabled is None or bool(enabled):
                    rect = self._ax_rect(cur)
                    if rect.width > 0 and rect.height > 0:
                        name = str(
                            self._ax_get(cur, "AXTitle")
                            or self._ax_get(cur, "AXDescription")
                            or ""
                        ).strip()
                        if len(name) > 80:
                            name = name[:79] + "…"
                        out.append(
                            InteractiveElement(
                                control_type=mapped[0],
                                name=name,
                                rect=rect,
                                control_kind=mapped[1],
                            )
                        )
            children = self._ax_get(cur, "AXChildren")
            if children:
                for ch in list(children)[:50]:
                    queue.append(ch)
        return out

    def release_candidates(self, candidates: Sequence[FocusCandidate]) -> None:
        return None

    def uia_set_focus(self, cand: FocusCandidate) -> bool:
        if not self._trusted() or cand.handle is None:
            return False
        return self._ax_set(cand.handle, "AXFocused", True)

    def uia_blur_to_window(self, hwnd: int) -> bool:
        ax_app = self._ax_app(hwnd)
        win = self._ax_get(ax_app, "AXFocusedWindow")
        if win is not None:
            return self._ax_set(win, "AXFocused", True)
        return False

    def focus_child_hwnd(self, top_hwnd: int, child_hwnd: int) -> bool:
        return False

    def focus_known_child_hwnd(self, top_hwnd: int) -> bool:
        return False

    def is_point_in_window(self, x: int, y: int, hwnd: int) -> bool:
        rect = self.get_window_rect(hwnd)
        return rect.contains(x, y)

    def safe_click_and_restore(self, x: int, y: int) -> bool:
        if not self._trusted():
            return False
        try:
            import Quartz  # type: ignore[import-not-found]

            ev_pos = Quartz.CGEventCreate(None)
            orig = Quartz.CGEventGetLocation(ev_pos) if ev_pos is not None else None
            pt = (float(x), float(y))
            down = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseDown, pt, Quartz.kCGMouseButtonLeft)
            up = Quartz.CGEventCreateMouseEvent(None, Quartz.kCGEventLeftMouseUp, pt, Quartz.kCGMouseButtonLeft)
            Quartz.CGWarpMouseCursorPosition(pt)
            time.sleep(0.01)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, down)
            time.sleep(0.015)
            Quartz.CGEventPost(Quartz.kCGHIDEventTap, up)
            time.sleep(0.015)
            if orig is not None:
                Quartz.CGWarpMouseCursorPosition((float(orig.x), float(orig.y)))
            return True
        except Exception as exc:
            self.logger.debug("macOS safe_click_and_restore failed: %r", exc)
            return False

    def list_visible_windows(self) -> List[Dict[str, Any]]:
        results: List[Dict[str, Any]] = []
        my_pid = os.getpid()
        try:
            import Quartz  # type: ignore[import-not-found]

            opts = Quartz.kCGWindowListOptionOnScreenOnly | Quartz.kCGWindowListExcludeDesktopElements
            infos = Quartz.CGWindowListCopyWindowInfo(opts, 0) or []
            for info in infos:
                layer = int(info.get("kCGWindowLayer", 0))
                if layer != 0:
                    continue
                pid_i = int(info.get("kCGWindowOwnerPID", 0))
                if pid_i <= 0 or pid_i == my_pid:
                    continue
                owner = str(info.get("kCGWindowOwnerName") or "").strip()
                if not owner:
                    continue
                if owner.lower() in PICKER_EXCLUDED_PROCESSES:
                    continue
                title = str(info.get("kCGWindowName") or "").strip() or owner
                if owner.lower() == "misay" and "misay" in title.lower():
                    continue
                results.append(
                    {
                        "hwnd": int(info.get("kCGWindowNumber", 0)),
                        "pid": pid_i,
                        "process": owner,
                        "class": "AXWindow",
                        "title": title,
                        "minimized": False,
                    }
                )
        except Exception as exc:
            self.logger.debug("macOS list_visible_windows failed: %r", exc)
        return results


def _make_default_backend(logger: Optional[logging.Logger] = None):
    if sys.platform == "win32":
        return _Win32UiaFocusBackend(logger=logger)
    if sys.platform == "darwin":
        try:
            import Quartz  # noqa: F401  # type: ignore[import-not-found]

            return _MacAccessibilityFocusBackend(logger=logger)
        except Exception:
            return _NoopFocusBackend()
    return _NoopFocusBackend()


# ---------------------------------------------------------------------------
# 4-stage orchestrator with per-window rules & focus/blur toggle
# ---------------------------------------------------------------------------


class WindowFocusHelper:
    """Coordinates foreground activation, per-window policies, and editable input focus."""

    def __init__(self, backend: Any = None, logger: Optional[logging.Logger] = None) -> None:
        self.logger = logger or logging.getLogger("misay.focus")
        self.backend = backend if backend is not None else _make_default_backend(self.logger)
        self._canvas_focus_state: Dict[int, bool] = {}

    @property
    def enabled(self) -> bool:
        return bool(getattr(self.backend, "enabled", False))

    def get_foreground_hwnd(self) -> int:
        if not self.enabled:
            return 0
        try:
            return int(self.backend.get_foreground_hwnd() or 0)
        except Exception:
            return 0

    def list_visible_windows(
        self,
        user_rules: Sequence[Mapping[str, Any]] = (),
        default_auto_focus: bool = True,
    ) -> List[Dict[str, Any]]:
        if not self.enabled:
            return []
        try:
            raw = self.backend.list_visible_windows()
        except Exception:
            return []
        out: List[Dict[str, Any]] = []
        for w in raw:
            proc = str(w.get("process") or "")
            title = str(w.get("title") or "")
            mode, src = resolve_window_focus_mode(
                proc, title, user_rules=user_rules, default_auto_focus=default_auto_focus
            )
            item = dict(w)
            item["mode"] = mode
            item["source"] = src
            out.append(item)
        return out

    def scan_interactive_elements(
        self,
        hwnd: int = 0,
        *,
        allow_wake: bool = True,
        max_elements: int = 180,
    ) -> Tuple[int, Rect, List[InteractiveElement]]:
        """Scan visible interactive controls in the target (or foreground) window."""
        if not self.enabled:
            return (0, Rect(0, 0, 0, 0), [])
        with self.backend.dpi_scope(), self.backend.uia_session():
            target_hwnd = int(hwnd or self.backend.get_foreground_hwnd() or 0)
            if not target_hwnd:
                return (0, Rect(0, 0, 0, 0), [])
            win_cls = self.backend.get_window_class(target_hwnd)
            if is_ignored_desktop_window(win_cls) or self.backend.is_minimized(target_hwnd):
                return (target_hwnd, Rect(0, 0, 0, 0), [])
            win_rect = self.backend.get_window_rect(target_hwnd)
            if win_rect.width <= 0 or win_rect.height <= 0:
                return (target_hwnd, win_rect, [])
            finder = getattr(self.backend, "find_interactive_elements", None)
            if finder is None:
                return (target_hwnd, win_rect, [])
            elems = list(finder(target_hwnd, max_elements=max_elements))
            if (
                len(elems) < 3
                and allow_wake
                and any((win_cls or "").startswith(pfx) for pfx in LAZY_UIA_CLASSES_PREFIX)
            ):
                if hasattr(self.backend, "wake_uia_tree"):
                    self.backend.wake_uia_tree(target_hwnd)
                time.sleep(0.12)
                elems = list(finder(target_hwnd, max_elements=max_elements))
            return (target_hwnd, win_rect, elems)

    def _get_editable_focused(
        self, target_pid: int, window_rect: Rect
    ) -> Optional[FocusCandidate]:
        focused = self.backend.get_focused_element()
        if focused is not None:
            if (target_pid <= 0 or focused.process_id in (0, target_pid)) and is_editable_focused_element(
                focused, window_rect
            ):
                return focused
        return None

    def _is_window_input_focused(self, hwnd: int, target_pid: int, window_rect: Rect) -> bool:
        if self._get_editable_focused(target_pid, window_rect) is not None:
            return True
        gui = self.backend.get_gui_thread_info(hwnd)
        if gui.hwnd_caret != 0 and gui.hwnd_focus != 0:
            if gui.caret_rect.width > 0 or gui.caret_rect.height > 0:
                return True
        return False

    def _ensure_input_focused_inner(
        self,
        target_hwnd: int,
        *,
        target_pid: int,
        proc_name: str,
        window_rect: Rect,
        win_cls: str,
        gui: GuiThreadInfo,
        cancel_event: Optional[threading.Event] = None,
        retry_lazy_uia: bool = True,
        allow_search: bool = False,
        matched_rule: Optional[Mapping[str, Any]] = None,
    ) -> FocusResult:
        if cancel_event is not None and cancel_event.is_set():
            return FocusResult(ok=False, action="cancelled", target_hwnd=target_hwnd)

        if self._is_window_input_focused(target_hwnd, target_pid, window_rect):
            return FocusResult(
                ok=True, action="already_focused", target_hwnd=target_hwnd, focused_input=True
            )

        candidates: List[FocusCandidate] = []
        try:
            candidates = self.backend.find_input_candidates(target_hwnd)
            best = pick_best_input_candidate(candidates, window_rect, allow_search=allow_search)

            if (
                best is None
                and retry_lazy_uia
                and any((win_cls or "").startswith(pfx) for pfx in LAZY_UIA_CLASSES_PREFIX)
            ):
                # Wake lazy Chromium/Electron UIA trees (verified on Douyin: 0 -> 313 elements).
                if hasattr(self.backend, "wake_uia_tree"):
                    self.backend.wake_uia_tree(target_hwnd)
                if _sleep_cancellable(0.180, cancel_event):
                    return FocusResult(ok=False, action="cancelled", target_hwnd=target_hwnd)
                if self.backend.get_foreground_hwnd() != target_hwnd:
                    return FocusResult(ok=False, action="cancelled", target_hwnd=target_hwnd)
                if self._is_window_input_focused(target_hwnd, target_pid, window_rect):
                    return FocusResult(
                        ok=True,
                        action="already_focused",
                        target_hwnd=target_hwnd,
                        focused_input=True,
                    )
                self.backend.release_candidates(candidates)
                candidates = self.backend.find_input_candidates(target_hwnd)
                best = pick_best_input_candidate(
                    candidates, window_rect, allow_search=allow_search
                )

            if best is None:
                canvas_pt = resolve_canvas_point(
                    "focus", proc_name, win_cls, window_rect, matched_rule
                )
                if canvas_pt is not None:
                    cx, cy = canvas_pt
                    if (
                        (cancel_event is None or not cancel_event.is_set())
                        and self.backend.get_foreground_hwnd() == target_hwnd
                        and self.backend.is_point_in_window(cx, cy, target_hwnd)
                    ):
                        if self.backend.safe_click_and_restore(cx, cy):
                            self._canvas_focus_state[target_hwnd] = True
                            return FocusResult(
                                ok=True,
                                action="canvas_click",
                                target_hwnd=target_hwnd,
                                focused_input=True,
                            )
                if gui.hwnd_focus in (0, target_hwnd):
                    self.backend.focus_known_child_hwnd(target_hwnd)
                return FocusResult(
                    ok=True, action="window_only", target_hwnd=target_hwnd, focused_input=False
                )

            if cancel_event is not None and cancel_event.is_set():
                return FocusResult(ok=False, action="cancelled", target_hwnd=target_hwnd)

            # Step A: UIA SetFocus (+ Win32 child HWND SetFocus when available)
            self.backend.uia_set_focus(best)
            if best.native_hwnd and best.native_hwnd != target_hwnd:
                self.backend.focus_child_hwnd(target_hwnd, best.native_hwnd)

            if _sleep_cancellable(0.040, cancel_event):
                return FocusResult(ok=False, action="cancelled", target_hwnd=target_hwnd)

            if self._is_window_input_focused(target_hwnd, target_pid, window_rect):
                return FocusResult(
                    ok=True, action="uia_setfocus", target_hwnd=target_hwnd, focused_input=True
                )

            # Step B: Safe interior click fallback (only when foreground & unoccluded)
            pt = compute_safe_click_point(best.rect, window_rect)
            if (
                pt is None
                or (cancel_event is not None and cancel_event.is_set())
                or self.backend.get_foreground_hwnd() != target_hwnd
                or not self.backend.is_point_in_window(pt[0], pt[1], target_hwnd)
            ):
                return FocusResult(
                    ok=True, action="window_only", target_hwnd=target_hwnd, focused_input=False
                )

            self.backend.safe_click_and_restore(pt[0], pt[1])
            return FocusResult(
                ok=True, action="safe_click", target_hwnd=target_hwnd, focused_input=True
            )
        finally:
            if candidates:
                self.backend.release_candidates(candidates)

    def ensure_input_focused(
        self,
        expected_hwnd: int = 0,
        *,
        cancel_event: Optional[threading.Event] = None,
        retry_lazy_uia: bool = False,
        allow_search: bool = False,
        focus_rules: Sequence[Mapping[str, Any]] = (),
    ) -> FocusResult:
        """Standalone stage 3+4 check (used for quick one-shot voice retry on slow pages)."""
        if not self.enabled:
            return FocusResult(ok=True, action="noop")
        if cancel_event is not None and cancel_event.is_set():
            return FocusResult(ok=False, action="cancelled")

        with self.backend.dpi_scope(), self.backend.uia_session():
            hwnd = self.backend.get_foreground_hwnd()
            if not hwnd or (expected_hwnd and hwnd != expected_hwnd):
                return FocusResult(ok=False, action="ignored", target_hwnd=hwnd)
            cls = self.backend.get_window_class(hwnd)
            title = self.backend.get_window_title(hwnd)
            if (
                is_switcher_window(cls, title)
                or is_ignored_desktop_window(cls)
                or self.backend.is_minimized(hwnd)
            ):
                return FocusResult(ok=False, action="ignored", target_hwnd=hwnd)
            pid, proc = self.backend.get_window_process(hwnd)
            if is_terminal_window(proc, cls):
                return FocusResult(
                    ok=True, action="already_focused", target_hwnd=hwnd, focused_input=True
                )
            rect = self.backend.get_window_rect(hwnd)
            gui = self.backend.get_gui_thread_info(hwnd)
            matched_rule = find_matching_user_rule(proc, title, focus_rules)
            return self._ensure_input_focused_inner(
                hwnd,
                target_pid=pid,
                proc_name=proc,
                window_rect=rect,
                win_cls=cls,
                gui=gui,
                cancel_event=cancel_event,
                retry_lazy_uia=retry_lazy_uia,
                allow_search=allow_search,
                matched_rule=matched_rule,
            )

    def focus_active_input(
        self,
        *,
        focus_rules: Sequence[Mapping[str, Any]] = (),
        allow_search: bool = True,
        cancel_event: Optional[threading.Event] = None,
    ) -> FocusResult:
        """Manually focus the best editable input (or canvas focus point) in the foreground window."""
        if not self.enabled:
            return FocusResult(ok=True, action="noop")
        if cancel_event is not None and cancel_event.is_set():
            return FocusResult(ok=False, action="cancelled")

        with self.backend.dpi_scope(), self.backend.uia_session():
            hwnd = self.backend.get_foreground_hwnd()
            if not hwnd:
                return FocusResult(ok=False, action="ignored")
            cls = self.backend.get_window_class(hwnd)
            title = self.backend.get_window_title(hwnd)
            if (
                is_switcher_window(cls, title)
                or is_ignored_desktop_window(cls)
                or self.backend.is_minimized(hwnd)
            ):
                return FocusResult(ok=False, action="ignored", target_hwnd=hwnd)

            gui = self.backend.get_gui_thread_info(hwnd)
            if gui.flags & (GUI_INMENUMODE | GUI_SYSTEMMENUMODE):
                self.backend.cancel_menu_mode(hwnd)
                if _sleep_cancellable(0.025, cancel_event):
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                gui = self.backend.get_gui_thread_info(hwnd)
            if self.backend.get_foreground_hwnd() != hwnd or gui.hwnd_focus == 0:
                self.backend.activate_window(hwnd)
                if _sleep_cancellable(0.035, cancel_event):
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                gui = self.backend.get_gui_thread_info(hwnd)

            pid, proc = self.backend.get_window_process(hwnd)
            if is_terminal_window(proc, cls):
                return FocusResult(
                    ok=True, action="already_focused", target_hwnd=hwnd, focused_input=True
                )
            rect = self.backend.get_window_rect(hwnd)
            matched_rule = find_matching_user_rule(proc, title, focus_rules)
            return self._ensure_input_focused_inner(
                hwnd,
                target_pid=pid,
                proc_name=proc,
                window_rect=rect,
                win_cls=cls,
                gui=gui,
                cancel_event=cancel_event,
                retry_lazy_uia=True,
                allow_search=allow_search,
                matched_rule=matched_rule,
            )

    def blur_active_input(
        self,
        *,
        focus_rules: Sequence[Mapping[str, Any]] = (),
        cancel_event: Optional[threading.Event] = None,
    ) -> FocusResult:
        """Blur the currently focused input box so arrow keys control the window/feed again."""
        if not self.enabled:
            return FocusResult(ok=True, action="noop")
        if cancel_event is not None and cancel_event.is_set():
            return FocusResult(ok=False, action="cancelled")

        with self.backend.dpi_scope(), self.backend.uia_session():
            hwnd = self.backend.get_foreground_hwnd()
            if not hwnd:
                return FocusResult(ok=False, action="ignored")
            cls = self.backend.get_window_class(hwnd)
            title = self.backend.get_window_title(hwnd)
            if (
                is_switcher_window(cls, title)
                or is_ignored_desktop_window(cls)
                or self.backend.is_minimized(hwnd)
            ):
                return FocusResult(ok=False, action="ignored", target_hwnd=hwnd)
            pid, proc = self.backend.get_window_process(hwnd)
            rect = self.backend.get_window_rect(hwnd)
            matched_rule = find_matching_user_rule(proc, title, focus_rules)

            focused = self._get_editable_focused(pid, rect)
            is_focused = focused is not None or self._is_window_input_focused(hwnd, pid, rect)
            if not is_focused:
                blur_pt = resolve_canvas_point("blur", proc, cls, rect, matched_rule)
                if blur_pt is not None:
                    bx, by = blur_pt
                    if (
                        (cancel_event is None or not cancel_event.is_set())
                        and self.backend.get_foreground_hwnd() == hwnd
                        and self.backend.is_point_in_window(bx, by, hwnd)
                    ):
                        if self.backend.safe_click_and_restore(bx, by):
                            self._canvas_focus_state[hwnd] = False
                            return FocusResult(
                                ok=True,
                                action="canvas_blur",
                                target_hwnd=hwnd,
                                focused_input=False,
                            )
                self._canvas_focus_state[hwnd] = False
                return FocusResult(
                    ok=True, action="already_blurred", target_hwnd=hwnd, focused_input=False
                )

            # Step 1: Try non-invasive UIA/Win32 blur to top-level window
            self.backend.uia_blur_to_window(hwnd)
            if _sleep_cancellable(0.040, cancel_event):
                return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
            if not self._is_window_input_focused(hwnd, pid, rect):
                self._canvas_focus_state[hwnd] = False
                return FocusResult(
                    ok=True, action="uia_blur", target_hwnd=hwnd, focused_input=False
                )

            # Step 2: Safe neutral-element click fallback (max 2 verified clicks)
            focused_rect = focused.rect if focused is not None else None
            probe_pts = generate_blur_probe_points(rect, focused_rect, process_name=proc)
            click_attempts = 0
            for px, py in probe_pts:
                if click_attempts >= 2:
                    break
                if cancel_event is not None and cancel_event.is_set():
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                if self.backend.get_foreground_hwnd() != hwnd:
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                if not self.backend.is_point_in_window(px, py, hwnd):
                    continue
                elem = self.backend.get_element_at_point(px, py)
                if elem is None or not is_safe_blur_element(elem, rect, (px, py)):
                    continue
                click_attempts += 1
                if not self.backend.safe_click_and_restore(px, py):
                    continue
                if _sleep_cancellable(0.040, cancel_event):
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                if not self._is_window_input_focused(hwnd, pid, rect):
                    self._canvas_focus_state[hwnd] = False
                    return FocusResult(
                        ok=True, action="safe_blur_click", target_hwnd=hwnd, focused_input=False
                    )

            return FocusResult(
                ok=False, action="blur_failed", target_hwnd=hwnd, focused_input=True
            )

    def toggle_input_focus(
        self,
        *,
        focus_rules: Sequence[Mapping[str, Any]] = (),
        cancel_event: Optional[threading.Event] = None,
    ) -> FocusResult:
        """Toggle the foreground window between editable input focus and blurred navigation."""
        if not self.enabled:
            return FocusResult(ok=True, action="noop")
        if cancel_event is not None and cancel_event.is_set():
            return FocusResult(ok=False, action="cancelled")

        should_blur = False
        with self.backend.dpi_scope(), self.backend.uia_session():
            hwnd = self.backend.get_foreground_hwnd()
            if not hwnd:
                return FocusResult(ok=False, action="ignored")
            cls = self.backend.get_window_class(hwnd)
            title = self.backend.get_window_title(hwnd)
            if (
                is_switcher_window(cls, title)
                or is_ignored_desktop_window(cls)
                or self.backend.is_minimized(hwnd)
            ):
                return FocusResult(ok=False, action="ignored", target_hwnd=hwnd)
            pid, proc = self.backend.get_window_process(hwnd)
            rect = self.backend.get_window_rect(hwnd)
            matched_rule = find_matching_user_rule(proc, title, focus_rules)
            if self._is_window_input_focused(hwnd, pid, rect):
                should_blur = True
            elif has_canvas_profile(proc, cls, matched_rule) and self._canvas_focus_state.get(hwnd):
                should_blur = True

        if should_blur:
            return self.blur_active_input(focus_rules=focus_rules, cancel_event=cancel_event)
        return self.focus_active_input(
            focus_rules=focus_rules, allow_search=True, cancel_event=cancel_event
        )

    def focus_after_window_switch(
        self,
        prev_hwnd: int,
        *,
        focus_input: bool = True,
        focus_rules: Sequence[Mapping[str, Any]] = (),
        cancel_event: Optional[threading.Event] = None,
        settle_timeout_s: float = 0.45,
        initial_delay_s: float = 0.0,
        retry_lazy_uia: bool = True,
        reason: str = "",
    ) -> FocusResult:
        """Run the full 4-stage post-switch focus recovery pipeline with per-window rules."""
        if not self.enabled:
            return FocusResult(ok=True, action="noop")
        if cancel_event is not None and cancel_event.is_set():
            return FocusResult(ok=False, action="cancelled")

        with self.backend.dpi_scope(), self.backend.uia_session():
            if initial_delay_s > 0 and _sleep_cancellable(initial_delay_s, cancel_event):
                return FocusResult(ok=False, action="cancelled")

            # Stage 1: Settle past task switcher overlays
            started = time.monotonic()
            same_hwnd_deadline = started + min(0.22, settle_timeout_s)
            settle_deadline = started + settle_timeout_s
            hwnd = 0
            cls = ""
            title = ""

            while True:
                if cancel_event is not None and cancel_event.is_set():
                    return FocusResult(ok=False, action="cancelled")
                hwnd = self.backend.get_foreground_hwnd()
                cls = self.backend.get_window_class(hwnd) if hwnd else ""
                title = self.backend.get_window_title(hwnd) if hwnd else ""
                now = time.monotonic()

                if hwnd and not is_switcher_window(cls, title):
                    if prev_hwnd == 0 or hwnd != prev_hwnd:
                        if _sleep_cancellable(0.050, cancel_event):
                            return FocusResult(ok=False, action="cancelled")
                        hwnd = self.backend.get_foreground_hwnd()
                        cls = self.backend.get_window_class(hwnd) if hwnd else ""
                        title = self.backend.get_window_title(hwnd) if hwnd else ""
                        break
                    if now >= same_hwnd_deadline:
                        break

                if now >= settle_deadline:
                    break
                if _sleep_cancellable(0.015, cancel_event):
                    return FocusResult(ok=False, action="cancelled")

            if (
                not hwnd
                or is_switcher_window(cls, title)
                or is_ignored_desktop_window(cls)
                or self.backend.is_minimized(hwnd)
            ):
                return FocusResult(ok=False, action="ignored", target_hwnd=hwnd)

            # Policy resolution (user_rule > builtin_media > default toggle)
            pid, proc = self.backend.get_window_process(hwnd)
            matched_rule = find_matching_user_rule(proc, title, focus_rules)
            mode, src = resolve_window_focus_mode(
                proc, title, user_rules=focus_rules, default_auto_focus=focus_input
            )
            if mode == FOCUS_MODE_OFF:
                res = FocusResult(
                    ok=True,
                    action="rule_off",
                    target_hwnd=hwnd,
                    focused_input=False,
                    resolved_mode=mode,
                    rule_source=src,
                )
                self.logger.debug("Post-switch focus (%s): %s", reason, res)
                return res

            # Stage 2: Win32 activation & Alt-menu escape
            gui = self.backend.get_gui_thread_info(hwnd)
            if gui.flags & (GUI_INMENUMODE | GUI_SYSTEMMENUMODE):
                self.backend.cancel_menu_mode(hwnd)
                if _sleep_cancellable(0.025, cancel_event):
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                gui = self.backend.get_gui_thread_info(hwnd)

            if self.backend.get_foreground_hwnd() != hwnd or gui.hwnd_focus == 0:
                self.backend.activate_window(hwnd)
                if _sleep_cancellable(0.035, cancel_event):
                    return FocusResult(ok=False, action="cancelled", target_hwnd=hwnd)
                gui = self.backend.get_gui_thread_info(hwnd)

            if is_terminal_window(proc, cls):
                res = FocusResult(
                    ok=True,
                    action="already_focused",
                    target_hwnd=hwnd,
                    focused_input=True,
                    resolved_mode=mode,
                    rule_source=src,
                )
                self.logger.debug("Post-switch focus (%s): %s", reason, res)
                return res

            if mode == FOCUS_MODE_WINDOW_ONLY:
                res = FocusResult(
                    ok=True,
                    action="window_only",
                    target_hwnd=hwnd,
                    focused_input=False,
                    resolved_mode=mode,
                    rule_source=src,
                )
                self.logger.debug("Post-switch focus (%s): %s", reason, res)
                return res

            # Stage 3 & 4: UIA inspection + wake + SetFocus + safe/canvas click fallback
            window_rect = self.backend.get_window_rect(hwnd)
            inner = self._ensure_input_focused_inner(
                hwnd,
                target_pid=pid,
                proc_name=proc,
                window_rect=window_rect,
                win_cls=cls,
                gui=gui,
                cancel_event=cancel_event,
                retry_lazy_uia=retry_lazy_uia,
                allow_search=False,
                matched_rule=matched_rule,
            )
            res = FocusResult(
                ok=inner.ok,
                action=inner.action,
                target_hwnd=inner.target_hwnd,
                focused_input=inner.focused_input,
                resolved_mode=mode,
                rule_source=src,
            )
            self.logger.debug("Post-switch focus (%s): %s", reason, res)
            return res
