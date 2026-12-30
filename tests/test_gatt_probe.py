"""Unit tests for tools/probe_gatt_full.py HID Report Map decoder and UUID labels."""

from __future__ import annotations

import unittest

from tools.probe_gatt_full import (
    decode_hid_report_map_verbose,
    format_hid_report_map_tree,
    format_markdown_report,
    identify_known_uuid,
    summarize_report_ids_from_map,
)


# Standard minimal Keyboard + Consumer + Mouse + Vendor descriptor bytes
_KBD_DESC = bytes([
    0x05, 0x01,  # Usage Page (Generic Desktop)
    0x09, 0x06,  # Usage (Keyboard)
    0xA1, 0x01,  # Collection (Application)
    0x85, 0x01,  # Report ID (1)
    0x05, 0x07,  # Usage Page (Keyboard/Keypad)
    0x19, 0xE0,  # Usage Min (0xE0)
    0x29, 0xE7,  # Usage Max (0xE7)
    0x15, 0x00,  # Logical Min (0)
    0x25, 0x01,  # Logical Max (1)
    0x75, 0x01,  # Report Size (1)
    0x95, 0x08,  # Report Count (8)
    0x81, 0x02,  # Input (Data,Var,Abs)
    0xC0,        # End Collection
])

_CONSUMER_DESC = bytes([
    0x05, 0x0C,        # Usage Page (Consumer)
    0x09, 0x01,        # Usage (Consumer Control)
    0xA1, 0x01,        # Collection (Application)
    0x85, 0xF1,        # Report ID (241)
    0x19, 0x00,        # Usage Min (0x00)
    0x2A, 0xFF, 0x03,  # Usage Max (0x03FF)
    0x75, 0x10,        # Report Size (16)
    0x95, 0x01,        # Report Count (1)
    0x81, 0x00,        # Input (Data,Array,Abs)
    0xC0,              # End Collection
])

_MOUSE_DESC = bytes([
    0x05, 0x01,  # Usage Page (Generic Desktop)
    0x09, 0x02,  # Usage (Mouse)
    0xA1, 0x01,  # Collection (Application)
    0x85, 0x02,  # Report ID (2)
    0x09, 0x01,  # Usage (Pointer)
    0xA1, 0x00,  # Collection (Physical)
    0x05, 0x09,  # Usage Page (Button)
    0x19, 0x01,  # Usage Min (1)
    0x29, 0x03,  # Usage Max (3)
    0x75, 0x01,  # Report Size (1)
    0x95, 0x03,  # Report Count (3)
    0x81, 0x02,  # Input (Data,Var,Abs)
    0x05, 0x01,  # Usage Page (Generic Desktop)
    0x09, 0x30,  # Usage (X)
    0x09, 0x31,  # Usage (Y)
    0x15, 0x81,  # Logical Min (-127)
    0x25, 0x7F,  # Logical Max (127)
    0x75, 0x08,  # Report Size (8)
    0x95, 0x02,  # Report Count (2)
    0x81, 0x06,  # Input (Data,Var,Rel)
    0xC0,        # End Collection
    0xC0,        # End Collection
])

_VENDOR_DESC = bytes([
    0x06, 0x00, 0xFF,  # Usage Page (Vendor Defined 0xFF00)
    0x09, 0x01,        # Usage (0x01)
    0xA1, 0x01,        # Collection (Application)
    0x85, 0x04,        # Report ID (4)
    0x75, 0x08,        # Report Size (8)
    0x95, 0x14,        # Report Count (20)
    0xB1, 0x02,        # Feature (Data,Var,Abs)
    0xC0,              # End Collection
])


class TestGattProbe(unittest.TestCase):
    def test_identify_known_uuid(self) -> None:
        self.assertIn("HID", identify_known_uuid("0x1812"))
        self.assertIn("HID", identify_known_uuid("00001812-0000-1000-8000-00805F9B34FB"))
        self.assertIn("Report Map", identify_known_uuid("2A4B"))
        self.assertIn("Report Reference", identify_known_uuid("2908"))
        self.assertIn("Realtek Bee OTA", identify_known_uuid("0000D0FF-3C17-D293-8E48-14FE2E4DA212"))
        self.assertIn("Realtek Bee Vendor", identify_known_uuid("00006287-3C17-D293-8E48-14FE2E4DA212"))
        self.assertIn("Xiaomi", identify_known_uuid("FE95"))
        self.assertIn("ATVV", identify_known_uuid("AB5E0001-5A21-4F05-BC7D-AF01F617B664"))

    def test_decode_keyboard_consumer_mouse_vendor(self) -> None:
        combined = _KBD_DESC + _CONSUMER_DESC + _MOUSE_DESC + _VENDOR_DESC
        items = decode_hid_report_map_verbose(combined)
        self.assertTrue(len(items) > 25)
        tree = format_hid_report_map_tree(combined)
        self.assertIn("Keyboard/Keypad", tree)
        self.assertIn("Consumer", tree)
        self.assertIn("Mouse", tree)
        self.assertIn("Vendor Defined (0xFF00)", tree)
        self.assertIn("Logical Minimum: -127", tree)
        self.assertIn("Data,Var,Rel", tree)

        summaries = summarize_report_ids_from_map(combined)
        rids = {s["report_id"] for s in summaries}
        self.assertEqual(rids, {1, 2, 4, 241})
        feat = next(s for s in summaries if s["report_id"] == 4)
        self.assertEqual(feat["kind"], "Feature")
        self.assertEqual(feat["bits"], 160)

    def test_decode_truncated_and_long_items(self) -> None:
        trunc = bytes([0x05, 0x01, 0x2A, 0xFF])  # 0x2A expects 2 bytes, got 1
        items = decode_hid_report_map_verbose(trunc)
        self.assertEqual(items[-1]["kind"], "truncated")

        long_item = bytes([0xFE, 0x02, 0xAB, 0x11, 0x22, 0xC0])
        items_l = decode_hid_report_map_verbose(long_item)
        self.assertEqual(items_l[0]["kind"], "long")
        self.assertIn("11 22", items_l[0]["detail"])

        trunc_long = bytes([0xFE, 0x05, 0xAB, 0x11])
        self.assertEqual(decode_hid_report_map_verbose(trunc_long)[-1]["kind"], "truncated")

    def test_markdown_report_redacts_mac(self) -> None:
        md = format_markdown_report(
            {
                "target_address": "18:BF:1C:EB:89:99",
                "mtu": 247,
                "rssi_dbm": -42,
                "rssi_status": 0,
                "conn_params": "15ms",
                "encrypted": True,
                "services": [
                    {
                        "start_handle": 0x008F,
                        "end_handle": 0xFFFF,
                        "uuid": "0000D0FF-3C17-D293-8E48-14FE2E4DA212",
                        "label": "Realtek Bee OTA Service",
                        "characteristics": [
                            {
                                "handle": 0x0093,
                                "uuid": "UUID-16:FFD2",
                                "label": "Realtek DFU / OTA MAC (0xFFD2)",
                                "properties": "READ",
                                "read_hex": "18 bf 1c eb 89 99",
                                "read_display": "18 bf 1c eb 89 99",
                                "read_error": "",
                                "descriptors": [],
                            }
                        ],
                    }
                ],
                "gap_004e_0086": [],
            }
        )
        self.assertIn("18:BF:1C:**:**:**", md)
        self.assertIn("18 bf 1c ** ** **", md)
        self.assertNotIn("EB:89:99", md)
        self.assertNotIn("eb 89 99", md)


if __name__ == "__main__":
    unittest.main()
