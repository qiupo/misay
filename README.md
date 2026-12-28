<div align="center">

<a href="https://qiupo.github.io/misay/">
  <img src="docs/assets/hero-remote.jpg" alt="Misay 桌面无线语音麦与 USB 蓝牙棒" width="760">
</a>

# Misay

**别让那根闲置的小米电视 4S 遥控器在抽屉里吃灰了。**  
给 Windows 装上 Misay，花十几块钱配个独立蓝牙棒，它就能秒变一把趁手的 **SayAll 风无线语音麦克风 + 12 键自定义快捷键遥控器**。

<p>
  <a href="https://qiupo.github.io/misay/"><img src="https://img.shields.io/badge/Homepage-qiupo.github.io%2Fmisay-0f766e?style=flat-square" alt="项目首页"></a>
  <a href="https://github.com/qiupo/misay/releases"><img src="https://img.shields.io/badge/Release-v0.4.2-1e293b?style=flat-square" alt="版本 v0.4.2"></a>
  <img src="https://img.shields.io/badge/Platform-Windows%2010%20%2F%2011%20x64-0078D4?style=flat-square&logo=windows&logoColor=white" alt="Windows 10/11 x64">
  <img src="https://img.shields.io/badge/Python-3.13%2B-3776AB?style=flat-square&logo=python&logoColor=white" alt="Python 3.13+">
  <a href="LICENSE"><img src="https://img.shields.io/badge/License-MIT-15803d?style=flat-square" alt="MIT License"></a>
</p>

<p>
  <a href="https://qiupo.github.io/misay/">项目首页</a> ·
  <a href="#它现在能做什么">核心功能</a> ·
  <a href="#硬件准备蓝牙棒选购与避坑">蓝牙棒选购</a> ·
  <a href="#3-分钟快速上手">快速上手</a> ·
  <a href="#设备不一样让你的-ai-帮你写插件">AI 热插拔适配</a> ·
  <a href="#常见问题-faq">常见问题</a>
</p>

</div>

---

## 缘起：为什么会有 Misay？

你大概也有过这种瞬间：电视早就不怎么看了，但茶几或抽屉里还躺着一根手感意外不错的小米电视 4S 蓝牙语音遥控器。买个桌面语音输入器动辄一两百，那这根自带麦克风、自带方向键、还不用插线的遥控器，能不能直接拉来给 Windows 当无线语音麦用？

**实测下来还真行，只是路上埋了个大坑。**

> **底层真相（省得你再踩坑）**  
> 这支遥控器（`2717:32B8`，Realtek Bee）走的是私有 HID-mSBC 协议（`0x1812` Report 4 开关麦 + Report 6/7/8 60B mSBC 语音帧），不走 Google ATVV；更要命的是，Windows 自带的蓝牙驱动内核（`BthLEEnum`）硬性封锁了 `0x1812` 的语音特征值，常规 WinRT / 系统配对根本读不到声音。  
> **Misay 的解法**：用官方 WinUSB 独占接管一个蓝牙 USB 接口，绕过系统蓝牙限制，通过 [Google Bumble](https://github.com/google/bumble) 直收 16 kHz mSBC 音频流，实时解码重采样后送进 `VB-CABLE` 虚拟麦克风。顺手还把剩下 11 颗按键做成了可自由录制的桌面快捷键。

---

## 它现在能做什么？

### 1. 三种收音模式，随时切、不用重连

我们在实机上挖出了这支遥控器的隐藏特性：向 `Report 4` 写入开关指令就能**脱离物理语音键独立开麦**（实测 **143 ms** 起流、**133.34 fps**、**0 丢帧**），所以除了经典按住说话，还顺手给你做好了两种免长按模式：

| 模式 | 怎么用 | 适合谁 |
| --- | --- | --- |
| **长按说话**（默认） | 按住语音键开口，松手立刻停流 | 追求最省电、习惯对讲机手感的玩家 |
| **点按开关** | 轻点一下持续收音，再点一下干净停流 | 说长段话不想一直扣着按钮的手指拯救者 |
| **常开麦克风** | 连上即保持收音至 `CABLE Input`，不按键也能直接说 | 桌面随时开口就聊、不想找按钮的懒人流 |

> 针对小米 4S 固件“持续收音时再点语音键只发 `rid=5:00` 不发 `01`”的小脾气，Misay 内置了专门的 `ToggleKeyMachine` 状态机，点一下开、再点一下关，干脆利落。

### 2. 开箱即用的语音输入法预设

内置 **Windows 语音输入（`Win+H`）**、**微信输入法（`Ctrl+Win` 按住）**、**豆包输入法（`Right Alt` 按住）**、**Typeless（`Right Alt` 按住）** 和 **纯虚拟麦克风**。不满意？面板里也能直接录制任意组合键。

同时专门绕开了 Win32 `SendInput` 加 `KEYEVENTF_SCANCODE` 会抹掉左右修饰键身份的坑，确保微信输入法和豆包/Typeless 的全局钩子稳定识别。实时 VU 电平条、增益滑块、松手尾音缓冲（防吞最后一个字）也都在首页一眼可见。

### 3. 可视化 12 键映射 + 多窗口「真香」切换

控制面板左侧是一把会跟着你手指实时高亮的遥控器图示，右侧下拉就能改动作或直接按键盘录制快捷键（录制期间自动暂停桌面按键注入，不会误触发）。

针对“按一次 `Alt+Tab` 只能在两个软件间反复横跳”的痛点，我们给按键映射加上了 **4 种窗口切换动作**：

- **智能连按 `Alt+Tab`**：第 1 下按住 `LAlt` 并点 `Tab` 弹出切换条，继续连按同一键或用方向键就能一路挑到第 3、4、5 个程序；按 **OK** 立刻切入（不会把多余回车发进目标窗口），按 **返回** 先 `Esc` 再松 `Alt`，停按 **1.4 秒** 自动松手收尾。断连、语音触发或按其他键都会强制释放 `LAlt`，杜绝卡键。
- **常驻窗口列表 `Ctrl+Alt+Tab`**：Windows 原生常驻切换面板，零卡键风险，方向键选完按 OK。
- **任务视图 `Win+Tab`**：全屏平铺看所有窗口与虚拟桌面。
- **单次 `Alt+Tab`**：保留原来的 A/B 两个窗口极速回切。

### 4. 安全克制，不折腾你的电脑

- **绝不碰网络**：代码层硬性屏蔽 Wi-Fi（如 `MI_02`）和有线网卡，只接管选中的蓝牙接口。
- **绝不抢外放**：安装 `VB-CABLE` 后若 Windows 擅自把默认播放切到 `CABLE Input`，Misay 会立刻恢复你原来的扬声器。
- **随时能反悔**：控制面板里一键「恢复原厂蓝牙驱动」，蓝牙棒马上还给系统。
- **安静常驻**：所有子进程全部走 `CREATE_NO_WINDOW`，告别“唤醒一下闪出五六个黑框”；无锁托盘菜单 + 开机自启，用起来像系统原生小工具。

---

## 工作原理一目了然

```mermaid
flowchart LR
    R["小米 4S 遥控器<br/>2717:32B8 · HID 0x1812"] -->|"Report 6/7/8<br/>60B mSBC + 按键"| D["独立 USB 蓝牙棒<br/>WinUSB 直通"]
    D -->|"USB-HCI<br/>Google Bumble"| M["Misay 核心引擎<br/>PyAV 流式解码 + 16k→48k"]
    M -->|"音频流"| V["VB-CABLE 虚拟麦<br/>CABLE Input → Output"]
    M -->|"SendInput<br/>保留左右 VK 身份"| K["快捷键与多窗口切换<br/>智能连按 Alt+Tab"]
    V --> I["微信输入法 / 豆包 /<br/>Win+H / Typeless"]
    K --> I
```

---

## 硬件准备（蓝牙棒选购与避坑）

完整选购评测、10 秒自查 VID/PID 教程与回滚说明见：[docs/DONGLE_COMPATIBILITY.md](docs/DONGLE_COMPATIBILITY.md)。

| 推荐度 | 芯片方案 / 常见型号 | 参考价 | 为什么选它 |
| --- | --- | --- | --- |
| **T1 实测最稳** | Realtek **`RTL8851BU`**（绿联 Wi-Fi 6 + 蓝牙 5.4 二合一 `0BDA:B851`） | ¥25-49 | 实机验证 **133.34 fps / 0 丢帧**，内置 `RTBTCore` v2 冷启动固件加载，接管蓝牙不影响同棒 Wi-Fi |
| **T1 高性价比** | Realtek **`RTL8761BU / BW`**（TP-Link UB500、ASUS BT500、绿联 CM390 等） | ¥15-39 | 开源社区与 Bumble 生态最成熟，接管前会自动从系统驱动库缓存固件 |
| **T2 临时体验** | 电脑内置蓝牙（Intel AX200/210 等 USB 总线方案） | ¥0 | 能用，但会独占系统蓝牙，导致原有蓝牙耳机/鼠标断开 |
| **避坑** | 杂牌 CSR 4.0（`0A12:0001`）、部分 `ATS2851` / `BR8041` 低价免驱棒 | 不推荐 | 克隆与非标行为多，容易 `HCI Reset` 超时或配对翻车 |

> 小建议：哪怕电脑自带蓝牙，只要平时还连着蓝牙耳机或鼠标，花十几块钱再插一根 Realtek 独立 USB 蓝牙棒给遥控器独占，体验会清爽十倍。

<p align="center">
  <img src="docs/assets/desk-setup.jpg" alt="桌面日常使用场景：遥控器配合 USB 蓝牙棒" width="760">
</p>

---

## 3 分钟快速上手

1. **准备程序**：运行打包好的 `Misay-Setup-0.4.2.exe`（本地打包方法见下方 [从源码运行与打包](#从源码运行与打包)；因安装包内含第三方闭源驱动，GitHub Releases 不直接分发二进制安装包）。装完会自动打开本地控制面板。
2. **第 1 步，装虚拟麦克风**：进入「安装向导 & 设备维护」，点 **一键安装内置 VB-CABLE**。默认外放音箱会自动受保护，`CABLE Output` 会设为默认麦克风。
3. **第 2 步，接管蓝牙棒**：选中你的独立 USB 蓝牙棒（例如 `Realtek RTL8851BU`），点 **接管此蓝牙棒**（放心，Wi-Fi 和有线网一根毛都不会动）。
4. **第 3 步，配对开说**：同时按住遥控器 **「主页键 + 菜单键」** 进入配对，状态栏变绿「已连接」后，挑好收音模式和输入法预设就能直接开口。

> 想把蓝牙棒还给 Windows 用？控制面板 → **安装向导 & 设备维护 → 恢复原厂蓝牙驱动**，一键复原。

---

## 设备不一样？让你的 AI 帮你写插件

世界上的蓝牙棒和电视遥控器五花八门。Misay 特意把「蓝牙芯片冷启动」和「遥控器协议解析」拆成了**热插拔单文件插件**：只要把一个 `.py` 文件丢进 **`%LOCALAPPDATA%\Misay\plugins\`**，重启 `Misay.exe` 就能生效。**不用装 Python，也不用重新打包 exe。**

更贴心的是，控制面板里点一下 **「一键复制 AI 硬件诊断报告」** 就会：
- 自动隐藏你的 Windows 用户名（`C:\Users\<USER>`）；
- 自动附上远端 GitHub 仓库与 4 个文档/模板直链（联网 AI 直接去读）；
- 还在报告末尾自带第 7 节「离线兜底：插件接口速查」（就算用国内连不上 GitHub 的网页 AI 也能照着写出可用插件）。

<details>
<summary><b>提示词模板 1：换了另一款蓝牙棒 / 内置蓝牙冷启动失效</b></summary>

```text
我本地只安装了 Windows 版 Misay 安装包，没有克隆源码仓库。请先联网读取远端 GitHub 仓库 https://github.com/qiupo/misay 中的 AGENTS.md 与 docs/AI_ADAPTATION_GUIDE.md（若无法访问 GitHub，请直接参照诊断报告末尾第 7 节「离线兜底：插件接口速查」），再根据下面的硬件诊断报告，帮我写一个放到 %LOCALAPPDATA%\Misay\plugins\firmware\ 的单文件 FirmwareProvider 插件，让我的蓝牙适配器能够正常初始化和冷启动恢复，无需重新打包 Misay.exe。

（在这里粘贴诊断报告）
```
</details>

<details>
<summary><b>提示词模板 2：手里是另一代小米或其他品牌电视蓝牙语音遥控器</b></summary>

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

详细插件契约见：[docs/AI_ADAPTATION_GUIDE.md](docs/AI_ADAPTATION_GUIDE.md)

---

## 常见问题 FAQ

<details>
<summary><b>支持哪些语音输入软件？</b></summary>

只要能从 Windows 默认麦克风（`CABLE Output`）收音的软件都可以。内置了 `Win+H`、微信输入法、豆包、Typeless 预设，也可以在面板里录制自定义快捷键，或切到「纯虚拟麦克风」配合任意录音/会议软件使用。
</details>

<details>
<summary><b>电脑自带蓝牙，可以不买 USB 蓝牙棒吗？</b></summary>

可以临时体验，但不建议作为主力：接管内置蓝牙会停用 Windows 原生蓝牙栈，原本连着的蓝牙耳机、鼠标、键盘都会断开。如果你平时也用蓝牙外设，花 ¥15-39 买一根独立的 Realtek USB 蓝牙棒省心太多。
</details>

<details>
<summary><b>装了 VB-CABLE 会不会导致电脑没声音？</b></summary>

不会。Windows 安装虚拟声卡后有时会自动把默认播放改成 `CABLE Input`，Misay 会在安装完成时立即通过 COM `IPolicyConfig` 把默认外放切回你原本的扬声器，控制面板里也会实时显示「已保护未劫持」。
</details>

<details>
<summary><b>配置文件、配对密钥和日志存在哪？</b></summary>

都在 `%LOCALAPPDATA%\Misay\`（包含 `config.json`、`bonds.json`、`misay.log` 与 `plugins\`）。控制面板第 3 页点「打开数据目录」或「打开插件目录」就能直达。
</details>

<details>
<summary><b>为什么 `Release` 页面没有直接放 `Misay-Setup.exe`？</b></summary>

为了遵守第三方软件与固件版权：`VB-CABLE` 归 VB-Audio Software 所有，Realtek 蓝牙固件归 Realtek 所有。仓库和 Releases 只分发 MIT 开源代码；运行本地打包脚本时，它会自动从官方渠道与你本机的 Windows DriverStore 暂存所需资源。
</details>

---

## 从源码运行与打包

环境要求：Windows 10/11 x64 + Python 3.13

```powershell
git clone https://github.com/qiupo/misay.git
cd misay
python -m venv .venv
.\.venv\Scripts\pip install -r requirements.txt

# 跑一遍离线单元测试（覆盖固件解析、1306 帧真实 mSBC 解码、黏滞切窗、插件隔离与 HTTP API）
.\.venv\Scripts\python.exe -m unittest discover -s tests -v

# 直接启动控制面板与系统托盘
.\.venv\Scripts\python.exe -m misay --tray

# 一键打包独立 exe 与 Misay-Setup-0.4.2.exe（自动准备图标、PyInstaller 与 Inno Setup 7）
.\.venv\Scripts\python.exe packaging\build_windows.py
```

## 目录结构

```text
misay/              主程序（BLE USB-HCI 桥、mSBC 流式解码、按键注入与黏滞状态机、本地 Web UI）
misay/plugins/      热插拔插件系统（firmware/ 芯片初始化 + remotes/ 遥控器协议 + 模板）
docs/               项目首页（GitHub Pages）、蓝牙棒选购指南、AI 适配开发指南
packaging/          图标生成、PyInstaller spec、Inno Setup 7 脚本与一键打包脚本
tests/              离线单元测试套件
tools/              独立调试与维护小脚本
AGENTS.md           给 AI Coding Agent 阅读的项目架构与避坑清单
```

---

## 参与贡献、致谢与协议

- **欢迎 PR**：如果你用自己的 AI 适配好了新的蓝牙棒或另一代电视语音遥控器，非常欢迎把验证通过的插件提 PR 到 `misay/plugins/firmware/` 或 `misay/plugins/remotes/`，让下一个同款设备的玩家少走弯路。
- **开源致谢**：感谢 [Google Bumble](https://github.com/google/bumble)、[PyAV](https://github.com/PyAV-Org/PyAV)、[python-sounddevice](https://github.com/spatialaudio/python-sounddevice)、[pystray](https://github.com/moses-palmer/pystray)、[Pillow](https://github.com/python-pillow/Pillow)。
- **版权与协议**：代码部分采用 [MIT License](LICENSE) 开源。`VB-CABLE` 与 Realtek 蓝牙固件分属各自权利人所有，均未包含在本 Git 仓库内。
