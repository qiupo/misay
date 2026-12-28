"""Built-in Realtek generic USB firmware provider via bumble.drivers.rtk + DriverStore cache."""

from __future__ import annotations

import asyncio
import os

from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext, FirmwareProvider


class RealtekBumbleProvider(FirmwareProvider):
    name = "realtek_bumble_rtk"
    description = "Realtek RTL8761BU/CU、RTL8821C、RTL8852B 等通用固件加载器（自动缓存 DriverStore / linux-firmware）"
    priority = 120

    def matches(self, info: ControllerVersionInfo) -> bool:
        return info.company_identifier == 0x005D and info.lmp_subversion != 0x8851

    async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:
        from misay.rtk_v2_firmware import (
            RTL_LMP_SUB_FIRMWARES,
            ensure_rtk_firmware_files,
            harvest_driverstore_rtk_firmwares,
        )

        try:
            harvest_driverstore_rtk_firmwares(ctx.cache_dir)
            spec = RTL_LMP_SUB_FIRMWARES.get(info.lmp_subversion)
            if spec and not (ctx.cache_dir / spec[0]).is_file():
                await asyncio.to_thread(
                    ensure_rtk_firmware_files,
                    ctx.cache_dir,
                    lmp_subversion=info.lmp_subversion,
                    logger=ctx.logger,
                    allow_download=True,
                )
            os.environ.setdefault("BUMBLE_RTK_FIRMWARE_DIR", str(ctx.cache_dir))
            from bumble.drivers import rtk as bumble_rtk

            drv = await bumble_rtk.Driver.for_host(host)
            if drv is not None:
                ctx.logger.info(
                    "Initializing Realtek controller via bumble.drivers.rtk (lmp_sub=0x%04X)",
                    info.lmp_subversion,
                )
                await drv.init_controller()
                return "uploaded"
        except Exception as exc:
            ctx.logger.warning("bumble.drivers.rtk init skipped/failed: %r", exc)
        return "already_loaded"
