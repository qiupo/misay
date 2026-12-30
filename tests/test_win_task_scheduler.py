"""Unit and contract tests for Windows Task Scheduler COM helper and safe fallbacks."""

from __future__ import annotations

import ctypes
import io
import os
import subprocess
import unittest
from pathlib import Path
from unittest import mock

from misay import main as main_mod
from misay import win_task_scheduler as wts

ROOT = Path(__file__).resolve().parent.parent


def _cp(returncode: int, stdout: str = "", stderr: str = "") -> subprocess.CompletedProcess:
    return subprocess.CompletedProcess(args=[], returncode=returncode, stdout=stdout, stderr=stderr)


class TestComStructLayouts(unittest.TestCase):
    def test_guid_from_str_matches_windows_le_bytes(self):
        g_clsid = wts._GUID.from_str(wts.CLSID_TASK_SCHEDULER)
        self.assertEqual(
            bytes(g_clsid),
            bytes.fromhex("9f36870fe5a4fc4cbd3e73e6154572dd"),
        )
        g_iid = wts._GUID.from_str(wts.IID_ITASK_SERVICE)
        self.assertEqual(
            bytes(g_iid),
            bytes.fromhex("c7a4ab2fa94d1340969720cc3fd40f85"),
        )

    def test_variant_size_matches_pointer_width(self):
        expected = 24 if ctypes.sizeof(ctypes.c_void_p) == 8 else 16
        self.assertEqual(ctypes.sizeof(wts._VARIANT), expected)


class TestWinTaskSchedulerFallbacks(unittest.TestCase):
    def test_query_com_true_skips_subprocesses(self):
        with (
            mock.patch.object(wts, "_com_task_exists", return_value=True) as m_com,
            mock.patch.object(wts, "_schtasks_query") as m_sch,
            mock.patch.object(wts, "_powershell_query") as m_ps,
        ):
            self.assertTrue(wts.win_task_exists("MisayRemoteBridge"))
        m_com.assert_called_once_with("MisayRemoteBridge")
        m_sch.assert_not_called()
        m_ps.assert_not_called()

    def test_query_com_false_skips_subprocesses(self):
        with (
            mock.patch.object(wts, "_com_task_exists", return_value=False) as m_com,
            mock.patch.object(wts, "_schtasks_query") as m_sch,
            mock.patch.object(wts, "_powershell_query") as m_ps,
        ):
            self.assertFalse(wts.win_task_exists("MisayRemoteBridge"))
        m_com.assert_called_once_with("MisayRemoteBridge")
        m_sch.assert_not_called()
        m_ps.assert_not_called()

    def test_com_task_exists_treats_missing_hresult_as_false(self):
        for hr_val in (wts.HRESULT_FILE_NOT_FOUND, wts.HRESULT_PATH_NOT_FOUND):
            signed_hr = hr_val - 0x100000000
            fake_oleaut = mock.MagicMock()
            fake_oleaut.SysAllocString.return_value = 1234
            fake_folder = ctypes.c_void_p(5678)

            @mock.patch.object(wts, "_open_root_folder")
            @mock.patch.object(wts, "_vtable_fn")
            def _run(m_vt, m_open):
                m_open.return_value.__enter__.return_value = (fake_oleaut, fake_folder)
                m_vt.return_value = lambda *_args: signed_hr
                self.assertFalse(wts._com_task_exists("MisayMissing"))
                fake_oleaut.SysFreeString.assert_called_once_with(1234)

            _run()

    def test_query_falls_back_to_powershell_when_com_and_schtasks_fail(self):
        def _fake_run(cmd, **kwargs):
            if cmd[0] == "schtasks.exe":
                return _cp(4294967295, "", "")
            self.assertEqual(cmd[0], "powershell.exe")
            self.assertEqual(kwargs["env"]["MISAY_TASK_NAME"], "MisayRemoteBridge")
            self.assertNotIn("MisayRemoteBridge", " ".join(cmd))
            return _cp(0, "ENABLED\r\n", "")

        with (
            mock.patch.object(wts, "_com_task_exists", side_effect=OSError("COM down")),
            mock.patch.object(wts, "run_hidden", side_effect=_fake_run) as m_run,
        ):
            self.assertTrue(wts.win_task_exists("MisayRemoteBridge"))
        self.assertEqual(m_run.call_count, 2)

        def _fake_run_disabled(cmd, **kwargs):
            if cmd[0] == "schtasks.exe":
                return _cp(4294967295, "", "")
            return _cp(0, "DISABLED\r\n", "")

        with (
            mock.patch.object(wts, "_com_task_exists", side_effect=OSError("COM down")),
            mock.patch.object(wts, "run_hidden", side_effect=_fake_run_disabled),
        ):
            self.assertFalse(wts.win_task_exists("MisayRemoteBridge"))

    def test_query_schtasks_rc1_with_output_is_definitive_false(self):
        with (
            mock.patch.object(wts, "_com_task_exists", side_effect=OSError("COM down")),
            mock.patch.object(
                wts,
                "run_hidden",
                return_value=_cp(1, "", "ERROR: The system cannot find the file specified."),
            ) as m_run,
        ):
            self.assertFalse(wts.win_task_exists("MisayRemoteBridge"))
        m_run.assert_called_once()

    def test_register_com_success_skips_fallbacks(self):
        with (
            mock.patch.object(wts, "_com_register_task_xml") as m_com,
            mock.patch.object(wts, "_schtasks_register_xml") as m_sch,
            mock.patch.object(wts, "_powershell_register_xml") as m_ps,
        ):
            wts.win_register_task_xml("MisayRemoteBridge", "<Task/>")
        m_com.assert_called_once_with("MisayRemoteBridge", "<Task/>")
        m_sch.assert_not_called()
        m_ps.assert_not_called()

    def test_register_falls_back_to_powershell_and_cleans_temp_xml(self):
        seen_paths: list[Path] = []

        def _fake_run(cmd, **kwargs):
            if cmd[0] == "schtasks.exe":
                xml_path = Path(cmd[cmd.index("/xml") + 1])
                seen_paths.append(xml_path)
                self.assertTrue(xml_path.exists())
                return _cp(4294967295, "", "")
            self.assertEqual(cmd[0], "powershell.exe")
            env = kwargs["env"]
            self.assertEqual(env["MISAY_TASK_NAME"], "MisayRemoteBridge")
            xml_path = Path(env["MISAY_TASK_XML"])
            seen_paths.append(xml_path)
            self.assertTrue(xml_path.exists())
            self.assertNotIn("MisayRemoteBridge", " ".join(cmd))
            self.assertIn("<Task/>", xml_path.read_text(encoding="utf-16"))
            return _cp(0, "", "")

        with (
            mock.patch.object(wts, "_com_register_task_xml", side_effect=OSError("COM down")),
            mock.patch.object(wts, "run_hidden", side_effect=_fake_run),
        ):
            wts.win_register_task_xml("MisayRemoteBridge", "<Task/>")

        self.assertEqual(len(seen_paths), 2)
        for p in seen_paths:
            self.assertFalse(p.exists())

    def test_delete_com_success_and_idempotent_missing(self):
        with (
            mock.patch.object(wts, "_com_delete_task") as m_com,
            mock.patch.object(wts, "_schtasks_delete") as m_sch,
            mock.patch.object(wts, "_powershell_delete") as m_ps,
        ):
            wts.win_delete_task("MisayRemoteBridge")
        m_com.assert_called_once_with("MisayRemoteBridge")
        m_sch.assert_not_called()
        m_ps.assert_not_called()

        signed_hr = wts.HRESULT_FILE_NOT_FOUND - 0x100000000
        fake_oleaut = mock.MagicMock()
        fake_oleaut.SysAllocString.return_value = 4321
        fake_folder = ctypes.c_void_p(8765)
        with (
            mock.patch.object(wts, "_open_root_folder") as m_open,
            mock.patch.object(wts, "_vtable_fn", return_value=lambda *_args: signed_hr),
        ):
            m_open.return_value.__enter__.return_value = (fake_oleaut, fake_folder)
            wts._com_delete_task("MisayMissing")
        fake_oleaut.SysFreeString.assert_called_once_with(4321)

    def test_delete_falls_back_to_powershell_when_com_and_schtasks_fail(self):
        def _fake_run(cmd, **kwargs):
            if cmd[0] == "schtasks.exe":
                return _cp(4294967295, "", "")
            self.assertEqual(cmd[0], "powershell.exe")
            self.assertEqual(kwargs["env"]["MISAY_TASK_NAME"], "MisayRemoteBridge")
            self.assertNotIn("MisayRemoteBridge", " ".join(cmd))
            return _cp(0, "", "")

        with (
            mock.patch.object(wts, "_com_delete_task", side_effect=OSError("COM down")),
            mock.patch.object(wts, "run_hidden", side_effect=_fake_run) as m_run,
        ):
            wts.win_delete_task("MisayRemoteBridge")
        self.assertEqual(m_run.call_count, 2)


class TestCurrentWindowsUser(unittest.TestCase):
    def test_prefers_in_process_get_username_ex(self):
        with (
            mock.patch.object(wts, "_get_username_ex_sam", return_value=r"PO\Administrator"),
            mock.patch.object(wts, "check_output_hidden") as m_who,
        ):
            self.assertEqual(wts.get_current_windows_user(), r"PO\Administrator")
        m_who.assert_not_called()

    def test_falls_back_to_env_without_whoami(self):
        with (
            mock.patch.object(wts, "_get_username_ex_sam", side_effect=OSError("no secur32")),
            mock.patch.dict(os.environ, {"USERDOMAIN": "MYPC", "USERNAME": "Alice"}, clear=False),
            mock.patch.object(wts, "check_output_hidden") as m_who,
        ):
            self.assertEqual(wts.get_current_windows_user(), r"MYPC\Alice")
        m_who.assert_not_called()


class TestAutostartCliErrorHandling(unittest.TestCase):
    def test_cli_flags_catch_errors_and_return_1(self):
        cases = (
            ("--autostart-status", "autostart_status"),
            ("--install-autostart", "install_autostart"),
            ("--remove-autostart", "remove_autostart"),
        )
        for flag, fn_name in cases:
            stderr_buf = io.StringIO()
            with (
                mock.patch("misay.ui_window.set_windows_app_user_model_id"),
                mock.patch.object(main_mod, fn_name, side_effect=RuntimeError(f"boom-{flag}")),
                mock.patch.object(main_mod, "_log_autostart_cli_error") as m_log,
                mock.patch("sys.stderr", stderr_buf),
            ):
                rc = main_mod.main([flag])
            self.assertEqual(rc, 1)
            self.assertIn("AUTOSTART_ERROR:", stderr_buf.getvalue())
            self.assertIn(f"boom-{flag}", stderr_buf.getvalue())
            m_log.assert_called_once()

    def test_cli_install_autostart_success(self):
        stdout_buf = io.StringIO()
        with (
            mock.patch("misay.ui_window.set_windows_app_user_model_id"),
            mock.patch.object(main_mod, "install_autostart") as m_install,
            mock.patch("sys.stdout", stdout_buf),
        ):
            rc = main_mod.main(["--install-autostart"])
        self.assertEqual(rc, 0)
        self.assertIn("AUTOSTART_INSTALLED", stdout_buf.getvalue())
        m_install.assert_called_once()


class TestPackagingContracts(unittest.TestCase):
    def test_installer_uses_com_instead_of_schtasks(self):
        iss_text = (ROOT / "packaging" / "misay_installer.iss").read_text(encoding="utf-8")
        self.assertNotIn("schtasks.exe", iss_text.lower())
        self.assertIn("CreateOleObject('Schedule.Service')", iss_text)
        self.assertIn("procedure DeleteMisayScheduledTask();", iss_text)
        self.assertIn("function PrepareToInstall", iss_text)
        self.assertIn("procedure CurUninstallStepChanged", iss_text)
        self.assertGreaterEqual(iss_text.count("DeleteMisayScheduledTask();"), 2)

    def test_pyinstaller_spec_includes_win_task_scheduler(self):
        spec_text = (ROOT / "packaging" / "misay.spec").read_text(encoding="utf-8")
        self.assertIn('"misay.win_task_scheduler"', spec_text)


if __name__ == "__main__":
    unittest.main()
