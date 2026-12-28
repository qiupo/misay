"""Plugin discovery for both built-in (PyInstaller-safe) and user drop-in plugins."""

from __future__ import annotations

import importlib.util
import inspect
import logging
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Type

from misay.paths import get_user_plugins_dir
from misay.plugins.firmware.base import FirmwareProvider
from misay.plugins.firmware.intel_bumble import IntelBumbleProvider
from misay.plugins.firmware.realtek_bumble import RealtekBumbleProvider
from misay.plugins.firmware.realtek_v2 import RealtekV28851BProvider
from misay.plugins.remotes.base import RemoteProfile
from misay.plugins.remotes.xiaomi_4s_hid_msbc import Xiaomi4SHidMsbcProfile

logger = logging.getLogger("misay.plugins")


def _load_user_classes(
    folder: Path, base_cls: Type, kind: str
) -> Tuple[List, List[Dict[str, str]]]:
    loaded = []
    errors: List[Dict[str, str]] = []
    if not folder.is_dir():
        return loaded, errors

    for py_file in sorted(folder.glob("*.py")):
        if py_file.name.startswith("_"):
            continue
        mod_name = f"misay_user_plugin_{kind}_{py_file.stem}"
        try:
            spec = importlib.util.spec_from_file_location(mod_name, str(py_file))
            if spec is None or spec.loader is None:
                raise RuntimeError("Unable to create module spec")
            module = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(module)
            for _, obj in inspect.getmembers(module, inspect.isclass):
                if (
                    issubclass(obj, base_cls)
                    and obj is not base_cls
                    and not inspect.isabstract(obj)
                    and obj.__module__ == mod_name
                ):
                    inst = obj()
                    inst.source = "user"
                    inst.path = str(py_file)
                    loaded.append(inst)
        except Exception as exc:
            msg = f"{type(exc).__name__}: {exc}"
            logger.warning("Failed loading user %s plugin %s: %s", kind, py_file.name, msg)
            errors.append({"kind": kind, "file": py_file.name, "path": str(py_file), "error": msg})
    return loaded, errors


def _load_firmware_with_errors(
    user_dir: Optional[Path] = None,
) -> Tuple[List[FirmwareProvider], List[Dict[str, str]]]:
    providers: List[FirmwareProvider] = [
        RealtekV28851BProvider(),
        RealtekBumbleProvider(),
        IntelBumbleProvider(),
    ]
    for p in providers:
        p.source = "builtin"
        p.path = "builtin"

    root = Path(user_dir) if user_dir is not None else get_user_plugins_dir()
    user_items, errors = _load_user_classes(root / "firmware", FirmwareProvider, "firmware")
    providers.extend(user_items)
    providers.sort(key=lambda item: (item.priority, item.name))
    return providers, errors


def _load_remotes_with_errors(
    user_dir: Optional[Path] = None,
) -> Tuple[List[RemoteProfile], List[Dict[str, str]]]:
    profiles: List[RemoteProfile] = [Xiaomi4SHidMsbcProfile()]
    for p in profiles:
        p.source = "builtin"
        p.path = "builtin"

    root = Path(user_dir) if user_dir is not None else get_user_plugins_dir()
    user_items, errors = _load_user_classes(root / "remotes", RemoteProfile, "remotes")
    profiles.extend(user_items)
    profiles.sort(key=lambda item: (item.priority, item.name))
    return profiles, errors


def load_firmware_providers(user_dir: Optional[Path] = None) -> List[FirmwareProvider]:
    """Return all built-in + user FirmwareProvider plugins ordered by priority."""
    providers, _ = _load_firmware_with_errors(user_dir=user_dir)
    return providers


def load_remote_profiles(user_dir: Optional[Path] = None) -> List[RemoteProfile]:
    """Return all built-in + user RemoteProfile plugins ordered by priority."""
    profiles, _ = _load_remotes_with_errors(user_dir=user_dir)
    return profiles


def describe_plugins(user_dir: Optional[Path] = None) -> Dict:
    """Return JSON-serializable summary of loaded plugins and any user plugin errors."""
    root = Path(user_dir) if user_dir is not None else get_user_plugins_dir()
    fw_list, fw_errs = _load_firmware_with_errors(user_dir=root)
    rm_list, rm_errs = _load_remotes_with_errors(user_dir=root)
    return {
        "user_plugins_dir": str(root),
        "firmware": [
            {
                "name": p.name,
                "description": p.description,
                "priority": p.priority,
                "source": p.source,
                "path": p.path,
            }
            for p in fw_list
        ],
        "remotes": [
            {
                "name": p.name,
                "description": p.description,
                "priority": p.priority,
                "source": p.source,
                "path": p.path,
            }
            for p in rm_list
        ],
        "errors": fw_errs + rm_errs,
    }
