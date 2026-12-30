"""Plugin discovery for both built-in (PyInstaller-safe) and user drop-in plugins."""

from __future__ import annotations

import importlib.util
import inspect
import logging
import sys
from pathlib import Path
from typing import Dict, List, Optional, Tuple, Type

from misay.paths import get_user_plugins_dir
from misay.plugins.firmware.base import FirmwareProvider
from misay.plugins.firmware.intel_bumble import IntelBumbleProvider
from misay.plugins.firmware.realtek_bumble import RealtekBumbleProvider
from misay.plugins.firmware.realtek_v2 import RealtekV28851BProvider
from misay.plugins.remotes.base import RemoteProfile
from misay.plugins.remotes.xiaomi_2_atvv import Xiaomi2AtvvProfile
from misay.plugins.remotes.xiaomi_2_pro_atvv import Xiaomi2ProAtvvProfile
from misay.plugins.remotes.xiaomi_4s_hid_msbc import Xiaomi4SHidMsbcProfile

logger = logging.getLogger("misay.plugins")

# Cache keyed by (kind, resolved_dir) -> (signature, [(cls, path_str), ...], errors)
_USER_PLUGIN_CACHE: Dict[
    Tuple[str, str], Tuple[Tuple, List[Tuple[Type, str]], List[Dict[str, str]]]
] = {}


def _load_user_classes(
    folder: Path, base_cls: Type, kind: str
) -> Tuple[List, List[Dict[str, str]]]:
    loaded = []
    errors: List[Dict[str, str]] = []
    if not folder.is_dir():
        _USER_PLUGIN_CACHE.pop((kind, str(folder)), None)
        return loaded, errors

    cache_key = (kind, str(folder.resolve()))
    py_files = [p for p in sorted(folder.glob("*.py")) if not p.name.startswith("_")]
    sig_items = []
    for py_file in py_files:
        try:
            st = py_file.stat()
            sig_items.append((py_file.name, st.st_mtime_ns, st.st_size))
        except OSError:
            sig_items.append((py_file.name, -1, -1))
    sig = tuple(sig_items)

    cached = _USER_PLUGIN_CACHE.get(cache_key)
    if cached is not None and cached[0] == sig:
        _, cached_entries, cached_errors = cached
        for cls, py_path in cached_entries:
            try:
                inst = cls()
                inst.source = "user"
                inst.path = py_path
                loaded.append(inst)
            except Exception as exc:
                msg = f"{type(exc).__name__}: {exc}"
                logger.warning("Failed instantiating cached user %s plugin %s: %s", kind, py_path, msg)
                errors.append({"kind": kind, "file": Path(py_path).name, "path": py_path, "error": msg})
        return loaded, [dict(e) for e in cached_errors] + errors

    cached_entries: List[Tuple[Type, str]] = []
    for py_file in py_files:
        mod_name = f"misay_user_plugin_{kind}_{py_file.stem}"
        try:
            spec = importlib.util.spec_from_file_location(mod_name, str(py_file))
            if spec is None or spec.loader is None:
                raise RuntimeError("Unable to create module spec")
            module = importlib.util.module_from_spec(spec)
            sys.modules[mod_name] = module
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
                    cached_entries.append((obj, str(py_file)))
        except Exception as exc:
            sys.modules.pop(mod_name, None)
            msg = f"{type(exc).__name__}: {exc}"
            logger.warning("Failed loading user %s plugin %s: %s", kind, py_file.name, msg)
            errors.append({"kind": kind, "file": py_file.name, "path": str(py_file), "error": msg})

    _USER_PLUGIN_CACHE[cache_key] = (sig, cached_entries, [dict(e) for e in errors])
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
    profiles: List[RemoteProfile] = [
        Xiaomi4SHidMsbcProfile(),
        Xiaomi2ProAtvvProfile(),
        Xiaomi2AtvvProfile(),
    ]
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


def select_best_remote_profile(
    profiles: List[RemoteProfile],
    service_uuids: set,
    dis_model: str = "",
    device_name: str = "",
    fallback: Optional[RemoteProfile] = None,
) -> RemoteProfile:
    """Pick the highest-scoring RemoteProfile for the connected GATT services & DIS model.

    Scores by `match_gatt()` descending, breaking ties by `(priority, name)` ascending.
    """
    if not profiles:
        if fallback is not None:
            return fallback
        raise ValueError("profiles must not be empty")

    best_profile: Optional[RemoteProfile] = None
    best_key: Optional[Tuple[int, int, str]] = None
    for p in profiles:
        try:
            score = int(p.match_gatt(service_uuids, dis_model=dis_model, device_name=device_name))
        except TypeError:
            score = int(p.match_gatt(service_uuids, dis_model, device_name))
        except Exception as exc:
            logger.warning("Remote profile '%s' match_gatt failed: %r", p.name, exc)
            score = 0
        if score <= 0:
            continue
        # Higher score first; on tie, lower priority number and lexicographic name win.
        cand_key = (score, -int(p.priority), p.name)
        if best_key is None or cand_key[0] > best_key[0] or (
            cand_key[0] == best_key[0]
            and (int(p.priority) < -best_key[1] or (int(p.priority) == -best_key[1] and p.name < best_key[2]))
        ):
            best_profile = p
            best_key = cand_key

    if best_profile is not None:
        return best_profile
    return fallback if fallback is not None else profiles[0]


def list_builtin_remote_catalog() -> List[Dict]:
    """Return ordered metadata catalog for the three built-in Xiaomi remotes."""
    return [
        Xiaomi4SHidMsbcProfile().describe_catalog_entry(),
        Xiaomi2AtvvProfile().describe_catalog_entry(),
        Xiaomi2ProAtvvProfile().describe_catalog_entry(),
    ]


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
                "model_id": getattr(p, "model_id", "") or p.name,
                "model_label": getattr(p, "model_label", "") or p.description,
                "hardware_code": getattr(p, "hardware_code", ""),
                "voice_protocol": getattr(p, "voice_protocol", "hid_msbc"),
            }
            for p in rm_list
        ],
        "errors": fw_errs + rm_errs,
    }
