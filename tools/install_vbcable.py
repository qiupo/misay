#!/usr/bin/env python3
"""Safely install VB-CABLE on Windows without hijacking default speaker playback.

Actions:
1. Snapshot current default Render/Capture endpoints to C:\\misay\\audio_defaults_backup.json.
2. Download & extract VBCABLE_Driver_Pack45.zip to C:\\misay\\setup\\vbcable\\.
3. Print extracted files and run VBCABLE_Setup_x64.exe -i -h with a 60s timeout.
4. Wait up to 15s for CABLE Input & CABLE Output to enumerate in MMDevices + sounddevice.
5. Restore original default Render endpoint if VB-CABLE hijacked it.
6. Set CABLE Output as default Capture microphone and verify both defaults.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import time
import urllib.request
import zipfile
from pathlib import Path

sys.path.insert(0, r"C:\misay")
sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from misay import audio_policy

VBCABLE_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip"
SETUP_DIR = Path(r"C:\misay\setup")
ZIP_PATH = SETUP_DIR / "VBCABLE_Driver_Pack45.zip"
EXTRACT_DIR = SETUP_DIR / "vbcable"
BACKUP_PATH = Path(r"C:\misay\audio_defaults_backup.json")


def print_pnp_vbaudio() -> None:
    ps = (
        "[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
        "Get-PnpDevice | Where-Object { $_.FriendlyName -like '*VB-Audio*' -or $_.FriendlyName -like '*CABLE*' } "
        "| Format-Table -AutoSize Status,Problem,Class,FriendlyName,InstanceId | Out-String -Width 200"
    )
    out = subprocess.run(
        ["powershell", "-NoProfile", "-Command", ps],
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=20,
    )
    print("=== PNP VB-AUDIO DEVICES ===")
    print(out.stdout.strip() or "(none)")
    if out.stderr.strip():
        print("STDERR:", out.stderr.strip())


def find_sd_endpoints():
    # sounddevice caches PortAudio devices at init; run a fresh subprocess to re-enumerate cleanly.
    code = (
        "import json, sys, sounddevice as sd; "
        "sys.stdout.reconfigure(encoding='utf-8', errors='replace'); "
        "apis = sd.query_hostapis(); "
        "rows = [{'idx': i, 'api': apis[d['hostapi']]['name'], 'in': d['max_input_channels'], "
        "'out': d['max_output_channels'], 'sr': d['default_samplerate'], 'name': d['name']} "
        "for i, d in enumerate(sd.query_devices()) if 'cable' in d['name'].lower() or 'vb-audio' in d['name'].lower()]; "
        "print(json.dumps({'default': list(sd.default.device), 'cable': rows}, ensure_ascii=False))"
    )
    res = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, encoding="utf-8", errors="replace")
    if res.returncode != 0:
        return {"default": None, "cable": [], "error": res.stderr.strip()}
    return json.loads(res.stdout.strip())


def main() -> int:
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")
    SETUP_DIR.mkdir(parents=True, exist_ok=True)

    # 1. Snapshot current defaults
    before = audio_policy.get_default_endpoints()
    print("=== AUDIO DEFAULTS BEFORE ===")
    print(json.dumps(before, ensure_ascii=False, indent=2))
    if not BACKUP_PATH.exists():
        BACKUP_PATH.write_text(json.dumps(before, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"Saved backup to {BACKUP_PATH}")

    existing_in = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "CABLE Input")
    existing_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "CABLE Output")
    if existing_in and existing_out:
        print(f"VB-CABLE already installed: render={existing_in}, capture={existing_out}")
    else:
        # 2. Download zip if missing
        if not ZIP_PATH.exists() or ZIP_PATH.stat().st_size < 100_000:
            print(f"Downloading {VBCABLE_URL} -> {ZIP_PATH} ...")
            req = urllib.request.Request(VBCABLE_URL, headers={"User-Agent": "Mozilla/5.0"})
            with urllib.request.urlopen(req, timeout=60) as resp, open(ZIP_PATH, "wb") as f:
                f.write(resp.read())
            print(f"Downloaded {ZIP_PATH.stat().st_size} bytes")

        # 3. Extract and inspect
        EXTRACT_DIR.mkdir(parents=True, exist_ok=True)
        with zipfile.ZipFile(ZIP_PATH, "r") as zf:
            zf.extractall(EXTRACT_DIR)
        files = sorted(str(p.relative_to(EXTRACT_DIR)) for p in EXTRACT_DIR.rglob("*") if p.is_file())
        print("=== EXTRACTED FILES ===")
        for rel in files:
            print(" ", rel)

        installer = EXTRACT_DIR / "VBCABLE_Setup_x64.exe"
        if not installer.exists():
            print(f"ERROR: {installer} not found in archive!")
            return 2

        print(f"Running {installer} -i -h (timeout 60s) ...")
        proc = subprocess.run(
            [str(installer), "-i", "-h"],
            cwd=str(EXTRACT_DIR),
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=60,
        )
        print(f"Installer exit code: {proc.returncode}")
        if proc.stdout.strip():
            print("STDOUT:", proc.stdout.strip())
        if proc.stderr.strip():
            print("STDERR:", proc.stderr.strip())

        # 4. Poll up to 15s for enumeration
        print("Waiting up to 15s for VB-CABLE endpoints ...")
        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            existing_in = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "CABLE Input")
            existing_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "CABLE Output")
            if existing_in and existing_out:
                break
            time.sleep(1.0)

    print_pnp_vbaudio()
    sd_info = find_sd_endpoints()
    print("=== SOUNDDEVICE CABLE CHECK ===")
    print(json.dumps(sd_info, ensure_ascii=False, indent=2))

    # 5. IMMEDIATELY check & protect original default Render speaker endpoint!
    orig_render = before.get("render")
    after_mid = audio_policy.get_default_endpoints()
    print("=== AUDIO DEFAULTS RIGHT AFTER INSTALL ===")
    print(json.dumps(after_mid, ensure_ascii=False, indent=2))

    if orig_render:
        cur_render = after_mid.get("render")
        if not cur_render or cur_render["id"].lower() != orig_render["id"].lower():
            print(f"WARNING: Default playback changed to {cur_render}! Restoring {orig_render} ...")
            ok, msg = audio_policy.set_default_endpoint(orig_render["id"], audio_policy.E_RENDER)
            print(f"Restore render -> ok={ok} msg={msg}")
            if not ok:
                print("ERROR: Failed to restore original default playback endpoint!")
                return 3

    if not (existing_in and existing_out):
        print("ERROR: CABLE Input / CABLE Output did not enumerate within 15s (reboot may be required).")
        return 4

    # 6. Set CABLE Output as default Capture microphone
    ok, msg = audio_policy.set_default_endpoint(existing_out[0], audio_policy.E_CAPTURE)
    print(f"Set CABLE Output default capture -> ok={ok} msg={msg}")
    if not ok:
        return 5

    # Final verification
    final = audio_policy.get_default_endpoints()
    print("=== FINAL VERIFIED AUDIO DEFAULTS ===")
    print(json.dumps(final, ensure_ascii=False, indent=2))
    print("=== FINAL SOUNDDEVICE CHECK ===")
    print(json.dumps(find_sd_endpoints(), ensure_ascii=False, indent=2))

    if orig_render and (not final["render"] or final["render"]["id"].lower() != orig_render["id"].lower()):
        print("ERROR: Final render check mismatch!")
        return 6
    if not final["capture"] or "cable output" not in final["capture"]["name"].lower():
        print("ERROR: Final capture check mismatch!")
        return 7

    print("VB_CABLE_SETUP_OK")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
