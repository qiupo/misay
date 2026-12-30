<div align="center">

<p>
  <img src="docs/logo.svg" width="96" height="96" alt="Misay Logo">
</p>

# Misay

把小米电视 4S、小米蓝牙遥控器 2（`RC001`）或 2 Pro（`RC003`）接入 Windows / macOS，用作无线麦克风和快捷键控制器。

<p>
  <a href="https://qiupo.github.io/misay/"><img src="https://img.shields.io/badge/Homepage-qiupo.github.io%2Fmisay-FF6A13?style=flat-square" alt="项目首页"></a>
  <a href="https://github.com/qiupo/misay/releases"><img src="https://img.shields.io/badge/Release-v1.2.0-1e293b?style=flat-square" alt="版本 v1.2.0"></a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%2F11%20x64%20%7C%20macOS-0078D4?style=flat-square&logo=windows&logoColor=white" alt="Windows 10/11 x64 / macOS">
  <img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.13+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-15803d?style=flat-square" alt="MIT License"></a>
</p>

<p>
  <a href="https://qiupo.github.io/misay/">项目首页</a> ·
  <a href="#功能列表">功能列表</a> ·
  <a href="#工作原理">工作原理</a> ·
  <a href="#蓝牙棒兼容性">蓝牙棒兼容性</a> ·
  <a href="#快速上手">快速上手</a> ·
  <a href="#ai-辅助插件适配">AI 适配</a> ·
  <a href="#常见问题">常见问题</a>
</p>

</div>

---

## 支持型号

| 遥控器 | 状态 | 语音协议与能力 | 按键 | 供电 |
| --- | --- | --- | --- | --- |
| 小米电视 4S（`2717:32B8`） | **实机验证** | HID-mSBC（`0x1812`）；按住、点按、常开、待机手势 | 12 键，11 个可映射 | 7 号电池 × 2 |
| 小米蓝牙遥控器 2（`RC001`） | **协议预适配（待真机验证）** | ATVV · 16 kHz IMA-ADPCM；按住说话 | 13 键，12 个可映射 | 7 号电池 × 2 |
| 小米蓝牙遥控器 2 Pro（`RC003` / `ARN9`） | **协议预适配（待真机验证）** | ATVV · 16 kHz IMA-ADPCM；兼容 `ARN9` 的低半字节优先编码；按住说话 | 13 键，12 个可映射 | Type-C 充电，`0x2BED` 提供充电 / 外接供电状态 |

- **为什么 2 / 2 Pro 仅开放「按住说话」**：这不是 Misay 缩水或适配缺失，而是遥控器固件协议本身的差异。小米 4S 的私有协议提供了可由电脑主动控制的 `Report 4` 麦克风总开关，松手后仍可保持收音；而 2 / 2 Pro 采用 Google **ATVV（`0x03` Hold-to-Talk）** 协议，没有 `Report 4`，固件在松开实体语音键时会立即发送 `AUDIO_STOP` 停麦断流（Misay 同时每 ~2.5 秒发送 `MIC_EXTEND` 保活，避免固件约 5.7 秒自动截断）。后续若真机实测确认某些固件版本允许主机在未按键时通过 `MIC_OPEN` 持续开麦，再考虑放开。
- **2 / 2 Pro 的优势与完整体验**：相比 4S 多出 1 枚可映射实体键（`TV / 直播键 kbd:0x35`，默认静音）；Windows 下通过系统 WinUSB 即可直通收音并读取全部 13 键，**无需额外内核驱动或关闭 Secure Boot**；macOS 下甚至可**免蓝牙棒**用内置蓝牙（CoreBluetooth）直连 ATVV 语音；2 Pro 额外支持通过 `0x2BED` 显示 Type-C 充电 / 外接供电状态；即使遥控器需按住说话，Misay 仍可为**点按型语音输入法预设**桥接按键行为。
- **Windows**：推荐独立 USB 蓝牙棒，通过系统 WinUSB 直通收音并读取全部实体按键；虚拟麦克风使用 VB-CABLE。
- **macOS**：2 / 2 Pro 可用内置蓝牙（CoreBluetooth）直连 ATVV 语音。如果需要完整 13 键映射，或使用 4S，选独立 USB 蓝牙棒（libusb 直通）。虚拟麦克风使用 BlackHole 2ch。
- 语音键固定用于说话。控制面板配对后自动识别型号；也可以在连接前选择布局和配置按键。由于 2 / 2 Pro 目前基于社区公开 ATVV 协议预适配、尚待实物回归，欢迎实机用户通过 [GitHub Issues](https://github.com/qiupo/misay/issues) 反馈结果或粘贴一键诊断报告。

---

## 功能列表

### 1. 无线语音麦克风与收音模式

4S 通过向 `Report 4` 写入开关指令，可在不按住物理语音键的情况下持续传流（实测 `143 ms` 起流、`133.34 fps`、`0` 丢帧）。支持以下 3 种收音模式，随时切换无需重连。2 / 2 Pro 仅支持按住说话，Misay 可为点按型语音输入法预设桥接按键行为：

| 模式 | 行为 | 说明 |
| --- | --- | --- |
| **长按说话**（默认） | 按住语音键收音，松手停止 | 耗电最低 |
| **点按开关** | 点一下持续收音，再点一下停止 | 内置 `ToggleKeyMachine` 状态机处理持续收音时 `rid=5:00` 的固件行为 |
| **常开麦克风** | 连接后持续向 `CABLE Input` 输入音频 | 无需按键即可直接说话，耗电相对更高 |

音频控制面板提供实时 VU 电平条、增益调节（`0.2x - 4.0x`）、尾音缓冲（防止吞掉尾字）以及 1 秒 440 Hz 测试音。

### 2. 语音输入法预设与自定义快捷键

- 内置 5 套预设：**Windows 语音输入（`Win+H`）**、**微信输入法（`Ctrl+Win`）**、**豆包输入法（`Right Alt`）**、**Typeless（`Right Alt`）**、**纯虚拟麦克风**。
- 支持自定义录制语音快捷键（按住触发或点按切换可选）。
- `SendInput` 同时填充 `wVk` 与 `wScan`（不启用 `KEYEVENTF_SCANCODE`），保留左右修饰键身份以兼容输入法 `WH_KEYBOARD_LL` 全局钩子。

### 3. 声学手势：敲击与吹气（4S 专属）

- 无需陀螺仪硬件：复用小米电视 4S 的 16 kHz MEMS 硅麦，通过纯 NumPy 频谱特征检测待机手势，支持 **轻敲两下**、**轻敲三下**、**轻敲四下**、**吹一口气**。
- 可将任意手势绑定至 **开关语义虚空鼠（`mouse:toggle`）**、**输入框聚焦/失焦（`focus:toggle`）**、**关闭/唤醒显示器**、**智能切窗**、**播放/暂停**、**静音** 等动作。
- 控制面板「**敲击与吹气**」页提供「敲击感应 / 吹气感应」双实时强度条与 **「用电脑麦克风试玩」**（90 秒自动关闭），2 / 2 Pro 用户也可借此体验完整手势效果。

### 4. 三层融合语义虚空鼠（v1.2.0）

经只读全量 GATT 探针验证（见 [docs/XIAOMI_4S_GATT_MAP.md](docs/XIAOMI_4S_GATT_MAP.md)），小米 4S 遥控器并无隐藏 IMU 或原生鼠标报告，因此 Misay 采用零硬件改动的软件三层融合方案，搭配透明点击穿透悬浮层：

| 图层 | 交互方式 | 适用场景 |
| --- | --- | --- |
| **语义磁吸**（默认） | 扫描当前窗口的按钮、链接、输入框和标签页（Windows UIA / macOS `AXUIElement`），按方向键直接瞬移至目标中心 | 浏览器、设置面板、办公软件 |
| **四象限二分** | 屏幕十字框按方向键逐次缩小一半，4～5 次即可命中 4K 屏任意像素，支持返回键撤销栈 | 游戏、画布、无障碍树盲区 |
| **惯性微调** | 短按精调像素，长按按加速度曲线平滑滑屏，配合 **OK 长按** 稳稳拖拽锁定 | 滑块、框选、精细定位 |

激活期间按 **主页键** 可随时循环切换图层；支持通过 **系统托盘菜单**、**「按键与聚焦 → 虚空鼠」** 子页签或将 `mouse:toggle` 绑定至按键 / 敲壳手势一键开关。

### 5. 可视化按键映射、智能切窗与自动聚焦

- 控制面板左侧实体遥控器图示实时高亮按下的键，右侧支持常用动作下拉与实时键盘录制（录制期间自动暂停桌面按键注入）。
- 支持一键恢复默认映射或单独禁用按键（电源键默认禁用）。
- **按动作自适应长按行为**：方向键、翻页、退格、音量、撤销与窗口切换（`Alt+Tab` / `Ctrl+Tab`）支持长按连发；确认、返回、静音、播放暂停与关闭标签等单次触发防误触；空格长按保持按下状态（兼容视频长按倍速）。
- 内置 4 种窗口切换动作：
  - **智能连按 `Alt+Tab`**：首次按下保持 `LAlt` 并点按 `Tab`，继续连按或使用方向键可选取第 3、4、5 个窗口；按 **OK** 释放 `LAlt` 切入（不误发回车），按 **返回** 先发 `Esc` 再松 `LAlt`，停按 **1.4 秒** 自动释放。断连、语音触发或按其他键时也会强制释放 `LAlt`。
  - **常驻窗口列表 `Ctrl+Alt+Tab`**：Windows 原生常驻切换列表，方向键选择后按 OK 确认。
  - **任务视图 `Win+Tab`**：全屏查看所有窗口与虚拟桌面。
  - **单次 `Alt+Tab`**：单次切换回上一个窗口。
- **窗口切换后自动聚焦与按窗口规则**：支持切换窗口后自动激活并聚焦目标输入框（`auto_input`），抖音/B站/快手/小红书/YouTube/播放器等默认仅激活窗口保留上下键刷视频（`window_only`），用户可按进程名/标题自定义规则或绑定 `focus:toggle`/`focus:input`/`focus:blur` 一键切换评论输入与刷视频。

### 6. 独立原生窗口、连接向导、托盘与安全限制

- 独立桌面设置窗口（基于系统自带 Edge WebView2 / macOS `WKWebView` 的 `pywebview` 子进程，使用 Misay 专属应用与任务栏图标，若系统缺少 WebView2 则自动回退至 Edge `--app` 模式），侧栏分为 **语音控制**、**敲击与吹气**、**按键与聚焦**、**连接向导** 4 个分区。
- 后端仅监听 `127.0.0.1` + 随机 Token 鉴权，配合系统托盘常驻与开机自启；Windows 开机自启改用 **Task Scheduler COM API（`Schedule.Service`）**，不再调用 `schtasks.exe` 闪框并降低杀软误报。
- 3 步连接向导：一键从 VB-Audio 官方源下载并静默安装 `VB-CABLE`（macOS 为 `BlackHole 2ch`）、接管 WinUSB 蓝牙适配器、配对遥控器。
- **网络接口保护**：代码层硬性屏蔽 Wi-Fi（如 `MI_02`）与有线网卡，仅允许接管蓝牙接口。
- **默认外放保护**：安装 `VB-CABLE` 后立即校验并恢复原有的 Windows 默认播放设备，避免声音被路由至 `CABLE Input`。
- **静默运行与回滚**：所有子进程通过 `CREATE_NO_WINDOW` 启动避免闪黑框，控制面板随时支持一键「恢复原厂蓝牙驱动」。

### 7. 多蓝牙棒兼容、运行期固件引入与热插拔插件

- 安装包本身**不包含任何第三方闭源固件或驱动**，运行期按「本机缓存 → Windows DriverStore 自动提取 → `linux-firmware` 在线拉取 → 控制面板手动导入 `.dat/.bin`」多层获取 Realtek 固件。
- 内置 `Realtek RTL8851BU`（`RTBTCore` v2）冷启动固件加载器，配合 `bumble.drivers.rtk` 支持 `RTL8761BU/BW` 等蓝牙棒。
- 支持向 `%LOCALAPPDATA%\Misay\plugins\firmware\` 或 `remotes\` 放入单文件 `.py` 插件扩展其他芯片或遥控器，重启生效且无需重打包 `Misay.exe`；插件加载错误自动隔离不影响主程序运行。

---

## 工作原理

```mermaid
flowchart LR
    R["4S · HID-mSBC<br/>2 / 2 Pro · ATVV + HID"] --> D["USB 蓝牙棒<br/>WinUSB / libusb"]
    R -->|"仅 2 / 2 Pro 语音"| C["Mac 内置蓝牙<br/>CoreBluetooth"]
    C --> M
    D -->|"USB-HCI<br/>Google Bumble"| M["Misay 核心引擎<br/>mSBC / ADPCM 解码 + 16k→48k"]
    M -->|"音频流"| V["VB-CABLE / BlackHole<br/>虚拟麦克风"]
    M -->|"SendInput<br/>保留左右 VK 身份"| K["快捷键与多窗口切换<br/>智能连按 Alt+Tab"]
    V --> I["微信输入法 / 豆包 /<br/>Win+H / Typeless"]
    K --> I
```

---

## 蓝牙棒兼容性

完整型号列表与硬件 ID 查询步骤见：[docs/DONGLE_COMPATIBILITY.md](docs/DONGLE_COMPATIBILITY.md)。

| 等级 | 芯片方案 / 常见型号 | 参考价 | 说明 |
| --- | --- | --- | --- |
| **T1 实测** | Realtek **`RTL8851BU`**（绿联 Wi-Fi 6 + 蓝牙 5.4 二合一 `0BDA:B851`） | ¥25-49 | 实机验证 133.34 fps / 0 丢帧，接管蓝牙不影响同棒 Wi-Fi |
| **T1 推荐（迷你首选）** | Realtek **`RTL8761BU`**（**TP-Link UB500**，`2357:0604`，Nano 14.8×6.8×18.9 mm） | ¥28-45 | 体积小巧、批次最一致，Misay 内置白名单并自动拉取/缓存固件 |
| **T1 推荐（平价备选）** | Realtek **`RTL8761B / BU`**（**绿联 CM390 蓝牙 5.0 瑞昱版**、ASUS BT500 等） | ¥19-39 | 开源生态兼容性好；下单前确认芯片为瑞昱 Realtek，避免同型号换芯批次 |
| **T2 临时可用** | 电脑内置蓝牙（Intel AX200/210 等 USB 总线接口） | ¥0 | 会停用 Windows 系统蓝牙，原有蓝牙耳机/鼠标会断开 |
| **不推荐** | 杂牌 CSR 4.0（`0A12:0001`）、**绿联 CM591（5.3 炬力 `ATS2851`）** / **CM748（5.4）** 及非瑞昱免驱棒 | - | 在原始 USB-HCI 模式下易超时、掉线或配对不稳定 |

如果电脑平时需要用内置蓝牙连接其他外设，建议额外使用一个独立的 Realtek USB 蓝牙棒给 Misay 独占。

---

## 快速上手

1. 前往 [GitHub Releases](https://github.com/qiupo/misay/releases) 直接下载干净单文件安装程序 `Misay-Setup-<版本>.exe` 并安装（由 GitHub Actions `windows-latest` 自动构建，**不包含**第三方闭源固件或驱动）。也可以在本地按下方 [从源码运行与打包](#从源码运行与打包) 自行构建。
2. 在控制面板「**连接向导**」中依次完成：
   - **第 1 步**：点击 **一键下载并安装 VB-CABLE**（首次自动从 VB-Audio 官方源下载并静默安装，默认外放自动受保护，`CABLE Output` 设为默认麦克风）。
   - **第 2 步**：选择独立 USB 蓝牙棒，点击 **接管此蓝牙棒**（自动从本机 DriverStore 提取或从 `linux-firmware` 在线获取固件，不影响 Wi-Fi 与有线网卡；离线环境也可点击「手动导入固件」）。
   - **第 3 步**：4S 按住横排「主页键 + 菜单键」约 2 秒；2 / 2 Pro 按住左列这两键 3–5 秒，直到顶部指示灯闪烁。配对后自动识别型号与协议。
3. 需要还原蓝牙棒时，在控制面板点击 **恢复原厂蓝牙驱动**。

---

## AI 辅助插件适配

如果你使用其他型号的蓝牙棒或遥控器，不需要修改主程序或重新打包 `Misay.exe`：

1. 在控制面板「**连接向导** → 插件扩展 & AI 适配助手」点击 **「一键复制 AI 硬件诊断报告」**（自动将 Windows 用户名脱敏为 `C:\Users\<USER>`）。
2. 报告内已包含远端 GitHub 仓库与文档/模板直链，以及末尾第 7 节「离线兜底：插件接口速查」（无法访问 GitHub 时可直接参照）。搭配下方提示词发送给 AI。
3. 将生成的 `.py` 文件放入 `%LOCALAPPDATA%\Misay\plugins\firmware\` 或 `remotes\`（文件名不要以 `_` 开头），重启 `Misay.exe` 即可生效。

<details>
<summary><b>提示词模板 1：适配其他蓝牙棒 / 内置蓝牙冷启动</b></summary>

```text
我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），再根据下面的硬件诊断报告，帮我写一个放到 %LOCALAPPDATA%\Misay\plugins\firmware\ 的单文件 FirmwareProvider 插件，让我的蓝牙适配器能够正常初始化和冷启动恢复，无需重新打包 Misay.exe。

（在这里粘贴诊断报告）
```
</details>

<details>
<summary><b>提示词模板 2：适配其他蓝牙语音遥控器</b></summary>

```text
我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），我想接入另一款蓝牙语音遥控器。请告诉我如何先抓取它的 GATT/Report 描述，再帮我生成一个放到 %LOCALAPPDATA%\Misay\plugins\remotes\ 的单文件 RemoteProfile 插件（含按键映射与语音开关逻辑）。

（在这里粘贴诊断报告）
```
</details>

<details>
<summary><b>提示词模板 3：移植到 macOS 或 Linux</b></summary>

```text
请先读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 和 docs/AI_ADAPTATION_GUIDE.md（特别是第 3 节跨平台替换表），帮我在 macOS（BlackHole）/ Linux（PipeWire）上复用 Misay 的核心 mSBC 解码与 ToggleKeyMachine 状态机，给出最小可运行方案。
```
</details>

完整开发规范见：[docs/AI_ADAPTATION_GUIDE.md](docs/AI_ADAPTATION_GUIDE.md)。

---

## 常见问题

<details>
<summary><b>为什么小米遥控器 2 / 2 Pro 不支持「点按开关」「常开麦克风」和「待机敲击/吹气」？</b></summary>

这是两代遥控器的蓝牙语音协议与固件机制差异，不是 Misay 的 Bug 或支持不全。小米电视 4S 的私有 HID-mSBC 协议暴露了 `Report 4` 麦克风开关，电脑可以脱离实体按键主动保持开麦；而小米遥控器 2（`RC001`）/ 2 Pro（`RC003` / `ARN9`）改用 Google ATVV（`0x03` Hold-to-Talk）协议，没有 `Report 4`，固件会在松开语音键时立即发送 `AUDIO_STOP` 断流。Misay 仍会每 ~2.5 秒发送 `MIC_EXTEND` 防止长按约 5.7 秒自动截断，并支持为点按型语音输入法预设桥接按键行为。若后续真机实测确认部分固件版本允许主机未按键时用 `MIC_OPEN` 持续开麦，再评估开放相应模式。
</details>

<details>
<summary><b>GitHub Releases 里的 Misay-Setup.exe 包含第三方闭源驱动或固件吗？</b></summary>

不包含。`Misay-Setup-<版本>.exe` 由 GitHub Actions 自动构建并通过干净包校验（严禁任何 `.dat` 固件与 `VBCABLE*.zip` 进入安装包）。首次使用时，控制面板会在用户本机自动从 VB-Audio 官方源下载 `VB-CABLE`，并按「Windows DriverStore 自动提取 → `linux-firmware` 在线拉取 → 手动导入」获取 Realtek 蓝牙冷启动固件。
</details>

<details>
<summary><b>支持哪些语音输入软件？</b></summary>

支持所有可从 Windows 默认麦克风（`CABLE Output`）录音的软件。内置 `Win+H`、微信输入法、豆包、Typeless 预设，也可录制自定义快捷键或切换为「纯虚拟麦克风」。
</details>

<details>
<summary><b>电脑自带蓝牙，可以不用独立 USB 蓝牙棒吗？</b></summary>

可以，但接管内置蓝牙会停用 Windows 原生蓝牙功能，导致原有蓝牙耳机、鼠标或键盘断开。若平时仍需使用其他蓝牙外设，建议使用独立的 USB 蓝牙棒。
</details>

<details>
<summary><b>配置、配对密钥和日志存放在哪？</b></summary>

Windows 位于 `%LOCALAPPDATA%\Misay\`，macOS 位于 `~/Library/Application Support/Misay/`（含 `config.json`、`bonds.json`、`misay.log` 与 `plugins\`），可通过控制面板「**连接向导**」页按钮直接打开。
</details>

---

## 从源码运行与打包

环境要求：Windows 10/11 x64 + Python 3.13

```powershell
git clone https://github.com/qiupo/misay.git
cd misay
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 运行离线单元测试
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 启动控制面板与系统托盘
.\.venv\Scripts\python.exe -m misay --tray

# 构建独立 exe 与 Misay-Setup-1.2.0.exe（自动准备图标、PyInstaller 与 Inno Setup 7）
.\.venv\Scripts\python.exe packaging\build_windows.py
```

### macOS / Mac mini 支持（实验性完整移植）

环境要求：macOS Apple Silicon / Intel + Python 3.13 + `libusb`（`brew install libusb`）

```bash
python3.13 -m venv .venv
./.venv/bin/pip install -r requirements.txt

# 启动控制面板与菜单栏常驻
./.venv/bin/python -m misay --tray

# 运行硬件诊断报告
./.venv/bin/python -m misay --diagnose

# 构建独立 Misay.app（自动生成 ICNS 并 ad-hoc 签名）
./.venv/bin/python packaging/build_macos.py
```

- **虚拟麦克风**：使用 Apple 公证的 **BlackHole 2ch**，通过 `CoreAudio` API 自动保护原有扬声器外放（如 `Mac mini扬声器`），并将 `BlackHole 2ch` 设为默认输入设备。
- **蓝牙连接**：
  - **推荐（T1）**：插入独立 Realtek USB 蓝牙棒（如 `RTL8851BU` / `RTL8761BU`），macOS 下直接通过 `libusb` + `Google Bumble` 免驱直通，**无需 `sudo`、不替换系统驱动，不影响 Mac 原有蓝牙键鼠/耳机**。纯 Type-C 接口的 Mac（如 Mac mini M4 / MacBook）需通过 USB-C 转 USB-A 转接头或扩展坞接入；当前尚未在无 USB-A 口的 M4 Mac mini 上完成外置蓝牙棒实机语音联调，欢迎有条件的开发者测试反馈。
  - **免蓝牙棒模式**：支持切换到 Mac 内置蓝牙（`CoreBluetooth` / `bleak`），2 / 2 Pro 可直连 ATVV 语音；需要全部 13 键或使用 4S 时，请切到独立 USB 蓝牙棒。
- **已验证项（Mac mini / macOS 26.2）**：BlackHole 2ch 安装与 CoreAudio 默认外放保护（`Mac mini扬声器` 未被劫持）、原生 `WKWebView` 控制面板与菜单栏常驻、辅助功能权限引导与 `CGEvent` / `AXUIElement` 按键聚焦实现、`Misay.app` PyInstaller 打包与 ad-hoc 签名、194 项离线单元测试（含 3 项平台跳过）。
- **按键注入与输入法**：通过 `CGEventPost` 支持微信输入法（`Fn` 按住 / `Fn+Space` 点按开关）、macOS 系统听写（双击 `Fn`）、`⌘+Tab` 智能连按切换及窗口自动聚焦（需在「系统设置 → 隐私与安全性 → 辅助功能」授权）。
- **配置与插件目录**：`~/Library/Application Support/Misay/`（开机自启写入 `~/Library/LaunchAgents/com.misay.remotebridge.plist`）。

## 目录结构

```text
misay/              主程序（USB-HCI 蓝牙桥、mSBC 解码、按键注入与黏滞状态机、本地 Web UI）
misay/plugins/      热插拔插件系统（firmware/ 固件插件 + remotes/ 遥控器协议插件 + 模板）
docs/               GitHub Pages 官网、蓝牙棒兼容性指南、AI 适配开发指南、XIAOMI_4S_GATT_MAP.md
packaging/          图标生成、PyInstaller spec、Inno Setup 7 脚本与构建脚本
tests/              离线单元测试
tools/              辅助调试脚本（含只读 GATT 探针 probe_gatt_full.py）
AGENTS.md           项目架构与避坑规范
```

---

## 致谢与许可

- 代码采用 [MIT License](LICENSE) 开源；欢迎提交经过实机验证的新蓝牙棒或遥控器插件 PR。
- 依赖项目：[Google Bumble](https://github.com/google/bumble)、[PyAV](https://github.com/PyAV-Org/PyAV)、[python-sounddevice](https://github.com/spatialaudio/python-sounddevice)、[pystray](https://github.com/moses-palmer/pystray)、[Pillow](https://github.com/python-pillow/Pillow)。
- `VB-CABLE` 归 VB-Audio Software 所有，Realtek 蓝牙固件归 Realtek Semiconductor Corp. 所有，本 Git 仓库不包含任何闭源驱动或固件二进制文件。
