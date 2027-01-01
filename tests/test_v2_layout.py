"""Layout regressions that can run without video, audio or a desktop."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QSettings, Qt
from PySide6.QtGui import QKeyEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QVBoxLayout, QWidget

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chikchik import config, main_window, win_frame
from chikchik.popovers import HotkeysPopover, SettingsPopover
from chikchik.widgets import portable_combo


class LayoutTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        with patch.dict(os.environ, {"QT_QPA_PLATFORM": "offscreen"}):
            cls.app = QApplication.instance() or QApplication([])

    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        store = QSettings(str(Path(tmp.name) / "layout.ini"), QSettings.Format.IniFormat)
        with patch.object(config, "QSettings", return_value=store):
            self.config = config.Config()

    def test_saved_mode(self):
        self.assertEqual(self.config.ui_mode(), "normal")
        for saved, expected in (("hidden", "hidden"), ("minimal", "normal"),
                                ("normal", "normal"), ("unknown", "normal")):
            self.config._store.setValue("window/ui_mode", saved)
            self.assertEqual(self.config.ui_mode(), expected)

    def test_reserved_physical_shortcut(self):
        ctrl = Qt.KeyboardModifier.ControlModifier
        shift = Qt.KeyboardModifier.ShiftModifier
        self.assertEqual(self.config.owner_of("Ctrl+\\"), "Hide UI")
        self.assertNotIn("minimize_ui", config.MENU_SHORTCUTS)
        with patch.object(win_frame, "ENABLED", True):
            # Windows can report the same physical key as | (EN) or / (RU).
            for char in ("\\", "|", "/"):
                event = QKeyEvent(QEvent.Type.KeyPress, ord(char), ctrl | shift,
                                  0x2B, win_frame.VK_OEM_5, 0, char)
                combo = portable_combo(event)
                self.assertEqual(combo, "Ctrl+Shift+\\")
                self.assertTrue(self.config.owner_of(combo, exclude="trim"))
            slash = QKeyEvent(QEvent.Type.KeyPress, ord("/"), ctrl | shift,
                              win_frame.SCAN_SLASH, 0xBF, 0, "/")
            self.assertEqual(portable_combo(slash), "Ctrl+Shift+/")

    @patch.object(main_window, "sys", SimpleNamespace(platform="win32"))
    @patch.object(main_window, "USE_IOSURFACE", False)
    @patch.object(win_frame, "ENABLED", True)
    def test_windows_hide_ui_dispatch(self):
        view = QWidget()
        view._ui_ready = view._clip_hide_ui = True
        view._active_v2_tooltip = view._jkl = view._jkl_tap = None
        view._jkl_keys = {}
        view.video = QWidget(view)
        view.toggle_hide_ui = Mock()
        field = QLineEdit(view)
        ctrl = Qt.KeyboardModifier.ControlModifier
        shifted = ctrl | Qt.KeyboardModifier.ShiftModifier
        for target in (view.video, field):
            for char, mods in (("\\", ctrl), ("|", shifted), ("/", shifted)):
                view.toggle_hide_ui.reset_mock()
                for kind, repeat in ((QEvent.Type.ShortcutOverride, False),
                                     (QEvent.Type.KeyPress, False),
                                     (QEvent.Type.KeyPress, True)):
                    event = QKeyEvent(kind, ord(char), mods, 0x2B, win_frame.VK_OEM_5,
                                      0, char, repeat)
                    event.ignore()
                    self.assertTrue(main_window.MainWindow.eventFilter(view, target, event))
                    self.assertTrue(event.isAccepted())
                self.assertEqual(view.toggle_hide_ui.call_count, int(mods == ctrl))

    def test_popovers_without_parent_layout_flag(self):
        parent = QWidget()
        parent.time_field = SimpleNamespace(clickable_prefix=True)
        settings = SettingsPopover(self.config, parent=parent)
        hotkeys = HotkeysPopover(self.config, parent=parent)
        self.assertTrue(settings.panel.property("v2Popover"))
        self.assertTrue(hotkeys.panel.property("v2Popover"))
        self.assertTrue(hotkeys.caps["fmt_gif"].property("formatPlaceholder"))
        self.assertIn("Click on the clock", [ref.accessibleName() for ref in hotkeys._refs])
        parent.time_field.clickable_prefix = False
        fallback = HotkeysPopover(self.config, parent=parent)
        self.assertIn("Ctrl+Click on the clock", [ref.accessibleName() for ref in fallback._refs])
        self.assertEqual(settings.default_format.buttons["mp4"].text(), "MP4")
        for mode in ("gif", "none", "mp4"):
            settings.set_encoder_mode(mode)
            for section in settings._encoder_sections:
                self.assertEqual(section.isHidden(), mode != "mp4")
            for section in settings._gif_encoder_sections:
                self.assertEqual(section.isHidden(), mode != "gif")

    @patch.object(main_window, "USE_IOSURFACE", False)
    def test_overlay_reuses_bars_and_cancels_fades(self):
        # Use the real Qt layout and reveal animations without an mpv surface.
        central = QWidget()
        root = QVBoxLayout(central)
        title, video, panels = QWidget(), QWidget(), QWidget()
        for widget in (title, video, panels):
            root.addWidget(widget)
        title._place_controls = lambda: None
        top = main_window._Reveal(central, title, "title", "top", shown=True)
        bottom = main_window._Reveal(central, panels, "panel", "bottom", shown=True)
        view = SimpleNamespace(
            _central=central, _root=root, _window_title=title, panels=panels,
            _title_reveal=top, _panels_reveal=bottom, _overlay=False,
            _windows_caption=False, _clip_hide_ui=False, _expanded_caption=False,
            _mac_fullscreen_observer=None, _show_cursor=lambda: None,
            _sync_v2_minimum_size=lambda: None, _place_overlay=lambda: None,
        )

        def layout(mode, full):
            view._ui_mode, view._fullscreen = mode, full
            main_window.MainWindow._apply_layout(view, skip_fit=True)

        for mode, full in (("normal", True), ("hidden", False)):
            layout(mode, full)
            self.assertEqual(root.count(), 1)
            self.assertIs(root.itemAt(0).widget(), video)
            for bar in (top, bottom):
                self.assertTrue(bar.active)
                self.assertTrue(bar.widget.isHidden())
                bar.set_shown(True, animate=False)
            layout(mode, full)
            for bar in (top, bottom):
                self.assertTrue(bar.shown)
                bar.set_shown(False, animate=True)
                self.assertTrue(bar.fading)
            layout("normal", False)
            layout("normal", False)
            self.assertEqual(root.count(), 3)
            self.assertEqual([root.indexOf(w) for w in (title, video, panels)], [0, 1, 2])
            for bar in (top, bottom):
                self.assertFalse(bar.active or bar.fading or bar.widget.isHidden())
                self.assertIsNone(bar.widget.graphicsEffect())


if __name__ == "__main__":
    unittest.main()
