# Misay — 小米电视 4S 蓝牙遥控器无线麦 & 快捷键桥（Windows）

把闲置的**小米电视 4S 蓝牙语音遥控器（Realtek Bee `2717:32B8`）**变成类似 **SayAll** 的 Windows 无线语音输入麦克风 + 可自定义 12 键快捷键遥控器——**无需购买新麦克风**，双击安装包即可按向导完成配置。

> **为什么需要 Misay？**  
> 这款遥控器走的是私有 Realtek HID-mSBC 协议（`0x1812` Report 4 开关麦 + Report 6/7/8 60B mSBC 帧），不支持 Google ATVV，且 Windows 系统蓝牙驱动内核（`BthLEEnum`）硬性封锁了 `0x1812` 的语音特征值。Misay 通过专用 WinUSB 蓝牙棒直接走 USB-HCI（Google Bumble）实时解码 16kHz mSBC 音频，送入内置的 VB-CABLE 虚拟麦克风，并配合语音输入法快捷键实现即按即说。

---

## 核心特性

- **3 种收音模式，随时切换无需重连**：
  - **长按说话模式**（默认省电）：按住语音键开麦输入，松手立即停流。
  - **点按开关模式**（免长按）：点一下持续收音说话，再点一下立即停止（针对小米 4S 固件在持续收音时直接发 `rid=5:00` 做了专门状态机适配）。
  - **常开麦克风模式**（一直可用）：连上遥控器即持续收音至 `CABLE Input`，不按任何键也能直接说话。
- **开箱即用的语音输入预设**（含自定义快捷键录制）：
  - `Windows 语音输入 (Win+H)`、`微信输入法 (Ctrl+Win)`、`豆包输入法 (Right Alt)`、`Typeless (Right Alt)`、`纯虚拟麦克风`。
  - 实时 VU 电平条、麦克风增益调节、松手尾音缓冲防吞尾字。
- **可视化 12 键按键映射页面**：
  - 左侧实体遥控器图示实时高亮按下的键，右侧支持常用动作下拉与**实时键盘录制快捷键**（录制期间自动暂停桌面按键注入防冲突）；内置多窗口切换动作（**智能连按 `Alt+Tab`**、常驻窗口列表 `Ctrl+Alt+Tab`、任务视图 `Win+Tab`）。
  - 默认映射：方向键、确认 `Enter`、返回 `Esc`、主页 `播放/暂停`、菜单 `右键菜单`、音量 `±`（电源键默认禁用防误触）。
- **独立安装包 + 3 步引导向导**：
  - 安装包内置 Python 运行时、`VB-CABLE` 离线驱动包、Realtek 固件与全套依赖；无弹窗后台常驻系统托盘，支持开机自启。
  - 接管驱动严格屏蔽 Wi-Fi 与有线网卡，自动保护 Windows 默认外放音箱不被 VB-CABLE 劫持，随时可一键恢复原厂蓝牙驱动。
- **多蓝牙棒与冷启动固件恢复**：
  - 内置 `RTL8851BU`（`RTBTCore` v2）冷启动固件加载器，并支持通过 `bumble.drivers.rtk` + 自动从 Windows DriverStore 缓存固件来兼容 `RTL8761BU`（TP-Link UB500 / ASUS BT500 等）主流 Realtek 蓝牙棒。

---

## 硬件准备（USB 蓝牙棒推荐）

完整评测与避坑指南见：[docs/DONGLE_COMPATIBILITY.md](docs/DONGLE_COMPATIBILITY.md)

| 等级 | 推荐芯片 / 常见型号 | 参考价 | 备注 |
| --- | --- | --- | --- |
| **T1 实测推荐** | Realtek `RTL8851BU`（绿联 Wi-Fi 6 + 蓝牙 5.4 二合一 `0BDA:B851`） | ¥25–49 | 实机验证 133.34 fps / 0 丢帧，不干扰 Wi-Fi |
| **T1 社区推荐** | Realtek `RTL8761BU/BW`（TP-Link UB500、ASUS BT500、绿联 CM390 等） | ¥15–39 | 性价比高，开源生态最成熟 |
| **T2 可临时体验** | 电脑内置蓝牙（Intel AX200/210 / Realtek） | ¥0 | 会独占系统蓝牙，导致原有蓝牙耳机/鼠标断开 |
| **避坑** | 杂牌 CSR 4.0（`0A12:0001`）、部分 `ATS2851`/`BR8041` 低价免驱棒 | — | 兼容性差，易超时或无法配对 |

> 即使你的电脑**自带蓝牙**，只要平时还连着蓝牙耳机/鼠标，也强烈建议额外花十几块钱插一个独立的 Realtek USB 蓝牙棒给遥控器独占。

---

## 快速上手（4 步）

1. **安装软件**：运行打包好的 `Misay-Setup-0.4.2.exe`（需要管理员权限用于配置虚拟麦与 WinUSB 驱动），安装完成后会自动打开控制面板。
2. **第 1 步 — 安装 VB-CABLE**：在「安装向导 & 设备维护」中点击 **一键安装内置 VB-CABLE**（程序会自动保护你的默认外放音箱，并把 `CABLE Output` 设为默认麦克风）。
3. **第 2 步 — 接管蓝牙棒**：选择独立 USB 蓝牙棒（如 `Bluetooth Radio · Realtek RTL8851BU`），点击 **接管此蓝牙棒**（不影响 Wi-Fi 与有线网卡）。
4. **第 3 步 — 配对遥控器**：同时按住小米 4S 遥控器的 **「主页键 + 菜单键」** 进入配对模式，控制面板变为绿色「已连接」后即可切换收音模式和语音输入预设开始使用！

> 使用完毕或想把蓝牙棒还给系统用：打开控制面板 → **安装向导 & 设备维护 → 恢复原厂蓝牙驱动** 即可一键复原。

---

## 让你的 AI 帮你适配自己的设备（无需会写代码）

每个人的电脑蓝牙棒、内置蓝牙芯片、遥控器型号甚至操作系统都不一样。Misay 内置了**热插拔插件机制**和**一键脱敏诊断报告**：

1. 打开 Misay 控制面板 → **安装向导 & 设备维护 → 插件扩展 & AI 适配助手**，点击 **「一键复制 AI 硬件诊断报告」**（会自动隐藏 Windows 用户名，并附带远端 GitHub 仓库直链与离线插件接口速查）。
2. 把诊断报告直接粘贴给你的 AI（Claude Code / Cursor / Codex / Antigravity 或任意网页 AI），再配上以下任意提示词——**无需在本地下载源码仓库**。
3. 把 AI 生成的 `.py` 插件放进 **`%LOCALAPPDATA%\Misay\plugins\firmware\`**（蓝牙棒插件）或 **`remotes\`**（遥控器插件），重启 `Misay.exe` 即刻生效——**不用装 Python，也不用重新打包 exe**！

<details>
<summary><b>提示词模板 1：我换了另一款蓝牙棒 / 用电脑自带蓝牙连不上或冷启动失效</b></summary>

```text
我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），再根据下面的硬件诊断报告，帮我写一个放到 %LOCALAPPDATA%\Misay\plugins\firmware\ 的单文件 FirmwareProvider 插件，让我的蓝牙适配器能够正常初始化和冷启动恢复，无需重新打包 Misay.exe。

（在这里粘贴诊断报告）
```
</details>

<details>
<summary><b>提示词模板 2：我手里是另一代小米/电视蓝牙语音遥控器（不是 4S）</b></summary>

```text
我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），我想接入另一款蓝牙语音遥控器。请告诉我如何先抓取它的 GATT/Report 描述，再帮我生成一个放到 %LOCALAPPDATA%\Misay\plugins\remotes\ 的单文件 RemoteProfile 插件（含按键映射与语音开关逻辑）。

（在这里粘贴诊断报告）
```
</details>

<details>
<summary><b>提示词模板 3：我想把 Misay 移植到 macOS 或 Linux</b></summary>

```text
请先读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 和 docs/AI_ADAPTATION_GUIDE.md（特别是第 3 节跨平台替换表），帮我在 macOS（BlackHole）/ Linux（PipeWire）上复用 Misay 的核心 mSBC 解码与 ToggleKeyMachine 状态机，给出最小可运行方案。
```
</details>

---

## 常见问题

- **Q：支持哪些输入法？**  
  任意能从 Windows 默认麦克风（`CABLE Output`）收音的软件都可以，内置了 `Win+H`、微信输入法、豆包、Typeless 预设，也支持自定义快捷键或「纯虚拟麦克风」模式。
- **Q：为什么不用一直按着语音键？**  
  实测这支小米 4S 遥控器支持由主机通过 `Report 4 = 1` 独立开麦持续传流（143 ms 起流，0 丢帧），所以在控制面板中提供了「点按开关」和「常开麦克风」两个免长按选项。
- **Q：配置文件和日志保存在哪？**  
  `%LOCALAPPDATA%\Misay\`（包含 `config.json`、`bonds.json`、`misay.log`），可在控制面板第 3 页点击「打开数据目录」一键直达。
- **Q：是否影响电脑正常外放声音？**  
  不会。安装 VB-CABLE 后若 Windows 自动把默认播放切到 `CABLE Input`，Misay 会立刻恢复你原来的扬声器。

---

## 目录结构

```text
misay/              主程序（蓝牙桥、mSBC 解码、按键注入、WinUSB/VB-CABLE 管理、本地 Web UI）
misay/plugins/      热插拔插件系统（firmware/ 固件插件 + remotes/ 遥控器协议插件 + 模板）
packaging/          图标生成、PyInstaller spec、Inno Setup 7 安装脚本与一键构建脚本
tests/              离线单元测试（固件解析、1306 帧真实 mSBC 解码、状态机、插件加载、HTTP API）
tools/              独立辅助工具（VB-CABLE 安装、WinUSB 接管/回滚、抓包调试脚本）
docs/               USB 蓝牙棒兼容性指南 & AI 适配插件开发指南
AGENTS.md           给 AI Coding Agent 阅读的项目架构与避坑规范
```

## 从源码运行与打包

环境要求：Windows 10/11 x64 + Python 3.13

```powershell
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt
# 运行单元测试
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
# 直接启动控制面板与托盘
.\.venv\Scripts\python.exe -m misay --tray
# 打包独立 exe 与 Misay-Setup-0.4.2.exe（会自动准备图标、PyInstaller 与 Inno Setup 7）
.\.venv\Scripts\python.exe packaging\build_windows.py
```

## 开源协议与第三方说明

- 本仓库代码采用 [MIT License](LICENSE) 开源。
- **VB-CABLE** 版权归 VB-Audio Software 所有，**Realtek 蓝牙固件** 版权归 Realtek Semiconductor Corp. 所有；本 Git 仓库不包含任何第三方闭源驱动或固件二进制文件（已通过 `.gitignore` 排除）。构建脚本仅在本地打包时从官方渠道或本机 Windows DriverStore 临时暂存资源。
- 依赖开源项目：[Google Bumble](https://github.com/google/bumble)、[PyAV](https://github.com/PyAV-Org/PyAV)、[python-sounddevice](https://github.com/spatialaudio/python-sounddevice)、[pystray](https://github.com/moses-palmer/pystray)、[Pillow](https://github.com/python-pillow/Pillow)。
