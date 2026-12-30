"""Stdlib-only unit tests for action-aware long-press classification and repeat engine."""

from __future__ import annotations

import threading
import time
import unittest

from misay.config import DEFAULT_BUTTON_MAPPINGS
from misay.input_injector import (
    InputInjector,
    classify_button_behavior,
    describe_button_mappings_behavior,
)


class _RecordingInjector(InputInjector):
    def __init__(self, **kwargs) -> None:
        super().__init__(**kwargs)
        self.events = []
        self._ev_lock = threading.Lock()

    def _send_key(self, key_name: str, is_up: bool) -> bool:
        with self._ev_lock:
            self.events.append((key_name, is_up))
        return True

    def snapshot(self):
        with self._ev_lock:
            return list(self.events)


class TestLongPressClassification(unittest.TestCase):
    def test_all_default_button_mappings(self):
        expected = {
            "kbd:0x52": "hold_repeat",
            "kbd:0x51": "hold_repeat",
            "kbd:0x50": "hold_repeat",
            "kbd:0x4F": "hold_repeat",
            "kbd:0x28": "hold_once",
            "kbd:0xF1": "hold_once",
            "kbd:0x4A": "hold_once",
            "kbd:0x65": "hold_once",
            "kbd:0x80": "tap_repeat",
            "kbd:0x81": "tap_repeat",
            "kbd:0x35": "hold_once",
            "kbd:0x66": "none",
            "cc:0x0224": "hold_once",
            "cc:0x0223": "hold_once",
            "cc:0x00E9": "tap_repeat",
            "cc:0x00EA": "tap_repeat",
            "cc:0x00E2": "hold_once",
            "cc:0x00CD": "hold_once",
        }
        self.assertEqual(set(expected.keys()), set(DEFAULT_BUTTON_MAPPINGS.keys()))
        for tok, keys in DEFAULT_BUTTON_MAPPINGS.items():
            beh = classify_button_behavior(keys)
            self.assertEqual(beh.kind, expected[tok], f"token={tok} keys={keys}")

    def test_all_action_options_and_custom_combos(self):
        cases = [
            # Single keys
            ([], "none"),
            (["nonexistent_key"], "none"),
            (["up"], "hold_repeat"),
            (["down"], "hold_repeat"),
            (["left"], "hold_repeat"),
            (["right"], "hold_repeat"),
            (["pageup"], "hold_repeat"),
            (["pagedown"], "hold_repeat"),
            (["backspace"], "hold_repeat"),
            (["delete"], "hold_repeat"),
            (["tab"], "hold_repeat"),
            (["j"], "hold_repeat"),
            (["vol_up"], "tap_repeat"),
            (["vol_down"], "tap_repeat"),
            (["space"], "hold_once"),
            (["lctrl"], "hold_once"),
            (["enter"], "hold_once"),
            (["esc"], "hold_once"),
            (["apps"], "hold_once"),
            (["play_pause"], "hold_once"),
            (["next_track"], "hold_once"),
            (["prev_track"], "hold_once"),
            (["vol_mute"], "hold_once"),
            (["f5"], "hold_once"),
            # Sticky actions
            (["sticky:lalt+tab"], "sticky"),
            (["sticky:lctrl+tab"], "sticky"),
            # Mod hold repeat combos
            (["lalt", "tab"], "mod_hold_repeat"),
            (["lalt", "lshift", "tab"], "mod_hold_repeat"),
            (["lctrl", "tab"], "mod_hold_repeat"),
            (["lctrl", "lshift", "tab"], "mod_hold_repeat"),
            (["lshift", "tab"], "mod_hold_repeat"),
            (["lctrl", "lshift", "right"], "mod_hold_repeat"),
            (["lshift", "down"], "mod_hold_repeat"),
            (["lctrl", "pageup"], "mod_hold_repeat"),
            (["lctrl", "backspace"], "mod_hold_repeat"),
            (["lctrl", "equal"], "mod_hold_repeat"),
            (["lctrl", "minus"], "mod_hold_repeat"),
            (["lctrl", "z"], "mod_hold_repeat"),
            (["lctrl", "y"], "mod_hold_repeat"),
            (["lctrl", "lshift", "z"], "mod_hold_repeat"),
            # One-shot safety combos (must NOT repeat)
            (["lwin", "d"], "tap_once"),
            (["lctrl", "w"], "tap_once"),
            (["lctrl", "c"], "tap_once"),
            (["lctrl", "v"], "tap_once"),
            (["lctrl", "lalt", "tab"], "tap_once"),
            (["lwin", "tab"], "tap_once"),
            (["lwin", "lshift", "s"], "tap_once"),
            (["lalt", "f4"], "tap_once"),
            (["lalt", "left"], "tap_once"),
            (["lwin", "right"], "tap_once"),
        ]
        for keys, expected_kind in cases:
            with self.subTest(keys=keys):
                self.assertEqual(classify_button_behavior(keys).kind, expected_kind)

    def test_describe_button_mappings_behavior_structure(self):
        desc = describe_button_mappings_behavior(
            {
                "kbd:0x51": ["down"],
                "kbd:0x80": ["vol_up"],
                "kbd:0x28": ["enter"],
                "kbd:0x66": [],
            }
        )
        self.assertEqual(set(desc["kbd:0x51"].keys()), {"kind", "badge", "detail"})
        self.assertEqual(desc["kbd:0x51"]["kind"], "hold_repeat")
        self.assertEqual(desc["kbd:0x80"]["kind"], "tap_repeat")
        self.assertEqual(desc["kbd:0x28"]["kind"], "hold_once")
        self.assertEqual(desc["kbd:0x66"]["kind"], "none")
        self.assertTrue(desc["kbd:0x51"]["badge"])
        self.assertTrue(desc["kbd:0x51"]["detail"])


class TestLongPressExecution(unittest.TestCase):
    def test_hold_repeat_down_short_tap_and_long_press(self):
        inj = _RecordingInjector(repeat_scale=0.1)
        mapping = {"kbd:0x51": ["down"]}

        # Short tap
        inj.on_button_press("kbd:0x51", mapping)
        time.sleep(0.01)
        inj.on_button_release("kbd:0x51")
        time.sleep(0.06)
        self.assertEqual(inj.snapshot(), [("down", False), ("down", True)])

        # Long press: delay=0.035s, interval=0.006s
        inj.events.clear()
        inj.on_button_press("kbd:0x51", mapping)
        time.sleep(0.085)
        inj.on_button_release("kbd:0x51")
        after_release = inj.snapshot()
        downs = [e for e in after_release if e == ("down", False)]
        ups = [e for e in after_release if e == ("down", True)]
        self.assertGreaterEqual(len(downs), 3)
        self.assertEqual(len(ups), 1)
        self.assertEqual(after_release[-1], ("down", True))

        # No stray repeats after release
        time.sleep(0.04)
        self.assertEqual(inj.snapshot(), after_release)

    def test_tap_repeat_vol_up_short_tap_and_long_press(self):
        inj = _RecordingInjector(repeat_scale=0.1)
        mapping = {"kbd:0x80": ["vol_up"]}

        # Short tap
        inj.on_button_press("kbd:0x80", mapping)
        time.sleep(0.01)
        inj.on_button_release("kbd:0x80")
        time.sleep(0.06)
        self.assertEqual(inj.snapshot(), [("vol_up", False), ("vol_up", True)])

        # Long press: delay=0.035s, interval=0.0075s, hold_ms=15ms
        inj.events.clear()
        inj.on_button_press("kbd:0x80", mapping)
        time.sleep(0.11)
        inj.on_button_release("kbd:0x80")
        snap = inj.snapshot()
        downs = [e for e in snap if e == ("vol_up", False)]
        ups = [e for e in snap if e == ("vol_up", True)]
        self.assertGreaterEqual(len(downs), 3)
        self.assertEqual(len(downs), len(ups))
        self.assertEqual(snap[-1], ("vol_up", True))

        # No stray repeats after release
        time.sleep(0.05)
        self.assertEqual(inj.snapshot(), snap)

    def test_hold_once_keys_never_repeat(self):
        for key in ("enter", "esc", "play_pause", "vol_mute", "space", "lctrl"):
            with self.subTest(key=key):
                inj = _RecordingInjector(repeat_scale=0.1)
                mapping = {"tok": [key]}
                inj.on_button_press("tok", mapping)
                time.sleep(0.08)
                inj.on_button_release("tok")
                time.sleep(0.04)
                self.assertEqual(inj.snapshot(), [(key, False), (key, True)])

    def test_tap_once_combos_never_repeat(self):
        combos = [
            ["lctrl", "w"],
            ["lwin", "d"],
            ["lctrl", "lalt", "tab"],
            ["lwin", "tab"],
            ["lwin", "lshift", "s"],
        ]
        for combo in combos:
            with self.subTest(combo=combo):
                inj = _RecordingInjector(repeat_scale=0.1)
                mapping = {"tok": combo}
                inj.on_button_press("tok", mapping)
                time.sleep(0.08)
                inj.on_button_release("tok")
                time.sleep(0.04)
                expected = [(k, False) for k in combo] + [(k, True) for k in reversed(combo)]
                self.assertEqual(inj.snapshot(), expected)

    def test_mod_hold_repeat_keeps_modifiers_and_releases_on_up(self):
        combos = [
            (["lalt"], "tab"),
            (["lctrl"], "tab"),
            (["lctrl"], "z"),
            (["lshift"], "right"),
        ]
        for mods, trig in combos:
            with self.subTest(mods=mods, trig=trig):
                inj = _RecordingInjector(repeat_scale=0.1)
                mapping = {"tok": mods + [trig]}

                # Short tap
                inj.on_button_press("tok", mapping)
                time.sleep(0.01)
                inj.on_button_release("tok")
                expected_short = (
                    [(m, False) for m in mods]
                    + [(trig, False), (trig, True)]
                    + [(m, True) for m in reversed(mods)]
                )
                self.assertEqual(inj.snapshot(), expected_short)

                # Long press
                inj.events.clear()
                inj.on_button_press("tok", mapping)
                time.sleep(0.14)
                mid = inj.snapshot()
                for m in mods:
                    self.assertNotIn((m, True), mid)
                inj.on_button_release("tok")
                snap = inj.snapshot()
                trig_downs = [e for e in snap if e == (trig, False)]
                trig_ups = [e for e in snap if e == (trig, True)]
                self.assertGreaterEqual(len(trig_downs), 2)
                self.assertEqual(len(trig_downs), len(trig_ups))
                # Modifiers released at the end in reverse order
                self.assertEqual(snap[-len(mods):], [(m, True) for m in reversed(mods)])
                time.sleep(0.05)
                self.assertEqual(inj.snapshot(), snap)

    def test_sticky_alt_tab_long_press_repeats_and_rearms_timer(self):
        inj = _RecordingInjector(sticky_timeout_s=0.10, repeat_scale=0.1)
        mapping = {"kbd:0x65": ["sticky:lalt+tab"]}
        inj.on_button_press("kbd:0x65", mapping)
        # Hold past sticky_timeout_s (0.10s) so timer would expire if not re-armed
        time.sleep(0.18)
        mid = inj.snapshot()
        self.assertNotIn(("lalt", True), mid)
        tab_downs = [e for e in mid if e == ("tab", False)]
        self.assertGreaterEqual(len(tab_downs), 3)

        # Release re-arms timer; lalt stays briefly then auto-releases
        inj.on_button_release("kbd:0x65")
        snap_at_release = inj.snapshot()
        self.assertNotIn(("lalt", True), snap_at_release)
        time.sleep(0.16)
        final = inj.snapshot()
        self.assertEqual(final[-1], ("lalt", True))
        self.assertEqual(final.count(("lalt", True)), 1)

    def test_sticky_alt_tab_held_dpad_repeats_then_ok_commits(self):
        inj = _RecordingInjector(sticky_timeout_s=0.12, repeat_scale=0.1)
        mapping = {
            "kbd:0x65": ["sticky:lalt+tab"],
            "kbd:0x4F": ["right"],
            "kbd:0x28": ["enter"],
        }
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        time.sleep(0.03)
        inj.on_button_press("kbd:0x4F", mapping)
        # Hold right past sticky_timeout_s so timer must stay alive via repeats
        time.sleep(0.16)
        mid = inj.snapshot()
        self.assertNotIn(("lalt", True), mid)
        self.assertGreaterEqual(mid.count(("right", False)), 3)

        inj.on_button_release("kbd:0x4F")
        after_dir_up = inj.snapshot()
        self.assertEqual(after_dir_up[-1], ("right", True))
        self.assertNotIn(("lalt", True), after_dir_up)

        inj.on_button_press("kbd:0x28", mapping)
        inj.on_button_release("kbd:0x28")
        final = inj.snapshot()
        self.assertEqual(final[-1], ("lalt", True))
        self.assertFalse(any(k == "enter" for k, _ in final))
        time.sleep(0.16)
        self.assertEqual(inj.snapshot().count(("lalt", True)), 1)

    def test_safety_cutoffs_stop_repeats_and_release_keys(self):
        mapping = {"kbd:0x51": ["down"], "kbd:0x65": ["lalt", "tab"]}

        # 1. release_all_held
        inj = _RecordingInjector(repeat_scale=0.1)
        inj.on_button_press("kbd:0x65", mapping)
        time.sleep(0.06)
        inj.release_all_held()
        snap = inj.snapshot()
        self.assertEqual(snap[-1], ("lalt", True))
        time.sleep(0.06)
        self.assertEqual(inj.snapshot(), snap)

        # 2. on_voice_start
        inj2 = _RecordingInjector(repeat_scale=0.1)
        inj2.on_button_press("kbd:0x51", mapping)
        time.sleep(0.06)
        inj2.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        snap2 = inj2.snapshot()
        self.assertIn(("down", True), snap2)
        self.assertEqual(snap2[-1], ("ralt", False))
        self.assertLess(snap2.index(("down", True)), snap2.index(("ralt", False)))
        time.sleep(0.06)
        self.assertEqual(inj2.snapshot(), snap2)

        # 3. paused = True
        inj3 = _RecordingInjector(repeat_scale=0.1)
        inj3.on_button_press("kbd:0x51", mapping)
        time.sleep(0.06)
        inj3.paused = True
        snap3 = inj3.snapshot()
        time.sleep(0.06)
        self.assertEqual(inj3.snapshot(), snap3)
        inj3.release_all_held()

        # 4. max_repeat_s watchdog
        inj4 = _RecordingInjector(repeat_scale=0.1, max_repeat_s=0.09)
        inj4.on_button_press("kbd:0x51", mapping)
        time.sleep(0.16)
        snap4 = inj4.snapshot()
        self.assertEqual(snap4[-1], ("down", True))
        self.assertGreaterEqual(snap4.count(("down", False)), 2)
        time.sleep(0.06)
        self.assertEqual(inj4.snapshot(), snap4)


if __name__ == "__main__":
    unittest.main()
