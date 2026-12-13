import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import json
import tempfile
import unittest
from pathlib import Path
from threading import Event
from unittest.mock import patch

from PySide6.QtCore import QBuffer, QByteArray, QIODevice, QMimeData, QSettings, QTimer, Qt, QUrl
from PySide6.QtGui import QColor, QFont, QIcon, QImage, QTextCursor, QTextFormat
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QLineEdit, QRadioButton, QScrollArea

import app
from attachments import linked_image_urls, prepare_linked_image


QT = QApplication.instance() or QApplication([])
QT.setQuitOnLastWindowClosed(False)


class ComposerTests(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        settings = QSettings(str(Path(self.temp.name) / "settings.ini"), QSettings.IniFormat)
        settings.setValue("language", "fr")
        settings.setValue("theme", "dark")
        with patch.object(app, "QSettings", return_value=settings), patch.object(app.AppServerClient, "launch"):
            self.window = app.MainWindow(Path(self.temp.name))
            self.window.client.thread_id = "fixture"
            self.window._thread_ready()
            self.window._set_status("Prêt")
            self.window.show()
            QTest.qWait(20)

    def tearDown(self):
        self.window._shutdown()
        self.window.close()
        self.window.deleteLater()
        QT.processEvents()
        self.temp.cleanup()

    def test_default_composer_is_one_line_and_arrow_is_visible_when_disabled(self):
        window = self.window
        self.assertLessEqual(window.composer.height(), 48)
        self.assertTrue(window.input.toPlainText() == "")
        self.assertFalse(window.send_button.isEnabled())
        icon = window.send_button.icon().pixmap(20, 20, QIcon.Disabled).toImage()
        arrow = icon.pixelColor(10, 6)
        self.assertGreater(arrow.alpha(), 150)
        self.assertGreater(arrow.lightness(), 140)

    def test_compact_controls_below_the_composer_open_the_existing_menus(self):
        window = self.window
        window.resize(window.minimumWidth(), window.height())
        window._account_ready("person@example.test")
        model = {"model": "fixture", "displayName": "Modèle de test " * 8,
                 "supportedReasoningEfforts": [{"reasoningEffort": value} for value in ("low", "high")]}
        window.client.models = [model]
        window.client._model = "fixture"
        window.client._effort = "low"
        window._populate_models([model])
        QT.processEvents()
        self.assertEqual(window.width(), window.minimumWidth())
        self.assertLess(window.composer.geometry().bottom(), window.account_button.y())
        self.assertLess(window.account_button.geometry().right(), window.model_button.x())
        self.assertEqual(window.account_button.y(), window.model_button.y())
        self.assertEqual(window.account_button.height(), window.model_button.height())
        self.assertEqual(window.account_button.x(), window.composer.x())
        self.assertEqual(window.model_button.geometry().right(), window.composer.geometry().right())
        self.assertEqual(window.account_button.text(), "person@example.test")
        self.assertEqual(window.model_button.text(), model["displayName"])
        self.assertIn(model["displayName"], window.model_button.toolTip())
        self.assertIn("Réflexion : Faible (rapide)", window.model_button.toolTip())
        self.assertEqual(window.model_button._effort_segments, 1)
        for button, menu in ((window.account_button, window.account_menu), (window.model_button, window.model_menu)):
            with self.subTest(button=button.accessibleName()):
                shown = []

                def close_menu():
                    shown.append(True)
                    QTimer.singleShot(0, menu.close)

                menu.aboutToShow.connect(close_menu)
                QTest.mouseClick(button, Qt.LeftButton)
                menu.aboutToShow.disconnect(close_menu)
                self.assertEqual(shown, [True])
        window._model_submenus["fixture"].actions()[1].trigger()
        self.assertEqual(window.model_button.text(), model["displayName"])
        self.assertIn("Réflexion : Élevée", window.model_button.toolTip())
        self.assertEqual(window.model_button._effort_segments, 3)

    def test_speed_indicator_and_request_follow_the_selected_model(self):
        window = self.window
        client = window.client
        model = {"model": "fixture", "displayName": "Fixture",
                 "supportedReasoningEfforts": [{"reasoningEffort": "xhigh"}],
                 "serviceTiers": [{"id": "priority", "name": "fast"}]}
        other_model = {"model": "standard-only", "displayName": "Standard-only"}
        client.models = [model, other_model]
        client.set_model("fixture")
        window._populate_models(client.models)

        with patch.object(client, "_write") as write:
            client.send_message("Vitesse par défaut")
            self.assertNotIn("serviceTier", write.call_args.args[0]["params"])
            window.fast_speed_action.trigger()
            self.assertIn("Vitesse : Rapide", window.model_button.toolTip())
            self.assertTrue(window.model_button._fast)
            client.send_message("Vitesse rapide")
            self.assertEqual(write.call_args.args[0]["params"]["serviceTier"], "priority")

            window._model_submenus["standard-only"].actions()[0].trigger()
            self.assertFalse(window.fast_speed_action.isEnabled())
            self.assertFalse(window.model_button._fast)
            client.send_message("Modèle sans vitesse rapide")
            self.assertEqual(write.call_args.args[0]["params"]["serviceTier"], "default")

            window._model_submenus["fixture"].actions()[0].trigger()
            self.assertTrue(window.fast_speed_action.isChecked())
            window.standard_speed_action.trigger()
            self.assertTrue(window.standard_speed_action.isChecked())
            self.assertIn("Vitesse : Standard", window.model_button.toolTip())
            client.send_message("Vitesse standard")
            self.assertEqual(write.call_args.args[0]["params"]["serviceTier"], "default")

    def test_growth_caps_at_five_lines_and_preserves_both_fades(self):
        window = self.window
        initial = window.composer.height()
        window.input.setPlainText("\n".join("Question" for _ in range(5)))
        QTest.qWait(20)
        five = window.input.height()
        self.assertGreater(window.composer.height(), initial)
        window.input.setPlainText("\n".join("Question" for _ in range(20)))
        QTest.qWait(20)
        self.assertEqual(window.input.height(), five)
        bar = window.input.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum() // 2)
        self.assertFalse(window.input_fade.top.isHidden())
        self.assertFalse(window.input_fade.bottom.isHidden())
        window.input.clear()
        QTest.qWait(20)
        self.assertEqual(window.composer.height(), initial)
        self.assertTrue(window.input_fade.top.isHidden())
        self.assertTrue(window.input_fade.bottom.isHidden())

    def test_one_line_has_no_scrollbar_at_different_font_sizes(self):
        window = self.window
        for size in (9, 10, 11, 12, 14):
            with self.subTest(size=size):
                window.input.setFont(QFont("Segoe UI", size))
                for text in ("", "Question"):
                    window.input.setPlainText(text)
                    window.input._fit_height()
                    QTest.qWait(10)
                    self.assertEqual(window.input.verticalScrollBar().maximum(), 0)
                    self.assertFalse(window.input.verticalScrollBar().isVisible())
                    self.assertTrue(window.input_fade.top.isHidden())
                    self.assertTrue(window.input_fade.bottom.isHidden())

    def test_answer_starts_in_same_column_as_question_text(self):
        window = self.window
        question_start = window._append_message("Vous", "Question", QColor("#a8abb1"))
        window._assistant_text = "Réponse alignée.\n\n- Une liste\n- Un autre élément"
        window._render_assistant_message()
        QTest.qWait(10)
        question = QTextCursor(window.transcript.document())
        question.setPosition(question_start)
        answer = window.transcript.document().find("Réponse alignée.")
        answer.setPosition(answer.selectionStart())
        self.assertEqual(window.transcript.cursorRect(question).x(), window.transcript.cursorRect(answer).x())

    def test_enter_sends_shift_enter_adds_line_and_stop_stays_integrated(self):
        window = self.window
        window.input.setPlainText("Une question")
        QTest.keyClick(window.input, Qt.Key_Return, Qt.ShiftModifier)
        self.assertIn("\n", window.input.toPlainText())
        with patch.object(window.client, "send_message") as sent:
            QTest.keyClick(window.input, Qt.Key_Return)
            sent.assert_called_once()
        self.assertTrue(window.send_button.isHidden())
        self.assertFalse(window.stop_button.isHidden())
        self.assertIs(window.stop_button.parent(), window.composer)

    def test_terminal_paths_stay_text_on_paste_and_send(self):
        window = self.window
        path = Path(self.temp.name) / "adb.exe"
        path.write_bytes(b"MZ\x00")
        for text in (str(path), f'"{path}"', path.as_uri(), f"{path}\n{path}"):
            with self.subTest(text=text), patch.object(window, "_queue_attachment") as queue, \
                    patch.object(window, "_send_prepared") as send:
                window.input.clear()
                mime = QMimeData()
                mime.setText(text)
                window.input.insertFromMimeData(mime)
                self.assertEqual(window.input.toPlainText(), text)
                QTest.keyClick(window.input, Qt.Key_Return)
                send.assert_called_once_with(text, [])
                queue.assert_not_called()

    def test_pasted_files_and_images_still_create_attachments(self):
        window = self.window
        path = Path(self.temp.name) / "document.txt"
        path.touch()
        files = QMimeData()
        files.setUrls([QUrl.fromLocalFile(str(path))])
        picture = QMimeData()
        image = QImage(4, 4, QImage.Format_ARGB32)
        image.fill(Qt.red)
        picture.setImageData(image)
        with patch.object(window, "_queue_attachment") as queue:
            window.input.insertFromMimeData(files)
            queue.assert_called_once_with(path.resolve(), path.name)
            queue.reset_mock()
            window.input.insertFromMimeData(picture)
            queue.assert_called_once()
            self.assertEqual(queue.call_args.args[0], image)
        self.assertEqual(window.input.toPlainText(), "")

    def _start_turn(self):
        window = self.window
        window.input.setPlainText("Prépare un résumé")
        with patch.object(window.client, "_write") as write:
            QTest.keyClick(window.input, Qt.Key_Return)
        request = write.call_args.args[0]
        self.assertEqual(request["method"], "turn/start")
        window.client._handle_message({"id": request["id"], "result": {"turn": {"id": "active"}}})

    def _complete_turn(self):
        self.window.client._handle_message({
            "method": "turn/completed",
            "params": {"threadId": "fixture", "turn": {"id": "active", "status": "completed"}},
        })

    def _clarification_started(self, message_id, turn_id="active"):
        self.window.client._handle_message({
            "method": "item/started",
            "params": {"threadId": "fixture", "turnId": turn_id,
                       "item": {"type": "userMessage", "clientId": message_id}},
        })

    def _agent_message(self, status, message_id, *, phase="final_answer", text=""):
        self.window.client._handle_message({
            "method": f"item/{status}",
            "params": {"threadId": "fixture", "turnId": "active",
                       "item": {"type": "agentMessage", "id": message_id, "phase": phase, "text": text}},
        })

    def _async_questions(self, item_id, questions, *, thread_id="fixture"):
        window = self.window
        item = {
            "type": "agentMessage", "id": item_id, "phase": "final_answer", "delivery": "async",
            "text": "Question avec options sous forme de texte", "questions": questions,
        }
        for status in ("started", "completed"):
            window.client._handle_message({
                "method": f"item/{status}",
                "params": {"threadId": thread_id, "turnId": "active", "item": item},
            })
        QT.processEvents()
        return window._question_forms.get(item_id)

    def _question_replies(self, request):
        text = request["params"]["input"][-1]["text"]
        self.assertTrue(text.startswith("<send_user_message_question_reply>\n"))
        self.assertTrue(text.endswith("\n</send_user_message_question_reply>"))
        return json.loads(text.split("\n", 2)[1])

    def test_async_choices_stay_clickable_after_the_turn_and_preserve_the_draft(self):
        window = self.window
        self._start_turn()
        window.resize(window.minimumWidth(), window.height())
        title = "Dans le profil où tu scannes le QR code, as-tu installé les services Google Play via l’application Apps ?"
        questions = [{"title": title, "options": ["Non", "Oui", "Je ne sais pas"]}]
        self.assertIsNone(self._async_questions("another-item", questions, thread_id="another-thread"))
        form = self._async_questions("call_choices", questions)
        self.assertIs(self._async_questions("call_choices", questions), form)
        self._agent_message("completed", "answer", text="Je peux continuer ensuite.")
        self._complete_turn()
        QTest.qWait(20)
        self.assertTrue(form.isVisible())
        scroll = form.findChild(QScrollArea)
        self.assertEqual(scroll.verticalScrollBar().maximum(), 0)
        self.assertLess(scroll.geometry().bottom(), form.submit_button.geometry().top())
        self.assertLess(form.geometry().bottom(), window.composer.geometry().top())
        self.assertIn("Je peux continuer ensuite.", window.transcript.toPlainText())
        self.assertNotIn("Question avec options sous forme de texte", window.transcript.toPlainText())
        no, yes, unknown, other = form.findChildren(QRadioButton)
        self.assertTrue(no.isChecked())
        self.assertEqual([button.text() for button in (no, yes, unknown)], questions[0]["options"])
        window.input.setPlainText("Brouillon indépendant")
        QTest.mouseClick(yes, Qt.LeftButton)
        with patch.object(window.client, "_write") as write:
            QTest.mouseClick(form.submit_button, Qt.LeftButton)
            QTest.mouseClick(form.submit_button, Qt.LeftButton)
        write.assert_called_once()
        request = write.call_args.args[0]
        self.assertEqual(request["method"], "turn/start")
        self.assertEqual(self._question_replies(request), [{
            "questionItemId": '["request_user_input_async","call_choices",0]',
            "question": title, "answer": "Oui",
        }])
        self.assertEqual(window.input.toPlainText(), "Brouillon indépendant")
        window.client._handle_message({"id": request["id"], "result": {"turn": {"id": "next"}}})
        self.assertFalse(form.isVisible())
        self.assertEqual(window._history_turn.data["prompt"], f"{title}\nOui")

    def test_async_question_steers_with_free_text_and_can_retry(self):
        window = self.window
        self._start_turn()
        form = self._async_questions("call_several", [
            {"title": "Quelle version ?", "options": ["Stable", "Bêta"]},
            {"title": "Sur quel appareil ?"},
        ])
        other = form.findChildren(QRadioButton)[2]
        version, device = form.findChildren(QLineEdit)
        QTest.mouseClick(other, Qt.LeftButton)
        self.assertTrue(version.isVisible())
        self.assertFalse(form.submit_button.isEnabled())
        version.setText("Version d’essai & locale")
        device.setText("Pixel")
        window.input.setPlainText("Brouillon")
        with patch.object(window.client, "_write") as write:
            QTest.mouseClick(form.submit_button, Qt.LeftButton)
            first = write.call_args.args[0]
            self.assertEqual(first["method"], "turn/steer")
            window.client._handle_message({"id": first["id"], "error": {"message": "Réessayez"}})
            self.assertTrue(form.submit_button.isEnabled())
            QTest.mouseClick(form.submit_button, Qt.LeftButton)
            second = write.call_args.args[0]
        replies = self._question_replies(second)
        self.assertEqual([reply["answer"] for reply in replies], ["Version d’essai & locale", "Pixel"])
        self.assertEqual([json.loads(reply["questionItemId"])[-1] for reply in replies], [0, 1])
        window.client._handle_message({"id": second["id"], "result": {"turnId": "active"}})
        self._clarification_started(second["params"]["clientUserMessageId"])
        self.assertEqual(window.status_label.text(), "Réponse en cours…")
        self.assertFalse(form.isVisible())
        self.assertEqual(window.input.toPlainText(), "Brouillon")
        self.assertEqual(window._history_turn.data["clarifications"],
                         ["Quelle version ?\nVersion d’essai & locale\n\nSur quel appareil ?\nPixel"])

    def test_async_question_forms_are_discarded_with_the_chat(self):
        window = self.window
        self._start_turn()
        form = self._async_questions("first", [{"title": "Prêt ?", "options": ["Oui"]}])
        queued = self._async_questions("second", [{"title": "On continue ?", "options": ["Oui"]}])
        self.assertTrue(form.isVisible())
        self.assertFalse(queued.isVisible())
        QTest.mouseClick(form.dismiss_button, Qt.LeftButton)
        self.assertTrue(queued.isVisible())
        self._complete_turn()
        with patch.object(window.client, "_write"):
            window._new_chat()
        self.assertFalse(queued.isVisible())
        self.assertFalse(window._question_forms)

    def _send_clarification(self, text):
        window = self.window
        window.input.setPlainText(text)
        with patch.object(window.client, "_write") as write:
            QTest.keyClick(window.input, Qt.Key_Return)
        request = write.call_args.args[0]
        window.client._handle_message({"id": request["id"], "result": {"turnId": "active"}})
        self._clarification_started(request["params"]["clientUserMessageId"])

    def _user_message_bodies(self):
        frames = self.window.transcript.document().rootFrame().childFrames()
        bodies = []
        for frame in frames:
            if frame.frameFormat().property(QTextFormat.UserProperty):
                cursor = frame.firstCursorPosition()
                cursor.setPosition(frame.lastPosition(), QTextCursor.KeepAnchor)
                bodies.append(cursor.selectedText().replace("\u2029", "\n"))
        return bodies

    def test_clarification_joins_the_active_turn_and_is_restored_from_history(self):
        window = self.window
        self._start_turn()
        self.assertTrue(window.input.isEnabled())
        self.assertEqual(window.input.placeholderText(), "Ajouter une précision…")
        self.assertFalse(window.send_button.isHidden())
        self.assertFalse(window.stop_button.isHidden())
        text = "Concentre-toi sur les échéances"
        window.input.setPlainText(text)
        with patch.object(window.client, "_write") as write:
            QTest.keyClick(window.input, Qt.Key_Return)
            QTest.keyClick(window.input, Qt.Key_Return)
        write.assert_called_once()
        request = write.call_args.args[0]
        self.assertEqual(request["method"], "turn/steer")
        message_id = request["params"]["clientUserMessageId"]
        self.assertEqual(request["params"], {
            "threadId": "fixture", "expectedTurnId": "active", "clientUserMessageId": message_id,
            "input": [{"type": "text", "text": text}],
        })
        window.client._handle_message({"id": request["id"], "result": {"turnId": "active"}})
        self.assertTrue(window.input.isReadOnly())
        self.assertEqual(window.input.toPlainText(), text)
        self._clarification_started(message_id, "older-turn")
        self.assertEqual(window.input.toPlainText(), text)
        self.assertEqual(window.status_label.text(), "Envoi en cours…")
        self._clarification_started(message_id)
        self._clarification_started(message_id)
        self.assertEqual(window.status_label.text(), "Précision transmise…")
        self.assertFalse(window.input.isReadOnly())
        self.assertEqual(window.input.toPlainText(), "")
        second = "Inclue les frais de livraison.\nIndique aussi les délais."
        window.input.setPlainText(second)
        with patch.object(window.client, "_write") as write:
            QTest.mouseClick(window.send_button, Qt.LeftButton)
        second_request = write.call_args.args[0]
        window.client._handle_message({"id": second_request["id"], "result": {"turnId": "active"}})
        self._clarification_started(second_request["params"]["clientUserMessageId"])
        expected = [f"Prépare un résumé\nPrécision\n{text}\nPrécision\n{second}"]
        self.assertEqual(self._user_message_bodies(), expected)
        window.preferences.set_language("en")
        self.assertEqual(window.status_label.text(), "Clarification sent…")
        self.assertEqual(self._user_message_bodies(),
                         [f"Prépare un résumé\nClarification\n{text}\nClarification\n{second}"])
        window.preferences.set_language("fr")
        window._append_assistant_delta("Voici les dates.")
        self._complete_turn()
        self.assertFalse(window._busy)
        self.assertNotIn("Réponse mise à jour", window.transcript.toPlainText())
        self.assertEqual(len(window._history_chat.turns), 1)
        self.assertEqual(window._history_chat.context()[0]["user"], f"Prépare un résumé\n\n{text}\n\n{second}")
        self.assertTrue(window.history.search("echeances", Event()))
        key = window._history_chat.path.name
        window._release_chat()
        with patch.object(window.client, "new_thread"):
            self.assertTrue(window._restore_chat(key))
        self.assertEqual(self._user_message_bodies(), expected)
        self.assertNotIn("Réponse mise à jour", window.transcript.toPlainText())

    def test_initial_answer_and_clarified_answers_appear_in_order_and_survive_restore(self):
        window = self.window
        self._start_turn()
        initial = "| Chiffre | Estimation |\n| --- | --- |\n| Prix | 200 € |"
        self._agent_message("started", "initial")
        self._agent_message("completed", "initial", text=initial)
        self.assertTrue(window._busy)
        self.assertIn("200 €", window.transcript.toPlainText())

        self._send_clarification("Inclue les frais de livraison.")
        self.assertLess(window.transcript.toPlainText().index("200 €"),
                        window.transcript.toPlainText().index("Inclue les frais de livraison."))
        self._agent_message("started", "progress", phase="commentary")
        window.client._handle_message({
            "method": "item/agentMessage/delta",
            "params": {"threadId": "fixture", "itemId": "progress", "delta": "Je vérifie les tarifs."},
        })
        self._agent_message("started", "one")
        window.client._handle_message({
            "method": "item/agentMessage/delta",
            "params": {"threadId": "fixture", "itemId": "one", "delta": "Avec livraison"},
        })
        self._send_clarification("Indique aussi les délais.")
        first = "Avec livraison, le total est de **250 €**."
        self._agent_message("completed", "one", text=first)
        self._agent_message("started", "two")
        second = "Livraison prévue **sous trois jours**."
        self._agent_message("completed", "two", text=second)
        self._complete_turn()

        def assert_grouped_answer():
            answers = [frame for frame in window.transcript.document().rootFrame().childFrames()
                       if frame.frameFormat().property(app.RESPONSE_MARKDOWN_PROPERTY)]
            self.assertEqual([frame.frameFormat().property(app.RESPONSE_MARKDOWN_PROPERTY) for frame in answers],
                             [initial, first, second])
            body = window.transcript.toPlainText()
            snippets = ["Prépare un résumé", "200 €", "Inclue les frais de livraison.", "250 €",
                        "Indique aussi les délais.", "sous trois jours"]
            self.assertEqual([body.count(snippet) for snippet in snippets], [1] * len(snippets))
            self.assertEqual([body.index(snippet) for snippet in snippets], sorted(body.index(s) for s in snippets))
            self.assertEqual(body.count("Réponse mise à jour"), 2)
            self.assertNotIn("Je vérifie les tarifs.", body)

        assert_grouped_answer()
        self.assertTrue(window.history.search("200 €", Event()))
        self.assertIn(initial, window._history_chat.context()[0]["assistant"])
        key = window._history_chat.path.name
        window._release_chat()
        with patch.object(window.client, "new_thread"):
            self.assertTrue(window._restore_chat(key))
        assert_grouped_answer()

    def test_clarification_joins_an_unanswered_attachment_only_question(self):
        window = self.window
        path = Path(self.temp.name) / "devis.txt"
        path.write_text("Exemple de devis", encoding="utf-8")
        window._add_files([path])
        for _ in range(100):
            if window.send_button.isEnabled():
                break
            QTest.qWait(10)
        self.assertTrue(window.send_button.isEnabled())
        with patch.object(window.client, "_write") as write:
            QTest.keyClick(window.input, Qt.Key_Return)
        request = write.call_args.args[0]
        window.client._handle_message({"id": request["id"], "result": {"turn": {"id": "active"}}})
        window.input.setPlainText("Vérifie les tarifs.")
        with patch.object(window.client, "_write") as write:
            QTest.keyClick(window.input, Qt.Key_Return)
        request = write.call_args.args[0]
        window.client._handle_message({"id": request["id"], "result": {"turnId": "active"}})
        self._clarification_started(request["params"]["clientUserMessageId"])
        question, = self._user_message_bodies()
        self.assertIn("devis.txt", question)
        self.assertIn("Précision\nVérifie les tarifs.", question)

    def test_older_history_groups_a_clarification_when_only_one_reply_was_saved(self):
        window = self.window
        chat = window.history.open()
        try:
            turn = chat.begin("Compare les offres.", [])
            turn._save(dict(turn.data, clarifications=["Vérifie la livraison."]))
            turn.finish("Livraison comprise, l’offre B est moins chère.", "completed")
            key = chat.path.name
        finally:
            chat.close()
        with patch.object(window.client, "new_thread"):
            self.assertTrue(window._restore_chat(key))
        body = window.transcript.toPlainText()
        self.assertEqual(self._user_message_bodies(), ["Compare les offres.\nPrécision\nVérifie la livraison."])
        self.assertNotIn("Réponse mise à jour", body)
        self.assertLess(body.index("Vérifie la livraison."), body.index("Livraison comprise"))

    def test_adjacent_clarifications_share_the_latest_unanswered_card(self):
        window = self.window
        self._start_turn()
        self._agent_message("started", "initial")
        self._send_clarification("Inclue la livraison.")
        self._agent_message("completed", "initial", text="J’ai comparé les devis.")
        self._send_clarification("Affiche le prix total.")
        self._send_clarification("Indique aussi les délais.")
        self._agent_message("started", "clarified")
        self._agent_message("completed", "clarified", text="Total de 250 €, livraison sous trois jours.")
        self._complete_turn()

        expected = ["Prépare un résumé\nPrécision\nInclue la livraison.",
                    "Précision\nAffiche le prix total.\nPrécision\nIndique aussi les délais."]
        self.assertEqual(self._user_message_bodies(), expected)
        self.assertEqual(window.transcript.toPlainText().count("Réponse mise à jour"), 1)
        key = window._history_chat.path.name
        window._release_chat()
        with patch.object(window.client, "new_thread"):
            self.assertTrue(window._restore_chat(key))
        self.assertEqual(self._user_message_bodies(), expected)
        body = window.transcript.toPlainText()
        self.assertLess(body.index("Inclue la livraison."), body.index("J’ai comparé les devis."))
        self.assertLess(body.index("J’ai comparé les devis."), body.index("Affiche le prix total."))
        self.assertIn("Réponse mise à jour\nTotal de 250 €", body)

    def test_clarification_keeps_the_draft_if_rejected_or_the_turn_finishes(self):
        window = self.window
        for rejected in (True, False):
            with self.subTest(rejected=rejected):
                self._start_turn()
                draft = "Ajoute des exemples"
                window.input.setPlainText(draft)
                with patch.object(window.client, "_write") as write:
                    QTest.mouseClick(window.send_button, Qt.LeftButton)
                request = write.call_args.args[0]
                if rejected:
                    window.client._handle_message({"id": request["id"], "error": {"message": "Invalid request"}})
                    self.assertEqual(window.status_label.text(), "Échec de l’envoi. Votre texte est conservé.")
                    self.assertTrue(window._busy)
                    self.assertFalse(window.input.isReadOnly())
                    self.assertEqual(window.input.toPlainText(), draft)
                self._complete_turn()
                if not rejected:
                    window.client._handle_message({"id": request["id"], "error": {"message": "No active turn"}})
                self.assertEqual(window.input.toPlainText(), draft)
                self.assertFalse(window.input.isReadOnly())
                self.assertTrue(window.send_button.isEnabled())
                self.assertNotIn(draft, window.transcript.toPlainText())

    def test_only_direct_image_links_and_markdown_images_are_downloaded(self):
        text = (
            "Describe (https://example.test/photo.jpg.webp).\n"
            "[Same photo](https://example.test/photo.jpg.webp#preview)\n"
            "![Image](https://example.test/media?id=2&size=large)\n"
            "[Page](https://example.test/article)\n"
            "`https://example.test/quoted.png`"
        )
        self.assertEqual([url.toString() for url in linked_image_urls(text)], [
            "https://example.test/photo.jpg.webp", "https://example.test/media?id=2&size=large",
        ])

    def test_sending_a_webp_link_waits_for_its_visual_attachment(self):
        window = self.window
        url = QUrl("https://example.test/photo.jpg.webp")
        missing_url = "https://example.test/missing.png"
        text = f"Décris ces images\n{url.toString()}\n{missing_url}"
        image = QImage(8, 6, QImage.Format_RGB32)
        image.fill(QColor("gold"))
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        self.assertTrue(image.save(buffer, "WEBP"))
        attachment = prepare_linked_image(url, buffer.data())
        self.assertIsNone(prepare_linked_image(url, QByteArray(b"<html>Not an image</html>")))
        self.assertIsNotNone(attachment)
        self.assertEqual(attachment.preview.size(), image.size())
        self.assertEqual(attachment.source_url, url.toString())

        window.input.setPlainText(text)
        download = window._linked_image_download
        with patch.object(download, "start") as start, patch.object(window.client, "_request") as request:
            QTest.keyClick(window.input, Qt.Key_Return)
            start.assert_called_once_with([url, QUrl(missing_url)])
            request.assert_not_called()
            download.finished.emit([attachment], [missing_url])

        method, payload, _ = request.call_args.args
        self.assertEqual(method, "turn/start")
        self.assertEqual(payload["input"][0]["text"], text)
        self.assertIn(url.toString(), payload["input"][1]["text"])
        self.assertTrue(payload["input"][2]["url"].startswith("data:image/png;base64,"))
        self.assertIn(missing_url, payload["input"][3]["text"])
        self.assertEqual(window.input.toPlainText(), "")

    def test_question_frame_preserves_selectable_content_and_transcript_fades(self):
        window = self.window
        text = "Une question qui reste sélectionnable."
        window._append_message("Vous", text, QColor("#a8abb1"))
        frame = next(frame for frame in window.transcript.document().rootFrame().childFrames()
                     if frame.frameFormat().property(QTextFormat.UserProperty))
        self.assertEqual(frame.frameFormat().background().color(), QColor("#333333"))
        cursor = QTextCursor(window.transcript.document())
        cursor.select(QTextCursor.Document)
        self.assertIn(text, cursor.selectedText())
        window._assistant_text = "\n\n".join("Réponse longue à faire défiler." for _ in range(100))
        window._render_assistant_message()
        QTest.qWait(20)
        bar = window.transcript.verticalScrollBar()
        bar.setValue(bar.maximum() // 2)
        self.assertFalse(window.transcript_fade.top.isHidden())
        self.assertFalse(window.transcript_fade.bottom.isHidden())
        window.transcript.clear()
        QT.processEvents()


if __name__ == "__main__":
    unittest.main()
