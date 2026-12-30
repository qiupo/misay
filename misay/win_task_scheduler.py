"""Windows Task Scheduler helper using native COM (Schedule.Service) with safe fallbacks.

Avoids spawning ``schtasks.exe`` on the normal path because third-party HIPS/AV
rules (e.g. Huorong ``immune_v6`` / ``immune_name_execcreate_malware``) can
silently terminate ``schtasks.exe`` with exit code ``0xFFFFFFFF`` (-1).

Fallback order ONLY when COM itself raises an error:
1. ``schtasks.exe`` (treats exit code 1 with non-empty output as legitimate not-found)
2. PowerShell ``ScheduledTasks`` cmdlet (environment variables, no code interpolation)
"""

from __future__ import annotations

import contextlib
import ctypes
import logging
import os
import sys
import tempfile
import uuid
from ctypes import POINTER, Structure, byref, c_int16, c_int32, c_uint16, c_uint32, c_uint64, c_void_p, c_wchar_p
from pathlib import Path
from typing import Iterator, Optional

from misay.proc_utils import check_output_hidden, run_hidden

CLSID_TASK_SCHEDULER = "{0F87369F-A4E5-4CFC-BD3E-73E6154572DD}"
IID_ITASK_SERVICE = "{2FABA4C7-4DA9-4013-9697-20CC3FD40F85}"

CLSCTX_INPROC_SERVER = 0x1
COINIT_MULTITHREADED = 0x0
RPC_E_CHANGED_MODE = 0x80010106
HRESULT_FILE_NOT_FOUND = 0x80070002
HRESULT_PATH_NOT_FOUND = 0x80070003

TASK_CREATE_OR_UPDATE = 6
TASK_LOGON_INTERACTIVE_TOKEN = 3
VT_EMPTY = 0

_NAME_SAM_COMPATIBLE = 2

_SLOT_RELEASE = 2
_SLOT_TASK_SERVICE_GET_FOLDER = 7
_SLOT_TASK_SERVICE_CONNECT = 10
_SLOT_TASK_FOLDER_GET_TASK = 13
_SLOT_TASK_FOLDER_DELETE_TASK = 15
_SLOT_TASK_FOLDER_REGISTER_TASK = 16
_SLOT_REGISTERED_TASK_GET_ENABLED = 10

_MISSING_HRESULTS = (HRESULT_FILE_NOT_FOUND, HRESULT_PATH_NOT_FOUND)
_FALLBACK_TIMEOUT_SCHTASKS = 10
_FALLBACK_TIMEOUT_POWERSHELL = 15


class _GUID(Structure):
    _fields_ = [
        ("Data1", c_uint32),
        ("Data2", c_uint16),
        ("Data3", c_uint16),
        ("Data4", ctypes.c_ubyte * 8),
    ]

    @classmethod
    def from_str(cls, text: str) -> "_GUID":
        return cls.from_buffer_copy(uuid.UUID(text).bytes_le)


class _VARIANT(Structure):
    _fields_ = [
        ("vt", c_uint16),
        ("wReserved1", c_uint16),
        ("wReserved2", c_uint16),
        ("wReserved3", c_uint16),
        ("data", (c_uint64 * 2) if ctypes.sizeof(c_void_p) == 8 else (c_uint32 * 2)),
    ]


def _empty_variant() -> _VARIANT:
    v = _VARIANT()
    v.vt = VT_EMPTY
    return v


def _vtable_fn(obj_ptr: c_void_p, index: int, restype, *argtypes):
    vtable = ctypes.cast(obj_ptr, POINTER(POINTER(c_void_p))).contents
    fn_type = ctypes.WINFUNCTYPE(restype, c_void_p, *argtypes)
    return fn_type(vtable[index])


def _release(obj_ptr: c_void_p) -> None:
    if obj_ptr:
        _vtable_fn(obj_ptr, _SLOT_RELEASE, c_uint32)(obj_ptr)


def _format_hr(hr: int) -> str:
    return f"0x{hr & 0xFFFFFFFF:08X}"


@contextlib.contextmanager
def _open_root_folder() -> Iterator[tuple[ctypes.WinDLL, c_void_p]]:
    """Open Task Scheduler 2.0 COM root folder ``\\`` safely on the current thread."""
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

    oleaut32 = ctypes.WinDLL("oleaut32")
    oleaut32.SysAllocString.restype = c_void_p
    oleaut32.SysAllocString.argtypes = [c_wchar_p]
    oleaut32.SysFreeString.restype = None
    oleaut32.SysFreeString.argtypes = [c_void_p]

    hr_init = int(ole32.CoInitializeEx(None, COINIT_MULTITHREADED))
    hr_init_u32 = hr_init & 0xFFFFFFFF
    should_uninit = hr_init_u32 in (0, 1)
    if hr_init_u32 not in (0, 1, RPC_E_CHANGED_MODE):
        raise OSError(f"CoInitializeEx failed: {_format_hr(hr_init)}")

    p_svc = c_void_p()
    p_folder = c_void_p()
    try:
        clsid = _GUID.from_str(CLSID_TASK_SCHEDULER)
        iid = _GUID.from_str(IID_ITASK_SERVICE)
        hr = int(ole32.CoCreateInstance(byref(clsid), None, CLSCTX_INPROC_SERVER, byref(iid), byref(p_svc)))
        if hr != 0 or not p_svc.value:
            raise OSError(f"CoCreateInstance(ITaskService) failed: {_format_hr(hr)}")

        empty = _empty_variant()
        connect_fn = _vtable_fn(p_svc, _SLOT_TASK_SERVICE_CONNECT, c_int32, _VARIANT, _VARIANT, _VARIANT, _VARIANT)
        hr = int(connect_fn(p_svc, empty, empty, empty, empty))
        if hr != 0:
            raise OSError(f"ITaskService::Connect failed: {_format_hr(hr)}")

        b_root = oleaut32.SysAllocString("\\")
        if not b_root:
            raise MemoryError("SysAllocString('\\') returned NULL")
        try:
            get_folder_fn = _vtable_fn(p_svc, _SLOT_TASK_SERVICE_GET_FOLDER, c_int32, c_void_p, POINTER(c_void_p))
            hr = int(get_folder_fn(p_svc, b_root, byref(p_folder)))
        finally:
            oleaut32.SysFreeString(b_root)

        if hr != 0 or not p_folder.value:
            raise OSError(f"ITaskService::GetFolder('\\') failed: {_format_hr(hr)}")

        yield oleaut32, p_folder
    finally:
        _release(p_folder)
        _release(p_svc)
        if should_uninit:
            ole32.CoUninitialize()


def _com_task_exists(task_name: str) -> bool:
    with _open_root_folder() as (oleaut32, p_folder):
        b_name = oleaut32.SysAllocString(task_name)
        if not b_name:
            raise MemoryError("SysAllocString(task_name) returned NULL")
        p_task = c_void_p()
        try:
            get_task_fn = _vtable_fn(p_folder, _SLOT_TASK_FOLDER_GET_TASK, c_int32, c_void_p, POINTER(c_void_p))
            hr = int(get_task_fn(p_folder, b_name, byref(p_task)))
        finally:
            oleaut32.SysFreeString(b_name)

        hr_u32 = hr & 0xFFFFFFFF
        if hr_u32 in _MISSING_HRESULTS:
            return False
        if hr != 0 or not p_task.value:
            raise OSError(f"ITaskFolder::GetTask({task_name!r}) failed: {_format_hr(hr)}")

        try:
            enabled = c_int16(0)
            get_enabled_fn = _vtable_fn(p_task, _SLOT_REGISTERED_TASK_GET_ENABLED, c_int32, POINTER(c_int16))
            hr_en = int(get_enabled_fn(p_task, byref(enabled)))
            if hr_en == 0:
                return bool(enabled.value != 0)
            return True
        finally:
            _release(p_task)


def _com_register_task_xml(task_name: str, xml_text: str) -> None:
    with _open_root_folder() as (oleaut32, p_folder):
        b_name = oleaut32.SysAllocString(task_name)
        b_xml = oleaut32.SysAllocString(xml_text)
        p_task = c_void_p()
        try:
            if not b_name or not b_xml:
                raise MemoryError("SysAllocString returned NULL in RegisterTask")
            empty = _empty_variant()
            register_fn = _vtable_fn(
                p_folder,
                _SLOT_TASK_FOLDER_REGISTER_TASK,
                c_int32,
                c_void_p,
                c_void_p,
                c_int32,
                _VARIANT,
                _VARIANT,
                c_int32,
                _VARIANT,
                POINTER(c_void_p),
            )
            hr = int(
                register_fn(
                    p_folder,
                    b_name,
                    b_xml,
                    TASK_CREATE_OR_UPDATE,
                    empty,
                    empty,
                    TASK_LOGON_INTERACTIVE_TOKEN,
                    empty,
                    byref(p_task),
                )
            )
            if hr != 0:
                raise OSError(f"ITaskFolder::RegisterTask({task_name!r}) failed: {_format_hr(hr)}")
        finally:
            _release(p_task)
            if b_xml:
                oleaut32.SysFreeString(b_xml)
            if b_name:
                oleaut32.SysFreeString(b_name)


def _com_delete_task(task_name: str) -> None:
    with _open_root_folder() as (oleaut32, p_folder):
        b_name = oleaut32.SysAllocString(task_name)
        if not b_name:
            raise MemoryError("SysAllocString(task_name) returned NULL")
        try:
            delete_fn = _vtable_fn(p_folder, _SLOT_TASK_FOLDER_DELETE_TASK, c_int32, c_void_p, c_int32)
            hr = int(delete_fn(p_folder, b_name, 0))
        finally:
            oleaut32.SysFreeString(b_name)

        hr_u32 = hr & 0xFFFFFFFF
        if hr == 0 or hr_u32 in _MISSING_HRESULTS:
            return
        raise OSError(f"ITaskFolder::DeleteTask({task_name!r}) failed: {_format_hr(hr)}")


def _subprocess_encoding() -> str:
    return "mbcs" if sys.platform == "win32" else "utf-8"


def _schtasks_query(task_name: str) -> bool:
    res = run_hidden(
        ["schtasks.exe", "/query", "/tn", task_name],
        capture_output=True,
        text=True,
        encoding=_subprocess_encoding(),
        errors="replace",
        timeout=_FALLBACK_TIMEOUT_SCHTASKS,
    )
    if res.returncode == 0:
        return True
    combined = f"{res.stdout or ''}{res.stderr or ''}".strip()
    if res.returncode == 1 and combined:
        return False
    raise RuntimeError(f"schtasks /query failed ({res.returncode}): {combined}")


def _powershell_query(task_name: str) -> bool:
    env = os.environ.copy()
    env["MISAY_TASK_NAME"] = task_name
    cmd = (
        "$t = Get-ScheduledTask -TaskName $env:MISAY_TASK_NAME -ErrorAction SilentlyContinue; "
        "if ($t -and ($t.State -ne 'Disabled')) { 'ENABLED' } else { 'DISABLED' }"
    )
    res = run_hidden(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding=_subprocess_encoding(),
        errors="replace",
        env=env,
        timeout=_FALLBACK_TIMEOUT_POWERSHELL,
    )
    if res.returncode != 0:
        raise RuntimeError(f"PowerShell Get-ScheduledTask failed ({res.returncode}): {res.stdout} {res.stderr}")
    return "ENABLED" in (res.stdout or "")


def _write_temp_xml(xml_text: str) -> str:
    with tempfile.NamedTemporaryFile("w", suffix=".xml", encoding="utf-16", delete=False) as tf:
        tf.write(xml_text)
        return tf.name


def _schtasks_register_xml(task_name: str, xml_text: str) -> None:
    xml_path = _write_temp_xml(xml_text)
    try:
        res = run_hidden(
            ["schtasks.exe", "/create", "/tn", task_name, "/xml", xml_path, "/f"],
            capture_output=True,
            text=True,
            encoding=_subprocess_encoding(),
            errors="replace",
            timeout=_FALLBACK_TIMEOUT_SCHTASKS,
        )
        if res.returncode != 0:
            raise RuntimeError(f"schtasks /create failed ({res.returncode}): {res.stdout} {res.stderr}")
    finally:
        Path(xml_path).unlink(missing_ok=True)


def _powershell_register_xml(task_name: str, xml_text: str) -> None:
    xml_path = _write_temp_xml(xml_text)
    try:
        env = os.environ.copy()
        env["MISAY_TASK_NAME"] = task_name
        env["MISAY_TASK_XML"] = xml_path
        cmd = (
            "Register-ScheduledTask -TaskName $env:MISAY_TASK_NAME "
            "-Xml ([System.IO.File]::ReadAllText($env:MISAY_TASK_XML)) -Force | Out-Null"
        )
        res = run_hidden(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
            capture_output=True,
            text=True,
            encoding=_subprocess_encoding(),
            errors="replace",
            env=env,
            timeout=_FALLBACK_TIMEOUT_POWERSHELL,
        )
        if res.returncode != 0:
            raise RuntimeError(f"PowerShell Register-ScheduledTask failed ({res.returncode}): {res.stdout} {res.stderr}")
    finally:
        Path(xml_path).unlink(missing_ok=True)


def _schtasks_delete(task_name: str) -> None:
    res = run_hidden(
        ["schtasks.exe", "/delete", "/tn", task_name, "/f"],
        capture_output=True,
        text=True,
        encoding=_subprocess_encoding(),
        errors="replace",
        timeout=_FALLBACK_TIMEOUT_SCHTASKS,
    )
    if res.returncode != 0:
        raise RuntimeError(f"schtasks /delete failed ({res.returncode}): {res.stdout} {res.stderr}")


def _powershell_delete(task_name: str) -> None:
    env = os.environ.copy()
    env["MISAY_TASK_NAME"] = task_name
    cmd = (
        "if (Get-ScheduledTask -TaskName $env:MISAY_TASK_NAME -ErrorAction SilentlyContinue) { "
        "Unregister-ScheduledTask -TaskName $env:MISAY_TASK_NAME -Confirm:$false }"
    )
    res = run_hidden(
        ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", cmd],
        capture_output=True,
        text=True,
        encoding=_subprocess_encoding(),
        errors="replace",
        env=env,
        timeout=_FALLBACK_TIMEOUT_POWERSHELL,
    )
    if res.returncode != 0:
        raise RuntimeError(f"PowerShell Unregister-ScheduledTask failed ({res.returncode}): {res.stdout} {res.stderr}")


def win_task_exists(task_name: str, logger: Optional[logging.Logger] = None) -> bool:
    """Return True if the Windows Scheduled Task exists and is enabled."""
    errors: list[str] = []
    for label, fn in (
        ("COM", _com_task_exists),
        ("schtasks", _schtasks_query),
        ("PowerShell", _powershell_query),
    ):
        try:
            return bool(fn(task_name))
        except Exception as exc:
            errors.append(f"{label}: {exc}")
            if logger is not None:
                logger.warning("Scheduled task query via %s failed for %s: %s", label, task_name, exc)
    if logger is not None:
        logger.error("All scheduled task query backends failed for %s (%s)", task_name, "; ".join(errors))
    return False


def win_register_task_xml(task_name: str, xml_text: str, logger: Optional[logging.Logger] = None) -> None:
    """Create or update a Windows Scheduled Task from XML."""
    errors: list[str] = []
    for label, fn in (
        ("COM", _com_register_task_xml),
        ("schtasks", _schtasks_register_xml),
        ("PowerShell", _powershell_register_xml),
    ):
        try:
            fn(task_name, xml_text)
            return
        except Exception as exc:
            errors.append(f"{label}: {exc}")
            if logger is not None:
                logger.warning("Scheduled task register via %s failed for %s: %s", label, task_name, exc)
    raise RuntimeError(f"Failed to register scheduled task {task_name!r}: {'; '.join(errors)}")


def win_delete_task(task_name: str, logger: Optional[logging.Logger] = None) -> None:
    """Delete a Windows Scheduled Task (idempotent if already absent)."""
    errors: list[str] = []
    for label, fn in (
        ("COM", _com_delete_task),
        ("schtasks", _schtasks_delete),
        ("PowerShell", _powershell_delete),
    ):
        try:
            fn(task_name)
            return
        except Exception as exc:
            errors.append(f"{label}: {exc}")
            if logger is not None:
                logger.warning("Scheduled task delete via %s failed for %s: %s", label, task_name, exc)
    raise RuntimeError(f"Failed to delete scheduled task {task_name!r}: {'; '.join(errors)}")


def _get_username_ex_sam() -> str:
    secur32 = ctypes.WinDLL("secur32", use_last_error=True)
    secur32.GetUserNameExW.restype = ctypes.c_ubyte
    secur32.GetUserNameExW.argtypes = [c_int32, c_wchar_p, POINTER(c_uint32)]
    size = c_uint32(256)
    buf = ctypes.create_unicode_buffer(size.value)
    if secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, buf, byref(size)) and buf.value:
        return buf.value.strip()
    if size.value > 256:
        buf = ctypes.create_unicode_buffer(size.value)
        if secur32.GetUserNameExW(_NAME_SAM_COMPATIBLE, buf, byref(size)) and buf.value:
            return buf.value.strip()
    return ""


def get_current_windows_user() -> str:
    """Return ``DOMAIN\\User`` in-process without spawning ``whoami`` when possible."""
    try:
        sam = _get_username_ex_sam()
        if sam and "\\" in sam:
            return sam
    except Exception:
        pass
    domain = os.environ.get("USERDOMAIN", "").strip()
    user = os.environ.get("USERNAME", "").strip()
    if domain and user:
        return f"{domain}\\{user}"
    try:
        out = check_output_hidden(
            ["whoami"],
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=5,
        ).strip()
        if "\\" in out:
            return out
    except Exception:
        pass
    if user:
        return user
    return "Administrator"
