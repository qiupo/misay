"""Built-in Xiaomi Bluetooth Voice Remote 2 (RC001) HID + ATVV IMA-ADPCM profile."""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from misay.atvv_protocol import ATVV_SERVICE_UUID
from misay.config import DEFAULT_BUTTON_MAPPINGS
from misay.hid_report_map import HidReportMap, decode_consumer_fallback
from misay.plugins.remotes.base import RemoteProfile

KBD_VOICE_USAGE = 0x3E
HID_CONSUMER_REPORT_4S = 241

XIAOMI_2_PRIMARY_TOKENS: Tuple[str, ...] = (
    "kbd:0x52",  # 上
    "kbd:0x51",  # 下
    "kbd:0x50",  # 左
    "kbd:0x4F",  # 右
    "kbd:0x28",  # 确认
    "kbd:0xF1",  # 返回
    "kbd:0x4A",  # 主页
    "kbd:0x65",  # 菜单
    "kbd:0x35",  # TV / 直播
    "kbd:0x80",  # 音量+
    "kbd:0x81",  # 音量-
    "kbd:0x66",  # 电源
)


class _XiaomiAtvvHidBase(RemoteProfile):
    """Shared HID Keyboard (13-key incl. TV 0x35) + Consumer parser for RC001/RC003."""

    hid_service_uuid = 0x1812
    mic_enable_report_id = -1  # ATVV uses AB5E0002 TX commands, never HID Report 4
    voice_protocol = "atvv"
    atvv_service_uuid = ATVV_SERVICE_UUID
    supports_toggle_mic = False
    supports_always_on_mic = False
    supports_acoustic_gestures = False
    button_count = 13
    primary_button_tokens = XIAOMI_2_PRIMARY_TOKENS

    def __init__(self) -> None:
        self._report_map: Optional[HidReportMap] = None

    def configure_hid_report_map(self, raw_report_map: bytes) -> None:
        parsed = HidReportMap.parse(raw_report_map)
        if parsed.keyboard_report_ids or parsed.consumer_reports:
            self._report_map = parsed

    def get_mic_enable_payload(self, enable: bool) -> Tuple[int, bytes]:
        # ATVV remotes are opened by remote START_SEARCH (0x08) -> host MIC_OPEN (0x0C).
        return -1, b""

    def parse_voice_control(self, rid: Optional[int], raw: bytes) -> Optional[str]:
        return None

    def extract_audio_frame(
        self, rid: Optional[int], raw: bytes, pending_20b: Dict[int, bytes]
    ) -> Optional[bytes]:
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

        if self._report_map is not None and self._report_map.is_consumer_report(rid):
            decoded = self._report_map.decode_consumer(rid, raw)
            if decoded is not None:
                return "cc", {f"cc:0x{u:04X}" for u in decoded}, False

        if rid == HID_CONSUMER_REPORT_4S or (
            rid is not None and rid != 1 and rtype == 1 and len(raw) in (2, 3, 4)
        ):
            usages = decode_consumer_fallback(raw)
            return "cc", {f"cc:0x{u:04X}" for u in usages}, False

        return None

    def default_button_mappings(self) -> Dict[str, List[str]]:
        out = {k: list(v) for k, v in DEFAULT_BUTTON_MAPPINGS.items()}
        out.setdefault("kbd:0x35", ["vol_mute"])
        return out


class Xiaomi2AtvvProfile(_XiaomiAtvvHidBase):
    name = "xiaomi_2_atvv"
    description = "小米蓝牙遥控器 2（RC001，HID 13 键 + ATVV IMA-ADPCM）"
    priority = 105
    name_keywords = ("小米", "mi rc", "xiaomi", "rc001", "arn9")
    dis_model_keywords = ("RC001",)

    model_id = "xiaomi_2"
    model_label = "小米蓝牙遥控器 2"
    hardware_code = "RC001"
    layout_id = "xiaomi_2"
    supports_charging_status = False
    power_source = "7 号电池 × 2"
    pairing_hint = "靠近设备，同时按住左列「主页键 + 菜单键」3–5 秒至顶部指示灯闪烁"

    def match_gatt(
        self,
        service_uuids: Set[str],
        dis_model: str = "",
        device_name: str = "",
    ) -> int:
        norm = {str(u).lower() for u in service_uuids}
        if ATVV_SERVICE_UUID not in norm:
            return 0
        dis_up = (dis_model or "").strip().upper()
        name_low = (device_name or "").strip().lower()
        if "RC001" in dis_up:
            return 100
        if ("remote 2" in name_low or "遥控器2" in name_low or "遥控器 2" in name_low) and "pro" not in name_low:
            return 90
        return 70
