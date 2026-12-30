"""Google Android TV Voice (ATVV v0.4/v1.0) protocol, IMA-ADPCM decoder, and async session controller.

Pure Python + numpy module (zero external BLE dependencies) so it can run in
offline unit tests as well as inside both USB-HCI (Google Bumble) and macOS
CoreBluetooth (bleak) transports.
"""

from __future__ import annotations

import asyncio
import logging
import struct
from dataclasses import dataclass, field
from typing import Awaitable, Callable, List, Optional, Tuple

import numpy as np

# Standard ATVV GATT UUIDs (lowercase canonical 128-bit form)
ATVV_SERVICE_UUID = "ab5e0001-5a21-4f05-bc7d-af01f617b664"
ATVV_TX_UUID = "ab5e0002-5a21-4f05-bc7d-af01f617b664"
ATVV_AUDIO_UUID = "ab5e0003-5a21-4f05-bc7d-af01f617b664"
ATVV_CONTROL_UUID = "ab5e0004-5a21-4f05-bc7d-af01f617b664"

# Standard Bluetooth SIG UUIDs used for multi-remote detection & battery charging state
DIS_SERVICE_UUID = 0x180A
DIS_MODEL_NUMBER_UUID = 0x2A24
DIS_FIRMWARE_REV_UUID = 0x2A26
DIS_PNP_ID_UUID = 0x2A50
BATTERY_LEVEL_STATUS_UUID = 0x2BED

ATVV_GET_CAPS_V10 = bytes([0x0A, 0x01, 0x00, 0x00, 0x03, 0x03])
ATVV_MIC_EXTEND_INTERVAL_S = 2.5

# Standard IMA/DVI-ADPCM quantization tables
_STEP_TABLE: Tuple[int, ...] = (
    7, 8, 9, 10, 11, 12, 13, 14, 16, 17, 19, 21, 23, 25, 28, 31,
    34, 37, 41, 45, 50, 55, 60, 66, 73, 80, 88, 97, 107, 118, 130, 143,
    157, 173, 190, 209, 230, 253, 279, 307, 337, 371, 408, 449, 494, 544, 598, 658,
    724, 796, 876, 963, 1060, 1166, 1282, 1411, 1552, 1707, 1878, 2066, 2272, 2499, 2749, 3024,
    3327, 3660, 4026, 4428, 4871, 5358, 5894, 6484, 7132, 7845, 8630, 9493, 10442, 11487, 12635, 13899,
    15289, 16818, 18500, 20350, 22385, 24623, 27086, 29794, 32767,
)
_INDEX_TABLE: Tuple[int, ...] = (-1, -1, -1, -1, 2, 4, 6, 8)


@dataclass(frozen=True)
class AtvvCapabilities:
    version: int
    codecs: int
    interaction: int
    frame_size: int
    selected_codec: int
    sample_rate: int
    transfer_size: int = 0


@dataclass(frozen=True)
class AtvvControlEvent:
    kind: str  # caps | mic_request | audio_start | audio_stop | audio_sync | mic_open_error | unknown
    opcode: int
    caps: Optional[AtvvCapabilities] = None
    interaction: Optional[int] = None
    codec: Optional[int] = None
    session_id: int = 0
    predictor: int = 0
    step_index: int = 0
    error_code: Optional[int] = None
    raw: bytes = field(default=b"", repr=False)


def parse_atvv_capabilities(raw: bytes) -> Optional[AtvvCapabilities]:
    """Parse ATVV CAPS_RESP (0x0B) supporting v1.0, legacy byte[4] layout, and v0.4."""
    data = bytes(raw)
    if len(data) < 7 or data[0] != 0x0B:
        return None

    version = (data[1] << 8) | data[2]
    if version >= 0x0100:
        codecs = data[3]
        interaction = data[4]
        # Legacy / shifted firmware layout fallback (do not merge reserved bits if 0x02 already set)
        if codecs == 0 and len(data) >= 9 and (data[4] & 0x03) != 0:
            codecs = data[4]
            interaction = 0x03
        elif (codecs & 0x02) == 0 and (data[4] & 0x02) != 0:
            codecs = data[4]
    else:
        if len(data) < 9:
            return None
        codecs = data[4]
        interaction = 0

    if (codecs & 0x02) != 0:
        selected_codec = 0x02
        sample_rate = 16000
    elif (codecs & 0x01) != 0:
        selected_codec = 0x01
        sample_rate = 8000
    else:
        # Unknown/empty mask: reject cleanly rather than decoding garbage
        return None

    advertised_frame = (data[5] << 8) | data[6]
    frame_size = 120 if advertised_frame == 0 else advertised_frame
    transfer_size = ((data[7] << 8) | data[8]) if len(data) >= 9 else 0

    return AtvvCapabilities(
        version=version,
        codecs=codecs,
        interaction=interaction,
        frame_size=frame_size,
        selected_codec=selected_codec,
        sample_rate=sample_rate,
        transfer_size=transfer_size,
    )


def encode_get_caps() -> bytes:
    """Encode ATVV v1.0 GET_CAPS command."""
    return ATVV_GET_CAPS_V10


def encode_mic_open(version: int, codec: int = 0x02) -> bytes:
    """Encode ATVV MIC_OPEN command (v1.0 uses 2B; v0.4 includes codec byte)."""
    if version >= 0x0100:
        return bytes([0x0C, 0x00])
    return bytes([0x0C, 0x00, codec & 0xFF])


def encode_mic_close(version: int, session_id: int = 0) -> bytes:
    """Encode ATVV MIC_CLOSE command (v1.0 includes session_id byte)."""
    if version >= 0x0100:
        return bytes([0x0D, session_id & 0xFF])
    return bytes([0x0D])


def encode_mic_extend(version: int, session_id: int = 0) -> Optional[bytes]:
    """Encode ATVV v1.0 MIC_EXTEND keepalive (0x0E); returns None for pre-v1.0."""
    if version < 0x0100:
        return None
    return bytes([0x0E, session_id & 0xFF])


def parse_atvv_control(raw: bytes) -> Optional[AtvvControlEvent]:
    """Parse an ATVV control channel (AB5E0004) notification packet."""
    data = bytes(raw)
    if not data:
        return None
    opcode = data[0]

    if opcode == 0x0B:
        caps = parse_atvv_capabilities(data)
        if caps is None:
            return None
        return AtvvControlEvent(kind="caps", opcode=opcode, caps=caps, raw=data)

    if opcode == 0x08:
        return AtvvControlEvent(kind="mic_request", opcode=opcode, raw=data)

    if opcode == 0x04:
        interaction = data[1] if len(data) >= 2 else None
        codec = data[2] if len(data) >= 3 else None
        session_id = data[3] if len(data) >= 4 else 0
        return AtvvControlEvent(
            kind="audio_start",
            opcode=opcode,
            interaction=interaction,
            codec=codec,
            session_id=session_id,
            raw=data,
        )

    if opcode == 0x00:
        return AtvvControlEvent(kind="audio_stop", opcode=opcode, raw=data)

    if opcode == 0x0A:
        if len(data) < 7:
            return None
        predictor = struct.unpack(">h", data[4:6])[0]
        step_index = data[6]
        return AtvvControlEvent(
            kind="audio_sync",
            opcode=opcode,
            predictor=predictor,
            step_index=step_index,
            raw=data,
        )

    if opcode == 0x0C:
        err_code = data[1] if len(data) >= 2 else None
        return AtvvControlEvent(
            kind="mic_open_error",
            opcode=opcode,
            error_code=err_code,
            raw=data,
        )

    return AtvvControlEvent(kind="unknown", opcode=opcode, raw=data)


def parse_battery_level_status(raw: bytes) -> Optional[str]:
    """Decode Bluetooth SIG Battery Level Status (0x2BED) power state.

    Returns 'charging', 'external_power', 'on_battery', 'unknown', or None if malformed.
    """
    data = bytes(raw)
    if len(data) < 3:
        return None
    power_state = data[1] | (data[2] << 8)
    battery_present = (power_state & 0x0001) == 0x0001
    if not battery_present:
        return "unknown"

    wired_ext = (power_state >> 1) & 0x0003
    wireless_ext = (power_state >> 3) & 0x0003
    charge_state = (power_state >> 5) & 0x0003

    if charge_state == 0x0001:
        return "charging"
    if wired_ext == 0x0001 or wireless_ext == 0x0001:
        return "external_power"
    if wired_ext == 0 and wireless_ext == 0:
        return "on_battery"
    return "unknown"


class ImaAdpcmDecoder:
    """Stateful IMA/DVI-ADPCM decoder (default high-nibble-first for RC001/RC003)."""

    def __init__(self, low_nibble_first: bool = False) -> None:
        self.low_nibble_first = bool(low_nibble_first)
        self.predictor: int = 0
        self.step_index: int = 0

    def reset(self, predictor: int = 0, step_index: int = 0) -> None:
        self.predictor = max(-32768, min(32767, int(predictor)))
        self.step_index = max(0, min(88, int(step_index)))

    def _decode_nibble(self, nibble: int) -> int:
        step = _STEP_TABLE[self.step_index]
        diff = step >> 3
        if nibble & 1:
            diff += step >> 2
        if nibble & 2:
            diff += step >> 1
        if nibble & 4:
            diff += step

        pred = self.predictor - diff if (nibble & 8) else self.predictor + diff
        if pred > 32767:
            pred = 32767
        elif pred < -32768:
            pred = -32768
        self.predictor = pred

        idx = self.step_index + _INDEX_TABLE[nibble & 7]
        if idx > 88:
            idx = 88
        elif idx < 0:
            idx = 0
        self.step_index = idx
        return pred

    def decode(self, data: bytes) -> np.ndarray:
        if not data:
            return np.zeros(0, dtype=np.int16)
        out = np.empty(len(data) * 2, dtype=np.int16)
        low_first = self.low_nibble_first
        pos = 0
        for b in data:
            if low_first:
                out[pos] = self._decode_nibble(b & 0x0F)
                out[pos + 1] = self._decode_nibble((b >> 4) & 0x0F)
            else:
                out[pos] = self._decode_nibble((b >> 4) & 0x0F)
                out[pos + 1] = self._decode_nibble(b & 0x0F)
            pos += 2
        return out


class PcmSmoother:
    """Cross-chunk 3-point [1, 2, 1] / 4 smoother to tame ADPCM step noise."""

    def __init__(self, enabled: bool = True) -> None:
        self.enabled = bool(enabled)
        self._prev1: Optional[int] = None
        self._prev2: Optional[int] = None

    def reset(self) -> None:
        self._prev1 = None
        self._prev2 = None

    def process(self, samples: np.ndarray) -> np.ndarray:
        if samples.size == 0 or not self.enabled:
            return samples.astype(np.int16, copy=False)
        out = np.empty(samples.size, dtype=np.int16)
        prev1 = self._prev1
        prev2 = self._prev2
        for i in range(samples.size):
            x2 = int(samples[i])
            if prev2 is not None and prev1 is not None:
                val = (prev2 + 2 * prev1 + x2) >> 2
                if val > 32767:
                    val = 32767
                elif val < -32768:
                    val = -32768
                out[i] = val
            else:
                out[i] = x2
            prev2 = prev1
            prev1 = x2
        self._prev1 = prev1
        self._prev2 = prev2
        return out


class AtvvAudioStreamDecoder:
    """Packet reassembler and decoder supporting plain frames and 6B-headered frames."""

    def __init__(
        self,
        frame_size: int = 120,
        low_nibble_first: bool = False,
        smooth: bool = True,
    ) -> None:
        self.frame_size = max(1, int(frame_size))
        self.decoder = ImaAdpcmDecoder(low_nibble_first=low_nibble_first)
        self.smoother = PcmSmoother(enabled=smooth)
        self._pending = bytearray()
        self._probe_buf = bytearray()
        self._frame_format_probed = False
        self._header_mode = False
        self._waiting_resync = False
        self._pending_sync: Optional[Tuple[int, int]] = None
        self.frames_decoded = 0

    @property
    def header_mode(self) -> bool:
        return self._header_mode

    @property
    def pending_bytes(self) -> int:
        return len(self._pending) + len(self._probe_buf)

    def reset_stream(
        self,
        frame_size: Optional[int] = None,
        low_nibble_first: Optional[bool] = None,
    ) -> int:
        discarded = self.pending_bytes
        if frame_size is not None and int(frame_size) > 0:
            self.frame_size = int(frame_size)
        if low_nibble_first is not None:
            self.decoder.low_nibble_first = bool(low_nibble_first)
        self.decoder.reset(0, 0)
        self.smoother.reset()
        self._pending.clear()
        self._probe_buf.clear()
        self._frame_format_probed = False
        self._header_mode = False
        self._waiting_resync = False
        self._pending_sync = None
        return discarded

    def apply_sync(self, predictor: int, step_index: int) -> int:
        """Discard any partial frame tail and queue decoder state reset for next frame."""
        discarded = len(self._pending) + len(self._probe_buf)
        self._pending.clear()
        self._probe_buf.clear()
        self._waiting_resync = False
        self._pending_sync = (int(predictor), int(step_index))
        self.smoother.reset()
        return discarded

    def _decode_complete_frames(self, buf: bytearray) -> Tuple[np.ndarray, int]:
        wire_size = self.frame_size + 6 if self._header_mode else self.frame_size
        count = len(buf) // wire_size
        if count == 0:
            return np.zeros(0, dtype=np.int16), 0

        chunks: List[np.ndarray] = []
        for _ in range(count):
            raw_frame = bytes(buf[:wire_size])
            del buf[:wire_size]
            if self._header_mode and len(raw_frame) == self.frame_size + 6:
                pred = struct.unpack(">h", raw_frame[3:5])[0]
                step = raw_frame[5]
                payload = raw_frame[6:]
                self._pending_sync = None
                self.decoder.reset(pred, step)
                self.smoother.reset()
            else:
                payload = raw_frame
                if self._pending_sync is not None:
                    pred, step = self._pending_sync
                    self._pending_sync = None
                    self.decoder.reset(pred, step)
                    self.smoother.reset()

            pcm = self.decoder.decode(payload)
            if pcm.size > 0:
                chunks.append(self.smoother.process(pcm))
            self.frames_decoded += 1

        if not chunks:
            return np.zeros(0, dtype=np.int16), count
        return (np.concatenate(chunks) if len(chunks) > 1 else chunks[0]), count

    def feed(self, data: bytes) -> Tuple[np.ndarray, int]:
        """Feed an incoming AB5E0003 notification payload; returns (pcm_int16, frame_count)."""
        if not data or self._waiting_resync:
            return np.zeros(0, dtype=np.int16), 0

        if not self._frame_format_probed:
            self._probe_buf.extend(data)
            plain = self.frame_size
            headered = plain + 6
            cur_len = len(self._probe_buf)
            if cur_len < plain:
                return np.zeros(0, dtype=np.int16), 0

            if cur_len == headered or (cur_len % headered == 0 and cur_len % plain != 0):
                self._header_mode = True
            elif cur_len % plain == 0:
                self._header_mode = False
            elif cur_len < headered:
                # Could still be accumulating a partial 6B-headered frame or split packet.
                return np.zeros(0, dtype=np.int16), 0
            else:
                # If neither matches cleanly, wait for next AUDIO_SYNC rather than corrupting alignment.
                self._probe_buf.clear()
                self._waiting_resync = True
                return np.zeros(0, dtype=np.int16), 0

            self._frame_format_probed = True
            self._pending.extend(self._probe_buf)
            self._probe_buf.clear()
        else:
            self._pending.extend(data)

        return self._decode_complete_frames(self._pending)


class AtvvSessionController:
    """Shared async ATVV handshake, MIC_EXTEND keepalive, and audio decoding controller."""

    def __init__(
        self,
        write_tx: Callable[[bytes], Awaitable[None]],
        on_caps: Optional[Callable[[AtvvCapabilities], None]] = None,
        on_stream_start: Optional[Callable[[int, int], Awaitable[None] | None]] = None,
        on_pcm: Optional[Callable[[np.ndarray, int, int], None]] = None,
        on_stream_stop: Optional[Callable[[str], Awaitable[None] | None]] = None,
        logger: Optional[logging.Logger] = None,
        low_nibble_first: bool = False,
        smooth_pcm: bool = True,
        caps_retry_delays_s: Tuple[float, ...] = (1.5, 3.0),
        extend_interval_s: float = ATVV_MIC_EXTEND_INTERVAL_S,
    ) -> None:
        self._write_tx = write_tx
        self._on_caps = on_caps
        self._on_stream_start = on_stream_start
        self._on_pcm = on_pcm
        self._on_stream_stop = on_stream_stop
        self.logger = logger or logging.getLogger("misay.atvv")
        self._caps_retry_delays_s = caps_retry_delays_s
        self._extend_interval_s = max(0.05, float(extend_interval_s))

        self.capabilities: Optional[AtvvCapabilities] = None
        self.protocol_version: int = 0x0100
        self.selected_codec: int = 0x02
        self.sample_rate: int = 16000
        self.session_id: int = 0
        self.streaming: bool = False
        self.caps_ready: bool = False
        self._mic_open_pending: bool = False
        self._closed: bool = False

        self.stream_decoder = AtvvAudioStreamDecoder(
            frame_size=120,
            low_nibble_first=low_nibble_first,
            smooth=smooth_pcm,
        )
        self._caps_task: Optional[asyncio.Task] = None
        self._extend_task: Optional[asyncio.Task] = None

    def set_low_nibble_first(self, enabled: bool) -> None:
        self.stream_decoder.decoder.low_nibble_first = bool(enabled)

    async def start(self) -> None:
        """Initiate ATVV handshake by sending GET_CAPS with bounded retry."""
        if self._closed:
            return
        self._cancel_task("_caps_task")
        await self._send_get_caps("initial")

        async def _retry_loop() -> None:
            for idx, delay in enumerate(self._caps_retry_delays_s, start=1):
                await asyncio.sleep(delay)
                if self._closed or self.caps_ready:
                    return
                await self._send_get_caps(f"retry-{idx}")

        self._caps_task = asyncio.create_task(_retry_loop())

    async def _send_get_caps(self, reason: str) -> None:
        try:
            await self._write_tx(encode_get_caps())
            self.logger.info("ATVV GET_CAPS sent (%s)", reason)
        except Exception as exc:
            self.logger.warning("ATVV GET_CAPS failed (%s): %r", reason, exc)

    async def _send_mic_open(self, reason: str) -> None:
        payload = encode_mic_open(self.protocol_version, self.selected_codec)
        try:
            await self._write_tx(payload)
            self.logger.info("ATVV MIC_OPEN %s (%s)", payload.hex(" "), reason)
        except Exception as exc:
            self.logger.warning("ATVV MIC_OPEN failed (%s): %r", reason, exc)

    async def _send_mic_close(self, reason: str) -> None:
        payload = encode_mic_close(self.protocol_version, self.session_id)
        try:
            await self._write_tx(payload)
            self.logger.info("ATVV MIC_CLOSE %s (%s)", payload.hex(" "), reason)
        except Exception as exc:
            self.logger.warning("ATVV MIC_CLOSE failed (%s): %r", reason, exc)

    def _cancel_task(self, attr: str) -> None:
        task: Optional[asyncio.Task] = getattr(self, attr, None)
        if task is not None and not task.done():
            task.cancel()
        setattr(self, attr, None)

    def _start_extend_loop(self) -> None:
        self._cancel_task("_extend_task")
        payload = encode_mic_extend(self.protocol_version, self.session_id)
        if payload is None:
            return
        sid = self.session_id

        async def _loop() -> None:
            try:
                while not self._closed and self.streaming and self.session_id == sid:
                    await asyncio.sleep(self._extend_interval_s)
                    if self._closed or not self.streaming or self.session_id != sid:
                        break
                    try:
                        await self._write_tx(payload)
                        self.logger.debug("ATVV MIC_EXTEND %s", payload.hex(" "))
                    except Exception as exc:
                        self.logger.warning("ATVV MIC_EXTEND failed: %r", exc)
                        break
            except asyncio.CancelledError:
                pass

        self._extend_task = asyncio.create_task(_loop())

    @staticmethod
    async def _maybe_await(res) -> None:
        if asyncio.iscoroutine(res) or isinstance(res, asyncio.Future):
            await res

    async def on_control_notify(self, raw: bytes) -> Optional[AtvvControlEvent]:
        """Handle an AB5E0004 control notification."""
        if self._closed:
            return None
        ev = parse_atvv_control(raw)
        if ev is None:
            self.logger.warning("ATVV control packet malformed/short: %s", bytes(raw).hex(" "))
            return None

        if ev.kind == "caps" and ev.caps is not None:
            self.capabilities = ev.caps
            self.protocol_version = ev.caps.version
            self.selected_codec = ev.caps.selected_codec
            self.sample_rate = ev.caps.sample_rate
            self.caps_ready = True
            self._cancel_task("_caps_task")
            self.stream_decoder.reset_stream(frame_size=ev.caps.frame_size)
            self.logger.info(
                "ATVV CAPS_OK version=0x%04X codecs=0x%02X frame=%dB sr=%dHz",
                ev.caps.version,
                ev.caps.codecs,
                ev.caps.frame_size,
                ev.caps.sample_rate,
            )
            if self._on_caps is not None:
                self._on_caps(ev.caps)
            if self._mic_open_pending:
                self._mic_open_pending = False
                await self._send_mic_open("deferred_after_caps")
            return ev

        if ev.kind == "mic_request":
            if self.caps_ready:
                await self._send_mic_open("mic_request")
            else:
                self._mic_open_pending = True
                self.logger.info("ATVV MIC_REQUEST deferred until CAPS_RESP")
            return ev

        if ev.kind == "audio_start":
            # Tolerate remotes that emit AUDIO_START directly without a preceding 0x08.
            self._mic_open_pending = False
            if ev.codec is not None:
                if ev.codec == 0x02:
                    self.selected_codec = 0x02
                    self.sample_rate = 16000
                elif ev.codec == 0x01:
                    self.selected_codec = 0x01
                    self.sample_rate = 8000
            self.session_id = ev.session_id
            frame_sz = self.capabilities.frame_size if self.capabilities else self.stream_decoder.frame_size
            self.stream_decoder.reset_stream(frame_size=frame_sz)
            was_streaming = self.streaming
            self.streaming = True
            self._start_extend_loop()
            self.logger.info(
                "ATVV AUDIO_START session=%d sr=%dHz codec=0x%02X",
                self.session_id,
                self.sample_rate,
                self.selected_codec,
            )
            if not was_streaming and self._on_stream_start is not None:
                await self._maybe_await(self._on_stream_start(self.session_id, self.sample_rate))
            return ev

        if ev.kind == "audio_sync":
            if self.streaming:
                discarded = self.stream_decoder.apply_sync(ev.predictor, ev.step_index)
                self.logger.debug(
                    "ATVV AUDIO_SYNC pred=%d step=%d discarded=%dB",
                    ev.predictor,
                    ev.step_index,
                    discarded,
                )
            return ev

        if ev.kind == "audio_stop":
            was_streaming = self.streaming
            self.streaming = False
            self._mic_open_pending = False
            self._cancel_task("_extend_task")
            self.stream_decoder.reset_stream()
            await self._send_mic_close("audio_stop")
            if was_streaming and self._on_stream_stop is not None:
                await self._maybe_await(self._on_stream_stop("audio_stop"))
            return ev

        if ev.kind == "mic_open_error":
            self.logger.warning("ATVV MIC_OPEN_ERROR code=%s", ev.error_code)
            if self.streaming:
                await self.force_stop("mic_open_error")
            return ev

        self.logger.debug("ATVV CTL_UNKNOWN op=0x%02X len=%d", ev.opcode, len(ev.raw))
        return ev

    def on_audio_notify(self, raw: bytes) -> Tuple[np.ndarray, int]:
        """Handle an AB5E0003 audio notification (synchronous fast path)."""
        if self._closed or not self.streaming:
            return np.zeros(0, dtype=np.int16), 0
        pcm, frames = self.stream_decoder.feed(bytes(raw))
        if pcm.size > 0 and self._on_pcm is not None:
            self._on_pcm(pcm, self.sample_rate, frames)
        return pcm, frames

    async def force_stop(self, reason: str, send_close: bool = True) -> None:
        """Stop an active voice session and optionally send MIC_CLOSE."""
        was_streaming = self.streaming
        self.streaming = False
        self._mic_open_pending = False
        self._cancel_task("_extend_task")
        self.stream_decoder.reset_stream()
        if send_close:
            await self._send_mic_close(reason)
        if was_streaming and self._on_stream_stop is not None:
            await self._maybe_await(self._on_stream_stop(reason))

    async def close(self, send_close: bool = False) -> None:
        """Tear down timers and active streaming state cleanly."""
        self._closed = True
        self._cancel_task("_caps_task")
        self._cancel_task("_extend_task")
        was_streaming = self.streaming
        self.streaming = False
        self._mic_open_pending = False
        self.stream_decoder.reset_stream()
        if send_close and was_streaming:
            await self._send_mic_close("close")
        if was_streaming and self._on_stream_stop is not None:
            await self._maybe_await(self._on_stream_stop("close"))
