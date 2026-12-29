"""Pure-NumPy 16 kHz acoustic gesture detector, runtime engine, and local-mic tester.

Reuses the Xiaomi 4S remote's 16 kHz MEMS silicon microphone (or a local mic in
playground/CLI mode) as a virtual tap and airflow sensor without requiring an IMU.
Supports four gestures: double-tap (轻敲两下), triple-tap (轻敲三下),
quad-tap (轻敲四下), and blow (吹一口气).
"""

from __future__ import annotations

import collections
import logging
import math
import queue
import threading
import time
from dataclasses import asdict, dataclass
from typing import Any, Callable, Deque, Dict, List, Optional, Set

import numpy as np

SAMPLE_RATE = 16000
FRAME_LEN = 256  # 16 ms @ 16 kHz
HOP_LEN = 128    # 8 ms hop (125 Hz frame rate)
HOP_S = HOP_LEN / float(SAMPLE_RATE)

GESTURE_DOUBLE_TAP = "double_tap"
GESTURE_TRIPLE_TAP = "triple_tap"
GESTURE_QUAD_TAP = "quad_tap"
GESTURE_BLOW = "blow"
TAP_GESTURE_COUNTS: Dict[int, str] = {
    2: GESTURE_DOUBLE_TAP,
    3: GESTURE_TRIPLE_TAP,
    4: GESTURE_QUAD_TAP,
}
TAP_GESTURE_IDS = (GESTURE_DOUBLE_TAP, GESTURE_TRIPLE_TAP, GESTURE_QUAD_TAP)
GESTURE_IDS = (GESTURE_DOUBLE_TAP, GESTURE_TRIPLE_TAP, GESTURE_QUAD_TAP, GESTURE_BLOW)

ACOUSTIC_GESTURE_META: Dict[str, Dict[str, str]] = {
    GESTURE_DOUBLE_TAP: {
        "label": "轻敲两下",
        "short_label": "轻敲两下",
        "tag": "2敲",
        "desc": "指尖轻敲遥控器外壳两下",
        "tip": "适合绑定「聚焦/失焦」或「智能切窗」",
    },
    GESTURE_TRIPLE_TAP: {
        "label": "轻敲三下",
        "short_label": "轻敲三下",
        "tag": "3敲",
        "desc": "指尖连续轻敲遥控器外壳三下",
        "tip": "适合绑定「播放/暂停」或「智能切窗」",
    },
    GESTURE_QUAD_TAP: {
        "label": "轻敲四下",
        "short_label": "轻敲四下",
        "tag": "4敲",
        "desc": "指尖连续轻敲遥控器外壳四下",
        "tip": "适合绑定「显示桌面」或「关闭显示器」",
    },
    GESTURE_BLOW: {
        "label": "吹一口气",
        "short_label": "吹气",
        "tag": "吹",
        "desc": "对着顶部小孔轻轻吹一口气",
        "tip": "适合绑定「关闭显示器」或「静音」",
    },
}


@dataclass
class AcousticGestureEvent:
    gesture: str
    timestamp: float
    confidence: float
    peak: float
    rms: float
    centroid_hz: float
    low_ratio: float
    high_ratio: float
    interval_ms: Optional[float] = None
    duration_ms: Optional[float] = None
    tap_count: Optional[int] = None
    simulated: bool = False
    source: str = "remote"

    def to_dict(self) -> Dict[str, Any]:
        meta = ACOUSTIC_GESTURE_META.get(self.gesture, {})
        d = asdict(self)
        d["label"] = meta.get("label", self.gesture)
        d["short_label"] = meta.get("short_label", self.gesture)
        d["confidence"] = round(float(self.confidence), 3)
        d["peak"] = round(float(self.peak), 4)
        d["rms"] = round(float(self.rms), 4)
        d["centroid_hz"] = round(float(self.centroid_hz), 1)
        d["low_ratio"] = round(float(self.low_ratio), 3)
        d["high_ratio"] = round(float(self.high_ratio), 3)
        if self.interval_ms is not None:
            d["interval_ms"] = round(float(self.interval_ms), 1)
        if self.duration_ms is not None:
            d["duration_ms"] = round(float(self.duration_ms), 1)
        return d


def _spectral_flatness(power: np.ndarray) -> float:
    """Wiener entropy (geometric mean / arithmetic mean) in [0, 1]."""
    if power.size == 0:
        return 0.0
    p = np.maximum(power.astype(np.float64), 1e-15)
    arith = float(np.mean(p))
    if arith <= 1e-14:
        return 0.0
    geom = math.exp(float(np.mean(np.log(p))))
    return max(0.0, min(1.0, geom / arith))


def _max_pitch_periodicity(frame: np.ndarray, min_lag: int = 40, max_lag: int = 180) -> float:
    """Peak overlap-normalized autocorrelation over 89..400 Hz pitch lags.

    Voiced vowels and pure hums stay near 0.95-1.0, whereas broadband turbulent
    airflow noise (blowing on the mic) averages roughly 0.5-0.6.
    """
    x = frame.astype(np.float64) - float(np.mean(frame))
    n = x.size
    if n <= max_lag:
        return 0.0
    n_fft = 1 << int(math.ceil(math.log2(2 * n - 1)))
    spec = np.fft.rfft(x, n=n_fft)
    ac = np.fft.irfft(spec.real * spec.real + spec.imag * spec.imag, n=n_fft)[: max_lag + 1]
    sq = x * x
    csum = np.empty(n + 1, dtype=np.float64)
    csum[0] = 0.0
    np.cumsum(sq, out=csum[1:])
    lags = np.arange(min_lag, max_lag + 1)
    e_left = csum[n - lags]
    e_right = csum[n] - csum[lags]
    denom = np.sqrt(e_left * e_right) + 1e-12
    return float(np.max(ac[lags] / denom))


def _normalize_pcm_16k(pcm: np.ndarray) -> np.ndarray:
    arr = np.asarray(pcm)
    if arr.size == 0:
        return np.zeros(0, dtype=np.float32)
    if arr.ndim > 1:
        arr = arr[:, 0] if arr.shape[1] <= 2 else arr.reshape(-1)
    if np.issubdtype(arr.dtype, np.integer):
        return np.clip(arr.astype(np.float32) / 32768.0, -1.0, 1.0)
    f = arr.astype(np.float32)
    if f.size > 0 and float(np.max(np.abs(f))) > 1.5:
        f = f / 32768.0
    return np.clip(f, -1.0, 1.0)


def _resample_to_16k_linear(pcm: np.ndarray, src_sr: int) -> np.ndarray:
    """Lightweight fallback downsampler for local-mic testing when 16 kHz isn't supported."""
    if src_sr == SAMPLE_RATE or pcm.size == 0:
        return pcm
    dst_len = max(1, int(round(pcm.size * (SAMPLE_RATE / float(src_sr)))))
    x_old = np.linspace(0.0, 1.0, num=pcm.size, endpoint=False)
    x_new = np.linspace(0.0, 1.0, num=dst_len, endpoint=False)
    return np.interp(x_new, x_old, pcm.astype(np.float32)).astype(np.float32)


class AcousticGestureDetector:
    """Streaming 16 kHz DSP detector for 2/3/4-tap and blow gestures."""

    _MIN_NOISE_RMS = 0.0015
    _MAX_NOISE_RMS = 0.12
    _STREAM_START_BLANK_S = 0.30
    _BUTTON_BLANK_S = 0.18
    _POST_VOICE_GRACE_S = 0.45
    _BLOW_TRIGGER_FRAMES = 25      # 200 ms
    _BLOW_MAX_DROPOUT_FRAMES = 3   # tolerate brief 24 ms turbulence dips
    _BLOW_UNLATCH_FRAMES = 15      # 120 ms quiet/non-blow ends latch
    _IMPULSE_CAPTURE_FRAMES = 7    # 56 ms verification window
    _TAP_MIN_GAP_S = 0.075
    _TAP_MAX_GAP_S = 0.52
    _MULTI_TAP_NEXT_MAX_S = 0.48
    _DOUBLE_TAP_MIN_S = _TAP_MIN_GAP_S
    _DOUBLE_TAP_MAX_S = _TAP_MAX_GAP_S
    _DOUBLE_TAP_MIN_RATIO = 0.18
    _DOUBLE_TAP_MAX_RATIO = 5.5

    def __init__(
        self,
        sensitivity: float = 1.0,
        cooldown_ms: int = 900,
        suppress_during_voice: bool = True,
        enabled_gestures: Optional[Set[str]] = None,
    ) -> None:
        self._window = np.hanning(FRAME_LEN).astype(np.float32)
        self._freqs = np.fft.rfftfreq(FRAME_LEN, d=1.0 / float(SAMPLE_RATE)).astype(np.float64)
        self._band_freqs = self._freqs[1:121]  # 62.5 .. 7500 Hz

        self.sensitivity: float = 1.0
        self.cooldown_ms: int = 900
        self.suppress_during_voice: bool = True
        self.enabled_gestures: Set[str] = set(GESTURE_IDS)
        self.update_params(
            sensitivity=sensitivity,
            cooldown_ms=cooldown_ms,
            suppress_during_voice=suppress_during_voice,
            enabled_gestures=enabled_gestures,
        )

        self._noise_rms: float = 0.005
        self._button_blank_until: float = 0.0
        self._voice_active: bool = False
        self._voice_grace_until: float = 0.0
        self._cooldown_until: float = 0.0

        self._buf = np.zeros(0, dtype=np.float32)
        self._prev_rms: float = 0.0
        self._prev_peak: float = 0.0

        # Blow state
        self._blow_frames: int = 0
        self._blow_dropout: int = 0
        self._blow_non_frames: int = 0
        self._blow_latched: bool = False
        self._blow_peak: float = 0.0
        self._blow_rms_sum: float = 0.0
        self._blow_low_sum: float = 0.0
        self._blow_high_sum: float = 0.0
        self._blow_cent_sum: float = 0.0
        self._blow_period_sum: float = 0.0
        self._blow_full_sfm_sum: float = 0.0
        self._blow_zcr_sum: float = 0.0
        self._blow_count: int = 0

        # Impulse capture state (double_tap)
        self._capturing: bool = False
        self._cap_start_t: float = 0.0
        self._cap_frames: int = 0
        self._cap_rms_list: List[float] = []
        self._cap_max_rms: float = 0.0
        self._cap_max_peak: float = 0.0
        self._cap_max_crest: float = 0.0
        self._cap_weight_sum: float = 0.0
        self._cap_cent_wsum: float = 0.0
        self._cap_low_wsum: float = 0.0
        self._cap_low_mid_wsum: float = 0.0
        self._cap_high_wsum: float = 0.0
        self._cap_mid_sfm_wsum: float = 0.0

        # Pending multi-tap chain state (double/triple/quad tap)
        self._tap_count: int = 0
        self._tap_times: List[float] = []
        self._tap_peaks: List[float] = []
        self._tap_rms_list: List[float] = []
        self._tap_cents: List[float] = []
        self._tap_lows: List[float] = []
        self._tap_highs: List[float] = []

        # Recent candidate summaries for live calibration
        self._candidates: Deque[Dict[str, Any]] = collections.deque(maxlen=12)

        # Live metrics snapshot for UI telemetry
        self._last_metrics: Dict[str, Any] = {
            "rms": 0.0,
            "low_ratio": 0.0,
            "high_ratio": 0.0,
            "centroid_hz": 0.0,
            "noise_rms": self._noise_rms,
            "in_blow": False,
            "pending_tap": False,
            "pending_tap_count": 0,
        }

    def update_params(
        self,
        *,
        sensitivity: Optional[float] = None,
        cooldown_ms: Optional[int] = None,
        suppress_during_voice: Optional[bool] = None,
        enabled_gestures: Optional[Set[str]] = None,
    ) -> None:
        if sensitivity is not None:
            self.sensitivity = max(0.5, min(1.5, float(sensitivity)))
        if cooldown_ms is not None:
            self.cooldown_ms = max(300, min(5000, int(cooldown_ms)))
        if suppress_during_voice is not None:
            self.suppress_during_voice = bool(suppress_during_voice)
        if enabled_gestures is not None:
            self.enabled_gestures = {g for g in enabled_gestures if g in GESTURE_IDS}

    def _reset_blow_state(self, clear_latch: bool = True) -> None:
        self._blow_frames = 0
        self._blow_dropout = 0
        self._blow_non_frames = 0
        self._blow_peak = 0.0
        self._blow_rms_sum = 0.0
        self._blow_low_sum = 0.0
        self._blow_high_sum = 0.0
        self._blow_cent_sum = 0.0
        self._blow_period_sum = 0.0
        self._blow_full_sfm_sum = 0.0
        self._blow_zcr_sum = 0.0
        self._blow_count = 0
        if clear_latch:
            self._blow_latched = False

    def _reset_capture_state(self) -> None:
        self._capturing = False
        self._cap_start_t = 0.0
        self._cap_frames = 0
        self._cap_rms_list.clear()
        self._cap_max_rms = 0.0
        self._cap_max_peak = 0.0
        self._cap_max_crest = 0.0
        self._cap_weight_sum = 0.0
        self._cap_cent_wsum = 0.0
        self._cap_low_wsum = 0.0
        self._cap_low_mid_wsum = 0.0
        self._cap_high_wsum = 0.0
        self._cap_mid_sfm_wsum = 0.0

    def _max_enabled_tap_count(self) -> int:
        enabled_counts = [cnt for cnt, gid in TAP_GESTURE_COUNTS.items() if gid in self.enabled_gestures]
        return max(enabled_counts) if enabled_counts else 0

    def _clear_pending_tap(self) -> None:
        self._tap_count = 0
        self._tap_times.clear()
        self._tap_peaks.clear()
        self._tap_rms_list.clear()
        self._tap_cents.clear()
        self._tap_lows.clear()
        self._tap_highs.clear()

    def _commit_tap_sequence(
        self, t_emit: float, scale: float, *, from_timeout: bool = False
    ) -> Optional[AcousticGestureEvent]:
        count = self._tap_count
        times = list(self._tap_times)
        peaks = list(self._tap_peaks)
        rmss = list(self._tap_rms_list)
        cents = list(self._tap_cents)
        lows = list(self._tap_lows)
        highs = list(self._tap_highs)
        self._clear_pending_tap()

        gesture = TAP_GESTURE_COUNTS.get(count)
        if gesture is None:
            return None
        if t_emit < self._cooldown_until:
            self._candidates.appendleft(
                {
                    "kind": "tap_chain",
                    "outcome": "rejected_cooldown",
                    "tap_count": count,
                    "from_timeout": from_timeout,
                }
            )
            return None
        if gesture not in self.enabled_gestures:
            self._candidates.appendleft(
                {
                    "kind": "tap_chain",
                    "outcome": "rejected_disabled",
                    "tap_count": count,
                    "from_timeout": from_timeout,
                }
            )
            return None

        gaps = [times[i] - times[i - 1] for i in range(1, len(times))]
        avg_gap_ms = (sum(gaps) / len(gaps) * 1000.0) if gaps else 0.0
        total_dur_ms = (times[-1] - times[0]) * 1000.0 if len(times) >= 2 else 0.0
        mean_peak = sum(peaks) / len(peaks)
        max_peak = max(peaks)
        mean_rms = sum(rmss) / len(rmss)
        mean_cent = sum(cents) / len(cents)
        mean_low = sum(lows) / len(lows)
        mean_high = sum(highs) / len(highs)

        max_log_dev = 0.0
        for i in range(1, len(peaks)):
            ratio = peaks[i] / max(peaks[i - 1], 1e-6)
            max_log_dev = max(max_log_dev, abs(math.log(max(ratio, 1e-3))))
        ratio_score = 1.0 - min(1.0, max_log_dev / 1.7)
        conf = min(
            1.0,
            0.55 + 0.25 * ratio_score + 0.20 * min(1.0, mean_peak / (0.35 * scale)),
        )

        self._cooldown_until = t_emit + (self.cooldown_ms / 1000.0)
        self._candidates.appendleft(
            {
                "kind": "tap_chain",
                "outcome": gesture,
                "tap_count": count,
                "from_timeout": from_timeout,
                "avg_gap_ms": round(avg_gap_ms, 1),
                "total_dur_ms": round(total_dur_ms, 1),
                "peak": round(max_peak, 4),
            }
        )
        return AcousticGestureEvent(
            gesture=gesture,
            timestamp=t_emit,
            confidence=conf,
            peak=max_peak,
            rms=mean_rms,
            centroid_hz=mean_cent,
            low_ratio=mean_low,
            high_ratio=mean_high,
            interval_ms=avg_gap_ms,
            duration_ms=total_dur_ms,
            tap_count=count,
            source="remote",
        )

    def _record_blow_candidate(self, outcome: str) -> None:
        if self._blow_count < 6:
            return
        cnt = max(1, self._blow_count)
        self._candidates.appendleft(
            {
                "kind": "blow",
                "outcome": outcome,
                "frames": self._blow_frames,
                "dur_ms": round(self._blow_frames * HOP_S * 1000.0, 1),
                "peak": round(self._blow_peak, 4),
                "avg_rms": round(self._blow_rms_sum / cnt, 4),
                "avg_low": round(self._blow_low_sum / cnt, 3),
                "avg_high": round(self._blow_high_sum / cnt, 3),
                "avg_full_sfm": round(self._blow_full_sfm_sum / cnt, 3),
                "avg_periodicity": round(self._blow_period_sum / cnt, 3),
                "avg_zcr": round(self._blow_zcr_sum / cnt, 3),
            }
        )

    def get_debug_candidates(self) -> List[Dict[str, Any]]:
        return list(self._candidates)

    def reset(self) -> None:
        """Clear transient framing, blow, impulse, and pending-tap states."""
        self._buf = np.zeros(0, dtype=np.float32)
        self._prev_rms = 0.0
        self._prev_peak = 0.0
        self._reset_blow_state(clear_latch=True)
        self._reset_capture_state()
        self._clear_pending_tap()
        self._last_metrics = {
            "rms": 0.0,
            "low_ratio": 0.0,
            "high_ratio": 0.0,
            "centroid_hz": 0.0,
            "noise_rms": round(self._noise_rms, 5),
            "in_blow": False,
            "pending_tap": False,
            "pending_tap_count": 0,
        }

    def notify_button_activity(self, now: Optional[float] = None) -> None:
        """Blank mechanical dome-switch clicks for 180 ms."""
        t = time.monotonic() if now is None else float(now)
        self._button_blank_until = max(self._button_blank_until, t + self._BUTTON_BLANK_S)
        self._reset_capture_state()

    def notify_stream_start(self, now: Optional[float] = None) -> None:
        """Blank initial Report 4 mic startup pops for 300 ms."""
        t = time.monotonic() if now is None else float(now)
        self._button_blank_until = max(self._button_blank_until, t + self._STREAM_START_BLANK_S)
        self._reset_blow_state(clear_latch=True)
        self._reset_capture_state()
        self._clear_pending_tap()

    def set_voice_active(self, active: bool, now: Optional[float] = None) -> None:
        """Suppress gesture detection while user speaks (+0.45 s post-voice grace)."""
        t = time.monotonic() if now is None else float(now)
        new_active = bool(active)
        if new_active:
            self._voice_active = True
            self._voice_grace_until = max(self._voice_grace_until, t + self._POST_VOICE_GRACE_S)
            self._reset_blow_state(clear_latch=True)
            self._reset_capture_state()
            self._clear_pending_tap()
        else:
            if self._voice_active:
                self._voice_grace_until = max(self._voice_grace_until, t + self._POST_VOICE_GRACE_S)
            self._voice_active = False
            self._reset_blow_state(clear_latch=True)
            self._reset_capture_state()
            self._clear_pending_tap()

    def get_live_metrics(self) -> Dict[str, Any]:
        return dict(self._last_metrics)

    def _is_voice_suppressed(self, t: float) -> bool:
        return self.suppress_during_voice and (self._voice_active or t < self._voice_grace_until)

    def _update_noise_floor(self, rms: float) -> None:
        if rms < self._noise_rms:
            self._noise_rms = self._noise_rms * 0.85 + rms * 0.15
        elif not self._capturing and self._blow_frames < 3:
            capped = min(rms, self._noise_rms * 2.0)
            self._noise_rms = self._noise_rms * 0.998 + capped * 0.002
        self._noise_rms = max(self._MIN_NOISE_RMS, min(self._MAX_NOISE_RMS, self._noise_rms))

    def _finalize_impulse(self, t_end: float, scale: float) -> Optional[AcousticGestureEvent]:
        wsum = self._cap_weight_sum + 1e-12
        imp_cent = self._cap_cent_wsum / wsum
        imp_low = self._cap_low_wsum / wsum
        imp_low_mid = self._cap_low_mid_wsum / wsum
        imp_high = self._cap_high_wsum / wsum
        imp_mid_sfm = self._cap_mid_sfm_wsum / wsum
        imp_max_rms = self._cap_max_rms
        imp_max_peak = self._cap_max_peak
        imp_crest = self._cap_max_crest
        imp_start_t = self._cap_start_t
        tail_rms = (
            float(np.mean(self._cap_rms_list[-2:]))
            if len(self._cap_rms_list) >= 2
            else (self._cap_rms_list[-1] if self._cap_rms_list else imp_max_rms)
        )
        tail_ratio = tail_rms / (imp_max_rms + 1e-12)
        self._reset_capture_state()

        def _log_imp(outcome: str) -> None:
            self._candidates.appendleft(
                {
                    "kind": "impulse",
                    "outcome": outcome,
                    "peak": round(imp_max_peak, 4),
                    "rms": round(imp_max_rms, 4),
                    "centroid_hz": round(imp_cent, 1),
                    "low_ratio": round(imp_low, 3),
                    "low_mid_ratio": round(imp_low_mid, 3),
                    "high_ratio": round(imp_high, 3),
                    "crest": round(imp_crest, 2),
                    "tail_ratio": round(tail_ratio, 3),
                    "mid_sfm": round(imp_mid_sfm, 3),
                }
            )

        # Speech/sustained-syllable rejection
        if tail_rms > max(0.52 * imp_max_rms, self._noise_rms * 2.5):
            _log_imp("rejected_tail")
            return None
        # Pure tonal/harmonic impulse rejection
        if imp_mid_sfm < 0.14 and imp_crest < 3.2:
            _log_imp("rejected_tonal")
            return None
        if t_end < self._cooldown_until:
            _log_imp("rejected_cooldown")
            return None
        max_taps = self._max_enabled_tap_count()
        if max_taps < 2:
            _log_imp("rejected_disabled")
            return None

        # Any verified crisp short impulse participates in the 2/3/4-tap chain
        # (shell shocks on Xiaomi 4S ring at 5.0-6.4 kHz).
        if self._tap_count > 0:
            dt = imp_start_t - self._tap_times[-1]
            if dt < self._TAP_MIN_GAP_S:
                _log_imp("ignored_bounce")
                return None
            max_gap = self._TAP_MAX_GAP_S if self._tap_count == 1 else self._MULTI_TAP_NEXT_MAX_S
            if dt <= max_gap:
                mean_prev_peak = sum(self._tap_peaks) / len(self._tap_peaks)
                ratio = imp_max_peak / max(mean_prev_peak, 1e-6)
                if self._DOUBLE_TAP_MIN_RATIO <= ratio <= self._DOUBLE_TAP_MAX_RATIO:
                    self._tap_times.append(imp_start_t)
                    self._tap_peaks.append(imp_max_peak)
                    self._tap_rms_list.append(imp_max_rms)
                    self._tap_cents.append(imp_cent)
                    self._tap_lows.append(imp_low)
                    self._tap_highs.append(imp_high)
                    self._tap_count += 1
                    if self._tap_count >= max_taps:
                        return self._commit_tap_sequence(t_end, scale, from_timeout=False)
                    _log_imp(f"pending_tap_{self._tap_count}")
                    return None
                if self._tap_count >= 2:
                    _log_imp("ignored_mismatch")
                    return None
            elif self._tap_count >= 2:
                prev_ev = self._commit_tap_sequence(imp_start_t, scale, from_timeout=True)
                if prev_ev is not None:
                    return prev_ev

        # Start a new tap chain with tap 1
        self._clear_pending_tap()
        self._tap_count = 1
        self._tap_times.append(imp_start_t)
        self._tap_peaks.append(imp_max_peak)
        self._tap_rms_list.append(imp_max_rms)
        self._tap_cents.append(imp_cent)
        self._tap_lows.append(imp_low)
        self._tap_highs.append(imp_high)
        _log_imp("pending_tap_1")
        return None

    def _process_frame(self, frame: np.ndarray, t: float) -> Optional[AcousticGestureEvent]:
        scale = 1.0 / self.sensitivity
        rms = float(math.sqrt(float(np.mean(frame * frame)) + 1e-12))
        peak = float(np.max(np.abs(frame)))
        crest = peak / (rms + 1e-6)
        signs = frame >= 0.0
        zcr = float(np.count_nonzero(signs[1:] != signs[:-1])) / float(frame.size - 1)

        spec = np.fft.rfft(frame * self._window)
        mag2 = (spec.real * spec.real + spec.imag * spec.imag).astype(np.float64)
        band = mag2[1:121]
        e_total = float(np.sum(band)) + 1e-12
        low_ratio = float(np.sum(mag2[1:8])) / e_total
        low_mid_ratio = float(np.sum(mag2[1:33])) / e_total
        high_ratio = float(np.sum(mag2[40:121])) / e_total
        centroid_hz = float(np.sum(self._band_freqs * band)) / e_total
        low_sfm = _spectral_flatness(mag2[1:8])
        mid_sfm = _spectral_flatness(mag2[8:57])
        full_sfm = _spectral_flatness(band)

        event: Optional[AcousticGestureEvent] = None
        suppressed = self._is_voice_suppressed(t)

        if suppressed:
            self._reset_blow_state(clear_latch=True)
            self._reset_capture_state()
            self._clear_pending_tap()
        else:
            # Silently discard expired tap1 or commit completed 2/3-tap sequence (only when not mid-capture)
            if self._tap_count > 0 and not self._capturing:
                wait_limit = self._TAP_MAX_GAP_S if self._tap_count == 1 else self._MULTI_TAP_NEXT_MAX_S
                if (t - self._tap_times[-1]) > wait_limit:
                    if self._tap_count >= 2:
                        event = self._commit_tap_sequence(t, scale, from_timeout=True)
                    else:
                        self._clear_pending_tap()

            # --- Blow detection (broadband pinhole turbulence & low-frequency wind) ---
            blow_qualifies = (
                rms >= max(0.028 * scale, self._noise_rms * 3.0 * scale)
                and high_ratio <= 0.90
                and zcr <= 0.55
                and (
                    (low_ratio >= 0.35 and low_sfm >= 0.18)
                    or full_sfm >= 0.15
                    or (mid_sfm >= 0.25 and low_mid_ratio >= 0.25)
                )
            )
            periodicity = 0.0
            is_blow_frame = False
            if blow_qualifies:
                periodicity = _max_pitch_periodicity(frame)
                is_blow_frame = periodicity <= 0.80

            if self._blow_latched:
                if is_blow_frame:
                    self._blow_non_frames = 0
                else:
                    self._blow_non_frames += 1
                    if self._blow_non_frames >= self._BLOW_UNLATCH_FRAMES:
                        self._reset_blow_state(clear_latch=True)
            elif is_blow_frame:
                self._blow_frames += 1
                self._blow_dropout = 0
                self._blow_peak = max(self._blow_peak, peak)
                self._blow_rms_sum += rms
                self._blow_low_sum += low_ratio
                self._blow_high_sum += high_ratio
                self._blow_cent_sum += centroid_hz
                self._blow_period_sum += periodicity
                self._blow_full_sfm_sum += full_sfm
                self._blow_zcr_sum += zcr
                self._blow_count += 1
                if self._blow_frames >= 6:
                    self._reset_capture_state()
                    self._clear_pending_tap()
                if (
                    event is None
                    and self._blow_frames >= self._BLOW_TRIGGER_FRAMES
                    and GESTURE_BLOW in self.enabled_gestures
                    and t >= self._cooldown_until
                ):
                    cnt = max(1, self._blow_count)
                    avg_period = self._blow_period_sum / cnt
                    if avg_period < 0.70:
                        avg_rms = self._blow_rms_sum / cnt
                        avg_low = self._blow_low_sum / cnt
                        avg_high = self._blow_high_sum / cnt
                        avg_cent = self._blow_cent_sum / cnt
                        dur_ms = self._blow_frames * HOP_S * 1000.0
                        conf = min(
                            1.0,
                            0.55
                            + 0.25 * min(1.0, max(0.0, 0.70 - avg_period) / 0.35)
                            + 0.20 * min(1.0, avg_rms / (0.12 * scale)),
                        )
                        self._record_blow_candidate("blow")
                        event = AcousticGestureEvent(
                            gesture=GESTURE_BLOW,
                            timestamp=t,
                            confidence=conf,
                            peak=self._blow_peak,
                            rms=avg_rms,
                            centroid_hz=avg_cent,
                            low_ratio=avg_low,
                            high_ratio=avg_high,
                            duration_ms=dur_ms,
                            source="remote",
                        )
                        self._blow_latched = True
                        self._blow_non_frames = 0
                        self._cooldown_until = t + (self.cooldown_ms / 1000.0)
                    else:
                        self._record_blow_candidate("rejected_periodic")
                        self._reset_blow_state(clear_latch=False)
            elif self._blow_frames > 0:
                self._blow_dropout += 1
                if self._blow_dropout > self._BLOW_MAX_DROPOUT_FRAMES:
                    self._record_blow_candidate("rejected_short")
                    self._reset_blow_state(clear_latch=False)

            # --- Impulse capture (double_tap) ---
            blanked = t < self._button_blank_until
            in_blow = self._blow_latched or self._blow_frames >= 6
            if not blanked and not in_blow and event is None:
                if self._capturing:
                    self._cap_frames += 1
                    self._cap_rms_list.append(rms)
                    self._cap_max_rms = max(self._cap_max_rms, rms)
                    self._cap_max_peak = max(self._cap_max_peak, peak)
                    self._cap_max_crest = max(self._cap_max_crest, crest)
                    w = rms * rms
                    self._cap_weight_sum += w
                    self._cap_cent_wsum += w * centroid_hz
                    self._cap_low_wsum += w * low_ratio
                    self._cap_low_mid_wsum += w * low_mid_ratio
                    self._cap_high_wsum += w * high_ratio
                    self._cap_mid_sfm_wsum += w * mid_sfm
                    if self._cap_frames >= self._IMPULSE_CAPTURE_FRAMES:
                        event = self._finalize_impulse(t, scale)
                else:
                    sharp_onset = (rms >= self._prev_rms * 2.2) or (peak >= self._prev_peak * 2.4)
                    if (
                        rms >= max(0.045 * scale, self._noise_rms * 3.5 * scale)
                        and peak >= 0.11 * scale
                        and sharp_onset
                        and crest >= 2.2
                        and self._prev_rms < rms * 0.55
                        and t >= self._cooldown_until
                    ):
                        self._capturing = True
                        self._cap_start_t = t
                        self._cap_frames = 1
                        self._cap_rms_list = [rms]
                        self._cap_max_rms = rms
                        self._cap_max_peak = peak
                        self._cap_max_crest = crest
                        w = rms * rms
                        self._cap_weight_sum = w
                        self._cap_cent_wsum = w * centroid_hz
                        self._cap_low_wsum = w * low_ratio
                        self._cap_low_mid_wsum = w * low_mid_ratio
                        self._cap_high_wsum = w * high_ratio
                        self._cap_mid_sfm_wsum = w * mid_sfm
            elif blanked:
                self._reset_capture_state()

        self._update_noise_floor(rms)
        self._prev_rms = rms
        self._prev_peak = peak
        self._last_metrics = {
            "rms": round(rms, 4),
            "low_ratio": round(low_ratio, 3),
            "high_ratio": round(high_ratio, 3),
            "centroid_hz": round(centroid_hz, 1),
            "noise_rms": round(self._noise_rms, 5),
            "in_blow": bool(self._blow_frames >= 6 or self._blow_latched),
            "pending_tap": self._tap_count > 0,
            "pending_tap_count": self._tap_count,
            "voice_suppressed": suppressed,
        }
        return event

    def process_pcm_16k(
        self, pcm: np.ndarray, now: Optional[float] = None
    ) -> List[AcousticGestureEvent]:
        """Process an arbitrary-length chunk of 16 kHz mono PCM samples."""
        x = _normalize_pcm_16k(pcm)
        if x.size == 0:
            return []
        if self._buf.size > 0:
            self._buf = np.concatenate((self._buf, x))
        else:
            self._buf = x

        events: List[AcousticGestureEvent] = []
        n_available = self._buf.size
        if n_available < FRAME_LEN:
            return events

        n_frames = 1 + (n_available - FRAME_LEN) // HOP_LEN
        base_t = time.monotonic() if now is None else float(now)

        offset = 0
        for i in range(n_frames):
            frame = self._buf[offset : offset + FRAME_LEN]
            offset += HOP_LEN
            ev = self._process_frame(frame, base_t + i * HOP_S)
            if ev is not None:
                events.append(ev)

        self._buf = self._buf[offset:].copy()
        return events


class AcousticGestureEngine:
    """Thread-safe coordinator linking DSP detection, BLE/local sources, telemetry, and action injection."""

    def __init__(
        self,
        config: Optional[Dict[str, Any]] = None,
        input_injector: Any = None,
        on_event: Optional[Callable[[Dict[str, Any]], None]] = None,
        on_telemetry: Optional[Callable[[Dict[str, Any]], None]] = None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        self.logger = logger or logging.getLogger("misay.acoustic")
        self.input_injector = input_injector
        self.on_event = on_event
        self.on_telemetry = on_telemetry

        self._lock = threading.Lock()
        self._config: Dict[str, Any] = {
            "enabled": False,
            "sensitivity": 1.0,
            "cooldown_ms": 900,
            "suppress_during_voice": True,
            "actions": {
                GESTURE_DOUBLE_TAP: ["focus:toggle"],
                GESTURE_TRIPLE_TAP: [],
                GESTURE_QUAD_TAP: [],
                GESTURE_BLOW: ["vol_mute"],
            },
        }
        self._detector = AcousticGestureDetector()
        self._history: Deque[Dict[str, Any]] = collections.deque(maxlen=8)
        self._remote_listening: bool = False
        self._local_mic_active: bool = False
        self._local_mic_dry_run: bool = True
        self._voice_active: bool = False
        self._last_telemetry_wall: float = 0.0

        self._action_queue: queue.Queue = queue.Queue(maxsize=64)
        self._stop_evt = threading.Event()
        self._worker = threading.Thread(
            target=self._action_loop, name="misay-acoustic-act", daemon=True
        )
        self._worker.start()

        if config is not None:
            self.configure(config)

    def _enabled_gesture_set(self, cfg: Dict[str, Any]) -> Set[str]:
        if cfg.get("enabled") or self._local_mic_active:
            return set(GESTURE_IDS)
        actions = cfg.get("actions") or {}
        return {g for g in GESTURE_IDS if bool(actions.get(g))}

    def configure(self, cfg: Dict[str, Any]) -> None:
        with self._lock:
            merged_actions = {
                g: list((self._config.get("actions") or {}).get(g, []))
                for g in GESTURE_IDS
            }
            if isinstance(cfg.get("actions"), dict):
                for g in GESTURE_IDS:
                    if g in cfg["actions"] and isinstance(cfg["actions"][g], list):
                        merged_actions[g] = [str(k) for k in cfg["actions"][g] if k]
            self._config = {
                "enabled": bool(cfg.get("enabled", self._config["enabled"])),
                "sensitivity": max(0.5, min(1.5, float(cfg.get("sensitivity", self._config["sensitivity"])))),
                "cooldown_ms": max(300, min(5000, int(cfg.get("cooldown_ms", self._config["cooldown_ms"])))),
                "suppress_during_voice": bool(
                    cfg.get("suppress_during_voice", self._config["suppress_during_voice"])
                ),
                "actions": merged_actions,
            }
            enabled_set = self._enabled_gesture_set(self._config)
            # In local-mic playground allow testing all 4 gestures even if action mapping is empty.
            if self._local_mic_active:
                enabled_set = set(GESTURE_IDS)
            self._detector.update_params(
                sensitivity=self._config["sensitivity"],
                cooldown_ms=self._config["cooldown_ms"],
                suppress_during_voice=self._config["suppress_during_voice"],
                enabled_gestures=enabled_set,
            )

    def set_remote_listening(self, listening: bool) -> None:
        with self._lock:
            changed = self._remote_listening != bool(listening)
            self._remote_listening = bool(listening)
            if changed and listening:
                self._detector.notify_stream_start()
            elif changed and not listening and not self._local_mic_active:
                self._detector.reset()

    def set_local_mic_state(self, active: bool, dry_run: bool = True) -> None:
        with self._lock:
            self._local_mic_active = bool(active)
            self._local_mic_dry_run = bool(dry_run)
            if active:
                self._detector.reset()
                self._detector.update_params(enabled_gestures=set(GESTURE_IDS))
            else:
                self._detector.reset()
                self._detector.update_params(enabled_gestures=self._enabled_gesture_set(self._config))

    def notify_button_activity(self) -> None:
        with self._lock:
            self._detector.notify_button_activity()

    def set_voice_active(self, active: bool) -> None:
        with self._lock:
            self._voice_active = bool(active)
            self._detector.set_voice_active(bool(active))

    def get_state_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "enabled": bool(self._config["enabled"]),
                "remote_listening": self._remote_listening,
                "local_mic_active": self._local_mic_active,
                "local_mic_dry_run": self._local_mic_dry_run,
                "voice_suppressed": bool(self._config["suppress_during_voice"] and self._voice_active),
                "history": list(self._history),
            }

    def get_debug_snapshot(self) -> Dict[str, Any]:
        with self._lock:
            return {
                "metrics": self._detector.get_live_metrics(),
                "candidates": self._detector.get_debug_candidates(),
                "state": {
                    "enabled": bool(self._config["enabled"]),
                    "remote_listening": self._remote_listening,
                    "local_mic_active": self._local_mic_active,
                    "local_mic_dry_run": self._local_mic_dry_run,
                    "voice_suppressed": bool(self._config["suppress_during_voice"] and self._voice_active),
                    "history": list(self._history),
                },
                "config": dict(self._config),
            }

    def _enqueue_action(self, gesture: str, keys: List[str]) -> None:
        if not keys or self.input_injector is None:
            return
        try:
            self._action_queue.put_nowait((gesture, list(keys)))
        except queue.Full:
            self.logger.warning("Acoustic action queue full; dropping %s", gesture)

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

    def feed_pcm_16k(self, pcm: np.ndarray, source: str = "remote") -> List[Dict[str, Any]]:
        """Analyze a chunk of raw 16 kHz PCM from either the remote or local mic."""
        now = time.monotonic()
        emitted: List[Tuple[Dict[str, Any], bool]] = []
        telemetry_payload: Optional[Dict[str, Any]] = None

        with self._lock:
            if source == "remote":
                if not self._config["enabled"]:
                    return []
                dry_run = False
            elif source == "local_mic":
                if not self._local_mic_active:
                    return []
                dry_run = self._local_mic_dry_run
            else:
                return []

            events = self._detector.process_pcm_16k(pcm, now=now)
            actions = self._config["actions"]
            for ev in events:
                ev.source = source
                ev_dict = ev.to_dict()
                keys = list(actions.get(ev.gesture) or [])
                ev_dict["keys"] = keys
                ev_dict["dry_run"] = dry_run
                self._history.appendleft(ev_dict)
                emitted.append((ev_dict, not dry_run and bool(keys)))

            if self.on_telemetry is not None and (now - self._last_telemetry_wall) >= 0.10:
                self._last_telemetry_wall = now
                metrics = self._detector.get_live_metrics()
                metrics["source"] = source
                metrics["remote_listening"] = self._remote_listening
                metrics["local_mic_active"] = self._local_mic_active
                telemetry_payload = metrics

        for ev_dict, dispatch_action in emitted:
            self.logger.info(
                "ACOUSTIC_GESTURE %s src=%s conf=%.2f peak=%.3f cent=%.0fHz dry_run=%s",
                ev_dict["gesture"],
                source,
                ev_dict["confidence"],
                ev_dict["peak"],
                ev_dict["centroid_hz"],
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
        if gesture not in GESTURE_IDS:
            raise ValueError(f"Unknown acoustic gesture: {gesture!r}")
        now = time.monotonic()
        with self._lock:
            keys = list((self._config.get("actions") or {}).get(gesture) or [])
            tap_count = next((cnt for cnt, gid in TAP_GESTURE_COUNTS.items() if gid == gesture), None)
            is_tap = tap_count is not None
            ev = AcousticGestureEvent(
                gesture=gesture,
                timestamp=now,
                confidence=1.0,
                peak=0.42,
                rms=0.14,
                centroid_hz=220.0 if gesture == GESTURE_BLOW else 5850.0,
                low_ratio=0.78 if gesture == GESTURE_BLOW else 0.01,
                high_ratio=0.08 if gesture == GESTURE_BLOW else 0.94,
                interval_ms=210.0 if is_tap else None,
                duration_ms=((tap_count - 1) * 210.0) if tap_count is not None else (260.0 if gesture == GESTURE_BLOW else None),
                tap_count=tap_count,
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
                    self.input_injector.trigger_once(keys, source_token=f"acoustic:{gesture}")
                elif hasattr(self.input_injector, "tap_combo"):
                    self.input_injector.tap_combo(keys, hold_ms=25)
            except Exception as exc:
                self.logger.warning("Acoustic action failed (%s -> %s): %r", gesture, keys, exc)
            finally:
                self._action_queue.task_done()

    def stop(self) -> None:
        self._stop_evt.set()
        try:
            self._action_queue.put_nowait(None)
        except queue.Full:
            pass
        self._worker.join(timeout=1.5)


class LocalMicGestureTester:
    """Opens the host's default microphone briefly to preview acoustic gesture detection."""

    def __init__(
        self,
        engine: AcousticGestureEngine,
        logger: Optional[logging.Logger] = None,
        on_stopped: Optional[Callable[[], None]] = None,
    ) -> None:
        self.engine = engine
        self.logger = logger or logging.getLogger("misay.acoustic.local")
        self.on_stopped = on_stopped
        self._lock = threading.Lock()
        self._stream = None
        self._timer: Optional[threading.Timer] = None
        self._active = False
        self._sample_rate = SAMPLE_RATE

    @property
    def is_active(self) -> bool:
        with self._lock:
            return self._active

    def start(self, dry_run: bool = True, max_duration_s: float = 90.0) -> Dict[str, Any]:
        import sounddevice as sd

        self.stop()
        with self._lock:
            last_exc: Optional[Exception] = None
            stream = None
            chosen_sr = SAMPLE_RATE
            default_sr = SAMPLE_RATE
            try:
                dev = sd.query_devices(kind="input")
                if dev and dev.get("default_samplerate"):
                    default_sr = int(round(float(dev["default_samplerate"])))
            except Exception:
                pass

            candidates = [SAMPLE_RATE]
            if default_sr != SAMPLE_RATE and default_sr > 0:
                candidates.append(default_sr)

            for sr in candidates:
                try:
                    def _cb(indata, frames, time_info, status, _sr=sr):
                        try:
                            mono = np.asarray(indata[:, 0], dtype=np.int16)
                            if _sr != SAMPLE_RATE:
                                mono_f = _resample_to_16k_linear(mono.astype(np.float32) / 32768.0, _sr)
                                self.engine.feed_pcm_16k(mono_f, source="local_mic")
                            else:
                                self.engine.feed_pcm_16k(mono, source="local_mic")
                        except Exception:
                            pass

                    blocksize = 512 if sr == SAMPLE_RATE else max(512, int(round(sr * 0.032)))
                    stream = sd.InputStream(
                        samplerate=sr,
                        channels=1,
                        dtype="int16",
                        blocksize=blocksize,
                        callback=_cb,
                    )
                    stream.start()
                    chosen_sr = sr
                    break
                except Exception as exc:
                    last_exc = exc
                    if stream is not None:
                        try:
                            stream.close()
                        except Exception:
                            pass
                        stream = None

            if stream is None:
                raise RuntimeError(f"无法打开本机麦克风：{last_exc or '未检测到可用录音设备'}")

            self._stream = stream
            self._sample_rate = chosen_sr
            self._active = True
            self.engine.set_local_mic_state(True, dry_run=dry_run)

            if max_duration_s > 0:
                timer = threading.Timer(max_duration_s, self._on_timeout)
                timer.daemon = True
                self._timer = timer
                timer.start()

            self.logger.info(
                "LocalMicGestureTester started (sr=%dHz dry_run=%s timeout=%.0fs)",
                chosen_sr,
                dry_run,
                max_duration_s,
            )
            return {
                "active": True,
                "dry_run": bool(dry_run),
                "sample_rate": chosen_sr,
                "max_duration_s": max_duration_s,
            }

    def _on_timeout(self) -> None:
        self.logger.info("LocalMicGestureTester reached auto-stop timeout")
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
            stream = self._stream
            self._stream = None
            was_active = self._active
            self._active = False
        if timer is not None:
            timer.cancel()
        if stream is not None:
            try:
                stream.stop()
                stream.close()
            except Exception:
                pass
        if was_active:
            self.engine.set_local_mic_state(False, dry_run=True)
            self.logger.info("LocalMicGestureTester stopped")
