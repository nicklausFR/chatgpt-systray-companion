import os
os.environ["QT_QPA_PLATFORM"] = "offscreen"

import tempfile
import unittest
from pathlib import Path
from unittest.mock import Mock, patch

from PySide6.QtCore import QBuffer, QIODevice, QPoint, QSettings, Qt, QUrl
from PySide6.QtGui import QColor, QImage, QTextCursor, QTextDocument
from PySide6.QtNetwork import QNetworkReply
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication

import app
from generated_files import GeneratedBundle, GeneratedFile

QT = QApplication.instance() or QApplication([])
QT.setQuitOnLastWindowClosed(False)


class ResponseImageTests(unittest.TestCase):
    commons_file = "2015_European_Artistic_Gymnastics_Championships_-_Rings_-_Denis_Ablyazin_10.jpg"
    original = f"https://upload.wikimedia.org/wikipedia/commons/0/09/{commons_file}"
    thumbnail = f"https://upload.wikimedia.org/wikipedia/commons/thumb/0/09/{commons_file}/960px-{commons_file}"

    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        settings = QSettings(str(self.root / "settings.ini"), QSettings.IniFormat)
        with patch.object(app, "QSettings", return_value=settings), patch.object(app.AppServerClient, "launch"):
            self.window = app.MainWindow(self.root)
        self.window.client.thread_id = "fixture"
        self.window._thread_ready()
        self.window._set_status("Prêt")
        self.window.show()
        self.image = QImage(2400, 1600, QImage.Format_ARGB32)
        self.image.fill(QColor("#2563eb"))
        self.key = "https://example.invalid/large.png"
        self.transcript = self.window.transcript
        self.transcript._images[self.key] = self.image
        self.transcript.document().addResource(QTextDocument.ImageResource, QUrl(self.key), self.image)

    def tearDown(self):
        if self.transcript._image_preview is not None:
            self.transcript._image_preview.close()
        self.window._shutdown()
        self.window.close()
        self.window.deleteLater()
        QT.processEvents()
        self.temp.cleanup()

    def render(self, markdown):
        self.window._assistant_text = markdown
        self.window._render_assistant_message()
        QTest.qWait(30)

    def assert_fits(self):
        for position, _length, fmt in self.transcript._image_fragments():
            if fmt.name() != self.key:
                continue
            cursor = QTextCursor(self.transcript.document())
            cursor.setPosition(position)
            rect = self.transcript.document().documentLayout().blockBoundingRect(cursor.block())
            self.assertLessEqual(fmt.width(), rect.width() + 1)
            self.assertLessEqual(rect.left() + fmt.width(), self.transcript.viewport().width() - 7)
            self.assertAlmostEqual(fmt.height() / fmt.width(), 1600 / 2400)
            self.assertEqual(self.transcript._images[self.key].size(), self.image.size())

    def test_images_fit_response_lists_quotes_and_table_columns(self):
        image = f"![Image]({self.key})"
        for markdown in (image, "- " + image, "> " + image, f"| Image | Texte |\n|---|---|\n| {image} | Une description |"):
            with self.subTest(markdown=markdown):
                self.render(markdown)
                self.assert_fits()

    def test_images_follow_window_width_in_both_directions(self):
        self.render(f"![Image]({self.key})")
        widths = []
        for width in (700, 408, 620):
            self.window.resize(width, self.window.height())
            QTest.qWait(30)
            self.assert_fits()
            widths.append(next(fmt.width() for _pos, _length, fmt in self.transcript._image_fragments() if fmt.name() == self.key))
        self.assertGreater(widths[0], widths[1])
        self.assertGreater(widths[2], widths[1])

    def test_click_opens_original_pixels_with_scrollbars(self):
        self.render(f"![Image]({self.key})")
        self.transcript.verticalScrollBar().setValue(0)
        position, _length, fmt = next(item for item in self.transcript._image_fragments() if item[2].name() == self.key)
        cursor = QTextCursor(self.transcript.document())
        cursor.setPosition(position)
        rect = self.transcript.document().documentLayout().blockBoundingRect(cursor.block())
        point = QPoint(int(rect.left() + fmt.width() / 2), int(rect.top() + fmt.height() / 2))
        self.assertEqual(self.transcript._image_at(point), self.key)
        QTest.mouseClick(self.transcript.viewport(), Qt.LeftButton, pos=point)
        QTest.qWait(20)
        preview = self.transcript._image_preview
        self.assertIsNotNone(preview)
        self.assertEqual(preview.image_label.pixmap().size(), self.image.size())
        self.assertGreater(preview.scroll_area.horizontalScrollBar().maximum(), 0)
        self.assertGreater(preview.scroll_area.verticalScrollBar().maximum(), 0)

    def test_native_image_deliverable_is_displayed_at_fit_size_and_keeps_original(self):
        exports = self.root / "exports"
        exports.mkdir()
        source = exports / "image.png"
        self.image.save(str(source))
        bundle = GeneratedBundle("image.png", (GeneratedFile("image.png", source=source, source_root=exports),), False)
        self.window._assistant_text = "![Image](exports/image.png)"
        self.window._render_assistant_message([bundle])
        QTest.qWait(30)
        key = "exports/image.png"
        self.assertEqual(self.transcript._images[key].size(), self.image.size())
        image_format = next(fmt for _pos, _length, fmt in self.transcript._image_fragments() if fmt.name() == key)
        self.assertLessEqual(image_format.width(), self.transcript.viewport().width() - 12)
        self.assertIn("Enregistrer le fichier", self.transcript.toPlainText())

    @staticmethod
    def network_reply(url, body=b"", error=QNetworkReply.NoError):
        reply = Mock(spec=QNetworkReply)
        reply.url.return_value = QUrl(url)
        reply.error.return_value = error
        reply.readAll.return_value = body
        reply.bytesAvailable.return_value = len(body)
        return reply

    @staticmethod
    def photo_bytes(width=64, height=48):
        buffer = QBuffer()
        buffer.open(QIODevice.WriteOnly)
        photo = QImage(width, height, QImage.Format_RGB32)
        photo.fill(QColor("#2563eb"))
        photo.save(buffer, "PNG")
        return buffer.data()

    def test_commons_thumbnail_keeps_markdown_and_click_loads_full_photo(self):
        markdown = (f"Photo : [Wikimedia Commons](https://commons.wikimedia.org/wiki/File:{self.commons_file})."
                    f"\n\n![Planche aux anneaux]({self.original})")
        small = self.network_reply(self.thumbnail, self.photo_bytes(960, 640))
        large = self.network_reply(self.original, self.photo_bytes(2400, 1600))
        with patch.object(self.transcript._network, "get", side_effect=[small, large]) as get:
            self.render(markdown)
            self.assertEqual(get.call_args.args[0].url(), QUrl(self.thumbnail))
            loading = self.transcript.document().resource(QTextDocument.ImageResource, QUrl(self.original))
            self.assertGreater(loading.width(), 1)
            small.finished.connect.call_args.args[0]()
            self.assertEqual(self.transcript._images[self.original].width(), 960)
            self.assertEqual(get.call_count, 1)
            position, _, fmt = self.transcript._image_fragments()[0]
            cursor = QTextCursor(self.transcript.document())
            cursor.setPosition(position)
            self.assertEqual(cursor.currentFrame().frameFormat().property(app.RESPONSE_MARKDOWN_PROPERTY), markdown)
            rect = self.transcript.document().documentLayout().blockBoundingRect(cursor.block())
            point = QPoint(int(rect.left() + fmt.width() / 2), int(rect.top() + fmt.height() / 2))
            QTest.mouseClick(self.transcript.viewport(), Qt.LeftButton, pos=point)
            preview = self.transcript._image_preview
            self.assertEqual(preview.image_label.pixmap().width(), 960)
            self.assertEqual(get.call_args.args[0].url(), QUrl(self.original))
            large.finished.connect.call_args.args[0]()
            self.assertEqual(preview.image_label.pixmap().size(), self.image.size())
            self.assertEqual(self.transcript._images[self.original].size(), self.image.size())
            self.assertNotIn(self.original, self.transcript._thumbnails)

    def test_missing_thumbnail_falls_back_to_direct_image(self):
        small = self.network_reply(self.thumbnail, b"not an image")
        original = self.network_reply(self.original, self.photo_bytes())
        with patch.object(self.transcript._network, "get", side_effect=[small, original]) as get:
            self.render(f"![Planche]({self.original})")
            small.finished.connect.call_args.args[0]()
            original.finished.connect.call_args.args[0]()
        self.assertEqual([call.args[0].url().toString() for call in get.call_args_list],
                         [self.thumbnail, self.original])
        self.assertEqual(self.transcript._images[self.original].width(), 64)

    def test_unavailable_original_keeps_thumbnail(self):
        small = self.network_reply(self.thumbnail, self.photo_bytes())
        original = self.network_reply(self.original, error=QNetworkReply.TimeoutError)
        with patch.object(self.transcript._network, "get", side_effect=[small, original]):
            self.render(f"![Planche]({self.original})")
            small.finished.connect.call_args.args[0]()
            self.transcript.show_image(self.transcript._images[self.original], self.original)
            original.finished.connect.call_args.args[0]()
        self.assertEqual(self.transcript._images[self.original].width(), 64)
        self.assertEqual(self.transcript._image_preview.image_label.pixmap().width(), 64)
        self.assertFalse(self.transcript._pending_images)

    def test_only_direct_commons_photos_use_thumbnail(self):
        for url in (self.thumbnail, self.original + "?size=full", self.original + ".gif",
                    self.original.replace("upload.wikimedia.org", "example.invalid")):
            self.assertIsNone(app.commons_thumbnail(QUrl(url)))

    def test_failed_image_is_replaced_by_the_source_pages_photo(self):
        original = "https://cdn.example.invalid/blocked.png"
        source = "https://example.invalid/products/tongs"
        fallback_url = "https://example.invalid/photos/tongs.png"
        replies = [self.network_reply(original, error=QNetworkReply.ContentAccessDenied),
                   self.network_reply(source, b'<meta content="/photos/tongs.png" property="og:image">'),
                   self.network_reply(fallback_url, self.photo_bytes())]
        with patch.object(self.transcript._network, "get", side_effect=replies) as get:
            self.render(f"[Voir la source]({source})\n\n![Pince]({original})")
            for reply in replies:
                reply.finished.connect.call_args.args[0]()
        self.assertEqual([call.args[0].url().toString() for call in get.call_args_list],
                         [original, source, fallback_url])
        self.assertEqual(self.transcript._images[original].width(), 64)
        self.assertTrue(self.transcript.document().find(str(app.tr("Image indisponible · ouvrir le lien"))).isNull())

    def test_when_page_is_blocked_the_image_fallback_links_to_the_source(self):
        original = "https://cdn.example.invalid/blocked.png"
        source = "https://example.invalid/products/tongs"
        replies = [self.network_reply(url, error=QNetworkReply.ContentAccessDenied) for url in (original, source)]
        with patch.object(self.transcript._network, "get", side_effect=replies) as get:
            self.render(f"[Voir la source]({source})\n\n![Pince]({original})")
            for reply in replies:
                reply.finished.connect.call_args.args[0]()
        self.assertEqual(get.call_count, 2)
        link = self.transcript.document().find(str(app.tr("Image indisponible · ouvrir le lien")))
        self.assertFalse(link.isNull())
        self.assertEqual(link.charFormat().anchorHref(), source)
