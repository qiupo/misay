"""Lightweight BLE HOGP Report Map (0x2A4B) parser for keyboard & consumer reports.

Extracts Keyboard (Usage Page 0x07) report IDs and Consumer Control (Usage Page 0x0C)
report specs (bitfield vs 16-bit LE array) without external dependencies. Malformed
or truncated descriptors degrade safely to None/defaults without raising.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import Dict, List, Optional, Set, Tuple

from misay.input_injector import decode_consumer_report

USAGE_PAGE_KEYBOARD = 0x07
USAGE_PAGE_CONSUMER = 0x0C


@dataclass(frozen=True)
class ConsumerReportSpec:
    report_id: int
    is_array: bool
    report_size: int
    report_count: int
    bit_to_usage: Tuple[int, ...] = ()

    def decode(self, raw: bytes) -> Set[int]:
        if not raw:
            return set()
        if self.is_array:
            usages: Set[int] = set()
            width_bytes = max(1, self.report_size // 8)
            for i in range(0, len(raw) - width_bytes + 1, width_bytes):
                val = int.from_bytes(raw[i : i + width_bytes], "little")
                if val != 0:
                    usages.add(val)
            return usages

        if self.bit_to_usage:
            total_bits = len(raw) * 8
            usages = set()
            for bit_idx, usage in enumerate(self.bit_to_usage):
                if bit_idx >= total_bits:
                    break
                if usage and ((raw[bit_idx >> 3] >> (bit_idx & 7)) & 1):
                    usages.add(usage)
            return usages

        return decode_consumer_report(raw)


@dataclass
class HidReportMap:
    keyboard_report_ids: Set[int] = field(default_factory=set)
    consumer_reports: Dict[int, ConsumerReportSpec] = field(default_factory=dict)

    def is_keyboard_report(self, rid: Optional[int]) -> bool:
        if rid is None:
            return False
        return rid in self.keyboard_report_ids

    def is_consumer_report(self, rid: Optional[int]) -> bool:
        if rid is None:
            return False
        return rid in self.consumer_reports

    def decode_consumer(self, rid: Optional[int], raw: bytes) -> Optional[Set[int]]:
        if rid is None:
            return None
        spec = self.consumer_reports.get(rid)
        if spec is None:
            return None
        return spec.decode(raw)

    @classmethod
    def parse(cls, raw: bytes) -> "HidReportMap":
        """Parse a USB/BLE HID Report Descriptor safely; never raises on bad input."""
        result = cls()
        if not raw:
            return result

        data = bytes(raw)
        i = 0
        n = len(data)

        usage_page = 0
        report_id = 0
        report_size = 0
        report_count = 0
        global_stack: List[Tuple[int, int, int, int]] = []
        collection_pages: List[int] = []

        local_usages: List[int] = []
        local_usage_min: Optional[int] = None
        local_usage_max: Optional[int] = None

        consumer_bits: Dict[int, List[int]] = {}
        consumer_meta: Dict[int, Tuple[bool, int, int]] = {}

        def _reset_local() -> None:
            nonlocal local_usages, local_usage_min, local_usage_max
            local_usages = []
            local_usage_min = None
            local_usage_max = None

        while i < n:
            prefix = data[i]
            i += 1
            if prefix == 0xFE:
                # Long item: skip safely
                if i + 2 > n:
                    break
                long_len = data[i]
                i += 2 + long_len
                continue

            size_code = prefix & 0x03
            data_len = 4 if size_code == 3 else size_code
            item_type = (prefix >> 2) & 0x03
            item_tag = (prefix >> 4) & 0x0F
            if i + data_len > n:
                break
            payload = data[i : i + data_len]
            i += data_len
            val = int.from_bytes(payload, "little", signed=False) if data_len else 0

            if item_type == 1:  # Global
                if item_tag == 0x0:
                    usage_page = val
                elif item_tag == 0x7:
                    report_size = val
                elif item_tag == 0x8:
                    report_id = val
                elif item_tag == 0x9:
                    report_count = val
                elif item_tag == 0xA:  # Push
                    global_stack.append((usage_page, report_id, report_size, report_count))
                elif item_tag == 0xB and global_stack:  # Pop
                    usage_page, report_id, report_size, report_count = global_stack.pop()
            elif item_type == 2:  # Local
                if item_tag == 0x0:  # Usage
                    local_usages.append(val)
                elif item_tag == 0x1:  # Usage Minimum
                    local_usage_min = val
                elif item_tag == 0x2:  # Usage Maximum
                    local_usage_max = val
            elif item_type == 0:  # Main
                if item_tag == 0xA:  # Collection
                    collection_pages.append(usage_page)
                    _reset_local()
                elif item_tag == 0xC:  # End Collection
                    if collection_pages:
                        collection_pages.pop()
                    _reset_local()
                elif item_tag == 0x8:  # Input
                    is_constant = bool(val & 0x01)
                    is_variable = bool(val & 0x02)
                    eff_page = usage_page
                    if not is_constant and report_size > 0 and report_count > 0:
                        if eff_page == USAGE_PAGE_KEYBOARD and report_id > 0:
                            result.keyboard_report_ids.add(report_id)
                        elif (eff_page == USAGE_PAGE_CONSUMER or (USAGE_PAGE_CONSUMER in collection_pages and eff_page == 0)) and report_id > 0:
                            if is_variable and report_size == 1:
                                bits = consumer_bits.setdefault(report_id, [])
                                expanded: List[int] = []
                                if local_usages:
                                    expanded.extend(local_usages)
                                elif local_usage_min is not None and local_usage_max is not None and local_usage_max >= local_usage_min:
                                    span = min(report_count, local_usage_max - local_usage_min + 1)
                                    expanded.extend(range(local_usage_min, local_usage_min + span))
                                for idx in range(report_count):
                                    if idx < len(expanded):
                                        bits.append(expanded[idx])
                                    elif expanded:
                                        bits.append(expanded[-1])
                                    else:
                                        bits.append(0)
                                consumer_meta[report_id] = (False, report_size, report_count)
                            elif not is_variable and report_size in (8, 16, 32):
                                consumer_meta[report_id] = (True, report_size, report_count)
                    elif is_constant and eff_page == USAGE_PAGE_CONSUMER and report_id > 0 and report_id in consumer_bits and report_size > 0 and report_count > 0:
                        # Preserve bit positions for padding bits inside a variable bitfield report.
                        total_pad_bits = report_size * report_count
                        prev_is_array = consumer_meta.get(report_id, (False, 1, 0))[0]
                        if not prev_is_array and total_pad_bits <= 64:
                            consumer_bits[report_id].extend([0] * total_pad_bits)
                    _reset_local()
                else:
                    _reset_local()

        for rid, (is_array, rsize, rcount) in consumer_meta.items():
            bits = tuple(consumer_bits.get(rid, ()))
            result.consumer_reports[rid] = ConsumerReportSpec(
                report_id=rid,
                is_array=is_array,
                report_size=rsize,
                report_count=rcount,
                bit_to_usage=bits,
            )
        return result


def decode_consumer_fallback(raw: bytes) -> Set[int]:
    """Best-effort consumer decoder when no 0x2A4B descriptor is available."""
    if not raw:
        return set()
    if len(raw) == 2:
        val = int.from_bytes(raw, "little")
        return {val} if val != 0 else set()
    if len(raw) == 3:
        return decode_consumer_report(raw)
    if len(raw) % 2 == 0:
        usages: Set[int] = set()
        for i in range(0, len(raw), 2):
            val = int.from_bytes(raw[i : i + 2], "little")
            if val != 0:
                usages.add(val)
        return usages
    return decode_consumer_report(raw)
