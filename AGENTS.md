# AGENTS.md — Misay Engineering & AI Adaptation Handbook

Welcome, AI agent! Read this file FIRST before modifying Misay or writing a hardware adaptation plugin.

## What This Project Does
Misay bridges an idle **Xiaomi TV 4S Bluetooth voice remote (`2717:32B8`, Realtek Bee)** into a Windows wireless microphone (`VB-CABLE` virtual mic `CABLE Input -> CABLE Output`) plus customizable 12-button shortcut controller with a native Edge WebView2 (`pywebview`) control panel (`127.0.0.1` authenticated backend, Edge `--app` fallback).

## Hard Safety Rules (NEVER VIOLATE)
1. **NEVER modify network interfaces**: Never bind WinUSB to `MI_02` (Wi-Fi), `Class == Net`, Wi-Fi/WLAN, or Ethernet adapters. `misay/winusb_manager.py` enforces this — keep it intact.
2. **NEVER hijack default speakers**: After installing VB-CABLE, immediately verify default Render endpoint is NOT `CABLE Input` and restore the user's original speakers via `audio_policy.set_default_endpoint`.
3. **NEVER flash CMD windows**: Always spawn subprocesses via `misay/proc_utils.py` (`run_hidden`, `check_output_hidden`, `popen_hidden`), which sets `CREATE_NO_WINDOW` and `stdin=DEVNULL`.
4. **NEVER read Windows `BTHPORT\Parameters\Keys`**: Misay maintains its own BLE bonds in `%LOCALAPPDATA%\Misay\bonds.json`.
5. **NEVER commit or bundle proprietary/large binaries**: `*.dat`, `*.zip`, `*.exe`, `*.ico`, `build/`, `dist/`, `resources/`, `scratch/` are gitignored. Releases are clean (zero bundled VB-CABLE or Realtek firmware blobs; acquired at runtime via DriverStore → `linux-firmware` → manual import, and VB-CABLE official download). `packaging/build_windows.py:verify_clean_dist()` enforces this.
6. **Native UI (`pywebview>=6.0,<7.0` + `pythonnet>=3.0.5`)**: Runs inside an isolated `--ui <url>` subprocess with its own `misay-ui.log` (never share `misay.log` across processes on Windows) and `private_mode=False` + `storage_path=%LOCALAPPDATA%\Misay\WebView2Profile`. PyInstaller spec collects `webview`, `pythonnet`, and `clr_loader` on Windows (pin `pythonnet>=3.0.5` for Python 3.13).

## Proven Dead Ends (Do NOT Retry)
- **Windows native BLE stack (`hidbthle.inf` / `bthleenum.inf` / WinRT)**: `BthLEEnum` kernel bus driver hard-blocks UUID `0x1812` (`ERROR_ACCESS_DENIED` even after rebinding to `AttGenericService`). Voice MUST go over direct USB-HCI (`WinUSB` + Google Bumble).
- **macOS built-in Bluetooth (`bluetoothd` / `com.apple.BTLEServer`)**: Strips GATT service `0x1812` from `CoreBluetooth` apps and only subscribes to `Report Type = 1` Input Reports (`rid=1/241`), ignoring `Report Type = 3` Feature notifications (`rid=5/6/7/8` voice control & mSBC audio). Voice on macOS MUST use an external USB Bluetooth dongle over `libusb` + Google Bumble (plug-and-play without kext/driver replacement; USB-C-only Macs such as Mac mini M4 / MacBook use a USB-C to USB-A adapter/dock).
- **PyAV raw `codec.decode(av.Packet(frame[2:59]))`**: Raises `BugError` in PyAV 19.1. MUST use streaming `codec.parse(frame[2:59])` + `codec.decode(pkt)` and call `codec.parse()` flush at end of utterance (see `misay/audio_bridge.py`).
- **Win32 `SendInput` with `KEYEVENTF_SCANCODE`**: Strips left/right VK identity in IME `WH_KEYBOARD_LL` hooks (WeType `Ctrl+Win`, Doubao/Typeless `Right Alt`). Always populate BOTH `wVk` and `wScan` WITHOUT `KEYEVENTF_SCANCODE` (see `misay/input_injector.py`).
- **Synchronous `pystray.Icon.update_menu()` or subprocess calls in tray callbacks**: Causes Win32 tray menu deadlocks and flashing CMD boxes. Always cache `autostart_enabled` and defer menu refreshes off the click thread.

## Verified Xiaomi 4S (`2717:32B8`, FW `1.0.265.26`) Protocol
- Pairing: Just Works (`sc=False, mitm=False, bonding=True`), `MTU=247`, `7.5 ms` interval.
- Service `0x1812` HID Reports (`0x2A4D` + `0x2908`):
  - `rid=1 (h=0x0034, Input, 8B)`: Keyboard (`00 00 <usage> 00 00 00 00 00`). Voice=`0x3E`, Up=`0x52`, Down=`0x51`, Left=`0x50`, Right=`0x4F`, OK=`0x28`, Back=`0xF1`, Home=`0x4A`, Menu=`0x65`, Vol+=`0x80`, Vol-=`0x81`, Power=`0x66`.
  - `rid=4 (h=0x003F, Feature, R|W)`: **Mic switch** — write 20B `[0,0,0,0x80,1,0...0]` to enable, `[0,0,0,0x80,0,0...0]` to disable. Works **independently without holding the physical Voice key** (~143ms onset, 133.34 fps, 0 drops), enabling `toggle` and `always_on` modes!
  - `rid=5 (h=0x0042, Feature, NOTIFY)`: Voice control (`01` press, `00` release — **quirk**: while `Report 4` is streaming, tapping Voice key emits `00` directly; handled by `ToggleKeyMachine`).
  - `rid=6/7/8 (h=0x0046/0x004A/0x004E, Feature, NOTIFY)`: Direct 60B H2 mSBC frames (`01 {08|38|C8|F8} AD <56B> <1B pad>`).
  - `rid=241 (h=0x0086, Input, 3B)`: Consumer Control 24-bit mask matching `0x2A4B`.

## Where to Extend (Prefer Drop-In User Plugins!)
Users do NOT need to rebuild `Misay.exe` to support a new dongle or remote! Place `.py` files (without leading `_`) in:
- **Firmware plugins**: `%LOCALAPPDATA%\Misay\plugins\firmware\<name>.py` (subclass `FirmwareProvider` from `misay.plugins.firmware.base`, set `priority = 50`).
- **Remote plugins**: `%LOCALAPPDATA%\Misay\plugins\remotes\<name>.py` (subclass `RemoteProfile` from `misay.plugins.remotes.base`, set `priority = 50`).

See `docs/AI_ADAPTATION_GUIDE.md` for full examples, templates (`_template.py`), and macOS/Linux porting notes.

## Repository Map
- `misay/plugins/loader.py`: Dual built-in + user drop-in plugin loader (`errors` isolated safely).
- `misay/plugins/firmware/`: `realtek_v2.py` (`RTL8851BU`), `realtek_bumble.py`, `intel_bumble.py`, `_template.py`.
- `misay/plugins/remotes/`: `xiaomi_4s_hid_msbc.py`, `_template.py`.
- `misay/diagnostics.py`: Redacted hardware diagnostic report generator (`--diagnose` and `GET /api/diagnostics`).
- `misay/ble_remote.py`: Bumble USB-HCI loop, `ToggleKeyMachine`, `hold`/`toggle`/`always_on`, key dispatch.
- `misay/audio_bridge.py`: PyAV mSBC streaming decoder + resampler + live VU meter + `VirtualMicBridge`.
- `misay/winusb_manager.py` / `misay/vbcable_manager.py` / `misay/audio_policy.py`: Driver & audio policy layer.
- `misay/web_server.py` + `misay/web_ui/`: Localhost authenticated HTTP/SSE control panel.
- `misay/window_focus.py`: Post-window-switch activation, per-window focus rules, and `focus:toggle`/`input`/`blur` actions (Windows UIA COM + macOS `AXUIElement`).
- `misay/mac_platform.py`: macOS POSIX single-instance `flock`, Accessibility TCC checks, `proc_pidpath` PID verification, and `LaunchAgent` autostart.
- `misay/mac_ble_corebluetooth.py`: Experimental macOS `CoreBluetooth` (`bleak`) backend with `0x1812` `BTLEServer` block detection.
- `misay/ui_window.py` + `misay/icon_assets.py`: Native Edge WebView2 (`pywebview`) / macOS `WKWebView` `--ui` subprocess window with Misay taskbar/titlebar icon (and Chrome/Edge `--app` fallback), plus shared Pillow `.ico`/`.png`/`.icns` renderer.
- `packaging/`: `generate_icon.py`, `misay.spec`, `misay_installer.iss`, `build_windows.py`, `misay_macos.spec`, `build_macos.py` (clean builds verified against proprietary blobs).
- `.github/workflows/release.yml`: Automated `windows-latest` CI build & GitHub Release publisher (`v*` tags).

## Test & Build Commands
```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
.\.venv\Scripts\python.exe -m misay --diagnose
.\.venv\Scripts\python.exe packaging\build_windows.py
```
```bash
# macOS
./.venv/bin/python -m unittest discover -s tests -v
./.venv/bin/python -m misay --diagnose
./.venv/bin/python packaging/build_macos.py
```
