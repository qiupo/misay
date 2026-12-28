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
from pathlib import Path
from typing import List, Optional, Tuple

RTL_ROM_LMP_8851B = 0x8851
REALTEK_COMPANY_ID = 0x005D
INTEL_COMPANY_ID = 0x0002
DRIVERSTORE_RTK_GLOB = r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter*\*"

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
        source_globs = [DRIVERSTORE_RTK_GLOB]

    cache_dir.mkdir(parents=True, exist_ok=True)
    copied: List[str] = []
    for pattern in source_globs:
        for src_str in sorted(glob.glob(pattern)):
            src = Path(src_str)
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

            # Also provide canonical bumble.drivers.rtk alias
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

    ver_resp = await host.send_command(
        hci.HCI_Read_Local_Version_Information_Command(),
        check_result=False,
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
    rom_resp = await host.send_command(
        hci.HCI_Command(parameters=b"", op_code=HCI_OP_READ_ROM_VERSION),
        check_result=False,
    )
    rom_rp = _extract_raw_rp(rom_resp)
    if len(rom_rp) != 2 or rom_rp[0] != 0:
        raise RuntimeError(f"Read ROM version (0xFC6D) failed: {rom_rp.hex(' ')}")
    rom_version = rom_rp[1]
    logger.info("RTL8851BU cold-boot ROM mode detected: rom_version=%d", rom_version)

    # 2. Read security key_id (0xFC61 RTL_SEC_PROJ)
    key_id = 0
    key_resp = await host.send_command(
        hci.HCI_Command(parameters=RTL_SEC_PROJ_PARAM, op_code=HCI_OP_READ_REG16),
        check_result=False,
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
        resp = await host.send_command(
            hci.HCI_Command(parameters=bytes([idx]) + chunk, op_code=HCI_OP_DOWNLOAD),
            check_result=False,
        )
        rp = _extract_raw_rp(resp)
        if len(rp) < 1 or rp[0] != 0:
            raise RuntimeError(
                f"RTL8851BU fw download failed at frag {i}/{len(fragments)} idx=0x{idx:02X}: {rp.hex(' ')}"
            )

    await asyncio.sleep(0.1)
    after_resp = await host.send_command(
        hci.HCI_Read_Local_Version_Information_Command(),
        check_result=False,
    )
    arp = after_resp.return_parameters
    logger.info(
        "RTL8851BU firmware upload complete: hci_sub=0x%04X lmp_sub=0x%04X",
        arp.hci_subversion,
        arp.lmp_subversion,
    )
    return "uploaded"


async def ensure_controller_firmware(host, fw_path: str, logger: logging.Logger) -> str:
    """Ensure cold-boot firmware is loaded for RTL8851BU, other Realtek chips, or Intel controllers."""
    from bumble import hci
    from misay.paths import get_data_dir

    ver_resp = await host.send_command(
        hci.HCI_Read_Local_Version_Information_Command(),
        check_result=False,
    )
    vrp = ver_resp.return_parameters
    lmp_sub = vrp.lmp_subversion
    company = vrp.company_identifier

    if lmp_sub == RTL_ROM_LMP_8851B:
        candidate = Path(fw_path) if fw_path else Path("")
        if not candidate.is_file():
            cache_dir = get_data_dir() / "firmware" / "rtk"
            harvest_driverstore_rtk_firmwares(cache_dir)
            alt = cache_dir / "rtl8851b_bt_fw_rom_patch.dat"
            if alt.is_file():
                fw_path = str(alt)
        return await ensure_rtl8851b_firmware(host, fw_path, logger)

    if company == REALTEK_COMPANY_ID:
        try:
            cache_dir = get_data_dir() / "firmware" / "rtk"
            harvest_driverstore_rtk_firmwares(cache_dir)
            os.environ.setdefault("BUMBLE_RTK_FIRMWARE_DIR", str(cache_dir))
            from bumble.drivers import rtk as bumble_rtk

            drv = await bumble_rtk.Driver.for_host(host)
            if drv is not None:
                logger.info("Initializing Realtek controller via bumble.drivers.rtk (lmp_sub=0x%04X)", lmp_sub)
                await drv.init_controller()
                return "uploaded"
        except Exception as exc:
            logger.warning("bumble.drivers.rtk init skipped/failed: %r", exc)
        return "already_loaded"

    if company == INTEL_COMPANY_ID:
        try:
            from bumble.drivers import intel as bumble_intel

            drv = await bumble_intel.Driver.for_host(host)
            if drv is not None:
                logger.info("Initializing Intel controller via bumble.drivers.intel (lmp_sub=0x%04X)", lmp_sub)
                await drv.init_controller()
                return "uploaded"
        except Exception as exc:
            logger.warning("bumble.drivers.intel init skipped/failed: %r", exc)
        return "already_loaded"

    return "already_loaded"
