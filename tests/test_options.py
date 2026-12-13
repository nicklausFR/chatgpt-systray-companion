import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import base64
import hashlib
import tempfile
import threading
import time
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

from PySide6.QtCore import QDateTime, QSettings, QTimer
from PySide6.QtGui import QColor
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialogButtonBox, QMessageBox

import app
from codex_check import CodexArchive, CodexRelease, CodexUpdates


QT = QApplication.instance() or QApplication([])
QT.setQuitOnLastWindowClosed(False)


class OptionsTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.settings_path = self.root / "settings.ini"
        self.settings = QSettings(str(self.settings_path), QSettings.IniFormat)
        self.settings_patch = patch.object(app, "QSettings", return_value=self.settings)
        self.settings_patch.start()
        with patch.object(app.AppServerClient, "launch"):
            self.window = app.MainWindow(self.root)
        self.client = self.window.client
        self.client.thread_id = "same-thread"
        self.window._thread_ready()
        self.window._set_status("Prêt")
        self.window.show()

    def tearDown(self):
        self.window._shutdown()
        self.window.close()
        self.window.deleteLater()
        QT.processEvents()
        self.settings_patch.stop()
        self.temp.cleanup()

    def test_instructions_survive_relaunch_as_utf8_text(self):
        text = "Réponds en français.\nPrivilégie les réponses courtes."
        self.client.set_custom_instructions(text)
        stored = QSettings(str(self.settings_path), QSettings.IniFormat)
        self.assertEqual(stored.value("custom_instructions"), text)
        other = app.AppServerClient(self.root)
        self.assertEqual(other.custom_instructions, text)
        other.shutdown()

    def send_input(self, question="Bonjour"):
        with patch.object(self.client, "_request") as request:
            self.client.send_message(question)
        self.assertEqual(request.call_args.args[0], "turn/start")
        params = request.call_args.args[1]
        self.assertEqual(params["threadId"], "same-thread")
        return params["input"]

    def test_current_instructions_are_sent_each_turn_and_edits_apply_without_new_chat(self):
        self.client.set_custom_instructions("Réponds en trois lignes.")
        for _index in range(2):
            content = self.send_input()
            self.assertIn("Réponds en trois lignes.", content[0]["text"])
            self.assertEqual(content[-1], {"type": "text", "text": "Bonjour"})
        with patch.object(self.client, "new_thread") as new_thread:
            self.client.set_custom_instructions("Réponds en une phrase.")
            content = self.send_input()
        new_thread.assert_not_called()
        self.assertIn("Réponds en une phrase.", content[0]["text"])
        self.assertNotIn("trois lignes", content[0]["text"])

    def test_clearing_instructions_explicitly_cancels_old_preferences_in_existing_chat(self):
        self.client.set_custom_instructions("Réponds uniquement OUI.")
        self.send_input()
        self.client.set_custom_instructions("  \n  ")
        for _index in range(2):
            content = self.send_input()
            self.assertIn("ont été supprimées", content[0]["text"])
            self.assertNotIn("uniquement OUI", content[0]["text"])

    def test_new_thread_omits_old_preferences_and_client_no_longer_bans_tools(self):
        self.assertNotIn("N'inspecte pas les fichiers", app.CHAT_INSTRUCTIONS)
        self.assertNotIn("n'utilise aucun outil", app.CHAT_INSTRUCTIONS)
        self.client.set_custom_instructions("Anciennes préférences")
        self.send_input()
        self.client.set_custom_instructions("")
        with patch.object(self.client, "_request") as request:
            self.client.new_thread()
        self.assertEqual(request.call_args.args[1]["sandbox"], "workspace-write")
        self.assertNotEqual(Path(request.call_args.args[1]["cwd"]), self.root)
        self.client.thread_id = "same-thread"
        self.assertEqual(len(self.send_input()), 1)

    def edit_dialog(self, text, save):
        observed = []
        def choose():
            dialog = QT.activeModalWidget()
            if isinstance(dialog, app.InstructionsDialog):
                observed.append(True)
                dialog.instructions_editor.setPlainText(text)
                button = QDialogButtonBox.Save if save else QDialogButtonBox.Cancel
                dialog.buttons.button(button).click()
        QTimer.singleShot(20, choose)
        # Avoid a hung test if Qt fails to expose the modal dialog.
        def cancel_visible():
            for widget in QT.topLevelWidgets():
                if isinstance(widget, app.InstructionsDialog) and widget.isVisible():
                    widget.reject()
        guard = QTimer()
        guard.setSingleShot(True)
        guard.timeout.connect(cancel_visible)
        guard.start(1000)
        self.window.instructions_action.trigger()
        guard.stop()
        self.assertTrue(observed)

    def test_options_save_preserves_current_conversation_and_draft(self):
        self.window._append_message("Vous", "Une question", QColor("#aaaaaa"))
        self.window.input.setPlainText("Brouillon")
        with patch.object(self.client, "new_thread") as new_thread:
            self.edit_dialog("Tutoiement, réponses concises.", True)
        new_thread.assert_not_called()
        self.assertEqual(self.client.custom_instructions, "Tutoiement, réponses concises.")
        self.assertIn("Une question", self.window.transcript.toPlainText())
        self.assertEqual(self.window.input.toPlainText(), "Brouillon")

    def test_cancel_does_not_change_saved_instructions_even_during_generation(self):
        self.client.set_custom_instructions("Instructions initiales")
        self.window._set_busy(True)
        self.assertTrue(self.window.options_button.isEnabled())
        self.edit_dialog("Ne pas enregistrer", False)
        self.assertEqual(self.client.custom_instructions, "Instructions initiales")

    def test_options_remain_available_without_codex(self):
        self.client.thread_id = None
        self.window._set_busy(False)
        self.edit_dialog("Utilise le français.", True)
        self.assertEqual(self.client.custom_instructions, "Utilise le français.")

    def test_codex_update_schedule_defaults_to_startup_and_allows_manual_only(self):
        window = self.window
        path = str(self.root / "codex.exe")
        self.client.codex_path = path
        self.client.codex_version = "0.177.4"
        group = window.codex_update_schedule_group
        self.assertIn(window.codex_update_menu.menuAction(), window.options_menu.actions())
        self.assertIn(window.check_codex_update_action, window.codex_update_menu.actions())
        self.assertEqual(group.checkedAction().data(), "startup")
        with patch.object(window.codex_updates, "check") as check:
            window._codex_checked(path, "0.177.4")
            window._codex_checked(path, "0.177.4")
            check.assert_called_once_with(path, "0.177.4")
            check.reset_mock()

            next(action for action in group.actions() if action.data() == "manual").trigger()
            self.assertEqual(self.settings.value("codex_update_schedule"), "manual")
            window._codex_checked(path, "0.177.4")
            check.assert_not_called()
            window.check_codex_update_action.trigger()
            check.assert_called_once_with(path, "0.177.4")

    def test_weekly_update_schedule_uses_the_last_successful_check(self):
        window = self.window
        path = str(self.root / "codex.exe")
        self.client.codex_path = path
        self.client.codex_version = "0.177.4"
        now = QDateTime.currentSecsSinceEpoch()
        self.settings.setValue("codex_update_last_checked", now - 6 * 86400)
        weekly = next(action for action in window.codex_update_schedule_group.actions() if action.data() == "weekly")
        with patch.object(window.codex_updates, "check") as check:
            weekly.trigger()
            check.assert_not_called()
            self.assertTrue(window._weekly_update_timer.isActive())
            self.assertGreater(window._weekly_update_timer.remainingTime(), 23 * 60 * 60 * 1000)
            self.assertEqual(self.settings.value("codex_update_schedule"), "weekly")

            self.settings.setValue("codex_update_last_checked", now - 7 * 86400)
            window._weekly_update_timer.timeout.emit()
            check.assert_called_once_with(path, "0.177.4")
            window._codex_update_checked(path, "0.177.4", CodexRelease("0.177.4"))
            last_checked = self.settings.value("codex_update_last_checked", type=int)
            self.assertGreaterEqual(last_checked, now)
            self.assertEqual(window._weekly_update_timer.interval(), 7 * 86400 * 1000)

            window._codex_update_checked(path, "0.177.4", CodexRelease())
            self.assertEqual(self.settings.value("codex_update_last_checked", type=int), last_checked)
            self.assertEqual(window._weekly_update_timer.interval(), 60 * 60 * 1000)

    def test_recommended_model_uses_the_complete_catalog_at_medium_effort(self):
        older = {"model": "older", "supportedReasoningEfforts": [{"reasoningEffort": "high"}]}
        recommended = {"model": "recommended", "isDefault": True,
                       "supportedReasoningEfforts": [{"reasoningEffort": "low"}, {"reasoningEffort": "medium"}]}
        account = {"account": {"type": "chatgpt"}}
        with patch.object(self.client, "_request") as request:
            self.client._account_response(account)
            self.client._models_response({"data": [older], "nextCursor": "page-two"})
            self.assertEqual(request.call_args.args[1]["cursor"], "page-two")
            self.assertIsNone(self.client._model)
            self.client._models_response({"data": [recommended]})
        self.assertEqual((self.client._model, self.client._effort), ("recommended", "medium"))

        self.client.set_model("older")
        with patch.object(self.client, "_request"):
            self.client._account_response(account)
            self.client._models_response({"data": [older, recommended]})
        self.assertEqual((self.client._model, self.client._effort), ("older", "high"))
        self.client.use_recommended_model()
        self.assertEqual((self.client._model, self.client._effort), ("recommended", "medium"))
        self.assertFalse(self.settings.contains("model"))

    def test_codex_update_runs_only_after_confirmation_and_relaunches_codex(self):
        window = self.window
        path = str(self.root / "codex.exe")
        self.client.codex_path = path
        self.client.codex_version = "0.153.4"
        release = CodexRelease("0.177.4", size=166_000_000)
        window._set_busy(False)
        with patch.object(window.codex_updates, "check") as check:
            window.check_codex_update_action.trigger()
            check.assert_called_once_with(path, "0.153.4")

        with patch.object(window.codex_updates, "install") as install, patch.object(self.client, "shutdown") as shutdown:
            window._set_busy(True)
            window._codex_update_checked(path, "0.153.4", release)
            self.assertIsNone(window._codex_update_dialog)
            window._set_busy(False)
            QT.processEvents()
            dialog = window._codex_update_dialog
            self.assertIn("0.177.4", dialog.text())
            self.assertIn("166", dialog.informativeText())
            install.assert_not_called()
            dialog.button(QMessageBox.Cancel).click()
            install.assert_not_called()
            self.assertTrue(window.setup_update_progress.isHidden())

            with patch.object(window.codex_updates, "check"):
                window.check_codex_update_action.trigger()
            window._codex_update_checked(path, "0.153.4", release)
            dialog = window._codex_update_dialog
            next(button for button in dialog.buttons() if dialog.buttonRole(button) == QMessageBox.AcceptRole).click()
            shutdown.assert_called_once()
            install.assert_called_once_with((path, ["update"]))
            self.assertFalse(window.setup_update_progress.isHidden())
            self.assertEqual(window.setup_update_progress.maximum(), 0)
            self.assertIn("Téléchargement et installation", window.setup_message.text())
            with patch.object(app, "monotonic", return_value=window._codex_update_started_at + 65.5):
                window._update_codex_elapsed()
            self.assertIn("1:05", window.setup_update_elapsed.text())

        window.input.setPlainText("Brouillon")
        with patch.object(self.client, "launch") as launch:
            window.codex_updates.installed.emit(True)
            launch.assert_called_once_with(None)
        self.assertIn("Vérification de la version", window.setup_message.text())
        self.assertFalse(window.setup_update_progress.isHidden())
        window._thread_ready()
        self.assertTrue(window.setup_update_progress.isHidden())
        self.assertFalse(window._codex_update_timer.isActive())
        self.assertEqual(window.input.toPlainText(), "Brouillon")

    def test_npm_download_progress_precedes_shutdown_and_installation(self):
        window = self.window
        archive = CodexArchive("https://registry.npmjs.org/codex.tgz", "fixture", 1000)
        release = CodexRelease("0.177.4", (archive,), archive.size)
        command = ("node.exe", ["npm-cli.js", "install"])
        with patch.object(window.codex_updates, "download") as download, patch.object(window.codex_updates, "install") as install, \
             patch.object(self.client, "shutdown") as shutdown:
            window._install_codex_update("codex.exe", release, command)
            download.assert_called_once_with((archive,))
            shutdown.assert_not_called()
            install.assert_not_called()
            window.codex_updates.download_progress.emit(420, 1000)
            self.assertEqual(window.setup_update_progress.value(), 42)
            self.assertIn("420", window.setup_update_elapsed.text())
            window.codex_updates.downloaded.emit(True)
            self.assertEqual(window.setup_update_progress.maximum(), 0)
            self.assertIn("Installation de Codex", window.setup_message.text())
            shutdown.assert_called_once()
            install.assert_called_once_with(command)

    def test_prerelease_update_switches_to_npm_only_after_success(self):
        window = self.window
        alpha = str(self.root / "preview/codex.exe")
        prefix = self.root / "npm"
        npm = str(prefix / "node_modules/@openai/codex/vendor/codex.exe")
        binary = str(prefix / "node_modules/@openai/codex/vendor/new/codex.exe")
        self.client.codex_path = self.client._preferred_codex = alpha
        self.client.codex_version = "0.167.0-alpha.4.1"
        with patch.object(app, "find_user_npm_codex", return_value=npm), patch.object(window.codex_updates, "check") as check:
            window._check_codex_update(manual=True)
            check.assert_called_once_with(alpha, "0.167.0-alpha.4.1", install_executable=npm)

        release = CodexRelease("0.177.4", install_executable=npm)
        with patch.object(window.codex_updates, "install"):
            window._install_codex_update(alpha, release, ("node.exe", ["npm-cli.js", "install"]))
        with patch.object(app, "find_npm_codex", return_value=binary) as find, patch.object(self.client, "launch") as launch:
            window.codex_updates.installed.emit(True)
            find.assert_called_once_with(prefix, allow_backup=False)
            launch.assert_called_once_with(binary)

        window._codex_update_target = npm, "0.177.4"
        with patch.object(app, "find_npm_codex") as find, patch.object(self.client, "launch") as launch, \
             patch.object(app.QMessageBox, "warning"):
            window.codex_updates.installed.emit(False)
            find.assert_not_called()
            launch.assert_called_once_with(None)

    def test_archive_download_retries_only_the_missing_bytes(self):
        payload = bytes(range(20))
        requests = []

        class ArchiveServer(BaseHTTPRequestHandler):
            def do_GET(handler):
                interval = handler.headers["Range"]
                requests.append(interval)
                start, end = map(int, interval.removeprefix("bytes=").split("-"))
                handler.send_response(206)
                handler.send_header("Content-Range", f"bytes {start}-{end}/{len(payload)}")
                handler.send_header("Content-Length", str(end - start + 1))
                handler.end_headers()
                handler.wfile.write(payload[start:4 if start == 0 else end + 1])

            def log_message(handler, *_args):
                pass

        with ThreadingHTTPServer(("127.0.0.1", 0), ArchiveServer) as server:
            thread = threading.Thread(target=server.serve_forever, daemon=True)
            thread.start()
            updater = CodexUpdates()
            updater.DOWNLOAD_BLOCK_SIZE = 10
            finished, progress = [], []
            updater.downloaded.connect(finished.append)
            updater.download_progress.connect(lambda received, _total: progress.append(received))
            checksum = base64.b64encode(hashlib.sha512(payload).digest()).decode("ascii")
            updater.download((CodexArchive(f"http://127.0.0.1:{server.server_port}/codex.tgz", f"sha512-{checksum}", len(payload)),))
            try:
                deadline = time.monotonic() + 3
                while not finished and time.monotonic() < deadline:
                    QTest.qWait(20)
                self.assertEqual(finished, [True])
                self.assertCountEqual(requests, ["bytes=0-9", "bytes=4-9", "bytes=10-19"])
                self.assertEqual(progress, sorted(progress))
                self.assertEqual(progress[-1], len(payload))
                self.assertEqual(Path(updater._archive_files[0]).read_bytes(), payload)
            finally:
                updater.cancel_download()
                server.shutdown()
                thread.join()

    def test_npm_update_targets_the_prefix_that_owns_codex(self):
        prefix = self.root / "installation-npm"
        executable = prefix / "node_modules/@openai/codex/node_modules/@openai/codex-win32-x64/vendor/codex.exe"
        node = self.root / "nodejs/node.exe"
        npm = node.parent / "node_modules/npm/bin/npm-cli.js"
        npm.parent.mkdir(parents=True)
        npm.touch()
        with patch("codex_check.shutil.which", return_value=str(node)):
            program, args = app.codex_update_command(str(executable), "0.177.4")
        self.assertEqual(program, str(node))
        self.assertEqual(args[0], str(npm))
        self.assertEqual(args[args.index("--prefix") + 1], str(prefix))
        self.assertEqual(args[-1], "@openai/codex@0.177.4")


if __name__ == "__main__":
    unittest.main()
