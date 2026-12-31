"""Offline unit tests for dual-frequency ultrasonic Doppler gesture radar."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from misay.config import (
    DEFAULT_DOPPLER_RADAR,
    MisayConfig,
    load_config,
    sanitize_doppler_radar,
    save_config,
)
from misay.doppler_radar import (
    DEFAULT_FREQ_LEFT,
    DEFAULT_FREQ_RIGHT,
    DOPPLER_GESTURE_IDS,
    DOPPLER_SAMPLE_RATE,
    GESTURE_PULL,
    GESTURE_PUSH,
    GESTURE_SWIPE_LEFT,
    GESTURE_SWIPE_RIGHT,
    DopplerRadarEngine,
    DopplerRadarRunner,
    DualFreqDopplerDetector,
    DualFreqToneGenerator,
    _format_no_physical_input_error,
    _select_safe_audio_devices,
    list_doppler_audio_devices,
    select_best_carrier_pair,
)
from misay.web_server import ControlPanelServer


def _make_carrier_bed(
    dur_s: float,
    f_left: float = DEFAULT_FREQ_LEFT,
    f_right: float = DEFAULT_FREQ_RIGHT,
    carrier_amp: float = 0.25,
    noise_std: float = 0.0005,
    seed: int = 1,
) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(round(dur_s * DOPPLER_SAMPLE_RATE))
    t = np.arange(n, dtype=np.float64) / float(DOPPLER_SAMPLE_RATE)
    sig = (
        carrier_amp * np.sin(2.0 * np.pi * f_left * t)
        + carrier_amp * np.sin(2.0 * np.pi * f_right * t)
        + rng.normal(0.0, noise_std, size=n)
    )
    return sig.astype(np.float32)


def _add_doppler_echo(
    buf: np.ndarray,
    start_s: float,
    dur_s: float,
    carrier_hz: float,
    shift_hz: float,
    echo_amp: float = 0.035,
) -> None:
    """Inject a smooth Hann-enveloped Doppler-shifted reflection into `buf` in place."""
    s0 = max(0, int(round(start_s * DOPPLER_SAMPLE_RATE)))
    n = max(1, int(round(dur_s * DOPPLER_SAMPLE_RATE)))
    s1 = min(buf.size, s0 + n)
    if s1 <= s0:
        return
    seg_n = s1 - s0
    t = np.arange(seg_n, dtype=np.float64) / float(DOPPLER_SAMPLE_RATE)
    env = np.hanning(seg_n)
    echo = echo_amp * env * np.sin(2.0 * np.pi * (carrier_hz + shift_hz) * t)
    buf[s0:s1] += echo.astype(np.float32)


class TestDualFreqToneGenerator(unittest.TestCase):
    def test_stereo_frequency_isolation_and_fade_envelope(self) -> None:
        gen = DualFreqToneGenerator(
            sample_rate=DOPPLER_SAMPLE_RATE,
            freq_left=18200.0,
            freq_right=19200.0,
            amplitude=0.20,
            ramp_ms=20.0,
        )
        chunks = [gen.render(1024, channels=2) for _ in range(12)]
        gen.request_fade_out()
        for _ in range(4):
            chunks.append(gen.render(1024, channels=2))
        self.assertTrue(gen.is_finished)

        audio = np.vstack(chunks)
        # Click-free ramp-in and ramp-out
        self.assertAlmostEqual(float(audio[0, 0]), 0.0, places=5)
        self.assertAlmostEqual(float(audio[-1, 0]), 0.0, places=5)
        self.assertAlmostEqual(float(audio[-1, 1]), 0.0, places=5)

        # Steady middle region: Left peak at ~18200 Hz, Right peak at ~19200 Hz
        mid = audio[3000:3000 + 4096]
        freqs = np.fft.rfftfreq(4096, d=1.0 / DOPPLER_SAMPLE_RATE)
        win = np.hanning(4096)
        peak_l = float(freqs[int(np.argmax(np.abs(np.fft.rfft(mid[:, 0] * win))))])
        peak_r = float(freqs[int(np.argmax(np.abs(np.fft.rfft(mid[:, 1] * win))))])
        self.assertAlmostEqual(peak_l, 18200.0, delta=25.0)
        self.assertAlmostEqual(peak_r, 19200.0, delta=25.0)


class TestDualFreqDopplerDetector(unittest.TestCase):
    def test_steady_carrier_has_zero_false_triggers_and_high_snr(self) -> None:
        det = DualFreqDopplerDetector()
        bed = _make_carrier_bed(2.0, seed=10)
        events = det.process_pcm_48k(bed)
        self.assertEqual(events, [])
        m = det.get_live_metrics()
        self.assertFalse(m["calibrating"])
        self.assertTrue(m["stereo_ok"])
        self.assertGreater(m["left_snr_db"], 30.0)
        self.assertGreater(m["right_snr_db"], 30.0)

    def test_swipe_right_detected_when_left_leads_right(self) -> None:
        det = DualFreqDopplerDetector()
        buf = _make_carrier_bed(2.4, seed=20)
        # Hand sweeps left -> right: Left speaker disturbed at 0.80s, Right at 0.94s (+140ms)
        _add_doppler_echo(buf, 0.80, 0.16, DEFAULT_FREQ_LEFT, shift_hz=+95.0, echo_amp=0.045)
        _add_doppler_echo(buf, 0.94, 0.16, DEFAULT_FREQ_RIGHT, shift_hz=+95.0, echo_amp=0.045)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_SWIPE_RIGHT])
        self.assertIsNotNone(events[0].lag_ms)
        self.assertGreater(events[0].lag_ms, 50.0)

    def test_swipe_left_detected_when_right_leads_left(self) -> None:
        det = DualFreqDopplerDetector()
        buf = _make_carrier_bed(2.4, seed=21)
        # Hand sweeps right -> left: Right speaker disturbed at 0.80s, Left at 0.95s (-150ms)
        _add_doppler_echo(buf, 0.80, 0.16, DEFAULT_FREQ_RIGHT, shift_hz=-85.0, echo_amp=0.045)
        _add_doppler_echo(buf, 0.95, 0.16, DEFAULT_FREQ_LEFT, shift_hz=-85.0, echo_amp=0.045)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_SWIPE_LEFT])
        self.assertIsNotNone(events[0].lag_ms)
        self.assertLess(events[0].lag_ms, -50.0)

    def test_simultaneous_push_and_cooldown_blocks_retraction_pull(self) -> None:
        det = DualFreqDopplerDetector(cooldown_ms=900)
        buf = _make_carrier_bed(2.6, seed=30)
        # Push forward at 0.80s (+105 Hz on both channels)
        _add_doppler_echo(buf, 0.80, 0.18, DEFAULT_FREQ_LEFT, shift_hz=+105.0, echo_amp=0.045)
        _add_doppler_echo(buf, 0.80, 0.18, DEFAULT_FREQ_RIGHT, shift_hz=+105.0, echo_amp=0.045)
        # Hand naturally retracts 250ms later (-105 Hz) -> must be suppressed by cooldown
        _add_doppler_echo(buf, 1.08, 0.18, DEFAULT_FREQ_LEFT, shift_hz=-105.0, echo_amp=0.045)
        _add_doppler_echo(buf, 1.08, 0.18, DEFAULT_FREQ_RIGHT, shift_hz=-105.0, echo_amp=0.045)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_PUSH])

    def test_simultaneous_pull_detected(self) -> None:
        det = DualFreqDopplerDetector()
        buf = _make_carrier_bed(2.2, seed=31)
        _add_doppler_echo(buf, 0.80, 0.18, DEFAULT_FREQ_LEFT, shift_hz=-110.0, echo_amp=0.045)
        _add_doppler_echo(buf, 0.80, 0.18, DEFAULT_FREQ_RIGHT, shift_hz=-110.0, echo_amp=0.045)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_PULL])

    def test_broadband_clap_does_not_false_trigger(self) -> None:
        det = DualFreqDopplerDetector()
        buf = _make_carrier_bed(2.2, seed=40)
        rng = np.random.default_rng(41)
        s0 = int(0.90 * DOPPLER_SAMPLE_RATE)
        clap_n = int(0.05 * DOPPLER_SAMPLE_RATE)
        clap = rng.normal(0.0, 0.35, size=clap_n) * np.exp(-np.arange(clap_n) / 400.0)
        buf[s0 : s0 + clap_n] += clap.astype(np.float32)

        events = det.process_pcm_48k(buf)
        self.assertEqual(events, [])

    def test_weak_realistic_far_field_echo_detected_with_blackman_4096(self) -> None:
        det = DualFreqDopplerDetector()
        # Realistic -34 dB hand echo (0.005 vs 0.25 direct carrier, ~25-35 cm away)
        buf = _make_carrier_bed(2.4, carrier_amp=0.25, noise_std=0.0002, seed=42)
        _add_doppler_echo(buf, 0.85, 0.18, DEFAULT_FREQ_LEFT, shift_hz=+78.0, echo_amp=0.0075)
        _add_doppler_echo(buf, 0.99, 0.18, DEFAULT_FREQ_RIGHT, shift_hz=+78.0, echo_amp=0.0075)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_SWIPE_RIGHT])

    def test_ambiguous_dual_channel_lag_recovers_without_wedging(self) -> None:
        det = DualFreqDopplerDetector(cooldown_ms=400)
        buf = _make_carrier_bed(3.6, seed=43)
        # Conflicting burst: Left starts first, Right peaks early, then Left has a stronger late peak
        # so onset_lag > 0 while peak_lag < 0 -> must expire cleanly rather than wedging forever.
        _add_doppler_echo(buf, 0.70, 0.10, DEFAULT_FREQ_LEFT, shift_hz=+80.0, echo_amp=0.025)
        _add_doppler_echo(buf, 0.78, 0.10, DEFAULT_FREQ_RIGHT, shift_hz=+80.0, echo_amp=0.030)
        _add_doppler_echo(buf, 0.84, 0.12, DEFAULT_FREQ_LEFT, shift_hz=-95.0, echo_amp=0.060)

        # Follow-up clean push well after ambiguous burst settles -> must still be detected!
        _add_doppler_echo(buf, 2.20, 0.18, DEFAULT_FREQ_LEFT, shift_hz=+105.0, echo_amp=0.045)
        _add_doppler_echo(buf, 2.20, 0.18, DEFAULT_FREQ_RIGHT, shift_hz=+105.0, echo_amp=0.045)

        events = det.process_pcm_48k(buf)
        self.assertIn(GESTURE_PUSH, [e.gesture for e in events])

    def test_tilted_oob_noise_floor_and_desktop_24db_snr_still_detects_gesture(self) -> None:
        # Simulate real desktop headset mic (like HECATE G2 @ ~24 dB carrier SNR with strong steady 16 kHz floor)
        det = DualFreqDopplerDetector()
        rng = np.random.default_rng(77)
        dur_s = 3.2
        n = int(round(dur_s * DOPPLER_SAMPLE_RATE))
        t = np.arange(n, dtype=np.float64) / float(DOPPLER_SAMPLE_RATE)
        # ~24 dB carrier SNR + steady strong out-of-band noise/coil-whine at 15.8 kHz
        buf = (
            0.08 * np.sin(2.0 * np.pi * DEFAULT_FREQ_LEFT * t)
            + 0.08 * np.sin(2.0 * np.pi * DEFAULT_FREQ_RIGHT * t)
            + 0.015 * np.sin(2.0 * np.pi * 15800.0 * t)
            + rng.normal(0.0, 0.010, size=n)
        ).astype(np.float32)

        # Quiet first 1.2s must produce zero false triggers
        quiet_events = det.process_pcm_48k(buf[: int(1.2 * DOPPLER_SAMPLE_RATE)])
        self.assertEqual(quiet_events, [])

        # Inject moderate desktop hand push (+95 Hz) after 1.5s -> must NOT be killed by steady 15.8 kHz OOB noise!
        _add_doppler_echo(buf, 1.55, 0.20, DEFAULT_FREQ_LEFT, shift_hz=+95.0, echo_amp=0.032)
        _add_doppler_echo(buf, 1.55, 0.20, DEFAULT_FREQ_RIGHT, shift_hz=+95.0, echo_amp=0.032)
        rest_events = det.process_pcm_48k(buf[int(1.2 * DOPPLER_SAMPLE_RATE) :])
        self.assertEqual([e.gesture for e in rest_events], [GESTURE_PUSH])

    def test_stronger_retraction_never_flips_leading_push_into_pull(self) -> None:
        # Reproduce real Windows 88 hand stroke: single-side dominant Push (+55 Hz)
        # immediately followed 180 ms later by a STRONGER Pull retraction (-60 Hz).
        det = DualFreqDopplerDetector(cooldown_ms=900)
        buf = _make_carrier_bed(2.6, seed=88)
        _add_doppler_echo(buf, 0.80, 0.16, DEFAULT_FREQ_RIGHT, shift_hz=+55.0, echo_amp=0.045)
        _add_doppler_echo(buf, 0.98, 0.22, DEFAULT_FREQ_RIGHT, shift_hz=-60.0, echo_amp=0.085)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_PUSH])

    def test_slightly_off_center_push_not_misclassified_as_swipe(self) -> None:
        # 25 ms L/R lag on a forward push (<60 ms swipe threshold) must stay Push
        det = DualFreqDopplerDetector()
        buf = _make_carrier_bed(2.2, seed=89)
        _add_doppler_echo(buf, 0.80, 0.18, DEFAULT_FREQ_LEFT, shift_hz=+65.0, echo_amp=0.045)
        _add_doppler_echo(buf, 0.825, 0.18, DEFAULT_FREQ_RIGHT, shift_hz=+65.0, echo_amp=0.045)

        events = det.process_pcm_48k(buf)
        self.assertEqual([e.gesture for e in events], [GESTURE_PUSH])


class TestSweepSelectionAndConfig(unittest.TestCase):
    def test_select_best_carrier_pair_respects_gap_and_band(self) -> None:
        left = {17600: 42.0, 18200: 41.0, 18500: 39.0, 19400: 38.0, 20400: 25.0}
        right = {17600: 41.0, 18200: 40.0, 18500: 37.0, 19400: 43.0, 20400: 20.0}
        fl, fr, score = select_best_carrier_pair(left, right)
        self.assertGreaterEqual(abs(fr - fl), 700.0)
        self.assertEqual((fl, fr), (18200.0, 19400.0))
        self.assertGreater(score, 50.0)

    def test_config_sanitize_and_roundtrip(self) -> None:
        clean = sanitize_doppler_radar(
            {
                "freq_left": 18200,
                "freq_right": 18300,  # too close -> resets pair to default
                "amplitude": 0.99,    # clamped to 0.45
                "sensitivity": 3.0,   # clamped to 1.8
                "cooldown_ms": 100,   # clamped to 300
                "input_device": "USB Microphone",
                "output_device": "   ",
                "actions": {"doppler_push": ["PLAY_PAUSE"]},
            }
        )
        self.assertEqual(clean["freq_left"], 18200.0)
        self.assertEqual(clean["freq_right"], 19200.0)
        self.assertEqual(clean["amplitude"], 0.45)
        self.assertEqual(clean["sensitivity"], 1.8)
        self.assertEqual(clean["cooldown_ms"], 300)
        self.assertEqual(clean["input_device"], "USB Microphone")
        self.assertEqual(clean["output_device"], "auto")
        self.assertEqual(clean["actions"]["doppler_push"], ["play_pause"])

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = MisayConfig()
            cfg.doppler_radar["freq_left"] = 18000.0
            cfg.doppler_radar["freq_right"] = 19100.0
            cfg.doppler_radar["input_device"] = "MacBook Pro麦克风"
            save_config(cfg, p)
            loaded = load_config(p)
            self.assertEqual(loaded.doppler_radar["freq_left"], 18000.0)
            self.assertEqual(loaded.doppler_radar["freq_right"], 19100.0)
            self.assertEqual(loaded.doppler_radar["input_device"], "MacBook Pro麦克风")


class _FakeSoundDevice:
    def __init__(self, hostapis, devices) -> None:
        self._hostapis = hostapis
        self._devices = devices

    def query_hostapis(self):
        return list(self._hostapis)

    def query_devices(self, device=None, kind=None):
        if device is not None:
            return self._devices[int(device)]
        return list(self._devices)


class TestDopplerAudioDeviceSelection(unittest.TestCase):
    def _make_win88_fake_sd(self, *, with_physical_usb_mic: bool = False) -> _FakeSoundDevice:
        hostapis = [
            {"name": "MME", "default_input_device": 1, "default_output_device": 3},
            {"name": "Windows WASAPI", "default_input_device": 7, "default_output_device": 6},
            {"name": "Windows WDM-KS", "default_input_device": 10, "default_output_device": 12},
        ]
        devices = [
            {"index": 0, "hostapi": 0, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 44100.0, "name": "Microsoft Sound Mapper - Input"},
            {"index": 1, "hostapi": 0, "max_input_channels": 16, "max_output_channels": 0, "default_samplerate": 44100.0, "name": "CABLE Output (VB-Audio Virtual "},
            {"index": 2, "hostapi": 0, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 44100.0, "name": "Microsoft Sound Mapper - Output"},
            {"index": 3, "hostapi": 0, "max_input_channels": 0, "max_output_channels": 8, "default_samplerate": 44100.0, "name": "扬声器 (Realtek High Definition Au"},
            {"index": 4, "hostapi": 1, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "name": "24G2W1G4 (NVIDIA High Definition Audio)"},
            {"index": 5, "hostapi": 1, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "name": "扬声器 (VB-Audio Virtual Cable)"},
            {"index": 6, "hostapi": 1, "max_input_channels": 0, "max_output_channels": 2, "default_samplerate": 48000.0, "name": "扬声器 (Realtek High Definition Audio)"},
            {"index": 7, "hostapi": 1, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0, "name": "CABLE Output (VB-Audio Virtual Cable)"},
            {"index": 8, "hostapi": 1, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 48000.0, "name": "麦克风阵列 (网易虚拟音频设备)"},
            {"index": 9, "hostapi": 1, "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0, "name": "Headset Microphone (Oculus Virtual Audio Device)"},
            {"index": 10, "hostapi": 2, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 44100.0, "name": "麦克风 (Realtek HD Audio Mic input)"},
            {"index": 11, "hostapi": 2, "max_input_channels": 2, "max_output_channels": 0, "default_samplerate": 44100.0, "name": "立体声混音 (Realtek HD Audio Stereo input)"},
            {"index": 12, "hostapi": 2, "max_input_channels": 0, "max_output_channels": 8, "default_samplerate": 44100.0, "name": "Speakers (Realtek HD Audio output)"},
        ]
        if with_physical_usb_mic:
            devices.append(
                {"index": 13, "hostapi": 1, "max_input_channels": 1, "max_output_channels": 0, "default_samplerate": 48000.0, "name": "麦克风 (HECATE G2 GAMING HEADSET)"}
            )
        return _FakeSoundDevice(hostapis, devices)

    def test_windows_virtual_only_mics_rejected_and_wasapi_speaker_selected(self) -> None:
        fake_sd = self._make_win88_fake_sd(with_physical_usb_mic=False)
        inv = list_doppler_audio_devices(fake_sd)
        self.assertEqual(inv["hostapi"], "Windows WASAPI")
        self.assertTrue(inv["has_physical_output"])
        self.assertFalse(inv["has_physical_input"])
        self.assertEqual(inv["auto_output"]["index"], 6)
        self.assertEqual(inv["auto_output"]["name"], "扬声器 (Realtek High Definition Audio)")
        self.assertIsNone(inv["auto_input"])
        self.assertEqual(len(inv["virtual_only_inputs"]), 3)

        in_idx, out_idx, in_name, out_name = _select_safe_audio_devices(fake_sd)
        self.assertIsNone(in_idx)
        self.assertEqual(out_idx, 6)
        self.assertEqual(out_name, "扬声器 (Realtek High Definition Audio)")
        err_msg = _format_no_physical_input_error(fake_sd)
        self.assertIn("CABLE Output", err_msg)
        self.assertIn("网易虚拟音频设备", err_msg)

    def test_skips_cable_output_default_and_picks_physical_usb_mic(self) -> None:
        fake_sd = self._make_win88_fake_sd(with_physical_usb_mic=True)
        in_idx, out_idx, in_name, out_name = _select_safe_audio_devices(fake_sd)
        self.assertEqual(in_idx, 13)
        self.assertEqual(in_name, "麦克风 (HECATE G2 GAMING HEADSET)")
        self.assertEqual(out_idx, 6)
        self.assertEqual(out_name, "扬声器 (Realtek High Definition Audio)")

    def test_explicit_index_and_substring_overrides(self) -> None:
        fake_sd = self._make_win88_fake_sd(with_physical_usb_mic=True)
        in_idx, out_idx, in_name, out_name = _select_safe_audio_devices(
            fake_sd,
            input_device="HECATE",
            output_device="24G2W1G4",
        )
        self.assertEqual(in_idx, 13)
        self.assertEqual(out_idx, 4)
        self.assertIn("24G2W1G4", out_name)

        in_idx2, out_idx2, _, _ = _select_safe_audio_devices(
            fake_sd,
            input_device="7",
            output_device=6,
        )
        self.assertEqual(in_idx2, 7)
        self.assertEqual(out_idx2, 6)

        with self.assertRaises(RuntimeError):
            _select_safe_audio_devices(fake_sd, input_device="NonExistentMic")


class _DummyInjector:
    def __init__(self) -> None:
        self.paused = False
        self.calls = []
        self.ev = threading.Event()

    def trigger_once(self, keys, source_token=""):
        self.calls.append((list(keys), source_token))
        self.ev.set()

    def release_all_held(self):
        pass


class TestDopplerWebApiAndUiWiring(unittest.TestCase):
    def test_web_api_simulate_and_config(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            cfg = MisayConfig()
            cfg_path = Path(td) / "config.json"
            inj = _DummyInjector()
            with (
                patch("misay.web_server.save_config", lambda c: save_config(c, cfg_path)),
                patch("misay.web_server.get_runtime_path", lambda: Path(td) / "runtime.json"),
                patch("misay.web_server.vbcable_manager.get_vbcable_status", lambda: {"installed": True}),
                patch("misay.web_server.winusb_manager.list_bluetooth_usb_dongles", lambda: []),
                patch("misay.web_server.winusb_manager.inspect_system_environment", lambda: {"platform": "darwin"}),
            ):
                srv = ControlPanelServer(
                    config=cfg,
                    audio_bridge=None,
                    ble_bridge=None,
                    input_injector=inj,
                    get_autostart=lambda: False,
                    set_autostart=lambda _v: False,
                )
                srv.start()
                try:
                    base = f"http://127.0.0.1:{srv.port}"
                    hdr = {"X-Misay-Token": srv.token, "Content-Type": "application/json"}

                    # 1. Check /api/state contains doppler fields
                    req = urllib.request.Request(f"{base}/api/state", headers={"X-Misay-Token": srv.token})
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        state = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("doppler_radar", state["config"])
                    self.assertIn("doppler_radar_state", state)
                    self.assertIn("doppler_gesture_meta", state)
                    self.assertIn("doppler_audio_devices", state)

                    # 1b. Check /api/doppler-radar/devices endpoint
                    req = urllib.request.Request(
                        f"{base}/api/doppler-radar/devices",
                        headers={"X-Misay-Token": srv.token},
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        devs = json.loads(resp.read().decode("utf-8"))
                    self.assertIn("inputs", devs)
                    self.assertIn("outputs", devs)
                    self.assertIn("has_physical_input", devs)

                    # 2. Update doppler config via /api/config
                    req = urllib.request.Request(
                        f"{base}/api/config",
                        data=json.dumps(
                            {"doppler_radar": {"sensitivity": 1.3, "freq_left": 18000, "freq_right": 19100}}
                        ).encode("utf-8"),
                        headers=hdr,
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        cfg_out = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(cfg_out["ok"])
                    self.assertEqual(cfg_out["state"]["config"]["doppler_radar"]["sensitivity"], 1.3)
                    self.assertEqual(cfg_out["state"]["config"]["doppler_radar"]["freq_left"], 18000.0)

                    # 3. Simulate dry-run -> should NOT trigger injector
                    req = urllib.request.Request(
                        f"{base}/api/doppler-radar/simulate",
                        data=json.dumps({"gesture": GESTURE_SWIPE_RIGHT, "dry_run": True}).encode("utf-8"),
                        headers=hdr,
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        out = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(out["ok"])
                    self.assertEqual(out["event"]["gesture"], GESTURE_SWIPE_RIGHT)
                    time.sleep(0.08)
                    self.assertEqual(inj.calls, [])

                    # 4. Simulate live -> should dispatch mapped action
                    req = urllib.request.Request(
                        f"{base}/api/doppler-radar/simulate",
                        data=json.dumps({"gesture": GESTURE_PUSH, "dry_run": False}).encode("utf-8"),
                        headers=hdr,
                        method="POST",
                    )
                    with urllib.request.urlopen(req, timeout=3) as resp:
                        out = json.loads(resp.read().decode("utf-8"))
                    self.assertTrue(out["ok"])
                    self.assertTrue(inj.ev.wait(timeout=1.5))
                    self.assertEqual(inj.calls[0][0], DEFAULT_DOPPLER_RADAR["actions"][GESTURE_PUSH])
                    self.assertEqual(inj.calls[0][1], f"doppler:{GESTURE_PUSH}")
                finally:
                    srv.stop()

    def test_ui_files_wire_doppler_elements(self) -> None:
        root = Path(__file__).resolve().parent.parent / "misay" / "web_ui"
        html = (root / "index.html").read_text(encoding="utf-8")
        js = (root / "app.js").read_text(encoding="utf-8")
        for el_id in (
            "doppler-radar-card",
            "dp-status-badge",
            "dp-wave-left",
            "dp-wave-right",
            "btn-dp-toggle",
            "btn-dp-sweep",
            "btn-dp-refresh-devices",
            "sel-dp-output",
            "sel-dp-input",
            "dp-device-hint",
            "dp-actions-tbody",
        ):
            self.assertIn(f'id="{el_id}"', html)
            self.assertIn(el_id, js)
        for gid in DOPPLER_GESTURE_IDS:
            self.assertIn(gid, html)
            self.assertIn(gid, js)


if __name__ == "__main__":
    unittest.main()
