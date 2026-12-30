"""Comprehensive offline tests for Xiaomi Remote 2 (RC001) & 2 Pro (RC003 / ARN9) adaptation."""

from __future__ import annotations

import asyncio
import json
import struct
import tempfile
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

import numpy as np

from misay.atvv_protocol import (
    ATVV_AUDIO_UUID,
    ATVV_CONTROL_UUID,
    ATVV_SERVICE_UUID,
    ATVV_TX_UUID,
    BATTERY_LEVEL_STATUS_UUID,
    DIS_FIRMWARE_REV_UUID,
    DIS_MODEL_NUMBER_UUID,
    DIS_SERVICE_UUID,
    AtvvAudioStreamDecoder,
    AtvvSessionController,
    ImaAdpcmDecoder,
    PcmSmoother,
    encode_get_caps,
    encode_mic_close,
    encode_mic_extend,
    encode_mic_open,
    parse_atvv_capabilities,
    parse_atvv_control,
    parse_battery_level_status,
)
from misay.audio_bridge import VirtualMicBridge, _SampleFifo
from misay.ble_remote import BleRemoteBridge
from misay.config import (
    DEFAULT_BUTTON_MAPPINGS,
    MisayConfig,
    load_config,
    save_config,
)
from misay.hid_report_map import HidReportMap, decode_consumer_fallback
from misay.input_injector import InputInjector
from misay.mac_ble_corebluetooth import CoreBluetoothHidBlockedError, run_corebluetooth_session
from misay.plugins.loader import (
    describe_plugins,
    list_builtin_remote_catalog,
    load_remote_profiles,
    select_best_remote_profile,
)
from misay.plugins.remotes.base import RemoteProfile
from misay.plugins.remotes.xiaomi_2_atvv import Xiaomi2AtvvProfile
from misay.plugins.remotes.xiaomi_2_pro_atvv import Xiaomi2ProAtvvProfile
from misay.plugins.remotes.xiaomi_4s_hid_msbc import Xiaomi4SHidMsbcProfile
from misay.web_server import ControlPanelServer

ROOT = Path(__file__).resolve().parent.parent


class TestImaAdpcmAndSmoother(unittest.TestCase):
    def test_golden_vectors_high_nibble_first_rc001_rc003(self):
        dec = ImaAdpcmDecoder(low_nibble_first=False)
        self.assertEqual(dec.decode(b"\x11").tolist(), [1, 2])
        dec.reset(0, 0)
        self.assertEqual(dec.decode(b"\x7f").tolist(), [11, -19])
        dec.reset(0, 0)
        self.assertEqual(
            dec.decode(b"\x00\x7f\x80\xff").tolist(),
            [0, 0, 11, -19, -23, -20, -72, -184],
        )

    def test_low_nibble_first_for_arn9(self):
        dec_low = ImaAdpcmDecoder(low_nibble_first=True)
        # 0xF7 with low-nibble-first decodes 0x7 then 0xF, matching 0x7F high-nibble-first
        dec_high = ImaAdpcmDecoder(low_nibble_first=False)
        self.assertEqual(dec_low.decode(b"\xf7").tolist(), dec_high.decode(b"\x7f").tolist())

    def test_clamping_and_reset(self):
        dec = ImaAdpcmDecoder()
        dec.reset(100_000, 999)
        self.assertEqual(dec.predictor, 32767)
        self.assertEqual(dec.step_index, 88)
        dec.reset(-100_000, -10)
        self.assertEqual(dec.predictor, -32768)
        self.assertEqual(dec.step_index, 0)
        self.assertEqual(dec.decode(b"").size, 0)

    def test_pcm_smoother_cross_chunk_continuity(self):
        s_one = PcmSmoother(enabled=True)
        full = np.array([0, 400, 800, 1200, 400, -400], dtype=np.int16)
        out_full = s_one.process(full)

        s_split = PcmSmoother(enabled=True)
        out_a = s_split.process(full[:3])
        out_b = s_split.process(full[3:])
        np.testing.assert_array_equal(out_full, np.concatenate([out_a, out_b]))

        s_split.reset()
        self.assertEqual(int(s_split.process(np.array([1234], dtype=np.int16))[0]), 1234)


class TestAtvvProtocolParsing(unittest.TestCase):
    def test_capabilities_v10_legacy_and_v04(self):
        # Standard v1.0 RC001/RC003 fixture: 0b 01 00 02 03 00 78
        caps = parse_atvv_capabilities(bytes.fromhex("0b010002030078"))
        self.assertIsNotNone(caps)
        self.assertEqual(caps.version, 0x0100)
        self.assertEqual(caps.codecs, 0x02)
        self.assertEqual(caps.interaction, 0x03)
        self.assertEqual(caps.frame_size, 120)
        self.assertEqual(caps.selected_codec, 0x02)
        self.assertEqual(caps.sample_rate, 16000)

        # Zero frame_size falls back to 120
        caps_zero = parse_atvv_capabilities(bytes.fromhex("0b010002030000"))
        self.assertEqual(caps_zero.frame_size, 120)

        # Legacy shifted v1.0 layout (codecs in byte[4])
        caps_legacy = parse_atvv_capabilities(bytes.fromhex("0b0100000200780014"))
        self.assertIsNotNone(caps_legacy)
        self.assertEqual(caps_legacy.selected_codec, 0x02)
        self.assertEqual(caps_legacy.sample_rate, 16000)
        self.assertEqual(caps_legacy.transfer_size, 20)

        # Firmware 2671 guard: do NOT merge byte[4] into codecs when byte[3] already advertises 0x02
        caps_2671 = parse_atvv_capabilities(bytes.fromhex("0b0100020300780014"))
        self.assertEqual(caps_2671.codecs, 0x02)

        # Pre-v1.0 (v0.4) 9-byte layout with 8kHz codec
        caps_v04 = parse_atvv_capabilities(bytes.fromhex("0b0004000100780014"))
        self.assertIsNotNone(caps_v04)
        self.assertEqual(caps_v04.version, 0x0004)
        self.assertEqual(caps_v04.sample_rate, 8000)
        self.assertEqual(caps_v04.selected_codec, 0x01)

        # Malformed / unsupported
        self.assertIsNone(parse_atvv_capabilities(b"\x0b\x01\x00"))
        self.assertIsNone(parse_atvv_capabilities(bytes.fromhex("0b000400020078")))  # <9B for v0.4
        self.assertIsNone(parse_atvv_capabilities(bytes.fromhex("0b010000000078")))  # empty codecs

    def test_command_encoding_and_control_events(self):
        self.assertEqual(encode_get_caps(), bytes([0x0A, 0x01, 0x00, 0x00, 0x03, 0x03]))
        self.assertEqual(encode_mic_open(0x0100, 0x02), bytes([0x0C, 0x00]))
        self.assertEqual(encode_mic_open(0x0004, 0x02), bytes([0x0C, 0x00, 0x02]))
        self.assertEqual(encode_mic_close(0x0100, 7), bytes([0x0D, 7]))
        self.assertEqual(encode_mic_close(0x0004, 7), bytes([0x0D]))
        self.assertEqual(encode_mic_extend(0x0100, 7), bytes([0x0E, 7]))
        self.assertIsNone(encode_mic_extend(0x0004, 7))

        self.assertEqual(parse_atvv_control(b"\x08").kind, "mic_request")
        ev_start = parse_atvv_control(bytes.fromhex("04030207"))
        self.assertEqual((ev_start.kind, ev_start.interaction, ev_start.codec, ev_start.session_id), ("audio_start", 3, 2, 7))
        self.assertEqual(parse_atvv_control(b"\x00").kind, "audio_stop")

        # Negative big-endian int16 predictor in AUDIO_SYNC (0x0A)
        sync_pkt = bytes([0x0A, 0, 0, 0]) + struct.pack(">h", -1234) + bytes([25])
        ev_sync = parse_atvv_control(sync_pkt)
        self.assertEqual((ev_sync.kind, ev_sync.predictor, ev_sync.step_index), ("audio_sync", -1234, 25))
        self.assertIsNone(parse_atvv_control(b"\x0a\x00\x00"))

        ev_err = parse_atvv_control(b"\x0c\x0f")
        self.assertEqual((ev_err.kind, ev_err.error_code), ("mic_open_error", 0x0F))
        self.assertEqual(parse_atvv_control(b"\x7f").kind, "unknown")
        self.assertIsNone(parse_atvv_control(b""))

    def test_battery_level_status_0x2bed_parser(self):
        # bit0=present, bits1-2=wired ext, bits3-4=wireless ext, bits5-6=charge_state
        def make_pkt(present=1, wired=0, wireless=0, charge=0):
            ps = present | (wired << 1) | (wireless << 3) | (charge << 5)
            return bytes([0x01, ps & 0xFF, (ps >> 8) & 0xFF])

        self.assertEqual(parse_battery_level_status(make_pkt(1, 1, 0, 1)), "charging")
        self.assertEqual(parse_battery_level_status(make_pkt(1, 1, 0, 0)), "external_power")
        self.assertEqual(parse_battery_level_status(make_pkt(1, 0, 1, 0)), "external_power")
        self.assertEqual(parse_battery_level_status(make_pkt(1, 0, 0, 0)), "on_battery")
        self.assertEqual(parse_battery_level_status(make_pkt(0, 0, 0, 0)), "unknown")
        self.assertIsNone(parse_battery_level_status(b"\x01\x01"))


class TestAtvvAudioStreamDecoder(unittest.TestCase):
    def test_rc001_short_voice_40_plus_80_bytes(self):
        sd = AtvvAudioStreamDecoder(frame_size=120, low_nibble_first=False, smooth=False)
        pcm1, n1 = sd.feed(b"\x11" * 40)
        self.assertEqual((pcm1.size, n1), (0, 0))
        pcm2, n2 = sd.feed(b"\x11" * 80)
        self.assertEqual((pcm2.size, n2), (240, 1))
        self.assertEqual(sd.pending_bytes, 0)
        self.assertFalse(sd.header_mode)

    def test_fragmented_20b_and_coalesced_244b_packets(self):
        sd = AtvvAudioStreamDecoder(frame_size=120, smooth=False)
        total = 0
        for _ in range(6):
            pcm, cnt = sd.feed(b"\x11" * 20)
            total += pcm.size
        self.assertEqual(total, 240)

        sd2 = AtvvAudioStreamDecoder(frame_size=120, smooth=False)
        # First chunk probes exact 120B plain, then coalesced 244B yields 2 frames + 4B tail
        p0, c0 = sd2.feed(b"\x11" * 120)
        self.assertEqual((p0.size, c0), (240, 1))
        p1, c1 = sd2.feed(b"\x11" * 244)
        self.assertEqual((p1.size, c1), (480, 2))
        self.assertEqual(sd2.pending_bytes, 4)

    def test_headered_6b_frame_auto_detect_and_inline_sync(self):
        sd = AtvvAudioStreamDecoder(frame_size=120, smooth=False)
        hdr = bytes([0x00, 0x01, 0x00]) + struct.pack(">h", 500) + bytes([10])
        frame = hdr + b"\x00" * 120
        pcm, cnt = sd.feed(frame)
        self.assertTrue(sd.header_mode)
        self.assertEqual((pcm.size, cnt), (240, 1))
        # First decoded sample starts near inline predictor=500 (diff with nibble 0 at step 10)
        self.assertGreater(int(pcm[0]), 495)
        self.assertLess(int(pcm[0]), 515)

    def test_sync_discards_partial_tail_and_20_sessions_clean(self):
        sd = AtvvAudioStreamDecoder(frame_size=120, smooth=False)
        for _ in range(20):
            sd.reset_stream(frame_size=120)
            p_part, _ = sd.feed(b"\x22" * 40)
            self.assertEqual(p_part.size, 0)
            discarded = sd.apply_sync(-200, 5)
            self.assertEqual(discarded, 40)
            pcm, cnt = sd.feed(b"\x00" * 120)
            self.assertEqual((pcm.size, cnt), (240, 1))
            self.assertLess(int(pcm[0]), -190)


class TestAtvvSessionController(unittest.TestCase):
    def test_retry_deferred_mic_open_extend_and_stop(self):
        async def _run():
            sent = []
            started = []
            stopped = []
            pcm_chunks = []

            async def write_tx(data: bytes):
                sent.append(data)

            ctrl = AtvvSessionController(
                write_tx=write_tx,
                on_stream_start=lambda sid, sr: started.append((sid, sr)),
                on_pcm=lambda pcm, sr, n: pcm_chunks.append((pcm.size, sr, n)),
                on_stream_stop=lambda reason: stopped.append(reason),
                caps_retry_delays_s=(0.03, 0.03),
                extend_interval_s=0.04,
            )
            await ctrl.start()
            self.assertEqual(sent[0], encode_get_caps())

            # Wait for at least one GET_CAPS retry before CAPS_RESP arrives
            await asyncio.sleep(0.05)
            self.assertGreaterEqual(len(sent), 2)

            # Early MIC_REQUEST before CAPS_RESP must defer MIC_OPEN
            await ctrl.on_control_notify(b"\x08")
            self.assertFalse(any(p[0] == 0x0C for p in sent))

            # Now CAPS_RESP arrives -> triggers deferred MIC_OPEN [0x0C, 0x00]
            await ctrl.on_control_notify(bytes.fromhex("0b010002030078"))
            self.assertIn(bytes([0x0C, 0x00]), sent)

            # AUDIO_START session=7, 16kHz codec=0x02
            await ctrl.on_control_notify(bytes.fromhex("04030207"))
            self.assertEqual(started, [(7, 16000)])

            # Feed 120B split across two packets
            ctrl.on_audio_notify(b"\x11" * 40)
            ctrl.on_audio_notify(b"\x11" * 80)
            self.assertEqual(pcm_chunks, [(240, 16000, 1)])

            # Let MIC_EXTEND fire at least once
            await asyncio.sleep(0.07)
            self.assertIn(bytes([0x0E, 7]), sent)

            # AUDIO_STOP -> sends MIC_CLOSE [0x0D, 7] and invokes callback
            await ctrl.on_control_notify(b"\x00")
            self.assertIn(bytes([0x0D, 7]), sent)
            self.assertEqual(stopped, ["audio_stop"])
            await ctrl.close()

        asyncio.run(_run())

    def test_direct_audio_start_without_0x08(self):
        async def _run():
            sent = []
            started = []
            ctrl = AtvvSessionController(
                write_tx=lambda d: _append_async(sent, d),
                on_stream_start=lambda sid, sr: started.append((sid, sr)),
                caps_retry_delays_s=(1.0,),
                extend_interval_s=5.0,
            )
            await ctrl.start()
            await ctrl.on_control_notify(bytes.fromhex("0b010002030078"))
            await ctrl.on_control_notify(bytes.fromhex("04030203"))
            self.assertEqual(started, [(3, 16000)])
            await ctrl.force_stop("watchdog")
            self.assertIn(bytes([0x0D, 3]), sent)
            await ctrl.close()

        asyncio.run(_run())


async def _append_async(lst, item):
    lst.append(item)


class TestHidReportMapAndProfiles(unittest.TestCase):
    def test_parse_keyboard_and_consumer_array_and_bitfield(self):
        # Minimal HID descriptor: Keyboard rid=1 + Consumer 16-bit LE array rid=2
        desc_array = bytes([
            0x05, 0x07,        # Usage Page (Keyboard)
            0x85, 0x01,        # Report ID (1)
            0x75, 0x08,        # Report Size (8)
            0x95, 0x06,        # Report Count (6)
            0x81, 0x00,        # Input (Data, Array)
            0x05, 0x0C,        # Usage Page (Consumer)
            0x85, 0x02,        # Report ID (2)
            0x75, 0x10,        # Report Size (16)
            0x95, 0x02,        # Report Count (2)
            0x81, 0x00,        # Input (Data, Array)
        ])
        rm = HidReportMap.parse(desc_array)
        self.assertTrue(rm.is_keyboard_report(1))
        self.assertTrue(rm.is_consumer_report(2))
        self.assertEqual(rm.decode_consumer(2, struct.pack("<HH", 0x00E9, 0x0224)), {0x00E9, 0x0224})

        # Consumer 1-bit Variable bitfield rid=3 with 2 usages (0x00E9, 0x00EA) + 6 pad bits
        desc_bits = bytes([
            0x05, 0x0C,
            0x85, 0x03,
            0x09, 0xE9,
            0x09, 0xEA,
            0x75, 0x01,
            0x95, 0x02,
            0x81, 0x02,        # Input (Data, Var)
            0x95, 0x06,
            0x81, 0x03,        # Input (Const, Var)
        ])
        rm2 = HidReportMap.parse(desc_bits)
        self.assertEqual(rm2.decode_consumer(3, bytes([0b00000010])), {0x00EA})

        # Truncated descriptor never raises
        rm_bad = HidReportMap.parse(b"\x05\x0c\x85")
        self.assertIsInstance(rm_bad, HidReportMap)

        # Fallback consumer decoder handles 2B LE and 3B 4S bitmask
        self.assertEqual(decode_consumer_fallback(struct.pack("<H", 0x00CD)), {0x00CD})
        self.assertEqual(decode_consumer_fallback(bytes([1 << 7, 0, 0])), {0x00E9})

    def test_profile_selection_matrix_and_tv_key(self):
        profiles = load_remote_profiles(user_dir=Path("/nonexistent/misay-plugins-dir"))
        names = [p.name for p in profiles]
        self.assertEqual(names[0], "xiaomi_4s_hid_msbc")
        self.assertIn("xiaomi_2_pro_atvv", names)
        self.assertIn("xiaomi_2_atvv", names)

        hid_only = {"00001812-0000-1000-8000-00805f9b34fb"}
        hid_and_atvv = hid_only | {ATVV_SERVICE_UUID}

        p_4s = select_best_remote_profile(profiles, hid_only, dis_model="", device_name="MI RC")
        self.assertEqual(p_4s.name, "xiaomi_4s_hid_msbc")

        p_rc001 = select_best_remote_profile(profiles, hid_and_atvv, dis_model="RC001", device_name="MI RC")
        self.assertEqual(p_rc001.name, "xiaomi_2_atvv")

        p_rc003 = select_best_remote_profile(profiles, hid_and_atvv, dis_model="RC003", device_name="小米蓝牙语音遥控器")
        self.assertEqual(p_rc003.name, "xiaomi_2_pro_atvv")
        self.assertTrue(p_rc003.supports_charging_status)

        p_arn9 = select_best_remote_profile(profiles, hid_and_atvv, dis_model="ARN9", device_name="MI RC")
        self.assertEqual(p_arn9.name, "xiaomi_2_pro_atvv")
        self.assertTrue(p_arn9.uses_low_nibble_first_adpcm(dis_model="ARN9"))
        self.assertFalse(p_rc003.uses_low_nibble_first_adpcm(dis_model="RC003"))

        p_name_2pro = select_best_remote_profile(profiles, hid_and_atvv, dis_model="", device_name="Xiaomi Bluetooth Remote 2 Pro")
        self.assertEqual(p_name_2pro.name, "xiaomi_2_pro_atvv")

        p_name_2 = select_best_remote_profile(profiles, hid_and_atvv, dis_model="", device_name="Xiaomi Bluetooth Remote 2")
        self.assertEqual(p_name_2.name, "xiaomi_2_atvv")

        # Unknown MI RC with ATVV defaults safely to RC001 (does NOT falsely claim charging)
        p_generic = select_best_remote_profile(profiles, hid_and_atvv, dis_model="", device_name="MI RC")
        self.assertEqual(p_generic.name, "xiaomi_2_atvv")
        self.assertFalse(p_generic.supports_charging_status)

        # TV key (0x35) maps properly and defaults to vol_mute; voice key (0x3E) stays hidden
        grp, toks, vdown = p_rc003.parse_non_voice_keys(1, 1, bytes([0, 0, 0x35, 0, 0, 0, 0, 0]))
        self.assertEqual((grp, toks, vdown), ("kbd", {"kbd:0x35"}, False))
        self.assertEqual(p_rc003.default_button_mappings()["kbd:0x35"], ["vol_mute"])
        grp_v, toks_v, vdown_v = p_rc003.parse_non_voice_keys(1, 1, bytes([0, 0, 0x3E, 0, 0, 0, 0, 0]))
        self.assertEqual((grp_v, toks_v, vdown_v), ("kbd", set(), True))

        # Built-in catalog exposes all 3 remotes
        catalog = list_builtin_remote_catalog()
        self.assertEqual([c["model_id"] for c in catalog], ["xiaomi_4s", "xiaomi_2", "xiaomi_2_pro"])

        # User drop-in plugin overrides built-in cleanly even without match_gatt override
        with tempfile.TemporaryDirectory() as td:
            rm_dir = Path(td) / "remotes"
            rm_dir.mkdir(parents=True)
            (rm_dir / "custom_rc.py").write_text(
                "from misay.plugins.remotes.base import RemoteProfile\n"
                "class CustomRC(RemoteProfile):\n"
                "    name = 'custom_rc'\n"
                "    priority = 10\n"
                "    def match_gatt(self, svcs, dis_model='', device_name=''): return 200\n"
                "    def get_mic_enable_payload(self, enable): return -1, b''\n"
                "    def parse_voice_control(self, rid, raw): return None\n"
                "    def extract_audio_frame(self, rid, raw, pending_20b): return None\n"
                "    def parse_non_voice_keys(self, rid, rtype, raw): return None\n",
                encoding="utf-8",
            )
            loaded = load_remote_profiles(user_dir=Path(td))
            picked = select_best_remote_profile(loaded, hid_and_atvv, dis_model="RC003", device_name="MI RC")
            self.assertEqual(picked.name, "custom_rc")
            desc = describe_plugins(user_dir=Path(td))
            self.assertTrue(all("voice_protocol" in r for r in desc["remotes"]))


class TestVirtualMicBridgePcmPath(unittest.TestCase):
    def test_feed_pcm_resamples_without_pyav_and_skips_msbc_flush(self):
        bridge = object.__new__(VirtualMicBridge)
        bridge.gain = 1.0
        bridge._stream_sr = 48000
        bridge._codec_lock = asyncio.Lock() if False else __import__("threading").Lock()
        bridge._fifo = _SampleFifo(max_samples=48000)
        bridge._decoder = mock.Mock()
        bridge._resampler = None
        bridge._active_codec = "adpcm"
        bridge._active_src_sr = 16000
        bridge._on_pcm_16k = None

        with mock.patch("misay.audio_bridge.av", None):
            bridge.start_utterance(codec="adpcm", src_sr=16000)
            bridge._decoder.reset.assert_not_called()
            pcm_in = np.linspace(-5000, 5000, 240, dtype=np.int16)
            self.assertTrue(bridge.feed_pcm(pcm_in, src_sr=16000, output_to_mic=True))
            out = bridge._fifo.pop_into(720)
            self.assertGreater(int(np.max(np.abs(out))), 1000)
            bridge.end_utterance()
            bridge._decoder.flush.assert_not_called()


class TestEndToEndSimulatedBleAndCoreBluetooth(unittest.TestCase):
    def test_simulated_usb_hci_rc003_session(self):
        class _FakeEmitter:
            def __init__(self):
                self._ls = {}

            def on(self, ev, cb):
                self._ls.setdefault(ev, []).append(cb)

            def remove_listener(self, ev, cb):
                if ev in self._ls and cb in self._ls[ev]:
                    self._ls[ev].remove(cb)

            def emit(self, ev, *args):
                for cb in list(self._ls.get(ev, [])):
                    cb(*args)

        class _FakeChar:
            def __init__(self, uuid, props=0, descs=None, handle=1):
                self.uuid = uuid
                self.properties = props
                self.descriptors = descs or []
                self.handle = handle

        class _FakeDesc:
            def __init__(self, dtype, value=b""):
                self.type = dtype
                self.value = value

        class _FakeConn(_FakeEmitter):
            def __init__(self):
                super().__init__()
                self.handle = 1
                self.peer_address = "C0:5D:39:AA:BB:CC/P"

            async def encrypt(self):
                return None

            async def pair(self):
                return None

            async def update_parameters(self, *_args):
                return None

            async def disconnect(self):
                return None

        async def _run():
            key_events = []
            voice_events = []
            audio_calls = []

            class _SpyInjector(InputInjector):
                def _send_key(self, key_name: str, is_up: bool) -> bool:
                    key_events.append((key_name, is_up))
                    return True

                def on_voice_start(self, preset):
                    voice_events.append("start")

                def on_voice_stop(self, preset):
                    voice_events.append("stop")

            fake_audio = SimpleNamespace(
                start_utterance=lambda codec="msbc", src_sr=16000: audio_calls.append(("start", codec, src_sr)),
                feed_pcm=lambda pcm, src_sr=16000, output_to_mic=True: audio_calls.append(("pcm", pcm.size, src_sr)),
                end_utterance=lambda: audio_calls.append(("end",)),
            )

            tx_writes = []
            subs = {}

            # Build RC003 GATT layout
            ch_batt = _FakeChar(0x2A19, props=16, handle=10)
            ch_batt_st = _FakeChar(BATTERY_LEVEL_STATUS_UUID, props=16, handle=11)
            ch_dis_m = _FakeChar(DIS_MODEL_NUMBER_UUID, props=0, handle=12)
            ch_dis_fw = _FakeChar(DIS_FIRMWARE_REV_UUID, props=0, handle=13)
            ch_kbd = _FakeChar(0x2A4D, props=16, descs=[_FakeDesc(0x2908, bytes([1, 1])), _FakeDesc(0x2902)], handle=20)
            ch_atvv_tx = _FakeChar(ATVV_TX_UUID, props=4, handle=30)
            ch_atvv_audio = _FakeChar(ATVV_AUDIO_UUID, props=16, handle=31)
            ch_atvv_ctrl = _FakeChar(ATVV_CONTROL_UUID, props=16, handle=32)

            svc_batt = SimpleNamespace(uuid=0x180F, chars=[ch_batt, ch_batt_st])
            svc_dis = SimpleNamespace(uuid=DIS_SERVICE_UUID, chars=[ch_dis_m, ch_dis_fw])
            svc_hid = SimpleNamespace(uuid=0x1812, chars=[ch_kbd])
            svc_atvv = SimpleNamespace(uuid=ATVV_SERVICE_UUID, chars=[ch_atvv_tx, ch_atvv_audio, ch_atvv_ctrl])

            class _FakePeer:
                def __init__(self, _conn):
                    pass

                async def request_mtu(self, mtu):
                    return mtu

                async def discover_services(self):
                    return [svc_batt, svc_dis, svc_hid, svc_atvv]

                async def discover_characteristics(self, service=None):
                    return service.chars

                async def discover_descriptors(self, ch):
                    return ch.descriptors

                async def read_value(self, obj):
                    if obj is ch_batt:
                        return bytes([88])
                    if obj is ch_batt_st:
                        return bytes([0x01, 0x23, 0x00])  # present=1, wired=1, charge=1 => charging
                    if obj is ch_dis_m:
                        return b"RC003\x00"
                    if obj is ch_dis_fw:
                        return b"2671"
                    return getattr(obj, "value", b"")

                async def write_value(self, ch, data, with_response=True):
                    tx_writes.append((ch.uuid, bytes(data)))

                async def subscribe(self, ch, cb):
                    subs[ch.uuid] = cb

            class _FakeDevice(_FakeEmitter):
                def __init__(self):
                    super().__init__()
                    self.host = _FakeEmitter()

                async def start_scanning(self, active=True):
                    adv = SimpleNamespace(
                        address="C0:5D:39:AA:BB:CC/P",
                        rssi=-45,
                        is_connectable=True,
                        data={9: "小米蓝牙语音遥控器".encode("utf-8")},
                    )
                    asyncio.get_running_loop().call_soon(self.emit, "advertisement", adv)

                async def stop_scanning(self):
                    return None

                async def connect(self, *_a, **_kw):
                    return _FakeConn()

            class _FakeUUID:
                @staticmethod
                def from_16_bits(v):
                    return v

            class _FakeProps:
                WRITE = 8
                WRITE_WITHOUT_RESPONSE = 4
                NOTIFY = 16

            with tempfile.TemporaryDirectory() as td:
                cfg = MisayConfig(bond_store_path=str(Path(td) / "bonds.json"), voice_tail_ms=0)
                bridge = BleRemoteBridge(config=cfg, audio_bridge=fake_audio, input_injector=_SpyInjector())
                bridge._loop = asyncio.get_running_loop()
                bridge._stop_event = asyncio.Event()
                bridge._reconnect_event = asyncio.Event()
                bridge._transport_reset_event = asyncio.Event()
                bridge._mode_change_event = asyncio.Event()
                bridge._wake_event = asyncio.Event()

                fake_mods = {
                    "hci": SimpleNamespace(Phy=SimpleNamespace(LE_1M=1)),
                    "UUID": _FakeUUID,
                    "Characteristic": SimpleNamespace(Properties=_FakeProps),
                    "ConnectionParametersPreferences": lambda **kw: kw,
                    "Peer": _FakePeer,
                    "AdvertisingData": SimpleNamespace(COMPLETE_LOCAL_NAME=9, SHORTENED_LOCAL_NAME=8),
                }

                async def _drive():
                    for _ in range(100):
                        if bridge.state.status == "connected" and bridge.state.remote_model:
                            break
                        await asyncio.sleep(0.02)
                    # Verify RC003 identified + charging state + GET_CAPS sent
                    self.assertEqual(bridge.state.remote_model, "xiaomi_2_pro")
                    self.assertEqual(bridge.state.power_state, "charging")
                    self.assertEqual(bridge.state.voice_protocol, "atvv")
                    self.assertTrue(any(u == ATVV_TX_UUID and d == encode_get_caps() for u, d in tx_writes))

                    # Press TV key (0x35) -> default vol_mute
                    subs[0x2A4D](bytes([0, 0, 0x35, 0, 0, 0, 0, 0]))
                    subs[0x2A4D](bytes(8))
                    # Press Voice key (0x3E) -> MUST NOT leak F5!
                    subs[0x2A4D](bytes([0, 0, 0x3E, 0, 0, 0, 0, 0]))
                    subs[0x2A4D](bytes(8))

                    # Run ATVV voice session
                    subs[ATVV_CONTROL_UUID](bytes.fromhex("0b010002030078"))
                    subs[ATVV_CONTROL_UUID](b"\x08")
                    subs[ATVV_CONTROL_UUID](bytes.fromhex("04030205"))
                    await asyncio.sleep(0.05)
                    subs[ATVV_AUDIO_UUID](b"\x11" * 120)
                    subs[ATVV_CONTROL_UUID](b"\x00")
                    await asyncio.sleep(0.08)
                    bridge.request_stop()

                with (
                    mock.patch.multiple("misay.ble_remote", **fake_mods),
                    mock.patch("misay.ble_remote.save_config"),
                ):
                    keystore = SimpleNamespace(get=mock.AsyncMock(return_value={"ltk": b"1"}))
                    await asyncio.wait_for(
                        asyncio.gather(
                            bridge._run_single_session(_FakeDevice(), keystore, deadline=None),
                            _drive(),
                        ),
                        timeout=5.0,
                    )

                self.assertIn(("vol_mute", False), key_events)
                self.assertFalse(any(k == "f5" for k, _ in key_events))
                self.assertIn(("start", "adpcm", 16000), audio_calls)
                self.assertIn(("pcm", 240, 16000), audio_calls)
                self.assertIn(("end",), audio_calls)
                self.assertEqual(voice_events, ["start", "stop"])

        asyncio.run(_run())

    def test_simulated_macos_corebluetooth_atvv_without_hid(self):
        async def _run():
            tx_writes = []
            audio_calls = []
            subs = {}

            ch_tx = SimpleNamespace(uuid=ATVV_TX_UUID, properties=["write-without-response"])
            ch_aud = SimpleNamespace(uuid=ATVV_AUDIO_UUID, properties=["notify"])
            ch_ctl = SimpleNamespace(uuid=ATVV_CONTROL_UUID, properties=["notify"])
            ch_dis = SimpleNamespace(uuid=f"0000{DIS_MODEL_NUMBER_UUID:04x}-0000-1000-8000-00805f9b34fb", properties=["read"])
            ch_batt = SimpleNamespace(uuid="00002a19-0000-1000-8000-00805f9b34fb", properties=["read"])

            class _FakeServices:
                def __init__(self):
                    self._svcs = {
                        ATVV_SERVICE_UUID: SimpleNamespace(uuid=ATVV_SERVICE_UUID, characteristics=[ch_tx, ch_aud, ch_ctl]),
                        f"0000{DIS_SERVICE_UUID:04x}-0000-1000-8000-00805f9b34fb": SimpleNamespace(
                            uuid=f"0000{DIS_SERVICE_UUID:04x}-0000-1000-8000-00805f9b34fb", characteristics=[ch_dis]
                        ),
                        "0000180f-0000-1000-8000-00805f9b34fb": SimpleNamespace(
                            uuid="0000180f-0000-1000-8000-00805f9b34fb", characteristics=[ch_batt]
                        ),
                    }

                def __iter__(self):
                    return iter(self._svcs.values())

                def get_service(self, uuid):
                    return self._svcs.get(uuid.lower())

            class _FakeBleakScanner:
                def __init__(self, detection_callback):
                    self._cb = detection_callback

                async def start(self):
                    dev = SimpleNamespace(address="UUID-RC003", name="MI RC")
                    adv = SimpleNamespace(local_name="Xiaomi Bluetooth Remote 2 Pro")
                    asyncio.get_running_loop().call_soon(self._cb, dev, adv)

                async def stop(self):
                    return None

            class _FakeBleakClient:
                def __init__(self, _dev, disconnected_callback=None, timeout=15.0):
                    self.services = _FakeServices()

                async def __aenter__(self):
                    return self

                async def __aexit__(self, *_args):
                    return None

                async def read_gatt_char(self, ch):
                    if ch is ch_dis:
                        return b"RC003"
                    if ch is ch_batt:
                        return bytes([77])
                    return b""

                async def write_gatt_char(self, ch, data, response=False):
                    tx_writes.append(bytes(data))

                async def start_notify(self, ch, cb):
                    subs[ch.uuid] = cb

            cfg = MisayConfig(voice_tail_ms=0)
            fake_audio = SimpleNamespace(
                start_utterance=lambda codec="msbc", src_sr=16000: audio_calls.append(("start", codec, src_sr)),
                feed_pcm=lambda pcm, src_sr=16000, output_to_mic=True: audio_calls.append(("pcm", pcm.size, src_sr)),
                end_utterance=lambda: audio_calls.append(("end",)),
            )
            class _NoopInjector(InputInjector):
                def _send_key(self, key_name: str, is_up: bool) -> bool:
                    return True

                def on_voice_start(self, preset):
                    return None

                def on_voice_stop(self, preset):
                    return None

            bridge = BleRemoteBridge(config=cfg, audio_bridge=fake_audio, input_injector=_NoopInjector())
            bridge._loop = asyncio.get_running_loop()
            bridge._stop_event = asyncio.Event()
            bridge._reconnect_event = asyncio.Event()
            bridge._transport_reset_event = asyncio.Event()
            bridge._mode_change_event = asyncio.Event()
            bridge._wake_event = asyncio.Event()

            async def _drive():
                for _ in range(100):
                    if bridge.state.status == "connected" and bridge.state.remote_model:
                        break
                    await asyncio.sleep(0.02)
                self.assertEqual(bridge.state.transport_mode, "corebluetooth_atvv")
                self.assertFalse(bridge.state.hid_keys_available)
                self.assertEqual(bridge.state.remote_model, "xiaomi_2_pro")
                self.assertEqual(bridge.state.battery_pct, 77)
                subs[ATVV_CONTROL_UUID](None, bytearray.fromhex("0b010002030078"))
                await asyncio.sleep(0.02)
                subs[ATVV_CONTROL_UUID](None, bytearray.fromhex("04030201"))
                await asyncio.sleep(0.05)
                subs[ATVV_AUDIO_UUID](None, bytearray(b"\x11" * 120))
                subs[ATVV_CONTROL_UUID](None, bytearray(b"\x00"))
                await asyncio.sleep(0.08)
                bridge.request_stop()

            fake_bleak = SimpleNamespace(BleakClient=_FakeBleakClient, BleakScanner=_FakeBleakScanner)
            with (
                mock.patch.dict("sys.modules", {"bleak": fake_bleak}),
                mock.patch("misay.mac_ble_corebluetooth.save_config"),
            ):
                # Must NOT raise CoreBluetoothHidBlockedError even though 0x1812 is hidden!
                await asyncio.wait_for(
                    asyncio.gather(
                        run_corebluetooth_session(bridge, deadline=None),
                        _drive(),
                    ),
                    timeout=5.0,
                )

            self.assertIn(encode_get_caps(), tx_writes)
            self.assertIn(("start", "adpcm", 16000), audio_calls)
            self.assertIn(("pcm", 240, 16000), audio_calls)

        asyncio.run(_run())


class TestConfigApiDiagnosticsAndSpecs(unittest.TestCase):
    def test_config_api_diagnostics_and_spec_wiring(self):
        with tempfile.TemporaryDirectory() as td:
            cfg_path = Path(td) / "config.json"
            cfg = MisayConfig(bond_store_path=str(Path(td) / "bonds.json"))
            cfg.preferred_remote_model = "xiaomi_2_pro"
            save_config(cfg, cfg_path)
            loaded = load_config(cfg_path)
            self.assertEqual(loaded.preferred_remote_model, "xiaomi_2_pro")
            self.assertEqual(loaded.button_mappings["kbd:0x35"], ["vol_mute"])

            # Invalid model falls back to 'auto'
            cfg_path.write_text(json.dumps({"preferred_remote_model": "invalid_xyz"}), encoding="utf-8")
            self.assertEqual(load_config(cfg_path).preferred_remote_model, "auto")

            fake_ble = SimpleNamespace(
                state=SimpleNamespace(
                    status="connected",
                    battery_pct=92,
                    power_state="charging",
                    last_error="",
                    frames_total=120,
                    drops_total=0,
                    device_name="小米蓝牙语音遥控器",
                    remote_model="xiaomi_2_pro",
                    remote_model_label="小米蓝牙遥控器 2 Pro",
                    hardware_code="RC003",
                    dis_model_number="RC003",
                    dis_firmware_rev="2671",
                    voice_protocol="atvv",
                    transport_mode="usb_hci",
                    hid_keys_available=True,
                    capabilities=Xiaomi2ProAtvvProfile().describe_capabilities(),
                ),
                apply_mic_mode=lambda: None,
            )
            with (
                mock.patch("misay.web_server.save_config", lambda c: save_config(c, cfg_path)),
                mock.patch("misay.web_server.get_runtime_path", lambda: Path(td) / "runtime.json"),
                mock.patch("misay.web_server.ui_window.close_existing_ui_window"),
                mock.patch("misay.web_server.get_firmware_cache_status", return_value={"files": [], "cache_dir": td}),
                mock.patch("misay.rtk_v2_firmware.get_firmware_cache_status", return_value={"files": [], "cache_dir": td}),
                mock.patch("misay.diagnostics._list_driverstore_bt_firmware", return_value=[]),
                mock.patch("misay.diagnostics._list_audio_endpoints_summary", return_value=[]),
                mock.patch("misay.web_server.vbcable_manager.get_vbcable_status", lambda: {"installed": True}),
                mock.patch("misay.web_server.winusb_manager.list_bluetooth_usb_dongles", lambda: []),
                mock.patch("misay.web_server.winusb_manager.inspect_system_environment", lambda: {"platform": "darwin"}),
            ):
                srv = ControlPanelServer(
                    config=loaded,
                    audio_bridge=None,
                    ble_bridge=fake_ble,
                    input_injector=InputInjector(),
                    get_autostart=lambda: False,
                    set_autostart=lambda v: v,
                )
                srv.start()
                try:
                    def call(path, method="GET", payload=None):
                        data = json.dumps(payload).encode("utf-8") if payload is not None else None
                        req = urllib.request.Request(
                            f"http://127.0.0.1:{srv.port}{path}",
                            data=data,
                            headers={
                                "X-Misay-Token": srv.token,
                                **({"Content-Type": "application/json"} if data is not None else {}),
                            },
                            method=method,
                        )
                        with urllib.request.urlopen(req, timeout=5) as resp:
                            return json.loads(resp.read().decode("utf-8"))

                    st = call("/api/state")
                    self.assertEqual([m["model_id"] for m in st["remote_models"]], ["xiaomi_4s", "xiaomi_2", "xiaomi_2_pro"])
                    self.assertEqual(st["ble"]["remote_model"], "xiaomi_2_pro")
                    self.assertEqual(st["ble"]["power_state"], "charging")
                    self.assertEqual(st["ble"]["voice_protocol"], "atvv")

                    upd = call("/api/config", "POST", {"preferred_remote_model": "xiaomi_2"})
                    self.assertTrue(upd["ok"])
                    self.assertEqual(loaded.preferred_remote_model, "xiaomi_2")

                    diag = call("/api/diagnostics")["markdown"]
                    self.assertIn("RC003", diag)
                    self.assertIn("atvv", diag)
                    self.assertIn("charging", diag)
                    self.assertNotIn("本仓库", diag)
                    self.assertNotIn("本项目", diag)
                finally:
                    srv.stop()

        win_spec = (ROOT / "packaging" / "misay.spec").read_text(encoding="utf-8")
        mac_spec = (ROOT / "packaging" / "misay_macos.spec").read_text(encoding="utf-8")
        for mod in ('"misay.atvv_protocol"', '"misay.hid_report_map"'):
            self.assertIn(mod, win_spec)
            self.assertIn(mod, mac_spec)


class TestMultiRemoteUiAndDocsContracts(unittest.TestCase):
    def test_ui_and_docs_multi_remote_contracts(self):
        html = (ROOT / "misay" / "web_ui" / "index.html").read_text(encoding="utf-8")
        for needle in (
            'id="dock-model-name"',
            'id="dock-model-protocol"',
            'id="battery-power"',
            'id="stat-link-spec"',
            'id="mic-remote-cap-notice"',
            'id="ag-remote-cap-notice"',
            'id="mapping-transport-notice"',
            'id="remote-shell"',
            'data-token="kbd:0x35"',
            'id="rc-brand"',
            'id="rc-spec-code"',
            'id="rc-spec-keys"',
            'id="rc-spec-power"',
            'id="rc-spec-protocol"',
            'id="btn-remote-auto"',
            'id="remote-identified"',
            'id="pair-layout"',
            'id="pair-model-instruction"',
            'id="pair-pro-wake"',
            'id="chain-remote-label"',
        ):
            self.assertIn(needle, html)

        self.assertEqual(html.count('class="bat-bar"'), 10)

        css = (ROOT / "misay" / "web_ui" / "style.css").read_text(encoding="utf-8")
        for needle in (
            '[data-layout="xiaomi_2_pro"]',
            ".rc-tv",
            ".rc-usbc",
            ".rc-indicator",
            ".dock-battery.is-charging",
            '.mode-card[aria-disabled="true"]',
            '.pair-layout[data-layout="xiaomi_2_pro"]',
            "flex: 1 1 72px",
            "flex: 1 1 0",
        ):
            self.assertIn(needle, css)
        self.assertNotIn(".bat-bar { width: 8px; }", css)
        self.assertNotIn(".bat-bar { width: 5px; }", css)

        js = (ROOT / "misay" / "web_ui" / "app.js").read_text(encoding="utf-8")
        for needle in (
            "preferred_remote_model",
            "kbd:0x35",
            "xiaomi_2_pro",
            "xiaomi_2",
            "corebluetooth_atvv",
            "power_state",
            "supports_toggle_mic",
            "supports_acoustic_gestures",
            "Math.ceil((pct * batBars.length) / 100)",
        ):
            self.assertIn(needle, js)

        docs_html = (ROOT / "docs" / "index.html").read_text(encoding="utf-8")
        for needle in ('id="remotes"', "RC001", "RC003", "ATVV", "scroll-margin-top"):
            self.assertIn(needle, docs_html)

        readme = (ROOT / "README.md").read_text(encoding="utf-8")
        for needle in ("RC001", "RC003", "ATVV", "2 Pro"):
            self.assertIn(needle, readme)


if __name__ == "__main__":
    unittest.main()
