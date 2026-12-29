"""Settings and Hotkeys popovers."""
from __future__ import annotations

import sys

from PySide6.QtCore import QEvent, QRectF, Qt, QTimer, QUrl, Signal
from PySide6.QtGui import QColor, QDesktopServices, QIcon, QKeyEvent, QPainter, QPen
from PySide6.QtWidgets import (QApplication, QFrame, QGridLayout, QHBoxLayout, QLabel, QPushButton,
                               QScrollArea, QScrollBar, QToolTip, QVBoxLayout, QWidget)

from . import context_menu
from . import theme
from . import updates
from . import win_frame
from .config import ESC_KEY, HOTKEY_ACTIONS, MENU_SHORTCUTS, SCALE_PRESETS, Config, display_key
from .version import APP_NAME, BUILD, VERSION
from .widgets import CheckBox, Popover, Segmented, button, dim_label, portable_combo


class SettingsPopover(Popover):
    """T25 order: Playback → Quality → Speed → Default Format → Export → Explorer Menu →
    Updates → version + update button (T33). Width follows the content (widest row
    + 16 px on both sides)."""

    def __init__(self, config: Config, checker: updates.UpdateChecker | None = None,
                 parent=None):
        super().__init__("Settings", parent)
        self.pos_name = "settings"
        self.toggle_keys = (MENU_SHORTCUTS["settings"][1],)          # 9a: Ctrl+K closes too
        self.config = config
        self._encoder_titles: list[QLabel] = []
        self._encoder_sections: list[QWidget] = []
        self._gif_encoder_titles: list[QLabel] = []
        self._gif_encoder_sections: list[QWidget] = []
        self._gif_v1_box: QWidget | None = None
        self._settings_root = self.body
        if self.v2:
            self._settings_scroll = _PopoverScrollArea()
            self._settings_scroll.setFrameShape(QFrame.Shape.NoFrame)
            self._settings_scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            self._settings_scroll.setWidgetResizable(True)
            self._settings_content = QWidget()
            self._settings_root = QVBoxLayout(self._settings_content)
            self._settings_root.setContentsMargins(0, 0, 0, 0)
            self._settings_root.setSpacing(0)
            self._settings_scroll.setWidget(self._settings_content)
            # Let the rounded panel paint behind the scroll contents.
            self._settings_content.setAutoFillBackground(False)
            self._settings_scroll.viewport().setAutoFillBackground(False)
            self.body.addWidget(self._settings_scroll)
        self._settings_body = self._settings_section()

        self._settings_body.addWidget(self._section_label("Playback"))
        self.autoplay = CheckBox("Autoplay")
        self.autoplay.setToolTip("Start playing when a file opens")
        self.autoplay.toggled.connect(lambda on: config.set_flag("autoplay", on))
        self._settings_body.addWidget(self.autoplay)
        self._section_end()

        self.quality = self._section("Quality", [
            ("high", "High", "CRF 18"),
            ("normal", "Medium", "CRF 20"),
            ("small", "Low", "CRF 25"),
        ], "quality", hint="Higher quality — bigger file.", encoder=True)
        self.speed = self._section("Speed", [
            ("fast", "Fast", "x264 preset fast"),
            ("medium", "Medium", "x264 preset medium"),
            ("slow", "Slow", "x264 preset slow"),
        ], "speed", hint="Slower — smaller file, same quality.", encoder=True)
        self.gif_quality = self._section("Quality", [
            ("high", "High", "gifski Q100"),
            ("medium", "Medium", "gifski Q95"),
            ("low", "Low", "gifski Q85"),
        ], "gif_quality", hint="Higher quality — bigger file.", gif_encoder=True)
        for section in self._gif_encoder_sections:
            section.setVisible(False)
        if self._gif_v1_box is not None:
            self._gif_v1_box.setVisible(False)

        self._settings_body.addWidget(self._section_label("Default Format"))
        self.default_format = Segmented([
            ("mp4", "MP4" if self.v2 else ".mp4", ""),
            ("gif", "GIF" if self.v2 else ".gif", ""),
            ("png", "PNG" if self.v2 else ".png", ""),
            ("copy", "Original", "Source container, no re-encoding"),
        ])
        self.default_format.selected.connect(lambda v: config.set("default_format", v))
        self.default_format.setProperty("v2SettingsChoices", self.v2)
        self._settings_body.addWidget(self.default_format)
        self.last_used = CheckBox("Last Used")
        self.last_used.setToolTip("Open files with the format of the last export")
        self.last_used.toggled.connect(lambda on: config.set_flag("last_used", on))
        self._settings_body.addWidget(self.last_used)
        self._section_end()

        if self.v2:
            self.default_scale = self._section("Default Scale", [
                *((key, f"{value:.2f}".rstrip("0").rstrip(".") + "×", "")
                  for key, value in SCALE_PRESETS.items()),
                ("W", "W", "Use the saved custom width. Uses 1× until a width is entered."),
            ], "default_scale", last=True)
            self.default_scale.setObjectName("DefaultScaleChoices")
            self.default_scale.layout().setSpacing(3)
            for key in ("1.00", "W"):
                self.default_scale.buttons[key].setFixedSize(30, 24)
            self.setFixedWidth(self.V2_WIDTH + 20)
            self.last_scale_used = CheckBox("Last Used")
            self.last_scale_used.setToolTip("Open files with the scale of the last successful export")
            self.last_scale_used.toggled.connect(lambda on: config.set_flag("last_scale_used", on))
            self._settings_body.addWidget(self.last_scale_used)
            self._section_end()

        self.save_to = self._section("Export", [
            ("same", "Same Folder", "Save next to the source as name.cut.mp4"),
            ("ask", "Ask", "Choose where to save each time"),
        ], "save_to")

        # T30: Explorer right-click items, applied at once (Windows only)
        self.explorer: dict[str, CheckBox] = {}
        if context_menu.ENABLED:
            self._settings_body.addWidget(self._section_label("Explorer Menu"))
            for item, title in (("main", "ChikChik!"), ("gif", "ChikChik! → GIF")):
                box = CheckBox(title)
                box.setToolTip("Right-click menu of video files")
                box.toggled.connect(lambda on, i=item: self._explorer_toggled(i, on))
                self._settings_body.addWidget(box)
                self.explorer[item] = box
            self._section_end()

        # T33: Updates (mockups Frame 184, 47, 49–52; checkbox instead of Auto | Manual)
        self._settings_body.addWidget(self._section_label("Updates"))
        self.update_auto = CheckBox("Check Automatically")
        self.update_auto.setToolTip("Once a day when ChikChik starts")
        self.update_auto.toggled.connect(lambda on: config.set_flag("update_auto", on))
        self._settings_body.addWidget(self.update_auto)

        if self.v2:
            self._section_end()
            self.body.setContentsMargins(0, 0, 0, 0)
            self._settings_body.setContentsMargins(12, 9, 12, 12)
        else:
            self._settings_body.addSpacing(14)
        separator = "\n" if self.v2 else " · "
        version = dim_label(separator.join(filter(None, (f"{APP_NAME} {VERSION}", BUILD))))
        version.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self._settings_body.addWidget(version)

        self.checker = checker
        self._update_state = "idle"     # idle | checking | latest | available | error
        self._update_page = ""
        self.update_button = button()
        if self.v2:
            self.update_button.setObjectName("PopoverFooterButton")
        metrics = self.update_button.fontMetrics()
        self.update_button.setFixedWidth(32 + max(          # fixed: no jump between states
            metrics.horizontalAdvance(t) for t in ("Check for Updates", "Update to 10.10.10")))
        self.update_button.clicked.connect(self._update_clicked)
        row = QHBoxLayout()
        row.setContentsMargins(0, 0, 0, 0)
        row.addStretch(1)
        row.addWidget(self.update_button)
        row.addStretch(1)
        self._settings_body.addSpacing(theme.GAP)
        self._settings_body.addLayout(row)
        if checker is not None:
            checker.finished.connect(self._update_checked)
        self._reset_update_button()

        config.changed.connect(self.refresh)
        self.refresh()

    def _section_label(self, title: str) -> QLabel:
        return dim_label(title) if self.v2 else QLabel(title)

    def _settings_section(self) -> QVBoxLayout:
        if not self.v2:
            return self.body
        section = QWidget()
        outer = QVBoxLayout(section)
        outer.setContentsMargins(0, 0, 0, 0)
        outer.setSpacing(0)
        layout = QVBoxLayout()
        layout.setContentsMargins(12, 9, 12, 9)
        layout.setSpacing(6)
        outer.addLayout(layout)
        self._settings_root.addWidget(section)
        return layout

    def _section_end(self) -> None:
        if self.v2:
            line = QFrame()
            line.setObjectName("PopoverDivider")
            line.setFixedHeight(1)
            self._settings_body.parentWidget().layout().addWidget(line)
            self._settings_body = self._settings_section()
        else:
            self._settings_body.addSpacing(10)

    def _section(self, title: str, options, key: str, last: bool = False,
                 hint: str = "", encoder: bool = False, gif_encoder: bool = False) -> Segmented:
        target = self._settings_body
        if gif_encoder and not self.v2:
            box = QWidget()
            target = QVBoxLayout(box)
            target.setContentsMargins(0, 0, 0, 0)
            target.setSpacing(6)
            self._settings_body.addWidget(box)
            self._gif_v1_box = box
        label = self._section_label(title)
        target.addWidget(label)
        seg = Segmented(options)
        seg.setProperty("v2SettingsChoices", self.v2)
        seg.selected.connect(lambda value, k=key: self.config.set(k, value))
        target.addWidget(seg)
        if hint:
            if self.v2:
                label.setToolTip(hint)
                label.setFocusPolicy(Qt.FocusPolicy.TabFocus)
            else:
                target.addWidget(dim_label(hint))
        if encoder:
            if self.v2:
                self._encoder_sections.append(self._settings_body.parentWidget())
            else:
                self._encoder_titles.append(label)
        if gif_encoder:
            if self.v2:
                self._gif_encoder_sections.append(self._settings_body.parentWidget())
            else:
                self._gif_encoder_titles.append(label)
        if not last:
            if gif_encoder and not self.v2:
                target.addSpacing(10)
            else:
                self._section_end()
        return seg

    def _explorer_toggled(self, item: str, on: bool) -> None:
        try:
            context_menu.set_installed(item, on)
        except OSError:
            pass
        self.explorer[item].set_checked(context_menu.is_installed(item))

    def set_encoder_enabled(self, enabled: bool) -> None:
        """Backwards-compatible helper for MP4 encoder section visibility."""
        self.set_encoder_mode("mp4" if enabled else "none")

    def set_encoder_mode(self, mode: str) -> None:
        """Show encoder settings for the active export format ('mp4', 'gif', or 'none')."""
        show_mp4 = mode == "mp4"
        show_gif = mode == "gif"
        if self.v2:
            changed = (
                any(section.isHidden() == show_mp4 for section in self._encoder_sections)
                or any(section.isHidden() == show_gif for section in self._gif_encoder_sections)
            )
            for section in self._encoder_sections:
                section.setVisible(show_mp4)
            for section in self._gif_encoder_sections:
                section.setVisible(show_gif)
            if changed and self.isVisible():
                bounds = self.screen().availableGeometry()
                self._fit_settings_height(bounds.height())
                self.move(self.x(), max(bounds.top(), min(self.y(), bounds.bottom() + 1 - self.height())))
            return
        for seg in (self.quality, self.speed):
            seg.setEnabled(show_mp4)
        for label in self._encoder_titles:
            label.setProperty("dim", not show_mp4)
            theme.repolish(label)
        if self._gif_v1_box is not None:
            self._gif_v1_box.setVisible(show_gif)

    def refresh(self) -> None:
        for seg, key in ((self.quality, "quality"), (self.gif_quality, "gif_quality"),
                         (self.speed, "speed"), (self.save_to, "save_to"),
                         (self.default_format, "default_format")):
            seg.set_value(self.config.get(key))
        self.autoplay.set_checked(self.config.flag("autoplay"))
        last = self.config.flag("last_used")
        self.last_used.set_checked(last)
        self.default_format.setEnabled(not last)   # the picked one stays highlighted
        if self.v2:
            last_scale = self.config.flag("last_scale_used")
            self.default_scale.set_value(self.config.get("default_scale"))
            self.last_scale_used.set_checked(last_scale)
            self.default_scale.setEnabled(not last_scale)
        for item, box in self.explorer.items():     # the registry is the truth
            box.set_checked(context_menu.is_installed(item))
        self.update_auto.set_checked(self.config.flag("update_auto"))

    # --- T33 update button
    def _set_update_button(self, state: str, version: str = "", page: str = "") -> None:
        self._update_state = state
        self._update_page = page
        text = {"idle": "Check for Updates", "checking": "Checking…", "latest": "Up to Date ✓",
                "available": f"Update to {version}", "error": "Can't Connect"}[state]
        self.update_button.setText(text)
        self.update_button.setEnabled(state not in ("checking", "latest"))
        self.update_button.setToolTip(
            "Open the release page" if state == "available" else
            self._error_tip() if state == "error" else "")

    def _error_tip(self) -> str:
        tip = "Try again — check your connection or firewall"
        if self.checker is not None and self.checker.last_error:
            tip += "\n" + self.checker.last_error
        return tip

    def _reset_update_button(self) -> None:
        """Each opening: a known newer version → `Update to …`; a check still running →
        `Checking…`; otherwise `Check for Updates` (Up to Date / Can't Connect don't stay)."""
        if self.checker is not None and self.checker.busy:
            if self._update_state != "checking":
                self._set_update_button("checking")
            return
        known = self.config.update_state(updates.source_url())
        if updates.is_newer(known["latest"]):
            self._set_update_button("available", known["latest"],
                                    known["page"] or updates.RELEASES_URL)
        else:
            self._set_update_button("idle")

    def _update_clicked(self) -> None:
        if self._update_state == "available":
            QDesktopServices.openUrl(QUrl(self._update_page or updates.RELEASES_URL))
        elif self.checker is not None:
            self.checker.check(manual=True)      # busy (auto check running) → wait for it
            self._set_update_button("checking")

    def _update_checked(self, ok: bool, version: str, page: str, _manual: bool) -> None:
        if ok and updates.is_newer(version):
            self._set_update_button("available", version, page)
        elif self._update_state == "checking":
            self._set_update_button("latest" if ok else "error")

    def eventFilter(self, obj, event) -> bool:
        if (obj in self._encoder_titles or obj in self._gif_encoder_titles) and obj.toolTip():
            if event.type() == QEvent.Type.FocusIn:
                QToolTip.showText(obj.mapToGlobal(obj.rect().bottomLeft()), obj.toolTip(), obj)
            elif event.type() == QEvent.Type.FocusOut:
                QToolTip.hideText()
        return super().eventFilter(obj, event)

    def popup_over(self, widget) -> None:
        self.refresh()
        self._reset_update_button()
        if self.v2:
            self._fit_settings_height(self._popup_screen(widget).availableGeometry().height())
        super().popup_over(widget)

    def _fit_settings_height(self, available: int) -> None:
        self._settings_root.activate()
        chrome = self.V2_BAR_HEIGHT + 3  # title, separator and panel borders
        height = max(1, min(self._settings_root.sizeHint().height(), available - chrome))
        self._settings_scroll.setFixedHeight(height)
        self.setFixedHeight(height + chrome)


def _draw_keycaps(widget: QWidget, painter: QPainter, parts: list[tuple[str, bool]],
                  *, dimmed: bool, field: bool = False, trailing_icon: QIcon | None = None) -> None:
    metrics = widget.fontMetrics()
    foreground = QColor("#666666" if dimmed else theme.TEXT)
    stroke = QColor("#333333" if dimmed else "#545454")
    placeholder = bool(widget.property("formatPlaceholder"))
    if widget.property("error"):
        foreground = QColor(theme.ERROR_FG)
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    icon_width = 15 if trailing_icon is not None else 0  # 12 px icon and 3 px gap
    if _keycaps_width(widget, parts) + icon_width + 4 > widget.width():
        parts = [("…", False), *parts]
        while len(parts) > 1 and _keycaps_width(widget, parts) + icon_width + 4 > widget.width():
            del parts[1]
    content_width = _keycaps_width(widget, parts) + icon_width
    # Reserve two pixels at the right for the capture background in both states.
    x = ((widget.width() - content_width) / 2 if placeholder
         else widget.width() - content_width - 2)
    if field:
        color = theme.ERROR_BG if widget.property("error") else "#333333"
        painter.setBrush(QColor(color))
        painter.setPen(Qt.PenStyle.NoPen)
        radius = 6 if placeholder else 8
        painter.drawRoundedRect(QRectF(0, 0, widget.width(), widget.height()), radius, radius)
    for text, outlined in parts:
        width = _part_width(metrics, text, outlined)
        rect = QRectF(x, (widget.height() - 24) / 2, width, 24)
        if outlined and not placeholder:
            painter.setBrush(Qt.BrushStyle.NoBrush)
            painter.setPen(QPen(stroke, 1))
            painter.drawRoundedRect(rect.adjusted(0.5, 0.5, -0.5, -0.5), 5.5, 5.5)
        painter.setPen(foreground)
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        x += width + 3
    if trailing_icon is not None:
        trailing_icon.paint(painter, QRectF(x, (widget.height() - 12) / 2, 12, 12).toRect())


def _part_width(metrics, text: str, outlined: bool) -> int:
    text_width = metrics.horizontalAdvance(text)
    return max(24, text_width + 10) if outlined else text_width


def _keycaps_width(widget: QWidget, parts: list[tuple[str, bool]]) -> int:
    return sum(_part_width(widget.fontMetrics(), text, outlined)
               for text, outlined in parts) + max(0, len(parts) - 1) * 3


def _combo_parts(text: str) -> list[tuple[str, bool]]:
    if not text:
        return []
    # The trailing plus can be the key itself (Ctrl++). On macOS Qt uses glyphs.
    if text.startswith(("⌃", "⌥", "⇧", "⌘")):
        index = 0
        while index < len(text) and text[index] in "⌃⌥⇧⌘":
            index += 1
        parts = [*text[:index], text[index:]]
    elif text.endswith("+"):
        parts = [piece for piece in text[:-1].split("+") if piece] + ["+"]
    else:
        parts = text.split("+")
    return [(piece, True) for piece in parts if piece]


class KeyReference(QLabel):
    def __init__(self, text: str):
        self._clock = theme.v2_icon("clock") if text.endswith(" ⌛") else None
        text = text.removesuffix(" ⌛")
        super().__init__(text)
        self.setFixedHeight(28)
        if self._clock is not None:
            self.setAccessibleName(f"{text} on the clock")

    def natural_width(self) -> int:
        return _keycaps_width(self, self.parts()) + (15 if self._clock is not None else 0) + 4

    def parts(self) -> list[tuple[str, bool]]:
        text = self.text()
        if text.endswith(" twice"):
            return [("2×", False), *_combo_parts(text.removesuffix(" twice"))]
        if text.startswith("Hold "):
            return [("Hold", False), *_combo_parts(text.removeprefix("Hold "))]
        modifier, separator, gesture = text.partition("+")
        if separator and modifier in ("Ctrl", "Alt", "Shift", "Cmd"):
            if gesture.startswith(("Drag", "Click")):
                return [(modifier, True), (gesture, False)]
        if text.startswith(("Drag", "Click")):
            return [(text, False)]
        return _combo_parts(text)

    def paintEvent(self, event) -> None:
        _draw_keycaps(self, QPainter(self), self.parts(), dimmed=True, trailing_icon=self._clock)


class KeyCap(QPushButton):
    """Click → empty & waiting; press a combo → assigned. Esc cancels, Backspace clears."""

    captured = Signal(str)   # portable text, "" = cleared

    def __init__(self, parent=None, *, v2=False, format_action=False):
        self.v2 = v2
        self.format_action = format_action
        self.capturing = False
        self.portable = ""
        super().__init__(parent)
        self.setProperty("keycap", True)
        self.setMinimumWidth(24 if v2 else 72)
        if v2:
            self.setProperty("v2Keycap", True)
            self.setFixedHeight(28)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.clicked.connect(self.start)

    def set_key(self, portable: str) -> None:
        self.portable = portable
        placeholder = self.v2 and self.format_action and not portable
        self.setProperty("formatPlaceholder", placeholder)
        self.setText("…" if placeholder else display_key(portable))
        if self.v2:
            self.setToolTip(display_key(portable) if portable else "Assign a shortcut")
        theme.set_flag(self, "empty", not portable)          # T104: "…" stays dim

    def natural_width(self) -> int:
        """Text + padding (8 px each side) + 2 px air each side, at least 64 px."""
        if self.v2:
            if self.property("formatPlaceholder"):
                return 28
            return max(28, _keycaps_width(self, _combo_parts(self.text())) + 4)
        return max(64, self.fontMetrics().horizontalAdvance(self.text()) + 16 + 4)

    def paintEvent(self, event) -> None:
        if not self.v2:
            super().paintEvent(event)
            return
        placeholder = bool(self.property("formatPlaceholder"))
        parts = [] if self.capturing else _combo_parts(self.text())
        _draw_keycaps(self, QPainter(self), parts,
                      dimmed=not self.portable and not placeholder and not self.property("error"),
                      field=self.capturing or placeholder or bool(self.property("error")))

    def start(self) -> None:
        self.capturing = True
        theme.set_flag(self, "error", False)
        theme.set_flag(self, "capturing", True)
        if not self.v2:
            self.setText("")
        self.setFocus()

    def stop(self) -> None:
        self.capturing = False
        theme.set_flag(self, "capturing", False)
        self.set_key(self.portable)

    def show_error(self, portable: str) -> None:
        self.capturing = False
        theme.set_flag(self, "capturing", False)
        theme.set_flag(self, "error", True)
        self.setText(display_key(portable))

    def clear_error(self) -> None:
        theme.set_flag(self, "error", False)
        self.set_key(self.portable)

    def event(self, event) -> bool:
        if self.capturing and event.type() in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress):
            if event.type() == QEvent.Type.KeyPress:
                self._key(event)
            event.accept()
            return True
        if event.type() == QEvent.Type.FocusOut and self.capturing:
            self.stop()
        return super().event(event)

    def _key(self, event: QKeyEvent) -> None:
        key = event.key()
        if key in (Qt.Key.Key_Control, Qt.Key.Key_Shift, Qt.Key.Key_Alt,
                   Qt.Key.Key_Meta, Qt.Key.Key_unknown):
            return
        if key == Qt.Key.Key_Escape and event.modifiers() == Qt.KeyboardModifier.NoModifier:
            self.stop()
            return
        if key in (Qt.Key.Key_Backspace, Qt.Key.Key_Delete):
            self.capturing = False
            theme.set_flag(self, "capturing", False)
            self.captured.emit("")
            return
        combo = portable_combo(event)          # B2-2b: "Щ" → "O" (physical key)
        self.capturing = False
        theme.set_flag(self, "capturing", False)
        self.captured.emit(combo)


class Twice(tuple):
    """B2-3: reference line "Reset Trim — T twice" that follows the action's current key
    (hidden while that key is empty). Reset = toggle off and on again (T31)."""

    def __new__(cls, title: str, action_id: str):
        return super().__new__(cls, (title, action_id))

    @staticmethod
    def text(key: str) -> str:
        return f"{key} twice"


class Hold(Twice):
    """JKL b3: reference line "Fast Forward — Hold L", follows the action's key like Twice."""

    @staticmethod
    def text(key: str) -> str:
        return f"Hold {key}"


# T49 (B2): the Hotkeys window in groups. A str = remappable action (config id),
# a tuple = reference line (title, keys) — gestures and fixed keys, not remappable;
# a Twice = reference line built from another action's key.
GROUPS = (
    ("Playback", ("play", "jkl_stop", "frame_next", "frame_prev", "sec_next", "sec_prev",
                  "sec5_next", "sec5_prev",
                  "jkl_forward", Hold("Fast Forward", "jkl_forward"),
                  "jkl_back", Hold("Fast Reverse", "jkl_back"),
                  "loop", "go_start", "go_end",
                  "mute", "volume_up", "volume_down")),
    ("Edit", ("trim", "trim_in", "trim_out", Twice("Reset Trim", "trim"),
              "crop", Twice("Reset Crop", "crop"),
              "undo", "redo",
              ("Frames / Timecode", "Ctrl+Click ⌛"),
              ("Frame-Exact Scrub", "Alt+Drag"),
              ("Scrub Frames", "Drag on Video"),                              # T100
              ("Move Crop / Trim", "Ctrl+Drag"),                              # T51
              ("Crop Proportions", "Shift+Drag"),                             # T52 / T70
              ("Crop from Centre", "Alt+Drag"))),                             # T52
    ("Export", ("fmt_mp4", "fmt_gif", "fmt_png", "fmt_copy",
                "scale_1", "scale_2", "scale_3", "scale_4")),
    ("View", ("fullscreen", (ESC_KEY[0], ESC_KEY[1]), "jump_playhead",
              ("Window Proportions", "Shift+Drag"))),                       # T44 / T106
)


class _PopoverScrollArea(QScrollArea):
    """The visible 3 px handle sits over the viewport so dividers span the panel."""

    def __init__(self):
        super().__init__()
        self.setObjectName("PopoverScroll")
        self.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        original = self.verticalScrollBar()
        self.indicator = QScrollBar(Qt.Orientation.Vertical, self)
        self.indicator.setObjectName("HotkeysScrollIndicator")
        self.indicator.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.indicator.valueChanged.connect(original.setValue)
        original.valueChanged.connect(self.indicator.setValue)
        original.rangeChanged.connect(self._sync)

    def _sync(self) -> None:
        original = self.verticalScrollBar()
        self.indicator.setRange(original.minimum(), original.maximum())
        self.indicator.setPageStep(original.pageStep())
        self.indicator.setValue(original.value())
        self.indicator.setGeometry(self.width() - 8, 5, 3, max(0, self.height() - 10))
        self.indicator.setVisible(original.maximum() > original.minimum())
        self.indicator.raise_()

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._sync()


class HotkeysPopover(Popover):
    """T29: width follows the content (16 px at the sides and between the columns),
    all key caps as wide as the widest one, at most MAX_ROWS rows — then it scrolls."""

    MAX_ROWS = 20            # visible height = 20 key rows (~ the RMB menu), then it scrolls
    ROW_SPACING = 6
    LINE_AIR = 16            # B2-2b: air above and below a group line

    def __init__(self, config: Config, parent=None):
        super().__init__("Hotkeys", parent)
        self.pos_name = "hotkeys"
        self.toggle_keys = (MENU_SHORTCUTS["hotkeys"][1],)           # 9a: Ctrl+/ closes too
        self.toggle_scan = win_frame.SCAN_SLASH if win_frame.ENABLED else None   # …on RU too
        self.config = config

        content = QWidget()
        self._grid = grid = QGridLayout(content)
        grid.setContentsMargins(0, 0, 0, 0)
        grid.setHorizontalSpacing(12 if self.v2 else theme.GAP2)
        row_spacing = 2 if self.v2 else self.ROW_SPACING
        grid.setVerticalSpacing(row_spacing)
        label_col = 1 if self.v2 else 0
        key_col = label_col + 1
        if self.v2:
            content.setObjectName("HotkeysContent")
            grid.setHorizontalSpacing(0)
            grid.setColumnMinimumWidth(0, 12)
            grid.setColumnMinimumWidth(3, 15)
            grid.setColumnStretch(label_col, 1)
            grid.setContentsMargins(0, 8, 0, 8)
            content.setFixedWidth(self.V2_WIDTH - 2)
        self.caps: dict[str, KeyCap] = {}
        self._refs: list[QLabel] = []
        self._twice: list[tuple[str, QLabel, QLabel, type]] = []   # (action id, title, keys, kind)
        self._headers: list[QLabel] = []
        titles = {a.id: a.title for a in HOTKEY_ACTIONS}
        row = 0
        for group, items in GROUPS:
            if row:                                          # B2-2b: thin line between
                gap = QWidget()                              # groups, like the RMB menu;
                lay = QVBoxLayout(gap)                       # 16 px air above and below
                if self.v2:
                    # The 24 px keycap has 2 px of air inside its 28 px row.
                    lay.setContentsMargins(0, 10, 0, 12)
                else:
                    pad = self.LINE_AIR - row_spacing
                    lay.setContentsMargins(0, pad, 0, pad)
                line = QFrame()
                line.setObjectName("PopoverDivider")
                line.setFixedHeight(1)
                lay.addWidget(line)
                grid.addWidget(gap, row, 0, 1, 4 if self.v2 else 2)
                row += 1
            header = dim_label(group)                        # T49: grey group header
            grid.addWidget(header, row, label_col, 1, 2)
            self._headers.append(header)
            row += 1
            for item in items:
                if isinstance(item, tuple):                  # reference: not a key
                    title, keys = item
                    if title == "Frames / Timecode" and parent is not None and parent.time_field.clickable_prefix:
                        keys = "Click ⌛"
                    label = QLabel(title)
                    grid.addWidget(label, row, label_col)
                    text = "" if isinstance(item, Twice) else keys
                    ref = KeyReference(text) if self.v2 else dim_label(text)
                    ref.setAlignment(Qt.AlignmentFlag.AlignCenter)   # centred like the caps
                    grid.addWidget(ref, row, key_col, Qt.AlignmentFlag.AlignRight)
                    self._refs.append(ref)
                    if isinstance(item, Twice):              # text set in refresh()
                        self._twice.append((keys, label, ref, type(item)))
                else:
                    title = titles[item]
                    if self.v2:
                        title = {"fmt_mp4": "Format MP4", "fmt_gif": "Format GIF",
                                 "fmt_png": "Format PNG"}.get(item, title)
                    grid.addWidget(self._action_label(title), row, label_col)
                    cap = KeyCap(v2=self.v2, format_action=item.startswith("fmt_"))
                    cap.captured.connect(lambda combo, a=item: self._assign(a, combo))
                    grid.addWidget(cap, row, key_col, Qt.AlignmentFlag.AlignRight)
                    self.caps[item] = cap
                row += 1

        self.scroll = _PopoverScrollArea() if self.v2 else QScrollArea()
        self.scroll.setObjectName("PopoverScroll")
        self.scroll.setFrameShape(QFrame.Shape.NoFrame)
        self.scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        if not self.v2:
            self.scroll.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAsNeeded)
        self.scroll.setWidgetResizable(True)
        self.scroll.setWidget(content)
        self._content = content
        self.body.addWidget(self.scroll)

        self.message = QLabel(" ")
        self.message.setStyleSheet(f"color: {theme.ERROR_FG};")
        if self.v2:
            self.message.setWordWrap(True)
            self.message.setContentsMargins(12, 0, 12, 0)
            self.message.hide()
        else:
            self.body.addSpacing(4)
        self.body.addWidget(self.message)

        footer = QHBoxLayout()
        footer.addStretch(1)
        reset = button("Reset")
        if self.v2:
            reset.setObjectName("PopoverFooterButton")
        reset.setToolTip("Restore default hotkeys")
        reset.clicked.connect(config.reset_hotkeys)
        footer.addWidget(reset)
        footer.addStretch(1)
        if self.v2:
            line = QFrame()
            line.setObjectName("PopoverDivider")
            line.setFixedHeight(1)
            bar = QWidget()
            bar.setFixedHeight(self.V2_BAR_HEIGHT)
            bar.setLayout(footer)
            footer.setContentsMargins(0, 0, 0, 0)
            self.body.setContentsMargins(0, 0, 0, 0)
            self.body.addWidget(line)
            self.body.addWidget(bar)
        else:
            self.body.addLayout(footer)

        self._resize_start: tuple[int, int, int] | None = None
        self._preferred_height = config.hotkeys_height() if self.v2 else None
        self._resize_edges: dict[QWidget, bool] = {}
        if self.v2:
            for from_top in (True, False):
                edge = QWidget(self)
                edge.setCursor(Qt.CursorShape.SizeVerCursor)
                edge.installEventFilter(self)
                self._resize_edges[edge] = from_top
        self._error_timer = QTimer(self)
        self._error_timer.setSingleShot(True)
        self._error_timer.timeout.connect(self._clear_error)
        self._error_cap: KeyCap | None = None

        config.hotkeys_changed.connect(self.refresh)
        self.refresh()

    def _action_label(self, title: str) -> QWidget:
        direction, separator, step = title.partition(" ")
        if not self.v2 or direction not in ("Forward", "Backward") or not separator:
            return QLabel(title)
        number, _, unit = step.partition(" ")
        if unit not in ("frame", "sec"):
            return QLabel(title)
        label = QWidget()
        label.setAccessibleName(title)
        row = QHBoxLayout(label)
        row.setContentsMargins(0, 0, 0, 0)
        row.setSpacing(0)
        name = QLabel(direction)
        name.setFixedWidth(name.fontMetrics().horizontalAdvance("Backward"))
        amount = QLabel(number)
        amount.setFixedWidth(amount.fontMetrics().horizontalAdvance("10"))
        amount.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        row.addWidget(name)
        row.addSpacing(8)
        row.addWidget(amount)
        row.addSpacing(3)
        row.addWidget(QLabel("f" if unit == "frame" else "s"))
        row.addStretch()
        return label

    def _set_viewport_height(self, height: int, available: int) -> None:
        chrome = self.V2_BAR_HEIGHT * 2 + 4
        if not self.message.isHidden():
            chrome += self.message.heightForWidth(self.width() - 2)
        maximum = max(1, min(self._content.sizeHint().height(), available - chrome))
        viewport = max(min(150, maximum), min(height, maximum))
        self.scroll.setFixedHeight(viewport)
        self.setFixedHeight(viewport + chrome)

    def popup_over(self, widget: QWidget) -> None:
        if self.v2:
            self._set_viewport_height(self._preferred_height or self._default_viewport_height(),
                                      self._popup_screen(widget).availableGeometry().height())
        super().popup_over(widget)

    def _default_viewport_height(self) -> int:
        return self.MAX_ROWS * (28 + self._grid.verticalSpacing()) + 45

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        for edge, from_top in getattr(self, "_resize_edges", {}).items():
            edge.setGeometry(6, 0 if from_top else self.height() - 5, self.width() - 12, 5)
            edge.raise_()

    def hideEvent(self, event) -> None:
        self._resize_start = None
        super().hideEvent(event)

    def eventFilter(self, obj, event) -> bool:
        edges = getattr(self, "_resize_edges", {})
        if obj in edges:
            from_top = edges[obj]
            kind = event.type()
            if kind == QEvent.Type.MouseButtonPress and event.button() == Qt.MouseButton.LeftButton:
                anchor = self.y() + self.height() if from_top else self.y()
                self._resize_start = (event.globalPosition().toPoint().y(), self.scroll.height(), anchor)
                return True
            if self._resize_start is not None and kind == QEvent.Type.MouseMove:
                y, height, anchor = self._resize_start
                delta = event.globalPosition().toPoint().y() - y
                bounds = self.screen().availableGeometry()
                if from_top:
                    self._set_viewport_height(height - delta, anchor - bounds.top())
                    self.move(self.x(), anchor - self.height())
                else:
                    self._set_viewport_height(height + delta, bounds.bottom() + 1 - anchor)
                return True
            if (self._resize_start is not None and kind == QEvent.Type.MouseButtonRelease
                    and event.button() == Qt.MouseButton.LeftButton):
                self._resize_start = None
                self._preferred_height = self.scroll.height()
                self.config.set_hotkeys_height(self._preferred_height)
                self._remember()
                return True
        return super().eventFilter(obj, event)

    def _fit(self) -> None:
        """Caps share the widest width; at most MAX_ROWS key rows of height, then scroll.
        T68: reference lines are as tall as a key row — same air as the other rows."""
        if self.v2:
            for cap in self.caps.values():
                cap.setFixedWidth(min(118, cap.natural_width()))
            for ref in self._refs:
                ref.setFixedWidth(min(118, ref.natural_width()))
            self._content.adjustSize()
            if self.isVisible():
                self.adjustSize()
            else:
                self.scroll.setFixedHeight(min(self._content.sizeHint().height(),
                                               self._preferred_height or self._default_viewport_height()))
                self.adjustSize()
            return
        widest = max([cap.natural_width() for cap in self.caps.values()]
                     + [ref.fontMetrics().horizontalAdvance(ref.text()) + 20
                        for ref in self._refs if not ref.isHidden()])
        row_h = max(cap.sizeHint().height() for cap in self.caps.values())
        for cap in self.caps.values():
            cap.setFixedWidth(widest)
        for ref in self._refs:
            ref.setFixedSize(widest, row_h)
        visible = self.MAX_ROWS * row_h + (self.MAX_ROWS - 1) * self._grid.verticalSpacing()
        self._grid.setContentsMargins(0, 0, 0, 0)
        self._content.adjustSize()
        scrolls = self._content.sizeHint().height() > visible
        # keys ↔ scrollbar: the same 16 px as between the columns
        self._grid.setContentsMargins(0, 0, theme.GAP2 if scrolls else 0, 0)
        self._content.adjustSize()
        hint = self._content.sizeHint()
        bar = self.scroll.verticalScrollBar().sizeHint().width() if scrolls else 0
        self.scroll.setFixedSize(hint.width() + bar, min(hint.height(), visible))
        self.adjustSize()

    def refresh(self) -> None:
        for action_id, cap in self.caps.items():
            cap.set_key(self.config.hotkey(action_id))
        for action_id, label, ref, kind in self._twice:      # B2-3: follows remapping
            key = self.config.hotkey(action_id)
            ref.setText(kind.text(display_key(key)) if key else "")
            label.setHidden(not key)
            ref.setHidden(not key)
        self._fit()

    def _assign(self, action_id: str, combo: str) -> None:
        owner = self.config.owner_of(combo, exclude=action_id)
        cap = self.caps[action_id]
        if owner:
            self._clear_error()
            cap.show_error(combo)
            self.message.setText(f"{display_key(combo)} is already used by {owner}")
            self.message.show()
            if self.v2:
                self._set_viewport_height(self._preferred_height or self._default_viewport_height(),
                                          self.screen().availableGeometry().bottom() + 1 - self.y())
            else:
                self.adjustSize()
            self._error_cap = cap
            self._error_timer.start(1800)
            return
        self.config.set_hotkey(action_id, combo)

    def _clear_error(self) -> None:
        if self._error_cap is not None:
            self._error_cap.clear_error()
            self._error_cap = None
        self.message.setText(" ")
        if self.v2:
            self.message.hide()
            self._set_viewport_height(self._preferred_height or self._default_viewport_height(),
                                      self.screen().availableGeometry().bottom() + 1 - self.y())
