"""Offline unit tests for acoustic gestures DSP, config, injector, audio tap, web API, and UI/spec wiring."""

from __future__ import annotations

import json
import tempfile
import threading
import time
import unittest
import urllib.error
import urllib.request
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import numpy as np

from misay.acoustic_gestures import (
    GESTURE_BLOW,
    GESTURE_DOUBLE_TAP,
    GESTURE_IDS,
    GESTURE_QUAD_TAP,
    GESTURE_TRIPLE_TAP,
    SAMPLE_RATE,
    AcousticGestureDetector,
    AcousticGestureEngine,
)
from misay.audio_bridge import VirtualMicBridge, _SampleFifo
from misay.config import (
    DEFAULT_ACOUSTIC_GESTURES,
    MisayConfig,
    load_config,
    sanitize_acoustic_gestures,
    save_config,
)
from misay.input_injector import (
    InputInjector,
    classify_button_behavior,
    parse_system_action,
)
from misay.web_server import ControlPanelServer


def _make_silence(dur_s: float, noise_std: float = 0.001, seed: int = 1) -> np.ndarray:
    rng = np.random.default_rng(seed)
    n = int(round(dur_s * SAMPLE_RATE))
    return rng.normal(0.0, noise_std, size=n).astype(np.float32)


def _make_tap(amp: float = 0.55, dur_s: float = 0.04, seed: int = 2) -> np.ndarray:
    """Synthetic chassis knock: broadband sharp attack + damped 650/1150 Hz resonance."""
    rng = np.random.default_rng(seed)
    n = int(round(dur_s * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    env = np.exp(-t / 0.007)
    tone = 0.65 * np.sin(2.0 * np.pi * 650.0 * t) + 0.35 * np.sin(2.0 * np.pi * 1150.0 * t)
    click = rng.normal(0.0, 0.35, size=n).astype(np.float32)
    sig = (tone + click) * env
    sig = sig / (np.max(np.abs(sig)) + 1e-9) * amp
    return sig.astype(np.float32)


def _make_tap_sequence(
    n_taps: int,
    gap_s: float = 0.22,
    amps=None,
    tail_s: float = 0.55,
    shell: bool = False,
) -> np.ndarray:
    parts = [_make_silence(0.08, seed=10)]
    for i in range(n_taps):
        amp = float(amps[i]) if amps is not None else (0.55 if i % 2 == 0 else 0.50)
        if shell:
            tap = _make_xiaomi_shell_tap(amp=amp, seed=80 + i)
            tap_dur = 0.032
        else:
            tap = _make_tap(amp=amp, seed=11 + i * 2)
            tap_dur = 0.04
        parts.append(tap)
        if i < n_taps - 1:
            parts.append(_make_silence(max(0.06, gap_s - tap_dur), seed=20 + i))
    parts.append(_make_silence(tail_s, seed=14))
    return np.concatenate(parts)


def _make_double_tap(
    gap_s: float = 0.22,
    amp1: float = 0.55,
    amp2: float = 0.50,
    tail_s: float = 0.55,
) -> np.ndarray:
    return _make_tap_sequence(2, gap_s=gap_s, amps=(amp1, amp2), tail_s=tail_s)


def _make_xiaomi_shell_tap(amp: float = 0.72, dur_s: float = 0.032, seed: int = 25) -> np.ndarray:
    """Synthetic Xiaomi 4S ABS shell shock (measured 5.0–6.3 kHz centroid, high_ratio > 0.90)."""
    rng = np.random.default_rng(seed)
    n = int(round(dur_s * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    env = np.exp(-t / 0.004)
    hf_noise = np.diff(rng.normal(0.0, 1.0, size=n + 1).astype(np.float32))
    ring = 0.55 * np.sin(2.0 * np.pi * 5800.0 * t) + 0.50 * np.sin(2.0 * np.pi * 6300.0 * t)
    sig = (ring + 0.35 * hf_noise) * env
    sig = sig / (np.max(np.abs(sig)) + 1e-9) * amp
    return sig.astype(np.float32)


def _make_pinhole_blow(dur_s: float = 0.42, amp: float = 0.45, seed: int = 33) -> np.ndarray:
    """Synthetic pinhole MEMS broadband airflow turbulence (250–4500 Hz, low_ratio < 0.25)."""
    rng = np.random.default_rng(seed)
    n = int(round(dur_s * SAMPLE_RATE))
    white = rng.normal(0.0, 1.0, size=n).astype(np.float64)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    mask = np.where((freqs >= 250.0) & (freqs <= 4500.0), 1.0, 0.08)
    filtered = np.fft.irfft(spec * mask, n=n).astype(np.float32)
    filtered = filtered / (np.max(np.abs(filtered)) + 1e-9) * amp
    return np.concatenate([_make_silence(0.08, seed=34), filtered, _make_silence(0.25, seed=35)])


def _make_blow(dur_s: float = 0.40, amp: float = 0.45, seed: int = 30) -> np.ndarray:
    """Synthetic low-frequency broadband airflow noise (< 450 Hz)."""
    rng = np.random.default_rng(seed)
    n = int(round(dur_s * SAMPLE_RATE))
    white = rng.normal(0.0, 1.0, size=n).astype(np.float64)
    spec = np.fft.rfft(white)
    freqs = np.fft.rfftfreq(n, d=1.0 / SAMPLE_RATE)
    # Smooth low-pass weighting emphasizing 60..420 Hz broadband turbulence
    mask = np.where((freqs >= 50.0) & (freqs <= 430.0), 1.0, np.exp(-((freqs - 430.0) / 140.0) ** 2))
    mask[freqs < 50.0] = 0.15
    filtered = np.fft.irfft(spec * mask, n=n).astype(np.float32)
    filtered = filtered / (np.max(np.abs(filtered)) + 1e-9) * amp
    return np.concatenate([_make_silence(0.08, seed=31), filtered, _make_silence(0.25, seed=32)])


def _make_vowel_speech(dur_s: float = 0.35, f0: float = 160.0) -> np.ndarray:
    n = int(round(dur_s * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    sig = np.zeros(n, dtype=np.float32)
    for k, w in ((1, 0.9), (2, 0.7), (3, 0.8), (4, 0.5), (5, 0.35), (6, 0.2)):
        sig += w * np.sin(2.0 * np.pi * f0 * k * t)
    sig = sig / (np.max(np.abs(sig)) + 1e-9) * 0.35
    return np.concatenate([_make_silence(0.08, seed=40), sig, _make_silence(0.15, seed=41)])


def _make_short_plosive(dur_s: float = 0.14, amp: float = 0.45) -> np.ndarray:
    """Speech syllable / plosive with sustained body beyond 64 ms."""
    n = int(round(dur_s * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    env = np.minimum(1.0, t / 0.005) * np.exp(-t / 0.12)
    body = 0.6 * np.sin(2.0 * np.pi * 240.0 * t) + 0.5 * np.sin(2.0 * np.pi * 480.0 * t) + 0.3 * np.sin(2.0 * np.pi * 960.0 * t)
    sig = (body * env)
    sig = sig / (np.max(np.abs(sig)) + 1e-9) * amp
    return np.concatenate([_make_silence(0.08, seed=50), sig.astype(np.float32), _make_silence(0.15, seed=51)])


def _make_pure_hum(dur_s: float = 0.45, freq_hz: float = 150.0, amp: float = 0.40) -> np.ndarray:
    n = int(round(dur_s * SAMPLE_RATE))
    t = np.arange(n, dtype=np.float32) / SAMPLE_RATE
    sig = np.sin(2.0 * np.pi * freq_hz * t) * amp
    return np.concatenate([_make_silence(0.08, seed=60), sig.astype(np.float32), _make_silence(0.20, seed=61)])


def _feed_chunked(det: AcousticGestureDetector, sig: np.ndarray, chunk_len: int, start_t: float = 1.0):
    events = []
    pos = 0
    t = start_t
    while pos < sig.size:
        chunk = sig[pos : pos + chunk_len]
        events.extend(det.process_pcm_16k(chunk, now=t))
        pos += chunk_len
        t += chunk.size / float(SAMPLE_RATE)
    return events


class TestAcousticGestureDSP(unittest.TestCase):
    def test_double_tap_detected_across_chunk_sizes(self):
        sig = _make_double_tap(gap_s=0.22)
        for chunk_len in (120, 128, 333, sig.size):
            det = AcousticGestureDetector()
            evs = _feed_chunked(det, sig, chunk_len=chunk_len, start_t=1.0)
            self.assertEqual([e.gesture for e in evs], [GESTURE_DOUBLE_TAP], f"chunk_len={chunk_len}")
            self.assertEqual(evs[0].tap_count, 2)
            self.assertIsNotNone(evs[0].interval_ms)
            self.assertGreaterEqual(evs[0].interval_ms, 110.0)
            self.assertLessEqual(evs[0].interval_ms, 520.0)

    def test_triple_and_quad_tap_detected_across_chunk_sizes(self):
        for n_taps, expected in ((3, GESTURE_TRIPLE_TAP), (4, GESTURE_QUAD_TAP)):
            sig = _make_tap_sequence(n_taps, gap_s=0.22, tail_s=0.55)
            for chunk_len in (120, 128, 333, sig.size):
                det = AcousticGestureDetector()
                evs = _feed_chunked(det, sig, chunk_len=chunk_len, start_t=1.0)
                self.assertEqual([e.gesture for e in evs], [expected], f"n={n_taps} chunk={chunk_len}")
                self.assertEqual(evs[0].tap_count, n_taps)
                self.assertIsNotNone(evs[0].interval_ms)
                self.assertIsNotNone(evs[0].duration_ms)

    def test_single_tap_does_not_trigger_double_tap(self):
        sig = np.concatenate([_make_silence(0.08), _make_tap(0.55), _make_silence(0.7)])
        det = AcousticGestureDetector()
        evs = det.process_pcm_16k(sig, now=1.0)
        self.assertEqual(evs, [])

    def test_xiaomi_shell_tap_single_rejected_double_triggers(self):
        # Single Xiaomi ABS shell tap (~6 kHz) must NOT trigger anything
        single_shell = np.concatenate(
            [_make_silence(0.08, seed=80), _make_xiaomi_shell_tap(), _make_silence(0.65, seed=81)]
        )
        det = AcousticGestureDetector()
        evs_single = _feed_chunked(det, single_shell, chunk_len=120, start_t=1.0)
        self.assertEqual(evs_single, [])
        self.assertTrue(len(det.get_debug_candidates()) >= 1)

        # Double/triple/quad Xiaomi ABS shell tap (~6 kHz, 220 ms apart)
        for n_taps, expected in (
            (2, GESTURE_DOUBLE_TAP),
            (3, GESTURE_TRIPLE_TAP),
            (4, GESTURE_QUAD_TAP),
        ):
            shell_sig = _make_tap_sequence(n_taps, gap_s=0.22, amps=[0.72] * n_taps, tail_s=0.55, shell=True)
            det2 = AcousticGestureDetector()
            evs_shell = _feed_chunked(det2, shell_sig, chunk_len=120, start_t=1.0)
            self.assertEqual([e.gesture for e in evs_shell], [expected], f"shell n={n_taps}")
        self.assertEqual(
            GESTURE_IDS,
            (GESTURE_DOUBLE_TAP, GESTURE_TRIPLE_TAP, GESTURE_QUAD_TAP, GESTURE_BLOW),
        )

    def test_smart_early_dispatch_when_higher_taps_disabled(self):
        det2 = AcousticGestureDetector(enabled_gestures={GESTURE_DOUBLE_TAP})
        evs2 = _feed_chunked(det2, _make_tap_sequence(2, gap_s=0.22, tail_s=0.15), chunk_len=120, start_t=1.0)
        self.assertEqual([e.gesture for e in evs2], [GESTURE_DOUBLE_TAP])

        det3 = AcousticGestureDetector(enabled_gestures={GESTURE_DOUBLE_TAP, GESTURE_TRIPLE_TAP})
        evs3 = _feed_chunked(det3, _make_tap_sequence(3, gap_s=0.22, tail_s=0.15), chunk_len=120, start_t=1.0)
        self.assertEqual([e.gesture for e in evs3], [GESTURE_TRIPLE_TAP])

    def test_partial_enabled_tap_counts_and_fifth_tap_cooldown(self):
        # Only triple_tap enabled -> 2 taps ignored, 3 taps fire
        det_tri = AcousticGestureDetector(enabled_gestures={GESTURE_TRIPLE_TAP})
        self.assertEqual(
            _feed_chunked(det_tri, _make_tap_sequence(2, gap_s=0.22, tail_s=0.55), chunk_len=120, start_t=1.0),
            [],
        )
        evs_tri = _feed_chunked(det_tri, _make_tap_sequence(3, gap_s=0.22, tail_s=0.55), chunk_len=120, start_t=3.0)
        self.assertEqual([e.gesture for e in evs_tri], [GESTURE_TRIPLE_TAP])

        # double_tap + quad_tap enabled -> 3 taps ignored, 4 taps fire
        det_dq = AcousticGestureDetector(enabled_gestures={GESTURE_DOUBLE_TAP, GESTURE_QUAD_TAP})
        self.assertEqual(
            _feed_chunked(det_dq, _make_tap_sequence(3, gap_s=0.22, tail_s=0.55), chunk_len=120, start_t=1.0),
            [],
        )
        evs_dq = _feed_chunked(det_dq, _make_tap_sequence(4, gap_s=0.22, tail_s=0.55), chunk_len=120, start_t=3.0)
        self.assertEqual([e.gesture for e in evs_dq], [GESTURE_QUAD_TAP])

        # 5 rapid taps -> quad_tap fires once, 5th tap absorbed by cooldown
        det_all = AcousticGestureDetector(cooldown_ms=900)
        evs5 = _feed_chunked(det_all, _make_tap_sequence(5, gap_s=0.22, tail_s=0.55), chunk_len=120, start_t=1.0)
        self.assertEqual([e.gesture for e in evs5], [GESTURE_QUAD_TAP])

    def test_pinhole_broadband_blow_detected_and_latches(self):
        det = AcousticGestureDetector(cooldown_ms=400)
        first = _make_pinhole_blow(dur_s=0.50, seed=90)
        second = _make_pinhole_blow(dur_s=0.40, seed=91)
        combined = np.concatenate([first, _make_silence(0.25, seed=92), second])
        evs = _feed_chunked(det, combined, chunk_len=120, start_t=1.0)
        self.assertEqual([e.gesture for e in evs], [GESTURE_BLOW, GESTURE_BLOW])
        self.assertGreaterEqual(evs[0].duration_ms, 200.0)

    def test_blow_detected_latches_and_retriggers_after_silence(self):
        det = AcousticGestureDetector(cooldown_ms=400)
        first = _make_blow(dur_s=0.55)
        second = _make_blow(dur_s=0.40, seed=35)
        combined = np.concatenate([first, _make_silence(0.25, seed=36), second])
        evs = _feed_chunked(det, combined, chunk_len=120, start_t=1.0)
        self.assertEqual([e.gesture for e in evs], [GESTURE_BLOW, GESTURE_BLOW])
        self.assertGreaterEqual(evs[0].duration_ms, 200.0)

    def test_speech_vowel_plosive_and_pure_hum_rejected(self):
        for name, sig in (
            ("vowel", _make_vowel_speech()),
            ("plosive", _make_short_plosive()),
            ("hum_150hz", _make_pure_hum()),
        ):
            det = AcousticGestureDetector()
            evs = _feed_chunked(det, sig, chunk_len=120, start_t=1.0)
            self.assertEqual(evs, [], f"unexpected trigger for {name}: {evs}")

    def test_button_blanking_suppresses_click_impulses(self):
        det = AcousticGestureDetector()
        sig = _make_double_tap(gap_s=0.22)
        det.notify_button_activity(now=1.0)
        # First tap falls within 180 ms blanking window so double_tap cannot complete.
        evs = _feed_chunked(det, sig, chunk_len=120, start_t=1.0)
        self.assertEqual(evs, [])

    def test_voice_active_suppression_and_post_voice_grace(self):
        det = AcousticGestureDetector(suppress_during_voice=True)
        det.set_voice_active(True, now=1.0)
        self.assertEqual(_feed_chunked(det, _make_double_tap(), chunk_len=120, start_t=1.05), [])
        det.set_voice_active(False, now=1.5)
        # Inside 450 ms grace period -> still suppressed
        self.assertEqual(_feed_chunked(det, _make_double_tap(), chunk_len=120, start_t=1.55), [])
        # After grace period -> triggers normally
        evs = _feed_chunked(det, _make_double_tap(), chunk_len=120, start_t=2.2)
        self.assertEqual([e.gesture for e in evs], [GESTURE_DOUBLE_TAP])

    def test_cooldown_and_sensitivity(self):
        det = AcousticGestureDetector(cooldown_ms=1500)
        pair = np.concatenate([_make_double_tap(), _make_silence(0.3, seed=71), _make_double_tap()])
        evs = _feed_chunked(det, pair, chunk_len=120, start_t=1.0)
        self.assertEqual(len(evs), 1)

        soft_double = _make_double_tap(amp1=0.22, amp2=0.21)
        low_sens = AcousticGestureDetector(sensitivity=0.7)
        high_sens = AcousticGestureDetector(sensitivity=1.4)
        self.assertEqual(_feed_chunked(low_sens, soft_double, chunk_len=120, start_t=1.0), [])
        self.assertEqual(
            [e.gesture for e in _feed_chunked(high_sens, soft_double, chunk_len=120, start_t=1.0)],
            [GESTURE_DOUBLE_TAP],
        )


class TestAcousticConfigInjectorAndAudioTap(unittest.TestCase):
    def test_sanitize_and_config_roundtrip(self):
        bad = {
            "enabled": True,
            "sensitivity": 9.9,
            "cooldown_ms": 50,
            "suppress_during_voice": False,
            "actions": {
                "double_tap": ["Focus:Toggle"],
                "triple_tap": ["Play_Pause"],
                "quad_tap": ["LWin", "D"],
                "blow": ["system:display_sleep"],
                "snap": ["play_pause"],
            },
        }
        clean = sanitize_acoustic_gestures(bad)
        self.assertTrue(clean["enabled"])
        self.assertEqual(clean["sensitivity"], 1.5)
        self.assertEqual(clean["cooldown_ms"], 300)
        self.assertFalse(clean["suppress_during_voice"])
        self.assertEqual(
            clean["actions"],
            {
                "double_tap": ["focus:toggle"],
                "triple_tap": ["play_pause"],
                "quad_tap": ["lwin", "d"],
                "blow": ["system:display_sleep"],
            },
        )
        self.assertNotIn("snap", clean["actions"])

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = MisayConfig()
            cfg.acoustic_gestures = clean
            save_config(cfg, p)
            loaded = load_config(p)
            self.assertEqual(loaded.acoustic_gestures, clean)
            self.assertEqual(
                set(DEFAULT_ACOUSTIC_GESTURES["actions"].keys()),
                {"double_tap", "triple_tap", "quad_tap", "blow"},
            )

    def test_system_action_classifier_and_trigger_once_isolated(self):
        self.assertEqual(parse_system_action(["system:display_sleep"]), "display_sleep")
        self.assertIsNone(parse_system_action(["system:unknown"]))
        beh = classify_button_behavior(["system:display_sleep"])
        self.assertEqual(beh.kind, "system_action")
        self.assertEqual(beh.trigger, "display_sleep")

        events = []

        class RecordingInjector(InputInjector):
            def _send_key(self, key_name: str, is_up: bool) -> bool:
                events.append((key_name, is_up))
                return True

        inj = RecordingInjector(sticky_timeout_s=0.1)
        # Regular combo
        self.assertTrue(inj.trigger_once(["lctrl", "c"]))
        self.assertEqual(
            events,
            [("lctrl", False), ("c", False), ("c", True), ("lctrl", True)],
        )
        events.clear()
        # Sticky action
        self.assertTrue(inj.trigger_once(["sticky:lalt+tab"]))
        self.assertIn(("lalt", False), events)
        self.assertIn(("tab", False), events)
        inj.release_all_held()
        # System display sleep isolated in subclassed test injector
        self.assertTrue(inj.trigger_once(["system:display_sleep"]))
        # Focus toggle action runs safely against noop backend
        self.assertTrue(inj.trigger_once(["focus:toggle"]))
        # Paused injector skips action
        inj.paused = True
        self.assertFalse(inj.trigger_once(["play_pause"]))

    def test_virtual_mic_bridge_silent_tap_skips_fifo(self):
        bridge = object.__new__(VirtualMicBridge)
        bridge.gain = 1.0
        bridge._stream_sr = 48000
        bridge._codec_lock = threading.Lock()
        bridge._fifo = _SampleFifo(max_samples=48000)
        bridge._resampler = None
        captured = []
        bridge._on_pcm_16k = lambda pcm: captured.append(pcm.copy())

        fake_pcm = np.full(120, 1234, dtype=np.int16)

        class _FakeDecoder:
            def decode_packet(self, _frame):
                return fake_pcm

        bridge._decoder = _FakeDecoder()
        ok = bridge.feed_msbc_frame(b"\x01\x08\xad" + b"\x00" * 57, output_to_mic=False)
        self.assertTrue(ok)
        self.assertEqual(len(captured), 1)
        np.testing.assert_array_equal(captured[0], fake_pcm)
        # Confirm nothing was pushed into virtual mic FIFO
        out = bridge._fifo.pop_into(240)
        self.assertEqual(int(np.max(np.abs(out))), 0)


class TestAcousticWebApiAndWiring(unittest.TestCase):
    def test_web_api_endpoints(self):
        with tempfile.TemporaryDirectory() as td:
            cfg = MisayConfig()
            cfg.bond_store_path = str(Path(td) / "bonds.json")
            cfg_path = Path(td) / "config.json"

            events = []

            class RecordingInjector(InputInjector):
                def _send_key(self, key_name: str, is_up: bool) -> bool:
                    events.append((key_name, is_up))
                    return True

            inj = RecordingInjector()
            ag_applied = {"count": 0}
            fake_ble = SimpleNamespace(
                state=SimpleNamespace(
                    status="connected",
                    battery_pct=88,
                    last_error="",
                    frames_total=0,
                    drops_total=0,
                    device_name="小米遥控器",
                ),
                apply_mic_mode=lambda: None,
                apply_acoustic_gestures=lambda: ag_applied.__setitem__("count", ag_applied["count"] + 1),
            )
            fake_audio = SimpleNamespace(
                is_open=True,
                device_name="BlackHole 2ch [Core Audio]",
                get_level=lambda: 0.0,
                set_gain=lambda _g: None,
            )

            with (
                patch("misay.web_server.save_config", lambda c: save_config(c, cfg_path)),
                patch("misay.web_server.get_runtime_path", lambda: Path(td) / "runtime.json"),
                patch("misay.web_server.vbcable_manager.get_vbcable_status", lambda: {"installed": True}),
                patch("misay.web_server.winusb_manager.list_bluetooth_usb_dongles", lambda: []),
                patch("misay.web_server.winusb_manager.inspect_system_environment", lambda: {"platform": "darwin"}),
            ):
                srv = ControlPanelServer(
                    config=cfg,
                    audio_bridge=fake_audio,
                    ble_bridge=fake_ble,
                    input_injector=inj,
                    get_autostart=lambda: False,
                    set_autostart=lambda v: v,
                )
                srv.start()
                try:
                    def call(path: str, method: str = "GET", payload=None):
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
                            return resp.status, json.loads(resp.read().decode("utf-8"))

                    code, st = call("/api/state")
                    self.assertEqual(code, 200)
                    self.assertIn("acoustic_gestures", st["config"])
                    self.assertIn("acoustic_gesture_state", st)
                    self.assertEqual(
                        set(st["acoustic_gesture_meta"].keys()),
                        {"double_tap", "triple_tap", "quad_tap", "blow"},
                    )

                    code, upd = call(
                        "/api/config",
                        "POST",
                        {
                            "acoustic_gestures": {
                                "enabled": True,
                                "sensitivity": 1.2,
                                "actions": {
                                    "triple_tap": ["play_pause"],
                                    "quad_tap": ["next_track"],
                                    "blow": ["vol_mute"],
                                    "snap": ["play_pause"],
                                },
                            }
                        },
                    )
                    self.assertEqual(code, 200)
                    self.assertTrue(upd["state"]["config"]["acoustic_gestures"]["enabled"])
                    self.assertEqual(upd["state"]["config"]["acoustic_gestures"]["sensitivity"], 1.2)
                    self.assertEqual(upd["state"]["config"]["acoustic_gestures"]["actions"]["triple_tap"], ["play_pause"])
                    self.assertEqual(upd["state"]["config"]["acoustic_gestures"]["actions"]["quad_tap"], ["next_track"])
                    self.assertEqual(upd["state"]["config"]["acoustic_gestures"]["actions"]["blow"], ["vol_mute"])
                    self.assertNotIn("snap", upd["state"]["config"]["acoustic_gestures"]["actions"])
                    self.assertEqual(ag_applied["count"], 1)

                    for sim_g, expected_key, expected_tc in (
                        ("blow", "vol_mute", None),
                        ("triple_tap", "play_pause", 3),
                        ("quad_tap", "next_track", 4),
                    ):
                        code, sim = call(
                            "/api/acoustic-gestures/simulate",
                            "POST",
                            {"gesture": sim_g, "dry_run": False},
                        )
                        self.assertEqual(code, 200)
                        self.assertTrue(sim["ok"])
                        self.assertTrue(sim["event"]["simulated"])
                        self.assertEqual(sim["event"].get("tap_count"), expected_tc)
                        time.sleep(0.15)
                        self.assertIn((expected_key, False), events)

                    with self.assertRaises(urllib.error.HTTPError) as ctx:
                        call(
                            "/api/acoustic-gestures/simulate",
                            "POST",
                            {"gesture": "snap", "dry_run": True},
                        )
                    self.assertEqual(ctx.exception.code, 400)

                    code, dbg = call("/api/acoustic-gestures/debug")
                    self.assertEqual(code, 200)
                    self.assertIn("metrics", dbg)
                    self.assertIn("candidates", dbg)
                    self.assertIn("state", dbg)
                    self.assertIn("config", dbg)

                    with patch.object(srv.local_mic_tester, "start", return_value={"active": True, "dry_run": True, "sample_rate": 16000}):
                        code, lm = call("/api/acoustic-gestures/local-mic", "POST", {"active": True, "dry_run": True})
                        self.assertEqual(code, 200)
                        self.assertTrue(lm["active"])
                    with patch.object(srv.local_mic_tester, "stop") as mock_stop:
                        code, lm2 = call("/api/acoustic-gestures/local-mic", "POST", {"active": False})
                        self.assertEqual(code, 200)
                        self.assertFalse(lm2["active"])
                        mock_stop.assert_called_once()
                finally:
                    srv.stop()

    def test_ui_and_spec_wiring(self):
        root = Path(__file__).resolve().parent.parent
        html = (root / "misay" / "web_ui" / "index.html").read_text(encoding="utf-8")
        js = (root / "misay" / "web_ui" / "app.js").read_text(encoding="utf-8")
        css = (root / "misay" / "web_ui" / "style.css").read_text(encoding="utf-8")
        win_spec = (root / "packaging" / "misay.spec").read_text(encoding="utf-8")
        mac_spec = (root / "packaging" / "misay_macos.spec").read_text(encoding="utf-8")

        for dom_id in (
            "acoustic-gestures-card",
            "chk-ag-enabled",
            "ag-status-badge",
            "ag-listen-tip",
            "slider-ag-sens",
            "slider-ag-cooldown",
            "chk-ag-suppress",
            "ag-actions-tbody",
            "btn-ag-local-mic",
            "chk-ag-dry-run",
            "ag-meter-low",
            "ag-meter-high",
        ):
            self.assertIn(dom_id, html, f"missing DOM id {dom_id}")

        self.assertIn('data-gesture="double_tap"', html)
        self.assertIn('data-gesture="triple_tap"', html)
        self.assertIn('data-gesture="quad_tap"', html)
        self.assertIn('data-gesture="blow"', html)
        self.assertNotIn('data-gesture="snap"', html)

        for needle in (
            "system:display_sleep",
            "/api/acoustic-gestures/simulate",
            "/api/acoustic-gestures/local-mic",
            'es.addEventListener("acoustic_gesture"',
            'es.addEventListener("acoustic_telemetry"',
        ):
            self.assertIn(needle, js, f"missing JS wiring {needle}")

        self.assertIn(".ag-pill.is-triggered", css)
        self.assertIn('"misay.acoustic_gestures"', win_spec)
        self.assertIn('"misay.acoustic_gestures"', mac_spec)

    def test_engine_dry_run_skips_action_injection(self):
        fired = []

        class FakeInjector:
            def trigger_once(self, keys, source_token=""):
                fired.append((source_token, keys))
                return True

        engine = AcousticGestureEngine(
            config={"enabled": False, "actions": {"double_tap": ["focus:toggle"]}},
            input_injector=FakeInjector(),
        )
        try:
            engine.set_local_mic_state(True, dry_run=True)
            sig = (_make_double_tap() * 32767.0).astype(np.int16)
            evs = engine.feed_pcm_16k(sig, source="local_mic")
            self.assertEqual(len(evs), 1)
            self.assertEqual(evs[0]["gesture"], GESTURE_DOUBLE_TAP)
            self.assertTrue(evs[0]["dry_run"])
            time.sleep(0.1)
            self.assertEqual(fired, [])
        finally:
            engine.stop()

    def test_engine_detects_unbound_triple_and_quad_tap_without_truncating(self):
        fired = []

        class FakeInjector:
            def trigger_once(self, keys, source_token=""):
                fired.append((source_token, keys))
                return True

        engine = AcousticGestureEngine(
            config={
                "enabled": True,
                "actions": {
                    "double_tap": ["focus:toggle"],
                    "triple_tap": [],
                    "quad_tap": [],
                    "blow": [],
                },
            },
            input_injector=FakeInjector(),
        )
        try:
            sig3 = (_make_tap_sequence(3, gap_s=0.22, tail_s=0.60, shell=True) * 32767.0).astype(np.int16)
            evs3 = engine.feed_pcm_16k(sig3, source="remote")
            self.assertEqual([e["gesture"] for e in evs3], [GESTURE_TRIPLE_TAP])
            self.assertEqual(evs3[0]["keys"], [])

            time.sleep(0.05)
            # Reset detector cooldown by recreating with shorter cooldown
            engine.configure({"cooldown_ms": 300})
            engine._detector._cooldown_until = 0.0
            sig4 = (_make_tap_sequence(4, gap_s=0.22, tail_s=0.60, shell=True) * 32767.0).astype(np.int16)
            evs4 = engine.feed_pcm_16k(sig4, source="remote")
            self.assertEqual([e["gesture"] for e in evs4], [GESTURE_QUAD_TAP])
            self.assertEqual(evs4[0]["keys"], [])
            time.sleep(0.1)
            self.assertEqual(fired, [])
        finally:
            engine.stop()

    def test_fast_and_deliberate_triple_quad_tap_cadences(self):
        for gap_s in (0.085, 0.46):
            for n_taps, expected in ((3, GESTURE_TRIPLE_TAP), (4, GESTURE_QUAD_TAP)):
                sig = _make_tap_sequence(n_taps, gap_s=gap_s, tail_s=0.65, shell=True)
                det = AcousticGestureDetector()
                evs = _feed_chunked(det, sig, chunk_len=120, start_t=1.0)
                self.assertEqual(
                    [e.gesture for e in evs],
                    [expected],
                    f"gap_s={gap_s} n_taps={n_taps}",
                )

    def test_display_sleep_toggle_and_power_monitor_parser(self):
        from misay.power_monitor import (
            DISPLAY_STATE_DIMMED,
            DISPLAY_STATE_OFF,
            DISPLAY_STATE_ON,
            GUID_CONSOLE_DISPLAY_STATE_BYTES,
            parse_console_display_state,
        )

        self.assertEqual(
            parse_console_display_state(GUID_CONSOLE_DISPLAY_STATE_BYTES, 4, 0),
            DISPLAY_STATE_OFF,
        )
        self.assertEqual(
            parse_console_display_state(GUID_CONSOLE_DISPLAY_STATE_BYTES, 4, 1),
            DISPLAY_STATE_ON,
        )
        self.assertEqual(
            parse_console_display_state(GUID_CONSOLE_DISPLAY_STATE_BYTES, 4, 2),
            DISPLAY_STATE_DIMMED,
        )
        self.assertIsNone(parse_console_display_state(b"\x00" * 16, 4, 1))
        self.assertIsNone(parse_console_display_state(GUID_CONSOLE_DISPLAY_STATE_BYTES, 0, 1))
        self.assertIsNone(parse_console_display_state(GUID_CONSOLE_DISPLAY_STATE_BYTES, 4, 9))

        state_holder = {"val": DISPLAY_STATE_ON}

        class RecordingInjector(InputInjector):
            def _send_key(self, key_name: str, is_up: bool) -> bool:
                return True

        inj = RecordingInjector(display_state_provider=lambda: state_holder["val"])
        # Real-path decision helper via _is_display_asleep
        self.assertFalse(inj._is_display_asleep())
        state_holder["val"] = DISPLAY_STATE_OFF
        self.assertTrue(inj._is_display_asleep())
        state_holder["val"] = DISPLAY_STATE_DIMMED
        self.assertFalse(inj._is_display_asleep())

        # Fallback toggle when provider returns None
        state_holder["val"] = None
        self.assertTrue(inj.trigger_once(["system:display_sleep"]))
        self.assertTrue(inj._display_assumed_off)
        self.assertTrue(inj.trigger_once(["system:display_sleep"]))
        self.assertFalse(inj._display_assumed_off)

        # Verify _run_system_action branches between _sleep_display and _wake_display
        calls = []
        base_inj = InputInjector(display_state_provider=lambda: state_holder["val"])
        with (
            patch.object(base_inj, "_sleep_display", side_effect=lambda: calls.append("sleep") or True),
            patch.object(base_inj, "_wake_display", side_effect=lambda: calls.append("wake") or True),
        ):
            state_holder["val"] = DISPLAY_STATE_ON
            self.assertTrue(base_inj._run_system_action("display_sleep"))
            state_holder["val"] = DISPLAY_STATE_OFF
            self.assertTrue(base_inj._run_system_action("display_sleep"))
            state_holder["val"] = DISPLAY_STATE_DIMMED
            self.assertTrue(base_inj._run_system_action("display_sleep"))
        self.assertEqual(calls, ["sleep", "wake", "sleep"])


if __name__ == "__main__":
    unittest.main()
