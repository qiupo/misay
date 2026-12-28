"""Windows Core Audio endpoint query and default-device switcher via ctypes COM.

Uses IMMDeviceEnumerator for querying active/default endpoints and
PolicyConfigClient (IPolicyConfig) for switching the default endpoint across
all three Windows audio roles (eConsole, eMultimedia, eCommunications).
"""

from __future__ import annotations

import ctypes
import sys
import uuid
from ctypes import POINTER, Structure, byref, c_int32, c_uint8, c_uint16, c_uint32, c_void_p, c_wchar_p
from typing import Dict, List, Optional, Tuple

E_RENDER = 0
E_CAPTURE = 1

E_CONSOLE = 0
E_MULTIMEDIA = 1
E_COMMUNICATIONS = 2
ALL_ROLES = (E_CONSOLE, E_MULTIMEDIA, E_COMMUNICATIONS)

DEVICE_STATE_ACTIVE = 1
CLSCTX_ALL = 0x17
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = -2147417850  # 0x80010106

CLSID_MM_DEVICE_ENUMERATOR = "{BCDE0395-E52F-467C-8E3D-C4579291692E}"
IID_IMM_DEVICE_ENUMERATOR = "{A95664D2-9614-4F35-A746-DE8DB63617E6}"

CLSID_POLICY_CONFIG_CLIENT = "{870AF99C-171D-4F9E-AF0D-E63DF40C2BC9}"
IID_IPOLICY_CONFIG = "{F8679F50-850A-41CF-9C72-430F290290C8}"


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_uint8 * 8),
    ]


def _make_guid(guid_str: str) -> _GUID:
    g = _GUID()
    ctypes.memmove(byref(g), uuid.UUID(guid_str).bytes_le, 16)
    return g


def _vtable_fn(obj_ptr: c_void_p, index: int, restype, *argtypes):
    vtable = ctypes.cast(obj_ptr, POINTER(POINTER(c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return fn_type(vtable[index])


def _release(obj_ptr: c_void_p) -> None:
    if obj_ptr:
        rel = _vtable_fn(obj_ptr, 2, c_uint32)
        rel(obj_ptr)


def _ensure_com() -> Tuple[ctypes.WinDLL, bool]:
    ole32 = ctypes.WinDLL("ole32")
    ole32.CoInitializeEx.restype = c_int32
    ole32.CoInitializeEx.argtypes = [c_void_p, c_uint32]
    ole32.CoUninitialize.restype = None
    ole32.CoUninitialize.argtypes = []
    ole32.CoCreateInstance.restype = c_int32
    ole32.CoCreateInstance.argtypes = [
        POINTER(_GUID),
        c_void_p,
        c_uint32,
        POINTER(_GUID),
        POINTER(c_void_p),
    ]
    ole32.CoTaskMemFree.restype = None
    ole32.CoTaskMemFree.argtypes = [c_void_p]

    hr = ole32.CoInitializeEx(None, COINIT_MULTITHREADED)
    should_uninit = hr in (0, 1)  # S_OK or S_FALSE
    if hr not in (0, 1, RPC_E_CHANGED_MODE):
        raise OSError(f"CoInitializeEx failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}")
    return ole32, should_uninit


def _endpoint_friendly_name(endpoint_id: str, data_flow: int) -> str:
    """Resolve friendly name from Windows MMDevices registry properties."""
    import winreg

    role_name = "Render" if data_flow == E_RENDER else "Capture"
    # endpoint_id looks like {0.0.0.00000000}.{xxxxxxxx-xxxx-xxxx-xxxx-xxxxxxxxxxxx}
    guid = endpoint_id.split("}.{")[-1]
    if not guid.startswith("{"):
        guid = "{" + guid
    if not guid.endswith("}"):
        guid = guid + "}"

    prop_path = (
        rf"SOFTWARE\Microsoft\Windows\CurrentVersion\MMDevices\Audio\{role_name}\{guid}\Properties"
    )
    desc = ""
    iface = ""
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, prop_path, 0, winreg.KEY_QUERY_VALUE) as pk:
            try:
                desc, _ = winreg.QueryValueEx(pk, "{a45c254e-df1c-4efd-8020-67d146a850e0},2")
            except OSError:
                pass
            try:
                iface, _ = winreg.QueryValueEx(pk, "{b3f8fa53-0004-438e-9003-51a46e139bfc},6")
            except OSError:
                pass
    except OSError:
        return endpoint_id

    if desc and iface:
        return f"{desc} ({iface})"
    return desc or iface or endpoint_id


def _device_get_id(ole32: ctypes.WinDLL, dev_ptr: c_void_p) -> str:
    get_id = _vtable_fn(dev_ptr, 5, c_int32, POINTER(c_void_p))
    id_ptr = c_void_p()
    hr = get_id(dev_ptr, byref(id_ptr))
    if hr != 0:
        raise OSError(f"IMMDevice::GetId failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}")
    try:
        return ctypes.wstring_at(id_ptr.value)
    finally:
        ole32.CoTaskMemFree(id_ptr)


def _create_enumerator(ole32: ctypes.WinDLL) -> c_void_p:
    clsid = _make_guid(CLSID_MM_DEVICE_ENUMERATOR)
    iid = _make_guid(IID_IMM_DEVICE_ENUMERATOR)
    enum_ptr = c_void_p()
    hr = ole32.CoCreateInstance(byref(clsid), None, CLSCTX_ALL, byref(iid), byref(enum_ptr))
    if hr != 0:
        raise OSError(f"CoCreateInstance(IMMDeviceEnumerator) failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}")
    return enum_ptr


def list_active_endpoints(data_flow: int) -> List[Tuple[str, str]]:
    """Return list of (endpoint_id, friendly_name) for active audio endpoints."""
    if sys.platform != "win32":
        raise RuntimeError("audio_policy is only supported on Windows")

    ole32, should_uninit = _ensure_com()
    enum_ptr = c_void_p()
    coll_ptr = c_void_p()
    results: List[Tuple[str, str]] = []
    try:
        enum_ptr = _create_enumerator(ole32)
        enum_fn = _vtable_fn(enum_ptr, 3, c_int32, c_uint32, c_uint32, POINTER(c_void_p))
        hr = enum_fn(enum_ptr, data_flow, DEVICE_STATE_ACTIVE, byref(coll_ptr))
        if hr != 0:
            raise OSError(f"EnumAudioEndpoints failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}")

        get_count = _vtable_fn(coll_ptr, 3, c_int32, POINTER(c_uint32))
        count = c_uint32(0)
        hr = get_count(coll_ptr, byref(count))
        if hr != 0:
            raise OSError(f"IMMDeviceCollection::GetCount failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}")

        get_item = _vtable_fn(coll_ptr, 4, c_int32, c_uint32, POINTER(c_void_p))
        for i in range(count.value):
            dev_ptr = c_void_p()
            hr = get_item(coll_ptr, i, byref(dev_ptr))
            if hr != 0:
                continue
            try:
                eid = _device_get_id(ole32, dev_ptr)
                results.append((eid, _endpoint_friendly_name(eid, data_flow)))
            finally:
                _release(dev_ptr)
    finally:
        _release(coll_ptr)
        _release(enum_ptr)
        if should_uninit:
            ole32.CoUninitialize()
    return results


def get_default_endpoint(data_flow: int, role: int = E_CONSOLE) -> Optional[Tuple[str, str]]:
    """Return (endpoint_id, friendly_name) for the default endpoint, or None."""
    if sys.platform != "win32":
        raise RuntimeError("audio_policy is only supported on Windows")

    ole32, should_uninit = _ensure_com()
    enum_ptr = c_void_p()
    dev_ptr = c_void_p()
    try:
        enum_ptr = _create_enumerator(ole32)
        get_def = _vtable_fn(enum_ptr, 4, c_int32, c_uint32, c_uint32, POINTER(c_void_p))
        hr = get_def(enum_ptr, data_flow, role, byref(dev_ptr))
        if hr != 0:
            return None
        eid = _device_get_id(ole32, dev_ptr)
        return (eid, _endpoint_friendly_name(eid, data_flow))
    finally:
        _release(dev_ptr)
        _release(enum_ptr)
        if should_uninit:
            ole32.CoUninitialize()


def get_default_endpoints() -> Dict[str, Optional[Dict[str, str]]]:
    """Snapshot default render and capture endpoints (eConsole role)."""
    out: Dict[str, Optional[Dict[str, str]]] = {}
    for key, flow in (("render", E_RENDER), ("capture", E_CAPTURE)):
        ep = get_default_endpoint(flow, E_CONSOLE)
        out[key] = {"id": ep[0], "name": ep[1]} if ep else None
    return out


def set_default_endpoint(endpoint_id: str, data_flow: int) -> Tuple[bool, str]:
    """Set the default Windows audio endpoint across all three roles and verify."""
    if sys.platform != "win32":
        raise RuntimeError("audio_policy is only supported on Windows")

    ole32, should_uninit = _ensure_com()
    policy_ptr = c_void_p()
    try:
        clsid = _make_guid(CLSID_POLICY_CONFIG_CLIENT)
        iid = _make_guid(IID_IPOLICY_CONFIG)
        hr = ole32.CoCreateInstance(byref(clsid), None, CLSCTX_ALL, byref(iid), byref(policy_ptr))
        if hr != 0:
            return False, f"CoCreateInstance(PolicyConfigClient) failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}"

        # IPolicyConfig::SetDefaultEndpoint is vtable slot 13 on Windows 7/8/10/11.
        set_def = _vtable_fn(policy_ptr, 13, c_int32, c_wchar_p, c_uint32)
        for role in ALL_ROLES:
            hr = set_def(policy_ptr, endpoint_id, role)
            if hr != 0:
                return False, f"SetDefaultEndpoint(role={role}) failed: HRESULT=0x{hr & 0xFFFFFFFF:08X}"
    finally:
        _release(policy_ptr)
        if should_uninit:
            ole32.CoUninitialize()

    after = get_default_endpoint(data_flow, E_CONSOLE)
    if after and after[0].lower() == endpoint_id.lower():
        return True, f"Default set to {after[1]} ({after[0]})"
    return False, f"Verification mismatch: expected {endpoint_id}, got {after}"


def find_endpoint_by_substring(data_flow: int, substring: str) -> Optional[Tuple[str, str]]:
    needle = substring.lower()
    for eid, name in list_active_endpoints(data_flow):
        if needle in name.lower():
            return (eid, name)
    return None


def set_cable_output_default_mic() -> Tuple[bool, str]:
    """Convenience helper used by the tray menu and installer."""
    ep = find_endpoint_by_substring(E_CAPTURE, "CABLE Output")
    if ep is None:
        return False, "未找到 CABLE Output (VB-Audio Virtual Cable) 录音设备"
    return set_default_endpoint(ep[0], E_CAPTURE)
