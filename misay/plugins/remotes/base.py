"""Base contract for drop-in Bluetooth voice remote protocol plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Any, Dict, List, Optional, Set, Tuple


class RemoteProfile(ABC):
    """Subclass this in %LOCALAPPDATA%\\Misay\\plugins\\remotes\\<name>.py to support a new remote."""

    name: str = "unnamed_remote_profile"
    description: str = ""
    priority: int = 100  # Lower runs first; use <100 in user plugins to override built-ins.
    source: str = "builtin"
    path: str = "builtin"
    name_keywords: Tuple[str, ...] = ()
    hid_service_uuid: int = 0x1812
    mic_enable_report_id: int = 4

    # Multi-remote metadata & capability flags (safe defaults preserve legacy user plugins)
    model_id: str = ""
    model_label: str = ""
    hardware_code: str = ""
    layout_id: str = ""
    voice_protocol: str = "hid_msbc"  # "hid_msbc" | "atvv"
    atvv_service_uuid: str = ""
    dis_model_keywords: Tuple[str, ...] = ()
    supports_toggle_mic: bool = True
    supports_always_on_mic: bool = True
    supports_acoustic_gestures: bool = True
    supports_charging_status: bool = False
    button_count: int = 12
    power_source: str = ""
    pairing_hint: str = "同时按住「主页键 + 菜单键」约 2–5 秒进入配对"
    primary_button_tokens: Tuple[str, ...] = ()

    def match_advertisement(self, addr_bare: str, local_name: str, target_addr: str) -> bool:
        if target_addr and addr_bare.upper() == target_addr.upper():
            return True
        name_low = (local_name or "").lower()
        return any(kw in name_low for kw in self.name_keywords)

    def match_gatt(
        self,
        service_uuids: Set[str],
        dis_model: str = "",
        device_name: str = "",
    ) -> int:
        """Score how well this profile matches the connected remote's GATT services & identity.

        Higher score wins; return 0 when incompatible.
        """
        hid_short = f"{self.hid_service_uuid:04x}"
        hid_full = f"0000{hid_short}-0000-1000-8000-00805f9b34fb"
        norm = {str(u).lower() for u in service_uuids}
        if hid_full in norm or hid_short in norm:
            return 10
        return 0

    def configure_hid_report_map(self, raw_report_map: bytes) -> None:
        """Optional hook receiving raw 0x2A4B HID Report Map descriptor bytes."""
        return None

    def uses_low_nibble_first_adpcm(self, dis_model: str = "", device_name: str = "") -> bool:
        """Return True if an ATVV remote firmware encodes IMA-ADPCM low-nibble-first."""
        return False

    def describe_capabilities(self) -> Dict[str, Any]:
        return {
            "voice_protocol": self.voice_protocol,
            "supports_toggle_mic": bool(self.supports_toggle_mic),
            "supports_always_on_mic": bool(self.supports_always_on_mic),
            "supports_acoustic_gestures": bool(self.supports_acoustic_gestures),
            "supports_charging_status": bool(self.supports_charging_status),
            "button_count": int(self.button_count),
            "power_source": self.power_source,
            "pairing_hint": self.pairing_hint,
            "primary_button_tokens": list(self.primary_button_tokens),
        }

    def describe_catalog_entry(self) -> Dict[str, Any]:
        return {
            "model_id": self.model_id or self.name,
            "name": self.name,
            "label": self.model_label or self.description or self.name,
            "hardware_code": self.hardware_code,
            "layout_id": self.layout_id or self.model_id or "xiaomi_4s",
            "voice_protocol": self.voice_protocol,
            "button_count": int(self.button_count),
            "power_source": self.power_source,
            "pairing_hint": self.pairing_hint,
            "default_mappings": self.default_button_mappings(),
            "capabilities": self.describe_capabilities(),
        }

    @abstractmethod
    def get_mic_enable_payload(self, enable: bool) -> Tuple[int, bytes]:
        """Return (report_id, payload_bytes) to turn the remote microphone on or off."""

    @abstractmethod
    def parse_voice_control(self, rid: Optional[int], raw: bytes) -> Optional[str]:
        """Return 'down', 'up', or None for a voice control notification."""

    @abstractmethod
    def extract_audio_frame(
        self, rid: Optional[int], raw: bytes, pending_20b: Dict[int, bytes]
    ) -> Optional[bytes]:
        """Extract a complete H2-framed 60B mSBC packet (or None if incomplete/not audio)."""

    @abstractmethod
    def parse_non_voice_keys(
        self, rid: Optional[int], rtype: Optional[int], raw: bytes
    ) -> Optional[Tuple[str, Set[str], bool]]:
        """Parse a non-audio HID key report.

        Returns (group_key, active_tokens, voice_key_down), or None if report is unrelated.
        Example: ('kbd', {'kbd:0x28'}, False) or ('cc', {'cc:0x00E9'}, False).
        """

    def default_button_mappings(self) -> Dict[str, List[str]]:
        return {}
