"""Template for a custom Bluetooth controller firmware/quirk plugin.

Drop a copy (without leading underscore, e.g. my_dongle.py) into:
  %LOCALAPPDATA%\\Misay\\plugins\\firmware\\

Restart Misay.exe — your provider loads automatically and runs before built-ins
when priority < 100.
"""

from __future__ import annotations

from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext, FirmwareProvider


class _ExampleFirmwareProvider(FirmwareProvider):
    name = "example_custom_dongle"
    description = "示例：自定义 USB 蓝牙棒冷启动固件加载插件"
    priority = 50  # Lower than built-in 100..140 to run first.

    def matches(self, info: ControllerVersionInfo) -> bool:
        # Replace with your controller's company_identifier / lmp_subversion from --diagnose.
        return info.company_identifier == 0xFFFF and info.lmp_subversion == 0xFFFF

    async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:
        # Send vendor HCI commands via host.send_command(hci.HCI_Command(parameters=..., op_code=...))
        ctx.logger.info("Custom firmware provider ran for lmp_sub=0x%04X", info.lmp_subversion)
        return "already_loaded"
