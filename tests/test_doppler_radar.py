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
    DualFreqDopplerDetector,
    DualFreqToneGenerator,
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
                "actions": {"doppler_push": ["PLAY_PAUSE"]},
            }
        )
        self.assertEqual(clean["freq_left"], 18200.0)
        self.assertEqual(clean["freq_right"], 19200.0)
        self.assertEqual(clean["amplitude"], 0.45)
        self.assertEqual(clean["sensitivity"], 1.8)
        self.assertEqual(clean["cooldown_ms"], 300)
        self.assertEqual(clean["actions"]["doppler_push"], ["play_pause"])

        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "config.json"
            cfg = MisayConfig()
            cfg.doppler_radar["freq_left"] = 18000.0
            cfg.doppler_radar["freq_right"] = 19100.0
            save_config(cfg, p)
            loaded = load_config(p)
            self.assertEqual(loaded.doppler_radar["freq_left"], 18000.0)
            self.assertEqual(loaded.doppler_radar["freq_right"], 19100.0)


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
            "dp-actions-tbody",
        ):
            self.assertIn(f'id="{el_id}"', html)
            self.assertIn(el_id, js)
        for gid in DOPPLER_GESTURE_IDS:
            self.assertIn(gid, html)
            self.assertIn(gid, js)


if __name__ == "__main__":
    unittest.main()
