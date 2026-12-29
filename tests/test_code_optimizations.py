"""Unit tests covering concurrency, security, audio FIFO, plugin caching, and recovery fixes."""

from __future__ import annotations

import asyncio
import http.client
import json
import os
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from misay.audio_bridge import _SampleFifo
from misay.ble_remote import BleRemoteBridge, ToggleKeyMachine
from misay.config import MisayConfig, load_config, save_config
from misay.input_injector import InputInjector
from misay.main import _autostart_command_and_args
from misay.paths import read_log_tail
from misay.plugins.loader import load_firmware_providers
from misay.vbcable_manager import _safe_extract_zip
from misay.web_server import ControlPanelServer


class TestConfigResilienceAndConcurrency(unittest.TestCase):
    def test_corrupt_json_backed_up_and_returns_defaults(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text("{broken json!!!", encoding="utf-8")

            loaded = load_config(cfg_path)
            self.assertEqual(loaded.voice_preset, "win_h")
            self.assertEqual(loaded.mic_mode, "hold")
            backup = cfg_path.with_suffix(".corrupt.json")
            self.assertTrue(backup.is_file())
            self.assertEqual(backup.read_text(encoding="utf-8"), "{broken json!!!")

    def test_out_of_range_and_wrong_type_values_clamped(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "audio_gain": 99.0,
                        "toggle_max_seconds": 1.0,
                        "max_voice_seconds": 99999.0,
                        "voice_tail_ms": -50,
                        "voice_preset": "unknown_preset",
                        "mic_mode": "invalid_mode",
                        "enable_key_mapping": 0,
                        "target_address": 12345,
                    }
                ),
                encoding="utf-8",
            )
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.audio_gain, 4.0)
            self.assertEqual(loaded.toggle_max_seconds, 30.0)
            self.assertEqual(loaded.max_voice_seconds, 600.0)
            self.assertEqual(loaded.voice_tail_ms, 0)
            self.assertEqual(loaded.voice_preset, "win_h")
            self.assertEqual(loaded.mic_mode, "hold")
            self.assertFalse(loaded.enable_key_mapping)
            self.assertEqual(loaded.target_address, "")

            cfg_path.write_text(
                json.dumps(
                    {
                        "audio_gain": True,
                        "voice_tail_ms": True,
                        "toggle_max_seconds": "bad",
                    }
                ),
                encoding="utf-8",
            )
            loaded2 = load_config(cfg_path)
            self.assertEqual(loaded2.audio_gain, 1.2)
            self.assertIsNone(loaded2.voice_tail_ms)
            self.assertEqual(loaded2.toggle_max_seconds, 300.0)

    def test_concurrent_save_config_stress(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            errors: list[Exception] = []
            barrier = threading.Barrier(20)

            def worker(idx: int) -> None:
                try:
                    barrier.wait()
                    for step in range(10):
                        cfg = MisayConfig(audio_gain=round(0.5 + ((idx + step) % 20) * 0.1, 2))
                        save_config(cfg, cfg_path)
                except Exception as exc:
                    errors.append(exc)

            threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
            for t in threads:
                t.start()
            for t in threads:
                t.join(timeout=10.0)

            self.assertEqual(errors, [])
            parsed = json.loads(cfg_path.read_text(encoding="utf-8"))
            self.assertIn("audio_gain", parsed)
            # No leftover temp files
            leftovers = [p.name for p in Path(td).iterdir() if p.name.endswith(".tmp")]
            self.assertEqual(leftovers, [])


class TestLogTailReader(unittest.TestCase):
    def test_missing_small_and_large_multibyte_log(self):
        with tempfile.TemporaryDirectory() as td:
            missing = Path(td) / "missing.log"
            self.assertEqual(read_log_tail(missing, max_lines=10), [])

            small = Path(td) / "small.log"
            small.write_text("line1\nline2\nline3\n", encoding="utf-8")
            self.assertEqual(read_log_tail(small, max_lines=2), ["line2", "line3"])
            self.assertEqual(read_log_tail(small, max_lines=0), [])

            big = Path(td) / "big.log"
            # Multi-byte UTF-8 lines well over 64 KB to exercise mid-character seek boundary
            lines = [f"第{i:05d}行：测试小米遥控器语音桥日志中文字符" for i in range(2000)]
            big.write_text("\n".join(lines) + "\n", encoding="utf-8")
            self.assertGreater(big.stat().st_size, 65536)

            tail = read_log_tail(big, max_lines=35, max_bytes=65536)
            self.assertEqual(tail, lines[-35:])
            self.assertTrue(all("\ufffd" not in line for line in tail))


class TestSampleFifo(unittest.TestCase):
    def test_pop_into_array_partial_cap_and_zero_fill(self):
        fifo = _SampleFifo(max_samples=6)
        fifo.push(np.array([1, 2, 3, 4], dtype=np.int16))
        fifo.push(np.array([5, 6, 7, 8], dtype=np.int16))  # caps to [3,4,5,6,7,8]

        out = np.full(4, 99, dtype=np.int16)
        written = fifo.pop_into_array(out)
        self.assertEqual(written, 4)
        np.testing.assert_array_equal(out, np.array([3, 4, 5, 6], dtype=np.int16))

        out2 = np.full(5, 99, dtype=np.int16)
        written2 = fifo.pop_into_array(out2)
        self.assertEqual(written2, 2)
        np.testing.assert_array_equal(out2, np.array([7, 8, 0, 0, 0], dtype=np.int16))

        out3 = np.full(3, 99, dtype=np.int16)
        written3 = fifo.pop_into_array(out3)
        self.assertEqual(written3, 0)
        np.testing.assert_array_equal(out3, np.array([0, 0, 0], dtype=np.int16))


class TestBleBridgeSyncAndWake(unittest.TestCase):
    def test_driver_pause_resume_and_instant_wake(self):
        m = ToggleKeyMachine()
        self.assertEqual(m.on_event("down", 1.0), "start")

        cfg = MisayConfig()
        bridge = BleRemoteBridge(config=cfg, audio_bridge=None, input_injector=InputInjector())
        ready = threading.Event()
        wake_elapsed = {"s": 99.0}
        loop_holder = {}

        async def _fake_loop():
            loop = asyncio.get_running_loop()
            bridge._loop = loop
            bridge._reconnect_event = asyncio.Event()
            bridge._wake_event = asyncio.Event()
            bridge._stop_event = asyncio.Event()
            loop_holder["loop"] = loop
            ready.set()

            t0 = time.monotonic()
            await asyncio.wait_for(bridge._wake_event.wait(), timeout=2.0)
            wake_elapsed["s"] = time.monotonic() - t0
            bridge._driver_paused_sync.set()
            bridge._wake_event.clear()
            await asyncio.wait_for(bridge._wake_event.wait(), timeout=2.0)

        t = threading.Thread(target=lambda: asyncio.run(_fake_loop()), daemon=True)
        t.start()
        self.assertTrue(ready.wait(timeout=2.0))

        bridge.pause_for_driver_change(timeout=1.0)
        self.assertTrue(bridge._driver_pause_requested)
        self.assertLess(wake_elapsed["s"], 0.25)

        bridge.resume_after_driver_change()
        self.assertFalse(bridge._driver_pause_requested)
        t.join(timeout=2.0)
        self.assertFalse(t.is_alive())


class TestPluginLoaderDataclassAndCache(unittest.TestCase):
    def test_dataclass_future_annotations_and_mtime_invalidation(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            fw_dir = root / "firmware"
            fw_dir.mkdir(parents=True)
            counter_file = root / "loads.txt"
            plugin_file = fw_dir / "dc_plugin.py"

            def write_plugin(desc: str, prio: int) -> None:
                plugin_file.write_text(
                    "from __future__ import annotations\n"
                    "from dataclasses import dataclass\n"
                    "from pathlib import Path\n"
                    "from misay.plugins.firmware.base import FirmwareProvider\n"
                    f"with Path({str(counter_file)!r}).open('a', encoding='utf-8') as _f: _f.write('x\\n')\n"
                    "@dataclass\n"
                    "class DcProvider(FirmwareProvider):\n"
                    "    name: str = 'dc_provider'\n"
                    f"    description: str = {desc!r}\n"
                    f"    priority: int = {prio}\n"
                    "    def matches(self, info): return False\n"
                    "    async def ensure_loaded(self, host, info, ctx): return 'already_loaded'\n",
                    encoding="utf-8",
                )

            write_plugin("v1", 25)
            fws1 = load_firmware_providers(user_dir=root)
            self.assertEqual(fws1[0].name, "dc_provider")
            self.assertEqual(fws1[0].description, "v1")
            self.assertEqual(len(counter_file.read_text(encoding="utf-8").splitlines()), 1)

            # Second call hits mtime/size cache without re-executing module
            fws2 = load_firmware_providers(user_dir=root)
            self.assertEqual(fws2[0].description, "v1")
            self.assertIsNot(fws1[0], fws2[0])
            self.assertEqual(len(counter_file.read_text(encoding="utf-8").splitlines()), 1)

            # Modify file (and ensure mtime_ns moves forward) -> cache invalidates and reloads
            prev_ns = plugin_file.stat().st_mtime_ns
            write_plugin("v2-updated", 15)
            os.utime(plugin_file, ns=(prev_ns + 1_000_000, prev_ns + 1_000_000))
            fws3 = load_firmware_providers(user_dir=root)
            self.assertEqual(fws3[0].description, "v2-updated")
            self.assertEqual(fws3[0].priority, 15)
            self.assertEqual(len(counter_file.read_text(encoding="utf-8").splitlines()), 2)


class TestWebServerSecurityAndRecovery(unittest.TestCase):
    def _make_server(self, root: Path):
        cfg = MisayConfig(
            bond_store_path=str(root / "bonds.json"),
            target_address="AA:BB:CC:DD:EE:FF",
            dongle_instance_id=r"USB\VID_0BDA&PID_B851&MI_00\TEST",
            usb_moniker="usb:0bda:b851",
        )
        events = {"pause": 0, "resume": 0}
        fake_ble = SimpleNamespace(
            state=SimpleNamespace(
                status="connected",
                battery_pct=88,
                last_error="",
                frames_total=0,
                drops_total=0,
                device_name="test-remote",
            ),
            request_reconnect=lambda: None,
            clear_bond_and_reconnect=lambda: None,
            apply_mic_mode=lambda: None,
            pause_for_driver_change=lambda: events.__setitem__("pause", events["pause"] + 1),
            resume_after_driver_change=lambda: events.__setitem__("resume", events["resume"] + 1),
        )
        injector = InputInjector()
        srv = ControlPanelServer(
            config=cfg,
            audio_bridge=None,
            ble_bridge=fake_ble,
            input_injector=injector,
            get_autostart=lambda: False,
            set_autostart=lambda v: v,
        )
        return srv, cfg, injector, events

    def test_host_header_security_headers_and_413(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "config.json"
            srv, cfg, injector, _ = self._make_server(root)
            import misay.web_server as ws_mod

            orig_save = ws_mod.save_config
            ws_mod.save_config = lambda c: save_config(c, cfg_path)
            srv.start()
            try:
                # Bad Host -> 403 DNS rebinding block
                conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
                conn.request("GET", "/api/ping", headers={"Host": "evil.example:80", "X-Misay-Token": srv.token})
                resp = conn.getresponse()
                resp.read()
                self.assertEqual(resp.status, 403)
                self.assertEqual(resp.getheader("Referrer-Policy"), "no-referrer")
                self.assertEqual(resp.getheader("X-Content-Type-Options"), "nosniff")
                self.assertEqual(resp.getheader("X-Frame-Options"), "DENY")
                conn.close()

                # Oversized Content-Length -> 413
                conn2 = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
                conn2.putrequest("POST", "/api/config")
                conn2.putheader("Host", f"127.0.0.1:{srv.port}")
                conn2.putheader("X-Misay-Token", srv.token)
                conn2.putheader("Content-Type", "application/json")
                conn2.putheader("Content-Length", str(5 * 1024 * 1024))
                conn2.endheaders()
                resp2 = conn2.getresponse()
                resp2.read()
                self.assertEqual(resp2.status, 413)
                conn2.close()

                # Clear target_address via POST /api/config
                req = urllib.request.Request(
                    f"http://127.0.0.1:{srv.port}/api/config",
                    data=json.dumps({"target_address": ""}).encode("utf-8"),
                    headers={"X-Misay-Token": srv.token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as r:
                    self.assertEqual(r.status, 200)
                self.assertEqual(cfg.target_address, "")

                # SSE disconnect auto-resets stuck input_injector.paused
                injector.paused = True
                sse_conn = http.client.HTTPConnection("127.0.0.1", srv.port, timeout=3)
                sse_conn.request(
                    "GET",
                    f"/api/events?token={srv.token}",
                    headers={"Host": f"127.0.0.1:{srv.port}"},
                )
                sse_resp = sse_conn.getresponse()
                self.assertEqual(sse_resp.status, 200)
                # Read initial state event chunk then close both response & socket
                sse_resp.readline()
                sse_resp.close()
                sse_conn.close()
                deadline = time.monotonic() + 2.0
                while injector.paused and time.monotonic() < deadline:
                    srv.broadcast("state", {"ping": True})
                    time.sleep(0.05)
                self.assertFalse(injector.paused)
            finally:
                srv.stop()
                ws_mod.save_config = orig_save

    def test_winusb_takeover_failure_and_restore_resume_and_clear_config(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "config.json"
            srv, cfg, _, events = self._make_server(root)
            import misay.web_server as ws_mod

            orig_save = ws_mod.save_config
            ws_mod.save_config = lambda c: save_config(c, cfg_path)
            srv.start()
            try:
                base = f"http://127.0.0.1:{srv.port}"

                def post(path: str, payload: dict) -> int:
                    req = urllib.request.Request(
                        f"{base}{path}",
                        data=json.dumps(payload).encode("utf-8"),
                        headers={"X-Misay-Token": srv.token, "Content-Type": "application/json"},
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        resp.read()
                        return resp.status

                with mock.patch(
                    "misay.web_server.winusb_manager.takeover_dongle",
                    return_value={"ok": False, "error": "simulated failure"},
                ):
                    self.assertEqual(post("/api/setup/winusb-takeover", {"instance_id": cfg.dongle_instance_id}), 202)
                    deadline = time.monotonic() + 2.0
                    while events["resume"] < 1 and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertEqual(events["pause"], 1)
                    self.assertEqual(events["resume"], 1)

                # Wait briefly for _setup_busy lock release
                time.sleep(0.05)
                with (
                    mock.patch(
                        "misay.web_server.winusb_manager.restore_dongle",
                        return_value={"ok": True, "driver": "OEM BT", "dongles": []},
                    ),
                    mock.patch("misay.web_server.winusb_manager.list_bluetooth_usb_dongles", return_value=[]),
                ):
                    self.assertEqual(post("/api/setup/winusb-restore", {"instance_id": cfg.dongle_instance_id}), 202)
                    deadline = time.monotonic() + 2.0
                    while events["resume"] < 2 and time.monotonic() < deadline:
                        time.sleep(0.02)
                    self.assertEqual(events["pause"], 2)
                    self.assertEqual(events["resume"], 2)
                    self.assertEqual(cfg.dongle_instance_id, "")
                    self.assertEqual(cfg.usb_moniker, "")
            finally:
                srv.stop()
                ws_mod.save_config = orig_save


class TestWindowsHelpers(unittest.TestCase):
    def test_autostart_source_command_uses_repo_root(self):
        repo_root = Path(__file__).resolve().parent.parent
        with mock.patch("misay.main.is_frozen", return_value=False):
            cmd, args, work_dir = _autostart_command_and_args()
        self.assertTrue(cmd)
        self.assertEqual(args, "-m misay --minimized")
        self.assertEqual(Path(work_dir).resolve(), repo_root.resolve())

    def test_safe_extract_zip_blocks_zip_slip_and_allows_valid(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            evil_zip = root / "evil.zip"
            with zipfile.ZipFile(evil_zip, "w") as zf:
                zf.writestr("../escape.txt", "nope")
            with self.assertRaises(ValueError):
                _safe_extract_zip(evil_zip, root / "out")
            self.assertFalse((root / "escape.txt").exists())

            good_zip = root / "good.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("sub/hello.txt", "ok")
            _safe_extract_zip(good_zip, root / "good_out")
            self.assertEqual((root / "good_out" / "sub" / "hello.txt").read_text(encoding="utf-8"), "ok")


class TestNewUserFixesAndHardening(unittest.TestCase):
    def test_arrow_key_behavior_copy_has_no_video_speedup(self):
        from misay.input_injector import classify_button_behavior

        beh = classify_button_behavior(["up"])
        self.assertEqual(beh.kind, "hold_repeat")
        self.assertNotIn("倍速", beh.detail)

    def test_vbcable_output_match_supports_inf_and_exe_names(self):
        from misay.audio_bridge import _is_vbcable_output_match

        self.assertTrue(_is_vbcable_output_match("CABLE Input (VB-Audio Virtual Cable)", "CABLE Input"))
        self.assertTrue(_is_vbcable_output_match("扬声器 (VB-Audio Virtual Cable)", "CABLE Input"))
        self.assertTrue(_is_vbcable_output_match("Speakers (VB-Audio Virtual Cable)", "CABLE Input"))
        self.assertFalse(_is_vbcable_output_match("CABLE In 16 Ch (VB-Audio Virtual Cable)", "CABLE Input"))
        self.assertFalse(_is_vbcable_output_match("CABLE In 16ch (VB-Audio Virtual Cable)", "CABLE Input"))
        self.assertFalse(_is_vbcable_output_match("扬声器 (Realtek High Definition Audio)", "CABLE Input"))

    def test_portaudio_refresh_retries_on_empty_devices(self):
        import misay.audio_bridge as ab

        fake_sd = SimpleNamespace(_terminate=mock.Mock(), _initialize=mock.Mock())
        with (
            mock.patch.dict("sys.modules", {"sounddevice": fake_sd}),
            mock.patch.object(ab, "MsbcDecoder"),
            mock.patch.object(ab, "_rank_output_candidates", side_effect=[[], []]),
        ):
            with self.assertRaises(RuntimeError):
                ab.VirtualMicBridge(device_substring="CABLE Input")
            fake_sd._terminate.assert_called_once()
            fake_sd._initialize.assert_called_once()

    def test_ble_unconfigured_calm_state_and_timeout_error_message(self):
        from misay.ble_remote import _NoWinUsbDongleError

        cfg = MisayConfig()
        statuses = []
        bridge = BleRemoteBridge(
            config=cfg,
            audio_bridge=None,
            input_injector=InputInjector(),
            on_state_change=lambda st: statuses.append((st.status, st.last_error)),
        )

        async def _run_unconfigured():
            with (
                mock.patch("misay.ble_remote._BUMBLE_IMPORT_ERROR", None),
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch.object(bridge, "_open_usb_hci", side_effect=_NoWinUsbDongleError("no dongle")),
                mock.patch.object(bridge, "_restart_dongle") as restart_mock,
            ):
                task = asyncio.create_task(bridge.run_forever(max_runtime_sec=0.15))
                await asyncio.sleep(0.08)
                bridge.request_stop()
                await task
                restart_mock.assert_not_called()

        asyncio.run(_run_unconfigured())
        self.assertIn(("unconfigured", ""), statuses)

        statuses.clear()
        bridge2 = BleRemoteBridge(
            config=cfg,
            audio_bridge=None,
            input_injector=InputInjector(),
            on_state_change=lambda st: statuses.append((st.status, st.last_error)),
        )

        async def _run_timeout():
            with (
                mock.patch("misay.ble_remote._BUMBLE_IMPORT_ERROR", None),
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch.object(bridge2, "_open_usb_hci", side_effect=TimeoutError()),
                mock.patch.object(bridge2, "_restart_dongle") as restart_mock,
            ):
                task = asyncio.create_task(bridge2.run_forever(max_runtime_sec=0.15))
                await asyncio.sleep(0.08)
                bridge2.request_stop()
                await task
                restart_mock.assert_called_once()

        asyncio.run(_run_timeout())
        err_msgs = [msg for st, msg in statuses if st == "error"]
        self.assertTrue(err_msgs and all("超时" in m for m in err_msgs))

    def test_ui_single_window_mutex_and_subprocess_dedup(self):
        import misay.ui_window as uw

        # Duplicate mutex prevents second WebView2 launch.
        with (
            mock.patch.object(uw, "_acquire_ui_mutex", return_value=None),
            mock.patch.object(uw, "focus_existing_ui_window", return_value=True) as focus_mock,
            mock.patch.object(uw, "open_browser_app_window") as fallback_mock,
        ):
            rc = uw.run_ui_window("http://127.0.0.1:12345/?token=abc")
            self.assertEqual(rc, 0)
            focus_mock.assert_called_once()
            fallback_mock.assert_not_called()

        # Live subprocess prevents duplicate popen_hidden spawns.
        fake_proc = mock.Mock()
        fake_proc.poll.return_value = None
        orig_proc = uw._UI_SUBPROC
        try:
            uw._UI_SUBPROC = fake_proc
            with (
                mock.patch.object(uw, "focus_existing_ui_window", return_value=False),
                mock.patch.object(uw, "_is_ui_mutex_held", return_value=False),
                mock.patch.object(uw, "popen_hidden") as popen_mock,
                mock.patch("misay.ui_window.time.sleep"),
            ):
                # Short-circuit wait loop quickly
                with mock.patch("misay.ui_window.time.monotonic", side_effect=[0.0, 3.0]):
                    self.assertTrue(uw.launch_ui_subprocess("http://127.0.0.1:12345/?token=abc"))
                popen_mock.assert_not_called()
        finally:
            uw._UI_SUBPROC = orig_proc

    def test_focus_ui_endpoint_and_vbcable_import_validation(self):
        import base64
        import misay.web_server as ws_mod

        cfg = MisayConfig()
        srv = ControlPanelServer(
            config=cfg,
            audio_bridge=None,
            ble_bridge=SimpleNamespace(state=SimpleNamespace(status="unconfigured", battery_pct=None, last_error="", frames_total=0, drops_total=0, device_name="")),
            input_injector=InputInjector(),
            get_autostart=lambda: False,
            set_autostart=lambda v: v,
        )
        srv.start()
        try:
            base = f"http://127.0.0.1:{srv.port}"
            with mock.patch.object(ws_mod, "open_app_window") as open_mock:
                req = urllib.request.Request(
                    f"{base}/api/actions/focus-ui",
                    data=b"{}",
                    headers={"X-Misay-Token": srv.token, "Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=3) as resp:
                    self.assertEqual(resp.status, 200)
                time.sleep(0.08)
                open_mock.assert_called_once()

            # Invalid VB-CABLE ZIP is rejected before installing
            bad_b64 = base64.b64encode(b"not a zip").decode("ascii")
            req2 = urllib.request.Request(
                f"{base}/api/setup/vbcable-import",
                data=json.dumps({"filename": "fake.zip", "content_b64": bad_b64}).encode("utf-8"),
                headers={"X-Misay-Token": srv.token, "Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req2, timeout=3) as resp:
                self.assertEqual(resp.status, 202)
            # Check non-zip extension returns 400 from validate / worker safely
            from misay.vbcable_manager import install_vbcable_from_zip_bytes

            r_bad = install_vbcable_from_zip_bytes("driver.exe", b"MZ...")
            self.assertFalse(r_bad["ok"])
        finally:
            srv.stop()

    def test_vbcable_zip_validation_and_mirror_fallback(self):
        from http.server import BaseHTTPRequestHandler, HTTPServer
        from misay import vbcable_manager as vbm

        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            good_zip = root / "full.zip"
            with zipfile.ZipFile(good_zip, "w") as zf:
                zf.writestr("VBCABLE_Setup_x64.exe", b"X" * 2048)
            good_bytes = good_zip.read_bytes()

            tampered_inf_zip = root / "tampered.zip"
            with zipfile.ZipFile(tampered_inf_zip, "w") as zf:
                zf.writestr("vbMmeCable64_win10.inf", b"evil")
                zf.writestr("vbaudio_cable64_win10.cat", b"evil")
                zf.writestr("vbaudio_cable64_win10.sys", b"evil" * 512)
            ok_t, _, _ = vbm.validate_vbcable_zip(tampered_inf_zip, expected_kind="inf_pack45")
            self.assertFalse(ok_t)

            class _Handler(BaseHTTPRequestHandler):
                def log_message(self, *_args):
                    return

                def do_GET(self):
                    if self.path == "/good.zip":
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(good_bytes)))
                        self.end_headers()
                        self.wfile.write(good_bytes)
                    elif self.path == "/bad.zip":
                        body = b"corrupt" * 300
                        self.send_response(200)
                        self.send_header("Content-Length", str(len(body)))
                        self.end_headers()
                        self.wfile.write(body)
                    else:
                        self.send_response(500)
                        self.end_headers()

            httpd = HTTPServer(("127.0.0.1", 0), _Handler)
            port = httpd.server_address[1]
            t = threading.Thread(target=httpd.serve_forever, daemon=True)
            t.start()
            try:
                dst = root / "downloaded.zip"
                sources = [
                    {"name": "fail-500", "url": f"http://127.0.0.1:{port}/fail.zip", "kind": "inf_pack45"},
                    {"name": "corrupt-200", "url": f"http://127.0.0.1:{port}/bad.zip", "kind": "inf_pack45"},
                    {"name": "fallback-good", "url": f"http://127.0.0.1:{port}/good.zip", "kind": "full_pack"},
                ]
                out_path, src_name, kind = vbm.download_vbcable_zip(dst, sources=sources, timeout=3.0)
                self.assertEqual(out_path, dst)
                self.assertEqual(src_name, "fallback-good")
                self.assertEqual(kind, "full_pack")
            finally:
                httpd.shutdown()
                httpd.server_close()

    def test_bt_adapter_classification_and_mi02_guard(self):
        from misay.winusb_manager import _classify_bt_adapter, _is_safe_bt_candidate

        rtk_usb = _classify_bt_adapter("0bda", "b851", "Ugreen Bluetooth 5.4", removable=True, status="OK")
        self.assertEqual(rtk_usb["support_tier"], "recommended")
        self.assertFalse(rtk_usb["is_builtin_likely"])

        intel = _classify_bt_adapter("8087", "0032", "Intel(R) Wireless Bluetooth(R)", removable=False, status="OK")
        self.assertEqual(intel["support_tier"], "caution")
        self.assertTrue(intel["is_builtin_likely"])
        self.assertIn("系统蓝牙", intel["caution_reason"])

        mtk = _classify_bt_adapter("0e8d", "0608", "MediaTek Bluetooth Adapter", removable=False, status="OK")
        self.assertEqual(mtk["support_tier"], "caution")
        self.assertTrue(mtk["is_builtin_likely"])

        csr = _classify_bt_adapter("0a12", "0001", "Generic Bluetooth Radio", removable=True, status="OK")
        self.assertEqual(csr["support_tier"], "not_recommended")

        disabled = _classify_bt_adapter("0bda", "8771", "Realtek BT", removable=True, status="Error")
        self.assertTrue(disabled["is_disabled"])
        self.assertIn("启用", disabled["caution_reason"])

        # Hard network safety guard intact
        self.assertFalse(
            _is_safe_bt_candidate(r"USB\VID_0BDA&PID_B851&MI_02\6&14814B67&1&0002", "Net", "Wi-Fi", "rtwlane", "oem1.inf")
        )
        self.assertFalse(
            _is_safe_bt_candidate(r"PCI\VEN_8086&DEV_1A1D\3&11583659&0&FE", "Net", "Intel Ethernet", "e1d", "oem2.inf")
        )

    def test_live_state_updates_needs_setup_over_sse_after_pairing(self):
        with tempfile.TemporaryDirectory() as td:
            bond_path = Path(td) / "bonds.json"
            cfg = MisayConfig(bond_store_path=str(bond_path))
            ble_state = SimpleNamespace(
                status="scanning",
                battery_pct=None,
                last_error="",
                frames_total=0,
                drops_total=0,
                device_name="",
            )
            srv = ControlPanelServer(
                config=cfg,
                audio_bridge=None,
                ble_bridge=SimpleNamespace(state=ble_state),
                input_injector=InputInjector(),
                get_autostart=lambda: False,
                set_autostart=lambda v: v,
            )
            srv._cached_vbcable = {"installed": True}
            srv._cached_dongles = [{"is_winusb": True, "open_rw_ok": False}]

            live1 = srv._build_live_state()
            self.assertTrue(live1["needs_setup"])

            # Simulate pairing completing over BLE + saving bond
            ble_state.status = "connected"
            bond_path.write_text("{}", encoding="utf-8")
            live2 = srv._build_live_state()
            self.assertFalse(live2["needs_setup"])
            self.assertTrue(live2["ble_active"])

            # Simulate clearing bond
            bond_path.unlink()
            ble_state.status = "scanning"
            live3 = srv._build_live_state()
            self.assertTrue(live3["needs_setup"])


class TestBleHotplugRecovery(unittest.TestCase):
    class _FakeEmitter:
        def __init__(self) -> None:
            self._listeners: dict[str, list] = {}

        def on(self, event: str, cb) -> None:
            self._listeners.setdefault(event, []).append(cb)

        def remove_listener(self, event: str, cb) -> None:
            cbs = self._listeners.get(event)
            if cbs and cb in cbs:
                cbs.remove(cb)

        def emit(self, event: str, *args) -> None:
            for cb in list(self._listeners.get(event, [])):
                cb(*args)

    @staticmethod
    def _make_fake_bumble():
        class _FakeUUID:
            @staticmethod
            def from_16_bits(val: int) -> int:
                return val

        class _FakeCharacteristic:
            class Properties:
                WRITE = 8
                WRITE_WITHOUT_RESPONSE = 4
                NOTIFY = 16

        class _FakeHci:
            class Phy:
                LE_1M = 1

            @staticmethod
            def Address(addr: str) -> str:
                return addr

            @staticmethod
            def HCI_Read_BD_ADDR_Command():
                return object()

        class _FakePairingDelegate:
            NO_OUTPUT_NO_INPUT = 0

            def __init__(self, io_capability=0) -> None:
                self.io_capability = io_capability

        class _FakeKeyStore:
            def __init__(self, namespace: str, filename: str) -> None:
                self.namespace = namespace
                self.filename = filename

            async def get(self, _addr: str):
                return {"ltk": b"1234"}

        return {
            "_BUMBLE_IMPORT_ERROR": None,
            "hci": _FakeHci,
            "UUID": _FakeUUID,
            "Characteristic": _FakeCharacteristic,
            "ConnectionParametersPreferences": lambda **kw: kw,
            "JsonKeyStore": _FakeKeyStore,
            "PairingConfig": lambda **kw: kw,
            "PairingDelegate": _FakePairingDelegate,
            "AdvertisingData": SimpleNamespace(COMPLETE_LOCAL_NAME=9, SHORTENED_LOCAL_NAME=8),
        }

    def test_unplug_while_connected_reopens_transport_and_reloads_firmware(self):
        class _FakeConnection(self._FakeEmitter):
            def __init__(self) -> None:
                super().__init__()
                self.handle = 0x0010
                self.peer_address = "18:BF:1C:EB:89:99/P"
                self.disconnect_calls = 0

            async def encrypt(self) -> None:
                return None

            async def pair(self) -> None:
                return None

            async def update_parameters(self, *_args) -> None:
                return None

            async def disconnect(self) -> None:
                self.disconnect_calls += 1

        class _FakePeer:
            def __init__(self, _conn) -> None:
                pass

            async def request_mtu(self, mtu: int) -> int:
                return mtu

            async def discover_services(self):
                return [SimpleNamespace(uuid=0x1812)]

            async def discover_characteristics(self, service=None):
                return []

        class _FakeHost(self._FakeEmitter):
            async def reset(self) -> None:
                self.emit("flush")

            async def send_command(self, _cmd, check_result: bool = False):
                return SimpleNamespace(return_parameters=SimpleNamespace(bd_addr="6C:1F:F7:91:65:BD/P"))

        class _FakeDevice(self._FakeEmitter):
            def __init__(self, conn_ready: asyncio.Event, conn_holder: list) -> None:
                super().__init__()
                self.host = _FakeHost()
                self.keystore = None
                self.pairing_config_factory = None
                self.scan_calls = 0
                self.stop_scan_calls = 0
                self._conn_ready = conn_ready
                self._conn_holder = conn_holder

            async def power_on(self) -> None:
                await self.host.reset()

            async def start_scanning(self, active: bool = True) -> None:
                self.scan_calls += 1
                if self.scan_calls == 1:
                    adv = SimpleNamespace(
                        address="18:BF:1C:EB:89:99/P",
                        rssi=-40,
                        is_connectable=True,
                        data={9: b"MI RC"},
                    )
                    asyncio.get_running_loop().call_soon(self.emit, "advertisement", adv)

            async def stop_scanning(self) -> None:
                self.stop_scan_calls += 1

            async def connect(self, _addr, **_kw):
                conn = _FakeConnection()
                self._conn_holder.append(conn)
                self._conn_ready.set()
                return conn

        class _FakeTransport:
            def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
                self.source = SimpleNamespace(terminated=loop.create_future())
                self.sink = object()
                self.closed = 0

            async def close(self) -> None:
                self.closed += 1

        async def _run():
            loop = asyncio.get_running_loop()
            transports: list[_FakeTransport] = []
            devices: list[_FakeDevice] = []
            conn_holder: list[_FakeConnection] = []
            conn_ready = asyncio.Event()
            second_transport_opened = asyncio.Event()
            init_calls = 0

            async def _fake_open():
                t = _FakeTransport(loop)
                transports.append(t)
                if len(transports) >= 2:
                    second_transport_opened.set()
                return t

            def _with_hci(*_args):
                dev = _FakeDevice(conn_ready, conn_holder)
                devices.append(dev)
                return dev

            fake_mods = self._make_fake_bumble()
            fake_mods["Device"] = SimpleNamespace(with_hci=_with_hci)
            fake_mods["Peer"] = _FakePeer

            with tempfile.TemporaryDirectory() as td:
                cfg = MisayConfig(bond_store_path=str(Path(td) / "bonds.json"), usb_moniker="usb:0bda:b851")
                statuses: list[tuple[str, str]] = []
                bridge = BleRemoteBridge(
                    config=cfg,
                    audio_bridge=None,
                    input_injector=InputInjector(),
                    on_state_change=lambda st: statuses.append((st.status, st.last_error)),
                )

                orig_init = bridge._init_controller

                async def _spy_init(dev):
                    nonlocal init_calls
                    init_calls += 1
                    await orig_init(dev)

                with (
                    mock.patch.multiple("misay.ble_remote", **fake_mods),
                    mock.patch("misay.ble_remote.ensure_libusb_dll"),
                    mock.patch("misay.ble_remote.ensure_controller_firmware", new=mock.AsyncMock(return_value="uploaded")),
                    mock.patch("misay.ble_remote.save_config"),
                    mock.patch.object(bridge, "_open_usb_hci", side_effect=_fake_open),
                    mock.patch.object(bridge, "_init_controller", side_effect=_spy_init),
                    mock.patch.object(bridge, "_restart_dongle") as restart_mock,
                ):
                    task = asyncio.create_task(bridge.run_forever(max_runtime_sec=4.0))
                    await asyncio.wait_for(conn_ready.wait(), timeout=2.0)
                    await asyncio.sleep(0.35)
                    # Simulate USB unplug: source.terminated + host flush + connection disconnection(0)
                    transports[0].source.terminated.set_result(None)
                    devices[0].host.emit("flush")
                    conn_holder[0].emit("disconnection", 0)

                    await asyncio.wait_for(second_transport_opened.wait(), timeout=2.5)
                    await asyncio.sleep(0.05)
                    bridge.request_stop()
                    await task

                    restart_mock.assert_not_called()
                    self.assertGreaterEqual(len(transports), 2)
                    self.assertGreaterEqual(transports[0].closed, 1)
                    self.assertGreaterEqual(init_calls, 2)
                    self.assertGreaterEqual(devices[1].scan_calls, 1)
                    self.assertEqual(conn_holder[0].disconnect_calls, 0)
                    self.assertTrue(any(st == "error" and "已断开" in err for st, err in statuses))

        asyncio.run(_run())

    def test_unplug_while_scanning_aborts_immediately_and_skips_stop_scanning(self):
        class _FakeHost(self._FakeEmitter):
            async def reset(self) -> None:
                return None

            async def send_command(self, _cmd, check_result: bool = False):
                return SimpleNamespace(return_parameters=SimpleNamespace(bd_addr="6C:1F:F7:91:65:BD/P"))

        class _FakeDevice(self._FakeEmitter):
            def __init__(self, scanning_started: asyncio.Event, idx: int) -> None:
                super().__init__()
                self.host = _FakeHost()
                self.stop_calls = 0
                self._scanning_started = scanning_started
                self._idx = idx

            async def power_on(self) -> None:
                return None

            async def start_scanning(self, active: bool = True) -> None:
                if self._idx == 1:
                    self._scanning_started.set()

            async def stop_scanning(self) -> None:
                self.stop_calls += 1

        class _FakeTransport:
            def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
                self.source = SimpleNamespace(terminated=loop.create_future())
                self.sink = object()
                self.closed = 0

            async def close(self) -> None:
                self.closed += 1

        async def _run():
            loop = asyncio.get_running_loop()
            transports: list[_FakeTransport] = []
            devices: list[_FakeDevice] = []
            scan1_started = asyncio.Event()
            second_opened = asyncio.Event()

            async def _fake_open():
                t = _FakeTransport(loop)
                transports.append(t)
                if len(transports) >= 2:
                    second_opened.set()
                return t

            def _with_hci(*_args):
                dev = _FakeDevice(scan1_started, len(devices) + 1)
                devices.append(dev)
                return dev

            fake_mods = self._make_fake_bumble()
            fake_mods["Device"] = SimpleNamespace(with_hci=_with_hci)

            with tempfile.TemporaryDirectory() as td:
                cfg = MisayConfig(bond_store_path=str(Path(td) / "bonds.json"), usb_moniker="usb:0bda:b851")
                bridge = BleRemoteBridge(config=cfg, audio_bridge=None, input_injector=InputInjector())
                with (
                    mock.patch.multiple("misay.ble_remote", **fake_mods),
                    mock.patch("misay.ble_remote.ensure_libusb_dll"),
                    mock.patch("misay.ble_remote.ensure_controller_firmware", new=mock.AsyncMock(return_value="uploaded")),
                    mock.patch("misay.ble_remote.save_config"),
                    mock.patch.object(bridge, "_open_usb_hci", side_effect=_fake_open),
                    mock.patch.object(bridge, "_restart_dongle") as restart_mock,
                ):
                    task = asyncio.create_task(bridge.run_forever(max_runtime_sec=4.0))
                    await asyncio.wait_for(scan1_started.wait(), timeout=2.0)
                    t0 = time.monotonic()
                    transports[0].source.terminated.set_result(None)
                    await asyncio.wait_for(second_opened.wait(), timeout=2.0)
                    elapsed = time.monotonic() - t0
                    bridge.request_stop()
                    await task

                    self.assertLess(elapsed, 1.5)
                    self.assertEqual(devices[0].stop_calls, 0)
                    self.assertGreaterEqual(transports[0].closed, 1)
                    restart_mock.assert_not_called()

        asyncio.run(_run())

    def test_command_timeout_in_session_breaks_zombie_loop_and_reopens_transport(self):
        class CommandTimeoutError(Exception):
            pass

        class _FakeHost(self._FakeEmitter):
            async def reset(self) -> None:
                return None

            async def send_command(self, _cmd, check_result: bool = False):
                return SimpleNamespace(return_parameters=SimpleNamespace(bd_addr="6C:1F:F7:91:65:BD/P"))

        class _FakeDevice(self._FakeEmitter):
            def __init__(self, idx: int) -> None:
                super().__init__()
                self.host = _FakeHost()
                self.idx = idx
                self.scan_calls = 0

            async def power_on(self) -> None:
                return None

            async def start_scanning(self, active: bool = True) -> None:
                self.scan_calls += 1
                if self.idx == 1:
                    raise CommandTimeoutError()

            async def stop_scanning(self) -> None:
                return None

        class _FakeTransport:
            def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
                self.source = SimpleNamespace(terminated=loop.create_future())
                self.sink = object()
                self.closed = 0

            async def close(self) -> None:
                self.closed += 1

        async def _run():
            loop = asyncio.get_running_loop()
            transports: list[_FakeTransport] = []
            devices: list[_FakeDevice] = []
            second_opened = asyncio.Event()

            async def _fake_open():
                t = _FakeTransport(loop)
                transports.append(t)
                if len(transports) >= 2:
                    second_opened.set()
                return t

            def _with_hci(*_args):
                dev = _FakeDevice(len(devices) + 1)
                devices.append(dev)
                return dev

            fake_mods = self._make_fake_bumble()
            fake_mods["CommandTimeoutError"] = CommandTimeoutError
            fake_mods["Device"] = SimpleNamespace(with_hci=_with_hci)

            with tempfile.TemporaryDirectory() as td:
                cfg = MisayConfig(bond_store_path=str(Path(td) / "bonds.json"), usb_moniker="usb:0bda:b851")
                bridge = BleRemoteBridge(config=cfg, audio_bridge=None, input_injector=InputInjector())
                with (
                    mock.patch.multiple("misay.ble_remote", **fake_mods),
                    mock.patch("misay.ble_remote.ensure_libusb_dll"),
                    mock.patch("misay.ble_remote.ensure_controller_firmware", new=mock.AsyncMock(return_value="uploaded")),
                    mock.patch("misay.ble_remote.save_config"),
                    mock.patch.object(bridge, "_open_usb_hci", side_effect=_fake_open),
                    mock.patch.object(bridge, "_restart_dongle") as restart_mock,
                ):
                    task = asyncio.create_task(bridge.run_forever(max_runtime_sec=4.0))
                    await asyncio.wait_for(second_opened.wait(), timeout=2.0)
                    bridge.request_stop()
                    await task

                    self.assertEqual(devices[0].scan_calls, 1)
                    self.assertGreaterEqual(transports[0].closed, 1)
                    restart_mock.assert_not_called()

        asyncio.run(_run())

    def test_explicit_reconnect_and_clear_bond_reset_transport(self):
        class _FakeHost(self._FakeEmitter):
            async def reset(self) -> None:
                return None

            async def send_command(self, _cmd, check_result: bool = False):
                return SimpleNamespace(return_parameters=SimpleNamespace(bd_addr="6C:1F:F7:91:65:BD/P"))

        class _FakeDevice(self._FakeEmitter):
            def __init__(self, idx: int, on_scan) -> None:
                super().__init__()
                self.host = _FakeHost()
                self.idx = idx
                self._on_scan = on_scan

            async def power_on(self) -> None:
                return None

            async def start_scanning(self, active: bool = True) -> None:
                self._on_scan(self.idx)

            async def stop_scanning(self) -> None:
                return None

        class _FakeTransport:
            def __init__(self, loop: asyncio.AbstractEventLoop) -> None:
                self.source = SimpleNamespace(terminated=loop.create_future())
                self.sink = object()
                self.closed = 0

            async def close(self) -> None:
                self.closed += 1

        async def _run():
            loop = asyncio.get_running_loop()
            transports: list[_FakeTransport] = []
            scan_events = {1: asyncio.Event(), 2: asyncio.Event(), 3: asyncio.Event()}

            async def _fake_open():
                t = _FakeTransport(loop)
                transports.append(t)
                return t

            def _with_hci(*_args):
                idx = len(transports)
                return _FakeDevice(idx, lambda i: scan_events[i].set() if i in scan_events else None)

            fake_mods = self._make_fake_bumble()
            fake_mods["Device"] = SimpleNamespace(with_hci=_with_hci)

            with tempfile.TemporaryDirectory() as td:
                bond_p = Path(td) / "bonds.json"
                bond_p.write_text("{}", encoding="utf-8")
                cfg = MisayConfig(
                    bond_store_path=str(bond_p),
                    target_address="18:BF:1C:EB:89:99",
                    usb_moniker="usb:0bda:b851",
                )
                statuses: list[str] = []
                bridge = BleRemoteBridge(
                    config=cfg,
                    audio_bridge=None,
                    input_injector=InputInjector(),
                    on_state_change=lambda st: statuses.append(st.status),
                )
                with (
                    mock.patch.multiple("misay.ble_remote", **fake_mods),
                    mock.patch("misay.ble_remote.ensure_libusb_dll"),
                    mock.patch("misay.ble_remote.ensure_controller_firmware", new=mock.AsyncMock(return_value="uploaded")),
                    mock.patch("misay.ble_remote.save_config"),
                    mock.patch.object(bridge, "_open_usb_hci", side_effect=_fake_open),
                    mock.patch.object(bridge, "_restart_dongle") as restart_mock,
                ):
                    task = asyncio.create_task(bridge.run_forever(max_runtime_sec=4.0))
                    await asyncio.wait_for(scan_events[1].wait(), timeout=2.0)

                    bridge.request_reconnect(reset_transport=True)
                    await asyncio.wait_for(scan_events[2].wait(), timeout=2.0)

                    bridge.clear_bond_and_reconnect()
                    await asyncio.wait_for(scan_events[3].wait(), timeout=2.0)

                    bridge.request_stop()
                    await task

                    self.assertFalse(bond_p.exists())
                    self.assertEqual(cfg.target_address, "")
                    self.assertGreaterEqual(transports[0].closed, 1)
                    self.assertGreaterEqual(transports[1].closed, 1)
                    self.assertNotIn("error", statuses)
                    restart_mock.assert_not_called()

        asyncio.run(_run())

    def test_open_usb_hci_requires_explicit_takeover_and_classifies_hotplug(self):
        from misay.ble_remote import (
            _DongleDisconnectedError,
            _DongleNeedsTakeoverError,
            _NoWinUsbDongleError,
        )

        async def _run():
            # 0. Empty config (e.g. after restore) MUST NEVER auto-select an existing WinUSB dongle
            unconfigured_cfg = MisayConfig(usb_moniker="", dongle_instance_id="")
            unconfigured_bridge = BleRemoteBridge(
                config=unconfigured_cfg, audio_bridge=None, input_injector=InputInjector()
            )
            open_never = mock.AsyncMock()
            save_never = mock.Mock()
            with (
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch("misay.ble_remote.open_transport", new=open_never),
                mock.patch("misay.ble_remote.save_config", new=save_never),
                mock.patch(
                    "misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles",
                    return_value=[
                        {
                            "vid": "0bda",
                            "pid": "b851",
                            "moniker": "usb:0bda:b851",
                            "instance_id": r"USB\VID_0BDA&PID_B851&MI_00\EXTERNAL_WINUSB",
                            "is_winusb": True,
                        }
                    ],
                ),
            ):
                with self.assertRaises(_NoWinUsbDongleError):
                    await unconfigured_bridge._open_usb_hci()
                open_never.assert_not_called()
                save_never.assert_not_called()
                self.assertEqual(unconfigured_cfg.usb_moniker, "")
                self.assertEqual(unconfigured_cfg.dongle_instance_id, "")

            cfg = MisayConfig(
                usb_moniker="usb:0bda:b851",
                dongle_instance_id=r"USB\VID_0BDA&PID_B851&MI_00\OLD_PORT",
            )
            bridge = BleRemoteBridge(config=cfg, audio_bridge=None, input_injector=InputInjector())

            # 1. Unrelated built-in Intel BT present while configured 0bda:b851 is absent
            with (
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch("misay.ble_remote.open_transport", new=mock.AsyncMock(side_effect=RuntimeError("not found"))),
                mock.patch(
                    "misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles",
                    return_value=[
                        {
                            "vid": "8087",
                            "pid": "0032",
                            "moniker": "usb:8087:0032",
                            "instance_id": r"USB\VID_8087&PID_0032\BUILTIN",
                            "is_winusb": False,
                        }
                    ],
                ),
            ):
                with self.assertRaises(_DongleDisconnectedError):
                    await bridge._open_usb_hci()

            # 2. Matching 0bda:b851 returned on OEM driver (e.g. moved to a new USB port)
            with (
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch("misay.ble_remote.open_transport", new=mock.AsyncMock(side_effect=RuntimeError("not found"))),
                mock.patch(
                    "misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles",
                    return_value=[
                        {
                            "vid": "0bda",
                            "pid": "b851",
                            "moniker": "usb:0bda:b851",
                            "instance_id": r"USB\VID_0BDA&PID_B851&MI_00\NEW_OEM_PORT",
                            "is_winusb": False,
                        }
                    ],
                ),
            ):
                with self.assertRaises(_DongleNeedsTakeoverError):
                    await bridge._open_usb_hci()

            # 3. Matching 0bda:b851 present with WinUSB on a different instance_id (new USB port)
            #    MUST require explicit re-takeover and MUST NOT mutate config
            save_mock = mock.Mock()
            with (
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch("misay.ble_remote.open_transport", new=mock.AsyncMock(side_effect=RuntimeError("not found"))),
                mock.patch("misay.ble_remote.save_config", new=save_mock),
                mock.patch(
                    "misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles",
                    return_value=[
                        {
                            "vid": "0bda",
                            "pid": "b851",
                            "moniker": "usb:0bda:b851",
                            "instance_id": r"USB\VID_0BDA&PID_B851&MI_00\NEW_WINUSB_PORT",
                            "is_winusb": True,
                        }
                    ],
                ),
            ):
                with self.assertRaises(_DongleNeedsTakeoverError):
                    await bridge._open_usb_hci()
                self.assertEqual(cfg.dongle_instance_id, r"USB\VID_0BDA&PID_B851&MI_00\OLD_PORT")
                save_mock.assert_not_called()

            # 4. Matching 0bda:b851 present with WinUSB on the SAME instance_id -> retries once and succeeds
            fake_tr = object()
            open_mock = mock.AsyncMock(side_effect=[RuntimeError("settling"), RuntimeError("settling!"), fake_tr])
            save_same = mock.Mock()
            with (
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch("misay.ble_remote.open_transport", new=open_mock),
                mock.patch("misay.ble_remote.save_config", new=save_same),
                mock.patch(
                    "misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles",
                    return_value=[
                        {
                            "vid": "0bda",
                            "pid": "b851",
                            "moniker": "usb:0bda:b851",
                            "instance_id": r"USB\VID_0BDA&PID_B851&MI_00\OLD_PORT",
                            "is_winusb": True,
                        }
                    ],
                ),
            ):
                res = await bridge._open_usb_hci()
                self.assertIs(res, fake_tr)
                self.assertEqual(cfg.dongle_instance_id, r"USB\VID_0BDA&PID_B851&MI_00\OLD_PORT")
                save_same.assert_not_called()

            # 5. Unrelated WinUSB dongle (different VID:PID) present while 0bda:b851 is absent
            #    MUST NOT steal the other dongle
            with (
                mock.patch("misay.ble_remote.ensure_libusb_dll"),
                mock.patch("misay.ble_remote.open_transport", new=mock.AsyncMock(side_effect=RuntimeError("not found"))),
                mock.patch(
                    "misay.ble_remote.winusb_manager.list_bluetooth_usb_dongles",
                    return_value=[
                        {
                            "vid": "0bda",
                            "pid": "8771",
                            "moniker": "usb:0bda:8771",
                            "instance_id": r"USB\VID_0BDA&PID_8771\OTHER_WINUSB",
                            "is_winusb": True,
                        }
                    ],
                ),
            ):
                with self.assertRaises(_DongleDisconnectedError):
                    await bridge._open_usb_hci()

        asyncio.run(_run())

    def test_close_transport_safely_timeout_and_fallback_cleanup(self):
        async def _run():
            bridge = BleRemoteBridge(config=MisayConfig(), audio_bridge=None, input_injector=InputInjector())

            # 1. Timeout must NOT close device/context while event_thread may still run
            dev_timeout = mock.Mock()
            ctx_timeout = mock.Mock()

            async def _hang():
                await asyncio.sleep(5.0)

            hung_tr = SimpleNamespace(
                close=_hang,
                event_thread=SimpleNamespace(is_alive=lambda: True),
                device=dev_timeout,
                context=ctx_timeout,
            )
            await bridge._close_transport_safely(hung_tr, timeout=0.05)
            dev_timeout.close.assert_not_called()
            ctx_timeout.close.assert_not_called()

            # 2. Exception after event_thread stopped -> closes device & context
            dev_dead = mock.Mock()
            ctx_dead = mock.Mock()

            async def _fail_release():
                raise RuntimeError("USBErrorNoDevice")

            dead_tr = SimpleNamespace(
                close=_fail_release,
                event_thread=SimpleNamespace(is_alive=lambda: False),
                device=dev_dead,
                context=ctx_dead,
            )
            await bridge._close_transport_safely(dead_tr, timeout=0.5)
            dev_dead.close.assert_called_once()
            ctx_dead.close.assert_called_once()

            # 3. Exception while event_thread is still alive -> does NOT close native handles
            dev_alive = mock.Mock()
            ctx_alive = mock.Mock()
            alive_tr = SimpleNamespace(
                close=_fail_release,
                event_thread=SimpleNamespace(is_alive=lambda: True),
                device=dev_alive,
                context=ctx_alive,
            )
            await bridge._close_transport_safely(alive_tr, timeout=0.5)
            dev_alive.close.assert_not_called()
            ctx_alive.close.assert_not_called()

        asyncio.run(_run())

    def test_ensure_controller_firmware_propagates_timeout_and_cold_boot_failure(self):
        import logging
        from misay.rtk_v2_firmware import ensure_controller_firmware

        def _make_host(lmp_sub: int):
            async def _send(_cmd, check_result: bool = False):
                return SimpleNamespace(
                    return_parameters=SimpleNamespace(
                        hci_version=12,
                        hci_subversion=0x0001,
                        lmp_version=12,
                        lmp_subversion=lmp_sub,
                        company_identifier=0x005D,
                    )
                )

            return SimpleNamespace(send_command=_send)

        class _FakeProvider:
            def __init__(self, exc: Exception) -> None:
                self.name = "fake_fw"
                self.source = "test"
                self._exc = exc

            def matches(self, _info) -> bool:
                return True

            async def ensure_loaded(self, _host, _info, _ctx) -> str:
                raise self._exc

        fake_bumble = SimpleNamespace(
            hci=SimpleNamespace(HCI_Read_Local_Version_Information_Command=lambda: object())
        )
        logger = logging.getLogger("misay.test.fw")

        async def _run():
            with mock.patch.dict("sys.modules", {"bumble": fake_bumble}):
                # TimeoutError must propagate even for non-0x8851
                with mock.patch(
                    "misay.plugins.loader.load_firmware_providers",
                    return_value=[_FakeProvider(TimeoutError("hci timeout"))],
                ):
                    with self.assertRaises(TimeoutError):
                        await ensure_controller_firmware(_make_host(0x2405), "", logger)

                # Cold-boot 0x8851 failure must propagate instead of returning already_loaded
                with mock.patch(
                    "misay.plugins.loader.load_firmware_providers",
                    return_value=[_FakeProvider(FileNotFoundError("fw missing"))],
                ):
                    with self.assertRaises(FileNotFoundError):
                        await ensure_controller_firmware(_make_host(0x8851), "", logger)

                # Non-timeout error for warm/non-0x8851 controller still falls back
                with mock.patch(
                    "misay.plugins.loader.load_firmware_providers",
                    return_value=[_FakeProvider(RuntimeError("non-fatal"))],
                ):
                    res = await ensure_controller_firmware(_make_host(0x2405), "", logger)
                    self.assertEqual(res, "already_loaded")

        asyncio.run(_run())


if __name__ == "__main__":
    unittest.main()
