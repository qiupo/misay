"""Privacy-safe hardware diagnostics report generator for AI-assisted adaptation."""

from __future__ import annotations

import glob
import json
import platform
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from misay import __version__, vbcable_manager, winusb_manager
from misay.paths import get_log_path, get_user_plugins_dir, is_frozen
from misay.plugins.loader import describe_plugins
from misay.proc_utils import run_hidden

_WIN_USER_RE = re.compile(r"([A-Za-z]:\\Users\\)([^\\/\s\"']+)", re.IGNORECASE)


def redact_text(text: str) -> str:
    """Redact Windows user directory names before sharing diagnostics with AI or publicly."""
    return _WIN_USER_RE.sub(r"\1<USER>", text or "")


def _list_driverstore_bt_firmware() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    out: List[Dict[str, Any]] = []
    patterns = [
        r"C:\Windows\System32\DriverStore\FileRepository\rtkfilter*\rtl*.*",
        r"C:\Windows\System32\DriverStore\FileRepository\ibtusb*\ibt*.*",
    ]
    for pat in patterns:
        for p_str in sorted(glob.glob(pat)):
            p = Path(p_str)
            if p.is_file() and p.suffix.lower() in (".dat", ".bin", ".sfi", ".ddc", ".bseq"):
                out.append({"name": p.name, "size": p.stat().st_size, "pkg": p.parent.name})
    return out[:40]


def _list_audio_endpoints_summary() -> List[str]:
    try:
        import sounddevice as sd

        apis = sd.query_hostapis()
        rows = []
        for d in sd.query_devices():
            api = apis[d["hostapi"]]["name"]
            if api in ("Windows WASAPI", "MME"):
                if d["max_input_channels"] > 0 or d["max_output_channels"] > 0:
                    rows.append(
                        f"[{api}] in={d['max_input_channels']} out={d['max_output_channels']} "
                        f"sr={int(d['default_samplerate'])} | {d['name']}"
                    )
        return rows[:24]
    except Exception as exc:
        return [f"(sounddevice query failed: {exc!r})"]


def collect_diagnostics(config, ble_state=None) -> Dict[str, Any]:
    dongles = winusb_manager.list_bluetooth_usb_dongles()
    vbcable = vbcable_manager.get_vbcable_status()
    plugins = describe_plugins()
    log_path = get_log_path()
    log_tail: List[str] = []
    if log_path.exists():
        raw_lines = log_path.read_text(encoding="utf-8", errors="replace").splitlines()[-35:]
        log_tail = [redact_text(line) for line in raw_lines]

    return {
        "misay_version": __version__,
        "frozen": is_frozen(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "config": {
            "usb_moniker": config.usb_moniker,
            "dongle_instance_id": config.dongle_instance_id,
            "target_address_set": bool(config.target_address),
            "mic_mode": config.mic_mode,
            "voice_preset": config.voice_preset,
            "enable_key_mapping": config.enable_key_mapping,
            "audio_gain": config.audio_gain,
        },
        "ble_state": {
            "status": getattr(ble_state, "status", "unknown") if ble_state else "unknown",
            "battery_pct": getattr(ble_state, "battery_pct", None) if ble_state else None,
            "last_error": redact_text(getattr(ble_state, "last_error", "") if ble_state else ""),
            "frames_total": getattr(ble_state, "frames_total", 0) if ble_state else 0,
            "drops_total": getattr(ble_state, "drops_total", 0) if ble_state else 0,
        },
        "dongles": dongles,
        "driverstore_firmware": _list_driverstore_bt_firmware(),
        "vbcable": {
            "installed": vbcable.get("installed"),
            "speaker_protected": vbcable.get("speaker_protected"),
            "is_default_mic": vbcable.get("is_default_mic"),
            "default_render": (vbcable.get("default_render") or {}).get("name"),
            "default_capture": (vbcable.get("default_capture") or {}).get("name"),
        },
        "audio_endpoints": _list_audio_endpoints_summary(),
        "plugins": {
            "user_plugins_dir": redact_text(plugins["user_plugins_dir"]),
            "firmware": plugins["firmware"],
            "remotes": plugins["remotes"],
            "errors": [
                {**e, "path": redact_text(e.get("path", "")), "error": redact_text(e.get("error", ""))}
                for e in plugins["errors"]
            ],
        },
        "log_tail": log_tail,
    }


def format_ai_diagnostic_markdown(diag: Dict[str, Any]) -> str:
    """Format diagnostic dict into a copy-paste-ready Markdown prompt for any AI coding agent."""
    lines: List[str] = [
        "# Misay 硬件诊断报告（发给 AI 适配用）",
        "",
        "> 请先阅读本仓库的 `AGENTS.md` 与 `docs/AI_ADAPTATION_GUIDE.md`，",
        "> 再根据下方硬件诊断信息，为这台电脑生成可热插拔放入 `%LOCALAPPDATA%\\Misay\\plugins\\` 的适配插件（无需重打包 exe）。",
        "",
        "## 1. 环境概览",
        f"- Misay 版本: `{diag['misay_version']}` (frozen={diag['frozen']})",
        f"- 操作系统: `{diag['os']}`",
        f"- Python: `{diag['python']}`",
        f"- 当前配置: `{json.dumps(diag['config'], ensure_ascii=False)}`",
        f"- 蓝牙状态: `{json.dumps(diag['ble_state'], ensure_ascii=False)}`",
        "",
        "## 2. USB / 内置蓝牙适配器",
    ]
    dongles = diag.get("dongles") or []
    if not dongles:
        lines.append("- （未检测到可用蓝牙 USB 设备）")
    else:
        for d in dongles:
            lines.append(
                f"- `{d.get('instance_id')}` | VID:PID=`{d.get('vid')}:{d.get('pid')}` | "
                f"Name=`{d.get('name')}` | INF=`{d.get('inf')}` | SVC=`{d.get('service')}` | "
                f"WinUSB=`{d.get('is_winusb')}` | Hint=`{d.get('chip_hint', '')}`"
            )

    lines.extend(["", "## 3. DriverStore 蓝牙固件文件（仅文件名与大小）"])
    fw_list = diag.get("driverstore_firmware") or []
    if not fw_list:
        lines.append("- （未在 DriverStore 中检测到 Realtek/Intel 蓝牙固件）")
    else:
        for fw in fw_list:
            lines.append(f"- `{fw['name']}` ({fw['size']} B) — `{fw['pkg']}`")

    vb = diag.get("vbcable") or {}
    lines.extend(
        [
            "",
            "## 4. 虚拟麦克风与音频",
            f"- VB-CABLE 已安装: `{vb.get('installed')}` | 外放受保护: `{vb.get('speaker_protected')}` | CABLE 为默认麦: `{vb.get('is_default_mic')}`",
            f"- 默认播放: `{vb.get('default_render')}`",
            f"- 默认录音: `{vb.get('default_capture')}`",
            "",
            "## 5. 已加载插件",
            f"- 用户插件目录: `{diag['plugins']['user_plugins_dir']}`",
            "- 固件插件: " + ", ".join(f"`{p['name']}`({p['source']}, p={p['priority']})" for p in diag["plugins"]["firmware"]),
            "- 遥控器插件: " + ", ".join(f"`{p['name']}`({p['source']}, p={p['priority']})" for p in diag["plugins"]["remotes"]),
        ]
    )
    if diag["plugins"]["errors"]:
        lines.append("- 插件加载错误: " + json.dumps(diag["plugins"]["errors"], ensure_ascii=False))

    lines.extend(["", "## 6. 最近日志（已脱敏用户名）", "```text"])
    lines.extend(diag.get("log_tail") or ["(暂无日志)"])
    lines.extend(["```", ""])
    return redact_text("\n".join(lines))
