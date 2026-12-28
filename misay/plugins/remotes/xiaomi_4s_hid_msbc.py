"""Built-in Xiaomi TV 4S (Realtek Bee 2717:32B8) HID-over-GATT mSBC remote profile."""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from misay.audio_bridge import H2_SEQ, MSBC_SYNCWORD
from misay.config import DEFAULT_BUTTON_MAPPINGS
from misay.input_injector import decode_consumer_report
from misay.plugins.remotes.base import RemoteProfile

HID_MSBC_ENABLE_REPORT = 4
HID_MSBC_CONTROL_REPORT = 5
HID_MSBC_AUDIO_REPORTS = (6, 7, 8)
HID_CONSUMER_REPORT = 241
KBD_VOICE_USAGE = 0x3E


class Xiaomi4SHidMsbcProfile(RemoteProfile):
    name = "xiaomi_4s_hid_msbc"
    description = "小米电视 4S 蓝牙语音遥控器（Realtek Bee 2717:32B8，HID-mSBC）"
    priority = 100
    name_keywords = ("小米", "mi rc", "xiaomi")
    hid_service_uuid = 0x1812
    mic_enable_report_id = HID_MSBC_ENABLE_REPORT

    def get_mic_enable_payload(self, enable: bool) -> Tuple[int, bytes]:
        return HID_MSBC_ENABLE_REPORT, bytes([0, 0, 0, 0x80, 1 if enable else 0] + [0] * 15)

    def parse_voice_control(self, rid: Optional[int], raw: bytes) -> Optional[str]:
        if rid == HID_MSBC_CONTROL_REPORT and raw:
            if raw[0] == 1:
                return "down"
            if raw[0] == 0:
                return "up"
        return None

    def extract_audio_frame(
        self, rid: Optional[int], raw: bytes, pending_20b: Dict[int, bytes]
    ) -> Optional[bytes]:
        if not (
            rid in HID_MSBC_AUDIO_REPORTS
            or (len(raw) >= 59 and raw[0] == 0x01 and raw[2] == MSBC_SYNCWORD)
        ):
            return None

        if len(raw) >= 59 and raw[0] == 0x01 and raw[1] in H2_SEQ and raw[2] == MSBC_SYNCWORD:
            return raw[:60]

        if rid in HID_MSBC_AUDIO_REPORTS and len(raw) == 20:
            if rid == 6:
                pending_20b.clear()
                pending_20b[6] = raw
            elif rid == 7 and 6 in pending_20b:
                pending_20b[7] = raw
            elif rid == 8 and 6 in pending_20b and 7 in pending_20b:
                frame = pending_20b[6] + pending_20b[7] + raw
                pending_20b.clear()
                if frame[0] == 0x01 and frame[1] in H2_SEQ and frame[2] == MSBC_SYNCWORD:
                    return frame
            else:
                pending_20b.clear()
        return None

    def parse_non_voice_keys(
        self, rid: Optional[int], rtype: Optional[int], raw: bytes
    ) -> Optional[Tuple[str, Set[str], bool]]:
        if rid == 1 or (rtype == 1 and len(raw) == 8):
            cur_all = {u for u in raw[2:] if u != 0}
            voice_down = KBD_VOICE_USAGE in cur_all
            tokens = {f"kbd:0x{u:02X}" for u in cur_all if u != KBD_VOICE_USAGE}
            return "kbd", tokens, voice_down

        if rid == HID_CONSUMER_REPORT:
            tokens = {f"cc:0x{u:04X}" for u in decode_consumer_report(raw)}
            return "cc", tokens, False

        return None

    def default_button_mappings(self) -> Dict[str, List[str]]:
        return {k: list(v) for k, v in DEFAULT_BUTTON_MAPPINGS.items()}
