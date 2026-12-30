"""Offline unit tests for misay v0.2.0 firmware parser, mSBC decoder/resampler, HID/SendInput, config, and web API."""

from __future__ import annotations

import json
import struct
import sys
import tempfile
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from misay import __version__
from misay.audio_bridge import H2_SEQ, MSBC_SR, MSBC_SYNCWORD, MsbcDecoder, resample_int16
from misay.config import DEFAULT_BUTTON_MAPPINGS, MIC_MODES, VOICE_PRESETS, MisayConfig, load_config, save_config
from misay.input_injector import InputInjector, decode_consumer_report, parse_sticky_action
from misay.paths import get_config_path, resource_path
from misay.proc_utils import NO_WINDOW
from misay.rtk_v2_firmware import (
    RTL_EXTENSION_SIG,
    build_download_fragments,
    parse_rtbtcore_v2,
)
from misay.web_server import ControlPanelServer


class TestRtkV2Firmware(unittest.TestCase):
    def test_synthetic_v2_priority_and_eco_filter(self):
        sub0 = struct.pack("<BBBBI", 2, 1, 0, 0, 4) + b"SKIP"
        sub1 = struct.pack("<BBBBI", 1, 20, 0, 0, 4) + b"LAST"
        sub2 = struct.pack("<BBBBI", 1, 5, 0, 0, 5) + b"FIRST"
        sec0_body = struct.pack("<HH", 3, 0) + sub0 + sub1 + sub2
        sec0 = struct.pack("<II", 1, len(sec0_body)) + sec0_body
        hdr = struct.pack("<8s8sI", b"RTBTCore", b"\x00" * 8, 1)
        tail = b"\x24\x01\x00" + RTL_EXTENSION_SIG
        blob = hdr + sec0 + tail

        out = parse_rtbtcore_v2(blob, rom_version=0, key_id=0)
        self.assertEqual(out, b"FIRSTLAST")

    def test_fragment_numbering_matches_linux_btrtl(self):
        payload = bytes(range(256)) * 252
        frags = build_download_fragments(payload, frag_len=252)
        self.assertEqual(len(frags), 257)
        self.assertEqual(frags[0][0], 0x00)
        self.assertEqual(frags[127][0], 0x7F)
        self.assertEqual(frags[128][0], 0x01)
        self.assertEqual(frags[-1][0] & 0x80, 0x80)
        self.assertEqual(len(frags[-1][1]), 0)

    def test_real_rtl8851b_driverstore_blob_if_present(self):
        fw_path = Path(r"C:\misay\firmware\rtl8851b_bt_fw_rom_patch.dat")
        if not fw_path.exists():
            self.skipTest(f"Firmware blob not present on this host: {fw_path}")
        raw = fw_path.read_bytes()
        payload = parse_rtbtcore_v2(raw, rom_version=0, key_id=0)
        self.assertEqual(len(payload), 64441)
        frags = build_download_fragments(payload)
        self.assertEqual(len(frags), 256)
        self.assertEqual(frags[127][0], 0x7F)
        self.assertEqual(frags[128][0], 0x01)
        self.assertEqual(frags[-1][0], 0x81)
        self.assertEqual(len(frags[-1][1]), 181)
        self.assertEqual(b"".join(chunk for _, chunk in frags), payload)


class TestAudioBridge(unittest.TestCase):
    def test_decode_and_resample_real_capture(self):
        candidates = [
            Path(r"C:\misay\direct_capture.jsonl"),
            Path(__file__).resolve().parent.parent / "scratch" / "direct_capture.jsonl",
        ]
        capture = next((p for p in candidates if p.exists()), None)
        if capture is None:
            self.skipTest("direct_capture.jsonl not found")

        from misay.audio_bridge import av

        if av is None:
            self.skipTest("PyAV not installed")
        dec = MsbcDecoder()

        resampler = av.AudioResampler(format="s16", layout="mono", rate=48000)
        decoded_16k = []
        resampled_48k = []
        feed_count = 0

        for line in capture.read_text(encoding="utf-8").splitlines():
            row = json.loads(line)
            raw = bytes.fromhex(row["hex"])
            if len(raw) >= 59 and raw[0] == 0x01 and raw[1] in H2_SEQ and raw[2] == MSBC_SYNCWORD:
                feed_count += 1
                pcm = dec.decode_packet(raw[:60])
                if pcm is not None and pcm.size > 0:
                    decoded_16k.append(pcm)
                    r = resample_int16(pcm, src_sr=MSBC_SR, dst_sr=48000, gain=1.2, resampler=resampler)
                    resampled_48k.append(r)

        tail = dec.flush()
        if tail is not None and tail.size > 0:
            decoded_16k.append(tail)
            resampled_48k.append(resample_int16(tail, src_sr=MSBC_SR, dst_sr=48000, gain=1.2, resampler=resampler))

        self.assertEqual(feed_count, 1306)
        all_16 = np.concatenate(decoded_16k)
        all_48 = np.concatenate(resampled_48k)
        self.assertEqual(all_16.size, 1306 * 120)
        self.assertAlmostEqual(all_48.size / all_16.size, 3.0, delta=0.05)
        rms_48 = float(np.sqrt(np.mean(all_48.astype(np.float64) ** 2)))
        self.assertGreater(rms_48, 1000.0)


class TestInputInjector(unittest.TestCase):
    def test_consumer_control_bitmask_matches_report_map(self):
        def mask_to_bytes(mask: int) -> bytes:
            return bytes((mask & 0xFF, (mask >> 8) & 0xFF, (mask >> 16) & 0xFF))

        self.assertEqual(decode_consumer_report(mask_to_bytes(1 << 7)), {0x00E9})
        self.assertEqual(decode_consumer_report(mask_to_bytes(1 << 8)), {0x00EA})
        self.assertEqual(decode_consumer_report(mask_to_bytes(1 << 18)), {0x0223})
        self.assertEqual(decode_consumer_report(mask_to_bytes(1 << 19)), {0x0224})
        self.assertEqual(decode_consumer_report(mask_to_bytes((1 << 7) | (1 << 19))), {0x00E9, 0x0224})

    @unittest.skipUnless(sys.platform == "win32", "Windows-only INPUT & VK/scan check")
    def test_win64_input_struct_and_ime_friendly_vk(self):
        import ctypes
        from misay.input_injector import KEYEVENTF_EXTENDEDKEY, KEYEVENTF_SCANCODE, _INPUT, _build_key_input

        if ctypes.sizeof(ctypes.c_void_p) == 8:
            self.assertEqual(ctypes.sizeof(_INPUT), 40)

        inp_lwin = _build_key_input(0x5B, False)
        self.assertEqual(inp_lwin.u.ki.wVk, 0x5B)
        self.assertEqual(inp_lwin.u.ki.wScan, 0x5B)
        self.assertTrue(inp_lwin.u.ki.dwFlags & KEYEVENTF_EXTENDEDKEY)
        self.assertFalse(inp_lwin.u.ki.dwFlags & KEYEVENTF_SCANCODE)

        inp_ralt = _build_key_input(0xA5, False)
        self.assertEqual(inp_ralt.u.ki.wVk, 0xA5)
        self.assertEqual(inp_ralt.u.ki.wScan, 0x38)
        self.assertTrue(inp_ralt.u.ki.dwFlags & KEYEVENTF_EXTENDEDKEY)
        self.assertFalse(inp_ralt.u.ki.dwFlags & KEYEVENTF_SCANCODE)

        self.assertNotEqual(NO_WINDOW, 0)

    def _make_recording_injector(self, timeout_s: float = 0.12):
        events = []

        class RecordingInjector(InputInjector):
            def _send_key(self, key_name: str, is_up: bool) -> bool:
                events.append((key_name, is_up))
                return True

        return RecordingInjector(sticky_timeout_s=timeout_s), events

    def test_parse_sticky_action(self):
        self.assertEqual(parse_sticky_action(["sticky:lalt+tab"]), (["lalt"], "tab"))
        self.assertEqual(parse_sticky_action(["sticky:lctrl+tab"]), (["lctrl"], "tab"))
        self.assertEqual(parse_sticky_action(["sticky:lctrl+lshift+tab"]), (["lctrl", "lshift"], "tab"))
        self.assertIsNone(parse_sticky_action(["lalt", "tab"]))
        self.assertIsNone(parse_sticky_action(["sticky:lalt"]))
        self.assertIsNone(parse_sticky_action(["sticky:lalt+nonexistent"]))
        self.assertIsNone(parse_sticky_action([]))

    def test_sticky_alt_tab_multi_tap_and_auto_release(self):
        import time

        inj, ev = self._make_recording_injector(timeout_s=0.12)
        mapping = {"kbd:0x65": ["sticky:lalt+tab"]}
        for _ in range(3):
            inj.on_button_press("kbd:0x65", mapping)
            inj.on_button_release("kbd:0x65")
            time.sleep(0.03)
        self.assertEqual(
            ev,
            [
                ("lalt", False),
                ("tab", False),
                ("tab", True),
                ("tab", False),
                ("tab", True),
                ("tab", False),
                ("tab", True),
            ],
        )
        time.sleep(0.18)
        self.assertEqual(ev[-1], ("lalt", True))
        self.assertEqual(ev.count(("lalt", True)), 1)

    def test_sticky_alt_tab_dpad_nav_and_ok_commit_swallows_enter(self):
        import time

        inj, ev = self._make_recording_injector(timeout_s=0.12)
        mapping = {
            "kbd:0x65": ["sticky:lalt+tab"],
            "kbd:0x4F": ["right"],
            "kbd:0x28": ["enter"],
        }
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        time.sleep(0.06)
        inj.on_button_press("kbd:0x4F", mapping)
        inj.on_button_release("kbd:0x4F")
        time.sleep(0.06)
        # Timer should have been renewed by arrow navigation, so lalt is still held
        self.assertNotIn(("lalt", True), ev)
        inj.on_button_press("kbd:0x28", mapping)
        inj.on_button_release("kbd:0x28")
        self.assertEqual(
            ev,
            [
                ("lalt", False),
                ("tab", False),
                ("tab", True),
                ("right", False),
                ("right", True),
                ("lalt", True),
            ],
        )
        self.assertFalse(any(k == "enter" for k, _ in ev))
        time.sleep(0.18)
        self.assertEqual(ev.count(("lalt", True)), 1)

    def test_sticky_alt_tab_back_cancels_with_esc_before_releasing_alt(self):
        import time

        inj, ev = self._make_recording_injector(timeout_s=0.2)
        mapping = {
            "kbd:0x65": ["sticky:lalt+tab"],
            "kbd:0xF1": ["esc"],
        }
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        inj.on_button_press("kbd:0xF1", mapping)
        inj.on_button_release("kbd:0xF1")
        self.assertEqual(
            ev,
            [
                ("lalt", False),
                ("tab", False),
                ("tab", True),
                ("esc", False),
                ("esc", True),
                ("lalt", True),
            ],
        )
        time.sleep(0.25)
        self.assertEqual(ev.count(("lalt", True)), 1)

    def test_sticky_alt_tab_safety_release_on_other_key_voice_and_disconnect(self):
        import time

        # 1. Other key releases lalt before dispatching itself
        inj, ev = self._make_recording_injector(timeout_s=0.12)
        mapping = {"kbd:0x65": ["sticky:lalt+tab"], "kbd:0x80": ["vol_up"]}
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_press("kbd:0x80", mapping)
        inj.on_button_release("kbd:0x80")
        self.assertEqual(
            ev,
            [
                ("lalt", False),
                ("tab", False),
                ("tab", True),
                ("lalt", True),
                ("vol_up", False),
                ("vol_up", True),
            ],
        )
        time.sleep(0.16)
        self.assertEqual(ev.count(("lalt", True)), 1)

        # 2. Voice start releases lalt before voice shortcut
        inj2, ev2 = self._make_recording_injector(timeout_s=0.12)
        inj2.on_button_press("kbd:0x65", mapping)
        inj2.on_voice_start({"mode": "hold", "keys": ["ralt"]})
        self.assertEqual(
            ev2,
            [
                ("lalt", False),
                ("tab", False),
                ("tab", True),
                ("lalt", True),
                ("ralt", False),
            ],
        )
        time.sleep(0.16)
        self.assertEqual(ev2.count(("lalt", True)), 1)

        # 3. Disconnect / release_all_held releases lalt cleanly
        inj3, ev3 = self._make_recording_injector(timeout_s=0.12)
        inj3.on_button_press("kbd:0x65", mapping)
        inj3.release_all_held()
        self.assertEqual(ev3[-1], ("lalt", True))
        time.sleep(0.16)
        self.assertEqual(ev3.count(("lalt", True)), 1)

    def test_ctrl_alt_tab_and_win_tab_combo_sequence(self):
        inj, ev = self._make_recording_injector(timeout_s=0.12)
        mapping = {
            "kbd:0x65": ["lctrl", "lalt", "tab"],
            "kbd:0x4A": ["lwin", "tab"],
        }
        inj.on_button_press("kbd:0x65", mapping)
        inj.on_button_release("kbd:0x65")
        inj.on_button_press("kbd:0x4A", mapping)
        inj.on_button_release("kbd:0x4A")
        self.assertEqual(
            ev,
            [
                ("lctrl", False),
                ("lalt", False),
                ("tab", False),
                ("tab", True),
                ("lalt", True),
                ("lctrl", True),
                ("lwin", False),
                ("tab", False),
                ("tab", True),
                ("lwin", True),
            ],
        )


class TestConfigAndPaths(unittest.TestCase):
    def test_roundtrip_and_presets(self):
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = load_config(p)
            self.assertTrue(p.exists())
            self.assertEqual(cfg.voice_preset, "win_h")
            self.assertIn("wetype", VOICE_PRESETS)
            cfg.voice_preset = "doubao"
            cfg.voice_tail_ms = 400
            cfg.mic_mode = "always_on"
            cfg.button_mappings["kbd:0xF1"] = ["lctrl", "w"]
            save_config(cfg, p)

            loaded = load_config(p)
            self.assertEqual(loaded.voice_preset, "doubao")
            self.assertEqual(loaded.mic_mode, "always_on")
            self.assertIn("toggle", MIC_MODES)
            self.assertEqual(loaded.get_active_voice_preset()["keys"], ["ralt"])
            self.assertEqual(loaded.get_active_voice_preset()["tail_ms"], 400)
            self.assertEqual(loaded.button_mappings["kbd:0xF1"], ["lctrl", "w"])
            self.assertEqual(loaded.button_mappings["kbd:0x52"], DEFAULT_BUTTON_MAPPINGS["kbd:0x52"])

    def test_paths_resolve(self):
        self.assertTrue(str(get_config_path()).endswith("config.json"))
        self.assertTrue((resource_path("misay", "web_ui", "index.html")).exists())

    def test_fresh_config_has_no_hardcoded_user_device(self):
        cfg = MisayConfig()
        self.assertEqual(cfg.target_address, "")
        self.assertEqual(cfg.usb_moniker, "")
        self.assertEqual(cfg.dongle_instance_id, "")

    def test_harvest_driverstore_rtk_aliases(self):
        from misay.rtk_v2_firmware import harvest_driverstore_rtk_firmwares

        with tempfile.TemporaryDirectory() as td:
            src_dir = Path(td) / "driverstore"
            cache_dir = Path(td) / "cache"
            src_dir.mkdir()
            (src_dir / "rtl8761b_mp_chip_bt40_fw_asic_rom_patch_new.dat").write_bytes(b"FW8761B")
            (src_dir / "rtl8761b_config.dat").write_bytes(b"CFG8761B")
            (src_dir / "rtl8851b_bt_fw_rom_patch.dat").write_bytes(b"FW8851B")

            copied = harvest_driverstore_rtk_firmwares(cache_dir, [str(src_dir / "*")])
            self.assertIn("rtl8761bu_fw.bin", copied)
            self.assertIn("rtl8761bu_config.bin", copied)
            self.assertIn("rtl8851b_bt_fw_rom_patch.dat", copied)
            self.assertEqual((cache_dir / "rtl8761bu_fw.bin").read_bytes(), b"FW8761B")
            self.assertEqual((cache_dir / "rtl8761bu_config.bin").read_bytes(), b"CFG8761B")


class TestWebServerAPI(unittest.TestCase):
    def test_auth_and_preset_and_mappings(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            bond_path = Path(td) / "bonds.json"
            cfg = MisayConfig(bond_store_path=str(bond_path))
            applied = {"count": 0}
            fake_ble = SimpleNamespace(
                state=SimpleNamespace(
                    status="connected",
                    battery_pct=95,
                    last_error="",
                    frames_total=42,
                    drops_total=0,
                    device_name="小米蓝牙语音遥控器",
                ),
                request_reconnect=lambda: None,
                clear_bond_and_reconnect=lambda: None,
                apply_mic_mode=lambda: applied.__setitem__("count", applied["count"] + 1),
            )
            injector = InputInjector()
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
                mock.patch("misay.rtk_v2_firmware.get_firmware_cache_status", return_value={"files": [], "cache_dir": td}),
                mock.patch("misay.diagnostics._list_driverstore_bt_firmware", return_value=[]),
                mock.patch("misay.diagnostics._list_audio_endpoints_summary", return_value=[]),
            ):
                srv = ControlPanelServer(
                    config=cfg,
                    audio_bridge=None,
                    ble_bridge=fake_ble,
                    input_injector=injector,
                    get_autostart=lambda: False,
                    set_autostart=lambda v: v,
                )
                srv.start()
                try:
                    base = f"http://127.0.0.1:{srv.port}"
                    # Unauthorized request must return 401
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(f"{base}/api/ping", timeout=3)
                    self.assertEqual(ctx.exception.code, 401)

                    def call(path, method="GET", payload=None):
                        headers = {"X-Misay-Token": srv.token}
                        data = None
                        if payload is not None:
                            data = json.dumps(payload).encode("utf-8")
                            headers["Content-Type"] = "application/json"
                        req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    ping = call("/api/ping")
                    self.assertTrue(ping["ok"])

                    preset_res = call("/api/preset", "POST", {"preset": "wetype"})
                    self.assertTrue(preset_res["ok"])
                    self.assertEqual(cfg.voice_preset, "wetype")

                    map_res = call("/api/mappings", "POST", {"token": "kbd:0xF1", "keys": ["lctrl", "w"]})
                    self.assertEqual(map_res["button_mappings"]["kbd:0xF1"], ["lctrl", "w"])
                    self.assertEqual(map_res["button_hold_behaviors"]["kbd:0xF1"]["kind"], "tap_once")

                    sticky_res = call("/api/mappings", "POST", {"token": "kbd:0x65", "keys": ["sticky:lalt+tab"]})
                    self.assertEqual(sticky_res["button_mappings"]["kbd:0x65"], ["sticky:lalt+tab"])
                    self.assertEqual(sticky_res["button_hold_behaviors"]["kbd:0x65"]["kind"], "sticky")

                    rec_res = call("/api/recording-keys", "POST", {"paused": True})
                    self.assertTrue(rec_res["paused"])
                    self.assertTrue(injector.paused)

                    release_calls = {"count": 0}
                    orig_release_all = injector.release_all_held

                    def _spy_release_all():
                        release_calls["count"] += 1
                        return orig_release_all()

                    injector.release_all_held = _spy_release_all
                    try:
                        km_off = call("/api/config", "POST", {"enable_key_mapping": False})
                        self.assertTrue(km_off["ok"])
                        self.assertFalse(cfg.enable_key_mapping)
                        self.assertEqual(release_calls["count"], 1)
                    finally:
                        injector.release_all_held = orig_release_all

                    mode_res = call("/api/config", "POST", {"mic_mode": "always_on"})
                    self.assertTrue(mode_res["ok"])
                    self.assertEqual(cfg.mic_mode, "always_on")
                    self.assertEqual(applied["count"], 1)

                    mode_res2 = call("/api/config", "POST", {"mic_mode": "toggle"})
                    self.assertTrue(mode_res2["ok"])
                    self.assertEqual(cfg.mic_mode, "toggle")
                    self.assertEqual(applied["count"], 2)

                    state_res = call("/api/state")
                    self.assertEqual(state_res["version"], __version__)
                    self.assertEqual(state_res["repo_url"], "https://github.com/qiupo/misay")
                    self.assertEqual(state_res["button_hold_behaviors"]["kbd:0x51"]["kind"], "hold_repeat")
                    self.assertEqual(state_res["button_hold_behaviors"]["kbd:0x80"]["kind"], "tap_repeat")
                    self.assertEqual(state_res["button_hold_behaviors"]["kbd:0x28"]["kind"], "hold_once")

                    diag_res = call("/api/diagnostics")
                    self.assertIn("markdown", diag_res)
                    md = diag_res["markdown"]
                    self.assertIn("Misay 硬件诊断报告", md)
                    self.assertIn("https://github.com/qiupo/misay", md)
                    self.assertIn("https://raw.githubusercontent.com/qiupo/misay/main/AGENTS.md", md)
                    self.assertIn("docs/AI_ADAPTATION_GUIDE.md", md)
                    self.assertIn("FirmwareProvider", md)
                    self.assertIn("RemoteProfile", md)
                    self.assertIn("离线兜底", md)
                    self.assertNotIn("本仓库", md)
                    self.assertNotIn("本项目", md)
                    self.assertNotIn("C:\\Users\\Administrator", md)
                finally:
                    srv.stop()


class TestToggleKeyMachine(unittest.TestCase):
    def test_first_tap_starts_and_second_tap_report5_00_stops_immediately(self):
        from misay.ble_remote import ToggleKeyMachine

        m = ToggleKeyMachine(release_dedup_s=0.25, post_stop_cooldown_s=0.30)
        # Press #1: rid=5:01, kbd 0x3E +1ms, release rid=5:00 +100ms, kbd 0x00 +101ms
        self.assertEqual(m.on_event("down", 1.000), "start")
        self.assertIsNone(m.on_event("down", 1.001))
        self.assertEqual(m.on_event("up", 1.100), "resume_mic")
        self.assertIsNone(m.on_event("up", 1.101))  # deduped
        self.assertEqual(m.phase, "streaming")

        # Tap #2 quirk: Xiaomi 4S emits ONLY rid=5:00 while Report 4 is streaming
        self.assertEqual(m.on_event("up", 2.600), "stop")
        self.assertIsNone(m.on_event("up", 2.650))  # ignored during stopping
        m.mark_stopped(2.850)

        # Bounce right after stop is ignored; next tap after cooldown starts cleanly
        self.assertIsNone(m.on_event("down", 3.000))
        self.assertEqual(m.on_event("down", 3.250), "start")

    def test_second_tap_normal_01_00_stops_on_first_event(self):
        from misay.ble_remote import ToggleKeyMachine

        m = ToggleKeyMachine()
        self.assertEqual(m.on_event("down", 10.0), "start")
        self.assertEqual(m.on_event("up", 10.1), "resume_mic")
        # Tap #2 sends 01 then 00
        self.assertEqual(m.on_event("down", 12.0), "stop")
        self.assertIsNone(m.on_event("up", 12.1))
        m.mark_stopped(12.35)
        self.assertEqual(m.phase, "idle")

    def test_allow_up_start_when_report4_streaming(self):
        from misay.ble_remote import ToggleKeyMachine

        m = ToggleKeyMachine(release_dedup_s=0.25, post_stop_cooldown_s=0.30)
        # Without allow_up_start, stray rid=5:00 in idle is ignored
        self.assertIsNone(m.on_event("up", 1.000, allow_up_start=False))
        self.assertEqual(m.phase, "idle")

        # When Report 4 is streaming (e.g. gesture_listen), first tap emits rid=5:00 directly
        self.assertEqual(m.on_event("up", 1.100, allow_up_start=True), "start_streaming")
        self.assertEqual(m.phase, "streaming")
        # Bounce within release_dedup_s is ignored
        self.assertIsNone(m.on_event("up", 1.250, allow_up_start=True))
        # Second tap stops cleanly
        self.assertEqual(m.on_event("up", 2.000, allow_up_start=True), "stop")
        self.assertEqual(m.phase, "stopping")
        m.mark_stopped(2.250)

        # Within post_stop_cooldown_s, bounce is ignored
        self.assertIsNone(m.on_event("up", 2.400, allow_up_start=True))
        # After cooldown, a single rid=5:00 while streaming starts immediately again
        self.assertEqual(m.on_event("up", 2.600, allow_up_start=True), "start_streaming")
        self.assertEqual(m.phase, "streaming")


class TestPluginsAndDiagnostics(unittest.TestCase):
    def test_plugin_loader_priority_and_error_isolation(self):
        from misay.plugins.loader import describe_plugins, load_firmware_providers, load_remote_profiles

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fw_dir = root / "firmware"
            rm_dir = root / "remotes"
            fw_dir.mkdir(parents=True)
            rm_dir.mkdir(parents=True)

            # Valid overriding firmware plugin
            (fw_dir / "custom_bt.py").write_text(
                "from misay.plugins.firmware.base import FirmwareProvider\n"
                "class CustomBT(FirmwareProvider):\n"
                "    name = 'custom_bt'\n"
                "    priority = 10\n"
                "    def matches(self, info): return info.company_identifier == 0x1234\n"
                "    async def ensure_loaded(self, host, info, ctx): return 'uploaded'\n",
                encoding="utf-8",
            )
            # Broken plugin must NOT crash loader
            (fw_dir / "broken_bt.py").write_text("raise RuntimeError('boom')\n", encoding="utf-8")
            # Underscore file must be ignored
            (fw_dir / "_ignored.py").write_text("raise RuntimeError('should_ignore')\n", encoding="utf-8")

            # Valid overriding remote plugin
            (rm_dir / "custom_remote.py").write_text(
                "from misay.plugins.remotes.base import RemoteProfile\n"
                "class CustomRemote(RemoteProfile):\n"
                "    name = 'custom_remote'\n"
                "    priority = 20\n"
                "    def get_mic_enable_payload(self, enable): return 4, b'\\x01'\n"
                "    def parse_voice_control(self, rid, raw): return None\n"
                "    def extract_audio_frame(self, rid, raw, pending_20b): return None\n"
                "    def parse_non_voice_keys(self, rid, rtype, raw): return None\n",
                encoding="utf-8",
            )

            fws = load_firmware_providers(user_dir=root)
            rms = load_remote_profiles(user_dir=root)
            self.assertEqual(fws[0].name, "custom_bt")
            self.assertEqual(fws[0].source, "user")
            self.assertEqual(rms[0].name, "custom_remote")
            info = describe_plugins(user_dir=root)
            self.assertEqual(len(info["errors"]), 1)
            self.assertEqual(info["errors"][0]["file"], "broken_bt.py")

    def test_xiaomi_4s_profile_protocol(self):
        from misay.plugins.remotes.xiaomi_4s_hid_msbc import Xiaomi4SHidMsbcProfile

        prof = Xiaomi4SHidMsbcProfile()
        rid, payload = prof.get_mic_enable_payload(True)
        self.assertEqual(rid, 4)
        self.assertEqual(len(payload), 20)
        self.assertEqual(payload[:5], bytes([0, 0, 0, 0x80, 1]))
        self.assertEqual(prof.parse_voice_control(5, b"\x01"), "down")
        self.assertEqual(prof.parse_voice_control(5, b"\x00"), "up")
        grp, toks, vdown = prof.parse_non_voice_keys(1, 1, bytes([0, 0, 0x3E, 0, 0, 0, 0, 0]))
        self.assertEqual((grp, toks, vdown), ("kbd", set(), True))
        grp2, toks2, _ = prof.parse_non_voice_keys(241, 1, bytes([1 << 7, 0, 0]))
        self.assertEqual((grp2, toks2), ("cc", {"cc:0x00E9"}))

    def test_diagnostics_redacts_windows_username(self):
        from misay.diagnostics import redact_text

        self.assertEqual(
            redact_text(r"Failed C:\Users\Alice\AppData\Local\Misay\plugins\x.py"),
            r"Failed C:\Users\<USER>\AppData\Local\Misay\plugins\x.py",
        )


if __name__ == "__main__":
    unittest.main()
