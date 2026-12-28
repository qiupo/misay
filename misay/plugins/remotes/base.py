"""Base contract for drop-in Bluetooth voice remote protocol plugins."""

from __future__ import annotations

from abc import ABC, abstractmethod
from typing import Dict, List, Optional, Set, Tuple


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

    def match_advertisement(self, addr_bare: str, local_name: str, target_addr: str) -> bool:
        if target_addr and addr_bare.upper() == target_addr.upper():
            return True
        name_low = (local_name or "").lower()
        return any(kw in name_low for kw in self.name_keywords)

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
