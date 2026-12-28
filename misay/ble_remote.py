"""Persistent direct USB-HCI BLE bridge for Xiaomi TV 4S remote (2717:32B8)."""

from __future__ import annotations

from misay import ensure_libusb_dll

ensure_libusb_dll()

import asyncio
import logging
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Callable, Optional, Set

from bumble import hci
from bumble.core import AdvertisingData, UUID
from bumble.device import ConnectionParametersPreferences, Device, Peer
from bumble.gatt import Characteristic
from bumble.keys import JsonKeyStore
from bumble.pairing import PairingConfig, PairingDelegate
from bumble.transport import open_transport

from misay.audio_bridge import H2_SEQ, MSBC_SYNCWORD, VirtualMicBridge
from misay.config import MisayConfig, save_config
from misay.input_injector import InputInjector, decode_consumer_report
from misay.proc_utils import run_hidden
from misay.rtk_v2_firmware import ensure_controller_firmware
from misay import winusb_manager

TARGET_NAME_KEYWORDS = ("小米", "mi rc", "xiaomi")

HID_SERVICE_UUID = UUID.from_16_bits(0x1812)
BATTERY_SERVICE_UUID = UUID.from_16_bits(0x180F)
REPORT_MAP_UUID = UUID.from_16_bits(0x2A4B)
REPORT_UUID = UUID.from_16_bits(0x2A4D)
REPORT_REF_UUID = UUID.from_16_bits(0x2908)
BATTERY_LEVEL_UUID = UUID.from_16_bits(0x2A19)

HID_MSBC_ENABLE_REPORT = 4
HID_MSBC_CONTROL_REPORT = 5
HID_MSBC_AUDIO_REPORTS = (6, 7, 8)
HID_CONSUMER_REPORT = 241
KBD_VOICE_USAGE = 0x3E


@dataclass
class RemoteState:
    status: str = "starting"  # starting | scanning | connecting | connected | recording | always_on | paused | error
    battery_pct: Optional[int] = None
    last_error: str = ""
    frames_total: int = 0
    drops_total: int = 0
    last_key_event: str = ""
    device_name: str = ""


class ToggleKeyMachine:
    """Deterministic phase machine for Xiaomi 4S toggle-mode voice button events.

    Handles both normal (rid=5:01 -> rid=5:00) presses and the firmware quirk where
    tapping the voice key while Report 4 is streaming emits rid=5:00 directly.
    """

    def __init__(self, release_dedup_s: float = 0.25, post_stop_cooldown_s: float = 0.30) -> None:
        self.release_dedup_s = release_dedup_s
        self.post_stop_cooldown_s = post_stop_cooldown_s
        self.phase: str = "idle"  # idle | starting_hold | streaming | stopping
        self.streaming_since: float = 0.0
        self.stopped_until: float = 0.0

    def reset(self) -> None:
        self.phase = "idle"
        self.streaming_since = 0.0
        self.stopped_until = 0.0

    def mark_stopped(self, now: float) -> None:
        self.phase = "idle"
        self.stopped_until = now + self.post_stop_cooldown_s

    def on_event(self, kind: str, now: float) -> Optional[str]:
        """Process 'down' (rid=5:01 or kbd 0x3E) or 'up' (rid=5:00 or kbd release).

        Returns 'start', 'resume_mic', 'stop', or None.
        """
        if self.phase == "idle":
            if kind == "down" and now >= self.stopped_until:
                self.phase = "starting_hold"
                return "start"
            return None

        if self.phase == "starting_hold":
            if kind == "up":
                self.phase = "streaming"
                self.streaming_since = now
                return "resume_mic"
            return None

        if self.phase == "streaming":
            if (now - self.streaming_since) < self.release_dedup_s:
                return None
            if kind in ("down", "up"):
                self.phase = "stopping"
                return "stop"
            return None

        # phase == "stopping": ignore bounce until finish_voice() calls mark_stopped().
        return None


def _ad_name(adv) -> str:
    for ad_type in (
        AdvertisingData.COMPLETE_LOCAL_NAME,
        AdvertisingData.SHORTENED_LOCAL_NAME,
    ):
        val = adv.data.get(ad_type)
        if val:
            if isinstance(val, (bytes, bytearray)):
                return val.decode("utf-8", errors="replace")
            return str(val)
    return ""


class BleRemoteBridge:
    """Manages dongle recovery, firmware check, BLE reconnect, voice & key bridging."""

    def __init__(
        self,
        config: MisayConfig,
        audio_bridge: Optional[VirtualMicBridge],
        input_injector: InputInjector,
        inspect_keys: bool = False,
        on_state_change: Optional[Callable[[RemoteState], None]] = None,
        on_raw_key: Optional[Callable[[str, bool, str], None]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.config = config
        self.audio_bridge = audio_bridge
        self.input_injector = input_injector
        self.inspect_keys = inspect_keys
        self.on_state_change = on_state_change
        self.on_raw_key = on_raw_key
        self.logger = logger or logging.getLogger("misay.ble")
        self.state = RemoteState()

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._reconnect_event: Optional[asyncio.Event] = None
        self._mode_change_event: Optional[asyncio.Event] = None
        self._driver_paused_event: Optional[asyncio.Event] = None
        self._driver_pause_requested: bool = False
        self._stop_requested = False

    def _emit_raw_key(self, token: str, pressed: bool, raw_hex: str = "") -> None:
        if self.on_raw_key is not None:
            try:
                self.on_raw_key(token, pressed, raw_hex)
            except Exception:
                pass

    def _set_state(self, **kwargs) -> None:
        changed = False
        for k, v in kwargs.items():
            if getattr(self.state, k) != v:
                setattr(self.state, k, v)
                changed = True
        # Only notify UI/tray when meaningful lifecycle fields change (never spam on key presses).
        if changed and self.on_state_change is not None:
            if any(k in kwargs for k in ("status", "battery_pct", "last_error", "device_name")):
                try:
                    self.on_state_change(self.state)
                except Exception:
                    pass

    def request_stop(self) -> None:
        self._stop_requested = True
        if self._loop and self._stop_event:
            self._loop.call_soon_threadsafe(self._stop_event.set)
        if self._loop and self._reconnect_event:
            self._loop.call_soon_threadsafe(self._reconnect_event.set)

    def request_reconnect(self) -> None:
        if self._loop and self._reconnect_event:
            self._loop.call_soon_threadsafe(self._reconnect_event.set)

    def apply_mic_mode(self) -> None:
        """Signal the active BLE session to apply config.mic_mode immediately."""
        if self._loop and self._mode_change_event:
            self._loop.call_soon_threadsafe(self._mode_change_event.set)

    def clear_bond_and_reconnect(self) -> None:
        bond_p = Path(self.config.bond_store_path)
        if bond_p.exists():
            try:
                bond_p.unlink()
                self.logger.info("Cleared bond store %s for fresh pairing", bond_p)
            except OSError as exc:
                self.logger.warning("Failed clearing bond store: %r", exc)
        if self.config.target_address:
            self.config.target_address = ""
            try:
                save_config(self.config)
            except Exception:
                pass
        self.request_reconnect()

    def pause_for_driver_change(self, timeout: float = 5.0) -> None:
        """Close USB transport cleanly before WinUSB driver takeover/restore."""
        self._driver_pause_requested = True
        if self._driver_paused_event:
            self._driver_paused_event.clear()
        self.request_reconnect()
        if self._driver_paused_event:
            # Wait briefly from caller thread for BLE loop to drop transport.
            deadline = time.monotonic() + timeout
            while time.monotonic() < deadline and not self._driver_paused_event.is_set():
                time.sleep(0.05)

    def resume_after_driver_change(self) -> None:
        self._driver_pause_requested = False
        self.request_reconnect()

    async def _open_usb_hci(self):
        moniker = (self.config.usb_moniker or "").strip()
        if not moniker:
            dongles = winusb_manager.list_bluetooth_usb_dongles()
            winusb_devs = [d for d in dongles if d.get("is_winusb") and d.get("moniker")]
            if not winusb_devs:
                raise RuntimeError("尚未接管任何 WinUSB 蓝牙适配器，请先在「安装向导」中选择蓝牙棒并点击接管")
            chosen = winusb_devs[0]
            moniker = chosen["moniker"]
            self.config.usb_moniker = moniker
            self.config.dongle_instance_id = chosen["instance_id"]
            try:
                save_config(self.config)
            except Exception:
                pass
            self.logger.info("Auto-selected WinUSB dongle: %s (%s)", moniker, chosen["instance_id"])

        candidates = [moniker]
        if not moniker.endswith("!"):
            candidates.append(moniker + "!")
        last_err = None
        for m in candidates:
            try:
                self.logger.info("Opening USB HCI transport %r", m)
                transport = await open_transport(m)
                self.logger.info("Opened USB HCI transport %r OK", m)
                return transport
            except Exception as exc:
                self.logger.warning("open_transport(%r) failed: %r", m, exc)
                last_err = exc
        raise RuntimeError(f"Failed to open USB HCI transport: {last_err}")

    def _restart_dongle(self) -> None:
        inst = self.config.dongle_instance_id
        if not inst:
            return
        self.logger.warning("Restarting WinUSB dongle node via pnputil: %s", inst)
        try:
            res = run_hidden(
                ["pnputil.exe", "/restart-device", inst],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=20,
            )
            self.logger.info("pnputil exit=%d out=%s", res.returncode, (res.stdout + res.stderr).strip())
        except Exception as exc:
            self.logger.warning("pnputil restart failed: %r", exc)

    async def _init_controller(self, device: Device) -> None:
        # Reset HCI host first so cold-boot Realtek/Intel firmware uploads BEFORE
        # Device.power_on() issues LE/BR-EDR feature setup commands.
        await asyncio.wait_for(device.host.reset(), timeout=10.0)
        await ensure_controller_firmware(
            device.host, self.config.firmware_path, self.logger
        )
        await asyncio.wait_for(device.power_on(), timeout=10.0)

        bd_resp = await device.host.send_command(
            hci.HCI_Read_BD_ADDR_Command(), check_result=False
        )
        self.logger.info("Controller ready: bd_addr=%s", bd_resp.return_parameters.bd_addr)

    async def run_forever(self, max_runtime_sec: Optional[float] = None) -> None:
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._reconnect_event = asyncio.Event()
        self._mode_change_event = asyncio.Event()
        self._driver_paused_event = asyncio.Event()
        if self._stop_requested:
            self._stop_event.set()

        deadline = time.monotonic() + max_runtime_sec if max_runtime_sec else None
        backoff_s = 2.0

        while not self._stop_event.is_set():
            if deadline and time.monotonic() >= deadline:
                break
            if self._driver_pause_requested:
                self._set_state(status="paused", last_error="")
                self._driver_paused_event.set()
                await asyncio.sleep(0.25)
                continue
            self._driver_paused_event.clear()
            transport = None
            try:
                self._set_state(status="starting", last_error="")
                Path(self.config.bond_store_path).parent.mkdir(parents=True, exist_ok=True)
                transport = await self._open_usb_hci()
                keystore = JsonKeyStore(namespace="misay", filename=self.config.bond_store_path)
                device = Device.with_hci(
                    "Misay",
                    hci.Address("F0:F1:F2:F3:F4:F5"),
                    transport.source,
                    transport.sink,
                )
                device.keystore = keystore
                device.pairing_config_factory = lambda _conn: PairingConfig(
                    sc=False,
                    mitm=False,
                    bonding=True,
                    delegate=PairingDelegate(io_capability=PairingDelegate.NO_OUTPUT_NO_INPUT),
                )

                await self._init_controller(device)
                backoff_s = 2.0

                while not self._stop_event.is_set() and not self._driver_pause_requested:
                    if deadline and time.monotonic() >= deadline:
                        break
                    self._reconnect_event.clear()
                    try:
                        await self._run_single_session(device, keystore, deadline)
                    except (Exception, asyncio.CancelledError) as exc:
                        if self._stop_event.is_set():
                            raise
                        self.logger.warning("BLE session error: %r", exc)
                        self._set_state(status="scanning", last_error=str(exc))
                        await asyncio.sleep(1.0)
                    finally:
                        self.input_injector.release_all_held()

            except asyncio.CancelledError:
                break
            except Exception as exc:
                self.logger.error("USB-HCI controller error: %r", exc)
                self._set_state(status="error", last_error=str(exc))
                if transport is not None:
                    try:
                        await transport.close()
                    except Exception:
                        pass
                    transport = None
                if not self._driver_pause_requested:
                    self._restart_dongle()
                try:
                    await asyncio.wait_for(self._stop_event.wait(), timeout=backoff_s)
                except asyncio.TimeoutError:
                    pass
                backoff_s = min(10.0, backoff_s * 1.8)
            finally:
                self.input_injector.release_all_held()
                if transport is not None:
                    try:
                        await transport.close()
                    except Exception:
                        pass
                if self._driver_pause_requested and self._driver_paused_event:
                    self._driver_paused_event.set()

    async def _scan_for_target(self, device: Device, deadline: Optional[float]):
        assert self._stop_event is not None and self._reconnect_event is not None
        target_addr = self.config.target_address.upper().split("/")[0]
        found_event = asyncio.Event()
        found = {}

        def on_adv(adv):
            addr_bare = str(adv.address).upper().split("/")[0]
            name = _ad_name(adv)
            name_low = name.lower()
            addr_match = bool(target_addr) and (addr_bare == target_addr)
            name_match = any(kw in name_low for kw in TARGET_NAME_KEYWORDS)
            is_match = addr_match or name_match
            if is_match and adv.is_connectable and not found_event.is_set():
                found["addr"] = adv.address
                found["name"] = name
                found["rssi"] = adv.rssi
                found_event.set()

        self._set_state(status="scanning")
        self.logger.info("Scanning for Xiaomi remote %s ...", target_addr or "(auto by name)")
        device.on("advertisement", on_adv)
        await device.start_scanning(active=True)
        try:
            while not found_event.is_set():
                if self._stop_event.is_set() or self._reconnect_event.is_set():
                    return None
                if deadline and time.monotonic() >= deadline:
                    return None
                try:
                    await asyncio.wait_for(found_event.wait(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
        finally:
            device.remove_listener("advertisement", on_adv)
            try:
                await device.stop_scanning()
            except Exception:
                pass

        self.logger.info(
            "Found remote addr=%s rssi=%s name=%r", found["addr"], found["rssi"], found["name"]
        )
        return found

    async def _run_single_session(
        self, device: Device, keystore: JsonKeyStore, deadline: Optional[float]
    ) -> None:
        assert self._stop_event is not None and self._reconnect_event is not None

        found = await self._scan_for_target(device, deadline)
        if found is None:
            return

        self._set_state(status="connecting", device_name=found.get("name", ""))
        connection = await device.connect(
            found["addr"],
            connection_parameters_preferences={
                hci.Phy.LE_1M: ConnectionParametersPreferences(
                    connection_interval_min=7.5,
                    connection_interval_max=7.5,
                    max_latency=0,
                    supervision_timeout=2000,
                )
            },
            timeout=15.0,
        )

        disconnected_event = asyncio.Event()

        def on_disc(reason):
            self.logger.info("Remote disconnected: reason=%s", reason)
            disconnected_event.set()

        connection.on("disconnection", on_disc)
        self.logger.info("Connected handle=0x%04X peer=%s", connection.handle, connection.peer_address)

        try:
            await asyncio.sleep(0.25)
            existing_keys = await keystore.get(str(connection.peer_address))
            if existing_keys is not None:
                try:
                    await connection.encrypt()
                    self.logger.info("Link encrypted using stored bond")
                except Exception as exc:
                    self.logger.warning("encrypt() failed (%r); re-pairing Just Works", exc)
                    await connection.pair()
                    self.logger.info("Re-paired OK")
            else:
                self.logger.info("No stored bond; pairing Just Works")
                await connection.pair()
                self.logger.info("Paired OK")

            peer_bare = str(connection.peer_address).upper().split("/")[0]
            if peer_bare and self.config.target_address.upper().split("/")[0] != peer_bare:
                self.config.target_address = peer_bare
                try:
                    save_config(self.config)
                    self.logger.info("Saved paired remote address: %s", peer_bare)
                except Exception:
                    pass

            peer = Peer(connection)
            try:
                mtu = await peer.request_mtu(247)
                self.logger.info("Negotiated ATT MTU=%d", mtu)
            except Exception as exc:
                self.logger.warning("request_mtu warning: %r", exc)

            try:
                await connection.update_parameters(7.5, 7.5, 0, 2000)
            except Exception as exc:
                self.logger.warning("update_parameters warning: %r", exc)

            services = await peer.discover_services()

            # Read Battery level if available
            battery_pct: Optional[int] = None
            battery_char = None
            for svc in services:
                if svc.uuid == BATTERY_SERVICE_UUID:
                    chars = await peer.discover_characteristics(service=svc)
                    for ch in chars:
                        if ch.uuid == BATTERY_LEVEL_UUID:
                            battery_char = ch
                            try:
                                val = await peer.read_value(ch)
                                if val:
                                    battery_pct = int(val[0])
                                    self.logger.info("Remote battery: %d%%", battery_pct)
                            except Exception as exc:
                                self.logger.warning("Battery read err: %r", exc)

            hid_svcs = [s for s in services if s.uuid == HID_SERVICE_UUID]
            if not hid_svcs:
                raise RuntimeError("0x1812 HID service not found on remote")

            hid_chars = await peer.discover_characteristics(service=hid_svcs[0])
            report_chars = []
            report4_char = None

            for ch in hid_chars:
                if ch.uuid != REPORT_UUID:
                    continue
                descs = await peer.discover_descriptors(ch)
                rid = None
                rtype = None
                for d in descs:
                    if d.type == REPORT_REF_UUID:
                        try:
                            ref = await peer.read_value(d)
                            if len(ref) >= 2:
                                rid, rtype = ref[0], ref[1]
                        except Exception:
                            pass
                has_cccd = any(d.type == UUID.from_16_bits(0x2902) for d in descs)
                if rid == HID_MSBC_ENABLE_REPORT and (
                    ch.properties & Characteristic.Properties.WRITE
                    or ch.properties & Characteristic.Properties.WRITE_WITHOUT_RESPONSE
                ):
                    report4_char = ch
                if has_cccd or (ch.properties & Characteristic.Properties.NOTIFY):
                    report_chars.append((ch, rid, rtype))

            # Session voice & key state
            voice_lock = asyncio.Lock()
            toggle_machine = ToggleKeyMachine()
            voice_state = {
                "active": False,
                "always_on": False,
                "always_on_hotkey": False,
                "always_on_preset": None,
                "always_on_last_tap_wall": 0.0,
                "physical_down": False,
                "gen": 0,
                "preset": None,
                "started_wall": 0.0,
                "last_audio_wall": 0.0,
                "last_keepalive_wall": 0.0,
                "mic_enabled": False,
                "stop_task": None,
                "resume_task": None,
                "last_seq_byte": None,
            }
            pending_20b = {}
            prev_kbd: Set[int] = set()
            prev_cc: Set[int] = set()

            async def write_report4(enable: bool, reason: str) -> None:
                if report4_char is None:
                    return
                cmd = bytes([0, 0, 0, 0x80, 1 if enable else 0] + [0] * 15)
                try:
                    await peer.write_value(report4_char, cmd, with_response=True)
                    voice_state["mic_enabled"] = enable
                    if enable:
                        voice_state["last_keepalive_wall"] = time.monotonic()
                    self.logger.info("REPORT4 enable=%s reason=%s OK", enable, reason)
                except Exception as exc:
                    self.logger.warning("REPORT4 enable=%s failed (%r); retrying no-resp", enable, exc)
                    try:
                        await peer.write_value(report4_char, cmd, with_response=False)
                        voice_state["mic_enabled"] = enable
                        if enable:
                            voice_state["last_keepalive_wall"] = time.monotonic()
                    except Exception as exc2:
                        self.logger.warning("REPORT4 retry failed: %r", exc2)

            def _cancel_task(key: str) -> None:
                t = voice_state.get(key)
                if t is not None and not t.done():
                    t.cancel()
                voice_state[key] = None

            def schedule_resume_report4(delay_ms: int, reason: str) -> None:
                _cancel_task("resume_task")
                gen = voice_state["gen"]

                async def _resume() -> None:
                    if delay_ms > 0:
                        await asyncio.sleep(delay_ms / 1000.0)
                    async with voice_lock:
                        if voice_state["always_on"] or (
                            self.config.mic_mode == "toggle"
                            and voice_state["active"]
                            and toggle_machine.phase == "streaming"
                            and gen == voice_state["gen"]
                        ):
                            await write_report4(True, reason)

                voice_state["resume_task"] = asyncio.create_task(_resume())

            async def start_voice(reason: str) -> None:
                async with voice_lock:
                    if voice_state["active"]:
                        return
                    _cancel_task("stop_task")
                    _cancel_task("resume_task")
                    voice_state["gen"] += 1
                    voice_state["active"] = True
                    voice_state["started_wall"] = time.monotonic()
                    voice_state["last_audio_wall"] = 0.0
                    voice_state["last_seq_byte"] = None
                    preset = self.config.get_active_voice_preset()
                    voice_state["preset"] = preset
                    self._set_state(status="recording", last_key_event=f"voice:start({reason})")
                    self._emit_raw_key("kbd:0x3E", True, reason)
                    if self.audio_bridge is not None:
                        self.audio_bridge.start_utterance()
                    await write_report4(True, reason)
                    if not self.inspect_keys:
                        await asyncio.to_thread(self.input_injector.on_voice_start, preset)

            async def finish_voice(gen: int, delay_ms: int, reason: str) -> None:
                if delay_ms > 0:
                    await asyncio.sleep(delay_ms / 1000.0)
                async with voice_lock:
                    if gen != voice_state["gen"] or not voice_state["active"]:
                        return
                    _cancel_task("resume_task")
                    preset = voice_state["preset"] or self.config.get_active_voice_preset()
                    voice_state["active"] = False
                    voice_state["stop_task"] = None
                    voice_state["physical_down"] = False
                    toggle_machine.mark_stopped(time.monotonic())
                    if voice_state["mic_enabled"] and not voice_state["always_on"]:
                        await write_report4(False, reason)
                    if self.audio_bridge is not None and not voice_state["always_on"]:
                        self.audio_bridge.end_utterance()
                    if not self.inspect_keys:
                        await asyncio.to_thread(self.input_injector.on_voice_stop, preset)
                    self._emit_raw_key("kbd:0x3E", False, reason)
                    self._set_state(
                        status="always_on" if voice_state["always_on"] else "connected",
                        last_key_event=f"voice:stop({reason})",
                    )

            def schedule_voice_stop(reason: str, immediate: bool = False) -> None:
                if not voice_state["active"]:
                    return
                existing = voice_state.get("stop_task")
                if existing is not None and not existing.done() and not immediate:
                    return
                if existing is not None and not existing.done() and immediate:
                    existing.cancel()
                gen = voice_state["gen"]
                preset = voice_state["preset"] or self.config.get_active_voice_preset()
                delay = 0 if immediate else int(preset.get("tail_ms", 250))
                voice_state["stop_task"] = asyncio.create_task(finish_voice(gen, delay, reason))

            async def toggle_always_on_hotkey(reason: str) -> None:
                async with voice_lock:
                    preset = self.config.get_active_voice_preset()
                    if preset.get("mode") == "audio_only" or not preset.get("keys"):
                        self._emit_raw_key("kbd:0x3E", True, reason)
                        return
                    if not voice_state["always_on_hotkey"]:
                        voice_state["always_on_hotkey"] = True
                        voice_state["always_on_preset"] = preset
                        self._set_state(status="recording", last_key_event=f"always_on:hotkey_on({reason})")
                        self._emit_raw_key("kbd:0x3E", True, reason)
                        if not self.inspect_keys:
                            await asyncio.to_thread(self.input_injector.on_voice_start, preset)
                    else:
                        voice_state["always_on_hotkey"] = False
                        prev_p = voice_state["always_on_preset"] or preset
                        voice_state["always_on_preset"] = None
                        if not self.inspect_keys:
                            await asyncio.to_thread(self.input_injector.on_voice_stop, prev_p)
                        self._emit_raw_key("kbd:0x3E", False, reason)
                        self._set_state(status="always_on", last_key_event=f"always_on:hotkey_off({reason})")

            async def sync_mic_mode() -> None:
                mode = self.config.mic_mode
                async with voice_lock:
                    _cancel_task("stop_task")
                    _cancel_task("resume_task")
                    toggle_machine.reset()
                    voice_state["physical_down"] = False
                    if mode == "always_on":
                        if voice_state["active"]:
                            prev_p = voice_state["preset"] or self.config.get_active_voice_preset()
                            voice_state["active"] = False
                            if not self.inspect_keys:
                                await asyncio.to_thread(self.input_injector.on_voice_stop, prev_p)
                        if not voice_state["always_on"]:
                            voice_state["always_on"] = True
                            voice_state["started_wall"] = time.monotonic()
                            voice_state["last_audio_wall"] = 0.0
                            voice_state["last_seq_byte"] = None
                            if self.audio_bridge is not None:
                                self.audio_bridge.start_utterance()
                            await write_report4(True, "always_on_start")
                        self._set_state(
                            status="recording" if voice_state["always_on_hotkey"] else "always_on",
                            last_key_event="mic_mode:always_on",
                        )
                    else:
                        was_always_on = voice_state["always_on"]
                        voice_state["always_on"] = False
                        if voice_state["always_on_hotkey"]:
                            prev_p = voice_state["always_on_preset"] or self.config.get_active_voice_preset()
                            voice_state["always_on_hotkey"] = False
                            voice_state["always_on_preset"] = None
                            if not self.inspect_keys:
                                await asyncio.to_thread(self.input_injector.on_voice_stop, prev_p)
                        if voice_state["active"]:
                            prev_p = voice_state["preset"] or self.config.get_active_voice_preset()
                            voice_state["active"] = False
                            if not self.inspect_keys:
                                await asyncio.to_thread(self.input_injector.on_voice_stop, prev_p)
                        if was_always_on or voice_state["mic_enabled"]:
                            await write_report4(False, "mode_switch_off")
                            if self.audio_bridge is not None:
                                self.audio_bridge.end_utterance()
                        self._set_state(status="connected", last_key_event=f"mic_mode:{mode}")

            def on_voice_event(kind: str, reason: str, from_report5: bool = False) -> None:
                now = time.monotonic()
                mode = self.config.mic_mode
                if mode == "toggle":
                    action = toggle_machine.on_event(kind, now)
                    if action == "start":
                        asyncio.create_task(start_voice("toggle_on"))
                    elif action == "resume_mic":
                        schedule_resume_report4(60, "toggle_keep_mic")
                    elif action == "stop":
                        _cancel_task("resume_task")
                        schedule_voice_stop("toggle_off")
                    return

                if mode == "always_on":
                    if kind == "down":
                        if voice_state["physical_down"] or (now - voice_state["always_on_last_tap_wall"]) < 0.30:
                            return
                        voice_state["physical_down"] = True
                        voice_state["always_on_last_tap_wall"] = now
                        asyncio.create_task(toggle_always_on_hotkey(reason))
                    else:
                        if voice_state["physical_down"]:
                            voice_state["physical_down"] = False
                            schedule_resume_report4(60, "always_on_key_release_resume")
                        elif from_report5 and (now - voice_state["always_on_last_tap_wall"]) >= 0.30:
                            # Firmware sends rid=5:00 directly when tapping voice key while streaming.
                            voice_state["always_on_last_tap_wall"] = now
                            asyncio.create_task(toggle_always_on_hotkey("report5_00_while_streaming"))
                            schedule_resume_report4(60, "always_on_key_release_resume")
                    return

                # Default: hold mode
                if kind == "down":
                    if voice_state["physical_down"]:
                        return
                    voice_state["physical_down"] = True
                    asyncio.create_task(start_voice(reason))
                else:
                    if not voice_state["physical_down"]:
                        return
                    voice_state["physical_down"] = False
                    schedule_voice_stop(reason)

            def handle_audio_frame(frame: bytes) -> None:
                voice_state["last_audio_wall"] = time.monotonic()
                seq_b = frame[1]
                prev_seq = voice_state["last_seq_byte"]
                drops = 0
                if prev_seq is not None and prev_seq in H2_SEQ and seq_b in H2_SEQ:
                    step = (H2_SEQ.index(seq_b) - H2_SEQ.index(prev_seq)) % 4
                    if step == 0:
                        step = 4
                    drops = step - 1
                voice_state["last_seq_byte"] = seq_b
                self.state.frames_total += 1
                self.state.drops_total += drops
                if self.audio_bridge is not None:
                    self.audio_bridge.feed_msbc_frame(frame)

            def make_cb(rid: Optional[int], rtype: Optional[int]):
                def cb(value: bytes) -> None:
                    raw = bytes(value)
                    # Voice control report (rid=5)
                    if rid == HID_MSBC_CONTROL_REPORT and raw:
                        if self.config.log_raw_keys or self.inspect_keys:
                            self.logger.info("VOICE_CTRL rid=5 val=0x%02X mode=%s phase=%s", raw[0], self.config.mic_mode, toggle_machine.phase)
                        if raw[0] == 1:
                            on_voice_event("down", "report5_01", from_report5=True)
                        elif raw[0] == 0:
                            on_voice_event("up", "report5_00", from_report5=True)
                        return

                    # mSBC audio reports (direct 60B or 3x20B fallback across 6/7/8)
                    if rid in HID_MSBC_AUDIO_REPORTS or (len(raw) >= 59 and raw[0] == 0x01 and raw[2] == MSBC_SYNCWORD):
                        if len(raw) >= 59 and raw[0] == 0x01 and raw[1] in H2_SEQ and raw[2] == MSBC_SYNCWORD:
                            handle_audio_frame(raw[:60])
                        elif rid in HID_MSBC_AUDIO_REPORTS and len(raw) == 20:
                            if rid == 6:
                                pending_20b.clear()
                                pending_20b[6] = raw
                            elif rid == 7 and 6 in pending_20b:
                                pending_20b[7] = raw
                            elif rid == 8 and 6 in pending_20b and 7 in pending_20b:
                                frame = pending_20b[6] + pending_20b[7] + raw
                                pending_20b.clear()
                                if frame[0] == 0x01 and frame[1] in H2_SEQ and frame[2] == MSBC_SYNCWORD:
                                    handle_audio_frame(frame)
                            else:
                                pending_20b.clear()
                        return

                    # Standard keyboard HID report (rid=1)
                    if rid == 1 or (rtype == 1 and len(raw) == 8):
                        cur_all = {u for u in raw[2:] if u != 0}
                        voice_down = KBD_VOICE_USAGE in cur_all
                        if voice_down:
                            on_voice_event("down", "kbd_0x3E", from_report5=False)
                        elif len(cur_all) == 0 and (voice_state["physical_down"] or (self.config.mic_mode == "toggle" and toggle_machine.phase == "starting_hold")):
                            on_voice_event("up", "kbd_release", from_report5=False)

                        cur_non_voice = {u for u in cur_all if u != KBD_VOICE_USAGE}
                        pressed = cur_non_voice - prev_kbd
                        released = prev_kbd - cur_non_voice
                        prev_kbd.clear()
                        prev_kbd.update(cur_non_voice)

                        for u in sorted(pressed):
                            tok = f"kbd:0x{u:02X}"
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info("KEY_DOWN %s raw=%s", tok, raw.hex(" "))
                            self._set_state(last_key_event=f"down:{tok}")
                            self._emit_raw_key(tok, True, raw.hex(" "))
                            if not self.inspect_keys and self.config.enable_key_mapping:
                                asyncio.create_task(
                                    asyncio.to_thread(
                                        self.input_injector.on_button_press,
                                        tok,
                                        self.config.button_mappings,
                                    )
                                )
                        for u in sorted(released):
                            tok = f"kbd:0x{u:02X}"
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info("KEY_UP   %s", tok)
                            self._emit_raw_key(tok, False, "")
                            if not self.inspect_keys and self.config.enable_key_mapping:
                                self.input_injector.on_button_release(tok)
                        return

                    # Consumer Control report (rid=241 / 0xF1)
                    if rid == HID_CONSUMER_REPORT:
                        cur_cc = decode_consumer_report(raw)
                        pressed = cur_cc - prev_cc
                        released = prev_cc - cur_cc
                        prev_cc.clear()
                        prev_cc.update(cur_cc)
                        for u in sorted(pressed):
                            tok = f"cc:0x{u:04X}"
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info("CC_DOWN  %s raw=%s", tok, raw.hex(" "))
                            self._set_state(last_key_event=f"down:{tok}")
                            self._emit_raw_key(tok, True, raw.hex(" "))
                            if not self.inspect_keys and self.config.enable_key_mapping:
                                asyncio.create_task(
                                    asyncio.to_thread(
                                        self.input_injector.on_button_press,
                                        tok,
                                        self.config.button_mappings,
                                    )
                                )
                        for u in sorted(released):
                            tok = f"cc:0x{u:04X}"
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info("CC_UP    %s", tok)
                            self._emit_raw_key(tok, False, "")
                            if not self.inspect_keys and self.config.enable_key_mapping:
                                self.input_injector.on_button_release(tok)
                        return

                    # Log unexpected reports only in inspect mode
                    if self.inspect_keys:
                        self.logger.info(
                            "OTHER_REPORT rid=%s rtype=%s (%dB): %s", rid, rtype, len(raw), raw.hex(" ")
                        )

                return cb

            for ch, rid, rtype in report_chars:
                try:
                    await peer.subscribe(ch, make_cb(rid, rtype))
                except Exception as exc:
                    self.logger.warning("Subscribe failed h=0x%04X rid=%s: %r", ch.handle, rid, exc)

            if battery_char is not None and (battery_char.properties & Characteristic.Properties.NOTIFY):
                try:
                    await peer.subscribe(
                        battery_char,
                        lambda v: self._set_state(battery_pct=int(v[0])) if v else None,
                    )
                except Exception:
                    pass

            self._set_state(status="connected", battery_pct=battery_pct, last_error="")
            self.logger.info(
                "Remote READY: subscribed=%d report4=%s battery=%s%% mic_mode=%s",
                len(report_chars),
                report4_char is not None,
                battery_pct,
                self.config.mic_mode,
            )
            await sync_mic_mode()

            # Active session loop with live mode switching & keepalive/stuck-voice watchdog
            while (
                not disconnected_event.is_set()
                and not self._stop_event.is_set()
                and not self._reconnect_event.is_set()
            ):
                if deadline and time.monotonic() >= deadline:
                    break
                if self._mode_change_event is not None and self._mode_change_event.is_set():
                    self._mode_change_event.clear()
                    await sync_mic_mode()
                await asyncio.sleep(0.5)
                now = time.monotonic()
                if voice_state["always_on"]:
                    last_aud = voice_state["last_audio_wall"]
                    gap = (now - last_aud) if last_aud > 0 else (now - voice_state["started_wall"])
                    threshold = 1.2 if last_aud > 0 else 1.5
                    if gap > threshold and (now - voice_state["last_keepalive_wall"]) >= 2.5:
                        await write_report4(True, "always_on_keepalive")
                elif voice_state["active"]:
                    elapsed = now - voice_state["started_wall"]
                    last_aud = voice_state["last_audio_wall"]
                    if self.config.mic_mode == "toggle":
                        if elapsed > float(self.config.toggle_max_seconds):
                            self.logger.warning("Watchdog: toggle voice exceeded %.1fs; forcing stop", elapsed)
                            toggle_machine.phase = "stopping"
                            schedule_voice_stop("watchdog_toggle_max", immediate=True)
                        elif (
                            toggle_machine.phase == "streaming"
                            and last_aud > 0
                            and (now - last_aud) > 1.2
                            and (now - voice_state["last_keepalive_wall"]) >= 2.5
                        ):
                            await write_report4(True, "toggle_keepalive")
                    else:
                        if elapsed > float(self.config.max_voice_seconds):
                            self.logger.warning("Watchdog: voice exceeded %.1fs; forcing stop", elapsed)
                            schedule_voice_stop("watchdog_max_duration", immediate=True)
                        elif last_aud > 0 and (now - last_aud) > 3.0:
                            self.logger.warning("Watchdog: no audio for 3.0s; forcing stop")
                            schedule_voice_stop("watchdog_audio_gap", immediate=True)

            # Clean teardown of any active voice/always-on session
            _cancel_task("stop_task")
            _cancel_task("resume_task")
            if voice_state["active"] or voice_state["always_on"] or voice_state["mic_enabled"]:
                if not disconnected_event.is_set() and voice_state["mic_enabled"]:
                    await write_report4(False, "session_teardown")
                if self.audio_bridge is not None:
                    self.audio_bridge.end_utterance()
                voice_state["active"] = False
                voice_state["always_on"] = False
                voice_state["always_on_hotkey"] = False
        finally:
            self.input_injector.release_all_held()
            if not disconnected_event.is_set():
                try:
                    await connection.disconnect()
                except Exception:
                    pass
