"""Offline unit tests for the 3-layer Semantic Air-Mouse engine, overlay, and web API."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from misay.air_mouse import (
    SemanticAirMouseController,
    bisect_rect,
    compute_glide_speed,
    filter_and_dedup_targets,
    pick_directional_target,
    sanitize_air_mouse,
)
from misay.air_mouse_overlay import OverlaySnapshot, _NoopOverlay, _pill_text, render_overlay_image
from misay.config import MisayConfig, load_config, save_config
from misay.input_injector import InputInjector, classify_button_behavior, parse_mouse_action
from misay.web_server import ControlPanelServer
from misay.window_focus import (
    InteractiveElement,
    Rect,
    UIA_ButtonControlTypeId,
    UIA_EditControlTypeId,
    UIA_HyperlinkControlTypeId,
    UIA_ListItemControlTypeId,
)


class _FakeMouseDriver:
    def __init__(self, pos=(960, 540), monitor=Rect(0, 0, 1920, 1080)) -> None:
        self.pos = list(pos)
        self.monitor = monitor
        self.events = []

    def get_cursor_pos(self):
        return (self.pos[0], self.pos[1])

    def get_active_monitor_rect(self, x=None, y=None):
        return self.monitor

    def mouse_move_abs(self, x, y, *, dragging=False):
        self.pos = [int(x), int(y)]
        self.events.append(("move_abs", int(x), int(y), bool(dragging)))
        return True

    def mouse_move_rel(self, dx, dy, *, dragging=False):
        self.pos = [self.pos[0] + int(dx), self.pos[1] + int(dy)]
        self.events.append(("move_rel", int(dx), int(dy), bool(dragging)))
        return True

    def mouse_button(self, button, is_up):
        self.events.append(("button", button, bool(is_up)))
        return True

    def mouse_click(self, button="left", hold_ms=18):
        self.events.append(("click", button))
        return True

    def mouse_wheel(self, delta_notches):
        self.events.append(("wheel", int(delta_notches)))
        return True

    def tap_combo(self, keys, hold_ms=25):
        self.events.append(("tap_combo", tuple(keys)))


class _FakeFocusHelper:
    enabled = True

    def __init__(self, elems=None, win_rect=Rect(0, 0, 1920, 1080), hwnd=100) -> None:
        self.elems = list(elems or [])
        self.win_rect = win_rect
        self.hwnd = hwnd

    def get_foreground_hwnd(self):
        return self.hwnd

    def scan_interactive_elements(self, hwnd=0, *, allow_wake=True, max_elements=180):
        return (self.hwnd, self.win_rect, list(self.elems))

    def list_visible_windows(self, **_kwargs):
        return []


class _IsolatedInjector(InputInjector):
    def __init__(self, *args, **kwargs) -> None:
        self.sent_keys = []
        super().__init__(*args, **kwargs)

    def _send_key(self, key_name: str, is_up: bool) -> bool:
        self.sent_keys.append((key_name, is_up))
        return True


class TestAirMousePureAlgorithms(unittest.TestCase):
    def test_parse_and_classify_mouse_actions(self) -> None:
        self.assertEqual(parse_mouse_action(["mouse:toggle"]), "toggle")
        self.assertEqual(parse_mouse_action(["MOUSE:QUAD"]), "quad")
        self.assertIsNone(parse_mouse_action(["mouse:toggle", "a"]))
        self.assertIsNone(parse_mouse_action(["focus:toggle"]))
        beh = classify_button_behavior(["mouse:toggle"])
        self.assertEqual(beh.kind, "mouse_action")
        self.assertEqual(beh.trigger, "toggle")

    def test_sanitize_air_mouse_and_config_roundtrip(self) -> None:
        bad = {
            "default_layer": "invalid",
            "glide_speed": 9.9,
            "nudge_px": 1,
            "scroll_step": 99,
            "show_overlay": 0,
            "auto_exit_seconds": -5,
            "back_exits": False,
        }
        clean = sanitize_air_mouse(bad)
        self.assertEqual(clean["default_layer"], "semantic")
        self.assertEqual(clean["glide_speed"], 2.0)
        self.assertEqual(clean["nudge_px"], 4)
        self.assertEqual(clean["scroll_step"], 6)
        self.assertFalse(clean["show_overlay"])
        self.assertEqual(clean["auto_exit_seconds"], 0)
        self.assertFalse(clean["back_exits"])

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = MisayConfig(air_mouse={"default_layer": "quad", "glide_speed": 1.4, "nudge_px": 18})
            save_config(cfg, p)
            loaded = load_config(p)
            self.assertEqual(loaded.air_mouse["default_layer"], "quad")
            self.assertEqual(loaded.air_mouse["glide_speed"], 1.4)
            self.assertEqual(loaded.air_mouse["nudge_px"], 18)

    def test_filter_and_dedup_targets(self) -> None:
        win = Rect(0, 0, 1000, 800)
        raw = [
            # Too tiny -> drop
            InteractiveElement(UIA_ButtonControlTypeId, "tiny", Rect(10, 10, 14, 14), "button"),
            # Huge wrapper (>85%) -> drop
            InteractiveElement(UIA_ListItemControlTypeId, "bg", Rect(0, 0, 1000, 780), "listitem"),
            # Partially off-window -> clipped inside
            InteractiveElement(UIA_ButtonControlTypeId, "edge", Rect(-20, 100, 80, 140), "button"),
            # Duplicate centers: Button beats ListItem
            InteractiveElement(UIA_ListItemControlTypeId, "row", Rect(200, 200, 320, 260), "listitem"),
            InteractiveElement(UIA_ButtonControlTypeId, "play", Rect(220, 210, 300, 250), "button"),
        ]
        out = filter_and_dedup_targets(raw, win)
        self.assertEqual(len(out), 2)
        names = {e.name for e in out}
        self.assertEqual(names, {"edge", "play"})
        edge = next(e for e in out if e.name == "edge")
        self.assertEqual(edge.rect.left, 0)

    def test_pick_directional_target(self) -> None:
        targets = [
            InteractiveElement(UIA_ButtonControlTypeId, "center", Rect(400, 400, 500, 450), "button"),
            InteractiveElement(UIA_ButtonControlTypeId, "right_aligned", Rect(600, 400, 700, 450), "button"),
            InteractiveElement(UIA_HyperlinkControlTypeId, "right_diag_closer", Rect(560, 520, 620, 560), "link"),
            InteractiveElement(UIA_ButtonControlTypeId, "left", Rect(100, 400, 200, 450), "button"),
            InteractiveElement(UIA_EditControlTypeId, "up", Rect(400, 100, 500, 140), "edit"),
            InteractiveElement(UIA_ButtonControlTypeId, "down", Rect(400, 700, 500, 750), "button"),
            InteractiveElement(UIA_ButtonControlTypeId, "far_diag_only", Rect(900, 900, 960, 940), "button"),
        ]
        cur = targets[0].rect
        self.assertEqual(pick_directional_target(cur.center, "right", targets, cur).name, "right_aligned")
        self.assertEqual(pick_directional_target(cur.center, "left", targets, cur).name, "left")
        self.assertEqual(pick_directional_target(cur.center, "up", targets, cur).name, "up")
        self.assertEqual(pick_directional_target(cur.center, "down", targets, cur).name, "down")
        self.assertIsNone(pick_directional_target((930, 920), "right", targets, targets[-1].rect))
        self.assertIsNone(pick_directional_target((100, 100), "left", []))

    def test_bisect_rect_4k_convergence_and_clamp(self) -> None:
        mon = Rect(0, 0, 3840, 2160)
        box = mon
        for d in ("right", "down", "left", "up", "right", "down", "left", "up", "right", "down", "left", "up", "right", "down"):
            box = bisect_rect(box, d, min_size=12, clamp_rect=mon)
        self.assertLessEqual(box.width, 40)
        self.assertLessEqual(box.height, 40)

        # Min-size shifts without collapsing below min_size and clamps to monitor
        tiny = Rect(0, 0, 14, 14)
        shifted_left = bisect_rect(tiny, "left", min_size=12, clamp_rect=mon)
        self.assertEqual(shifted_left.left, 0)
        self.assertGreaterEqual(shifted_left.width, 12)
        shifted_right = bisect_rect(Rect(3826, 0, 3840, 14), "right", min_size=12, clamp_rect=mon)
        self.assertEqual(shifted_right.right, 3840)

    def test_compute_glide_speed(self) -> None:
        self.assertEqual(compute_glide_speed(0.05, 1.0), 0.0)
        self.assertEqual(compute_glide_speed(0.15, 1.0), 0.0)
        v_low = compute_glide_speed(0.20, 1.0)
        v_mid = compute_glide_speed(0.65, 1.0)
        v_hi = compute_glide_speed(1.50, 1.0)
        self.assertGreater(v_mid, v_low)
        self.assertGreater(v_hi, v_mid)
        self.assertAlmostEqual(v_hi, 1050.0)
        self.assertAlmostEqual(compute_glide_speed(1.50, 1.5), 1575.0)

    def test_overlay_renderer_all_layers(self) -> None:
        mon = Rect(0, 0, 640, 360)
        cases = (
            ("semantic", False, "发送按钮", 2),
            ("semantic", False, "", 0),
            ("semantic", True, "发送按钮", 2),
            ("quad", False, "", 0),
            ("glide", False, "", 0),
            ("glide", True, "", 0),
        )
        for layer, dragging, tname, tcnt in cases:
            snap = OverlaySnapshot(
                active=True,
                layer=layer,
                dragging=dragging,
                monitor_rect=mon,
                target_rect=Rect(100, 80, 220, 130) if (layer == "semantic" and tname) else None,
                target_name=tname,
                candidates=(Rect(100, 80, 220, 130), Rect(300, 200, 420, 250)),
                quad_box=Rect(160, 90, 480, 270) if layer == "quad" else None,
                cursor_pos=(320, 180),
                hint="无语义控件，按主页键切四象限" if (layer == "semantic" and tcnt == 0) else "",
                target_count=tcnt,
            )
            txt = _pill_text(snap)
            self.assertNotIn("⌂", txt)
            self.assertNotIn("↩", txt)
            dest, img = render_overlay_image(snap)
            self.assertEqual(img.mode, "RGBA")
            if layer == "glide":
                self.assertLess(img.height, 80)
                self.assertGreaterEqual(dest.width, 300)
            else:
                self.assertEqual((dest.width, dest.height), (640, 360))
                self.assertEqual(img.size, (640, 360))


class TestSemanticAirMouseController(unittest.TestCase):
    def _make_ctrl(self, elems=None, cfg=None, long_press_s=0.06):
        mouse = _FakeMouseDriver()
        focus = _FakeFocusHelper(elems=elems)
        overlay = _NoopOverlay()
        ctrl = SemanticAirMouseController(
            config=cfg or {"default_layer": "semantic", "nudge_px": 12, "scroll_step": 3, "auto_exit_seconds": 0},
            focus_helper=focus,
            mouse_driver=mouse,
            overlay=overlay,
            long_press_s=long_press_s,
        )
        return ctrl, mouse, focus, overlay

    def test_toggle_layers_and_semantic_snap_and_empty_fallback(self) -> None:
        elems = [
            InteractiveElement(UIA_ButtonControlTypeId, "A", Rect(100, 100, 200, 150), "button"),
            InteractiveElement(UIA_ButtonControlTypeId, "B", Rect(400, 100, 500, 150), "button"),
        ]
        ctrl, mouse, focus, overlay = self._make_ctrl(elems=elems)
        self.assertFalse(ctrl.active)
        ctrl.handle_action("toggle")
        self.assertTrue(ctrl.active)
        self.assertEqual(ctrl.layer, "semantic")
        self.assertTrue(overlay.last_snapshot.active)

        mouse.pos = [150, 125]
        ctrl.on_remote_button_press("kbd:0x4F", ["right"])
        ctrl.on_remote_button_release("kbd:0x4F")
        self.assertEqual(mouse.pos, [450, 125])
        self.assertEqual(ctrl.get_state_snapshot()["target_name"], "B")

        # Layer cycle via Home short press
        ctrl.on_remote_button_press("kbd:0x4A", ["play_pause"])
        ctrl.on_remote_button_release("kbd:0x4A")
        self.assertEqual(ctrl.layer, "quad")
        ctrl.on_remote_button_press("kbd:0x4A", ["play_pause"])
        ctrl.on_remote_button_release("kbd:0x4A")
        self.assertEqual(ctrl.layer, "glide")
        ctrl.on_remote_button_press("kbd:0x4A", ["play_pause"])
        ctrl.on_remote_button_release("kbd:0x4A")
        self.assertEqual(ctrl.layer, "semantic")

        # Direct mouse:quad action
        ctrl.handle_action("quad")
        self.assertEqual(ctrl.layer, "quad")

        # Empty UI tree fallback nudge
        focus.elems = []
        ctrl.set_layer("semantic")
        before = list(mouse.pos)
        ctrl.on_remote_button_press("kbd:0x4F", ["right"])
        ctrl.on_remote_button_release("kbd:0x4F")
        self.assertGreater(mouse.pos[0], before[0])
        self.assertIn("无语义控件", ctrl.get_state_snapshot()["hint"])
        ctrl.stop()

    def test_quad_bisect_undo_double_click_and_exit(self) -> None:
        ctrl, mouse, _, _ = self._make_ctrl(cfg={"default_layer": "quad", "auto_exit_seconds": 0})
        ctrl.enter()
        self.assertEqual(mouse.pos, [960, 540])

        ctrl.on_remote_button_press("kbd:0x50", ["left"])
        ctrl.on_remote_button_release("kbd:0x50")
        pos_after_left = list(mouse.pos)
        self.assertEqual(pos_after_left, [480, 540])
        self.assertEqual(ctrl.get_state_snapshot()["quad_depth"], 1)

        # Back pops undo stack
        ctrl.on_remote_button_press("kbd:0xF1", ["esc"])
        ctrl.on_remote_button_release("kbd:0xF1")
        self.assertEqual(mouse.pos, [960, 540])
        self.assertEqual(ctrl.get_state_snapshot()["quad_depth"], 0)

        # Re-shrink and double-OK: cursor stays put between clicks, next direction resets box
        ctrl.on_remote_button_press("kbd:0x50", ["left"])
        ctrl.on_remote_button_release("kbd:0x50")
        click_pos = list(mouse.pos)
        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        ctrl.on_remote_button_release("kbd:0x28")
        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        ctrl.on_remote_button_release("kbd:0x28")
        self.assertEqual(mouse.pos, click_pos)
        self.assertEqual([e for e in mouse.events if e[0] == "click"], [("click", "left"), ("click", "left")])

        # Next direction resets from full monitor rect
        ctrl.on_remote_button_press("kbd:0x4F", ["right"])
        ctrl.on_remote_button_release("kbd:0x4F")
        self.assertEqual(mouse.pos, [1440, 540])

        # Pop undo to depth 0, then Back exits cleanly
        ctrl.on_remote_button_press("kbd:0xF1", ["esc"])
        ctrl.on_remote_button_release("kbd:0xF1")
        ctrl.on_remote_button_press("kbd:0xF1", ["esc"])
        ctrl.on_remote_button_release("kbd:0xF1")
        self.assertFalse(ctrl.active)
        ctrl.stop()

    def test_ok_drag_lock_back_cancel_and_release_all(self) -> None:
        ctrl, mouse, _, _ = self._make_ctrl(cfg={"default_layer": "glide", "nudge_px": 10, "auto_exit_seconds": 0}, long_press_s=0.05)
        ctrl.enter()

        # Short OK -> left click
        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        ctrl.on_remote_button_release("kbd:0x28")
        self.assertIn(("click", "left"), mouse.events)

        # Long OK -> drag lock (LEFTDOWN), move while dragging, second OK drops (LEFTUP)
        mouse.events.clear()
        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        time.sleep(0.11)
        self.assertTrue(ctrl.dragging)
        self.assertIn(("button", "left", False), mouse.events)
        ctrl.on_remote_button_release("kbd:0x28")  # release after hold does NOT drop
        self.assertTrue(ctrl.dragging)

        ctrl.on_remote_button_press("kbd:0x4F", ["right"])
        ctrl.on_remote_button_release("kbd:0x4F")
        self.assertTrue(any(e[0] == "move_rel" and e[3] is True for e in mouse.events))

        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        ctrl.on_remote_button_release("kbd:0x28")
        self.assertFalse(ctrl.dragging)
        self.assertIn(("button", "left", True), mouse.events)

        # Back cancels drag lock safely
        mouse.events.clear()
        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        time.sleep(0.11)
        self.assertTrue(ctrl.dragging)
        ctrl.on_remote_button_release("kbd:0x28")
        ctrl.on_remote_button_press("kbd:0xF1", ["esc"])
        ctrl.on_remote_button_release("kbd:0xF1")
        self.assertFalse(ctrl.dragging)
        self.assertTrue(ctrl.active)
        self.assertIn(("button", "left", True), mouse.events)

        # release_all ALWAYS drops drag lock and hides overlay
        mouse.events.clear()
        ctrl.on_remote_button_press("kbd:0x28", ["enter"])
        time.sleep(0.11)
        self.assertTrue(ctrl.dragging)
        ctrl.release_all()
        self.assertFalse(ctrl.dragging)
        self.assertFalse(ctrl.active)
        self.assertIn(("button", "left", True), mouse.events)
        ctrl.stop()

    def test_menu_click_vs_long_press_and_wheel_scroll(self) -> None:
        ctrl, mouse, _, _ = self._make_ctrl(cfg={"default_layer": "semantic", "scroll_step": 4, "auto_exit_seconds": 0}, long_press_s=0.05)
        ctrl.enter()

        # Menu short -> right click
        ctrl.on_remote_button_press("kbd:0x65", ["apps"])
        ctrl.on_remote_button_release("kbd:0x65")
        self.assertIn(("click", "right"), mouse.events)

        # Menu long -> cycle layer
        ctrl.on_remote_button_press("kbd:0x65", ["apps"])
        time.sleep(0.11)
        ctrl.on_remote_button_release("kbd:0x65")
        self.assertEqual(ctrl.layer, "quad")

        # Vol+ / Vol- -> scroll wheel
        ctrl.on_remote_button_press("kbd:0x80", ["vol_up"])
        ctrl.on_remote_button_release("kbd:0x80")
        ctrl.on_remote_button_press("kbd:0x81", ["vol_down"])
        ctrl.on_remote_button_release("kbd:0x81")
        wheels = [e for e in mouse.events if e[0] == "wheel"]
        self.assertEqual(wheels, [("wheel", 4), ("wheel", -4)])
        ctrl.stop()

    def test_glide_tap_and_hold_acceleration(self) -> None:
        ctrl, mouse, _, _ = self._make_ctrl(cfg={"default_layer": "glide", "nudge_px": 12, "glide_speed": 1.2, "auto_exit_seconds": 0})
        ctrl.enter()
        ctrl.on_remote_button_press("kbd:0x4F", ["right"])
        self.assertEqual(mouse.pos[0], 972)  # immediate tap nudge
        time.sleep(0.32)  # hold triggers 60 Hz acceleration beyond 0.16s deadzone
        ctrl.on_remote_button_release("kbd:0x4F")
        self.assertGreater(mouse.pos[0], 985)
        ctrl.stop()

    def test_injector_and_acoustic_gesture_integration(self) -> None:
        inj = _IsolatedInjector()
        mouse = _FakeMouseDriver()
        ctrl = SemanticAirMouseController(
            config={"default_layer": "quad", "auto_exit_seconds": 0},
            focus_helper=_FakeFocusHelper(),
            mouse_driver=mouse,
            overlay=_NoopOverlay(),
        )
        inj.set_air_mouse(ctrl)

        self.assertTrue(inj.trigger_once(["mouse:toggle"]))
        self.assertTrue(ctrl.active)
        # While active, D-pad is intercepted instead of sending keyboard keys
        inj.on_button_press("kbd:0x50", {"kbd:0x50": ["left"]})
        inj.on_button_release("kbd:0x50")
        self.assertEqual(inj.sent_keys, [])
        self.assertEqual(mouse.pos, [480, 540])

        # Second acoustic trigger toggles OFF
        self.assertTrue(inj.trigger_once(["mouse:toggle"]))
        self.assertFalse(ctrl.active)
        ctrl.stop()


class TestAirMouseWebAPI(unittest.TestCase):
    def test_endpoints_and_ui_presence(self) -> None:
        elems = [InteractiveElement(UIA_ButtonControlTypeId, "确认", Rect(200, 200, 320, 240), "button")]
        cfg = MisayConfig()
        inj = _IsolatedInjector(focus_helper=_FakeFocusHelper(elems=elems))
        mouse = _FakeMouseDriver()
        am = SemanticAirMouseController(
            config=cfg.air_mouse,
            focus_helper=_FakeFocusHelper(elems=elems),
            mouse_driver=mouse,
            overlay=_NoopOverlay(),
        )
        inj.set_air_mouse(am)
        ble = SimpleNamespace(
            state=SimpleNamespace(
                status="connected",
                battery_pct=90,
                last_error="",
                frames_total=0,
                drops_total=0,
                device_name="",
            ),
            apply_mic_mode=lambda: None,
            apply_acoustic_gestures=lambda: None,
        )
        srv = ControlPanelServer(
            config=cfg,
            audio_bridge=None,
            ble_bridge=ble,
            input_injector=inj,
            get_autostart=lambda: False,
            set_autostart=lambda v: v,
            air_mouse=am,
        )

        def _req(path: str, payload=None):
            data = json.dumps(payload).encode("utf-8") if payload is not None else None
            headers = {"X-Misay-Token": srv.token}
            if data is not None:
                headers["Content-Type"] = "application/json"
            r = urllib.request.Request(f"http://127.0.0.1:{srv.port}{path}", data=data, headers=headers)
            with urllib.request.urlopen(r, timeout=5) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        with (
            patch("misay.web_server.save_config"),
            patch("misay.web_server.vbcable_manager.get_vbcable_status", return_value={"installed": True}),
            patch("misay.web_server.winusb_manager.list_bluetooth_usb_dongles", return_value=[]),
            patch("misay.web_server.winusb_manager.inspect_system_environment", return_value={}),
        ):
            srv.start()
            try:
                code, st = _req("/api/state")
                self.assertEqual(code, 200)
                self.assertIn("air_mouse", st["config"])
                self.assertIn("air_mouse_state", st)
                self.assertIn("air_mouse_meta", st)

                code, updated = _req("/api/config", {"air_mouse": {"default_layer": "glide", "nudge_px": 20}})
                self.assertEqual(code, 200)
                self.assertEqual(updated["state"]["config"]["air_mouse"]["default_layer"], "glide")
                self.assertEqual(updated["state"]["config"]["air_mouse"]["nudge_px"], 20)

                code, tgts = _req("/api/air-mouse/targets")
                self.assertEqual(code, 200)
                self.assertEqual(tgts["count"], 1)
                self.assertEqual(tgts["targets"][0]["name"], "确认")

                code, r_enter = _req("/api/air-mouse/control", {"action": "enter", "layer": "semantic"})
                self.assertEqual(code, 200)
                self.assertTrue(r_enter["air_mouse_state"]["active"])
                self.assertEqual(r_enter["air_mouse_state"]["layer"], "semantic")

                code, r_cyc = _req("/api/air-mouse/control", {"action": "cycle_layer"})
                self.assertEqual(code, 200)
                self.assertEqual(r_cyc["air_mouse_state"]["layer"], "quad")

                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _req("/api/air-mouse/control", {"action": "set_layer", "layer": "nope"})
                self.assertEqual(ctx.exception.code, 400)

                code, r_exit = _req("/api/air-mouse/control", {"action": "exit"})
                self.assertEqual(code, 200)
                self.assertFalse(r_exit["air_mouse_state"]["active"])

                html = (Path(__file__).resolve().parent.parent / "misay" / "web_ui" / "index.html").read_text(encoding="utf-8")
                js = (Path(__file__).resolve().parent.parent / "misay" / "web_ui" / "app.js").read_text(encoding="utf-8")
                self.assertIn('id="subtab-airmouse"', html)
                self.assertIn('id="subpanel-airmouse"', html)
                self.assertIn("mouse:toggle", js)
                self.assertIn("/api/air-mouse/control", js)
            finally:
                srv.stop()
                am.stop()


if __name__ == "__main__":
    unittest.main()
