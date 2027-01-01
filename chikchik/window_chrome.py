"""Title bar, caption controls, tooltips and hover bar presentation."""
from __future__ import annotations

import html
import math
import sys
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import (QEasingCurve, QPoint, QPointF, QPropertyAnimation, QRect, QRectF,
                            QSize, Qt, QTimer, QVariantAnimation)
from PySide6.QtGui import QColor, QCursor, QPainter, QPainterPath, QPen
from PySide6.QtWidgets import (QApplication, QGraphicsOpacityEffect, QHBoxLayout, QLabel,
                               QPushButton, QVBoxLayout, QWidget)

from . import theme, win_frame
from .video_backend import USE_IOSURFACE
from .widgets import button

if TYPE_CHECKING:
    from .main_window import MainWindow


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
        if sys.platform != "darwin":
            # On Windows these also provide native caption hit targets. Plain Qt
            # uses the same controls only when the toolbar floats over the video.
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
                     if not button.isHidden() and button.geometry().contains(pos)), 0)

    def _place_caption_buttons(self) -> int:
        window = self.window()
        if not window._windows_caption:
            for button in self._caption_buttons.values():
                button.setVisible(window._overlay)
            if not window._overlay:
                return 0
        right = self.width()
        width = win_frame.caption_button_width(window) if window._windows_caption else 3 * 46
        left = max(0, right - width)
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
