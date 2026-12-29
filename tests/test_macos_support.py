"""Offline unit tests for macOS / Mac mini support (runnable on any OS)."""

from __future__ import annotations

import hashlib
import json
import plistlib
import sys
import tempfile
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

from misay.audio_bridge import _is_vbcable_output_match
from misay.ble_remote import BleRemoteBridge
from misay.config import (
    MisayConfig,
    VOICE_PRESETS,
    get_platform_voice_presets,
    normalize_platform_voice_preset,
)
from misay.diagnostics import redact_text
from misay.input_injector import (
    InputInjector,
    classify_button_behavior,
    classify_window_switch_action,
)
from misay.mac_ble_corebluetooth import CoreBluetoothHidBlockedError
from misay.mac_platform import (
    LAUNCH_AGENT_LABEL,
    acquire_posix_lock,
    is_posix_lock_held,
    macos_autostart_status,
    macos_install_autostart,
    macos_remove_autostart,
)
from misay import ui_window
from misay.vbcable_manager import validate_blackhole_pkg
from misay.web_server import ControlPanelServer
from misay.winusb_manager import _parse_macos_ioreg_usb_bt_dongles


class TestMacosRedactionAndLocks(unittest.TestCase):
    def test_redact_text_handles_windows_and_macos_paths_idempotently(self):
        self.assertEqual(
            redact_text(r"Failed C:\Users\Alice\AppData\Local\Misay\x.py"),
            r"Failed C:\Users\<USER>\AppData\Local\Misay\x.py",
        )
        redacted_mac = redact_text("/Users/po/Library/Application Support/Misay/misay.log")
        self.assertEqual(redacted_mac, "/Users/<USER>/Library/Application Support/Misay/misay.log")
        self.assertEqual(redact_text(redacted_mac), redacted_mac)

    @unittest.skipIf(sys.platform == "win32", "POSIX fcntl.flock is unavailable on Windows")
    def test_posix_file_lock_exclusion_and_release(self):
        with tempfile.TemporaryDirectory() as td:
            lock_p = Path(td) / "misay.lock"
            lock1 = acquire_posix_lock(lock_p)
            self.assertIsNotNone(lock1)
            self.assertTrue(is_posix_lock_held(lock_p))
            lock2 = acquire_posix_lock(lock_p)
            self.assertIsNone(lock2)
            lock1.release()
            self.assertFalse(is_posix_lock_held(lock_p))
            lock3 = acquire_posix_lock(lock_p)
            self.assertIsNotNone(lock3)
            lock3.release()

    def test_launch_agent_plist_round_trip(self):
        with tempfile.TemporaryDirectory() as td:
            plist_p = Path(td) / "Library" / "LaunchAgents" / f"{LAUNCH_AGENT_LABEL}.plist"
            self.assertFalse(macos_autostart_status(plist_p))
            macos_install_autostart(["/Users/po/Applications/Misay.app/Contents/MacOS/Misay", "--minimized"], "/Users/po", plist_p)
            self.assertTrue(macos_autostart_status(plist_p))
            parsed = plistlib.loads(plist_p.read_bytes())
            self.assertEqual(parsed["Label"], LAUNCH_AGENT_LABEL)
            self.assertEqual(parsed["RunAtLoad"], True)
            self.assertEqual(parsed["ProgramArguments"][-1], "--minimized")
            macos_remove_autostart(plist_p)
            self.assertFalse(macos_autostart_status(plist_p))

    def test_read_validated_ui_pid_mac_rejects_stale_or_recycled_pid(self):
        with tempfile.TemporaryDirectory() as td:
            state_p = Path(td) / "ui_window.json"
            state_p.write_text(json.dumps({"pid": 12345, "hwnd": 12345}), encoding="utf-8")
            with (
                mock.patch.object(ui_window.sys, "platform", "darwin"),
                mock.patch.object(ui_window, "get_ui_window_state_path", return_value=state_p),
                mock.patch.object(ui_window, "_is_ui_mutex_held", return_value=False),
            ):
                self.assertIsNone(ui_window._read_validated_ui_pid_mac())
                self.assertFalse(state_p.exists())

            state_p.write_text(json.dumps({"pid": 23456, "hwnd": 23456}), encoding="utf-8")
            with (
                mock.patch.object(ui_window.sys, "platform", "darwin"),
                mock.patch.object(ui_window, "get_ui_window_state_path", return_value=state_p),
                mock.patch.object(ui_window, "_is_ui_mutex_held", return_value=True),
                mock.patch.object(ui_window.os, "kill"),
                mock.patch("misay.mac_platform.macos_process_image_basename", return_value="safari"),
            ):
                self.assertIsNone(ui_window._read_validated_ui_pid_mac())
                self.assertFalse(state_p.exists())

            state_p.write_text(json.dumps({"pid": 34567, "hwnd": 34567}), encoding="utf-8")
            with (
                mock.patch.object(ui_window.sys, "platform", "darwin"),
                mock.patch.object(ui_window, "get_ui_window_state_path", return_value=state_p),
                mock.patch.object(ui_window, "_is_ui_mutex_held", return_value=True),
                mock.patch.object(ui_window.os, "kill"),
                mock.patch("misay.mac_platform.macos_process_image_basename", return_value="misay"),
            ):
                self.assertEqual(ui_window._read_validated_ui_pid_mac(), 34567)
                self.assertTrue(state_p.exists())


class TestMacosUsbDiscovery(unittest.TestCase):
    def test_parse_ioreg_filters_storage_hubs_wifi_and_keeps_bt_dongles(self):
        fake_tree = [
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x0BDA,
                "idProduct": 0x9210,
                "kUSBProductString": "RTL9210",
                "kUSBVendorString": "Realtek",
                "bDeviceClass": 0,
                "locationID": 0x00230000,
                "IORegistryEntryChildren": [
                    {"IOObjectClass": "IOUSBHostInterface", "bInterfaceClass": 8, "bInterfaceSubClass": 6, "bInterfaceProtocol": 98, "bInterfaceNumber": 0}
                ],
            },
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x05AC,
                "idProduct": 0x800C,
                "kUSBProductString": "USB3 Gen2 Hub",
                "kUSBVendorString": "Apple",
                "bDeviceClass": 9,
                "locationID": 0x02200000,
            },
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x1234,
                "idProduct": 0x5678,
                "kUSBProductString": "USB Wi-Fi Adapter",
                "kUSBVendorString": "Generic",
                "bDeviceClass": 0,
                "locationID": 0x00110000,
                "IORegistryEntryChildren": [
                    {"IOObjectClass": "IOUSBHostInterface", "bInterfaceClass": 0xFF, "bInterfaceSubClass": 0xFF, "bInterfaceProtocol": 0xFF, "bInterfaceNumber": 0}
                ],
            },
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x0BDA,
                "idProduct": 0xB851,
                "kUSBProductString": "802.11ax WLAN + Bluetooth",
                "kUSBVendorString": "Realtek",
                "bDeviceClass": 0xEF,
                "bDeviceSubClass": 2,
                "bDeviceProtocol": 1,
                "locationID": 0x00120000,
                "IORegistryEntryChildren": [
                    {"IOObjectClass": "IOUSBHostInterface", "bInterfaceClass": 0xE0, "bInterfaceSubClass": 0x01, "bInterfaceProtocol": 0x01, "bInterfaceNumber": 0},
                    {"IOObjectClass": "IOUSBHostInterface", "bInterfaceClass": 0xFF, "bInterfaceSubClass": 0xFF, "bInterfaceProtocol": 0xFF, "bInterfaceNumber": 2},
                ],
            },
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x2357,
                "idProduct": 0x0604,
                "kUSBProductString": "TP-Link UB500 Adapter",
                "kUSBVendorString": "TP-Link",
                "bDeviceClass": 0xE0,
                "bDeviceSubClass": 0x01,
                "bDeviceProtocol": 0x01,
                "locationID": 0x00130000,
            },
        ]
        parsed = _parse_macos_ioreg_usb_bt_dongles(plistlib.dumps(fake_tree))
        monikers = [d["moniker"] for d in parsed]
        self.assertEqual(monikers, ["usb:0bda:b851", "usb:2357:0604"])
        self.assertTrue(all(d["is_winusb"] for d in parsed))
        self.assertTrue(all(d["support_tier"] == "recommended" for d in parsed))

    def test_parse_ioreg_discovers_bt_dongle_nested_under_usb_hub(self):
        hub_tree = [
            {
                "IOObjectClass": "IOUSBHostDevice",
                "idVendor": 0x05AC,
                "idProduct": 0x800C,
                "kUSBProductString": "USB3 Gen2 Hub",
                "kUSBVendorString": "Apple",
                "bDeviceClass": 9,
                "locationID": 0x02200000,
                "IORegistryEntryChildren": [
                    {
                        "IOObjectClass": "IOUSBHostDevice",
                        "idVendor": 0x2357,
                        "idProduct": 0x0604,
                        "kUSBProductString": "TP-Link UB500 Adapter",
                        "kUSBVendorString": "TP-Link",
                        "bDeviceClass": 0xE0,
                        "bDeviceSubClass": 0x01,
                        "bDeviceProtocol": 0x01,
                        "locationID": 0x02210000,
                    }
                ],
            }
        ]
        parsed = _parse_macos_ioreg_usb_bt_dongles(plistlib.dumps(hub_tree))
        self.assertEqual([d["moniker"] for d in parsed], ["usb:2357:0604"])
        self.assertTrue(parsed[0]["is_winusb"])
        self.assertEqual(parsed[0]["support_tier"], "recommended")


class TestMacosPresetsInputAndAudio(unittest.TestCase):
    def test_macos_voice_presets_and_double_tap_injection(self):
        self.assertEqual(VOICE_PRESETS["wetype_mac"]["keys"], ["fn"])
        self.assertEqual(VOICE_PRESETS["wetype_mac_toggle"]["keys"], ["fn", "space"])
        self.assertEqual(VOICE_PRESETS["mac_dictation"]["mode"], "double_tap")

        mac_presets = get_platform_voice_presets("darwin")
        self.assertIn("wetype_mac", mac_presets)
        self.assertIn("mac_dictation", mac_presets)
        self.assertNotIn("win_h", mac_presets)
        self.assertIn("Right Option", mac_presets["doubao"]["label"])

        for win_preset in ("win_h", "wetype"):
            c_mac = MisayConfig(voice_preset=win_preset)
            self.assertTrue(normalize_platform_voice_preset(c_mac, "darwin"))
            self.assertEqual(c_mac.voice_preset, "wetype_mac")

        for keep_preset in ("doubao", "audio_only", "custom"):
            c_keep = MisayConfig(voice_preset=keep_preset)
            self.assertFalse(normalize_platform_voice_preset(c_keep, "darwin"))
            self.assertEqual(c_keep.voice_preset, keep_preset)

        c_win = MisayConfig(voice_preset="win_h")
        self.assertFalse(normalize_platform_voice_preset(c_win, "win32"))
        self.assertEqual(c_win.voice_preset, "win_h")

        events = []

        class _SpyInjector(InputInjector):
            def _send_key(self, key_name: str, is_up: bool) -> bool:
                events.append((key_name, is_up))
                return True

        inj = _SpyInjector()
        inj.on_voice_start(VOICE_PRESETS["mac_dictation"])
        self.assertEqual(events, [("fn", False), ("fn", True), ("fn", False), ("fn", True)])
        events.clear()
        inj.on_voice_stop(VOICE_PRESETS["mac_dictation"])
        self.assertEqual(events, [("fn", False), ("fn", True)])

    def test_cmd_shortcuts_behavior_and_window_switch_classification(self):
        self.assertEqual(classify_window_switch_action(["sticky:lcmd+tab"]), "sticky")
        self.assertEqual(classify_window_switch_action(["lcmd", "tab"]), "mod_hold")
        self.assertEqual(classify_button_behavior(["lcmd", "tab"]).kind, "mod_hold_repeat")
        self.assertEqual(classify_button_behavior(["lcmd", "z"]).kind, "mod_hold_repeat")
        self.assertEqual(classify_button_behavior(["lcmd", "w"]).kind, "tap_once")
        # Windows rules remain untouched
        self.assertEqual(classify_window_switch_action(["lwin", "tab"]), "persistent")
        self.assertEqual(classify_window_switch_action(["sticky:lalt+tab"]), "sticky")

    def test_blackhole_audio_match_and_pkg_validation(self):
        with mock.patch("misay.audio_bridge.sys.platform", "darwin"):
            self.assertTrue(_is_vbcable_output_match("BlackHole 2ch", "CABLE Input"))
            self.assertFalse(_is_vbcable_output_match("BlackHole 16ch", "CABLE Input"))
            self.assertFalse(_is_vbcable_output_match("Mac mini扬声器", "CABLE Input"))

        with tempfile.TemporaryDirectory() as td:
            bad_small = Path(td) / "tiny.pkg"
            bad_small.write_bytes(b"xar!" + b"\x00" * 100)
            self.assertFalse(validate_blackhole_pkg(bad_small, check_signature=False)[0])

            bad_magic = Path(td) / "bad.pkg"
            bad_magic.write_bytes(b"NOPE" + b"\x00" * 20000)
            self.assertFalse(validate_blackhole_pkg(bad_magic, check_signature=False)[0])

            good = Path(td) / "good.pkg"
            data = b"xar!" + b"\x11" * 20000
            good.write_bytes(data)
            sha = hashlib.sha256(data).hexdigest()
            self.assertTrue(validate_blackhole_pkg(good, expected_sha256=sha, check_signature=False)[0])
            self.assertFalse(validate_blackhole_pkg(good, expected_sha256="0" * 64, check_signature=False)[0])


class TestMacosWebEndpoints(unittest.TestCase):
    def test_platform_field_and_open_accessibility_endpoint(self):
        cfg = MisayConfig()
        fake_ble = SimpleNamespace(
            state=SimpleNamespace(
                status="unconfigured",
                battery_pct=None,
                last_error="",
                frames_total=0,
                drops_total=0,
                device_name="",
            ),
            request_reconnect=lambda **kw: None,
            clear_bond_and_reconnect=lambda: None,
            apply_mic_mode=lambda: None,
        )
        with tempfile.TemporaryDirectory() as td:
            runtime_p = Path(td) / "runtime.json"
            with (
                mock.patch("misay.web_server.get_runtime_path", return_value=runtime_p),
                mock.patch("misay.web_server.ui_window.close_existing_ui_window"),
            ):
                srv = ControlPanelServer(
                    config=cfg,
                    audio_bridge=None,
                    ble_bridge=fake_ble,
                    input_injector=InputInjector(),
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
                        req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    with (
                        mock.patch("misay.web_server.sys.platform", "darwin"),
                        mock.patch(
                            "misay.web_server.vbcable_manager.get_vbcable_status",
                            return_value={"installed": False},
                        ),
                        mock.patch(
                            "misay.web_server.winusb_manager.list_bluetooth_usb_dongles",
                            return_value=[],
                        ),
                        mock.patch(
                            "misay.web_server.winusb_manager.inspect_system_environment",
                            return_value={"os": "macOS", "ok": True},
                        ),
                        mock.patch(
                            "misay.web_server.get_firmware_cache_status",
                            return_value={"cached": False},
                        ),
                        mock.patch("misay.mac_platform.is_accessibility_trusted", return_value=False) as m_ax,
                        mock.patch("misay.mac_platform.open_macos_privacy_settings", return_value=True) as m_open,
                    ):
                        res = call("/api/actions/open-accessibility", "POST", {})
                        self.assertTrue(res["ok"])
                        self.assertFalse(res["accessibility_trusted"])
                        m_ax.assert_called_once_with(prompt=True)
                        m_open.assert_called_once_with("Privacy_Accessibility")

                        st = call("/api/state")
                        self.assertEqual(st["platform"], "darwin")
                finally:
                    srv.stop()


class TestMacosCoreBluetoothSanitizeAndLatching(unittest.TestCase):
    def test_sanitize_usb_bond_and_target(self):
        with tempfile.TemporaryDirectory() as td:
            bond_p = Path(td) / "bonds.json"
            cfg_p = Path(td) / "config.json"

            # Case 1: CoreBluetooth UUID target + marker bond are cleaned
            bond_p.write_text(
                json.dumps({"transport": "corebluetooth", "address": "3B43BCAB-C6EF-CFC4-24B7-E81113A8CD15"}),
                encoding="utf-8",
            )
            cfg = MisayConfig(
                target_address="3B43BCAB-C6EF-CFC4-24B7-E81113A8CD15",
                bond_store_path=str(bond_p),
            )
            bridge = BleRemoteBridge(config=cfg, audio_bridge=None, input_injector=InputInjector())
            with mock.patch("misay.ble_remote.save_config") as m_save:
                bridge._sanitize_usb_bond_and_target()
                self.assertEqual(cfg.target_address, "")
                self.assertFalse(bond_p.exists())
                m_save.assert_called_once()

            # Case 2: Valid BLE MAC and Bumble keystore JSON are preserved
            valid_store = {"misay": {"18:BF:1C:EB:89:99/P": {"ltk": "00" * 16}}}
            bond_p.write_text(json.dumps(valid_store), encoding="utf-8")
            cfg2 = MisayConfig(
                target_address="18:BF:1C:EB:89:99",
                bond_store_path=str(bond_p),
            )
            bridge2 = BleRemoteBridge(config=cfg2, audio_bridge=None, input_injector=InputInjector())
            with mock.patch("misay.ble_remote.save_config") as m_save2:
                bridge2._sanitize_usb_bond_and_target()
                self.assertEqual(cfg2.target_address, "18:BF:1C:EB:89:99")
                self.assertTrue(bond_p.exists())
                self.assertEqual(json.loads(bond_p.read_text(encoding="utf-8")), valid_store)
                m_save2.assert_not_called()

    def test_cb_blocked_latches_error_and_auto_adopts_usb_dongle(self):
        import asyncio

        with tempfile.TemporaryDirectory() as td:
            bond_p = Path(td) / "bonds.json"
            bond_p.write_text(json.dumps({"transport": "corebluetooth"}), encoding="utf-8")
            cfg = MisayConfig(
                target_address="3B43BCAB-C6EF-CFC4-24B7-E81113A8CD15",
                usb_moniker="corebluetooth:builtin",
                dongle_instance_id=r"MACOS\COREBLUETOOTH\BUILTIN",
                bond_store_path=str(bond_p),
            )
            bridge = BleRemoteBridge(config=cfg, audio_bridge=None, input_injector=InputInjector())
            seen_states = []
            bridge.on_state_change = lambda st: seen_states.append((st.status, st.last_error))

            cb_calls = {"n": 0}
            dongle_polls = {"n": 0}

            async def _fake_cb_session(br, deadline):
                cb_calls["n"] += 1
                # Simulate stale wake queued by BleakClient disconnect callback
                br._notify_wake()
                raise CoreBluetoothHidBlockedError("0x1812 blocked by BTLEServer")

            def _fake_list_dongles():
                dongle_polls["n"] += 1
                if dongle_polls["n"] < 2:
                    return [
                        {
                            "instance_id": r"MACOS\COREBLUETOOTH\BUILTIN",
                            "moniker": "corebluetooth:builtin",
                            "is_winusb": True,
                        }
                    ]
                # Second poll simulates user plugging in an external USB BT dongle
                return [
                    {
                        "instance_id": r"MACUSB\VID_0BDA&PID_B851\00120000",
                        "moniker": "usb:0bda:b851",
                        "is_winusb": True,
                    }
                ]

            async def _fake_open_usb():
                bridge.request_stop()
                raise RuntimeError("stop-after-adopt")

            async def _run():
                with (
                    mock.patch("misay.ble_remote.sys.platform", "darwin"),
                    mock.patch("misay.ble_remote.save_config"),
                    mock.patch("misay.mac_ble_corebluetooth.run_corebluetooth_session", side_effect=_fake_cb_session),
                    mock.patch("misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles", side_effect=_fake_list_dongles),
                    mock.patch.object(bridge, "_open_usb_hci", side_effect=_fake_open_usb),
                    mock.patch.object(bridge, "_wait_wake_or_stop", new=mock.AsyncMock()),
                ):
                    await bridge.run_forever(max_runtime_sec=5.0)

            asyncio.run(_run())
            self.assertEqual(cb_calls["n"], 1)
            self.assertEqual(cfg.usb_moniker, "usb:0bda:b851")
            self.assertEqual(cfg.target_address, "")
            self.assertFalse(bond_p.exists())
            self.assertTrue(any(s == "error" and "0x1812 blocked" in err for s, err in seen_states))
            self.assertFalse(any(s == "scanning" for s, _ in seen_states))


if __name__ == "__main__":
    unittest.main()
