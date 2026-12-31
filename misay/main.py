"""Entry point, single-instance mutex, loopback test, and Task Scheduler manager."""

from __future__ import annotations

import argparse
import asyncio
import ctypes
import logging
import sys
import threading
import time
from logging.handlers import RotatingFileHandler
from pathlib import Path
from typing import Optional
from xml.sax.saxutils import escape as xml_escape

import numpy as np

from misay import __version__, ensure_libusb_dll
from misay.config import load_config, normalize_platform_voice_preset, save_config
from misay.paths import (
    get_config_path,
    get_data_dir,
    get_log_path,
    is_frozen,
    migrate_legacy_data_dir,
)
from misay.win_task_scheduler import (
    get_current_windows_user,
    win_delete_task,
    win_register_task_xml,
    win_task_exists,
)

MUTEX_NAME = r"Global\MisayRemoteBridgeMutex"
TASK_NAME = "MisayRemoteBridge"
ERROR_ALREADY_EXISTS = 183
_POSIX_LOCK = None


def setup_logging(console: bool = False) -> logging.Logger:
    data_dir = get_data_dir()
    data_dir.mkdir(parents=True, exist_ok=True)
    logger = logging.getLogger("misay")
    logger.setLevel(logging.INFO)
    logger.handlers.clear()
    fmt = logging.Formatter("%(asctime)s [%(levelname)s] %(name)s: %(message)s")

    fh = RotatingFileHandler(
        get_log_path(), maxBytes=2 * 1024 * 1024, backupCount=2, encoding="utf-8"
    )
    fh.setFormatter(fmt)
    logger.addHandler(fh)

    if console and sys.stderr is not None:
        sh = logging.StreamHandler(sys.stderr)
        sh.setFormatter(fmt)
        logger.addHandler(sh)
    return logger


def acquire_single_instance_mutex() -> Optional[int]:
    global _POSIX_LOCK
    if sys.platform != "win32":
        from misay.mac_platform import acquire_posix_lock

        lock = acquire_posix_lock(get_data_dir() / "misay.lock")
        if lock is None:
            return None
        _POSIX_LOCK = lock
        return 1
    k32 = ctypes.WinDLL("kernel32", use_last_error=True)
    k32.CreateMutexW.restype = ctypes.c_void_p
    k32.CreateMutexW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_wchar_p]
    handle = k32.CreateMutexW(None, False, MUTEX_NAME)
    if not handle:
        return None
    if ctypes.get_last_error() == ERROR_ALREADY_EXISTS:
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle(handle)
        return None
    return int(handle)


def release_mutex(handle: Optional[int]) -> None:
    global _POSIX_LOCK
    if sys.platform != "win32":
        if _POSIX_LOCK is not None:
            _POSIX_LOCK.release()
            _POSIX_LOCK = None
        return
    if sys.platform == "win32" and handle:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CloseHandle.argtypes = [ctypes.c_void_p]
        k32.CloseHandle(ctypes.c_void_p(handle))


def _safe_print(msg: str, *, err: bool = False) -> None:
    stream = sys.stderr if err else sys.stdout
    if stream is not None:
        stream.write(f"{msg}\n")
        stream.flush()


def _log_autostart_cli_error(flag: str, exc: Exception) -> None:
    try:
        setup_logging(console=False).exception("Autostart CLI %s failed: %s", flag, exc)
    except Exception:
        pass


def autostart_status() -> bool:
    if sys.platform == "darwin":
        from misay.mac_platform import macos_autostart_status

        return macos_autostart_status()
    if sys.platform != "win32":
        return False
    return win_task_exists(TASK_NAME, logger=logging.getLogger("misay"))


def _current_win_user() -> str:
    return get_current_windows_user()


def _autostart_command_and_args() -> tuple[str, str, str]:
    if is_frozen():
        exe = Path(sys.executable).resolve()
        return str(exe), "--minimized", str(exe.parent)
    repo_root = Path(__file__).resolve().parent.parent
    pythonw = Path(sys.executable).with_name("pythonw.exe")
    if not pythonw.exists():
        venv_pythonw = repo_root / ".venv" / "Scripts" / "pythonw.exe"
        pythonw = venv_pythonw if venv_pythonw.exists() else Path(sys.executable)
    return str(pythonw), "-m misay --minimized", str(repo_root)


def _macos_autostart_argv() -> tuple[list[str], str]:
    if is_frozen():
        exe = Path(sys.executable).resolve()
        return [str(exe), "--minimized"], str(exe.parent)
    repo_root = Path(__file__).resolve().parent.parent
    return [str(Path(sys.executable).resolve()), "-m", "misay", "--minimized"], str(repo_root)


def _build_autostart_task_xml(cmd_path: str, cmd_args: str, work_dir: str, user_id: str) -> str:
    return f"""<?xml version="1.0" encoding="UTF-16"?>
<Task version="1.2" xmlns="http://schemas.microsoft.com/windows/2004/02/mit/task">
  <RegistrationInfo>
    <Description>Misay Xiaomi 4S Bluetooth Remote wireless microphone and shortcut bridge</Description>
  </RegistrationInfo>
  <Triggers>
    <LogonTrigger>
      <Enabled>true</Enabled>
      <UserId>{xml_escape(user_id)}</UserId>
    </LogonTrigger>
  </Triggers>
  <Principals>
    <Principal id="Author">
      <UserId>{xml_escape(user_id)}</UserId>
      <LogonType>InteractiveToken</LogonType>
      <RunLevel>HighestAvailable</RunLevel>
    </Principal>
  </Principals>
  <Settings>
    <MultipleInstancesPolicy>IgnoreNew</MultipleInstancesPolicy>
    <DisallowStartIfOnBatteries>false</DisallowStartIfOnBatteries>
    <StopIfGoingOnBatteries>false</StopIfGoingOnBatteries>
    <AllowHardTerminate>true</AllowHardTerminate>
    <StartWhenAvailable>true</StartWhenAvailable>
    <RunOnlyIfNetworkAvailable>false</RunOnlyIfNetworkAvailable>
    <IdleSettings>
      <StopOnIdleEnd>false</StopOnIdleEnd>
      <RestartOnIdle>false</RestartOnIdle>
    </IdleSettings>
    <AllowStartOnDemand>true</AllowStartOnDemand>
    <Enabled>true</Enabled>
    <Hidden>false</Hidden>
    <RunOnlyIfIdle>false</RunOnlyIfIdle>
    <WakeToRun>false</WakeToRun>
    <ExecutionTimeLimit>PT0S</ExecutionTimeLimit>
    <Priority>7</Priority>
  </Settings>
  <Actions Context="Author">
    <Exec>
      <Command>{xml_escape(cmd_path)}</Command>
      <Arguments>{xml_escape(cmd_args)}</Arguments>
      <WorkingDirectory>{xml_escape(work_dir)}</WorkingDirectory>
    </Exec>
  </Actions>
</Task>
"""


def install_autostart() -> None:
    if sys.platform == "darwin":
        from misay.mac_platform import macos_install_autostart

        argv, work_dir = _macos_autostart_argv()
        macos_install_autostart(argv, work_dir)
        return
    cmd_path, cmd_args, work_dir = _autostart_command_and_args()
    user_id = _current_win_user()
    xml = _build_autostart_task_xml(cmd_path, cmd_args, work_dir, user_id)
    win_register_task_xml(TASK_NAME, xml, logger=logging.getLogger("misay"))


def remove_autostart() -> None:
    if sys.platform == "darwin":
        from misay.mac_platform import macos_remove_autostart

        macos_remove_autostart()
        return
    win_delete_task(TASK_NAME, logger=logging.getLogger("misay"))


def run_loopback_test(cfg, logger: logging.Logger) -> int:
    import sounddevice as sd
    from misay.audio_bridge import VirtualMicBridge

    apis = sd.query_hostapis()
    devices = sd.query_devices()
    pref = ("Core Audio", "Windows WASAPI", "Windows DirectSound", "MME")
    needle = "blackhole" if sys.platform == "darwin" else "cable output"
    in_candidates = []
    for idx, dev in enumerate(devices):
        if dev["max_input_channels"] > 0 and needle in dev["name"].lower():
            api = apis[dev["hostapi"]]["name"]
            rank = pref.index(api) if api in pref else len(pref)
            in_candidates.append((rank, idx, dev, api))
    if not in_candidates:
        label = "BlackHole 2ch" if sys.platform == "darwin" else "CABLE Output"
        logger.error("No %s input device found!", label)
        print(f"LOOPBACK_FAIL: {label} not found")
        return 2
    in_candidates.sort(key=lambda x: (x[0], x[1]))

    bridge = VirtualMicBridge(device_substring=cfg.audio_device_substring, gain=1.0, logger=logger)
    try:
        dur = 1.5
        rec_holder = {}
        err_holder = {}
        chosen = {}

        def recorder():
            last_exc = None
            for _, idx, dev, api in in_candidates:
                sr = int(round(float(dev["default_samplerate"]))) or 48000
                ch = min(2, max(1, int(dev["max_input_channels"])))
                for try_ch in (ch, 1) if ch == 2 else (1,):
                    try:
                        rec = sd.rec(
                            int(sr * dur),
                            samplerate=sr,
                            channels=try_ch,
                            dtype="int16",
                            device=idx,
                        )
                        sd.wait()
                        rec_holder["pcm"] = rec[:, 0]
                        chosen["info"] = (idx, dev["name"], api, sr, try_ch)
                        return
                    except Exception as exc:
                        last_exc = exc
                        logger.warning(
                            "Loopback record failed [%d] %s (%s) ch=%d: %r", idx, dev["name"], api, try_ch, exc
                        )
            err_holder["err"] = last_exc

        t = threading.Thread(target=recorder, daemon=True)
        t.start()
        time.sleep(0.35)
        bridge.play_test_tone(duration_s=1.0, freq_hz=440.0, amplitude=0.35)
        t.join(timeout=6.0)
    finally:
        bridge.close()

    if "err" in err_holder:
        print(f"LOOPBACK_FAIL: record error: {err_holder['err']!r}")
        return 3
    pcm = rec_holder.get("pcm")
    if pcm is None or pcm.size == 0:
        print("LOOPBACK_FAIL: empty recording")
        return 4
    in_idx, in_name, in_api, in_sr, in_ch = chosen["info"]

    arr = pcm.astype(np.float64)
    peak = int(np.max(np.abs(arr)))
    rms = float(np.sqrt(np.mean(arr**2)))
    spec = np.abs(np.fft.rfft(arr * np.hanning(len(arr))))
    freqs = np.fft.rfftfreq(len(arr), d=1.0 / float(in_sr))
    dom_freq = float(freqs[int(np.argmax(spec))])

    print(
        f"LOOPBACK_RESULT: output={bridge.device_name} input=[{in_idx}] {in_name} [{in_api}] "
        f"sr={in_sr}Hz ch={in_ch} peak={peak}/32767 rms={rms:.1f} dom_freq={dom_freq:.2f}Hz"
    )
    ok = (435.0 <= dom_freq <= 445.0) and (peak > 3000) and (rms > 1000.0)
    print("LOOPBACK_PASS" if ok else "LOOPBACK_FAIL: threshold not met")
    return 0 if ok else 5


def main(argv=None) -> int:
    if sys.stdout is not None:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass

    parser = argparse.ArgumentParser(description=f"Misay Xiaomi 4S Bluetooth Remote Bridge v{__version__}")
    parser.add_argument("--tray", action="store_true", help="Run Windows system tray + control panel")
    parser.add_argument("--minimized", action="store_true", help="Start in tray without opening window")
    parser.add_argument("--headless", action="store_true", help="Run headless console daemon")
    parser.add_argument(
        "--inspect-keys", nargs="?", const=30.0, type=float, help="Log raw remote keys without injecting"
    )
    parser.add_argument("--test-loopback", action="store_true", help="Verify CABLE Input -> CABLE Output loopback")
    parser.add_argument(
        "--test-gestures",
        nargs="?",
        const=30.0,
        type=float,
        help="Run local-mic acoustic gesture demo (double_tap/triple_tap/quad_tap/blow)",
    )
    parser.add_argument(
        "--test-doppler",
        nargs="?",
        const=45.0,
        type=float,
        help="Run dual-frequency ultrasonic Doppler gesture radar demo (18.2/19.2 kHz)",
    )
    parser.add_argument(
        "--doppler-sweep",
        action="store_true",
        help="Sweep 17.6-20.4 kHz L/R speaker->mic SNR and recommend optimal carrier frequencies",
    )
    parser.add_argument(
        "--doppler-live",
        action="store_true",
        help="With --test-doppler, execute mapped actions instead of dry-run display",
    )
    parser.add_argument(
        "--doppler-devices",
        action="store_true",
        help="List audio input/output devices for Doppler radar (highlighting physical vs virtual)",
    )
    parser.add_argument(
        "--doppler-in",
        type=str,
        default=None,
        help="Explicit microphone index or name substring for --doppler-sweep / --test-doppler",
    )
    parser.add_argument(
        "--doppler-out",
        type=str,
        default=None,
        help="Explicit speaker index or name substring for --doppler-sweep / --test-doppler",
    )
    parser.add_argument("--install-autostart", action="store_true", help="Create Scheduled Task MisayRemoteBridge")
    parser.add_argument("--remove-autostart", action="store_true", help="Delete Scheduled Task MisayRemoteBridge")
    parser.add_argument("--autostart-status", action="store_true", help="Print autostart Scheduled Task status")
    parser.add_argument("--diagnose", action="store_true", help="Print privacy-safe AI diagnostic Markdown report")
    parser.add_argument("--diagnose-out", type=str, default="", help="Write diagnostic Markdown report to file")
    parser.add_argument("--ui", type=str, default="", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)

    if args.ui:
        from misay.ui_window import run_ui_window

        return run_ui_window(args.ui)

    from misay.ui_window import set_windows_app_user_model_id

    set_windows_app_user_model_id()

    if args.autostart_status:
        try:
            _safe_print("ENABLED" if autostart_status() else "DISABLED")
            return 0
        except Exception as exc:
            _log_autostart_cli_error("--autostart-status", exc)
            _safe_print(f"AUTOSTART_ERROR: {exc}", err=True)
            return 1
    if args.install_autostart:
        try:
            install_autostart()
            _safe_print("AUTOSTART_INSTALLED")
            return 0
        except Exception as exc:
            _log_autostart_cli_error("--install-autostart", exc)
            _safe_print(f"AUTOSTART_ERROR: {exc}", err=True)
            return 1
    if args.remove_autostart:
        try:
            remove_autostart()
            _safe_print("AUTOSTART_REMOVED")
            return 0
        except Exception as exc:
            _log_autostart_cli_error("--remove-autostart", exc)
            _safe_print(f"AUTOSTART_ERROR: {exc}", err=True)
            return 1

    ensure_libusb_dll()

    console_mode = (
        args.headless
        or args.test_loopback
        or (args.test_gestures is not None)
        or (args.test_doppler is not None)
        or args.doppler_sweep
        or args.doppler_devices
        or args.diagnose
        or bool(args.diagnose_out)
        or (args.inspect_keys is not None)
    )
    migrated = migrate_legacy_data_dir()
    logger = setup_logging(console=console_mode)
    if migrated:
        logger.info("Migrated legacy data files to %s: %s", get_data_dir(), migrated)
    cfg = load_config(get_config_path())
    if normalize_platform_voice_preset(cfg):
        try:
            save_config(cfg, get_config_path())
        except Exception:
            pass
    from misay.paths import get_user_plugins_dir
    get_user_plugins_dir()

    if args.diagnose or args.diagnose_out:
        from misay.diagnostics import collect_diagnostics, format_ai_diagnostic_markdown

        md = format_ai_diagnostic_markdown(collect_diagnostics(cfg))
        if args.diagnose_out:
            Path(args.diagnose_out).write_text(md, encoding="utf-8")
            print(f"WROTE_DIAGNOSTICS: {args.diagnose_out}")
        else:
            print(md)
        return 0

    if args.test_loopback:
        return run_loopback_test(cfg, logger)

    if args.test_gestures is not None:
        from misay.acoustic_gestures import AcousticGestureEngine, LocalMicGestureTester

        dur_s = max(5.0, float(args.test_gestures))

        def _print_ev(ev: dict) -> None:
            extra = ""
            if ev.get("interval_ms") is not None:
                extra = f" interval={ev['interval_ms']}ms"
            elif ev.get("duration_ms") is not None:
                extra = f" duration={ev['duration_ms']}ms"
            print(
                f"[GESTURE] {ev.get('label', ev['gesture'])} "
                f"conf={ev['confidence']} peak={ev['peak']} "
                f"cent={ev['centroid_hz']}Hz{extra}",
                flush=True,
            )

        engine = AcousticGestureEngine(
            config={**cfg.acoustic_gestures, "enabled": True},
            input_injector=None,
            on_event=_print_ev,
            logger=logger,
        )
        tester = LocalMicGestureTester(engine, logger=logger)
        try:
            info = tester.start(dry_run=True, max_duration_s=dur_s)
            print(
                f"开始本机麦克风声学手势试玩（采样率 {info['sample_rate']} Hz，持续 {dur_s:.0f}s，Ctrl+C 结束）…\n"
                "试试：轻敲桌面/外壳 2～4 下，或对麦克风吹气。",
                flush=True,
            )
            deadline = time.monotonic() + dur_s
            while time.monotonic() < deadline and tester.is_active:
                time.sleep(0.2)
        except KeyboardInterrupt:
            pass
        finally:
            tester.stop()
            engine.stop()
        return 0

    if args.doppler_devices:
        from misay.doppler_radar import list_doppler_audio_devices

        inv = list_doppler_audio_devices()
        print(f"音频 HostAPI: {inv.get('hostapi') or 'default'}", flush=True)
        print("\n[扬声器 / 输出设备]", flush=True)
        for d in inv.get("outputs", []):
            tags = []
            if d["is_default"]:
                tags.append("默认")
            if d["is_virtual"]:
                tags.append("虚拟")
            if inv.get("auto_output") and inv["auto_output"]["index"] == d["index"]:
                tags.append("自动推荐")
            tag_str = f" [{', '.join(tags)}]" if tags else ""
            print(
                f"  [{d['index']:2d}] {d['name']} ({d['channels']}ch @ {d['default_samplerate']}Hz){tag_str}",
                flush=True,
            )
        print("\n[麦克风 / 输入设备]", flush=True)
        for d in inv.get("inputs", []):
            tags = []
            if d["is_default"]:
                tags.append("默认")
            if d["is_virtual"]:
                tags.append("虚拟")
            if d["is_loopback"]:
                tags.append("回环")
            if inv.get("auto_input") and inv["auto_input"]["index"] == d["index"]:
                tags.append("自动推荐")
            tag_str = f" [{', '.join(tags)}]" if tags else ""
            print(
                f"  [{d['index']:2d}] {d['name']} ({d['channels']}ch @ {d['default_samplerate']}Hz){tag_str}",
                flush=True,
            )
        if not inv.get("has_physical_input"):
            print(
                "\n[提示] 当前未检测到可用物理麦克风（上述均为虚拟/回环设备）。"
                "请插入物理麦克风后再运行 --doppler-sweep / --test-doppler。",
                flush=True,
            )
        return 0

    if args.doppler_sweep or args.test_doppler is not None:
        from misay.doppler_radar import DopplerRadarEngine, DopplerRadarRunner
        from misay.input_injector import InputInjector

        injector = None
        if args.test_doppler is not None and args.doppler_live:
            injector = InputInjector(logger=logger)

        def _print_doppler_ev(ev: dict) -> None:
            lag = f" lag={ev['lag_ms']:+.0f}ms" if ev.get("lag_ms") is not None else ""
            mode = "DRY" if ev.get("dry_run") else "EXEC"
            print(
                f"\n[DOPPLER:{mode}] {ev.get('label', ev['gesture'])} "
                f"conf={ev['confidence']:.2f} L_snr={ev['left_snr_db']:.1f}dB "
                f"R_snr={ev['right_snr_db']:.1f}dB{lag}",
                flush=True,
            )

        def _bar(val: float, width: int = 8) -> str:
            n = int(round(max(0.0, min(1.0, float(val))) * width))
            return "#" * n + "." * (width - n)

        def _print_telemetry(m: dict) -> None:
            cal = " [校准中]" if m.get("calibrating") else ""
            st = "双声道" if m.get("stereo_ok") else "弱载波"
            line = (
                f"\rL({m['freq_left']/1000:.1f}k {m['left_snr_db']:4.1f}dB) "
                f"[-{_bar(m['left_down'], 6)}|{_bar(m['left_up'], 6)}+]  "
                f"R({m['freq_right']/1000:.1f}k {m['right_snr_db']:4.1f}dB) "
                f"[-{_bar(m['right_down'], 6)}|{_bar(m['right_up'], 6)}+]  {st}{cal}   "
            )
            print(line, end="", flush=True)

        d_engine = DopplerRadarEngine(
            config=cfg.doppler_radar,
            input_injector=injector,
            on_event=_print_doppler_ev,
            on_telemetry=_print_telemetry if args.test_doppler is not None else None,
            logger=logger,
        )
        d_runner = DopplerRadarRunner(d_engine, logger=logger)
        try:
            if args.doppler_sweep:
                print("正在扫描 17.6–20.4 kHz 左右声道扬声器→麦克风高频响应（约 3 秒）…", flush=True)
                res = d_runner.run_sweep(
                    input_device=args.doppler_in,
                    output_device=args.doppler_out,
                )
                print(
                    f"输入设备: {res['input_device']}\n"
                    f"输出设备: {res['output_device']} ({res['output_channels']}ch @ {res['sample_rate']}Hz)\n",
                    flush=True,
                )
                print(f"{'频率(Hz)':>8} | {'左声道 SNR':>10} | {'右声道 SNR':>10}", flush=True)
                print("-" * 36, flush=True)
                for fk in res["left_snr_db"]:
                    ls = res["left_snr_db"][fk]
                    rs = res["right_snr_db"].get(fk, 0.0)
                    print(f"{int(fk):>8d} | {ls:>7.1f} dB | {rs:>7.1f} dB", flush=True)
                print(
                    f"\n推荐载波组合: 左 {res['recommended_freq_left']:.0f} Hz / 右 {res['recommended_freq_right']:.0f} Hz "
                    f"(stereo_ready={res['stereo_ready']})",
                    flush=True,
                )
                if args.test_doppler is None:
                    return 0
                d_engine.configure(
                    {
                        **cfg.doppler_radar,
                        "freq_left": res["recommended_freq_left"],
                        "freq_right": res["recommended_freq_right"],
                    }
                )

            dur_s = max(5.0, float(args.test_doppler))
            info = d_runner.start(
                dry_run=not args.doppler_live,
                max_duration_s=dur_s,
                input_device=args.doppler_in,
                output_device=args.doppler_out,
            )
            print(
                f"双频超声波多普勒手势雷达已启动（左 {info['freq_left']:.0f} Hz / 右 {info['freq_right']:.0f} Hz，"
                f"扬声器: {info['output_device']}，麦克风: {info['input_device']}，"
                f"{info['output_channels']}ch @ {info['sample_rate']} Hz，持续 {dur_s:.0f}s，Ctrl+C 结束）\n"
                "提示：手掌距屏幕/扬声器 10–35cm，试试「左→右挥」「右→左挥」「前推」「后拉」。"
                "（家里若有猫狗请勿长时间开启）",
                flush=True,
            )
            deadline = time.monotonic() + dur_s
            while time.monotonic() < deadline and d_runner.is_active:
                time.sleep(0.2)
            print("", flush=True)
        except KeyboardInterrupt:
            print("", flush=True)
        except Exception as exc:
            print(f"\n[DOPPLER ERROR] {exc}", file=sys.stderr, flush=True)
            return 1
        finally:
            d_runner.stop()
            d_engine.stop()
        return 0

    mutex = acquire_single_instance_mutex()
    if mutex is None:
        logger.info("Another instance of misay is already running.")
        if not args.minimized and not console_mode:
            from misay.web_server import focus_existing_instance, open_app_window, ping_existing_instance

            if not focus_existing_instance():
                existing_url = ping_existing_instance()
                if existing_url:
                    open_app_window(existing_url, logger=logger)
        return 0

    logger.info(
        "Starting misay v%s (frozen=%s, preset=%s, key_map=%s, minimized=%s)",
        __version__,
        is_frozen(),
        cfg.voice_preset,
        cfg.enable_key_mapping,
        args.minimized,
    )

    from misay.acoustic_gestures import AcousticGestureEngine
    from misay.air_mouse import SemanticAirMouseController
    from misay.air_mouse_overlay import create_air_mouse_overlay
    from misay.audio_bridge import VirtualMicBridge
    from misay.ble_remote import BleRemoteBridge
    from misay.input_injector import InputInjector
    from misay.power_monitor import SystemPowerMonitor

    injector = InputInjector(
        logger=logger,
        auto_focus_after_switch=cfg.auto_focus_after_switch,
        focus_rules=cfg.focus_rules,
    )
    air_mouse = SemanticAirMouseController(
        config=cfg.air_mouse,
        focus_helper=injector._focus_helper,
        mouse_driver=injector,
        overlay=create_air_mouse_overlay(logger=logger),
        logger=logger,
    )
    injector.set_air_mouse(air_mouse)
    acoustic_engine = AcousticGestureEngine(
        config=cfg.acoustic_gestures,
        input_injector=injector,
        logger=logger,
    )
    audio_bridge: Optional[VirtualMicBridge] = None
    audio_holder: dict[str, Optional[VirtualMicBridge]] = {"bridge": None}
    web_server = None
    power_monitor: Optional[SystemPowerMonitor] = None
    try:
        if args.inspect_keys is None:
            try:
                audio_bridge = VirtualMicBridge(
                    device_substring=cfg.audio_device_substring,
                    gain=cfg.audio_gain,
                    logger=logger,
                    on_pcm_16k=lambda pcm: acoustic_engine.feed_pcm_16k(pcm, source="remote"),
                )
                audio_holder["bridge"] = audio_bridge
            except Exception as exc:
                logger.warning("VirtualMicBridge unavailable at startup (install via Setup Wizard): %r", exc)

        if args.inspect_keys is not None:
            ble = BleRemoteBridge(
                config=cfg,
                audio_bridge=None,
                input_injector=injector,
                inspect_keys=True,
                logger=logger,
            )
            asyncio.run(ble.run_forever(max_runtime_sec=float(args.inspect_keys)))
            return 0

        if args.headless:
            ble = BleRemoteBridge(
                config=cfg,
                audio_bridge=audio_bridge,
                input_injector=injector,
                acoustic_engine=acoustic_engine,
                logger=logger,
            )
            power_monitor = SystemPowerMonitor(
                on_suspend=lambda: ble.pause_for_driver_change(timeout=1.5),
                on_resume=ble.resume_after_driver_change,
                on_shutdown=ble.request_stop,
                logger=logger,
            )
            injector.set_display_state_provider(lambda: power_monitor.display_state)
            injector.set_display_hwnd_provider(lambda: power_monitor.hwnd)
            power_monitor.start()
            asyncio.run(ble.run_forever())
            return 0

        # Tray + Local Web Control Panel mode
        from misay.tray_app import MisayTrayApp
        from misay.web_server import ControlPanelServer, open_app_window

        # Cache autostart state ONCE at startup (never touch Task Scheduler inside tray callbacks!).
        autostart_cache = {"enabled": autostart_status()}

        def get_autostart_cached() -> bool:
            return autostart_cache["enabled"]

        def set_autostart_live(enabled: bool) -> bool:
            if enabled:
                install_autostart()
            else:
                remove_autostart()
            autostart_cache["enabled"] = enabled
            return enabled

        tray_holder = {}
        web_holder = {}

        def _on_state(st):
            app = tray_holder.get("app")
            if app is not None:
                app.on_state_change(st)
            ws = web_holder.get("server")
            if ws is not None:
                ws.broadcast_state()

        def _on_raw_key(token: str, pressed: bool, raw_hex: str):
            ws = web_holder.get("server")
            if ws is not None:
                ws.broadcast_raw_key(token, pressed, raw_hex)

        ble = BleRemoteBridge(
            config=cfg,
            audio_bridge=audio_bridge,
            input_injector=injector,
            on_state_change=_on_state,
            on_raw_key=_on_raw_key,
            acoustic_engine=acoustic_engine,
            logger=logger,
        )

        def _sync_ui_from_cfg():
            app = tray_holder.get("app")
            if app is not None:
                app._schedule_menu_refresh(0.2)
            ws = web_holder.get("server")
            if ws is not None:
                ws.broadcast_state()

        def _on_audio_bridge_updated(new_bridge) -> None:
            audio_holder["bridge"] = new_bridge
            if new_bridge is not None and hasattr(new_bridge, "set_pcm_16k_callback"):
                new_bridge.set_pcm_16k_callback(
                    lambda pcm: acoustic_engine.feed_pcm_16k(pcm, source="remote")
                )
            app = tray_holder.get("app")
            if app is not None and hasattr(app, "set_audio_bridge"):
                app.set_audio_bridge(new_bridge)

        web_server = ControlPanelServer(
            config=cfg,
            audio_bridge=audio_bridge,
            ble_bridge=ble,
            input_injector=injector,
            get_autostart=get_autostart_cached,
            set_autostart=set_autostart_live,
            on_config_changed=_sync_ui_from_cfg,
            on_audio_bridge_updated=_on_audio_bridge_updated,
            acoustic_engine=acoustic_engine,
            air_mouse=air_mouse,
            logger=logger,
        )
        web_server.start()
        web_holder["server"] = web_server

        app = MisayTrayApp(
            config=cfg,
            audio_bridge=audio_bridge,
            ble_bridge=ble,
            open_panel=lambda: open_app_window(web_server.url, logger=logger),
            get_autostart=get_autostart_cached,
            set_autostart=set_autostart_live,
            on_config_changed=_sync_ui_from_cfg,
            air_mouse=air_mouse,
            logger=logger,
        )
        tray_holder["app"] = app

        def _on_air_mouse_state(_st):
            app_obj = tray_holder.get("app")
            if app_obj is not None:
                app_obj._schedule_menu_refresh(0.15)
            ws = web_holder.get("server")
            if ws is not None:
                ws.broadcast_state()

        air_mouse.on_state_change = _on_air_mouse_state

        worker_holder: dict[str, Optional[threading.Thread]] = {"thread": None}

        def _on_power_shutdown() -> None:
            ble.request_stop()
            w = worker_holder.get("thread")
            if w is not None and w.is_alive():
                w.join(timeout=1.2)
            app_obj = tray_holder.get("app")
            if app_obj is not None:
                try:
                    app_obj.icon.stop()
                except Exception:
                    pass

        power_monitor = SystemPowerMonitor(
            on_suspend=lambda: ble.pause_for_driver_change(timeout=1.5),
            on_resume=ble.resume_after_driver_change,
            on_shutdown=_on_power_shutdown,
            logger=logger,
        )
        injector.set_display_state_provider(lambda: power_monitor.display_state)
        injector.set_display_hwnd_provider(lambda: power_monitor.hwnd)
        power_monitor.start()

        def _ble_worker():
            try:
                asyncio.run(ble.run_forever())
            except Exception as exc:
                logger.exception("BLE worker crashed: %r", exc)

        worker = threading.Thread(target=_ble_worker, name="misay-ble", daemon=True)
        worker_holder["thread"] = worker
        on_ready = (lambda: open_app_window(web_server.url, logger=logger)) if not args.minimized else None
        app.run(worker, on_ready=on_ready)
        return 0
    finally:
        if power_monitor is not None:
            power_monitor.stop()
        if web_server is not None:
            web_server.stop()
        air_mouse.stop()
        acoustic_engine.stop()
        injector.release_all_held()
        active_audio = audio_holder.get("bridge")
        if active_audio is not None:
            active_audio.close()
        release_mutex(mutex)


if __name__ == "__main__":
    raise SystemExit(main())
