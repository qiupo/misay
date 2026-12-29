"""Built-in VB-CABLE detection, accelerated mirror download, WHQL INF installer & speaker protection."""

from __future__ import annotations

import ctypes
import hashlib
import json
import os
import shutil
import sys
import threading
import time
import urllib.request
import zipfile
from ctypes import POINTER, Structure, byref, c_int32, c_uint8, c_uint16, c_uint32, c_void_p, c_wchar_p
from pathlib import Path
from typing import Callable, Dict, Optional, Sequence, Tuple

from misay import audio_policy
from misay.paths import get_audio_backup_path, get_bundled_vbcable_zip, get_data_dir
from misay.proc_utils import run_hidden

VBCABLE_FALLBACK_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip"
MAX_VBCABLE_ZIP_BYTES = 10 * 1024 * 1024
BLACKHOLE_DEFAULT_URL = "https://existential.audio/downloads/BlackHole2ch-0.7.1.pkg"
BLACKHOLE_DEFAULT_SHA256 = "57b540f27a3e29c37e310e01bee0fdfab76733087e47f997ef9dccf851400dcf"
BLACKHOLE_DEFAULT_VERSION = "0.7.1"
MAX_BLACKHOLE_PKG_BYTES = 18 * 1024 * 1024
MIN_BLACKHOLE_PKG_BYTES = 10 * 1024

# Official VB-CABLE Pack 45 Microsoft WHQL-signed Windows 10/11 driver SHA-256 digests.
VBCABLE_WIN10_WHQL_SHA256: Dict[str, str] = {
    "vbmmecable64_win10.inf": "61c857be74831cc299d9be62f8d49d137f14063454fc54f859d5bc9b4b813daf",
    "vbaudio_cable64_win10.cat": "0a921ebadbe39cf3fa7c14ff37d1ca22565a9651244bd3ac177dc810bc99072e",
    "vbaudio_cable64_win10.sys": "f01344602472f1b527de5ee98f18987c03db48fea444e457d061e937f1d531d5",
    "vbaudio_cable64arm_win10.sys": "2dc35db3dfad0f25771a3e59af38e8b1268878ebe127476ea75fee109f2927dd",
}

VBCABLE_DOWNLOAD_SOURCES: Tuple[Dict[str, str], ...] = (
    {
        "name": "国内加速节点 1 (gh-proxy)",
        "url": "https://gh-proxy.com/https://raw.githubusercontent.com/AlekseyMartynov/action-vbcable-win/main/VBCABLE_Driver_Pack45.zip",
        "kind": "inf_pack45",
    },
    {
        "name": "国内加速节点 2 (Fastly CDN)",
        "url": "https://fastly.jsdelivr.net/gh/AlekseyMartynov/action-vbcable-win@main/VBCABLE_Driver_Pack45.zip",
        "kind": "inf_pack45",
    },
    {
        "name": "国内加速节点 3 (Gcore CDN)",
        "url": "https://gcore.jsdelivr.net/gh/AlekseyMartynov/action-vbcable-win@main/VBCABLE_Driver_Pack45.zip",
        "kind": "inf_pack45",
    },
    {
        "name": "国内加速节点 4 (Cloudflare CDN)",
        "url": "https://testingcf.jsdelivr.net/gh/AlekseyMartynov/action-vbcable-win@main/VBCABLE_Driver_Pack45.zip",
        "kind": "inf_pack45",
    },
    {
        "name": "国内加速节点 5 (gh-proxy.org)",
        "url": "https://gh-proxy.org/https://raw.githubusercontent.com/AlekseyMartynov/action-vbcable-win/main/VBCABLE_Driver_Pack45.zip",
        "kind": "inf_pack45",
    },
    {
        "name": "jsDelivr 全球节点",
        "url": "https://cdn.jsdelivr.net/gh/AlekseyMartynov/action-vbcable-win@main/VBCABLE_Driver_Pack45.zip",
        "kind": "inf_pack45",
    },
    {
        "name": "VB-Audio 官方源 (Pack 45)",
        "url": VBCABLE_FALLBACK_URL,
        "kind": "full_pack",
    },
    {
        "name": "VB-Audio 官方源 (Pack 46)",
        "url": "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack46.zip",
        "kind": "full_pack",
    },
)


def _safe_extract_zip(zip_path: Path, extract_dir: Path) -> None:
    """Safely extract a ZIP archive after blocking path traversal (Zip-Slip) entries."""
    if not zipfile.is_zipfile(zip_path):
        raise ValueError(f"无效的 ZIP 安装包: {zip_path.name}")
    base = extract_dir.resolve()
    base.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        for member in zf.infolist():
            target = (base / member.filename).resolve()
            if target != base and base not in target.parents:
                raise ValueError(f"拒绝解压越界路径: {member.filename}")
        zf.extractall(base)


def validate_vbcable_zip(zip_path: Path, expected_kind: str = "any") -> Tuple[bool, str, str]:
    """Validate a VB-CABLE archive for Zip-Slip safety and required signed files."""
    if not zip_path.is_file():
        return False, "", "安装包不存在"
    size = zip_path.stat().st_size
    if size <= 1024 or size > MAX_VBCABLE_ZIP_BYTES:
        return False, "", f"安装包大小异常（{size} B）"
    if not zipfile.is_zipfile(zip_path):
        return False, "", "不是有效的 ZIP 压缩包"

    base = Path("__misay_check__").resolve()
    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            members: Dict[str, zipfile.ZipInfo] = {}
            for info in zf.infolist():
                if info.is_dir():
                    continue
                target = (base / info.filename).resolve()
                if target != base and base not in target.parents:
                    return False, "", f"压缩包包含越界路径: {info.filename}"
                leaf = Path(info.filename).name.lower()
                if leaf:
                    members[leaf] = info

            has_setup_exe = "vbcable_setup_x64.exe" in members
            required_inf = (
                "vbmmecable64_win10.inf",
                "vbaudio_cable64_win10.cat",
                "vbaudio_cable64_win10.sys",
            )
            has_inf_pack = all(name in members for name in required_inf)

            if expected_kind == "inf_pack45":
                if not has_inf_pack:
                    return False, "", "镜像包缺少 Win10/11 WHQL 驱动文件"
                for fname, expected_sha in VBCABLE_WIN10_WHQL_SHA256.items():
                    if fname not in members:
                        if fname == "vbaudio_cable64arm_win10.sys":
                            continue
                        return False, "", f"镜像包缺少 {fname}"
                    digest = hashlib.sha256(zf.read(members[fname])).hexdigest()
                    if digest.lower() != expected_sha.lower():
                        return False, "", f"WHQL 驱动文件校验失败: {fname}"
                return True, "inf_pack45", "ok"

            if expected_kind == "full_pack":
                if not has_setup_exe:
                    return False, "", "官方包缺少 VBCABLE_Setup_x64.exe"
                return True, "full_pack", "ok"

            if has_setup_exe:
                return True, "full_pack", "ok"
            if has_inf_pack:
                for fname, expected_sha in VBCABLE_WIN10_WHQL_SHA256.items():
                    if fname not in members:
                        continue
                    digest = hashlib.sha256(zf.read(members[fname])).hexdigest()
                    if digest.lower() != expected_sha.lower():
                        return False, "", f"WHQL 驱动文件 SHA-256 不匹配: {fname}"
                return True, "inf_pack45", "ok"
            return False, "", "压缩包内未找到 VBCABLE_Setup_x64.exe 或 vbMmeCable64_win10.inf"
    except zipfile.BadZipFile:
        return False, "", "ZIP 压缩包已损坏"
    except OSError as exc:
        return False, "", f"读取安装包失败: {exc}"


def download_vbcable_zip(
    dest_path: Path,
    progress_cb: Optional[Callable[[str], None]] = None,
    sources: Optional[Sequence[Dict[str, str]]] = None,
    timeout: float = 15.0,
) -> Tuple[Path, str, str]:
    """Download VB-CABLE trying domestic CDN mirrors first, with SHA-256 validation."""
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    dest_path.parent.mkdir(parents=True, exist_ok=True)
    source_list = list(sources) if sources is not None else list(VBCABLE_DOWNLOAD_SOURCES)
    errors = []

    for src in source_list:
        name = src.get("name") or src["url"]
        url = src["url"]
        expected_kind = src.get("kind", "any")
        tmp_zip = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        try:
            log(f"正在尝试 {name} ...")
            req = urllib.request.Request(url, headers={"User-Agent": "Misay/1.0"})
            total = 0
            last_report = 0
            with urllib.request.urlopen(req, timeout=timeout) as resp, open(tmp_zip, "wb") as f:
                content_len = int(resp.headers.get("Content-Length") or 0)
                while True:
                    chunk = resp.read(16384)
                    if not chunk:
                        break
                    total += len(chunk)
                    if total > MAX_VBCABLE_ZIP_BYTES:
                        raise ValueError("下载文件超出大小上限")
                    f.write(chunk)
                    if total - last_report >= 65536 or (content_len and total >= content_len):
                        last_report = total
                        kb = max(1, total // 1024)
                        if content_len > 0:
                            tot_kb = max(1, content_len // 1024)
                            log(f"正在从 {name} 下载 ({kb} KB / {tot_kb} KB)...")
                        else:
                            log(f"正在从 {name} 下载 ({kb} KB)...")
            ok, detected_kind, reason = validate_vbcable_zip(tmp_zip, expected_kind=expected_kind)
            if not ok:
                raise ValueError(reason)
            os.replace(tmp_zip, dest_path)
            log(f"下载并校验通过：{name}（{max(1, total // 1024)} KB）")
            return dest_path, name, detected_kind
        except Exception as exc:
            tmp_zip.unlink(missing_ok=True)
            errors.append(f"{name}: {exc}")
            log(f"{name} 不可用，正在切换下一个镜像...")

    detail = "；".join(errors[-3:]) if errors else "无可用下载源"
    raise RuntimeError(
        f"所有镜像源均下载失败（{detail}）。"
        "请手动访问 https://vb-audio.com/Cable/ 下载 VBCABLE_Driver_Pack.zip，"
        "然后在本步骤点击「手动导入 ZIP」。"
    )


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


def _has_vbcable_root_node() -> bool:
    if sys.platform != "win32":
        return False
    ps = r"""
$n = Get-PnpDevice -Class MEDIA -ErrorAction SilentlyContinue | Where-Object {
    ($_.HardwareID -contains 'VBAudioVACWDM') -or ($_.FriendlyName -like '*VB-Audio Virtual Cable*')
}
if ($n) { 'YES' } else { 'NO' }
"""
    res = run_hidden(
        ["powershell.exe", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="mbcs" if sys.platform == "win32" else "utf-8",
        errors="replace",
        timeout=10,
    )
    return "YES" in (res.stdout or "")


def _install_vbcable_inf_native(
    extract_dir: Path, progress_cb: Optional[Callable[[str], None]] = None
) -> Tuple[bool, str]:
    """Install WHQL-signed vbMmeCable64_win10.inf via SetupAPI + newdev (no devcon.exe needed)."""
    if sys.platform != "win32":
        return False, "仅支持 Windows"

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    matches = sorted(extract_dir.rglob("vbMmeCable64_win10.inf"))
    if not matches:
        return False, "驱动目录中缺少 vbMmeCable64_win10.inf"
    inf_path = matches[0].resolve()
    inf_dir = inf_path.parent
    for req_name in ("vbaudio_cable64_win10.cat", "vbaudio_cable64_win10.sys"):
        if not (inf_dir / req_name).is_file():
            return False, f"驱动目录中缺少 {req_name}"

    log("正在将微软 WHQL 签名驱动导入系统驱动库...")
    run_hidden(
        ["pnputil.exe", "/add-driver", str(inf_path), "/install"],
        capture_output=True,
        text=True,
        encoding="mbcs",
        errors="replace",
        timeout=30,
    )

    hwid = "VBAudioVACWDM"
    setupapi = ctypes.WinDLL("setupapi", use_last_error=True)
    newdev = ctypes.WinDLL("newdev", use_last_error=True)
    setupapi.SetupDiGetINFClassW.restype = c_int32
    setupapi.SetupDiGetINFClassW.argtypes = [
        c_wchar_p, POINTER(_GUID), c_wchar_p, c_uint32, POINTER(c_uint32)
    ]
    setupapi.SetupDiCreateDeviceInfoList.restype = c_void_p
    setupapi.SetupDiCreateDeviceInfoList.argtypes = [POINTER(_GUID), c_void_p]
    setupapi.SetupDiCreateDeviceInfoW.restype = c_int32
    setupapi.SetupDiCreateDeviceInfoW.argtypes = [
        c_void_p, c_wchar_p, POINTER(_GUID), c_wchar_p, c_void_p, c_uint32, POINTER(_SP_DEVINFO_DATA)
    ]
    setupapi.SetupDiSetDeviceRegistryPropertyW.restype = c_int32
    setupapi.SetupDiSetDeviceRegistryPropertyW.argtypes = [
        c_void_p, POINTER(_SP_DEVINFO_DATA), c_uint32, c_void_p, c_uint32
    ]
    setupapi.SetupDiCallClassInstaller.restype = c_int32
    setupapi.SetupDiCallClassInstaller.argtypes = [c_uint32, c_void_p, POINTER(_SP_DEVINFO_DATA)]
    setupapi.SetupDiDestroyDeviceInfoList.argtypes = [c_void_p]
    newdev.UpdateDriverForPlugAndPlayDevicesW.restype = c_int32
    newdev.UpdateDriverForPlugAndPlayDevicesW.argtypes = [
        c_void_p, c_wchar_p, c_wchar_p, c_uint32, POINTER(c_int32)
    ]

    if not _has_vbcable_root_node():
        log("正在注册 VB-Audio Virtual Cable 设备节点...")
        class_guid = _GUID()
        class_name = ctypes.create_unicode_buffer(64)
        if not setupapi.SetupDiGetINFClassW(str(inf_path), byref(class_guid), class_name, 64, None):
            return False, f"SetupDiGetINFClassW 失败: err={ctypes.get_last_error()}"

        hdev = setupapi.SetupDiCreateDeviceInfoList(byref(class_guid), None)
        if not hdev or hdev == c_void_p(-1).value:
            return False, f"SetupDiCreateDeviceInfoList 失败: err={ctypes.get_last_error()}"
        try:
            devinfo = _SP_DEVINFO_DATA()
            devinfo.cbSize = ctypes.sizeof(devinfo)
            DICD_GENERATE_ID = 0x00000001
            SPDRP_HARDWAREID = 1
            DIF_REGISTERDEVICE = 0x00000019
            if not setupapi.SetupDiCreateDeviceInfoW(
                hdev, class_name.value, byref(class_guid), None, None, DICD_GENERATE_ID, byref(devinfo)
            ):
                return False, f"SetupDiCreateDeviceInfoW 失败: err={ctypes.get_last_error()}"
            hwid_buf = (hwid + "\0\0").encode("utf-16le")
            if not setupapi.SetupDiSetDeviceRegistryPropertyW(
                hdev, byref(devinfo), SPDRP_HARDWAREID, hwid_buf, len(hwid_buf)
            ):
                return False, f"SetupDiSetDeviceRegistryPropertyW 失败: err={ctypes.get_last_error()}"
            if not setupapi.SetupDiCallClassInstaller(DIF_REGISTERDEVICE, hdev, byref(devinfo)):
                return False, f"SetupDiCallClassInstaller 失败: err={ctypes.get_last_error()}"
        finally:
            setupapi.SetupDiDestroyDeviceInfoList(hdev)

    log("正在绑定 VB-Audio Virtual Cable WHQL 驱动...")
    need_reboot = c_int32(0)
    INSTALLFLAG_FORCE = 0x00000001
    ok = newdev.UpdateDriverForPlugAndPlayDevicesW(
        None, hwid, str(inf_path), INSTALLFLAG_FORCE, byref(need_reboot)
    )
    if not ok:
        err = ctypes.get_last_error()
        return False, f"UpdateDriverForPlugAndPlayDevicesW 失败: err={err} (0x{err:X})"
    if need_reboot.value:
        return True, "WHQL 驱动已安装（系统建议重启以确保全部应用识别）"
    return True, "WHQL 驱动安装完成"


def _find_vbcable_render_endpoint() -> Optional[Tuple[str, str]]:
    """Locate VB-CABLE playback endpoint across both EXE ('CABLE Input') and WHQL INF ('扬声器/Speakers (VB-Audio Virtual Cable)')."""
    ep = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "CABLE Input")
    if ep is not None:
        return ep
    for eid, name in audio_policy.list_active_endpoints(audio_policy.E_RENDER):
        low = name.lower()
        if "vb-audio virtual cable" in low and "16 ch" not in low and "16ch" not in low and "cable in 16" not in low:
            return (eid, name)
    return None


def _find_blackhole_endpoints() -> Tuple[Optional[Tuple[str, str]], Optional[Tuple[str, str]]]:
    bh_in = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "BlackHole 2ch")
    if bh_in is None:
        bh_in = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "BlackHole")
    bh_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "BlackHole 2ch")
    if bh_out is None:
        bh_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "BlackHole")
    return bh_in, bh_out


def validate_blackhole_pkg(
    pkg_path: Path,
    expected_sha256: str = "",
    *,
    check_signature: bool = True,
) -> Tuple[bool, str]:
    """Validate a BlackHole 2ch macOS installer .pkg (size, xar! magic, SHA-256, signature)."""
    p = Path(pkg_path)
    if not p.is_file():
        return False, "安装包不存在"
    try:
        size = p.stat().st_size
    except OSError as exc:
        return False, f"读取安装包失败: {exc}"
    if size < MIN_BLACKHOLE_PKG_BYTES or size > MAX_BLACKHOLE_PKG_BYTES:
        return False, f"安装包大小异常（{size} B）"
    try:
        with p.open("rb") as f:
            magic = f.read(4)
            if magic != b"xar!":
                return False, "不是有效的 macOS .pkg (xar) 安装包"
            if expected_sha256:
                h = hashlib.sha256()
                h.update(magic)
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
                digest = h.hexdigest().lower()
                if digest != expected_sha256.strip().lower():
                    return False, "SHA-256 校验失败"
    except OSError as exc:
        return False, f"读取安装包失败: {exc}"
    if check_signature and sys.platform == "darwin":
        try:
            res = run_hidden(
                ["/usr/sbin/pkgutil", "--check-signature", str(p)],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=15,
            )
            if res.returncode != 0:
                return False, "安装包 Apple 签名校验未通过"
        except Exception as exc:
            return False, f"签名校验失败: {exc}"
    return True, "ok"


def resolve_blackhole_cask_meta() -> Tuple[str, str, str]:
    """Resolve BlackHole 2ch (url, sha256, version) from Homebrew cask, or fall back to pinned defaults."""
    for brew_bin in ("/opt/homebrew/bin/brew", "/usr/local/bin/brew"):
        if not os.path.isfile(brew_bin):
            continue
        try:
            res = run_hidden(
                [brew_bin, "info", "--json=v2", "--cask", "blackhole-2ch"],
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=8,
            )
            if res.returncode == 0 and res.stdout.strip():
                data = json.loads(res.stdout)
                casks = data.get("casks") if isinstance(data, dict) else None
                if isinstance(casks, list) and casks:
                    c = casks[0]
                    url = str(c.get("url") or "").strip()
                    sha = str(c.get("sha256") or "").strip()
                    ver = str(c.get("version") or "").strip() or BLACKHOLE_DEFAULT_VERSION
                    if url.startswith("https://") and len(sha) == 64:
                        return url, sha, ver
        except Exception:
            continue
    return BLACKHOLE_DEFAULT_URL, BLACKHOLE_DEFAULT_SHA256, BLACKHOLE_DEFAULT_VERSION


def _get_cached_blackhole_pkg_path(setup_dir: Optional[Path] = None) -> Path:
    base = Path(setup_dir) if setup_dir is not None else (get_data_dir() / "setup")
    return base / f"BlackHole2ch-{BLACKHOLE_DEFAULT_VERSION}.pkg"


def download_blackhole_pkg(
    dest_dir: Path,
    progress_cb: Optional[Callable[[str], None]] = None,
    timeout: float = 25.0,
) -> Tuple[Path, str]:
    """Download and verify BlackHole 2ch .pkg into dest_dir (reusing valid cache)."""
    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    url, sha256, version = resolve_blackhole_cask_meta()
    dest_path = dest_dir / f"BlackHole2ch-{version}.pkg"
    if dest_path.is_file():
        ok, _ = validate_blackhole_pkg(dest_path, expected_sha256=sha256, check_signature=True)
        if ok:
            log(f"使用已校验的缓存安装包: {dest_path.name}")
            return dest_path, f"本地缓存 ({dest_path.name})"

    tmp_path = dest_path.with_name(f".{dest_path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        log(f"正在下载 BlackHole 2ch v{version} 官方安装包...")
        req = urllib.request.Request(url, headers={"User-Agent": "Misay/1.0"})
        total = 0
        last_report = 0
        with urllib.request.urlopen(req, timeout=timeout) as resp, tmp_path.open("wb") as f:
            content_len = int(resp.headers.get("Content-Length") or 0)
            while True:
                chunk = resp.read(32768)
                if not chunk:
                    break
                total += len(chunk)
                if total > MAX_BLACKHOLE_PKG_BYTES:
                    raise ValueError("下载文件超出大小上限")
                f.write(chunk)
                if total - last_report >= 131072 or (content_len and total >= content_len):
                    last_report = total
                    kb = max(1, total // 1024)
                    if content_len > 0:
                        log(f"正在下载 BlackHole 2ch ({kb} KB / {max(1, content_len // 1024)} KB)...")
                    else:
                        log(f"正在下载 BlackHole 2ch ({kb} KB)...")
        ok, reason = validate_blackhole_pkg(tmp_path, expected_sha256=sha256, check_signature=True)
        if not ok:
            raise ValueError(reason)
        os.replace(tmp_path, dest_path)
        log(f"下载并校验通过：BlackHole 2ch v{version}（{max(1, total // 1024)} KB）")
        return dest_path, f"官方源 (BlackHole 2ch v{version})"
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise


def _protect_speakers_and_set_mic_macos(
    before: Dict,
    log: Callable[[str], None],
) -> Dict:
    from misay.audio_bridge import refresh_audio_devices

    log("等待 BlackHole 2ch 虚拟音频设备枚举...")
    bh_in = bh_out = None
    deadline = time.monotonic() + 12.0
    while time.monotonic() < deadline:
        refresh_audio_devices()
        bh_in, bh_out = _find_blackhole_endpoints()
        if bh_in and bh_out:
            break
        time.sleep(1.0)

    # Hard Safety Rule #2: NEVER leave default output / system output on BlackHole.
    orig_render = before.get("render")
    after_mid = audio_policy.get_default_endpoints()
    cur_render = after_mid.get("render")
    if orig_render and "blackhole" not in (orig_render.get("name") or "").lower():
        if not cur_render or cur_render["id"].lower() != orig_render["id"].lower():
            log(f"正在保护并恢复默认外放设备: {orig_render['name']}...")
            audio_policy.set_default_endpoint(orig_render["id"], audio_policy.E_RENDER)
    elif cur_render and "blackhole" in (cur_render.get("name") or "").lower():
        for eid, ename in audio_policy.list_active_endpoints(audio_policy.E_RENDER):
            if "blackhole" not in ename.lower():
                log(f"检测到默认外放被切换到 BlackHole，正在恢复为: {ename}...")
                audio_policy.set_default_endpoint(eid, audio_policy.E_RENDER)
                break

    if not (bh_in and bh_out):
        return {
            "ok": False,
            "error": "BlackHole 2ch 安装完成但暂未枚举（可能需要重启 Mac 或执行 sudo killall coreaudiod）",
            "status": get_vbcable_status(),
        }

    log("正在将 BlackHole 2ch 设为默认麦克风（系统输入）...")
    audio_policy.set_default_endpoint(bh_out[0], audio_policy.E_CAPTURE)
    log("BlackHole 2ch 虚拟麦克风已就绪！")
    return {"ok": True, "already_installed": False, "status": get_vbcable_status()}


def _is_vbcable_name(name: str) -> bool:
    low = (name or "").lower()
    return "cable" in low or "vb-audio" in low or "blackhole" in low


def get_vbcable_status() -> Dict:
    if sys.platform == "darwin":
        bh_in, bh_out = _find_blackhole_endpoints()
        defaults = audio_policy.get_default_endpoints()
        def_render = defaults.get("render")
        def_capture = defaults.get("capture")
        render_name = (def_render or {}).get("name", "")
        capture_name = (def_capture or {}).get("name", "")
        setup_dir = get_data_dir() / "setup"
        cached_candidates = sorted(setup_dir.glob("BlackHole2ch*.pkg")) if setup_dir.is_dir() else []
        cached_ok = any(
            validate_blackhole_pkg(p, check_signature=False)[0] for p in cached_candidates
        )
        return {
            "installed": bool(bh_in and bh_out),
            "driver_name": "BlackHole 2ch",
            "platform": "darwin",
            "cable_input": bh_in[1] if bh_in else None,
            "cable_output": bh_out[1] if bh_out else None,
            "default_render": def_render,
            "default_capture": def_capture,
            "speaker_protected": "blackhole" not in render_name.lower(),
            "is_default_mic": "blackhole" in capture_name.lower(),
            "bundled_zip": False,
            "cached_pkg": cached_ok,
        }
    if sys.platform != "win32":
        return {
            "installed": False,
            "cable_input": None,
            "cable_output": None,
            "default_render": None,
            "default_capture": None,
            "speaker_protected": True,
            "is_default_mic": False,
            "bundled_zip": bool(get_bundled_vbcable_zip()),
        }

    cable_in = _find_vbcable_render_endpoint()
    cable_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "CABLE Output")
    defaults = audio_policy.get_default_endpoints()
    def_render = defaults.get("render")
    def_capture = defaults.get("capture")
    render_name = (def_render or {}).get("name", "")
    capture_name = (def_capture or {}).get("name", "")
    return {
        "installed": bool(cable_in and cable_out),
        "cable_input": cable_in[1] if cable_in else None,
        "cable_output": cable_out[1] if cable_out else None,
        "default_render": def_render,
        "default_capture": def_capture,
        "speaker_protected": not _is_vbcable_name(render_name),
        "is_default_mic": "cable output" in capture_name.lower(),
        "bundled_zip": bool(get_bundled_vbcable_zip()),
    }


def _protect_speakers_and_set_mic(
    before: Dict,
    log: Callable[[str], None],
) -> Dict:
    log("等待虚拟音频设备枚举...")
    cable_in = cable_out = None
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        cable_in = _find_vbcable_render_endpoint()
        cable_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "CABLE Output")
        if cable_in and cable_out:
            break
        time.sleep(1.0)

    # Protect original default playback speakers immediately!
    orig_render = before.get("render")
    after_mid = audio_policy.get_default_endpoints()
    if orig_render and not _is_vbcable_name(orig_render["name"]):
        cur_render = after_mid.get("render")
        if not cur_render or cur_render["id"].lower() != orig_render["id"].lower():
            log(f"正在保护并恢复默认外放设备: {orig_render['name']}...")
            audio_policy.set_default_endpoint(orig_render["id"], audio_policy.E_RENDER)

    if not (cable_in and cable_out):
        return {
            "ok": False,
            "error": "驱动已安装但未枚举出 CABLE 设备（可能需要重启 Windows）",
            "status": get_vbcable_status(),
        }

    log("正在将 CABLE Output 设为默认麦克风...")
    audio_policy.set_default_endpoint(cable_out[0], audio_policy.E_CAPTURE)
    log("VB-CABLE 虚拟麦克风已就绪！")
    return {"ok": True, "already_installed": False, "status": get_vbcable_status()}


def install_vbcable_from_bundle(
    progress_cb: Optional[Callable[[str], None]] = None,
    zip_override: Optional[Path] = None,
    sources: Optional[Sequence[Dict[str, str]]] = None,
) -> Dict:
    """Install VB-CABLE (Windows) or BlackHole 2ch (macOS), preserving default speakers."""
    if sys.platform == "darwin":
        def log(msg: str) -> None:
            if progress_cb:
                progress_cb(msg)

        before = audio_policy.get_default_endpoints()
        backup_path = get_audio_backup_path()
        if not backup_path.exists():
            backup_path.write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")

        st = get_vbcable_status()
        if st["installed"]:
            log("检测到 BlackHole 2ch 已安装，正在检查默认输入与外放保护...")
            if not st["speaker_protected"] and before.get("render") and "blackhole" not in before["render"]["name"].lower():
                audio_policy.set_default_endpoint(before["render"]["id"], audio_policy.E_RENDER)
            if not st["is_default_mic"]:
                ok, msg = audio_policy.set_cable_output_default_mic()
                log(msg if ok else f"设置默认麦提示: {msg}")
            return {"ok": True, "already_installed": True, "status": get_vbcable_status()}

        if zip_override is not None:
            pkg_path = Path(zip_override)
            ok, reason = validate_blackhole_pkg(pkg_path, check_signature=True)
            if not ok:
                return {"ok": False, "error": f"手动导入的 BlackHole 安装包校验失败：{reason}"}
            source_label = f"本地导入：{pkg_path.name}"
            log(f"使用手动导入安装包: {pkg_path.name}")
        else:
            pkg_path, source_label = download_blackhole_pkg(get_data_dir() / "setup", progress_cb=log)

        log("正在安装 BlackHole 2ch 虚拟音频驱动并重启 coreaudiod...")
        installed_ok = False
        try:
            sudo_check = run_hidden(["sudo", "-n", "true"], capture_output=True, timeout=5)
            if sudo_check.returncode == 0:
                res = run_hidden(
                    ["sudo", "-n", "/usr/sbin/installer", "-pkg", str(pkg_path), "-target", "/"],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=90,
                )
                if res.returncode == 0:
                    run_hidden(["sudo", "-n", "/usr/bin/killall", "coreaudiod"], capture_output=True, timeout=15)
                    installed_ok = True
        except Exception:
            installed_ok = False

        if not installed_ok:
            script = (
                "on run argv\n"
                "  set pkgPath to item 1 of argv\n"
                "  do shell script \"/usr/sbin/installer -pkg \" & quoted form of pkgPath "
                "& \" -target / && (/usr/bin/killall coreaudiod || /bin/launchctl kickstart -kp "
                "system/com.apple.audio.coreaudiod || true)\" with administrator privileges\n"
                "end run"
            )
            try:
                res = run_hidden(
                    ["/usr/bin/osascript", "-e", script, str(pkg_path)],
                    capture_output=True,
                    text=True,
                    encoding="utf-8",
                    errors="replace",
                    timeout=180,
                )
                installed_ok = res.returncode == 0
            except Exception:
                installed_ok = False

        if not installed_ok:
            return {
                "ok": False,
                "error": (
                    "管理员授权未完成。驱动包已缓存并校验通过，可重新点击安装或在终端运行："
                    f"sudo installer -pkg '{pkg_path}' -target / && sudo killall coreaudiod"
                ),
                "pkg_path": str(pkg_path),
                "status": get_vbcable_status(),
            }

        out = _protect_speakers_and_set_mic_macos(before, log)
        out["source"] = source_label
        return out

    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows 和 macOS"}

    def log(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    before = audio_policy.get_default_endpoints()
    backup_path = get_audio_backup_path()
    if not backup_path.exists():
        backup_path.write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")

    st = get_vbcable_status()
    if st["installed"]:
        log("检测到 VB-CABLE 已安装，正在检查默认录音设备...")
        if not st["is_default_mic"]:
            ok, msg = audio_policy.set_cable_output_default_mic()
            log(msg if ok else f"设置默认麦提示: {msg}")
        return {"ok": True, "already_installed": True, "status": get_vbcable_status()}

    source_label = ""
    zip_kind = "any"
    if zip_override is not None:
        zip_path = Path(zip_override)
        ok, zip_kind, reason = validate_vbcable_zip(zip_path, expected_kind="any")
        if not ok:
            return {"ok": False, "error": f"手动导入的 ZIP 校验失败：{reason}"}
        source_label = f"本地导入：{zip_path.name}"
        log(f"使用手动导入安装包: {zip_path.name}")
    else:
        bundled = get_bundled_vbcable_zip()
        if bundled is not None:
            ok, zip_kind, reason = validate_vbcable_zip(bundled, expected_kind="any")
            if ok:
                zip_path = bundled
                source_label = f"内置包：{bundled.name}"
                log(f"使用内置 VB-CABLE 安装包: {bundled.name}")
            else:
                bundled = None
        if bundled is None:
            setup_dir = get_data_dir() / "setup"
            setup_dir.mkdir(parents=True, exist_ok=True)
            cached_zip = setup_dir / "VBCABLE_Driver_Pack45.zip"
            ok_cached, cached_kind, _ = validate_vbcable_zip(cached_zip, expected_kind="any")
            if ok_cached:
                zip_path = cached_zip
                zip_kind = cached_kind
                source_label = "本地缓存"
                log(f"检测到已下载的缓存安装包: {cached_zip.name}")
            else:
                log("未找到内置驱动包，正在通过国内加速节点获取 VB-CABLE...")
                zip_path, source_label, zip_kind = download_vbcable_zip(
                    cached_zip, progress_cb=log, sources=sources
                )

    extract_dir = get_data_dir() / "setup" / "vbcable"
    if extract_dir.exists():
        shutil.rmtree(extract_dir, ignore_errors=True)
    _safe_extract_zip(zip_path, extract_dir)

    setup_matches = sorted(extract_dir.rglob("VBCABLE_Setup_x64.exe"))
    if setup_matches and zip_kind != "inf_pack45":
        installer = setup_matches[0]
        log("正在静默安装 VB-CABLE 虚拟麦克风驱动...")
        proc = run_hidden(
            [str(installer), "-i", "-h"],
            cwd=str(installer.parent),
            capture_output=True,
            text=True,
            encoding="mbcs",
            errors="replace",
            timeout=60,
        )
        if proc.returncode != 0:
            return {
                "ok": False,
                "error": f"VB-CABLE 安装程序返回退出码 {proc.returncode}",
            }
    else:
        log("正在使用微软 WHQL 签名驱动无弹窗安装 VB-CABLE...")
        ok_inf, inf_msg = _install_vbcable_inf_native(extract_dir, progress_cb=log)
        if not ok_inf:
            return {"ok": False, "error": inf_msg}
        log(inf_msg)

    res = _protect_speakers_and_set_mic(before, log)
    res["source"] = source_label
    return res


def install_vbcable_from_zip_bytes(
    filename: str,
    raw_bytes: bytes,
    progress_cb: Optional[Callable[[str], None]] = None,
) -> Dict:
    """Validate and install a manually uploaded VB-CABLE ZIP (Windows) or BlackHole PKG/ZIP (macOS)."""
    safe_name = os.path.basename((filename or "").strip())
    if sys.platform == "darwin":
        low = safe_name.lower()
        if not safe_name or not (low.endswith(".pkg") or low.endswith(".zip")):
            return {"ok": False, "error": "仅支持导入 .pkg 或包含 .pkg 的 .zip BlackHole 安装包"}
        if not raw_bytes or len(raw_bytes) > MAX_BLACKHOLE_PKG_BYTES:
            return {"ok": False, "error": f"安装包大小异常（上限 {MAX_BLACKHOLE_PKG_BYTES // (1024 * 1024)} MB）"}
        setup_dir = get_data_dir() / "setup"
        setup_dir.mkdir(parents=True, exist_ok=True)
        if low.endswith(".pkg"):
            target = setup_dir / "BlackHole_Manual_Import.pkg"
            tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
            try:
                tmp.write_bytes(raw_bytes)
                ok, reason = validate_blackhole_pkg(tmp, check_signature=True)
                if not ok:
                    tmp.unlink(missing_ok=True)
                    return {"ok": False, "error": reason}
                os.replace(tmp, target)
            except Exception as exc:
                tmp.unlink(missing_ok=True)
                return {"ok": False, "error": f"保存安装包失败: {exc}"}
            return install_vbcable_from_bundle(progress_cb=progress_cb, zip_override=target)
        # ZIP containing a .pkg
        zip_target = setup_dir / "BlackHole_Manual_Import.zip"
        tmp = zip_target.with_name(f".{zip_target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        extract_dir = setup_dir / "blackhole_import"
        try:
            tmp.write_bytes(raw_bytes)
            os.replace(tmp, zip_target)
            if extract_dir.exists():
                shutil.rmtree(extract_dir, ignore_errors=True)
            _safe_extract_zip(zip_target, extract_dir)
            pkgs = sorted(extract_dir.rglob("*.pkg"))
            if not pkgs:
                return {"ok": False, "error": "ZIP 压缩包内未找到 .pkg 安装包"}
            ok, reason = validate_blackhole_pkg(pkgs[0], check_signature=True)
            if not ok:
                return {"ok": False, "error": reason}
            return install_vbcable_from_bundle(progress_cb=progress_cb, zip_override=pkgs[0])
        except Exception as exc:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": f"解压安装包失败: {exc}"}

    if not safe_name or not safe_name.lower().endswith(".zip"):
        return {"ok": False, "error": "仅支持导入 .zip 格式的 VB-CABLE 官方安装包"}
    if not raw_bytes or len(raw_bytes) > MAX_VBCABLE_ZIP_BYTES:
        return {"ok": False, "error": f"ZIP 文件大小异常（上限 {MAX_VBCABLE_ZIP_BYTES // (1024 * 1024)} MB）"}

    setup_dir = get_data_dir() / "setup"
    setup_dir.mkdir(parents=True, exist_ok=True)
    target = setup_dir / "VBCABLE_Manual_Import.zip"
    tmp = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
    try:
        tmp.write_bytes(raw_bytes)
        ok, _, reason = validate_vbcable_zip(tmp, expected_kind="any")
        if not ok:
            tmp.unlink(missing_ok=True)
            return {"ok": False, "error": reason}
        os.replace(tmp, target)
    except Exception as exc:
        tmp.unlink(missing_ok=True)
        return {"ok": False, "error": f"保存安装包失败: {exc}"}

    return install_vbcable_from_bundle(progress_cb=progress_cb, zip_override=target)
