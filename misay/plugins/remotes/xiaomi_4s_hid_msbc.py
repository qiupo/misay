"""Built-in Xiaomi TV 4S (Realtek Bee 2717:32B8) HID-over-GATT mSBC remote profile."""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from misay.atvv_protocol import ATVV_SERVICE_UUID
from misay.audio_bridge import H2_SEQ, MSBC_SYNCWORD
from misay.config import DEFAULT_BUTTON_MAPPINGS
from misay.hid_report_map import HidReportMap
from misay.input_injector import decode_consumer_report
from misay.plugins.remotes.base import RemoteProfile

HID_MSBC_ENABLE_REPORT = 4
HID_MSBC_CONTROL_REPORT = 5
HID_MSBC_AUDIO_REPORTS = (6, 7, 8)
HID_CONSUMER_REPORT = 241
KBD_VOICE_USAGE = 0x3E

_XIAOMI_4S_PRIMARY_TOKENS: Tuple[str, ...] = (
    "kbd:0x52",  # 上
    "kbd:0x51",  # 下
    "kbd:0x50",  # 左
    "kbd:0x4F",  # 右
    "kbd:0x28",  # 确认
    "kbd:0xF1",  # 返回
    "kbd:0x4A",  # 主页
    "kbd:0x65",  # 菜单
    "kbd:0x80",  # 音量+
    "kbd:0x81",  # 音量-
    "kbd:0x66",  # 电源
)


class Xiaomi4SHidMsbcProfile(RemoteProfile):
    name = "xiaomi_4s_hid_msbc"
    description = "小米电视 4S 蓝牙语音遥控器（Realtek Bee 2717:32B8，HID-mSBC）"
    priority = 100
    name_keywords = ("小米", "mi rc", "xiaomi")
    hid_service_uuid = 0x1812
    mic_enable_report_id = HID_MSBC_ENABLE_REPORT

    model_id = "xiaomi_4s"
    model_label = "小米电视 4S 遥控器"
    hardware_code = "2717:32B8"
    layout_id = "xiaomi_4s"
    voice_protocol = "hid_msbc"
    atvv_service_uuid = ""
    dis_model_keywords = ()
    supports_toggle_mic = True
    supports_always_on_mic = True
    supports_acoustic_gestures = True
    supports_charging_status = False
    button_count = 12
    power_source = "7 号电池 × 2"
    pairing_hint = "同时按住横排「主页键 + 菜单键」约 2 秒进入配对"
    primary_button_tokens = _XIAOMI_4S_PRIMARY_TOKENS

    def __init__(self) -> None:
        self._report_map: Optional[HidReportMap] = None

    def configure_hid_report_map(self, raw_report_map: bytes) -> None:
        parsed = HidReportMap.parse(raw_report_map)
        if parsed.keyboard_report_ids or parsed.consumer_reports:
            self._report_map = parsed

    def match_gatt(
        self,
        service_uuids: Set[str],
        dis_model: str = "",
        device_name: str = "",
    ) -> int:
        norm = {str(u).lower() for u in service_uuids}
        has_hid = (
            "00001812-0000-1000-8000-00805f9b34fb" in norm
            or "1812" in norm
        )
        has_atvv = ATVV_SERVICE_UUID in norm
        if has_hid and not has_atvv:
            return 80
        return 0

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
        is_kbd = rid == 1 or (
            self._report_map is not None and self._report_map.is_keyboard_report(rid)
        )
        if is_kbd or (rtype == 1 and len(raw) == 8):
            cur_all = {u for u in raw[2:] if u != 0}
            voice_down = KBD_VOICE_USAGE in cur_all
            tokens = {f"kbd:0x{u:02X}" for u in cur_all if u != KBD_VOICE_USAGE}
            return "kbd", tokens, voice_down

        if rid == HID_CONSUMER_REPORT:
            tokens = {f"cc:0x{u:04X}" for u in decode_consumer_report(raw)}
            return "cc", tokens, False

        if self._report_map is not None and self._report_map.is_consumer_report(rid):
            decoded = self._report_map.decode_consumer(rid, raw)
            if decoded is not None:
                return "cc", {f"cc:0x{u:04X}" for u in decoded}, False

        return None

    def default_button_mappings(self) -> Dict[str, List[str]]:
        return {k: list(v) for k, v in DEFAULT_BUTTON_MAPPINGS.items()}
