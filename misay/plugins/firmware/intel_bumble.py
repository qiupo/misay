"""Built-in Intel Bluetooth controller firmware provider via bumble.drivers.intel."""

from __future__ import annotations

from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext, FirmwareProvider


class IntelBumbleProvider(FirmwareProvider):
    name = "intel_bumble"
    description = "Intel 无线网卡内置蓝牙（AX200/AX210 等）固件加载器（通过 bumble.drivers.intel）"
    priority = 140

    def matches(self, info: ControllerVersionInfo) -> bool:
        return info.company_identifier == 0x0002

    async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:
        try:
            from bumble.drivers import intel as bumble_intel

            drv = await bumble_intel.Driver.for_host(host)
            if drv is not None:
                ctx.logger.info(
                    "Initializing Intel controller via bumble.drivers.intel (lmp_sub=0x%04X)",
                    info.lmp_subversion,
                )
                await drv.init_controller()
                return "uploaded"
        except Exception as exc:
            ctx.logger.warning("bumble.drivers.intel init skipped/failed: %r", exc)
        return "already_loaded"
