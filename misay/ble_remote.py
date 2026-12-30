"""Persistent direct USB-HCI BLE bridge for Xiaomi TV 4S remote (2717:32B8)."""

from __future__ import annotations

from misay import ensure_libusb_dll

import asyncio
import json
import logging
import sys
import threading
import time
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Set

_BUMBLE_IMPORT_ERROR: Optional[ImportError] = None
try:
    from bumble import hci
    from bumble.core import AdvertisingData, CommandTimeoutError, UUID
    from bumble.device import ConnectionParametersPreferences, Device, Peer
    from bumble.gatt import Characteristic
    from bumble.keys import JsonKeyStore
    from bumble.pairing import PairingConfig, PairingDelegate
    from bumble.transport import open_transport
    from bumble.transport.common import TransportLostError
except ImportError as _exc:
    _BUMBLE_IMPORT_ERROR = _exc
    hci = None  # type: ignore[assignment]
    AdvertisingData = None  # type: ignore[assignment]
    CommandTimeoutError = None  # type: ignore[assignment]
    UUID = None  # type: ignore[assignment]
    ConnectionParametersPreferences = None  # type: ignore[assignment]
    Device = None  # type: ignore[assignment]
    Peer = None  # type: ignore[assignment]
    Characteristic = None  # type: ignore[assignment]
    JsonKeyStore = None  # type: ignore[assignment]
    PairingConfig = None  # type: ignore[assignment]
    PairingDelegate = None  # type: ignore[assignment]
    open_transport = None  # type: ignore[assignment]
    TransportLostError = None  # type: ignore[assignment]

from misay.atvv_protocol import (
    ATVV_AUDIO_UUID,
    ATVV_CONTROL_UUID,
    ATVV_SERVICE_UUID,
    ATVV_TX_UUID,
    BATTERY_LEVEL_STATUS_UUID,
    DIS_FIRMWARE_REV_UUID,
    DIS_MODEL_NUMBER_UUID,
    DIS_SERVICE_UUID,
    AtvvSessionController,
    parse_battery_level_status,
)
from misay.audio_bridge import H2_SEQ, VirtualMicBridge
from misay.config import MisayConfig, save_config
from misay.input_injector import InputInjector
from misay.plugins.loader import load_remote_profiles, select_best_remote_profile
from misay.proc_utils import run_hidden
from misay.rtk_v2_firmware import ensure_controller_firmware
from misay import winusb_manager

TARGET_NAME_KEYWORDS = ("小米", "mi rc", "xiaomi")
_H2_SEQ_INDEX = {b: i for i, b in enumerate(H2_SEQ)}

HID_SERVICE_UUID = UUID.from_16_bits(0x1812) if UUID is not None else None
BATTERY_SERVICE_UUID = UUID.from_16_bits(0x180F) if UUID is not None else None
REPORT_MAP_UUID = UUID.from_16_bits(0x2A4B) if UUID is not None else None
REPORT_UUID = UUID.from_16_bits(0x2A4D) if UUID is not None else None
REPORT_REF_UUID = UUID.from_16_bits(0x2908) if UUID is not None else None
BATTERY_LEVEL_UUID = UUID.from_16_bits(0x2A19) if UUID is not None else None

HID_MSBC_ENABLE_REPORT = 4
HID_MSBC_CONTROL_REPORT = 5
HID_MSBC_AUDIO_REPORTS = (6, 7, 8)
HID_CONSUMER_REPORT = 241
KBD_VOICE_USAGE = 0x3E


class _NoWinUsbDongleError(RuntimeError):
    """Raised when no Bluetooth USB dongle has been bound to WinUSB yet."""


class _TransportLostError(RuntimeError):
    """Raised when the underlying USB-HCI transport disconnects or dies."""


class _DongleDisconnectedError(RuntimeError):
    """Raised when the configured WinUSB dongle is currently unplugged."""


class _DongleNeedsTakeoverError(RuntimeError):
    """Raised when the dongle returned as an OEM/inbox driver (e.g. new USB port)."""


@dataclass
class RemoteState:
    status: str = "starting"  # starting | unconfigured | scanning | connecting | connected | recording | always_on | paused | error
    battery_pct: Optional[int] = None
    last_error: str = ""
    frames_total: int = 0
    drops_total: int = 0
    last_key_event: str = ""
    device_name: str = ""
    remote_model: str = ""
    remote_model_label: str = ""
    hardware_code: str = ""
    dis_model_number: str = ""
    dis_firmware_rev: str = ""
    voice_protocol: str = ""
    power_state: str = "unknown"  # unknown | on_battery | charging | external_power
    transport_mode: str = ""  # usb_hci | corebluetooth_atvv | corebluetooth_hid
    hid_keys_available: bool = True
    capabilities: Dict[str, Any] = field(default_factory=dict)


def _uuid_norm(u) -> str:
    """Normalize Bumble UUID / int / string into lowercase 16-bit hex or 128-bit UUID string."""
    if isinstance(u, int):
        return f"0000{u:04x}-0000-1000-8000-00805f9b34fb"
    s = str(u).strip().lower()
    if s.startswith("0x"):
        try:
            val = int(s, 16)
            return f"0000{val:04x}-0000-1000-8000-00805f9b34fb"
        except ValueError:
            pass
    if len(s) == 4:
        try:
            int(s, 16)
            return f"0000{s}-0000-1000-8000-00805f9b34fb"
        except ValueError:
            pass
    if s.startswith("uuid-16:"):
        tail = s.split(":", 1)[1].strip()
        if len(tail) == 4:
            return f"0000{tail}-0000-1000-8000-00805f9b34fb"
    # Handle Bumble UUID string formats like "UUID-16:1812 (Human Interface Device)"
    if "uuid-16:" in s:
        import re

        m = re.search(r"uuid-16:([0-9a-f]{4})", s)
        if m:
            return f"0000{m.group(1)}-0000-1000-8000-00805f9b34fb"
    if "(" in s:
        s = s.split("(", 1)[0].strip()
    return s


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

    def on_event(
        self, kind: str, now: float, *, allow_up_start: bool = False
    ) -> Optional[str]:
        """Process 'down' (rid=5:01 or kbd 0x3E) or 'up' (rid=5:00 or kbd release).

        When Report 4 is already streaming (e.g. gesture_listen), Xiaomi 4S firmware
        emits rid=5:00 ('up') directly on voice press; pass allow_up_start=True in
        that case to transition idle -> streaming on the very first tap.

        Returns 'start', 'start_streaming', 'resume_mic', 'stop', or None.
        """
        if self.phase == "idle":
            if now < self.stopped_until:
                return None
            if kind == "down":
                self.phase = "starting_hold"
                return "start"
            if kind == "up" and allow_up_start:
                self.phase = "streaming"
                self.streaming_since = now
                return "start_streaming"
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
        acoustic_engine=None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.config = config
        self.audio_bridge = audio_bridge
        self.input_injector = input_injector
        self.inspect_keys = inspect_keys
        self.on_state_change = on_state_change
        self.on_raw_key = on_raw_key
        self.acoustic_engine = acoustic_engine
        self.logger = logger or logging.getLogger("misay.ble")
        self.state = RemoteState()
        self.remote_profiles = load_remote_profiles()
        self.active_profile = self.remote_profiles[0]
        self.logger.info(
            "Loaded %d remote profile(s); active='%s' (%s)",
            len(self.remote_profiles),
            self.active_profile.name,
            self.active_profile.source,
        )

        self._loop: Optional[asyncio.AbstractEventLoop] = None
        self._stop_event: Optional[asyncio.Event] = None
        self._reconnect_event: Optional[asyncio.Event] = None
        self._transport_reset_event: Optional[asyncio.Event] = None
        self._mode_change_event: Optional[asyncio.Event] = None
        self._wake_event: Optional[asyncio.Event] = None
        self._driver_paused_sync = threading.Event()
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
            if any(
                k in kwargs
                for k in (
                    "status",
                    "battery_pct",
                    "last_error",
                    "device_name",
                    "remote_model",
                    "power_state",
                    "voice_protocol",
                    "transport_mode",
                    "hid_keys_available",
                )
            ):
                try:
                    self.on_state_change(self.state)
                except Exception:
                    pass

    def _signal_event(self, event: Optional[asyncio.Event]) -> None:
        if self._loop and event:
            try:
                self._loop.call_soon_threadsafe(event.set)
            except RuntimeError:
                pass

    def _notify_wake(self) -> None:
        self._signal_event(self._wake_event)

    def request_stop(self) -> None:
        self._stop_requested = True
        self._signal_event(self._stop_event)
        self._signal_event(self._reconnect_event)
        self._notify_wake()

    def request_reconnect(self, reset_transport: bool = False) -> None:
        if reset_transport:
            self._signal_event(self._transport_reset_event)
        self._signal_event(self._reconnect_event)
        self._notify_wake()

    def apply_mic_mode(self) -> None:
        """Signal the active BLE session to apply config.mic_mode immediately."""
        self._signal_event(self._mode_change_event)
        self._notify_wake()

    def apply_acoustic_gestures(self) -> None:
        """Apply updated acoustic gesture settings and re-evaluate silent Report 4 listening."""
        if self.acoustic_engine is not None:
            self.acoustic_engine.configure(self.config.acoustic_gestures)
        self._signal_event(self._mode_change_event)
        self._notify_wake()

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
        self.request_reconnect(reset_transport=True)

    def pause_for_driver_change(self, timeout: float = 5.0) -> None:
        """Close USB transport cleanly before WinUSB driver takeover/restore."""
        self._driver_pause_requested = True
        self._driver_paused_sync.clear()
        self._notify_wake()
        self.request_reconnect()
        if self._loop is not None and not self._stop_requested:
            self._driver_paused_sync.wait(timeout=timeout)

    def resume_after_driver_change(self) -> None:
        self._driver_pause_requested = False
        self._notify_wake()
        self.request_reconnect()

    @staticmethod
    def _format_session_error(exc: BaseException) -> str:
        return str(exc).strip() or type(exc).__name__

    @staticmethod
    def _is_transport_fatal_error(
        exc: BaseException, transport_lost: Optional[asyncio.Event] = None
    ) -> bool:
        if transport_lost is not None and transport_lost.is_set():
            return True
        if isinstance(exc, _TransportLostError):
            return True
        if TransportLostError is not None and isinstance(exc, TransportLostError):
            return True
        if CommandTimeoutError is not None and isinstance(exc, CommandTimeoutError):
            return True
        return type(exc).__name__ in (
            "TransportLostError",
            "CommandTimeoutError",
            "USBErrorNoDevice",
            "USBErrorIO",
            "USBErrorPipe",
            "USBErrorNotFound",
        )

    @staticmethod
    def _parse_moniker_vid_pid(moniker: str) -> tuple[str, str]:
        raw = (moniker or "").strip().lower()
        if raw.startswith("usb:"):
            raw = raw[4:]
        raw = raw.rstrip("!")
        for sep in ("/", "#", "+"):
            if sep in raw:
                raw = raw.split(sep, 1)[0]
        parts = raw.split(":")
        if len(parts) == 2 and len(parts[0]) == 4 and len(parts[1]) == 4:
            return parts[0], parts[1]
        return "", ""

    async def _close_transport_safely(self, transport, timeout: float = 5.0) -> None:
        if transport is None:
            return
        try:
            await asyncio.wait_for(transport.close(), timeout=timeout)
        except asyncio.TimeoutError:
            self.logger.warning("Timed out closing USB transport after %.1fs", timeout)
        except Exception as exc:
            self.logger.warning("Error closing USB transport: %r", exc)
            ev_thread = getattr(transport, "event_thread", None)
            thread_alive = bool(
                ev_thread is not None and getattr(ev_thread, "is_alive", lambda: False)()
            )
            if not thread_alive:
                for attr in ("device", "context"):
                    handle = getattr(transport, attr, None)
                    close_fn = getattr(handle, "close", None)
                    if callable(close_fn):
                        try:
                            close_fn()
                        except Exception:
                            pass

    def _sanitize_usb_bond_and_target(self) -> None:
        """Clear CoreBluetooth UUID target addresses and non-Bumble bond markers before USB-HCI use."""
        addr = (self.config.target_address or "").strip()
        if "-" in addr:
            self.logger.info("Clearing non-MAC CoreBluetooth target_address %r", addr)
            self.config.target_address = ""
            try:
                save_config(self.config)
            except Exception:
                pass
        bond_p = Path(self.config.bond_store_path)
        if bond_p.is_file():
            try:
                raw = json.loads(bond_p.read_text(encoding="utf-8"))
                if isinstance(raw, dict) and raw.get("transport") == "corebluetooth":
                    bond_p.unlink(missing_ok=True)
                    self.logger.info("Removed stale CoreBluetooth marker %s", bond_p)
            except Exception:
                pass

    async def _try_auto_adopt_macos_usb_dongle(self) -> bool:
        """Automatically switch to a newly plugged-in external USB BT dongle on macOS."""
        if sys.platform != "darwin":
            return False
        try:
            dongles = await asyncio.to_thread(winusb_manager.list_bluetooth_usb_dongles)
        except Exception:
            return False
        usb_devs = [
            d
            for d in dongles
            if d.get("is_winusb") and str(d.get("moniker", "")).startswith("usb:")
        ]
        if not usb_devs:
            return False
        chosen = usb_devs[0]
        self.config.usb_moniker = str(chosen["moniker"])
        self.config.dongle_instance_id = str(chosen.get("instance_id") or "")
        self._sanitize_usb_bond_and_target()
        try:
            save_config(self.config)
        except Exception:
            pass
        self.logger.info(
            "Auto-adopted plugged-in macOS USB Bluetooth dongle: %s (%s)",
            self.config.usb_moniker,
            self.config.dongle_instance_id,
        )
        return True

    async def _open_usb_hci(self):
        ensure_libusb_dll()
        self._sanitize_usb_bond_and_target()

        async def _try_open(target_moniker: str):
            candidates = [target_moniker]
            if not target_moniker.endswith("!"):
                candidates.append(target_moniker + "!")
            last_err = None
            for m in candidates:
                try:
                    self.logger.info("Opening USB HCI transport %r", m)
                    transport = await open_transport(m)
                    self.logger.info("Opened USB HCI transport %r OK", m)
                    return transport, None
                except Exception as exc:
                    self.logger.warning("open_transport(%r) failed: %r", m, exc)
                    last_err = exc
            return None, last_err

        moniker = (self.config.usb_moniker or "").strip()
        if not moniker:
            if sys.platform == "darwin":
                raise _NoWinUsbDongleError(
                    "尚未在 Misay 中选择蓝牙适配器，请先在「安装向导」第 2 步启用蓝牙适配器"
                )
            raise _NoWinUsbDongleError(
                "尚未在 Misay 中接管蓝牙适配器，请先在「安装向导」中选择蓝牙棒并点击接管"
            )

        transport, last_err = await _try_open(moniker)
        if transport is not None:
            return transport

        dongles = await asyncio.to_thread(winusb_manager.list_bluetooth_usb_dongles)
        cfg_vid, cfg_pid = self._parse_moniker_vid_pid(moniker)
        cfg_inst = (self.config.dongle_instance_id or "").strip().upper()
        same_device_winusb = next(
            (
                d
                for d in dongles
                if d.get("is_winusb")
                and str(d.get("moniker", "")).startswith("usb:")
                and cfg_vid
                and cfg_pid
                and str(d.get("vid", "")).lower() == cfg_vid
                and str(d.get("pid", "")).lower() == cfg_pid
                and (not cfg_inst or str(d.get("instance_id", "")).upper() == cfg_inst)
            ),
            None,
        )
        if same_device_winusb is not None:
            if not (self._stop_event is not None and self._stop_event.is_set()) and not self._driver_pause_requested:
                if self._stop_event is not None:
                    await self._wait_wake_or_stop(0.5)
                else:
                    await asyncio.sleep(0.5)
            retry_transport, retry_err = await _try_open(moniker)
            if retry_transport is not None:
                return retry_transport
            raise RuntimeError(f"蓝牙适配器已插入但无法打开 USB 接口: {retry_err or last_err}")

        if cfg_vid and cfg_pid:
            vid_pid_match = next(
                (
                    d
                    for d in dongles
                    if str(d.get("vid", "")).lower() == cfg_vid
                    and str(d.get("pid", "")).lower() == cfg_pid
                ),
                None,
            )
            if vid_pid_match is not None:
                if not vid_pid_match.get("is_winusb"):
                    raise _DongleNeedsTakeoverError(
                        "检测到蓝牙棒已恢复为系统原厂驱动（可能更换了 USB 口），请在「安装向导」重新点击接管"
                    )
                raise _DongleNeedsTakeoverError(
                    "检测到蓝牙棒更换了 USB 接口，请在「安装向导」重新点击启用"
                    if sys.platform == "darwin"
                    else "检测到蓝牙棒更换了 USB 接口，请在「安装向导」重新点击接管"
                )

        if dongles or sys.platform == "win32":
            raise _DongleDisconnectedError(
                "未检测到已接管的蓝牙棒（可能已拔出），插回后将自动恢复…"
            )

        raise RuntimeError(f"Failed to open USB HCI transport: {last_err}")

    def _restart_dongle(self) -> None:
        if sys.platform != "win32":
            return
        inst = self.config.dongle_instance_id
        if not inst:
            return
        self.logger.warning("Restarting WinUSB dongle node via pnputil: %s", inst)
        try:
            res = run_hidden(
                ["pnputil.exe", "/restart-device", inst],
                capture_output=True,
                text=True,
                encoding="mbcs" if sys.platform == "win32" else "utf-8",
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

        bd_resp = await asyncio.wait_for(
            device.host.send_command(
                hci.HCI_Read_BD_ADDR_Command(), check_result=False
            ),
            timeout=5.0,
        )
        self.logger.info("Controller ready: bd_addr=%s", bd_resp.return_parameters.bd_addr)

    async def _wait_wake_or_stop(self, timeout: float) -> None:
        assert self._stop_event is not None
        waiters = [asyncio.create_task(self._stop_event.wait())]
        if self._wake_event is not None:
            waiters.append(asyncio.create_task(self._wake_event.wait()))
        _, pending = await asyncio.wait(
            waiters, timeout=timeout, return_when=asyncio.FIRST_COMPLETED
        )
        for p in pending:
            p.cancel()
        if pending:
            await asyncio.gather(*pending, return_exceptions=True)

    async def run_forever(self, max_runtime_sec: Optional[float] = None) -> None:
        use_cb = (
            sys.platform == "darwin"
            and (self.config.usb_moniker or "").strip().lower() == "corebluetooth:builtin"
        )
        if _BUMBLE_IMPORT_ERROR is not None and not use_cb:
            raise RuntimeError("bumble is required to run BleRemoteBridge") from _BUMBLE_IMPORT_ERROR
        ensure_libusb_dll()
        self._loop = asyncio.get_running_loop()
        self._stop_event = asyncio.Event()
        self._reconnect_event = asyncio.Event()
        self._transport_reset_event = asyncio.Event()
        self._mode_change_event = asyncio.Event()
        self._wake_event = asyncio.Event()
        if self._stop_requested:
            self._stop_event.set()

        deadline = time.monotonic() + max_runtime_sec if max_runtime_sec else None
        backoff_s = 2.0
        hotplug_backoff_s = 1.5
        logged_unconfigured = False

        while not self._stop_event.is_set():
            if deadline and time.monotonic() >= deadline:
                break
            if self._driver_pause_requested:
                self._set_state(status="paused", last_error="")
                self._driver_paused_sync.set()
                self._wake_event.clear()
                if not self._driver_pause_requested or self._stop_event.is_set():
                    continue
                await self._wait_wake_or_stop(0.5)
                continue
            self._driver_paused_sync.clear()
            if (
                sys.platform == "darwin"
                and (self.config.usb_moniker or "").strip().lower() == "corebluetooth:builtin"
            ):
                from misay.mac_ble_corebluetooth import (
                    CoreBluetoothHidBlockedError,
                    run_corebluetooth_session,
                )

                self._transport_reset_event.clear()
                self._reconnect_event.clear()
                try:
                    await run_corebluetooth_session(self, deadline)
                    backoff_s = 2.0
                except asyncio.CancelledError:
                    break
                except CoreBluetoothHidBlockedError as exc:
                    self.logger.warning("CoreBluetooth blocked 0x1812: %s", exc)
                    self._sanitize_usb_bond_and_target()
                    self._set_state(status="error", battery_pct=None, last_error=str(exc))
                    self._reconnect_event.clear()
                    self._transport_reset_event.clear()
                    while (
                        not self._stop_event.is_set()
                        and not self._driver_pause_requested
                        and not self._reconnect_event.is_set()
                        and not self._transport_reset_event.is_set()
                        and (self.config.usb_moniker or "").strip().lower() == "corebluetooth:builtin"
                    ):
                        if deadline and time.monotonic() >= deadline:
                            break
                        if await self._try_auto_adopt_macos_usb_dongle():
                            break
                        if self._wake_event is not None:
                            self._wake_event.clear()
                        await self._wait_wake_or_stop(2.0)
                except Exception as exc:
                    err_text = self._format_session_error(exc)
                    self.logger.warning("CoreBluetooth session error: %r", exc)
                    self._set_state(status="error", battery_pct=None, last_error=err_text)
                    if self._wake_event is not None:
                        self._wake_event.clear()
                    await self._wait_wake_or_stop(backoff_s)
                    backoff_s = min(10.0, backoff_s * 1.6)
                finally:
                    self.input_injector.release_all_held()
                continue
            transport = None
            host_flush_cleanup = None
            try:
                if not logged_unconfigured:
                    self._set_state(status="starting", last_error="")
                self._transport_reset_event.clear()
                Path(self.config.bond_store_path).parent.mkdir(parents=True, exist_ok=True)
                transport = await self._open_usb_hci()
                logged_unconfigured = False

                transport_lost = asyncio.Event()

                def _mark_transport_lost(*_args) -> None:
                    if not transport_lost.is_set():
                        transport_lost.set()
                        self._notify_wake()

                source_term = getattr(getattr(transport, "source", None), "terminated", None)
                if (
                    source_term is not None
                    and hasattr(source_term, "done")
                    and hasattr(source_term, "add_done_callback")
                ):
                    if source_term.done():
                        _mark_transport_lost()
                    else:
                        source_term.add_done_callback(_mark_transport_lost)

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
                if transport_lost.is_set():
                    raise _TransportLostError("蓝牙适配器在初始化期间断开")

                # Attach host 'flush' listener strictly AFTER _init_controller() because
                # device.power_on() calls host.reset() which emits 'flush'.
                host_obj = getattr(device, "host", None)
                if host_obj is not None and hasattr(host_obj, "on"):
                    host_obj.on("flush", _mark_transport_lost)
                    if hasattr(host_obj, "remove_listener"):
                        host_flush_cleanup = lambda h=host_obj, cb=_mark_transport_lost: h.remove_listener(
                            "flush", cb
                        )

                backoff_s = 2.0
                hotplug_backoff_s = 1.5

                while (
                    not self._stop_event.is_set()
                    and not self._driver_pause_requested
                    and not self._transport_reset_event.is_set()
                ):
                    if deadline and time.monotonic() >= deadline:
                        break
                    if transport_lost.is_set():
                        raise _TransportLostError("蓝牙适配器 USB 连接已断开")
                    self._reconnect_event.clear()
                    try:
                        await self._run_single_session(device, keystore, deadline, transport_lost)
                    except (Exception, asyncio.CancelledError) as exc:
                        if self._stop_event.is_set():
                            raise
                        if self._driver_pause_requested or self._transport_reset_event.is_set():
                            break
                        if self._is_transport_fatal_error(exc, transport_lost):
                            raise _TransportLostError(
                                f"蓝牙适配器通信中断 ({self._format_session_error(exc)})"
                            ) from exc
                        err_msg = self._format_session_error(exc)
                        self.logger.warning("BLE session error: %r", exc)
                        self._set_state(status="scanning", last_error=err_msg)
                        if self._wake_event is not None:
                            self._wake_event.clear()
                        if (
                            not self._stop_event.is_set()
                            and not self._driver_pause_requested
                            and not self._transport_reset_event.is_set()
                            and not transport_lost.is_set()
                        ):
                            await self._wait_wake_or_stop(1.0)
                    finally:
                        self.input_injector.release_all_held()

            except asyncio.CancelledError:
                break
            except _NoWinUsbDongleError:
                if not logged_unconfigured:
                    self.logger.info("No WinUSB Bluetooth dongle configured yet; waiting for Setup Wizard.")
                    logged_unconfigured = True
                self._set_state(status="unconfigured", last_error="")
                if self._wake_event is not None and not self._stop_event.is_set() and not self._driver_pause_requested:
                    self._wake_event.clear()
                if not self._stop_event.is_set() and not self._driver_pause_requested:
                    wait_s = 2.0 if sys.platform == "darwin" else 15.0
                    await self._wait_wake_or_stop(wait_s)
            except _TransportLostError as exc:
                self.logger.warning("USB-HCI transport lost (%s); reopening controller...", exc)
                self._set_state(
                    status="error",
                    battery_pct=None,
                    last_error="蓝牙适配器连接已断开，正在自动重连并重新初始化…",
                )
                await self._close_transport_safely(transport)
                transport = None
                if self._wake_event is not None and not self._stop_event.is_set() and not self._driver_pause_requested:
                    self._wake_event.clear()
                if not self._stop_event.is_set() and not self._driver_pause_requested:
                    await self._wait_wake_or_stop(0.6)
            except (_DongleDisconnectedError, _DongleNeedsTakeoverError) as exc:
                self.logger.warning("USB-HCI dongle unavailable: %s", exc)
                self._set_state(status="error", battery_pct=None, last_error=str(exc))
                await self._close_transport_safely(transport)
                transport = None
                if self._wake_event is not None and not self._stop_event.is_set() and not self._driver_pause_requested:
                    self._wake_event.clear()
                if not self._stop_event.is_set() and not self._driver_pause_requested:
                    await self._wait_wake_or_stop(hotplug_backoff_s)
                hotplug_backoff_s = min(3.0, hotplug_backoff_s + 0.5)
            except Exception as exc:
                if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) and not str(exc).strip():
                    err_text = "蓝牙控制器响应超时，正在自动重启接口…"
                else:
                    err_text = str(exc).strip() or type(exc).__name__
                self.logger.error("USB-HCI controller error: %r", exc)
                self._set_state(status="error", battery_pct=None, last_error=err_text)
                await self._close_transport_safely(transport)
                transport = None
                if not self._driver_pause_requested:
                    await asyncio.to_thread(self._restart_dongle)
                if self._wake_event is not None and not self._stop_event.is_set() and not self._driver_pause_requested:
                    self._wake_event.clear()
                if not self._stop_event.is_set() and not self._driver_pause_requested:
                    await self._wait_wake_or_stop(backoff_s)
                backoff_s = min(10.0, backoff_s * 1.8)
            finally:
                if host_flush_cleanup is not None:
                    try:
                        host_flush_cleanup()
                    except Exception:
                        pass
                self.input_injector.release_all_held()
                await self._close_transport_safely(transport)
                if self._driver_pause_requested:
                    self._driver_paused_sync.set()

    async def _scan_for_target(
        self,
        device: Device,
        deadline: Optional[float],
        transport_lost: Optional[asyncio.Event] = None,
    ):
        assert self._stop_event is not None and self._reconnect_event is not None
        if transport_lost is not None and transport_lost.is_set():
            raise _TransportLostError("蓝牙适配器连接已断开")
        target_addr = self.config.target_address.upper().split("/")[0]
        found_event = asyncio.Event()
        found = {}

        def on_adv(adv):
            addr_bare = str(adv.address).upper().split("/")[0]
            name = _ad_name(adv)
            is_match = any(
                prof.match_advertisement(addr_bare, name, target_addr)
                for prof in self.remote_profiles
            )
            if is_match and adv.is_connectable and not found_event.is_set():
                found["addr"] = adv.address
                found["name"] = name
                found["rssi"] = adv.rssi
                found["profile"] = next(
                    (p for p in self.remote_profiles if p.match_advertisement(addr_bare, name, target_addr)),
                    self.active_profile,
                )
                found_event.set()

        self._set_state(status="scanning")
        self.logger.info("Scanning for Xiaomi remote %s ...", target_addr or "(auto by name)")
        device.on("advertisement", on_adv)
        try:
            try:
                await asyncio.wait_for(device.start_scanning(active=True), timeout=5.0)
            except (TimeoutError, asyncio.TimeoutError) as exc:
                raise _TransportLostError("启动蓝牙扫描命令超时") from exc
            while not found_event.is_set():
                if self._wake_event is not None:
                    self._wake_event.clear()
                if transport_lost is not None and transport_lost.is_set():
                    raise _TransportLostError("蓝牙适配器连接已断开")
                if self._transport_reset_event is not None and self._transport_reset_event.is_set():
                    return None
                if self._stop_event.is_set() or self._reconnect_event.is_set():
                    return None
                if deadline and time.monotonic() >= deadline:
                    return None
                waiters = [asyncio.create_task(found_event.wait())]
                if self._wake_event is not None:
                    waiters.append(asyncio.create_task(self._wake_event.wait()))
                if transport_lost is not None:
                    waiters.append(asyncio.create_task(transport_lost.wait()))
                _, pending = await asyncio.wait(
                    waiters, timeout=0.5, return_when=asyncio.FIRST_COMPLETED
                )
                for p in pending:
                    p.cancel()
                if pending:
                    await asyncio.gather(*pending, return_exceptions=True)
                if transport_lost is not None and transport_lost.is_set():
                    raise _TransportLostError("蓝牙适配器连接已断开")
        finally:
            device.remove_listener("advertisement", on_adv)
            if transport_lost is None or not transport_lost.is_set():
                try:
                    await asyncio.wait_for(device.stop_scanning(), timeout=3.0)
                except Exception:
                    pass

        self.logger.info(
            "Found remote addr=%s rssi=%s name=%r", found["addr"], found["rssi"], found["name"]
        )
        return found

    async def _run_single_session(
        self,
        device: Device,
        keystore: JsonKeyStore,
        deadline: Optional[float],
        transport_lost: Optional[asyncio.Event] = None,
    ) -> None:
        assert self._stop_event is not None and self._reconnect_event is not None

        def _is_transport_dead() -> bool:
            return transport_lost is not None and transport_lost.is_set()

        found = await self._scan_for_target(device, deadline, transport_lost)
        if found is None:
            return

        profile = found.get("profile") or self.active_profile
        self.active_profile = profile
        self._set_state(
            status="connecting",
            device_name=found.get("name", ""),
            power_state="unknown",
            dis_model_number="",
            dis_firmware_rev="",
            hid_keys_available=True,
        )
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
            if self._wake_event is not None:
                self._wake_event.set()

        connection.on("disconnection", on_disc)
        self.logger.info("Connected handle=0x%04X peer=%s", connection.handle, connection.peer_address)

        bg_tasks: Set[asyncio.Task] = set()
        key_dispatch_task: Optional[asyncio.Task] = None
        voice_state = None
        atvv_ctrl: Optional[AtvvSessionController] = None
        _cancel_task = None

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
            service_uuids = {_uuid_norm(s.uuid) for s in services}

            # Read Battery level & optional Battery Level Status (0x2BED charging state on 2 Pro)
            battery_pct: Optional[int] = None
            battery_char = None
            battery_status_char = None
            power_state = "unknown"
            dis_model_number = ""
            dis_firmware_rev = ""

            for svc in services:
                s_uuid = _uuid_norm(svc.uuid)
                if s_uuid == _uuid_norm(BATTERY_SERVICE_UUID or 0x180F):
                    chars = await peer.discover_characteristics(service=svc)
                    for ch in chars:
                        c_uuid = _uuid_norm(ch.uuid)
                        if c_uuid == _uuid_norm(BATTERY_LEVEL_UUID or 0x2A19):
                            battery_char = ch
                            try:
                                val = await peer.read_value(ch)
                                if val:
                                    battery_pct = int(val[0])
                                    self.logger.info("Remote battery: %d%%", battery_pct)
                            except Exception as exc:
                                self.logger.warning("Battery read err: %r", exc)
                        elif c_uuid == _uuid_norm(BATTERY_LEVEL_STATUS_UUID):
                            battery_status_char = ch
                            try:
                                val = await peer.read_value(ch)
                                parsed_ps = parse_battery_level_status(bytes(val)) if val else None
                                if parsed_ps:
                                    power_state = parsed_ps
                                    self.logger.info("Remote power state: %s", power_state)
                            except Exception as exc:
                                self.logger.debug("Battery status read skipped: %r", exc)
                elif s_uuid == _uuid_norm(DIS_SERVICE_UUID):
                    try:
                        chars = await peer.discover_characteristics(service=svc)
                        for ch in chars:
                            c_uuid = _uuid_norm(ch.uuid)
                            if c_uuid == _uuid_norm(DIS_MODEL_NUMBER_UUID):
                                val = await peer.read_value(ch)
                                dis_model_number = bytes(val).rstrip(b"\x00").decode("utf-8", errors="replace").strip()
                                self.logger.info("Remote DIS model_number=%r", dis_model_number)
                            elif c_uuid == _uuid_norm(DIS_FIRMWARE_REV_UUID):
                                val = await peer.read_value(ch)
                                dis_firmware_rev = bytes(val).rstrip(b"\x00").decode("utf-8", errors="replace").strip()
                                self.logger.info("Remote DIS firmware_rev=%r", dis_firmware_rev)
                    except Exception as exc:
                        self.logger.debug("DIS read skipped: %r", exc)

            # Re-select the exact RemoteProfile using GATT services + DIS model number
            profile = select_best_remote_profile(
                self.remote_profiles,
                service_uuids=service_uuids,
                dis_model=dis_model_number,
                device_name=found.get("name", ""),
                fallback=profile,
            )
            self.active_profile = profile
            is_atvv = profile.voice_protocol == "atvv" and ATVV_SERVICE_UUID in service_uuids
            self.logger.info(
                "Selected remote profile='%s' model=%s hw=%s protocol=%s dis=%r",
                profile.name,
                profile.model_id or profile.name,
                profile.hardware_code,
                "atvv" if is_atvv else profile.voice_protocol,
                dis_model_number,
            )

            hid_uuid_norm = _uuid_norm(profile.hid_service_uuid)
            hid_svcs = [s for s in services if _uuid_norm(s.uuid) == hid_uuid_norm]
            atvv_svcs = [s for s in services if _uuid_norm(s.uuid) == ATVV_SERVICE_UUID]
            if not hid_svcs and not atvv_svcs:
                raise RuntimeError(
                    f"0x{profile.hid_service_uuid:04X} HID and ATVV voice services not found on remote"
                )

            report_chars = []
            report4_char = None
            if hid_svcs:
                hid_chars = await peer.discover_characteristics(service=hid_svcs[0])
                # Feed raw 0x2A4B Report Map to profile before subscribing reports
                for ch in hid_chars:
                    if _uuid_norm(ch.uuid) == _uuid_norm(REPORT_MAP_UUID or 0x2A4B):
                        try:
                            rm_raw = await peer.read_value(ch)
                            if rm_raw:
                                profile.configure_hid_report_map(bytes(rm_raw))
                        except Exception as exc:
                            self.logger.debug("Report map read skipped: %r", exc)
                        break

                for ch in hid_chars:
                    if _uuid_norm(ch.uuid) != _uuid_norm(REPORT_UUID or 0x2A4D):
                        continue
                    descs = await peer.discover_descriptors(ch)
                    rid = None
                    rtype = None
                    for d in descs:
                        if _uuid_norm(d.type) == _uuid_norm(REPORT_REF_UUID or 0x2908):
                            try:
                                ref = await peer.read_value(d)
                                if len(ref) >= 2:
                                    rid, rtype = ref[0], ref[1]
                            except Exception:
                                pass
                    has_cccd = any(_uuid_norm(d.type) == _uuid_norm(0x2902) for d in descs)
                    if (
                        not is_atvv
                        and profile.mic_enable_report_id >= 0
                        and rid == profile.mic_enable_report_id
                        and (
                            ch.properties & Characteristic.Properties.WRITE
                            or ch.properties & Characteristic.Properties.WRITE_WITHOUT_RESPONSE
                        )
                    ):
                        report4_char = ch
                    if has_cccd or (ch.properties & Characteristic.Properties.NOTIFY):
                        report_chars.append((ch, rid, rtype))

            atvv_tx_char = None
            atvv_audio_char = None
            atvv_ctrl_char = None
            if is_atvv and atvv_svcs:
                atvv_chars = await peer.discover_characteristics(service=atvv_svcs[0])
                for ch in atvv_chars:
                    c_uuid = _uuid_norm(ch.uuid)
                    if c_uuid == ATVV_TX_UUID:
                        atvv_tx_char = ch
                    elif c_uuid == ATVV_AUDIO_UUID:
                        atvv_audio_char = ch
                    elif c_uuid == ATVV_CONTROL_UUID:
                        atvv_ctrl_char = ch

            # Session voice & key state
            voice_lock = asyncio.Lock()
            toggle_machine = ToggleKeyMachine()
            voice_state = {
                "active": False,
                "always_on": False,
                "always_on_hotkey": False,
                "always_on_preset": None,
                "always_on_last_tap_wall": 0.0,
                "gesture_listen": False,
                "gesture_started_wall": 0.0,
                "physical_down": False,
                "gen": 0,
                "preset": None,
                "started_wall": 0.0,
                "last_audio_wall": 0.0,
                "last_keepalive_wall": 0.0,
                "mic_enabled": False,
                "report4_enabling": False,
                "last_non_voice_release_wall": 0.0,
                "stop_task": None,
                "resume_task": None,
                "last_seq_byte": None,
            }
            fallback_decoder = None
            pending_20b = {}
            prev_tokens_by_group = {}
            key_queue: asyncio.Queue = asyncio.Queue()

            async def _key_dispatch_loop() -> None:
                while True:
                    kind, tok, mappings_snap = await key_queue.get()
                    try:
                        if kind == "down":
                            await asyncio.to_thread(
                                self.input_injector.on_button_press, tok, mappings_snap
                            )
                        else:
                            await asyncio.to_thread(
                                self.input_injector.on_button_release, tok
                            )
                    except Exception as exc:
                        self.logger.warning("Key dispatch err (%s %s): %r", kind, tok, exc)
                    finally:
                        key_queue.task_done()

            key_dispatch_task = asyncio.create_task(_key_dispatch_loop())

            def _spawn_task(coro) -> asyncio.Task:
                task = asyncio.create_task(coro)
                bg_tasks.add(task)
                task.add_done_callback(bg_tasks.discard)
                return task

            async def write_report4(enable: bool, reason: str) -> None:
                if report4_char is None or _is_transport_dead() or disconnected_event.is_set():
                    return
                _, cmd = profile.get_mic_enable_payload(enable)
                voice_state["report4_enabling"] = bool(enable)
                try:
                    await asyncio.wait_for(
                        peer.write_value(report4_char, cmd, with_response=True),
                        timeout=3.0,
                    )
                    voice_state["mic_enabled"] = enable
                    if enable:
                        voice_state["last_keepalive_wall"] = time.monotonic()
                    self.logger.info("REPORT4 enable=%s reason=%s OK", enable, reason)
                except Exception as exc:
                    if _is_transport_dead() or disconnected_event.is_set():
                        return
                    self.logger.warning("REPORT4 enable=%s failed (%r); retrying no-resp", enable, exc)
                    try:
                        await asyncio.wait_for(
                            peer.write_value(report4_char, cmd, with_response=False),
                            timeout=3.0,
                        )
                        voice_state["mic_enabled"] = enable
                        if enable:
                            voice_state["last_keepalive_wall"] = time.monotonic()
                    except Exception as exc2:
                        self.logger.warning("REPORT4 retry failed: %r", exc2)
                finally:
                    voice_state["report4_enabling"] = False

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
                        if voice_state["always_on"] or voice_state["gesture_listen"] or (
                            self.config.mic_mode == "toggle"
                            and voice_state["active"]
                            and toggle_machine.phase == "streaming"
                            and gen == voice_state["gen"]
                        ):
                            await write_report4(True, reason)

                voice_state["resume_task"] = _spawn_task(_resume())

            async def start_voice(reason: str, report4_delay_ms: int = 0) -> None:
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
                    if self.acoustic_engine is not None:
                        self.acoustic_engine.set_voice_active(True)
                    self._set_state(status="recording", last_key_event=f"voice:start({reason})")
                    self._emit_raw_key("kbd:0x3E", True, reason)
                    if self.audio_bridge is not None:
                        self.audio_bridge.start_utterance()
                    if report4_delay_ms > 0:
                        await asyncio.sleep(report4_delay_ms / 1000.0)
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
                    keep_mic = bool(voice_state["always_on"] or voice_state["gesture_listen"])
                    if voice_state["mic_enabled"] and not keep_mic:
                        await write_report4(False, reason)
                    if self.audio_bridge is not None and not voice_state["always_on"]:
                        self.audio_bridge.end_utterance()
                    if not self.inspect_keys:
                        await asyncio.to_thread(self.input_injector.on_voice_stop, preset)
                    if self.acoustic_engine is not None:
                        self.acoustic_engine.set_voice_active(False)
                    self._emit_raw_key("kbd:0x3E", False, reason)
                    self._set_state(
                        status="always_on" if voice_state["always_on"] else "connected",
                        last_key_event=f"voice:stop({reason})",
                    )
                    if voice_state["gesture_listen"] and not voice_state["always_on"]:
                        voice_state["gesture_started_wall"] = time.monotonic()
                        schedule_resume_report4(80, "gesture_listen_resume")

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
                voice_state["stop_task"] = _spawn_task(finish_voice(gen, delay, reason))

            async def toggle_always_on_hotkey(reason: str) -> None:
                async with voice_lock:
                    preset = self.config.get_active_voice_preset()
                    if preset.get("mode") == "audio_only" or not preset.get("keys"):
                        self._emit_raw_key("kbd:0x3E", True, reason)
                        return
                    if not voice_state["always_on_hotkey"]:
                        voice_state["always_on_hotkey"] = True
                        voice_state["always_on_preset"] = preset
                        if self.acoustic_engine is not None:
                            self.acoustic_engine.set_voice_active(True)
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
                        if self.acoustic_engine is not None:
                            self.acoustic_engine.set_voice_active(False)
                        self._emit_raw_key("kbd:0x3E", False, reason)
                        self._set_state(status="always_on", last_key_event=f"always_on:hotkey_off({reason})")

            async def sync_mic_mode() -> None:
                if is_atvv or not profile.supports_always_on_mic:
                    # ATVV remotes (RC001/RC003) only stream while holding the physical voice key;
                    # never write HID Report 4 or enable silent background gesture listening.
                    async with voice_lock:
                        if self.acoustic_engine is not None:
                            self.acoustic_engine.set_remote_listening(False)
                            self.acoustic_engine.set_voice_active(bool(voice_state["active"]))
                        self._set_state(
                            status="recording" if voice_state["active"] else "connected",
                            last_key_event=f"mic_mode:hold_only({profile.voice_protocol})",
                        )
                    return
                mode = self.config.mic_mode
                want_gesture = bool(
                    self.acoustic_engine is not None
                    and (self.config.acoustic_gestures or {}).get("enabled")
                    and mode != "always_on"
                )
                async with voice_lock:
                    _cancel_task("stop_task")
                    _cancel_task("resume_task")
                    toggle_machine.reset()
                    voice_state["physical_down"] = False
                    if mode == "always_on":
                        voice_state["gesture_listen"] = False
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
                            if not voice_state["mic_enabled"]:
                                await write_report4(True, "always_on_start")
                        if self.acoustic_engine is not None:
                            self.acoustic_engine.set_remote_listening(True)
                            self.acoustic_engine.set_voice_active(bool(voice_state["always_on_hotkey"]))
                        self._set_state(
                            status="recording" if voice_state["always_on_hotkey"] else "always_on",
                            last_key_event="mic_mode:always_on",
                        )
                    else:
                        was_always_on = voice_state["always_on"]
                        voice_state["always_on"] = False
                        voice_state["gesture_listen"] = want_gesture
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
                        if was_always_on and self.audio_bridge is not None:
                            self.audio_bridge.end_utterance()
                        if want_gesture:
                            voice_state["gesture_started_wall"] = time.monotonic()
                            if not voice_state["mic_enabled"]:
                                await write_report4(True, "gesture_listen_start")
                        elif was_always_on or voice_state["mic_enabled"]:
                            await write_report4(False, "mode_switch_off")
                            if self.audio_bridge is not None:
                                self.audio_bridge.end_utterance()
                        if self.acoustic_engine is not None:
                            self.acoustic_engine.set_remote_listening(want_gesture)
                            self.acoustic_engine.set_voice_active(False)
                        self._set_state(status="connected", last_key_event=f"mic_mode:{mode}")

            def on_voice_event(kind: str, reason: str, from_report5: bool = False) -> None:
                now = time.monotonic()
                mode = self.config.mic_mode
                mic_was_streaming = bool(
                    voice_state["mic_enabled"]
                    or voice_state["report4_enabling"]
                    or (voice_state["last_audio_wall"] > 0 and (now - voice_state["last_audio_wall"]) < 1.0)
                )
                if from_report5 and kind == "up":
                    voice_state["mic_enabled"] = False
                if mode == "toggle":
                    action = toggle_machine.on_event(
                        kind, now, allow_up_start=bool(from_report5 and mic_was_streaming)
                    )
                    if action == "start":
                        _spawn_task(start_voice("toggle_on"))
                    elif action == "start_streaming":
                        _spawn_task(start_voice("toggle_on_streaming", report4_delay_ms=60))
                    elif action == "resume_mic":
                        schedule_resume_report4(60, "toggle_keep_mic")
                    elif action == "stop":
                        _cancel_task("resume_task")
                        schedule_voice_stop("toggle_off")
                    elif from_report5 and kind == "up":
                        if toggle_machine.phase == "streaming" and voice_state["active"]:
                            schedule_resume_report4(60, "toggle_dedup_resume")
                        elif (
                            toggle_machine.phase == "idle"
                            and voice_state["gesture_listen"]
                            and not voice_state["active"]
                        ):
                            schedule_resume_report4(60, "gesture_listen_idle_resume")
                    return

                if mode == "always_on":
                    if kind == "down":
                        if voice_state["physical_down"] or (now - voice_state["always_on_last_tap_wall"]) < 0.30:
                            return
                        voice_state["physical_down"] = True
                        voice_state["always_on_last_tap_wall"] = now
                        _spawn_task(toggle_always_on_hotkey(reason))
                    else:
                        if voice_state["physical_down"]:
                            voice_state["physical_down"] = False
                            schedule_resume_report4(60, "always_on_key_release_resume")
                        elif from_report5 and (now - voice_state["always_on_last_tap_wall"]) >= 0.30:
                            # Firmware sends rid=5:00 directly when tapping voice key while streaming.
                            voice_state["always_on_last_tap_wall"] = now
                            _spawn_task(toggle_always_on_hotkey("report5_00_while_streaming"))
                            schedule_resume_report4(60, "always_on_key_release_resume")
                    return

                # Default: hold mode
                if kind == "down":
                    if voice_state["physical_down"]:
                        return
                    voice_state["physical_down"] = True
                    _spawn_task(start_voice(reason))
                else:
                    if (
                        voice_state["gesture_listen"]
                        and from_report5
                        and voice_state["active"]
                        and (now - voice_state["started_wall"]) < 0.25
                    ):
                        # Guard against spurious rid=5:00 emitted while Report 4 is streaming.
                        return
                    if not voice_state["physical_down"]:
                        return
                    voice_state["physical_down"] = False
                    schedule_voice_stop(reason)

            def handle_audio_frame(frame: bytes) -> None:
                nonlocal fallback_decoder
                if len(frame) < 2:
                    return
                voice_state["last_audio_wall"] = time.monotonic()
                seq_b = frame[1]
                prev_seq = voice_state["last_seq_byte"]
                drops = 0
                if prev_seq is not None:
                    prev_idx = _H2_SEQ_INDEX.get(prev_seq)
                    cur_idx = _H2_SEQ_INDEX.get(seq_b)
                    if prev_idx is not None and cur_idx is not None:
                        step = (cur_idx - prev_idx) % 4
                        if step == 0:
                            step = 4
                        drops = step - 1
                voice_state["last_seq_byte"] = seq_b
                self.state.frames_total += 1
                self.state.drops_total += drops
                emit_to_mic = bool(voice_state["active"] or voice_state["always_on"])
                if self.audio_bridge is not None:
                    try:
                        self.audio_bridge.feed_msbc_frame(frame, output_to_mic=emit_to_mic)
                    except TypeError:
                        if emit_to_mic:
                            self.audio_bridge.feed_msbc_frame(frame)
                elif (
                    self.acoustic_engine is not None
                    and (self.config.acoustic_gestures or {}).get("enabled")
                ):
                    try:
                        if fallback_decoder is None:
                            from misay.audio_bridge import MsbcDecoder

                            fallback_decoder = MsbcDecoder()
                        pcm = fallback_decoder.decode_packet(frame)
                        if pcm is not None and pcm.size > 0:
                            self.acoustic_engine.feed_pcm_16k(pcm, source="remote")
                    except Exception:
                        pass

            def make_cb(rid: Optional[int], rtype: Optional[int]):
                def cb(value: bytes) -> None:
                    raw = bytes(value)
                    # Voice control report (delegated to active RemoteProfile plugin)
                    vc_kind = profile.parse_voice_control(rid, raw)
                    if vc_kind is not None:
                        if self.acoustic_engine is not None:
                            self.acoustic_engine.notify_button_activity()
                        if vc_kind == "up" and (
                            any(bool(s) for s in prev_tokens_by_group.values())
                            or (time.monotonic() - voice_state["last_non_voice_release_wall"]) < 0.04
                        ):
                            voice_state["mic_enabled"] = False
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info(
                                    "VOICE_CTRL rid=%s val=%s ignored (non-voice key release)",
                                    rid,
                                    raw[:4].hex(" "),
                                )
                            if (
                                voice_state["always_on"]
                                or voice_state["gesture_listen"]
                                or (
                                    self.config.mic_mode == "toggle"
                                    and voice_state["active"]
                                    and toggle_machine.phase == "streaming"
                                )
                            ):
                                schedule_resume_report4(60, "non_voice_key_release_resume")
                            return
                        if self.config.log_raw_keys or self.inspect_keys:
                            self.logger.info(
                                "VOICE_CTRL rid=%s val=%s kind=%s mode=%s phase=%s",
                                rid,
                                raw[:4].hex(" "),
                                vc_kind,
                                self.config.mic_mode,
                                toggle_machine.phase,
                            )
                        on_voice_event(vc_kind, f"report{rid}_{vc_kind}", from_report5=True)
                        return

                    # Audio frame extraction (direct 60B or 3x20B reassembly)
                    audio_frame = profile.extract_audio_frame(rid, raw, pending_20b)
                    if audio_frame is not None:
                        handle_audio_frame(audio_frame)
                        return

                    # Non-voice HID keys (Keyboard / Consumer Control)
                    parsed = profile.parse_non_voice_keys(rid, rtype, raw)
                    if parsed is not None:
                        group_key, cur_tokens, voice_down = parsed
                        if group_key == "kbd":
                            if is_atvv:
                                # ATVV remotes also report keyboard F5 (0x3E) when pressing Voice.
                                # Swallow it completely; only use release as a fallback if AUDIO_STOP
                                # (0x00) was dropped over the air and audio has gone silent.
                                if voice_down:
                                    voice_state["physical_down"] = True
                                elif not cur_tokens and voice_state["physical_down"]:
                                    voice_state["physical_down"] = False
                                    if voice_state["active"]:
                                        _spawn_task(_atvv_fallback_stop_if_silent())
                            else:
                                if voice_down:
                                    if self.acoustic_engine is not None:
                                        self.acoustic_engine.notify_button_activity()
                                    on_voice_event("down", "kbd_voice", from_report5=False)
                                elif not cur_tokens and (
                                    voice_state["physical_down"]
                                    or (self.config.mic_mode == "toggle" and toggle_machine.phase == "starting_hold")
                                ):
                                    if self.acoustic_engine is not None:
                                        self.acoustic_engine.notify_button_activity()
                                    on_voice_event("up", "kbd_release", from_report5=False)

                        prev_tokens = prev_tokens_by_group.setdefault(group_key, set())
                        pressed = cur_tokens - prev_tokens
                        released = prev_tokens - cur_tokens
                        prev_tokens.clear()
                        prev_tokens.update(cur_tokens)

                        if released:
                            voice_state["last_non_voice_release_wall"] = time.monotonic()
                        if (pressed or released) and self.acoustic_engine is not None:
                            self.acoustic_engine.notify_button_activity()

                        for tok in sorted(pressed):
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info("KEY_DOWN %s raw=%s", tok, raw.hex(" "))
                            self._set_state(last_key_event=f"down:{tok}")
                            self._emit_raw_key(tok, True, raw.hex(" "))
                            if not self.inspect_keys and self.config.enable_key_mapping:
                                merged_mappings = {
                                    **profile.default_button_mappings(),
                                    **self.config.button_mappings,
                                }
                                key_queue.put_nowait(("down", tok, merged_mappings))
                        for tok in sorted(released):
                            if self.config.log_raw_keys or self.inspect_keys:
                                self.logger.info("KEY_UP   %s", tok)
                            self._emit_raw_key(tok, False, "")
                            if not self.inspect_keys:
                                key_queue.put_nowait(("up", tok, None))
                        return

                    # Log unexpected reports only in inspect mode
                    if self.inspect_keys:
                        self.logger.info(
                            "OTHER_REPORT rid=%s rtype=%s (%dB): %s", rid, rtype, len(raw), raw.hex(" ")
                        )

                return cb

            async def _atvv_write_tx(payload: bytes) -> None:
                if atvv_tx_char is None or _is_transport_dead() or disconnected_event.is_set():
                    return
                with_resp = not bool(atvv_tx_char.properties & Characteristic.Properties.WRITE_WITHOUT_RESPONSE)
                try:
                    await asyncio.wait_for(
                        peer.write_value(atvv_tx_char, payload, with_response=with_resp),
                        timeout=3.0,
                    )
                except Exception as exc:
                    if _is_transport_dead() or disconnected_event.is_set():
                        return
                    self.logger.warning("ATVV TX write failed (%r); retrying alternate mode", exc)
                    await asyncio.wait_for(
                        peer.write_value(atvv_tx_char, payload, with_response=not with_resp),
                        timeout=3.0,
                    )

            async def _atvv_stream_start(session_id: int, sample_rate: int) -> None:
                async with voice_lock:
                    _cancel_task("stop_task")
                    voice_state["gen"] += 1
                    voice_state["active"] = True
                    voice_state["started_wall"] = time.monotonic()
                    voice_state["last_audio_wall"] = 0.0
                    preset = self.config.get_active_voice_preset()
                    voice_state["preset"] = preset
                    self._set_state(status="recording", last_key_event=f"atvv:start(s={session_id})")
                    self._emit_raw_key("kbd:0x3E", True, f"atvv_s{session_id}")
                    if self.audio_bridge is not None:
                        try:
                            self.audio_bridge.start_utterance(codec="adpcm", src_sr=sample_rate)
                        except TypeError:
                            self.audio_bridge.start_utterance()
                    if not self.inspect_keys:
                        await asyncio.to_thread(self.input_injector.on_voice_start, preset)

            def _atvv_on_pcm(pcm, sample_rate: int, frames: int) -> None:
                voice_state["last_audio_wall"] = time.monotonic()
                self.state.frames_total += max(1, int(frames))
                if self.audio_bridge is not None and hasattr(self.audio_bridge, "feed_pcm"):
                    self.audio_bridge.feed_pcm(pcm, src_sr=sample_rate, output_to_mic=True)

            async def _atvv_finish_stop(gen: int, delay_ms: int, reason: str) -> None:
                if delay_ms > 0:
                    await asyncio.sleep(delay_ms / 1000.0)
                async with voice_lock:
                    if gen != voice_state["gen"] or not voice_state["active"]:
                        return
                    preset = voice_state["preset"] or self.config.get_active_voice_preset()
                    voice_state["active"] = False
                    voice_state["stop_task"] = None
                    if self.audio_bridge is not None:
                        self.audio_bridge.end_utterance()
                    if not self.inspect_keys:
                        await asyncio.to_thread(self.input_injector.on_voice_stop, preset)
                    self._emit_raw_key("kbd:0x3E", False, reason)
                    self._set_state(status="connected", last_key_event=f"atvv:stop({reason})")

            async def _atvv_stream_stop(reason: str) -> None:
                if not voice_state["active"]:
                    return
                _cancel_task("stop_task")
                gen = voice_state["gen"]
                preset = voice_state["preset"] or self.config.get_active_voice_preset()
                delay = 0 if reason.startswith("watchdog_") or reason == "close" else int(preset.get("tail_ms", 250))
                voice_state["stop_task"] = _spawn_task(_atvv_finish_stop(gen, delay, reason))

            async def _atvv_fallback_stop_if_silent() -> None:
                await asyncio.sleep(1.0)
                if atvv_ctrl is None or not voice_state["active"] or voice_state["physical_down"]:
                    return
                last_aud = voice_state["last_audio_wall"]
                ref = last_aud if last_aud > 0 else voice_state["started_wall"]
                if (time.monotonic() - ref) >= 0.35:
                    self.logger.warning("ATVV AUDIO_STOP missing after key release; forcing close")
                    await atvv_ctrl.force_stop("hid_release_timeout")

            for ch, rid, rtype in report_chars:
                try:
                    await peer.subscribe(ch, make_cb(rid, rtype))
                except Exception as exc:
                    self.logger.warning("Subscribe failed h=0x%04X rid=%s: %r", ch.handle, rid, exc)

            if is_atvv and atvv_tx_char is not None and atvv_audio_char is not None and atvv_ctrl_char is not None:
                low_first = profile.uses_low_nibble_first_adpcm(
                    dis_model=dis_model_number,
                    device_name=found.get("name", ""),
                )
                atvv_ctrl = AtvvSessionController(
                    write_tx=_atvv_write_tx,
                    on_stream_start=_atvv_stream_start,
                    on_pcm=_atvv_on_pcm,
                    on_stream_stop=_atvv_stream_stop,
                    logger=self.logger,
                    low_nibble_first=low_first,
                )
                if low_first:
                    self.logger.info("ATVV enabled low-nibble-first ADPCM for %r", dis_model_number or found.get("name", ""))
                try:
                    await peer.subscribe(atvv_audio_char, lambda v: atvv_ctrl.on_audio_notify(bytes(v)))
                    await peer.subscribe(
                        atvv_ctrl_char,
                        lambda v: _spawn_task(atvv_ctrl.on_control_notify(bytes(v))),
                    )
                    await atvv_ctrl.start()
                except Exception as exc:
                    self.logger.warning("ATVV subscribe/handshake failed: %r", exc)
                    raise
            elif is_atvv:
                raise RuntimeError("ATVV service discovered on remote but missing TX/Audio/Control characteristics")

            if battery_char is not None and (battery_char.properties & Characteristic.Properties.NOTIFY):
                try:
                    await peer.subscribe(
                        battery_char,
                        lambda v: self._set_state(battery_pct=int(v[0])) if v else None,
                    )
                except Exception:
                    pass

            if battery_status_char is not None and (battery_status_char.properties & Characteristic.Properties.NOTIFY):
                try:
                    def _on_batt_status(v: bytes) -> None:
                        ps = parse_battery_level_status(bytes(v))
                        if ps:
                            self._set_state(power_state=ps)

                    await peer.subscribe(battery_status_char, _on_batt_status)
                except Exception:
                    pass

            self._set_state(
                status="connected",
                battery_pct=battery_pct,
                last_error="",
                remote_model=profile.model_id or profile.name,
                remote_model_label=profile.model_label or profile.description or profile.name,
                hardware_code=profile.hardware_code,
                dis_model_number=dis_model_number,
                dis_firmware_rev=dis_firmware_rev,
                voice_protocol="atvv" if is_atvv else profile.voice_protocol,
                power_state=power_state,
                transport_mode="usb_hci",
                hid_keys_available=bool(report_chars),
                capabilities=profile.describe_capabilities(),
            )
            self.logger.info(
                "Remote READY: model=%s protocol=%s subscribed=%d report4=%s atvv=%s battery=%s%% power=%s mic_mode=%s",
                profile.model_id or profile.name,
                "atvv" if is_atvv else profile.voice_protocol,
                len(report_chars),
                report4_char is not None,
                atvv_ctrl is not None,
                battery_pct,
                power_state,
                self.config.mic_mode,
            )
            await sync_mic_mode()

            # Active session loop with live mode switching & keepalive/stuck-voice watchdog
            while (
                not disconnected_event.is_set()
                and not _is_transport_dead()
                and not self._stop_event.is_set()
                and not self._reconnect_event.is_set()
                and not (self._transport_reset_event is not None and self._transport_reset_event.is_set())
            ):
                if self._wake_event is not None:
                    self._wake_event.clear()
                if (
                    disconnected_event.is_set()
                    or _is_transport_dead()
                    or self._stop_event.is_set()
                    or self._reconnect_event.is_set()
                    or (self._transport_reset_event is not None and self._transport_reset_event.is_set())
                ):
                    break
                if deadline and time.monotonic() >= deadline:
                    break
                if self._mode_change_event is not None and self._mode_change_event.is_set():
                    self._mode_change_event.clear()
                    await sync_mic_mode()
                if self._wake_event is not None:
                    try:
                        await asyncio.wait_for(self._wake_event.wait(), timeout=0.5)
                    except asyncio.TimeoutError:
                        pass
                else:
                    await asyncio.sleep(0.5)
                if (
                    disconnected_event.is_set()
                    or _is_transport_dead()
                    or self._stop_event.is_set()
                    or self._reconnect_event.is_set()
                    or (self._transport_reset_event is not None and self._transport_reset_event.is_set())
                ):
                    break
                now = time.monotonic()
                if voice_state["always_on"] or (voice_state["gesture_listen"] and not voice_state["active"]):
                    last_aud = voice_state["last_audio_wall"]
                    ref_start = (
                        voice_state["started_wall"]
                        if voice_state["always_on"]
                        else voice_state["gesture_started_wall"]
                    )
                    gap = (now - last_aud) if last_aud > 0 else (now - ref_start)
                    threshold = 1.2 if last_aud > 0 else 1.5
                    if gap > threshold and (now - voice_state["last_keepalive_wall"]) >= 2.5:
                        keep_reason = "always_on_keepalive" if voice_state["always_on"] else "gesture_listen_keepalive"
                        await write_report4(True, keep_reason)
                elif voice_state["active"]:
                    elapsed = now - voice_state["started_wall"]
                    last_aud = voice_state["last_audio_wall"]
                    if is_atvv and atvv_ctrl is not None:
                        if elapsed > float(self.config.max_voice_seconds):
                            self.logger.warning("Watchdog: ATVV voice exceeded %.1fs; forcing stop", elapsed)
                            await atvv_ctrl.force_stop("watchdog_max_duration")
                        elif last_aud > 0 and (now - last_aud) > 3.0:
                            self.logger.warning("Watchdog: ATVV no audio for 3.0s; forcing stop")
                            await atvv_ctrl.force_stop("watchdog_audio_gap")
                    elif self.config.mic_mode == "toggle":
                        if elapsed > float(self.config.toggle_max_seconds):
                            self.logger.warning("Watchdog: toggle voice exceeded %.1fs; forcing stop", elapsed)
                            toggle_machine.phase = "stopping"
                            schedule_voice_stop("watchdog_toggle_max", immediate=True)
                        elif toggle_machine.phase == "streaming":
                            gap = (now - last_aud) if last_aud > 0 else (now - voice_state["started_wall"])
                            threshold = 1.2 if last_aud > 0 else 1.5
                            if gap > threshold and (now - voice_state["last_keepalive_wall"]) >= 2.5:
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
            if atvv_ctrl is not None:
                await atvv_ctrl.close(send_close=not disconnected_event.is_set() and not _is_transport_dead())
            if voice_state["active"] or voice_state["always_on"] or voice_state["gesture_listen"] or voice_state["mic_enabled"]:
                if not is_atvv and not disconnected_event.is_set() and not _is_transport_dead() and voice_state["mic_enabled"]:
                    await write_report4(False, "session_teardown")
                if self.audio_bridge is not None:
                    self.audio_bridge.end_utterance()
                voice_state["active"] = False
                voice_state["always_on"] = False
                voice_state["gesture_listen"] = False
                voice_state["always_on_hotkey"] = False
            if self.acoustic_engine is not None:
                self.acoustic_engine.set_remote_listening(False)
                self.acoustic_engine.set_voice_active(False)
        finally:
            if atvv_ctrl is not None:
                try:
                    await atvv_ctrl.close(send_close=False)
                except Exception:
                    pass
            if self.acoustic_engine is not None:
                self.acoustic_engine.set_remote_listening(False)
                self.acoustic_engine.set_voice_active(False)
            if voice_state is not None and _cancel_task is not None:
                _cancel_task("stop_task")
                _cancel_task("resume_task")
            tasks_to_cancel = list(bg_tasks)
            if key_dispatch_task is not None and not key_dispatch_task.done():
                tasks_to_cancel.append(key_dispatch_task)
            for t in tasks_to_cancel:
                if not t.done():
                    t.cancel()
            if tasks_to_cancel:
                await asyncio.gather(*tasks_to_cancel, return_exceptions=True)
            self.input_injector.release_all_held()
            if not disconnected_event.is_set() and not _is_transport_dead():
                try:
                    await asyncio.wait_for(connection.disconnect(), timeout=3.0)
                except Exception:
                    pass
        if _is_transport_dead():
            raise _TransportLostError("蓝牙适配器连接已断开")
