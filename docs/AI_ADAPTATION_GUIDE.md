# AI 适配与插件开发指南

> 远端 GitHub 仓库：<https://github.com/qiupo/misay>（分支 `main`）  
> 只安装了 Windows 版 `Misay-Setup.exe` 的用户本地没有源码仓库，AI 助手可直接联网读取本指南、`AGENTS.md` 及模板文件（`misay/plugins/firmware/_template.py`、`misay/plugins/remotes/_template.py`），也可直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」编写插件。

如果你的电脑使用了**不同的 USB 蓝牙棒 / 内置蓝牙**，或者你手里是**另一款蓝牙语音遥控器**，不需要从头修改主程序或重新打包 `Misay.exe`——只要让你的 AI 读完本指南和 `AGENTS.md`，生成一个单文件 `.py` 插件放入 `%LOCALAPPDATA%\Misay\plugins\`，重启 Misay 即可生效！

---

## 内置适配参考

| Profile | 型号与语音 | 按键与供电 |
| --- | --- | --- |
| [`xiaomi_4s_hid_msbc.py`](../misay/plugins/remotes/xiaomi_4s_hid_msbc.py) | `2717:32B8` · HID-mSBC；按住、点按、常开和待机手势 | 12 键，11 个可映射；7 号电池 × 2 |
| [`xiaomi_2_atvv.py`](../misay/plugins/remotes/xiaomi_2_atvv.py) | `RC001` · ATVV IMA-ADPCM；仅按住 | 13 键，12 个可映射；7 号电池 × 2 |
| [`xiaomi_2_pro_atvv.py`](../misay/plugins/remotes/xiaomi_2_pro_atvv.py) | `RC003` / `ARN9` · ATVV IMA-ADPCM；仅按住。`ARN9` 用低半字节优先 | 13 键，12 个可映射；Type-C，`0x2BED` 充电 / 外接供电状态 |

Windows 的系统 WinUSB 直通可读取完整 13 键，不需额外内核驱动或关闭 Secure Boot。Mac 内置蓝牙可以直连 2 / 2 Pro 的 ATVV 语音，但如果 HID 不可用，完整映射需改用独立 USB 蓝牙棒；4S 的私有 HID 语音始终走 USB-HCI。

## 0. 先采集本机硬件诊断报告

- 图形界面：打开 **Misay 控制面板 → 连接向导 → 插件扩展 & AI 适配助手 → 一键复制 AI 硬件诊断报告**。
- 命令行：
  ```powershell
  "C:\Program Files\Misay\Misay.exe" --diagnose-out report.md
  ```
报告会自动把 `C:\Users\<你的用户名>` 脱敏成 `C:\Users\<USER>`，可放心粘贴给 AI。

---

## 1. 适配新的蓝牙棒 / 内置蓝牙（`FirmwareProvider` 插件）

**适用场景**：
- 接管 WinUSB 后彻底断电冷启动掉固件（如非 `RTL8851BU` 的 Realtek / Intel / Broadcom / MediaTek 芯片）；
- 某些冷门蓝牙棒在 `HCI_Reset` 后需要发送厂商私有初始化命令。

**操作方式**：
1. 参考模板 `misay/plugins/firmware/_template.py`。
2. 在 `%LOCALAPPDATA%\Misay\plugins\firmware\<你的芯片名>.py` 新建插件（**文件名不要以 `_` 开头**），继承 `FirmwareProvider`：
   - 设置 `priority = 50`（小于内置 `100..140` 即可优先匹配）。
   - 在 `matches(self, info: ControllerVersionInfo) -> bool` 里根据诊断报告 / 日志中的 `company_identifier` 和 `lmp_subversion` 精准匹配。
   - 在 `async def ensure_loaded(self, host, info, ctx) -> str` 中使用 `host.send_command(hci.HCI_Command(parameters=..., op_code=...))` 下发固件或初始化命令，完成后返回 `"uploaded"`（若已是暖固件则返回 `"already_loaded"`）。
3. 重启 `Misay.exe`，打开控制面板「**连接向导** → 插件扩展 & AI 适配助手」确认插件已出现在列表且无加载错误。

> **提示**：对于 Realtek 系列（如 `RTL8761BU`、`RTL8821C`、`RTL8852B`），Misay 在接管 WinUSB 前已自动把 DriverStore 中的 `rtl*.dat` 缓存到 `%LOCALAPPDATA%\Misay\firmware\rtk\`，插件里可直接通过 `ctx.cache_dir` 读取。

---

## 2. 适配新的蓝牙语音遥控器（`RemoteProfile` 插件）

**适用场景**：
- 小米其他代蓝牙遥控器（例如走 Google **ATVV `AB5E0001`** 服务 + IMA-ADPCM 编码的新款遥控器）；
- 海信、创维、索尼、华为等其他闲置电视蓝牙语音遥控器。

**推荐步骤**：
1. 先用探针脚本抓出新遥控器的 GATT 服务与特征值（优先使用只读全量探针 `tools/probe_gatt_full.py`；小米 4S 已探明结果可参考 [docs/XIAOMI_4S_GATT_MAP.md](XIAOMI_4S_GATT_MAP.md)，**严禁**向未知厂商私有/OTA 句柄盲写）：
   ```powershell
   C:\misay\.venv\Scripts\python.exe tools\probe_gatt_full.py --moniker usb:<vid>:<pid> --target <MAC> --bond %LOCALAPPDATA%\Misay\bonds.json
   ```
   如需同时抓取按键与语音上报，也可配合：
   ```powershell
   C:\misay\.venv\Scripts\python.exe tools\win_ble_direct_voice.py pair-and-capture usb:<vid>:<pid> 45
   ```
   记录广播名称、服务 UUID（`0x1812` 或 `AB5E0001`）、麦克风开关特征值与音频帧格式。
2. 参考模板 `misay/plugins/remotes/_template.py`，在 `%LOCALAPPDATA%\Misay\plugins\remotes\<你的遥控器>.py` 新建插件并继承 `RemoteProfile`：
   - 设置 `priority = 50`、`name_keywords`、`hid_service_uuid`、`mic_enable_report_id`。
   - 实现 `get_mic_enable_payload(enable)`、`parse_voice_control(rid, raw)`、`extract_audio_frame(rid, raw, pending_20b)`、`parse_non_voice_keys(rid, rtype, raw)`。
   - ATVV 设备优先复用 `misay/atvv_protocol.py`，并按观察到的 DIS、广播与报告描述声明能力、按键和配对提示；mSBC 设备可参考 4S。若遇到不支持的编码（如 Opus），再考虑扩展解码路径。
3. 重启 `Misay.exe`，配对并查看 `%LOCALAPPDATA%\Misay\misay.log` 中的 `VOICE_CTRL` / `KEY_DOWN` 确认键码与音频流。

---

## 3. 移植到 macOS 或 Linux

Misay 的核心协议解析、mSBC 解码（PyAV）、ATVV IMA-ADPCM 解码、`ToggleKeyMachine` 状态机和 Web UI 都是跨平台的。移植时只需替换 Windows 专属层：

| 模块 | Windows（当前） | macOS（已实现） | Linux 建议替换 |
| --- | --- | --- | --- |
| USB 蓝牙接管 | `winusb_manager.py` (WinUSB + Bumble) | `libusb` + Bumble（免驱直通）及 `mac_ble_corebluetooth.py`（`CoreBluetooth` / `bleak`） | `btusb` 解绑 + Bumble 或 BlueZ `uhid` / GATT |
| 虚拟麦克风 | `vbcable_manager.py` (`VB-CABLE`) | `vbcable_manager.py` (`BlackHole 2ch` .pkg + CoreAudio 外放保护) | PipeWire / PulseAudio Null Sink + Remap Source |
| 默认音频切换 | `audio_policy.py` (COM `IPolicyConfig`) | `audio_policy.py` (`CoreAudio.framework` ctypes) | `pactl set-default-source` |
| 按键注入 | `input_injector.py` (Win32 `SendInput`) | `input_injector.py` (`CGEventPost` + `NSEvent` 媒体键, Accessibility 权限) | `uinput` / `ydotool` / `xdotool` |
| 托盘/自启 | `tray_app.py` + `win_task_scheduler.py` (COM `Schedule.Service`) | `pystray` (`LSUIElement`) + `mac_platform.py` (`LaunchAgent`) | `pystray` + systemd user service |
| 窗口自动聚焦 | `window_focus.py` (UIA COM) | `window_focus.py` (`ApplicationServices` AXUIElement) | AT-SPI2 / X11 / Wayland |
| 声学手势 | `acoustic_gestures.py` (纯 NumPy 频谱检测) | 跨平台直接复用（4S 待机或电脑麦试玩） | 跨平台直接复用 |
| 三层语义虚空鼠 | `air_mouse.py` + `air_mouse_overlay.py` (UIA + 分层透明窗) | `air_mouse.py` (`AXUIElement` + `CGEvent`) | AT-SPI2 / `uinput` + 透明悬浮层 |

---

## 4. 插件安全与调试

- 用户插件若存在语法错误或运行异常，`misay/plugins/loader.py` 会自动捕获并隔离错误，不会导致 `Misay.exe` 崩溃，错误详情会直接显示在控制面板「插件扩展 & AI 适配助手」和诊断报告中。
- 欢迎把验证通过的插件发 PR 合入 `misay/plugins/firmware/` 或 `misay/plugins/remotes/`，惠及更多相同设备的用户！
