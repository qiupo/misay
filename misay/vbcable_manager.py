"""Built-in VB-CABLE detection and silent installer preserving default speaker playback."""

from __future__ import annotations

import json
import sys
import time
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Dict, Optional

from misay import audio_policy
from misay.paths import get_audio_backup_path, get_bundled_vbcable_zip, get_data_dir
from misay.proc_utils import run_hidden

VBCABLE_FALLBACK_URL = "https://download.vb-audio.com/Download_CABLE/VBCABLE_Driver_Pack45.zip"


def get_vbcable_status() -> Dict:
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

    cable_in = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "CABLE Input")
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
        "speaker_protected": "cable" not in render_name.lower(),
        "is_default_mic": "cable output" in capture_name.lower(),
        "bundled_zip": bool(get_bundled_vbcable_zip()),
    }


def install_vbcable_from_bundle(progress_cb: Optional[Callable[[str], None]] = None) -> Dict:
    """Install VB-CABLE from bundled zip, restore speakers if hijacked, and set default mic."""
    if sys.platform != "win32":
        return {"ok": False, "error": "仅支持 Windows"}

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

    zip_path = get_bundled_vbcable_zip()
    if zip_path is None:
        setup_dir = get_data_dir() / "setup"
        setup_dir.mkdir(parents=True, exist_ok=True)
        zip_path = setup_dir / "VBCABLE_Driver_Pack45.zip"
        log("未找到内置驱动包，正在从官方源下载 VB-CABLE...")
        req = urllib.request.Request(VBCABLE_FALLBACK_URL, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=60) as resp, open(zip_path, "wb") as f:
            f.write(resp.read())
    else:
        log(f"使用内置 VB-CABLE 安装包: {zip_path.name}")

    extract_dir = get_data_dir() / "setup" / "vbcable"
    extract_dir.mkdir(parents=True, exist_ok=True)
    with zipfile.ZipFile(zip_path, "r") as zf:
        zf.extractall(extract_dir)

    installer = extract_dir / "VBCABLE_Setup_x64.exe"
    if not installer.exists():
        return {"ok": False, "error": f"安装包内缺少 {installer.name}"}

    log("正在静默安装 VB-CABLE 虚拟麦克风驱动...")
    proc = run_hidden(
        [str(installer), "-i", "-h"],
        cwd=str(extract_dir),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=60,
    )
    if proc.returncode != 0:
        return {
            "ok": False,
            "error": f"VB-CABLE 安装程序返回退出码 {proc.returncode}",
        }

    log("等待虚拟音频设备枚举...")
    cable_in = cable_out = None
    deadline = time.monotonic() + 15.0
    while time.monotonic() < deadline:
        cable_in = audio_policy.find_endpoint_by_substring(audio_policy.E_RENDER, "CABLE Input")
        cable_out = audio_policy.find_endpoint_by_substring(audio_policy.E_CAPTURE, "CABLE Output")
        if cable_in and cable_out:
            break
        time.sleep(1.0)

    # Protect original default playback speakers immediately!
    orig_render = before.get("render")
    after_mid = audio_policy.get_default_endpoints()
    if orig_render and "cable" not in orig_render["name"].lower():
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
