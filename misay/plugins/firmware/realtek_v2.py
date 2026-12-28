"""Built-in Realtek RTL8851BU (RTBTCore epatch v2) cold-boot firmware provider."""

from __future__ import annotations

import asyncio

from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext, FirmwareProvider


class RealtekV28851BProvider(FirmwareProvider):
    name = "realtek_rtl8851b_v2"
    description = "Realtek RTL8851BU (0BDA:B851) RTBTCore epatch v2 冷启动固件加载器"
    priority = 100

    def matches(self, info: ControllerVersionInfo) -> bool:
        return info.lmp_subversion == 0x8851

    async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:
        from misay.rtk_v2_firmware import (
            ensure_rtk_firmware_files,
            ensure_rtl8851b_firmware,
            find_cached_rtl8851b_firmware,
        )

        fw_path = find_cached_rtl8851b_firmware(ctx.cache_dir, ctx.firmware_path)
        if fw_path is None:
            await asyncio.to_thread(
                ensure_rtk_firmware_files,
                ctx.cache_dir,
                lmp_subversion=0x8851,
                logger=ctx.logger,
                allow_download=True,
            )
            fw_path = find_cached_rtl8851b_firmware(ctx.cache_dir, ctx.firmware_path)
        if fw_path is None:
            raise FileNotFoundError(
                "未找到 RTL8851BU 冷启动固件；请联网后在控制面板「安装向导 → 自动获取固件」"
                "或点击「手动导入固件」导入 .dat/.bin 文件"
            )
        return await ensure_rtl8851b_firmware(host, str(fw_path), ctx.logger)
