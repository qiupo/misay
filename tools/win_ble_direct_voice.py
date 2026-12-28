#!/usr/bin/env python3
"""Direct USB-HCI BLE bridge probe for Xiaomi 4S remote (2717:32B8) using Google Bumble.

Requires 0BDA:B851 MI_00 to be bound to WinUSB (see tools/win_dongle_winusb.py).

Subcommands:
  hci-check          - Verify USB-HCI transport, local version, BD_ADDR, and 3s passive BLE scan.
  pair-and-capture   - Just-Works pair with Xiaomi 4S remote, inspect 0x1812 Report Map & 0x2A4D
                       characteristics, subscribe ALL notifiable reports, handle Report 4 enable
                       if present, reassemble & decode live mSBC frames into C:\\misay\\test_voice.wav.
"""

import os
import sys

# CRITICAL DLL loader shim BEFORE importing bumble.transport / usb1 on Windows
try:
    import libusb_package

    _lib_path = str(libusb_package.get_library_path())
    _lib_dir = os.path.dirname(_lib_path)
    if hasattr(os, "add_dll_directory"):
        os.add_dll_directory(_lib_dir)
    os.environ["PATH"] = _lib_dir + os.pathsep + os.environ.get("PATH", "")
except Exception as _exc:
    print(f"WARNING: libusb_package shim failed: {_exc}", flush=True)

import asyncio
import collections
import json
import math
import struct
import time
import wave
from pathlib import Path

import av
import numpy as np
from bumble import hci
from bumble.core import AdvertisingData, UUID
from bumble.device import ConnectionParametersPreferences, Device, Peer
from bumble.gatt import Characteristic
from bumble.keys import JsonKeyStore
from bumble.pairing import PairingConfig, PairingDelegate
from bumble.transport import open_transport

TARGET_ADDR_STR = os.environ.get("MISAY_TARGET_ADDR", "").strip().upper()
TARGET_NAME_KEYWORDS = ("小米", "mi rc", "xiaomi")
DEFAULT_USB_MONIKER = "usb:0bda:b851"
BOND_STORE_PATH = r"C:\misay\bonds.json"
CAPTURE_JSONL_PATH = r"C:\misay\direct_capture.jsonl"
WAV_OUTPUT_PATH = r"C:\misay\test_voice.wav"

HID_SERVICE_UUID = UUID.from_16_bits(0x1812)
BATTERY_SERVICE_UUID = UUID.from_16_bits(0x180F)
DIS_SERVICE_UUID = UUID.from_16_bits(0x180A)
REPORT_MAP_UUID = UUID.from_16_bits(0x2A4B)
REPORT_UUID = UUID.from_16_bits(0x2A4D)
REPORT_REF_UUID = UUID.from_16_bits(0x2908)
BATTERY_LEVEL_UUID = UUID.from_16_bits(0x2A19)

HID_MSBC_ENABLE_REPORT = 4
HID_MSBC_CONTROL_REPORT = 5
HID_MSBC_AUDIO_REPORTS = (6, 7, 8)
H2_SEQ = (0x08, 0x38, 0xC8, 0xF8)
MSBC_SYNCWORD = 0xAD


def ad_name(adv) -> str:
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


async def open_usb_hci(moniker: str = DEFAULT_USB_MONIKER):
    candidates = [moniker]
    if not moniker.endswith("!"):
        candidates.append(moniker + "!")
    last_err = None
    for m in candidates:
        try:
            print(f"Opening transport {m!r} ...", flush=True)
            transport = await open_transport(m)
            print(f"Opened transport {m!r} OK", flush=True)
            return transport, m
        except Exception as exc:
            print(f"  open_transport({m!r}) failed: {exc!r}", flush=True)
            last_err = exc
    raise RuntimeError(f"Failed to open USB HCI transport: {last_err}")


async def cmd_hci_check(moniker: str):
    transport, used = await open_usb_hci(moniker)
    try:
        device = Device.with_hci(
            "Misay",
            hci.Address("F0:F1:F2:F3:F4:F5"),
            transport.source,
            transport.sink,
        )
        await device.power_on()

        ver_resp = await device.host.send_command(
            hci.HCI_Read_Local_Version_Information_Command(),
            check_result=False,
        )
        rp = ver_resp.return_parameters
        print(
            f"LOCAL_VERSION: status={rp.status} hci_ver={rp.hci_version} "
            f"hci_sub=0x{rp.hci_subversion:04X} lmp_ver={rp.lmp_version} "
            f"lmp_sub=0x{rp.lmp_subversion:04X} company=0x{rp.company_identifier:04X}",
            flush=True,
        )

        bd_resp = await device.host.send_command(
            hci.HCI_Read_BD_ADDR_Command(),
            check_result=False,
        )
        bd_rp = bd_resp.return_parameters
        print(
            f"BD_ADDR: status={bd_rp.status} addr={bd_rp.bd_addr}",
            flush=True,
        )

        seen = {}

        def on_adv(adv):
            addr = str(adv.address)
            name = ad_name(adv)
            if addr not in seen or (name and not seen[addr][0]):
                seen[addr] = (name, adv.rssi)
                print(f"  ADV {addr} rssi={adv.rssi} name={name!r}", flush=True)

        device.on("advertisement", on_adv)
        print("Starting 3s passive BLE scan ...", flush=True)
        await device.start_scanning(active=False)
        await asyncio.sleep(3.0)
        await device.stop_scanning()
        print(f"HCI_CHECK_DONE transport={used} adv_count={len(seen)}", flush=True)
    finally:
        await transport.close()


def decode_msbc_frames(frames):
    """Decode list of (t_ms, seq_byte, frame_bytes) into int16 PCM array at 16 kHz."""
    codec = av.CodecContext.create("sbc", "r")
    codec.open()
    pcm_chunks = []
    ok_frames = 0
    err_frames = 0
    sample_rate = 16000
    for _, _, frame in frames:
        # frame is H2 (2B) + mSBC (57B) [+ 1B pad]
        msbc_payload = bytes(frame[2:59])
        if len(msbc_payload) != 57 or msbc_payload[0] != MSBC_SYNCWORD:
            err_frames += 1
            continue
        try:
            pkt = av.Packet(msbc_payload)
            decoded = codec.decode(pkt)
            for af in decoded:
                sample_rate = af.sample_rate
                arr = af.to_ndarray()
                # Convert planar/packed float or int to mono int16
                if arr.ndim == 2:
                    arr = arr[0]
                if np.issubdtype(arr.dtype, np.floating):
                    arr = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16)
                elif arr.dtype != np.int16:
                    arr = arr.astype(np.int16)
                pcm_chunks.append(arr)
            if decoded:
                ok_frames += 1
            else:
                err_frames += 1
        except Exception:
            err_frames += 1
    if pcm_chunks:
        pcm = np.concatenate(pcm_chunks)
    else:
        pcm = np.zeros(0, dtype=np.int16)
    return pcm, sample_rate, ok_frames, err_frames


def write_wav(path: str, pcm: np.ndarray, sample_rate: int):
    Path(path).parent.mkdir(parents=True, exist_ok=True)
    with wave.open(path, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        wf.writeframes(pcm.tobytes())


async def cmd_pair_and_capture(moniker: str, timeout_sec: float = 75.0):
    Path(BOND_STORE_PATH).parent.mkdir(parents=True, exist_ok=True)
    transport, _ = await open_usb_hci(moniker)
    try:
        keystore = JsonKeyStore(namespace="misay", filename=BOND_STORE_PATH)
        device = Device.with_hci(
            "Misay",
            hci.Address("F0:F1:F2:F3:F4:F5"),
            transport.source,
            transport.sink,
        )
        device.keystore = keystore
        device.pairing_config_factory = lambda connection: PairingConfig(
            sc=False,
            mitm=False,
            bonding=True,
            delegate=PairingDelegate(io_capability=PairingDelegate.NO_OUTPUT_NO_INPUT),
        )

        print("Powering on HCI controller ...", flush=True)
        await asyncio.wait_for(device.power_on(), timeout=10.0)
        ver_resp = await device.host.send_command(
            hci.HCI_Read_Local_Version_Information_Command(), check_result=False
        )
        bd_resp = await device.host.send_command(
            hci.HCI_Read_BD_ADDR_Command(), check_result=False
        )
        print(
            f"Adapter ready: lmp_sub=0x{ver_resp.return_parameters.lmp_subversion:04X} "
            f"bd_addr={bd_resp.return_parameters.bd_addr}",
            flush=True,
        )

        # Retry scan -> connect -> pair loop (handles BLE 0x3E sync timeouts & waiting for pairing mode)
        connection = None
        last_err = None
        pair_deadline = time.monotonic() + 180.0
        attempt = 0
        while time.monotonic() < pair_deadline:
            attempt += 1
            target_adv_event = asyncio.Event()
            target_info = {}

            def on_adv(adv):
                addr_s = str(adv.address).upper()
                addr_bare = addr_s.split("/")[0]
                name = ad_name(adv)
                name_low = name.lower()
                raw_match = (bool(TARGET_ADDR_STR) and addr_bare == TARGET_ADDR_STR) or any(
                    kw in name_low for kw in TARGET_NAME_KEYWORDS
                )
                if raw_match and not adv.is_connectable:
                    print(
                        f"TARGET SEEN (non-connectable): addr={adv.address} rssi={adv.rssi} name={name!r}",
                        flush=True,
                    )
                if raw_match and adv.is_connectable and not target_adv_event.is_set():
                    print(
                        f"TARGET FOUND (attempt {attempt}): addr={adv.address} rssi={adv.rssi} name={name!r}",
                        flush=True,
                    )
                    target_info["adv"] = adv
                    target_info["addr"] = adv.address
                    target_info["name"] = name
                    target_adv_event.set()

            device.on("advertisement", on_adv)
            print(
                f"SCANNING_FOR_REMOTE (attempt {attempt}): 请同时按住遥控器「主页键 + 菜单键」进入配对模式 ...",
                flush=True,
            )
            rem = max(5.0, pair_deadline - time.monotonic())
            await device.start_scanning(active=True)
            try:
                await asyncio.wait_for(target_adv_event.wait(), timeout=rem)
            finally:
                device.remove_listener("advertisement", on_adv)
                await device.stop_scanning()

            addr = target_info["addr"]
            print(f"Connecting to {addr} with min_interval=7.5ms max_interval=7.5ms ...", flush=True)
            try:
                connection = await device.connect(
                    addr,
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
            except Exception as exc:
                last_err = exc
                print(f"  connect failed ({exc!r}); retrying in 1s ...", flush=True)
                await asyncio.sleep(1.0)
                continue

            print(
                f"CONNECTED: handle=0x{connection.handle:04X} peer={connection.peer_address} "
                f"params={getattr(connection, 'parameters', None)}",
                flush=True,
            )
            connection.on("connection_parameters_update", lambda: print(f"CONN_PARAMS_UPDATED: {connection.parameters}", flush=True))
            connection.on("disconnection", lambda reason: print(f"DISCONNECTED reason={reason}", flush=True))

            try:
                await asyncio.sleep(0.25)
                existing_keys = await keystore.get(str(connection.peer_address))
                if existing_keys is not None:
                    print("Existing bond found; encrypting ...", flush=True)
                    try:
                        await connection.encrypt()
                        print("ENCRYPTED OK", flush=True)
                    except Exception as exc:
                        print(f"encrypt() failed ({exc!r}); re-pairing ...", flush=True)
                        await connection.pair()
                        print("RE-PAIRED OK", flush=True)
                else:
                    print("Pairing (Just Works, bonding=True) ...", flush=True)
                    await connection.pair()
                    print("PAIRED OK", flush=True)
                break
            except (Exception, asyncio.CancelledError) as exc:
                last_err = exc
                print(f"  pair/encrypt failed ({exc!r}); retrying in 1s ...", flush=True)
                connection = None
                await asyncio.sleep(1.0)

        if connection is None:
            raise RuntimeError(f"Failed to connect and pair within 60s: {last_err!r}")

        peer = Peer(connection)
        try:
            mtu = await peer.request_mtu(247)
            print(f"NEGOTIATED MTU: {mtu}", flush=True)
        except Exception as exc:
            print(f"request_mtu(247) warning: {exc!r} (current={connection.att_mtu})", flush=True)

        try:
            await connection.update_parameters(7.5, 7.5, 0, 2000)
            print(f"Requested conn update 7.5ms; current={connection.parameters}", flush=True)
        except Exception as exc:
            print(f"update_parameters warning: {exc!r}", flush=True)

        print("Discovering GATT services ...", flush=True)
        services = await peer.discover_services()
        for s in services:
            print(f"  SVC {s.uuid} [{s.handle}..{s.end_group_handle}]", flush=True)

        # Read Battery & DIS if present
        for svc in services:
            if svc.uuid == BATTERY_SERVICE_UUID:
                chars = await peer.discover_characteristics(service=svc)
                for ch in chars:
                    if ch.uuid == BATTERY_LEVEL_UUID:
                        try:
                            val = await peer.read_value(ch)
                            print(f"  BATTERY: {val[0]}%", flush=True)
                        except Exception as exc:
                            print(f"  BATTERY read err: {exc!r}", flush=True)
            elif svc.uuid == DIS_SERVICE_UUID:
                chars = await peer.discover_characteristics(service=svc)
                for ch in chars:
                    try:
                        val = await peer.read_value(ch)
                        print(f"  DIS {ch.uuid}: {val!r} ({val.hex(' ')})", flush=True)
                    except Exception as exc:
                        print(f"  DIS {ch.uuid} read err: {exc!r}", flush=True)

        hid_svcs = [s for s in services if s.uuid == HID_SERVICE_UUID]
        if not hid_svcs:
            raise RuntimeError("0x1812 HID service not found on remote!")
        hid_svc = hid_svcs[0]
        hid_chars = await peer.discover_characteristics(service=hid_svc)
        print(f"\n=== 0x1812 HID CHARACTERISTICS ({len(hid_chars)}) ===", flush=True)

        report_chars = []
        report_meta = {}
        report4_char = None

        for ch in hid_chars:
            descs = await peer.discover_descriptors(ch)
            desc_uuids = [str(d.type) for d in descs]
            has_cccd = any(d.type == UUID.from_16_bits(0x2902) for d in descs)
            props_str = str(ch.properties)

            if ch.uuid == REPORT_MAP_UUID:
                try:
                    rmap = await peer.read_value(ch)
                    print(
                        f"  REPORT_MAP (0x2A4B) h=0x{ch.handle:04X} len={len(rmap)}B: {rmap.hex(' ')}",
                        flush=True,
                    )
                except Exception as exc:
                    print(f"  REPORT_MAP read err: {exc!r}", flush=True)
                continue

            if ch.uuid == REPORT_UUID:
                rid = None
                rtype = None
                for d in descs:
                    if d.type == REPORT_REF_UUID:
                        try:
                            ref = await peer.read_value(d)
                            if len(ref) >= 2:
                                rid, rtype = ref[0], ref[1]
                        except Exception as exc:
                            print(f"    2908 read err h=0x{d.handle:04X}: {exc!r}", flush=True)
                rt_name = {1: "Input", 2: "Output", 3: "Feature"}.get(rtype, str(rtype))
                print(
                    f"  REPORT h=0x{ch.handle:04X} rid={rid} type={rt_name}({rtype}) "
                    f"props={props_str} cccd={has_cccd} descs={desc_uuids}",
                    flush=True,
                )
                report_meta[ch.handle] = {
                    "rid": rid,
                    "rtype": rtype,
                    "props": props_str,
                    "char": ch,
                }
                if rid == HID_MSBC_ENABLE_REPORT and (
                    ch.properties & Characteristic.Properties.WRITE
                    or ch.properties & Characteristic.Properties.WRITE_WITHOUT_RESPONSE
                ):
                    report4_char = ch
                if has_cccd or (ch.properties & Characteristic.Properties.NOTIFY):
                    report_chars.append((ch, rid, rtype))
            else:
                print(
                    f"  CHAR {ch.uuid} h=0x{ch.handle:04X} props={props_str} descs={desc_uuids}",
                    flush=True,
                )

        # Subscribe to ALL notifiable 0x2A4D characteristics
        events = []
        t0 = time.perf_counter()
        state = {
            "voice_active": False,
            "voice_started_wall": None,
            "voice_stopped_wall": None,
            "last_audio_wall": None,
            "audio_before_enable": 0,
            "audio_after_enable": 0,
            "mic_cmd_sent": False,
            "mic_cmd_enable_task": None,
            "mic_cmd_disable_task": None,
        }

        async def send_report4(enable: bool, reason: str):
            if report4_char is None:
                return
            cmd = bytes([0, 0, 0, 0x80, 1 if enable else 0] + [0] * 15)
            with_resp = not bool(report4_char.properties & Characteristic.Properties.WRITE_WITHOUT_RESPONSE)
            try:
                await peer.write_value(report4_char, cmd, with_response=with_resp)
                print(
                    f"  [+{((time.perf_counter()-t0)*1000):7.1f}ms] REPORT4 enable={enable} "
                    f"with_resp={with_resp} reason={reason} OK",
                    flush=True,
                )
                state["mic_cmd_sent"] = enable
            except Exception as exc:
                print(
                    f"  [+{((time.perf_counter()-t0)*1000):7.1f}ms] REPORT4 enable={enable} "
                    f"FAILED: {exc!r} — retrying opposite mode",
                    flush=True,
                )
                try:
                    await peer.write_value(report4_char, cmd, with_response=not with_resp)
                    print("    retry OK", flush=True)
                    state["mic_cmd_sent"] = enable
                except Exception as exc2:
                    print(f"    retry FAILED: {exc2!r}", flush=True)

        async def delayed_enable_if_needed(reason: str):
            await asyncio.sleep(0.08)
            if state["voice_active"] and state["audio_before_enable"] == 0 and not state["mic_cmd_sent"]:
                await send_report4(True, f"{reason}_no_audio_after_80ms")

        async def delayed_disable():
            await asyncio.sleep(0.20)
            if not state["voice_active"] and state["mic_cmd_sent"]:
                await send_report4(False, "tail_200ms_after_release")

        def make_cb(ch, rid, rtype):
            def cb(value: bytes):
                raw = bytes(value)
                t_ms = (time.perf_counter() - t0) * 1000.0
                events.append({"t_ms": t_ms, "h": ch.handle, "rid": rid, "rtype": rtype, "raw": raw})

                is_audio = (rid in HID_MSBC_AUDIO_REPORTS) or (len(raw) >= 20 and rid != HID_MSBC_CONTROL_REPORT)
                if is_audio:
                    state["last_audio_wall"] = time.monotonic()
                    if state["mic_cmd_sent"]:
                        state["audio_after_enable"] += 1
                    else:
                        state["audio_before_enable"] += 1

                if rid == HID_MSBC_CONTROL_REPORT:
                    print(f"  [+{t_ms:7.1f}ms] REPORT5 CTRL ({len(raw)}B): {raw.hex(' ')}", flush=True)
                    if len(raw) >= 1 and raw[0] == 1:
                        state["voice_active"] = True
                        state["voice_started_wall"] = time.monotonic()
                        state["voice_stopped_wall"] = None
                        if report4_char is not None:
                            asyncio.create_task(delayed_enable_if_needed("report5_01"))
                    elif len(raw) >= 1 and raw[0] == 0:
                        state["voice_active"] = False
                        state["voice_stopped_wall"] = time.monotonic()
                        if report4_char is not None:
                            asyncio.create_task(delayed_disable())
                elif rtype == 1 and len(raw) == 8:
                    print(f"  [+{t_ms:7.1f}ms] KBD rid={rid} h=0x{ch.handle:04X}: {raw.hex(' ')}", flush=True)
                    if 0x3E in raw[2:]:
                        state["voice_active"] = True
                        state["voice_started_wall"] = time.monotonic()
                        state["voice_stopped_wall"] = None
                        if report4_char is not None:
                            asyncio.create_task(delayed_enable_if_needed("kbd_0x3E"))
                    elif state["voice_active"] and raw == b"\x00" * 8:
                        state["voice_active"] = False
                        state["voice_stopped_wall"] = time.monotonic()
                        if report4_char is not None:
                            asyncio.create_task(delayed_disable())
                elif not is_audio or len(events) <= 10 or (state["audio_before_enable"] + state["audio_after_enable"]) % 50 == 1:
                    print(f"  [+{t_ms:7.1f}ms] NOTIFY rid={rid} rtype={rtype} h=0x{ch.handle:04X} ({len(raw)}B): {raw[:24].hex(' ')}", flush=True)

            return cb

        print("\n=== SUBSCRIBING ALL NOTIFIABLE 0x2A4D REPORTS ===", flush=True)
        for ch, rid, rtype in report_chars:
            try:
                await peer.subscribe(ch, make_cb(ch, rid, rtype))
                print(f"  SUBSCRIBED h=0x{ch.handle:04X} rid={rid} rtype={rtype}", flush=True)
            except Exception as exc:
                print(f"  SUBSCRIBE FAILED h=0x{ch.handle:04X} rid={rid}: {exc!r}", flush=True)

        print(
            "\nREADY_FOR_VOICE: 已连接并订阅全部 HID Report！请按住遥控器「语音键」说 3–5 秒话再松手 ...",
            flush=True,
        )

        wait_start = time.monotonic()
        while time.monotonic() - wait_start < timeout_sec:
            await asyncio.sleep(0.25)
            now = time.monotonic()
            total_aud = state["audio_before_enable"] + state["audio_after_enable"]
            if total_aud >= 10 and state["voice_stopped_wall"] and (now - state["voice_stopped_wall"]) >= 2.5:
                break
            if total_aud >= 10 and state["last_audio_wall"] and (now - state["last_audio_wall"]) >= 3.0:
                break

        if state["mic_cmd_sent"]:
            await send_report4(False, "final_cleanup")

        print(
            f"\n=== CAPTURE SUMMARY ===\n"
            f"Negotiated MTU: {connection.att_mtu}\n"
            f"Connection params: {connection.parameters}\n"
            f"Total notifications: {len(events)}\n"
            f"Audio-like packets: before_report4={state['audio_before_enable']} after_report4={state['audio_after_enable']}",
            flush=True,
        )

        with open(CAPTURE_JSONL_PATH, "w", encoding="utf-8") as f:
            for ev in events:
                f.write(
                    json.dumps(
                        {
                            "t_ms": round(ev["t_ms"], 3),
                            "h": ev["h"],
                            "rid": ev["rid"],
                            "rtype": ev["rtype"],
                            "hex": ev["raw"].hex(),
                        }
                    )
                    + "\n"
                )
        print(f"Saved raw JSONL to {CAPTURE_JSONL_PATH}", flush=True)

        # Per-handle stats
        by_h = collections.defaultdict(list)
        for ev in events:
            by_h[(ev["h"], ev["rid"], ev["rtype"])].append(ev)
        for (h_val, rid, rtype), rows in sorted(by_h.items()):
            lens = collections.Counter(len(r["raw"]) for r in rows)
            span = rows[-1]["t_ms"] - rows[0]["t_ms"] if len(rows) > 1 else 0.0
            dts = sorted(rows[i]["t_ms"] - rows[i - 1]["t_ms"] for i in range(1, len(rows)))
            dmed = dts[len(dts) // 2] if dts else 0.0
            dmin = dts[0] if dts else 0.0
            dmax = dts[-1] if dts else 0.0
            print(
                f"  h=0x{h_val:04X} rid={rid} rtype={rtype}: count={len(rows)} span={span:.1f}ms "
                f"dt[min/med/max]={dmin:.2f}/{dmed:.2f}/{dmax:.2f}ms lens={dict(lens)}",
                flush=True,
            )

        # Reassemble mSBC H2 frames (direct >=59B OR 3x20B across Report 6/7/8)
        direct_frames = []
        reassembled_frames = []
        pending = {}
        for ev in events:
            raw = ev["raw"]
            rid = ev["rid"]
            if len(raw) >= 59 and raw[0] == 0x01 and raw[1] in H2_SEQ and raw[2] == MSBC_SYNCWORD:
                direct_frames.append((ev["t_ms"], raw[1], raw[:60]))
            elif rid in (6, 7, 8) and len(raw) == 20:
                if rid == 6:
                    pending = {6: raw}
                elif rid == 7 and 6 in pending:
                    pending[7] = raw
                elif rid == 8 and 6 in pending and 7 in pending:
                    frame = pending[6] + pending[7] + raw
                    pending = {}
                    if frame[0] == 0x01 and frame[1] in H2_SEQ and frame[2] == MSBC_SYNCWORD:
                        reassembled_frames.append((ev["t_ms"], frame[1], frame))
                else:
                    pending = {}

        frames = direct_frames if len(direct_frames) >= len(reassembled_frames) else reassembled_frames
        mode = "direct" if len(direct_frames) >= len(reassembled_frames) else "reassembled_6_7_8"
        print(
            f"\n=== mSBC H2 STATS (mode={mode}) ===\n"
            f"Valid H2 frames: {len(frames)} (direct={len(direct_frames)}, reassembled={len(reassembled_frames)})",
            flush=True,
        )
        if len(frames) >= 2:
            drops = 0
            for i in range(1, len(frames)):
                prev_i = H2_SEQ.index(frames[i - 1][1])
                cur_i = H2_SEQ.index(frames[i][1])
                step = (cur_i - prev_i) % 4
                if step == 0:
                    step = 4
                drops += step - 1
            total_exp = len(frames) + drops
            span_s = (frames[-1][0] - frames[0][0]) / 1000.0
            fps = (len(frames) - 1) / span_s if span_s > 0 else 0.0
            print(
                f"Span={span_s:.3f}s Rate={fps:.2f} fps (ideal=133.33) "
                f"SeqDrops={drops}/{total_exp} ({100.0 * drops / total_exp:.2f}%)",
                flush=True,
            )

            pcm, sr, ok_f, err_f = decode_msbc_frames(frames)
            write_wav(WAV_OUTPUT_PATH, pcm, sr)
            if len(pcm) > 0:
                peak = int(np.max(np.abs(pcm.astype(np.int32))))
                rms = float(math.sqrt(float(np.mean(pcm.astype(np.float64) ** 2))))
                dur_s = len(pcm) / float(sr)
            else:
                peak, rms, dur_s = 0, 0.0, 0.0
            print(
                f"DECODED WAV: {WAV_OUTPUT_PATH} sr={sr}Hz samples={len(pcm)} dur={dur_s:.3f}s "
                f"ok_frames={ok_f} err_frames={err_f} peak={peak}/32767 rms={rms:.1f}",
                flush=True,
            )
        else:
            print("NO valid mSBC H2 frames decoded.", flush=True)
            # Show sample of any >=18B notifications to help diagnose alternate codec/framing
            long_evs = [e for e in events if len(e["raw"]) >= 18]
            for e in long_evs[:10]:
                print(
                    f"  SAMPLE +{e['t_ms']:7.1f}ms rid={e['rid']} h=0x{e['h']:04X} ({len(e['raw'])}B): {e['raw'].hex(' ')}",
                    flush=True,
                )

        await connection.disconnect()
    finally:
        await transport.close()


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) < 2 or sys.argv[1] not in ("hci-check", "pair-and-capture"):
        print("Usage: win_ble_direct_voice.py {hci-check|pair-and-capture} [usb_moniker] [timeout_sec]")
        return 1
    cmd = sys.argv[1]
    moniker = sys.argv[2] if len(sys.argv) >= 3 else DEFAULT_USB_MONIKER
    if cmd == "hci-check":
        asyncio.run(cmd_hci_check(moniker))
    else:
        t = float(sys.argv[3]) if len(sys.argv) >= 4 else 75.0
        asyncio.run(cmd_pair_and_capture(moniker, t))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
