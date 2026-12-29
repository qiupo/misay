"""macOS CoreBluetooth (bleak) BLE transport backend for dongle-free GATT/ATVV mode."""

from __future__ import annotations

import asyncio
import time
from typing import Dict, Optional, Set

from misay.audio_bridge import H2_SEQ
from misay.config import save_config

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
        battery_pct: Optional[int] = None
        battery_char = None
        batt_svc = services.get_service(_uuid16_str(0x180F)) if services else None
        if batt_svc is not None:
            for ch in batt_svc.characteristics:
                if ch.uuid.lower() == _uuid16_str(0x2A19):
                    battery_char = ch
                    try:
                        val = await client.read_gatt_char(ch)
                        if val:
                            battery_pct = int(val[0])
                    except Exception:
                        pass

        hid_svc = services.get_service(_uuid16_str(profile.hid_service_uuid)) if services else None
        if hid_svc is None:
            remote_hint = found.get("name", "") or "BLE 遥控器"
            dis_svc = services.get_service(_uuid16_str(0x180A)) if services else None
            if dis_svc is not None:
                for ch in dis_svc.characteristics:
                    if ch.uuid.lower() == _uuid16_str(0x2A24):
                        try:
                            raw_model = await client.read_gatt_char(ch)
                            model_str = bytes(raw_model).rstrip(b"\x00").decode("utf-8", errors="replace").strip()
                            if model_str:
                                remote_hint = f"{remote_hint} ({model_str})"
                        except Exception:
                            pass
                        break
            bridge.logger.warning(
                "CoreBluetooth hid_svc 0x%04X hidden by macOS BTLEServer for %s (%s)",
                profile.hid_service_uuid,
                remote_hint,
                peer_addr,
            )
            suppress_disc_wake = True
            raise CoreBluetoothHidBlockedError(
                "已发现小米语音遥控器，但 macOS 系统内置蓝牙 (bluetoothd/BTLEServer) 硬性拦截了 0x1812 私有语音通道（与 Windows 原生蓝牙限制相同）。"
                "请将独立 USB 蓝牙棒（如绿联 RTL8851BU / TP-Link UB500 RTL8761BU）插入 Mac mini USB 口（纯 Type-C 接口的 Mac mini M4 / MacBook 可通过 USB-C 转接头或扩展坞接入）——无需装驱动，插入后将自动切换并连接！"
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

            bridge._set_state(status="connected", battery_pct=battery_pct, last_error="")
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
