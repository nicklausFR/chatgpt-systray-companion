import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import json
import subprocess
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch
from urllib.parse import parse_qs, urlsplit

from PySide6.QtCore import QPoint, QSettings, Qt, QUrl
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDialog, QMessageBox

import app
from conversation_history import ConversationHistory


QT = QApplication.instance() or QApplication([])
QT.setQuitOnLastWindowClosed(False)


class ConversationHistoryTests(unittest.TestCase):
    def test_unclean_exit_recovers_the_stream_and_native_files(self):
        with tempfile.TemporaryDirectory() as directory:
            source = r"""
import os
import sys
from pathlib import Path
from artifact_workspace import ArtifactWorkspace
from conversation_history import ConversationHistory

chat = ConversationHistory(Path(sys.argv[1])).open()
workspace = ArtifactWorkspace()
workspace.new_chat(chat.workspace)
turn = chat.begin("Prompt saved before sending", [])
turn.checkpoint("Partial response")
(chat.workspace / "exports" / "generated.bin").write_bytes(b"\x00\xff")
os._exit(0)
"""
            subprocess.run([sys.executable, "-c", source, directory], check=True, timeout=20)
            history = ConversationHistory(Path(directory))
            entry, = history.entries()
            chat = history.open(entry.key)
            try:
                chat.recover()
                turn, = chat.turns
                self.assertEqual(turn.data["response"], "Partial response")
                self.assertEqual(turn.data["status"], "interrupted")
                bundle, = turn.bundles()
                self.assertEqual(bundle.files[0].source.read_bytes(), bytes([0, 255]))
            finally:
                chat.close()


class HistoryWindowTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        settings.setValue("language", "fr")
        for target, attribute, options in (
            (app, "QSettings", {"return_value": settings}),
            (app.AppServerClient, "launch", {}),
            (app.AppServerClient, "_request", {}),
        ):
            mock = patch.object(target, attribute, **options)
            mock.start()
            self.addCleanup(mock.stop)
        self.window = self._window()

    def _window(self):
        window = app.MainWindow(self.root)
        self.addCleanup(self._close, window)
        self._start_thread(window)
        return window

    @staticmethod
    def _close(window):
        window._shutdown()
        window.close()
        window.deleteLater()
        QT.processEvents()

    @staticmethod
    def _start_thread(window):
        window.client.new_thread()
        window.client._thread_response({"thread": {"id": "fixture"}})

    def _send(self, prompt, response, generated=None):
        window = self.window
        window.input.setPlainText(prompt)
        window._send()
        window.client._turn_response({"turn": {"id": "fixture-turn"}})
        window._append_assistant_delta(response)
        if generated is not None:
            (window.client.artifacts.current / "exports" / "même fichier.bin").write_bytes(generated)
        window._turn_finished("completed", "")
        return window._history_chat.path.name

    def _filter_history(self, dialog, query):
        dialog.search.setText(query)
        for _ in range(120):
            if dialog.entries.isEnabled():
                return
            QTest.qWait(25)
        self.fail("History search did not finish")

    def test_visualization_opens_from_live_response_and_restored_history(self):
        path = self.window.client.artifacts.current / "work" / "Pince en buis (été).html"
        path.parent.mkdir()
        path.write_text("<!doctype html><p>Visualisation</p>", encoding="utf-8")
        directive = "\ue200visualize\ue202" + json.dumps({"path": path.as_posix()}) + "\ue201"
        key = self._send("Voir la pince", f"Voici le schéma.\n\n{directive}")
        expected = QUrl(path.as_uri())

        def verify_link():
            transcript = self.window.transcript
            self.window.show()
            found = transcript.document().find(path.name)
            self.assertFalse(found.isNull())
            self.assertNotIn("visualize", transcript.toPlainText())
            target = QUrl(found.charFormat().anchorHref())
            self.assertEqual(target, expected)
            self.assertEqual(Path(target.toLocalFile()), path)
            found.setPosition(found.selectionStart())
            markdown = found.currentFrame().frameFormat().property(app.RESPONSE_MARKDOWN_PROPERTY)
            self.assertIn(f"[{path.name}]({path.as_uri()})", markdown)
            transcript.setTextCursor(found)
            transcript.ensureCursorVisible()
            point = transcript.cursorRect(found).center() + QPoint(5, 0)
            self.assertEqual(QUrl(transcript.anchorAt(point)), expected)
            with patch.object(app.QDesktopServices, "openUrl") as open_url:
                QTest.mouseClick(transcript.viewport(), Qt.LeftButton, pos=point)
            open_url.assert_called_once_with(expected)

        verify_link()
        self.window._shutdown()
        self.window = self._window()
        self.assertTrue(self.window._restore_chat(key))
        verify_link()

    def test_selecting_an_entry_restores_the_main_window_and_continues_with_context(self):
        reply = "[Fichier](./exports/m%C3%AAme%20fichier.bin)"
        key = self._send("Première question", reply, b"first")
        self._send("Deuxième question", reply, b"second")
        self.window._shutdown()
        self.window = self._window()
        dialog = app.HistoryDialog(self.window)
        dialog.show()
        origin = dialog.entries.topLevelItem(0)
        self.assertEqual(origin.data(0, Qt.UserRole), key)
        self.assertTrue(origin.text(0))
        self.assertEqual([origin.child(index).text(0) for index in range(origin.childCount())],
                         ["Première question", "Deuxième question"])
        item = origin.child(0)
        point = QPoint(dialog.entries.columnViewportPosition(0) + 90, dialog.entries.visualItemRect(item).center().y())
        QTest.mouseClick(dialog.entries.viewport(), Qt.LeftButton, pos=point)
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertIn("Première question", self.window.transcript.toPlainText())
        self.assertIn("Deuxième question", self.window.transcript.toPlainText())
        transcript = self.window.transcript
        target = transcript.textCursor().currentFrame().frameFormat()
        self.assertEqual(target.property(app.HISTORY_TURN_PROPERTY), "00000001")
        self.assertTrue(target.property(app.QTextFormat.UserProperty))
        self.assertEqual(transcript.textCursor().block().text(), "Première question")
        saved = []
        for frame in transcript.document().rootFrame().childFrames():
            keys = frame.frameFormat().property(app.RESPONSE_EXPORTS_PROPERTY)
            if keys:
                saved.append(transcript._export_bundle(keys[0]).files[0].source.read_bytes())
        self.assertEqual(saved, [b"first", b"second"])
        self.window.client._thread_response({"thread": {"id": "restored"}})
        self.window.input.setPlainText("Et ensuite ?")
        self.window._send()
        method, params, _callback = self.window.client._request.call_args.args
        self.assertEqual(method, "turn/start")
        self.assertEqual(params["threadId"], "restored")
        for prompt in ("Première question", "Deuxième question"):
            self.assertIn(prompt, params["input"][0]["text"])
        self.assertEqual(params["input"][-1]["text"], "Et ensuite ?")

    def test_delete_one_selection_and_all_from_history(self):
        keys = []
        for number in range(4):
            keys.append(self._send(f"Question {number}", "Réponse", bytes([number])))
            self.window._new_chat()
            self.window.client._thread_response({"thread": {"id": "fixture"}})
        dialog = app.HistoryDialog(self.window)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog.entries.topLevelItem(0).setCheckState(1, Qt.Checked)
            dialog.remove.click()
            self.assertEqual(dialog.entries.topLevelItemCount(), 3)
            for index in (0, 2):
                dialog.entries.topLevelItem(index).setCheckState(1, Qt.Checked)
            dialog.remove.click()
            self.assertEqual(dialog.entries.topLevelItemCount(), 1)
            dialog.remove_all.click()
        self.assertFalse(self.window.history.entries())
        self.assertTrue(all(not (self.window.history.root / key).exists() for key in keys))

    def test_history_search_filters_exchanges_and_restores_a_match_from_the_reply(self):
        key = self._send("Prépare le bilan.", "Le budget de l’école est validé.")
        self._send("Quel est le prochain jalon ?", "Le lancement aura lieu lundi.")
        self.window._new_chat()
        self.window.client._thread_response({"thread": {"id": "other"}})
        self._send("Liste les tâches.", "Voici les tâches restantes.")
        dialog = app.HistoryDialog(self.window)
        dialog.show()
        self.assertEqual(dialog.entries.topLevelItemCount(), 2)

        self._filter_history(dialog, "introuvable")
        self.assertEqual(dialog.entries.topLevelItemCount(), 0)
        self.assertEqual(dialog.empty.text(), "Aucun résultat.")
        self._filter_history(dialog, "")
        self.assertEqual(dialog.entries.topLevelItemCount(), 2)

        self._filter_history(dialog, "BILAN ECOLE")
        self.assertEqual(dialog.entries.topLevelItemCount(), 1)
        branch = dialog.entries.topLevelItem(0)
        self.assertEqual(branch.data(0, Qt.UserRole), key)
        self.assertEqual(branch.childCount(), 1)
        question = branch.child(0)
        self.assertEqual(question.text(0), "Prépare le bilan.")
        point = QPoint(90, dialog.entries.visualItemRect(question).center().y())
        QTest.mouseClick(dialog.entries.viewport(), Qt.LeftButton, pos=point)
        self.assertEqual(dialog.result(), QDialog.Accepted)
        self.assertEqual(self.window.transcript.textCursor().block().text(), "Prépare le bilan.")
        self.assertIn("Le budget de l’école est validé.", self.window.transcript.toPlainText())

    def test_delete_all_still_includes_conversations_hidden_by_search(self):
        self._send("Premier sujet", "Contient un mot rare.")
        self.window._new_chat()
        self.window.client._thread_response({"thread": {"id": "other"}})
        self._send("Second sujet", "Autre réponse.")
        dialog = app.HistoryDialog(self.window)
        self._filter_history(dialog, "mot rare")
        self.assertEqual(dialog.entries.topLevelItemCount(), 1)
        with patch.object(QMessageBox, "question", return_value=QMessageBox.Yes):
            dialog.remove_all.click()
        self.assertFalse(self.window.history.entries())

    def test_new_chat_and_restart_add_distinct_origins_dated_before_the_first_message(self):
        first_start = self.window._chat_started_at
        first = self._send("Premier démarrage", "Première réponse")
        new_chat_start = first_start + timedelta(minutes=1)
        with patch.object(app, "datetime") as clock:
            clock.now.return_value = new_chat_start
            self.window._new_chat()
        self.window.client._thread_response({"thread": {"id": "new"}})
        second = self._send("Nouvelle discussion", "Nouvelle réponse")
        self.window._shutdown()
        restart = new_chat_start + timedelta(minutes=1)
        with patch.object(app, "datetime") as clock:
            clock.now.return_value = restart
            self.window = self._window()
        third = self._send("Deuxième démarrage", "Réponse après redémarrage")
        entries = self.window.history.entries()
        self.assertEqual([entry.key for entry in entries], [third, second, first])
        self.assertEqual([entry.created for entry in entries], [restart, new_chat_start, first_start])

    def test_context_action_opens_codex_with_a_draft_pointing_to_the_full_transcript(self):
        self._send("Question & réponse", "Réponse Markdown", b"artifact")
        with patch.object(app.QDesktopServices, "openUrl", return_value=True) as open_url:
            self.window.handoff_action.trigger()
        url = urlsplit(open_url.call_args.args[0].toEncoded().data().decode())
        self.assertEqual((url.scheme, url.netloc, url.path), ("codex", "threads", "/new"))
        query = parse_qs(url.query)
        path = Path(query["path"][0])
        self.assertIn("discussion-companion.json", query["prompt"][0])
        context, = json.loads((path / "discussion-companion.json").read_text(encoding="utf-8"))
        self.assertEqual(context["user"], "Question & réponse")
        self.assertEqual(context["assistant"], "Réponse Markdown")
        self.assertEqual(Path(context["files"][0]).read_bytes(), b"artifact")
