"""Template for a custom Bluetooth voice remote profile plugin.

Drop a copy (without leading underscore, e.g. my_remote.py) into:
  %LOCALAPPDATA%\\Misay\\plugins\\remotes\\

Restart Misay.exe — your profile loads automatically with priority < 100.
"""

from __future__ import annotations

from typing import Dict, List, Optional, Set, Tuple

from misay.plugins.remotes.base import RemoteProfile


class _ExampleRemoteProfile(RemoteProfile):
    name = "example_custom_remote"
    description = "示例：自定义蓝牙语音遥控器协议插件"
    priority = 50  # Lower than built-in 100 to take precedence.
    name_keywords = ("my remote",)
    hid_service_uuid = 0x1812
    mic_enable_report_id = 4

    def get_mic_enable_payload(self, enable: bool) -> Tuple[int, bytes]:
        return 4, bytes([0, 0, 0, 0x80, 1 if enable else 0] + [0] * 15)

    def parse_voice_control(self, rid: Optional[int], raw: bytes) -> Optional[str]:
        if rid == 5 and raw:
            return "down" if raw[0] == 1 else ("up" if raw[0] == 0 else None)
        return None

    def extract_audio_frame(
        self, rid: Optional[int], raw: bytes, pending_20b: Dict[int, bytes]
    ) -> Optional[bytes]:
        return None

    def parse_non_voice_keys(
        self, rid: Optional[int], rtype: Optional[int], raw: bytes
    ) -> Optional[Tuple[str, Set[str], bool]]:
        return None

    def default_button_mappings(self) -> Dict[str, List[str]]:
        return {}
