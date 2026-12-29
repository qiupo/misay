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


# ---------------------------------------------------------------------------
# macOS CoreAudio endpoint query and default-device switcher via ctypes
# ---------------------------------------------------------------------------

_CA_SYSTEM_OBJECT = 1
_CA_SCOPE_GLOBAL = 0x676C6F62  # 'glob'
_CA_SCOPE_OUTPUT = 0x6F757470  # 'outp'
_CA_SCOPE_INPUT = 0x696E7074   # 'inpt'
_CA_ELEMENT_MAIN = 0

_CA_PROP_DEVICES = 0x64657623          # 'dev#'
_CA_PROP_DEFAULT_INPUT = 0x64496E20    # 'dIn '
_CA_PROP_DEFAULT_OUTPUT = 0x644F7574   # 'dOut'
_CA_PROP_DEFAULT_SYS_OUT = 0x734F7574  # 'sOut'
_CA_PROP_OBJECT_NAME = 0x6C6E616D      # 'lnam'
_CA_PROP_DEVICE_UID = 0x75696420       # 'uid '
_CA_PROP_STREAMS = 0x73746D23          # 'stm#'

_CF_STRING_ENCODING_UTF8 = 0x08000100


class _AudioObjectPropertyAddress(Structure):
    _fields_ = [
        ("mSelector", c_uint32),
        ("mScope", c_uint32),
        ("mElement", c_uint32),
    ]


_CA_LIBS: Optional[Tuple[ctypes.CDLL, ctypes.CDLL]] = None


def _get_coreaudio_libs() -> Tuple[ctypes.CDLL, ctypes.CDLL]:
    global _CA_LIBS
    if _CA_LIBS is not None:
        return _CA_LIBS
    ca = ctypes.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    cf = ctypes.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    ca.AudioObjectGetPropertyDataSize.restype = c_int32
    ca.AudioObjectGetPropertyDataSize.argtypes = [
        c_uint32,
        POINTER(_AudioObjectPropertyAddress),
        c_uint32,
        c_void_p,
        POINTER(c_uint32),
    ]
    ca.AudioObjectGetPropertyData.restype = c_int32
    ca.AudioObjectGetPropertyData.argtypes = [
        c_uint32,
        POINTER(_AudioObjectPropertyAddress),
        c_uint32,
        c_void_p,
        POINTER(c_uint32),
        c_void_p,
    ]
    ca.AudioObjectSetPropertyData.restype = c_int32
    ca.AudioObjectSetPropertyData.argtypes = [
        c_uint32,
        POINTER(_AudioObjectPropertyAddress),
        c_uint32,
        c_void_p,
        c_uint32,
        c_void_p,
    ]

    cf.CFStringGetLength.restype = ctypes.c_long
    cf.CFStringGetLength.argtypes = [c_void_p]
    cf.CFStringGetMaximumSizeForEncoding.restype = ctypes.c_long
    cf.CFStringGetMaximumSizeForEncoding.argtypes = [ctypes.c_long, c_uint32]
    cf.CFStringGetCString.restype = ctypes.c_bool
    cf.CFStringGetCString.argtypes = [c_void_p, ctypes.c_char_p, ctypes.c_long, c_uint32]
    cf.CFRelease.restype = None
    cf.CFRelease.argtypes = [c_void_p]

    _CA_LIBS = (ca, cf)
    return _CA_LIBS


def _cfstring_to_str(cf_ptr: c_void_p, cf_lib: ctypes.CDLL, release: bool = True) -> str:
    if not cf_ptr or not cf_ptr.value:
        return ""
    try:
        length = cf_lib.CFStringGetLength(cf_ptr)
        max_bytes = max(64, int(cf_lib.CFStringGetMaximumSizeForEncoding(length, _CF_STRING_ENCODING_UTF8)) + 1)
        buf = ctypes.create_string_buffer(max_bytes)
        if cf_lib.CFStringGetCString(cf_ptr, buf, max_bytes, _CF_STRING_ENCODING_UTF8):
            return buf.value.decode("utf-8", errors="replace")
        return ""
    finally:
        if release:
            try:
                cf_lib.CFRelease(cf_ptr)
            except Exception:
                pass


def _ca_get_cfstring_prop(device_id: int, selector: int) -> str:
    ca, cf = _get_coreaudio_libs()
    addr = _AudioObjectPropertyAddress(selector, _CA_SCOPE_GLOBAL, _CA_ELEMENT_MAIN)
    cf_val = c_void_p()
    size = c_uint32(ctypes.sizeof(c_void_p))
    status = ca.AudioObjectGetPropertyData(device_id, byref(addr), 0, None, byref(size), byref(cf_val))
    if status != 0 or not cf_val.value:
        return ""
    return _cfstring_to_str(cf_val, cf, release=True)


def _ca_has_streams(device_id: int, data_flow: int) -> bool:
    ca, _ = _get_coreaudio_libs()
    scope = _CA_SCOPE_OUTPUT if data_flow == E_RENDER else _CA_SCOPE_INPUT
    addr = _AudioObjectPropertyAddress(_CA_PROP_STREAMS, scope, _CA_ELEMENT_MAIN)
    size = c_uint32(0)
    status = ca.AudioObjectGetPropertyDataSize(device_id, byref(addr), 0, None, byref(size))
    return status == 0 and size.value > 0


def _ca_list_device_ids() -> List[int]:
    ca, _ = _get_coreaudio_libs()
    addr = _AudioObjectPropertyAddress(_CA_PROP_DEVICES, _CA_SCOPE_GLOBAL, _CA_ELEMENT_MAIN)
    size = c_uint32(0)
    status = ca.AudioObjectGetPropertyDataSize(_CA_SYSTEM_OBJECT, byref(addr), 0, None, byref(size))
    if status != 0 or size.value < ctypes.sizeof(c_uint32):
        return []
    count = size.value // ctypes.sizeof(c_uint32)
    arr_t = c_uint32 * count
    devs = arr_t()
    status = ca.AudioObjectGetPropertyData(_CA_SYSTEM_OBJECT, byref(addr), 0, None, byref(size), byref(devs))
    if status != 0:
        return []
    actual_count = size.value // ctypes.sizeof(c_uint32)
    return [int(devs[i]) for i in range(actual_count) if devs[i] != 0]


def _ca_get_default_device_id(selector: int) -> int:
    ca, _ = _get_coreaudio_libs()
    addr = _AudioObjectPropertyAddress(selector, _CA_SCOPE_GLOBAL, _CA_ELEMENT_MAIN)
    dev_id = c_uint32(0)
    size = c_uint32(ctypes.sizeof(c_uint32))
    status = ca.AudioObjectGetPropertyData(_CA_SYSTEM_OBJECT, byref(addr), 0, None, byref(size), byref(dev_id))
    return int(dev_id.value) if status == 0 else 0


def _ca_set_default_device_id(selector: int, device_id: int) -> int:
    ca, _ = _get_coreaudio_libs()
    addr = _AudioObjectPropertyAddress(selector, _CA_SCOPE_GLOBAL, _CA_ELEMENT_MAIN)
    dev_id = c_uint32(int(device_id))
    return int(
        ca.AudioObjectSetPropertyData(
            _CA_SYSTEM_OBJECT, byref(addr), 0, None, ctypes.sizeof(c_uint32), byref(dev_id)
        )
    )


def _ca_endpoint_pair(device_id: int) -> Optional[Tuple[str, str]]:
    if not device_id:
        return None
    name = _ca_get_cfstring_prop(device_id, _CA_PROP_OBJECT_NAME)
    uid = _ca_get_cfstring_prop(device_id, _CA_PROP_DEVICE_UID) or str(device_id)
    if not name:
        name = uid
    return (uid, name)


def _ca_resolve_device_id(endpoint_id: str, data_flow: int) -> Optional[int]:
    target = (endpoint_id or "").strip()
    if not target:
        return None
    target_low = target.lower()
    for dev_id in _ca_list_device_ids():
        if not _ca_has_streams(dev_id, data_flow):
            continue
        uid = _ca_get_cfstring_prop(dev_id, _CA_PROP_DEVICE_UID)
        if uid and uid.lower() == target_low:
            return dev_id
    if target.isdigit():
        cand = int(target)
        if cand in _ca_list_device_ids() and _ca_has_streams(cand, data_flow):
            return cand
    return None


def list_active_endpoints(data_flow: int) -> List[Tuple[str, str]]:
    """Return list of (endpoint_id, friendly_name) for active audio endpoints."""
    if sys.platform == "darwin":
        out: List[Tuple[str, str]] = []
        for dev_id in _ca_list_device_ids():
            if not _ca_has_streams(dev_id, data_flow):
                continue
            pair = _ca_endpoint_pair(dev_id)
            if pair is not None:
                out.append(pair)
        return out
    if sys.platform != "win32":
        raise RuntimeError("audio_policy is only supported on Windows and macOS")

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
    if sys.platform == "darwin":
        sel = _CA_PROP_DEFAULT_OUTPUT if data_flow == E_RENDER else _CA_PROP_DEFAULT_INPUT
        return _ca_endpoint_pair(_ca_get_default_device_id(sel))
    if sys.platform != "win32":
        raise RuntimeError("audio_policy is only supported on Windows and macOS")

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
    """Set the default audio endpoint (all roles on Windows; CoreAudio on macOS) and verify."""
    if sys.platform == "darwin":
        dev_id = _ca_resolve_device_id(endpoint_id, data_flow)
        if dev_id is None:
            return False, f"CoreAudio 未找到目标设备: {endpoint_id}"
        selectors = (
            (_CA_PROP_DEFAULT_OUTPUT, _CA_PROP_DEFAULT_SYS_OUT)
            if data_flow == E_RENDER
            else (_CA_PROP_DEFAULT_INPUT,)
        )
        for sel in selectors:
            st = _ca_set_default_device_id(sel, dev_id)
            if st != 0:
                return False, f"CoreAudio AudioObjectSetPropertyData(0x{sel:08X}) 失败: OSStatus={st}"
        after = get_default_endpoint(data_flow, E_CONSOLE)
        if after and after[0].lower() == (_ca_get_cfstring_prop(dev_id, _CA_PROP_DEVICE_UID) or str(dev_id)).lower():
            return True, f"Default set to {after[1]} ({after[0]})"
        return False, f"Verification mismatch: expected {endpoint_id}, got {after}"
    if sys.platform != "win32":
        raise RuntimeError("audio_policy is only supported on Windows and macOS")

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
    if sys.platform == "darwin":
        ep = find_endpoint_by_substring(E_CAPTURE, "BlackHole 2ch")
        if ep is None:
            ep = find_endpoint_by_substring(E_CAPTURE, "BlackHole")
        if ep is None:
            return False, "未找到 BlackHole 2ch 虚拟麦克风设备"
        return set_default_endpoint(ep[0], E_CAPTURE)
    ep = find_endpoint_by_substring(E_CAPTURE, "CABLE Output")
    if ep is None:
        return False, "未找到 CABLE Output (VB-Audio Virtual Cable) 录音设备"
    return set_default_endpoint(ep[0], E_CAPTURE)
