"""Pure-NumPy 48 kHz dual-frequency ultrasonic Doppler gesture radar.

Uses a laptop's built-in stereo speakers and microphone (zero extra hardware)
to emit two near-inaudible ultrasonic carriers (default: Left 18.2 kHz,
Right 19.2 kHz) and detect four touchless gestures from Doppler sideband shifts:

- doppler_swipe_right (左→右挥手): Left carrier Doppler burst leads Right carrier
- doppler_swipe_left  (右→左挥手): Right carrier Doppler burst leads Left carrier
- doppler_push        (前推靠近): Simultaneous positive Doppler shift (+Δf)
- doppler_pull        (后拉远离): Simultaneous negative Doppler shift (-Δf)
"""

from __future__ import annotations

import collections
import ctypes
import logging
import math
import queue
import sys
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Deque, Dict, List, Optional, Sequence, Tuple

import numpy as np

DOPPLER_SAMPLE_RATE = 48000
DOPPLER_FFT_SIZE = 2048  # 23.4375 Hz/bin @ 48 kHz (~42.7 ms window)
DOPPLER_HOP_SIZE = 1024  # 21.33 ms hop (~46.9 fps)
DOPPLER_HOP_S = DOPPLER_HOP_SIZE / float(DOPPLER_SAMPLE_RATE)

DEFAULT_FREQ_LEFT = 18200.0
DEFAULT_FREQ_RIGHT = 19200.0
DEFAULT_AMPLITUDE = 0.18
MIN_CARRIER_HZ = 17200.0
MAX_CARRIER_HZ = 20800.0
MIN_FREQ_GAP_HZ = 700.0

GESTURE_SWIPE_RIGHT = "doppler_swipe_right"
GESTURE_SWIPE_LEFT = "doppler_swipe_left"
GESTURE_PUSH = "doppler_push"
GESTURE_PULL = "doppler_pull"

DOPPLER_GESTURE_IDS = (
    GESTURE_SWIPE_LEFT,
    GESTURE_SWIPE_RIGHT,
    GESTURE_PUSH,
    GESTURE_PULL,
)

DOPPLER_GESTURE_META: Dict[str, Dict[str, str]] = {
    GESTURE_SWIPE_LEFT: {
        "label": "右→左挥手",
        "short_label": "向左挥",
        "tag": "←",
        "desc": "手掌在屏幕前从右向左快速掠过",
        "tip": "适合绑定「上一首」或「切到上一个标签」",
    },
    GESTURE_SWIPE_RIGHT: {
        "label": "左→右挥手",
        "short_label": "向右挥",
        "tag": "→",
        "desc": "手掌在屏幕前从左向右快速掠过",
        "tip": "适合绑定「下一首」或「切到下一个标签」",
    },
    GESTURE_PUSH: {
        "label": "前推靠近",
        "short_label": "前推",
        "tag": "推",
        "desc": "手掌朝屏幕/扬声器方向轻推靠近",
        "tip": "适合绑定「播放/暂停」或「聚焦/失焦」",
    },
    GESTURE_PULL: {
        "label": "后拉远离",
        "short_label": "后拉",
        "tag": "拉",
        "desc": "手掌从屏幕前方快速向后抽离",
        "tip": "适合绑定「静音」或「智能切窗」",
    },
}

SWEEP_CANDIDATE_FREQS: Tuple[float, ...] = (
    17600.0,
    17900.0,
    18200.0,
    18500.0,
    18800.0,
    19100.0,
    19400.0,
    19700.0,
    20000.0,
    20400.0,
)

_VIRTUAL_OUTPUT_SUBSTRINGS = (
    "cable input",
    "vb-audio",
    "blackhole",
    "soundflower",
    "orayvirtual",
    "virtual",
)


@dataclass
class DopplerGestureEvent:
    gesture: str
    timestamp: float
    confidence: float
    left_up: float
    left_down: float
    right_up: float
    right_down: float
    left_snr_db: float
    right_snr_db: float
    lag_ms: Optional[float] = None
    simulated: bool = False
    source: str = "ultrasonic"

    def to_dict(self) -> Dict[str, Any]:
        meta = DOPPLER_GESTURE_META.get(self.gesture, {})
        d = asdict(self)
        d["label"] = meta.get("label", self.gesture)
        d["short_label"] = meta.get("short_label", self.gesture)
        d["confidence"] = round(float(self.confidence), 3)
        d["left_up"] = round(float(self.left_up), 3)
        d["left_down"] = round(float(self.left_down), 3)
        d["right_up"] = round(float(self.right_up), 3)
        d["right_down"] = round(float(self.right_down), 3)
        d["left_snr_db"] = round(float(self.left_snr_db), 1)
        d["right_snr_db"] = round(float(self.right_snr_db), 1)
        if self.lag_ms is not None:
            d["lag_ms"] = round(float(self.lag_ms), 1)
        return d


def _normalize_audio_f32(pcm: np.ndarray) -> np.ndarray:
    arr = np.asarray(pcm)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr[:, 0]
    if np.issubdtype(arr.dtype, np.integer):
        return np.clip(arr.astype(np.float32) / 32768.0, -1.0, 1.0)
    f = arr.astype(np.float32)
    if f.size > 0 and float(np.max(np.abs(f))) > 1.5:
        f = f / 32768.0
    return np.clip(f, -1.0, 1.0)


def check_macos_microphone_permission() -> str:
    """Return 'authorized' | 'denied' | 'restricted' | 'not_determined' | 'unknown'.

    Read-only AVFoundation check so we can give an actionable message instead of
    hanging indefinitely inside CoreAudio when the host process lacks TCC mic access.
    """
    if sys.platform != "darwin":
        return "authorized"
    try:
        objc = ctypes.CDLL("/usr/lib/libobjc.A.dylib")
        ctypes.CDLL("/System/Library/Frameworks/AVFoundation.framework/AVFoundation")
        cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

        objc.objc_getClass.argtypes = [ctypes.c_char_p]
        objc.objc_getClass.restype = ctypes.c_void_p
        objc.sel_registerName.argtypes = [ctypes.c_char_p]
        objc.sel_registerName.restype = ctypes.c_void_p

        av_cls = objc.objc_getClass(b"AVCaptureDevice")
        if not av_cls:
            return "unknown"

        cf.CFStringCreateWithCString.argtypes = [ctypes.c_void_p, ctypes.c_char_p, ctypes.c_uint32]
        cf.CFStringCreateWithCString.restype = ctypes.c_void_p
        cf.CFRelease.argtypes = [ctypes.c_void_p]
        # AVMediaTypeAudio == "soun"
        media_audio = cf.CFStringCreateWithCString(None, b"soun", 0x08000100)
        if not media_audio:
            return "unknown"
        try:
            sel = objc.sel_registerName(b"authorizationStatusForMediaType:")
            msg_send = ctypes.CFUNCTYPE(
                ctypes.c_long,
                ctypes.c_void_p,
                ctypes.c_void_p,
                ctypes.c_void_p,
            )(("objc_msgSend", objc))
            status = int(msg_send(av_cls, sel, media_audio))
            return {
                0: "not_determined",
                1: "restricted",
                2: "denied",
                3: "authorized",
            }.get(status, "unknown")
        finally:
            cf.CFRelease(media_audio)
    except Exception:
        return "unknown"


def select_best_carrier_pair(
    left_snr: Dict[float, float],
    right_snr: Dict[float, float],
    min_gap_hz: float = MIN_FREQ_GAP_HZ,
    preferred_min_hz: float = 17800.0,
    preferred_max_hz: float = 19800.0,
) -> Tuple[float, float, float]:
    """Pick the highest joint-SNR (freq_left, freq_right) pair with >= min_gap_hz spacing.

    Returns (freq_left, freq_right, score_db). Prefers frequencies inside
    [preferred_min_hz, preferred_max_hz] so they stay near-inaudible yet strong.
    """
    best_pair: Tuple[float, float] = (DEFAULT_FREQ_LEFT, DEFAULT_FREQ_RIGHT)
    best_score = -1e9

    left_items = sorted((float(f), float(s)) for f, s in left_snr.items())
    right_items = sorted((float(f), float(s)) for f, s in right_snr.items())
    for fl, sl in left_items:
        for fr, sr in right_items:
            if abs(fr - fl) < min_gap_hz:
                continue
            # Bottleneck quality is determined by the weaker channel + slight bonus for mean SNR
            joint = min(sl, sr) + 0.25 * (sl + sr)
            # Soft penalty outside the sweet-spot near-inaudible band
            if fl < preferred_min_hz or fl > preferred_max_hz:
                joint -= 6.0
            if fr < preferred_min_hz or fr > preferred_max_hz:
                joint -= 6.0
            # Slight preference for fl < fr (canonical L < R ordering)
            if fl < fr:
                joint += 0.2
            if joint > best_score:
                best_score = joint
                best_pair = (fl, fr)

    return best_pair[0], best_pair[1], round(float(best_score), 1)


def _select_safe_audio_devices(sd_mod) -> Tuple[Optional[int], Optional[int], str, str]:
    """Pick real playback stereo speaker (never virtual mic bridge) and default mic."""
    devices = sd_mod.query_devices()
    in_idx: Optional[int] = None
    out_idx: Optional[int] = None
    in_name = ""
    out_name = ""

    try:
        def_in = sd_mod.query_devices(kind="input")
        if def_in and int(def_in.get("max_input_channels", 0)) >= 1:
            in_idx = int(def_in["index"])
            in_name = str(def_in.get("name") or "")
    except Exception:
        pass

    try:
        def_out = sd_mod.query_devices(kind="output")
        if def_out and int(def_out.get("max_output_channels", 0)) >= 1:
            name_low = str(def_out.get("name") or "").lower()
            if not any(tok in name_low for tok in _VIRTUAL_OUTPUT_SUBSTRINGS):
                out_idx = int(def_out["index"])
                out_name = str(def_out.get("name") or "")
    except Exception:
        pass

    if out_idx is None:
        for idx, dev in enumerate(devices):
            if int(dev.get("max_output_channels", 0)) < 2:
                continue
            name = str(dev.get("name") or "")
            if any(tok in name.lower() for tok in _VIRTUAL_OUTPUT_SUBSTRINGS):
                continue
            out_idx = idx
            out_name = name
            break

    if out_idx is None:
        for idx, dev in enumerate(devices):
            if int(dev.get("max_output_channels", 0)) >= 1:
                out_idx = idx
                out_name = str(dev.get("name") or "")
                break

    if in_idx is None:
        for idx, dev in enumerate(devices):
            if int(dev.get("max_input_channels", 0)) >= 1:
                in_idx = idx
                in_name = str(dev.get("name") or "")
                break

    return in_idx, out_idx, in_name, out_name


class DualFreqToneGenerator:
    """Phase-continuous stereo ultrasonic tone synthesizer with click-free cosine ramps."""

    def __init__(
        self,
        sample_rate: int = DOPPLER_SAMPLE_RATE,
        freq_left: float = DEFAULT_FREQ_LEFT,
        freq_right: float = DEFAULT_FREQ_RIGHT,
        amplitude: float = DEFAULT_AMPLITUDE,
        ramp_ms: float = 25.0,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.freq_left = float(freq_left)
        self.freq_right = float(freq_right)
        self.amplitude = float(np.clip(amplitude, 0.02, 0.50))
        self._ramp_samples = max(1, int(round(self.sample_rate * ramp_ms / 1000.0)))
        self._phase_l = 0.0
        self._phase_r = 0.0
        self._env_pos = 0
        self._stopping = False
        self._stop_pos = 0
        self._done = False
        self._lock = threading.Lock()

    def set_params(
        self,
        *,
        freq_left: Optional[float] = None,
        freq_right: Optional[float] = None,
        amplitude: Optional[float] = None,
    ) -> None:
        with self._lock:
            if freq_left is not None:
                self.freq_left = float(np.clip(freq_left, MIN_CARRIER_HZ, MAX_CARRIER_HZ))
            if freq_right is not None:
                self.freq_right = float(np.clip(freq_right, MIN_CARRIER_HZ, MAX_CARRIER_HZ))
            if amplitude is not None:
                self.amplitude = float(np.clip(amplitude, 0.02, 0.50))

    def request_fade_out(self) -> None:
        with self._lock:
            if not self._stopping:
                self._stopping = True
                self._stop_pos = 0

    @property
    def is_finished(self) -> bool:
        with self._lock:
            return self._done

    def render(self, frames: int, channels: int = 2) -> np.ndarray:
        """Render the next `frames` samples of stereo (or mono sum) ultrasonic carriers."""
        out = np.zeros((frames, max(1, int(channels))), dtype=np.float32)
        with self._lock:
            if self._done or frames <= 0:
                return out
            sr = float(self.sample_rate)
            idx = np.arange(frames, dtype=np.float64)
            ph_l = self._phase_l + 2.0 * math.pi * self.freq_left * idx / sr
            ph_r = self._phase_r + 2.0 * math.pi * self.freq_right * idx / sr
            self._phase_l = float((self._phase_l + 2.0 * math.pi * self.freq_left * frames / sr) % (2.0 * math.pi))
            self._phase_r = float((self._phase_r + 2.0 * math.pi * self.freq_right * frames / sr) % (2.0 * math.pi))

            env = np.ones(frames, dtype=np.float64)
            if self._env_pos < self._ramp_samples:
                rem = min(frames, self._ramp_samples - self._env_pos)
                ramp_idx = np.arange(self._env_pos, self._env_pos + rem, dtype=np.float64)
                env[:rem] = 0.5 * (1.0 - np.cos(math.pi * ramp_idx / float(self._ramp_samples)))
                self._env_pos += rem

            if self._stopping:
                rem = self._ramp_samples - self._stop_pos
                if rem <= 0:
                    env.fill(0.0)
                    self._done = True
                else:
                    n_fade = min(frames, rem)
                    stop_idx = np.arange(self._stop_pos, self._stop_pos + n_fade, dtype=np.float64)
                    env[:n_fade] *= 0.5 * (1.0 + np.cos(math.pi * stop_idx / float(self._ramp_samples)))
                    if n_fade < frames:
                        env[n_fade:] = 0.0
                        self._done = True
                    self._stop_pos += n_fade
                    if self._stop_pos >= self._ramp_samples:
                        self._done = True

            amp = self.amplitude
            sig_l = (amp * env * np.sin(ph_l)).astype(np.float32)
            sig_r = (amp * env * np.sin(ph_r)).astype(np.float32)

        if out.shape[1] >= 2:
            out[:, 0] = sig_l
            out[:, 1] = sig_r
        else:
            out[:, 0] = 0.5 * (sig_l + sig_r)
        return out


@dataclass
class _ChannelReading:
    carrier_snr_db: float = 0.0
    carrier_mag: float = 0.0
    up_score: float = 0.0
    down_score: float = 0.0
    activity: float = 0.0
    signed: float = 0.0
    broadband_ratio: float = 0.0


class DualFreqDopplerDetector:
    """Pure-NumPy real-time dual-frequency ultrasonic Doppler gesture detector.

    Tracks sidebands around `freq_left` and `freq_right` simultaneously:
    - Upper sideband (+35..+220 Hz) indicates motion approaching the speaker.
    - Lower sideband (-220..-35 Hz) indicates motion receding from the speaker.
    - Temporal offset between Left and Right bursts distinguishes swipe direction.
    - Simultaneous bursts with clear polarity distinguish push vs pull.
    """

    def __init__(
        self,
        sample_rate: int = DOPPLER_SAMPLE_RATE,
        freq_left: float = DEFAULT_FREQ_LEFT,
        freq_right: float = DEFAULT_FREQ_RIGHT,
        sensitivity: float = 1.0,
        cooldown_ms: int = 900,
        warmup_s: float = 0.45,
        enabled_gestures: Optional[Sequence[str]] = None,
    ) -> None:
        self.sample_rate = int(sample_rate)
        self.fft_size = DOPPLER_FFT_SIZE
        self.hop_size = DOPPLER_HOP_SIZE
        self.hop_s = self.hop_size / float(self.sample_rate)
        self._window = np.hanning(self.fft_size).astype(np.float64)
        self._freqs = np.fft.rfftfreq(self.fft_size, d=1.0 / float(self.sample_rate))

        self.freq_left = float(freq_left)
        self.freq_right = float(freq_right)
        self.sensitivity = float(np.clip(sensitivity, 0.5, 1.8))
        self.cooldown_s = max(0.3, float(cooldown_ms) / 1000.0)
        self.warmup_s = max(0.0, float(warmup_s))
        self.enabled_gestures = set(enabled_gestures) if enabled_gestures is not None else set(DOPPLER_GESTURE_IDS)

        self._ring = np.zeros(self.fft_size, dtype=np.float32)
        self._pending_samples = np.zeros(0, dtype=np.float32)
        self._sim_time = 0.0
        self._start_time = 0.0
        self._frames_seen = 0

        # Adaptive sideband baselines (relative to carrier amplitude)
        self._base_l_up = 0.008
        self._base_l_dn = 0.008
        self._base_r_up = 0.008
        self._base_r_dn = 0.008
        self._base_initialized = False

        # Smoothed telemetry metrics
        self._last_left = _ChannelReading()
        self._last_right = _ChannelReading()
        self._smooth_l_up = 0.0
        self._smooth_l_dn = 0.0
        self._smooth_r_up = 0.0
        self._smooth_r_dn = 0.0

        # Burst & gesture state machine
        self._cooldown_until = 0.0
        self._left_burst_onset: Optional[float] = None
        self._right_burst_onset: Optional[float] = None
        self._left_burst_peak_t: float = 0.0
        self._right_burst_peak_t: float = 0.0
        self._left_burst_peak: float = 0.0
        self._right_burst_peak: float = 0.0
        self._left_up_acc: float = 0.0
        self._left_dn_acc: float = 0.0
        self._right_up_acc: float = 0.0
        self._right_dn_acc: float = 0.0
        self._burst_start_t: Optional[float] = None
        self._last_active_t: float = 0.0

        self._update_bin_masks()

    def _update_bin_masks(self) -> None:
        freqs = self._freqs
        self._masks: Dict[str, Dict[str, np.ndarray]] = {}
        for name, fc in (("left", self.freq_left), ("right", self.freq_right)):
            self._masks[name] = {
                "carrier": (freqs >= fc - 32.0) & (freqs <= fc + 32.0),
                # Guard band +-38 Hz skips Hann main lobe of the pure carrier tone
                "up": (freqs >= fc + 42.0) & (freqs <= fc + 230.0),
                "down": (freqs >= fc - 230.0) & (freqs <= fc - 42.0),
                "noise": ((freqs >= fc - 420.0) & (freqs <= fc - 260.0))
                | ((freqs >= fc + 260.0) & (freqs <= fc + 420.0)),
            }
        # Out-of-band broadband transient monitor (e.g. claps/desk hits leak across 15.5-16.8 kHz)
        self._oob_mask = (freqs >= 15200.0) & (freqs <= 16600.0)

    def update_params(
        self,
        *,
        freq_left: Optional[float] = None,
        freq_right: Optional[float] = None,
        sensitivity: Optional[float] = None,
        cooldown_ms: Optional[int] = None,
        enabled_gestures: Optional[Sequence[str]] = None,
    ) -> None:
        freq_changed = False
        if freq_left is not None and abs(float(freq_left) - self.freq_left) > 1.0:
            self.freq_left = float(np.clip(freq_left, MIN_CARRIER_HZ, MAX_CARRIER_HZ))
            freq_changed = True
        if freq_right is not None and abs(float(freq_right) - self.freq_right) > 1.0:
            self.freq_right = float(np.clip(freq_right, MIN_CARRIER_HZ, MAX_CARRIER_HZ))
            freq_changed = True
        if sensitivity is not None:
            self.sensitivity = float(np.clip(sensitivity, 0.5, 1.8))
        if cooldown_ms is not None:
            self.cooldown_s = max(0.3, float(cooldown_ms) / 1000.0)
        if enabled_gestures is not None:
            self.enabled_gestures = set(enabled_gestures)
        if freq_changed:
            self._update_bin_masks()
            self.reset()

    def reset(self) -> None:
        self._ring.fill(0.0)
        self._pending_samples = np.zeros(0, dtype=np.float32)
        self._sim_time = 0.0
        self._start_time = 0.0
        self._frames_seen = 0
        self._base_l_up = 0.008
        self._base_l_dn = 0.008
        self._base_r_up = 0.008
        self._base_r_dn = 0.008
        self._base_initialized = False
        self._last_left = _ChannelReading()
        self._last_right = _ChannelReading()
        self._smooth_l_up = 0.0
        self._smooth_l_dn = 0.0
        self._smooth_r_up = 0.0
        self._smooth_r_dn = 0.0
        self._cooldown_until = 0.0
        self._clear_burst()

    def _clear_burst(self) -> None:
        self._left_burst_onset = None
        self._right_burst_onset = None
        self._left_burst_peak_t = 0.0
        self._right_burst_peak_t = 0.0
        self._left_burst_peak = 0.0
        self._right_burst_peak = 0.0
        self._left_up_acc = 0.0
        self._left_dn_acc = 0.0
        self._right_up_acc = 0.0
        self._right_dn_acc = 0.0
        self._burst_start_t = None
        self._last_active_t = 0.0

    def _analyze_channel(
        self,
        mag: np.ndarray,
        ch_name: str,
        oob_level: float,
        base_up: float,
        base_dn: float,
    ) -> Tuple[_ChannelReading, float, float]:
        m = self._masks[ch_name]
        c_slice = mag[m["carrier"]]
        u_slice = mag[m["up"]]
        d_slice = mag[m["down"]]
        n_slice = mag[m["noise"]]

        carrier_mag = float(np.max(c_slice)) if c_slice.size else 0.0
        noise_med = float(np.median(n_slice)) if n_slice.size else 1e-12
        noise_med = max(noise_med, 1e-12)
        snr_db = 20.0 * math.log10(max(carrier_mag, 1e-12) / noise_med)

        # Require a detectable ultrasonic carrier (SNR >= 12 dB) before extracting Doppler
        if carrier_mag < 1e-6 or snr_db < 12.0:
            return _ChannelReading(carrier_snr_db=snr_db, carrier_mag=carrier_mag), base_up, base_dn

        # Use top-3 mean magnitude in each sideband for robustness against narrow velocity peaks
        up_top = float(np.mean(np.sort(u_slice)[-3:])) if u_slice.size >= 3 else float(np.max(u_slice))
        dn_top = float(np.mean(np.sort(d_slice)[-3:])) if d_slice.size >= 3 else float(np.max(d_slice))
        up_ratio = up_top / (carrier_mag + 1e-12)
        dn_ratio = dn_top / (carrier_mag + 1e-12)

        # Broadband transient rejection: a clap/speech spike lifts OOB band equally with sidebands
        broadband_ratio = oob_level / (max(up_top, dn_top) + 1e-12)

        # Update adaptive baseline when clearly quiet (or during initial warmup)
        in_warmup = (self._sim_time - self._start_time) < self.warmup_s
        if in_warmup or not self._base_initialized:
            alpha = 0.25 if self._frames_seen > 1 else 1.0
            base_up = (1.0 - alpha) * base_up + alpha * up_ratio
            base_dn = (1.0 - alpha) * base_dn + alpha * dn_ratio
        else:
            if up_ratio < max(base_up * 2.2, 0.015):
                base_up = 0.96 * base_up + 0.04 * up_ratio
            if dn_ratio < max(base_dn * 2.2, 0.015):
                base_dn = 0.96 * base_dn + 0.04 * dn_ratio

        # Sensitivity scales the required sideband excess above baseline
        # At sensitivity=1.0, excess threshold is ~0.018 relative to carrier (or 2.4x noise floor)
        floor_up = max(base_up * 2.35, 0.008)
        floor_dn = max(base_dn * 2.35, 0.008)
        norm_span = 0.045 / self.sensitivity

        raw_up = max(0.0, up_ratio - floor_up) / norm_span
        raw_dn = max(0.0, dn_ratio - floor_dn) / norm_span

        # Suppress broadband impulses (e.g. hand clap / loud speech harmonics reaching 16 kHz)
        if broadband_ratio > 0.65:
            damp = max(0.0, 1.0 - (broadband_ratio - 0.65) * 2.2)
            raw_up *= damp
            raw_dn *= damp

        up_score = float(min(2.5, raw_up))
        dn_score = float(min(2.5, raw_dn))
        activity = max(up_score, dn_score)
        signed = up_score - dn_score

        return (
            _ChannelReading(
                carrier_snr_db=snr_db,
                carrier_mag=carrier_mag,
                up_score=up_score,
                down_score=dn_score,
                activity=activity,
                signed=signed,
                broadband_ratio=broadband_ratio,
            ),
            base_up,
            base_dn,
        )

    def _emit_if_enabled(
        self,
        gesture: str,
        now: float,
        confidence: float,
        lag_ms: Optional[float] = None,
    ) -> Optional[DopplerGestureEvent]:
        self._cooldown_until = now + self.cooldown_s
        self._clear_burst()
        if gesture not in self.enabled_gestures:
            return None
        return DopplerGestureEvent(
            gesture=gesture,
            timestamp=now,
            confidence=min(1.0, max(0.1, float(confidence))),
            left_up=min(1.0, self._last_left.up_score),
            left_down=min(1.0, self._last_left.down_score),
            right_up=min(1.0, self._last_right.up_score),
            right_down=min(1.0, self._last_right.down_score),
            left_snr_db=self._last_left.carrier_snr_db,
            right_snr_db=self._last_right.carrier_snr_db,
            lag_ms=lag_ms,
        )

    def _step_frame(self, now: float) -> Optional[DopplerGestureEvent]:
        self._frames_seen += 1
        mag = np.abs(np.fft.rfft(self._ring.astype(np.float64) * self._window))
        oob_slice = mag[self._oob_mask]
        oob_level = float(np.percentile(oob_slice, 90)) if oob_slice.size else 0.0

        left, self._base_l_up, self._base_l_dn = self._analyze_channel(
            mag, "left", oob_level, self._base_l_up, self._base_l_dn
        )
        right, self._base_r_up, self._base_r_dn = self._analyze_channel(
            mag, "right", oob_level, self._base_r_up, self._base_r_dn
        )
        self._last_left = left
        self._last_right = right

        self._smooth_l_up = 0.55 * self._smooth_l_up + 0.45 * min(1.0, left.up_score)
        self._smooth_l_dn = 0.55 * self._smooth_l_dn + 0.45 * min(1.0, left.down_score)
        self._smooth_r_up = 0.55 * self._smooth_r_up + 0.45 * min(1.0, right.up_score)
        self._smooth_r_dn = 0.55 * self._smooth_r_dn + 0.45 * min(1.0, right.down_score)

        if (now - self._start_time) < self.warmup_s:
            return None
        self._base_initialized = True

        if now < self._cooldown_until:
            self._clear_burst()
            return None

        # Activation threshold in normalized score space (already sensitivity-scaled)
        act_thresh = 0.32
        l_hot = left.activity >= act_thresh
        r_hot = right.activity >= act_thresh

        if l_hot or r_hot:
            if self._burst_start_t is None:
                self._burst_start_t = now
            self._last_active_t = now

            if l_hot:
                if self._left_burst_onset is None:
                    self._left_burst_onset = now
                if left.activity > self._left_burst_peak:
                    self._left_burst_peak = left.activity
                    self._left_burst_peak_t = now
                self._left_up_acc += left.up_score
                self._left_dn_acc += left.down_score

            if r_hot:
                if self._right_burst_onset is None:
                    self._right_burst_onset = now
                if right.activity > self._right_burst_peak:
                    self._right_burst_peak = right.activity
                    self._right_burst_peak_t = now
                self._right_up_acc += right.up_score
                self._right_dn_acc += right.down_score

        if self._burst_start_t is None:
            return None

        elapsed = now - self._burst_start_t
        quiet_for = now - self._last_active_t

        # Stereo swipe detection: both channels fired with a clear temporal lag (35..520 ms)
        if self._left_burst_onset is not None and self._right_burst_onset is not None:
            onset_lag = self._right_burst_onset - self._left_burst_onset
            peak_lag = self._right_burst_peak_t - self._left_burst_peak_t
            # Require onset lag and peak lag to agree in direction (or onset lag strongly decisive)
            if abs(onset_lag) >= 0.038 and abs(onset_lag) <= 0.52:
                if onset_lag > 0 and peak_lag >= 0.020:
                    conf = min(1.0, 0.55 + 0.25 * min(self._left_burst_peak, self._right_burst_peak))
                    return self._emit_if_enabled(GESTURE_SWIPE_RIGHT, now, conf, lag_ms=onset_lag * 1000.0)
                if onset_lag < 0 and peak_lag <= -0.020:
                    conf = min(1.0, 0.55 + 0.25 * min(self._left_burst_peak, self._right_burst_peak))
                    return self._emit_if_enabled(GESTURE_SWIPE_LEFT, now, conf, lag_ms=onset_lag * 1000.0)

            # Nearly simultaneous burst on both channels -> decide Push vs Pull once leading edge matures
            if abs(onset_lag) < 0.038 and (elapsed >= 0.11 or quiet_for >= 0.065):
                tot_up = self._left_up_acc + self._right_up_acc
                tot_dn = self._left_dn_acc + self._right_dn_acc
                peak_e = max(self._left_burst_peak, self._right_burst_peak)
                if tot_up > tot_dn * 1.25 and peak_e >= 0.40:
                    conf = min(1.0, 0.5 + 0.3 * peak_e)
                    return self._emit_if_enabled(GESTURE_PUSH, now, conf, lag_ms=onset_lag * 1000.0)
                if tot_dn > tot_up * 1.25 and peak_e >= 0.40:
                    conf = min(1.0, 0.5 + 0.3 * peak_e)
                    return self._emit_if_enabled(GESTURE_PULL, now, conf, lag_ms=onset_lag * 1000.0)
                if elapsed >= 0.30 or quiet_for >= 0.12:
                    self._clear_burst()
            return None

        # Single-channel burst so far: wait up to 0.46 s for the second channel to arrive (swipe),
        # or if only one carrier has valid SNR (mono speaker), fall back to Push/Pull after 0.16 s.
        stereo_available = (left.carrier_snr_db >= 14.0) and (right.carrier_snr_db >= 14.0)
        wait_limit = 0.44 if stereo_available else 0.16
        if elapsed >= wait_limit or (not stereo_available and quiet_for >= 0.07):
            tot_up = self._left_up_acc + self._right_up_acc
            tot_dn = self._left_dn_acc + self._right_dn_acc
            peak_e = max(self._left_burst_peak, self._right_burst_peak)
            if peak_e >= 0.48 and max(tot_up, tot_dn) >= 1.1:
                if tot_up > tot_dn * 1.35:
                    return self._emit_if_enabled(GESTURE_PUSH, now, min(1.0, 0.45 + 0.25 * peak_e))
                if tot_dn > tot_up * 1.35:
                    return self._emit_if_enabled(GESTURE_PULL, now, min(1.0, 0.45 + 0.25 * peak_e))
            self._clear_burst()

        return None

    def process_pcm_48k(self, pcm: np.ndarray, now: Optional[float] = None) -> List[DopplerGestureEvent]:
        """Feed mono 48 kHz audio samples and return any detected Doppler gesture events."""
        samples = _normalize_audio_f32(pcm)
        if samples.size == 0:
            return []
        if self._pending_samples.size > 0:
            buf = np.concatenate((self._pending_samples, samples))
        else:
            buf = samples

        events: List[DopplerGestureEvent] = []
        offset = 0
        total = buf.size
        while offset + self.hop_size <= total:
            hop = buf[offset : offset + self.hop_size]
            offset += self.hop_size
            self._ring[:-self.hop_size] = self._ring[self.hop_size:]
            self._ring[-self.hop_size:] = hop
            self._sim_time += self.hop_s
            frame_t = self._sim_time if now is None else now
            ev = self._step_frame(self._sim_time)
            if ev is not None:
                ev.timestamp = frame_t
                events.append(ev)

        self._pending_samples = buf[offset:].copy() if offset < total else np.zeros(0, dtype=np.float32)
        return events

    def get_live_metrics(self) -> Dict[str, Any]:
        calibrating = (self._sim_time - self._start_time) < self.warmup_s
        stereo_ok = (self._last_left.carrier_snr_db >= 14.0) and (self._last_right.carrier_snr_db >= 14.0)
        return {
            "freq_left": round(self.freq_left, 1),
            "freq_right": round(self.freq_right, 1),
            "left_snr_db": round(self._last_left.carrier_snr_db, 1),
            "right_snr_db": round(self._last_right.carrier_snr_db, 1),
            "left_up": round(self._smooth_l_up, 3),
            "left_down": round(self._smooth_l_dn, 3),
            "right_up": round(self._smooth_r_up, 3),
            "right_down": round(self._smooth_r_dn, 3),
            "calibrating": calibrating,
            "stereo_ok": stereo_ok,
        }


class DopplerRadarEngine:
    """Thread-safe runtime engine dispatching ultrasonic Doppler gestures to Misay actions."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        input_injector: Any = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_telemetry: Optional[Callable[[Dict[str, Any]], None]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.input_injector = input_injector
        self.on_event = on_event
        self.on_telemetry = on_telemetry
        self.logger = logger or logging.getLogger("misay.doppler")
        self._lock = threading.Lock()
        self._config: Dict[str, Any] = self._normalize_config(config)
        self._detector = DualFreqDopplerDetector(
            freq_left=self._config["freq_left"],
            freq_right=self._config["freq_right"],
            sensitivity=self._config["sensitivity"],
            cooldown_ms=self._config["cooldown_ms"],
        )
        self._active = False
        self._dry_run = True
        self._last_telemetry_wall = 0.0
        self._history: Deque[Dict[str, Any]] = collections.deque(maxlen=20)
        self._last_sweep: Optional[Dict[str, Any]] = None
        self._action_queue: "queue.Queue[Optional[Tuple[str, List[str]]]]" = queue.Queue(maxsize=16)
        self._stop_evt = threading.Event()
        self._worker = threading.Thread(target=self._action_loop, name="misay-doppler-act", daemon=True)
        self._worker.start()

    @staticmethod
    def _normalize_config(raw: Optional[Dict[str, Any]]) -> Dict[str, Any]:
        default_actions = {
            GESTURE_SWIPE_LEFT: ["prev_track"],
            GESTURE_SWIPE_RIGHT: ["next_track"],
            GESTURE_PUSH: ["play_pause"],
            GESTURE_PULL: ["vol_mute"],
        }
        cfg: Dict[str, Any] = {
            "enabled": False,
            "freq_left": DEFAULT_FREQ_LEFT,
            "freq_right": DEFAULT_FREQ_RIGHT,
            "amplitude": DEFAULT_AMPLITUDE,
            "sensitivity": 1.0,
            "cooldown_ms": 900,
            "actions": {k: list(v) for k, v in default_actions.items()},
        }
        if isinstance(raw, dict):
            if "enabled" in raw:
                cfg["enabled"] = bool(raw["enabled"])
            if "freq_left" in raw:
                cfg["freq_left"] = float(np.clip(float(raw["freq_left"]), MIN_CARRIER_HZ, MAX_CARRIER_HZ))
            if "freq_right" in raw:
                cfg["freq_right"] = float(np.clip(float(raw["freq_right"]), MIN_CARRIER_HZ, MAX_CARRIER_HZ))
            if "amplitude" in raw:
                cfg["amplitude"] = float(np.clip(float(raw["amplitude"]), 0.05, 0.45))
            if "sensitivity" in raw:
                cfg["sensitivity"] = float(np.clip(float(raw["sensitivity"]), 0.5, 1.8))
            if "cooldown_ms" in raw:
                cfg["cooldown_ms"] = int(max(300, min(5000, int(raw["cooldown_ms"]))))
            acts = raw.get("actions")
            if isinstance(acts, dict):
                for gid in DOPPLER_GESTURE_IDS:
                    if gid in acts and isinstance(acts[gid], list):
                        cfg["actions"][gid] = [str(k).strip().lower() for k in acts[gid] if str(k).strip()]
        return cfg

    def configure(self, config: Optional[Dict[str, Any]]) -> None:
        with self._lock:
            self._config = self._normalize_config(config)
            self._detector.update_params(
                freq_left=self._config["freq_left"],
                freq_right=self._config["freq_right"],
                sensitivity=self._config["sensitivity"],
                cooldown_ms=self._config["cooldown_ms"],
            )

    def get_config(self) -> Dict[str, Any]:
        with self._lock:
            return {
                **self._config,
                "actions": {k: list(v) for k, v in self._config["actions"].items()},
            }

    def set_runtime_state(self, active: bool, dry_run: bool = True) -> None:
        with self._lock:
            self._active = bool(active)
            self._dry_run = bool(dry_run)
            self._detector.reset()

    def set_last_sweep(self, sweep_result: Dict[str, Any]) -> None:
        with self._lock:
            self._last_sweep = dict(sweep_result)

    def get_state_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "active": self._active,
                "dry_run": self._dry_run,
                "metrics": self._detector.get_live_metrics(),
                "history": list(self._history),
                "last_sweep": self._last_sweep,
            }

    def _enqueue_action(self, gesture: str, keys: List[str]) -> None:
        if not keys or self.input_injector is None:
            return
        try:
            self._action_queue.put_nowait((gesture, list(keys)))
        except queue.Full:
            self.logger.warning("Doppler action queue full; dropping %s", gesture)

    def _emit_event(self, ev_dict: Dict[str, Any], dispatch_action: bool) -> None:
        if dispatch_action:
            keys = list(ev_dict.get("keys") or [])
            if keys:
                self._enqueue_action(str(ev_dict["gesture"]), keys)
        cb = self.on_event
        if cb is not None:
            try:
                cb(ev_dict)
            except Exception:
                pass

    def feed_pcm_48k(self, pcm: np.ndarray) -> List[Dict[str, Any]]:
        now = time.monotonic()
        emitted: List[Tuple[Dict[str, Any], bool]] = []
        telemetry_payload: Optional[Dict[str, Any]] = None

        with self._lock:
            if not self._active:
                return []
            dry_run = self._dry_run
            events = self._detector.process_pcm_48k(pcm, now=now)
            actions = self._config["actions"]
            for ev in events:
                ev_dict = ev.to_dict()
                keys = list(actions.get(ev.gesture) or [])
                ev_dict["keys"] = keys
                ev_dict["dry_run"] = dry_run
                self._history.appendleft(ev_dict)
                emitted.append((ev_dict, not dry_run and bool(keys)))

            if self.on_telemetry is not None and (now - self._last_telemetry_wall) >= 0.065:
                self._last_telemetry_wall = now
                metrics = self._detector.get_live_metrics()
                metrics["active"] = self._active
                metrics["dry_run"] = self._dry_run
                telemetry_payload = metrics

        for ev_dict, dispatch_action in emitted:
            self.logger.info(
                "DOPPLER_GESTURE %s conf=%.2f lag=%s L_snr=%.1fdB R_snr=%.1fdB dry_run=%s",
                ev_dict["gesture"],
                ev_dict["confidence"],
                f"{ev_dict['lag_ms']:.0f}ms" if ev_dict.get("lag_ms") is not None else "-",
                ev_dict["left_snr_db"],
                ev_dict["right_snr_db"],
                ev_dict["dry_run"],
            )
            self._emit_event(ev_dict, dispatch_action=dispatch_action)

        if telemetry_payload is not None and self.on_telemetry is not None:
            try:
                self.on_telemetry(telemetry_payload)
            except Exception:
                pass

        return [item[0] for item in emitted]

    def simulate_gesture(self, gesture: str, dry_run: bool = False) -> Dict[str, Any]:
        if gesture not in DOPPLER_GESTURE_IDS:
            raise ValueError(f"Unknown doppler gesture: {gesture!r}")
        now = time.monotonic()
        with self._lock:
            keys = list((self._config.get("actions") or {}).get(gesture) or [])
            lag_ms = 140.0 if gesture == GESTURE_SWIPE_RIGHT else (-140.0 if gesture == GESTURE_SWIPE_LEFT else 8.0)
            ev = DopplerGestureEvent(
                gesture=gesture,
                timestamp=now,
                confidence=1.0,
                left_up=0.88 if gesture in (GESTURE_PUSH, GESTURE_SWIPE_RIGHT) else 0.12,
                left_down=0.86 if gesture == GESTURE_PULL else 0.10,
                right_up=0.88 if gesture in (GESTURE_PUSH, GESTURE_SWIPE_LEFT) else 0.12,
                right_down=0.86 if gesture == GESTURE_PULL else 0.10,
                left_snr_db=42.0,
                right_snr_db=41.5,
                lag_ms=lag_ms,
                simulated=True,
                source="simulate",
            )
            ev_dict = ev.to_dict()
            ev_dict["keys"] = keys
            ev_dict["dry_run"] = bool(dry_run)
            self._history.appendleft(ev_dict)
        self._emit_event(ev_dict, dispatch_action=(not dry_run and bool(keys)))
        return ev_dict

    def _action_loop(self) -> None:
        while not self._stop_evt.is_set():
            try:
                item = self._action_queue.get(timeout=0.25)
            except queue.Empty:
                continue
            if item is None:
                self._action_queue.task_done()
                break
            gesture, keys = item
            try:
                if hasattr(self.input_injector, "trigger_once"):
                    self.input_injector.trigger_once(keys, source_token=f"doppler:{gesture}")
                elif hasattr(self.input_injector, "tap_combo"):
                    self.input_injector.tap_combo(keys, hold_ms=25)
            except Exception as exc:
                self.logger.warning("Doppler action failed (%s -> %s): %r", gesture, keys, exc)
            finally:
                self._action_queue.task_done()

    def stop(self) -> None:
        self._stop_evt.set()
        try:
            self._action_queue.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=1.5)


def _open_stream_with_timeout(factory: Callable[[], Any], timeout_s: float, label: str) -> Any:
    """Open a PortAudio stream on a helper thread so TCC stalls never hang the caller forever."""
    result: Dict[str, Any] = {}
    done = threading.Event()

    def _run() -> None:
        try:
            st = factory()
            st.start()
            result["stream"] = st
        except Exception as exc:
            result["error"] = exc
        finally:
            done.set()

    t = threading.Thread(target=_run, name=f"misay-open-{label}", daemon=True)
    t.start()
    if not done.wait(timeout=timeout_s):
        hint = ""
        if sys.platform == "darwin" and label == "input":
            hint = "（请检查 macOS「系统设置 → 隐私与安全性 → 麦克风」是否已允许当前终端或 Misay）"
        raise TimeoutError(f"打开{label}音频流超时（>{timeout_s:.1f}s）{hint}")
    if "error" in result:
        raise result["error"]
    return result["stream"]


class DopplerRadarRunner:
    """Manages stereo ultrasonic OutputStream + mono 48 kHz InputStream for live radar sensing."""

    def __init__(
        self,
        engine: DopplerRadarEngine,
        logger: Optional[logging.Logger] = None,
        on_stopped: Optional[Callable[[], None]] = None,
    ) -> None:
        self.engine = engine
        self.logger = logger or logging.getLogger("misay.doppler.runner")
        self.on_stopped = on_stopped
        self._lock = threading.Lock()
        self._in_stream = None
        self._out_stream = None
        self._tone_gen: Optional[DualFreqToneGenerator] = None
        self._timer: Optional[threading.Timer] = None
        self._active = False
        self._output_channels = 2
        self._in_device_name = ""
        self._out_device_name = ""

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def sync_tone_params(self) -> None:
        cfg = self.engine.get_config()
        with self._lock:
            gen = self._tone_gen
        if gen is not None:
            gen.set_params(
                freq_left=cfg["freq_left"],
                freq_right=cfg["freq_right"],
                amplitude=cfg["amplitude"],
            )

    def _preflight_mic_permission(self) -> None:
        perm = check_macos_microphone_permission()
        if perm in ("denied", "restricted"):
            raise RuntimeError(
                "macOS 未授予麦克风权限。请前往「系统设置 → 隐私与安全性 → 麦克风」勾选当前应用/终端后重试。"
            )

    def start(self, dry_run: bool = True, max_duration_s: float = 120.0) -> Dict[str, Any]:
        import sounddevice as sd

        self._preflight_mic_permission()
        self.stop()

        cfg = self.engine.get_config()
        in_idx, out_idx, in_name, out_name = _select_safe_audio_devices(sd)
        if in_idx is None:
            raise RuntimeError("未检测到可用麦克风输入设备")
        if out_idx is None:
            raise RuntimeError("未检测到可用扬声器输出设备")

        out_info = sd.query_devices(out_idx)
        out_channels = 2 if int(out_info.get("max_output_channels", 1)) >= 2 else 1

        tone_gen = DualFreqToneGenerator(
            sample_rate=DOPPLER_SAMPLE_RATE,
            freq_left=cfg["freq_left"],
            freq_right=cfg["freq_right"],
            amplitude=cfg["amplitude"],
        )

        def _out_cb(outdata, frames, time_info, status):
            try:
                rendered = tone_gen.render(frames, channels=out_channels)
                outdata[:] = rendered
            except Exception:
                outdata.fill(0.0)

        def _in_cb(indata, frames, time_info, status):
            try:
                self.engine.feed_pcm_48k(indata[:, 0])
            except Exception:
                pass

        out_stream = None
        in_stream = None
        try:
            self.engine.set_runtime_state(True, dry_run=dry_run)
            out_stream = _open_stream_with_timeout(
                lambda: sd.OutputStream(
                    device=out_idx,
                    samplerate=DOPPLER_SAMPLE_RATE,
                    channels=out_channels,
                    dtype="float32",
                    blocksize=DOPPLER_HOP_SIZE,
                    callback=_out_cb,
                ),
                timeout_s=4.0,
                label="output",
            )
            in_stream = _open_stream_with_timeout(
                lambda: sd.InputStream(
                    device=in_idx,
                    samplerate=DOPPLER_SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=DOPPLER_HOP_SIZE,
                    callback=_in_cb,
                ),
                timeout_s=4.0,
                label="input",
            )
        except Exception:
            self.engine.set_runtime_state(False, dry_run=True)
            for st in (in_stream, out_stream):
                if st is not None:
                    try:
                        st.stop()
                        st.close()
                    except Exception:
                        pass
            raise

        with self._lock:
            self._out_stream = out_stream
            self._in_stream = in_stream
            self._tone_gen = tone_gen
            self._output_channels = out_channels
            self._in_device_name = in_name
            self._out_device_name = out_name
            self._active = True
            if max_duration_s > 0:
                timer = threading.Timer(max_duration_s, self._on_timeout)
                timer.daemon = True
                self._timer = timer
                timer.start()

        self.logger.info(
            "DopplerRadarRunner started (in=%s out=%s ch=%d L=%.0fHz R=%.0fHz dry_run=%s)",
            in_name,
            out_name,
            out_channels,
            cfg["freq_left"],
            cfg["freq_right"],
            dry_run,
        )
        return {
            "active": True,
            "dry_run": bool(dry_run),
            "sample_rate": DOPPLER_SAMPLE_RATE,
            "output_channels": out_channels,
            "input_device": in_name,
            "output_device": out_name,
            "freq_left": cfg["freq_left"],
            "freq_right": cfg["freq_right"],
            "max_duration_s": max_duration_s,
        }

    def run_sweep(
        self,
        freqs: Sequence[float] = SWEEP_CANDIDATE_FREQS,
        amplitude: Optional[float] = None,
        tone_duration_s: float = 0.11,
    ) -> Dict[str, Any]:
        """Run a ~2.5s L/R ultrasonic frequency sweep and recommend the best carrier pair."""
        import sounddevice as sd

        self._preflight_mic_permission()
        was_active = self.is_active
        if was_active:
            self.stop()

        cfg = self.engine.get_config()
        amp = float(amplitude if amplitude is not None else cfg["amplitude"])
        in_idx, out_idx, in_name, out_name = _select_safe_audio_devices(sd)
        if in_idx is None or out_idx is None:
            raise RuntimeError("未检测到可用的扬声器或麦克风设备")

        out_info = sd.query_devices(out_idx)
        out_channels = 2 if int(out_info.get("max_output_channels", 1)) >= 2 else 1

        state = {"freq": float(freqs[0]), "ch": 0, "phase": 0.0, "muted": True}
        rec_lock = threading.Lock()
        rec_chunks: List[np.ndarray] = []

        def _out_cb(outdata, frames, time_info, status):
            outdata.fill(0.0)
            if state["muted"]:
                return
            t = (np.arange(frames, dtype=np.float64) + state["phase"]) / float(DOPPLER_SAMPLE_RATE)
            state["phase"] += frames
            sig = (amp * np.sin(2.0 * math.pi * state["freq"] * t)).astype(np.float32)
            ch = min(state["ch"], outdata.shape[1] - 1)
            outdata[:, ch] = sig

        def _in_cb(indata, frames, time_info, status):
            with rec_lock:
                rec_chunks.append(indata[:, 0].copy())

        out_stream = None
        in_stream = None
        left_snr: Dict[float, float] = {}
        right_snr: Dict[float, float] = {}
        try:
            out_stream = _open_stream_with_timeout(
                lambda: sd.OutputStream(
                    device=out_idx,
                    samplerate=DOPPLER_SAMPLE_RATE,
                    channels=out_channels,
                    dtype="float32",
                    blocksize=1024,
                    callback=_out_cb,
                ),
                timeout_s=4.0,
                label="output",
            )
            in_stream = _open_stream_with_timeout(
                lambda: sd.InputStream(
                    device=in_idx,
                    samplerate=DOPPLER_SAMPLE_RATE,
                    channels=1,
                    dtype="float32",
                    blocksize=1024,
                    callback=_in_cb,
                ),
                timeout_s=4.0,
                label="input",
            )

            channels_to_scan = [(0, left_snr)]
            if out_channels >= 2:
                channels_to_scan.append((1, right_snr))

            for ch_idx, bucket in channels_to_scan:
                state["ch"] = ch_idx
                for f in freqs:
                    state["freq"] = float(f)
                    state["muted"] = False
                    time.sleep(0.035)
                    with rec_lock:
                        rec_chunks.clear()
                    time.sleep(tone_duration_s)
                    with rec_lock:
                        chunks = list(rec_chunks)
                    state["muted"] = True
                    if not chunks:
                        bucket[float(f)] = 0.0
                        continue
                    x = np.concatenate(chunks)
                    if x.size < 1024:
                        bucket[float(f)] = 0.0
                        continue
                    x = x[-4096:] if x.size >= 4096 else x
                    win = np.hanning(x.size)
                    spec = np.abs(np.fft.rfft(x.astype(np.float64) * win, n=8192))
                    bins = np.fft.rfftfreq(8192, d=1.0 / float(DOPPLER_SAMPLE_RATE))
                    m_sig = (bins >= f - 40.0) & (bins <= f + 40.0)
                    m_noise = ((bins >= f - 380.0) & (bins <= f - 120.0)) | (
                        (bins >= f + 120.0) & (bins <= f + 380.0)
                    )
                    sig_p = float(np.max(spec[m_sig])) + 1e-12
                    noise_p = float(np.median(spec[m_noise])) + 1e-12
                    bucket[float(f)] = round(20.0 * math.log10(sig_p / noise_p), 1)
                    time.sleep(0.015)

            if not right_snr:
                right_snr = dict(left_snr)
        finally:
            state["muted"] = True
            for st in (in_stream, out_stream):
                if st is not None:
                    try:
                        st.stop()
                        st.close()
                    except Exception:
                        pass

        rec_l, rec_r, score_db = select_best_carrier_pair(left_snr, right_snr)
        result = {
            "ok": True,
            "sample_rate": DOPPLER_SAMPLE_RATE,
            "output_channels": out_channels,
            "input_device": in_name,
            "output_device": out_name,
            "left_snr_db": {str(int(k)): v for k, v in left_snr.items()},
            "right_snr_db": {str(int(k)): v for k, v in right_snr.items()},
            "recommended_freq_left": rec_l,
            "recommended_freq_right": rec_r,
            "score_db": score_db,
            "stereo_ready": bool(
                out_channels >= 2
                and left_snr.get(rec_l, 0.0) >= 15.0
                and right_snr.get(rec_r, 0.0) >= 15.0
            ),
            "timestamp": time.time(),
        }
        self.engine.set_last_sweep(result)
        return result

    def _on_timeout(self) -> None:
        self.logger.info("DopplerRadarRunner reached auto-stop timeout")
        self.stop()
        if self.on_stopped is not None:
            try:
                self.on_stopped()
            except Exception:
                pass

    def stop(self) -> None:
        with self._lock:
            timer = self._timer
            self._timer = None
            in_stream = self._in_stream
            self._in_stream = None
            out_stream = self._out_stream
            self._out_stream = None
            tone_gen = self._tone_gen
            self._tone_gen = None
            was_active = self._active
            self._active = False
        if timer is not None:
            timer.cancel()
        if tone_gen is not None and out_stream is not None:
            tone_gen.request_fade_out()
            time.sleep(0.035)
        for st in (in_stream, out_stream):
            if st is not None:
                try:
                    st.stop()
                    st.close()
                except Exception:
                    pass
        if was_active:
            self.engine.set_runtime_state(False, dry_run=True)
            self.logger.info("DopplerRadarRunner stopped")
