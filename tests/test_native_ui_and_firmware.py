"""Offline tests for native WebView2 UI launcher, icon assets, runtime firmware acquisition, and clean packaging."""

from __future__ import annotations

import base64
import http.server
import json
import struct
import sys
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from misay.config import MisayConfig, save_config
from misay.icon_assets import ICON_VERSION, draw_icon, draw_tray_icon, save_ico
from misay.input_injector import InputInjector
from misay.paths import get_icon_path
from misay.rtk_v2_firmware import (
    RTL_EPATCH_SIGNATURE_V2,
    RTL_EXTENSION_SIG,
    download_rtk_firmware_from_upstream,
    ensure_rtk_firmware_files,
    get_firmware_cache_status,
    save_rtk_firmware_bytes,
    validate_rtk_firmware_bytes,
)
from misay.ui_window import (
    build_ui_launch_command,
    is_allowed_ui_url,
    run_ui_window,
)
from misay.web_server import ControlPanelServer, open_app_window


def _make_fake_rtbtcore_v2(size: int = 2048) -> bytes:
    body_len = max(20, size - 7)
    hdr = struct.pack("<8s8sI", RTL_EPATCH_SIGNATURE_V2, b"\x00" * 8, 0)
    pad = b"\xAA" * (body_len - len(hdr))
    return hdr + pad + b"\x00\x00\x00" + RTL_EXTENSION_SIG


def _make_fake_realtech_fw(size: int = 2048) -> bytes:
    return b"Realtech" + b"\x55" * (size - 8)


def _make_fake_rtk_cfg() -> bytes:
    return b"\x55\xab\x23\x87\x00\x00"


class TestIconAssets(unittest.TestCase):
    def test_save_ico_writes_valid_header(self):
        with tempfile.TemporaryDirectory() as td:
            out = Path(td) / "sub" / "misay.ico"
            saved = save_ico(out)
            self.assertEqual(saved, out)
            raw = out.read_bytes()
            self.assertGreater(len(raw), 1000)
            self.assertEqual(raw[:4], b"\x00\x00\x01\x00")

    def test_get_icon_path_auto_generates_when_missing(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            with (
                mock.patch("misay.paths.resource_path", return_value=data_dir / "missing.ico"),
                mock.patch("misay.paths.get_data_dir", return_value=data_dir),
            ):
                ico = get_icon_path()
                self.assertIsNotNone(ico)
                self.assertTrue(ico.exists())
                self.assertEqual(ico.read_bytes()[:4], b"\x00\x00\x01\x00")
                stamp = data_dir / ".misay.ico.version"
                self.assertTrue(stamp.exists())
                self.assertEqual(stamp.read_text(encoding="utf-8").strip(), ICON_VERSION)

    def test_get_icon_path_regenerates_stale_cached_icon(self):
        with tempfile.TemporaryDirectory() as td:
            data_dir = Path(td)
            cached = data_dir / "misay.ico"
            stamp = data_dir / ".misay.ico.version"
            stale_bytes = b"\x00\x00\x01\x00stale-old-icon"
            for old_stamp in (None, "1"):
                cached.write_bytes(stale_bytes)
                if old_stamp is None:
                    stamp.unlink(missing_ok=True)
                else:
                    stamp.write_text(old_stamp, encoding="utf-8")
                with (
                    mock.patch("misay.paths.resource_path", return_value=data_dir / "missing.ico"),
                    mock.patch("misay.paths.get_data_dir", return_value=data_dir),
                ):
                    ico = get_icon_path()
                self.assertEqual(ico, cached)
                new_bytes = cached.read_bytes()
                self.assertNotEqual(new_bytes, stale_bytes)
                self.assertGreater(len(new_bytes), 1000)
                self.assertEqual(new_bytes[:4], b"\x00\x00\x01\x00")
                self.assertEqual(stamp.read_text(encoding="utf-8").strip(), ICON_VERSION)

    def test_draw_icon_uses_graphite_and_signal_palette(self):
        img = draw_icon(256).convert("RGBA")
        self.assertEqual(img.size, (256, 256))
        pixels = list(img.get_flattened_data() if hasattr(img, "get_flattened_data") else img.getdata())
        has_graphite = any(a > 240 and 20 <= r <= 48 and 20 <= g <= 48 and 22 <= b <= 52 for r, g, b, a in pixels)
        has_signal_orange = any(a > 240 and r > 220 and 70 <= g <= 150 and b < 60 for r, g, b, a in pixels)
        has_legacy_teal = any(a > 200 and abs(r - 15) <= 6 and abs(g - 118) <= 6 and abs(b - 110) <= 6 for r, g, b, a in pixels)
        self.assertTrue(has_graphite, "Expected dark graphite pixels in draw_icon()")
        self.assertTrue(has_signal_orange, "Expected Signal Orange pixels in draw_icon()")
        self.assertFalse(has_legacy_teal, "Legacy teal #0f766e pixels should not appear in draw_icon()")

    def test_draw_tray_icon_all_states(self):
        for status in ("connected", "recording", "always_on", "connecting", "paused", "error", "scanning"):
            img = draw_tray_icon(status, size=64)
            self.assertEqual(img.mode, "RGBA")
            self.assertEqual(img.size, (64, 64))

    def test_logo_svgs_and_readme_reference(self):
        docs_logo = ROOT / "docs" / "logo.svg"
        web_favicon = ROOT / "misay" / "web_ui" / "favicon.svg"
        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        self.assertTrue(docs_logo.is_file())
        self.assertTrue(web_favicon.is_file())
        self.assertEqual(docs_logo.read_text(encoding="utf-8"), web_favicon.read_text(encoding="utf-8"))
        self.assertIn("docs/logo.svg", readme)


class TestUiWindow(unittest.TestCase):
    def test_is_allowed_ui_url_matrix(self):
        self.assertTrue(is_allowed_ui_url("http://127.0.0.1:51234/?token=abc"))
        self.assertTrue(is_allowed_ui_url("http://localhost:8080/"))
        self.assertFalse(is_allowed_ui_url("https://127.0.0.1:8080/"))
        self.assertFalse(is_allowed_ui_url("http://example.com:8080/"))
        self.assertFalse(is_allowed_ui_url("file:///C:/Windows/System32/calc.exe"))
        self.assertFalse(is_allowed_ui_url("http://127.0.0.1/no-port"))
        self.assertFalse(is_allowed_ui_url("javascript:alert(1)"))

    def test_build_ui_launch_command_frozen_and_source(self):
        url = "http://127.0.0.1:12345/?token=xyz"
        with mock.patch("misay.ui_window.is_frozen", return_value=True):
            self.assertEqual(build_ui_launch_command(url), [sys.executable, "--ui", url])
        with mock.patch("misay.ui_window.is_frozen", return_value=False):
            self.assertEqual(build_ui_launch_command(url), [sys.executable, "-m", "misay", "--ui", url])

    def test_open_app_window_focus_launch_and_fallback(self):
        url = "http://127.0.0.1:12345/?token=xyz"
        with (
            mock.patch("misay.web_server.sys.platform", "win32"),
            mock.patch("misay.ui_window.focus_existing_ui_window", return_value=True),
            mock.patch("misay.ui_window.launch_ui_subprocess") as mock_launch,
            mock.patch("misay.ui_window.open_browser_app_window") as mock_fb,
        ):
            open_app_window(url)
            mock_launch.assert_not_called()
            mock_fb.assert_not_called()

        with (
            mock.patch("misay.web_server.sys.platform", "win32"),
            mock.patch("misay.ui_window.focus_existing_ui_window", return_value=False),
            mock.patch("misay.ui_window.can_use_native_ui", return_value=True),
            mock.patch("misay.ui_window.launch_ui_subprocess", return_value=True) as mock_launch,
            mock.patch("misay.ui_window.open_browser_app_window") as mock_fb,
        ):
            open_app_window(url)
            mock_launch.assert_called_once()
            mock_fb.assert_not_called()

        with (
            mock.patch("misay.web_server.sys.platform", "win32"),
            mock.patch("misay.ui_window.focus_existing_ui_window", return_value=False),
            mock.patch("misay.ui_window.can_use_native_ui", return_value=False),
            mock.patch("misay.ui_window.open_browser_app_window") as mock_fb,
        ):
            open_app_window(url)
            mock_fb.assert_called_once()

    def test_run_ui_window_rejects_bad_url_and_falls_back_on_webview_error(self):
        self.assertEqual(run_ui_window("https://evil.example/"), 2)

        with tempfile.TemporaryDirectory() as td:
            with (
                mock.patch("misay.ui_window.get_data_dir", return_value=Path(td)),
                mock.patch("misay.ui_window.focus_existing_ui_window", return_value=False),
                mock.patch("misay.ui_window.open_browser_app_window") as mock_fb,
                mock.patch.dict(sys.modules, {"webview": None}),
            ):
                rc = run_ui_window("http://127.0.0.1:43210/?token=t")
                self.assertEqual(rc, 0)
                mock_fb.assert_called_once()


class TestRuntimeFirmwareAcquisition(unittest.TestCase):
    def test_validate_rtk_firmware_bytes(self):
        self.assertTrue(validate_rtk_firmware_bytes("rtl8851bu_fw.bin", _make_fake_rtbtcore_v2())[0])
        self.assertTrue(validate_rtk_firmware_bytes("rtl8761bu_fw.bin", _make_fake_realtech_fw())[0])
        self.assertTrue(validate_rtk_firmware_bytes("rtl8761bu_config.bin", _make_fake_rtk_cfg())[0])
        self.assertFalse(validate_rtk_firmware_bytes("rtl8851bu_fw.bin", b"<html>404</html>")[0])
        self.assertFalse(validate_rtk_firmware_bytes("rtl8851bu_fw.bin", RTL_EPATCH_SIGNATURE_V2 + b"\x00" * 1500)[0])
        self.assertFalse(validate_rtk_firmware_bytes("rtl8761bu_config.bin", b"\x00\x01\x02\x03\x04\x05")[0])
        self.assertFalse(validate_rtk_firmware_bytes("rtl8851bu_fw.bin", b"")[0])

    def test_save_rtk_firmware_bytes_alias_and_path_traversal_guard(self):
        with tempfile.TemporaryDirectory() as td:
            cache = Path(td)
            saved = save_rtk_firmware_bytes("rtl8851bu_fw.bin", _make_fake_rtbtcore_v2(), cache)
            self.assertIn("rtl8851bu_fw.bin", saved)
            self.assertIn("rtl8851b_bt_fw_rom_patch.dat", saved)
            self.assertTrue((cache / "rtl8851b_bt_fw_rom_patch.dat").is_file())

            for bad in ("../evil.bin", r"sub\rtl8851bu_fw.bin", "note.txt", ""):
                with self.assertRaises(ValueError):
                    save_rtk_firmware_bytes(bad, _make_fake_rtbtcore_v2(), cache)

    def test_download_fallback_mirror_with_loopback_server(self):
        fw_bytes = _make_fake_rtbtcore_v2()

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                return

            def do_GET(self):
                if self.path.startswith("/fail/"):
                    self.send_response(500)
                    self.end_headers()
                    return
                if self.path == "/ok/rtl8851bu_fw.bin":
                    self.send_response(200)
                    self.send_header("Content-Length", str(len(fw_bytes)))
                    self.end_headers()
                    self.wfile.write(fw_bytes)
                    return
                self.send_response(404)
                self.end_headers()

        srv = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        t = threading.Thread(target=srv.serve_forever, daemon=True)
        t.start()
        try:
            port = srv.server_address[1]
            with tempfile.TemporaryDirectory() as td:
                cache = Path(td)
                templates = (
                    f"http://127.0.0.1:{port}/fail/{{filename}}",
                    f"http://127.0.0.1:{port}/ok/{{filename}}",
                )
                out = download_rtk_firmware_from_upstream(
                    "rtl8851bu_fw.bin", cache, url_templates=templates, timeout=5.0
                )
                self.assertIsNotNone(out)
                self.assertEqual(out.read_bytes(), fw_bytes)
                self.assertTrue((cache / "rtl8851b_bt_fw_rom_patch.dat").is_file())
        finally:
            srv.shutdown()
            srv.server_close()

    def test_ensure_rtk_firmware_files_priority_cache_driverstore_download(self):
        fw_bytes = _make_fake_rtbtcore_v2()
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cache = root / "cache"
            cache.mkdir()

            # 1. Cache hit (no DriverStore, no download)
            save_rtk_firmware_bytes("rtl8851bu_fw.bin", fw_bytes, cache)
            r_cache = ensure_rtk_firmware_files(cache, vid="0BDA", pid="B851", allow_download=False)
            self.assertTrue(r_cache["ok"])
            self.assertEqual(r_cache["source"], "cache")

            # 2. DriverStore hit when cache is empty
            cache2 = root / "cache2"
            with mock.patch(
                "misay.rtk_v2_firmware.harvest_driverstore_rtk_firmwares",
                side_effect=lambda d: save_rtk_firmware_bytes("rtl8851bu_fw.bin", fw_bytes, d),
            ):
                r_ds = ensure_rtk_firmware_files(cache2, vid="0BDA", pid="B851", allow_download=False)
            self.assertTrue(r_ds["ok"])
            self.assertEqual(r_ds["source"], "driverstore")

            # 3. Online download fallback when cache and DriverStore are empty
            cache3 = root / "cache3"
            with (
                mock.patch("misay.rtk_v2_firmware.harvest_driverstore_rtk_firmwares", return_value=[]),
                mock.patch(
                    "misay.rtk_v2_firmware.download_rtk_firmware_from_upstream",
                    side_effect=lambda name, d, **_kw: (
                        save_rtk_firmware_bytes(name, fw_bytes, d) and (d / name)
                    ),
                ),
            ):
                r_dl = ensure_rtk_firmware_files(cache3, vid="0BDA", pid="B851", allow_download=True)
            self.assertTrue(r_dl["ok"])
            self.assertEqual(r_dl["source"], "download")
            self.assertTrue(get_firmware_cache_status(cache3)["has_rtl8851b"])


class TestFirmwareWebEndpoints(unittest.TestCase):
    def test_state_and_firmware_import_and_fetch(self):
        with tempfile.TemporaryDirectory() as td:
            root = Path(td)
            cfg_path = root / "config.json"
            fw_cache = root / "fw_cache"
            fw_cache.mkdir()
            cfg = MisayConfig(bond_store_path=str(root / "bonds.json"))
            fake_ble = SimpleNamespace(
                state=SimpleNamespace(
                    status="scanning",
                    battery_pct=None,
                    last_error="",
                    frames_total=0,
                    drops_total=0,
                    device_name="",
                ),
                request_reconnect=lambda: None,
                clear_bond_and_reconnect=lambda: None,
                apply_mic_mode=lambda: None,
            )
            srv = ControlPanelServer(
                config=cfg,
                audio_bridge=None,
                ble_bridge=fake_ble,
                input_injector=InputInjector(),
                get_autostart=lambda: False,
                set_autostart=lambda v: v,
            )
            import misay.web_server as ws_mod

            orig_save = ws_mod.save_config
            ws_mod.save_config = lambda c: save_config(c, cfg_path)
            with (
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
                mock.patch("misay.web_server.get_firmware_cache_dir", return_value=fw_cache),
                mock.patch(
                    "misay.web_server.get_firmware_cache_status",
                    side_effect=lambda d=None: get_firmware_cache_status(d or fw_cache),
                ),
                mock.patch(
                    "misay.web_server.ensure_rtk_firmware_files",
                    return_value={"ok": True, "source": "cache", "fw_path": str(fw_cache / "rtl8851bu_fw.bin"), "files": [], "error": ""},
                ),
            ):
                srv.start()
                try:
                    base = f"http://127.0.0.1:{srv.port}"

                    # 401 without token
                    req_unauth = urllib.request.Request(
                        f"{base}/api/setup/firmware-import",
                        data=b"{}",
                        headers={"Content-Type": "application/json"},
                        method="POST",
                    )
                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        urllib.request.urlopen(req_unauth, timeout=3)
                    self.assertEqual(ctx.exception.code, 401)

                    def call(path, method="GET", payload=None):
                        headers = {"X-Misay-Token": srv.token}
                        data = None
                        if payload is not None:
                            data = json.dumps(payload).encode("utf-8")
                            headers["Content-Type"] = "application/json"
                        req = urllib.request.Request(f"{base}{path}", data=data, headers=headers, method=method)
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return resp.status, json.loads(resp.read().decode("utf-8"))

                    code, state = call("/api/state")
                    self.assertEqual(code, 200)
                    self.assertIn("firmware", state)
                    self.assertFalse(state["firmware"]["has_rtl8851b"])

                    # Favicons are served without stale HTTP caching
                    with urllib.request.urlopen(f"{base}/favicon.svg", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn("image/svg+xml", resp.headers.get("Content-Type", ""))
                        self.assertEqual(resp.headers.get("Cache-Control", ""), "no-store")
                        svg_body = resp.read().decode("utf-8")
                        self.assertIn("#FF6A13", svg_body)

                    with urllib.request.urlopen(f"{base}/favicon.ico", timeout=5) as resp:
                        self.assertEqual(resp.status, 200)
                        self.assertIn("image/x-icon", resp.headers.get("Content-Type", ""))
                        self.assertEqual(resp.headers.get("Cache-Control", ""), "no-store")
                        self.assertEqual(resp.read()[:4], b"\x00\x00\x01\x00")

                    # Invalid payload -> 400
                    with self.assertRaises(urllib.error.HTTPError) as ctx_bad:
                        call(
                            "/api/setup/firmware-import",
                            "POST",
                            {"filename": "rtl8851bu_fw.bin", "content_b64": base64.b64encode(b"junk").decode("ascii")},
                        )
                    self.assertEqual(ctx_bad.exception.code, 400)

                    # Valid RTBTCore v2 import -> 200 and updates config.firmware_path
                    good_b64 = base64.b64encode(_make_fake_rtbtcore_v2()).decode("ascii")
                    code_ok, res_ok = call(
                        "/api/setup/firmware-import",
                        "POST",
                        {"filename": "rtl8851bu_fw.bin", "content_b64": good_b64},
                    )
                    self.assertEqual(code_ok, 200)
                    self.assertTrue(res_ok["ok"])
                    self.assertTrue(res_ok["firmware"]["has_rtl8851b"])
                    self.assertTrue(Path(cfg.firmware_path).exists())

                    # Async fetch returns 202
                    code_fetch, res_fetch = call("/api/setup/firmware-fetch", "POST", {})
                    self.assertEqual(code_fetch, 202)
                    self.assertTrue(res_fetch["started"])
                finally:
                    srv.stop()
                    ws_mod.save_config = orig_save


class TestCleanPackaging(unittest.TestCase):
    def test_misay_spec_excludes_proprietary_blobs_and_bundles_webview(self):
        spec_text = (ROOT / "packaging" / "misay.spec").read_text(encoding="utf-8")
        self.assertNotIn("VBCABLE_Driver_Pack45.zip", spec_text)
        self.assertNotIn("rtl8851b_bt_fw_rom_patch.dat", spec_text)
        self.assertIn('"webview"', spec_text)
        self.assertIn('"pythonnet"', spec_text)
        self.assertIn('"clr_loader"', spec_text)
        self.assertIn('"misay.ui_window"', spec_text)
        self.assertIn('"misay.icon_assets"', spec_text)

    def test_verify_clean_dist_blocks_dat_and_vbcable_zip(self):
        sys.path.insert(0, str(ROOT / "packaging"))
        import build_windows

        with tempfile.TemporaryDirectory() as td:
            dist_dir = Path(td) / "Misay"
            dist_dir.mkdir()
            (dist_dir / "Misay.exe").write_bytes(b"MZ")
            build_windows.verify_clean_dist(dist_dir, check_webview_bins=False)

            bad_dat = dist_dir / "rtl8851b_bt_fw_rom_patch.dat"
            bad_dat.write_bytes(b"x")
            with self.assertRaises(RuntimeError):
                build_windows.verify_clean_dist(dist_dir, check_webview_bins=False)
            bad_dat.unlink()

            bad_zip = dist_dir / "VBCABLE_Driver_Pack45.zip"
            bad_zip.write_bytes(b"PK")
            with self.assertRaises(RuntimeError):
                build_windows.verify_clean_dist(dist_dir, check_webview_bins=False)


if __name__ == "__main__":
    unittest.main()
