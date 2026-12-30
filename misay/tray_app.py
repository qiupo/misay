"""Lock-free Windows system tray UI for misay (pystray + Pillow).

Design guarantees:
- Zero subprocess calls inside any tray menu callback or checked= getter.
- Zero synchronous icon.update_menu() inside pystray menu click handlers.
- Left-click / default action opens the Misay Control Panel web app window.
"""

from __future__ import annotations

import logging
import sys
import threading
from typing import TYPE_CHECKING, Callable, Optional

from PIL import Image

if TYPE_CHECKING:
    import pystray
else:
    try:
        import pystray  # type: ignore[import-not-found]
    except ImportError:
        pystray = None  # type: ignore[assignment]

from misay.audio_bridge import VirtualMicBridge
from misay.ble_remote import BleRemoteBridge, RemoteState
from misay.config import MIC_MODES, MisayConfig, get_platform_voice_presets, save_config


from misay.icon_assets import draw_tray_icon


def _make_tray_icon(status: str) -> Image.Image:
    return draw_tray_icon(status, size=64)


_STATUS_LABELS = {
    "starting": "正在启动蓝牙桥接",
    "unconfigured": "待完成安装向导",
    "scanning": "等待遥控器唤醒",
    "connecting": "正在连接遥控器",
    "connected": "已连接",
    "recording": "正在语音输入",
    "always_on": "麦克风常开收音中",
    "paused": "已暂停（维护中）",
    "error": "蓝牙适配器异常",
}


class MisayTrayApp:
    def __init__(
        self,
        config: MisayConfig,
        audio_bridge: Optional[VirtualMicBridge],
        ble_bridge: BleRemoteBridge,
        open_panel: Callable[[], None],
        get_autostart: Callable[[], bool],
        set_autostart: Callable[[bool], bool],
        on_config_changed: Optional[Callable[[], None]] = None,
        air_mouse=None,
        logger: Optional[logging.Logger] = None,
    ) -> None:
        if pystray is None:
            raise RuntimeError("pystray is required for tray mode")
        self.config = config
        self.audio_bridge = audio_bridge
        self.ble_bridge = ble_bridge
        self._open_panel = open_panel
        self._get_autostart = get_autostart
        self._set_autostart = set_autostart
        self._on_config_changed = on_config_changed
        self.air_mouse = air_mouse
        self.logger = logger or logging.getLogger("misay.tray")

        self._icons = {
            s: _make_tray_icon(s)
            for s in ("starting", "unconfigured", "scanning", "connecting", "connected", "recording", "always_on", "paused", "error")
        }
        self._last_status = "starting"
        self._last_battery: Optional[int] = None
        self._last_model: str = ""
        self._last_power_state: str = "unknown"
        self._menu_timer: Optional[threading.Timer] = None
        self._menu_lock = threading.Lock()

        self.icon = pystray.Icon(
            "misay",
            self._icons["starting"],
            "Misay 小米遥控器语音桥",
            menu=self._build_menu(),
        )

    def set_audio_bridge(self, bridge: Optional[VirtualMicBridge]) -> None:
        self.audio_bridge = bridge

    def _status_text(self, _item=None) -> str:
        st = self.ble_bridge.state
        label = _STATUS_LABELS.get(st.status, st.status)
        model_label = getattr(st, "remote_model_label", "") or ""
        power_state = getattr(st, "power_state", "unknown") or "unknown"
        head = f"{label} · {model_label}" if (model_label and st.status in ("connected", "recording", "always_on")) else label
        parts = []
        if st.battery_pct is not None and st.status in ("connected", "recording", "always_on"):
            bat_str = f"电量 {st.battery_pct}%"
            if power_state == "charging":
                bat_str += " · 充电中"
            elif power_state == "external_power":
                bat_str += " · 外接供电"
            parts.append(bat_str)
        elif power_state == "charging" and st.status in ("connected", "recording", "always_on"):
            parts.append("充电中")
        if parts:
            return f"状态：{head}（{'，'.join(parts)}）"
        return f"状态：{head}"

    def _schedule_menu_refresh(self, delay: float = 0.25) -> None:
        """Debounced async menu refresh strictly outside pystray click handlers."""
        with self._menu_lock:
            if self._menu_timer is not None:
                self._menu_timer.cancel()

            def _do_refresh():
                try:
                    self.icon.update_menu()
                except Exception:
                    pass

            self._menu_timer = threading.Timer(delay, _do_refresh)
            self._menu_timer.daemon = True
            self._menu_timer.start()

    def _handle_open_panel(self, _icon, _item) -> None:
        threading.Thread(target=self._open_panel, name="misay-open-panel", daemon=True).start()

    def _select_mic_mode(self, mode_key: str):
        def _handler(_icon, _item):
            self.config.mic_mode = mode_key
            self.ble_bridge.apply_mic_mode()

            def _apply():
                try:
                    save_config(self.config)
                    self.logger.info("Switched mic mode -> %s", mode_key)
                    if self._on_config_changed:
                        self._on_config_changed()
                except Exception as exc:
                    self.logger.warning("Failed saving mic mode: %r", exc)
                self._schedule_menu_refresh(0.15)

            threading.Thread(target=_apply, name="misay-mic-mode", daemon=True).start()

        return _handler

    def _select_preset(self, preset_key: str):
        def _handler(_icon, _item):
            # Update in-memory immediately; persist & notify asynchronously (zero menu deadlock).
            self.config.voice_preset = preset_key

            def _apply():
                try:
                    save_config(self.config)
                    self.logger.info("Switched voice preset -> %s", preset_key)
                    if self._on_config_changed:
                        self._on_config_changed()
                except Exception as exc:
                    self.logger.warning("Failed saving preset: %r", exc)
                self._schedule_menu_refresh(0.15)

            threading.Thread(target=_apply, name="misay-preset", daemon=True).start()

        return _handler

    def _toggle_key_mapping(self, _icon, _item) -> None:
        self.config.enable_key_mapping = not self.config.enable_key_mapping

        def _apply():
            try:
                if not self.config.enable_key_mapping and hasattr(self.ble_bridge, "input_injector"):
                    self.ble_bridge.input_injector.release_all_held()
                save_config(self.config)
                self.logger.info("Toggled enable_key_mapping -> %s", self.config.enable_key_mapping)
                if self._on_config_changed:
                    self._on_config_changed()
            except Exception as exc:
                self.logger.warning("Failed saving key_mapping toggle: %r", exc)
            self._schedule_menu_refresh(0.15)

        threading.Thread(target=_apply, name="misay-keymap-toggle", daemon=True).start()

    def _test_mic(self, _icon, _item) -> None:
        def _run():
            if self.audio_bridge is not None and self.audio_bridge.is_open:
                self.audio_bridge.play_test_tone(duration_s=1.0, freq_hz=440.0)
            else:
                self._open_panel()

        threading.Thread(target=_run, name="misay-test-tone", daemon=True).start()

    def _reconnect(self, _icon, _item) -> None:
        self.logger.info("Tray reconnect requested")
        try:
            self.ble_bridge.request_reconnect(reset_transport=True)
        except TypeError:
            self.ble_bridge.request_reconnect()

    def _toggle_autostart(self, _icon, _item) -> None:
        target = not bool(self._get_autostart())

        def _run():
            try:
                self._set_autostart(target)
                if self._on_config_changed:
                    self._on_config_changed()
            except Exception as exc:
                self.logger.warning("Autostart toggle failed: %r", exc)
            self._schedule_menu_refresh(0.15)

        threading.Thread(target=_run, name="misay-autostart", daemon=True).start()

    def _toggle_air_mouse(self, _icon, _item) -> None:
        am = self.air_mouse
        if am is None:
            return

        def _apply():
            try:
                am.handle_action("toggle")
            except Exception as exc:
                self.logger.warning("Air-mouse tray toggle failed: %r", exc)
            self._schedule_menu_refresh(0.15)

        threading.Thread(target=_apply, name="misay-airmouse-toggle", daemon=True).start()

    def _quit(self, _icon, _item) -> None:
        self.logger.info("Tray quit requested")
        self.ble_bridge.request_stop()
        self.icon.stop()

    def _build_menu(self) -> pystray.Menu:
        def _mode_label(key: str, meta: dict) -> str:
            lbl = meta.get("label", key)
            st = self.ble_bridge.state
            caps = getattr(st, "capabilities", {}) or {}
            if key == "toggle" and caps.get("supports_toggle_mic") is False:
                return f"{lbl}（仅 4S 支持）"
            if key == "always_on" and caps.get("supports_always_on_mic") is False:
                return f"{lbl}（仅 4S 支持）"
            return lbl

        mode_items = [
            pystray.MenuItem(
                (lambda k, m: lambda _item: _mode_label(k, m))(key, meta),
                self._select_mic_mode(key),
                checked=(lambda k: lambda _item: self.config.mic_mode == k)(key),
                radio=True,
            )
            for key, meta in MIC_MODES.items()
        ]
        preset_items = [
            pystray.MenuItem(
                meta.get("short_label", meta["label"]),
                self._select_preset(key),
                checked=(lambda k: lambda _item: self.config.voice_preset == k)(key),
                radio=True,
            )
            for key, meta in get_platform_voice_presets().items()
        ]
        return pystray.Menu(
            pystray.MenuItem("打开 Misay 控制面板", self._handle_open_panel, default=True),
            pystray.MenuItem(self._status_text, None, enabled=False),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("麦克风模式", pystray.Menu(*mode_items)),
            pystray.MenuItem("语音输入预设", pystray.Menu(*preset_items)),
            pystray.MenuItem(
                "启用遥控器其他按键映射",
                self._toggle_key_mapping,
                checked=lambda _item: self.config.enable_key_mapping,
            ),
            pystray.MenuItem(
                "语义虚空鼠模式",
                self._toggle_air_mouse,
                checked=lambda _item: bool(self.air_mouse is not None and self.air_mouse.active),
                enabled=(lambda _item: self.air_mouse is not None),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("测试虚拟麦克风 (1秒提示音)", self._test_mic),
            pystray.MenuItem("重新连接遥控器", self._reconnect),
            pystray.MenuItem(
                "开机自动启动",
                self._toggle_autostart,
                checked=lambda _item: bool(self._get_autostart()),
            ),
            pystray.Menu.SEPARATOR,
            pystray.MenuItem("退出", self._quit),
        )

    def on_state_change(self, state: RemoteState) -> None:
        cur_model = getattr(state, "remote_model", "") or ""
        cur_ps = getattr(state, "power_state", "unknown") or "unknown"
        if (
            state.status == self._last_status
            and state.battery_pct == self._last_battery
            and cur_model == self._last_model
            and cur_ps == self._last_power_state
        ):
            return
        status_changed = state.status != self._last_status
        self._last_status = state.status
        self._last_battery = state.battery_pct
        self._last_model = cur_model
        self._last_power_state = cur_ps

        if status_changed:
            self.icon.icon = self._icons.get(state.status, self._icons["scanning"])
        model_label = getattr(state, "remote_model_label", "") or ""
        model_part = f" · {model_label}" if (model_label and state.status in ("connected", "recording", "always_on")) else ""
        bat = ""
        if state.battery_pct is not None:
            ps_tag = " ⚡" if cur_ps == "charging" else ""
            bat = f" ({state.battery_pct}%{ps_tag})"
        self.icon.title = f"Misay — {_STATUS_LABELS.get(state.status, state.status)}{model_part}{bat}"
        self._schedule_menu_refresh(0.3)

    def run(self, ble_thread: threading.Thread, on_ready: Optional[Callable[[], None]] = None) -> None:
        if sys.platform == "darwin":
            try:
                import AppKit  # type: ignore[import-not-found]

                AppKit.NSApplication.sharedApplication().setActivationPolicy_(1)
            except Exception as exc:
                self.logger.debug("macOS accessory activation policy skipped: %r", exc)
        ble_thread.start()

        def _setup(icon):
            icon.visible = True
            if on_ready is not None:
                threading.Thread(target=on_ready, name="misay-on-ready", daemon=True).start()

        try:
            self.icon.run(setup=_setup)
        finally:
            with self._menu_lock:
                if self._menu_timer is not None:
                    self._menu_timer.cancel()
            self.ble_bridge.request_stop()
            ble_thread.join(timeout=5.0)
