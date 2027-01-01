"""Layout regressions that can run without video, audio or a desktop."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

from PySide6.QtCore import QEvent, QRect, QSettings, Qt
from PySide6.QtGui import QKeyEvent, QWindowStateChangeEvent
from PySide6.QtWidgets import QApplication, QLineEdit, QMainWindow, QPushButton, QVBoxLayout, QWidget

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chikchik import config, main_window, win_frame, window_chrome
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
        view._is_export_key = main_window.MainWindow._is_export_key
        view.video = QWidget(view)
        view.toggle_hide_ui = Mock()
        field = QLineEdit(view)
        ctrl = Qt.KeyboardModifier.ControlModifier
        shift = Qt.KeyboardModifier.ShiftModifier
        for target in (view.video, field):
            for char, mods in (("\\", ctrl), ("\\", ctrl | shift), ("|", ctrl | shift), ("/", ctrl | shift),
                               ("\\", ctrl | Qt.KeyboardModifier.KeypadModifier)):
                view.toggle_hide_ui.reset_mock()
                for kind, repeat in ((QEvent.Type.ShortcutOverride, False),
                                     (QEvent.Type.KeyPress, False),
                                     (QEvent.Type.KeyPress, True)):
                    event = QKeyEvent(kind, ord(char), mods, 0x2B, win_frame.VK_OEM_5,
                                      0, char, repeat)
                    event.ignore()
                    self.assertTrue(main_window.MainWindow.eventFilter(view, target, event))
                    self.assertTrue(event.isAccepted())
                self.assertEqual(view.toggle_hide_ui.call_count, int(not mods & shift))
            alt = ctrl | Qt.KeyboardModifier.AltModifier
            for char, mods in (("\\", alt), ("\\", alt | shift), ("|", alt | shift), ("/", alt | shift)):
                prefix = "Ctrl+Alt+Shift+" if mods & shift else "Ctrl+Alt+"
                view.toggle_hide_ui.reset_mock()
                for kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
                    with self.subTest(char=char, mods=mods, kind=kind, target=target):
                        event = QKeyEvent(kind, ord(char), mods, 0x2B, win_frame.VK_OEM_5, 0, char)
                        combo = portable_combo(event)
                        self.assertEqual(combo, prefix + char)
                        self.assertFalse(self.config.owner_of(combo))
                        event.ignore()
                        self.assertFalse(main_window.MainWindow.eventFilter(view, target, event))
                        self.assertFalse(event.isAccepted())
                        view.toggle_hide_ui.assert_not_called()

    @patch.object(main_window, "sys", SimpleNamespace(platform="win32"))
    @patch.object(window_chrome, "sys", SimpleNamespace(platform="win32"))
    @patch.object(win_frame, "caption_button_width", return_value=138)
    def test_hidden_caption_state_and_vertical_moves(self, _width):
        class Window(main_window.MainWindow):
            def __init__(self):
                QMainWindow.__init__(self)  # No media backend.

        view = Window()
        view._central = QWidget(view)
        view.panels = QWidget(view._central)
        view._window_title = title = window_chrome._WindowTitle(view, QPushButton(), QPushButton())
        view._ui_ready = view._overlay = True
        view._mac_poll_suspended = view._clip_hide_ui = False
        view._mac_fullscreen_observer = None
        view._apply_pin = view._place_v2_tools = lambda: None
        view.toast = Mock()
        view.toast.isVisible.return_value = False
        view.isMaximized = lambda: not view._fullscreen
        view.isFullScreen = lambda: view._fullscreen
        title.setGeometry(0, 33, 960, 33)
        title.hide()
        button = title._caption_buttons[win_frame.HTMAXBUTTON]
        for native, move in ((False, False), (True, False), (True, True)):
            with self.subTest(windows_caption=native, move=move):
                view._windows_caption = native
                view._fullscreen = False
                title._place_controls()
                for full, label, tip in ((True, "Exit Fullscreen", "Exit Fullscreen"),
                                         (False, "Restore", "")):
                    view._fullscreen = full
                    if move:
                        y = 0 if full else 33
                        view._overlay_area = lambda: QRect(0, y, 960, 540)
                        view._place_overlay()
                        self.assertEqual(title.y(), y)
                    else:
                        view.changeEvent(QWindowStateChangeEvent(Qt.WindowState.WindowNoState))
                    self.assertTrue(title.isHidden())
                    self.assertEqual((button.accessibleName(), button.toolTip()), (label, tip))

    def make_title(self, platform):
        view = QMainWindow()
        view._central = QWidget(view)
        view._show_window_recents = Mock()
        view._minimize_from_title = Mock()
        view.toggle_fullscreen = Mock()
        view._windows_caption = view._fullscreen = view._overlay = False
        view._mac_v2_overlay_title = lambda: view._overlay
        view._mac_fullscreen_observer = None
        with patch.object(window_chrome, "sys", SimpleNamespace(platform=platform)):
            title = window_chrome._WindowTitle(view, QPushButton(), QPushButton())
        title.resize(960, title.HEIGHT)
        return view, title

    def test_title_recents_and_filename(self):
        view, title = self.make_title("linux")
        title.set_title("", False, True, empty=True)
        self.assertTrue(title.trigger.isHidden())
        name = "A & B <1>.mp4"
        title.set_title(name, False, True, empty=False)
        self.assertIn("A &amp; B &lt;1&gt;", title.caption.text())
        self.assertTrue(title.chevron.isHidden())
        self.assertFalse(title.trigger.isEnabled())
        long_name = "frame" * 100 + ".mov"
        for idle in (False, True):
            title.set_title(long_name, True, idle, empty=False)
            self.assertEqual(title.trigger.accessibleName(), long_name)
            self.assertEqual(title.trigger.toolTip(), long_name)
            self.assertIn(".mov", title.caption.text())
            self.assertNotIn("frame" * 100, title.caption.text())
            self.assertFalse(title.chevron.isHidden())
            self.assertEqual(title.trigger.isEnabled(), idle)
            title.trigger.click()
        view._show_window_recents.assert_called_once()

    def test_mac_overlay_caption_lights(self):
        view, title = self.make_title("darwin")
        self.assertTrue(title._caption_lights.isHidden())
        view._overlay = True
        light = title._fullscreen_light
        for full, glyph, label in ((True, "exit", "Exit Fullscreen"), (False, "enter", "Enter Fullscreen")):
            view._fullscreen = full
            title._place_controls()
            self.assertFalse(title._caption_lights.isHidden())
            self.assertEqual((light.glyph, light.accessibleName(), light.toolTip()), (glyph, label, label))
        light.click()
        view.toggle_fullscreen.assert_called_once()
        view._overlay = False
        title._place_controls()
        self.assertTrue(title._caption_lights.isHidden())
        self.assertTrue(title._caption_alignment.isActive())

    @patch.object(win_frame, "caption_button_width", return_value=139)
    def test_caption_hit_targets(self, _width):
        view, title = self.make_title("win32")
        view._windows_caption = True
        title._place_controls()
        start = title.width() - 139
        for hit in (win_frame.HTMINBUTTON, win_frame.HTMAXBUTTON, win_frame.HTCLOSE):
            rect = title._caption_buttons[hit].geometry()
            self.assertEqual(rect.left(), start)
            self.assertEqual(title.caption_hit_at(rect.topLeft()), hit)
            self.assertEqual(title.caption_hit_at(rect.bottomRight()), hit)
            self.assertTrue(title.over_button(rect.center()))
            start = rect.right() + 1
        self.assertEqual(start, title.width())
        view._windows_caption = False
        title._place_controls()
        self.assertEqual(title.caption_hit_at(rect.center()), 0)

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
    @patch.object(window_chrome, "USE_IOSURFACE", False)
    def test_overlay_reuses_bars_and_cancels_fades(self):
        # Use the real Qt layout and reveal animations without an mpv surface.
        central = QWidget()
        root = QVBoxLayout(central)
        title, video, panels = QWidget(), QWidget(), QWidget()
        for widget in (title, video, panels):
            root.addWidget(widget)
        title._place_controls = lambda: None
        top = window_chrome._Reveal(central, title, "title", "top", shown=True)
        bottom = window_chrome._Reveal(central, panels, "panel", "bottom", shown=True)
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

        layout("hidden", False)
        for full, fading, visible in ((True, top, bottom), (False, bottom, top)):
            visible.set_shown(True, animate=False)
            fading.set_shown(True, animate=False)
            fading.set_shown(False, animate=True)
            layout("hidden", not full)
            self.assertTrue(fading.fading)
            layout("hidden", full)
            self.assertFalse(fading.fading)
            self.assertTrue(fading.widget.isHidden())
            self.assertIsNone(fading.widget.graphicsEffect())
            self.assertTrue(visible.shown)
        layout("normal", False)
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
