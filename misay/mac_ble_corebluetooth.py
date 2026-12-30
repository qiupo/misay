"""macOS CoreBluetooth (bleak) BLE transport backend for dongle-free GATT/ATVV mode."""

from __future__ import annotations

import asyncio
import time
from typing import Dict, Optional, Set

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
from misay.audio_bridge import H2_SEQ
from misay.config import save_config
from misay.plugins.loader import select_best_remote_profile

_H2_SEQ_INDEX = {b: i for i, b in enumerate(H2_SEQ)}


class CoreBluetoothHidBlockedError(RuntimeError):
    """Raised when macOS BTLEServer hides/blocks the remote's 0x1812 HID service."""


def _uuid16_str(val: int) -> str:
    return f"0000{val:04x}-0000-1000-8000-00805f9b34fb"


async def run_corebluetooth_session(bridge, deadline: Optional[float] = None) -> None:
    """Scan, connect, and bridge voice + keys over macOS CoreBluetooth via bleak."""
    try:
        from bleak import BleakClient, BleakScanner  # type: ignore[import-not-found]
    except ImportError as exc:
        raise RuntimeError("请先安装 bleak 依赖以启用 Mac 内置蓝牙模式") from exc

    from misay.ble_remote import ToggleKeyMachine

    target_addr = (bridge.config.target_address or "").upper().split("/")[0]
    found_evt = asyncio.Event()
    found: Dict = {}

    def _on_detect(device, adv_data) -> None:
        if found_evt.is_set():
            return
        addr_bare = str(getattr(device, "address", "") or "").upper().split("/")[0]
        name = str(
            getattr(adv_data, "local_name", None) or getattr(device, "name", None) or ""
        )
        matched_prof = next(
            (
                p
                for p in bridge.remote_profiles
                if p.match_advertisement(addr_bare, name, target_addr)
            ),
            None,
        )
        if matched_prof is not None:
            found["device"] = device
            found["addr"] = addr_bare
            found["name"] = name
            found["profile"] = matched_prof
            found_evt.set()

    bridge._set_state(status="scanning", last_error="")
    bridge.logger.info("CoreBluetooth scanning for remote %s ...", target_addr or "(auto by name)")

    scanner = BleakScanner(detection_callback=_on_detect)
    await scanner.start()
    try:
        while not found_evt.is_set():
            if bridge._wake_event is not None:
                bridge._wake_event.clear()
            if (
                bridge._stop_event.is_set()
                or bridge._reconnect_event.is_set()
                or bridge._driver_pause_requested
                or (
                    bridge._transport_reset_event is not None
                    and bridge._transport_reset_event.is_set()
                )
            ):
                return
            if deadline and time.monotonic() >= deadline:
                return
            waiters = [asyncio.create_task(found_evt.wait())]
            if bridge._wake_event is not None:
                waiters.append(asyncio.create_task(bridge._wake_event.wait()))
            _, pending = await asyncio.wait(
                waiters, timeout=0.5, return_when=asyncio.FIRST_COMPLETED
            )
            for p in pending:
                p.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
    finally:
        try:
            await scanner.stop()
        except Exception:
            pass

    profile = found["profile"]
    bridge.active_profile = profile
    bridge._set_state(status="connecting", device_name=found.get("name", ""))
    disconnected_event = asyncio.Event()
    suppress_disc_wake = False

    def _on_disc(_client) -> None:
        bridge.logger.info("CoreBluetooth remote disconnected")
        disconnected_event.set()
        if not suppress_disc_wake:
            bridge._notify_wake()

    async with BleakClient(
        found["device"], disconnected_callback=_on_disc, timeout=15.0
    ) as client:
        peer_addr = found.get("addr", "")
        services = client.services
        svc_list = list(services) if services else []
        service_uuids = {str(getattr(s, "uuid", "")).lower() for s in svc_list}
        battery_pct: Optional[int] = None
        battery_char = None
        battery_status_char = None
        power_state = "unknown"
        dis_model_number = ""
        dis_firmware_rev = ""

        batt_svc = services.get_service(_uuid16_str(0x180F)) if services else None
        if batt_svc is not None:
            for ch in batt_svc.characteristics:
                cu = str(ch.uuid).lower()
                if cu == _uuid16_str(0x2A19):
                    battery_char = ch
                    try:
                        val = await client.read_gatt_char(ch)
                        if val:
                            battery_pct = int(val[0])
                    except Exception:
                        pass
                elif cu == _uuid16_str(BATTERY_LEVEL_STATUS_UUID):
                    battery_status_char = ch
                    try:
                        val = await client.read_gatt_char(ch)
                        ps = parse_battery_level_status(bytes(val)) if val else None
                        if ps:
                            power_state = ps
                    except Exception:
                        pass

        dis_svc = services.get_service(_uuid16_str(DIS_SERVICE_UUID)) if services else None
        if dis_svc is not None:
            for ch in dis_svc.characteristics:
                cu = str(ch.uuid).lower()
                if cu == _uuid16_str(DIS_MODEL_NUMBER_UUID):
                    try:
                        raw_model = await client.read_gatt_char(ch)
                        dis_model_number = bytes(raw_model).rstrip(b"\x00").decode("utf-8", errors="replace").strip()
                    except Exception:
                        pass
                elif cu == _uuid16_str(DIS_FIRMWARE_REV_UUID):
                    try:
                        raw_fw = await client.read_gatt_char(ch)
                        dis_firmware_rev = bytes(raw_fw).rstrip(b"\x00").decode("utf-8", errors="replace").strip()
                    except Exception:
                        pass

        profile = select_best_remote_profile(
            bridge.remote_profiles,
            service_uuids=service_uuids,
            dis_model=dis_model_number,
            device_name=found.get("name", ""),
            fallback=profile,
        )
        bridge.active_profile = profile

        atvv_svc = services.get_service(ATVV_SERVICE_UUID) if services else None
        hid_svc = services.get_service(_uuid16_str(profile.hid_service_uuid)) if services else None
        is_atvv = atvv_svc is not None and profile.voice_protocol == "atvv"

        if hid_svc is None and not is_atvv:
            remote_hint = found.get("name", "") or "BLE 遥控器"
            if dis_model_number:
                remote_hint = f"{remote_hint} ({dis_model_number})"
            bridge.logger.warning(
                "CoreBluetooth hid_svc 0x%04X hidden by macOS BTLEServer for %s (%s)",
                profile.hid_service_uuid,
                remote_hint,
                peer_addr,
            )
            suppress_disc_wake = True
            raise CoreBluetoothHidBlockedError(
                "已发现小米语音遥控器，但 macOS 系统内置蓝牙 (bluetoothd/BTLEServer) 硬性拦截了 0x1812 私有语音通道（与 Windows 原生蓝牙限制相同）。"
                "若为小米 4S 遥控器，请将独立 USB 蓝牙棒（如绿联 RTL8851BU / TP-Link UB500 RTL8761BU）插入 Mac（纯 Type-C 接口可用转接头或扩展坞接入）——无需装驱动，插入后将自动切换并连接！"
            )

        # ATVV path (Xiaomi Remote 2 / 2 Pro): works directly over macOS CoreBluetooth without a USB dongle!
        if is_atvv and atvv_svc is not None:
            atvv_tx_char = None
            atvv_audio_char = None
            atvv_ctrl_char = None
            for ch in atvv_svc.characteristics:
                cu = str(ch.uuid).lower()
                if cu == ATVV_TX_UUID:
                    atvv_tx_char = ch
                elif cu == ATVV_AUDIO_UUID:
                    atvv_audio_char = ch
                elif cu == ATVV_CONTROL_UUID:
                    atvv_ctrl_char = ch
            if atvv_tx_char is None or atvv_audio_char is None or atvv_ctrl_char is None:
                suppress_disc_wake = True
                raise CoreBluetoothHidBlockedError(
                    "检测到小米 ATVV 语音服务，但特征值不完整（缺少 TX/Audio/Control）；"
                    "请尝试重新配对或改用独立 Realtek USB 蓝牙棒。"
                )

            if peer_addr and (bridge.config.target_address or "").upper().split("/")[0] != peer_addr:
                bridge.config.target_address = peer_addr
                try:
                    save_config(bridge.config)
                except Exception:
                    pass

            report_chars = []
            if hid_svc is not None:
                for ch in hid_svc.characteristics:
                    if str(ch.uuid).lower() == _uuid16_str(0x2A4B):
                        try:
                            rm_raw = await client.read_gatt_char(ch)
                            if rm_raw:
                                profile.configure_hid_report_map(bytes(rm_raw))
                        except Exception:
                            pass
                        break
                for ch in hid_svc.characteristics:
                    if str(ch.uuid).lower() != _uuid16_str(0x2A4D):
                        continue
                    rid = None
                    rtype = None
                    for desc in getattr(ch, "descriptors", []) or []:
                        if str(desc.uuid).lower() == _uuid16_str(0x2908):
                            try:
                                ref = await client.read_gatt_descriptor(desc)
                                if len(ref) >= 2:
                                    rid, rtype = int(ref[0]), int(ref[1])
                            except Exception:
                                pass
                    props = set(getattr(ch, "properties", []) or [])
                    if "notify" in props or "indicate" in props:
                        report_chars.append((ch, rid, rtype))

            cb_voice_lock = asyncio.Lock()
            cb_voice_state = {
                "active": False,
                "gen": 0,
                "preset": None,
                "started_wall": 0.0,
                "last_audio_wall": 0.0,
                "stop_task": None,
            }
            cb_bg_tasks: Set[asyncio.Task] = set()
            cb_prev_tokens: Dict[str, Set[str]] = {}
            cb_key_queue: asyncio.Queue = asyncio.Queue()

            def _cb_spawn(coro) -> asyncio.Task:
                t = asyncio.create_task(coro)
                cb_bg_tasks.add(t)
                t.add_done_callback(cb_bg_tasks.discard)
                return t

            async def _cb_key_loop() -> None:
                while True:
                    kind, tok, mappings_snap = await cb_key_queue.get()
                    try:
                        if kind == "down":
                            await asyncio.to_thread(bridge.input_injector.on_button_press, tok, mappings_snap)
                        else:
                            await asyncio.to_thread(bridge.input_injector.on_button_release, tok)
                    except Exception as exc:
                        bridge.logger.warning("CB ATVV key err (%s %s): %r", kind, tok, exc)
                    finally:
                        cb_key_queue.task_done()

            cb_key_task = asyncio.create_task(_cb_key_loop())

            async def _cb_write_tx(payload: bytes) -> None:
                if disconnected_event.is_set():
                    return
                tx_props = set(getattr(atvv_tx_char, "properties", []) or [])
                prefer_resp = "write-without-response" not in tx_props
                try:
                    await asyncio.wait_for(
                        client.write_gatt_char(atvv_tx_char, payload, response=prefer_resp),
                        timeout=3.0,
                    )
                except Exception:
                    await asyncio.wait_for(
                        client.write_gatt_char(atvv_tx_char, payload, response=not prefer_resp),
                        timeout=3.0,
                    )

            async def _cb_stream_start(session_id: int, sample_rate: int) -> None:
                async with cb_voice_lock:
                    old_t = cb_voice_state.get("stop_task")
                    if old_t is not None and not old_t.done():
                        old_t.cancel()
                    cb_voice_state["gen"] += 1
                    cb_voice_state["active"] = True
                    cb_voice_state["started_wall"] = time.monotonic()
                    cb_voice_state["last_audio_wall"] = 0.0
                    preset = bridge.config.get_active_voice_preset()
                    cb_voice_state["preset"] = preset
                    bridge._set_state(status="recording", last_key_event=f"atvv:start(s={session_id})")
                    bridge._emit_raw_key("kbd:0x3E", True, f"cb_atvv_s{session_id}")
                    if bridge.audio_bridge is not None:
                        try:
                            bridge.audio_bridge.start_utterance(codec="adpcm", src_sr=sample_rate)
                        except TypeError:
                            bridge.audio_bridge.start_utterance()
                    if not bridge.inspect_keys:
                        await asyncio.to_thread(bridge.input_injector.on_voice_start, preset)

            def _cb_on_pcm(pcm, sample_rate: int, frames: int) -> None:
                cb_voice_state["last_audio_wall"] = time.monotonic()
                bridge.state.frames_total += max(1, int(frames))
                if bridge.audio_bridge is not None and hasattr(bridge.audio_bridge, "feed_pcm"):
                    bridge.audio_bridge.feed_pcm(pcm, src_sr=sample_rate, output_to_mic=True)

            async def _cb_finish_stop(gen: int, delay_ms: int, reason: str) -> None:
                if delay_ms > 0:
                    await asyncio.sleep(delay_ms / 1000.0)
                async with cb_voice_lock:
                    if gen != cb_voice_state["gen"] or not cb_voice_state["active"]:
                        return
                    preset = cb_voice_state["preset"] or bridge.config.get_active_voice_preset()
                    cb_voice_state["active"] = False
                    cb_voice_state["stop_task"] = None
                    if bridge.audio_bridge is not None:
                        bridge.audio_bridge.end_utterance()
                    if not bridge.inspect_keys:
                        await asyncio.to_thread(bridge.input_injector.on_voice_stop, preset)
                    bridge._emit_raw_key("kbd:0x3E", False, reason)
                    bridge._set_state(status="connected", last_key_event=f"atvv:stop({reason})")

            async def _cb_stream_stop(reason: str) -> None:
                if not cb_voice_state["active"]:
                    return
                old_t = cb_voice_state.get("stop_task")
                if old_t is not None and not old_t.done():
                    old_t.cancel()
                gen = cb_voice_state["gen"]
                preset = cb_voice_state["preset"] or bridge.config.get_active_voice_preset()
                delay = 0 if reason.startswith("watchdog_") or reason == "close" else int(preset.get("tail_ms", 250))
                cb_voice_state["stop_task"] = _cb_spawn(_cb_finish_stop(gen, delay, reason))

            low_first = profile.uses_low_nibble_first_adpcm(
                dis_model=dis_model_number,
                device_name=found.get("name", ""),
            )
            atvv_ctrl = AtvvSessionController(
                write_tx=_cb_write_tx,
                on_stream_start=_cb_stream_start,
                on_pcm=_cb_on_pcm,
                on_stream_stop=_cb_stream_stop,
                logger=bridge.logger,
                low_nibble_first=low_first,
            )

            try:
                await client.start_notify(atvv_audio_char, lambda _s, v: atvv_ctrl.on_audio_notify(bytes(v)))
                await client.start_notify(
                    atvv_ctrl_char,
                    lambda _s, v: _cb_spawn(atvv_ctrl.on_control_notify(bytes(v))),
                )
                for ch, rid, rtype in report_chars:
                    try:
                        def _make_hid_cb(r_id, r_tp):
                            def _hid_cb(_s, val: bytearray) -> None:
                                parsed = profile.parse_non_voice_keys(r_id, r_tp, bytes(val))
                                if parsed is None:
                                    return
                                g_key, cur_toks, _vdown = parsed
                                prev_toks = cb_prev_tokens.setdefault(g_key, set())
                                pressed = cur_toks - prev_toks
                                released = prev_toks - cur_toks
                                prev_toks.clear()
                                prev_toks.update(cur_toks)
                                for tok in sorted(pressed):
                                    bridge._set_state(last_key_event=f"down:{tok}")
                                    bridge._emit_raw_key(tok, True, bytes(val).hex(" "))
                                    if not bridge.inspect_keys and bridge.config.enable_key_mapping:
                                        merged = {**profile.default_button_mappings(), **bridge.config.button_mappings}
                                        cb_key_queue.put_nowait(("down", tok, merged))
                                for tok in sorted(released):
                                    bridge._emit_raw_key(tok, False, "")
                                    if not bridge.inspect_keys:
                                        cb_key_queue.put_nowait(("up", tok, None))
                            return _hid_cb
                        await client.start_notify(ch, _make_hid_cb(rid, rtype))
                    except Exception as exc:
                        bridge.logger.warning("CB ATVV HID notify failed rid=%s: %r", rid, exc)

                if battery_char is not None and "notify" in set(getattr(battery_char, "properties", []) or []):
                    try:
                        await client.start_notify(
                            battery_char,
                            lambda _s, v: bridge._set_state(battery_pct=int(v[0])) if v else None,
                        )
                    except Exception:
                        pass
                if battery_status_char is not None and "notify" in set(getattr(battery_status_char, "properties", []) or []):
                    try:
                        def _cb_batt_ps(_s, v: bytearray) -> None:
                            ps = parse_battery_level_status(bytes(v))
                            if ps:
                                bridge._set_state(power_state=ps)
                        await client.start_notify(battery_status_char, _cb_batt_ps)
                    except Exception:
                        pass

                await atvv_ctrl.start()
                bridge._set_state(
                    status="connected",
                    battery_pct=battery_pct,
                    last_error="",
                    remote_model=profile.model_id or profile.name,
                    remote_model_label=profile.model_label or profile.description or profile.name,
                    hardware_code=profile.hardware_code,
                    dis_model_number=dis_model_number,
                    dis_firmware_rev=dis_firmware_rev,
                    voice_protocol="atvv",
                    power_state=power_state,
                    transport_mode="corebluetooth_atvv",
                    hid_keys_available=bool(report_chars),
                    capabilities=profile.describe_capabilities(),
                )
                bridge.logger.info(
                    "CoreBluetooth ATVV READY: model=%s dis=%r battery=%s%% power=%s hid_keys=%s",
                    profile.model_id or profile.name,
                    dis_model_number,
                    battery_pct,
                    power_state,
                    bool(report_chars),
                )

                while (
                    not disconnected_event.is_set()
                    and not bridge._stop_event.is_set()
                    and not bridge._reconnect_event.is_set()
                    and not bridge._driver_pause_requested
                    and not (
                        bridge._transport_reset_event is not None
                        and bridge._transport_reset_event.is_set()
                    )
                ):
                    if bridge._wake_event is not None:
                        bridge._wake_event.clear()
                    if deadline and time.monotonic() >= deadline:
                        break
                    if bridge._mode_change_event is not None and bridge._mode_change_event.is_set():
                        bridge._mode_change_event.clear()
                    if bridge._wake_event is not None:
                        await bridge._wait_wake_or_stop(0.5)
                    else:
                        await asyncio.sleep(0.5)
                    if cb_voice_state["active"]:
                        now = time.monotonic()
                        elapsed = now - cb_voice_state["started_wall"]
                        last_aud = cb_voice_state["last_audio_wall"]
                        if elapsed > float(bridge.config.max_voice_seconds):
                            await atvv_ctrl.force_stop("watchdog_max_duration")
                        elif last_aud > 0 and (now - last_aud) > 3.0:
                            await atvv_ctrl.force_stop("watchdog_audio_gap")
            finally:
                await atvv_ctrl.close(send_close=not disconnected_event.is_set())
                old_t = cb_voice_state.get("stop_task")
                if old_t is not None and not old_t.done():
                    old_t.cancel()
                if bridge.audio_bridge is not None and cb_voice_state["active"]:
                    bridge.audio_bridge.end_utterance()
                to_cancel = list(cb_bg_tasks) + ([cb_key_task] if not cb_key_task.done() else [])
                for t in to_cancel:
                    if not t.done():
                        t.cancel()
                if to_cancel:
                    await asyncio.gather(*to_cancel, return_exceptions=True)
                bridge.input_injector.release_all_held()
            return

        if hid_svc is None:
            suppress_disc_wake = True
            raise CoreBluetoothHidBlockedError(
                "macOS 系统蓝牙未向应用暴露遥控器 HID 报告特征值 (0x1812)；请改用独立 Realtek USB 蓝牙棒。"
            )

        report_chars = []
        report4_char = None
        for ch in hid_svc.characteristics:
            if ch.uuid.lower() != _uuid16_str(0x2A4D):
                continue
            rid = None
            rtype = None
            for desc in getattr(ch, "descriptors", []) or []:
                if str(desc.uuid).lower() == _uuid16_str(0x2908):
                    try:
                        ref = await client.read_gatt_descriptor(desc)
                        if len(ref) >= 2:
                            rid, rtype = int(ref[0]), int(ref[1])
                    except Exception:
                        pass
            props = set(getattr(ch, "properties", []) or [])
            if rid == profile.mic_enable_report_id and (
                "write" in props or "write-without-response" in props
            ):
                report4_char = ch
            if "notify" in props or "indicate" in props:
                report_chars.append((ch, rid, rtype))

        if not report_chars and report4_char is None:
            suppress_disc_wake = True
            raise CoreBluetoothHidBlockedError(
                "macOS 系统蓝牙未向应用暴露遥控器 HID 报告特征值 (0x2A4D)；"
                "请改用独立 Realtek USB 蓝牙棒（libusb 免驱直通）。"
            )

        if peer_addr and (bridge.config.target_address or "").upper().split("/")[0] != peer_addr:
            bridge.config.target_address = peer_addr
            try:
                save_config(bridge.config)
            except Exception:
                pass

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
        pending_20b: Dict[int, bytes] = {}
        prev_tokens_by_group: Dict[str, Set[str]] = {}
        bg_tasks: Set[asyncio.Task] = set()
        key_queue: asyncio.Queue = asyncio.Queue()

        async def _key_dispatch_loop() -> None:
            while True:
                kind, tok, mappings_snap = await key_queue.get()
                try:
                    if kind == "down":
                        await asyncio.to_thread(
                            bridge.input_injector.on_button_press, tok, mappings_snap
                        )
                    else:
                        await asyncio.to_thread(bridge.input_injector.on_button_release, tok)
                except Exception as exc:
                    bridge.logger.warning("CB key dispatch err (%s %s): %r", kind, tok, exc)
                finally:
                    key_queue.task_done()

        key_dispatch_task = asyncio.create_task(_key_dispatch_loop())

        def _spawn_task(coro) -> asyncio.Task:
            task = asyncio.create_task(coro)
            bg_tasks.add(task)
            task.add_done_callback(bg_tasks.discard)
            return task

        def _cancel_task(key: str) -> None:
            t = voice_state.get(key)
            if t is not None and not t.done():
                t.cancel()
            voice_state[key] = None

        async def write_report4(enable: bool, reason: str) -> None:
            if report4_char is None or disconnected_event.is_set():
                return
            _, cmd = profile.get_mic_enable_payload(enable)
            voice_state["report4_enabling"] = bool(enable)
            try:
                await asyncio.wait_for(
                    client.write_gatt_char(report4_char, cmd, response=True), timeout=3.0
                )
                voice_state["mic_enabled"] = enable
                if enable:
                    voice_state["last_keepalive_wall"] = time.monotonic()
            except Exception as exc:
                bridge.logger.warning("CB REPORT4 enable=%s failed (%r); retrying", enable, exc)
                try:
                    await asyncio.wait_for(
                        client.write_gatt_char(report4_char, cmd, response=False), timeout=3.0
                    )
                    voice_state["mic_enabled"] = enable
                    if enable:
                        voice_state["last_keepalive_wall"] = time.monotonic()
                except Exception:
                    pass
            finally:
                voice_state["report4_enabling"] = False

        def schedule_resume_report4(delay_ms: int, reason: str) -> None:
            _cancel_task("resume_task")
            gen = voice_state["gen"]

            async def _resume() -> None:
                if delay_ms > 0:
                    await asyncio.sleep(delay_ms / 1000.0)
                async with voice_lock:
                    if voice_state["always_on"] or voice_state["gesture_listen"] or (
                        bridge.config.mic_mode == "toggle"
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
                preset = bridge.config.get_active_voice_preset()
                voice_state["preset"] = preset
                if bridge.acoustic_engine is not None:
                    bridge.acoustic_engine.set_voice_active(True)
                bridge._set_state(status="recording", last_key_event=f"voice:start({reason})")
                bridge._emit_raw_key("kbd:0x3E", True, reason)
                if bridge.audio_bridge is not None:
                    bridge.audio_bridge.start_utterance()
                if report4_delay_ms > 0:
                    await asyncio.sleep(report4_delay_ms / 1000.0)
                await write_report4(True, reason)
                if not bridge.inspect_keys:
                    await asyncio.to_thread(bridge.input_injector.on_voice_start, preset)

        async def finish_voice(gen: int, delay_ms: int, reason: str) -> None:
            if delay_ms > 0:
                await asyncio.sleep(delay_ms / 1000.0)
            async with voice_lock:
                if gen != voice_state["gen"] or not voice_state["active"]:
                    return
                _cancel_task("resume_task")
                preset = voice_state["preset"] or bridge.config.get_active_voice_preset()
                voice_state["active"] = False
                voice_state["stop_task"] = None
                voice_state["physical_down"] = False
                toggle_machine.mark_stopped(time.monotonic())
                keep_mic = bool(voice_state["always_on"] or voice_state["gesture_listen"])
                if voice_state["mic_enabled"] and not keep_mic:
                    await write_report4(False, reason)
                if bridge.audio_bridge is not None and not voice_state["always_on"]:
                    bridge.audio_bridge.end_utterance()
                if not bridge.inspect_keys:
                    await asyncio.to_thread(bridge.input_injector.on_voice_stop, preset)
                if bridge.acoustic_engine is not None:
                    bridge.acoustic_engine.set_voice_active(False)
                bridge._emit_raw_key("kbd:0x3E", False, reason)
                bridge._set_state(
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
            preset = voice_state["preset"] or bridge.config.get_active_voice_preset()
            delay = 0 if immediate else int(preset.get("tail_ms", 250))
            voice_state["stop_task"] = _spawn_task(finish_voice(gen, delay, reason))

        async def toggle_always_on_hotkey(reason: str) -> None:
            async with voice_lock:
                preset = bridge.config.get_active_voice_preset()
                if preset.get("mode") == "audio_only" or not preset.get("keys"):
                    bridge._emit_raw_key("kbd:0x3E", True, reason)
                    return
                if not voice_state["always_on_hotkey"]:
                    voice_state["always_on_hotkey"] = True
                    voice_state["always_on_preset"] = preset
                    if bridge.acoustic_engine is not None:
                        bridge.acoustic_engine.set_voice_active(True)
                    bridge._set_state(status="recording", last_key_event=f"always_on:hotkey_on({reason})")
                    bridge._emit_raw_key("kbd:0x3E", True, reason)
                    if not bridge.inspect_keys:
                        await asyncio.to_thread(bridge.input_injector.on_voice_start, preset)
                else:
                    voice_state["always_on_hotkey"] = False
                    prev_p = voice_state["always_on_preset"] or preset
                    voice_state["always_on_preset"] = None
                    if not bridge.inspect_keys:
                        await asyncio.to_thread(bridge.input_injector.on_voice_stop, prev_p)
                    if bridge.acoustic_engine is not None:
                        bridge.acoustic_engine.set_voice_active(False)
                    bridge._emit_raw_key("kbd:0x3E", False, reason)
                    bridge._set_state(status="always_on", last_key_event=f"always_on:hotkey_off({reason})")

        async def sync_mic_mode() -> None:
            mode = bridge.config.mic_mode
            want_gesture = bool(
                bridge.acoustic_engine is not None
                and (bridge.config.acoustic_gestures or {}).get("enabled")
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
                        prev_p = voice_state["preset"] or bridge.config.get_active_voice_preset()
                        voice_state["active"] = False
                        if not bridge.inspect_keys:
                            await asyncio.to_thread(bridge.input_injector.on_voice_stop, prev_p)
                    if not voice_state["always_on"]:
                        voice_state["always_on"] = True
                        voice_state["started_wall"] = time.monotonic()
                        voice_state["last_audio_wall"] = 0.0
                        voice_state["last_seq_byte"] = None
                        if bridge.audio_bridge is not None:
                            bridge.audio_bridge.start_utterance()
                        if not voice_state["mic_enabled"]:
                            await write_report4(True, "always_on_start")
                    if bridge.acoustic_engine is not None:
                        bridge.acoustic_engine.set_remote_listening(True)
                        bridge.acoustic_engine.set_voice_active(bool(voice_state["always_on_hotkey"]))
                    bridge._set_state(
                        status="recording" if voice_state["always_on_hotkey"] else "always_on",
                        last_key_event="mic_mode:always_on",
                    )
                else:
                    was_always_on = voice_state["always_on"]
                    voice_state["always_on"] = False
                    voice_state["gesture_listen"] = want_gesture
                    if voice_state["always_on_hotkey"]:
                        prev_p = voice_state["always_on_preset"] or bridge.config.get_active_voice_preset()
                        voice_state["always_on_hotkey"] = False
                        voice_state["always_on_preset"] = None
                        if not bridge.inspect_keys:
                            await asyncio.to_thread(bridge.input_injector.on_voice_stop, prev_p)
                    if voice_state["active"]:
                        prev_p = voice_state["preset"] or bridge.config.get_active_voice_preset()
                        voice_state["active"] = False
                        if not bridge.inspect_keys:
                            await asyncio.to_thread(bridge.input_injector.on_voice_stop, prev_p)
                    if was_always_on and bridge.audio_bridge is not None:
                        bridge.audio_bridge.end_utterance()
                    if want_gesture:
                        voice_state["gesture_started_wall"] = time.monotonic()
                        if not voice_state["mic_enabled"]:
                            await write_report4(True, "gesture_listen_start")
                    elif was_always_on or voice_state["mic_enabled"]:
                        await write_report4(False, "mode_switch_off")
                        if bridge.audio_bridge is not None:
                            bridge.audio_bridge.end_utterance()
                    if bridge.acoustic_engine is not None:
                        bridge.acoustic_engine.set_remote_listening(want_gesture)
                        bridge.acoustic_engine.set_voice_active(False)
                    bridge._set_state(status="connected", last_key_event=f"mic_mode:{mode}")

        def on_voice_event(kind: str, reason: str, from_report5: bool = False) -> None:
            now = time.monotonic()
            mode = bridge.config.mic_mode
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
                        voice_state["always_on_last_tap_wall"] = now
                        _spawn_task(toggle_always_on_hotkey("report5_00_while_streaming"))
                        schedule_resume_report4(60, "always_on_key_release_resume")
                return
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
            bridge.state.frames_total += 1
            bridge.state.drops_total += drops
            emit_to_mic = bool(voice_state["active"] or voice_state["always_on"])
            if bridge.audio_bridge is not None:
                try:
                    bridge.audio_bridge.feed_msbc_frame(frame, output_to_mic=emit_to_mic)
                except TypeError:
                    if emit_to_mic:
                        bridge.audio_bridge.feed_msbc_frame(frame)
            elif (
                bridge.acoustic_engine is not None
                and (bridge.config.acoustic_gestures or {}).get("enabled")
            ):
                try:
                    if fallback_decoder is None:
                        from misay.audio_bridge import MsbcDecoder

                        fallback_decoder = MsbcDecoder()
                    pcm = fallback_decoder.decode_packet(frame)
                    if pcm is not None and pcm.size > 0:
                        bridge.acoustic_engine.feed_pcm_16k(pcm, source="remote")
                except Exception:
                    pass

        def make_cb(rid: Optional[int], rtype: Optional[int]):
            def cb(_sender, value: bytearray) -> None:
                raw = bytes(value)
                vc_kind = profile.parse_voice_control(rid, raw)
                if vc_kind is not None:
                    if bridge.acoustic_engine is not None:
                        bridge.acoustic_engine.notify_button_activity()
                    if vc_kind == "up" and (
                        any(bool(s) for s in prev_tokens_by_group.values())
                        or (time.monotonic() - voice_state["last_non_voice_release_wall"]) < 0.04
                    ):
                        voice_state["mic_enabled"] = False
                        if (
                            voice_state["always_on"]
                            or voice_state["gesture_listen"]
                            or (
                                bridge.config.mic_mode == "toggle"
                                and voice_state["active"]
                                and toggle_machine.phase == "streaming"
                            )
                        ):
                            schedule_resume_report4(60, "non_voice_key_release_resume")
                        return
                    on_voice_event(vc_kind, f"report{rid}_{vc_kind}", from_report5=True)
                    return
                audio_frame = profile.extract_audio_frame(rid, raw, pending_20b)
                if audio_frame is not None:
                    handle_audio_frame(audio_frame)
                    return
                parsed = profile.parse_non_voice_keys(rid, rtype, raw)
                if parsed is not None:
                    group_key, cur_tokens, voice_down = parsed
                    if group_key == "kbd":
                        if voice_down:
                            if bridge.acoustic_engine is not None:
                                bridge.acoustic_engine.notify_button_activity()
                            on_voice_event("down", "kbd_voice", from_report5=False)
                        elif not cur_tokens and (
                            voice_state["physical_down"]
                            or (
                                bridge.config.mic_mode == "toggle"
                                and toggle_machine.phase == "starting_hold"
                            )
                        ):
                            if bridge.acoustic_engine is not None:
                                bridge.acoustic_engine.notify_button_activity()
                            on_voice_event("up", "kbd_release", from_report5=False)
                    prev_tokens = prev_tokens_by_group.setdefault(group_key, set())
                    pressed = cur_tokens - prev_tokens
                    released = prev_tokens - cur_tokens
                    prev_tokens.clear()
                    prev_tokens.update(cur_tokens)
                    if released:
                        voice_state["last_non_voice_release_wall"] = time.monotonic()
                    if (pressed or released) and bridge.acoustic_engine is not None:
                        bridge.acoustic_engine.notify_button_activity()
                    for tok in sorted(pressed):
                        bridge._set_state(last_key_event=f"down:{tok}")
                        bridge._emit_raw_key(tok, True, raw.hex(" "))
                        if not bridge.inspect_keys and bridge.config.enable_key_mapping:
                            merged_mappings = {
                                **profile.default_button_mappings(),
                                **bridge.config.button_mappings,
                            }
                            key_queue.put_nowait(("down", tok, merged_mappings))
                    for tok in sorted(released):
                        bridge._emit_raw_key(tok, False, "")
                        if not bridge.inspect_keys:
                            key_queue.put_nowait(("up", tok, None))

            return cb

        try:
            for ch, rid, rtype in report_chars:
                try:
                    await client.start_notify(ch, make_cb(rid, rtype))
                except Exception as exc:
                    bridge.logger.warning("CB start_notify failed rid=%s: %r", rid, exc)
            if battery_char is not None and "notify" in set(getattr(battery_char, "properties", []) or []):
                try:
                    await client.start_notify(
                        battery_char,
                        lambda _s, v: bridge._set_state(battery_pct=int(v[0])) if v else None,
                    )
                except Exception:
                    pass

            bridge._set_state(
                status="connected",
                battery_pct=battery_pct,
                last_error="",
                remote_model=profile.model_id or profile.name,
                remote_model_label=profile.model_label or profile.description or profile.name,
                hardware_code=profile.hardware_code,
                dis_model_number=dis_model_number,
                dis_firmware_rev=dis_firmware_rev,
                voice_protocol=profile.voice_protocol,
                power_state=power_state,
                transport_mode="corebluetooth_hid",
                hid_keys_available=bool(report_chars),
                capabilities=profile.describe_capabilities(),
            )
            await sync_mic_mode()

            while (
                not disconnected_event.is_set()
                and not bridge._stop_event.is_set()
                and not bridge._reconnect_event.is_set()
                and not bridge._driver_pause_requested
                and not (
                    bridge._transport_reset_event is not None
                    and bridge._transport_reset_event.is_set()
                )
            ):
                if bridge._wake_event is not None:
                    bridge._wake_event.clear()
                if deadline and time.monotonic() >= deadline:
                    break
                if bridge._mode_change_event is not None and bridge._mode_change_event.is_set():
                    bridge._mode_change_event.clear()
                    await sync_mic_mode()
                if bridge._wake_event is not None:
                    await bridge._wait_wake_or_stop(0.5)
                else:
                    await asyncio.sleep(0.5)
                if (
                    disconnected_event.is_set()
                    or bridge._stop_event.is_set()
                    or bridge._reconnect_event.is_set()
                    or bridge._driver_pause_requested
                    or (
                        bridge._transport_reset_event is not None
                        and bridge._transport_reset_event.is_set()
                    )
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
                    if bridge.config.mic_mode == "toggle":
                        if elapsed > float(bridge.config.toggle_max_seconds):
                            bridge.logger.warning("CB Watchdog: toggle voice exceeded %.1fs; forcing stop", elapsed)
                            toggle_machine.phase = "stopping"
                            schedule_voice_stop("watchdog_toggle_max", immediate=True)
                        elif toggle_machine.phase == "streaming":
                            gap = (now - last_aud) if last_aud > 0 else (now - voice_state["started_wall"])
                            threshold = 1.2 if last_aud > 0 else 1.5
                            if gap > threshold and (now - voice_state["last_keepalive_wall"]) >= 2.5:
                                await write_report4(True, "toggle_keepalive")
                    else:
                        if elapsed > float(bridge.config.max_voice_seconds):
                            bridge.logger.warning("CB Watchdog: voice exceeded %.1fs; forcing stop", elapsed)
                            schedule_voice_stop("watchdog_max_duration", immediate=True)
                        elif last_aud > 0 and (now - last_aud) > 3.0:
                            bridge.logger.warning("CB Watchdog: no audio for 3.0s; forcing stop")
                            schedule_voice_stop("watchdog_audio_gap", immediate=True)
        finally:
            _cancel_task("stop_task")
            _cancel_task("resume_task")
            if voice_state["active"] or voice_state["always_on"] or voice_state["gesture_listen"] or voice_state["mic_enabled"]:
                if not disconnected_event.is_set() and voice_state["mic_enabled"]:
                    await write_report4(False, "session_teardown")
                if bridge.audio_bridge is not None:
                    bridge.audio_bridge.end_utterance()
            if bridge.acoustic_engine is not None:
                bridge.acoustic_engine.set_remote_listening(False)
                bridge.acoustic_engine.set_voice_active(False)
            tasks_to_cancel = list(bg_tasks)
            if not key_dispatch_task.done():
                tasks_to_cancel.append(key_dispatch_task)
            for t in tasks_to_cancel:
                if not t.done():
                    t.cancel()
            if tasks_to_cancel:
                await asyncio.gather(*tasks_to_cancel, return_exceptions=True)
            bridge.input_injector.release_all_held()
