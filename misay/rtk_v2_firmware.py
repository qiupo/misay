"""Realtek RTL8851BU cold-boot RTBTCore epatch v2 firmware parser and HCI loader.

Matches Linux kernel drivers/bluetooth/btrtl.c (rtlbt_parse_firmware_v2 &
rtl_download_firmware) byte-for-byte so the Ugreen 0BDA:B851 USB dongle recovers
cleanly after a full PC power-off or USB replug.
"""

from __future__ import annotations

import asyncio
import glob
import logging
import os
import shutil
import struct
import sys
import urllib.request
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from misay import __version__

RTL_ROM_LMP_8851B = 0x8851
REALTEK_COMPANY_ID = 0x005D
INTEL_COMPANY_ID = 0x0002
DRIVERSTORE_RTK_GLOB = r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter*\*"
DRIVERSTORE_RTK_GLOBS: List[str] = [
    r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter*\*",
    r"C:\Windows\System32\DriverStore\FileRepository\*rtk*\*",
    r"C:\Windows\System32\DriverStore\FileRepository\*realtek*\*",
    r"C:\Windows\System32\DriverStore\FileRepository\bth*\rtl*",
]
MAX_FIRMWARE_BYTES = 2 * 1024 * 1024
LINUX_FIRMWARE_RTK_URLS: Tuple[str, ...] = (
    "https://gitlab.com/kernel-firmware/linux-firmware/-/raw/main/rtl_bt/{filename}",
    "https://git.kernel.org/pub/scm/linux/kernel/git/firmware/linux-firmware.git/plain/rtl_bt/{filename}",
)
RTL_LMP_SUB_FIRMWARES: Dict[int, Tuple[str, Optional[str]]] = {
    0x8851: ("rtl8851bu_fw.bin", None),
    0x8761: ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    0x8821: ("rtl8821c_fw.bin", "rtl8821c_config.bin"),
    0x8822: ("rtl8822cu_fw.bin", "rtl8822cu_config.bin"),
    0x8852: ("rtl8852bu_fw.bin", "rtl8852bu_config.bin"),
}
RTL_VID_PID_FIRMWARES: Dict[Tuple[str, str], Tuple[str, Optional[str]]] = {
    ("0BDA", "B851"): ("rtl8851bu_fw.bin", None),
    ("0BDA", "B85B"): ("rtl8852bu_fw.bin", "rtl8852bu_config.bin"),
    ("0BDA", "B85C"): ("rtl8852bu_fw.bin", "rtl8852bu_config.bin"),
    ("0BDA", "8771"): ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    ("0BDA", "877B"): ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    ("0BDA", "A725"): ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    ("0BDA", "C820"): ("rtl8821c_fw.bin", "rtl8821c_config.bin"),
    ("0BDA", "C821"): ("rtl8821c_fw.bin", "rtl8821c_config.bin"),
    ("0BDA", "C82C"): ("rtl8822cu_fw.bin", "rtl8822cu_config.bin"),
    ("2357", "0604"): ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    ("0B05", "190E"): ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    ("2B89", "8761"): ("rtl8761bu_fw.bin", "rtl8761bu_config.bin"),
    ("13D3", "3558"): ("rtl8822cu_fw.bin", "rtl8822cu_config.bin"),
    ("13D3", "3563"): ("rtl8852bu_fw.bin", "rtl8852bu_config.bin"),
    ("04CA", "4006"): ("rtl8852bu_fw.bin", "rtl8852bu_config.bin"),
}

# Map substring in Windows DriverStore Realtek filenames -> canonical bumble.drivers.rtk names.
_RTK_FW_ALIAS_RULES: List[Tuple[str, str]] = [
    ("rtl8761b", "rtl8761bu_fw.bin"),
    ("rtl8761c", "rtl8761cu_fw.bin"),
    ("rtl8761a", "rtl8761a_fw.bin"),
    ("rtl8821c", "rtl8821c_fw.bin"),
    ("rtl8822c", "rtl8822cu_fw.bin"),
    ("rtl8852a", "rtl8852au_fw.bin"),
    ("rtl8852b", "rtl8852bu_fw.bin"),
    ("rtl8852c", "rtl8852cu_fw.bin"),
    ("rtl8851b", "rtl8851b_bt_fw_rom_patch.dat"),
]
_RTK_CFG_ALIAS_RULES: List[Tuple[str, str]] = [
    ("rtl8761b", "rtl8761bu_config.bin"),
    ("rtl8761c", "rtl8761cu_config.bin"),
    ("rtl8821c", "rtl8821c_config.bin"),
    ("rtl8822c", "rtl8822cu_config.bin"),
    ("rtl8852a", "rtl8852au_config.bin"),
    ("rtl8852b", "rtl8852bu_config.bin"),
    ("rtl8852c", "rtl8852cu_config.bin"),
]


def harvest_driverstore_rtk_firmwares(
    cache_dir: Path, source_globs: Optional[List[str]] = None
) -> List[str]:
    """Copy Realtek BT firmware blobs from Windows DriverStore into cache_dir with canonical aliases."""
    if source_globs is None:
        if sys.platform != "win32":
            return []
        source_globs = DRIVERSTORE_RTK_GLOBS

    cache_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    seen_sources = set()
    for pattern in source_globs:
        for src_str in sorted(glob.glob(pattern)):
            src = Path(src_str)
            norm_key = str(src).lower()
            if norm_key in seen_sources:
                continue
            seen_sources.add(norm_key)
            if not src.is_file():
                continue
            low = src.name.lower()
            if not (low.startswith("rtl") and (low.endswith(".dat") or low.endswith(".bin"))):
                continue

            # Preserve original filename
            dst_orig = cache_dir / src.name
            if not dst_orig.exists() or dst_orig.stat().st_size != src.stat().st_size:
                try:
                    shutil.copy2(src, dst_orig)
                    copied.append(dst_orig.name)
                except OSError:
                    continue

            # Also provide canonical bumble.drivers.rtk / RTL8851B alias
            is_cfg = "config" in low
            rules = _RTK_CFG_ALIAS_RULES if is_cfg else _RTK_FW_ALIAS_RULES
            for needle, alias_name in rules:
                if needle in low:
                    if not is_cfg and "fw" not in low and "patch" not in low:
                        continue
                    dst_alias = cache_dir / alias_name
                    if not dst_alias.exists() or dst_alias.stat().st_size != src.stat().st_size:
                        try:
                            shutil.copy2(src, dst_alias)
                            copied.append(alias_name)
                        except OSError:
                            pass
                    break
    return copied


def _alias_names_for_rtk_file(filename: str) -> List[str]:
    low = filename.lower()
    is_cfg = "config" in low
    rules = _RTK_CFG_ALIAS_RULES if is_cfg else _RTK_FW_ALIAS_RULES
    aliases: List[str] = []
    for needle, alias_name in rules:
        if needle in low:
            if not is_cfg and "fw" not in low and "patch" not in low:
                continue
            if alias_name.lower() != low:
                aliases.append(alias_name)
            break
    return aliases


def validate_rtk_firmware_bytes(filename: str, data: bytes) -> Tuple[bool, str]:
    """Validate Realtek BT firmware or config blob headers before caching."""
    if not data:
        return False, "固件文件为空"
    if len(data) > MAX_FIRMWARE_BYTES:
        return False, f"固件文件过大（{len(data)} B，上限 {MAX_FIRMWARE_BYTES} B）"

    low = filename.lower()
    if "config" in low:
        if len(data) < 6 or data[:4] != b"\x55\xab\x23\x87":
            return False, "无效的 Realtek 配置文件（缺少 55 AB 23 87 文件头）"
        return True, "ok"

    if len(data) < 1024:
        return False, f"固件文件过短（{len(data)} B）"
    if "8851b" in low or data[:8] == RTL_EPATCH_SIGNATURE_V2:
        if data[:8] != RTL_EPATCH_SIGNATURE_V2 or data[-4:] != RTL_EXTENSION_SIG:
            return False, "无效的 RTBTCore v2 固件（签名或尾部校验不匹配）"
        return True, "ok"
    if data[:8] not in (b"Realtech", RTL_EPATCH_SIGNATURE_V2):
        return False, "无法识别的 Realtek 固件文件头（应为 Realtech 或 RTBTCore）"
    return True, "ok"


def save_rtk_firmware_bytes(filename: str, data: bytes, cache_dir: Path) -> List[str]:
    """Safely validate and atomically cache a Realtek firmware/config blob plus aliases."""
    raw_name = (filename or "").strip()
    if not raw_name or "/" in raw_name or "\\" in raw_name or ".." in raw_name:
        raise ValueError("非法固件文件名")
    if not raw_name.lower().endswith((".dat", ".bin")):
        raise ValueError("仅支持 .dat 或 .bin 固件文件")

    ok, reason = validate_rtk_firmware_bytes(raw_name, data)
    if not ok:
        raise ValueError(reason)

    cache_dir.mkdir(parents=True, exist_ok=True)
    targets = [raw_name] + _alias_names_for_rtk_file(raw_name)
    saved: List[str] = []
    for name in targets:
        dst = cache_dir / name
        tmp = dst.with_name(f".{name}.{os.getpid()}.tmp")
        try:
            tmp.write_bytes(data)
            os.replace(tmp, dst)
            saved.append(name)
        except Exception:
            tmp.unlink(missing_ok=True)
            raise
    return saved


def find_cached_rtl8851b_firmware(cache_dir: Path, explicit_path: str = "") -> Optional[Path]:
    """Return the first existing RTL8851B firmware path from explicit path or cache."""
    candidates: List[Path] = []
    if explicit_path:
        candidates.append(Path(explicit_path))
    candidates.extend(
        [
            cache_dir / "rtl8851b_bt_fw_rom_patch.dat",
            cache_dir / "rtl8851bu_fw.bin",
        ]
    )
    for c in candidates:
        if c.is_file():
            return c
    return None


def download_rtk_firmware_from_upstream(
    filename: str,
    cache_dir: Path,
    logger: Optional[logging.Logger] = None,
    url_templates: Optional[Tuple[str, ...]] = None,
    timeout: float = 20.0,
) -> Optional[Path]:
    """Download a Realtek firmware/config file from upstream linux-firmware mirrors."""
    templates = url_templates or LINUX_FIRMWARE_RTK_URLS
    log = logger or logging.getLogger("misay.firmware")
    for tpl in templates:
        url = tpl.format(filename=filename)
        try:
            req = urllib.request.Request(url, headers={"User-Agent": f"Misay/{__version__}"})
            with urllib.request.urlopen(req, timeout=timeout) as resp:
                data = resp.read(MAX_FIRMWARE_BYTES + 1)
            ok, reason = validate_rtk_firmware_bytes(filename, data)
            if not ok:
                log.warning("Upstream firmware %s rejected: %s", url, reason)
                continue
            save_rtk_firmware_bytes(filename, data, cache_dir)
            log.info("Downloaded firmware %s (%d bytes) from %s", filename, len(data), url)
            return cache_dir / filename
        except Exception as exc:
            log.warning("Firmware download failed from %s: %r", url, exc)
    return None


def _resolve_target_rtk_files(
    vid: str = "", pid: str = "", lmp_subversion: Optional[int] = None
) -> Tuple[Optional[str], Optional[str]]:
    if lmp_subversion is not None and lmp_subversion in RTL_LMP_SUB_FIRMWARES:
        return RTL_LMP_SUB_FIRMWARES[lmp_subversion]
    if vid and pid:
        return RTL_VID_PID_FIRMWARES.get((vid.upper(), pid.upper()), (None, None))
    return (None, None)


def ensure_rtk_firmware_files(
    cache_dir: Path,
    vid: str = "",
    pid: str = "",
    lmp_subversion: Optional[int] = None,
    progress_cb: Optional[Callable[[str], None]] = None,
    logger: Optional[logging.Logger] = None,
    allow_download: bool = True,
    url_templates: Optional[Tuple[str, ...]] = None,
) -> Dict[str, Any]:
    """Ensure Realtek BT firmware is available via cache -> DriverStore -> linux-firmware."""
    def _emit(msg: str) -> None:
        if progress_cb:
            progress_cb(msg)

    cache_dir.mkdir(parents=True, exist_ok=True)
    fw_name, cfg_name = _resolve_target_rtk_files(vid=vid, pid=pid, lmp_subversion=lmp_subversion)

    def _find_local() -> Optional[Path]:
        if lmp_subversion == RTL_ROM_LMP_8851B or fw_name == "rtl8851bu_fw.bin":
            return find_cached_rtl8851b_firmware(cache_dir)
        if fw_name and (cache_dir / fw_name).is_file():
            return cache_dir / fw_name
        return None

    existing = _find_local()
    cfg_ok = (cfg_name is None) or (cache_dir / cfg_name).is_file()
    if existing is not None and cfg_ok:
        return {
            "ok": True,
            "source": "cache",
            "fw_path": str(existing),
            "files": [existing.name] + ([cfg_name] if cfg_name else []),
            "error": "",
        }

    harvested = harvest_driverstore_rtk_firmwares(cache_dir)
    if harvested:
        _emit(f"已从本机 Windows 驱动库提取 {len(harvested)} 个 Realtek 固件文件")
    local_after_harvest = _find_local()
    cfg_ok = (cfg_name is None) or (cache_dir / cfg_name).is_file()
    if local_after_harvest is not None and cfg_ok:
        return {
            "ok": True,
            "source": "driverstore",
            "fw_path": str(local_after_harvest),
            "files": harvested or [local_after_harvest.name],
            "error": "",
        }

    if not fw_name:
        if harvested:
            return {
                "ok": True,
                "source": "driverstore",
                "fw_path": None,
                "files": harvested,
                "error": "",
            }
        return {
            "ok": False,
            "source": "missing",
            "fw_path": None,
            "files": [],
            "error": "未匹配到对应的 Realtek 固件型号（请手动导入 .dat/.bin）",
        }

    if not allow_download:
        return {
            "ok": False,
            "source": "missing",
            "fw_path": str(local_after_harvest) if local_after_harvest else None,
            "files": harvested,
            "error": f"本地未找到固件 {fw_name}",
        }

    downloaded: List[str] = []
    if local_after_harvest is None:
        _emit(f"本机未找到 {fw_name}，正在从 linux-firmware 在线获取...")
        dl_fw = download_rtk_firmware_from_upstream(
            fw_name, cache_dir, logger=logger, url_templates=url_templates
        )
        if dl_fw is not None:
            downloaded.append(dl_fw.name)
            local_after_harvest = _find_local() or dl_fw

    if cfg_name and not (cache_dir / cfg_name).is_file():
        _emit(f"正在获取配套配置 {cfg_name}...")
        dl_cfg = download_rtk_firmware_from_upstream(
            cfg_name, cache_dir, logger=logger, url_templates=url_templates
        )
        if dl_cfg is not None:
            downloaded.append(dl_cfg.name)

    if local_after_harvest is not None:
        _emit(f"固件已就绪: {local_after_harvest.name}")
        return {
            "ok": True,
            "source": "download" if downloaded else "driverstore",
            "fw_path": str(local_after_harvest),
            "files": downloaded or harvested,
            "error": "",
        }

    return {
        "ok": False,
        "source": "missing",
        "fw_path": None,
        "files": downloaded or harvested,
        "error": f"无法在线获取 {fw_name}，请检查网络或点击「手动导入固件」导入本地 .dat/.bin 文件",
    }


def get_firmware_cache_status(cache_dir: Optional[Path] = None) -> Dict[str, Any]:
    """Summarize cached Realtek firmware blobs for UI and diagnostics."""
    if cache_dir is None:
        from misay.paths import get_firmware_cache_dir

        target_dir = get_firmware_cache_dir()
    else:
        target_dir = Path(cache_dir)
    files: List[Dict[str, Any]] = []
    if target_dir.is_dir():
        for p in sorted(target_dir.iterdir()):
            if p.is_file() and p.suffix.lower() in (".dat", ".bin"):
                files.append({"name": p.name, "size": p.stat().st_size})
    return {
        "cache_dir": str(target_dir),
        "count": len(files),
        "has_rtl8851b": bool(find_cached_rtl8851b_firmware(target_dir)),
        "files": files,
    }
RTL_EPATCH_SIGNATURE_V2 = b"RTBTCore"
RTL_EXTENSION_SIG = bytes((0x51, 0x04, 0xFD, 0x77))

RTL_PATCH_SNIPPETS = 0x01
RTL_PATCH_DUMMY_HEADER = 0x02
RTL_PATCH_SECURITY_HEADER = 0x03

RTL_FRAG_LEN = 252
HCI_OP_READ_ROM_VERSION = 0xFC6D
HCI_OP_READ_REG16 = 0xFC61
HCI_OP_DOWNLOAD = 0xFC20
RTL_SEC_PROJ_PARAM = bytes((0x10, 0xA4, 0xAD, 0x00, 0xB0))


def parse_rtbtcore_v2(fw_bytes: bytes, rom_version: int, key_id: int = 0) -> bytes:
    """Parse an RTBTCore epatch v2 firmware image and return ordered patch bytes."""
    if len(fw_bytes) < 27:
        raise ValueError(f"Firmware too short: {len(fw_bytes)} bytes")
    if fw_bytes[:8] != RTL_EPATCH_SIGNATURE_V2:
        raise ValueError(f"Unexpected firmware signature: {fw_bytes[:8]!r}")
    if fw_bytes[-4:] != RTL_EXTENSION_SIG:
        raise ValueError(f"Unexpected firmware footer: {fw_bytes[-4:].hex(' ')}")

    # Matches btrtl.c: iov.len = btrtl_dev->fw_len - 7 (cuts tail metadata + ext sig).
    body = fw_bytes[:-7]
    body_len = len(body)
    _, _, num_sections = struct.unpack_from("<8s8sI", body, 0)

    off = 20
    # Store (prio, -insert_seq, data) to match btrtl_insert_ordered_subsec tie-breaking.
    matched: List[Tuple[int, int, bytes]] = []
    seq = 0

    for _ in range(num_sections):
        if off + 8 > body_len:
            break
        opcode, section_len = struct.unpack_from("<II", body, off)
        off += 8
        if off + section_len > body_len:
            break
        sec_data = body[off : off + section_len]
        off += section_len

        if opcode not in (RTL_PATCH_SNIPPETS, RTL_PATCH_DUMMY_HEADER, RTL_PATCH_SECURITY_HEADER):
            continue
        if opcode == RTL_PATCH_SECURITY_HEADER and key_id == 0:
            continue
        if len(sec_data) < 4:
            raise ValueError(f"Section opcode={opcode} truncated header ({len(sec_data)}B)")

        num_subsecs, _ = struct.unpack_from("<HH", sec_data, 0)
        soff = 4
        for _ in range(num_subsecs):
            if soff + 8 > len(sec_data):
                break
            eco, prio, b2, _, subsec_len = struct.unpack_from("<BBBBI", sec_data, soff)
            soff += 8
            if soff + subsec_len > len(sec_data):
                break
            sub_data = sec_data[soff : soff + subsec_len]
            soff += subsec_len

            if eco != (rom_version + 1):
                continue
            if opcode == RTL_PATCH_SECURITY_HEADER and b2 != key_id:
                continue

            matched.append((prio, -seq, sub_data))
            seq += 1

    if not matched:
        raise ValueError(
            f"No matching RTBTCore v2 subsections for rom_version={rom_version}, key_id={key_id}"
        )

    matched.sort(key=lambda item: (item[0], item[1]))
    return b"".join(item[2] for item in matched)


def build_download_fragments(payload: bytes, frag_len: int = RTL_FRAG_LEN) -> List[Tuple[int, bytes]]:
    """Split patch payload into (index, chunk) tuples matching Linux rtl_download_firmware."""
    fw_len = len(payload)
    frag_num = fw_len // frag_len + 1
    fragments: List[Tuple[int, bytes]] = []
    j = 0
    for i in range(frag_num):
        idx = j
        j += 1
        if idx == 0x7F:
            j = 1
        start = i * frag_len
        if i == frag_num - 1:
            idx |= 0x80
            chunk = payload[start:]
        else:
            chunk = payload[start : start + frag_len]
        fragments.append((idx, chunk))
    return fragments


def _extract_raw_rp(event) -> bytes:
    rp = event.return_parameters
    if isinstance(rp, (bytes, bytearray, memoryview)):
        return bytes(rp)
    return bytes(rp)


async def ensure_rtl8851b_firmware(host, fw_path: str, logger: logging.Logger) -> str:
    """Upload RTBTCore v2 firmware if the RTL8851BU dongle is in cold-boot ROM mode.

    Returns 'already_loaded' when warm firmware is active, or 'uploaded' after download.
    """
    from bumble import hci

    ver_resp = await asyncio.wait_for(
        host.send_command(
            hci.HCI_Read_Local_Version_Information_Command(),
            check_result=False,
        ),
        timeout=5.0,
    )
    vrp = ver_resp.return_parameters
    lmp_sub = vrp.lmp_subversion
    logger.info(
        "HCI local version: hci_ver=%d hci_sub=0x%04X lmp_ver=%d lmp_sub=0x%04X company=0x%04X",
        vrp.hci_version,
        vrp.hci_subversion,
        vrp.lmp_version,
        lmp_sub,
        vrp.company_identifier,
    )

    if lmp_sub != RTL_ROM_LMP_8851B:
        logger.info("RTL8851BU warm firmware already active (lmp_sub=0x%04X); skipping upload", lmp_sub)
        return "already_loaded"

    path = Path(fw_path)
    if not path.exists():
        raise FileNotFoundError(f"RTL8851BU firmware blob missing: {path}")

    # 1. Read ROM version (0xFC6D)
    rom_resp = await asyncio.wait_for(
        host.send_command(
            hci.HCI_Command(parameters=b"", op_code=HCI_OP_READ_ROM_VERSION),
            check_result=False,
        ),
        timeout=5.0,
    )
    rom_rp = _extract_raw_rp(rom_resp)
    if len(rom_rp) != 2 or rom_rp[0] != 0:
        raise RuntimeError(f"Read ROM version (0xFC6D) failed: {rom_rp.hex(' ')}")
    rom_version = rom_rp[1]
    logger.info("RTL8851BU cold-boot ROM mode detected: rom_version=%d", rom_version)

    # 2. Read security key_id (0xFC61 RTL_SEC_PROJ)
    key_id = 0
    key_resp = await asyncio.wait_for(
        host.send_command(
            hci.HCI_Command(parameters=RTL_SEC_PROJ_PARAM, op_code=HCI_OP_READ_REG16),
            check_result=False,
        ),
        timeout=5.0,
    )
    key_rp = _extract_raw_rp(key_resp)
    if len(key_rp) == 3 and key_rp[0] == 0:
        key_id = key_rp[1]
    logger.info("RTL8851BU key_id=%d (raw=%s)", key_id, key_rp.hex(" "))

    # 3. Parse and fragment firmware
    payload = parse_rtbtcore_v2(path.read_bytes(), rom_version=rom_version, key_id=key_id)
    fragments = build_download_fragments(payload)
    logger.info("Uploading RTL8851BU firmware: %d bytes in %d fragments", len(payload), len(fragments))

    for i, (idx, chunk) in enumerate(fragments):
        resp = await asyncio.wait_for(
            host.send_command(
                hci.HCI_Command(parameters=bytes([idx]) + chunk, op_code=HCI_OP_DOWNLOAD),
                check_result=False,
            ),
            timeout=5.0,
        )
        rp = _extract_raw_rp(resp)
        if len(rp) < 1 or rp[0] != 0:
            raise RuntimeError(
                f"RTL8851BU fw download failed at frag {i}/{len(fragments)} idx=0x{idx:02X}: {rp.hex(' ')}"
            )

    await asyncio.sleep(0.1)
    after_resp = await asyncio.wait_for(
        host.send_command(
            hci.HCI_Read_Local_Version_Information_Command(),
            check_result=False,
        ),
        timeout=5.0,
    )
    arp = after_resp.return_parameters
    logger.info(
        "RTL8851BU firmware upload complete: hci_sub=0x%04X lmp_sub=0x%04X",
        arp.hci_subversion,
        arp.lmp_subversion,
    )
    return "uploaded"


async def ensure_controller_firmware(host, fw_path: str, logger: logging.Logger) -> str:
    """Dispatch controller firmware initialization to the highest-priority matching plugin."""
    from bumble import hci
    from misay.paths import get_data_dir
    from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext
    from misay.plugins.loader import load_firmware_providers

    ver_resp = await asyncio.wait_for(
        host.send_command(
            hci.HCI_Read_Local_Version_Information_Command(),
            check_result=False,
        ),
        timeout=5.0,
    )
    vrp = ver_resp.return_parameters
    info = ControllerVersionInfo(
        hci_version=int(vrp.hci_version),
        hci_subversion=int(vrp.hci_subversion),
        lmp_version=int(vrp.lmp_version),
        lmp_subversion=int(vrp.lmp_subversion),
        company_identifier=int(vrp.company_identifier),
    )
    ctx = FirmwareContext(
        firmware_path=fw_path,
        cache_dir=get_data_dir() / "firmware" / "rtk",
        logger=logger,
    )

    last_error: Optional[Exception] = None
    for provider in load_firmware_providers():
        try:
            if provider.matches(info):
                logger.info(
                    "Running firmware plugin '%s' (%s) for company=0x%04X lmp_sub=0x%04X",
                    provider.name,
                    provider.source,
                    info.company_identifier,
                    info.lmp_subversion,
                )
                return await provider.ensure_loaded(host, info, ctx)
        except Exception as exc:
            logger.warning("Firmware plugin '%s' failed: %r", provider.name, exc)
            if isinstance(exc, (TimeoutError, asyncio.TimeoutError)) or type(exc).__name__ in (
                "TransportLostError",
                "CommandTimeoutError",
                "USBErrorNoDevice",
                "USBErrorIO",
                "USBErrorPipe",
            ):
                raise
            last_error = exc

    if last_error is not None and info.lmp_subversion == RTL_ROM_LMP_8851B:
        raise last_error

    logger.info(
        "No matching firmware plugin for company=0x%04X lmp_sub=0x%04X; continuing as warm/ROM-less",
        info.company_identifier,
        info.lmp_subversion,
    )
    return "already_loaded"
