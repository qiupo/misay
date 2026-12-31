"""Localhost HTTP + SSE control panel server for Misay (127.0.0.1 ephemeral port)."""

from __future__ import annotations

import base64
import json
import logging
import mimetypes
import os
import queue
import secrets
import sys
import threading
import time
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from misay import REPO_URL, __version__, audio_policy, ui_window, vbcable_manager, winusb_manager
from misay.acoustic_gestures import (
    ACOUSTIC_GESTURE_META,
    GESTURE_IDS,
    AcousticGestureEngine,
    LocalMicGestureTester,
)
from misay.air_mouse import (
    AIR_MOUSE_LAYERS,
    AIR_MOUSE_LAYER_META,
    SemanticAirMouseController,
)
from misay.air_mouse_overlay import create_air_mouse_overlay
from misay.config import (
    DEFAULT_BUTTON_MAPPINGS,
    MIC_MODES,
    VALID_PREFERRED_REMOTE_MODELS,
    VOICE_PRESETS,
    MisayConfig,
    get_platform_voice_presets,
    sanitize_acoustic_gestures,
    sanitize_air_mouse,
    sanitize_doppler_radar,
    sanitize_focus_rules,
    save_config,
)
from misay.doppler_radar import (
    DOPPLER_GESTURE_IDS,
    DOPPLER_GESTURE_META,
    DopplerRadarEngine,
    DopplerRadarRunner,
    list_doppler_audio_devices,
)
from misay.input_injector import describe_button_mappings_behavior
from misay.paths import (
    get_config_path,
    get_data_dir,
    get_firmware_cache_dir,
    get_icon_path,
    get_log_path,
    get_runtime_path,
    get_user_plugins_dir,
    read_log_tail,
    resource_path,
)
from misay.plugins.loader import describe_plugins, list_builtin_remote_catalog
from misay.rtk_v2_firmware import (
    MAX_FIRMWARE_BYTES,
    ensure_rtk_firmware_files,
    find_cached_rtl8851b_firmware,
    get_firmware_cache_status,
    save_rtk_firmware_bytes,
)


_MAX_JSON_BYTES = 4 * 1024 * 1024
_MAX_VBCABLE_IMPORT_JSON_BYTES = 25 * 1024 * 1024


class _PayloadTooLargeError(Exception):
    """Raised when an incoming HTTP JSON request exceeds _MAX_JSON_BYTES."""


def focus_existing_instance(timeout: float = 1.5) -> bool:
    """Ask a running Misay backend to focus (or open once) its single control panel window."""
    rp = get_runtime_path()
    if not rp.exists():
        return False
    try:
        info = json.loads(rp.read_text(encoding="utf-8"))
        port = int(info.get("port", 0))
        token = str(info.get("token", ""))
        if not port or not token:
            return False
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/actions/focus-ui",
            data=b"{}",
            headers={"X-Misay-Token": token, "Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return resp.status == 200
    except Exception:
        return False


def ping_existing_instance(timeout: float = 0.8) -> Optional[str]:
    """Return the running instance's control panel URL if alive, else None."""
    rp = get_runtime_path()
    if not rp.exists():
        return None
    try:
        info = json.loads(rp.read_text(encoding="utf-8"))
        port = int(info.get("port", 0))
        token = str(info.get("token", ""))
        url = str(info.get("url", ""))
        if not port or not token or not url:
            return None
        req = urllib.request.Request(
            f"http://127.0.0.1:{port}/api/ping",
            headers={"X-Misay-Token": token},
        )
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            if resp.status == 200:
                return url
    except Exception:
        return None
    return None


def open_app_window(url: str, logger: Optional[logging.Logger] = None) -> None:
    """Open URL in the single native control panel window, falling back cleanly if unavailable."""
    log = logger or logging.getLogger("misay.web")
    if sys.platform in ("win32", "darwin"):
        if ui_window.focus_existing_ui_window():
            log.info("Focused existing native control panel window")
            return
        if ui_window.can_use_native_ui() and ui_window.launch_ui_subprocess(url, logger=log):
            return
        if ui_window.focus_existing_ui_window():
            return
    ui_window.open_browser_app_window(url, logger=log)


class ControlPanelServer:
    """Thread-safe local HTTP + Server-Sent Events backend for the Misay Web UI."""

    def __init__(
        self,
        config: MisayConfig,
        audio_bridge,
        ble_bridge,
        input_injector,
        get_autostart: Callable[[], bool],
        set_autostart: Callable[[bool], bool],
        on_config_changed: Optional[Callable[[], None]] = None,
        on_audio_bridge_updated: Optional[Callable[[Any], None]] = None,
        acoustic_engine: Optional[AcousticGestureEngine] = None,
        air_mouse: Optional[SemanticAirMouseController] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.config = config
        self.audio_bridge = audio_bridge
        self.ble_bridge = ble_bridge
        self.input_injector = input_injector
        self._get_autostart = get_autostart
        self._set_autostart = set_autostart
        self._on_config_changed = on_config_changed
        self._on_audio_bridge_updated = on_audio_bridge_updated
        self.logger = logger or logging.getLogger("misay.web")
        self._owns_acoustic_engine = acoustic_engine is None
        self.acoustic_engine: AcousticGestureEngine = (
            acoustic_engine
            if acoustic_engine is not None
            else AcousticGestureEngine(
                config=config.acoustic_gestures,
                input_injector=input_injector,
                logger=self.logger,
            )
        )
        self.acoustic_engine.on_event = lambda ev: self.broadcast("acoustic_gesture", ev)
        self.acoustic_engine.on_telemetry = self._broadcast_acoustic_telemetry
        self.local_mic_tester = LocalMicGestureTester(
            self.acoustic_engine,
            logger=self.logger,
            on_stopped=self.broadcast_state,
        )
        self.doppler_engine = DopplerRadarEngine(
            config=getattr(config, "doppler_radar", None),
            input_injector=input_injector,
            on_event=lambda ev: self.broadcast("doppler_gesture", ev),
            on_telemetry=self._broadcast_doppler_telemetry,
            logger=self.logger,
        )
        self.doppler_runner = DopplerRadarRunner(
            self.doppler_engine,
            logger=self.logger,
            on_stopped=self.broadcast_state,
        )
        self._owns_air_mouse = air_mouse is None
        if air_mouse is not None:
            self.air_mouse: SemanticAirMouseController = air_mouse
        else:
            existing_am = getattr(input_injector, "_air_mouse", None)
            if existing_am is not None:
                self.air_mouse = existing_am
                self._owns_air_mouse = False
            else:
                self.air_mouse = SemanticAirMouseController(
                    config=getattr(config, "air_mouse", None),
                    focus_helper=getattr(input_injector, "_focus_helper", None),
                    mouse_driver=input_injector,
                    overlay=create_air_mouse_overlay(logger=self.logger, force_noop=True),
                    logger=self.logger,
                )
                if hasattr(input_injector, "set_air_mouse"):
                    input_injector.set_air_mouse(self.air_mouse)
        if self.air_mouse.on_state_change is None:
            self.air_mouse.on_state_change = lambda _st: self.broadcast_state()

        self.token = secrets.token_urlsafe(16)
        self._ui_dir = resource_path("misay", "web_ui")
        self._sse_lock = threading.Lock()
        self._sse_clients: List[queue.Queue] = []
        self._setup_busy = threading.Lock()
        self._stop_evt = threading.Event()
        self._vu_thread: Optional[threading.Thread] = None

        self._cached_vbcable: Optional[Dict[str, Any]] = None
        self._cached_dongles: Optional[List[Dict[str, Any]]] = None
        self._cached_environment: Optional[Dict[str, Any]] = None
        self._cached_doppler_devices: Optional[Dict[str, Any]] = None

        handler_cls = self._make_handler()
        self._server = ThreadingHTTPServer(("127.0.0.1", 0), handler_cls)
        self._server.daemon_threads = True
        self.port = int(self._server.server_address[1])
        self.url = f"http://127.0.0.1:{self.port}/?token={self.token}"
        self._thread: Optional[threading.Thread] = None

    def start(self) -> None:
        self._write_runtime_info()
        self._thread = threading.Thread(target=self._server.serve_forever, name="misay-web", daemon=True)
        self._thread.start()
        self._vu_thread = threading.Thread(target=self._vu_loop, name="misay-vu", daemon=True)
        self._vu_thread.start()
        self.logger.info("Control panel server listening on http://127.0.0.1:%d/", self.port)

    def stop(self) -> None:
        self._stop_evt.set()
        self.local_mic_tester.stop()
        self.doppler_runner.stop()
        self.doppler_engine.stop()
        if self._owns_air_mouse:
            self.air_mouse.stop()
        if self._owns_acoustic_engine:
            self.acoustic_engine.stop()
        ui_window.close_existing_ui_window()
        with self._sse_lock:
            for q in list(self._sse_clients):
                try:
                    q.put_nowait(None)
                except queue.Full:
                    pass
            self._sse_clients.clear()
        try:
            self._server.shutdown()
            self._server.server_close()
        except Exception:
            pass
        rp = get_runtime_path()
        try:
            if rp.exists():
                info = json.loads(rp.read_text(encoding="utf-8"))
                if int(info.get("pid", 0)) == os.getpid():
                    rp.unlink(missing_ok=True)
        except Exception:
            pass

    def _write_runtime_info(self) -> None:
        rp = get_runtime_path()
        rp.parent.mkdir(parents=True, exist_ok=True)
        payload = {"url": self.url, "port": self.port, "token": self.token, "pid": os.getpid()}
        tmp = rp.with_name(f".{rp.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
            os.replace(tmp, rp)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise

    def broadcast(self, event: str, data: Any) -> None:
        msg = f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n"
        with self._sse_lock:
            dead = []
            for q in self._sse_clients:
                try:
                    q.put_nowait(msg)
                except queue.Full:
                    dead.append(q)
            for q in dead:
                if q in self._sse_clients:
                    self._sse_clients.remove(q)

    def broadcast_state(self) -> None:
        self.broadcast("state", self._build_live_state())

    def broadcast_raw_key(self, token: str, pressed: bool, raw_hex: str = "") -> None:
        self.broadcast("raw_key", {"token": token, "pressed": pressed, "raw": raw_hex, "ts": time.time()})

    def _broadcast_acoustic_telemetry(self, metrics: Dict[str, Any]) -> None:
        with self._sse_lock:
            has_clients = bool(self._sse_clients)
        if has_clients:
            self.broadcast("acoustic_telemetry", metrics)

    def _broadcast_doppler_telemetry(self, metrics: Dict[str, Any]) -> None:
        with self._sse_lock:
            has_clients = bool(self._sse_clients)
        if has_clients:
            self.broadcast("doppler_telemetry", metrics)

    def _vu_loop(self) -> None:
        last_sent = -1.0
        while not self._stop_evt.is_set():
            lvl = self.audio_bridge.get_level() if self.audio_bridge is not None else 0.0
            with self._sse_lock:
                has_clients = bool(self._sse_clients)
            if has_clients:
                if lvl <= 0.004:
                    if last_sent > 0.0:
                        last_sent = 0.0
                        self.broadcast("vu", {"level": 0.0})
                elif abs(lvl - last_sent) > 0.008 or lvl > 0.005:
                    last_sent = lvl
                    self.broadcast("vu", {"level": round(lvl, 4)})
            self._stop_evt.wait(0.08 if lvl > 0.005 else 0.25)

    def _compute_setup_flags(self, ble_status: str, bond_exists: bool) -> tuple[bool, bool]:
        ble_active = ble_status in ("scanning", "connecting", "connected", "recording", "always_on")
        ble_connected = ble_status in ("connected", "recording", "always_on")
        has_winusb = any(
            d.get("is_winusb") and (d.get("open_rw_ok") or ble_active)
            for d in (self._cached_dongles or [])
        )
        vbcable_ok = bool(self._cached_vbcable and self._cached_vbcable.get("installed"))
        needs_setup = not (vbcable_ok and has_winusb and (bool(bond_exists) or ble_connected))
        return ble_active, needs_setup

    def _build_live_state(self) -> Dict[str, Any]:
        st = self.ble_bridge.state if self.ble_bridge is not None else None
        ble_status = st.status if st else "paused"
        bond_exists = Path(self.config.bond_store_path).exists()
        data: Dict[str, Any] = {
            "version": __version__,
            "platform": sys.platform,
            "ble": {
                "status": ble_status,
                "battery_pct": st.battery_pct if st else None,
                "last_error": st.last_error if st else "",
                "frames_total": st.frames_total if st else 0,
                "drops_total": st.drops_total if st else 0,
                "device_name": st.device_name if st else "",
                "remote_model": getattr(st, "remote_model", "") if st else "",
                "remote_model_label": getattr(st, "remote_model_label", "") if st else "",
                "hardware_code": getattr(st, "hardware_code", "") if st else "",
                "dis_model_number": getattr(st, "dis_model_number", "") if st else "",
                "dis_firmware_rev": getattr(st, "dis_firmware_rev", "") if st else "",
                "voice_protocol": getattr(st, "voice_protocol", "") if st else "",
                "power_state": getattr(st, "power_state", "unknown") if st else "unknown",
                "transport_mode": getattr(st, "transport_mode", "") if st else "",
                "hid_keys_available": bool(getattr(st, "hid_keys_available", True)) if st else True,
                "capabilities": dict(getattr(st, "capabilities", {}) or {}) if st else {},
            },
            "bond_exists": bond_exists,
            "audio_ready": bool(self.audio_bridge is not None and self.audio_bridge.is_open),
            "audio_device": self.audio_bridge.device_name if self.audio_bridge is not None else "",
            "autostart": bool(self._get_autostart()),
            "recording_paused": bool(self.input_injector.paused),
            "config": {
                "target_address": self.config.target_address,
                "usb_moniker": self.config.usb_moniker,
                "dongle_instance_id": self.config.dongle_instance_id,
                "preferred_remote_model": getattr(self.config, "preferred_remote_model", "auto"),
                "audio_gain": self.config.audio_gain,
                "voice_preset": self.config.voice_preset,
                "voice_tail_ms": self.config.voice_tail_ms,
                "mic_mode": self.config.mic_mode,
                "toggle_max_seconds": self.config.toggle_max_seconds,
                "custom_voice": self.config.custom_voice,
                "enable_key_mapping": self.config.enable_key_mapping,
                "auto_focus_after_switch": self.config.auto_focus_after_switch,
                "focus_rules": self.config.focus_rules,
                "acoustic_gestures": self.config.acoustic_gestures,
                "doppler_radar": getattr(self.config, "doppler_radar", {}),
                "air_mouse": getattr(self.config, "air_mouse", {}),
                "log_raw_keys": self.config.log_raw_keys,
                "setup_completed": self.config.setup_completed,
                "button_mappings": self.config.button_mappings,
            },
            "acoustic_gesture_state": self.acoustic_engine.get_state_snapshot(),
            "doppler_radar_state": self.doppler_engine.get_state_snapshot(),
            "air_mouse_state": self.air_mouse.get_state_snapshot(),
            "button_hold_behaviors": describe_button_mappings_behavior(self.config.button_mappings),
            "active_preset": self.config.get_active_voice_preset(),
        }
        if self._cached_vbcable is not None and self._cached_dongles is not None:
            ble_active, needs_setup = self._compute_setup_flags(ble_status, bond_exists)
            data["ble_active"] = ble_active
            data["needs_setup"] = needs_setup
        return data

    def _ensure_audio_bridge_live(self, refresh_devices: bool = True) -> bool:
        if self.audio_bridge is not None and self.audio_bridge.is_open:
            return True
        from misay.audio_bridge import VirtualMicBridge

        last_exc: Optional[Exception] = None
        for attempt in range(3):
            try:
                if self.audio_bridge is not None:
                    self.audio_bridge.reopen(refresh_devices=refresh_devices)
                    new_bridge = self.audio_bridge
                else:
                    new_bridge = VirtualMicBridge(
                        device_substring=self.config.audio_device_substring,
                        gain=self.config.audio_gain,
                        logger=self.logger,
                        refresh_devices=refresh_devices,
                    )
                self.audio_bridge = new_bridge
                if self.ble_bridge is not None:
                    self.ble_bridge.audio_bridge = new_bridge
                if self._on_audio_bridge_updated is not None:
                    try:
                        self._on_audio_bridge_updated(new_bridge)
                    except Exception:
                        pass
                return True
            except Exception as exc:
                last_exc = exc
                if attempt < 2:
                    time.sleep(0.6)
        self.logger.warning("Audio bridge refresh warning: %r", last_exc)
        return False

    def _build_full_state(self, refresh_hw: bool = False) -> Dict[str, Any]:
        if refresh_hw or self._cached_vbcable is None:
            self._cached_vbcable = vbcable_manager.get_vbcable_status()
        if refresh_hw or self._cached_dongles is None:
            self._cached_dongles = winusb_manager.list_bluetooth_usb_dongles()
        if refresh_hw or self._cached_environment is None:
            self._cached_environment = winusb_manager.inspect_system_environment()
        if refresh_hw or self._cached_doppler_devices is None:
            self._cached_doppler_devices = list_doppler_audio_devices()
        data = self._build_live_state()
        data["platform"] = sys.platform
        data["presets"] = get_platform_voice_presets()
        data["repo_url"] = REPO_URL
        data["mic_modes"] = MIC_MODES
        data["acoustic_gesture_meta"] = ACOUSTIC_GESTURE_META
        data["doppler_gesture_meta"] = DOPPLER_GESTURE_META
        data["doppler_audio_devices"] = self._cached_doppler_devices
        data["air_mouse_meta"] = AIR_MOUSE_LAYER_META
        data["default_mappings"] = DEFAULT_BUTTON_MAPPINGS
        data["remote_models"] = list_builtin_remote_catalog()
        data["plugins"] = describe_plugins()
        data["vbcable"] = self._cached_vbcable
        data["dongles"] = self._cached_dongles
        data["environment"] = self._cached_environment
        data["firmware"] = get_firmware_cache_status()
        data["data_dir"] = str(get_data_dir())
        data["config_path"] = str(get_config_path())
        data["log_path"] = str(get_log_path())
        ble_active, needs_setup = self._compute_setup_flags(
            data["ble"]["status"], data["bond_exists"]
        )
        data["ble_active"] = ble_active
        data["needs_setup"] = needs_setup
        return data

    def _notify_cfg(self) -> None:
        if self._on_config_changed is not None:
            try:
                self._on_config_changed()
            except Exception:
                pass

    def _make_handler(self):
        srv = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, format: str, *args) -> None:
                return

            def end_headers(self) -> None:
                self.send_header("X-Content-Type-Options", "nosniff")
                self.send_header("X-Frame-Options", "DENY")
                self.send_header("Referrer-Policy", "no-referrer")
                super().end_headers()

            def _parsed(self):
                return urllib.parse.urlparse(self.path)

            def _check_host(self) -> bool:
                host_hdr = (self.headers.get("Host") or "").strip()
                if not host_hdr:
                    return True
                try:
                    parsed_host = urllib.parse.urlsplit(f"//{host_hdr}").hostname
                except ValueError:
                    return False
                return parsed_host in ("127.0.0.1", "localhost")

            def _check_auth(self, parsed) -> bool:
                hdr_tok = self.headers.get("X-Misay-Token", "")
                if hdr_tok and secrets.compare_digest(hdr_tok, srv.token):
                    return True
                qs = urllib.parse.parse_qs(parsed.query)
                q_tok = qs.get("token", [""])[0]
                if q_tok and secrets.compare_digest(q_tok, srv.token):
                    return True
                return False

            def _send_json(self, code: int, obj: Any) -> None:
                body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def _read_json(self, max_bytes: int = _MAX_JSON_BYTES) -> Dict[str, Any]:
                raw_len = self.headers.get("Content-Length", "0")
                try:
                    length = int(raw_len or 0)
                except ValueError as exc:
                    raise ValueError("invalid Content-Length") from exc
                if length < 0:
                    raise ValueError("negative Content-Length")
                if length > max_bytes:
                    self.close_connection = True
                    raise _PayloadTooLargeError()
                if length == 0:
                    return {}
                raw = self.rfile.read(length)
                data = json.loads(raw.decode("utf-8"))
                return data if isinstance(data, dict) else {}

            def _serve_static(self, rel_name: str, content_type: Optional[str] = None) -> None:
                p = (srv._ui_dir / rel_name).resolve()
                if srv._ui_dir.resolve() not in p.parents or not p.is_file():
                    self.send_response(404)
                    self.end_headers()
                    return
                body = p.read_bytes()
                ctype = content_type or mimetypes.guess_type(str(p))[0] or "application/octet-stream"
                if ctype.startswith("text/") or ctype == "application/javascript":
                    ctype += "; charset=utf-8"
                self.send_response(200)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(body)))
                self.send_header("Cache-Control", "no-store")
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self) -> None:
                if not self._check_host():
                    self._send_json(403, {"error": "forbidden_host"})
                    return
                parsed = self._parsed()
                path = parsed.path

                if path in ("/", "/index.html"):
                    self._serve_static("index.html", "text/html")
                    return
                if path == "/style.css":
                    self._serve_static("style.css", "text/css")
                    return
                if path == "/app.js":
                    self._serve_static("app.js", "application/javascript")
                    return
                if path == "/favicon.svg":
                    self._serve_static("favicon.svg", "image/svg+xml")
                    return
                if path == "/favicon.ico":
                    ico = get_icon_path()
                    if ico and ico.exists():
                        body = ico.read_bytes()
                        self.send_response(200)
                        self.send_header("Content-Type", "image/x-icon")
                        self.send_header("Content-Length", str(len(body)))
                        self.send_header("Cache-Control", "no-store")
                        self.end_headers()
                        self.wfile.write(body)
                        return
                    self.send_response(204)
                    self.end_headers()
                    return

                if not self._check_auth(parsed):
                    self._send_json(401, {"error": "unauthorized"})
                    return

                if path == "/api/ping":
                    self._send_json(200, {"ok": True, "version": __version__})
                    return

                if path == "/api/state":
                    qs = urllib.parse.parse_qs(parsed.query)
                    refresh = qs.get("refresh", ["0"])[0] == "1"
                    self._send_json(200, srv._build_full_state(refresh_hw=refresh))
                    return

                if path == "/api/logs":
                    lp = get_log_path()
                    lines = read_log_tail(lp, max_lines=150)
                    self._send_json(200, {"lines": lines, "path": str(lp)})
                    return

                if path == "/api/windows":
                    wins = (
                        srv.input_injector.list_visible_windows()
                        if hasattr(srv.input_injector, "list_visible_windows")
                        else []
                    )
                    self._send_json(200, {"windows": wins})
                    return

                if path == "/api/acoustic-gestures/debug":
                    snap = srv.acoustic_engine.get_debug_snapshot()
                    provider = getattr(srv.input_injector, "_display_state_provider", None)
                    disp_state = None
                    if callable(provider):
                        try:
                            disp_state = provider()
                        except Exception:
                            disp_state = None
                    snap["display_state"] = disp_state
                    self._send_json(200, snap)
                    return

                if path == "/api/air-mouse/targets":
                    self._send_json(200, srv.air_mouse.scan_current_targets(force=True))
                    return

                if path == "/api/doppler-radar/devices":
                    srv._cached_doppler_devices = list_doppler_audio_devices()
                    self._send_json(200, srv._cached_doppler_devices)
                    return

                if path == "/api/diagnostics":
                    from misay.diagnostics import collect_diagnostics, format_ai_diagnostic_markdown

                    ble_st = srv.ble_bridge.state if srv.ble_bridge is not None else None
                    diag = collect_diagnostics(srv.config, ble_state=ble_st)
                    self._send_json(200, {"data": diag, "markdown": format_ai_diagnostic_markdown(diag)})
                    return

                if path == "/api/events":
                    q: queue.Queue = queue.Queue(maxsize=128)
                    with srv._sse_lock:
                        srv._sse_clients.append(q)
                    self.send_response(200)
                    self.send_header("Content-Type", "text/event-stream")
                    self.send_header("Cache-Control", "no-cache")
                    self.send_header("Connection", "keep-alive")
                    self.end_headers()
                    try:
                        init_msg = f"event: state\ndata: {json.dumps(srv._build_live_state(), ensure_ascii=False)}\n\n"
                        self.wfile.write(init_msg.encode("utf-8"))
                        self.wfile.flush()
                        while not srv._stop_evt.is_set():
                            try:
                                msg = q.get(timeout=15.0)
                            except queue.Empty:
                                self.wfile.write(b": keepalive\n\n")
                                self.wfile.flush()
                                continue
                            if msg is None:
                                break
                            self.wfile.write(msg.encode("utf-8"))
                            self.wfile.flush()
                    except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError, OSError):
                        pass
                    finally:
                        should_unpause = False
                        with srv._sse_lock:
                            if q in srv._sse_clients:
                                srv._sse_clients.remove(q)
                            if not srv._sse_clients and srv.input_injector.paused:
                                should_unpause = True
                        if should_unpause:
                            srv.input_injector.paused = False
                    return

                self._send_json(404, {"error": "not_found"})

            def do_POST(self) -> None:
                if not self._check_host():
                    self._send_json(403, {"error": "forbidden_host"})
                    return
                parsed = self._parsed()
                if not self._check_auth(parsed):
                    self._send_json(401, {"error": "unauthorized"})
                    return

                path = parsed.path
                max_bytes = (
                    _MAX_VBCABLE_IMPORT_JSON_BYTES
                    if path == "/api/setup/vbcable-import"
                    else _MAX_JSON_BYTES
                )
                try:
                    body = self._read_json(max_bytes=max_bytes)
                except _PayloadTooLargeError:
                    self._send_json(413, {"error": "payload_too_large"})
                    return
                except Exception:
                    self._send_json(400, {"error": "invalid_json"})
                    return

                if path == "/api/preset":
                    preset = str(body.get("preset", "")).strip()
                    if preset not in VOICE_PRESETS and preset != "custom":
                        self._send_json(400, {"error": "unknown_preset"})
                        return
                    srv.config.voice_preset = preset
                    if preset == "custom" and isinstance(body.get("custom_voice"), dict):
                        cv = body["custom_voice"]
                        srv.config.custom_voice = {
                            "label": str(cv.get("label", "自定义快捷键")),
                            "short_label": str(cv.get("short_label", "自定义快捷键")),
                            "mode": cv.get("mode", "hold") if cv.get("mode") in ("hold", "tap", "double_tap", "audio_only") else "hold",
                            "keys": [str(k) for k in cv.get("keys", [])],
                            "tap_stop": bool(cv.get("tap_stop", False)),
                            "tail_ms": max(0, min(2000, int(cv.get("tail_ms", 250)))),
                        }
                    if "tail_ms" in body:
                        val = body["tail_ms"]
                        srv.config.voice_tail_ms = None if val is None else max(0, min(2000, int(val)))
                    save_config(srv.config)
                    srv._notify_cfg()
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "state": srv._build_live_state()})
                    return

                if path == "/api/config":
                    mic_mode_changed = False
                    acoustic_changed = False
                    if "mic_mode" in body:
                        mode = str(body["mic_mode"]).strip()
                        if mode not in MIC_MODES:
                            self._send_json(400, {"error": "unknown_mic_mode"})
                            return
                        if srv.config.mic_mode != mode:
                            srv.config.mic_mode = mode
                            mic_mode_changed = True
                    if "preferred_remote_model" in body:
                        prm = str(body["preferred_remote_model"] or "").strip().lower()
                        if prm not in VALID_PREFERRED_REMOTE_MODELS:
                            self._send_json(400, {"error": "unknown_remote_model"})
                            return
                        srv.config.preferred_remote_model = prm
                    if "toggle_max_seconds" in body:
                        srv.config.toggle_max_seconds = float(max(30, min(3600, float(body["toggle_max_seconds"]))))
                    if "audio_gain" in body:
                        g = max(0.2, min(4.0, float(body["audio_gain"])))
                        srv.config.audio_gain = round(g, 2)
                        if srv.audio_bridge is not None:
                            srv.audio_bridge.set_gain(g)
                    if "voice_tail_ms" in body:
                        val = body["voice_tail_ms"]
                        srv.config.voice_tail_ms = None if val is None else max(0, min(2000, int(val)))
                    if "enable_key_mapping" in body:
                        srv.config.enable_key_mapping = bool(body["enable_key_mapping"])
                        if not srv.config.enable_key_mapping:
                            srv.input_injector.release_all_held()
                    if "auto_focus_after_switch" in body:
                        val = bool(body["auto_focus_after_switch"])
                        srv.config.auto_focus_after_switch = val
                        if hasattr(srv.input_injector, "auto_focus_after_switch"):
                            srv.input_injector.auto_focus_after_switch = val
                    if "focus_rules" in body:
                        rules = sanitize_focus_rules(body["focus_rules"])
                        srv.config.focus_rules = rules
                        if hasattr(srv.input_injector, "focus_rules"):
                            srv.input_injector.focus_rules = list(rules)
                    if "acoustic_gestures" in body:
                        merged = {
                            **srv.config.acoustic_gestures,
                            **(body["acoustic_gestures"] if isinstance(body["acoustic_gestures"], dict) else {}),
                        }
                        if isinstance(body["acoustic_gestures"], dict) and isinstance(
                            body["acoustic_gestures"].get("actions"), dict
                        ):
                            merged["actions"] = {
                                **(srv.config.acoustic_gestures.get("actions") or {}),
                                **body["acoustic_gestures"]["actions"],
                            }
                        srv.config.acoustic_gestures = sanitize_acoustic_gestures(merged)
                        srv.acoustic_engine.configure(srv.config.acoustic_gestures)
                        acoustic_changed = True
                    if "doppler_radar" in body:
                        merged_dp = {
                            **getattr(srv.config, "doppler_radar", {}),
                            **(body["doppler_radar"] if isinstance(body["doppler_radar"], dict) else {}),
                        }
                        if isinstance(body["doppler_radar"], dict) and isinstance(
                            body["doppler_radar"].get("actions"), dict
                        ):
                            merged_dp["actions"] = {
                                **(getattr(srv.config, "doppler_radar", {}).get("actions") or {}),
                                **body["doppler_radar"]["actions"],
                            }
                        srv.config.doppler_radar = sanitize_doppler_radar(merged_dp)
                        srv.doppler_engine.configure(srv.config.doppler_radar)
                        srv.doppler_runner.sync_tone_params()
                    if "air_mouse" in body:
                        merged_am = {
                            **getattr(srv.config, "air_mouse", {}),
                            **(body["air_mouse"] if isinstance(body["air_mouse"], dict) else {}),
                        }
                        srv.config.air_mouse = sanitize_air_mouse(merged_am)
                        srv.air_mouse.configure(srv.config.air_mouse)
                    if "log_raw_keys" in body:
                        srv.config.log_raw_keys = bool(body["log_raw_keys"])
                    if "setup_completed" in body:
                        srv.config.setup_completed = bool(body["setup_completed"])
                    if "target_address" in body:
                        srv.config.target_address = str(body["target_address"] or "").strip().upper()
                    save_config(srv.config)
                    if mic_mode_changed and srv.ble_bridge is not None and hasattr(srv.ble_bridge, "apply_mic_mode"):
                        srv.ble_bridge.apply_mic_mode()
                    if acoustic_changed and srv.ble_bridge is not None and hasattr(srv.ble_bridge, "apply_acoustic_gestures"):
                        srv.ble_bridge.apply_acoustic_gestures()
                    srv._notify_cfg()
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "state": srv._build_live_state()})
                    return

                if path == "/api/acoustic-gestures/simulate":
                    gesture = str(body.get("gesture", "")).strip()
                    dry_run = bool(body.get("dry_run", False))
                    if gesture not in GESTURE_IDS:
                        self._send_json(400, {"ok": False, "error": "unknown_gesture"})
                        return
                    ev = srv.acoustic_engine.simulate_gesture(gesture, dry_run=dry_run)
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "event": ev})
                    return

                if path == "/api/acoustic-gestures/local-mic":
                    active = bool(body.get("active", False))
                    dry_run = bool(body.get("dry_run", True))
                    if active:
                        try:
                            info = srv.local_mic_tester.start(dry_run=dry_run, max_duration_s=90.0)
                        except Exception as exc:
                            self._send_json(400, {"ok": False, "error": str(exc)})
                            return
                        srv.broadcast_state()
                        self._send_json(200, {"ok": True, **info})
                    else:
                        srv.local_mic_tester.stop()
                        srv.broadcast_state()
                        self._send_json(200, {"ok": True, "active": False})
                    return

                if path == "/api/doppler-radar/control":
                    active = bool(body.get("active", False))
                    dry_run = bool(body.get("dry_run", True))
                    max_dur = float(max(10.0, min(600.0, float(body.get("max_duration_s", 120.0)))))
                    in_dev = body.get("input_device")
                    out_dev = body.get("output_device")
                    if active:
                        try:
                            info = srv.doppler_runner.start(
                                dry_run=dry_run,
                                max_duration_s=max_dur,
                                input_device=in_dev,
                                output_device=out_dev,
                            )
                        except Exception as exc:
                            self._send_json(400, {"ok": False, "error": str(exc)})
                            return
                        srv.broadcast_state()
                        self._send_json(200, {"ok": True, **info})
                    else:
                        srv.doppler_runner.stop()
                        srv.broadcast_state()
                        self._send_json(200, {"ok": True, "active": False})
                    return

                if path == "/api/doppler-radar/sweep":
                    apply_best = bool(body.get("apply", True))
                    in_dev = body.get("input_device")
                    out_dev = body.get("output_device")
                    try:
                        res = srv.doppler_runner.run_sweep(
                            input_device=in_dev,
                            output_device=out_dev,
                        )
                    except Exception as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    if apply_best and res.get("recommended_freq_left") and res.get("recommended_freq_right"):
                        merged_dp = {
                            **getattr(srv.config, "doppler_radar", {}),
                            "freq_left": res["recommended_freq_left"],
                            "freq_right": res["recommended_freq_right"],
                        }
                        srv.config.doppler_radar = sanitize_doppler_radar(merged_dp)
                        srv.doppler_engine.configure(srv.config.doppler_radar)
                        save_config(srv.config)
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "sweep": res, "state": srv._build_live_state()})
                    return

                if path == "/api/doppler-radar/simulate":
                    gesture = str(body.get("gesture", "")).strip()
                    dry_run = bool(body.get("dry_run", False))
                    if gesture not in DOPPLER_GESTURE_IDS:
                        self._send_json(400, {"ok": False, "error": "unknown_gesture"})
                        return
                    ev = srv.doppler_engine.simulate_gesture(gesture, dry_run=dry_run)
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "event": ev})
                    return

                if path == "/api/air-mouse/control":
                    action = str(body.get("action", "")).strip().lower()
                    layer = body.get("layer")
                    if action == "toggle":
                        st = srv.air_mouse.exit() if srv.air_mouse.active else srv.air_mouse.enter(layer=layer)
                    elif action == "enter":
                        st = srv.air_mouse.enter(layer=layer)
                    elif action == "exit":
                        st = srv.air_mouse.exit()
                    elif action == "set_layer":
                        if not isinstance(layer, str) or layer.strip().lower() not in AIR_MOUSE_LAYERS:
                            self._send_json(400, {"ok": False, "error": "unknown_layer"})
                            return
                        st = srv.air_mouse.set_layer(layer)
                    elif action == "cycle_layer":
                        st = srv.air_mouse.cycle_layer()
                    else:
                        self._send_json(400, {"ok": False, "error": "unknown_action"})
                        return
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "air_mouse_state": st})
                    return

                if path == "/api/mappings":
                    if body.get("reset"):
                        srv.config.button_mappings = {k: list(v) for k, v in DEFAULT_BUTTON_MAPPINGS.items()}
                    elif isinstance(body.get("mappings"), dict):
                        new_map: Dict[str, List[str]] = {}
                        for k, v in body["mappings"].items():
                            if isinstance(v, list):
                                new_map[str(k)] = [str(item).lower() for item in v if item]
                        srv.config.button_mappings = new_map
                    elif "token" in body and isinstance(body.get("keys"), list):
                        tok = str(body["token"])
                        srv.config.button_mappings[tok] = [str(item).lower() for item in body["keys"] if item]
                    else:
                        self._send_json(400, {"error": "invalid_payload"})
                        return
                    save_config(srv.config)
                    srv.broadcast_state()
                    self._send_json(
                        200,
                        {
                            "ok": True,
                            "button_mappings": srv.config.button_mappings,
                            "button_hold_behaviors": describe_button_mappings_behavior(srv.config.button_mappings),
                        },
                    )
                    return

                if path == "/api/recording-keys":
                    paused = bool(body.get("paused", False))
                    srv.input_injector.paused = paused
                    if paused:
                        srv.input_injector.release_all_held()
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "paused": paused})
                    return

                if path == "/api/actions/test-tone":
                    if srv.audio_bridge is None or not srv.audio_bridge.is_open:
                        vb_st = vbcable_manager.get_vbcable_status()
                        if vb_st.get("installed"):
                            srv._ensure_audio_bridge_live(refresh_devices=True)
                    if srv.audio_bridge is None or not srv.audio_bridge.is_open:
                        driver_label = "BlackHole 2ch" if sys.platform == "darwin" else "VB-CABLE"
                        self._send_json(400, {"ok": False, "error": f"虚拟麦克风尚未就绪，请先在安装向导中安装 {driver_label}"})
                        return
                    srv.audio_bridge.play_test_tone(duration_s=1.0, freq_hz=440.0)
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/actions/focus-ui":
                    threading.Thread(
                        target=lambda: open_app_window(srv.url, logger=srv.logger),
                        name="misay-focus-ui",
                        daemon=True,
                    ).start()
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/actions/open-mic-privacy":
                    if sys.platform == "win32":
                        try:
                            os.startfile("ms-settings:privacy-microphone")  # type: ignore[attr-defined]
                        except Exception as exc:
                            self._send_json(500, {"ok": False, "error": str(exc)})
                            return
                    elif sys.platform == "darwin":
                        from misay.mac_platform import open_macos_privacy_settings

                        open_macos_privacy_settings("Privacy_Microphone")
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/actions/open-accessibility":
                    trusted = True
                    if sys.platform == "darwin":
                        from misay.mac_platform import (
                            is_accessibility_trusted,
                            open_macos_privacy_settings,
                        )

                        trusted = is_accessibility_trusted(prompt=True)
                        open_macos_privacy_settings("Privacy_Accessibility")
                    self._send_json(200, {"ok": True, "accessibility_trusted": trusted})
                    return

                if path == "/api/actions/set-default-mic":
                    ok, msg = audio_policy.set_cable_output_default_mic()
                    srv._cached_vbcable = vbcable_manager.get_vbcable_status()
                    self._send_json(200 if ok else 400, {"ok": ok, "message": msg, "vbcable": srv._cached_vbcable})
                    return

                if path == "/api/actions/reconnect":
                    if srv.ble_bridge is not None:
                        try:
                            srv.ble_bridge.request_reconnect(reset_transport=True)
                        except TypeError:
                            srv.ble_bridge.request_reconnect()
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/actions/clear-bond":
                    if srv.ble_bridge is not None:
                        srv.ble_bridge.clear_bond_and_reconnect()
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/actions/autostart":
                    target_on = bool(body.get("enabled", not srv._get_autostart()))
                    try:
                        actual = srv._set_autostart(target_on)
                        srv._notify_cfg()
                        srv.broadcast_state()
                        self._send_json(200, {"ok": True, "autostart": actual})
                    except Exception as exc:
                        self._send_json(500, {"ok": False, "error": str(exc)})
                    return

                if path == "/api/actions/open-data-dir":
                    ddir = str(get_data_dir())
                    if sys.platform == "win32":
                        os.startfile(ddir)  # type: ignore[attr-defined]
                    elif sys.platform == "darwin":
                        from misay.proc_utils import run_hidden

                        run_hidden(["/usr/bin/open", ddir], capture_output=True, timeout=10)
                    self._send_json(200, {"ok": True})
                    return

                if path == "/api/actions/open-plugins-dir":
                    pdir = get_user_plugins_dir()
                    if sys.platform == "win32":
                        os.startfile(str(pdir))  # type: ignore[attr-defined]
                    elif sys.platform == "darwin":
                        from misay.proc_utils import run_hidden

                        run_hidden(["/usr/bin/open", str(pdir)], capture_output=True, timeout=10)
                    self._send_json(200, {"ok": True, "path": str(pdir)})
                    return

                if path == "/api/setup/dongles":
                    srv._cached_dongles = winusb_manager.list_bluetooth_usb_dongles()
                    self._send_json(200, {"ok": True, "dongles": srv._cached_dongles})
                    return

                if path == "/api/setup/firmware-fetch":
                    if not srv._setup_busy.acquire(blocking=False):
                        self._send_json(409, {"ok": False, "error": "另一项驱动操作正在进行中"})
                        return
                    target_spec = body.get("target") if isinstance(body.get("target"), dict) else {}

                    def _worker():
                        try:
                            cache_dir = get_firmware_cache_dir()
                            targets = []
                            if target_spec.get("vid") and target_spec.get("pid"):
                                targets.append((str(target_spec["vid"]), str(target_spec["pid"])))
                            else:
                                for d in srv._cached_dongles or []:
                                    if str(d.get("vid", "")).upper() == "0BDA" and d.get("pid"):
                                        targets.append((str(d["vid"]), str(d["pid"])))
                            if not targets:
                                targets.append(("0BDA", "B851"))

                            results = []
                            any_ok = False
                            for vid, pid in dict.fromkeys((v.upper(), p.upper()) for v, p in targets):
                                srv.broadcast(
                                    "setup_progress",
                                    {"step": "firmware", "message": f"正在检查并获取固件 ({vid}:{pid})..."},
                                )
                                res = ensure_rtk_firmware_files(
                                    cache_dir,
                                    vid=vid,
                                    pid=pid,
                                    progress_cb=lambda m: srv.broadcast(
                                        "setup_progress", {"step": "firmware", "message": m}
                                    ),
                                    logger=srv.logger,
                                    allow_download=True,
                                )
                                results.append(res)
                                if res.get("ok"):
                                    any_ok = True

                            fw_8851 = find_cached_rtl8851b_firmware(cache_dir)
                            if fw_8851 is not None:
                                srv.config.firmware_path = str(fw_8851)
                                save_config(srv.config)

                            status = get_firmware_cache_status(cache_dir)
                            err_msg = "" if any_ok else (results[-1].get("error") if results else "未获取到固件")
                            srv.broadcast(
                                "setup_progress",
                                {
                                    "step": "firmware",
                                    "done": True,
                                    "result": {"ok": any_ok, "error": err_msg, "firmware": status},
                                },
                            )
                            srv.broadcast_state()
                        except Exception as exc:
                            srv.logger.exception("Firmware fetch failed: %r", exc)
                            srv.broadcast(
                                "setup_progress",
                                {"step": "firmware", "done": True, "result": {"ok": False, "error": str(exc)}},
                            )
                        finally:
                            srv._setup_busy.release()

                    threading.Thread(target=_worker, name="misay-firmware-fetch", daemon=True).start()
                    self._send_json(202, {"ok": True, "started": True})
                    return

                if path == "/api/setup/firmware-import":
                    filename = str(body.get("filename", "")).strip()
                    content_b64 = str(body.get("content_b64", "")).strip()
                    if not filename or not content_b64:
                        self._send_json(400, {"ok": False, "error": "缺少文件名或文件内容"})
                        return
                    try:
                        raw_bytes = base64.b64decode(content_b64, validate=True)
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "文件内容 Base64 解码失败"})
                        return
                    if len(raw_bytes) > MAX_FIRMWARE_BYTES:
                        self._send_json(400, {"ok": False, "error": "固件文件超过 2 MB 上限"})
                        return
                    cache_dir = get_firmware_cache_dir()
                    try:
                        saved = save_rtk_firmware_bytes(filename, raw_bytes, cache_dir)
                    except ValueError as exc:
                        self._send_json(400, {"ok": False, "error": str(exc)})
                        return
                    fw_8851 = find_cached_rtl8851b_firmware(cache_dir)
                    if fw_8851 is not None:
                        srv.config.firmware_path = str(fw_8851)
                        save_config(srv.config)
                    status = get_firmware_cache_status(cache_dir)
                    srv.broadcast_state()
                    self._send_json(200, {"ok": True, "saved": saved, "firmware": status})
                    return

                if path == "/api/setup/vbcable-install":
                    if not srv._setup_busy.acquire(blocking=False):
                        self._send_json(409, {"ok": False, "error": "另一项驱动操作正在进行中"})
                        return

                    def _worker():
                        try:
                            res = vbcable_manager.install_vbcable_from_bundle(
                                progress_cb=lambda m: srv.broadcast("setup_progress", {"step": "vbcable", "message": m})
                            )
                            if res.get("ok"):
                                srv._ensure_audio_bridge_live(refresh_devices=True)
                            srv._cached_vbcable = vbcable_manager.get_vbcable_status()
                            srv.broadcast("setup_progress", {"step": "vbcable", "done": True, "result": res})
                            srv.broadcast_state()
                        except Exception as exc:
                            srv.logger.exception("VB-CABLE install failed: %r", exc)
                            srv.broadcast(
                                "setup_progress",
                                {"step": "vbcable", "done": True, "result": {"ok": False, "error": str(exc)}},
                            )
                        finally:
                            srv._setup_busy.release()

                    threading.Thread(target=_worker, name="misay-vbcable-install", daemon=True).start()
                    self._send_json(202, {"ok": True, "started": True})
                    return

                if path == "/api/setup/vbcable-import":
                    filename = str(body.get("filename", "")).strip()
                    content_b64 = str(body.get("content_b64", "")).strip()
                    if not filename or not content_b64:
                        self._send_json(400, {"ok": False, "error": "缺少文件名或文件内容"})
                        return
                    try:
                        raw_bytes = base64.b64decode(content_b64, validate=True)
                    except Exception:
                        self._send_json(400, {"ok": False, "error": "安装包 Base64 解码失败"})
                        return
                    max_import_bytes = (
                        vbcable_manager.MAX_BLACKHOLE_PKG_BYTES
                        if sys.platform == "darwin"
                        else vbcable_manager.MAX_VBCABLE_ZIP_BYTES
                    )
                    if len(raw_bytes) > max_import_bytes:
                        self._send_json(
                            400,
                            {"ok": False, "error": f"安装包超过 {max_import_bytes // (1024 * 1024)} MB 上限"},
                        )
                        return
                    if not srv._setup_busy.acquire(blocking=False):
                        self._send_json(409, {"ok": False, "error": "另一项驱动操作正在进行中"})
                        return

                    def _worker():
                        try:
                            res = vbcable_manager.install_vbcable_from_zip_bytes(
                                filename,
                                raw_bytes,
                                progress_cb=lambda m: srv.broadcast("setup_progress", {"step": "vbcable", "message": m}),
                            )
                            if res.get("ok"):
                                srv._ensure_audio_bridge_live(refresh_devices=True)
                            srv._cached_vbcable = vbcable_manager.get_vbcable_status()
                            srv.broadcast("setup_progress", {"step": "vbcable", "done": True, "result": res})
                            srv.broadcast_state()
                        except Exception as exc:
                            srv.logger.exception("VB-CABLE import failed: %r", exc)
                            srv.broadcast(
                                "setup_progress",
                                {"step": "vbcable", "done": True, "result": {"ok": False, "error": str(exc)}},
                            )
                        finally:
                            srv._setup_busy.release()

                    threading.Thread(target=_worker, name="misay-vbcable-import", daemon=True).start()
                    self._send_json(202, {"ok": True, "started": True})
                    return

                if path == "/api/setup/winusb-takeover":
                    inst = str(body.get("instance_id", "")).strip()
                    if not inst:
                        self._send_json(400, {"ok": False, "error": "缺少 instance_id"})
                        return
                    if not srv._setup_busy.acquire(blocking=False):
                        self._send_json(409, {"ok": False, "error": "另一项驱动操作正在进行中"})
                        return

                    def _worker():
                        try:
                            if srv.ble_bridge is not None:
                                srv.ble_bridge.pause_for_driver_change()
                            res = winusb_manager.takeover_dongle(
                                inst,
                                progress_cb=lambda m: srv.broadcast("setup_progress", {"step": "winusb", "message": m}),
                            )
                            if res.get("ok"):
                                srv.config.dongle_instance_id = res["instance_id"]
                                if res.get("moniker"):
                                    srv.config.usb_moniker = res["moniker"]
                                save_config(srv.config)
                                srv._cached_dongles = res.get("dongles")
                            srv.broadcast("setup_progress", {"step": "winusb", "done": True, "result": res})
                            srv.broadcast_state()
                        except Exception as exc:
                            srv.logger.exception("WinUSB takeover failed: %r", exc)
                            srv.broadcast(
                                "setup_progress",
                                {"step": "winusb", "done": True, "result": {"ok": False, "error": str(exc)}},
                            )
                        finally:
                            if srv.ble_bridge is not None:
                                srv.ble_bridge.resume_after_driver_change()
                            srv._setup_busy.release()

                    threading.Thread(target=_worker, name="misay-winusb-takeover", daemon=True).start()
                    self._send_json(202, {"ok": True, "started": True})
                    return

                if path == "/api/setup/winusb-restore":
                    inst = str(body.get("instance_id") or srv.config.dongle_instance_id).strip()
                    if not srv._setup_busy.acquire(blocking=False):
                        self._send_json(409, {"ok": False, "error": "另一项驱动操作正在进行中"})
                        return

                    def _worker():
                        try:
                            target_inst = inst
                            if not target_inst and sys.platform != "darwin":
                                dongles = winusb_manager.list_bluetooth_usb_dongles()
                                target_inst = next(
                                    (
                                        str(d.get("instance_id", ""))
                                        for d in dongles
                                        if d.get("is_winusb") and d.get("instance_id")
                                    ),
                                    "",
                                )
                                if not target_inst:
                                    srv.broadcast(
                                        "setup_progress",
                                        {
                                            "step": "winusb",
                                            "done": True,
                                            "result": {
                                                "ok": False,
                                                "error": "当前没有处于 WinUSB 接管状态的蓝牙适配器",
                                            },
                                        },
                                    )
                                    return
                            if srv.ble_bridge is not None:
                                srv.ble_bridge.pause_for_driver_change()
                            res = winusb_manager.restore_dongle(
                                target_inst,
                                progress_cb=lambda m: srv.broadcast("setup_progress", {"step": "winusb", "message": m}),
                            )
                            if res.get("ok") and (
                                not srv.config.dongle_instance_id
                                or not target_inst
                                or target_inst.upper() == srv.config.dongle_instance_id.upper()
                            ):
                                srv.config.dongle_instance_id = ""
                                srv.config.usb_moniker = ""
                                save_config(srv.config)
                            srv._cached_dongles = res.get("dongles") or winusb_manager.list_bluetooth_usb_dongles()
                            srv.broadcast("setup_progress", {"step": "winusb", "done": True, "result": res})
                            srv.broadcast_state()
                        except Exception as exc:
                            srv.logger.exception("WinUSB restore failed: %r", exc)
                            srv.broadcast(
                                "setup_progress",
                                {"step": "winusb", "done": True, "result": {"ok": False, "error": str(exc)}},
                            )
                        finally:
                            if srv.ble_bridge is not None:
                                srv.ble_bridge.resume_after_driver_change()
                            srv._setup_busy.release()

                    threading.Thread(target=_worker, name="misay-winusb-restore", daemon=True).start()
                    self._send_json(202, {"ok": True, "started": True})
                    return

                self._send_json(404, {"error": "not_found"})

        return Handler
