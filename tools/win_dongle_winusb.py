#!/usr/bin/env python3
"""Reversible WinUSB switcher for a Bluetooth USB MI_00 interface.

Pass the target PnP InstanceId as the second CLI arg or via MISAY_DONGLE_ID.
Never touches MI_02 (Wi-Fi) or Ethernet adapters.
"""

import ctypes
import os
import subprocess
import sys
import time
import uuid
import winreg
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

TARGET_INSTANCE_ID = ""
DEV_PARAMS_KEY = ""
INTERFACE_GUID = ""


def _configure_target(instance_id: str) -> None:
    global TARGET_INSTANCE_ID, DEV_PARAMS_KEY, INTERFACE_GUID
    TARGET_INSTANCE_ID = instance_id.strip()
    DEV_PARAMS_KEY = rf"SYSTEM\CurrentControlSet\Enum\{TARGET_INSTANCE_ID}\Device Parameters"
    INTERFACE_GUID = (
        "{" + str(uuid.uuid5(uuid.NAMESPACE_DNS, "misay.winusb." + TARGET_INSTANCE_ID.upper())).upper() + "}"
    )


if os.environ.get("MISAY_DONGLE_ID", "").strip():
    _configure_target(os.environ["MISAY_DONGLE_ID"])

DI_ENUMSINGLEINF = 0x00010000
DI_FLAGSEX_ALLOWEXCLUDEDDRVS = 0x00000800
SPDIT_CLASSDRIVER = 1
SPDIT_COMPATDRIVER = 2
DIOD_INHERIT_CLASSDRVS = 2


class GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", c_uint8 * 8),
    ]


class SP_DEVINFO_DATA(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("ClassGuid", GUID),
        ("DevInst", c_uint32),
        ("Reserved", c_void_p),
    ]


class SP_DEVICE_INTERFACE_DATA(Structure):
    _fields_ = [
        ("cbSize", c_uint32),
        ("InterfaceClassGuid", GUID),
        ("Flags", c_uint32),
        ("Reserved", c_void_p),
    ]


class SP_DEVINSTALL_PARAMS_W(Structure):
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


class SP_DRVINFO_DATA_W(Structure):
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


class SP_DRVINFO_DETAIL_DATA_W(Structure):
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


def make_guid(s: str) -> GUID:
    g = GUID()
    ctypes.memmove(byref(g), uuid.UUID(s).bytes_le, 16)
    return g


def write_interface_guid(guid_str: str):
    k = winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, DEV_PARAMS_KEY, 0, winreg.KEY_SET_VALUE | winreg.KEY_QUERY_VALUE)
    try:
        winreg.SetValueEx(k, "DeviceInterfaceGUIDs", 0, winreg.REG_MULTI_SZ, [guid_str])
    finally:
        winreg.CloseKey(k)


def read_interface_guids():
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DEV_PARAMS_KEY, 0, winreg.KEY_QUERY_VALUE)
        try:
            val, _ = winreg.QueryValueEx(k, "DeviceInterfaceGUIDs")
            return val
        finally:
            winreg.CloseKey(k)
    except OSError:
        return None


def delete_interface_guid():
    try:
        k = winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, DEV_PARAMS_KEY, 0, winreg.KEY_SET_VALUE)
        try:
            winreg.DeleteValue(k, "DeviceInterfaceGUIDs")
        finally:
            winreg.CloseKey(k)
    except FileNotFoundError:
        pass


def find_interface_paths(guid_str: str):
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    setupapi.SetupDiGetClassDevsW.restype = c_void_p
    setupapi.SetupDiGetClassDevsW.argtypes = [POINTER(GUID), c_wchar_p, c_void_p, c_uint32]
    setupapi.SetupDiEnumDeviceInterfaces.argtypes = [
        c_void_p, c_void_p, POINTER(GUID), c_uint32, POINTER(SP_DEVICE_INTERFACE_DATA)
    ]
    setupapi.SetupDiGetDeviceInterfaceDetailW.argtypes = [
        c_void_p, POINTER(SP_DEVICE_INTERFACE_DATA), c_void_p, c_uint32, POINTER(c_uint32), c_void_p
    ]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]

    g = make_guid(guid_str)
    hdev = setupapi.SetupDiGetClassDevsW(byref(g), None, None, 0x12)
    paths = []
    if hdev == c_void_p(-1).value:
        return paths
    try:
        did = SP_DEVICE_INTERFACE_DATA()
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
                if "vid_0bda&pid_b851&mi_00" in path.lower():
                    paths.append(path)
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)
    return paths


def verify_open_rw(path: str):
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateFileW.restype = c_void_p
    k32.CreateFileW.argtypes = [c_wchar_p, c_uint32, c_uint32, c_void_p, c_uint32, c_uint32, c_void_p]
    k32.CloseHandle.argtypes = [c_void_p]
    h = k32.CreateFileW(path, 0xC0000000, 3, None, 3, 0x40000000, None)
    if h == c_void_p(-1).value or not h:
        return False, ctypes.get_last_error()
    k32.CloseHandle(h)
    return True, 0


def show_status():
    ps = r"""
[Console]::OutputEncoding=[Text.Encoding]::UTF8
$id = $env:MISAY_PS_TARGET_ID
Write-Host "=== TARGET MI_00 BLUETOOTH NODE ==="
$dev = Get-PnpDevice -InstanceId $id -ErrorAction SilentlyContinue
if ($dev) {
    Write-Host ("  Status=$($dev.Status) Problem=$($dev.Problem) Class=$($dev.Class) Name=$($dev.FriendlyName)")
}
Get-PnpDeviceProperty -InstanceId $id -KeyName DEVPKEY_Device_DriverInfPath,DEVPKEY_Device_DriverInfSection,DEVPKEY_Device_Service -ErrorAction SilentlyContinue | ForEach-Object {
    Write-Host ("  $($_.KeyName) = $($_.Data)")
}
Write-Host "=== UNTOUCHED SIBLING & ETHERNET CHECK ==="
Get-PnpDevice -ErrorAction SilentlyContinue | Where-Object { $_.InstanceId -like 'USB\VID_0BDA&PID_B851&MI_02*' } | ForEach-Object {
    Write-Host ("  MI_02 WiFi: Status=$($_.Status) Problem=$($_.Problem) Name=$($_.FriendlyName)")
}
Get-NetAdapter | Where-Object { $_.InterfaceDescription -like '*Intel*Ethernet*' } | ForEach-Object {
    Write-Host ("  Ethernet: Status=$($_.Status) Desc=$($_.InterfaceDescription)")
}
"""
    env = {**os.environ, "MISAY_PS_TARGET_ID": TARGET_INSTANCE_ID}
    out = subprocess.check_output(
        ["powershell", "-NoProfile", "-Command", ps],
        stderr=subprocess.STDOUT,
        env=env,
    ).decode("utf-8", errors="replace")
    print(out.strip())
    print(f"Interface GUID: {INTERFACE_GUID}")
    print(f"Registry DeviceInterfaceGUIDs: {read_interface_guids()}")
    paths = find_interface_paths(INTERFACE_GUID)
    print(f"Active GUID interfaces: {paths}")
    for p in paths:
        ok, err = verify_open_rw(p)
        print(f"  CreateFileW(RW) -> ok={ok} err={err}")


def get_setup_dlls():
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    newdev = ctypes.WinDLL("newdev", use_last_error=True)
    setupapi.SetupDiCreateDeviceInfoList.restype = c_void_p
    setupapi.SetupDiCreateDeviceInfoList.argtypes = [c_void_p, c_void_p]
    setupapi.SetupDiGetDeviceInstallParamsW.restype = c_int32
    setupapi.SetupDiGetDeviceInstallParamsW.argtypes = [c_void_p, c_void_p, POINTER(SP_DEVINSTALL_PARAMS_W)]
    setupapi.SetupDiSetDeviceInstallParamsW.restype = c_int32
    setupapi.SetupDiSetDeviceInstallParamsW.argtypes = [c_void_p, c_void_p, POINTER(SP_DEVINSTALL_PARAMS_W)]
    setupapi.SetupDiBuildDriverInfoList.restype = c_int32
    setupapi.SetupDiBuildDriverInfoList.argtypes = [c_void_p, c_void_p, c_uint32]
    setupapi.SetupDiOpenDeviceInfoW.restype = c_int32
    setupapi.SetupDiOpenDeviceInfoW.argtypes = [c_void_p, c_wchar_p, c_void_p, c_uint32, POINTER(SP_DEVINFO_DATA)]
    setupapi.SetupDiEnumDriverInfoW.restype = c_int32
    setupapi.SetupDiEnumDriverInfoW.argtypes = [c_void_p, POINTER(SP_DEVINFO_DATA), c_uint32, c_uint32, POINTER(SP_DRVINFO_DATA_W)]
    setupapi.SetupDiGetDriverInfoDetailW.restype = c_int32
    setupapi.SetupDiGetDriverInfoDetailW.argtypes = [
        c_void_p, POINTER(SP_DEVINFO_DATA), POINTER(SP_DRVINFO_DATA_W), c_void_p, c_uint32, POINTER(c_uint32)
    ]
    setupapi.SetupDiSetSelectedDriverW.restype = c_int32
    setupapi.SetupDiSetSelectedDriverW.argtypes = [c_void_p, POINTER(SP_DEVINFO_DATA), POINTER(SP_DRVINFO_DATA_W)]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]
    newdev.DiInstallDevice.restype = c_int32
    newdev.DiInstallDevice.argtypes = [c_void_p, c_void_p, POINTER(SP_DEVINFO_DATA), POINTER(SP_DRVINFO_DATA_W), c_uint32, POINTER(c_int32)]
    return setupapi, newdev


def takeover():
    assert sizeof(SP_DEVINSTALL_PARAMS_W) == 584, f"Unexpected sizeof(SP_DEVINSTALL_PARAMS_W)={sizeof(SP_DEVINSTALL_PARAMS_W)}"
    print(f"Step 1: Pre-writing DeviceInterfaceGUIDs={INTERFACE_GUID} ...")
    write_interface_guid(INTERFACE_GUID)

    setupapi, newdev = get_setup_dlls()
    win_dir = os.environ.get("SystemRoot", r"C:\Windows")
    inf_path = os.path.join(win_dir, "INF", "winusb.inf")

    hdev = setupapi.SetupDiCreateDeviceInfoList(None, None)
    if not hdev or hdev == c_void_p(-1).value:
        print(f"ERROR: SetupDiCreateDeviceInfoList err={ctypes.get_last_error()}")
        return 1

    try:
        params = SP_DEVINSTALL_PARAMS_W()
        params.cbSize = sizeof(params)
        setupapi.SetupDiGetDeviceInstallParamsW(hdev, None, byref(params))
        params.Flags |= DI_ENUMSINGLEINF
        params.FlagsEx |= DI_FLAGSEX_ALLOWEXCLUDEDDRVS
        params.DriverPath = inf_path
        if not setupapi.SetupDiSetDeviceInstallParamsW(hdev, None, byref(params)):
            print(f"ERROR: SetupDiSetDeviceInstallParamsW err={ctypes.get_last_error()}")
            return 1

        if not setupapi.SetupDiBuildDriverInfoList(hdev, None, SPDIT_CLASSDRIVER):
            print(f"ERROR: SetupDiBuildDriverInfoList(winusb.inf) err={ctypes.get_last_error()}")
            return 1

        dev = SP_DEVINFO_DATA()
        dev.cbSize = sizeof(dev)
        if not setupapi.SetupDiOpenDeviceInfoW(hdev, TARGET_INSTANCE_ID, None, DIOD_INHERIT_CLASSDRVS, byref(dev)):
            print(f"ERROR: SetupDiOpenDeviceInfoW err={ctypes.get_last_error()}")
            return 1

        chosen = None
        fallback = None
        idx = 0
        while True:
            di = SP_DRVINFO_DATA_W()
            di.cbSize = sizeof(di)
            if not setupapi.SetupDiEnumDriverInfoW(hdev, byref(dev), SPDIT_CLASSDRIVER, idx, byref(di)):
                break
            idx += 1
            req = c_uint32(0)
            setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), None, 0, byref(req))
            buf = create_string_buffer(max(req.value, sizeof(SP_DRVINFO_DETAIL_DATA_W) + 256))
            det = ctypes.cast(buf, POINTER(SP_DRVINFO_DETAIL_DATA_W)).contents
            det.cbSize = sizeof(SP_DRVINFO_DETAIL_DATA_W)
            sec = ""
            inf = ""
            hwid = ""
            if setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), buf, len(buf), byref(req)):
                sec = det.SectionName
                inf = det.InfFileName
                hwid = ctypes.wstring_at(ctypes.addressof(buf) + SP_DRVINFO_DETAIL_DATA_W.HardwareID.offset)
            print(f"  driver[{idx}]: desc={di.Description!r} sec={sec!r} inf={inf!r} hwid={hwid!r}")
            if "ms_comp_winusb" in hwid.lower() or sec.upper() in ("WINUSB", "WINUSB.NT"):
                chosen = di
            elif fallback is None and "winusb" in (di.Description + " " + sec).lower():
                fallback = di

        if chosen is None:
            chosen = fallback
        if chosen is None:
            print("ERROR: Could not find WINUSB entry in winusb.inf")
            return 2

        if not setupapi.SetupDiSetSelectedDriverW(hdev, byref(dev), byref(chosen)):
            print(f"WARNING: SetupDiSetSelectedDriverW err={ctypes.get_last_error()}")

        print(f"Step 2: Calling DiInstallDevice({chosen.Description!r}) ...")
        need_reboot = c_int32(0)
        ok = newdev.DiInstallDevice(None, hdev, byref(dev), byref(chosen), 0, byref(need_reboot))
        err = ctypes.get_last_error()
        print(f"DiInstallDevice ok={ok} err={err} (0x{err:X}) needReboot={bool(need_reboot.value)}")
        if not ok:
            return 3
        if need_reboot.value:
            print("WARNING: needReboot=True reported")
            return 4
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    print("Step 3: Re-verifying DeviceInterfaceGUIDs ...")
    if read_interface_guids() != [INTERFACE_GUID]:
        write_interface_guid(INTERFACE_GUID)

    time.sleep(1.5)
    paths = find_interface_paths(INTERFACE_GUID)
    if not paths:
        print("Step 4: GUID interface not active yet; restarting MI_00 via pnputil ...")
        subprocess.run(["pnputil.exe", "/restart-device", TARGET_INSTANCE_ID], check=False)
        time.sleep(2.0)
        paths = find_interface_paths(INTERFACE_GUID)

    if not paths:
        print("ERROR: Active WinUSB interface GUID still not found after restart")
        return 5

    ok, err = verify_open_rw(paths[0])
    print(f"Step 5: Verified open {paths[0]} -> ok={ok} err={err}")
    return 0 if ok else 6


def restore():
    setupapi, newdev = get_setup_dlls()
    hdev = setupapi.SetupDiCreateDeviceInfoList(None, None)
    if not hdev or hdev == c_void_p(-1).value:
        print(f"ERROR: SetupDiCreateDeviceInfoList err={ctypes.get_last_error()}")
        return 1
    try:
        dev = SP_DEVINFO_DATA()
        dev.cbSize = sizeof(dev)
        if not setupapi.SetupDiOpenDeviceInfoW(hdev, TARGET_INSTANCE_ID, None, 0, byref(dev)):
            print(f"ERROR: SetupDiOpenDeviceInfoW err={ctypes.get_last_error()}")
            return 1
        if not setupapi.SetupDiBuildDriverInfoList(hdev, byref(dev), SPDIT_COMPATDRIVER):
            print(f"ERROR: SetupDiBuildDriverInfoList err={ctypes.get_last_error()}")
            return 1

        chosen_oem = None
        chosen_bth = None
        idx = 0
        while True:
            di = SP_DRVINFO_DATA_W()
            di.cbSize = sizeof(di)
            if not setupapi.SetupDiEnumDriverInfoW(hdev, byref(dev), SPDIT_COMPATDRIVER, idx, byref(di)):
                break
            idx += 1
            req = c_uint32(0)
            setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), None, 0, byref(req))
            buf = create_string_buffer(max(req.value, sizeof(SP_DRVINFO_DETAIL_DATA_W) + 256))
            det = ctypes.cast(buf, POINTER(SP_DRVINFO_DETAIL_DATA_W)).contents
            det.cbSize = sizeof(SP_DRVINFO_DETAIL_DATA_W)
            if not setupapi.SetupDiGetDriverInfoDetailW(hdev, byref(dev), byref(di), buf, len(buf), byref(req)):
                continue
            print(f"  compat[{idx}]: desc={di.Description!r} inf={det.InfFileName!r} sec={det.SectionName!r}")
            low_inf = det.InfFileName.lower()
            if low_inf.endswith("oem64.inf") or det.SectionName.lower() == "rsbthfilter":
                chosen_oem = di
            elif low_inf.endswith("bth.inf"):
                chosen_bth = di

        chosen = chosen_oem or chosen_bth
        if chosen is None:
            print("ERROR: No compatible Bluetooth driver found (oem64.inf / bth.inf)")
            return 2

        setupapi.SetupDiSetSelectedDriverW(hdev, byref(dev), byref(chosen))
        need_reboot = c_int32(0)
        ok = newdev.DiInstallDevice(None, hdev, byref(dev), byref(chosen), 0, byref(need_reboot))
        err = ctypes.get_last_error()
        print(f"Restore DiInstallDevice({chosen.Description!r}) ok={ok} err={err} needReboot={bool(need_reboot.value)}")
        if not ok:
            return 3
    finally:
        setupapi.SetupDiDestroyDeviceInfoList(hdev)

    delete_interface_guid()
    time.sleep(1.5)
    return 0


def main():
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    if len(sys.argv) not in (2, 3) or sys.argv[1] not in ("status", "takeover", "restore"):
        print("Usage: win_dongle_winusb.py {status|takeover|restore} [instance_id]")
        print("  (or set MISAY_DONGLE_ID; prefer misay.winusb_manager for automatic safety checks)")
        return 1
    if len(sys.argv) == 3:
        _configure_target(sys.argv[2])
    if not TARGET_INSTANCE_ID:
        print("ERROR: Missing target PnP InstanceId. Pass it as arg 2 or set MISAY_DONGLE_ID.")
        print("       Example: set MISAY_DONGLE_ID=USB\\VID_0BDA&PID_B851&MI_00\\<instance>")
        return 1
    cmd = sys.argv[1]
    rc = 0
    if cmd == "takeover":
        rc = takeover()
    elif cmd == "restore":
        rc = restore()
    show_status()
    return rc


if __name__ == "__main__":
    raise SystemExit(main())
