"""Player menu contracts with real Qt widgets, isolated settings and no media backend."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, call, patch

from PySide6.QtCore import QEvent, QPoint, QPointF, QSettings, Qt, QTimer
from PySide6.QtGui import QMouseEvent
from PySide6.QtTest import QTest
from PySide6.QtWidgets import (
    QApplication, QLabel, QLineEdit, QMainWindow, QMenu, QMessageBox, QPushButton,
)

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chikchik import config
from chikchik.backend import AudioTrack, SubtitleTrack
from chikchik.main_window import MainWindow


class Window(MainWindow):
    def __init__(self):
        QMainWindow.__init__(self)
        self.worker = self.source = self.info = None
        self._fullscreen = self._muted = False
        self._ui_mode = "normal"
        self._ui_ready = self._clip_hide_ui = False
        self.video = self._jkl = self._jkl_tap = self._window_drag_button = None
        self.format_button = QPushButton(self)
        self.scale_button = QPushButton(self)
        self.export_button = QPushButton(self)
        self.fmt, self.scale, self._scale_width = "mp4", 1.0, None
        self.fps_out = self._pending_open = None
        self._effective_crop = Mock(return_value=None)
        self._place_v2_tools = Mock()
        self._show_format = Mock()
        self._sync_window_recents = Mock()
        self._reveal_file = Mock()
        self.export = Mock()
        self._install_menu_actions()


def rows(menu):
    return [a.defaultWidget() for a in menu.actions() if not a.isSeparator()]


def choices(menu):
    return {r.choice_label.text(): r for r in rows(menu) if hasattr(r, "choice_label")}


def send_mouse(menu, event_type, target):
    point = target.mapToGlobal(target.rect().center())
    buttons = Qt.MouseButton.LeftButton if event_type == QEvent.Type.MouseButtonPress else Qt.MouseButton.NoButton
    event = QMouseEvent(event_type, QPointF(menu.mapFromGlobal(point)), QPointF(point),
                        Qt.MouseButton.LeftButton, buttons, Qt.KeyboardModifier.NoModifier)
    QApplication.sendEvent(menu, event)


class MenuTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        # PySide routes exceptions from signals and timers past unittest.
        self.errors = []
        self.enterContext(patch.object(sys, "excepthook", lambda _, exc, tb: self.errors.append(exc)))
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        store = QSettings(str(self.folder / "test.ini"), QSettings.Format.IniFormat)
        self.w = Window()
        with patch.object(config, "QSettings", return_value=store):
            self.w.config = config.Config()
        self.w.info = SimpleNamespace(width=640, height=360, fps=24, prores=False,
                                      sequence=None, audio=(), subtitles=())

    def tearDown(self):
        self.w.deleteLater()
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.app.processEvents()
        if self.errors:
            raise self.errors[0]

    def context_menu(self):
        self.w.show_menu(QPoint(50, 50))
        popup = self.app.activePopupWidget()
        self.assertIsInstance(popup, QMenu)
        return popup

    def test_actions_wait_for_dismissal_and_respect_busy_state(self):
        w = self.w
        w.worker = object()
        menu = self.context_menu()
        self.assertIs(menu.parentWidget(), w)
        self.assertTrue(menu.testAttribute(Qt.WidgetAttribute.WA_TranslucentBackground))
        for flag in (Qt.WindowType.FramelessWindowHint, Qt.WindowType.NoDropShadowWindowHint):
            self.assertTrue(menu.windowFlags() & flag)
        self.assertTrue(menu._hover.timer.isActive())
        items = choices(menu)
        self.assertFalse(items["Open"].enabled)
        self.assertTrue(items["Copy Frame"].enabled)
        QTest.mouseClick(items["Export"], Qt.MouseButton.LeftButton)
        self.assertTrue(menu.isVisible())
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        self.assertFalse(menu.isVisible())
        self.assertFalse(menu._hover.timer.isActive())
        w.worker = None
        for title, ask in (("Export", False), ("Export to…", True)):
            menu = self.context_menu()
            QTest.mouseClick(choices(menu)[title], Qt.MouseButton.LeftButton)
            self.assertFalse(menu.isVisible())
            w.export.assert_not_called()
            self.app.processEvents()
            w.export.assert_called_once_with(ask=ask)
            w.export.reset_mock()

    def test_track_submenus_close_the_root_and_dispatch_the_selected_track(self):
        w = self.w
        w.info.audio = (AudioTrack(1, 1, "aac", 2, "und", "", True),
                        AudioTrack(2, 2, "ac3", 6, "eng", "", False))
        w.info.subtitles = (SubtitleTrack(3, 1, "subrip", "rus", "", False, False),)
        w.audio, w.subtitle = w.info.audio[0], None
        w.set_audio, w.set_subtitle = Mock(), Mock()
        for title, hint, track, select in (("Audio Track", "1 · aac", w.info.audio[1], w.set_audio),
                                           ("Subtitles", "None", w.info.subtitles[0], w.set_subtitle)):
            menu = self.context_menu()
            row = choices(menu)[title]
            self.assertIn(hint, [label.text() for label in row.findChildren(QLabel)])
            sub = row.sub_menu
            sub.popup(QPoint(260, 50))
            QTest.mouseClick(choices(sub)[track.label()], Qt.MouseButton.LeftButton)
            self.assertFalse(menu.isVisible() or sub.isVisible())
            self.app.processEvents()
            select.assert_called_once_with(track)

    def test_recent_removal_refills_and_transfers_the_shortcut(self):
        w = self.w
        paths = [self.folder / f"clip{i}.mov" for i in range(11)]
        for path in reversed(paths):
            w.config.push_recent(str(path))
        menu = w._recent_menu(trigger=QPushButton(w))
        self.assertIs(menu._recent_tooltip.parentWidget(), menu)
        menu.popup(QPoint(20, 20))
        first = rows(menu)[0]
        shortcut = config.display_key("Ctrl+Shift+O")
        self.assertEqual(first._recent_shortcut.text(), shortcut)
        menu._hover._set(first)
        self.assertTrue(first._recent_remove.isVisible())
        first._recent_remove.click()
        self.assertEqual(len(w.config.recent()), 11)  # delete outside the click handler
        self.app.processEvents()
        self.assertTrue(menu.isVisible())
        self.assertEqual([r.toolTip() for r in rows(menu)], list(map(str, paths[1:])))
        self.assertEqual([r._recent_shortcut.text() for r in rows(menu)], [shortcut] + [""] * 9)
        w._sync_window_recents.assert_called_once()
        row = rows(menu)[2]
        menu._hover._set(row)
        row.findChild(QPushButton, "RecentFolder").click()
        self.assertFalse(menu.isVisible())
        w._reveal_file.assert_called_once_with(paths[3])

    def test_last_recent_closes_without_touching_open_file(self):
        w = self.w
        w.source = self.folder / "current.mov"
        w.config.push_recent(str(self.folder / "previous.mov"))
        w.config.push_recent(str(w.source))
        menu = w._recent_menu()
        menu.popup(QPoint(20, 20))
        self.assertEqual(len(rows(menu)), 1)
        rows(menu)[0]._recent_remove.click()
        self.app.processEvents()
        self.assertFalse(menu.isVisible())
        self.assertEqual(w.config.recent(), [str(w.source)])

    def run_popup(self, open_menu, trigger, interact):
        # Run inside QMenu.exec(), then report any failure outside the Qt callback.
        def inspect():
            menu = self.app.activePopupWidget()
            try:
                self.assertIsInstance(menu, QMenu)
                self.assertTrue(trigger.property("popupOpen"))
                interact(menu)
            finally:
                if menu is not None:
                    menu.close()

        # The window filter clears field focus on press, before a popup can be deleted.
        self.app.installEventFilter(self.w)
        try:
            QTimer.singleShot(0, self.w, inspect)
            open_menu()
        finally:
            self.app.removeEventFilter(self.w)
        if self.errors:
            raise self.errors.pop(0)
        self.assertIs(trigger.property("popupOpen"), False)
        self.app.processEvents()

    def test_format_choices_and_original_exception(self):
        w = self.w
        w.scale = 0.5
        w.set_format = Mock()

        def pick(menu):
            items = choices(menu)
            self.assertEqual(list(items), ["MP4", "GIF", "PNG", "Original"])
            self.assertEqual(items["MP4"].choice_mark.text(), "✓")
            self.assertEqual(items["Original"].enabled, w.info.prores)
            QTest.mouseClick(items["Original"], Qt.MouseButton.LeftButton)
            self.assertEqual(menu.isVisible(), not w.info.prores)

        self.run_popup(w._format_clicked, w.format_button, pick)
        w.set_format.assert_not_called()
        w.info.prores = True
        self.run_popup(w._format_clicked, w.format_button, pick)
        w.set_format.assert_called_once_with("copy")

    def test_trigger_dismisses_without_replaying_click(self):
        def dismiss(menu):
            send_mouse(menu, QEvent.Type.MouseButtonPress, self.w.format_button)
            self.assertFalse(menu.isVisible())
            self.assertTrue(menu.testAttribute(Qt.WidgetAttribute.WA_NoMouseReplay))

        self.run_popup(self.w._format_clicked, self.w.format_button, dismiss)

    def test_width_commit_cancel_dismiss_and_preset_precedence(self):
        w = self.w
        w.set_scale = Mock()

        def edit(menu):
            width = menu.findChild(QLineEdit, "CustomScaleWidth")
            QTest.mouseClick(width, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            self.assertIs(menu.focusWidget(), width)
            self.assertEqual(width.selectedText(), "640")
            QTest.keyClicks(width, "320")
            self.assertIn("×180", [label.text() for label in menu.findChildren(QLabel)])
            if action == "preset":
                QTest.mouseClick(choices(menu)["0.5×"], Qt.MouseButton.LeftButton)
            elif action == "dismiss":
                send_mouse(menu, QEvent.Type.MouseButtonPress, w.scale_button)
            else:
                QTest.keyClick(width, action)
            self.assertFalse(menu.isVisible())

        commit = [call(1.0, width=320)]
        for action, expected in ((Qt.Key.Key_Return, commit), (Qt.Key.Key_Escape, []),
                                 ("dismiss", commit), ("preset", [call(0.5)])):
            with self.subTest(action=action):
                w.set_scale.reset_mock()
                self.run_popup(w._scale_clicked, w.scale_button, edit)
                self.assertEqual(w.set_scale.call_args_list, expected)

    def test_export_sees_pending_width_exactly_once(self):
        w = self.w
        # A visible target outside the popup, without showing the media window.
        w.export_button = QPushButton("Export")
        self.addCleanup(w.export_button.close)
        w.export_button.move(500, 400)
        w.export_button.show()
        widths = []
        w.export_button.clicked.connect(lambda: widths.append(w._scale_width))

        def export(menu):
            width = menu.findChild(QLineEdit, "CustomScaleWidth")
            QTest.mouseClick(width, Qt.MouseButton.LeftButton)
            self.app.processEvents()
            QTest.keyClicks(width, "321")
            send_mouse(menu, QEvent.Type.MouseButtonPress, w.export_button)
            self.assertTrue(menu.isVisible())
            send_mouse(menu, QEvent.Type.MouseButtonRelease, w.export_button)
            self.assertFalse(menu.isVisible())
            self.assertEqual(w._scale_width, 321)
            self.assertFalse(widths)

        self.run_popup(w._scale_clicked, w.scale_button, export)
        self.assertEqual(widths, [321])

    def test_error_finishes_audio_before_plain_selectable_dialog(self):
        w = self.w
        w.video = Mock()
        w._early_audio_token = object()
        text = "<b>unopened file</b> & details"
        dialogs = []

        def inspect(box):
            dialogs.append(box)
            w.video._finish_audio_swap.assert_called_once_with(w._early_audio_token)
            self.assertIs(box.parentWidget(), w)
            # QMessageBox ignores the window title on macOS, even offscreen.
            self.assertEqual(box.windowTitle(), "" if sys.platform == "darwin" else "Open")
            self.assertEqual(box.text(), text)
            self.assertEqual(box.textFormat(), Qt.TextFormat.PlainText)
            self.assertEqual(box.textInteractionFlags(), Qt.TextInteractionFlag.TextSelectableByMouse
                             | Qt.TextInteractionFlag.TextSelectableByKeyboard)
            self.assertTrue(box.findChild(QLabel, "qt_msgbox_label").wordWrap())

        with patch.object(QMessageBox, "exec", inspect):
            w._error("Open", text)
        self.assertEqual(len(dialogs), 1)


if __name__ == "__main__":
    unittest.main()
