import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QProcess, QSettings, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QPlainTextEdit

import app
import windows_startup
from codex_check import CodexProbe
from scroll_fade import ScrollFade


QT = QApplication.instance() or QApplication([])
QT.setQuitOnLastWindowClosed(False)


def wait_for(predicate, seconds=3):
    deadline = time.monotonic() + seconds
    while not predicate() and time.monotonic() < deadline:
        QTest.qWait(10)
    if not predicate():
        raise AssertionError("Le signal attendu n'est pas arrivé.")


class WindowsLauncherTests(unittest.TestCase):
    def test_launch_activates_the_pending_build_before_starting_companion(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "companion.exe"
            pending = windows_startup.pending_executable(executable)
            executable.write_bytes(b"old build")
            pending.write_bytes(b"new build")

            def launch(command, *, cwd):
                self.assertEqual(executable.read_bytes(), b"new build")
                self.assertFalse(pending.exists())
                self.assertEqual(command, [str(executable), "--show"])
                self.assertEqual(cwd, executable.parent)

            with patch.object(windows_startup, "STARTUP_EXECUTABLE", executable), patch.object(sys, "argv", ["launcher", "--show"]):
                with patch.object(windows_startup.subprocess, "Popen", side_effect=launch) as start:
                    windows_startup.main()
            start.assert_called_once()

    def test_locked_executable_keeps_the_update_for_the_next_launch(self):
        with tempfile.TemporaryDirectory() as directory:
            executable = Path(directory) / "companion.exe"
            pending = windows_startup.pending_executable(executable)
            executable.write_bytes(b"old build")
            pending.write_bytes(b"new build")

            with patch.object(windows_startup.os, "replace", side_effect=PermissionError):
                self.assertFalse(windows_startup.activate_pending_executable(executable))
            self.assertEqual(executable.read_bytes(), b"old build")
            self.assertEqual(pending.read_bytes(), b"new build")
            self.assertTrue(windows_startup.activate_pending_executable(executable))
            self.assertTrue(windows_startup.activate_pending_executable(executable))
            self.assertEqual(executable.read_bytes(), b"new build")
            self.assertFalse(pending.exists())


class StartupTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.settings = QSettings(str(Path(self.temp.name) / "settings.ini"), QSettings.IniFormat)
        self.settings.setValue("language", "fr")
        self.settings_patch = patch.object(app, "QSettings", return_value=self.settings)
        self.settings_patch.start()
        self.windows = []

    def tearDown(self):
        for window in self.windows:
            window._shutdown()
            window.close()
            window.deleteLater()
        QT.processEvents()
        self.settings_patch.stop()
        self.temp.cleanup()

    def window(self):
        with patch.object(app.AppServerClient, "launch"):
            window = app.MainWindow(Path(self.temp.name))
            QT.processEvents()
        self.windows.append(window)
        return window

    def test_missing_codex_opens_setup_without_error_dialog(self):
        window = self.window()
        with patch.object(app, "find_codex", return_value=None), patch.object(app.QMessageBox, "critical") as dialog:
            window.client.launch()
        self.assertTrue(window.isVisible())
        self.assertFalse(window.setup_panel.isHidden())
        self.assertIn("introuvable", window.setup_message.text())
        self.assertFalse(window.input.isEnabled())
        self.assertTrue(window.retry_codex_button.isEnabled())
        self.assertTrue(window.choose_codex_button.isEnabled())
        self.assertGreaterEqual(window.setup_title.height(), window.setup_title.fontMetrics().height())
        self.assertGreaterEqual(window.install_codex_button.height(), 30)
        dialog.assert_not_called()

    def test_protocol_error_and_timeout_offer_recovery(self):
        window = self.window()
        window.client._handle_message({"id": 1, "error": {"code": -32601, "message": "Method not found"}})
        self.assertIn("compatibilité", window.setup_message.text())
        window.client._startup_timer.start(10)
        wait_for(lambda: "ne répond pas" in window.setup_message.text())
        self.assertFalse(window.input.isEnabled())

    def test_login_is_offered_and_setup_closes_when_ready(self):
        window = self.window()
        window.client.codex_version = "0.169.1"
        window.client._preferred_codex = "C:/installation/codex.exe"
        with patch.object(window.client, "state", return_value=QProcess.Running):
            window.client._account_response({"account": None, "requiresOpenaiAuth": True})
            self.assertFalse(window.setup_login_button.isHidden())
            self.assertTrue(window.setup_login_button.isEnabled())
            self.assertFalse(window.client._startup_timer.isActive())
            self.assertEqual(self.settings.value("codex_path"), "C:/installation/codex.exe")
            window.client.thread_id = "fixture"
            window._thread_ready()
            self.assertTrue(window.setup_panel.isHidden())
            self.assertTrue(window.input.isEnabled())

    def test_account_menu_shows_the_identity_and_remaining_quota_windows(self):
        window = self.window()
        client = window.client
        account = {"type": "chatgpt", "name": "Camille Exemple", "email": "person@example.test", "planType": "plus"}
        with patch.object(client, "state", return_value=QProcess.Running), patch.object(client, "_write") as write:
            client._account_response({"account": account})
        self.assertEqual(window.account_button.text(), "person@example.test")
        self.assertEqual(window.account_button.accessibleName(), "person@example.test")
        self.assertEqual(window.account_action.text(), "person@example.test · plus")
        self.assertEqual(window.quota_actions[0].text(), "Chargement des quotas…")
        icon_size = window.account_button.iconSize()
        pending_icon = window.account_button.icon().pixmap(icon_size).toImage()
        request = next(call.args[0] for call in write.call_args_list if call.args[0]["method"] == "account/rateLimits/read")
        codex = {"limitId": "codex", "primary": {"windowDurationMins": 300, "usedPercent": 24, "resetsAt": 1795806000},
                 "secondary": {"windowDurationMins": 10080, "usedPercent": 11}}
        client._handle_message({"id": request["id"], "result": {
            "rateLimits": codex,
            "rateLimitsByLimitId": {"codex": codex, "extra": {"limitName": "Extra", "primary": {"usedPercent": 125}}},
        }})
        first, second, extra = [action.text() for action in window.quota_actions]
        self.assertIn("5 h · 76 % restants · Réinitialisation le ", first)
        self.assertEqual(second, "7 j · 89 % restants")
        self.assertEqual(extra, "Extra · Quota principal · 0 % restants")
        self.assertIn("person@example.test", window.account_button.toolTip())
        self.assertIn(first, window.account_button.toolTip())
        self.assertIn(second, window.account_button.accessibleDescription())
        quota_icon = window.account_button.icon().pixmap(icon_size).toImage()
        self.assertNotEqual(quota_icon, pending_icon)
        client._handle_message({"method": "account/rateLimits/updated", "params": {"rateLimits": {
            "limitId": "codex", "primary": {"windowDurationMins": 300, "usedPercent": 40},
        }}})
        self.assertEqual([action.text() for action in window.quota_actions],
                         ["5 h · 60 % restants", second, extra])
        self.assertIn("5 h · 60 % restants", window.account_button.toolTip())
        self.assertNotEqual(window.account_button.icon().pixmap(icon_size).toImage(), quota_icon)
        client._account_response({"account": None, "requiresOpenaiAuth": True})
        self.assertNotIn("restants", window.account_button.toolTip())
        self.assertFalse(window.quota_actions)

    def test_quota_failures_and_late_replies_do_not_interrupt_login_or_show_another_account(self):
        window = self.window()
        client = window.client
        with patch.object(client, "state", return_value=QProcess.Running), patch.object(client, "_write") as write:
            client._account_response({"account": {"type": "chatgpt", "email": "first@example.test"}})
            first = write.call_args_list[0].args[0]["id"]
            client._handle_message({"method": "account/updated", "params": {"authMode": "chatgpt"}})
            client._account_response({"account": {"type": "chatgpt", "email": "second@example.test"}})
            second = write.call_args.args[0]["id"]
        self.assertEqual(window.account_button.text(), "second@example.test")
        self.assertEqual(window.account_action.text(), "second@example.test")
        client._handle_message({"id": first, "result": {"rateLimits": {"primary": {"usedPercent": 10}}}})
        self.assertEqual(window.quota_actions[0].text(), "Chargement des quotas…")
        client._handle_message({"id": second, "error": {"code": -32601, "message": "Method not found"}})
        self.assertEqual(window.quota_actions[0].text(), "Quotas indisponibles")
        self.assertTrue(window.setup_panel.isHidden())
        self.assertTrue(window.login_action.isEnabled())

    def test_retry_rechecks_and_resets_previous_protocol_state(self):
        window = self.window()
        window.client._buffer = b"ancien fragment"
        window.client.thread_id = "ancien"
        window.client._callbacks[1] = lambda _: None
        with patch.object(app, "find_codex", return_value=sys.executable), patch.object(window.client._probe, "check") as probe:
            window._retry_codex(sys.executable)
        probe.assert_called_once_with(sys.executable)
        self.assertEqual(window.client._buffer, b"")
        self.assertFalse(window.client._callbacks)
        self.assertIsNone(window.client.thread_id)
        self.assertFalse(window.input.isEnabled())

    def test_installer_button_opens_official_instructions(self):
        window = self.window()
        with patch.object(app.QDesktopServices, "openUrl") as opened:
            window.install_codex_button.click()
        self.assertEqual(opened.call_args.args[0].toString(), app.CODEX_INSTALL_URL)

    def test_automatic_detection_can_replace_a_stale_manual_path(self):
        window = self.window()
        window.client._preferred_codex = "C:/ancienne-installation/codex.exe"
        with patch.object(app, "find_codex", return_value=sys.executable) as finder, patch.object(window.client._probe, "check"):
            window.detect_codex_button.click()
        finder.assert_called_once_with("")
        self.assertEqual(window.client._preferred_codex, "")


class DiscoveryTests(unittest.TestCase):
    def test_standalone_cli_is_preferred_over_desktop_app_engine(self):
        desktop = "C:/Program Files/WindowsApps/OpenAI.Codex_1/app/resources/codex.exe"
        with tempfile.TemporaryDirectory() as tmp, patch.object(app.shutil, "which", return_value=desktop), patch.object(app, "application_directory", return_value=Path(tmp)/"portable"), patch.dict(os.environ, {"CODEX_HOME": tmp, "LOCALAPPDATA": tmp, "APPDATA": tmp}):
            binary = Path(tmp) / "npm/node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"fixture")
            self.assertEqual(Path(app.find_codex()), binary)

    def test_official_installation_is_found_without_path(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app.shutil, "which", return_value=None), patch.object(app, "application_directory", return_value=Path(tmp)/"portable"), patch.dict(os.environ, {"CODEX_HOME": tmp, "LOCALAPPDATA": tmp}):
            binary = Path(tmp) / "packages/standalone/current/codex.exe"
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"fixture")
            self.assertEqual(Path(app.find_codex()), binary)

    def test_incomplete_npm_install_recovers_its_verified_backup(self):
        desktop = "C:/Program Files/WindowsApps/OpenAI.Codex_1/app/resources/codex.exe"
        with tempfile.TemporaryDirectory() as tmp, patch.object(app.shutil, "which", return_value=desktop), patch.object(app, "application_directory", return_value=Path(tmp)/"portable"), patch.dict(os.environ, {"CODEX_HOME": tmp, "LOCALAPPDATA": tmp, "APPDATA": tmp}):
            parent = Path(tmp) / "npm/node_modules/@openai"
            suffix = "node_modules/@openai/codex-win32-x64/vendor/x86_64-pc-windows-msvc/bin/codex.exe"
            backup = parent / ".codex-Ab123xyz"
            binary = backup / suffix
            binary.parent.mkdir(parents=True)
            binary.write_bytes(b"fixture")
            (backup / "package.json").write_text('{"name":"@openai/codex","version":"0.153.4"}', encoding="utf-8")
            expected = parent / "codex" / suffix
            self.assertEqual(Path(app.find_codex()), binary)
            self.assertEqual(Path(app.find_codex(str(expected))), binary)
            self.assertEqual(app.codex_npm_prefix(str(binary)), Path(tmp) / "npm")
            expected.parent.mkdir(parents=True)
            expected.write_bytes(b"fixture")
            self.assertEqual(Path(app.find_codex()), expected)

    def test_explicit_missing_path_does_not_launch_another_installation(self):
        with tempfile.TemporaryDirectory() as tmp, patch.object(app.shutil, "which") as which:
            self.assertIsNone(app.find_codex(str(Path(tmp)/"absent.exe")))
            which.assert_not_called()


class ProbeTests(unittest.TestCase):
    def test_non_codex_binary_is_rejected(self):
        probe = CodexProbe()
        failures = []
        probe.failed.connect(failures.append)
        probe.check(sys.executable)
        wait_for(lambda: bool(failures))
        self.assertIn("pas un moteur Codex", failures[0])
        self.assertEqual(probe.process.state(), QProcess.NotRunning)

    def test_missing_executable_reports_one_failure(self):
        probe = CodexProbe()
        failures = []
        probe.failed.connect(failures.append)
        probe.check(str(Path(tempfile.gettempdir()) / "companion-codex-not-present.exe"))
        wait_for(lambda: bool(failures))
        QTest.qWait(30)
        self.assertEqual(len(failures), 1)

    def test_stalled_probe_is_killed_on_timeout(self):
        probe = CodexProbe()
        failures = []
        probe.failed.connect(failures.append)
        probe.TIMEOUT_MS = 100
        start = probe.process.start
        def start_sleeper():
            probe.process.setArguments(["-c", "import time; time.sleep(20)"])
            start()
        with patch.object(probe.process, "start", side_effect=start_sleeper):
            probe.check(sys.executable)
        wait_for(lambda: bool(failures))
        self.assertIn("ne répond pas", failures[0])
        self.assertEqual(probe.process.state(), QProcess.NotRunning)


class ScrollFadeTests(unittest.TestCase):
    def test_edges_follow_scroll_position_and_disappear_without_overflow(self):
        editor = QPlainTextEdit()
        editor.resize(320, 130)
        fade = ScrollFade(editor, "#333333")
        editor.setPlainText("\n".join(f"Ligne {i}" for i in range(60)))
        editor.show()
        QTest.qWait(30)
        bar = editor.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.minimum())
        self.assertTrue(fade.top.isHidden())
        self.assertFalse(fade.bottom.isHidden())
        bar.setValue(bar.maximum() // 2)
        self.assertFalse(fade.top.isHidden())
        self.assertFalse(fade.bottom.isHidden())
        bar.setValue(bar.maximum())
        self.assertFalse(fade.top.isHidden())
        self.assertTrue(fade.bottom.isHidden())
        self.assertTrue(fade.top.testAttribute(Qt.WA_TransparentForMouseEvents))
        editor.setPlainText("Court")
        QTest.qWait(10)
        self.assertTrue(fade.top.isHidden())
        self.assertTrue(fade.bottom.isHidden())
        editor.close()
        editor.deleteLater()


if __name__ == "__main__":
    unittest.main()
