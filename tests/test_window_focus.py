"""Offline unit tests for post-window-switch focus recovery."""

from __future__ import annotations

import contextlib
import ctypes
import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from misay.config import MisayConfig, load_config, sanitize_focus_rules, save_config
from misay.input_injector import (
    InputInjector,
    classify_button_behavior,
    classify_window_switch_action,
    parse_focus_action,
)
from misay.web_server import ControlPanelServer
from misay.window_focus import (
    FOCUS_MODE_AUTO_INPUT,
    FOCUS_MODE_OFF,
    FOCUS_MODE_WINDOW_ONLY,
    GUI_INMENUMODE,
    UIA_ButtonControlTypeId,
    UIA_DocumentControlTypeId,
    UIA_EditControlTypeId,
    UIA_HyperlinkControlTypeId,
    UIA_PaneControlTypeId,
    UIA_TabItemControlTypeId,
    FocusCandidate,
    FocusResult,
    GuiThreadInfo,
    Rect,
    WindowFocusHelper,
    _GUITHREADINFO,
    _VARIANT,
    compute_safe_click_point,
    generate_blur_probe_points,
    is_editable_focused_element,
    is_excluded_input_candidate,
    is_safe_blur_element,
    is_terminal_window,
    pick_best_input_candidate,
    resolve_canvas_point,
    resolve_window_focus_mode,
    score_input_candidate,
)


def _cand(
    *,
    control_type: int = UIA_EditControlTypeId,
    name: str = "",
    automation_id: str = "",
    class_name: str = "",
    aria_role: str = "",
    rect: Rect = Rect(300, 560, 900, 640),
    is_enabled: bool = True,
    is_focusable: bool = True,
    is_offscreen: bool = False,
    is_password: bool = False,
    has_keyboard_focus: bool = False,
    is_read_only: bool = False,
    is_value_pattern_available: bool = True,
    is_text_edit_pattern_available: bool = False,
    native_hwnd: int = 0,
    process_name: str = "",
    process_id: int = 100,
    handle: object = "el",
) -> FocusCandidate:
    return FocusCandidate(
        control_type=control_type,
        name=name,
        automation_id=automation_id,
        class_name=class_name,
        aria_role=aria_role,
        rect=rect,
        is_enabled=is_enabled,
        is_focusable=is_focusable,
        is_offscreen=is_offscreen,
        is_password=is_password,
        has_keyboard_focus=has_keyboard_focus,
        is_read_only=is_read_only,
        is_value_pattern_available=is_value_pattern_available,
        is_text_edit_pattern_available=is_text_edit_pattern_available,
        native_hwnd=native_hwnd,
        process_name=process_name,
        process_id=process_id,
        handle=handle,
    )


class _FakeFocusBackend:
    enabled = True

    def __init__(self) -> None:
        self.calls = []
        self.fg_sequence = []
        self.fg_hwnd = 200
        self.window_classes = {100: "Chrome_WidgetWin_1", 200: "Chrome_WidgetWin_1"}
        self.window_titles = {}
        self.window_rects = {100: Rect(0, 0, 1200, 800), 200: Rect(0, 0, 1200, 800)}
        self.window_procs = {100: (10, "chrome.exe"), 200: (20, "wechat.exe")}
        self.minimized = set()
        self.gui_info = {200: GuiThreadInfo(hwnd_active=200, hwnd_focus=200)}
        self.gui_info_after_cancel = None
        self.gui_info_after_activate = None
        self.focused_element = None
        self.focused_after_setfocus = None
        self.blurred_after_uia_blur = True
        self.blurred_after_click = True
        self.element_at_point_map = {}
        self.default_element_at_point = _cand(
            control_type=UIA_PaneControlTypeId,
            rect=Rect(0, 0, 1200, 800),
            process_name="chrome.exe",
        )
        self.visible_windows = []
        self.candidates_calls = 0
        self.candidates_by_call = []
        self.point_in_window = True
        self.released_count = 0

    @contextlib.contextmanager
    def dpi_scope(self):
        self.calls.append("dpi_enter")
        try:
            yield
        finally:
            self.calls.append("dpi_exit")

    @contextlib.contextmanager
    def uia_session(self):
        yield

    def get_foreground_hwnd(self) -> int:
        if self.fg_sequence:
            self.fg_hwnd = self.fg_sequence.pop(0)
        return self.fg_hwnd

    def get_window_class(self, hwnd: int) -> str:
        return self.window_classes.get(hwnd, "")

    def get_window_title(self, hwnd: int) -> str:
        return self.window_titles.get(hwnd, "")

    def get_window_rect(self, hwnd: int) -> Rect:
        return self.window_rects.get(hwnd, Rect(0, 0, 1200, 800))

    def get_window_process(self, hwnd: int):
        return self.window_procs.get(hwnd, (0, ""))

    def is_minimized(self, hwnd: int) -> bool:
        return hwnd in self.minimized

    def get_gui_thread_info(self, hwnd: int) -> GuiThreadInfo:
        return self.gui_info.get(hwnd, GuiThreadInfo())

    def cancel_menu_mode(self, hwnd: int) -> None:
        self.calls.append(("cancel_menu_mode", hwnd))
        if self.gui_info_after_cancel is not None:
            self.gui_info[hwnd] = self.gui_info_after_cancel

    def activate_window(self, hwnd: int) -> bool:
        self.calls.append(("activate_window", hwnd))
        self.fg_hwnd = hwnd
        if self.gui_info_after_activate is not None:
            self.gui_info[hwnd] = self.gui_info_after_activate
        return True

    def wake_uia_tree(self, hwnd: int) -> None:
        self.calls.append(("wake_uia_tree", hwnd))

    def get_focused_element(self):
        return self.focused_element

    def get_element_at_point(self, x: int, y: int):
        self.calls.append(("element_at_point", x, y))
        return self.element_at_point_map.get((x, y), self.default_element_at_point)

    def uia_blur_to_window(self, hwnd: int) -> bool:
        self.calls.append(("uia_blur_to_window", hwnd))
        if self.blurred_after_uia_blur:
            self.focused_element = None
        return True

    def list_visible_windows(self):
        return list(self.visible_windows)

    def find_input_candidates(self, hwnd: int):
        idx = self.candidates_calls
        self.candidates_calls += 1
        self.calls.append(("find_candidates", hwnd, idx))
        if idx < len(self.candidates_by_call):
            return list(self.candidates_by_call[idx])
        if self.candidates_by_call:
            return list(self.candidates_by_call[-1])
        return []

    def release_candidates(self, candidates) -> None:
        self.released_count += len(candidates)

    def uia_set_focus(self, cand: FocusCandidate) -> bool:
        self.calls.append(("uia_set_focus", cand.name))
        if self.focused_after_setfocus is not None:
            self.focused_element = self.focused_after_setfocus
        return True

    def focus_child_hwnd(self, top_hwnd: int, child_hwnd: int) -> bool:
        self.calls.append(("focus_child_hwnd", top_hwnd, child_hwnd))
        return True

    def focus_known_child_hwnd(self, top_hwnd: int) -> bool:
        self.calls.append(("focus_known_child_hwnd", top_hwnd))
        return True

    def is_point_in_window(self, x: int, y: int, hwnd: int) -> bool:
        self.calls.append(("is_point_in_window", x, y, hwnd))
        return self.point_in_window

    def safe_click_and_restore(self, x: int, y: int) -> bool:
        self.calls.append(("safe_click_and_restore", x, y))
        if self.blurred_after_click:
            self.focused_element = None
        return True


class _FakeFocusHelper:
    enabled = True

    def __init__(self, result: FocusResult | None = None) -> None:
        self.fg_hwnd = 101
        self.result = result or FocusResult(
            ok=True, action="uia_setfocus", target_hwnd=202, focused_input=True
        )
        self.events = []
        self._lock = threading.Lock()
        self.delay_s = 0.0
        self.ensure_calls = []
        self.action_calls = []
        self.visible_windows = [
            {"hwnd": 10, "pid": 1, "process": "weixin.exe", "class": "Qt51514QWindowIcon", "title": "微信", "minimized": False},
            {"hwnd": 20, "pid": 2, "process": "douyin.exe", "class": "Chrome_WidgetWin_1", "title": "抖音", "minimized": True},
        ]

    def get_foreground_hwnd(self) -> int:
        return self.fg_hwnd

    def list_visible_windows(self, user_rules=(), default_auto_focus=True):
        return [
            {
                **w,
                "mode": resolve_window_focus_mode(w["process"], w["title"], user_rules, default_auto_focus)[0],
                "source": resolve_window_focus_mode(w["process"], w["title"], user_rules, default_auto_focus)[1],
            }
            for w in self.visible_windows
        ]

    def focus_after_window_switch(self, prev_hwnd: int, **kwargs) -> FocusResult:
        with self._lock:
            self.events.append((
                "focus",
                prev_hwnd,
                kwargs.get("reason", ""),
                kwargs.get("focus_input"),
                kwargs.get("focus_rules"),
            ))
        if self.delay_s > 0:
            cancel_evt = kwargs.get("cancel_event")
            if cancel_evt is not None:
                cancel_evt.wait(self.delay_s)
            else:
                time.sleep(self.delay_s)
        return self.result

    def ensure_input_focused(self, expected_hwnd: int = 0, **kwargs) -> FocusResult:
        with self._lock:
            self.ensure_calls.append((expected_hwnd, kwargs.get("retry_lazy_uia")))
            self.events.append(("ensure", expected_hwnd, kwargs.get("retry_lazy_uia")))
        return FocusResult(ok=True, action="uia_setfocus", target_hwnd=expected_hwnd, focused_input=True)

    def toggle_input_focus(self, **kwargs) -> FocusResult:
        with self._lock:
            self.action_calls.append(("toggle", kwargs.get("focus_rules")))
        return FocusResult(ok=True, action="uia_blur", target_hwnd=self.fg_hwnd, focused_input=False)

    def focus_active_input(self, **kwargs) -> FocusResult:
        with self._lock:
            self.action_calls.append(("input", kwargs.get("allow_search"), kwargs.get("focus_rules")))
        return FocusResult(ok=True, action="uia_setfocus", target_hwnd=self.fg_hwnd, focused_input=True)

    def blur_active_input(self, **kwargs) -> FocusResult:
        with self._lock:
            self.action_calls.append(("blur", kwargs.get("focus_rules")))
        return FocusResult(ok=True, action="uia_blur", target_hwnd=self.fg_hwnd, focused_input=False)


class _HookedInjector(InputInjector):
    def __init__(self, events, **kwargs) -> None:
        super().__init__(**kwargs)
        self.events = events
        self._ev_lock = threading.Lock()

    def _send_key(self, key_name: str, is_up: bool) -> bool:
        with self._ev_lock:
            self.events.append(("key", key_name, is_up))
        return True


class TestWindowFocusStructuresAndClassifier(unittest.TestCase):
    def test_ctypes_abi_struct_sizes(self):
        is_64 = ctypes.sizeof(ctypes.c_void_p) == 8
        self.assertEqual(ctypes.sizeof(_VARIANT), 24 if is_64 else 16)
        self.assertEqual(ctypes.sizeof(_GUITHREADINFO), 72 if is_64 else 48)

    def test_classify_window_switch_action_matrix(self):
        cases = [
            (["sticky:lalt+tab"], "sticky"),
            (["sticky:ralt+tab"], "sticky"),
            (["sticky:lctrl+tab"], None),
            (["lalt", "tab"], "mod_hold"),
            (["lalt", "lshift", "tab"], "mod_hold"),
            (["lctrl", "lalt", "tab"], "persistent"),
            (["lwin", "tab"], "persistent"),
            (["lctrl", "tab"], None),
            (["lctrl", "lshift", "tab"], None),
            (["lshift", "tab"], None),
            (["lwin", "d"], None),
            (["enter"], None),
            ([], None),
        ]
        for keys, expected in cases:
            with self.subTest(keys=keys):
                self.assertEqual(classify_window_switch_action(keys), expected)


class TestCandidateFilteringAndRanking(unittest.TestCase):
    def test_wechat_prefers_composer_over_search_and_ignores_search_only(self):
        win = Rect(0, 0, 1000, 700)
        search = _cand(name="搜索", rect=Rect(70, 30, 260, 62), process_name="wechat.exe")
        composer = _cand(name="输入", rect=Rect(280, 560, 980, 680), process_name="wechat.exe")

        self.assertIs(pick_best_input_candidate([search, composer], win), composer)
        self.assertIsNone(pick_best_input_candidate([search], win))

    def test_chrome_chatgpt_excludes_omnibox_and_picks_prompt(self):
        win = Rect(0, 0, 1280, 800)
        omnibox = _cand(
            name="Address and search bar",
            rect=Rect(140, 48, 960, 82),
            process_name="chrome.exe",
        )
        prompt = _cand(
            control_type=UIA_DocumentControlTypeId,
            name="Ask anything",
            aria_role="textbox",
            rect=Rect(340, 620, 940, 700),
            process_name="chrome.exe",
            is_text_edit_pattern_available=True,
        )
        self.assertTrue(is_excluded_input_candidate(omnibox, win))
        self.assertIs(pick_best_input_candidate([omnibox, prompt], win), prompt)

    def test_chrome_youtube_omnibox_and_top_search_returns_none(self):
        win = Rect(0, 0, 1280, 800)
        omnibox = _cand(
            name="地址和搜索栏",
            rect=Rect(140, 48, 960, 82),
            process_name="chrome.exe",
        )
        yt_search = _cand(
            name="Search",
            rect=Rect(320, 92, 820, 130),
            process_name="chrome.exe",
        )
        self.assertIsNone(pick_best_input_candidate([omnibox, yt_search], win))

    def test_google_baidu_homepage_centered_search_is_selected(self):
        win = Rect(0, 0, 1280, 800)
        centered = _cand(
            name="Search",
            rect=Rect(350, 300, 930, 344),
            process_name="chrome.exe",
        )
        sc = score_input_candidate(centered, win)
        self.assertIsNotNone(sc)
        self.assertGreaterEqual(sc, 10.0)
        self.assertIs(pick_best_input_candidate([centered], win), centered)

    def test_explorer_address_and_search_bar_excluded(self):
        win = Rect(0, 0, 1280, 800)
        addr = _cand(name="地址: C:\\Users", rect=Rect(180, 70, 860, 102), process_name="explorer.exe")
        srch = _cand(name="Search Home", rect=Rect(920, 70, 1240, 102), process_name="explorer.exe")
        self.assertTrue(is_excluded_input_candidate(addr, win))
        self.assertTrue(is_excluded_input_candidate(srch, win))
        self.assertIsNone(pick_best_input_candidate([addr, srch], win))

    def test_password_readonly_offscreen_excluded(self):
        win = Rect(0, 0, 1200, 800)
        self.assertTrue(is_excluded_input_candidate(_cand(is_password=True), win))
        self.assertTrue(is_excluded_input_candidate(_cand(is_read_only=True), win))
        self.assertTrue(is_excluded_input_candidate(_cand(is_offscreen=True), win))

    def test_document_editability_and_terminal_recognition(self):
        win = Rect(0, 0, 1280, 800)
        notepad_doc = _cand(
            control_type=UIA_DocumentControlTypeId,
            class_name="RichEditD2DPT",
            rect=Rect(10, 80, 1260, 760),
            process_name="notepad.exe",
            is_value_pattern_available=False,
        )
        chrome_root_doc = _cand(
            control_type=UIA_DocumentControlTypeId,
            class_name="Chrome_RenderWidgetHostHWND",
            aria_role="document",
            rect=Rect(0, 84, 1280, 800),
            process_name="chrome.exe",
            is_value_pattern_available=False,
            is_text_edit_pattern_available=False,
        )
        self.assertTrue(is_editable_focused_element(notepad_doc, win))
        self.assertIsNotNone(pick_best_input_candidate([notepad_doc], win))
        self.assertFalse(is_editable_focused_element(chrome_root_doc, win))
        self.assertTrue(is_excluded_input_candidate(chrome_root_doc, win))
        self.assertTrue(is_terminal_window("WindowsTerminal.exe", "CASCADIA_HOSTING_WINDOW_CLASS"))
        self.assertTrue(is_terminal_window("other.exe", "ConsoleWindowClass"))
        self.assertFalse(is_terminal_window("chrome.exe", "Chrome_WidgetWin_1"))

    def test_compute_safe_click_point_avoids_edges_and_right_buttons(self):
        win = Rect(100, 100, 1100, 800)
        box = Rect(300, 620, 1050, 740)
        pt = compute_safe_click_point(box, win)
        self.assertIsNotNone(pt)
        x, y = pt
        self.assertTrue(box.left < x < (box.left + box.width // 2))
        self.assertTrue(box.top < y < (box.top + box.height // 2))
        # Completely clipped outside window returns None
        self.assertIsNone(compute_safe_click_point(Rect(1200, 900, 1400, 960), win))
        # Partially clipped is clamped inside window inset by 4px
        partial = Rect(1050, 760, 1300, 900)
        pt2 = compute_safe_click_point(partial, win)
        self.assertIsNotNone(pt2)
        self.assertLess(pt2[0], win.right - 4)
        self.assertLess(pt2[1], win.bottom - 4)


class TestWindowFocusHelperPipeline(unittest.TestCase):
    def test_settle_skips_switcher_cancels_menu_activates_and_uia_setfocus(self):
        b = _FakeFocusBackend()
        b.fg_sequence = [999, 999, 200]
        b.window_classes[999] = "MultitaskingViewFrame"
        b.gui_info[200] = GuiThreadInfo(flags=GUI_INMENUMODE, hwnd_active=200, hwnd_focus=0)
        b.gui_info_after_cancel = GuiThreadInfo(flags=0, hwnd_active=200, hwnd_focus=0)
        b.gui_info_after_activate = GuiThreadInfo(flags=0, hwnd_active=200, hwnd_focus=201)
        composer = _cand(name="输入", rect=Rect(300, 560, 900, 680), process_name="wechat.exe", process_id=20, native_hwnd=205)
        b.candidates_by_call = [[composer]]
        b.focused_after_setfocus = composer

        helper = WindowFocusHelper(backend=b)
        res = helper.focus_after_window_switch(100, settle_timeout_s=0.3)

        self.assertTrue(res.ok)
        self.assertEqual(res.action, "uia_setfocus")
        self.assertEqual(res.target_hwnd, 200)
        self.assertTrue(res.focused_input)
        self.assertIn(("cancel_menu_mode", 200), b.calls)
        self.assertIn(("activate_window", 200), b.calls)
        self.assertIn(("uia_set_focus", "输入"), b.calls)
        self.assertIn(("focus_child_hwnd", 200, 205), b.calls)
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "safe_click_and_restore" for c in b.calls))
        self.assertEqual(b.released_count, 1)

    def test_preserves_already_focused_editable_element(self):
        b = _FakeFocusBackend()
        existing = _cand(name="Edit", process_name="wechat.exe", process_id=20, has_keyboard_focus=True)
        b.focused_element = existing
        helper = WindowFocusHelper(backend=b)
        res = helper.focus_after_window_switch(100, settle_timeout_s=0.2)
        self.assertEqual(res.action, "already_focused")
        self.assertTrue(res.focused_input)
        self.assertEqual(b.candidates_calls, 0)

    def test_click_fallback_and_occlusion_abort(self):
        b = _FakeFocusBackend()
        composer = _cand(name="输入", rect=Rect(300, 560, 900, 680), process_name="wechat.exe", process_id=20)
        b.candidates_by_call = [[composer]]
        # SetFocus does NOT move focus -> triggers safe click fallback
        b.focused_after_setfocus = None
        b.point_in_window = True
        helper = WindowFocusHelper(backend=b)
        res = helper.focus_after_window_switch(100, settle_timeout_s=0.2)
        self.assertEqual(res.action, "safe_click")
        self.assertTrue(res.focused_input)
        self.assertTrue(any(isinstance(c, tuple) and c[0] == "safe_click_and_restore" for c in b.calls))

        # Occluded window must NOT be clicked
        b2 = _FakeFocusBackend()
        b2.candidates_by_call = [[composer]]
        b2.focused_after_setfocus = None
        b2.point_in_window = False
        res2 = WindowFocusHelper(backend=b2).focus_after_window_switch(100, settle_timeout_s=0.2)
        self.assertEqual(res2.action, "window_only")
        self.assertFalse(res2.focused_input)
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "safe_click_and_restore" for c in b2.calls))

    def test_lazy_uia_retries_once_and_cancel_aborts(self):
        b = _FakeFocusBackend()
        b.window_classes[200] = "Chrome_WidgetWin_1"
        composer = _cand(name="Prompt", rect=Rect(300, 560, 900, 680), process_name="chrome.exe", process_id=20)
        b.candidates_by_call = [[], [composer]]
        b.focused_after_setfocus = composer

        res = WindowFocusHelper(backend=b).focus_after_window_switch(100, settle_timeout_s=0.2)
        self.assertEqual(b.candidates_calls, 2)
        self.assertEqual(res.action, "uia_setfocus")

        cancel_evt = threading.Event()
        cancel_evt.set()
        b2 = _FakeFocusBackend()
        res_cancel = WindowFocusHelper(backend=b2).focus_after_window_switch(
            100, cancel_event=cancel_evt
        )
        self.assertEqual(res_cancel.action, "cancelled")
        self.assertFalse(res_cancel.ok)

    def test_focus_input_false_returns_window_only(self):
        b = _FakeFocusBackend()
        b.gui_info[200] = GuiThreadInfo(hwnd_active=200, hwnd_focus=0)
        b.gui_info_after_activate = GuiThreadInfo(hwnd_active=200, hwnd_focus=200)
        res = WindowFocusHelper(backend=b).focus_after_window_switch(
            100, focus_input=False, settle_timeout_s=0.2
        )
        self.assertEqual(res.action, "window_only")
        self.assertFalse(res.focused_input)
        self.assertEqual(res.resolved_mode, FOCUS_MODE_WINDOW_ONLY)
        self.assertEqual(b.candidates_calls, 0)

    def test_focus_rules_off_window_only_and_auto_input(self):
        b = _FakeFocusBackend()
        b.window_procs[200] = (20, "douyin.exe")
        b.window_titles[200] = "抖音"
        helper = WindowFocusHelper(backend=b)

        # Built-in media rule keeps Douyin window_only without querying UIA
        res_media = helper.focus_after_window_switch(100, settle_timeout_s=0.2)
        self.assertEqual(res_media.action, "window_only")
        self.assertEqual(res_media.resolved_mode, FOCUS_MODE_WINDOW_ONLY)
        self.assertEqual(res_media.rule_source, "builtin_media")
        self.assertEqual(b.candidates_calls, 0)

        # Explicit "off" rule skips activation and UIA completely
        b.calls.clear()
        b.gui_info[200] = GuiThreadInfo(flags=GUI_INMENUMODE, hwnd_active=200, hwnd_focus=0)
        res_off = helper.focus_after_window_switch(
            100,
            settle_timeout_s=0.2,
            focus_rules=[{"match": "douyin.exe", "match_type": "process", "mode": "off"}],
        )
        self.assertEqual(res_off.action, "rule_off")
        self.assertEqual(res_off.resolved_mode, FOCUS_MODE_OFF)
        self.assertEqual(res_off.rule_source, "user_rule")
        self.assertFalse(any(isinstance(c, tuple) and c[0] in ("cancel_menu_mode", "activate_window") for c in b.calls))

    def test_weixin_canvas_focus_blur_and_toggle_fallback(self):
        b = _FakeFocusBackend()
        b.window_procs[200] = (20, "weixin.exe")
        b.window_classes[200] = "Qt51514QWindowIcon"
        b.window_titles[200] = "微信"
        b.window_rects[200] = Rect(500, 140, 1500, 940)  # width=1000 >= 700
        b.candidates_by_call = [[], []]
        helper = WindowFocusHelper(backend=b)

        res1 = helper.focus_after_window_switch(100, settle_timeout_s=0.2)
        self.assertEqual(res1.action, "canvas_click")
        self.assertTrue(res1.focused_input)
        self.assertIn(("wake_uia_tree", 200), b.calls)
        self.assertIn(("safe_click_and_restore", 1100, 844), b.calls)

        # Toggle while canvas state is focused -> canvas_blur
        b.calls.clear()
        res2 = helper.toggle_input_focus()
        self.assertEqual(res2.action, "canvas_blur")
        self.assertFalse(res2.focused_input)
        self.assertIn(("safe_click_and_restore", 1120, 176), b.calls)

        # Toggle again -> canvas_click
        b.calls.clear()
        res3 = helper.toggle_input_focus()
        self.assertEqual(res3.action, "canvas_click")
        self.assertTrue(res3.focused_input)

    def test_manual_focus_allow_search_and_blur_safety(self):
        # 1. Manual focus_active_input(allow_search=True) focuses top search bar
        b = _FakeFocusBackend()
        b.window_procs[200] = (20, "douyin.exe")
        b.window_rects[200] = Rect(0, 0, 1280, 800)
        search_box = _cand(name="搜索", rect=Rect(320, 100, 820, 140), process_name="douyin.exe", process_id=20)
        b.candidates_by_call = [[search_box]]
        b.focused_after_setfocus = search_box
        helper = WindowFocusHelper(backend=b)
        self.assertIsNone(pick_best_input_candidate([search_box], b.window_rects[200], allow_search=False))
        res_f = helper.focus_active_input(allow_search=True)
        self.assertEqual(res_f.action, "uia_setfocus")
        self.assertTrue(res_f.focused_input)

        # 2. UIA blur succeeds without click
        res_b = helper.blur_active_input()
        self.assertEqual(res_b.action, "uia_blur")
        self.assertFalse(res_b.focused_input)
        self.assertFalse(any(isinstance(c, tuple) and c[0] == "safe_click_and_restore" for c in b.calls))

        # 3. Already blurred returns already_blurred
        res_ab = helper.blur_active_input()
        self.assertEqual(res_ab.action, "already_blurred")

        # 4. Safe click fallback skips unsafe elements (Button/Hyperlink/TabItem) and clicks Pane
        b2 = _FakeFocusBackend()
        b2.window_procs[200] = (20, "chrome.exe")
        b2.window_rects[200] = Rect(0, 0, 1200, 800)
        focused = _cand(name="评论", rect=Rect(300, 620, 900, 680), process_name="chrome.exe", process_id=20)
        b2.focused_element = focused
        b2.blurred_after_uia_blur = False
        b2.blurred_after_click = True
        pts = generate_blur_probe_points(b2.window_rects[200], focused.rect, "chrome.exe")
        self.assertGreaterEqual(len(pts), 2)
        b2.element_at_point_map[pts[0]] = _cand(control_type=UIA_ButtonControlTypeId, rect=Rect(0, 0, 1200, 800), process_name="chrome.exe")
        b2.element_at_point_map[pts[1]] = _cand(control_type=UIA_PaneControlTypeId, rect=Rect(0, 0, 1200, 800), process_name="chrome.exe")
        res_sb = WindowFocusHelper(backend=b2).blur_active_input()
        self.assertEqual(res_sb.action, "safe_blur_click")
        self.assertIn(("safe_click_and_restore", pts[1][0], pts[1][1]), b2.calls)
        self.assertNotIn(("safe_click_and_restore", pts[0][0], pts[0][1]), b2.calls)

        # 5. Toggle focuses when blurred, blurs when focused
        b3 = _FakeFocusBackend()
        b3.window_procs[200] = (20, "orca.exe")
        tb = _cand(name="Ask", rect=Rect(300, 620, 900, 680), process_name="orca.exe", process_id=20)
        b3.candidates_by_call = [[tb]]
        b3.focused_after_setfocus = tb
        h3 = WindowFocusHelper(backend=b3)
        self.assertEqual(h3.toggle_input_focus().action, "uia_setfocus")
        self.assertEqual(h3.toggle_input_focus().action, "uia_blur")


class TestPerWindowPolicyAndBlurHelpers(unittest.TestCase):
    def test_resolve_window_focus_mode_matrix(self):
        # Built-in media/video apps default to window_only
        self.assertEqual(
            resolve_window_focus_mode("Douyin.exe", "抖音"),
            (FOCUS_MODE_WINDOW_ONLY, "builtin_media"),
        )
        self.assertEqual(
            resolve_window_focus_mode("chrome.exe", "抖音-记录美好生活 - Google Chrome"),
            (FOCUS_MODE_WINDOW_ONLY, "builtin_media"),
        )
        self.assertEqual(
            resolve_window_focus_mode("chrome.exe", "YouTube"),
            (FOCUS_MODE_WINDOW_ONLY, "builtin_media"),
        )
        self.assertEqual(
            resolve_window_focus_mode("msedge.exe", "哔哩哔哩 (゜-゜)つロ"),
            (FOCUS_MODE_WINDOW_ONLY, "builtin_media"),
        )
        # Chat / AI apps follow global default
        self.assertEqual(
            resolve_window_focus_mode("Weixin.exe", "微信"),
            (FOCUS_MODE_AUTO_INPUT, "default"),
        )
        self.assertEqual(
            resolve_window_focus_mode("Orca.exe", "Orca", default_auto_focus=False),
            (FOCUS_MODE_WINDOW_ONLY, "default"),
        )
        # User rules override built-in media & global default
        rules = [
            {"match": "douyin.exe", "match_type": "process", "mode": "auto_input"},
            {"match": "Weixin", "match_type": "auto", "mode": "auto_input"},
            {"match": "game", "match_type": "title", "mode": "off"},
        ]
        self.assertEqual(
            resolve_window_focus_mode("douyin.exe", "抖音", user_rules=rules),
            (FOCUS_MODE_AUTO_INPUT, "user_rule"),
        )
        self.assertEqual(
            resolve_window_focus_mode("Weixin.exe", "微信", user_rules=rules, default_auto_focus=False),
            (FOCUS_MODE_AUTO_INPUT, "user_rule"),
        )
        self.assertEqual(
            resolve_window_focus_mode("app.exe", "My Game Window", user_rules=rules),
            (FOCUS_MODE_OFF, "user_rule"),
        )

    def test_real_orca_root_web_area_is_readonly_and_safe_for_blur(self):
        win = Rect(0, 0, 1920, 1040)
        root_web = _cand(
            control_type=UIA_DocumentControlTypeId,
            automation_id="RootWebArea",
            aria_role="document",
            name="Orca",
            rect=win,
            is_read_only=True,
            is_value_pattern_available=True,
            is_text_edit_pattern_available=True,
            process_name="orca.exe",
        )
        self.assertFalse(is_editable_focused_element(root_web, win))
        self.assertTrue(is_excluded_input_candidate(root_web, win))
        self.assertTrue(is_safe_blur_element(root_web, win, (960, 400)))
        self.assertFalse(is_safe_blur_element(_cand(control_type=UIA_HyperlinkControlTypeId, process_name="chrome.exe"), win, (500, 400)))
        self.assertFalse(is_safe_blur_element(_cand(control_type=UIA_TabItemControlTypeId, process_name="chrome.exe"), win, (200, 20)))
        # Top-right caption button zone rejected even for Pane
        self.assertFalse(is_safe_blur_element(_cand(control_type=UIA_PaneControlTypeId, process_name="orca.exe"), win, (1860, 20)))

    def test_canvas_point_custom_rule_override(self):
        win = Rect(100, 100, 1100, 900)
        rule = {"match": "custom.exe", "match_type": "process", "mode": "auto_input", "focus_point": [0.5, 0.9]}
        self.assertEqual(resolve_canvas_point("focus", "custom.exe", "MyClass", win, rule), (600, 820))
        self.assertIsNone(resolve_canvas_point("focus", "chrome.exe", "Chrome_WidgetWin_1", win, None))


class TestInputInjectorFocusIntegration(unittest.TestCase):
    def test_sticky_alt_tab_confirm_timeout_cancel_voice_and_other_key(self):
        mapping = {
            "kbd:0x65": ["sticky:lalt+tab"],
            "kbd:0x28": ["enter"],
            "kbd:0xF1": ["esc"],
            "kbd:0x80": ["vol_up"],
        }

        # 1. Confirm schedules async focus recovery
        events = []
        helper = _FakeFocusHelper()
        inj = _HookedInjector(events, sticky_timeout_s=0.25, focus_helper=helper)
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        inj.on_button_press("kbd:0x28", mapping)
        inj.on_button_release("kbd:0x28")
        inj._await_pending_focus(timeout_s=0.5)
        self.assertEqual(len(helper.events), 1)
        self.assertEqual(helper.events[0][:3], ("focus", 101, "sticky_confirm_key"))
        self.assertTrue(helper.events[0][3])

        # 2. Timeout schedules async focus recovery
        helper2 = _FakeFocusHelper()
        inj2 = _HookedInjector([], sticky_timeout_s=0.06, focus_helper=helper2)
        inj2.on_button_press("kbd:0x65", mapping)
        inj2.on_button_release("kbd:0x65")
        time.sleep(0.14)
        inj2._await_pending_focus(timeout_s=0.5)
        self.assertEqual(len(helper2.events), 1)
        self.assertEqual(helper2.events[0][2], "sticky_timeout")

        # 3. Cancel does NOT trigger focus recovery
        helper3 = _FakeFocusHelper()
        inj3 = _HookedInjector([], sticky_timeout_s=0.25, focus_helper=helper3)
        inj3.on_button_press("kbd:0x65", mapping)
        inj3.on_button_release("kbd:0x65")
        inj3.on_button_press("kbd:0xF1", mapping)
        inj3.on_button_release("kbd:0xF1")
        time.sleep(0.05)
        self.assertEqual(helper3.events, [])

        # 4. Voice start runs sync focus recovery before voice shortcut
        combined = []

        class _OrderedHelper(_FakeFocusHelper):
            def focus_after_window_switch(self, prev_hwnd, **kwargs):
                combined.append(("focus", kwargs.get("reason", "")))
                return self.result

        inj4 = _HookedInjector(combined, sticky_timeout_s=0.3, focus_helper=_OrderedHelper())
        inj4.on_button_press("kbd:0x65", mapping)
        inj4.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        focus_idx = combined.index(("focus", "sticky_voice_start"))
        lalt_up_idx = combined.index(("key", "lalt", True))
        ralt_down_idx = combined.index(("key", "ralt", False))
        self.assertLess(lalt_up_idx, focus_idx)
        self.assertLess(focus_idx, ralt_down_idx)

        # 5. Other key runs sync focus recovery before sending itself
        combined5 = []

        class _OrderedHelper5(_FakeFocusHelper):
            def focus_after_window_switch(self, prev_hwnd, **kwargs):
                combined5.append(("focus", kwargs.get("reason", "")))
                return self.result

        inj5 = _HookedInjector(combined5, sticky_timeout_s=0.3, focus_helper=_OrderedHelper5())
        inj5.on_button_press("kbd:0x65", mapping)
        inj5.on_button_press("kbd:0x80", mapping)
        inj5.on_button_release("kbd:0x80")
        self.assertLess(
            combined5.index(("focus", "sticky_other_key")),
            combined5.index(("key", "vol_up", False)),
        )

    def test_mod_hold_alt_tab_release_and_voice_awaits_pending_focus(self):
        events = []

        class _SlowHelper(_FakeFocusHelper):
            def focus_after_window_switch(self, prev_hwnd, **kwargs):
                time.sleep(0.06)
                events.append(("focus_done", kwargs.get("reason", "")))
                return self.result

        inj = _HookedInjector(events, focus_helper=_SlowHelper())
        mapping = {"kbd:0x65": ["lalt", "tab"]}
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        inj.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        self.assertLess(
            events.index(("focus_done", "mod_hold_release")),
            events.index(("key", "ralt", False)),
        )

    def test_persistent_switchers_arrows_enter_vs_esc(self):
        mapping = {
            "kbd:0x65": ["lctrl", "lalt", "tab"],
            "kbd:0x4A": ["lwin", "tab"],
            "kbd:0x4F": ["right"],
            "kbd:0x28": ["enter"],
            "kbd:0xF1": ["esc"],
        }
        helper = _FakeFocusHelper()
        inj = _HookedInjector([], focus_helper=helper)
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        inj.on_button_press("kbd:0x4F", mapping)
        inj.on_button_release("kbd:0x4F")
        self.assertEqual(helper.events, [])
        inj.on_button_press("kbd:0x28", mapping)
        inj.on_button_release("kbd:0x28")
        inj._await_pending_focus(timeout_s=0.5)
        self.assertEqual(len(helper.events), 1)
        self.assertEqual(helper.events[0][:3], ("focus", 101, "persistent_confirm"))

        # Win+Tab cancelled with Esc does NOT schedule focus recovery
        helper2 = _FakeFocusHelper()
        inj2 = _HookedInjector([], focus_helper=helper2)
        inj2.on_button_press("kbd:0x4A", mapping)
        inj2.on_button_release("kbd:0x4A")
        inj2.on_button_press("kbd:0xF1", mapping)
        inj2.on_button_release("kbd:0xF1")
        time.sleep(0.05)
        self.assertEqual(helper2.events, [])

    def test_slow_page_one_shot_voice_retry_and_disabled_setting(self):
        helper = _FakeFocusHelper(
            result=FocusResult(
                ok=True,
                action="window_only",
                target_hwnd=303,
                focused_input=False,
                resolved_mode=FOCUS_MODE_AUTO_INPUT,
            )
        )
        inj = _HookedInjector([], focus_helper=helper, auto_focus_after_switch=True)
        mapping = {"kbd:0x65": ["lalt", "tab"]}
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        inj._await_pending_focus(timeout_s=0.5)
        inj.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        self.assertEqual(helper.ensure_calls, [(303, False)])
        # One-shot: second voice start does NOT re-call ensure_input_focused
        inj.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        self.assertEqual(helper.ensure_calls, [(303, False)])

        # window_only (e.g. Douyin) must NEVER arm slow-page voice retry
        helper_media = _FakeFocusHelper(
            result=FocusResult(
                ok=True,
                action="window_only",
                target_hwnd=404,
                focused_input=False,
                resolved_mode=FOCUS_MODE_WINDOW_ONLY,
                rule_source="builtin_media",
            )
        )
        inj_media = _HookedInjector([], focus_helper=helper_media, auto_focus_after_switch=True)
        inj_media.on_button_press("kbd:0x65", mapping)
        inj_media.on_button_release("kbd:0x65")
        inj_media._await_pending_focus(timeout_s=0.5)
        inj_media.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        self.assertEqual(helper_media.ensure_calls, [])

        helper_off = _FakeFocusHelper()
        inj_off = _HookedInjector([], focus_helper=helper_off, auto_focus_after_switch=False)
        inj_off.on_button_press("kbd:0x65", mapping)
        inj_off.on_button_release("kbd:0x65")
        inj_off._await_pending_focus(timeout_s=0.5)
        self.assertEqual(helper_off.events[0][3], False)
        inj_off.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        self.assertEqual(helper_off.ensure_calls, [])

    def test_focus_actions_and_rules_propagation(self):
        self.assertEqual(parse_focus_action(["focus:toggle"]), "toggle")
        self.assertEqual(parse_focus_action(["focus:input"]), "input")
        self.assertEqual(parse_focus_action(["focus:blur"]), "blur")
        self.assertIsNone(parse_focus_action(["lalt", "tab"]))
        self.assertEqual(classify_button_behavior(["focus:toggle"]).kind, "focus_action")

        rules = [{"match": "douyin.exe", "match_type": "process", "mode": "window_only"}]
        events = []
        helper = _FakeFocusHelper()
        inj = _HookedInjector(events, sticky_timeout_s=0.3, focus_helper=helper, focus_rules=rules)
        mapping = {
            "kbd:0x65": ["sticky:lalt+tab"],
            "kbd:0x4A": ["focus:toggle"],
            "kbd:0xF1": ["focus:blur"],
            "kbd:0x28": ["focus:input"],
        }
        # Sticky active + focus:toggle releases sticky first without scheduling switch recovery
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_press("kbd:0x4A", mapping)
        inj.on_button_release("kbd:0x4A")
        self.assertEqual(helper.events, [])
        self.assertEqual(helper.action_calls[0], ("toggle", rules))
        self.assertIn(("key", "lalt", True), events)

        inj.on_button_press("kbd:0x28", mapping)
        inj.on_button_release("kbd:0x28")
        inj.on_button_press("kbd:0xF1", mapping)
        inj.on_button_release("kbd:0xF1")
        self.assertEqual(helper.action_calls[1], ("input", True, rules))
        self.assertEqual(helper.action_calls[2], ("blur", rules))

        # Switching propagates focus_rules into focus_after_window_switch
        inj.on_button_press("kbd:0x65", mapping)
        inj.release_all_held()
        inj2 = _HookedInjector([], focus_helper=helper, focus_rules=rules)
        inj2.on_button_press("kbd:0x65", {"kbd:0x65": ["lalt", "tab"]})
        inj2.on_button_release("kbd:0x65")
        inj2._await_pending_focus(timeout_s=0.5)
        self.assertEqual(helper.events[-1][4], rules)


class TestConfigWebAndPackagingWiring(unittest.TestCase):
    def test_config_roundtrip_and_api_wiring(self):
        sanitized = sanitize_focus_rules(
            [
                {"match": " douyin.exe ", "match_type": "process", "mode": "window_only", "label": "抖音"},
                {"match": "", "mode": "off"},
                {"match": "badmode", "mode": "invalid"},
                {"match": "custom.exe", "match_type": "weird", "mode": "auto_input", "focus_point": [0.5, 0.85], "blur_point": [2.0, 0.1]},
            ]
        )
        self.assertEqual(
            sanitized,
            [
                {"match": "douyin.exe", "match_type": "process", "mode": "window_only", "label": "抖音"},
                {"match": "custom.exe", "match_type": "auto", "mode": "auto_input", "focus_point": [0.5, 0.85]},
            ],
        )

        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            bond_path = Path(td) / "bonds.json"
            cfg = load_config(cfg_path)
            self.assertTrue(cfg.auto_focus_after_switch)
            self.assertEqual(cfg.focus_rules, [])
            cfg.auto_focus_after_switch = False
            cfg.focus_rules = sanitized
            save_config(cfg, cfg_path)
            loaded = load_config(cfg_path)
            self.assertFalse(loaded.auto_focus_after_switch)
            self.assertEqual(loaded.focus_rules, sanitized)

            cfg2 = MisayConfig(bond_store_path=str(bond_path))
            injector = _HookedInjector([], focus_helper=_FakeFocusHelper(), auto_focus_after_switch=True)
            fake_ble = SimpleNamespace(
                state=SimpleNamespace(
                    status="connected",
                    battery_pct=90,
                    last_error="",
                    frames_total=0,
                    drops_total=0,
                    device_name="小米蓝牙语音遥控器",
                ),
                request_reconnect=lambda: None,
                clear_bond_and_reconnect=lambda: None,
                apply_mic_mode=lambda: None,
            )
            with (
                mock.patch("misay.web_server.save_config", lambda c: save_config(c, cfg_path)),
                mock.patch("misay.web_server.get_runtime_path", return_value=Path(td) / "runtime.json"),
                mock.patch("misay.web_server.ui_window.close_existing_ui_window"),
                mock.patch(
                    "misay.vbcable_manager.get_vbcable_status",
                    return_value={"installed": False, "speaker_protected": True, "is_default_mic": False},
                ),
                mock.patch("misay.winusb_manager.list_bluetooth_usb_dongles", return_value=[]),
                mock.patch(
                    "misay.winusb_manager.inspect_system_environment",
                    return_value={"platform": "win32", "os_name": "Windows 11", "is_admin": True},
                ),
                mock.patch("misay.web_server.get_firmware_cache_status", return_value={"files": [], "cache_dir": td}),
            ):
                srv = ControlPanelServer(
                    config=cfg2,
                    audio_bridge=None,
                    ble_bridge=fake_ble,
                    input_injector=injector,
                    get_autostart=lambda: False,
                    set_autostart=lambda v: v,
                )
                srv.start()
                try:
                    base = f"http://127.0.0.1:{srv.port}"

                    def call(path, method="GET", payload=None):
                        headers = {"X-Misay-Token": srv.token}
                        data = None
                        if payload is not None:
                            data = json.dumps(payload).encode("utf-8")
                            headers["Content-Type"] = "application/json"
                        req = urllib.request.Request(
                            f"{base}{path}", data=data, headers=headers, method=method
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    st = call("/api/state")
                    self.assertTrue(st["config"]["auto_focus_after_switch"])
                    self.assertEqual(st["config"]["focus_rules"], [])

                    wins = call("/api/windows")
                    self.assertEqual(len(wins["windows"]), 2)
                    self.assertEqual(wins["windows"][1]["mode"], FOCUS_MODE_WINDOW_ONLY)

                    res = call(
                        "/api/config",
                        "POST",
                        {
                            "auto_focus_after_switch": False,
                            "focus_rules": [
                                {"match": "douyin.exe", "match_type": "process", "mode": "auto_input"},
                                {"match": "invalid", "mode": "bogus"},
                            ],
                        },
                    )
                    self.assertTrue(res["ok"])
                    self.assertFalse(cfg2.auto_focus_after_switch)
                    self.assertFalse(injector.auto_focus_after_switch)
                    self.assertFalse(res["state"]["config"]["auto_focus_after_switch"])
                    expected_rules = [{"match": "douyin.exe", "match_type": "process", "mode": "auto_input"}]
                    self.assertEqual(cfg2.focus_rules, expected_rules)
                    self.assertEqual(injector.focus_rules, expected_rules)
                    self.assertEqual(res["state"]["config"]["focus_rules"], expected_rules)

                    wins2 = call("/api/windows")
                    self.assertEqual(wins2["windows"][1]["mode"], FOCUS_MODE_AUTO_INPUT)
                    self.assertEqual(wins2["windows"][1]["source"], "user_rule")
                finally:
                    srv.stop()

    def test_ui_and_spec_wiring(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "misay" / "web_ui" / "index.html").read_text(encoding="utf-8")
        js = (root / "misay" / "web_ui" / "app.js").read_text(encoding="utf-8")
        spec = (root / "packaging" / "misay.spec").read_text(encoding="utf-8")

        self.assertIn('id="chk-auto-focus"', html)
        self.assertIn("切换窗口后自动聚焦目标输入框", html)
        self.assertIn('id="focus-rules-card"', html)
        self.assertIn('id="btn-refresh-windows"', html)
        self.assertIn('id="focus-rules-tbody"', html)
        self.assertIn("chk-auto-focus", js)
        self.assertIn("auto_focus_after_switch", js)
        self.assertIn("focus_rules", js)
        self.assertIn("focus:toggle", js)
        self.assertIn("/api/windows", js)
        self.assertIn('"misay.window_focus"', spec)


if __name__ == "__main__":
    unittest.main()
