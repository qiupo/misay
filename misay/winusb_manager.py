"""Safe Bluetooth USB dongle discovery and reversible WinUSB takeover/restore.

Strictly excludes network interfaces (MI_02, Net class, Wi-Fi/WLAN/Ethernet),
hubs, HID, and audio devices. Uses CREATE_NO_WINDOW for all subprocess calls.
"""

from __future__ import annotations

import ctypes
import json
import os
import re
import sys
import time
import uuid
from ctypes import (
    POINTER,
    Structure,
    byref,
    c_int32,
    c_uint8,
    c_uint16,
    c_uint32,
    c_uint64,
    c_void_p,
    c_wchar,
    c_wchar_p,
    create_string_buffer,
    sizeof,
)
from typing import Dict, List, Optional, Tuple

from misay.proc_utils import run_hidden

DI_ENUMSINGLEINF = 0x00010000
DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800
SPDIT_CLASSDRIVER = 1
SPDIT_COMPATDRIVER = 2
DIOD_INHERIT_CLASSDRVS = 2

_VID_PID_RE = re.compile(r"VID_([0-9A-F]{4})&PID_([0-9A-F]{4})", re.IGNORECASE)
_EXCLUDED_CLASSES = {"net", "hidclass", "keyboard", "mouse", "media", "audioendpoint", "image", "camera", "diskdrive", "printer"}
_EXCLUDED_NAME_TOKENS = ("wi-fi", "wifi", "wlan", "802.11", "wireless lan", "ethernet", "gigabit", "realtek pcie", "intel(r) ethernet", "composite device", "root hub", "mass storage")

# Reliable Realtek USB Bluetooth VID:PIDs (excluding network/Wi-Fi interfaces).
_RECOMMENDED_VID_PIDS = {
    ("0BDA", "B851"): "Realtek RTL8851BU（实测 0 丢帧推荐）",
    ("0BDA", "8771"): "Realtek RTL8761BU（推荐）",
    ("0BDA", "A725"): "Realtek RTL8761B/BW（推荐）",
    ("2357", "0604"): "TP-Link UB500 / RTL8761BU（推荐）",
    ("0B05", "190E"): "ASUS USB-BT500 / RTL8761BU（推荐）",
    ("2B89", "8761"): "绿联 / Realtek RTL8761B（推荐）",
}


def _chip_hint(vid: str, pid: str, name: str) -> Tuple[bool, str]:
    vu, pu = vid.upper(), pid.upper()
    if (vu, pu) in _RECOMMENDED_VID_PIDS:
        return True, _RECOMMENDED_VID_PIDS[(vu, pu)]
    if vu == "0BDA":
        return True, "Realtek 瑞昱（推荐）"
    if (vu, pu) == ("0A12", "0001"):
        return False, "CSR 4.0（山寨克隆多，不推荐）"
    if vu in ("10D7", "33FA"):
        return False, "低价国产免驱方案（兼容性一般）"
    if vu == "8087":
        return False, "Intel 蓝牙（独占会停用系统蓝牙）"
    return False, "通用 USB 蓝牙"


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_uint8 * 8),
    ]


class _SP_DEVINFO_DATA(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("ClassGuid", _GUID),
        ("DevInst", c_uint32),
        ("Reserved", c_void_p),
    ]


class _SP_DEVICE_INTERFACE_DATA(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("InterfaceClassGuid", _GUID),
        ("Flags", c_uint32),
        ("Reserved", c_void_p),
    ]


class _SP_DEVINSTALL_PARAMS_W(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("Flags", c_uint32),
        ("FlagsEx", c_uint32),
        ("hwndParent", c_void_p),
        ("InstallMsgHandler", c_void_p),
        ("InstallMsgHandlerContext", c_void_p),
        ("FileQueue", c_void_p),
        ("ClassInstallReserved", c_void_p),
        ("Reserved", c_uint32),
        ("DriverPath", c_wchar * 260),
    ]


class _SP_DRVINFO_DATA_W(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("DriverType", c_uint32),
        ("Reserved", c_void_p),
        ("Description", c_wchar * 256),
        ("MfgName", c_wchar * 256),
        ("ProviderName", c_wchar * 256),
        ("DriverDate", c_uint64),
        ("DriverVersion", c_uint64),
    ]


class _SP_DRVINFO_DETAIL_DATA_W(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("InfDate", c_uint64),
        ("CompatIDsOffset", c_uint32),
        ("CompatIDsLength", c_uint32),
        ("Reserved", c_void_p),
        ("SectionName", c_wchar * 256),
        ("InfFileName", c_wchar * 260),
        ("DrvDescription", c_wchar * 256),
        ("HardwareID", c_wchar * 1),
    ]


def interface_guid_for(instance_id: str) -> str:
    return "{" + str(uuid.uuid5(uuid.NAMESPACE_DNS, "misay.winusb." + instance_id.upper())).upper() + "}"


def _make_guid(guid_str: str) -> _GUID:
    g = _GUID()
    ctypes.memmove(byref(g), uuid.UUID(guid_str).bytes_le, 16)
    return g


def _dev_params_key(instance_id: str) -> str:
    return rf"SYSTEM\CurrentControlSet\Enum\{instance_id}\Device Parameters"


def _write_interface_guid(instance_id: str, guid_str: str) -> None:
    import winreg

    key_path = _dev_params_key(instance_id)
    with winreg.CreateKeyEx(
        winreg.HKEY_LOCAL_MACHINE, key_path, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE
    ) as k:
        winreg.SetValueEx(k, "DeviceInterfaceGUIDs", 0, winreg.REG_MULTI_SZ, [guid_str])


def _read_interface_guids(instance_id: str) -> Optional[List[str]]:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _dev_params_key(instance_id), 0, winreg.KEY_QUERY_VALUE) as k:
            val, _ = winreg.QueryValueEx(k, "DeviceInterfaceGUIDs")
            return list(val) if isinstance(val, (list, tuple)) else [str(val)]
    except OSError:
        return None


def _delete_interface_guid(instance_id: str) -> None:
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _dev_params_key(instance_id), 0, winreg.KEY_SET_VALUE) as k:
            winreg.DeleteValue(k, "DeviceInterfaceGUIDs")
    except FileNotFoundError:
        pass


def _find_interface_paths(guid_str: str, instance_id: str) -> List[str]:
    if sys.platform != "win32":
        return []
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    setupapi.SetupDiGetClassDevsW.restype = c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [POINTER(_GUID), c_wchar_p, c_void_p, c_uint32]
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        c_void_p, c_void_p, POINTER(_GUID), c_uint32, POINTER(_SP_DEVICE_INTERFACE_DATA)
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        c_void_p, POINTER(_SP_DEVICE_INTERFACE_DATA), c_void_p, c_uint32, POINTER(c_uint32), c_void_p
    ]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]

    g = _make_guid(guid_str)
    hdev = setupapi.SetupDiGetClassDevsW(byref(g), None, None, 0x12)
    paths: List[str] = []
    if hdev == c_void_p(-1).value:
        return paths

    m = _VID_PID_RE.search(instance_id)
    token = f"vid_{m.group(1)}&pid_{m.group(2)}".lower() if m else ""
    mi_match = re.search(r"MI_([0-9A-F]{2})", instance_id, re.IGNORECASE)
    mi_token = f"&mi_{mi_match.group(1)}".lower() if mi_match else ""

    try:
        did = _SP_DEVICE_INTERFACE_DATA()
        did.cbSize = sizeof(did)
        idx = 0
        while setupapi.SetupDiEnumDeviceInterfaces(hdev, None, byref(g), idx, byref(did)):
            idx += 1
            req = c_uint32(0)
            setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, byref(did), None, 0, byref(req), None)
            if req.value == 0:
                continue
            buf = create_string_buffer(req.value)
            ctypes.memmove(buf, bytes([8, 0, 0, 0]), 4)
            if setupapi.SetupDiGetDeviceInterfaceDetailW(hdev, byref(did), buf, req.value, byref(req), None):
                path = ctypes.wstring_at(ctypes.addressof(buf) + 4)
                pl = path.lower()
                if (not token or token in pl) and (not mi_token or mi_token in pl):
                    paths.append(path)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return paths


def _verify_open_rw(path: str) -> Tuple[bool, int]:
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = c_void_p
    k32.CreateFileW.argtypes = [c_wchar_p, c_uint32, c_uint32, c_void_p, c_uint32, c_uint32, c_void_p]
    k32.CloseHandle.argtypes = [c_void_p]
    h = k32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
    if h == c_void_p(-1).value or not h:
        return False, ctypes.get_last_error()
    k32.CloseHandle(h)
    return True, 0


def _is_safe_bt_candidate(instance_id: str, dev_class: str, name: str, svc: str, inf: str) -> bool:
    inst_u = instance_id.upper()
    if not inst_u.startswith("USB\\VID_"):
        return False
    # Hard safety guard: never touch MI_02 Wi-Fi or any network adapter.
    if "&MI_02" in inst_u:
        return False
    cls_l = (dev_class or "").lower()
    if cls_l in _EXCLUDED_CLASSES:
        return False
    name_l = (name or "").lower()
    if any(tok in name_l for tok in _EXCLUDED_NAME_TOKENS):
        return False
    svc_l = (svc or "").lower()
    inf_l = (inf or "").lower()
    is_bt_or_winusb = (
        cls_l == "bluetooth"
        or "bluetooth" in name_l
        or "bth" in svc_l
        or "bth" in inf_l
        or (cls_l == "usbdevice" and svc_l == "winusb" and ("bluetooth" in name_l or "radio" in name_l or "0bda&pid_b851&mi_00" in inst_u.lower()))
        or ("VID_0BDA&PID_B851&MI_00" in inst_u)
    )
    return is_bt_or_winusb


def list_bluetooth_usb_dongles() -> List[Dict]:
    """Return safe candidate USB Bluetooth dongles (never includes Wi-Fi/Ethernet)."""
    if sys.platform != "win32":
        return []

    ps = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$items = Get-PnpDevice -PresentOnly | Where-Object {
    $_.InstanceId -like 'USB\VID_*' -and $_.Class -ne 'Net' -and (
        $_.Class -eq 'Bluetooth' -or
        $_.FriendlyName -like '*Bluetooth*' -or
        $_.InstanceId -like '*VID_0BDA&PID_B851&MI_00*' -or
        ($_.Class -eq 'USBDevice' -and $_.FriendlyName -like '*Radio*')
    )
} | ForEach-Object {
    $inf = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName DEVPKEY_Device_DriverInfPath -ErrorAction SilentlyContinue).Data
    $svc = (Get-PnpDeviceProperty -InstanceId $_.InstanceId -KeyName DEVPKEY_Device_Service -ErrorAction SilentlyContinue).Data
    [PSCustomObject]@{
        instance_id = $_.InstanceId
        dev_class = [string]$_.Class
        status = [string]$_.Status
        name = [string]$_.FriendlyName
        inf = [string]$inf
        service = [string]$svc
    }
}
@($items) | ConvertTo-Json -Compress
"""
    res = run_hidden(
        ["powershell.exe", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    if res.returncode != 0 or not res.stdout.strip():
        return []
    try:
        rows = json.loads(res.stdout.strip())
    except json.JSONDecodeError:
        return []
    if isinstance(rows, dict):
        rows = [rows]

    out: List[Dict] = []
    for row in rows:
        inst = str(row.get("instance_id", ""))
        dev_class = str(row.get("dev_class", ""))
        name = str(row.get("name", ""))
        svc = str(row.get("service", ""))
        inf = str(row.get("inf", ""))
        if not _is_safe_bt_candidate(inst, dev_class, name, svc, inf):
            continue
        m = _VID_PID_RE.search(inst)
        vid = m.group(1).lower() if m else ""
        pid = m.group(2).lower() if m else ""
        is_winusb = svc.upper() == "WINUSB" or inf.lower().endswith("winusb.inf")
        guid = interface_guid_for(inst)
        paths = _find_interface_paths(guid, inst) if is_winusb else []
        open_ok = False
        if paths:
            open_ok, _ = _verify_open_rw(paths[0])
        is_rec, hint = _chip_hint(vid, pid, name)
        out.append(
            {
                "instance_id": inst,
                "vid": vid,
                "pid": pid,
                "moniker": f"usb:{vid}:{pid}" if vid and pid else "",
                "name": name or inst,
                "dev_class": dev_class,
                "status": str(row.get("status", "")),
                "inf": inf,
                "service": svc,
                "is_winusb": is_winusb,
                "open_rw_ok": open_ok,
                "is_recommended": is_rec,
                "chip_hint": hint,
            }
        )
    out.sort(key=lambda d: (not d["is_recommended"], not d["is_winusb"], d["name"]))
    return out


def _get_setup_dlls():
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    newdev = ctypes.WinDLL("newdev", use_last_error=True)
    setupapi.SetupDiCreateDeviceInfoList.restype = c_void_p
    setupapi.SetupDiCreateDeviceInfoList.argtypes = [c_void_p, c_void_p]
    setupapi.SetupDiGetDeviceInstallParamsW.restype = c_int32
    setupapi.SetupDiGetDeviceInstallParamsW.argtypes = [c_void_p, c_void_p, POINTER(_SP_DEVINSTALL_PARAMS_W)]
    setupapi.SetupDiSetDeviceInstallParamsW.restype = c_int32
    setupapi.SetupDiSetDeviceInstallParamsW.argtypes = [c_void_p, c_void_p, POINTER(_SP_DEVINSTALL_PARAMS_W)]
    setupapi.SetupDiBuildDriverInfoList.restype = c_int32
    setupapi.SetupDiBuildDriverInfoList.argtypes = [c_void_p, c_void_p, c_uint32]
    setupapi.SetupDiOpenDeviceInfoW.restype = c_int32
    setupapi.SetupDiOpenDeviceInfoW.argtypes = [c_void_p, c_wchar_p, c_void_p, c_uint32, POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiEnumDriverInfoW.restype = c_int32
    setupapi.SetupDiEnumDriverInfoW.argtypes = [
        c_void_p, POINTER(_SP_DEVINFO_DATA), c_uint32, c_uint32, POINTER(_SP_DRVINFO_DATA_W)
    ]
    setupapi.SetupDiGetDriverInfoDetailW.restype = c_int32
    setupapi.SetupDiGetDriverInfoDetailW.argtypes = [
        c_void_p, POINTER(_SP_DEVINFO_DATA), POINTER(_SP_DRVINFO_DATA_W), c_void_p, c_uint32, POINTER(c_uint32)
    ]
    setupapi.SetupDiSetSelectedDriverW.restype = c_int32
    setupapi.SetupDiSetSelectedDriverW.argtypes = [c_void_p, POINTER(_SP_DEVINFO_DATA), POINTER(_SP_DRVINFO_DATA_W)]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]
    newdev.DiInstallDevice.restype = c_int32
    newdev.DiInstallDevice.argtypes = [
        c_void_p, c_void_p, POINTER(_SP_DEVINFO_DATA), POINTER(_SP_DRVINFO_DATA_W), c_uint32, POINTER(c_int32)
    ]
    return setupapi, newdev


def _validate_target_instance(instance_id: str) -> Dict:
    candidates = list_bluetooth_usb_dongles()
    target = next((d for d in candidates if d["instance_id"].upper() == instance_id.upper()), None)
    if target is None:
        raise ValueError(f"出于安全保护，拒绝操作非蓝牙 USB 设备或网卡: {instance_id}")
    return target


def takeover_dongle(instance_id: str, progress_cb=None) -> Dict:
    """Bind strictly the validated Bluetooth USB interface to Microsoft inbox WinUSB."""
    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows"}

    def log(msg: str):
        if progress_cb:
            progress_cb(msg)

    target = _validate_target_instance(instance_id)
    inst = target["instance_id"]
    guid = interface_guid_for(inst)

    # Cache/fetch Realtek firmware blobs BEFORE replacing the OEM BT driver (best-effort).
    try:
        from misay.paths import get_firmware_cache_dir
        from misay.rtk_v2_firmware import ensure_rtk_firmware_files

        fw_res = ensure_rtk_firmware_files(
            get_firmware_cache_dir(),
            vid=target["vid"],
            pid=target["pid"],
            progress_cb=log,
            allow_download=True,
        )
        if not fw_res.get("ok") and target["vid"].upper() == "0BDA":
            log(f"固件提示：{fw_res.get('error') or '可在控制面板手动导入固件'}")
    except Exception:
        pass

    log(f"正在为 {target['name']} 准备 WinUSB 接口 GUID...")
    _write_interface_guid(inst, guid)

    setupapi, newdev = _get_setup_dlls()
    inf_path = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "INF", "winusb.inf")
    hdev = setupapi.SetupDiCreateDeviceInfoList(None, None)
    if not hdev or hdev == c_void_p(-1).value:
        return {"ok": False, "error": f"SetupDiCreateDeviceInfoList 失败: {ctypes.get_last_error()}"}

    try:
        params = _SP_DEVINSTALL_PARAMS_W()
        params.cbSize = sizeof(params)
        setupapi.SetupDiGetDeviceInstallParamsW(hdev, None, byref(params))
        params.Flags |= DI_ENUMSINGLEINF
        params.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS
        params.DriverPath = inf_path
        if not setupapi.SetupDiSetDeviceInstallParamsW(hdev, None, byref(params)):
            return {"ok": False, "error": f"SetupDiSetDeviceInstallParamsW 失败: {ctypes.get_last_error()}"}
        if not setupapi.SetupDiBuildDriverInfoList(hdev, None, SPDIT_CLASSDRIVER):
            return {"ok": False, "error": f"读取 winusb.inf 失败: {ctypes.get_last_error()}"}

        dev = _SP_DEVINFO_DATA()
        dev.cbSize = sizeof(dev)
        if not setupapi.SetupDiOpenDeviceInfoW(hdev, inst, None, DIOD_INHERIT_CLASSDRVS, byref(dev)):
            return {"ok": False, "error": f"打开设备节点失败: {ctypes.get_last_error()}"}

        chosen = None
        fallback = None
        idx = 0
        while True:
            di = _SP_DRVINFO_DATA_W()
            di.cbSize = sizeof(di)
            if not setupapi.SetupDiEnumDriverInfoW(hdev, byref(dev), SPDIT_CLASSDRIVER, idx, byref(di)):
                break
            idx += 1
            req = c_uint32(0)
            setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), None, 0, byref(req))
            buf = create_string_buffer(max(req.value, sizeof(_SP_DRVINFO_DETAIL_DATA_W) + 256))
            det = ctypes.cast(buf, POINTER(_SP_DRVINFO_DETAIL_DATA_W)).contents
            det.cbSize = sizeof(_SP_DRVINFO_DETAIL_DATA_W)
            sec = hwid = ""
            if setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), buf, len(buf), byref(req)):
                sec = det.SectionName
                hwid = ctypes.wstring_at(ctypes.addressof(buf) + _SP_DRVINFO_DETAIL_DATA_W.HardwareID.offset)
            if "ms_comp_winusb" in hwid.lower() or sec.upper() in ("WINUSB", "WINUSB.NT"):
                chosen = di
            elif fallback is None and "winusb" in (di.Description + " " + sec).lower():
                fallback = di

        chosen = chosen or fallback
        if chosen is None:
            return {"ok": False, "error": "未在 winusb.inf 中找到 WINUSB 驱动条目"}

        setupapi.SetupDiSetSelectedDriverW(hdev, byref(dev), byref(chosen))
        log("正在切换到系统官方 WinUSB 驱动（无需重启）...")
        need_reboot = c_int32(0)
        ok = newdev.DiInstallDevice(None, hdev, byref(dev), byref(chosen), 0, byref(need_reboot))
        err = ctypes.get_last_error()
        if not ok:
            return {"ok": False, "error": f"DiInstallDevice 失败: err={err} (0x{err:X})"}
        if need_reboot.value:
            return {"ok": False, "error": "驱动切换报告需要重启 Windows"}
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    if _read_interface_guids(inst) != [guid]:
        _write_interface_guid(inst, guid)

    time.sleep(1.5)
    paths = _find_interface_paths(guid, inst)
    if not paths:
        log("正在重启该蓝牙接口节点以激活 WinUSB...")
        run_hidden(["pnputil.exe", "/restart-device", inst], capture_output=True, timeout=20)
        time.sleep(2.0)
        paths = _find_interface_paths(guid, inst)

    if not paths:
        return {"ok": False, "error": "切换完成但未检测到 WinUSB 设备接口"}

    open_ok, open_err = _verify_open_rw(paths[0])
    if not open_ok:
        return {"ok": False, "error": f"WinUSB 接口打开失败: err={open_err}"}

    log("WinUSB 接管成功！")
    return {
        "ok": True,
        "instance_id": inst,
        "moniker": target["moniker"],
        "guid": guid,
        "dongles": list_bluetooth_usb_dongles(),
    }


def restore_dongle(instance_id: str, progress_cb=None) -> Dict:
    """Restore the validated USB interface back to its OEM/inbox Bluetooth driver."""
    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows"}

    def log(msg: str):
        if progress_cb:
            progress_cb(msg)

    target = _validate_target_instance(instance_id)
    inst = target["instance_id"]
    setupapi, newdev = _get_setup_dlls()
    hdev = setupapi.SetupDiCreateDeviceInfoList(None, None)
    if not hdev or hdev == c_void_p(-1).value:
        return {"ok": False, "error": f"SetupDiCreateDeviceInfoList 失败: {ctypes.get_last_error()}"}

    chosen_name = ""
    try:
        dev = _SP_DEVINFO_DATA()
        dev.cbSize = sizeof(dev)
        if not setupapi.SetupDiOpenDeviceInfoW(hdev, inst, None, 0, byref(dev)):
            return {"ok": False, "error": f"打开设备节点失败: {ctypes.get_last_error()}"}
        if not setupapi.SetupDiBuildDriverInfoList(hdev, byref(dev), SPDIT_COMPATDRIVER):
            return {"ok": False, "error": f"枚举兼容驱动失败: {ctypes.get_last_error()}"}

        chosen_oem = None
        chosen_bth = None
        idx = 0
        while True:
            di = _SP_DRVINFO_DATA_W()
            di.cbSize = sizeof(di)
            if not setupapi.SetupDiEnumDriverInfoW(hdev, byref(dev), SPDIT_COMPATDRIVER, idx, byref(di)):
                break
            idx += 1
            req = c_uint32(0)
            setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), None, 0, byref(req))
            buf = create_string_buffer(max(req.value, sizeof(_SP_DRVINFO_DETAIL_DATA_W) + 256))
            det = ctypes.cast(buf, POINTER(_SP_DRVINFO_DETAIL_DATA_W)).contents
            det.cbSize = sizeof(_SP_DRVINFO_DETAIL_DATA_W)
            if not setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), buf, len(buf), byref(req)):
                continue
            low_inf = det.InfFileName.lower()
            low_sec = det.SectionName.lower()
            if (low_inf.endswith(".inf") and "oem" in low_inf and ("bth" in low_sec or "bluetooth" in di.Description.lower())) or low_sec == "rsbthfilter":
                chosen_oem = di
            elif low_inf.endswith("bth.inf"):
                chosen_bth = di

        chosen = chosen_oem or chosen_bth
        if chosen is None:
            return {"ok": False, "error": "未找到兼容的原厂或系统蓝牙驱动 (oem*.inf / bth.inf)"}

        chosen_name = chosen.Description
        log(f"正在恢复蓝牙驱动: {chosen_name}...")
        setupapi.SetupDiSetSelectedDriverW(hdev, byref(dev), byref(chosen))
        need_reboot = c_int32(0)
        ok = newdev.DiInstallDevice(None, hdev, byref(dev), byref(chosen), 0, byref(need_reboot))
        err = ctypes.get_last_error()
        if not ok:
            return {"ok": False, "error": f"恢复驱动失败: err={err}"}
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    _delete_interface_guid(inst)
    time.sleep(1.5)
    log(f"已恢复原蓝牙驱动：{chosen_name}")
    return {"ok": True, "driver": chosen_name, "dongles": list_bluetooth_usb_dongles()}
