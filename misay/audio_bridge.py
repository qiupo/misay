"""Real-time mSBC decoder, resampler, and continuous virtual-mic output bridge."""

from __future__ import annotations

import collections
import logging
import sys
import threading
from typing import TYPE_CHECKING, Callable, Deque, List, Optional, Tuple

import numpy as np

if TYPE_CHECKING:
    import av
else:
    try:
        import av  # type: ignore[import-not-found]
    except ImportError:
        av = None  # type: ignore[assignment]

H2_SEQ = (0x08, 0x38, 0xC8, 0xF8)
MSBC_SYNCWORD = 0xAD
MSBC_SR = 16000

_HOSTAPI_PREFERENCE = ("Core Audio", "Windows WASAPI", "Windows DirectSound", "MME")
_PA_REINIT_LOCK = threading.Lock()


def refresh_audio_devices(logger: Optional[logging.Logger] = None) -> bool:
    """Re-initialize PortAudio so newly installed virtual audio endpoints become visible."""
    log = logger or logging.getLogger("misay.audio")
    with _PA_REINIT_LOCK:
        try:
            import sounddevice as sd

            sd._terminate()
            sd._initialize()
            log.info("Refreshed PortAudio device list")
            return True
        except Exception as exc:
            log.warning("Failed refreshing PortAudio device list: %r", exc)
            return False


class MsbcDecoder:
    """Wrapper around PyAV SBC decoder configured for raw 57-byte mSBC payloads."""

    def __init__(self) -> None:
        self._codec: Optional[av.CodecContext] = None
        self.reset()

    def reset(self) -> None:
        if av is None:
            raise RuntimeError("PyAV ('av') is required for mSBC decoding/resampling")
        codec = av.CodecContext.create("sbc", "r")
        codec.open()
        self._codec = codec

    def _decode_packets(self, packets) -> Optional[np.ndarray]:
        assert self._codec is not None
        chunks = []
        for pkt in packets:
            for af in self._codec.decode(pkt):
                arr = af.to_ndarray()
                if arr.ndim == 2:
                    arr = arr[0]
                if np.issubdtype(arr.dtype, np.floating):
                    arr = np.clip(arr * 32767.0, -32768.0, 32767.0).astype(np.int16)
                elif arr.dtype != np.int16:
                    arr = arr.astype(np.int16)
                chunks.append(arr)
        if not chunks:
            return None
        return np.concatenate(chunks) if len(chunks) > 1 else chunks[0]

    def decode_packet(self, frame_60b: bytes) -> Optional[np.ndarray]:
        """Feed one H2-framed mSBC packet (60B: H2[2] + mSBC[57] + pad[1]) via FFmpeg SBC parser."""
        if len(frame_60b) < 59:
            return None
        payload = bytes(frame_60b[2:59])
        if len(payload) != 57 or payload[0] != MSBC_SYNCWORD:
            return None
        assert self._codec is not None
        return self._decode_packets(self._codec.parse(payload))

    def flush(self) -> Optional[np.ndarray]:
        """Flush the final buffered mSBC frame from the SBC parser at end of utterance."""
        if self._codec is None:
            return None
        return self._decode_packets(self._codec.parse())


def apply_gain_int16(samples: np.ndarray, gain: float = 1.0) -> np.ndarray:
    if samples.size == 0 or abs(gain - 1.0) < 1e-6:
        return samples.astype(np.int16, copy=False)
    scaled = samples.astype(np.float32) * float(gain)
    return np.clip(scaled, -32768.0, 32767.0).astype(np.int16)


def resample_int16(
    samples: np.ndarray,
    src_sr: int,
    dst_sr: int,
    gain: float = 1.0,
    resampler: Optional[av.AudioResampler] = None,
) -> np.ndarray:
    """Resample mono int16 PCM from src_sr to dst_sr using PyAV libswresample."""
    if samples.size == 0:
        return np.zeros(0, dtype=np.int16)
    gained = apply_gain_int16(samples, gain)
    if src_sr == dst_sr:
        return gained

    if resampler is None:
        if av is None:
            if gained.size <= 1:
                return gained
            ratio = float(dst_sr) / float(src_sr)
            out_len = max(1, int(round(gained.size * ratio)))
            x_old = np.linspace(0.0, 1.0, num=gained.size, dtype=np.float64)
            x_new = np.linspace(0.0, 1.0, num=out_len, dtype=np.float64)
            interp = np.interp(x_new, x_old, gained.astype(np.float64))
            return np.clip(interp, -32768.0, 32767.0).astype(np.int16)
        resampler = av.AudioResampler(format="s16", layout="mono", rate=dst_sr)

    af = av.AudioFrame.from_ndarray(np.ascontiguousarray(gained.reshape(1, -1)), format="s16", layout="mono")
    af.sample_rate = src_sr
    out_frames = resampler.resample(af)
    if not out_frames:
        return np.zeros(0, dtype=np.int16)
    parts = [f.to_ndarray().reshape(-1).astype(np.int16, copy=False) for f in out_frames]
    return np.concatenate(parts) if len(parts) > 1 else parts[0]


def _is_vbcable_output_match(name: str, substring: str) -> bool:
    low = name.lower()
    needle = substring.lower()
    if needle in low:
        return True
    if needle == "cable input":
        if sys.platform == "darwin" and (
            "blackhole 2ch" in low
            or ("blackhole" in low and "16ch" not in low and "64ch" not in low)
        ):
            return True
        return (
            "vb-audio virtual cable" in low
            and "16 ch" not in low
            and "16ch" not in low
            and "cable in 16" not in low
        )
    return False


def _rank_output_candidates(substring: str) -> List[Tuple[int, int, dict, str]]:
    """Return output devices matching substring, sorted by exact match -> WASAPI -> DirectSound -> MME."""
    import sounddevice as sd

    apis = sd.query_hostapis()
    devices = sd.query_devices()
    needle = substring.lower()

    candidates: List[Tuple[int, int, dict, str]] = []
    for idx, dev in enumerate(devices):
        if dev["max_output_channels"] <= 0:
            continue
        if not _is_vbcable_output_match(dev["name"], substring):
            continue
        api_name = apis[dev["hostapi"]]["name"]
        pref = _HOSTAPI_PREFERENCE.index(api_name) if api_name in _HOSTAPI_PREFERENCE else len(_HOSTAPI_PREFERENCE)
        exact_rank = 0 if needle in dev["name"].lower() else 1
        candidates.append((pref + exact_rank * 10, idx, dev, api_name))

    candidates.sort(key=lambda item: (item[0], item[1]))
    return candidates


def find_output_device(substring: str) -> Tuple[int, dict, str]:
    """Locate an output device matching substring, preferring WASAPI -> DirectSound -> MME."""
    candidates = _rank_output_candidates(substring)
    if not candidates:
        raise RuntimeError(f"Output audio device matching {substring!r} not found")
    _, idx, dev, api_name = candidates[0]
    return idx, dev, api_name


class _SampleFifo:
    """Thread-safe chunked int16 mono FIFO capped to max_samples to bound latency."""

    def __init__(self, max_samples: int) -> None:
        self._lock = threading.Lock()
        self._chunks: Deque[np.ndarray] = collections.deque()
        self._head_offset = 0
        self._size = 0
        self._max_samples = max_samples

    def clear(self) -> None:
        with self._lock:
            self._chunks.clear()
            self._head_offset = 0
            self._size = 0

    def push(self, data: np.ndarray) -> None:
        if data.size == 0:
            return
        arr = np.ascontiguousarray(data, dtype=np.int16)
        with self._lock:
            self._chunks.append(arr)
            self._size += arr.size
            while self._size > self._max_samples and self._chunks:
                excess = self._size - self._max_samples
                head = self._chunks[0]
                avail = head.size - self._head_offset
                if excess >= avail:
                    self._chunks.popleft()
                    self._head_offset = 0
                    self._size -= avail
                else:
                    self._head_offset += excess
                    self._size -= excess

    def pop_into_array(self, out: np.ndarray) -> int:
        out_len = int(out.shape[0])
        written = 0
        with self._lock:
            while written < out_len and self._chunks:
                head = self._chunks[0]
                avail = head.size - self._head_offset
                take = min(avail, out_len - written)
                out[written : written + take] = head[self._head_offset : self._head_offset + take]
                written += take
                self._head_offset += take
                self._size -= take
                if self._head_offset >= head.size:
                    self._chunks.popleft()
                    self._head_offset = 0
        if written < out_len:
            out[written:] = 0
        return written

    def pop_into(self, out_len: int) -> np.ndarray:
        out = np.empty(out_len, dtype=np.int16)
        self.pop_into_array(out)
        return out


class VirtualMicBridge:
    """Continuously streams silence or decoded remote speech into CABLE Input."""

    def __init__(
        self,
        device_substring: str = "CABLE Input",
        gain: float = 1.2,
        logger: Optional[logging.Logger] = None,
        refresh_devices: bool = False,
        on_pcm_16k: Optional[Callable[[np.ndarray], None]] = None,
    ) -> None:
        self.device_substring = device_substring
        self.gain = float(gain)
        self.logger = logger or logging.getLogger("misay.audio")
        self._on_pcm_16k: Optional[Callable[[np.ndarray], None]] = on_pcm_16k

        self._decoder = MsbcDecoder()
        self._resampler: Optional[av.AudioResampler] = None
        self._active_codec: str = "msbc"
        self._active_src_sr: int = MSBC_SR
        self._stream = None
        self._stream_sr = 48000
        self._channels = 2
        self._device_name = ""
        self._api_name = ""
        self._fifo = _SampleFifo(max_samples=48000 // 2)
        self._level_rms: float = 0.0
        self._stream_lock = threading.RLock()
        self._codec_lock = threading.Lock()
        self.open(refresh_devices=refresh_devices)

    @property
    def sample_rate(self) -> int:
        return self._stream_sr

    @property
    def device_name(self) -> str:
        return f"{self._device_name} [{self._api_name}]" if self._device_name else ""

    @property
    def is_open(self) -> bool:
        return self._stream is not None

    def set_gain(self, gain: float) -> None:
        self.gain = max(0.2, min(4.0, float(gain)))

    def set_pcm_16k_callback(self, cb: Optional[Callable[[np.ndarray], None]]) -> None:
        self._on_pcm_16k = cb

    def get_level(self) -> float:
        """Return normalized smoothed output RMS level (0.0..1.0) for VU meter."""
        return float(self._level_rms)

    def reopen(self, refresh_devices: bool = False) -> None:
        with self._stream_lock:
            self.close()
            self.open(refresh_devices=refresh_devices)

    def open(self, refresh_devices: bool = False) -> None:
        import sounddevice as sd

        with self._stream_lock:
            refreshed = False
            if refresh_devices and self._stream is None:
                refreshed = refresh_audio_devices(self.logger)
            candidates = _rank_output_candidates(self.device_substring)
            if not candidates and not refreshed and self._stream is None:
                refresh_audio_devices(self.logger)
                candidates = _rank_output_candidates(self.device_substring)
            if not candidates:
                raise RuntimeError(f"Output audio device matching {self.device_substring!r} not found")

            last_err: Optional[Exception] = None
            for _, idx, dev, api_name in candidates:
                sr = int(round(float(dev["default_samplerate"]))) or 48000
                ch = min(2, max(1, int(dev["max_output_channels"])))
                for try_ch in (ch, 1) if ch == 2 else (1,):
                    try:
                        self._fifo = _SampleFifo(max_samples=sr // 2)
                        self._stream_sr = sr
                        self._channels = try_ch

                        def _callback(outdata, frames, time_info, status):
                            mono = outdata[:, 0]
                            written = self._fifo.pop_into_array(mono)
                            if written == 0:
                                if self._channels > 1:
                                    outdata[:, 1] = 0
                                self._level_rms = self._level_rms * 0.72 if self._level_rms > 1e-4 else 0.0
                                return
                            rms = float(np.sqrt(np.mean(mono.astype(np.float32) ** 2))) / 12000.0
                            level = min(1.0, rms)
                            if level >= self._level_rms:
                                self._level_rms = level
                            else:
                                self._level_rms = self._level_rms * 0.72 + level * 0.28
                            if self._channels > 1:
                                outdata[:, 1] = mono

                        stream = sd.OutputStream(
                            device=idx,
                            samplerate=sr,
                            channels=try_ch,
                            dtype="int16",
                            blocksize=0,
                            callback=_callback,
                        )
                        stream.start()
                        self._stream = stream
                        self._device_name = dev["name"]
                        self._api_name = api_name
                        with self._codec_lock:
                            self._resampler = (
                                av.AudioResampler(format="s16", layout="mono", rate=sr) if sr != MSBC_SR else None
                            )
                        self.logger.info(
                            "Opened virtual mic output [%d] %s (%s) sr=%dHz ch=%d",
                            idx,
                            dev["name"],
                            api_name,
                            sr,
                            try_ch,
                        )
                        return
                    except Exception as exc:
                        last_err = exc
                        self.logger.warning(
                            "Failed opening [%d] %s (%s) sr=%d ch=%d: %r",
                            idx,
                            dev["name"],
                            api_name,
                            sr,
                            try_ch,
                            exc,
                        )
            raise RuntimeError(f"Failed to open any output matching {self.device_substring!r}: {last_err}")

    def start_utterance(self, codec: str = "msbc", src_sr: int = MSBC_SR) -> None:
        with self._codec_lock:
            self._active_codec = str(codec or "msbc").lower()
            self._active_src_sr = max(1000, int(src_sr or MSBC_SR))
            if self._active_codec == "msbc" and self._decoder is not None:
                self._decoder.reset()
            self._resampler = (
                av.AudioResampler(format="s16", layout="mono", rate=self._stream_sr)
                if (av is not None and self._active_src_sr != self._stream_sr)
                else None
            )

    def feed_pcm(self, pcm: np.ndarray, src_sr: int = MSBC_SR, output_to_mic: bool = True) -> bool:
        if pcm is None or pcm.size == 0:
            return False
        samples = np.asarray(pcm, dtype=np.int16).reshape(-1)
        eff_sr = max(1000, int(src_sr or self._active_src_sr or MSBC_SR))
        with self._codec_lock:
            if output_to_mic:
                if eff_sr != self._stream_sr and av is not None and self._resampler is None:
                    self._resampler = av.AudioResampler(format="s16", layout="mono", rate=self._stream_sr)
                resampled = resample_int16(
                    samples,
                    src_sr=eff_sr,
                    dst_sr=self._stream_sr,
                    gain=self.gain,
                    resampler=self._resampler if eff_sr == self._active_src_sr else None,
                )
                self._fifo.push(resampled)
            cb = self._on_pcm_16k
        if cb is not None and eff_sr == 16000:
            try:
                cb(samples)
            except Exception:
                pass
        return True

    def feed_msbc_frame(self, frame_60b: bytes, output_to_mic: bool = True) -> bool:
        with self._codec_lock:
            pcm = self._decoder.decode_packet(frame_60b)
            if pcm is None or pcm.size == 0:
                return False
            if output_to_mic:
                resampled = resample_int16(
                    pcm,
                    src_sr=MSBC_SR,
                    dst_sr=self._stream_sr,
                    gain=self.gain,
                    resampler=self._resampler,
                )
                self._fifo.push(resampled)
            cb = self._on_pcm_16k
        if cb is not None:
            try:
                cb(pcm)
            except Exception:
                pass
        return True

    def end_utterance(self) -> None:
        with self._codec_lock:
            if self._active_codec == "msbc" and self._decoder is not None:
                pcm = self._decoder.flush()
                if pcm is not None and pcm.size > 0:
                    resampled = resample_int16(
                        pcm,
                        src_sr=MSBC_SR,
                        dst_sr=self._stream_sr,
                        gain=self.gain,
                        resampler=self._resampler,
                    )
                    self._fifo.push(resampled)
            if self._resampler is not None:
                tail_frames = self._resampler.resample(None)
                if tail_frames:
                    parts = [f.to_ndarray().reshape(-1).astype(np.int16, copy=False) for f in tail_frames]
                    tail_pcm = np.concatenate(parts) if len(parts) > 1 else parts[0]
                    if tail_pcm.size > 0:
                        self._fifo.push(tail_pcm)

    def play_test_tone(self, duration_s: float = 1.0, freq_hz: float = 440.0, amplitude: float = 0.25) -> None:
        n = int(self._stream_sr * duration_s)
        t = np.arange(n, dtype=np.float32) / float(self._stream_sr)
        wave = np.sin(2.0 * np.pi * float(freq_hz) * t) * float(amplitude) * 32767.0
        # Short 10ms fade in/out to avoid pops
        fade = min(int(self._stream_sr * 0.01), n // 4)
        if fade > 0:
            ramp = np.linspace(0.0, 1.0, fade, dtype=np.float32)
            wave[:fade] *= ramp
            wave[-fade:] *= ramp[::-1]
        self._fifo.push(np.clip(wave, -32768.0, 32767.0).astype(np.int16))

    def close(self) -> None:
        with self._stream_lock:
            if self._stream is not None:
                try:
                    self._stream.stop()
                    self._stream.close()
                except Exception:
                    pass
                self._stream = None
            self._fifo.clear()
            self._level_rms = 0.0
