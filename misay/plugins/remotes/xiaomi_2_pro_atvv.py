"""Built-in Xiaomi Bluetooth Voice Remote 2 Pro (RC003 / ARN9) HID + ATVV IMA-ADPCM profile."""

from __future__ import annotations

from typing import Set

from misay.atvv_protocol import ATVV_SERVICE_UUID
from misay.plugins.remotes.xiaomi_2_atvv import _XiaomiAtvvHidBase


class Xiaomi2ProAtvvProfile(_XiaomiAtvvHidBase):
    name = "xiaomi_2_pro_atvv"
    description = "小米蓝牙遥控器 2 Pro（RC003 / ARN9，HID 13 键 + ATVV IMA-ADPCM + Type-C 充电态）"
    priority = 104
    name_keywords = ("小米", "mi rc", "xiaomi", "rc003", "arn9")
    dis_model_keywords = ("RC003", "ARN9")

    model_id = "xiaomi_2_pro"
    model_label = "小米蓝牙遥控器 2 Pro"
    hardware_code = "RC003"
    layout_id = "xiaomi_2_pro"
    supports_charging_status = True
    power_source = "内置 300mAh 锂电池 · Type-C 充电"
    pairing_hint = "靠近设备，同时按住左列「主页键 + 菜单键」3–5 秒至顶部指示灯闪烁"

    def uses_low_nibble_first_adpcm(self, dis_model: str = "", device_name: str = "") -> bool:
        dis_up = (dis_model or "").upper()
        name_up = (device_name or "").upper()
        return ("ARN9" in dis_up) or ("ARN9" in name_up)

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
        if "RC003" in dis_up:
            return 100
        if "ARN9" in dis_up or "arn9" in name_low:
            return 95
        if "2 pro" in name_low or "2pro" in name_low:
            return 92
        return 0
