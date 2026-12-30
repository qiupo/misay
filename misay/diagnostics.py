"""Privacy-safe hardware diagnostics report generator for AI-assisted adaptation."""

from __future__ import annotations

import glob
import json
import platform
import re
import sys
from pathlib import Path
from typing import Any, Dict, List, Optional

from misay import REPO_BRANCH, REPO_RAW_BASE, REPO_URL, __version__, vbcable_manager, winusb_manager
from misay.paths import get_log_path, get_user_plugins_dir, is_frozen, read_log_tail
from misay.plugins.loader import describe_plugins
from misay.proc_utils import run_hidden

_WIN_USER_RE = re.compile(r"([A-Za-z]:\\Users\\)([^\\/\s\"']+)", re.IGNORECASE)
_MAC_USER_RE = re.compile(r"(/Users/)([^/\s\"':]+)")


def redact_text(text: str) -> str:
    """Redact Windows/macOS user directory names before sharing diagnostics."""
    out = _WIN_USER_RE.sub(r"\1<USER>", text or "")
    out = _MAC_USER_RE.sub(lambda m: m.group(0) if m.group(2) == "<USER>" else f"{m.group(1)}<USER>", out)
    return out


def _list_driverstore_bt_firmware() -> List[Dict[str, Any]]:
    if sys.platform != "win32":
        return []
    from misay.rtk_v2_firmware import DRIVERSTORE_RTK_GLOBS

    out: List[Dict[str, Any]] = []
    seen = set()
    patterns = list(DRIVERSTORE_RTK_GLOBS) + [
        r"C:\Windows\System32\DriverStore\FileRepository\ibtusb*\ibt*.*",
    ]
    for pat in patterns:
        for p_str in sorted(glob.glob(pat)):
            key = p_str.lower()
            if key in seen:
                continue
            seen.add(key)
            p = Path(p_str)
            low = p.name.lower()
            if not (low.startswith("rtl") or low.startswith("ibt")):
                continue
            if p.is_file() and p.suffix.lower() in (".dat", ".bin", ".sfi", ".ddc", ".bseq"):
                out.append({"name": p.name, "size": p.stat().st_size, "pkg": p.parent.name})
    return out[:40]


def _list_audio_endpoints_summary() -> List[str]:
    if sys.platform in ("win32", "darwin"):
        try:
            from misay import audio_policy

            rows: List[str] = []
            for label, flow in (("Render", audio_policy.E_RENDER), ("Capture", audio_policy.E_CAPTURE)):
                for _eid, name in audio_policy.list_active_endpoints(flow):
                    rows.append(f"[{label}] {name}")
            if rows:
                return rows[:32]
        except Exception:
            pass
    try:
        import sounddevice as sd

        apis = sd.query_hostapis()
        rows = []
        for d in sd.query_devices():
            api = apis[d["hostapi"]]["name"]
            if api in ("Core Audio", "Windows WASAPI", "MME"):
                if d["max_input_channels"] > 0 or d["max_output_channels"] > 0:
                    rows.append(
                        f"[{api}] in={d['max_input_channels']} out={d['max_output_channels']} "
                        f"sr={int(d['default_samplerate'])} | {d['name']}"
                    )
        return rows[:24]
    except Exception as exc:
        return [f"(audio query failed: {exc!r})"]


def collect_diagnostics(config, ble_state=None) -> Dict[str, Any]:
    from misay.rtk_v2_firmware import get_firmware_cache_status

    dongles = winusb_manager.list_bluetooth_usb_dongles()
    environment = winusb_manager.inspect_system_environment()
    vbcable = vbcable_manager.get_vbcable_status()
    cached_firmware = get_firmware_cache_status()
    plugins = describe_plugins()
    log_path = get_log_path()
    log_tail = [redact_text(line) for line in read_log_tail(log_path, max_lines=35)]

    return {
        "misay_version": __version__,
        "repo_url": REPO_URL,
        "repo_raw_base": REPO_RAW_BASE,
        "frozen": is_frozen(),
        "os": platform.platform(),
        "python": platform.python_version(),
        "environment": environment,
        "config": {
            "usb_moniker": config.usb_moniker,
            "dongle_instance_id": config.dongle_instance_id,
            "target_address_set": bool(config.target_address),
            "preferred_remote_model": getattr(config, "preferred_remote_model", "auto"),
            "mic_mode": config.mic_mode,
            "voice_preset": config.voice_preset,
            "enable_key_mapping": config.enable_key_mapping,
            "audio_gain": config.audio_gain,
        },
        "ble_state": {
            "status": getattr(ble_state, "status", "unknown") if ble_state else "unknown",
            "battery_pct": getattr(ble_state, "battery_pct", None) if ble_state else None,
            "power_state": getattr(ble_state, "power_state", "unknown") if ble_state else "unknown",
            "remote_model": getattr(ble_state, "remote_model", "") if ble_state else "",
            "remote_model_label": getattr(ble_state, "remote_model_label", "") if ble_state else "",
            "hardware_code": getattr(ble_state, "hardware_code", "") if ble_state else "",
            "dis_model_number": getattr(ble_state, "dis_model_number", "") if ble_state else "",
            "dis_firmware_rev": getattr(ble_state, "dis_firmware_rev", "") if ble_state else "",
            "voice_protocol": getattr(ble_state, "voice_protocol", "") if ble_state else "",
            "transport_mode": getattr(ble_state, "transport_mode", "") if ble_state else "",
            "hid_keys_available": bool(getattr(ble_state, "hid_keys_available", True)) if ble_state else True,
            "last_error": redact_text(getattr(ble_state, "last_error", "") if ble_state else ""),
            "frames_total": getattr(ble_state, "frames_total", 0) if ble_state else 0,
            "drops_total": getattr(ble_state, "drops_total", 0) if ble_state else 0,
        },
        "dongles": dongles,
        "driverstore_firmware": _list_driverstore_bt_firmware(),
        "cached_firmware": {
            **cached_firmware,
            "cache_dir": redact_text(cached_firmware.get("cache_dir", "")),
        },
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
    repo_url = diag.get("repo_url") or REPO_URL
    raw_base = diag.get("repo_raw_base") or REPO_RAW_BASE
    env = diag.get("environment") or {}
    is_mac = env.get("platform") == "darwin" or "macOS" in str(diag.get("os", ""))
    app_label = "macOS 版 Misay.app" if is_mac else "Windows 版 Misay 安装包"
    plugin_root = (
        "~/Library/Application Support/Misay/plugins/"
        if is_mac
        else "%LOCALAPPDATA%\\Misay\\plugins\\"
    )
    bin_label = "Misay.app" if is_mac else "Misay.exe"
    lines: List[str] = [
        "# Misay 硬件诊断报告（发给 AI 适配用）",
        "",
        f"> **重要说明**：用户本地**仅安装了 {app_label}**，**没有下载或克隆源码仓库**；请勿要求用户手动编译或重打包 `{bin_label}`。",
        f"> 请先通过远端 GitHub 仓库阅读规范与模板，再根据下方硬件诊断信息，生成一个可热插拔放入 `{plugin_root}` 的单文件 `.py` 插件（重启 `{bin_label}` 即生效）。",
        ">",
        f"> - 远端仓库：`{repo_url}`（分支 `{REPO_BRANCH}`）",
        f"> - 浅克隆参考：`git clone --depth 1 {repo_url}.git`",
        f"> - `AGENTS.md`: `{raw_base}/AGENTS.md`",
        f"> - `docs/AI_ADAPTATION_GUIDE.md`: `{raw_base}/docs/AI_ADAPTATION_GUIDE.md`",
        f"> - 固件插件模板：`{raw_base}/misay/plugins/firmware/_template.py`",
        f"> - 遥控器插件模板：`{raw_base}/misay/plugins/remotes/_template.py`",
        ">",
        "> 若当前 AI 环境无法访问 GitHub，请直接参照报告末尾第 7 节「离线兜底：插件接口速查」编写即可。",
        "",
        "## 1. 环境概览",
        f"- Misay 版本: `{diag['misay_version']}` (frozen={diag['frozen']})",
        f"- 操作系统: `{diag['os']}`",
        f"- 设备形态与权限: `{json.dumps(diag.get('environment') or {}, ensure_ascii=False)}`",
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
                f"WinUSB=`{d.get('is_winusb')}` | Tier=`{d.get('support_tier', '')}` | "
                f"Builtin=`{d.get('is_builtin_likely')}` | Hint=`{d.get('chip_hint', '')}`"
            )

    lines.extend(["", "## 3. DriverStore 与本地缓存蓝牙固件（仅文件名与大小）"])
    fw_list = diag.get("driverstore_firmware") or []
    if not fw_list:
        lines.append("- DriverStore: （未检测到 Realtek/Intel 蓝牙固件）")
    else:
        for fw in fw_list:
            lines.append(f"- DriverStore: `{fw['name']}` ({fw['size']} B) — `{fw['pkg']}`")
    cached_fw = diag.get("cached_firmware") or {}
    cached_files = cached_fw.get("files") or []
    if cached_files:
        summary = ", ".join(f"`{f['name']}` ({f['size']} B)" for f in cached_files[:12])
        lines.append(f"- Misay 固件缓存 (`{cached_fw.get('cache_dir', '')}`): {summary}")
    else:
        lines.append(f"- Misay 固件缓存 (`{cached_fw.get('cache_dir', '')}`): （空）")

    vb = diag.get("vbcable") or {}
    env = diag.get("environment") or {}
    is_mac = env.get("platform") == "darwin" or "macOS" in str(diag.get("os", ""))
    vmic_name = "BlackHole 2ch" if is_mac else "VB-CABLE"
    plugin_dir_hint = (
        "~/Library/Application Support/Misay/plugins/"
        if is_mac
        else r"%LOCALAPPDATA%\Misay\plugins\\"
    )
    lines.extend(
        [
            "",
            "## 4. 虚拟麦克风与音频",
            f"- {vmic_name} 已安装: `{vb.get('installed')}` | 外放受保护: `{vb.get('speaker_protected')}` | 虚拟麦为默认输入: `{vb.get('is_default_mic')}`",
            f"- 默认播放: `{vb.get('default_render')}`",
            f"- 默认录音: `{vb.get('default_capture')}`",
            "",
            "## 5. 已加载插件",
            f"- 用户插件目录: `{diag['plugins']['user_plugins_dir'] or plugin_dir_hint}`",
            "- 固件插件: " + ", ".join(f"`{p['name']}`({p['source']}, p={p['priority']})" for p in diag["plugins"]["firmware"]),
            "- 遥控器插件: "
            + ", ".join(
                f"`{p['name']}`({p['source']}, p={p['priority']}, proto={p.get('voice_protocol', 'hid_msbc')})"
                for p in diag["plugins"]["remotes"]
            ),
        ]
    )
    if diag["plugins"]["errors"]:
        lines.append("- 插件加载错误: " + json.dumps(diag["plugins"]["errors"], ensure_ascii=False))

    lines.extend(["", "## 6. 最近日志（已脱敏用户名）", "```text"])
    lines.extend(diag.get("log_tail") or ["(暂无日志)"])
    lines.extend(
        [
            "```",
            "",
            "## 6.1 当前遥控器识别与能力",
            f"- 型号: `{(diag.get('ble_state') or {}).get('remote_model_label') or (diag.get('ble_state') or {}).get('remote_model') or '未连接'}` | "
            f"硬件码: `{(diag.get('ble_state') or {}).get('hardware_code') or '-'}` | "
            f"DIS Model: `{(diag.get('ble_state') or {}).get('dis_model_number') or '-'}` | "
            f"DIS FW: `{(diag.get('ble_state') or {}).get('dis_firmware_rev') or '-'}`",
            f"- 语音协议: `{(diag.get('ble_state') or {}).get('voice_protocol') or '-'}` | "
            f"传输模式: `{(diag.get('ble_state') or {}).get('transport_mode') or '-'}` | "
            f"电源状态: `{(diag.get('ble_state') or {}).get('power_state') or 'unknown'}` | "
            f"HID 按键可用: `{(diag.get('ble_state') or {}).get('hid_keys_available', True)}`",
            "",
            "## 7. 离线兜底：插件接口速查（无法访问 GitHub 时直接按此规范编写）",
            "",
            "- 放置目录（文件名**不要**以 `_` 开头；设置 `priority = 50` 以覆盖内置插件 `100..140`）：",
            (
                "  - 蓝牙适配器/固件插件：`~/Library/Application Support/Misay/plugins/firmware/<name>.py`"
                if is_mac
                else r"  - 蓝牙适配器/固件插件：`%LOCALAPPDATA%\Misay\plugins\firmware\<name>.py`"
            ),
            (
                "  - 遥控器协议插件：`~/Library/Application Support/Misay/plugins/remotes/<name>.py`"
                if is_mac
                else r"  - 遥控器协议插件：`%LOCALAPPDATA%\Misay\plugins\remotes\<name>.py`"
            ),
            "- 固件插件基类（`FirmwareProvider`）：",
            "  ```python",
            "  from misay.plugins.firmware.base import ControllerVersionInfo, FirmwareContext, FirmwareProvider",
            "  # ControllerVersionInfo 字段: hci_version, hci_subversion, lmp_version, lmp_subversion, company_identifier",
            "  # FirmwareContext 字段: firmware_path (str), cache_dir (Path, 缓存的 DriverStore rtk 文件), logger",
            "  class MyDongleProvider(FirmwareProvider):",
            "      name = 'my_dongle'",
            "      description = '简述适配芯片'",
            "      priority = 50",
            "      def matches(self, info: ControllerVersionInfo) -> bool: ...",
            "      async def ensure_loaded(self, host, info: ControllerVersionInfo, ctx: FirmwareContext) -> str:",
            "          # 通过 await host.send_command(...) 下发 HCI 命令；返回 'uploaded' 或 'already_loaded'",
            "          ...",
            "  ```",
            "- 遥控器插件基类（`RemoteProfile`）：",
            "  ```python",
            "  from typing import Dict, List, Optional, Set, Tuple",
            "  from misay.plugins.remotes.base import RemoteProfile",
            "  class MyRemoteProfile(RemoteProfile):",
            "      name = 'my_remote'",
            "      description = '简述遥控器型号'",
            "      priority = 50",
            "      name_keywords = ('keyword',)",
            "      hid_service_uuid = 0x1812",
            "      mic_enable_report_id = 4",
            "      def get_mic_enable_payload(self, enable: bool) -> Tuple[int, bytes]: ...",
            "      def parse_voice_control(self, rid: Optional[int], raw: bytes) -> Optional[str]:  # 'down' | 'up' | None",
            "          ...",
            "      def extract_audio_frame(self, rid: Optional[int], raw: bytes, pending_20b: Dict[int, bytes]) -> Optional[bytes]:  # 60B H2 mSBC",
            "          ...",
            "      def parse_non_voice_keys(self, rid: Optional[int], rtype: Optional[int], raw: bytes) -> Optional[Tuple[str, Set[str], bool]]:",
            "          # 返回 (group_key, active_tokens, voice_key_down) 或 None",
            "          ...",
            "  ```",
            "- 安全红线：",
            "  - 严禁触碰 Wi-Fi (`MI_02`) / 有线网卡；严禁将系统默认播放设备切为 `CABLE Input`。",
            "  - 若插件需启动子进程，请使用 `misay.proc_utils.run_hidden` 避免闪黑框。",
            "",
        ]
    )
    return redact_text("\n".join(lines))
