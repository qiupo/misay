#!/usr/bin/env python3
"""Read-only full GATT table & HID Report Map (0x2A4B) explorer for BLE remotes.

Strictly non-destructive:
- Copies bonds.json to a temporary directory before passing to JsonKeyStore.
- NEVER writes to any GATT characteristic or descriptor (safe around OTA/DFU/factory services).
- Reads live connection RSSI via HCI_Read_RSSI_Command.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import shutil
import sys
import tempfile
import time
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple

_REPO_ROOT = Path(__file__).resolve().parent.parent
if str(_REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(_REPO_ROOT))


_KNOWN_16BIT_UUIDS: Dict[int, str] = {
    # Services
    0x1800: "Generic Access Service (GAP)",
    0x1801: "Generic Attribute Service (GATT)",
    0x180A: "Device Information Service (DIS)",
    0x180F: "Battery Service",
    0x1812: "Human Interface Device (HID)",
    0x1813: "Scan Parameters Service",
    0x6287: "Realtek Bee Vendor / OTA Service (0x6287)",
    0xD0FF: "Realtek OTA Service (0xD0FF)",
    0xFE95: "Xiaomi Inc. Service (0xFE95)",
    0xFEF5: "Dialog Semiconductor SUOTA Service",
    0xFFD0: "Realtek Vendor / DFU Service (0xFFD0)",
    0xFFE0: "Vendor Custom / Serial Service (0xFFE0)",
    0xFFF0: "Vendor Custom Service (0xFFF0)",
    # Characteristics
    0x2A00: "Device Name",
    0x2A01: "Appearance",
    0x2A04: "Peripheral Preferred Connection Parameters",
    0x2A05: "Service Changed",
    0x2A19: "Battery Level",
    0x2A22: "Boot Keyboard Input Report",
    0x2A23: "System ID",
    0x2A24: "Model Number String",
    0x2A25: "Serial Number String",
    0x2A26: "Firmware Revision String",
    0x2A27: "Hardware Revision String",
    0x2A28: "Software Revision String",
    0x2A29: "Manufacturer Name String",
    0x2A2B: "Current Time",
    0x2A31: "Scan Refresh",
    0x2A32: "Boot Keyboard Output Report",
    0x2A33: "Boot Mouse Input Report",
    0x2A4A: "HID Information",
    0x2A4B: "Report Map",
    0x2A4C: "HID Control Point",
    0x2A4D: "Report",
    0x2A4E: "Protocol Mode",
    0x2A4F: "Scan Interval Window",
    0x2A50: "PnP ID",
    # Descriptors
    0x2900: "Characteristic Extended Properties",
    0x2901: "Characteristic User Description",
    0x2902: "Client Characteristic Configuration (CCCD)",
    0x2903: "Server Characteristic Configuration (SCCD)",
    0x2904: "Characteristic Presentation Format",
    0x2905: "Characteristic Aggregate Format",
    0x2906: "Valid Range",
    0x2907: "External Report Reference",
    0x2908: "Report Reference",
    # Realtek Bee vendor characteristics (common 16-bit aliases)
    0x6387: "Realtek Bee Vendor Char (0x6387)",
    0x6487: "Realtek Bee Vendor Char (0x6487)",
    0x6587: "Realtek Bee Vendor Char (0x6587)",
    0xFFD1: "Realtek DFU Control/Data (0xFFD1)",
    0xFFD2: "Realtek DFU / OTA MAC (0xFFD2)",
    0xFFD3: "Realtek DFU / Patch Version (0xFFD3)",
    0xFFD4: "Realtek DFU / App Version (0xFFD4)",
    0xFFD5: "Realtek Vendor Char (0xFFD5)",
    0xFFE1: "Realtek / Vendor Char (0xFFE1)",
    0xFFF1: "Vendor Char (0xFFF1)",
    0xFFF2: "Vendor Char (0xFFF2)",
}

_KNOWN_128BIT_UUIDS: Dict[str, str] = {
    "AB5E0001-5A21-4F05-BC7D-AF01F617B664": "Google ATVV Service",
    "AB5E0002-5A21-4F05-BC7D-AF01F617B664": "Google ATVV TX (Control/Cmd)",
    "AB5E0003-5A21-4F05-BC7D-AF01F617B664": "Google ATVV RX (Audio)",
    "AB5E0004-5A21-4F05-BC7D-AF01F617B664": "Google ATVV CTL (Notifications)",
    "0000D0FF-3C17-D293-8E48-14FE2E4DA212": "Realtek Bee OTA Service",
    "00006287-3C17-D293-8E48-14FE2E4DA212": "Realtek Bee Vendor Service (0x6287)",
    "00006387-3C17-D293-8E48-14FE2E4DA212": "Realtek Bee OTA/DFU Control (0x6387)",
    "00006487-3C17-D293-8E48-14FE2E4DA212": "Realtek Bee OTA/DFU Status (0x6487)",
    "00006587-3C17-D293-8E48-14FE2E4DA212": "Realtek Bee Vendor Char (0x6587)",
    "0000FFD0-0000-1000-8000-00805F9B34FB": "Realtek Vendor/OTA Service (0xFFD0)",
}

_SIG_BASE_RE = re.compile(r"^0000([0-9A-Fa-f]{4})-0000-1000-8000-00805F9B34FB$")
_UUID16_PREFIX_RE = re.compile(r"^(?:UUID-16:|0X)?([0-9A-Fa-f]{4})(?:\s.*)?$")


def identify_known_uuid(uuid_str: str) -> str:
    """Return a human-readable label for Bluetooth SIG & known Realtek/Xiaomi UUIDs."""
    text = str(uuid_str or "").strip().upper()
    if not text:
        return "Unknown"
    if text in _KNOWN_128BIT_UUIDS:
        return _KNOWN_128BIT_UUIDS[text]
    m_sig = _SIG_BASE_RE.match(text)
    if m_sig:
        short = int(m_sig.group(1), 16)
        return _KNOWN_16BIT_UUIDS.get(short, f"Bluetooth SIG 0x{short:04X}")
    m_16 = _UUID16_PREFIX_RE.match(text)
    if m_16:
        short = int(m_16.group(1), 16)
        return _KNOWN_16BIT_UUIDS.get(short, f"Unknown 0x{short:04X}")
    if text.startswith("0000") and text.endswith("-3C17-D293-8E48-14FE2E4DA212"):
        return f"Realtek Bee Vendor UUID ({text[:8]})"
    if text.startswith("0000") and text.endswith("-1212-EFDE-1523-785FEABCD123"):
        return f"Nordic / Vendor UUID ({text[:8]})"
    return "Vendor / Unknown UUID"


_USAGE_PAGES: Dict[int, str] = {
    0x00: "Undefined",
    0x01: "Generic Desktop",
    0x02: "Simulation Controls",
    0x03: "VR Controls",
    0x04: "Sport Controls",
    0x05: "Game Controls",
    0x06: "Generic Device Controls",
    0x07: "Keyboard/Keypad",
    0x08: "LEDs",
    0x09: "Button",
    0x0A: "Ordinal",
    0x0B: "Telephony",
    0x0C: "Consumer",
    0x0D: "Digitizers",
    0x14: "Alphanumeric Display",
    0x84: "Power Device",
    0x85: "Battery System",
}

_GENERIC_DESKTOP_USAGES: Dict[int, str] = {
    0x01: "Pointer",
    0x02: "Mouse",
    0x04: "Joystick",
    0x05: "Game Pad",
    0x06: "Keyboard",
    0x07: "Keypad",
    0x08: "Multi-axis Controller",
    0x30: "X",
    0x31: "Y",
    0x32: "Z",
    0x33: "Rx",
    0x34: "Ry",
    0x35: "Rz",
    0x36: "Slider",
    0x37: "Dial",
    0x38: "Wheel",
    0x39: "Hat Switch",
    0x80: "System Control",
    0x81: "System Power Down",
    0x82: "System Sleep",
    0x83: "System Wake Up",
}

_CONSUMER_USAGES: Dict[int, str] = {
    0x0001: "Consumer Control",
    0x0002: "Numeric Key Pad",
    0x0030: "Power",
    0x0040: "Menu",
    0x0041: "Menu Pick",
    0x0042: "Menu Up",
    0x0043: "Menu Down",
    0x0044: "Menu Left",
    0x0045: "Menu Right",
    0x0046: "Menu Escape",
    0x00B5: "Scan Next Track",
    0x00B6: "Scan Previous Track",
    0x00B7: "Stop",
    0x00CD: "Play/Pause",
    0x00CF: "Voice Command",
    0x00E2: "Mute",
    0x00E5: "Bass Boost",
    0x00E7: "Loudness",
    0x00E9: "Volume Increment",
    0x00EA: "Volume Decrement",
    0x0152: "Bass Increment",
    0x0153: "Bass Decrement",
    0x0154: "Treble Increment",
    0x0155: "Treble Decrement",
    0x0183: "AL Consumer Control Configuration",
    0x018A: "AL Email Reader",
    0x0192: "AL Calculator",
    0x0194: "AL Local Machine Browser",
    0x0221: "AC Search",
    0x0223: "AC Home",
    0x0224: "AC Back",
    0x0225: "AC Forward",
    0x0226: "AC Stop",
    0x0227: "AC Refresh",
    0x022A: "AC Bookmarks",
    0x0238: "AC Pan",
}

_COLLECTION_TYPES: Dict[int, str] = {
    0x00: "Physical",
    0x01: "Application",
    0x02: "Logical",
    0x03: "Report",
    0x04: "Named Array",
    0x05: "Usage Switch",
    0x06: "Usage Modifier",
}

_MAIN_TAGS: Dict[int, str] = {
    0x8: "Input",
    0x9: "Output",
    0xA: "Collection",
    0xB: "Feature",
    0xC: "End Collection",
}

_GLOBAL_TAGS: Dict[int, str] = {
    0x0: "Usage Page",
    0x1: "Logical Minimum",
    0x2: "Logical Maximum",
    0x3: "Physical Minimum",
    0x4: "Physical Maximum",
    0x5: "Unit Exponent",
    0x6: "Unit",
    0x7: "Report Size",
    0x8: "Report ID",
    0x9: "Report Count",
    0xA: "Push",
    0xB: "Pop",
}

_LOCAL_TAGS: Dict[int, str] = {
    0x0: "Usage",
    0x1: "Usage Minimum",
    0x2: "Usage Maximum",
    0x3: "Designator Index",
    0x4: "Designator Minimum",
    0x5: "Designator Maximum",
    0x7: "String Index",
    0x8: "String Minimum",
    0x9: "String Maximum",
    0xA: "Delimiter",
}


def _usage_page_name(page: int) -> str:
    if page in _USAGE_PAGES:
        return f"{_USAGE_PAGES[page]} (0x{page:04X})" if page > 0xFF else f"{_USAGE_PAGES[page]} (0x{page:02X})"
    if 0xFF00 <= page <= 0xFFFF:
        return f"Vendor Defined (0x{page:04X})"
    return f"Page 0x{page:04X}"


def _usage_name(page: int, usage: int) -> str:
    if page == 0x01 and usage in _GENERIC_DESKTOP_USAGES:
        return f"{_GENERIC_DESKTOP_USAGES[usage]} (0x{usage:02X})"
    if page == 0x0C and usage in _CONSUMER_USAGES:
        return f"{_CONSUMER_USAGES[usage]} (0x{usage:04X})"
    if page == 0x07:
        return f"Key 0x{usage:02X}"
    if page == 0x09:
        return f"Button {usage}"
    return f"0x{usage:02X}" if usage <= 0xFF else f"0x{usage:04X}"


def _format_iof_flags(val: int, tag_name: str) -> str:
    parts = [
        "Const" if (val & 0x01) else "Data",
        "Var" if (val & 0x02) else "Array",
        "Rel" if (val & 0x04) else "Abs",
    ]
    if val & 0x08:
        parts.append("Wrap")
    if val & 0x10:
        parts.append("NonLinear")
    if val & 0x20:
        parts.append("NoPref")
    if val & 0x40:
        parts.append("Null")
    if tag_name in ("Output", "Feature") and (val & 0x80):
        parts.append("Volatile")
    if val & 0x100:
        parts.append("BufferedBytes")
    return ",".join(parts)


def decode_hid_report_map_verbose(raw: bytes) -> List[Dict[str, Any]]:
    """Decode every item in a HID Report Map descriptor without raising on truncation."""
    items: List[Dict[str, Any]] = []
    data = bytes(raw or b"")
    i = 0
    n = len(data)
    depth = 0
    usage_page = 0
    global_stack: List[int] = []

    while i < n:
        offset = i
        prefix = data[i]
        i += 1

        if prefix == 0xFE:
            if i + 2 > n:
                items.append(
                    {
                        "offset": offset,
                        "depth": depth,
                        "kind": "truncated",
                        "tag": "Long Item (truncated header)",
                        "raw": data[offset:].hex(" "),
                        "value": None,
                        "detail": f"truncated at byte {offset}/{n}",
                    }
                )
                break
            long_len = data[i]
            long_tag = data[i + 1]
            if i + 2 + long_len > n:
                items.append(
                    {
                        "offset": offset,
                        "depth": depth,
                        "kind": "truncated",
                        "tag": f"Long Item 0x{long_tag:02X} (truncated payload)",
                        "raw": data[offset:].hex(" "),
                        "value": None,
                        "detail": f"expected {long_len}B, got {n - (i + 2)}B",
                    }
                )
                break
            payload = data[i + 2 : i + 2 + long_len]
            i += 2 + long_len
            items.append(
                {
                    "offset": offset,
                    "depth": depth,
                    "kind": "long",
                    "tag": f"Long Item (0x{long_tag:02X})",
                    "raw": data[offset:i].hex(" "),
                    "value": payload.hex(" "),
                    "detail": f"{long_len}B: {payload.hex(' ')}",
                }
            )
            continue

        size_code = prefix & 0x03
        data_len = 4 if size_code == 3 else size_code
        item_type = (prefix >> 2) & 0x03
        item_tag = (prefix >> 4) & 0x0F

        if i + data_len > n:
            items.append(
                {
                    "offset": offset,
                    "depth": depth,
                    "kind": "truncated",
                    "tag": f"Short Item 0x{prefix:02X} (truncated)",
                    "raw": data[offset:].hex(" "),
                    "value": None,
                    "detail": f"expected {data_len}B payload, got {n - i}B",
                }
            )
            break

        payload = data[i : i + data_len]
        i += data_len
        uval = int.from_bytes(payload, "little", signed=False) if data_len else 0
        sval = int.from_bytes(payload, "little", signed=True) if data_len else 0
        raw_hex = data[offset:i].hex(" ")

        item_depth = depth
        if item_type == 0:  # Main
            kind = "main"
            tag = _MAIN_TAGS.get(item_tag, f"Main(0x{item_tag:X})")
            if item_tag == 0xC:  # End Collection
                depth = max(0, depth - 1)
                item_depth = depth
                detail = ""
                val_out: Any = None
            elif item_tag == 0xA:  # Collection
                ctype = _COLLECTION_TYPES.get(uval, f"0x{uval:02X}")
                detail = f"{ctype} (0x{uval:02X})"
                val_out = uval
                depth += 1
            elif item_tag in (0x8, 0x9, 0xB):
                detail = f"{_format_iof_flags(uval, tag)} (0x{uval:02X})"
                val_out = uval
            else:
                detail = f"0x{uval:X}"
                val_out = uval
        elif item_type == 1:  # Global
            kind = "global"
            tag = _GLOBAL_TAGS.get(item_tag, f"Global(0x{item_tag:X})")
            if item_tag == 0x0:
                usage_page = uval
                detail = _usage_page_name(uval)
                val_out = uval
            elif item_tag in (0x1, 0x2, 0x3, 0x4):
                detail = f"{sval} (0x{uval:X})"
                val_out = sval
            elif item_tag == 0x8:
                detail = f"{uval} (0x{uval:02X})"
                val_out = uval
            elif item_tag == 0xA:  # Push
                global_stack.append(usage_page)
                detail = ""
                val_out = None
            elif item_tag == 0xB:  # Pop
                if global_stack:
                    usage_page = global_stack.pop()
                detail = ""
                val_out = None
            else:
                detail = f"{uval} (0x{uval:X})"
                val_out = uval
        elif item_type == 2:  # Local
            kind = "local"
            tag = _LOCAL_TAGS.get(item_tag, f"Local(0x{item_tag:X})")
            if item_tag in (0x0, 0x1, 0x2):
                eff_page = (uval >> 16) if data_len == 4 else usage_page
                eff_usage = (uval & 0xFFFF) if data_len == 4 else uval
                detail = _usage_name(eff_page, eff_usage)
                if data_len == 4:
                    detail = f"{_usage_page_name(eff_page)} :: {detail}"
                val_out = uval
            else:
                detail = f"{uval} (0x{uval:X})"
                val_out = uval
        else:
            kind = "reserved"
            tag = f"Reserved(type=3, tag=0x{item_tag:X})"
            detail = payload.hex(" ")
            val_out = uval

        items.append(
            {
                "offset": offset,
                "depth": item_depth,
                "kind": kind,
                "tag": tag,
                "raw": raw_hex,
                "value": val_out,
                "detail": detail,
            }
        )
    return items


def format_hid_report_map_tree(raw: bytes) -> str:
    """Format decoded HID Report Map items as an indented readable tree."""
    lines: List[str] = []
    for item in decode_hid_report_map_verbose(raw):
        indent = "  " * int(item["depth"])
        detail = f": {item['detail']}" if item.get("detail") else ""
        lines.append(f"0x{item['offset']:04X} | {item['raw']:<12} | {indent}{item['tag']}{detail}")
    return "\n".join(lines)


def summarize_report_ids_from_map(raw: bytes) -> List[Dict[str, Any]]:
    """Summarize each Report ID defined in a 0x2A4B Report Map."""
    summaries: List[Dict[str, Any]] = []
    usage_page = 0
    report_id = 0
    report_size = 0
    report_count = 0
    log_min: Any = 0
    log_max: Any = 0
    stack: List[Tuple[int, int, int, int, Any, Any]] = []
    usages: List[str] = []
    u_min: Optional[str] = None
    u_max: Optional[str] = None

    for item in decode_hid_report_map_verbose(raw):
        kind = item["kind"]
        tag = item["tag"]
        val = item["value"]
        if kind == "global":
            if tag == "Usage Page":
                usage_page = int(val or 0)
            elif tag == "Report ID":
                report_id = int(val or 0)
            elif tag == "Report Size":
                report_size = int(val or 0)
            elif tag == "Report Count":
                report_count = int(val or 0)
            elif tag == "Logical Minimum":
                log_min = val
            elif tag == "Logical Maximum":
                log_max = val
            elif tag == "Push":
                stack.append((usage_page, report_id, report_size, report_count, log_min, log_max))
            elif tag == "Pop" and stack:
                usage_page, report_id, report_size, report_count, log_min, log_max = stack.pop()
        elif kind == "local":
            if tag == "Usage":
                usages.append(item["detail"])
            elif tag == "Usage Minimum":
                u_min = item["detail"]
            elif tag == "Usage Maximum":
                u_max = item["detail"]
        elif kind == "main":
            if tag in ("Input", "Output", "Feature"):
                usage_desc = (
                    f"{u_min}..{u_max}"
                    if (u_min and u_max)
                    else (", ".join(usages[:4]) + ("..." if len(usages) > 4 else ""))
                )
                summaries.append(
                    {
                        "report_id": report_id,
                        "kind": tag,
                        "usage_page": _usage_page_name(usage_page),
                        "bits": report_size * report_count,
                        "report_size": report_size,
                        "report_count": report_count,
                        "logical_range": f"{log_min}..{log_max}",
                        "flags": item["detail"],
                        "usages": usage_desc,
                    }
                )
            usages = []
            u_min = None
            u_max = None
    return summaries


def _format_descriptor_value(uuid_str: str, raw: bytes) -> str:
    upper = uuid_str.upper()
    if "2908" in upper and len(raw) >= 2:
        rid, rtype = raw[0], raw[1]
        rt_name = {1: "Input", 2: "Output", 3: "Feature"}.get(rtype, f"Unknown({rtype})")
        return f"rid={rid} (0x{rid:02X}), type={rt_name}({rtype})"
    if "2902" in upper and len(raw) >= 2:
        val = int.from_bytes(raw[:2], "little")
        flags = []
        if val & 1:
            flags.append("Notify")
        if val & 2:
            flags.append("Indicate")
        return f"0x{val:04X} ({','.join(flags) if flags else 'Disabled'})"
    if "2901" in upper:
        return raw.decode("utf-8", errors="replace")
    return raw.hex(" ")


def _format_char_value(uuid_str: str, raw: bytes) -> str:
    upper = uuid_str.upper()
    if "2A19" in upper and raw:
        return f"{raw[0]}%"
    if "2A4E" in upper and raw:
        return "Boot" if raw[0] == 0 else ("Report" if raw[0] == 1 else f"0x{raw[0]:02X}")
    if "2A4A" in upper and len(raw) >= 4:
        bcd = f"{raw[1]:x}.{raw[0]:02x}"
        return f"bcdHID={bcd} country={raw[2]} flags=0x{raw[3]:02X}"
    if "2A50" in upper and len(raw) >= 7:
        src = raw[0]
        vid = int.from_bytes(raw[1:3], "little")
        pid = int.from_bytes(raw[3:5], "little")
        ver = int.from_bytes(raw[5:7], "little")
        return f"src={src} vid=0x{vid:04X} pid=0x{pid:04X} ver=0x{ver:04X}"
    if any(code in upper for code in ("2A00", "2A24", "2A25", "2A26", "2A27", "2A28", "2A29")):
        return raw.decode("utf-8", errors="replace").strip("\x00")
    if "2A4B" in upper:
        return f"<{len(raw)} bytes HID Report Map>"
    if "FFD2" in upper and len(raw) == 6:
        return " ".join(f"{b:02x}" for b in raw[:3]) + " ** ** **"
    return ""


def _redact_mac_hex(hex_str: str) -> str:
    parts = str(hex_str or "").strip().split()
    if len(parts) == 6:
        return " ".join(parts[:3] + ["**", "**", "**"])
    return hex_str


def _redact_mac(addr: str) -> str:
    bare = str(addr or "").split("/")[0].upper()
    parts = bare.split(":")
    if len(parts) == 6:
        return ":".join(parts[:3] + ["**", "**", "**"])
    return bare


def format_markdown_report(result: Dict[str, Any]) -> str:
    lines: List[str] = []
    lines.append("# Xiaomi 4S BLE Remote — Full GATT & Report Map Probe")
    lines.append("")
    lines.append(f"- **Target**: `{_redact_mac(result.get('target_address', ''))}`")
    lines.append(f"- **MTU**: `{result.get('mtu')}`")
    lines.append(f"- **Live RSSI**: `{result.get('rssi_dbm')}` dBm (status={result.get('rssi_status')})")
    lines.append(f"- **Connection Params**: `{result.get('conn_params')}`")
    lines.append(f"- **Encrypted**: `{result.get('encrypted')}`")
    lines.append(f"- **Services Discovered**: `{len(result.get('services', []))}`")
    lines.append("")
    lines.append("## Services & Characteristics")
    lines.append("")
    for svc in result.get("services", []):
        lines.append(
            f"### `0x{svc['start_handle']:04X}..0x{svc['end_handle']:04X}` — "
            f"`{svc['uuid']}` ({svc['label']})"
        )
        lines.append("")
        lines.append("| Handle | UUID | Label | Properties | Read Value | Descriptors |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- |")
        for ch in svc.get("characteristics", []):
            read_txt = ch.get("read_display") or ch.get("read_error") or "—"
            if "FFD2" in str(ch.get("uuid", "")).upper() and ch.get("read_hex"):
                read_txt = _redact_mac_hex(ch["read_hex"])
            if len(read_txt) > 96:
                read_txt = read_txt[:93] + "..."
            desc_parts = []
            for d in ch.get("descriptors", []):
                dv = d.get("value_display") or d.get("read_error") or ""
                desc_parts.append(f"`0x{d['handle']:04X}` {d['uuid']}" + (f" ({dv})" if dv else ""))
            desc_txt = "<br>".join(desc_parts) if desc_parts else "—"
            lines.append(
                f"| `0x{ch['handle']:04X}` | `{ch['uuid']}` | {ch['label']} | "
                f"`{ch['properties']}` | {read_txt} | {desc_txt} |"
            )
        lines.append("")

    rmap_hex = result.get("report_map_hex", "")
    if rmap_hex:
        lines.append("## HID Report Map (`0x2A4B`) Summary")
        lines.append("")
        lines.append("| Report ID | Type | Usage Page | Bits | Logical Range | Flags | Usages |")
        lines.append("| :--- | :--- | :--- | :--- | :--- | :--- | :--- |")
        for r in result.get("report_map_summary", []):
            lines.append(
                f"| `{r['report_id']}` (`0x{r['report_id']:02X}`) | {r['kind']} | "
                f"{r['usage_page']} | {r['bits']} ({r['report_size']}×{r['report_count']}) | "
                f"`{r['logical_range']}` | `{r['flags']}` | {r['usages']} |"
            )
        lines.append("")
        lines.append("### Raw Hex")
        lines.append("")
        lines.append("```text")
        lines.append(rmap_hex)
        lines.append("```")
        lines.append("")
        lines.append("### Decoded Tree")
        lines.append("")
        lines.append("```text")
        lines.append(result.get("report_map_tree", ""))
        lines.append("```")
        lines.append("")

    gap_items = result.get("gap_004e_0086", [])
    lines.append("## Handle Range `0x004F..0x0085` Analysis")
    lines.append("")
    if gap_items:
        for item in gap_items:
            lines.append(f"- `0x{item['handle']:04X}` ({item['kind']}): `{item['uuid']}` — {item['detail']}")
    else:
        lines.append("- No characteristics or descriptors returned in `0x004F..0x0085` (empty gap or unexposed handles).")
    lines.append("")
    return "\n".join(lines)


async def probe_remote_gatt(
    moniker: str,
    target_addr: str,
    bond_path: str,
    fw_path: str = "",
    scan_timeout_s: float = 28.0,
) -> Dict[str, Any]:
    """Connect read-only to the BLE remote and dump all GATT services, chars, descs, and 0x2A4B."""
    from misay import ensure_libusb_dll

    ensure_libusb_dll()

    from bumble import hci
    from bumble.core import AdvertisingData, UUID
    from bumble.device import ConnectionParametersPreferences, Device, Peer
    from bumble.gatt import Characteristic
    from bumble.keys import JsonKeyStore
    from bumble.transport import open_transport
    from misay.rtk_v2_firmware import ensure_controller_firmware

    logger = logging.getLogger("probe_gatt")
    if not logger.handlers:
        h = logging.StreamHandler(sys.stderr)
        h.setFormatter(logging.Formatter("%(asctime)s [%(levelname)s] %(message)s"))
        logger.addHandler(h)
        logger.setLevel(logging.INFO)

    target_bare = str(target_addr or "").upper().split("/")[0].strip()
    if not target_bare:
        raise ValueError("target_addr is required")

    with tempfile.TemporaryDirectory(prefix="misay_gatt_probe_") as tmpdir:
        bond_copy = Path(tmpdir) / "bonds.json"
        src_bond = Path(bond_path)
        if src_bond.is_file():
            shutil.copy2(src_bond, bond_copy)
        else:
            logger.warning("Bond file not found at %s; encryption may fail", bond_path)

        candidates = [moniker]
        if not moniker.endswith("!"):
            candidates.append(moniker + "!")
        transport = None
        last_err = None
        for m in candidates:
            try:
                transport = await open_transport(m)
                logger.info("Opened transport %r", m)
                break
            except Exception as exc:
                last_err = exc
        if transport is None:
            raise RuntimeError(f"Failed opening transport {moniker!r}: {last_err!r}")

        connection = None
        try:
            keystore = JsonKeyStore(namespace="misay", filename=str(bond_copy))
            device = Device.with_hci(
                "MisayProbe",
                hci.Address("F0:F1:F2:F3:F4:F5"),
                transport.source,
                transport.sink,
            )
            device.keystore = keystore
            await asyncio.wait_for(device.host.reset(), timeout=10.0)
            if fw_path:
                await ensure_controller_firmware(device.host, fw_path, logger)
            await asyncio.wait_for(device.power_on(), timeout=10.0)

            found_ev = asyncio.Event()
            found_info: Dict[str, Any] = {}

            def on_adv(adv) -> None:
                addr_bare = str(adv.address).upper().split("/")[0]
                if addr_bare == target_bare and adv.is_connectable and not found_ev.is_set():
                    name_val = (
                        adv.data.get(AdvertisingData.COMPLETE_LOCAL_NAME)
                        or adv.data.get(AdvertisingData.SHORTENED_LOCAL_NAME)
                        or b""
                    )
                    if isinstance(name_val, (bytes, bytearray)):
                        name_str = name_val.decode("utf-8", errors="replace")
                    else:
                        name_str = str(name_val)
                    found_info["addr"] = adv.address
                    found_info["rssi"] = adv.rssi
                    found_info["name"] = name_str
                    found_ev.set()

            logger.info("Scanning for %s (timeout=%.1fs)...", target_bare, scan_timeout_s)
            device.on("advertisement", on_adv)
            await device.start_scanning(active=True)
            try:
                await asyncio.wait_for(found_ev.wait(), timeout=scan_timeout_s)
            finally:
                device.remove_listener("advertisement", on_adv)
                await device.stop_scanning()

            logger.info("Found %s rssi=%s name=%r", found_info["addr"], found_info["rssi"], found_info["name"])
            connection = await device.connect(
                found_info["addr"],
                connection_parameters_preferences={
                    hci.Phy.LE_1M: ConnectionParametersPreferences(
                        connection_interval_min=15.0,
                        connection_interval_max=30.0,
                        max_latency=0,
                        supervision_timeout=2000,
                    )
                },
                timeout=15.0,
            )

            await asyncio.sleep(0.2)
            encrypted = False
            existing_keys = await keystore.get(str(connection.peer_address))
            if existing_keys is not None:
                try:
                    await asyncio.wait_for(connection.encrypt(), timeout=10.0)
                    encrypted = True
                    logger.info("Link encrypted with stored bond copy")
                except Exception as exc:
                    logger.warning("encrypt() failed (read-only mode, not re-pairing): %r", exc)

            peer = Peer(connection)
            mtu = getattr(connection, "att_mtu", None)
            try:
                mtu = await asyncio.wait_for(peer.request_mtu(247), timeout=5.0)
            except Exception as exc:
                logger.warning("request_mtu warning: %r", exc)

            rssi_dbm: Optional[int] = None
            rssi_status: Optional[int] = None
            try:
                rssi_resp = await asyncio.wait_for(
                    device.host.send_command(
                        hci.HCI_Read_RSSI_Command(handle=connection.handle),
                        check_result=False,
                    ),
                    timeout=3.0,
                )
                rp = rssi_resp.return_parameters
                rssi_status = int(rp.status)
                if rssi_status == 0:
                    rssi_dbm = int(rp.rssi)
            except Exception as exc:
                logger.warning("HCI_Read_RSSI_Command failed: %r", exc)

            result: Dict[str, Any] = {
                "target_address": target_bare,
                "adv_rssi": found_info.get("rssi"),
                "adv_name": found_info.get("name", ""),
                "mtu": mtu,
                "rssi_dbm": rssi_dbm,
                "rssi_status": rssi_status,
                "conn_params": str(getattr(connection, "parameters", None)),
                "encrypted": encrypted,
                "services": [],
                "report_map_hex": "",
                "report_map_summary": [],
                "report_map_tree": "",
                "gap_004e_0086": [],
            }

            report_map_uuid = UUID.from_16_bits(0x2A4B)
            services = await asyncio.wait_for(peer.discover_services(), timeout=10.0)
            logger.info("Discovered %d services", len(services))

            for svc in services:
                svc_uuid_str = str(svc.uuid)
                svc_entry: Dict[str, Any] = {
                    "start_handle": int(svc.handle),
                    "end_handle": int(svc.end_group_handle),
                    "uuid": svc_uuid_str,
                    "label": identify_known_uuid(svc_uuid_str),
                    "characteristics": [],
                }
                try:
                    chars = await asyncio.wait_for(peer.discover_characteristics(service=svc), timeout=10.0)
                except Exception as exc:
                    svc_entry["discover_error"] = repr(exc)
                    result["services"].append(svc_entry)
                    continue

                for ch in chars:
                    ch_uuid_str = str(ch.uuid)
                    ch_entry: Dict[str, Any] = {
                        "handle": int(ch.handle),
                        "end_handle": int(getattr(ch, "end_group_handle", ch.handle)),
                        "uuid": ch_uuid_str,
                        "label": identify_known_uuid(ch_uuid_str),
                        "properties": str(ch.properties),
                        "read_hex": "",
                        "read_display": "",
                        "read_error": "",
                        "descriptors": [],
                    }
                    if 0x004F <= ch_entry["handle"] <= 0x0085:
                        result["gap_004e_0086"].append(
                            {
                                "handle": ch_entry["handle"],
                                "kind": "characteristic",
                                "uuid": ch_uuid_str,
                                "detail": f"{ch_entry['label']} props={ch_entry['properties']}",
                            }
                        )

                    if ch.properties & Characteristic.Properties.READ:
                        try:
                            val = bytes(await asyncio.wait_for(peer.read_value(ch), timeout=2.0))
                            ch_entry["read_hex"] = val.hex(" ")
                            pretty = _format_char_value(ch_uuid_str, val)
                            ch_entry["read_display"] = (
                                f"{pretty} (`{val.hex(' ')}`)" if pretty and ch.uuid != report_map_uuid else (pretty or val.hex(" "))
                            )
                            if ch.uuid == report_map_uuid:
                                result["report_map_hex"] = val.hex(" ")
                                result["report_map_summary"] = summarize_report_ids_from_map(val)
                                result["report_map_tree"] = format_hid_report_map_tree(val)
                        except Exception as exc:
                            ch_entry["read_error"] = repr(exc)

                    try:
                        descs = await asyncio.wait_for(peer.discover_descriptors(ch), timeout=5.0)
                    except Exception as exc:
                        ch_entry["desc_error"] = repr(exc)
                        descs = []

                    for d in descs:
                        d_uuid_str = str(d.type)
                        d_entry: Dict[str, Any] = {
                            "handle": int(d.handle),
                            "uuid": d_uuid_str,
                            "label": identify_known_uuid(d_uuid_str),
                            "value_hex": "",
                            "value_display": "",
                            "read_error": "",
                        }
                        if d_uuid_str.upper().find("2908") >= 0 or d_uuid_str.upper().find("2901") >= 0 or d_uuid_str.upper().find("2902") >= 0 or d_uuid_str.upper().find("2904") >= 0:
                            try:
                                dval = bytes(await asyncio.wait_for(peer.read_value(d), timeout=2.0))
                                d_entry["value_hex"] = dval.hex(" ")
                                d_entry["value_display"] = _format_descriptor_value(d_uuid_str, dval)
                            except Exception as exc:
                                d_entry["read_error"] = repr(exc)
                        if 0x004F <= d_entry["handle"] <= 0x0085:
                            result["gap_004e_0086"].append(
                                {
                                    "handle": d_entry["handle"],
                                    "kind": "descriptor",
                                    "uuid": d_uuid_str,
                                    "detail": f"{d_entry['label']} {d_entry['value_display'] or d_entry['read_error']}".strip(),
                                }
                            )
                        ch_entry["descriptors"].append(d_entry)

                    svc_entry["characteristics"].append(ch_entry)
                result["services"].append(svc_entry)

            return result
        finally:
            if connection is not None:
                try:
                    await asyncio.wait_for(connection.disconnect(), timeout=3.0)
                except Exception:
                    pass
            try:
                await transport.close()
            except Exception:
                pass


def main(argv: Optional[List[str]] = None) -> int:
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass
    parser = argparse.ArgumentParser(description="Read-only full GATT & HID Report Map explorer")
    parser.add_argument("--moniker", required=True, help="Bumble USB HCI moniker, e.g. usb:0bda:b851")
    parser.add_argument("--target", required=True, help="Remote BLE address, e.g. 18:BF:1C:EB:89:99")
    parser.add_argument("--bond", default="", help="Path to existing bonds.json (copied to temp dir)")
    parser.add_argument("--firmware", default="", help="Optional firmware file path for cold-boot dongles")
    parser.add_argument("--timeout", type=float, default=28.0, help="Scan timeout seconds")
    parser.add_argument("--out-json", default="", help="Write raw JSON result to path")
    parser.add_argument("--out-md", default="", help="Write Markdown report to path")
    args = parser.parse_args(argv)

    result = asyncio.run(
        probe_remote_gatt(
            moniker=args.moniker,
            target_addr=args.target,
            bond_path=args.bond,
            fw_path=args.firmware,
            scan_timeout_s=float(args.timeout),
        )
    )
    md = format_markdown_report(result)
    if args.out_json:
        Path(args.out_json).write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    if args.out_md:
        Path(args.out_md).write_text(md, encoding="utf-8")
    print(md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
