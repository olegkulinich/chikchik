from __future__ import annotations

import html
import math
import os
import re
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (QEasingCurve, QEvent, QLocale, QMimeData, QObject, QPoint, QPointF, QProcess,
                            QPropertyAnimation, QRect, QRectF, QSize, Qt, QTimer, QUrl, QVariantAnimation)
from PySide6.QtGui import (
    QAction,
    QCloseEvent,
    QColor,
    QCursor,
    QDesktopServices,
    QFont,
    QFontDatabase,
    QFontMetrics,
    QImage,
    QIntValidator,
    QKeySequence,
    QPainter,
    QPainterPath,
    QPen,
    QRegion,
    QShortcut,
    QWheelEvent,
)
from PySide6.QtWidgets import (
    QApplication,
    QFileDialog,
    QGraphicsOpacityEffect,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QMainWindow,
    QMenu,
    QMessageBox,
    QPushButton,
    QSizePolicy,
    QSpacerItem,
    QStyle,
    QStyleOptionButton,
    QStackedLayout,
    QVBoxLayout,
    QWidget,
    QWidgetAction,
)

from . import early_probe
from . import perf_log
from . import mac_fs_trace as fs_trace
from . import startup_log
from .version import APP_NAME
from . import theme
from . import timecode
from . import updates
from . import win_frame

if sys.platform == "darwin":
    from .mac_relative_drag import relative_drag

from .backend import (
    find_sequence,
    format_ranges,
    is_image,
    mpv_list,
    probe_sequence,
    sequence_range,
    with_fps,
    PRECISE_CONTAINERS,
    PRORES_PROFILES,
    SCALES,
    AudioTrack,
    CropRect,
    ExportJob,
    ExportWorker,
    MediaInfo,
    Probe,
    SubtitleTrack,
    build_ffmpeg_command,
    build_frame_command,
    build_gif_commands,
    build_png_command,
    commit_output,
    format_fps,
    clamp_crop,
    normalize_crop,
    palette_path,
    png_pattern,
    decoder_options,
    intra_threads_option,
    SEQUENCE_FPS,
    probe_media,
    same_path,
    scaled_size,
    temporary_output,
    unique_path,
    validate_video,
)
from .config import (ESC_KEY, FORMAT_HOTKEYS, MENU_ALIASES, MENU_SHORTCUTS, SCALE_HOTKEYS, SCALE_PRESETS, Config,
                    display_key)
from .updates import UpdateChecker
from .video_backend import MAC_DIRECT_HEVC, MAC_DIRECT_PRORES, USE_D3D11, USE_IOSURFACE
if USE_IOSURFACE:
    from .mac_playback import MacVideoView as VideoView
else:
    from .video_view import VideoView

from .widgets import (
    FieldGroup,
    _FieldEdit,
    Field,
    FitField,
    PlayButton,
    ProgressButton,
    Timeline,
    Toast,
    button,
    dim_label,
    key_tip,
    mac_physical_key,
)

if TYPE_CHECKING:
    from .popovers import HotkeysPopover, SettingsPopover

VIDEO_FILTER = ("Video or frame (*.mp4 *.mkv *.mov *.m4v *.avi *.webm *.mts *.ts *.png *.jpg *.jpeg)"
                ";;All files (*)")

# Cocoa virtual key codes for the physical ANSI O, I and M keys.
_MAC_LAYOUT_KEYS = {Qt.Key.Key_O: 0x1F, Qt.Key.Key_I: 0x22, Qt.Key.Key_M: 0x2E}


def format_scale(value: float) -> str:
    return f"{round(value, 2):g}×"


FORMATS = ("mp4", "gif", "png", "copy")   # T25: same order everywhere; copy = Original
# 1b: exact seeks while dragging once a pixel of the timeline covers this many frames or
# fewer (was "≤ 60 s visible": too late in a wide window, too early in a narrow one).
# Intra-only sources (sequences, ProRes…) always seek exactly.
EXACT_SCRUB_FRAMES_PER_PX = 4.0


def _short_track(track) -> str:
    """T40a: the current track in a few characters — "1 · rus", "None"."""
    if track is None:
        return "None"
    lang = track.language if track.language and track.language != "und" else track.codec
    return f"{track.number} · {lang}"


class MenuRow(QWidget):
    """Menu item with a dim shortcut on the right (QMenu can't color it)."""

    def __init__(self, menu: QMenu, text: str, hint: str = "", enabled: bool = True,
                 checked: bool = False, callback=None, check_column: bool = False,
                 cells: list[tuple[str, int, str, int]] | None = None,
                 sub: str = "", submenu: bool = False, root: QMenu | None = None,
                 remove_callback=None, recent_columns: tuple[int, int] | None = None,
                 folder_callback=None):
        """`cells` replaces the right side: (text, fixed width, color or "", gap before).
        `sub` — dim text right after the label (Open Recent: the folder).
        `submenu` — the row opens a submenu (▸, a click doesn't close the menu).
        `root` — for rows inside a submenu: the top menu, closed too on click."""
        super().__init__(menu)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMouseTracking(True)
        self.menu, self.callback, self.enabled = menu, callback, enabled
        self.submenu, self.root = submenu, root
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 5, 16, 5)
        layout.setSpacing(24)
        label = QLabel(text)
        self.choice_label = label
        compact = bool(menu.property("compactMenu"))
        if compact:
            self.setMinimumHeight(24)
            layout.setContentsMargins(11, 0, 11, 0)
            layout.setSpacing(12)
        left_check = bool(menu.property("exportChoices"))
        if left_check:
            layout.setContentsMargins(8, 5, 12, 5)
            layout.setSpacing(6)
            mark = dim_label("✓" if checked else "")
            mark.setFixedWidth(12)
            self.choice_mark = mark
            layout.addWidget(mark)
        if not enabled:
            if compact:
                label.setStyleSheet("color: #7F7F7F;")
            else:
                label.setProperty("dim", True)
        if recent_columns:
            layout.setContentsMargins(6, 5, 14, 5)
            layout.setSpacing(8)
            shortcut = self._recent_shortcut = dim_label(hint)
            shortcut.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._recent_remove = self._remove_button(text, remove_callback)
            self._recent_remove.setFixedWidth(16)
            policy = self._recent_remove.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            self._recent_remove.setSizePolicy(policy)
            self._recent_remove.hide()
            layout.addWidget(self._recent_remove)
            layout.addWidget(label)
            name_width, folder_width = recent_columns
            label.setFixedWidth(name_width)
            folder = dim_label(sub)
            folder.setFixedWidth(folder_width)
            layout.addWidget(folder)
            trailing = QWidget(self)
            shortcut.setFixedWidth(92)
            self._recent_trailing = QStackedLayout(trailing)
            layout.addWidget(trailing)
            self._recent_trailing.addWidget(shortcut)
            show_folder = button()
            show_folder.setObjectName("RecentFolder")
            show_folder.setAccessibleName("Show in Folder")
            action_layout = QHBoxLayout(show_folder)
            action_layout.setContentsMargins(0, 0, 0, 0)
            action_layout.setSpacing(6)
            action_layout.addStretch()
            action_label = QLabel("Show in Folder", show_folder)
            action_label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            action_layout.addWidget(action_label)
            action_layout.addWidget(_IconGlyph(show_folder, "folder", QSize(15, 16)))
            show_folder.setMinimumWidth(action_layout.minimumSize().width())
            show_folder.clicked.connect(folder_callback)
            self._recent_trailing.addWidget(show_folder)
            return
        if sub:                                  # 8 px after the name, not the 24 px column gap
            left = QHBoxLayout()
            left.setSpacing(8)
            left.addWidget(label)
            left.addWidget(dim_label(sub))
            layout.addLayout(left)
        else:
            layout.addWidget(label)
        layout.addStretch(1)
        if submenu:
            right = QHBoxLayout()
            right.setSpacing(8)
            if hint:
                right.addWidget(dim_label(hint))     # the current choice (T40a)
            arrow = QLabel("▸")
            if not enabled:
                arrow.setProperty("dim", True)
            right.addWidget(arrow)
            layout.addLayout(right)
            return
        if cells is not None:
            right = QHBoxLayout()
            right.setSpacing(0)
            for index, (cell_text, width, color, gap) in enumerate(cells):
                right.addSpacing(gap)
                cell = QLabel(cell_text)
                cell.setFixedWidth(width)
                if left_check and index == 0:
                    cell.setContentsMargins(2, 0, 0, 0)
                cell.setAlignment((Qt.AlignmentFlag.AlignLeft if left_check else Qt.AlignmentFlag.AlignRight)
                                  | Qt.AlignmentFlag.AlignVCenter)
                if color:
                    cell.setStyleSheet(f"color: {color};")
                right.addWidget(cell)
            layout.addLayout(right)
            return
        right = QHBoxLayout()
        right.setSpacing(8)              # hint and ✓ sit closer than text and hint
        if remove_callback is not None:
            self._recent_shortcut = dim_label(hint)
            # Showing an unparented label creates a native window and dismisses the menu.
            if not hint:
                self._recent_shortcut.hide()
            right.addWidget(self._recent_shortcut)
        elif hint and (check_column or not checked):
            right.addWidget(dim_label(hint))
        if (checked or check_column) and not left_check:
            check = QLabel("✓" if checked else "")
            if check_column:
                check.setFixedWidth(10)
            right.addWidget(check)
        if remove_callback is not None:
            right.addWidget(self._remove_button(text, remove_callback))
        layout.addLayout(right)

    @staticmethod
    def _remove_button(text: str, callback) -> QPushButton:
        remove = button("×", tooltip="Remove from Open Recent")
        remove.setObjectName("RecentRemove")
        remove.setAccessibleName(f"Remove {text} from Open Recent")
        remove.setFixedSize(20, 20)
        remove.clicked.connect(callback)
        return remove

    def set_recent_shortcut(self, text: str) -> None:
        self._recent_shortcut.setText(text)
        if not hasattr(self, "_recent_trailing"):
            self._recent_shortcut.setVisible(bool(text))

    def set_hot(self, hot: bool) -> None:
        if hasattr(self, "_recent_remove"):
            self._recent_remove.setVisible(hot)
            self._recent_trailing.setCurrentIndex(int(hot))
        self.update()

    # Highlight = the menu's "hot" row, set by a cursor poll (_MenuHover): Qt's hover,
    # leave and activeAction go stale once submenus open and grab the mouse (#12).
    def paintEvent(self, event):
        if self.enabled and getattr(self.menu, "_hot_row", None) is self:
            from PySide6.QtGui import QColor, QPainter
            p = QPainter(self)
            p.fillRect(self.rect(), QColor(theme.BUTTON_HOVER))
            p.end()

    def mouseReleaseEvent(self, event):
        if self.submenu:
            return                               # Qt opens the submenu on hover
        if self.enabled and event.button() == Qt.MouseButton.LeftButton:
            if self.menu.property("exportChoices"):
                self.menu.setProperty("pickedChoice", True)
            self.menu.close()
            if self.root is not None:
                self.root.close()
            if self.callback:
                QTimer.singleShot(0, self.callback)


class _DropDownMenu(QMenu):
    def __init__(self, parent, trigger):
        super().__init__(parent)
        self._trigger = trigger
        self.export_target: QPushButton | None = None
        self._export_pressed = False

    def _over_export(self, point: QPoint) -> bool:
        target = self.export_target
        return (target is not None and target.isVisible() and target.isEnabled()
                and target.rect().contains(target.mapFromGlobal(point)))

    def mousePressEvent(self, event) -> None:
        global_pos = event.globalPosition().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._over_export(global_pos):
            self._export_pressed = True
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
            event.accept()
            return
        point = self._trigger.mapFromGlobal(global_pos)
        if (event.button() == Qt.MouseButton.LeftButton
                and self._trigger.rect().contains(point)):
            # Qt would otherwise send the dismissing click back to the button.
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
            event.accept()
            self.close()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._export_pressed and event.button() == Qt.MouseButton.LeftButton:
            self._export_pressed = False
            activate = self._over_export(event.globalPosition().toPoint())
            target = self.export_target
            event.accept()
            self.close()  # Apply pending W before invoking Export.
            if activate and target is not None:
                QTimer.singleShot(0, target, target.click)
            return
        super().mouseReleaseEvent(event)


class _MenuHover:
    """Exactly one lit row per menu: the enabled row under the cursor; with the cursor
    elsewhere — the row whose submenu is open; otherwise none. Polled while shown."""

    def __init__(self, menu: QMenu):
        self.menu = menu
        self.timer = QTimer(menu)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.tick)
        menu.aboutToShow.connect(self._start)
        menu.aboutToHide.connect(self._stop)
        menu._hot_row = None

    def _start(self):
        self.timer.start()

    def _stop(self):
        self.timer.stop()
        self._set(None)

    def tick(self):
        pos = QCursor.pos()
        hot = None
        open_owner = None
        for row in self.menu.findChildren(MenuRow):
            if row.menu is not self.menu or not row.isVisible():
                continue
            if row.enabled and row.rect().contains(row.mapFromGlobal(pos)):
                hot = row
            sub = getattr(row, "sub_menu", None)
            if sub is not None and sub.isVisible():
                open_owner = row
        self._set(hot or open_owner)

    def _set(self, row):
        old = getattr(self.menu, "_hot_row", None)
        if old is row:
            return
        self.menu._hot_row = row
        if old is not None:
            old.set_hot(False)
        if row is not None:
            row.set_hot(True)


class _Reveal:
    """A bar shown on hover (22a): appears at once, fades out in 100 ms when the cursor
    leaves; `HYSTERESIS` px of slack on the video side once shown."""

    HYSTERESIS = 24

    def __init__(self, owner: QWidget, widget: QWidget, name: str, side: str, shown: bool):
        self.owner, self.widget, self.name, self.side = owner, widget, name, side
        self.shown = shown
        self.active = False
        self._fade: QVariantAnimation | None = None
        self._native_fade = False

    def zone(self) -> QRect:
        rect = self.widget.geometry()
        if self.shown:
            rect = rect.adjusted(0, -self.HYSTERESIS, 0, 0) if self.side == "bottom" \
                else rect.adjusted(0, 0, 0, self.HYSTERESIS)
        return rect

    def set_shown(self, shown: bool, animate: bool) -> None:
        self.shown = shown
        self._stop()
        if shown:
            self.widget.show()                           # appears without animation
            return
        if not animate:
            self.widget.hide()
            return
        if USE_IOSURFACE:
            # Fade the native view over the separately composited video surface.
            from .mac_fullscreen import set_panel_opacity
            self._native_fade = True
            fade = QVariantAnimation(self.owner)
            widget = self.widget
            fade.valueChanged.connect(lambda value: set_panel_opacity(widget, value))
        else:
            effect = QGraphicsOpacityEffect(self.widget)
            self.widget.setGraphicsEffect(effect)
            fade = QPropertyAnimation(effect, b"opacity", self.owner)
        fade.setDuration(100)
        fade.setStartValue(1.0)
        fade.setEndValue(0.0)
        fade.setEasingCurve(QEasingCurve.Type.OutQuad)
        fade.finished.connect(self._done)
        self._fade = fade
        fade.start()

    def _done(self) -> None:
        if not self.shown:
            self.widget.hide()
        self._stop()

    def _stop(self) -> None:
        if self._fade is None:
            return
        fade, self._fade = self._fade, None
        fade.stop()
        fade.deleteLater()
        if self._native_fade:
            from .mac_fullscreen import set_panel_opacity
            set_panel_opacity(self.widget, 1.0)
            self._native_fade = False
        else:
            self.widget.setGraphicsEffect(None)

    @property
    def fading(self) -> bool:
        return self._fade is not None


def _caption_button(name, glyph, fallback, action, glyph_font):
    button = QPushButton(glyph if glyph_font else fallback)
    button.setObjectName(name)
    button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    if glyph_font:
        font = QFont(glyph_font)
        font.setPixelSize(10)
        button.setFont(font)
    button.clicked.connect(action)
    return button


def _caption_font() -> str:
    families = QFontDatabase.families()
    return next((family for family in ("Segoe Fluent Icons", "Segoe MDL2 Assets")
                 if family in families), "")


class _TitleStrip(QWidget):
    """Title bar shown on hover in fullscreen and in windowed Hide UI."""

    HEIGHT = 32
    BUTTON_W = 46

    def __init__(self, window: MainWindow, parent: QWidget):
        super().__init__(parent)
        self.window_ = window
        self.setObjectName("TitleStrip")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(82 if sys.platform == "darwin" else 12, 0, 0, 0)
        layout.setSpacing(8)
        icon = QLabel()
        icon.setPixmap(theme.app_icon().pixmap(16, 16))
        layout.addWidget(icon)
        self.title = dim_label(window.windowTitle())
        self.title.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        layout.addWidget(self.title, 1)
        window.windowTitleChanged.connect(self.title.setText)
        self._glyph_font = _caption_font()
        self.buttons = []
        for name, glyph, fallback, slot in (
                ("TitleButton", "\uE921", "—", window.showMinimized),
                ("TitleButton", "\uE922", "□", self._toggle_maximized),
                ("TitleClose", "\uE8BB", "✕", window.close)):
            b = _caption_button(name, glyph, fallback, slot, self._glyph_font)
            b.setFixedSize(self.BUTTON_W, self.HEIGHT)
            layout.addWidget(b)
            self.buttons.append(b)
            if sys.platform == "darwin":
                b.hide()
        self.hide()

    def _toggle_maximized(self) -> None:
        w = self.window_
        if w.isFullScreen():
            w.toggle_fullscreen()
        elif w.isMaximized():
            w.showNormal()
        else:
            w.showMaximized()

    def sync(self) -> None:
        """Use the restore glyph when the middle button leaves fullscreen."""
        fullscreen = self.window_.isFullScreen()
        restore = fullscreen or self.window_.isMaximized()
        self.buttons[1].setToolTip("Exit Fullscreen" if fullscreen else "")
        if self._glyph_font:
            self.buttons[1].setText("\uE923" if restore else "\uE922")
        else:
            self.buttons[1].setText("❐" if restore else "□")

    def over_button(self, local: QPoint) -> bool:
        return any(not b.isHidden() and b.geometry().contains(local) for b in self.buttons)

    # Elsewhere than Windows the strip isn't a native caption — move/maximize by hand.
    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and not self.window_.isFullScreen() \
                and self.window_.windowHandle():
            self.window_.windowHandle().startSystemMove()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximized()


def _dropdown_chevron(control: QPushButton) -> None:
    control.setIcon(theme.v2_icon("chevron"))
    control.setIconSize(QSize(7, 8))
    control.setLayoutDirection(Qt.LayoutDirection.RightToLeft)


class _ClearButton(QPushButton):
    def __init__(self, label: str):
        super().__init__()
        self.setToolTip(label)
        self.setAccessibleName(label)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setObjectName("V2Clear")
        self.setIcon(theme.v2_icon("clear"))
        self._highlighted = False
        self.setIconSize(QSize(12, 12))
        self.setFixedWidth(20)

    def sync_hover_icon(self, hovered: bool) -> None:
        if self._highlighted != hovered:
            self._highlighted = hovered
            self.setIcon(theme.v2_icon("clear-hover" if hovered else "clear"))

    def enterEvent(self, event) -> None:
        self.sync_hover_icon(True)
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        self.sync_hover_icon(False)
        super().leaveEvent(event)


class _V2ToolTip(QWidget):
    def __init__(self, parent: QWidget):
        super().__init__(parent, Qt.WindowType.ToolTip | Qt.WindowType.FramelessWindowHint
                         | Qt.WindowType.NoDropShadowWindowHint)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setAttribute(Qt.WidgetAttribute.WA_ShowWithoutActivating)
        self.label = QLabel(self)
        layout = QVBoxLayout(self)
        layout.setContentsMargins(7, 4, 7, 4)
        layout.addWidget(self.label)
        self.anchor = None
        self.radius = 12
        self.timer = QTimer(self)
        self.timer.setSingleShot(True)
        self.timer.timeout.connect(self.dismiss)

    def show_for(self, anchor: QWidget, pos: QPoint) -> None:
        self.anchor = anchor
        self.label.setText(anchor.toolTip())
        metrics = self.label.fontMetrics()
        # QLabel measures plain text and the key hint's HTML table alike.
        one_line = self.label.sizeHint().height() < metrics.height() + metrics.lineSpacing() / 2
        self.radius = 12 if one_line else 6
        self.adjustSize()
        screen = QApplication.screenAt(pos)
        if screen:
            bounds = screen.availableGeometry()
            x = max(bounds.left(), min(pos.x() + 10, bounds.right() - self.width() + 1))
            y = pos.y() + 16
            if y + self.height() > bounds.bottom() + 1:
                y = pos.y() - self.height() - 8
            self.move(x, max(bounds.top(), y))
        self.show()
        self.timer.start(4500)

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            theme.draw_bubble(painter, self.rect(), radius=self.radius)

    def dismiss(self) -> None:
        self.timer.stop()
        self.anchor = None
        self.hide()


class _CaptionLight(QPushButton):
    def __init__(self, label: str, glyph: str, color: str, ink: str, action):
        super().__init__()
        self.setObjectName("CaptionLight")
        self.setFixedSize(14, 14)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setAccessibleName(label)
        self.setToolTip(label)
        self.clicked.connect(action)
        self.glyph = glyph
        self.color = QColor(color)
        self.ink = QColor(ink)

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.Antialiasing)
            active = self.window()._controls_window_active() and self.isEnabled()
            color = self.color if active else QColor("#8B8B8B")
            if self.isDown():
                color = color.darker(120)
            painter.setPen(QPen(QColor(0, 0, 0, 45), 0.75))
            painter.setBrush(color)
            painter.drawEllipse(QRectF(1.375, 1.375, 11.25, 11.25))
            if active and self.parentWidget().glyphs_visible:
                self._paint_glyph(painter)

    def _paint_glyph(self, painter: QPainter) -> None:
        painter.translate(7, 7)
        pen = QPen(self.ink, 1.2)
        pen.setCapStyle(Qt.PenCapStyle.RoundCap)
        painter.setPen(pen)
        if self.glyph == "close":
            painter.drawLine(QPointF(-2.2, -2.2), QPointF(2.2, 2.2))
            painter.drawLine(QPointF(-2.2, 2.2), QPointF(2.2, -2.2))
        elif self.glyph == "minimize":
            painter.drawLine(QPointF(-2.7, 0), QPointF(2.7, 0))
        else:
            painter.setPen(Qt.PenStyle.NoPen)
            painter.setBrush(self.ink)
            path = QPainterPath()
            if self.glyph == "enter":
                points = ((-1.4, -3.2), (3.2, -3.2), (3.2, 1.4))
            else:
                points = ((-3.5, -1.5), (-1.5, -3.5), (-0.5, -0.5))
            for sign in (1, -1):
                path.moveTo(points[0][0] * sign, points[0][1] * sign)
                for x, y in points[1:]:
                    path.lineTo(x * sign, y * sign)
                path.closeSubpath()
            painter.drawPath(path)


class _CaptionLights(QWidget):
    glyphs_visible = False

    def refresh(self) -> None:
        for light in self.findChildren(_CaptionLight):
            light.update()

    def sync_hover(self) -> None:
        if not self.isVisible():
            return
        hovered = (self.window()._controls_window_active()
                   and QApplication.activePopupWidget() is None
                   and self.rect().contains(self.mapFromGlobal(QCursor.pos())))
        if self.glyphs_visible != hovered:
            self.glyphs_visible = hovered
            self.refresh()
        for light in self.findChildren(_CaptionLight):
            if light.isDown():
                observer = self.window()._mac_fullscreen_observer
                pressed = (observer.mouse_buttons_down() & 1 if observer is not None
                           else QApplication.mouseButtons() & Qt.MouseButton.LeftButton)
                if not pressed:
                    light.setDown(False)

    def hideEvent(self, event) -> None:
        self.glyphs_visible = False
        for light in self.findChildren(_CaptionLight):
            light.setDown(False)
        super().hideEvent(event)


class _IconGlyph(QWidget):
    def __init__(self, parent, name: str, size: QSize):
        super().__init__(parent)
        self.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.setFixedSize(size)
        self._icon = theme.v2_icon(name)

    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            self._icon.paint(painter, self.rect())


class _WindowCaptionButton(QPushButton):
    def __init__(self, parent, hit, name, label, action):
        super().__init__(parent)
        self.hit = hit
        self.setObjectName(name)
        self.setAccessibleName(label)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.clicked.connect(action)

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        hovered = self.underMouse() or self.property("hovered")
        window = self.window()
        restore = window.isFullScreen() or window.isMaximized()
        glyph = {
            win_frame.HTMINBUTTON: "minimize",
            win_frame.HTMAXBUTTON: "restore" if restore else "maximize",
            win_frame.HTCLOSE: "close",
        }[self.hit]
        size = theme.CAPTION_GLYPH_SIZE
        target = QRect((self.width() - size) // 2, (self.height() - size) // 2, size, size)
        with QPainter(self) as painter:
            painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
            painter.drawImage(target, theme.caption_glyph(glyph, hovered))


class _WindowTitle(QWidget):
    """V2 top toolbar, with room for the system caption buttons."""

    CONTENT_HEIGHT = 32
    HEIGHT = CONTENT_HEIGHT + 1  # 32 px controls + 1 px bottom divider above the video

    def __init__(self, window: MainWindow, trim: QPushButton, crop: QPushButton):
        super().__init__(window._central)
        self.setFixedHeight(self.HEIGHT)
        self.setObjectName("WindowTitle")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._caption_lights = None
        self._caption_alignment = None
        if sys.platform == "darwin":
            self._caption_alignment = QTimer(self)
            self._caption_alignment.setSingleShot(True)
            self._caption_alignment.setInterval(50)
            self._caption_alignment.timeout.connect(self._align_native_caption)
            self._caption_lights = _CaptionLights(self)
            lights = QHBoxLayout(self._caption_lights)
            lights.setContentsMargins(0, 0, 0, 0)
            lights.setSpacing(6)
            for label, glyph, color, ink, action in (
                ("Close ChikChik", "close", "#FF5F57", "#7C211B", window.close),
                ("Minimize", "minimize", "#FEBC2E", "#80520C", window._minimize_from_title),
            ):
                lights.addWidget(_CaptionLight(label, glyph, color, ink, action))
            self._fullscreen_light = _CaptionLight(
                "Enter Fullscreen", "enter", "#28C840", "#126020", window.toggle_fullscreen)
            lights.addWidget(self._fullscreen_light)
            self._caption_lights.hide()
        self._tools = QWidget(self)
        tools = QHBoxLayout(self._tools)
        tools.setContentsMargins(0, 0, 0, 0)
        tools.setSpacing(theme.HGAP)
        tools.addWidget(trim)
        tools.addWidget(crop)
        self.trigger = button()
        self.trigger.setParent(self)
        self.caption = QLabel(self.trigger)
        self.caption.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        self.caption.setTextFormat(Qt.TextFormat.RichText)
        self.caption.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        self.caption.setContentsMargins(0, 2, 0, 0)
        self.chevron = _IconGlyph(self.trigger, "chevron", QSize(7, 8))
        labels = QHBoxLayout(self.trigger)
        labels.setContentsMargins(8, 0, 8, 0)
        labels.setSpacing(6)
        labels.addWidget(self.caption, 0, Qt.AlignmentFlag.AlignVCenter)
        labels.addWidget(self.chevron)
        self.trigger.setObjectName("WindowRecents")
        self.trigger.setAttribute(Qt.WidgetAttribute.WA_MacShowFocusRect, False)
        self.trigger.clicked.connect(window._show_window_recents)
        self._label = ""
        self._caption_buttons = {}
        if window._windows_caption:
            # Qt paints the glyphs over the client backing store. The HWND
            # still handles their non-client hit tests and system actions.
            for hit, name, label, action in (
                    (win_frame.HTMINBUTTON, "TitleButton", "Minimize", window.showMinimized),
                    (win_frame.HTMAXBUTTON, "TitleButton", "Maximize", self._toggle_maximized),
                    (win_frame.HTCLOSE, "TitleClose", "Close", window.close)):
                self._caption_buttons[hit] = _WindowCaptionButton(self, hit, name, label, action)

    def _toggle_maximized(self) -> None:
        window = self.window()
        if window._fullscreen:
            window.toggle_fullscreen()
        elif window.isMaximized():
            window.showNormal()
        else:
            window.showMaximized()

    def caption_hit_at(self, pos: QPoint) -> int:
        return next((hit for hit, button in self._caption_buttons.items()
                     if button.geometry().contains(pos)), 0)

    def _place_caption_buttons(self) -> int:
        window = self.window()
        right = self.width()
        left = max(0, right - win_frame.caption_button_width(window))
        for i, control in enumerate(self._caption_buttons.values()):
            start = left + round(i * (right - left) / 3)
            end = left + round((i + 1) * (right - left) / 3)
            control.setGeometry(start, 0, end - start, self.CONTENT_HEIGHT)
        fullscreen = window.isFullScreen()
        button = self._caption_buttons[win_frame.HTMAXBUTTON]
        label = "Exit Fullscreen" if fullscreen else "Restore" if window.isMaximized() else "Maximize"
        button.setAccessibleName(label)
        button.setToolTip(label if fullscreen else "")
        button.update()
        return self.width() - left

    def set_title(self, label: str, has_recents: bool, idle: bool, *, empty: bool) -> None:
        self._label = label
        self.chevron.setVisible(has_recents or empty)
        self.trigger.setAccessibleName(label)
        self.trigger.setToolTip(label)
        self.trigger.setEnabled(has_recents and idle)
        self.trigger.setVisible(bool(label))
        self._place_controls()

    def _place_controls(self) -> None:
        window = self.window()
        has_caption = self._caption_lights is not None
        overlay_caption = has_caption and window._mac_v2_overlay_title()
        left = 82 if has_caption else theme.HGAP
        center_y = self.CONTENT_HEIGHT // 2
        if has_caption:
            self._caption_lights.setVisible(overlay_caption)
            if overlay_caption:
                label = "Exit Fullscreen" if window._fullscreen else "Enter Fullscreen"
                if self._fullscreen_light.accessibleName() != label:
                    self._fullscreen_light.setAccessibleName(label)
                    self._fullscreen_light.setToolTip(label)
                    self._fullscreen_light.glyph = "exit" if window._fullscreen else "enter"
                    self._fullscreen_light.update()
                self._caption_lights.adjustSize()
                self._caption_lights.move(8, center_y - self._caption_lights.height() // 2)
                self._caption_lights.sync_hover()
        observer = getattr(self.window(), "_mac_fullscreen_observer", None)
        self.schedule_native_caption_alignment()
        self._tools.adjustSize()
        self._tools.move(left, center_y - self._tools.height() // 2)
        caption_width = self._place_caption_buttons() if self._caption_buttons else 0
        if not self._label:
            return
        reserve = left + self._tools.width() + theme.GAP
        if caption_width:
            reserve = max(reserve, caption_width + theme.GAP)
        notch = observer.fullscreen_notch_right() if observer and self.window()._fullscreen else None
        title_left = None
        if notch:
            screen = self.screen().geometry()
            origin = self.mapToGlobal(QPoint())
            notch_right, notch_height = notch
            if origin.y() < screen.top() + notch_height:
                title_left = max(reserve, math.ceil(screen.left() + notch_right - origin.x()) + 12)
        available = max(0, self.width() - (reserve * 2 if title_left is None else title_left + theme.HGAP))
        metrics = self.trigger.fontMetrics()
        suffix = Path(self._label).suffix
        stem = self._label[:-len(suffix)] if suffix else self._label
        extra = 16 + (0 if self.chevron.isHidden() else self.chevron.width() + self.trigger.layout().spacing())
        stem = metrics.elidedText(stem, Qt.TextElideMode.ElideMiddle,
                                  max(0, available - extra - metrics.horizontalAdvance(suffix)))
        self.caption.setText(html.escape(stem) + '<span style="color:#949494">' + html.escape(suffix) + '</span>')
        width = min(available, self.caption.sizeHint().width() + extra)
        x = (self.width() - width) // 2 if title_left is None else title_left
        self.trigger.setGeometry(x, center_y - 12, width, 24)

    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        self._place_controls()

    def showEvent(self, event) -> None:
        super().showEvent(event)
        self.schedule_native_caption_alignment()

    def schedule_native_caption_alignment(self) -> None:
        if self._caption_alignment is not None and not self.window()._mac_v2_overlay_title():
            self._caption_alignment.start()

    def _align_native_caption(self, *, after_native_resize=False) -> None:
        window = self.window()
        observer = getattr(window, "_mac_fullscreen_observer", None)
        if (observer is None or not self.isVisible() or observer.active
                or window._mac_fs_pending is not None or window._mac_v2_overlay_title()):
            return
        if not after_native_resize and observer.in_live_resize():
            self._caption_alignment.start()
            return
        observer.align_caption_buttons(self.mapTo(window, QPoint(0, self.CONTENT_HEIGHT // 2)).y())

    def align_caption_after_native_resize(self) -> None:
        self._align_native_caption(after_native_resize=True)

    def over_button(self, pos: QPoint) -> bool:
        return (self._tools.geometry().contains(pos)
                or (self.trigger.isVisible() and self.trigger.geometry().contains(pos))
                or (self._caption_lights is not None and self._caption_lights.isVisible()
                    and self._caption_lights.geometry().contains(pos))
                or bool(self.caption_hit_at(pos)))

    def mousePressEvent(self, event) -> None:
        handle = self.window().windowHandle()
        if event.button() == Qt.MouseButton.LeftButton and handle is not None:
            handle.startSystemMove()

    def mouseDoubleClickEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton:
            self._toggle_maximized()


class _PillPanel(QWidget):
    HEIGHT = theme.PILL_RADIUS * 2

    def __init__(self, parent):
        super().__init__(parent)
        self.setObjectName("FloatingTool")
        self.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        self._composited = False
        if sys.platform == "darwin":
            self._crop_fade = QVariantAnimation(self)
            self._crop_fade.setDuration(100)
            self._crop_fade.setStartValue(1.0)
            self._crop_fade.setEndValue(1.0)
            self._crop_fade.valueChanged.connect(self._set_crop_opacity)
            self._crop_opacity = 1.0
            self._opacity_effect = None

    def _set_crop_opacity(self, opacity: float) -> None:
        if self._crop_opacity == opacity:
            return
        self._crop_opacity = opacity
        if USE_IOSURFACE:
            from .mac_fullscreen import set_panel_opacity
            set_panel_opacity(self, opacity)
        else:
            if self._opacity_effect is None:
                self._opacity_effect = QGraphicsOpacityEffect(self)
                self.setGraphicsEffect(self._opacity_effect)
            self._opacity_effect.setOpacity(opacity)
            self._opacity_effect.setEnabled(opacity < 1.0)

    def set_crop_overlap(self, overlap: bool, *, dragging: bool) -> None:
        fade = self._crop_fade
        target = 0.66 if overlap else 1.0
        if not dragging:
            fade.stop()
            fade.setEndValue(1.0)
            self._set_crop_opacity(1.0)
        elif fade.endValue() != target:
            fade.stop()
            fade.setStartValue(self._crop_opacity)
            fade.setEndValue(target)
            fade.start()

    def hideEvent(self, event) -> None:
        if sys.platform == "darwin":
            self.set_crop_overlap(False, dragging=False)
        super().hideEvent(event)

    def set_composited(self, composited: bool) -> None:
        if self._composited != composited:
            self._composited = composited
            self._update_panel_mask()

    def _update_panel_mask(self) -> None:
        # Keep the widget laid out while the native crop layer is its sole painter.
        self.setMask(QRegion(-1, -1, 1, 1) if self._composited else theme.pill_interior(self.rect()))

    def showEvent(self, event) -> None:
        super().showEvent(event)
        if USE_IOSURFACE:
            from .mac_fullscreen import clip_pill_layer
            clip_pill_layer(self, self.height() / 2)


    def resizeEvent(self, event) -> None:
        super().resizeEvent(event)
        if USE_D3D11:
            self._update_panel_mask()


class _FloatingTool(_PillPanel):
    EXPANDED_LEFT = 14
    PADDING = 6

    def __init__(self, parent, toggle: QPushButton, fields: FieldGroup, summary: tuple[Field, ...]):
        super().__init__(parent)
        self.fields = fields
        layout = fields.layout()
        self._all_fields = tuple(layout.itemAt(i).widget() for i in range(layout.count()))
        if sys.platform == "darwin":
            fields.setFixedHeight(theme.H)
            for widget in (fields, *self._all_fields):
                widget.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
            for field in self._all_fields:
                layout.setAlignment(field, Qt.AlignmentFlag.AlignVCenter)
        self._summary_fields = summary
        self.name = QLabel(toggle.text())
        self.compact = _PillPanel(parent)
        self.expand = button(toggle.text())
        compact_layout = QHBoxLayout(self.compact)
        compact_layout.setContentsMargins(self.PADDING, self.PADDING, self.PADDING, self.PADDING)
        compact_layout.addWidget(self.expand, 0, Qt.AlignmentFlag.AlignVCenter)
        self.compact.hide()
        self.clear = _ClearButton(f"Clear {toggle.text()}")
        self.clear.clicked.connect(toggle.toggle)
        row = QHBoxLayout(self)
        row.setContentsMargins(self.EXPANDED_LEFT, self.PADDING, self.PADDING, self.PADDING)
        row.setSpacing(0)
        row.addWidget(self.name, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name.setContentsMargins(0, 0, 6, 0)
        for widget in (self.fields, self.clear):
            row.addWidget(widget, 0, Qt.AlignmentFlag.AlignVCenter)
        self.name.setFixedHeight(theme.H)
        self.presentation = "full"
        self.hide()

    def width_for(self, presentation: str) -> int:
        if presentation == "compact":
            return self.expand.sizeHint().width() + 2 * self.PADDING
        fields = self._summary_fields if presentation == "summary" else self._all_fields
        fields_width = sum(field.minimumWidth() for field in fields)
        fields_width += self.fields.layout().spacing() * (len(fields) - 1)
        return (self.EXPANDED_LEFT + self.name.sizeHint().width() + fields_width
                + self.clear.width() + self.PADDING)

    def set_presentation(self, presentation: str) -> None:
        if self.presentation == presentation:
            return
        self.presentation = presentation
        visible_fields = self._summary_fields if presentation == "summary" else self._all_fields
        for field in self._all_fields:
            field.setVisible(field in visible_fields)
        segments = ("single",) if len(visible_fields) == 1 else (
            "first", *("mid",) * (len(visible_fields) - 2), "last")
        for field, segment in zip(visible_fields, segments):
            if field.property("seg") != segment:
                field.setProperty("seg", segment)
                theme.repolish(field)


class _Central(QWidget):
    """Presses in the margin around the video go to it too (1.9b) — matter when the
    picture fills the whole width and there are no black bars: a frame drawn from
    the very edge, the crop edge zones (T52), the frame scrub (T100)."""

    BAND = 8

    def __init__(self):
        super().__init__()
        self.video: VideoView | None = None
        self._forward = False
        self.setMouseTracking(True)      # T52: resize cursors over the band too

    def _mapped(self, event) -> QPointF:
        return QPointF(self.video.mapFrom(self, event.position().toPoint()))

    def _in_band(self, event) -> bool:
        video = self.video
        if video is None or not video.has_video or not video.isVisible():
            return False
        area = video.geometry().adjusted(-self.BAND, -self.BAND, self.BAND, self.BAND)
        return area.contains(event.position().toPoint())

    def mousePressEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self._in_band(event):
            self._forward = True
            self.video.press_at(self._mapped(event), event)
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._forward and event.buttons() & Qt.MouseButton.LeftButton:
            self.video.move_to(self._mapped(event), event)
            return
        if not event.buttons():
            if self._forward:
                self._forward = False
                self.video.release_at(self._mapped(event), event)
            self._update_band_cursor(event)
        super().mouseMoveEvent(event)

    def _update_band_cursor(self, event) -> None:
        if self._in_band(event):
            self.setCursor(self.video.cursor_at(self._mapped(event), event.modifiers()))
        else:
            self.unsetCursor()

    def leaveEvent(self, event) -> None:
        self.unsetCursor()
        super().leaveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._forward and event.button() == Qt.MouseButton.LeftButton:
            self._forward = False
            self.video.release_at(self._mapped(event), event)
            self._update_band_cursor(event)
            return
        super().mouseReleaseEvent(event)


_SIZING_LOG = os.environ.get("QTC_SIZING_LOG") == "1"     # T44 diagnostics


def _sizing_log(line: str) -> None:
    """QTC_SIZING_LOG=1 → %TEMP%\\ChikChik-sizing.log, one line per WM_SIZING."""
    try:
        path = Path(tempfile.gettempdir()) / "ChikChik-sizing.log"
        with path.open("a", encoding="utf-8") as f:
            f.write(f"{time.strftime('%H:%M:%S')} {line}\n")
    except OSError:
        pass


class MainWindow(QMainWindow):
    def __init__(self, preload: Path | None = None, probe=None):
        super().__init__()
        startup_log.mark("MainWindow: QMainWindow base")
        self.config = Config(self)
        self._v2_layout = os.environ.get("QTC_V2_LAYOUT") != "0"
        self._clip_hide_ui = self._v2_layout and win_frame.ENABLED
        self._canvas_region = None
        self._native_size_move = False
        self._mac_resize_constraints = None
        self._native_resizing = False
        self._windows_caption = self._v2_layout and win_frame.ENABLED
        self._expanded_caption = (self._v2_layout and sys.platform == "darwin"
                                  and hasattr(Qt.WindowType, "ExpandedClientAreaHint"))
        if self._expanded_caption:
            self.setWindowFlags(self.windowFlags() | Qt.WindowType.ExpandedClientAreaHint
                                | Qt.WindowType.NoTitleBarBackgroundHint)
        startup_log.mark("MainWindow: config")
        # E2 (55b'): file given on the command line → mpv starts loading it as soon as its
        # core exists, while the rest of the UI is still being built.
        self._preload = preload
        self._probe = probe            # E4 (T97): its result picks the decoder if ready
        self._pending_open: tuple[Path, Probe] | None = None
        self._pending_open_fmt: str | None = None
        self._pending_open_timer: QTimer | None = None
        self.source: Path | None = None
        self.info: MediaInfo | None = None
        self.audio: AudioTrack | None = None
        self.subtitle: SubtitleTrack | None = None
        self.scale = 1.0
        self._scale_width: int | None = None
        self.fmt = "mp4"                    # mp4 | gif | png | copy (Original)
        self._frame_process: QProcess | None = None
        self.fps_out: float | None = None   # None = source rate
        self.trim_in = 0.0
        self.trim_out = 0.0
        self.crop = QRect()
        self.worker: ExportWorker | None = None
        self.job: ExportJob | None = None
        self._shortcuts: list[QShortcut] = []
        self._last_dims = None
        self._nudge_target = 0.0
        self._nudge_stamp = 0.0
        self._scrub_active = False
        self._scrub_resume = False          # T115: drag paused playback → resume on release
        self._video_scrub = False           # T100: drag on the video scrubs frames
        self._video_scrub_target = 0.0
        self._video_scrub_t: float | None = None
        self._hold_target = 0.0
        self._hold_until = 0.0
        self._edge_return: float | None = None
        self._crop_drag_preview = False
        self._crop_aspect: tuple[float, QRect] | None = None   # T70: (proportion, rect it made)
        self._quiet = False                 # programmatic Trim/Crop toggles: no capture/reset
        self._applying = False              # applying an undo step: no history writes

        self._set_media_title()
        self.setWindowIcon(theme.app_icon())
        self.setAcceptDrops(True)
        if not self._v2_layout:
            self.setMinimumHeight(self.MIN_HEIGHT["normal"])
        # T22 fullscreen: panels float over the video and show on hover
        self._mpv_list: Path | None = None   # T36: mf:// frame list of the open sequence
        self._preload_list: tuple | None = None   # T96: (sequence, frame list) preloaded
        self._early_audio_token = None
        self._ui_ready = False
        self._fullscreen = False
        self._mac_fullscreen_observer = None
        self._mac_scroll_target = None
        self._mac_fs_pending = None
        self._minimize_after_fullscreen = False
        self._fullscreen_scrub_field: Field | None = None
        self._overlay_cursor_sync = QTimer(self)
        self._overlay_cursor_sync.setSingleShot(True)
        self._overlay_cursor_sync.timeout.connect(self._sync_fullscreen_overlay_cursor)
        self._window_geometry = None        # saveGeometry() from before fullscreen
        self._was_maximized = False
        self._overlay = False
        self._ui_mode = self.config.ui_mode()      # T27: normal | minimal | hidden
        if self._v2_layout and self._ui_mode == "minimal":
            self._ui_mode = "normal"
        self._frame_hidden = False
        self._resize_input = None
        self._press_origin = ""             # "video" | "panel" | "title" while held
        self._cursor_hidden = False
        self._cursor_pos = QPoint()
        self._cursor_still_since = time.monotonic()
        self._window_drag_button: Qt.MouseButton | None = None
        self._window_drag_press = QPoint()
        self._window_dragging = False
        self._mac_fullscreen_drag = False
        self._drag_offset: QPoint | None = None
        self._drag_restore_pos: QPoint | None = None
        self._drag_restore_change = None

        self._build_ui()
        startup_log.mark("MainWindow: _build_ui done")
        if USE_IOSURFACE and self.video._m4:
            self.video.retry_preload()
        # T22, Windows: an OpenGL window covering the whole monitor gets a DWM mode in
        # which menus and dialogs open *behind* it. Qt's own fix — a 1 px border in
        # fullscreen — is read from this property when the native window is created.
        # The QWindow is replaced once the OpenGL video is embedded, so tag it after
        # _build_ui (WA_NativeWindow makes the QWindow without creating the native one).
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)
        if win_frame.ENABLED and not USE_D3D11 and self.windowHandle() is not None:
            self.windowHandle().setProperty("_q_has_border_in_fullscreen", True)
        startup_log.mark("MainWindow: native window tagged")
        # E2: Settings / Hotkeys are built on first open (see the properties below)
        self._settings_popover: SettingsPopover | None = None
        self._hotkeys_popover: HotkeysPopover | None = None
        self._install_menu_actions()
        self._install_hotkeys()
        startup_log.mark("MainWindow: menu actions + hotkeys")
        self.config.hotkeys_changed.connect(self._install_hotkeys)
        self.config.changed.connect(self._config_changed)                 # T42
        self._config_changed()
        startup_log.mark("MainWindow: config applied")

        # T33: update check (network only in a thread, AUTO_DELAY_MS after the window shows)
        self.updates = UpdateChecker(self)
        self.updates.finished.connect(self._update_checked)
        self._update_scheduled = False
        self._update_button = None
        self._update_page = ""

        # T1: a press anywhere outside the field being edited applies it and leaves it.
        QApplication.instance().installEventFilter(self)

        self._mac_poll_suspended = False
        self._mac_hover_key = None
        self._mac_hover_refresh = 0.0
        self.poll = QTimer(self)
        self.poll.setInterval(30)
        self.poll.timeout.connect(self._poll)
        self.poll.start()

        # T18: while the playhead is dragged by keyframes, a short pause → exact frame.
        self._exact_timer = QTimer(self)
        self._exact_timer.setSingleShot(True)
        self._exact_timer.setInterval(150)
        self._exact_timer.timeout.connect(self._scrub_rest)
        self._scrub_t: float | None = None
        self._kf_drag = False               # this drag used keyframe seeks

        # T32: undo/redo of trim & crop
        self._history: list[tuple] = []
        self._hpos = 0
        self._history_timer = QTimer(self)
        self._history_timer.setSingleShot(True)
        self._history_timer.setInterval(500)
        self._history_timer.timeout.connect(self._history_commit)

        self._update_enabled()
        self._ui_ready = True
        startup_log.mark("MainWindow: timers, enabled state")
        self.resize(1100, 720)
        geometry = self.config.geometry()
        restored = geometry is not None and self.restoreGeometry(geometry)
        if restored and self.windowState() & Qt.WindowState.WindowFullScreen:   # never start fullscreen
            self.setWindowState(self.windowState() & ~Qt.WindowState.WindowFullScreen)
        startup_log.mark("MainWindow: geometry restored")
        if startup_log.ENABLED and not (USE_IOSURFACE and self.video._m4):
            startup_log.cpu("before winId")       # E4 (T95): busy or waiting in winId?
            self.winId()
            startup_log.mark("MainWindow: native window (winId)")
            startup_log.cpu("after winId")
        theme.dark_title_bar(self)
        startup_log.mark("MainWindow: dark title bar")
        self._apply_layout()                     # T27: the remembered UI mode
        if USE_IOSURFACE and self.video._m4:
            self._central.resize(self.size())
            self._root.activate()
            self.video.retry_preload()
            if self._preload is not None and self._probe is not None:
                info = self._probe.peek()
                if info is not None:
                    self.video.seed_layer_geometry((info.width, info.height))
            self.video.attach_view()
        if sys.platform == "darwin" and not self.isMaximized():
            # The Cocoa window is already created by the layout's native children.
            # Sync it before the first show can replace Qt's geometry.
            handle = self.windowHandle()
            if handle is not None:
                if restored:
                    handle.setGeometry(self.geometry())
                else:
                    handle.resize(self.size())
        startup_log.mark("MainWindow: layout applied")

    @property
    def settings_popover(self) -> SettingsPopover:
        if self._settings_popover is None:
            from .popovers import SettingsPopover

            self._settings_popover = SettingsPopover(self.config, self.updates, self)
        return self._settings_popover

    def _popover_open(self) -> bool:
        """T56: Settings or Hotkeys on screen (they aren't modal any more)."""
        return any(p is not None and p.isVisible()
                   for p in (self._settings_popover, self._hotkeys_popover))

    def toggle_hotkeys(self) -> None:
        """Ctrl+/ opens Hotkeys; pressed again (focus on the main window) closes it."""
        if self._hotkeys_popover is not None and self._hotkeys_popover.isVisible():
            self._hotkeys_popover.close()
        else:
            self.hotkeys_popover.popup_over(self.video)

    @property
    def hotkeys_popover(self) -> HotkeysPopover:
        if self._hotkeys_popover is None:
            from .popovers import HotkeysPopover

            self._hotkeys_popover = HotkeysPopover(self.config, self)
        return self._hotkeys_popover

    # ================================================================ UI
    def _build_ui(self) -> None:
        central = _Central()
        self.setCentralWidget(central)
        root = QVBoxLayout(central)
        if self._v2_layout:
            root.setContentsMargins(0, 0, 0, 0)
        else:
            root.setContentsMargins(theme.GAP, 0, theme.GAP, theme.GAP2)
        root.setSpacing(0)

        self.video = VideoView(central)
        if self._v2_layout:
            self.video.edge_crop = True
            self.video.empty_text = ""
            self.video.empty_background = theme.V2_EMPTY
            self._empty_open_button = QPushButton(self.video)
            self._empty_open_button.setObjectName("EmptyOpen")
            self._empty_open_button.setIcon(self.windowIcon())
            self._empty_open_button.setFixedSize(40, 40)
            self._empty_open_button.setIconSize(QSize(24, 24))
            self._empty_open_button.setAccessibleName("Open Video")
            self._empty_open_button.setToolTip("Open Video")
            self._empty_open_button.clicked.connect(self.open_dialog)
        self._muted = self.config.flag("muted")  # remembered (user, T67 build 2)
        self._muted_told = False                 # "Muted" toast shown for this file
        if self._muted:
            self.video.set_mute(True)
        self.video.set_volume(self._volume())
        startup_log.mark("UI: VideoView (mpv core)")
        preload_cloud = (
            self._probe.is_cloud() if self._probe is not None
            else early_probe.is_cloud_placeholder(self._preload)
        ) if self._preload is not None else False
        if self._preload is not None and not preload_cloud:
            probe = self._probe
            sequence = is_image(self._preload)

            def decoder() -> str | None:          # asked when the video of the preload starts
                info = probe.peek() if probe is not None else None
                startup_log.mark(f"probe ready at preload: {'yes' if info else 'no'}")
                if info is None:
                    if sequence:                 # T96: a sequence is always intra-only
                        return intra_threads_option()
                    if MAC_DIRECT_HEVC or MAC_DIRECT_PRORES:          # Wait for the codec before choosing the decoder.
                        return None
                if USE_IOSURFACE and self.video.supports_native(self._preload, info):
                    # Open the audio-only entry together with its video worker.
                    return None
                return decoder_options(info)

            self.video.preload(self._preload_sequence_url if sequence else self._preload,
                               autoplay=self.config.flag("autoplay"), decoder=decoder,
                               sequence_fps=self._sequence_fps() if sequence else None)
        central.video = self.video
        self.video.crop_drawn.connect(self._crop_drawn)
        self.video.crop_changing.connect(self._crop_changing)
        self.video.crop_edit_finished.connect(self._finish_crop_preview)
        if sys.platform == "darwin" and self._v2_layout:
            self.video.crop_drag_updated.connect(self._sync_crop_panel_opacity)
        self.video.inactive_crop_edge_clicked.connect(self._activate_crop)
        self.video.scrub_started.connect(self._video_scrub_begin)
        self.video.scrub_moved.connect(self._video_scrub_move)
        self.video.scrub_finished.connect(self._video_scrub_end)
        self.video.menu_requested.connect(self.show_menu)
        if self._v2_layout:
            self.video.fullscreen_on_double_click = True
            self.video.fullscreen_requested.connect(self.toggle_fullscreen)
        self.video.zoomed.connect(self._zoom_toast)                      # T101
        root.addWidget(self.video, 1)
        self._video_gap = QSpacerItem(0, 0 if self._v2_layout else theme.GAP)
        root.addItem(self._video_gap)
        self._root = root
        self._central = central

        # T22: both rows live in one widget — under the video in the window, floating
        # over it (shown on hover) in fullscreen.
        self.panels = QWidget(central)
        self.panels.setObjectName("Panels")
        self.panels.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        panels_layout = QVBoxLayout(self.panels)
        panels_layout.setContentsMargins(0, 0, 0, 0)
        panels_layout.setSpacing(theme.GAP2)
        self._panels_layout = panels_layout

        self.transport_bar = QWidget()
        transport = QHBoxLayout(self.transport_bar)
        transport.setContentsMargins(0, 0, 0, 0)
        transport.setSpacing(theme.HGAP)
        self.play_button = PlayButton()
        startup_log.mark("UI: transport · PlayButton")
        self.play_button.clicked.connect(lambda: (self.toggle_play(), self._sync_play()))
        self.timeline = Timeline()
        self.timeline.edge_trim = self._v2_layout
        self.timeline.seek_requested.connect(self._timeline_seek)
        self.timeline.edge_preview.connect(self._edge_preview)
        self.timeline.inactive_edge_dragged.connect(self._inactive_trim_drag)
        self.timeline.inactive_edge_clicked.connect(self._activate_trim)
        self.timeline.in_dragged.connect(lambda t: self.set_in(t, step=False))
        self.timeline.out_dragged.connect(lambda t: self.set_out(t, step=False))
        self.timeline.range_moved.connect(self._range_moved)
        startup_log.mark("UI: transport · Timeline")
        clock = None
        if self._v2_layout:
            clock = QLabel()
            clock.setPixmap(theme.v2_icon("clock").pixmap(QSize(12, 12), self.devicePixelRatioF()))
        self.time_field = Field("⌛", 111, icon=clock)   # T109 / T113: as wide as In
        startup_log.mark("UI: transport · ⌛ Field")
        if clock is None and os.environ.get("QTC_SYMBOL_FONT", "") != "0":
            # E2 build 2 (C): name the emoji font instead of letting Qt search for a
            # fallback that has ⌛ (same color glyph on Windows). The search cost
            # ~130–160 ms of startup on the user's PC; QTC_SYMBOL_FONT=0 → old way.
            self.time_field.prefix.setStyleSheet(f'font-family: "{theme.EMOJI_FAMILY}";')
        if clock is None and startup_log.ENABLED:  # glyph fallback cost shows here, not at first paint
            self.time_field.prefix.ensurePolished()     # the stylesheet font, as painted
            QFontMetrics(self.time_field.prefix.font()).horizontalAdvance("⌛")
            startup_log.mark("UI: transport · ⌛ glyph measured")
        # T102 (b): ⌛ 2 px left, the value 6 px left — the glyph has its own side
        # bearings; this lines both up with In below. T113: ⌛ 1 px more left, value stays
        self.time_field.layout().setContentsMargins(5, 0, 8, 0)
        self.time_field.layout().setSpacing(3)
        self.time_field.setToolTip("Current time")
        self.time_field.relative_primary_drag = True
        if self._v2_layout:
            self.time_field.layout().setContentsMargins(8, 0, 8, 0)
            self.time_field.layout().setSpacing(6)
            self.time_field.edit.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
            self.time_field.edit.textChanged.connect(self._reset_time_caret)
            self.time_field.setProperty("windowTime", True)
            self.time_field.setProperty("focusOutline", True)
            self.time_field.scrub_prefix_only = True
            self.time_field.unsetCursor()
            self._fit_current_time()
        self.time_field.setText("00:00:00:00")   # T102 (a)
        self.time_field.committed.connect(self._time_field_committed)
        self.time_field.nudged.connect(self._nudge_position)
        self.time_field.scrub_started.connect(self.video.pause)
        if win_frame.ENABLED or (self._v2_layout and sys.platform == "darwin"):
            self.time_field.clickable_prefix = True
            self.time_field.prefix_clicked.connect(self.toggle_frames_mode)
        else:
            self.time_field.ctrl_click = True
            self.time_field.ctrl_clicked.connect(self.toggle_frames_mode)
        # T109: ⌛ left, next to ▶ (above In: one column "where I am / what is selected",
        # like AE / Resolve); ∞ at the right end of the timeline — more an indicator
        transport.addWidget(self.play_button)
        transport.addWidget(self.time_field)
        self.loop_button = button("∞", checkable=True)              # T21; tooltip: T48
        self.loop_button.setFixedWidth(32)
        if startup_log.ENABLED:
            self.loop_button.ensurePolished()
            QFontMetrics(self.loop_button.font()).horizontalAdvance("∞")
            startup_log.mark("UI: transport · ∞ button + glyph measured")
        self.loop_button.setChecked(self.config.flag("loop"))           # T53: remembered
        self.loop_button.toggled.connect(lambda on: (self.config.set_flag("loop", on),
                                                     self._update_loop()))
        transport.addWidget(self.timeline, 1)
        transport.addWidget(self.loop_button)
        panels_layout.addWidget(self.transport_bar)
        startup_log.mark("UI: transport row")

        self.bottom_bar = QWidget()
        bottom = QHBoxLayout(self.bottom_bar)
        bottom.setContentsMargins(0, 0, 0, 0)
        bottom.setSpacing(theme.HGAP)
        self.trim_button = button("Trim", checkable=True,
                                  tooltip="Export only the In–Out range (off: the whole file)")
        self.trim_button.toggled.connect(self._trim_toggled)
        bottom.addWidget(self.trim_button)
        self.in_field = Field("In", 111)     # T113: same 342 px for the three, split by label
        # width so every value gets the same room (Out's label is the longest; Inter 12 px:
        # In 10, Out 20, D 9 → values ~79 px each, timecode 00:00:00:00 = 71)
        self.out_field = Field("Out", 121)
        self.in_field.committed.connect(lambda text: self._time_committed(self.in_field, text, True))
        self.out_field.committed.connect(lambda text: self._time_committed(self.out_field, text, False))
        self.in_field.nudged.connect(lambda n, c: self._nudge_trim(True, n, c))
        self.out_field.nudged.connect(lambda n, c: self._nudge_trim(False, n, c))
        for field in (self.in_field, self.out_field):
            field.scrub_started.connect(self._begin_edge_preview)
            field.scrub_finished.connect(self._end_edge_preview)
        self.d_field = Field("D", 110)                                         # T39
        self.d_field.setToolTip("Duration — what will be exported")
        self.d_field.committed.connect(self._duration_committed)
        self.d_field.nudged.connect(self._nudge_duration)
        self.d_field.scrub_started.connect(self._begin_edge_preview)
        self.d_field.scrub_finished.connect(self._end_edge_preview)
        trim_fields = FieldGroup([self.in_field, self.out_field, self.d_field])
        bottom.addWidget(trim_fields)
        bottom.addSpacing(theme.GAP2 - theme.HGAP)   # T34b: 16 px between Trim and Crop

        self.crop_button = button("Crop", checkable=True,
                                  tooltip="Drag on the video to draw a new frame")
        self.crop_button.toggled.connect(self._crop_toggled)
        bottom.addWidget(self.crop_button)
        self.crop_fields = {}
        for key in ("X", "Y", "W", "H"):
            field = Field(key, 66)
            field.committed.connect(lambda text, k=key: self._crop_field_committed(k, text))
            field.nudged.connect(lambda n, c, k=key: self._nudge_crop(k, n, c))
            self.crop_fields[key] = field
        crop_fields = FieldGroup(list(self.crop_fields.values()))
        bottom.addWidget(crop_fields)
        bottom.addStretch(1)
        bottom.addSpacing(theme.GAP2 - theme.HGAP)   # + the row spacing = Crop ↔ export never closer than 16 px

        self.format_button = button(".mp4", tooltip="Output format")
        self.format_button.clicked.connect(self._format_clicked)
        bottom.addWidget(self.format_button)

        self.fps_field = FitField("fps", 86) if self._v2_layout else Field("fps", 86)
        if self._v2_layout:
            self.fps_field.scrub_prefix_only = True
            self.fps_field.unsetCursor()
        self.fps_field.setToolTip("Output frame rate (can't exceed the source)")
        self.fps_field.committed.connect(self._fps_committed)
        self.fps_field.nudged.connect(self._nudge_fps)
        bottom.addWidget(self.fps_field)

        # 12.24: Tab / Shift+Tab walk the fields in reading order; ⌛ first (T109)
        self._tab_fields = [self.time_field, self.in_field, self.out_field, self.d_field,
                            *self.crop_fields.values(), self.fps_field]
        for field in self._tab_fields:
            field.tabbed.connect(lambda back, f=field: self._tab_from(f, back))

        self.scale_button = button(format_scale(self.scale),
                                   tooltip="Output scale (applied after crop)")
        self.scale_button.clicked.connect(self._scale_clicked)
        bottom.addWidget(self.scale_button)

        self.export_button = ProgressButton("Export", compact=self._v2_layout)
        self.export_button.clicked.connect(self._export_clicked)
        bottom.addWidget(self.export_button)
        panels_layout.addWidget(self.bottom_bar)
        if not self._clip_hide_ui:
            root.addWidget(self.panels)
        if self._v2_layout:
            self._build_windowed_v2(transport, trim_fields, crop_fields)
        startup_log.mark("UI: bottom row")

        for field in (self.time_field, self.in_field, self.out_field, self.d_field, self.fps_field,
                      *self.crop_fields.values()):
            field.left.connect(lambda: self.video.setFocus())

        startup_log.mark("UI: central widget set")
        central.toast_anchor = self._toast_anchor
        self.toast = Toast(central, native_overlay=USE_D3D11)
        self.toast.action_clicked.connect(self._show_in_folder)
        self._toast_path: Path | None = None

        # T22/T27: bars shown on hover
        self.title_strip = _TitleStrip(self, central)
        if self._expanded_caption:
            self.title_strip.title.setText(self.accessibleName())
        if USE_D3D11:
            controls = [self.title_strip, self.panels]
            if self._v2_layout:
                controls += [self._window_title, self._empty_open_button]
                for panel in self._v2_pills:
                    self.video.watch_control(panel, pill=True)
            for control in controls:
                self.video.watch_control(control)
        self._panels_reveal = _Reveal(self, self.panels, "panel", "bottom", shown=True)
        self._title_reveal = _Reveal(self, self.title_strip, "title", "top", shown=False)

        # T15: ▶ as wide as Trim → equal gaps ▶→timeline and Trim→In/Out.
        self.play_button.setFixedWidth(30 if self._v2_layout else self.trim_button.sizeHint().width())

        self._show_times()
        self._show_crop()
        self._show_fps()
        startup_log.mark("UI: toast, title strip, values")

    def _build_windowed_v2(self, transport: QHBoxLayout,
                           trim_fields: FieldGroup, crop_fields: FieldGroup) -> None:
        self._v2_hover_button = None
        self._v2_tooltip = _V2ToolTip(self)
        self._active_v2_tooltip = None
        self._window_title = _WindowTitle(self, self.trim_button, self.crop_button)
        if self._windows_caption:
            # Keep the normal title's slot while the bar floats over the Hide canvas.
            self._window_title_slot = QWidget(self._central)
            self._window_title_slot.setFixedHeight(self._window_title.height())
            self._root.insertWidget(0, self._window_title_slot)
        else:
            self._root.insertWidget(0, self._window_title)
        self.bottom_bar.hide()
        self._panels_layout.removeWidget(self.bottom_bar)
        bottom_inset = 1 if sys.platform == "darwin" else 0
        transport.setContentsMargins(theme.HGAP, 1, theme.HGAP, bottom_inset)
        # The ruler keeps its full height between the top divider and the macOS window outline.
        self.transport_bar.setFixedHeight(37 + bottom_inset)
        self.transport_bar.setObjectName("WindowTransport")
        self.transport_bar.setAttribute(Qt.WidgetAttribute.WA_StyledBackground)
        transport.removeWidget(self.loop_button)
        transport.addWidget(self.loop_button)
        transport.setSpacing(0)
        transport.insertSpacing(3, theme.HGAP)
        transport.insertSpacing(2, theme.HGAP)
        self.play_button.large_icon = True
        self.play_button.setObjectName("WindowPlay")
        self.loop_button.setObjectName("WindowLoop")
        self.loop_button.setFixedWidth(30)
        self.loop_button.setText("")
        self.loop_button.setAccessibleName("Loop")
        self.loop_button.setIcon(theme.v2_icon("loop", checkable=True))
        self.timeline.setFixedHeight(36)
        self.timeline.hover_ruler = True

        self._export_settings = button(checkable=True, tooltip="Export Settings (E)")
        self._export_settings.setObjectName("ExportSettings")
        self._export_settings.setAccessibleName("Export Settings")
        self._export_settings.setIconSize(QSize(16, 16))
        self._export_settings.setIcon(theme.v2_icon("export-settings", checkable=True))
        self._export_settings.clicked.connect(self._toggle_export_settings)
        self.export_button.setObjectName("WindowExport")
        transport.addSpacing(2)
        transport.addWidget(self._export_settings)
        transport.addSpacing(2)
        transport.addWidget(self.export_button)
        if sys.platform == "darwin":
            for control in (self.play_button, self.time_field, self.timeline,
                            self.loop_button, self._export_settings, self.export_button):
                # Center the widget itself without Cocoa's layout-item insets.
                control.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
                transport.setAlignment(control, Qt.AlignmentFlag.AlignVCenter)
        else:
            for control in (self.play_button, self.export_button):
                # Center these controls one pixel below the timecode and ruler.
                slot = QWidget(self.transport_bar)
                transport.replaceWidget(control, slot)
                layout = QVBoxLayout(slot)
                layout.setContentsMargins(0, 2, 0, 0)
                layout.addWidget(control)

        self._export_panel = _PillPanel(self._central)
        export = QHBoxLayout(self._export_panel)
        export.setContentsMargins(6, 6, 6, 6)
        export.setSpacing(2)
        self.fps_field.layout().setContentsMargins(6, 0, 6, 0)
        self._export_panel.setFixedHeight(_FloatingTool.HEIGHT)
        for control in (self.format_button, self.scale_button):
            _dropdown_chevron(control)
            control.setProperty("exportChoice", True)
        self.format_button.setObjectName("ExportFormat")
        self.format_button.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        for widget in (self.format_button, self.scale_button, self.fps_field):
            export.addWidget(widget)
        self._export_panel.hide()
        self._show_v2_format()
        self.crop_button.setToolTip("Crop the picture (or drag a highlighted edge)")
        for field, width in zip((self.in_field, self.out_field, self.d_field), (99, 108, 99)):
            field.layout().setContentsMargins(5, 0, 3, 0)
            field.layout().setSpacing(3)
            field.setFixedWidth(width)
        # The Cocoa line edit needs extra room for four digits and its caret.
        crop_widths = (65, 65, 69, 65) if sys.platform == "darwin" else (62, 62, 66, 62)
        for field, width in zip(self.crop_fields.values(), crop_widths):
            field.layout().setContentsMargins(6, 0, 4, 0)
            field.setFixedWidth(width)
        for field in (self.time_field, self.fps_field, self.in_field, self.out_field,
                      self.d_field, *self.crop_fields.values()):
            field.align_text()
        self._trim_tool = _FloatingTool(self._central, self.trim_button, trim_fields, (self.d_field,))
        self._crop_tool = _FloatingTool(self._central, self.crop_button, crop_fields,
                                       (self.crop_fields["W"], self.crop_fields["H"]))
        for toggle, icon in ((self.trim_button, "trim"), (self.crop_button, "crop")):
            toggle.setAccessibleName(toggle.text())
            toggle.setText("")
            toggle.setObjectName("V2TitleTool")
            toggle.setFixedWidth(30)
            toggle.setIcon(theme.v2_icon(icon, checkable=True))
        self._v2_tools = {self._trim_tool: self.trim_button, self._crop_tool: self.crop_button}
        self._v2_pills = (self._export_panel, self._trim_tool, self._crop_tool,
                          self._trim_tool.compact, self._crop_tool.compact)
        self._v2_open_tool = None
        self._v2_tools_top = None
        for tool, toggle in self._v2_tools.items():
            tool.expand.clicked.connect(lambda checked=False, t=tool: self._toggle_v2_tool(t))
            toggle.toggled.connect(self._place_v2_tools)
        self._sync_v2_minimum_size()

    def _sync_v2_minimum_size(self) -> None:
        pills = sum(tool.width_for("compact") for tool in self._v2_tools)
        pills += self._export_panel.layout().sizeHint().width()
        pills += self.fps_field.editing_width_reserve()
        # Two gaps between pills and one margin at each side of the canvas.
        pills += 4 * theme.HGAP + self._panels_layout.contentsMargins().right()
        width = max(pills, self.transport_bar.minimumSizeHint().width())
        if width != self.minimumWidth():
            self.setMinimumWidth(width)
        margins = self._root.contentsMargins()
        canvas_width = max(self.video.minimumWidth(), width - margins.left() - margins.right())
        canvas_height = round(canvas_width * 9 / 16)
        if canvas_height != self.video.minimumHeight():
            self.video.setMinimumHeight(canvas_height)

    def _install_menu_actions(self) -> None:
        self._mac_menu_hotkeys = {}
        handlers = {
            "hotkeys": self.toggle_hotkeys,
            "settings": self._show_settings,
            "open": self.open_dialog,
            "export": lambda: self.export(ask=False),       # T42: like Save
            "export_to": lambda: self.export(ask=True),     # T42: like Save As
            "copy_frame": self.copy_frame,
            "open_recent": lambda: self.open_recent(),
            "fit": self.zoom_fit,
            "minimize_ui": self.toggle_minimize_ui,
            "hide_ui": self.toggle_hide_ui,
            "actual_size": self.zoom_actual,
            "fit_window": self.fit_window_to_video,      # T43
            "pin": self.toggle_pin,                      # T45
            "quit": self.close,
        }
        for key, (_title, shortcut) in MENU_SHORTCUTS.items():
            if self._v2_layout and key == "minimize_ui":
                continue
            action = QAction(self)
            # Shift+\\ arrives as | on some layouts — accept both spellings
            keys = [QKeySequence(shortcut)] + [QKeySequence(k) for k in MENU_ALIASES.get(key, ())]
            action.setShortcuts(keys)
            self._add_mac_hotkey(self._mac_menu_hotkeys, keys[0], handlers[key])
            action.setShortcutContext(Qt.ShortcutContext.WindowShortcut)
            action.triggered.connect(handlers[key])
            self.addAction(action)
        self._menu_handlers = handlers

    @staticmethod
    def _add_mac_hotkey(bindings, sequence, handler) -> None:
        if sys.platform == "darwin" and sequence.count() == 1:
            combo = sequence[0]
            bindings[(int(combo.key()), combo.keyboardModifiers())] = handler

    def eventFilter(self, obj, event):  # noqa: N802
        """T1: pressing anywhere outside the field being edited applies it (as Enter).
        T22b/c: remember where a press started — panels stay or stay away meanwhile."""
        kind = event.type()
        if (USE_IOSURFACE and self._fullscreen and self._ui_ready and isinstance(obj, QWidget)
                and obj.window() is self
                and kind in (QEvent.Type.Enter, QEvent.Type.MouseMove, QEvent.Type.MouseButtonPress,
                             QEvent.Type.MouseButtonRelease)
                and (self._fullscreen_scrub_field is not None or self._in_bottom_panel(obj))):
            if kind == QEvent.Type.MouseButtonPress and event.button() in (
                    Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
                field = obj if isinstance(obj, Field) else obj.parentWidget()
                if isinstance(field, Field):
                    self._fullscreen_scrub_field = field
            if not self._overlay_cursor_sync.isActive():
                self._overlay_cursor_sync.start(0)
        if kind == QEvent.Type.Resize and obj is getattr(self, "_central", None):
            self._place_overlay()
            if self._v2_layout and hasattr(self, "_window_title"):
                self._window_title.schedule_native_caption_alignment()
        if kind == QEvent.Type.Resize and obj is self.video:
            if self._v2_layout:
                self._place_empty_open_button()
            if self._update_button is not None:
                self._place_update_button()
            if getattr(self, "_ui_ready", False) and self.toast.isVisible():
                self.toast.reposition()
        if (self._clip_hide_ui and self._ui_ready and obj is self.video
                and kind in (QEvent.Type.Move, QEvent.Type.Resize, QEvent.Type.DevicePixelRatioChange)):
            self._place_overlay()
        if (self._v2_layout and self._ui_ready and kind in (QEvent.Type.Move, QEvent.Type.Resize)
                and obj in (self.panels, self.transport_bar, self.timeline)):
            self._place_v2_tools()
        if (self._v2_layout and self._ui_ready and kind == QEvent.Type.LayoutRequest
                and obj is self.transport_bar):
            self._sync_v2_minimum_size()
        if (self._v2_layout and self._ui_ready and kind == QEvent.Type.LayoutRequest
                and obj is self._export_panel):
            self._sync_v2_minimum_size()
            if self._export_panel.isVisible():
                self._place_v2_tools()
        in_window = isinstance(obj, QWidget) and obj.window() is self
        if (win_frame.ENABLED or (self._v2_layout and sys.platform == "darwin")) and self._ui_ready and in_window and kind in (
                QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick, QEvent.Type.MouseMove,
                QEvent.Type.MouseButtonRelease, QEvent.Type.WindowDeactivate):
            self._recover_pointer_gestures(obj, event)
        if self._v2_layout and self._ui_ready:
            if kind == QEvent.Type.ToolTip and isinstance(obj, QWidget) and obj.toolTip():
                owner = obj.window()
                tip = (self._v2_tooltip if in_window else
                       getattr(owner, "_recent_tooltip", None))
                if tip is not None:
                    active = self._active_v2_tooltip
                    if active is not None and active is not tip:
                        active.dismiss()
                    self._active_v2_tooltip = tip
                    tip.show_for(obj, event.globalPos())
                    return True
            tip = self._active_v2_tooltip
            if tip is not None:
                if kind == QEvent.Type.Hide and obj is tip:
                    self._active_v2_tooltip = None
                elif (kind in (QEvent.Type.MouseButtonPress, QEvent.Type.KeyPress, QEvent.Type.WindowDeactivate)
                      or (obj is tip.anchor and kind in (QEvent.Type.Leave, QEvent.Type.Hide))
                      or (kind == QEvent.Type.Hide and obj is tip.parentWidget())):
                    self._active_v2_tooltip = None
                    tip.dismiss()
        if sys.platform == "darwin" and self._ui_ready:
            deactivated = kind == QEvent.Type.WindowDeactivate and obj is self
            wheel_start = kind == QEvent.Type.Wheel and event.phase() in (
                Qt.ScrollPhase.ScrollBegin, Qt.ScrollPhase.NoScrollPhase)
            if deactivated or (in_window and (
                    kind in (QEvent.Type.MouseButtonPress, QEvent.Type.NativeGesture)
                    or wheel_start)):
                if not (wheel_start and obj is self.video
                        and event.phase() == Qt.ScrollPhase.ScrollBegin):
                    self.video.stop_trackpad_pan()
                self.timeline.stop_trackpad_pan()
            if deactivated or (in_window and kind == QEvent.Type.MouseButtonPress):
                self.video.finish_trackpad_swipe()
            if deactivated and self._fullscreen_scrub_field is not None:
                self._finish_fullscreen_field_scrub()
            if deactivated and relative_drag.cancel():
                self._press_origin = ""
        if (USE_IOSURFACE and fs_trace.TRACE and in_window and self.video.crop_enabled
                and kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease,
                             QEvent.Type.MouseButtonDblClick)):
            grabber = QWidget.mouseGrabber()
            print("crop.pointer", kind.name, type(obj).__name__, event.button().name,
                  event.buttons().name, "native", self._mac_fullscreen_observer.mouse_buttons_down(),
                  "grabber", type(grabber).__name__,
                  "gesture", self.video._gesture, "pan", self.video._pan is not None,
                  "windowDrag", self._window_drag_button, flush=True)
        if (self._jkl is not None or self._jkl_tap is not None) \
                and kind == QEvent.Type.WindowDeactivate and obj is self:
            self._jkl_end()                 # T67: the release would never come
        if sys.platform == "darwin" and in_window \
                and kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) \
                and not isinstance(QApplication.focusWidget(), QLineEdit):
            key = mac_physical_key(event)
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            combo = (key, mods)
            handler = ((self._mac_layout_hotkeys.get(combo) or self._mac_menu_hotkeys.get(combo))
                       if key is not None and key != event.key() else None)
            if handler is not None:
                if kind == QEvent.Type.KeyPress and (
                        not event.isAutoRepeat() or combo in self._mac_layout_hotkeys):
                    handler()
                event.accept()
                return True
        if in_window and kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress,
                                  QEvent.Type.KeyRelease) and self._jkl_keys \
                and not isinstance(QApplication.focusWidget(), QLineEdit):
            action_id = self._jkl_key(event, any_mods=kind == QEvent.Type.KeyRelease)
            if action_id:
                # T67: hold J / L — press starts, autorepeat is swallowed, release ends
                if not event.isAutoRepeat():
                    if kind == QEvent.Type.KeyPress:
                        self._jkl_press(action_id)
                    elif kind == QEvent.Type.KeyRelease:
                        self._jkl_release(action_id)
                event.accept()
                return True
        if in_window and kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) \
                and event.modifiers() == Qt.KeyboardModifier.ControlModifier \
                and win_frame.is_slash_key(event):
            # T50b: Ctrl+/ by the physical key — on a Russian layout it types "." and Qt
            # (matching by the character) never opened Hotkeys
            if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                self.toggle_hotkeys()
            event.accept()
            return True
        if in_window and kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) \
                and event.modifiers() == Qt.KeyboardModifier.NoModifier \
                and win_frame.is_slash_key(event) \
                and self.config.hotkey("jump_playhead") == "/" \
                and not isinstance(QApplication.focusWidget(), QLineEdit):
            # T50: plain / by the physical key too (RU types "." there); never while a
            # field is being typed in — "." is a decimal point there
            if kind == QEvent.Type.KeyPress:
                self.jump_to_playhead()
            event.accept()
            return True
        if in_window and kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) \
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier \
                and win_frame.is_backslash_key(event):
            # T27: by the physical key; ShortcutOverride is accepted so no other
            # shortcut (e.g. Ctrl+Shift+/ on a Russian layout) sees it
            if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                    self.toggle_minimize_ui()
                else:
                    self.toggle_hide_ui()
            event.accept()
            return True
        if in_window and kind in (QEvent.Type.ShortcutOverride, QEvent.Type.KeyPress) \
                and self._is_export_key(event):
            # T42: Ctrl+E / Ctrl+Shift+E handled here, once — on Windows the pair was
            # seen to start both exports. ShortcutOverride accepted → no QAction fires.
            if kind == QEvent.Type.KeyPress and not event.isAutoRepeat():
                self.export(ask=bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            event.accept()
            return True
        if kind == QEvent.Type.UngrabMouse and obj is self \
                and (self._window_drag_button == Qt.MouseButton.LeftButton
                     or (USE_D3D11 and self._window_drag_button is not None)) \
                and not (self._mac_fullscreen_drag and self._mac_drag_button_down()):
            self._finish_window_drag()
        if in_window and kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseMove,
                                  QEvent.Type.MouseButtonRelease) \
                and self._window_drag_event(obj, event):
            return True
        if in_window and kind == QEvent.Type.ContextMenu \
                and event.reason() == event.Reason.Mouse:
            return True                    # the menu opens on release, in _rmb_event
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick) and isinstance(obj, QWidget) \
                and obj.window() is self and not self._press_origin:
            on_panels = self._in_bottom_panel(obj)
            on_title = obj is self.title_strip or self.title_strip.isAncestorOf(obj)
            if self._v2_layout:
                on_title |= obj is self._window_title or self._window_title.isAncestorOf(obj)
            self._press_origin = "panel" if on_panels else "title" if on_title else "video"
        elif kind == QEvent.Type.MouseButtonRelease and not event.buttons():
            self._press_origin = ""
        if event.type() == QEvent.Type.MouseButtonPress and isinstance(obj, QWidget):
            focused = QApplication.focusWidget()
            if isinstance(focused, _FieldEdit):
                field = focused.parentWidget()
                if obj is not field and not (field is not None and field.isAncestorOf(obj)):
                    focused.clearFocus()        # editingFinished → applied; focus → video
            if self._v2_layout and in_window and self._ui_ready and self._v2_open_tool is not None:
                tool = self._v2_open_tool
                if (obj not in (tool, tool.compact)
                        and not (tool.isAncestorOf(obj) or tool.compact.isAncestorOf(obj))):
                    self._toggle_v2_tool(tool)
        return False

    def _recover_pointer_gestures(self, obj: QWidget, event) -> None:
        kind = event.type()
        field = self.time_field
        on_clock = obj is field or field.isAncestorOf(obj)
        forwards_to_video = obj is self.video or (obj is self._central and self._central._forward)
        if kind in (QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonDblClick):
            if sys.platform != "darwin":
                self._show_cursor()
            if event.button() == Qt.MouseButton.LeftButton:
                field.cancel_mouse_scrub()
                self._central._forward = False
                self.video.finish_pointer_drag()
                self._press_origin = ""
        elif kind in (QEvent.Type.MouseMove, QEvent.Type.MouseButtonRelease):
            if not on_clock and not event.buttons() & (Qt.MouseButton.LeftButton | Qt.MouseButton.MiddleButton):
                field.cancel_mouse_scrub()
            if not forwards_to_video and not event.buttons() & Qt.MouseButton.LeftButton:
                self._central._forward = False
                self.video.finish_pointer_drag()
        elif kind == QEvent.Type.WindowDeactivate and obj is self:
            field.cancel_mouse_scrub()
            self._central._forward = False
            self.video.finish_pointer_drag()
            self._press_origin = ""
            self._show_cursor()

    def _install_hotkeys(self) -> None:
        for shortcut in self._shortcuts:
            shortcut.setEnabled(False)
            shortcut.deleteLater()
        self._shortcuts = []
        handlers = {
            "trim": lambda: self.trim_button.toggle() if self._editable() else None,
            "crop": lambda: self.crop_button.toggle() if self._editable() else None,
            "frame_next": lambda: self.video.frame_step(False),
            "frame_prev": lambda: self.video.frame_step(True),
            "sec_next": lambda: self.video.seek_relative(1.0),
            "sec_prev": lambda: self.video.seek_relative(-1.0),
            "sec5_next": lambda: self.video.seek_relative(5.0),
            "sec5_prev": lambda: self.video.seek_relative(-5.0),
            "play": self.toggle_play,
            "jkl_stop": self._jkl_stop,                                   # T67
            "loop": lambda: self.loop_button.toggle() if self.info is not None else None,
            "fullscreen": self.toggle_fullscreen,                         # T22
            "jump_playhead": self.jump_to_playhead,                       # T50
            "mute": self.toggle_mute,                                     # T66
            "volume_up": lambda: self.change_volume(self.VOLUME_STEP),
            "volume_down": lambda: self.change_volume(-self.VOLUME_STEP),
            "go_start": lambda: self._go_to(start=True),
            "go_end": lambda: self._go_to(start=False),
            "undo": self.undo,
            "redo": self.redo,
            "trim_in": lambda: self.set_in(self._position()),
            "trim_out": lambda: self.set_out(self._position() + self._step(False)),
        }
        for action_id, value in SCALE_HOTKEYS.items():
            handlers[action_id] = lambda v=value: self.set_scale(v) if self._editable() else None
        for action_id, fmt in FORMAT_HOTKEYS.items():                   # T37
            handlers[action_id] = lambda f=fmt: self.set_format(f, explain=True) \
                if self._editable() else None
        self._jkl_keys = {}
        self._mac_layout_hotkeys = {}
        hotkeys = self.config.hotkeys()
        export_settings_key = QKeySequence("E")
        self._mac_menu_hotkeys.pop((int(Qt.Key.Key_E), Qt.KeyboardModifier.NoModifier), None)
        if self._v2_layout and not any(QKeySequence(key) == export_settings_key
                                       for key in hotkeys.values()):
            shortcut = QShortcut(export_settings_key, self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.setAutoRepeat(False)
            shortcut.activated.connect(self._toggle_export_settings)
            self._shortcuts.append(shortcut)
            self._add_mac_hotkey(self._mac_menu_hotkeys, export_settings_key,
                                 self._toggle_export_settings)
        for action_id, key in hotkeys.items():
            if not key:
                continue
            sequence = QKeySequence(key)
            if action_id in self.JKL_HOLD:          # T67: needs the release → eventFilter
                self._jkl_keys[action_id] = sequence
                continue
            self._add_mac_hotkey(self._mac_layout_hotkeys, sequence, handlers[action_id])
            shortcut = QShortcut(sequence, self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(handlers[action_id])
            self._shortcuts.append(shortcut)
        if sys.platform == "darwin":
            # Qt's portable Ctrl denotes Command on macOS.
            minimize = QKeySequence("Ctrl+M")
            if not any(QKeySequence(key) == minimize for key in hotkeys.values()):
                shortcut = QShortcut(minimize, self)
                shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
                shortcut.activated.connect(self._minimize_window)
                self._shortcuts.append(shortcut)
                self._add_mac_hotkey(self._mac_layout_hotkeys, minimize, self._minimize_window)
        # T65: Esc only leaves fullscreen (fields / Settings / Hotkeys handle their own Esc);
        # skipped if the user gave Esc to an action
        if not any(QKeySequence(k) == QKeySequence(ESC_KEY[1])
                   for k in hotkeys.values() if k):
            shortcut = QShortcut(QKeySequence(ESC_KEY[1]), self)
            shortcut.setContext(Qt.ShortcutContext.WindowShortcut)
            shortcut.activated.connect(self._escape)
            self._shortcuts.append(shortcut)
        self._update_tooltips(hotkeys)

    def _minimize_window(self) -> None:
        if not self._fullscreen:
            self.showMinimized()

    def _minimize_from_title(self) -> None:
        if not self._fullscreen:
            self._minimize_window()
        elif self._mac_fs_pending is None:
            self._minimize_after_fullscreen = True
            self._leave_fullscreen(restore_maximized=True)

    def _key_text(self, action_id: str) -> str:
        """Shown key of an action, '' when it has none (menus and tooltips show nothing)."""
        key = self.config.hotkey(action_id)
        return display_key(key) if key else ""

    # B2-2b: at most 2 lines — name + key, then an optional note
    TIPS = {"play_button": ("Play / Pause", "play", ""),
            "loop_button": ("Loop", "loop", ""),
            "trim_button": ("Trim", "trim", "Export only the In-Out range\n(off: the whole file)"),
            "crop_button": ("Crop", "crop", "Drag on the video\nto draw a new frame")}   # even lines

    def _update_tooltips(self, hotkeys: dict[str, str] | None = None) -> None:
        """Show the current shortcuts and the clock's alternate display mode."""
        keys = self.config.hotkeys() if hotkeys is None else hotkeys
        for name, (text, action_id, note) in self.TIPS.items():
            key = keys[action_id]
            getattr(self, name).setToolTip(key_tip(text, display_key(key) if key else "", note))
        other = "Timecode" if self._frames_mode() else "Frames"
        clock_hint = (f"Click clock — {other}\nDrag clock to scrub" if self.time_field.clickable_prefix
                      else f"Ctrl+Click — {other}")
        self.time_field.setToolTip(key_tip("Current time", "", f"{clock_hint}\nType +10 / -10 to step"))

    def _escape(self) -> None:
        if sys.platform == "darwin" and relative_drag.cancel():
            self._press_origin = ""
            return
        if self._v2_layout and self._v2_open_tool is not None:
            self._toggle_v2_tool(self._v2_open_tool)
        elif self._fullscreen:
            self.toggle_fullscreen()

    # ============================================================ JKL (T67)
    # Like YouTube, the same paused or playing: a tap of L / J (< 250 ms) jumps ±10 s;
    # holding plays forward / backward with the speed ramping 2× (2 s) → 4× (1 s) →
    # 8× (0.5 s) → 16×; release → back to what it was: paused stays paused (on the frame
    # on screen), playing plays on at 1×. K = pause. Backward = exact seeks (latest wins);
    # mpv's own backward playback was dropped (F): at the start of a file it stuck the
    # playhead, and long-GOP files stall. Sound only forward up to 2×.
    # Hidden switches: QTC_JKL_HOLD_MS (250), QTC_JKL_TAP_S (10),
    # QTC_JKL_RAMP ("2:900,4:600,8:300,16" = speed:ms, the last one stays).
    JKL_HOLD = ("jkl_back", "jkl_forward")
    JKL_TICK_MS = 40                      # backward by seeks: a new target 25× a second
    JKL_RAMP = "2:900,4:600,8:300,16"
    _jkl: dict | None = None              # holding: the shuttle runs
    _jkl_tap: dict | None = None          # pressed, not yet a hold
    _jkl_keys: dict = {}

    @staticmethod
    def _env_number(name: str, default: float, low: float, high: float) -> float:
        try:
            return max(low, min(high, float(os.environ.get(name, default))))
        except ValueError:
            return default

    @classmethod
    def _jkl_ramp_steps(cls) -> list[tuple[float, int | None]]:
        """[(speed, ms at it)…], the last one without ms (stays while held)."""
        def parse(text: str) -> list[tuple[float, int | None]]:
            steps = []
            for part in text.split(","):
                speed, _, ms = part.strip().partition(":")
                steps.append((max(0.25, min(64.0, float(speed))),
                              max(50, int(float(ms))) if ms else None))
            return steps
        try:
            steps = parse(os.environ.get("QTC_JKL_RAMP", cls.JKL_RAMP))
        except ValueError:
            steps = []
        if not steps:
            steps = parse(cls.JKL_RAMP)
        return [(s, ms) for s, ms in steps[:-1]] + [(steps[-1][0], None)]

    def _jkl_key(self, event, any_mods: bool = False) -> str:
        """The hold action of this key event, or ''. Letters by the physical key too
        (Windows virtual-key = Latin letter on any layout: Д is still L)."""
        def code(k) -> int:
            return int(getattr(k, "value", k))
        keys = {code(event.key())}
        if win_frame.ENABLED:
            vk = event.nativeVirtualKey()
            if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:       # == Qt.Key_0…9 / A…Z
                keys.add(vk)
        elif (physical_key := mac_physical_key(event)) is not None:
            keys.add(physical_key)
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        for action_id, seq in self._jkl_keys.items():
            if seq.count() != 1:
                continue
            combo = seq[0]
            if code(combo.key()) in keys and (any_mods or combo.keyboardModifiers() == mods):
                return action_id
        return ""

    def _jkl_seeking(self) -> bool:
        return self._jkl is not None and self._jkl["mode"] == "seek"

    def _jkl_press(self, action_id: str) -> None:
        if self.info is None or not self.video.has_video:
            return
        was_playing = self.video.playing
        if self._jkl_tap is not None:                 # J ↔ L: the other key takes over
            was_playing = self._jkl_tap["was_playing"]
        if self._jkl is not None:
            was_playing = self._jkl["was_playing"]
            self._jkl_end(resume=False)
        self._jkl_tap = {"action": action_id, "was_playing": was_playing}
        hold = int(self._env_number("QTC_JKL_HOLD_MS", 250, 50, 2000))
        self._jkl_hold_timer().start(hold)

    def _jkl_release(self, action_id: str) -> None:
        tap = self._jkl_tap
        if tap is not None and tap["action"] == action_id:
            self._jkl_hold_timer().stop()
            self._jkl_tap = None
            step = self._env_number("QTC_JKL_TAP_S", 10, 0.1, 600)
            self.video.seek_relative(step if action_id == "jkl_forward" else -step)
            if tap["was_playing"] and not self.video.playing:
                self.video.play()                     # after a J ↔ L switch
        elif self._jkl is not None and self._jkl["action"] == action_id:
            self._jkl_end()

    def _jkl_hold(self) -> None:
        """Held longer than a tap: the shuttle starts."""
        tap, self._jkl_tap = self._jkl_tap, None
        if tap is None or self.info is None or not self.video.has_video:
            return
        backward = tap["action"] == "jkl_back"
        mode = "seek" if backward else "forward"
        steps = self._jkl_ramp_steps()
        self._jkl = {"action": tap["action"], "mode": mode, "speed": steps[0][0],
                     "step": 0, "steps": steps, "was_playing": tap["was_playing"]}
        if mode == "seek":
            self.video.pause()
            self._jkl["pos"] = self._position()
            self._jkl["stamp"] = time.monotonic()
            self._jkl_tick_timer().start()
        else:
            self.video.set_speed(steps[0][0])
            # Native playback already changed rate in place. A second play()
            # would seek back to the keyframe and decode the same GOP again.
            if not (USE_IOSURFACE and self.video.native_video and self.video.playing):
                self.video.play()
        self._jkl_next_step()
        self._jkl_show()

    def _jkl_next_step(self) -> None:
        state = self._jkl
        ms = state["steps"][state["step"]][1]
        if ms is not None:
            self._jkl_ramp_timer().start(ms)

    def _jkl_ramp(self) -> None:
        state = self._jkl
        if state is None or state["step"] + 1 >= len(state["steps"]):
            return
        state["step"] += 1
        state["speed"] = state["steps"][state["step"]][0]
        if state["mode"] != "seek":
            self.video.set_speed(state["speed"])
        self._jkl_next_step()
        self._jkl_show()

    def _jkl_show(self) -> None:
        """Speed toast while held; sound only forward up to 2× (pitch-corrected by mpv)."""
        state = self._jkl
        backward = state["mode"] != "forward"
        self.toast.show_message(f"{'−' if backward else ''}{state['speed']:g}×",
                                action=False, ms=60000)
        self.video.set_mute(self._muted or backward or state["speed"] > 2)

    def _jkl_tick(self) -> None:
        """Backward by seeks: the target runs back in real time × speed; the seek queue
        keeps only the latest target, so a slow decoder skips frames instead of lagging."""
        state = self._jkl
        if state is None or state["mode"] != "seek":
            return
        now = time.monotonic()
        pos = state["pos"] - state["speed"] * (now - state["stamp"])
        state["stamp"] = now
        if self.loop_button.isChecked():
            start, length = self._trim_range()
            if pos < start:
                pos += length                             # like mpv's ab-loop backward
        pos = max(0.0, pos)
        if pos != state["pos"]:                          # at 0 (no loop): nothing to send
            state["pos"] = pos
            if USE_IOSURFACE and self.video.native_video:
                self.video.reverse_preview(pos)
            else:
                self.video.seek(pos, True)

    def _jkl_end(self, resume: bool = True) -> None:
        """Release: the frame on screen stays; it was playing → plays on forward at 1×.
        A press that is still a tap is dropped (focus lost, file change, K)."""
        self._jkl_hold_timer().stop()
        self._jkl_tap = None
        state, self._jkl = self._jkl, None
        if state is None:
            return
        self._jkl_ramp_timer().stop()
        self._jkl_tick_timer().stop()
        self.toast.hide()
        play_on = resume and state["was_playing"]
        forward = state["mode"] != "seek"
        if USE_IOSURFACE and self.video.native_video and forward and self.video.at_end:
            # The audio clock can trail the visible picture by seconds at 16x.
            self.video.pause()
            self.video.set_speed(1.0)
            self.video.set_mute(self._muted)
            return
        # Reverse preview leaves mpv at EOF until we seek to the displayed frame.
        if USE_IOSURFACE and self.video.native_video:
            if self._pin_picture(resume=play_on) is not None:
                self.video.end_shuttle(forward, play_on, self._muted)
                return
        if forward:
            self.video.pause()
        else:
            self.video.drop_pending_seek()
        self.video.set_speed(1.0)
        self.video.set_mute(self._muted)
        if play_on:
            if forward and not self.video.at_end:
                # T118: reset the audio clock before returning from fast playback.
                # T121: let mpv use its position after pause, not Qt's cached position.
                self.video.resume_after_shuttle()
            else:
                self.video.play()

    def _jkl_stop(self) -> None:
        """K: pause, speed back to 1×."""
        if self._jkl is not None:
            self._jkl["was_playing"] = False
        self._jkl_end()
        self.video.pause()

    def _jkl_hold_timer(self) -> QTimer:
        if not hasattr(self, "_jkl_hold_t"):
            self._jkl_hold_t = QTimer(self)
            self._jkl_hold_t.setSingleShot(True)
            self._jkl_hold_t.timeout.connect(self._jkl_hold)
        return self._jkl_hold_t

    def _jkl_ramp_timer(self) -> QTimer:
        if not hasattr(self, "_jkl_ramp_t"):
            self._jkl_ramp_t = QTimer(self)
            self._jkl_ramp_t.setSingleShot(True)
            self._jkl_ramp_t.timeout.connect(self._jkl_ramp)
        return self._jkl_ramp_t

    def _jkl_tick_timer(self) -> QTimer:
        if not hasattr(self, "_jkl_tick_t"):
            self._jkl_tick_t = QTimer(self)
            self._jkl_tick_t.setInterval(self.JKL_TICK_MS)
            self._jkl_tick_t.timeout.connect(self._jkl_tick)
        return self._jkl_tick_t

    # ============================================================ sound (T66)
    VOLUME_STEP = 5

    def _volume(self) -> int:
        try:
            return max(0, min(100, int(float(self.config.get("volume")))))
        except ValueError:
            return 100

    def _set_muted(self, on: bool) -> None:
        self._muted = on
        self._muted_told = True                  # the user knows: no reminder toast
        self.config.set_flag("muted", on)
        self.video.set_mute(on)

    def _remind_muted(self) -> None:
        """Playback started on a muted file with sound: a "Muted" toast, once per file,
        a moment later — not on the way of the first frame."""
        if self._muted and not self._muted_told and self.info is not None \
                and self.info.audio and self._jkl is None:
            self._muted_told = True
            QTimer.singleShot(400, lambda: self.toast.show_message(
                "Muted", action=False, ms=1500) if self._muted and self._jkl is None
                and self.video.playing else None)

    def toggle_mute(self) -> None:
        self._set_muted(not self._muted)
        self.toast.show_message("Muted" if self._muted else f"Volume {self._volume()}%",
                                action=False, ms=1200)

    def change_volume(self, delta: int) -> None:
        """↑/↓ ±5%, 0–100; like macOS keys, a change also unmutes. One toast, updated in place."""
        volume = max(0, min(100, self._volume() + delta))
        self.config.set("volume", str(volume))
        self.video.set_volume(volume)
        if self._muted:
            self._set_muted(False)
        self.toast.show_message(f"Volume {volume}%", action=False, ms=1200)

    # ============================================================== menu
    def _new_menu(self, *, trigger=None, v2_dropdown=False, parent=None) -> QMenu:
        menu = _DropDownMenu(self, trigger) if trigger is not None else QMenu(self)
        if parent is not None:
            parent.destroyed.connect(menu.deleteLater)
        if v2_dropdown:
            menu.setObjectName("V2DropDown")
        menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint
                            | Qt.WindowType.NoDropShadowWindowHint)
        menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        menu._hover = _MenuHover(menu)
        return menu

    @staticmethod
    def _menu_header(menu: QMenu, text: str) -> None:
        header = QWidgetAction(menu)
        label = dim_label(text)
        label.setParent(menu)
        if menu.property("compactMenu"):
            label.setContentsMargins(11, 4, 11, 2)
        else:
            label.setContentsMargins(14, 4, 16, 2)
        header.setDefaultWidget(label)
        menu.addAction(header)

    @staticmethod
    def _menu_choice(menu: QMenu, text: str, checked: bool, callback, enabled: bool = True,
                     hint: str = "", check_column: bool = False, root: QMenu | None = None) -> None:
        action = QWidgetAction(menu)
        action.setDefaultWidget(MenuRow(menu, text, hint, enabled, checked=checked,
                                        callback=callback, check_column=check_column, root=root))
        menu.addAction(action)

    def show_menu(self, pos) -> None:
        menu = self._new_menu(v2_dropdown=self._v2_layout)
        menu.setProperty("compactMenu", self._v2_layout)
        loaded = self.info is not None and self.worker is None

        def row(key: str, enabled: bool = True, title: str = ""):
            default_title, shortcut = MENU_SHORTCUTS[key]
            title = title or default_title
            action = QWidgetAction(menu)
            action.setDefaultWidget(MenuRow(menu, title, display_key(shortcut), enabled,
                                            callback=self._menu_handlers[key]))
            menu.addAction(action)

        def submenu_row(title: str, hint: str, sub: QMenu, enabled: bool = True):
            action = QWidgetAction(menu)
            menu_row = MenuRow(menu, title, hint, enabled, submenu=True)
            action.setDefaultWidget(menu_row)
            action.setEnabled(enabled)
            if enabled:
                action.setMenu(sub)
                menu_row.sub_menu = sub
            menu.addAction(action)

        row("hotkeys")
        row("settings")
        menu.addSeparator()
        row("open", self.worker is None)
        if not self._v2_layout:
            submenu_row("Open Recent", "", self._recent_menu(menu),           # T40
                        enabled=self.worker is None and bool(self._recent()))
        row("copy_frame", self.info is not None)
        row("export", loaded)                                               # T42
        row("export_to", loaded)
        menu.addSeparator()                                                 # T29
        self._menu_header(menu, "View")
        row("fit", self.info is not None, title="Fit Video" if self._v2_layout else "")
        row("actual_size", self.info is not None)
        row("fit_window", self.info is not None and not self._fullscreen,
            title="Fit Window" if self._v2_layout else "")   # T43
        # Toggles name what a click will do (Fullscreen ↔ Exit Fullscreen) — no checkmarks
        self._menu_choice(menu, "Exit Fullscreen" if self._fullscreen else "Fullscreen", False,
                          self.toggle_fullscreen,
                          hint=self._key_text("fullscreen"),
                          check_column=False)
        # T27: names say what a click does
        if not self._v2_layout:
            row("minimize_ui", title="Restore UI" if self._ui_mode == "minimal" else "Minimize UI")
        row("hide_ui", title="Show UI" if self._ui_mode == "hidden" else "Hide UI")
        row("pin", title="Unpin" if self._pinned() else "Pin on Top")      # T45
        if self.info is not None and (self.info.audio or self.info.subtitles):
            # T40a: tracks in submenus (films can carry 20 subtitle tracks); the row shows
            # the current choice. Each row only when the file has such tracks (no sound —
            # no Audio Track and no Mute, as with Subtitles).
            idle = self.worker is None
            menu.addSeparator()
            if self.info.audio:
                audio = self._new_menu(v2_dropdown=self._v2_layout, parent=menu)
                audio.setProperty("compactMenu", self._v2_layout)
                tracks: list[AudioTrack | None] = [*self.info.audio, None]
                for track in tracks:
                    self._menu_choice(audio, track.label() if track else "None",
                                      track == self.audio, lambda t=track: self.set_audio(t),
                                      idle, root=menu)
                submenu_row("Audio Track", _short_track(self.audio), audio)
                # T111: names what a click does (principle 10), key follows remapping
                self._menu_choice(menu, "Unmute" if self._muted else "Mute", False,
                                  self.toggle_mute, hint=self._key_text("mute"))
            if self.info.subtitles:
                subs_menu = self._new_menu(v2_dropdown=self._v2_layout, parent=menu)
                subs_menu.setProperty("compactMenu", self._v2_layout)
                subs: list[SubtitleTrack | None] = [None, *self.info.subtitles]
                for sub in subs:
                    self._menu_choice(subs_menu, sub.label() if sub else "None",
                                      sub == self.subtitle, lambda s=sub: self.set_subtitle(s),
                                      idle, root=menu)
                submenu_row("Subtitles", _short_track(self.subtitle), subs_menu)
        menu.addSeparator()
        row("quit")
        if self._v2_layout:
            menu.setFixedWidth(200)
        else:
            menu.setMinimumWidth(200)
        menu.aboutToHide.connect(menu.deleteLater)
        screen = QApplication.screenAt(pos) or self.screen()
        height = menu.sizeHint().height()
        bounds = screen.availableGeometry()
        if pos.y() + height > bounds.bottom() and pos.y() - height >= bounds.top():
            pos = QPoint(pos.x(), pos.y() - height)
        menu.popup(pos)

    def contextMenuEvent(self, event) -> None:
        self.show_menu(event.globalPos())

    # ====================================================== recent (T40)
    RECENT_SHOWN = 10

    def _set_media_title(self, name: str = "") -> None:
        title = f"{APP_NAME} — {name}" if name else APP_NAME
        if self._expanded_caption:
            self.setAccessibleName(title)
            if hasattr(self, "title_strip"):
                self.title_strip.title.setText(title)
        else:
            self.setWindowTitle(title)

    def _sync_window_recents(self) -> None:
        if not self._v2_layout:
            return
        has_recents = bool(self._recent())
        if self.info is not None:
            sequence = self.info.sequence
            title = sequence.display_name if sequence else self.source.name
        else:
            title = "Open Recents"
        self._window_title.set_title(title, has_recents, self.worker is None, empty=self.info is None)

    def _show_window_recents(self) -> None:
        if self.worker is not None or not self._recent():
            self._sync_window_recents()
            return
        anchor = self._window_title
        trigger = anchor.trigger
        menu = self._recent_menu(trigger=trigger)
        theme.set_flag(trigger, "popupOpen", True)
        try:
            menu.exec(anchor.mapToGlobal(QPoint((anchor.width() - menu.sizeHint().width()) // 2,
                                                anchor.height())))
        finally:
            theme.set_flag(trigger, "popupOpen", False)
            self._sync_v2_button_hover()
            menu.deleteLater()

    def _recent(self) -> list[Path]:
        """Recent files, newest first, without the open one."""
        current = self.source
        items = [Path(p) for p in self.config.recent()]
        return [p for p in items if current is None or not same_path(p, current)][:self.RECENT_SHOWN]

    def _recent_menu(self, root: QMenu | None = None, *, trigger=None) -> QMenu:
        sub = self._new_menu(trigger=trigger, v2_dropdown=self._v2_layout, parent=root)
        if self._v2_layout:
            # The popup must own the hint. On Windows a hint owned by the
            # main window can raise that window over a still-active menu.
            sub._recent_tooltip = _V2ToolTip(sub)

        def show_folder(path: Path) -> None:
            sub.close()
            if root is not None:
                root.close()
            self._reveal_file(path)

        metrics = QFontMetrics(self.font())
        shortcut = display_key(MENU_SHORTCUTS["open_recent"][1])
        columns = (190, min(245, max(120, self.width() - 370))) if self._v2_layout else None
        actions: dict[Path, QWidgetAction] = {}

        def remove(path: Path) -> None:
            action = actions.pop(path, None)
            if action is None:
                return
            self.config.remove_recent(str(path))
            if self._v2_layout:
                sub._recent_tooltip.dismiss()
            sub._hover._set(None)
            items = self._recent()
            if not items:
                sub.close()
                if root is not None:
                    root.close()
            sub.removeAction(action)
            action.deleteLater()
            if items:
                for i, remaining in enumerate(items):
                    if remaining not in actions:
                        add_row(remaining, shortcut if i == 0 else "")
                actions[items[0]].defaultWidget().set_recent_shortcut(shortcut)
                sub.resize(sub.sizeHint())
                sub._hover.tick()
            self._sync_window_recents()

        def queue_remove(path: Path) -> None:
            QTimer.singleShot(0, sub, lambda: remove(path))

        def add_row(path: Path, hint: str) -> None:
            folder = metrics.elidedText(str(path.parent), Qt.TextElideMode.ElideMiddle,
                                        columns[1] if columns else 260)
            name = metrics.elidedText(path.name, Qt.TextElideMode.ElideMiddle, 190) \
                if self._v2_layout else path.name
            action = QWidgetAction(sub)
            row = MenuRow(sub, name, hint,
                          callback=lambda: self.open_recent(path),
                          sub=folder, root=root,
                          remove_callback=lambda: queue_remove(path),
                          recent_columns=columns, folder_callback=lambda: show_folder(path))
            action.setDefaultWidget(row)
            if self._v2_layout:
                row.setToolTip(str(path))
            actions[path] = action
            sub.addAction(action)

        for i, path in enumerate(self._recent()):
            add_row(path, shortcut if i == 0 else "")
        return sub

    def open_recent(self, path: Path | None = None) -> None:
        """Ctrl+Shift+O opens the top one — the previous file, so pressing it again
        switches between the last two."""
        if self.worker is not None:
            return
        if path is None:
            items = self._recent()
            if not items:
                return
            path = items[0]
        if not path.exists():
            self.config.remove_recent(str(path))
            self._sync_window_recents()
            self.toast.show_message(f"File not found: {path.name}", action=False, error=True,
                                    ms=4000)
            return
        self.open_path(path)

    # ============================================================= files
    def open_dialog(self) -> None:
        if self.worker is not None:
            return
        start = str(self.source.parent) if self.source else ""
        filename, _ = QFileDialog.getOpenFileName(self, "Open Video", start, VIDEO_FILTER)
        if filename:
            self.open_path(Path(filename))

    def _preload_sequence_url(self) -> str | None:
        """T96: the mf:// list of the sequence being probed, None while the thread is still
        listing it or when it has gaps (their black frame comes from the probe)."""
        probe = self._probe
        sequence = probe.sequence if probe is not None else None
        if sequence is None or probe.is_cloud() or any(f is None for f in sequence.files):
            return None
        frames = mpv_list(sequence)
        self._preload_list = (sequence, frames)
        startup_log.mark(f"sequence preload: {len(sequence.files)} frames listed")
        return f"mf://@{frames}"

    def open_path(self, path: Path, probe=None) -> None:
        """`probe` (E2, 55c): an ffprobe already running in a thread (`backend.Probe`)."""
        if self.worker is not None:
            return
        if (USE_IOSURFACE and self.info is not None and self.audio is not None
                and self.video.can_early_audio_fade()):
            # Finish the outgoing CoreAudio PCM envelope before ffprobe or UI work.
            def open_after_fade() -> bool:
                token = self.video._audio_swap
                self._early_audio_token = token
                try:
                    self._open_path_now(path, probe)
                    return self._early_audio_token is None
                finally:
                    if self._early_audio_token is token:
                        self._early_audio_token = None
            self.video.fade_for_replacement(open_after_fade, outgoing_audio=True)
            return
        self._open_path_now(path, probe)

    @staticmethod
    def _format_open_error(exc: BaseException, path: Path) -> str:
        if isinstance(exc, subprocess.TimeoutExpired):
            return f"Timed out after {int(exc.timeout)} s while opening {path.name}."
        return str(exc)

    def _cancel_pending_open(self) -> None:
        if self._pending_open_timer is not None:
            self._pending_open_timer.stop()
        pending, self._pending_open = self._pending_open, None
        self._pending_open_fmt = None
        if pending is not None:
            pending[1].cancel()
            if self.toast.isVisible() and self._toast_path is None:
                self.toast.hide()

    def _wait_for_cloud_probe(self, path: Path, probe: Probe | None) -> None:
        # T151: Windows online-only cloud files (Dropbox/OneDrive) hydrate when ffprobe
        # reads them. Keep the window responsive while waiting without the 30 s cap.
        active = probe if probe is not None else Probe(path)
        self._pending_open = (path, active)
        self._toast_path = None
        self.toast.show_message(f"Downloading {path.name}…", action=False, ms=600_000)
        if self._pending_open_timer is None:
            self._pending_open_timer = QTimer(self)
            self._pending_open_timer.setInterval(50)
            self._pending_open_timer.timeout.connect(self._poll_cloud_probe)
        self._pending_open_timer.start()

    def _poll_cloud_probe(self) -> None:
        pending = self._pending_open
        if pending is None:
            if self._pending_open_timer is not None:
                self._pending_open_timer.stop()
            return
        path, probe = pending
        if not probe.done():
            return
        self._pending_open_timer.stop()
        self._pending_open = None
        pending_fmt, self._pending_open_fmt = self._pending_open_fmt, None
        if self.toast.isVisible() and self._toast_path is None:
            self.toast.hide()
        if self.worker is not None:
            return
        try:
            info = probe.result()
            startup_log.mark("ffprobe result taken (cloud thread)")
            if info.sequence is not None and abs(info.fps - self._sequence_fps()) > 0.0005:
                info = with_fps(info, self._sequence_fps())
        except Exception as exc:
            startup_log.finish(f"open failed: {exc}")
            self.video.cancel_preload()
            self._error("Could not open video", self._format_open_error(exc, path))
            return
        self._open_info(path, info)
        if pending_fmt is not None:
            self.set_format(pending_fmt)

    def _open_path_now(self, path: Path, probe=None) -> None:
        if self.worker is not None:
            return
        self._cancel_pending_open()
        self._jkl_end()
        path = path.expanduser().resolve()
        if probe is not None:
            # Preserve sticky cloud-wait state even if the OS cleared the flag mid-probe,
            # and cover mixed-availability sequences whose first frame is cloud-only.
            if probe.wait_cloud_known() and not probe.done():
                self._wait_for_cloud_probe(path, probe)
                return
        elif is_image(path):
            sequence = find_sequence(path)
            startup_log.mark(f"sequence found: {len(sequence.files)} frames")
            if (early_probe.is_cloud_placeholder(path)
                    or early_probe.is_cloud_placeholder(sequence.first_file)):
                self._wait_for_cloud_probe(path, Probe(path, sequence=sequence, cloud=True))
                return
            try:
                info = probe_sequence(sequence, self._sequence_fps(), cloud=False)
                startup_log.mark("ffprobe done (sequence)")
            except Exception as exc:
                startup_log.finish(f"open failed: {exc}")
                self.video.cancel_preload()
                self._error("Could not open video", self._format_open_error(exc, path))
                return
            self._open_info(path, info)
            return
        elif early_probe.is_cloud_placeholder(path):
            self._wait_for_cloud_probe(path, Probe(path, cloud=True))
            return
        try:
            if probe is not None:
                info = probe.result()
                startup_log.mark("ffprobe result taken (thread)")
                if info.sequence is not None and abs(info.fps - self._sequence_fps()) > 0.0005:
                    info = with_fps(info, self._sequence_fps())   # the thread probes at 25
            else:
                startup_log.mark("ffprobe start")
                info = probe_media(path, cloud=False)
                startup_log.mark("ffprobe done")
        except Exception as exc:
            startup_log.finish(f"open failed: {exc}")
            self.video.cancel_preload()                          # E2: it would keep playing
            self._error("Could not open video", self._format_open_error(exc, path))
            return
        self._open_info(path, info)

    def _open_info(self, path: Path, info: MediaInfo, keep: dict | None = None) -> None:
        if keep is None and self._early_audio_token is not None:
            token, self._early_audio_token = self._early_audio_token, None
            if token is self.video._audio_swap:
                if not self._apply_open_info(path, info, keep):
                    self.video._finish_audio_swap(token)
            return
        if USE_D3D11:
            self.video.prepare_file_replacement(
                lambda image: self._apply_open_info(path, info, keep, image))
        elif USE_IOSURFACE and self.info is not None and keep is None:
            self.video.fade_for_replacement(
                lambda: self._apply_open_info(path, info, keep), outgoing_audio=self.audio is not None)
        else:
            self._apply_open_info(path, info, keep)

    def _apply_open_info(self, path: Path, info: MediaInfo, keep: dict | None,
                         replacement_image: QImage | None = None) -> bool:
        """Load a probed file or sequence. `keep` (T36 fps change) restores trim, crop and
        the frame instead of the clean state."""
        if self.worker is not None:
            return False
        self.video.finish_trackpad_swipe()
        sequence = info.sequence
        if sequence is not None:
            path = sequence.first_file if keep is None else path

        self.source, self.info = path, info
        if self._update_button is not None:
            self._update_button.hide()
        if keep is None:
            self._muted_told = False             # a new file: remind once again
        if sequence is not None:
            if self._mpv_list is not None:
                self._remove(self._mpv_list)
            preloaded, self._preload_list = self._preload_list, None
            if keep is None and preloaded is not None and preloaded[0].files == sequence.files \
                    and sequence.placeholder is None:
                self._mpv_list = preloaded[1]                              # T96: same list
                startup_log.mark("sequence: preloaded frame list kept")
            else:
                if preloaded is not None:
                    self._remove(preloaded[1])
                self._mpv_list = mpv_list(sequence)
                startup_log.mark("sequence: mpv frame list written")   # E4 (T99)
            url: Path | str = f"mf://@{self._mpv_list}"
        else:
            url = path
        self.audio = info.default_audio()
        self.subtitle = None
        self._edge_return = None
        self._crop_drag_preview = False
        if self._v2_layout:
            self._v2_open_tool = None
        self.trim_in, self.trim_out = 0.0, info.duration
        self._set_checked(self.trim_button, False)
        self.fps_out = None
        self.crop = QRect(0, 0, info.width, info.height)
        self._set_checked(self.crop_button, False)
        self.video.set_crop(self.crop)
        autoplay = self.config.flag("autoplay") if keep is None else keep["playing"]
        self.video.load(url, (info.width, info.height),
                        self.audio.number if self.audio else None, None,
                        autoplay=autoplay,                                 # T35
                        frame_duration=info.frame_duration,
                        sequence_fps=info.fps if sequence is not None else None,
                        decoder=decoder_options(info),                      # E4
                        replacement_image=replacement_image,
                        **({"media_info": info} if USE_IOSURFACE else {}))
        startup_log.mark("video.load returned")
        if keep is None:
            start_format = self.config.start_format()                      # T25
            self.fmt = start_format if start_format in FORMATS else "mp4"
            if self.fmt == "copy" and sequence is not None:
                self.fmt = "mp4"                     # T36: frames have no "original" to copy
            if self._v2_layout:
                mode = self.config.start_scale()
                width = self.config.custom_width() if mode == "W" else None
                self.set_scale(SCALE_PRESETS.get(mode, 1.0), width=width)
        self.timeline.set_duration(info.duration, info.frame_duration)   # also resets zoom
        self.timeline.set_frame_offset(self._frame_offset())             # T47
        self.timeline.set_frames_mode(self.config.flag("frames_mode"))
        if self._v2_layout:
            self._fit_current_time()
        self._last_dims = None

        name = sequence.display_name if sequence is not None else path.name
        self._set_media_title(name)                                         # T23: name only
        self._show_times()
        self._show_crop()
        self._show_fps()
        self._show_format()
        self.config.push_recent(str(path))                                 # T40
        self._update_enabled()
        self._update_loop()
        self._history_reset()                                              # T32
        self.video.setFocus()
        if keep is not None:
            self._restore_kept(keep)
        elif sequence is not None and sequence.missing():
            self.toast.show_message(f"Missing frames: {format_ranges(sequence.missing())}",
                                    action=False, ms=6000)
        startup_log.mark("UI filled for the file")
        return True

    def set_audio(self, track: AudioTrack | None) -> None:
        self.audio = track
        self.video.set_audio(track.number if track else None)

    def set_subtitle(self, track: SubtitleTrack | None) -> None:
        """Preview only; Copy → MKV exports just this track (None → no subtitles)."""
        self.subtitle = track
        self.video.set_subtitle(track.number if track else None)

    # ========================================================== playback
    def _position(self) -> float:
        position = self.video.time_pos
        return position if position is not None else self.timeline.position

    def toggle_play(self) -> None:
        self.video.toggle_pause()

    def _sync_play(self) -> None:
        playing = self.video.playing
        self.play_button.setChecked(playing)
        if playing and self._muted and not self._muted_told:
            self._remind_muted()

    def _poll(self) -> None:
        if perf_log.ENABLED:
            started = time.perf_counter()
            self._poll_inner()
            spent = (time.perf_counter() - started) * 1000
            if spent > 2:
                perf_log.log(f"poll   {spent:6.2f} ms")
            return
        self._poll_inner()

    def _finish_fullscreen_field_scrub(self) -> None:
        field, self._fullscreen_scrub_field = self._fullscreen_scrub_field, None
        field.cancel_mouse_scrub()
        if self._press_origin == "panel":
            self._press_origin = ""

    def _sync_fullscreen_overlay_cursor(self) -> None:
        mac = self._mac_fullscreen_observer
        if (not self._fullscreen or not mac or self._mac_fs_pending is not None
                or not self.isActiveWindow() or QApplication.activePopupWidget() is not None
                or self._window_drag_button is not None):
            return
        override = QApplication.overrideCursor()
        field = self._fullscreen_scrub_field
        if field is not None and field._scrubbing and override is not None:
            # AppKit can replace the horizontal override with its video tracking cursor.
            mac.sync_overlay_cursor(override.shape().name)
            return
        if override is not None:
            return
        pos = QCursor.pos()
        widget = self.childAt(self.mapFromGlobal(pos))
        timeline = self.timeline
        if widget is timeline or QWidget.mouseGrabber() is timeline:
            shape = timeline.sync_fullscreen_cursor(timeline.mapFromGlobal(pos), QApplication.queryKeyboardModifiers())
        elif widget is not None and self._in_bottom_panel(widget):
            shape = widget.cursor().shape()
        else:
            return
        mac.sync_overlay_cursor(shape.name)

    def _poll_inner(self) -> None:
        if self._minimize_after_fullscreen and self._mac_fs_pending is None:
            self._minimize_after_fullscreen = False
            self._minimize_window()
        if self._window_drag_button is not None and self._mac_fullscreen_observer is not None:
            self._poll_mac_window_drag()
        if not (fs_trace.DIRECT and self._mac_fs_pending is not None):
            self._update_overlay()
        if (USE_IOSURFACE and self._mac_fullscreen_observer is not None
                and self._mac_fs_pending is None and self.isActiveWindow()
                and self._window_drag_button is None
                and QApplication.activePopupWidget() is None
                and (self.video._press is not None
                     or (self.video.edge_crop and self.video.crop_editable))):
            buttons = self._mac_fullscreen_observer.mouse_buttons_down()
            pos = QCursor.pos()
            over_canvas = self.childAt(self.mapFromGlobal(pos)) is self.video
            self.video.sync_layer_pointer(pos, over_canvas, primary_down=bool(buttons & 1),
                                          middle_down=bool(buttons & 4))
        if USE_IOSURFACE and self._fullscreen:
            if self._fullscreen_scrub_field is not None and self._mac_fullscreen_observer is not None:
                if not self._mac_fullscreen_observer.mouse_buttons_down() & 5:
                    self._finish_fullscreen_field_scrub()
            self._sync_fullscreen_overlay_cursor()
        self._sync_play()
        if sys.platform == "darwin" and self.isMinimized() and self._mac_can_suspend_poll():
            # Finish this tick, including pointer cleanup. mpv continues independently.
            self._mac_poll_suspended = True
            self.poll.stop()
        if self._v2_layout:
            if sys.platform == "darwin":
                self._sync_mac_button_hover(polling=True)
                if USE_IOSURFACE:
                    self._sync_mac_timeline_hover()
            else:
                self._sync_v2_button_hover()
            lights = self._window_title._caption_lights
            if lights is not None:
                lights.sync_hover()
        if self.info is None:
            return
        position = self.video.time_pos
        if position is None:
            return
        if self.timeline.is_dragging() or self._video_scrub \
                or (self.video.seek_busy() and not self._jkl_seeking()):
            # The playhead follows the mouse / the requested target, not mpv: while a
            # seek runs, mpv still reports the old position (made ⌛ scrub jitter, 4.1.1).
            return
        if time.monotonic() < self._hold_until:
            # mpv still reports the pre-seek position for a moment — don't jump back.
            if abs(position - self._hold_target) > self._step(False) * 1.5:
                return
            self._hold_until = 0.0
        self.timeline.set_position(position)
        if not self.time_field.is_busy():
            text = self._fmt(position)
            if sys.platform != "darwin" or self.time_field.text() != text or self.time_field._value != text:
                self.time_field.setText(text)
        dims = self.video.display_size()
        if dims != self._last_dims:
            self._last_dims = dims
            self.video.update()

    # ========================================================== timeline
    def _timeline_seek(self, t: float, final: bool) -> None:
        """Playhead/time field follow every move; mpv seeks through its queue
        (one in flight, latest wins — never waits in the GUI thread); release → exact."""
        if final and self._kf_drag and USE_IOSURFACE and self.video.native_video:
            picture = self._pin_picture()
            if picture is None:
                self._kf_drag = False
            else:
                t = picture
                self.video._queue_seek((t, True))
        t = self._snap(t)
        self.timeline.show_position(t)
        self.time_field.setText(self._fmt(t))
        if final and perf_log.ENABLED:
            perf_log.log(f"final  frame {self._frame_no(t)}")
        if final:
            self._exact_timer.stop()
            if self._scrub_active:
                self._scrub_active = False
                self.video.set_scrub_mode(False)
            keyframes, self._kf_drag = self._kf_drag, False
            self._scrub_t = None
            resume, self._scrub_resume = self._scrub_resume, False
            if keyframes:
                # T18: the frame found by eye stays — playhead/⌛ follow the picture
                # (the poll syncs them once the last seek has landed), no exact jump.
                self._hold_until = 0.0
                self._follow_picture()
            else:
                self.video.seek(t, True)        # skipped if mpv is already on that frame
                self._hold_target, self._hold_until = t, time.monotonic() + 0.5
                self._nudge_target, self._nudge_stamp = t, time.monotonic()
            if resume:
                self.video.resume_after_seek()   # T115: one audio start from the final frame
            return
        exact = self._exact_scrub()
        if not self._scrub_active:
            self._scrub_active = True
            if self.video.playing:
                # T115 (like Premiere / Resolve): silent picture scrub while dragging,
                # playback resumes once from the released frame.
                self._scrub_resume = True
                self.video.pause()
            if not self.info.intra_only:     # lighter decoding only helps H.264/HEVC
                self.video.set_scrub_mode(True)
        moved = self._scrub_t is None or abs(t - self._scrub_t) >= self._step(False) / 2
        self._scrub_t = t
        if not moved:          # jitter under a frame: keep the rest timer running
            return
        if perf_log.ENABLED:
            perf_log.log(f"drag   frame {self._frame_no(t)} {'exact' if exact else 'kf'}")
        self.video.seek(t, exact)
        if not exact:
            self._kf_drag = True
            self._exact_timer.start()     # T18: at rest the playhead moves to the picture
        else:
            # an exact seek shows the playhead's frame: release seeks exactly (no T18 follow)
            self._kf_drag = False
            self._exact_timer.stop()

    # T100: exact canvas scrub relative to the current playhead.
    def _video_scrub_begin(self) -> None:
        if self.info is None:
            return
        self._video_scrub = True
        self._video_scrub_target = self._snap(self.timeline.position)
        self._video_scrub_t = None

    def _video_scrub_move(self, steps: int, coarse: bool) -> None:
        if not self._video_scrub:
            return
        self._video_scrub_target += steps * self._step(coarse)
        t = max(0.0, min(self.info.duration, self._video_scrub_target))
        if self._video_scrub_t is not None and abs(t - self._video_scrub_t) < 1e-9:
            return
        self._video_scrub_t = t
        self._timeline_seek(t, False)

    def _video_scrub_end(self) -> None:
        if not self._video_scrub:
            return
        t = self._video_scrub_t
        if t is not None:
            self._timeline_seek(t, True)
        self._video_scrub = False

    def _exact_scrub(self) -> bool:
        """T9 / 1b: keyframe seeks are fastest across the whole file, but zoomed in the
        whole drag fits between two keyframes (every 2–10 s in films) and the picture
        wouldn't change — there, seek exactly (the queue keeps the UI smooth)."""
        if self.info.intra_only or self.timeline.fine or self._video_scrub:   # Alt / T100: exact
            return True
        span = self.timeline.view_end - self.timeline.view_start
        frames_per_px = span / self._step(False) / max(1, self.timeline.width())
        return frames_per_px <= EXACT_SCRUB_FRAMES_PER_PX

    def _frame_no(self, t: float) -> int:
        return int(round(t / self._step(False)))

    def _follow_picture(self) -> None:
        """Playhead and ⌛ jump to the frame mpv shows (keyframe scrub)."""
        if self.video.seek_busy():
            QTimer.singleShot(30, self._follow_picture)
            return
        position = self.video.time_pos
        if position is None:
            return
        self.timeline.show_position(position)
        self.time_field.setText(self._fmt(position))
        self._nudge_target, self._nudge_stamp = position, time.monotonic()

    def _pin_picture(self, resume=False):
        picture = self.video.pin_picture(resume)
        if picture is not None:
            self.timeline.show_position(picture)
            self.time_field.setText(self._fmt(picture))
            self._nudge_target, self._nudge_stamp = picture, time.monotonic()
        return picture

    def _scrub_rest(self) -> None:
        if USE_IOSURFACE and self.video.native_video and self._kf_drag and self._scrub_active:
            self._pin_picture()
            return
        if self._scrub_t is not None and self.timeline.is_dragging():
            self._follow_picture()

    # ============================================================== trim
    def _editable(self) -> bool:
        return self.info is not None and self.worker is None

    def _set_checked(self, button_, checked: bool) -> None:
        """Programmatic toggle: no capture/reset (T31), no history step."""
        self._quiet = True
        try:
            button_.setChecked(checked)
        finally:
            self._quiet = False

    def _visible_range(self) -> tuple[float, float]:
        """T31: what the timeline shows (zoomed → the visible window, else the whole file)."""
        tl = self.timeline
        return self._snap(tl.view_start), self._snap(tl.view_end)

    def _trim_toggled(self, checked: bool) -> None:
        if self.info is not None and not self._quiet:
            self._history_flush(trim_on=not checked)
            # T31: off → reset; on → take exactly what is visible (the view doesn't move)
            if checked:
                self.trim_in, self.trim_out = self._visible_range()
            else:
                self.trim_in, self.trim_out = 0.0, self.info.duration
            self._show_times()
            self._history_commit()
        self.timeline.set_trim_enabled(checked and self.info is not None)
        self._show_times()
        self._update_loop()

    def _activate_trim(self) -> None:
        if self._editable():
            self.trim_button.setChecked(True)

    def _enable_trim(self) -> None:
        """Turn Trim on before editing an edge: captures the visible window (T31)."""
        if not self.trim_button.isChecked():
            self._set_checked(self.trim_button, True)
            self.trim_in, self.trim_out = self._visible_range()
            self.timeline.set_trim_enabled(True)
        if self._v2_layout:
            self._place_v2_tools()

    def set_in(self, value: float, step: bool = True) -> None:
        if not self._editable():
            return
        if step:
            self._history_flush()
        self._enable_trim()
        value = self._snap(value)
        if value >= self.trim_out:
            self.trim_out = self.info.duration
        self.trim_in = value
        self._show_times()
        if step:
            self._history_commit()

    def set_out(self, value: float, step: bool = True) -> None:
        if not self._editable():
            return
        if step:
            self._history_flush()
        self._enable_trim()
        value = min(self.info.duration, self._snap(value))    # Out = boundary after its frame
        if value <= self.trim_in:
            self.trim_in = 0.0
        self.trim_out = value
        self._show_times()
        if step:
            self._history_commit()

    def _inactive_trim_drag(self, edge: str, value: float, final: bool) -> None:
        if not self._editable():
            if final:
                self.timeline.trim_preview = None
                self._end_edge_preview()
                self._show_times()
                self._place_v2_tools()
            return
        start, end = self._visible_range()
        value = self._snap(value)
        if edge == "in":
            start, end = value, end if value < end else self.info.duration
        else:
            start, end = start if value > start else 0.0, value
        last_frame = max(start, end - self._step(False))
        if not final:
            first_preview = self.timeline.trim_preview is None
            self.timeline.trim_preview = (start, end)
            self._show_trim_values(start, last_frame, max(self.info.frame_duration, end - start))
            self._edge_preview(start if edge == "in" else last_frame, False)
            if first_preview:
                self._place_v2_tools()
            return
        self.timeline.trim_preview = None
        self._end_edge_preview()
        changed = (self._frame_no(start) != 0
                   or self._frame_no(end) != self._frame_no(self.info.duration))
        if changed:
            self._history_flush()
            self.trim_in, self.trim_out = start, end
            self._set_checked(self.trim_button, True)
            self._history_commit()
        else:
            self._show_times()
        self._place_v2_tools()

    def _range_moved(self, t_in: float, final: bool) -> None:
        """T51: Ctrl+Drag on the timeline moves Trim as a whole (length kept, stops at
        the file edge); the picture shows the In frame, release → back (T8)."""
        if not self._editable():
            return
        length = self.trim_out - self.trim_in
        t_in = self._snap(max(0.0, min(self.info.duration - length, t_in)))
        if t_in + length > self.info.duration + 1e-9:
            t_in = self._snap(t_in - self._step(False))
        self.trim_in, self.trim_out = t_in, min(self.info.duration, t_in + length)
        self._show_times()
        self._edge_preview(self.trim_in, final)

    def _time_committed(self, field: Field, text: str, is_in: bool) -> None:
        if self.info is None:
            return
        current = self.trim_in if is_in else self._out_frame()   # T102: "+10" from here
        self._enable_trim()
        value = self._parse(text, base=current)
        frame = self._step(False)
        # Out is typed as its last frame (AE: In 0, Out 24 = 25 frames); inside, Out is
        # the boundary after that frame
        other_ok = value is not None and (
            value < self.trim_out if is_in else value > self.trim_in - frame / 2
        )
        if value is None or value > self.info.duration - frame / 2 or not other_ok:
            field.set_error(True)
            return
        value = min(self.info.duration, self._snap(value))
        field.set_error(False)
        if is_in:
            self.trim_in = value
        else:
            self.trim_out = min(self.info.duration, value + frame)
        self._enable_trim()
        self._show_times()
        self._show_at(value if is_in else self._out_frame())
        self._history_commit()

    def _snap(self, t: float) -> float:
        """Nearest frame start — the playhead, trim edges and seeks sit on frames, so
        the picture always matches the playhead (no shift after stopping)."""
        if self.info is None:
            return t
        fd = self._step(False)
        return max(0.0, min(self.info.duration, round(t / fd) * fd))

    def _step(self, coarse: bool) -> float:
        frame = self.info.frame_duration if self.info and self.info.frame_duration else 1 / 30
        if coarse:
            return 10 * frame if self._frames_mode() else 1.0      # T39: Shift = 10 frames
        return frame

    def _nudge_trim(self, is_in: bool, steps: int, coarse: bool) -> None:
        if self.info is None:
            return
        frame = self._step(False)
        delta = steps * self._step(coarse)
        self._enable_trim()
        if is_in:
            self.trim_in = max(0.0, min(self.trim_in + delta, self.trim_out - frame))
            target = self.trim_in
        else:
            self.trim_out = max(self.trim_in + frame, min(self.trim_out + delta, self.info.duration))
            target = self._out_frame()
        self._enable_trim()
        self._show_times()
        self._show_at(target)

    def _tab_from(self, field: Field, backward: bool) -> None:
        """12.24: apply the field (as clicking elsewhere does), then edit the next one."""
        fields = self._tab_fields
        i = fields.index(field)
        for _ in range(len(fields)):
            i = (i + (-1 if backward else 1)) % len(fields)
            nxt = fields[i]
            if nxt.edit.isEnabled() and nxt.isVisible():
                break
        else:
            return
        field.edit.clearFocus()          # editingFinished → committed
        nxt.edit.setFocus(Qt.FocusReason.TabFocusReason)

    def _out_frame(self) -> float:
        """The last frame inside the trim range (Out itself is the boundary after it)."""
        return max(self.trim_in, self.trim_out - self._step(False))

    def _show_at(self, t: float) -> None:
        """Move the playhead/⌛ to t at once and seek there (mpv catches up)."""
        t = self._snap(t)
        self.timeline.show_position(t)
        self.time_field.setText(self._fmt(t))
        self.video.seek(t, True)
        now = time.monotonic()
        self._hold_target, self._hold_until = t, now + 0.5
        self._nudge_target, self._nudge_stamp = t, now

    # T8: while an In/Out edge is dragged with the mouse (timeline edge or field
    # scrub) the playhead shows the edge; on release it returns where it was.
    # Discrete changes (typing, arrows, wheel) move the playhead to the edge and stay.
    def _begin_edge_preview(self) -> None:
        if self._edge_return is None and self.info is not None:
            self.video.pause()
            self._edge_return = self.timeline.position

    def _edge_preview(self, t: float, final: bool) -> None:
        if final:
            self._end_edge_preview()
            return
        self._begin_edge_preview()
        self._show_at(t)

    def _end_edge_preview(self) -> None:
        if self._edge_return is None:
            return
        t, self._edge_return = self._edge_return, None
        self._show_at(t)

    def _nudge_position(self, steps: int, coarse: bool) -> None:
        if self.info is None:
            return
        self.video.pause()
        now = time.monotonic()
        # mpv reports the new position with a delay — chain fast steps from the last target.
        chain = now - self._nudge_stamp < 0.6 or self.video.seek_busy()
        base = self._nudge_target if chain else self._position()
        position = self._snap(base + steps * self._step(coarse))
        self._nudge_target, self._nudge_stamp = position, now
        self._hold_target, self._hold_until = position, now + 0.5
        self.timeline.set_position(position)
        self.time_field.setText(self._fmt(position))
        self.video.seek(position)

    def _time_field_committed(self, text: str) -> None:
        if self.info is None:
            return
        value = self._parse(text, base=self._snap(self.timeline.position))   # T102: "+10"
        if value is None or value > self.info.duration:
            self.time_field.set_error(True)
            return
        self.time_field.set_error(False)
        value = self._snap(value)
        self.time_field.setText(self._fmt(value))
        self._nudge_target, self._nudge_stamp = value, time.monotonic()
        self.video.seek(value)

    def _show_trim_values(self, start: float, last_frame: float, length: float) -> None:
        self.in_field.setText(self._fmt(start))
        self.out_field.setText(self._fmt(last_frame))
        self.d_field.setText(self._fmt_length(length) if self.info is not None else self._fmt(0.0))
        for field in (self.in_field, self.out_field, self.d_field):
            field.set_error(False)

    def _show_times(self) -> None:
        self._show_trim_values(self.trim_in, self._out_frame(), self._trim_range()[1] if self.info else 0.0)
        self.timeline.set_range(self.trim_in, self.trim_out)
        if self.loop_button.isChecked():
            self._update_loop()
        self._history_touch()

    # ------------------------------------------------- Duration (T39)
    def _set_duration(self, length: float) -> None:
        """D edits move Out; In stays. Length = what's exported = Out − In (Out is the
        boundary after the last frame; the Out field shows that last frame, as AE does)."""
        if not self._editable():
            return
        if not self.trim_button.isChecked():
            self._enable_trim()
            self.trim_in = self._snap(self.timeline.position)    # D with Trim off: from the playhead
        frame = self._step(False)
        length = max(frame, length)
        self.trim_out = min(self.info.duration, self._snap(self.trim_in + length))
        self._show_times()
        self._show_at(self._out_frame())

    def _duration_committed(self, text: str) -> None:
        if self.info is None:
            return
        value = self._parse(text, length=True, base=self._trim_range()[1])   # T102: "+10"
        if value is None or value <= 0:
            self.d_field.set_error(True)
            return
        self._history_flush()
        self._set_duration(value)
        self._history_commit()

    def _nudge_duration(self, steps: int, coarse: bool) -> None:
        if self.info is None:
            return
        self._set_duration(self._trim_range()[1] + steps * self._step(coarse))

    # --------------------------------------------- frames mode (T39)
    def _frames_mode(self) -> bool:
        return self.config.flag("frames_mode")

    def toggle_frames_mode(self) -> None:
        self.config.set_flag("frames_mode", not self._frames_mode())
        self.timeline.set_frames_mode(self._frames_mode())
        self._show_times()
        self.time_field.setText(self._fmt(self.timeline.position))
        self._update_tooltips()                                          # T105

    def _reset_time_caret(self) -> None:
        edit = self.time_field.edit
        if not edit.hasFocus():
            edit.setCursorPosition(0)

    def _fit_current_time(self) -> None:
        # The line edit scrolls to the caret if the value overflows, even left-aligned.
        # Reserve the widest run of digits for this media once, before any scrubbing.
        field = self.time_field
        field.edit.ensurePolished()
        metrics = field.edit.fontMetrics()
        widest_digit = max(map(metrics.horizontalAdvance, "0123456789"))
        sample = "00:00:00:00"
        widest = sum(widest_digit if char.isdecimal() else metrics.horizontalAdvance(char)
                     for char in sample)
        layout = field.layout()
        margins = layout.contentsMargins()
        chrome = margins.left() + margins.right() + field.prefix.sizeHint().width() + layout.spacing()
        field.setFixedWidth(max(111, chrome + widest + 6))

    def _frame_of(self, t: float) -> int:
        return round(t / self._step(False))

    def _frame_offset(self) -> int:
        """T47: a sequence counts frames by the numbers in its file names (shot_0063 → 63);
        a video counts from 0. The timecode always starts at 0."""
        sequence = getattr(self.info, "sequence", None) if self.info is not None else None
        return sequence.first if sequence is not None else 0

    def _tc(self) -> tuple[int, int]:
        """T102: (frames per timecode second, labels dropped per minute) of the file."""
        fps = self.info.fps if self.info is not None and self.info.fps else 1 / self._step(False)
        return timecode.base_drop(fps)

    def _fmt(self, t: float) -> str:
        """SMPTE timecode from 0 (T102), or the frame number (source fps; a sequence's
        own numbers) in frames mode."""
        if self.info is None:
            return "00:00:00:00"
        if self._frames_mode():
            return str(self._frame_of(t) + self._frame_offset())
        return timecode.format_frame(self._frame_of(t), *self._tc())

    def _fmt_length(self, length: float) -> str:
        frames = max(1, round(length / self._step(False)))     # frames that get exported
        if self._frames_mode() and self.info is not None:
            return str(frames)
        return timecode.format_frame(frames, *self._tc())

    def _parse(self, text: str, length: bool = False, base: float | None = None) -> float | None:
        """T102. Timecode: "1:3::16", digits in pairs from the right ("120" = 1 s 20 f).
        Frames mode: "120" = frame 120 (a sequence's own numbers). Both: "120f" = frame
        120, a dot = seconds ("1.5") in timecode mode, ":" = timecode in frames mode.
        "+10" / "-10" (Resolve): relative to `base` (the field's current value)."""
        if self.info is None:
            return None
        text = text.strip().replace("\u2212", "-").replace(",", ".")
        # T102 fix: "+30" typed after the shown value ("00:08:56:05+30") — the part
        # before the sign is the start; "+30" alone starts from `base`
        tail = re.fullmatch(r"(.*[^\s+-])\s*([+-][^+-]*)", text)
        if tail and base is not None:
            start = self._parse(tail.group(1), length)
            if start is None:
                return None
            base, text = start, tail.group(2).strip()
        sign = 0
        if text and text[0] in "+-":
            sign = 1 if text[0] == "+" else -1
            text = text[1:].strip()
        relative = sign != 0 and base is not None
        lower = text.lower()
        fd = self._step(False)
        frames: float | None = None
        if lower.endswith("f") or (self._frames_mode() and not re.search(r"[:;]", text)):
            try:
                frames = float(lower.rstrip("f").strip())
            except ValueError:
                return None
            if frames < 0:
                return None
            if not (length or relative):    # a position, not a length: own numbers (T47)
                frames = max(0.0, frames - self._frame_offset())   # below the first → first
            value = frames * fd
        elif re.fullmatch(r"\d*\.\d*", text) and text != ".":
            value = float(text)                                    # seconds
        else:
            frame = timecode.parse(text, *self._tc(), offset=relative)
            if frame is None:
                return None
            value = frame * fd
        if sign and not relative:
            return None
        if relative:
            value = base + sign * value
            if not length:
                value = max(0.0, min(self.info.duration - fd, value))
        return value

    # ------------------------------------------------- Home/End (T41)
    def jump_to_playhead(self) -> None:
        """T50 `/`: the zoomed timeline scrolls so the playhead is in the middle."""
        if self.info is not None:
            self.timeline.center_on(self.timeline.position)

    def _go_to(self, start: bool) -> None:
        """Start/end of the trim range (or the file); playback keeps its state."""
        if self.info is None:
            return
        if self.trim_button.isChecked():
            t = self.trim_in if start else self._out_frame()
        else:
            t = 0.0 if start else max(0.0, self.info.duration - self._step(False))
        t = self._snap(t)
        self.timeline.show_position(t)
        self.time_field.setText(self._fmt(t))
        self.video.seek(t, True)
        now = time.monotonic()
        self._hold_target, self._hold_until = t, now + 0.5
        self._nudge_target, self._nudge_stamp = t, now

    # ------------------------------------------------------ Loop (T21)
    def _update_loop(self) -> None:
        if self.info is None:
            return
        if not self.loop_button.isChecked():
            self.video.set_loop(False)
        elif self.trim_button.isChecked():
            start, length = self._trim_range()
            self.video.set_loop(True, start, start + length)
        else:
            self.video.set_loop(True)

    # ------------------------------------------------- Undo/Redo (T32)
    HISTORY_DEPTH = 20

    def _snapshot(self, trim_on: bool | None = None, crop_on: bool | None = None) -> tuple:
        r = self.crop
        trim_on = self.trim_button.isChecked() if trim_on is None else trim_on
        crop_on = self.crop_button.isChecked() if crop_on is None else crop_on
        return (trim_on, round(self.trim_in, 6), round(self.trim_out, 6),
                crop_on, r.x(), r.y(), r.width(), r.height())

    def _history_reset(self) -> None:
        self._history_timer.stop()
        self._history = [self._snapshot()] if self.info is not None else []
        self._hpos = 0

    def _history_touch(self) -> None:
        """Something changed: a step is written after ~0.5 s of calm with no mouse
        button held — a drag or a run of arrow/wheel steps becomes one step."""
        if not self._applying and self.info is not None and self._history:
            self._history_timer.start()

    def _history_flush(self, **before) -> None:
        """Before a discrete action: a pending change (drag, arrows) becomes its own step.
        `before`: button states from before a toggle (Qt flips them before `toggled`)."""
        if self._history_timer.isActive():
            self._history_commit(self._snapshot(**before))

    def _history_commit(self, state: tuple | None = None) -> None:
        if self._applying or self.info is None or not self._history:
            return
        if QApplication.mouseButtons() != Qt.MouseButton.NoButton:
            self._history_timer.start()            # still dragging — wait for the release
            return
        self._history_timer.stop()
        state = state or self._snapshot()
        if state == self._history[self._hpos]:
            return
        del self._history[self._hpos + 1:]         # a new action drops the redo branch
        self._history.append(state)
        if len(self._history) > self.HISTORY_DEPTH + 1:
            del self._history[0]
        self._hpos = len(self._history) - 1

    def _history_apply(self, state: tuple) -> None:
        trim_on, t_in, t_out, crop_on, x, y, w, h = state
        self._applying = True
        try:
            self.trim_in, self.trim_out = t_in, t_out
            self._set_checked(self.trim_button, trim_on)
            self.timeline.set_trim_enabled(trim_on)
            self.crop = QRect(x, y, w, h)
            self._set_checked(self.crop_button, crop_on)
            self.video.set_crop_enabled(crop_on)
            self.video.set_crop(self.crop)
            self._show_times()
            self._show_crop()
            self._update_loop()
            self._reencode_changed("crop")
        finally:
            self._applying = False

    def undo(self) -> None:
        if not self._editable() or not self._history:
            return
        self._history_commit()                     # a pending change becomes a step first
        if self._hpos > 0:
            self._hpos -= 1
            self._history_apply(self._history[self._hpos])

    def redo(self) -> None:
        if not self._editable() or not self._history:
            return
        self._history_commit()
        if self._hpos < len(self._history) - 1:
            self._hpos += 1
            self._history_apply(self._history[self._hpos])

    # ============================================================== crop
    def _full_frame(self) -> QRect:
        return QRect(0, 0, self.info.width, self.info.height) if self.info else QRect()

    def _visible_frame(self) -> QRect:
        """T31: the visible part of the frame (canvas zoom comes with T20 — until then
        the whole frame is always visible)."""
        visible = getattr(self.video, "visible_frame_rect", None)
        rect = visible() if visible else None
        return QRect(rect) if rect else self._full_frame()

    def _crop_toggled(self, checked: bool) -> None:
        if not checked:
            self.video.set_crop_enabled(False)
        if self.info is not None and not self._quiet:
            self._history_flush(crop_on=not checked)
            self.crop = self._visible_frame() if checked else self._full_frame()
            self.video.set_crop(self.crop)
            self._show_crop()
            self._history_commit()
        if checked:
            self.video.set_crop_enabled(self.info is not None, show_intro=not self._quiet)
        self._reencode_changed("crop")

    def _activate_crop(self) -> None:
        if self._editable():
            self.crop_button.setChecked(True)

    def _crop_drawn(self, rect: QRect) -> None:
        if self.worker is not None:
            self.video.set_crop(self.crop)
            return
        if self._v2_layout and not self.crop_button.isChecked() and rect == self._full_frame():
            self.video.set_crop(self.crop)
            self._show_crop()
            return
        self._history_flush()
        self.crop = rect
        self._show_crop()
        if not self.crop_button.isChecked():
            self._set_checked(self.crop_button, True)   # dragging on the video turns Crop on
            self.video.set_crop_enabled(True)
        self._reencode_changed("crop")
        self._history_commit()

    def _crop_changing(self, rect: QRect) -> None:
        """D: the fields follow the rect while it is dragged; history on release."""
        if self.info is None or self.worker is not None:
            return
        if self._v2_layout and not self.crop_button.isChecked() and not self._crop_drag_preview:
            self._crop_drag_preview = True
            self._place_v2_tools()
        values = {"X": rect.x(), "Y": rect.y(), "W": rect.width(), "H": rect.height()}
        for key, field in self.crop_fields.items():
            field.setText(str(values[key]))
            field.set_error(False)

    def _sync_crop_panel_opacity(self) -> None:
        drag = self.video.crop_drag_geometry()
        if drag is None:
            for panel in self._v2_pills:
                panel.set_crop_overlap(False, dragging=False)
            return
        pointer, bounds = drag
        origin = QPointF(self.video.mapTo(self._central, QPoint()))
        for panel in self._v2_pills:
            if panel.isVisible():
                path = theme.pill_path(panel.geometry())
                panel.set_crop_overlap(path.contains(pointer + origin)
                                       or path.intersects(bounds.translated(origin)), dragging=True)

    def _finish_crop_preview(self) -> None:
        if self._crop_drag_preview:
            self._crop_drag_preview = False
            self._place_v2_tools()

    def _crop_field_committed(self, key: str, text: str) -> None:
        if self.info is None:
            return
        try:
            value = int(float(text.strip()))
        except ValueError:
            self.crop_fields[key].set_error(True)
            return
        self._history_flush()
        self._apply_crop_value(key, value)
        self._history_commit()

    def _nudge_crop(self, key: str, steps: int, coarse: bool) -> None:
        if self.info is None:
            return
        if coarse and key in ("W", "H"):
            self._nudge_crop_aspect(key, steps)    # T70: Shift on W/H = proportions, step ×1
            return
        current = {"X": self.crop.x(), "Y": self.crop.y(),
                   "W": self.crop.width(), "H": self.crop.height()}[key]
        self._apply_crop_value(key, current + steps * (10 if coarse else 1))

    def _nudge_crop_aspect(self, key: str, steps: int) -> None:
        """T70: Shift on W/H (drag, wheel, ↑/↓) keeps proportions, step ×1; X/Y
        (top-left) stay. A run of steps keeps the proportion of its first step, so
        rounding doesn't drift; any other change of the rect starts a new run."""
        if self.info is None or self.crop.isNull():
            return
        r = QRect(self.crop)
        if self._crop_aspect is not None and self._crop_aspect[1] == r:
            ratio = self._crop_aspect[0]
        else:
            ratio = r.width() / r.height() if r.height() else 1.0
        fw, fh = self.info.width, self.info.height
        w_room, h_room = fw - r.x(), fh - r.y()
        if key == "W":
            w = max(2.0, min(r.width() + steps, w_room, h_room * ratio))
            h = w / ratio
        else:
            h = max(2.0, min(r.height() + steps, h_room, w_room / ratio))
            w = h * ratio
        r.setWidth(max(2, min(w_room, round(w))))
        r.setHeight(max(2, min(h_room, round(h))))
        self._crop_aspect = (ratio, QRect(r))
        self.crop = r
        self.video.set_crop(r)
        if not self.crop_button.isChecked():
            self._set_checked(self.crop_button, True)
            self.video.set_crop_enabled(True)
        self._show_crop()
        self._reencode_changed("crop")

    def _apply_crop_value(self, key: str, value: int) -> None:
        r = QRect(self.crop)
        fw, fh = self.info.width, self.info.height
        if key == "X":
            r.moveLeft(max(0, min(value, fw - r.width())))
        elif key == "Y":
            r.moveTop(max(0, min(value, fh - r.height())))
        elif key == "W":
            r.setWidth(max(2, min(value, fw - r.x())))
        else:
            r.setHeight(max(2, min(value, fh - r.y())))
        self.crop = r
        self.video.set_crop(r)
        if not self.crop_button.isChecked():
            self._set_checked(self.crop_button, True)
            self.video.set_crop_enabled(True)
        self._show_crop()
        self._reencode_changed("crop")

    def _show_crop(self) -> None:
        r = self.crop
        values = {"X": r.x(), "Y": r.y(), "W": r.width(), "H": r.height()} if self.info else {}
        for key, field in self.crop_fields.items():
            field.setText(str(values.get(key, 0)))
            field.set_error(False)
        self._history_touch()

    def _effective_crop(self, exact: bool | None = None) -> CropRect | None:
        """Crop for the export. H.264 (.mp4/Original) needs even geometry; PNG, GIF
        and Copy Frame take the exact pixels (W 741 stays 741)."""
        if self.info is None or not self.crop_button.isChecked() or self.crop == self._full_frame():
            return None
        if exact is None:
            exact = self.fmt in ("gif", "png")      # not _kind(): it calls back here
        rect = CropRect(self.crop.x(), self.crop.y(), self.crop.width(), self.crop.height())
        if exact:
            return clamp_crop(rect, self.info.width, self.info.height)
        return normalize_crop(rect, self.info.width, self.info.height)

    def _needs_reencode(self) -> bool:
        return (self._effective_crop() is not None or (self.scale != 1.0 or self._scale_width is not None)
                or self._target_fps() is not None
                or (self.info is not None and self.info.sequence is not None))

    def _reencode_reason(self) -> str:
        if self.info is not None and self.info.sequence is not None:
            return "an image sequence"
        if self._effective_crop() is not None:
            return "crop"
        if self.scale != 1.0 or self._scale_width is not None:
            return "scale"
        return "fps"

    def _reencode_changed(self, reason: str) -> None:
        """Original can't do crop/scale/fps → switch to .mp4 once and say why."""
        if self.fmt == "copy" and self._needs_reencode() and not self._prores_original():
            self.set_format("mp4")
            self.toast.show_message(f"Original → .mp4: {reason} needs re-encoding",
                                    action=False, ms=4000)

    # =============================================================== fps
    def _target_fps(self) -> float | None:
        """Output rate if lower than the source; None → no fps filter."""
        if self.info is None or not self.info.fps or self.fps_out is None:
            return None
        return self.fps_out if self.fps_out < self.info.fps - 0.0005 else None

    def _show_fps(self) -> None:
        if self.info is None or not self.info.fps:
            self.fps_field.setText("—" if self.info is None else "?")
        else:
            self.fps_field.setText(format_fps(self.fps_out or self.info.fps))
        self.fps_field.set_error(False)

    def _set_fps(self, value: float) -> None:
        if self.info.sequence is not None:            # T36: the field sets the frame rate
            self._set_sequence_fps(value)
            return
        source = self.info.fps
        value = max(1.0, min(source, value))
        self.fps_out = None if value >= source - 0.0005 else value
        self._show_fps()
        self._reencode_changed("fps")

    SEQUENCE_FPS_MAX = 1000.0

    def _sequence_fps(self) -> float:
        """The rate a sequence opens at: the last one set in the field (user, T67 build 2)."""
        try:
            value = float(self.config.get("sequence_fps"))
        except ValueError:
            return SEQUENCE_FPS
        return max(1.0, min(self.SEQUENCE_FPS_MAX, value)) if value == value else SEQUENCE_FPS

    def _set_sequence_fps(self, value: float) -> None:
        """T36: rate of the frames, no upper limit (but sane). Trim, crop and the frame
        stay where they were — counted in frames."""
        value = max(1.0, min(self.SEQUENCE_FPS_MAX, round(value, 3)))
        self.config.set("sequence_fps", f"{value:g}")      # remembered without an export
        info = self.info
        if abs(value - info.fps) < 0.0005:
            self._show_fps()
            return
        fps = info.fps
        keep = {
            "position": round(self._position() * fps),
            "in": round(self.trim_in * fps), "out": round(self.trim_out * fps),
            "trim": self.trim_button.isChecked(), "crop_on": self.crop_button.isChecked(),
            "crop": QRect(self.crop), "scale": self.scale, "scale_width": self._scale_width,
            "fmt": self.fmt,
            "playing": self.video.playing,
        }
        self._open_info(self.source, with_fps(info, value), keep)

    def _restore_kept(self, keep: dict) -> None:
        fps = self.info.fps
        last = len(self.info.sequence.files) - 1
        self.trim_in = min(keep["in"], last) / fps
        self.trim_out = min(keep["out"], last + 1) / fps
        self._set_checked(self.trim_button, keep["trim"])
        self.crop = keep["crop"]
        self.video.set_crop(self.crop)
        self._set_checked(self.crop_button, keep["crop_on"])
        self.video.set_crop_enabled(keep["crop_on"])
        self.scale = keep["scale"]
        self._scale_width = keep.get("scale_width")
        self.scale_button.setText("W" if self._scale_width is not None else format_scale(self.scale))
        self.fmt = keep["fmt"]
        self._show_format()
        self._show_times()
        self._show_crop()
        self._update_loop()
        self._seek_when_loaded(min(keep["position"], last) / fps, tries=40)

    def _seek_when_loaded(self, target: float, tries: int) -> None:
        """A seek sent while mpv is still loading is dropped — wait until it plays."""
        if self.video.time_pos is not None or tries <= 0:
            self._show_at(target)
            return
        QTimer.singleShot(50, lambda: self._seek_when_loaded(target, tries - 1))

    def _fps_committed(self, text: str) -> None:
        if not self._editable() or not self.info.fps:
            return
        try:
            value = float(text.strip().replace(",", "."))
        except ValueError:
            value = 0.0
        if value <= 0:
            self.fps_field.set_error(True)
            return
        self._set_fps(value)

    def _nudge_fps(self, steps: int, coarse: bool) -> None:
        if not self._editable() or not self.info.fps:
            return
        step = 5.0 if coarse else 1.0
        value = self.fps_out or self.info.fps
        for _ in range(abs(steps)):     # snap to whole steps: 23.976 → 23 → 22 …
            units = round(value / step, 6)
            value = (math.floor(units) + 1 if steps > 0 else math.ceil(units) - 1) * step
        self._set_fps(value)

    # ============================================================ format
    def _format_label(self, fmt: str) -> str:
        if fmt == "copy":
            suffix = self.source.suffix.lower() if self.source else ".mkv"
            return f"Original ({suffix})"
        return f".{fmt}"

    def _show_format(self) -> None:
        if self._v2_layout:
            self._show_v2_format()
        else:
            self.format_button.setText(self._format_label(self.fmt))
        self._sync_settings_encoder()

    def _show_v2_format(self) -> None:
        label = "ORIG" if self.fmt == "copy" else self.fmt.upper()
        self.format_button.setText(label)
        self._export_settings.setText(label)
        self._place_v2_tools()

    def set_format(self, fmt: str, explain: bool = False) -> None:
        if fmt not in FORMATS:
            return
        if self._pending_open is not None and self.info is None:
            self._pending_open_fmt = fmt
        if fmt == "copy" and self._needs_reencode() and not self._prores_original():
            if explain:      # T37: the hotkey must not fail silently
                self.toast.show_message(
                    f"Original unavailable: {self._reencode_reason()} needs re-encoding",
                    action=False, ms=4000)
            return
        self.fmt = fmt
        self._show_format()

    def _format_clicked(self) -> None:
        self._show_format()          # the click itself must not toggle
        menu = self._new_menu(trigger=self.format_button if self._v2_layout else None,
                              v2_dropdown=self._v2_layout)
        menu.setProperty("exportChoices", self._v2_layout)
        idle = self.worker is None
        reencode = self._needs_reencode()
        for fmt in FORMATS:
            blocked = fmt == "copy" and reencode and not self._prores_original()
            label = ("Original" if fmt == "copy" else fmt.upper()) if self._v2_layout else self._format_label(fmt)
            self._menu_choice(menu, label, fmt == self.fmt,
                              lambda f=fmt: self.set_format(f), idle and not blocked,
                              check_column=True)
        menu.setMinimumWidth(self.format_button.width())
        height = menu.sizeHint().height()
        self._exec_export_menu(menu, self.format_button, height)

    # ============================================================= scale
    def _scale_clicked(self) -> None:
        self._show_scale_menu()

    def _output_size(self, scale: float) -> tuple[int, int] | None:
        if self.info is None:
            return None
        crop = self._effective_crop()
        width, height = (crop.width, crop.height) if crop else (self.info.width, self.info.height)
        if scale == 1.0 and self.fmt in ("png", "gif"):
            return width, height
        return scaled_size(width, height, scale)

    def _custom_output_size(self, width: int | None, *, copy_frame: bool = False) -> tuple[int, int] | None:
        if width is None or self.info is None:
            return None
        crop = self._effective_crop(exact=True) if copy_frame else self._effective_crop()
        base_w, base_h = (crop.width, crop.height) if crop else (self.info.width, self.info.height)
        # The crop or the source can change after the custom width has been set.
        width = min(width, base_w)
        even_width = not copy_frame and (
            self.fmt == "mp4" or self.fmt == "copy" and (
                not self.info.prores or PRORES_PROFILES.get(self.info.profile.lower(), 3) < 4))
        if even_width:
            width = max(2, width // 2 * 2)
        proportional_height = width * base_h / base_w
        even_height = not copy_frame and (
            self.fmt == "mp4" or self.fmt == "copy" and not self.info.prores)
        height = (max(2, min(base_h // 2, round(proportional_height / 2)) * 2) if even_height
                  else max(1, round(proportional_height)))
        return width, height

    def _add_custom_scale_row(self, menu: QMenu, resolution_width: int, key_width: int) -> None:
        row = QWidget(menu)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 3, 12, 3)
        layout.setSpacing(6)
        mark = dim_label("✓" if self._scale_width is not None else "")
        mark.setFixedWidth(12)
        layout.addWidget(mark)
        choose_width = button("W")
        choose_width.setObjectName("CustomScaleChoice")
        choose_width.setAccessibleName("Use custom export width")
        layout.addWidget(choose_width, 1)

        # Extend the pill left by the additional padding, keeping its text in the column.
        column_width = resolution_width + 5
        field = Field("", column_width, row)
        field.setProperty("customScale", True)
        field.scrub_while_editing = True
        field.layout().setContentsMargins(6, 0, 6, 0)
        field.layout().setSpacing(0)
        width = field.edit
        width.setObjectName("CustomScaleWidth")
        width.setAccessibleName("Export width in pixels")
        width.setToolTip("Width in pixels. Enter applies. Use the wheel, arrow keys or middle drag to adjust.")
        actual_size = self._output_size(1.0)
        max_width = actual_size[0] if actual_size else 1
        validator = QIntValidator(1, 2147483647, width)
        locale = validator.locale()
        locale.setNumberOptions(QLocale.NumberOption.RejectGroupSeparator)
        validator.setLocale(locale)
        width.setValidator(validator)
        width.setMaxLength(10)
        width.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
        if sys.platform == "darwin":
            # Match the adjacent QLabel baseline. At 1x Cocoa rounds the
            # line edit's vertical center down by one pixel for an even box.
            width.setFixedHeight(field.height() - int(self.devicePixelRatioF() < 1.5))
        height = dim_label("")
        height.setStyleSheet("color: #949494;")
        height.setCursor(Qt.CursorShape.SizeHorCursor)
        height.installEventFilter(field)
        field.layout().addWidget(height)
        slot = QWidget(row)
        slot.setFixedWidth(column_width)
        slot_layout = QHBoxLayout(slot)
        slot_layout.setContentsMargins(0, 0, 0, 0)
        slot_layout.addWidget(field)
        slot_layout.addStretch()
        right = QHBoxLayout()
        right.setSpacing(0)
        right.addWidget(slot)
        if key_width:
            right.addSpacing(key_width + 14)
        layout.addLayout(right)
        row.setEnabled(self._editable())

        def update(text: str) -> None:
            size = self._custom_output_size(min(int(text), max_width)) if width.hasAcceptableInput() else None
            height.setText(f"×{size[1]}" if size else "×—")
            height_width = height.sizeHint().width()
            edit_width = width.fontMetrics().horizontalAdvance(text or "0") + 3
            width.setFixedWidth(min(max(12, column_width - 12 - height_width), edit_width))
            field.setFixedWidth(min(column_width, width.width() + height_width + 12))
            height.setToolTip(f"Output: {size[0]} × {size[1]} px" if size else "")

        size = self._output_size(self.scale)
        start = self._scale_width or self.config.custom_width() or (size[0] if size else None)
        value = min(start, max_width) if start is not None else 1
        width.textChanged.connect(update)
        field.setText(str(value) if start is not None else "")
        pending_text: str | None = None

        def remember_edit(text: str) -> None:
            nonlocal pending_text
            pending_text = text

        width.textEdited.connect(remember_edit)

        def stage(text: str) -> None:
            nonlocal value
            valid = width.hasAcceptableInput()
            field.set_error(not valid)
            if valid:
                value = min(int(text), max_width)
                field.setText(str(value))

        def apply(steps: int, coarse: bool) -> None:
            nonlocal value, pending_text
            pending_text = None
            previous = value
            value = max(1, min(max_width, value + steps * (10 if coarse else 1)))
            text = str(value)
            field.setText(text)
            width.setText(text)
            preferred = self._scale_width or self.config.custom_width()
            retain = value == previous and preferred is not None and min(preferred, max_width) == value
            self.set_scale(1.0, width=preferred if retain else value)
            mark.setText("✓")
            for action in menu.actions():
                item = action.defaultWidget()
                if isinstance(item, MenuRow):
                    item.choice_mark.clear()

        def commit(text: str) -> bool:
            if validator.validate(text, len(text))[0] != QIntValidator.State.Acceptable:
                return False
            requested = int(text)
            preferred = self._scale_width or self.config.custom_width()
            if preferred is not None and requested == min(preferred, max_width):
                requested = preferred
            self.set_scale(1.0, width=requested)
            return True

        def confirm() -> None:
            nonlocal pending_text
            if commit(width.text()):
                pending_text = None
                menu.close()

        def cancel() -> None:
            nonlocal pending_text
            pending_text = None
            menu.close()

        def finish() -> None:
            field.cancel_mouse_scrub()
            if pending_text is not None and not menu.property("pickedChoice"):
                commit(pending_text)

        field.committed.connect(stage)
        field.nudged.connect(apply)
        choose_width.clicked.connect(confirm)
        width.returnPressed.connect(confirm)
        width.escaped.connect(cancel)
        menu.aboutToHide.connect(finish)
        action = QWidgetAction(menu)
        action.setDefaultWidget(row)
        menu.addAction(action)

    def _show_scale_menu(self) -> None:
        """Rows: scale · resolution (dim) · ✓ · hotkey (dim). Fixed columns, so
        nothing shifts for rows without ✓ or without a key."""
        menu = self._new_menu(trigger=self.scale_button if self._v2_layout else None,
                              v2_dropdown=self._v2_layout)
        menu.setProperty("exportChoices", self._v2_layout)
        keys = {value: display_key(self.config.hotkey(action_id))
                for action_id, value in SCALE_HOTKEYS.items()
                if self.config.hotkey(action_id)}
        sizes = {value: self._output_size(value) for value in SCALES}
        res_text = {v: f"{s[0]}×{s[1]}" if s else "" for v, s in sizes.items()}
        metrics = QFontMetrics(self.font())
        res_width = max((metrics.horizontalAdvance(t) for t in res_text.values()), default=0)
        key_width = max((metrics.horizontalAdvance(k) for k in keys.values()), default=0)
        check_width = metrics.horizontalAdvance("✓")
        if self._v2_layout:
            res_width = max(res_width, metrics.horizontalAdvance("0000×0000") + 12)
        for value in SCALES:
            cells = [(res_text[value], res_width, theme.DIM, 0)]
            if not self._v2_layout:
                cells.append(("✓" if value == self.scale else "", check_width, "", 10))
            if key_width:
                cells.append((keys.get(value, ""), key_width, theme.HOTKEY_DIM, 14))
            action = QWidgetAction(menu)
            action.setDefaultWidget(MenuRow(
                menu, format_scale(value), checked=self._scale_width is None and value == self.scale, enabled=self.worker is None,
                callback=lambda v=value: self.set_scale(v), cells=cells))
            menu.addAction(action)
        if isinstance(menu, _DropDownMenu):
            menu.export_target = self.export_button
            self._add_custom_scale_row(menu, res_width, key_width)
        menu.setMinimumWidth(self.scale_button.width())
        height = menu.sizeHint().height()
        self._exec_export_menu(menu, self.scale_button, height)

    def _exec_export_menu(self, menu: QMenu, trigger: QPushButton, height: int) -> None:
        theme.set_flag(trigger, "popupOpen", self._v2_layout)
        try:
            x = 0
            if self._v2_layout:
                option = QStyleOptionButton()
                trigger.initStyleOption(option)
                content = trigger.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, trigger)
                action = menu.actions()[0]
                row = action.defaultWidget()
                action_rect = menu.actionGeometry(action)
                row.layout().activate()
                x = content.left() - action_rect.left() - row.choice_label.x()
            menu.exec(trigger.mapToGlobal(QPoint(x, -height - theme.HGAP)))
        finally:
            theme.set_flag(trigger, "popupOpen", False)
            menu.deleteLater()

    def set_scale(self, value: float, *, width: int | None = None) -> None:
        self.scale = value
        self._scale_width = width
        self.scale_button.setText("W" if width is not None else format_scale(value))
        if self._v2_layout:
            self._place_v2_tools()
        self._reencode_changed("scale")

    # ============================================================ export
    def _export_clicked(self) -> None:
        if self.worker is not None:
            self.export_button.setEnabled(False)
            self.worker.cancel()
        else:
            self.export(ask=self._asks_where())   # T42: the button follows Save To

    def _prores_original(self) -> bool:
        """T46: Original stays possible with crop/scale/fps — re-encoded into ProRes."""
        return self.info is not None and self.info.prores

    def _kind(self) -> str:
        """mp4 | gif | png | copy | prores — Original falls back to mp4 if something needs
        re-encoding; a ProRes source re-encodes into its own profile instead (T46)."""
        if self.fmt == "copy" and self._needs_reencode():
            return "prores" if self._prores_original() else "mp4"
        return self.fmt

    def _suffix(self) -> str:
        kind = self._kind()
        return {"mp4": ".mp4", "gif": ".gif"}.get(kind, self.source.suffix.lower())

    # ==================================================== fullscreen (T22)
    def toggle_fullscreen(self) -> None:
        """Fullscreen opens on the window's monitor; leaving restores
        maximized or normal, as it was."""
        if self._mac_fullscreen_observer is not None and self._window_drag_button is not None:
            self._finish_window_drag()
        if (self._clip_hide_ui and USE_D3D11
                and self.video.transition_fullscreen(self._toggle_fullscreen)):
            return
        self._toggle_fullscreen()

    def _toggle_fullscreen(self) -> None:
        if self._mac_fs_pending is not None:
            return
        if self._fullscreen:
            self._leave_fullscreen(restore_maximized=True)
            return
        self._was_maximized = self.isMaximized()
        self._window_geometry = self.saveGeometry()
        self._fullscreen = True
        mac = self._mac_fullscreen_observer
        if self._v2_layout and mac:
            self._run_mac_fullscreen(mac.enter_steps(), entering=True, restore_maximized=True)
            return
        self._show_fullscreen_layout(self.showFullScreen)

    def _leave_fullscreen(self, restore_maximized: bool) -> None:
        if self._mac_fs_pending is not None:
            return
        if self._fullscreen_scrub_field is not None:
            self._finish_fullscreen_field_scrub()
        self._fullscreen = False
        self._show_cursor()
        mac = self._mac_fullscreen_observer
        if mac and mac.active:
            if not USE_IOSURFACE and fs_trace.TWO_PHASE in ("A", "B"):
                self._run_mac_two_phase_exit(
                    mac.leave_steps(presentation_after_frame=True,
                                    defer_presentation=fs_trace.EXP4 in ("A", "B"),
                                    flush=fs_trace.EXP4 == "C"),
                    restore_maximized)
            else:
                self._run_mac_fullscreen(mac.leave_steps(presentation_after_frame=USE_IOSURFACE),
                                         entering=False,
                                         restore_maximized=restore_maximized)
            return
        show = self.showMaximized if restore_maximized and self._was_maximized else self.showNormal
        self._show_fullscreen_layout(show)

    def _run_mac_fullscreen(self, steps, *, entering, restore_maximized) -> None:
        started = time.perf_counter()
        if fs_trace.TRACE:
            fs_trace.loop_probe_until = started + 0.7
        fs_trace.mark("toggle", "enter" if entering else "exit")
        self._mac_fs_pending = steps

        def layout():
            with fs_trace.span("qt.layout"):
                self._apply_layout(skip_fit=fs_trace.BATCH)

        def advance():
            if self._mac_fs_pending is not steps:
                return
            try:
                next(steps)
            except StopIteration as end:
                self._mac_fs_pending = None
                if entering and not end.value:
                    self._show_fullscreen_layout(self.showFullScreen)
                else:
                    if not entering and not restore_maximized and self._was_maximized:
                        with fs_trace.span("qt.showNormal"):
                            self.showNormal()
                    if not fs_trace.BATCH:
                        layout()
                    self._apply_pin()
                if fs_trace.TRACE:
                    QTimer.singleShot(700, self, lambda: fs_trace.dump(started))
                if self._v2_layout:
                    if not entering:
                        self._window_title._align_native_caption()
                    QTimer.singleShot(0, self, self._restore_mac_control_tracking)
            else:
                if fs_trace.STAGED:
                    QTimer.singleShot(100, self, advance)

        if fs_trace.STAGED:
            advance()
            return
        with self.video.canvas_transition():
            if fs_trace.BATCH:
                self.setUpdatesEnabled(False)
            try:
                if fs_trace.BATCH:
                    layout()
                while self._mac_fs_pending is steps:
                    advance()
            finally:
                if fs_trace.BATCH:
                    self.setUpdatesEnabled(True)
        if entering and not USE_IOSURFACE and fs_trace.TWO_PHASE in ("A", "B"):
            with fs_trace.span("qt.repaint"):
                self.video.repaint()

    def _run_mac_two_phase_exit(self, steps, restore_maximized) -> None:
        started = time.perf_counter()
        if fs_trace.TRACE:
            fs_trace.loop_probe_until = started + 0.7
        fs_trace.mark("toggle", "exit")
        self._mac_fs_pending = steps
        deferred_chrome = []
        app = QApplication.instance()
        presentation = self._mac_fullscreen_observer
        exp4 = fs_trace.EXP4
        if fs_trace.TRACE:
            class PhaseEvents(QObject):
                def eventFilter(self, receiver, event):
                    fs_trace.mark("qt.phase.event", event.type().name,
                                  receiver.metaObject().className())
                    return False

            phase_events = PhaseEvents(self)
        else:
            phase_events = None

        def apply_layout():
            with fs_trace.span("qt.layout"):
                self._apply_layout(skip_fit=True)

        def repaint():
            with fs_trace.span("qt.repaint"):
                self.video.repaint()

        def after_swap(phase, callback):
            timer = QTimer(self)
            timer.setSingleShot(True)

            def finish(from_swap):
                timer.stop()
                self.video.frameSwapped.disconnect(swapped)
                timer.deleteLater()
                if self._mac_fs_pending is steps:
                    fs_trace.mark("qt.phase.swap" if from_swap else "qt.phase.timeout", phase)
                    if phase == 1 and exp4 == "B":
                        refresh = self.screen().refreshRate() if self.screen() else 60
                        delay = math.ceil(2000 / (refresh if refresh > 0 else 60))
                        fs_trace.mark("appkit.presentation.delay", delay)
                        dock_timer = QTimer(self)
                        dock_timer.setSingleShot(True)
                        dock_timer.setTimerType(Qt.TimerType.PreciseTimer)
                        dock_timer.timeout.connect(presentation.restore_presentation_after_exit)
                        dock_timer.timeout.connect(dock_timer.deleteLater)
                        dock_timer.start(delay)
                    if phase == 1 and phase_events is not None:
                        app.installEventFilter(phase_events)
                    if phase == 1 and from_swap and fs_trace.DIRECT:
                        callback()
                    else:
                        QTimer.singleShot(0, self, callback)

            def swapped():
                finish(True)

            self.video.frameSwapped.connect(swapped)
            timer.timeout.connect(lambda: finish(False))
            timer.start(180)

        def finish():
            if self._mac_fs_pending is not steps:
                return
            self._mac_fs_pending = None
            self._apply_pin()
            if fs_trace.TRACE:
                QTimer.singleShot(350, self, lambda: fs_trace.dump(started))

        def show_chrome():
            if phase_events is not None:
                app.removeEventFilter(phase_events)
                phase_events.deleteLater()
            if self._mac_fs_pending is not steps:
                return
            fs_trace.mark("qt.phase2.begin")
            with self.video.canvas_transition():
                if fs_trace.TWO_PHASE == "A":
                    apply_layout()
                for widget, policy in deferred_chrome:
                    widget.show()
                    widget.setSizePolicy(policy)
            fs_trace.mark("qt.phase2.layout.end")

            def compose_chrome():
                if self._mac_fs_pending is steps:
                    after_swap(2, finish)
                    repaint()

            if fs_trace.DIRECT:
                # The geometry is already final. Reveal chrome in the swap handler,
                # then let the current composition unwind before explicit repaint.
                QTimer.singleShot(0, self, compose_chrome)
            else:
                compose_chrome()

        with self.video.canvas_transition():
            self.setUpdatesEnabled(False)
            try:
                for _ in steps:
                    pass
                if not restore_maximized and self._was_maximized:
                    self.showNormal()
                if fs_trace.TWO_PHASE == "B":
                    apply_layout()
                    for widget in (self._window_title, self.panels):
                        if widget.isVisible():
                            policy = widget.sizePolicy()
                            reserved = widget.sizePolicy()
                            reserved.setRetainSizeWhenHidden(True)
                            widget.setSizePolicy(reserved)
                            widget.hide()
                            deferred_chrome.append((widget, policy))
            finally:
                self.setUpdatesEnabled(True)
        after_swap(1, show_chrome)
        repaint()

    def _show_fullscreen_layout(self, show) -> None:
        if self._clip_hide_ui and USE_D3D11:
            # Qt delivers the native resize before rearranging the toolbars.
            # Submit only the final canvas size and zoom to mpv.
            with self.video.canvas_transition():
                show()
                self._apply_layout()
            self._sync_canvas_region()
            return
        if self._mac_fullscreen_observer is not None:
            self._apply_layout()
        show()
        if self._mac_fullscreen_observer is None:
            self._apply_layout()

    def _mac_will_change_fullscreen(self, fullscreen: bool) -> None:
        # System controls start the animation before Qt delivers WindowStateChange.
        if fullscreen == self._fullscreen:
            return
        if fullscreen:
            self._was_maximized = self.isMaximized()
            self._window_geometry = self.saveGeometry()
        self._fullscreen = fullscreen
        self._apply_layout()

    # ------------------------------------------------ window drag (PureRef / fullscreen title)
    WINDOW_DRAG_THRESHOLD = 5  # px of movement before a press starts moving the window

    @staticmethod
    def _is_export_key(event) -> bool:
        mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
        if mods not in (Qt.KeyboardModifier.ControlModifier,
                        Qt.KeyboardModifier.ControlModifier | Qt.KeyboardModifier.ShiftModifier):
            return False
        return (event.key() == Qt.Key.Key_E or mac_physical_key(event) == Qt.Key.Key_E
                or (win_frame.ENABLED and event.nativeVirtualKey() == 0x45))

    def _window_drag_event(self, obj: QWidget, event) -> bool:
        """Move by RMB, the title strip, or a primary drag on the Mac canvas."""
        kind = event.type()
        left, right = Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton
        button = self._window_drag_button
        if kind == QEvent.Type.MouseButtonPress:
            if button is not None:
                if self._mac_fullscreen_observer is None or event.button() not in (left, right):
                    return False
                self._finish_window_drag()
            pressed = event.button()
            pos = event.globalPosition().toPoint()
            if pressed == left:
                strip = self._title_reveal.widget
                title_drag = ((self._fullscreen or self._mac_v2_overlay_title())
                              and (obj is strip or strip.isAncestorOf(obj))
                              and not strip.over_button(strip.mapFromGlobal(pos)))
                canvas_drag = (sys.platform == "darwin" and not self._fullscreen
                               and obj is self.video and self.video.can_drag_window(event))
                if not (title_drag or canvas_drag):
                    return False
                self._press_origin = "title" if title_drag else "video"
            elif pressed != right:
                return False
            self._window_drag_button = pressed
            self._window_drag_press = pos
            # Qt can lose the first drag events after using the fullscreen
            # timeline. Track the physical secondary press before the threshold.
            self._mac_fullscreen_drag = (self._mac_fullscreen_observer is not None
                                         and self._fullscreen and pressed == right)
            return True
        if button is None:
            return False
        if kind == QEvent.Type.MouseMove:
            native_down = (self._mac_fullscreen_observer is None or self._mac_drag_button_down())
            if not native_down or not (event.buttons() & button or self._mac_fullscreen_drag):
                self._finish_window_drag()
                return False
            self._continue_window_drag(event.globalPosition().toPoint())
            return True
        if kind == QEvent.Type.MouseButtonRelease and event.button() == button:
            if self._mac_fullscreen_drag and self._mac_drag_button_down():
                return True
            if self._pending_drag_restore():
                self._drag_restore_pos = event.globalPosition().toPoint()
            press, dragging = self._window_drag_press, self._window_dragging
            self._finish_window_drag()
            if button == right and not dragging:
                # Finish the native release before the popup starts its own mouse grab.
                QTimer.singleShot(0, self, lambda: self.show_menu(press))
            return True
        return False

    def _poll_mac_window_drag(self) -> None:
        if not (self._window_dragging or self._mac_fullscreen_drag):
            return
        if not self._mac_drag_button_down():
            # A plain click still needs its Qt release to open the context menu.
            self._mac_fullscreen_drag = False
            if self._window_dragging:
                self._finish_window_drag()
        elif self._mac_fullscreen_drag:
            self._continue_window_drag(QCursor.pos())

    def _continue_window_drag(self, pos: QPoint) -> None:
        button = self._window_drag_button
        if not self._window_dragging:
            if (pos - self._window_drag_press).manhattanLength() < self.WINDOW_DRAG_THRESHOLD:
                return
            if self._mac_fs_pending is not None:
                return
            was_fullscreen = self._fullscreen
            self._mac_fullscreen_drag = self._mac_fullscreen_observer is not None and self._fullscreen
            self._window_dragging = True
            self._start_window_drag(self._window_drag_press, pos)
            # Restoring AppKit chrome can dispatch a release or cancel synchronously.
            if self._window_drag_button != button:
                return
            if button == Qt.MouseButton.LeftButton or (was_fullscreen and USE_D3D11):
                # Restoring the window can hide the hover bar that received the press.
                self.grabMouse()
        self._move_dragged_window(pos)

    def _mac_drag_button_down(self) -> bool:
        return self._mac_fullscreen_observer.drag_button_down(
            self._window_drag_button == Qt.MouseButton.RightButton)

    def _pending_drag_restore(self) -> bool:
        if self._drag_restore_pos is None:
            return False
        if not (USE_D3D11 and self.video._fullscreen_change is self._drag_restore_change):
            self._drag_restore_pos = None
            self._drag_restore_change = None
            return False
        return True

    def _finish_window_drag(self) -> None:
        left = self._window_drag_button == Qt.MouseButton.LeftButton
        self._window_drag_button = None
        self._window_dragging = False
        self._mac_fullscreen_drag = False
        self._drag_offset = None
        if left:
            self._press_origin = ""
        if (left or USE_D3D11) and QWidget.mouseGrabber() is self:
            self.releaseMouse()

    def _move_dragged_window(self, pos: QPoint) -> None:
        if self._pending_drag_restore():
            self._drag_restore_pos = QPoint(pos)
            return
        if self._drag_offset is not None and self._mac_fs_pending is None:
            target = pos - self._drag_offset
            if target != self.pos():
                self.move(target)

    def _start_window_drag(self, press: QPoint, current: QPoint | None = None) -> None:
        self._raise_pinned_window()
        self._drag_restore_pos = None
        self._drag_restore_change = None
        frame = self.frameGeometry()
        rel_x = (press.x() - frame.x()) / max(1, frame.width())
        offset_y = press.y() - frame.y()
        if self._fullscreen or self.isMaximized():
            # like dragging a maximized window's title bar: keep the cursor at the same
            # relative spot of the restored window
            if self._fullscreen and self._clip_hide_ui and USE_D3D11:
                def restore_and_anchor() -> None:
                    anchor = self._drag_restore_pos or current or press
                    self._drag_restore_pos = None
                    self._drag_restore_change = None
                    self._leave_fullscreen(restore_maximized=False)
                    normal = self.normalGeometry()
                    clamped_y = min(offset_y, max(0, normal.height() - 40))
                    drag_offset = QPoint(round(rel_x * normal.width()), clamped_y)
                    if self._window_dragging:
                        self._drag_offset = drag_offset
                    self.move(anchor - drag_offset)

                if self.video._fullscreen_change is not None:
                    self.video.finish_fullscreen_transition()
                self._drag_restore_pos = QPoint(current or press)
                self._drag_restore_change = restore_and_anchor
                if self.video.transition_fullscreen(restore_and_anchor):
                    return
                self._drag_restore_pos = None
                self._drag_restore_change = None
                restore_and_anchor()
                return
            if self._fullscreen:
                if USE_D3D11:
                    self.video.finish_fullscreen_transition()
                self._leave_fullscreen(restore_maximized=False)
            else:
                self.showNormal()
            if self._window_drag_button is None:
                return
            normal = self.frameGeometry() if self._mac_fullscreen_observer else self.normalGeometry()
            offset_y = min(offset_y, max(0, normal.height() - 40))
            self._drag_offset = QPoint(round(rel_x * normal.width()), offset_y)
            self.move(press - self._drag_offset)
        else:
            self._drag_offset = press - frame.topLeft()

    def _mac_can_suspend_poll(self) -> bool:
        return (not self._fullscreen and self._mac_fs_pending is None
                and not self._minimize_after_fullscreen and self._window_drag_button is None
                and self._fullscreen_scrub_field is None and self.video._press is None
                and self.video._pan is None and not self._video_scrub
                and not self.timeline.is_dragging() and not self.time_field.is_busy()
                and not QApplication.mouseButtons() and QWidget.mouseGrabber() is None)

    def changeEvent(self, event) -> None:
        super().changeEvent(event)
        if (event.type() == QEvent.Type.ActivationChange and getattr(self, "_ui_ready", False)
                and self._v2_layout and self._window_title._caption_lights is not None):
            self._window_title._caption_lights.refresh()
        if not getattr(self, "_ui_ready", False):
            return
        if event.type() == QEvent.Type.ActivationChange and self.isActiveWindow():
            if sys.platform == "darwin" and (self._pinned() or self._popover_open()):
                self._apply_pin()
            else:
                self._raise_pinned_window()
        if event.type() != QEvent.Type.WindowStateChange:
            return
        if self._mac_poll_suspended and not self.isMinimized():
            self._mac_poll_suspended = False
            self._mac_hover_key = None
            self.poll.start()
        if self._mac_fullscreen_observer and self._mac_fullscreen_observer.active:
            return
        self.title_strip.sync()
        if self._windows_caption and self._window_title.isVisible():
            self._window_title._place_controls()
        self._apply_pin()          # T45: fullscreen in/out must not drop it
        if sys.platform == "darwin" and self.isFullScreen() and not self._fullscreen:
            # The green window button can enter fullscreen without calling toggle_fullscreen.
            self._was_maximized = bool(event.oldState() & Qt.WindowState.WindowMaximized)
            self._window_geometry = None  # saveGeometry() retains Qt's normal geometry
            self._fullscreen = True
            self._apply_layout()
        elif self._fullscreen and not self.isFullScreen() and not self.isMinimized():
            self._fullscreen = False            # left by the system (e.g. Win+↓)
            self._apply_layout()

    # ================================================== UI modes (T27)
    MIN_HEIGHT = {"normal": 420, "minimal": 300, "hidden": 180}
    MIN_V2_WIDTH = 600

    def toggle_minimize_ui(self) -> None:
        """Ctrl+Shift+\\: hide the bottom row (title and timeline stay)."""
        if not self._v2_layout:
            self.set_ui_mode("normal" if self._ui_mode == "minimal" else "minimal")

    def toggle_hide_ui(self) -> None:
        """Ctrl+\\: only the video; the timeline row and the title show on hover."""
        self.set_ui_mode("normal" if self._ui_mode == "hidden" else "hidden")

    def set_ui_mode(self, mode: str) -> None:
        if mode == self._ui_mode:
            return
        windowed_layer = USE_IOSURFACE and self.isVisible() and not self._fullscreen
        restore_focus = windowed_layer and self.isActiveWindow()
        keep_video = (self._v2_layout and self.isVisible() and not self._fullscreen
                      and not self.isMaximized())
        self._ui_mode = mode
        self.config.set_ui_mode(mode)
        if self._clip_hide_ui and self.isVisible() and not self._fullscreen:
            # Retain the native frame and canvas. Finish the backing-store layout
            # before exposing the controls again on Show UI.
            self.setUpdatesEnabled(False)
            try:
                with self.video.canvas_transition():
                    self._apply_layout()
            finally:
                self.setUpdatesEnabled(True)
            self._sync_canvas_region()
            self.repaint()
        elif keep_video:
            canvas = QRect(self.video.mapToGlobal(QPoint()), self.video.size())
            with self.video.canvas_transition():
                self._apply_layout()
                self._restore_canvas_geometry(canvas)
        else:
            self._apply_layout()
        if restore_focus:
            # Changing NSWindow style can replace the first responder while the
            # window still reports itself as key. Restore it after Qt lays out.
            observer = self._mac_fullscreen_observer
            if observer is not None:
                observer.restore_windowed_focus()
                if self.isActiveWindow() and self.focusWidget() is None:
                    self.video.setFocus(Qt.FocusReason.OtherFocusReason)
        if windowed_layer and self._pinned():
            self._apply_pin()

    def _restore_canvas_geometry(self, canvas: QRect) -> None:
        """Fit the new chrome around the previous canvas within this monitor."""
        self._root.activate()
        offset = self.video.mapToGlobal(QPoint()) - self.geometry().topLeft()
        chrome = self.size() - self.video.size()
        available = self.screen().availableGeometry()
        bounds = available.marginsRemoved(self.windowHandle().frameMargins())
        minimum = self.minimumSize().expandedTo(self.minimumSizeHint())
        size = (canvas.size() + chrome).boundedTo(bounds.size()).expandedTo(minimum)
        origin = canvas.topLeft() - offset
        x = max(bounds.left(), min(origin.x(), bounds.right() - size.width() + 1))
        y = max(bounds.top(), min(origin.y(), bounds.bottom() - size.height() + 1))
        self.setGeometry(QRect(QPoint(x, y), size))
        self._root.activate()
        self._place_overlay()

    def _apply_layout(self, *, skip_fit=False) -> None:
        """Window: panels under the video. Fullscreen and Hide UI: video fills the
        window, panels float over its bottom."""
        mode = self._ui_mode
        overlay = self._fullscreen or mode == "hidden"
        if USE_IOSURFACE and self._mac_fullscreen_observer and not self._fullscreen:
            self._mac_fullscreen_observer.set_windowed_chrome_hidden(mode == "hidden")
        clipped = self._clip_hide_ui and mode == "hidden" and not self._fullscreen
        reserved_bottom = 0
        v2_overlay_title = self._mac_v2_overlay_title()
        title = self._window_title if self._windows_caption and overlay else self.title_strip
        if sys.platform != "darwin" and title is not self._title_reveal.widget:
            self._title_reveal.set_shown(False, animate=False)
            self._title_reveal.widget = title
        if self._v2_layout:
            if self._clip_hide_ui:
                self._window_title_slot.setVisible(not self._fullscreen)
                if not self._fullscreen:
                    # Keep the same layout slots in both windowed modes. The
                    # transport itself is placed outside or over the canvas.
                    reserved_bottom = self.transport_bar.sizeHint().expandedTo(
                        self.transport_bar.minimumSize()).height()
            if self._expanded_caption:
                # The windowed toolbar itself covers the caption area, with
                # space left for the system buttons. Overlay modes keep Qt's inset.
                respects_safe_area = (self._fullscreen and not USE_IOSURFACE
                                      if sys.platform == "darwin" else overlay)
                self.setAttribute(Qt.WidgetAttribute.WA_ContentsMarginsRespectsSafeArea, respects_safe_area)
            if not (v2_overlay_title and self._title_reveal.widget is self._window_title):
                self._window_title.setVisible(not overlay or (self._windows_caption and self._title_reveal.shown))
        else:
            self.bottom_bar.setVisible(mode == "normal")
        edge = theme.GAP2 if self._fullscreen else theme.GAP
        if overlay:
            if v2_overlay_title or (self._v2_layout and (self._fullscreen or self._windows_caption)):
                self._panels_layout.setContentsMargins(0, 0, 0, 0)
            else:
                self._panels_layout.setContentsMargins(edge, theme.GAP, edge, edge)
        if overlay != self._overlay:
            self._overlay = overlay
            if overlay:
                self._root.setContentsMargins(0, 0, 0, 0)
                if not self._clip_hide_ui:
                    self._video_gap.changeSize(0, 0)
                    self._root.removeWidget(self.panels)
                theme.set_flag(self.panels, "overlay", True)
                self._panels_reveal.set_shown(False, animate=False)
            else:
                self._panels_reveal.set_shown(True, animate=False)
                if not self._v2_layout:
                    self._root.setContentsMargins(theme.GAP, 0, theme.GAP, theme.GAP2)
                    self._video_gap.changeSize(0, theme.GAP)
                self._panels_layout.setContentsMargins(0, 0, 0, 0)
                theme.set_flag(self.panels, "overlay", False)
                if not self._clip_hide_ui:
                    self._root.addWidget(self.panels)
                self._show_cursor()
        if self._clip_hide_ui:
            self._video_gap.changeSize(0, reserved_bottom)
        if not self._fullscreen:
            if self._v2_layout:
                self._sync_v2_minimum_size()
            else:
                self.setMinimumHeight(self.MIN_HEIGHT[mode])
        # macOS keeps its native caption in a window and reveals it in the fullscreen Space.
        title_overlay = (sys.platform != "darwin" and overlay) or v2_overlay_title
        if sys.platform == "darwin" and self._v2_layout:
            title = self._window_title if v2_overlay_title else self.title_strip
            if self._title_reveal.widget is not title:
                self._title_reveal.set_shown(False, animate=False)
                self._title_reveal.widget = title
                if v2_overlay_title:
                    self._root.removeWidget(self._window_title)
                    self._window_title.hide()
                else:
                    self._root.insertWidget(0, self._window_title)
                    self._window_title.setVisible(not overlay)
                self._window_title._place_controls()
        if not title_overlay:
            self._title_reveal.set_shown(False, animate=False)
        self._title_reveal.active = title_overlay
        self._panels_reveal.active = overlay
        frame_hidden = mode == "hidden" and not self._fullscreen
        if win_frame.ENABLED:
            needs_resize_input = frame_hidden or (self._windows_caption and not self._fullscreen)
            app = QApplication.instance()
            if needs_resize_input and self._resize_input is None:
                self._resize_input = win_frame.ResizeInput(self)
                app.installNativeEventFilter(self._resize_input)
            elif not needs_resize_input and self._resize_input is not None:
                app.removeNativeEventFilter(self._resize_input)
                self._resize_input = None
        if frame_hidden != self._frame_hidden:
            self._frame_hidden = frame_hidden
            if not self._windows_caption:
                win_frame.refresh(self, frame_hidden, clean=self._v2_layout,
                                  recalculate=not self._clip_hide_ui)
        if self._windows_caption and not self._fullscreen:
            win_frame.refresh(self, frame_hidden, clean=True,
                              caption_height=0 if frame_hidden else self._window_title.height())
            if not frame_hidden:
                self._window_title._place_controls()
        self._root.invalidate()
        self._central.updateGeometry()
        if self._mac_fullscreen_observer is not None or self._clip_hide_ui:
            self._root.activate()
        self._place_overlay()
        # leaving a compact mode in a narrow window: grow to what fits (nothing is clipped)
        if not skip_fit:
            QTimer.singleShot(0, self._fit_minimum)

    def _mac_v2_overlay_title(self) -> bool:
        return (sys.platform == "darwin" and self._v2_layout
                and (self._fullscreen or self._ui_mode == "hidden"))

    def _fit_minimum(self) -> None:
        if self._fullscreen or self.isMaximized() or (
                fs_trace.DIRECT and self._mac_fs_pending is not None):
            return
        need = self.minimumSizeHint().expandedTo(self.minimumSize())
        if self.width() < need.width() or self.height() < need.height():
            with fs_trace.span("qt.fit_minimum"):
                self.resize(max(self.width(), need.width()), max(self.height(), need.height()))

    def _place_overlay(self) -> None:
        if not getattr(self, "_ui_ready", False):
            return
        area = self._overlay_area()
        if self._overlay or self._clip_hide_ui:
            height = self.panels.sizeHint().height()
            self.panels.setGeometry(area.x(), area.bottom() + 1 - height, area.width(), height)
            self.panels.raise_()
        if self._v2_layout:
            self._place_v2_tools()
        if self._windows_caption:
            title = self._window_title
            title.setGeometry(QRect(area.topLeft(), QSize(area.width(), title.height())))
            title.raise_()
        self.title_strip.setGeometry(area.x(), area.y(), area.width(), self.title_strip.HEIGHT)
        self.title_strip.raise_()
        if self._mac_v2_overlay_title():
            geometry = QRect(area.x(), area.y(), area.width(), self._window_title.height())
            if self._window_title.geometry() == geometry:
                self._window_title._place_controls()
            else:
                self._window_title.setGeometry(geometry)
            self._window_title.raise_()
        if self.toast.isVisible():
            self.toast.reposition()
        self.toast.raise_above_video()
        if self._clip_hide_ui:
            self._sync_canvas_region()

    def _overlay_area(self) -> QRect:
        if self._clip_hide_ui and self._frame_hidden:
            return self.video.geometry()
        return self._central.rect()

    def _sync_canvas_region(self, *, redraw=False) -> None:
        if self.video._changing_canvas:
            return
        canvas = self._canvas_rect() if self._frame_hidden else None
        region = (canvas, self.devicePixelRatioF()) if canvas is not None else None
        if region != self._canvas_region and win_frame.set_canvas_region(self, canvas, redraw=redraw):
            self._canvas_region = region
            if USE_D3D11:
                self.video.layer.align_if_visible()

    def _canvas_rect(self) -> QRect:
        return QRect(self.video.mapTo(self, QPoint()), self.video.size())

    def prepare_window_reveal(self, *, redraw=False) -> None:
        if self._clip_hide_ui and self._frame_hidden:
            # Qt applies its native decoration defaults when showing the HWND
            # or bringing it back from fullscreen.
            # Restore Hide UI's frame before the first DWM composition is visible.
            win_frame.refresh(self, True, clean=True, recalculate=False)
            self._canvas_region = None
            self._sync_canvas_region(redraw=redraw)

    def _toast_anchor(self) -> QRect:
        area = self.video.geometry()
        if self._fullscreen:
            # Reserve the control panel's full height even when it is hidden.
            panel_top = self._central.height() - self.panels.sizeHint().height()
            area.setBottom(min(area.bottom(), panel_top - 1))
        if self._v2_layout and self._v2_tools_top is not None:
            area.setBottom(min(area.bottom(), self._v2_tools_top - 1))
        return area

    CURSOR_HIDE_S = 1.5      # fullscreen: hide a still cursor

    def _sync_v2_button_hover(self) -> None:
        button = None
        pos = QCursor.pos()
        if win_frame.ENABLED:
            can_hover = (
                QApplication.activePopupWidget() is None
                and not self._native_size_move
                and (self.isActiveWindow() or not win_frame.any_mouse_button_down())
                and win_frame.cursor_over_window(self)
            )
        else:
            can_hover = self.isActiveWindow() and QApplication.activePopupWidget() is None
        if can_hover:
            child = self._central.childAt(self._central.mapFromGlobal(pos))
            while child is not None and not isinstance(child, QPushButton):
                child = child.parentWidget()
            if isinstance(child, QPushButton) and child.isEnabled():
                button = child
        if button is self._v2_hover_button:
            return
        for control in (self._v2_hover_button, button):
            if control is None:
                continue
            hovered = control is button
            theme.set_flag(control, "hovered", hovered)
            control.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, hovered)
            if isinstance(control, _ClearButton):
                control.sync_hover_icon(hovered)
            control.update()
        self._v2_hover_button = button

    def _in_bottom_panel(self, widget: QWidget) -> bool:
        panels = (self.panels, *self._v2_pills) if self._v2_layout else (self.panels,)
        return any(panel is widget or panel.isAncestorOf(widget) for panel in panels)

    def _update_overlay(self) -> None:
        """Called from the poll (30 ms): hover → show at once, leave → fade out (22a–c)."""
        if not (self._panels_reveal.active or self._title_reveal.active):
            return
        global_pos = QCursor.pos()
        pos = self._central.mapFromGlobal(global_pos)
        mac = self._mac_fullscreen_observer
        held = bool(mac.mouse_buttons_down() if mac else QApplication.mouseButtons())
        if not held:
            self._press_origin = ""
        windowed_hide = self._ui_mode == "hidden" and not self._fullscreen
        resizing = windowed_hide and (self._native_size_move or (mac is not None and mac.in_live_resize()))
        focus = QApplication.focusWidget()
        popup = (QApplication.activePopupWidget() is not None
                 or self._popover_open())          # menus; Settings/Hotkeys (9a, T56)
        for reveal in (self._panels_reveal, self._title_reveal):
            if not reveal.active:
                continue
            bottom = windowed_hide and reveal is self._panels_reveal
            if bottom and resizing:
                want = False
            elif held and self._press_origin == "video":
                want = False                                   # 22b: crop / pan drag
            elif held and self._press_origin == reveal.name:
                want = True                                    # 22c: playhead, edges, scrub
            else:
                editing = focus is not None and isinstance(focus, _FieldEdit) \
                    and reveal.widget.isAncestorOf(focus)
                zone = reveal.zone()
                if bottom:
                    # Leave the native bottom resize grip clear on approach.
                    zone.setBottom(min(zone.bottom(), self._overlay_area().bottom() - self.RESIZE_BAND))
                want = zone.contains(pos) or editing or (popup and reveal.shown)
                if self._v2_layout and self._fullscreen and reveal is self._panels_reveal and reveal.shown:
                    over_tools = self._v2_tools_top is not None and pos.y() >= self._v2_tools_top and (
                        self.panels.geometry().left() <= pos.x() <= self.panels.geometry().right())
                    editing_tools = isinstance(focus, _FieldEdit) and self._in_bottom_panel(focus)
                    want |= over_tools or editing_tools
            if want != reveal.shown:
                # D3D11 clips video under visible controls, so fading would expose
                # the window background until the controls are fully hidden.
                reveal.set_shown(want, animate=not want and not USE_D3D11 and not (bottom and resizing))
                if want:
                    self._place_overlay()
        self._update_cursor(global_pos, held)

    def _update_cursor(self, global_pos: QPoint, held: bool) -> None:
        """Fullscreen: a still cursor over the video hides after 1.5 s; any move shows it."""
        now = time.monotonic()
        if global_pos != self._cursor_pos:
            self._cursor_pos = QPoint(global_pos)
            self._cursor_still_since = now
            self._show_cursor()
            return
        if (self._fullscreen and not self._cursor_hidden and not held
                and not self._panels_reveal.shown and not self._title_reveal.shown
                and QApplication.activePopupWidget() is None
                and not self._popover_open()
                and self.isActiveWindow()
                and now - self._cursor_still_since >= self.CURSOR_HIDE_S):
            QApplication.setOverrideCursor(Qt.CursorShape.BlankCursor)
            self._cursor_hidden = True

    def _show_cursor(self) -> None:
        if self._cursor_hidden:
            self._cursor_hidden = False
            QApplication.restoreOverrideCursor()

    # ----------------------------------------------- Windows frame (T27 Hide UI)
    RESIZE_BAND = 6          # px at the edges that resize the frameless window

    def nativeEvent(self, event_type, message):  # noqa: N802
        msg = win_frame.message(event_type, message)
        if (msg is not None and msg[0] == win_frame.WM_WINDOWPOSCHANGED
                and getattr(self, "_ui_ready", False) and self._pinned()
                and not win_frame.is_topmost(msg[1])):
            # Let Qt finish the native change before restoring the pinned z-order.
            QTimer.singleShot(0, self, self._sync_native_pin)
        if self._fullscreen:
            msg = None
        if msg is not None and msg[0] in (win_frame.WM_ENTERSIZEMOVE, win_frame.WM_EXITSIZEMOVE):
            self._end_proportional_resize()
            was_resizing, self._native_resizing = self._native_resizing, False
            self._native_size_move = msg[0] == win_frame.WM_ENTERSIZEMOVE
            if self._native_size_move:
                self._raise_pinned_window()
            elif USE_D3D11 and was_resizing:
                QTimer.singleShot(0, self.video, self.video.sync_surface)
        if msg is not None and msg[0] == win_frame.WM_SIZING:
            self._native_resizing = self._native_size_move
            if not win_frame.shift_down():
                self._end_proportional_resize()
            elif self._keep_aspect(int(msg[2]), msg[3]):              # T44
                return True, 1
        if msg is not None:
            kind, hwnd, wparam, lparam = msg
            unified_caption = getattr(self, "_windows_caption", False)
            if unified_caption and kind == win_frame.WM_NCCALCSIZE:
                win_frame.extend_caption_client(hwnd, wparam, lparam)
                return True, 0
            if unified_caption and self._ui_mode != "hidden":
                local = None
                if kind == win_frame.WM_NCHITTEST and getattr(self, "_ui_ready", False):
                    point = QPoint(*win_frame.hit_test_point(self, hwnd, lparam))
                    title = self._window_title
                    local = title.mapFrom(self, point)
                    if hit := self._resize_hit_test(point):
                        return True, hit
                if kind in (win_frame.WM_NCHITTEST, win_frame.WM_NCMOUSELEAVE):
                    hit = win_frame.caption_hit(msg)
                    if hit is not None:
                        return True, hit
                if local is not None and title.rect().contains(local):
                    hit = title.caption_hit_at(local)
                    if hit:
                        return True, hit
                    if title.childAt(local) is None:
                        return True, win_frame.HTCAPTION
            if self._clip_hide_ui and self._ui_mode == "hidden":
                # showNormal can paint a caption before _apply_layout restores
                # the canvas-only region on the way out of fullscreen.
                if kind == win_frame.WM_NCPAINT:
                    return True, 0
                if kind == win_frame.WM_NCACTIVATE and not self.isMinimized():
                    return True, win_frame.activate_without_frame_paint(hwnd, wparam)
            if self._frame_hidden:
                if (not self._clip_hide_ui and kind == win_frame.WM_NCCALCSIZE
                        and win_frame.calc_size(hwnd, wparam, lparam)):
                    return True, 0
                if kind == win_frame.WM_NCHITTEST:
                    point = win_frame.hit_test_point(self, hwnd, lparam)
                    hit = self._hit_test(QPoint(*point))
                    if hit:
                        return True, hit
        return super().nativeEvent(event_type, message)

    def _hit_test(self, pos: QPoint) -> int:
        """Edges resize, the shown title strip (outside its buttons) is the caption."""
        hit = self._resize_hit_test(pos)
        if hit:
            return hit
        strip = self._title_reveal.widget
        if self._title_reveal.shown and strip.isVisible():
            local = strip.mapFrom(self, pos)
            if strip.rect().contains(local) and not strip.over_button(local):
                return win_frame.HTCAPTION
        return 0

    def _resize_hit_test(self, pos: QPoint) -> int:
        if self.isMaximized():
            return 0
        if self._windows_caption and not self._frame_hidden:
            title = self._window_title
            local = title.mapFrom(self, pos)
            if title.rect().contains(local) and local.y() < self.RESIZE_BAND:
                return win_frame.HTTOP
            return 0
        area = self._canvas_rect() if self._clip_hide_ui else self.rect()
        point = pos - area.topLeft()
        return win_frame.edge_hit(point.x(), point.y(), area.width(), area.height(),
                                  self.RESIZE_BAND)

    # ================================================== window as PiP (group 6)
    def _video_aspect(self) -> float | None:
        dw, dh = self.video._display_dims()
        return dw / dh if dw and dh else None

    def _lock_canvas_aspect(self) -> float | None:
        if getattr(self, "_sizing_aspect", None) is None:
            self._sizing_aspect = win_frame.drag_aspect(
                self.video.width(), self.video.height(), self._video_aspect())
            if self._sizing_aspect is not None:
                self.video.begin_proportional_resize()
        return self._sizing_aspect

    def _end_proportional_resize(self) -> None:
        self._sizing_aspect = None
        self._mac_resize_constraints = None
        self.video.end_proportional_resize()

    def _mac_proportional_size(self, width, height, frame_width, frame_height):
        if self._fullscreen or self.isMaximized():
            return width, height
        aspect = self._lock_canvas_aspect()
        if aspect is None:
            return width, height
        if self._mac_resize_constraints is None:
            delta_w = abs(width - frame_width) / aspect
            delta_h = abs(height - frame_height)
            if max(delta_w, delta_h) < 0.5:
                return width, height
            # AppKit compares its next proposal with the already constrained
            # frame. Latch the dominant axis before that feedback can flip it.
            extra_w = round(frame_width) - self.video.width()
            extra_h = round(frame_height) - self.video.height()
            border_w = round(frame_width) - self.width()
            border_h = round(frame_height) - self.height()
            minimum = self.minimumSize().expandedTo(self.minimumSizeHint())
            screen = self.screen().availableGeometry()
            self._mac_resize_constraints = (
                extra_w, extra_h, minimum.width() + border_w, minimum.height() + border_h,
                screen.width(), screen.height(), delta_w >= delta_h)
        extra_w, extra_h, min_w, min_h, max_w, max_h, by_width = self._mac_resize_constraints
        return win_frame.proportional_size(
            round(width), round(height), extra_w, extra_h, aspect, min_w, min_h, max_w, max_h, by_width)

    def _keep_aspect(self, edge: int, lparam) -> bool:
        """T44: Shift while dragging an edge/corner keeps the proportions (like
        Photoshop) — T106: the video area's current ones, not the picture's. Works in physical px — WM_SIZING's RECT is the native window
        rect, so the window's own size is taken from Windows too (not Qt's frame)."""
        aspect = self._lock_canvas_aspect()
        native = win_frame.window_size(self.winId())
        if aspect is None or native is None:
            return False
        rect = win_frame.sizing_rect(lparam)
        before = (rect.left, rect.top, rect.right, rect.bottom)
        dpr = self.devicePixelRatioF()
        win_w, win_h, invisible_w, invisible_h = native
        # what isn't video: panels + the native frame with its invisible borders
        extra_w = win_w - round(self.video.width() * dpr)
        extra_h = win_h - round(self.video.height() * dpr)
        border_w = win_w - round(self.width() * dpr)
        border_h = win_h - round(self.height() * dpr)
        min_size = self.minimumSize().expandedTo(self.minimumSizeHint())
        min_w = round(min_size.width() * dpr) + border_w
        min_h = round(min_size.height() * dpr) + border_h
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        max_w = round(screen.width() * dpr) + invisible_w      # the visible window = screen
        max_h = round(screen.height() * dpr) + invisible_h
        win_frame.keep_aspect(rect, edge, extra_w, extra_h, aspect, min_w, min_h, max_w, max_h)
        if _SIZING_LOG:
            _sizing_log(f"edge {edge} aspect {aspect:.4f} dpr {dpr} window {win_w}x{win_h} "
                        f"video {self.video.width()}x{self.video.height()} extra {extra_w}x{extra_h} "
                        f"min {min_w}x{min_h} max {max_w}x{max_h} rect {before} -> "
                        f"{(rect.left, rect.top, rect.right, rect.bottom)}")
        return True

    def fit_window_to_video(self) -> None:
        """T43 Ctrl+Shift+R: once, size the window so the picture fits without bars.
        Width stays; the height follows. Too tall for the screen → the height stops at
        the screen and the width shrinks instead (down to the window's minimum)."""
        if self.info is None or self._fullscreen:
            return
        self.video.zoom_fit()
        if self.isMaximized():
            self.showNormal()
            QTimer.singleShot(0, self._fit_window_now)     # let the restore settle
        else:
            self._fit_window_now()

    def _fit_window_now(self) -> None:
        """Horizontal video: the width stays, the height follows. Vertical or square:
        the height stays, the width follows (a wide, low window → the bars at the sides
        go). Whatever doesn't fit the screen shrinks both; the window's minimum wins
        (a tall video with the full panels keeps its side bars)."""
        aspect = self._video_aspect()
        if aspect is None:
            return
        extra_w = self.width() - self.video.width()
        extra_h = self.height() - self.video.height()
        frame = self.frameGeometry()
        border_w, border_h = frame.width() - self.width(), frame.height() - self.height()
        screen = (self.screen() or QApplication.primaryScreen()).availableGeometry()
        max_w, max_h = screen.width() - border_w, screen.height() - border_h
        min_size = self.minimumSize().expandedTo(self.minimumSizeHint())
        min_w, min_h = min_size.width(), min_size.height()

        def by_width(w: int) -> tuple[int, int]:
            return w, round((w - extra_w) / aspect) + extra_h

        def by_height(h: int) -> tuple[int, int]:
            return round((h - extra_h) * aspect) + extra_w, h

        if aspect > 1:
            w, h = by_width(min(self.width(), max_w))
        else:
            w, h = by_height(min(self.height(), max_h))
        if h > max_h:                        # too tall for the screen
            w, h = by_height(max_h)
        if w > max_w:                        # too wide for the screen
            w, h = by_width(max_w)
        if h < min_h:                        # too low: the minimum height, wider
            w, h = by_height(min_h)
        if w < min_w:                        # too narrow: the minimum width, taller
            w, h = by_width(min_w)
            if h > max_h:                    # …unless that leaves the screen: keep bars
                h = max(min_h, min(self.height(), max_h))
        w = max(min_w, min(w, max_w))
        h = max(min_h, min(h, max_h))
        self.resize(w, h)
        # keep the whole window on the screen
        frame = self.frameGeometry()
        x = min(max(frame.x(), screen.x()), screen.right() + 1 - frame.width())
        y = min(max(frame.y(), screen.y()), screen.bottom() + 1 - frame.height())
        if (x, y) != (frame.x(), frame.y()):
            self.move(x, y)

    def _pinned(self) -> bool:
        return self.config.flag("pin_on_top")

    def toggle_pin(self) -> None:
        """T45 Ctrl+Shift+A: stay above other windows (also in fullscreen); remembered."""
        self.config.set_flag("pin_on_top", not self._pinned())
        self._apply_pin()
        self.toast.show_message("Pinned on Top" if self._pinned() else "Unpinned",
                                action=False, ms=1200)

    def _sync_mac_popovers(self) -> None:
        mac = self._mac_fullscreen_observer
        if mac is None or not self.isVisible():
            return
        for panel in (self._settings_popover, self._hotkeys_popover):
            if panel is not None and panel.isVisible():
                mac.sync_popover(panel, self.isMinimized(),
                                 QApplication.applicationState() == Qt.ApplicationState.ApplicationActive)

    def _apply_pin(self) -> None:
        if self._mac_fullscreen_observer is not None:
            if self.isVisible():
                self._mac_fullscreen_observer.set_pinned(self._pinned())
                self._sync_mac_popovers()
            return
        if not win_frame.ENABLED or not self.isVisible():
            return
        win_frame.set_topmost(self.winId(), self._wants_topmost())
        # Qt's fullscreen/normal switches may reset the z-order after this event
        QTimer.singleShot(50, self, self._sync_native_pin)

    def _wants_topmost(self) -> bool:
        live_fullscreen = (self._clip_hide_ui and USE_D3D11
                           and self.video.live_fullscreen_enabled and self.isFullScreen())
        return self._pinned() or live_fullscreen

    def _sync_native_pin(self) -> None:
        if self.isVisible() and not self.isMinimized():
            hwnd = self.winId()
            topmost = self._wants_topmost()
            if win_frame.is_topmost(hwnd) != topmost:
                win_frame.set_topmost(hwnd, topmost)

    def _raise_pinned_window(self) -> None:
        if win_frame.ENABLED and self.isVisible() and not self.isMinimized() and self._pinned():
            win_frame.set_topmost(self.winId(), True)

    def _restore_mac_control_tracking(self) -> None:
        mac = self._mac_fullscreen_observer
        if mac is None or self._mac_fs_pending is not None:
            return
        if QApplication.activePopupWidget() is None:
            mac.restore_control_tracking()
            if mac.is_key_window() and not self.isActiveWindow():
                self.activateWindow()
        if USE_IOSURFACE:
            self._mac_scroll_target = None
            self.timeline.stop_trackpad_pan()
            self.video.stop_trackpad_pan()
        self._sync_mac_button_hover()

    def _sync_mac_timeline_hover(self) -> None:
        pos = QCursor.pos()
        timeline = self.timeline
        hovered = (self._controls_window_active() and QApplication.activePopupWidget() is None
                   and self.childAt(self.mapFromGlobal(pos)) is timeline)
        timeline.sync_ruler_hover(hovered)
        # AppKit can miss mouse moves and leaves after changing Hide UI.
        if self._fullscreen or self._mac_fs_pending is not None:
            return
        if hovered and self._window_drag_button is None and QWidget.mouseGrabber() in (None, timeline):
            timeline.sync_fullscreen_cursor(timeline.mapFromGlobal(pos), QApplication.queryKeyboardModifiers())
        elif timeline._trim_hover is not None and not timeline.is_dragging() and timeline._pan is None:
            timeline._set_trim_hover(None)

    def _mac_scroll_wheel(self, pixel_x, pixel_y, wheel_x, wheel_y, phase, inverted) -> bool:
        # Keep a gesture on its starting surface across AppKit style changes
        # and the handoff to momentum. A handled event must not reach Qt twice.
        mac = self._mac_fullscreen_observer
        if (mac is None or not self._controls_window_active()
                or self._mac_fs_pending is not None or QApplication.activePopupWidget() is not None
                or QWidget.mouseGrabber() is not None or mac.mouse_buttons_down()):
            self._mac_scroll_target = None
            return False
        scroll = (Qt.ScrollPhase.NoScrollPhase, Qt.ScrollPhase.ScrollBegin,
                  Qt.ScrollPhase.ScrollUpdate, Qt.ScrollPhase.ScrollEnd,
                  Qt.ScrollPhase.ScrollMomentum)[phase]
        global_pos = QCursor.pos()
        hit = self.childAt(self.mapFromGlobal(global_pos))
        if scroll == Qt.ScrollPhase.NoScrollPhase:
            self._mac_scroll_target = None
            target = self.timeline if hit is self.timeline else None
        else:
            if scroll == Qt.ScrollPhase.ScrollBegin or self._mac_scroll_target is None:
                if hit is self.timeline:
                    self._mac_scroll_target = "timeline"
                elif hit is self.video and self.video.has_video and not self.video.is_fit():
                    self._mac_scroll_target = "canvas"
                else:
                    self._mac_scroll_target = "qt"
            if self._mac_scroll_target == "canvas":
                # Never turn a pan's tail into a scrub if Fit was restored.
                if not self.video.has_video or self.video.is_fit():
                    self.video.stop_trackpad_pan()
                    return True
                target = self.video
            elif self._mac_scroll_target == "timeline":
                target = self.timeline
            else:
                return False
        if target is None or not target.isVisible():
            return False
        if target is self.timeline and self.timeline.duration <= 0:
            return False
        wheel = QWheelEvent(QPointF(target.mapFromGlobal(global_pos)), QPointF(global_pos),
                            QPoint(round(pixel_x), round(pixel_y)),
                            QPoint(round(wheel_x * 120), round(wheel_y * 120)),
                            Qt.MouseButton.NoButton, QApplication.queryKeyboardModifiers(),
                            scroll, inverted)
        if scroll in (Qt.ScrollPhase.ScrollBegin, Qt.ScrollPhase.NoScrollPhase):
            if target is self.video:
                self.timeline.stop_trackpad_pan()
            else:
                self.video.stop_trackpad_pan()
        target.wheelEvent(wheel)
        return True

    def _controls_window_active(self) -> bool:
        mac = self._mac_fullscreen_observer
        return mac.is_key_window() if mac else self.isActiveWindow()

    def _sync_mac_button_hover(self, *, polling: bool = False) -> None:
        hovered = None
        active = self._controls_window_active()
        popup = QApplication.activePopupWidget()
        candidate = None
        if active and popup is None:
            candidate = self._central.childAt(self._central.mapFromGlobal(QCursor.pos()))
            while candidate is not None and not isinstance(candidate, QPushButton):
                candidate = candidate.parentWidget()
            if isinstance(candidate, QPushButton) and candidate.isEnabled():
                hovered = candidate
        # Keep the hit test live. Only defer the full button scan while idle.
        if (polling and self._window_drag_button is None and self._mac_fs_pending is None
                and QWidget.mouseGrabber() is None and not QApplication.mouseButtons()):
            key = (hovered, active, popup is not None, self._ui_mode, self._fullscreen, self.isMinimized())
            now = time.monotonic()
            if key == self._mac_hover_key and now < self._mac_hover_refresh:
                return
            self._mac_hover_key = key
            self._mac_hover_refresh = now + 0.15
        else:
            self._mac_hover_key = None
        # Changing the AppKit window style can drop Qt enter/leave events.
        for button in self._central.findChildren(QPushButton):
            over = button is hovered
            theme.set_flag(button, "hovered", over)
            if button.underMouse() != over:
                button.setAttribute(Qt.WidgetAttribute.WA_UnderMouse, over)
                button.update()
            if isinstance(button, _ClearButton):
                button.sync_hover_icon(over)

    def showEvent(self, event) -> None:  # noqa: N802
        super().showEvent(event)
        if (sys.platform == "darwin" and QApplication.platformName() == "cocoa"
                and self._mac_fullscreen_observer is None):
            from .mac_fullscreen import FullscreenObserver

            self._mac_fullscreen_observer = FullscreenObserver(
                self.effectiveWinId, self._mac_will_change_fullscreen,
                self.toggle_fullscreen if self._v2_layout else None,
                borderless=USE_IOSURFACE)
            QApplication.instance().applicationStateChanged.connect(self._sync_mac_popovers)
            if USE_IOSURFACE:
                self.video.install_scroll_monitor(self._mac_scroll_wheel)
                self.video.install_proportional_resize(
                    self.effectiveWinId(), self._mac_proportional_size, self._end_proportional_resize,
                    self._window_title.align_caption_after_native_resize if self._v2_layout else None)
            if USE_IOSURFACE and self._ui_mode == "hidden":
                with self.video.canvas_transition():
                    self._apply_layout()
        if self._pinned():
            QTimer.singleShot(0, self._apply_pin)
        if not self._update_scheduled:
            self._update_scheduled = True
            QTimer.singleShot(0, self._show_cached_update)
            QTimer.singleShot(updates.AUTO_DELAY_MS, self._auto_update_check)

    # ========================================================= updates (T33)
    def _auto_update_check(self) -> None:
        """Silent, at most once a day (no limit with the QTC_UPDATE_URL test source)."""
        if not self.config.flag("update_auto"):
            return
        state = self.config.update_state(updates.source_url())
        try:
            last = float(state["last_check"] or 0)
        except ValueError:
            last = 0.0
        if updates.is_test_source() or not 0 <= time.time() - last < updates.DAY:
            if self.updates.check(manual=False) and not updates.is_test_source():
                self.config.set_update_state(updates.source_url(), last_check=str(int(time.time())))

    def _update_checked(self, ok: bool, version: str, page: str, _manual: bool) -> None:
        if ok:
            self.config.set_update_state(updates.source_url(), last_check=str(int(time.time())),
                                         latest=version, page=page)
            self._show_cached_update()

    def _show_cached_update(self) -> None:
        if self.info is not None:
            return
        known = self.config.update_state(updates.source_url())
        version = known["latest"]
        if not updates.is_newer(version):
            if self._update_button is not None:
                self._update_button.hide()
            return
        if self._update_button is None:
            self._update_button = button(tooltip="Open the release page")
            self._update_button.setParent(self.video)
            if USE_D3D11:
                self.video.watch_control(self._update_button)
            self._update_button.clicked.connect(self._open_update_page)
        self._update_page = known["page"] or updates.RELEASES_URL
        self._update_button.setText(f"Update to {version}")
        self._update_button.adjustSize()
        self._place_update_button()
        self._update_button.show()

    def _place_update_button(self) -> None:
        self._update_button.move((self.video.width() - self._update_button.width()) // 2,
                                 self.video.height() // 2 + 26)

    def _place_empty_open_button(self) -> None:
        control = self._empty_open_button
        control.move(self.video.rect().center() - control.rect().center())

    def _open_update_page(self) -> None:
        QDesktopServices.openUrl(QUrl(self._update_page))

    # ========================================================= zoom (T20)
    def zoom_fit(self) -> None:
        if self.info is not None:
            self.video.zoom_fit()
            self._zoom_toast()

    def zoom_actual(self) -> None:
        if self.info is not None:
            self.video.zoom_actual()
            self._zoom_toast()

    def _zoom_toast(self) -> None:
        """T101: every zoom step (wheel, Ctrl+0, Ctrl+1) shows the zoom; one toast,
        updated in place."""
        if self.info is not None and self.video.has_video:
            self.toast.show_message(self.video.zoom_text(), action=False, ms=1200)

    def _stem(self) -> str:
        """Base name for exports: the file's stem, or the sequence name (shot_#### → shot)."""
        if self.info is not None and self.info.sequence is not None:
            return self.info.sequence.stem
        return self.source.stem

    def _last_frame_number(self) -> int:
        info = self.info
        if info.sequence is not None:
            return info.sequence.numbers[-1]
        return round(info.duration * (info.fps or 0.0))

    def _asks_where(self) -> bool:
        return self.config.get("save_to") == "ask"

    def _export_title(self) -> str:
        """T42: the button's label; "…" = a dialog will open."""
        return "Export to…" if self._asks_where() else "Export"

    def _config_changed(self) -> None:
        self.export_button.set_idle_text(self._export_title())
        if self._v2_layout and self.info is None:
            start_format = self.config.start_format()
            self.fmt = start_format if start_format in FORMATS else "mp4"
            self._show_format()

    def export(self, ask: bool = False) -> None:
        """T42: Ctrl+E — next to the source, Ctrl+Shift+E — asks where (Save / Save As);
        Save To only decides what the button does."""
        if self.info is None or self.worker is not None:
            return
        if self._kind() == "png":
            if self._single_frame():
                self._export_png_frame(ask)        # 12.21a: one file, no folder
            else:
                self._export_png(ask)
            return
        kind, suffix = self._kind(), self._suffix()
        default = self.source.with_name(f"{self._stem()}.cut{suffix}")

        if not ask:
            self._start_export(unique_path(default))
            return

        file_filter = {
            "mp4": "MP4 (*.mp4);;Matroska (*.mkv);;QuickTime (*.mov)",
            "gif": "GIF (*.gif)",
        }.get(kind, f"Source container (*{suffix})")
        filename, _ = QFileDialog.getSaveFileName(self, "Export", str(default), file_filter)
        if not filename:
            return
        output = Path(filename)
        if not output.suffix:
            output = output.with_suffix(suffix)
        out_suffix = output.suffix.lower()
        if kind == "mp4" and out_suffix not in PRECISE_CONTAINERS:
            self._error("Export", "Re-encoding writes MP4, MKV or MOV.")
            return
        if kind == "gif" and out_suffix != ".gif":
            self._error("Export", "GIF export writes a .gif file.")
            return
        if kind in ("copy", "prores") and out_suffix != self.source.suffix.lower():
            self._error("Export", f"Original keeps the source container ({self.source.suffix}).")
            return
        if same_path(output, self.source):
            # Export never replaces the source — export, then delete it by hand.
            self._error("Export", "Choose another name — Export never replaces the source.")
            return
        self._start_export(output.resolve())

    def _trim_range(self) -> tuple[float, float]:
        """(start, duration). Trim off → the whole file; Out is the boundary after the
        last exported frame (AE / Resolve), so the length is Out − In."""
        info = self.info
        if not self.trim_button.isChecked():
            return 0.0, info.duration
        start = self.trim_in
        return start, max(info.frame_duration, min(self.trim_out, info.duration) - start)

    def _start_export(self, output: Path) -> None:
        info = self.info
        kind = self._kind()
        start, duration = self._trim_range()
        if start > 0 and kind != "copy":
            # FFmpeg starts at the first frame at/after -ss: aim a bit early → the In frame
            quarter = info.frame_duration / 4
            start, duration = start - quarter, duration
        start_number = 0
        if kind == "png":      # output = folder; frames are numbered by source frame (T19b)
            fps = info.fps or 0.0
            start_number = round(start * fps)          # rounds back to the In frame
            if info.sequence is not None:              # T36: the In frame's own number
                first, _count = sequence_range(info, start, duration)
                start_number = info.sequence.numbers[first]
            if output.suffix.lower() != ".png":      # a folder for the sequence
                output.mkdir(parents=True, exist_ok=True)
                output = png_pattern(output, self._stem(), self._last_frame_number())
        try:
            job = ExportJob(
                source=self.source, info=info,
                temporary_output=output if kind == "png" else temporary_output(output),
                final_output=output, start_number=start_number,
                start=start, duration=duration, crop=self._effective_crop(),
                fast=kind == "copy",
                crf=self.config.crf, preset=self.config.preset,
                gif_quality=self.config.gif_quality,
                audio=self.audio if kind != "gif" else None,
                subtitle=self.subtitle, scale=self.scale,
                output_size=self._custom_output_size(self._scale_width),
                requested_width=self._scale_width,
                fps=self._target_fps(), kind=kind,
                palette=palette_path(output) if kind == "gif" else None,
            )
            if kind == "gif":
                commands, warning = build_gif_commands(job)
            elif kind == "png":
                command, warning = build_png_command(job)
                commands = [command]
            else:
                command, warning = build_ffmpeg_command(job)
                commands = [command]
        except Exception as exc:
            self._error("Export", str(exc))
            return

        self.job = job
        self.video.pause()
        self.worker = ExportWorker(commands, job.duration, self)
        self.worker.progress_changed.connect(self.export_button.set_progress)
        self.worker.completed.connect(self._export_done)
        self.worker.finished.connect(self.worker.deleteLater)
        self.export_button.set_busy(True)
        self._update_enabled()
        self.worker.start()
        if warning:
            self.toast.show_message(warning, action=False, error=True, ms=8000)

    def _export_done(self, success: bool, error: str) -> None:
        job, self.job, self.worker = self.job, None, None
        self.export_button.set_busy(False)
        self.export_button.setEnabled(True)
        self._update_enabled()
        if job is None:
            return
        if job.palette is not None:
            self._remove(job.palette)       # always: success, cancel or error
        if job.kind == "png":
            self._png_done(job, success, error)
            return

        if not success:
            self._remove(job.temporary_output)
            if error:
                self._error("Export error" if job.kind == "gif" else "FFmpeg error", error)
            else:
                self.toast.show_message("Export cancelled", action=False, ms=3000)
            return

        try:
            validate_video(job.temporary_output)
        except Exception as exc:
            self._remove(job.temporary_output)
            self._error("Export failed", str(exc))
            return

        position = self._position()
        try:
            commit_output(job.temporary_output, job.final_output)
        except Exception as exc:
            # Keep the finished temp file — the export itself succeeded.
            self._error(
                "Could not move the result into place",
                f"{exc}\n\nThe exported file is kept here:\n{job.temporary_output}",
            )
            return

        self.toast.show_message(f"Saved: {job.final_output.name}", action=True)
        self._toast_path = job.final_output
        self.video.seek(position)
        self._remember_export(job)

    def _remember_export(self, job: ExportJob) -> None:
        self.config.set("last_format", job.kind)      # T25: Last Used
        if self._v2_layout:
            if job.requested_width is not None:
                self.config.set("custom_width", str(job.requested_width))
            mode = "W" if job.output_size is not None else f"{job.scale:.2f}"
            self.config.set("last_scale", mode)

    # --------------------------------------------------------- PNG (T19b)
    def _export_png(self, ask: bool) -> None:
        """Frames go straight into a folder: name.cut\\ next to the source, or a picked one."""
        if not ask:
            folder = self.source.with_name(f"{self._stem()}.cut")
            counter = 2
            while folder.exists():
                folder = self.source.with_name(f"{self._stem()}.cut-{counter}")
                counter += 1
        else:
            chosen = QFileDialog.getExistingDirectory(self, "Export PNG sequence to",
                                                      str(self.source.parent))
            if not chosen:
                return
            folder = Path(chosen)
        self._start_export(folder)

    def _single_frame(self) -> bool:
        return round(self._trim_range()[1] / self._step(False)) <= 1

    def _in_frame_number(self) -> int:
        start = self._trim_range()[0]
        if self.info.sequence is not None:          # T36: the frame's own number
            first, _count = sequence_range(self.info, start, self._step(False))
            return self.info.sequence.numbers[first]
        return round(start * (self.info.fps or 0.0))

    def _export_png_frame(self, ask: bool) -> None:
        """12.21a: a single frame → name_0177.png next to the source (no name.cut folder);
        Export to… asks for the file. Numbered like the sequence export (T19b)."""
        digits = max(4, len(str(max(0, self._last_frame_number()))))
        default = self.source.with_name(f"{self._stem()}_{self._in_frame_number():0{digits}d}.png")
        if not ask:
            self._start_export(unique_path(default))
            return
        filename, _ = QFileDialog.getSaveFileName(self, "Export frame", str(default), "PNG (*.png)")
        if not filename:
            return
        output = Path(filename)
        if output.suffix.lower() != ".png":
            output = output.with_suffix(".png")
        if same_path(output, self.source):
            self._error("Export", "Choose another name — Export never replaces the source.")
            return
        self._start_export(output.resolve())

    @staticmethod
    def _png_frames(job: ExportJob) -> list[Path]:
        # No glob: names like "[VCB-Studio] …" contain [ ] — glob wildcards.
        folder = job.final_output.parent
        prefix = job.final_output.name.split("%")[0]
        try:
            return sorted(p for p in folder.iterdir()
                          if p.name.startswith(prefix) and p.suffix.lower() == ".png")
        except OSError:
            return []

    def _png_done(self, job: ExportJob, success: bool, error: str) -> None:
        if "%" not in job.final_output.name:         # 12.21a: a single frame file
            if success and job.final_output.exists():
                self._toast_path = job.final_output
                self.toast.show_message(f"Saved: {job.final_output.name}", action=True)
                self._remember_export(job)
                return
            self._remove(job.final_output)
            if error:
                self._error("FFmpeg error", error)
            else:
                self.toast.show_message("Export cancelled", action=False, ms=3000)
            return
        folder = job.final_output.parent
        self._drop_gap_frames(job)
        count = len(self._png_frames(job))
        self._toast_path = folder
        if success:
            self.toast.show_message(f"Saved: {folder.name} · {count} frames", action=True)
            self._remember_export(job)
            return
        if count == 0:
            try:
                folder.rmdir()           # only if empty — never touches the user's files
            except OSError:
                pass
        if error:
            self._error("FFmpeg error", error)
        elif count:
            # T19c: frames written so far stay, like other programs do
            self.toast.show_message(f"Export cancelled · {count} frames kept", action=True)
        else:
            self.toast.show_message("Export cancelled", action=False, ms=3000)

    @staticmethod
    def _drop_gap_frames(job: ExportJob) -> None:
        """T36: missing source frames stay missing in a .png export (shot_1012.png isn't
        written) — the numbering keeps matching the source, the gap stays visible."""
        sequence = job.info.sequence
        if sequence is None:
            return
        for first, last in sequence.missing():
            for number in range(first, last + 1):
                try:
                    (job.final_output.parent / (job.final_output.name % number)).unlink(
                        missing_ok=True)
                except (OSError, TypeError):
                    pass

    # ---------------------------------------------------- Copy Frame (T19a)
    def copy_frame(self) -> None:
        """Exact current frame → clipboard as PNG, with crop and scale. Runs in the
        background (FFmpeg), the UI stays responsive."""
        if self.info is None or self._frame_process is not None:
            return
        # mpv reports the frame's start; a quarter frame back keeps FFmpeg on the same
        # frame (T92: half a frame sits exactly on the rounding edge of a 1/60 time base —
        # 60 fps OBS .mp4 gave the previous frame on every third frame). Same as export.
        time_pos = max(0.0, self._position() - self.info.frame_duration / 4)
        command = build_frame_command(self.source, self.info, time_pos,
                                      self._effective_crop(exact=True), self.scale,
                                      output_size=self._custom_output_size(self._scale_width, copy_frame=True))
        process = QProcess(self)
        process.setProgram(command[0])
        process.setArguments(command[1:])
        process.finished.connect(lambda *_: self._frame_copied(process))
        process.errorOccurred.connect(lambda *_: self._frame_copied(process))
        self._frame_process = process
        process.start()

    def _frame_copied(self, process: QProcess) -> None:
        if self._frame_process is not process:
            return
        self._frame_process = None
        data = bytes(process.readAllStandardOutput())
        process.deleteLater()
        image = QImage.fromData(data, "PNG")
        if image.isNull():
            self.toast.show_message("Could not copy the frame", action=False, error=True, ms=4000)
            return
        mime = QMimeData()
        mime.setImageData(image)
        if image.hasAlphaChannel():
            # T36: the bitmap formats drop transparency; Figma, Photoshop and browsers
            # read the PNG one
            mime.setData("PNG", data)
            mime.setData("image/png", data)
        QApplication.clipboard().setMimeData(mime)
        self.toast.show_message(f"Frame copied · {image.width()}×{image.height()}",
                                action=False, ms=2500)

    def _show_settings(self) -> None:
        """Ctrl+K opens Settings; pressed again (focus on the main window) closes it."""
        if self._settings_popover is not None and self._settings_popover.isVisible():
            self._settings_popover.close()
            return
        popover = self.settings_popover
        self._sync_settings_encoder()
        popover.popup_over(self.video)

    def _sync_settings_encoder(self) -> None:
        """T16b/T145: Quality/Speed follow the active export format (MP4 or GIF).
        T56: Settings can stay open while the format changes, so this follows every format change."""
        if self._settings_popover is not None:
            kind = self._kind()
            if kind == "mp4" or (not self._v2_layout and self.info is None):
                mode = "mp4"
            elif kind == "gif":
                mode = "gif"
            else:
                mode = "none"
            self._settings_popover.set_encoder_mode(mode)

    @staticmethod
    def _remove(path: Path) -> None:
        try:
            path.unlink(missing_ok=True)
        except OSError:
            pass

    def _show_in_folder(self) -> None:
        if self._toast_path is not None:
            self._reveal_file(self._toast_path)

    @staticmethod
    def _reveal_file(path: Path) -> None:
        if sys.platform == "win32":
            subprocess.Popen(f'explorer /select,"{path}"')
        elif sys.platform == "darwin":
            QProcess.startDetached("/usr/bin/open", ["-R", str(path)])
        else:
            QDesktopServices.openUrl(QUrl.fromLocalFile(str(path.parent)))

    # ============================================================ helpers
    def _toggle_v2_tool(self, tool: _FloatingTool) -> None:
        self._v2_open_tool = None if self._v2_open_tool is tool else tool
        self._place_v2_tools()

    def _toggle_export_settings(self) -> None:
        if self.info is None:
            return
        settings = self._export_settings
        opened = settings.isChecked() if self.sender() is settings else not settings.isChecked()
        if not opened and self._export_panel.isAncestorOf(QApplication.focusWidget()):
            self.video.setFocus()
        settings.setChecked(opened)
        self._place_v2_tools()
        if opened:
            self.format_button.setFocus(Qt.FocusReason.ShortcutFocusReason)

    @staticmethod
    def _v2_tool_presentation(tools, available, gap):
        for style in ("full", "summary"):
            width = sum(tool.width_for(style) for tool in tools)
            if width + gap * (len(tools) - 1) <= available:
                return style
        return "compact"

    def _place_v2_tools(self) -> None:
        if not self._ui_ready:
            return
        active = []
        preview = (self._crop_tool if self._crop_drag_preview else
                   self._trim_tool if self.timeline.trim_preview is not None else None)
        for tool, toggle in self._v2_tools.items():
            if self.info is not None and (toggle.isChecked() or tool is preview):
                active.append(tool)
            else:
                tool.hide()
                tool.compact.hide()
        if self._v2_open_tool not in active:
            self._v2_open_tool = None
        self._v2_tools_top = None
        margin = theme.HGAP
        area = self._overlay_area()
        timeline_bottom = area.bottom() + 1 - self._panels_layout.contentsMargins().bottom()
        bottom = timeline_bottom - self.transport_bar.height() - margin
        if self._export_settings.isChecked() and self.info is not None:
            export_layout = self._export_panel.layout()
            export_layout.activate()
            width = export_layout.sizeHint().width()
            right = area.right() + 1 - self._panels_layout.contentsMargins().right() - margin
            self._export_panel.setGeometry(right - width, bottom - _FloatingTool.HEIGHT,
                                           width, _FloatingTool.HEIGHT)
            self._export_panel.show()
            self._export_panel.raise_()
            self._v2_tools_top = self._export_panel.y()
        else:
            self._export_panel.hide()
        if active:
            available = area.width() - 2 * margin
            if self._export_panel.isVisible():
                available = self._export_panel.x() - area.left() - 2 * margin
            style = self._v2_tool_presentation(active, available, margin)
            compact = style == "compact"
            if not compact:
                self._v2_open_tool = None
            widths = [tool.width_for(style) for tool in active]
            width = sum(widths) + margin * (len(active) - 1)
            top = bottom - _FloatingTool.HEIGHT
            x = area.left() + (area.width() - width) // 2
            if self._export_panel.isVisible():
                if width > available:
                    top = self._export_panel.y() - margin - _FloatingTool.HEIGHT
                else:
                    x = area.left() + margin + (available - width) // 2
            for tool, tool_width in zip(active, widths):
                tool.set_presentation(style)
                row_panel = tool.compact if compact else tool
                row_panel.setGeometry(x, top, tool_width, _FloatingTool.HEIGHT)
                row_panel.show()
                row_panel.raise_()
                if not compact:
                    tool.compact.hide()
                elif tool is not self._v2_open_tool:
                    tool.hide()
                x += tool_width + margin
            self._v2_tools_top = top
            if self._v2_open_tool is not None:
                tool = self._v2_open_tool
                popup_width = tool.width_for("full")
                popup_x = min(tool.compact.x(), area.right() + 1 - margin - popup_width)
                popup_top = top - margin - _FloatingTool.HEIGHT
                tool.setGeometry(max(area.left() + margin, popup_x), popup_top,
                                 popup_width, _FloatingTool.HEIGHT)
                tool.show()
                tool.raise_()
                self._v2_tools_top = popup_top
        if sys.platform == "darwin":
            self._sync_crop_panel_opacity()
        if self.toast.isVisible():
            self.toast.reposition()
            self.toast.raise_above_video()

    def _update_enabled(self) -> None:
        loaded = self.info is not None
        idle = self.worker is None
        for widget in (self.in_field, self.out_field, self.d_field, *self.crop_fields.values()):
            widget.setEnabled(loaded and idle)
        self.fps_field.setEnabled(loaded and idle and bool(self.info and self.info.fps))
        self.time_field.setEnabled(loaded)
        for widget in (self.trim_button, self.crop_button, self.format_button, self.scale_button):
            widget.setEnabled(loaded and idle)
        self.play_button.setEnabled(loaded)
        self.loop_button.setEnabled(loaded)        # like ▶ — inactive until a file is open
        self.export_button.setEnabled(loaded)
        if self._v2_layout:
            self._export_settings.setEnabled(loaded)
            if not loaded:
                self._export_settings.setChecked(False)
            self.video.crop_editable = loaded and idle
            self.timeline.trim_editable = loaded and idle
            for tool in self._v2_tools:
                tool.clear.setEnabled(idle)
            for bar in (self._window_title, self.title_strip, self.transport_bar):
                theme.set_flag(bar, "emptyCanvas", not loaded)
            self._empty_open_button.setVisible(not loaded)
            self._place_empty_open_button()
            self._sync_window_recents()
            self._place_v2_tools()

    def _error(self, title: str, text: str) -> None:
        if self._early_audio_token is not None:
            self.video._finish_audio_swap(self._early_audio_token)
        box = QMessageBox(QMessageBox.Icon.NoIcon, title, text, QMessageBox.StandardButton.Ok, self)
        box.setTextFormat(Qt.TextFormat.PlainText)
        box.setTextInteractionFlags(
            Qt.TextInteractionFlag.TextSelectableByMouse
            | Qt.TextInteractionFlag.TextSelectableByKeyboard
        )
        for label in box.findChildren(QLabel):
            label.setWordWrap(True)
        box.exec()

    def dragEnterEvent(self, event) -> None:
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event) -> None:
        urls = event.mimeData().urls()
        if urls and urls[0].isLocalFile():
            self.open_path(Path(urls[0].toLocalFile()))

    def closeEvent(self, event: QCloseEvent) -> None:
        self._cancel_pending_open()
        if sys.platform == "darwin":
            relative_drag.cancel()
        if self.worker is not None:
            answer = QMessageBox.question(self, "Export in progress", "Cancel the export and quit?")
            if answer != QMessageBox.StandardButton.Yes:
                event.ignore()
                return
            self.worker.cancel()
            self.worker.wait(5000)
            if self.job is not None:
                self._remove(self.job.temporary_output)
                if self.job.palette is not None:
                    self._remove(self.job.palette)
        if self._fullscreen and self._window_geometry is not None:
            self.config.set_geometry(self._window_geometry)   # T22: fullscreen isn't remembered
        else:
            self.config.set_geometry(self.saveGeometry())
        if self._mac_fullscreen_observer is not None:
            if self._mac_fs_pending is not None:
                self._mac_fs_pending.close()
                self._mac_fs_pending = None
            self._mac_fullscreen_observer.close()
            self._mac_fullscreen_observer = None
        if self._resize_input is not None:
            QApplication.instance().removeNativeEventFilter(self._resize_input)
            self._resize_input = None
        for popover in (self._settings_popover, self._hotkeys_popover):   # T56: not modal —
            if popover is not None:                                        # they'd keep the app alive
                popover.close()
        self._early_audio_token = None
        self._mac_poll_suspended = False
        self.poll.stop()
        self.video.finish_trackpad_swipe()
        self.video.shutdown()
        event.accept()
