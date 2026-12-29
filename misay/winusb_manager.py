"""Safe Bluetooth USB dongle discovery and reversible WinUSB takeover/restore.

Strictly excludes network interfaces (MI_02, Net class, Wi-Fi/WLAN/Ethernet),
hubs, HID, and audio devices. Uses CREATE_NO_WINDOW for all subprocess calls.
"""

from __future__ import annotations

import ctypes
import json
import os
import platform
import plistlib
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
    ("0BDA", "B85B"): "Realtek RTL8852BU（推荐）",
    ("0BDA", "B85C"): "Realtek RTL8852BU（推荐）",
    ("0BDA", "8771"): "Realtek RTL8761BU（推荐）",
    ("0BDA", "877B"): "Realtek RTL8761BU（推荐）",
    ("0BDA", "A725"): "Realtek RTL8761B/BW（推荐）",
    ("0BDA", "C820"): "Realtek RTL8821C（兼容）",
    ("0BDA", "C821"): "Realtek RTL8821C（兼容）",
    ("0BDA", "C82C"): "Realtek RTL8822CU（兼容）",
    ("2357", "0604"): "TP-Link UB500 / RTL8761BU（推荐）",
    ("0B05", "190E"): "ASUS USB-BT500 / RTL8761BU（推荐）",
    ("2B89", "8761"): "绿联 / Realtek RTL8761B（推荐）",
    ("13D3", "3558"): "Realtek RTL8822CU（常见内置）",
    ("13D3", "3563"): "Realtek RTL8852BU（常见内置）",
    ("04CA", "4006"): "Realtek RTL8852BU（常见内置）",
}

_INTEL_MODELS = {
    "0025": "Intel Wireless-AC 9260",
    "0026": "Intel Wi-Fi 6 AX201",
    "0029": "Intel Wi-Fi 6 AX200",
    "0032": "Intel Wi-Fi 6E AX210",
    "0033": "Intel Wi-Fi 6E AX211",
    "0036": "Intel Wi-Fi 7 BE200",
    "0A2B": "Intel Wireless-AC 8265",
    "0AAA": "Intel Wireless-AC 9560",
}


def _classify_bt_adapter(
    vid: str, pid: str, name: str, removable: Optional[bool] = None, status: str = "OK"
) -> Dict:
    vu, pu = vid.upper(), pid.upper()
    name_l = (name or "").lower()
    is_builtin = (
        removable is False
        or vu in ("8087", "0E8D", "0CF3", "0489", "0A5C", "413C")
        or (vu, pu) in (("13D3", "3558"), ("13D3", "3563"), ("04CA", "4006"))
        or any(tok in name_l for tok in ("intel", "mediatek", "qualcomm", "atheros", "killer", "broadcom"))
    )

    caution = ""
    if (vu, pu) == ("0BDA", "B851"):
        is_rec, tier, hint = True, "recommended", _RECOMMENDED_VID_PIDS[(vu, pu)]
    elif (vu, pu) in _RECOMMENDED_VID_PIDS:
        hint = _RECOMMENDED_VID_PIDS[(vu, pu)]
        if is_builtin and removable is False:
            is_rec, tier = False, "caution"
            caution = "检测到可能是电脑内置蓝牙，接管后系统原有蓝牙外设会断开（不影响 Wi-Fi）。"
        else:
            is_rec, tier = True, "recommended"
    elif vu == "0BDA":
        if is_builtin and removable is False:
            is_rec, tier, hint = False, "caution", "Realtek 内置蓝牙（兼容）"
            caution = "检测到可能是电脑内置蓝牙，接管后系统原有蓝牙外设会断开（不影响 Wi-Fi）。"
        else:
            is_rec, tier, hint = True, "recommended", "Realtek 瑞昱（推荐）"
    elif vu == "8087":
        model = _INTEL_MODELS.get(pu, "Intel 内置蓝牙")
        is_rec, tier, hint = False, "caution", f"{model}（接管会停用系统蓝牙）"
        caution = "接管电脑内置 Intel 蓝牙后，系统蓝牙耳机/键鼠会暂时断开（不影响 Wi-Fi）；建议平时常备独立 USB 蓝牙棒。"
    elif vu == "0E8D" or (vu == "13D3" and any(k in name_l for k in ("mediatek", "mt79", "rz6"))):
        is_rec, tier, hint = False, "caution", "MediaTek / 联发科蓝牙（兼容待验证）"
        caution = "联发科内置蓝牙接管后可能停用系统蓝牙，且不同批次固件存在差异；失败可一键恢复原厂驱动。"
    elif vu in ("0CF3", "0489", "04CA"):
        is_rec, tier, hint = False, "caution", "Qualcomm / Atheros 蓝牙（兼容待验证）"
        caution = "高通蓝牙在独占模式下可能需要专用固件，如连接不稳定建议改用独立 Realtek USB 蓝牙棒。"
    elif vu in ("0A5C", "413C"):
        is_rec, tier, hint = False, "caution", "Broadcom / 博通蓝牙（兼容待验证）"
        caution = "博通蓝牙独占后系统蓝牙外设会断开；建议使用独立 Realtek USB 蓝牙棒获得最佳稳定性。"
    elif (vu, pu) == ("0A12", "0001"):
        is_rec, tier, hint = False, "not_recommended", "CSR 4.0（山寨克隆多，不推荐）"
        caution = "市面 CSR 4.0 克隆芯片极多，易出现 Reset 超时或无法配对，建议更换 Realtek RTL8761B/8851B 蓝牙棒。"
    elif vu in ("10D7", "33FA", "258A"):
        is_rec, tier, hint = False, "not_recommended", "低价免驱方案（兼容性一般）"
        caution = "部分低价免驱蓝牙棒存在非标准 HCI 行为，可能出现断连或无声。"
    else:
        is_rec = False
        tier = "caution" if is_builtin else "compatible"
        hint = "电脑内置蓝牙" if is_builtin else "通用 USB 蓝牙"
        if is_builtin:
            caution = "接管电脑内置蓝牙会停用 Windows 系统蓝牙，原有蓝牙外设会断开。"

    is_disabled = (status or "").strip().lower() not in ("ok", "")
    if is_disabled:
        disabled_msg = f"当前设备状态为 {status}，请先在设备管理器中启用该蓝牙设备。"
        caution = f"{disabled_msg} {caution}".strip()

    return {
        "is_recommended": is_rec,
        "chip_hint": hint,
        "is_builtin_likely": is_builtin,
        "support_tier": tier,
        "caution_reason": caution,
        "is_disabled": is_disabled,
    }


def _chip_hint(vid: str, pid: str, name: str) -> Tuple[bool, str]:
    meta = _classify_bt_adapter(vid, pid, name)
    return meta["is_recommended"], meta["chip_hint"]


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
            cb_size = 8 if sizeof(c_void_p) == 8 else 6
            ctypes.memmove(buf, cb_size.to_bytes(4, "little"), 4)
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


_MAC_EXCLUDED_NAME_TOKENS = (
    "wi-fi",
    "wifi",
    "wlan",
    "802.11",
    "wireless lan",
    "ethernet",
    "gigabit",
    "mass storage",
    "rtl9210",
    "hub",
)
_MAC_EXCLUDED_DEV_CLASSES = {1, 2, 3, 7, 8, 9, 10, 14}
MAC_COREBLUETOOTH_INSTANCE_ID = r"MACOS\COREBLUETOOTH\BUILTIN"
MAC_COREBLUETOOTH_MONIKER = "corebluetooth:builtin"


def _int_prop(node: Dict, key: str, default: int = -1) -> int:
    val = node.get(key)
    if isinstance(val, bool) or val is None:
        return default
    try:
        return int(val)
    except (TypeError, ValueError):
        return default


def _collect_macos_usb_ifaces(node: Dict) -> List[Tuple[int, int, int, int]]:
    out: List[Tuple[int, int, int, int]] = []
    cls_name = str(node.get("IOObjectClass") or node.get("IORegistryEntryName") or "")
    if cls_name == "IOUSBHostInterface" or "bInterfaceClass" in node:
        out.append(
            (
                _int_prop(node, "bInterfaceClass"),
                _int_prop(node, "bInterfaceSubClass"),
                _int_prop(node, "bInterfaceProtocol"),
                _int_prop(node, "bInterfaceNumber"),
            )
        )
    for child in node.get("IORegistryEntryChildren") or []:
        if isinstance(child, dict):
            child_cls = str(child.get("IOObjectClass") or "")
            if child_cls == "IOUSBHostDevice":
                continue
            out.extend(_collect_macos_usb_ifaces(child))
    return out


def _parse_macos_ioreg_usb_bt_dongles(plist_bytes: bytes) -> List[Dict]:
    """Parse `ioreg -r -c IOUSBHostDevice -a` plist output into safe Bluetooth USB dongle dicts."""
    if not plist_bytes:
        return []
    try:
        root = plistlib.loads(plist_bytes)
    except Exception:
        return []
    nodes: List[Dict] = []

    def _walk(obj) -> None:
        if isinstance(obj, list):
            for item in obj:
                _walk(item)
            return
        if not isinstance(obj, dict):
            return
        is_usb_dev = (
            str(obj.get("IOObjectClass") or "") == "IOUSBHostDevice"
            or ("idVendor" in obj and "idProduct" in obj and "bInterfaceClass" not in obj)
        )
        if is_usb_dev:
            nodes.append(obj)
        for child in obj.get("IORegistryEntryChildren") or []:
            _walk(child)

    _walk(root)

    seen_keys = set()
    out: List[Dict] = []
    for node in nodes:
        vid_i = _int_prop(node, "idVendor")
        pid_i = _int_prop(node, "idProduct")
        if vid_i <= 0 or pid_i <= 0:
            continue
        vid = f"{vid_i:04x}"
        pid = f"{pid_i:04x}"
        vu, pu = vid.upper(), pid.upper()
        loc_i = _int_prop(node, "locationID", 0)
        loc_hex = f"{loc_i:08X}" if loc_i > 0 else "00000000"
        dedup_key = (vu, pu, loc_hex)
        if dedup_key in seen_keys:
            continue

        prod_name = str(node.get("kUSBProductString") or node.get("USB Product Name") or "").strip()
        vend_name = str(node.get("kUSBVendorString") or node.get("USB Vendor Name") or "").strip()
        display_name = " ".join(p for p in (vend_name, prod_name) if p and p.lower() not in prod_name.lower()) if prod_name else (vend_name or f"USB {vu}:{pu}")
        name_l = display_name.lower()

        dev_cls = _int_prop(node, "bDeviceClass")
        dev_sub = _int_prop(node, "bDeviceSubClass")
        dev_proto = _int_prop(node, "bDeviceProtocol")
        ifaces = _collect_macos_usb_ifaces(node)

        has_bt_hci_dev = (dev_cls, dev_sub, dev_proto) == (0xE0, 0x01, 0x01)
        has_bt_hci_iface = any((c, s, p) == (0xE0, 0x01, 0x01) for c, s, p, _n in ifaces)
        is_known_bt = (
            (vu, pu) in _RECOMMENDED_VID_PIDS
            or (vu == "8087" and pu in _INTEL_MODELS)
            or (vu, pu) == ("0A12", "0001")
        )

        # Hard safety guard: never return hubs, mass storage, Ethernet, or non-BT Wi-Fi devices.
        if any(tok in name_l for tok in _MAC_EXCLUDED_NAME_TOKENS) and not has_bt_hci_iface and not is_known_bt:
            continue
        if any(tok in name_l for tok in ("mass storage", "rtl9210", "hub", "ethernet", "gigabit")):
            continue
        if dev_cls in _MAC_EXCLUDED_DEV_CLASSES and not has_bt_hci_iface:
            continue
        if ifaces and not has_bt_hci_iface and not has_bt_hci_dev and not is_known_bt:
            continue
        if not (has_bt_hci_dev or has_bt_hci_iface or is_known_bt):
            continue

        seen_keys.add(dedup_key)
        inst_id = rf"MACUSB\VID_{vu}&PID_{pu}\{loc_hex}"
        meta = _classify_bt_adapter(vid, pid, display_name, removable=True, status="OK")
        out.append(
            {
                "instance_id": inst_id,
                "vid": vid,
                "pid": pid,
                "moniker": f"usb:{vid}:{pid}",
                "name": display_name,
                "dev_class": "Bluetooth",
                "status": "OK",
                "inf": "libusb",
                "service": "libusb (免驱直通)",
                "is_winusb": True,
                "open_rw_ok": True,
                "removable": True,
                **meta,
            }
        )
    return out


def _read_active_usb_moniker() -> str:
    try:
        from misay.paths import get_config_path

        cfg_p = get_config_path()
        if cfg_p.is_file():
            raw = json.loads(cfg_p.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                return str(raw.get("usb_moniker") or "").strip().lower()
    except Exception:
        pass
    return ""


def _list_macos_bluetooth_dongles() -> List[Dict]:
    dongles: List[Dict] = []
    try:
        res = run_hidden(
            ["/usr/sbin/ioreg", "-r", "-c", "IOUSBHostDevice", "-a"],
            capture_output=True,
            timeout=10,
        )
        if res.returncode == 0 and res.stdout:
            dongles = _parse_macos_ioreg_usb_bt_dongles(res.stdout)
    except Exception:
        dongles = []

    if dongles:
        try:
            from misay import ensure_libusb_dll
            import usb1

            ensure_libusb_dll()
            with usb1.USBContext() as ctx:
                present = {
                    (f"{d.getVendorID():04x}", f"{d.getProductID():04x}")
                    for d in ctx.getDeviceList(skip_on_error=True)
                }
            for item in dongles:
                item["open_rw_ok"] = (item["vid"].lower(), item["pid"].lower()) in present
        except Exception:
            pass

    active_moniker = _read_active_usb_moniker()
    builtin_entry = {
        "instance_id": MAC_COREBLUETOOTH_INSTANCE_ID,
        "vid": "004c",
        "pid": "builtin",
        "moniker": MAC_COREBLUETOOTH_MONIKER,
        "name": "Mac 内置蓝牙 (CoreBluetooth · 仅限非 0x1812 遥控器)",
        "dev_class": "Bluetooth",
        "status": "OK",
        "inf": "CoreBluetooth",
        "service": "CoreBluetooth",
        "is_winusb": active_moniker == MAC_COREBLUETOOTH_MONIKER,
        "open_rw_ok": True,
        "removable": False,
        "is_recommended": False,
        "chip_hint": "Apple 内置蓝牙（小米 4S 0x1812 语音被系统拦截）",
        "is_builtin_likely": True,
        "support_tier": "not_recommended",
        "caution_reason": (
            "实测 macOS 系统 bluetoothd / BTLEServer 与 Windows 一样硬性拦截了 0x1812 私有语音通道。"
            "小米 4S (2717:32B8) 请直接插入独立 USB 蓝牙棒（如绿联 RTL8851BU / TP-Link UB500 RTL8761BU，"
            "纯 Type-C 接口的 Mac mini / MacBook 可通过 USB-C 转接头或扩展坞插入，"
            "免驱即插即用，不影响本机蓝牙键鼠耳机）。"
        ),
        "is_disabled": False,
    }
    dongles.append(builtin_entry)
    tier_rank = {"recommended": 0, "compatible": 1, "caution": 2, "not_recommended": 3}
    dongles.sort(
        key=lambda d: (
            not d["is_winusb"],
            tier_rank.get(d.get("support_tier", "compatible"), 2),
            bool(d.get("is_builtin_likely")),
            d["name"],
        )
    )
    return dongles


def list_bluetooth_usb_dongles() -> List[Dict]:
    """Return safe candidate Bluetooth adapters (Windows WinUSB / macOS libusb + CoreBluetooth)."""
    if sys.platform == "darwin":
        return _list_macos_bluetooth_dongles()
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
    $inst = $_.InstanceId
    $inf = (Get-PnpDeviceProperty -InstanceId $inst -KeyName DEVPKEY_Device_DriverInfPath -ErrorAction SilentlyContinue).Data
    $svc = (Get-PnpDeviceProperty -InstanceId $inst -KeyName DEVPKEY_Device_Service -ErrorAction SilentlyContinue).Data
    $caps = (Get-PnpDeviceProperty -InstanceId $inst -KeyName DEVPKEY_Device_Capabilities -ErrorAction SilentlyContinue).Data
    $rem = $null
    if ($null -ne $caps -and (([int]$caps -band 4) -ne 0)) {
        $rem = $true
    } else {
        $parent = (Get-PnpDeviceProperty -InstanceId $inst -KeyName DEVPKEY_Device_Parent -ErrorAction SilentlyContinue).Data
        if ($parent -and $parent -like 'USB\*') {
            $pcaps = (Get-PnpDeviceProperty -InstanceId $parent -KeyName DEVPKEY_Device_Capabilities -ErrorAction SilentlyContinue).Data
            if ($null -ne $pcaps -and ([int]$pcaps -gt 0)) {
                $rem = (([int]$pcaps -band 4) -ne 0)
            }
        } elseif ($null -ne $caps -and ([int]$caps -gt 0)) {
            $rem = $false
        }
    }
    [PSCustomObject]@{
        instance_id = $inst
        dev_class = [string]$_.Class
        status = [string]$_.Status
        name = [string]$_.FriendlyName
        inf = [string]$inf
        service = [string]$svc
        removable = $rem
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
        status = str(row.get("status", ""))
        rem_raw = row.get("removable", None)
        removable: Optional[bool] = rem_raw if isinstance(rem_raw, bool) else None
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
        meta = _classify_bt_adapter(vid, pid, name, removable=removable, status=status)
        out.append(
            {
                "instance_id": inst,
                "vid": vid,
                "pid": pid,
                "moniker": f"usb:{vid}:{pid}" if vid and pid else "",
                "name": name or inst,
                "dev_class": dev_class,
                "status": status,
                "inf": inf,
                "service": svc,
                "is_winusb": is_winusb,
                "open_rw_ok": open_ok,
                "removable": removable,
                **meta,
            }
        )
    tier_rank = {"recommended": 0, "compatible": 1, "caution": 2, "not_recommended": 3}
    out.sort(
        key=lambda d: (
            not d["is_winusb"],
            tier_rank.get(d.get("support_tier", "compatible"), 2),
            bool(d.get("is_builtin_likely")),
            d["name"],
        )
    )
    return out


def _check_mic_privacy_ok() -> bool:
    if sys.platform != "win32":
        return True
    import winreg

    for sub in (
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone",
        r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\microphone\NonPackaged",
    ):
        try:
            with winreg.OpenKey(winreg.HKEY_CURRENT_USER, sub, 0, winreg.KEY_QUERY_VALUE) as k:
                val, _ = winreg.QueryValueEx(k, "Value")
                if str(val).strip().lower() == "deny":
                    return False
        except OSError:
            continue
    return True


def _check_webview2_installed() -> bool:
    if sys.platform != "win32":
        return False
    import winreg

    keys = (
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
        (winreg.HKEY_CURRENT_USER, r"Software\Microsoft\EdgeUpdate\Clients\{F3017226-FE2A-4295-8BDF-00C3A9A7E4C5}"),
    )
    for root, sub in keys:
        try:
            with winreg.OpenKey(root, sub, 0, winreg.KEY_QUERY_VALUE) as k:
                pv, _ = winreg.QueryValueEx(k, "pv")
                if str(pv).strip() and str(pv).strip() != "0.0.0.0":
                    return True
        except OSError:
            continue
    return False


def inspect_system_environment() -> Dict:
    """Detect OS version, desktop vs laptop, admin/privacy/accessibility status, and BT adapters."""
    if sys.platform == "darwin":
        import grp
        from misay import ui_window
        from misay.mac_platform import is_accessibility_trusted

        ver = platform.mac_ver()[0] or "macOS"
        arch = platform.machine() or "arm64"
        build_str = ""
        model_name = "Mac"
        try:
            r_b = run_hidden(["/usr/bin/sw_vers", "-buildVersion"], capture_output=True, text=True, timeout=5)
            if r_b.returncode == 0:
                build_str = (r_b.stdout or "").strip()
        except Exception:
            pass
        try:
            r_m = run_hidden(["/usr/sbin/sysctl", "-n", "hw.model"], capture_output=True, text=True, timeout=5)
            if r_m.returncode == 0 and (r_m.stdout or "").strip():
                model_name = r_m.stdout.strip()
        except Exception:
            pass
        is_admin = False
        try:
            admin_gid = grp.getgrnam("admin").gr_gid
            is_admin = admin_gid in set(os.getgroups()) or os.geteuid() == 0
        except Exception:
            pass
        return {
            "platform": "darwin",
            "os_name": f"macOS {ver}",
            "os_build": build_str,
            "os_caption": f"macOS {ver} ({arch})",
            "model_name": model_name,
            "form_factor": "laptop" if "macbook" in model_name.lower() else "desktop",
            "is_admin": is_admin,
            "accessibility_trusted": is_accessibility_trusted(False),
            "webview2_installed": ui_window.can_use_native_ui(),
            "mic_privacy_ok": True,
            "non_usb_bluetooth": [],
            "paired_bt_devices_count": 0,
        }

    if sys.platform != "win32":
        return {
            "platform": sys.platform,
            "os_name": sys.platform,
            "os_build": 0,
            "os_caption": sys.platform,
            "form_factor": "desktop",
            "is_admin": False,
            "accessibility_trusted": True,
            "webview2_installed": False,
            "mic_privacy_ok": True,
            "non_usb_bluetooth": [],
            "paired_bt_devices_count": 0,
        }

    is_admin = False
    try:
        is_admin = bool(ctypes.windll.shell32.IsUserAnAdmin())  # type: ignore[attr-defined]
    except Exception:
        pass

    ps = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$os = Get-CimInstance Win32_OperatingSystem -ErrorAction SilentlyContinue
$enc = Get-CimInstance Win32_SystemEnclosure -ErrorAction SilentlyContinue
$chassis = @($enc.ChassisTypes | ForEach-Object { [int]$_ })
$batCount = (Get-CimInstance Win32_Battery -ErrorAction SilentlyContinue | Measure-Object).Count
$nonUsbBt = @(Get-PnpDevice -Class Bluetooth -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
    $_.InstanceId -notlike 'USB\*' -and
    $_.InstanceId -notlike 'BTH\*' -and
    $_.InstanceId -notlike 'BTHENUM\*' -and
    $_.InstanceId -notlike 'BTHLE*' -and
    $_.FriendlyName -notlike '*Enumerator*' -and
    $_.FriendlyName -notlike '*Generic Attribute*' -and
    $_.FriendlyName -notlike '*RFCOMM*' -and
    $_.FriendlyName -notlike '*Avrcp*' -and
    $_.FriendlyName -notlike '*Device Information*' -and
    $_.FriendlyName -notlike '*Protocol TDI*'
} | ForEach-Object {
    [PSCustomObject]@{ name = [string]$_.FriendlyName; instance_id = [string]$_.InstanceId; status = [string]$_.Status }
})
$pairedCount = (Get-PnpDevice -PresentOnly -ErrorAction SilentlyContinue | Where-Object {
    ($_.InstanceId -like 'BTHENUM\DEV_*' -or $_.InstanceId -like 'BTHLE\DEV_*') -and
    ($_.InstanceId -notlike '*VID&012717_PID&32B8*')
} | Measure-Object).Count
[PSCustomObject]@{
    caption = [string]$os.Caption
    build = [int]([string]$os.BuildNumber)
    chassis = $chassis
    battery_count = $batCount
    non_usb_bluetooth = $nonUsbBt
    paired_bt_devices_count = $pairedCount
} | ConvertTo-Json -Compress -Depth 4
"""
    caption = "Windows"
    build = 0
    form_factor = "desktop"
    non_usb_bt: List[Dict[str, str]] = []
    paired_count = 0
    try:
        res = run_hidden(
            ["powershell.exe", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=12,
        )
        if res.returncode == 0 and res.stdout.strip():
            data = json.loads(res.stdout.strip())
            caption = str(data.get("caption") or "Windows")
            build = int(data.get("build") or 0)
            chassis = set(int(c) for c in (data.get("chassis") or []))
            laptop_types = {8, 9, 10, 11, 14, 30, 31, 32}
            if int(data.get("battery_count") or 0) > 0 or bool(chassis & laptop_types):
                form_factor = "laptop"
            raw_non_usb = data.get("non_usb_bluetooth") or []
            if isinstance(raw_non_usb, dict):
                raw_non_usb = [raw_non_usb]
            non_usb_bt = [
                {
                    "name": str(x.get("name", "")),
                    "instance_id": str(x.get("instance_id", "")),
                    "status": str(x.get("status", "")),
                }
                for x in raw_non_usb
                if isinstance(x, dict)
            ]
            paired_count = int(data.get("paired_bt_devices_count") or 0)
    except Exception:
        pass

    os_name = "Windows 11" if build >= 22000 else ("Windows 10" if build >= 10240 else "Windows")
    return {
        "os_name": os_name,
        "os_build": build,
        "os_caption": caption,
        "form_factor": form_factor,
        "is_admin": is_admin,
        "webview2_installed": _check_webview2_installed(),
        "mic_privacy_ok": _check_mic_privacy_ok(),
        "non_usb_bluetooth": non_usb_bt,
        "paired_bt_devices_count": paired_count,
    }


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
    """Bind strictly the validated Bluetooth USB interface (WinUSB on Windows; select on macOS)."""
    if sys.platform == "darwin":
        def log(msg: str):
            if progress_cb:
                progress_cb(msg)

        target = _validate_target_instance(instance_id)
        if str(target.get("vid") or "").upper() == "0BDA" and str(target.get("moniker") or "").startswith("usb:"):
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
                if not fw_res.get("ok"):
                    log(f"固件提示：{fw_res.get('error') or '可在控制面板手动导入固件'}")
            except Exception:
                pass
        log(f"已启用蓝牙适配器：{target['name']}")
        return {
            "ok": True,
            "instance_id": target["instance_id"],
            "moniker": target["moniker"],
            "dongles": list_bluetooth_usb_dongles(),
        }
    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows 和 macOS"}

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
    if sys.platform == "darwin":
        if progress_cb:
            progress_cb("macOS 无需替换系统驱动，已取消当前适配器选择。")
        return {
            "ok": True,
            "instance_id": instance_id,
            "restored_driver": "macOS 默认状态",
            "dongles": list_bluetooth_usb_dongles(),
        }
    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows 和 macOS"}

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
            low_desc = (di.Description or "").lower()
            is_vendor_bt = low_inf.endswith(".inf") and "oem" in low_inf and any(
                tok in low_sec or tok in low_desc or tok in low_inf
                for tok in ("bth", "bluetooth", "rsbthfilter", "rtk", "ibtusb", "mtkbt", "qcbt", "qca", "bcbt")
            )
            if is_vendor_bt or low_sec == "rsbthfilter":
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
