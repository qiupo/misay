"""Configuration, voice presets, and button mapping persistence for misay."""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

_CONFIG_LOCK = threading.Lock()

from misay.paths import (
    get_bond_store_path,
    get_config_path,
    get_data_dir,
    get_default_firmware_path,
    get_log_path,
)

BASE_DIR = get_data_dir()
CONFIG_PATH = get_config_path()
BOND_STORE_PATH = get_bond_store_path()
LOG_PATH = get_log_path()
FIRMWARE_PATH = get_default_firmware_path()

TARGET_ADDR_DEFAULT = ""
USB_MONIKER_DEFAULT = ""
DONGLE_INSTANCE_ID_DEFAULT = ""

MIC_MODES: Dict[str, Dict[str, str]] = {
    "hold": {
        "label": "长按说话模式（省电）",
        "short_label": "长按说话",
        "desc": "按住语音键开始收音与输入，松手立即停止（默认最省电）",
    },
    "toggle": {
        "label": "点按开关模式（免长按）",
        "short_label": "点按开关",
        "desc": "点一下语音键持续收音说话，再点一下结束（自动补发保活）",
    },
    "always_on": {
        "label": "常开麦克风模式（一直可用）",
        "short_label": "常开麦克风",
        "desc": "连上遥控器后麦克风保持常开，随时直接对它说话无需按键（耗电略高）",
    },
}

VOICE_PRESETS: Dict[str, Dict[str, Any]] = {
    "win_h": {
        "label": "Windows 语音输入 (Win+H)",
        "short_label": "Windows 语音 (Win+H)",
        "mode": "tap",
        "keys": ["lwin", "h"],
        "tap_stop": True,
        "tail_ms": 350,
    },
    "wetype": {
        "label": "微信输入法 (Ctrl+Win 按住)",
        "short_label": "微信输入法 (Ctrl+Win)",
        "mode": "hold",
        "keys": ["lctrl", "lwin"],
        "tap_stop": False,
        "tail_ms": 250,
    },
    "doubao": {
        "label": "豆包输入法 (Right Alt 按住)",
        "short_label": "豆包输入法 (Right Alt)",
        "mode": "hold",
        "keys": ["ralt"],
        "tap_stop": False,
        "tail_ms": 250,
    },
    "typeless": {
        "label": "Typeless (Right Alt 按住)",
        "short_label": "Typeless (Right Alt)",
        "mode": "hold",
        "keys": ["ralt"],
        "tap_stop": False,
        "tail_ms": 250,
    },
    "audio_only": {
        "label": "纯虚拟麦克风 (不触发快捷键)",
        "short_label": "纯虚拟麦克风",
        "mode": "audio_only",
        "keys": [],
        "tap_stop": False,
        "tail_ms": 250,
    },
    "wetype_mac": {
        "label": "微信输入法 (Fn 按住说话)",
        "short_label": "微信输入法 (Fn)",
        "mode": "hold",
        "keys": ["fn"],
        "tap_stop": False,
        "tail_ms": 250,
    },
    "wetype_mac_toggle": {
        "label": "微信输入法 (Fn+Space 点按开关)",
        "short_label": "微信输入法 (Fn+Space)",
        "mode": "tap",
        "keys": ["fn", "space"],
        "tap_stop": True,
        "tail_ms": 250,
    },
    "mac_dictation": {
        "label": "macOS 系统听写 (双击 Fn)",
        "short_label": "macOS 听写 (双击 Fn)",
        "mode": "double_tap",
        "keys": ["fn"],
        "tap_stop": True,
        "tail_ms": 350,
    },
}


def get_platform_voice_presets(plat: Optional[str] = None) -> Dict[str, Dict[str, Any]]:
    """Return ordered voice presets tailored to the target OS platform."""
    target = plat if plat is not None else sys.platform
    if target == "darwin":
        return {
            "wetype_mac": dict(VOICE_PRESETS["wetype_mac"]),
            "wetype_mac_toggle": dict(VOICE_PRESETS["wetype_mac_toggle"]),
            "mac_dictation": dict(VOICE_PRESETS["mac_dictation"]),
            "doubao": {
                **VOICE_PRESETS["doubao"],
                "label": "豆包输入法 (Right Option 按住)",
                "short_label": "豆包输入法 (Right Option)",
            },
            "typeless": {
                **VOICE_PRESETS["typeless"],
                "label": "Typeless (Right Option 按住)",
                "short_label": "Typeless (Right Option)",
            },
            "audio_only": dict(VOICE_PRESETS["audio_only"]),
        }
    return {
        k: dict(VOICE_PRESETS[k])
        for k in ("win_h", "wetype", "doubao", "typeless", "audio_only")
    }


def normalize_platform_voice_preset(cfg: MisayConfig, plat: Optional[str] = None) -> bool:
    """Migrate Windows-only default voice presets to macOS default when running on macOS."""
    target = plat if plat is not None else sys.platform
    if target == "darwin" and cfg.voice_preset in ("win_h", "wetype"):
        cfg.voice_preset = "wetype_mac"
        return True
    return False

DEFAULT_BUTTON_MAPPINGS: Dict[str, List[str]] = {
    # Keyboard HID Usage Page 0x07 (Report ID 1)
    "kbd:0x52": ["up"],          # 上
    "kbd:0x51": ["down"],        # 下
    "kbd:0x50": ["left"],        # 左
    "kbd:0x4F": ["right"],       # 右
    "kbd:0x28": ["enter"],       # 确认
    "kbd:0xF1": ["esc"],         # 返回 (Xiaomi 2717:32B8)
    "kbd:0x4A": ["play_pause"],  # 主页 (避免误触 Win+D，默认播放/暂停)
    "kbd:0x65": ["apps"],        # 菜单 (右键菜单)
    "kbd:0x80": ["vol_up"],      # 音量+
    "kbd:0x81": ["vol_down"],    # 音量-
    "kbd:0x35": ["vol_mute"],    # TV / 直播 (Xiaomi 2 / 2 Pro RC001/RC003)
    "kbd:0x66": [],              # 电源 (默认禁用防误触)
    # Consumer Control Usage Page 0x0C (Report ID 241 / 0xF1)
    "cc:0x0224": ["esc"],        # AC Back
    "cc:0x0223": ["play_pause"], # AC Home
    "cc:0x00E9": ["vol_up"],     # Volume Increment
    "cc:0x00EA": ["vol_down"],   # Volume Decrement
    "cc:0x00E2": ["vol_mute"],   # Mute
    "cc:0x00CD": ["play_pause"], # Play/Pause
}

ACOUSTIC_GESTURE_IDS = ("double_tap", "triple_tap", "quad_tap", "blow")

DEFAULT_ACOUSTIC_GESTURES: Dict[str, Any] = {
    "enabled": False,
    "sensitivity": 1.0,
    "cooldown_ms": 900,
    "suppress_during_voice": True,
    "actions": {
        "double_tap": ["focus:toggle"],
        "triple_tap": [],
        "quad_tap": [],
        "blow": ["vol_mute"],
    },
}


def sanitize_acoustic_gestures(raw: Any) -> Dict[str, Any]:
    """Validate and normalize acoustic gesture configuration."""
    out: Dict[str, Any] = {
        "enabled": bool(DEFAULT_ACOUSTIC_GESTURES["enabled"]),
        "sensitivity": float(DEFAULT_ACOUSTIC_GESTURES["sensitivity"]),
        "cooldown_ms": int(DEFAULT_ACOUSTIC_GESTURES["cooldown_ms"]),
        "suppress_during_voice": bool(DEFAULT_ACOUSTIC_GESTURES["suppress_during_voice"]),
        "actions": {k: list(v) for k, v in DEFAULT_ACOUSTIC_GESTURES["actions"].items()},
    }
    if not isinstance(raw, dict):
        return out
    if "enabled" in raw:
        out["enabled"] = bool(raw["enabled"])
    if "sensitivity" in raw:
        out["sensitivity"] = round(_clamp_float(raw["sensitivity"], out["sensitivity"], 0.5, 1.5), 2)
    if "cooldown_ms" in raw:
        val = _clamp_optional_int(raw["cooldown_ms"], out["cooldown_ms"], 300, 5000)
        if val is not None:
            out["cooldown_ms"] = val
    if "suppress_during_voice" in raw:
        out["suppress_during_voice"] = bool(raw["suppress_during_voice"])
    raw_actions = raw.get("actions")
    if isinstance(raw_actions, dict):
        for gid in ACOUSTIC_GESTURE_IDS:
            if gid in raw_actions and isinstance(raw_actions[gid], list):
                out["actions"][gid] = [
                    str(item).strip().lower() for item in raw_actions[gid] if str(item).strip()
                ]
    return out


DOPPLER_GESTURE_IDS = ("doppler_swipe_left", "doppler_swipe_right", "doppler_push", "doppler_pull")

DEFAULT_DOPPLER_RADAR: Dict[str, Any] = {
    "enabled": False,
    "freq_left": 18200.0,
    "freq_right": 19200.0,
    "amplitude": 0.18,
    "sensitivity": 1.0,
    "cooldown_ms": 900,
    "input_device": "auto",
    "output_device": "auto",
    "actions": {
        "doppler_swipe_left": ["prev_track"],
        "doppler_swipe_right": ["next_track"],
        "doppler_push": ["play_pause"],
        "doppler_pull": ["vol_mute"],
    },
}


def sanitize_doppler_radar(raw: Any) -> Dict[str, Any]:
    """Validate and normalize dual-frequency ultrasonic Doppler radar config."""
    out: Dict[str, Any] = {
        "enabled": bool(DEFAULT_DOPPLER_RADAR["enabled"]),
        "freq_left": float(DEFAULT_DOPPLER_RADAR["freq_left"]),
        "freq_right": float(DEFAULT_DOPPLER_RADAR["freq_right"]),
        "amplitude": float(DEFAULT_DOPPLER_RADAR["amplitude"]),
        "sensitivity": float(DEFAULT_DOPPLER_RADAR["sensitivity"]),
        "cooldown_ms": int(DEFAULT_DOPPLER_RADAR["cooldown_ms"]),
        "input_device": str(DEFAULT_DOPPLER_RADAR["input_device"]),
        "output_device": str(DEFAULT_DOPPLER_RADAR["output_device"]),
        "actions": {k: list(v) for k, v in DEFAULT_DOPPLER_RADAR["actions"].items()},
    }
    if not isinstance(raw, dict):
        return out
    if "enabled" in raw:
        out["enabled"] = bool(raw["enabled"])
    if "freq_left" in raw:
        out["freq_left"] = round(_clamp_float(raw["freq_left"], out["freq_left"], 17200.0, 20800.0), 1)
    if "freq_right" in raw:
        out["freq_right"] = round(_clamp_float(raw["freq_right"], out["freq_right"], 17200.0, 20800.0), 1)
    if abs(out["freq_right"] - out["freq_left"]) < 700.0:
        out["freq_left"] = 18200.0
        out["freq_right"] = 19200.0
    if "amplitude" in raw:
        out["amplitude"] = round(_clamp_float(raw["amplitude"], out["amplitude"], 0.05, 0.45), 2)
    if "sensitivity" in raw:
        out["sensitivity"] = round(_clamp_float(raw["sensitivity"], out["sensitivity"], 0.5, 1.8), 2)
    if "cooldown_ms" in raw:
        val = _clamp_optional_int(raw["cooldown_ms"], out["cooldown_ms"], 300, 5000)
        if val is not None:
            out["cooldown_ms"] = val
    for dev_key in ("input_device", "output_device"):
        if dev_key in raw and raw[dev_key] is not None:
            val = str(raw[dev_key]).strip()[:160]
            out[dev_key] = val if val else "auto"
    raw_actions = raw.get("actions")
    if isinstance(raw_actions, dict):
        for gid in DOPPLER_GESTURE_IDS:
            if gid in raw_actions and isinstance(raw_actions[gid], list):
                out["actions"][gid] = [
                    str(item).strip().lower() for item in raw_actions[gid] if str(item).strip()
                ]
    return out


VALID_PREFERRED_REMOTE_MODELS = ("auto", "xiaomi_4s", "xiaomi_2", "xiaomi_2_pro")

AIR_MOUSE_LAYERS = ("semantic", "quad", "glide")

DEFAULT_AIR_MOUSE: Dict[str, Any] = {
    "default_layer": "semantic",
    "glide_speed": 1.0,
    "nudge_px": 12,
    "scroll_step": 3,
    "show_overlay": True,
    "auto_exit_seconds": 120,
    "back_exits": True,
}


def sanitize_air_mouse(raw: Any) -> Dict[str, Any]:
    """Validate and normalize air_mouse configuration dict."""
    out: Dict[str, Any] = dict(DEFAULT_AIR_MOUSE)
    if not isinstance(raw, dict):
        return out
    layer = str(raw.get("default_layer") or out["default_layer"]).strip().lower()
    if layer in AIR_MOUSE_LAYERS:
        out["default_layer"] = layer
    if "glide_speed" in raw:
        out["glide_speed"] = round(_clamp_float(raw["glide_speed"], out["glide_speed"], 0.5, 2.0), 2)
    if "nudge_px" in raw:
        val = _clamp_optional_int(raw["nudge_px"], out["nudge_px"], 4, 32)
        if val is not None:
            out["nudge_px"] = val
    if "scroll_step" in raw:
        val = _clamp_optional_int(raw["scroll_step"], out["scroll_step"], 1, 6)
        if val is not None:
            out["scroll_step"] = val
    if "show_overlay" in raw:
        out["show_overlay"] = bool(raw["show_overlay"])
    if "auto_exit_seconds" in raw:
        val = _clamp_optional_int(raw["auto_exit_seconds"], out["auto_exit_seconds"], 0, 600)
        if val is not None:
            out["auto_exit_seconds"] = val
    if "back_exits" in raw:
        out["back_exits"] = bool(raw["back_exits"])
    return out


@dataclass
class MisayConfig:
    target_address: str = TARGET_ADDR_DEFAULT
    usb_moniker: str = USB_MONIKER_DEFAULT
    dongle_instance_id: str = DONGLE_INSTANCE_ID_DEFAULT
    preferred_remote_model: str = "auto"  # auto | xiaomi_4s | xiaomi_2 | xiaomi_2_pro
    audio_device_substring: str = "CABLE Input"
    audio_gain: float = 1.2
    voice_preset: str = "win_h"
    voice_tail_ms: Optional[int] = None
    mic_mode: str = "hold"  # hold | toggle | always_on
    toggle_max_seconds: float = 300.0
    custom_voice: Optional[Dict[str, Any]] = None
    enable_key_mapping: bool = True
    auto_focus_after_switch: bool = True
    focus_rules: List[Dict[str, Any]] = field(default_factory=list)
    acoustic_gestures: Dict[str, Any] = field(
        default_factory=lambda: sanitize_acoustic_gestures(DEFAULT_ACOUSTIC_GESTURES)
    )
    doppler_radar: Dict[str, Any] = field(
        default_factory=lambda: sanitize_doppler_radar(DEFAULT_DOPPLER_RADAR)
    )
    air_mouse: Dict[str, Any] = field(
        default_factory=lambda: sanitize_air_mouse(DEFAULT_AIR_MOUSE)
    )
    max_voice_seconds: float = 60.0
    log_raw_keys: bool = True
    setup_completed: bool = False
    firmware_path: str = field(default_factory=lambda: str(get_default_firmware_path()))
    bond_store_path: str = field(default_factory=lambda: str(get_bond_store_path()))
    button_mappings: Dict[str, List[str]] = field(
        default_factory=lambda: {k: list(v) for k, v in DEFAULT_BUTTON_MAPPINGS.items()}
    )

    def get_active_voice_preset(self) -> Dict[str, Any]:
        if self.voice_preset == "custom" and isinstance(self.custom_voice, dict):
            preset = {
                "label": self.custom_voice.get("label", "自定义快捷键"),
                "short_label": self.custom_voice.get("short_label", "自定义快捷键"),
                "mode": self.custom_voice.get("mode", "hold"),
                "keys": [str(k) for k in self.custom_voice.get("keys", [])],
                "tap_stop": bool(self.custom_voice.get("tap_stop", False)),
                "tail_ms": int(self.custom_voice.get("tail_ms", 250)),
            }
        else:
            preset = dict(VOICE_PRESETS.get(self.voice_preset) or VOICE_PRESETS["win_h"])
        if self.voice_tail_ms is not None:
            preset["tail_ms"] = max(0, min(2000, int(self.voice_tail_ms)))
        return preset


def _clamp_float(val: Any, default: float, lo: float, hi: float) -> float:
    if isinstance(val, bool):
        return default
    try:
        num = float(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


def _clamp_optional_int(val: Any, default: Optional[int], lo: int, hi: int) -> Optional[int]:
    if val is None:
        return None
    if isinstance(val, bool):
        return default
    try:
        num = int(val)
    except (TypeError, ValueError):
        return default
    return max(lo, min(hi, num))


_VALID_FOCUS_MODES = ("auto_input", "window_only", "off")
_VALID_FOCUS_MATCH_TYPES = ("auto", "process", "title")


def _sanitize_rel_point(raw: Any) -> Optional[List[float]]:
    if not isinstance(raw, (list, tuple)) or len(raw) != 2:
        return None
    if isinstance(raw[0], bool) or isinstance(raw[1], bool):
        return None
    try:
        rx = float(raw[0])
        ry = float(raw[1])
    except (TypeError, ValueError):
        return None
    if not (0.02 <= rx <= 0.98 and 0.02 <= ry <= 0.98):
        return None
    return [round(rx, 4), round(ry, 4)]


def sanitize_focus_rules(raw: Any) -> List[Dict[str, Any]]:
    """Validate and normalize per-window focus rules (max 100 entries)."""
    if not isinstance(raw, list):
        return []
    out: List[Dict[str, Any]] = []
    for item in raw:
        if len(out) >= 100:
            break
        if not isinstance(item, dict):
            continue
        match = str(item.get("match") or "").strip()[:120]
        if not match:
            continue
        mtype = str(item.get("match_type") or "auto").strip().lower()
        if mtype not in _VALID_FOCUS_MATCH_TYPES:
            mtype = "auto"
        mode = str(item.get("mode") or "").strip().lower()
        if mode not in _VALID_FOCUS_MODES:
            continue
        entry: Dict[str, Any] = {
            "match": match,
            "match_type": mtype,
            "mode": mode,
        }
        label = str(item.get("label") or "").strip()[:60]
        if label:
            entry["label"] = label
        fp = _sanitize_rel_point(item.get("focus_point"))
        if fp is not None:
            entry["focus_point"] = fp
        bp = _sanitize_rel_point(item.get("blur_point"))
        if bp is not None:
            entry["blur_point"] = bp
        out.append(entry)
    return out


def load_config(path: Optional[Path] = None) -> MisayConfig:
    target = path if path is not None else get_config_path()
    cfg = MisayConfig()
    if not target.exists():
        save_config(cfg, target)
        return cfg

    try:
        raw = json.loads(target.read_text(encoding="utf-8"))
    except json.JSONDecodeError:
        try:
            shutil.copy2(target, target.with_suffix(".corrupt.json"))
        except OSError:
            pass
        return cfg
    except OSError:
        return cfg
    if not isinstance(raw, dict):
        return cfg

    for field_name in (
        "target_address",
        "usb_moniker",
        "dongle_instance_id",
        "audio_device_substring",
        "firmware_path",
        "bond_store_path",
    ):
        if field_name in raw and isinstance(raw[field_name], str):
            setattr(cfg, field_name, raw[field_name])

    if "custom_voice" in raw and (raw["custom_voice"] is None or isinstance(raw["custom_voice"], dict)):
        cfg.custom_voice = raw["custom_voice"]

    if "audio_gain" in raw:
        cfg.audio_gain = _clamp_float(raw["audio_gain"], cfg.audio_gain, 0.2, 4.0)
    if "toggle_max_seconds" in raw:
        cfg.toggle_max_seconds = _clamp_float(raw["toggle_max_seconds"], cfg.toggle_max_seconds, 30.0, 3600.0)
    if "max_voice_seconds" in raw:
        cfg.max_voice_seconds = _clamp_float(raw["max_voice_seconds"], cfg.max_voice_seconds, 5.0, 600.0)
    if "voice_tail_ms" in raw:
        cfg.voice_tail_ms = _clamp_optional_int(raw["voice_tail_ms"], cfg.voice_tail_ms, 0, 2000)

    if "voice_preset" in raw:
        vp = raw["voice_preset"]
        cfg.voice_preset = vp if isinstance(vp, str) and (vp in VOICE_PRESETS or vp == "custom") else "win_h"
    if "mic_mode" in raw:
        mm = raw["mic_mode"]
        cfg.mic_mode = mm if isinstance(mm, str) and mm in MIC_MODES else "hold"
    if "preferred_remote_model" in raw:
        prm = str(raw["preferred_remote_model"] or "").strip().lower()
        cfg.preferred_remote_model = prm if prm in VALID_PREFERRED_REMOTE_MODELS else "auto"

    for bool_field in ("enable_key_mapping", "auto_focus_after_switch", "log_raw_keys", "setup_completed"):
        if bool_field in raw:
            setattr(cfg, bool_field, bool(raw[bool_field]))

    if "focus_rules" in raw:
        cfg.focus_rules = sanitize_focus_rules(raw["focus_rules"])

    if "acoustic_gestures" in raw:
        cfg.acoustic_gestures = sanitize_acoustic_gestures(raw["acoustic_gestures"])

    if "doppler_radar" in raw:
        cfg.doppler_radar = sanitize_doppler_radar(raw["doppler_radar"])

    if "air_mouse" in raw:
        cfg.air_mouse = sanitize_air_mouse(raw["air_mouse"])

    # Ensure firmware_path stays valid if an old path was moved during packaging/upgrade.
    if not cfg.firmware_path or not Path(cfg.firmware_path).exists():
        cfg.firmware_path = str(get_default_firmware_path())

    merged_map = {k: list(v) for k, v in DEFAULT_BUTTON_MAPPINGS.items()}
    user_map = raw.get("button_mappings")
    if isinstance(user_map, dict):
        for k, v in user_map.items():
            if isinstance(v, list):
                merged_map[str(k)] = [str(item) for item in v]
    cfg.button_mappings = merged_map
    return cfg


def save_config(cfg: MisayConfig, path: Optional[Path] = None) -> None:
    target = path if path is not None else get_config_path()
    with _CONFIG_LOCK:
        target.parent.mkdir(parents=True, exist_ok=True)
        tmp_path = target.with_name(f".{target.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        payload = json.dumps(asdict(cfg), ensure_ascii=False, indent=2)
        try:
            tmp_path.write_text(payload + "\n", encoding="utf-8")
            os.replace(tmp_path, target)
        except Exception:
            tmp_path.unlink(missing_ok=True)
            raise
