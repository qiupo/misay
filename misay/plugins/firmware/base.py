"""Base contract for drop-in Bluetooth controller firmware/init plugins."""

from __future__ import annotations

import logging
from abc import ABC, abstractmethod
from dataclasses import dataclass
from pathlib import Path


@dataclass
class ControllerVersionInfo:
    hci_version: int
    hci_subversion: int
    lmp_version: int
    lmp_subversion: int
    company_identifier: int


@dataclass
class FirmwareContext:
    firmware_path: str
    cache_dir: Path
    logger: logging.Logger


class FirmwareProvider(ABC):
    """Subclass this in %LOCALAPPDATA%\\Misay\\plugins\\firmware\\<name>.py to support a new dongle."""

    name: str = "unnamed_firmware_provider"
    description: str = ""
    priority: int = 100  # Lower runs first; use <100 in user plugins to override built-ins.
    source: str = "builtin"
    path: str = "builtin"

    @abstractmethod
    def matches(self, info: ControllerVersionInfo) -> bool:
        """Return True if this provider should handle the connected HCI controller."""

    @abstractmethod
    async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:
        """Upload firmware or apply controller init quirks.

        Return 'uploaded' when firmware was loaded, or 'already_loaded' if warm/no-op.
        """
