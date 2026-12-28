"""Built-in Realtek RTL8851BU (RTBTCore epatch v2) cold-boot firmware provider."""

from __future__ import annotations

from pathlib import Path

from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext, FirmwareProvider


class RealtekV28851BProvider(FirmwareProvider):
    name = "realtek_rtl8851b_v2"
    description = "Realtek RTL8851BU (0BDA:B851) RTBTCore epatch v2 冷启动固件加载器"
    priority = 100

    def matches(self, info: ControllerVersionInfo) -> bool:
        return info.lmp_subversion == 0x8851

    async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:
        from misay.rtk_v2_firmware import ensure_rtl8851b_firmware, harvest_driverstore_rtk_firmwares

        fw_path = ctx.firmware_path
        if not fw_path or not Path(fw_path).is_file():
            harvest_driverstore_rtk_firmwares(ctx.cache_dir)
            alt = ctx.cache_dir / "rtl8851b_bt_fw_rom_patch.dat"
            if alt.is_file():
                fw_path = str(alt)
        return await ensure_rtl8851b_firmware(host, fw_path, ctx.logger)
