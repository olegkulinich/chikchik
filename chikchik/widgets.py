"""Small custom widgets: fields, buttons, timeline, popover, toast."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QKeyCombination, QPoint, QPointF, QRect, QRectF, QSize, Qt, QTimer, QVariantAnimation, QKeyCombination, Signal
from PySide6.QtGui import QColor, QKeyEvent, QKeySequence, QPainter, QPainterPath, QPen, QPolygonF
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QFrame,
    QHBoxLayout,
    QLabel,
    QLineEdit,
    QPushButton,
    QSizePolicy,
    QVBoxLayout,
    QWidget,
)

import math
import html
import sys
import time

from PySide6.QtGui import QCursor, QFont, QFontDatabase, QInputDevice, QPointingDevice

from . import perf_log, win_frame
from . import theme
from . import timecode

if sys.platform == "darwin":
    from .mac_relative_drag import relative_drag


def is_macos_trackpad_scroll(event) -> bool:
    # Cocoa also supplies pixel deltas for a wheel mouse. Phases distinguish
    # a continuous scroll stream from ordinary wheel notches.
    return sys.platform == "darwin" and event.phase() != Qt.ScrollPhase.NoScrollPhase


class TrackpadAxis:
    """Wait for intentional motion, then keep one axis for the scroll stream."""

    def __init__(self):
        self.reset()

    def reset(self) -> None:
        self.horizontal: bool | None = None
        self._pending = QPoint()

    def motion(self, delta: QPoint) -> int:
        if self.horizontal is None:
            self._pending += delta
            if max(abs(self._pending.x()), abs(self._pending.y())) < 3:
                return 0
            delta = self._pending
            self.horizontal = abs(delta.x()) > abs(delta.y())
        return delta.x() if self.horizontal else delta.y()


class TrackpadPan:
    """Use native momentum when delivered, or coast from the last pan samples."""

    def __init__(self, widget, move):
        self._widget = widget
        self._move = move
        self._timer = QTimer(widget)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setInterval(16)
        self._timer.timeout.connect(self._tick)
        self.stop()

    def stop(self) -> None:
        self._timer.stop()
        self._last = None
        self._velocity = QPointF()
        self._native = False
        self._accept_momentum = False

    def begin_pan(self) -> None:
        self.stop()
        # Cocoa can send a second, empty ScrollBegin at the momentum handoff.
        # The canvas already owns this pan, even without a velocity sample.
        self._accept_momentum = True

    def drag(self, delta: QPointF) -> None:
        if delta.isNull():
            return
        self._timer.stop()
        now = time.monotonic()
        dt = 0.016 if self._last is None else max(0.008, now - self._last)
        speed = delta / dt
        self._velocity = self._velocity * 0.45 + speed * 0.55 if dt < 0.060 else speed
        self._last = now
        self._accept_momentum = True
        self._move(delta)

    def coast(self, delta: QPointF) -> None:
        if self._accept_momentum and not delta.isNull():
            self._native = True
            self._timer.stop()
            self._move(delta)

    def release(self) -> None:
        if self._native:
            self.stop()
        elif (self._last is not None and time.monotonic() - self._last < 0.075
              and math.hypot(self._velocity.x(), self._velocity.y()) >= 90):
            self._tick_time = time.monotonic()
            self._timer.start()
        else:
            self.stop()

    def _tick(self) -> None:
        now = time.monotonic()
        dt = min(0.040, now - self._tick_time)
        self._tick_time = now
        self._velocity *= math.exp(-9.0 * dt)
        if (not self._widget.isVisible()
                or math.hypot(self._velocity.x(), self._velocity.y()) < 18
                or not self._move(self._velocity * dt)):
            self.stop()


def button(text: str = "", checkable: bool = False, tooltip: str = "") -> QPushButton:
    b = QPushButton(text)
    b.setCheckable(checkable)
    b.setFocusPolicy(Qt.FocusPolicy.NoFocus)
    b.setCursor(Qt.CursorShape.PointingHandCursor)
    if tooltip:
        b.setToolTip(tooltip)
    return b


KEY_GAP = 6     # B2-2b: name → key in tooltips (user sketch; was 16 like the menu)


def key_tip(text: str, key: str, note: str = "") -> str:
    """T48 (B2): tooltip with its key grey after the name. B2-2b (user sketch): key
    KEY_GAP after the name, optional grey `note` below (\\n = own line break, like
    Crop; at most 3 lines in all). No key and no note → plain text."""
    if not key and not note:
        return text
    cell = f'<td nowrap>{html.escape(text)}</td>'
    if key:
        cell += (f'<td nowrap style="padding-left: {KEY_GAP}px; color: {theme.DIM};">'
                 f'{html.escape(key).replace(" ", "&nbsp;")}</td>')
    line = f'<table cellspacing="0" cellpadding="0"><tr>{cell}</tr></table>'
    if not note:
        return line
    # own table for the name + key line: a long note can't push the key to the right
    rows = (f'<tr><td nowrap>{line}</td></tr>'
            f'<tr><td nowrap style="color: {theme.DIM};">'
            f'{html.escape(note).replace(chr(10), "<br>")}</td></tr>')
    return f'<table cellspacing="0" cellpadding="0">{rows}</table>'


# B2-2b: on another layout (RU…) a key still reads as its Latin key — the physical
# key (Windows virtual-key code), so "Щ" is recorded and matched as "O".
_VK_OEM = {0xBA: ";", 0xBB: "=", 0xBC: ",", 0xBD: "-", 0xBE: ".", 0xBF: "/",
           0xC0: "`", 0xDB: "[", 0xDC: "\\", 0xDD: "]", 0xDE: "'"}

# Carbon virtual key codes for the printable keys on a US ANSI keyboard.
_MAC_ANSI_KEYS = {
    0x00: "A", 0x01: "S", 0x02: "D", 0x03: "F", 0x04: "H", 0x05: "G",
    0x06: "Z", 0x07: "X", 0x08: "C", 0x09: "V", 0x0B: "B", 0x0C: "Q",
    0x0D: "W", 0x0E: "E", 0x0F: "R", 0x10: "Y", 0x11: "T", 0x12: "1",
    0x13: "2", 0x14: "3", 0x15: "4", 0x16: "6", 0x17: "5", 0x18: "=",
    0x19: "9", 0x1A: "7", 0x1B: "-", 0x1C: "8", 0x1D: "0", 0x1E: "]",
    0x1F: "O", 0x20: "U", 0x21: "[", 0x22: "I", 0x23: "P", 0x25: "L",
    0x26: "J", 0x27: "'", 0x28: "K", 0x29: ";", 0x2A: "\\", 0x2B: ",",
    0x2C: "/", 0x2D: "N", 0x2E: "M", 0x2F: ".", 0x32: "`",
}


def mac_physical_key(event: QKeyEvent) -> int | None:
    if sys.platform != "darwin":
        return None
    native_key = event.nativeVirtualKey()
    if native_key == 0 and event.key() not in (ord("A"), ord("Ф"), ord("ф")):
        return None  # A is key code 0; so are Qt events without native data.
    char = _MAC_ANSI_KEYS.get(native_key)
    return ord(char) if char else None


def portable_combo(event: QKeyEvent) -> str:
    """Key event → portable text ("Ctrl+Shift+T"), non-Latin letters as Latin."""
    key = int(event.key())
    if sys.platform == "win32" and 0x7F < key < 0x01000000:     # printable, not ASCII
        vk = event.nativeVirtualKey()
        if 0x30 <= vk <= 0x39 or 0x41 <= vk <= 0x5A:            # digits, A–Z = ASCII
            key = vk
        elif vk in _VK_OEM:
            key = ord(_VK_OEM[vk])
    elif 0x7F < key < 0x01000000:
        key = mac_physical_key(event) or key
    mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
    return QKeySequence(QKeyCombination(mods, Qt.Key(key))).toString(
        QKeySequence.SequenceFormat.PortableText)


def dim_label(text: str) -> QLabel:
    label = QLabel(text)
    label.setProperty("dim", True)
    return label


# ---------------------------------------------------------------- field


class _FieldEdit(QLineEdit):
    escaped = Signal()
    stepped = Signal(int, bool)      # ↑/↓: steps, coarse
    tabbed = Signal(bool)            # 12.24: Tab / Shift+Tab (backward)

    # Keys the field keeps for itself even if a window hotkey uses them
    # (←/→ move the text cursor instead of jumping frames).
    OWN_KEYS = (
        Qt.Key.Key_Escape, Qt.Key.Key_Return, Qt.Key.Key_Enter,
        Qt.Key.Key_Left, Qt.Key.Key_Right, Qt.Key.Key_Up, Qt.Key.Key_Down,
        Qt.Key.Key_Home, Qt.Key.Key_End, Qt.Key.Key_Backspace, Qt.Key.Key_Delete,
        Qt.Key.Key_Tab, Qt.Key.Key_Backtab,
    )

    def event(self, event):
        if event.type() == QEvent.Type.ShortcutOverride and event.key() in self.OWN_KEYS:
            event.accept()
            return True
        if event.type() == QEvent.Type.KeyPress \
                and event.key() in (Qt.Key.Key_Tab, Qt.Key.Key_Backtab):
            # 12.24: before QWidget's own focus chain (the edits aren't in it — NoFocus)
            self.tabbed.emit(event.key() == Qt.Key.Key_Backtab
                             or bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier))
            return True
        return super().event(event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        key = event.key()
        if key == Qt.Key.Key_Escape:
            self.escaped.emit()
            return
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Down):
            coarse = bool(event.modifiers() & Qt.KeyboardModifier.ShiftModifier)
            self.stepped.emit(1 if key == Qt.Key.Key_Up else -1, coarse)
            return
        super().keyPressEvent(event)
        if key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.clearFocus()


def _is_pen(event) -> bool:
    """Tablet pen (absolute positioning): warping the cursor would fight the pen."""
    try:
        device = event.pointingDevice()
        if device is None:
            return False
        return device.type() in (
            QInputDevice.DeviceType.Stylus, QInputDevice.DeviceType.Airbrush,
            QInputDevice.DeviceType.Puck,
        ) or device.pointerType() in (
            QPointingDevice.PointerType.Pen, QPointingDevice.PointerType.Eraser,
        )
    except Exception:
        return False


class FieldGroup(QWidget):
    """Fields that belong together (In/Out, X/Y/W/H) as one segmented block:
    a small gap in the window color between segments instead of a drawn line
    (1px strokes render unevenly at 125/150%), rounded outer corners only."""

    GAP = 2

    def __init__(self, fields: list, parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(self.GAP)
        for i, field in enumerate(fields):
            seg = "first" if i == 0 else "last" if i == len(fields) - 1 else "mid"
            field.setProperty("seg", seg)
            layout.addWidget(field)


class Field(QFrame):
    """Figma-style input: dim prefix (or icon) + value.

    Click on the value → edit, the value selected; drag on it selects text (12.25).
    Enter applies, Esc reverts; both return focus to the video; Tab → the next field.
    Drag on the label (or the padding) with LMB, or anywhere with MMB, or turn the
    wheel → `nudged(steps, coarse)`; ↑/↓ while editing too; Shift = coarse step.
    Mouse dragging is endless off macOS: the hidden cursor is quietly put back to
    the press point every WARP px.
    """

    committed = Signal(str)
    nudged = Signal(int, bool)
    tabbed = Signal(bool)          # 12.24: Tab (False) / Shift+Tab (True) while editing
    ctrl_clicked = Signal()        # T39: Ctrl+click (Cmd on macOS) on the ⌛ field
    prefix_clicked = Signal()
    scrub_started = Signal()
    scrub_finished = Signal()
    left = Signal()

    PX_PER_STEP = 3
    SCRUB_THRESHOLD = 3
    WARP = 100          # px from the press point before the cursor is put back

    def __init__(self, prefix: str, width: int, parent=None, icon: QWidget | None = None):
        super().__init__(parent)
        self.setObjectName("Field")
        self.setFixedSize(width, theme.H)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(8, 0, 8, 0)
        layout.setSpacing(6)     # T34c: + QLineEdit's own ~2 px → reads as 8
        self.prefix = icon if icon is not None else dim_label(prefix)
        self.prefix.setCursor(Qt.CursorShape.SizeHorCursor)
        self.setCursor(Qt.CursorShape.SizeHorCursor)        # the padding scrubs too
        self.edit = _FieldEdit()
        self.edit.setFrame(False)
        # Focus only via a plain click (see _release) — otherwise Qt focuses the
        # edit on press and dragging would select text instead of scrubbing.
        self.edit.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        layout.addWidget(self.prefix, 0, Qt.AlignmentFlag.AlignVCenter)
        layout.addWidget(self.edit, 1)
        # Only after addWidget: setVisible(True) on a parentless widget opens it
        # as a top-level window for a moment (startup flicker on Windows).
        if not prefix and icon is None:
            self.prefix.hide()
        self._value = ""
        self.ctrl_click = False        # T39: only the ⌛ field reacts to Ctrl+click
        self.clickable_prefix = False
        self.scrub_prefix_only = False
        self.scrub_while_editing = False
        self.relative_primary_drag = False
        self._origin: QPoint | None = None
        self._last_x = 0.0
        self._button = Qt.MouseButton.NoButton
        self._prefix_click = False
        self._scrubbing = False
        self._pen = False
        self._acc = 0.0
        self._trackpad_axis = TrackpadAxis()
        self._trackpad_remainder = 0
        self._trackpad_scrubbing = False
        self._select_press: QPoint | None = None   # 12.25: LMB on the value → text select
        for widget in (self.edit, self.prefix):
            widget.installEventFilter(self)
        self.edit.editingFinished.connect(self._finish)
        self.edit.escaped.connect(self._escape)
        self.edit.stepped.connect(self._arrow_step)
        self.edit.tabbed.connect(self.tabbed)

    def align_text(self) -> None:
        self.setProperty("focusOutline", True)
        # Use the same 24 px box as the adjacent labels and buttons.
        if isinstance(self.prefix, QLabel):
            self.layout().setAlignment(self.prefix, Qt.Alignment())
        self.edit.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Expanding)

    def setText(self, text: str) -> None:
        self._value = text
        if not self.edit.hasFocus():
            self.edit.setText(text)

    def text(self) -> str:
        return self.edit.text()

    def is_busy(self) -> bool:
        """True while the user types or scrubs — don't overwrite the value."""
        return self.edit.hasFocus() or self._scrubbing

    def set_error(self, error: bool) -> None:
        theme.set_flag(self, "error", error)

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        if not enabled:
            self._finish_trackpad_scroll()
        self.edit.setEnabled(enabled)

    # --- keyboard
    def _arrow_step(self, steps: int, coarse: bool) -> None:
        text = self.edit.text()
        if text != self._value or self.property("error"):
            self.committed.emit(text)        # typed but not applied → apply first (as Enter)
            if self.property("error"):
                return
        self.nudged.emit(steps, coarse)
        self.edit.setText(self._value)
        self.edit.selectAll()

    def _sync_text(self) -> None:
        if not self.edit.hasFocus() and not self.property("error"):
            self.edit.setText(self._value)

    # --- scrubbing
    def _press(self, event) -> bool:
        button = event.button()
        if not self.edit.isEnabled() or button not in (Qt.MouseButton.LeftButton, Qt.MouseButton.MiddleButton):
            return False
        origin = event.globalPosition().toPoint()
        on_prefix = (button == Qt.MouseButton.LeftButton and self.prefix.isVisible()
                     and self.prefix.rect().contains(self.prefix.mapFromGlobal(origin)))
        if self.edit.hasFocus():
            if self.clickable_prefix and on_prefix:
                self.edit.clearFocus()
            elif not (self.scrub_while_editing and button == Qt.MouseButton.MiddleButton):
                return False
        if (button == Qt.MouseButton.LeftButton
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier
                and self.ctrl_click):
            self.ctrl_clicked.emit()
            return True
        if self.scrub_prefix_only and button == Qt.MouseButton.LeftButton and not on_prefix:
            return False
        self._origin = origin
        self._last_x = float(origin.x())
        self._button = button
        self._prefix_click = self.clickable_prefix and on_prefix and not event.modifiers()
        self._scrubbing = False
        self._pen = _is_pen(event)
        self._acc = 0.0
        return True

    def _move(self, event) -> bool:
        if self._origin is None:
            return False
        if not event.buttons() & self._button:
            self.cancel_mouse_scrub()
            return False
        origin = QPointF(self._origin)
        warp_cursor = sys.platform != "darwin" and not self._pen
        use_relative = (sys.platform == "darwin" and self.relative_primary_drag
                        and self._button == Qt.MouseButton.LeftButton and not self._pen)
        if not self._scrubbing:
            if abs(event.globalPosition().x() - origin.x()) < self.SCRUB_THRESHOLD:
                return True
            self._scrubbing = True
            self.scrub_started.emit()
            locked = use_relative and relative_drag.begin(self, self._relative_motion, self._cancel_scrub)
            QApplication.setOverrideCursor(
                Qt.CursorShape.BlankCursor if warp_cursor or locked else Qt.CursorShape.SizeHorCursor)
        if use_relative and relative_drag.owner is self:
            return True
        # Queued events can still carry positions from before a warp.
        pos = QPointF(QCursor.pos()) if warp_cursor else event.globalPosition()
        self._scrub_delta(pos.x() - self._last_x, event.modifiers())
        self._last_x = pos.x()
        if warp_cursor and max(abs(pos.x() - origin.x()), abs(pos.y() - origin.y())) > self.WARP:
            QCursor.setPos(self._origin)
            self._last_x = origin.x()
        return True

    def _relative_motion(self, distance: float) -> None:
        self._scrub_delta(distance, QApplication.queryKeyboardModifiers())

    def _scrub_delta(self, distance: float, modifiers) -> None:
        self._acc += distance
        steps = int(self._acc / self.PX_PER_STEP)
        if steps:
            self._acc -= steps * self.PX_PER_STEP
            coarse = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
            self.nudged.emit(steps, coarse)

    def _cancel_scrub(self) -> None:
        self._origin = None
        self._scrubbing = False
        QApplication.restoreOverrideCursor()
        self.scrub_finished.emit()

    def cancel_mouse_scrub(self) -> None:
        self._origin = None
        self._button = Qt.MouseButton.NoButton
        if self._scrubbing:
            if sys.platform == "darwin":
                relative_drag.end(self)
            self._cancel_scrub()

    def _release(self, event) -> bool:
        if self._origin is None or event.button() != self._button:
            return False
        was_scrubbing = self._scrubbing
        origin, self._origin = self._origin, None
        self._scrubbing = False
        if was_scrubbing:
            if sys.platform == "darwin":
                relative_drag.end(self)
            elif not self._pen:
                QCursor.setPos(origin)       # cursor reappears where the scrub started
            self._cancel_scrub()
        elif self._prefix_click:
            pos = event.globalPosition()
            if abs(pos.x() - origin.x()) < self.SCRUB_THRESHOLD and self.prefix.rect().contains(
                    self.prefix.mapFromGlobal(pos.toPoint())):
                self.prefix_clicked.emit()
        elif self._button == Qt.MouseButton.LeftButton:
            self.edit.setFocus(Qt.FocusReason.MouseFocusReason)
        return True

    def mousePressEvent(self, event) -> None:
        if not self._press(event):
            super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if not self._move(event):
            super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if not self._release(event):
            super().mouseReleaseEvent(event)

    def wheelEvent(self, event) -> None:
        if not self.edit.isEnabled():
            return
        if is_macos_trackpad_scroll(event):
            self._trackpad_scroll(event)
            event.accept()
            return
        delta = event.angleDelta().y() or event.angleDelta().x()
        steps = round(delta / 120) or (1 if delta > 0 else -1 if delta < 0 else 0)
        self._wheel_steps(steps, event.modifiers())
        event.accept()

    def _wheel_steps(self, steps: int, modifiers) -> None:
        if steps:
            coarse = bool(modifiers & Qt.KeyboardModifier.ShiftModifier)
            if self.edit.hasFocus():
                # Editing: like ↑/↓ — apply typed text, step, show and select the value
                # (otherwise Enter would later re-apply the stale text and undo the wheel).
                self._arrow_step(steps, coarse)
            else:
                self.nudged.emit(steps, coarse)

    def _finish_trackpad_scroll(self) -> None:
        self._trackpad_axis.reset()
        self._trackpad_remainder = 0
        if self._trackpad_scrubbing:
            self._trackpad_scrubbing = False
            self.scrub_finished.emit()

    def hideEvent(self, event) -> None:
        if sys.platform == "darwin" and relative_drag.owner is self:
            relative_drag.cancel()
        self._finish_trackpad_scroll()
        super().hideEvent(event)

    def _trackpad_scroll(self, event) -> None:
        phase = event.phase()
        if phase in (Qt.ScrollPhase.ScrollBegin, Qt.ScrollPhase.ScrollEnd):
            self._finish_trackpad_scroll()
        if phase in (Qt.ScrollPhase.ScrollEnd, Qt.ScrollPhase.ScrollMomentum):
            return
        if self._origin is not None:
            return
        motion = self._trackpad_axis.motion(event.pixelDelta())
        if not motion or not self._trackpad_axis.horizontal:
            return
        # Horizontal scrubbing has the same physical direction as a mouse drag.
        if not event.inverted():
            motion = -motion
        self._trackpad_remainder += motion
        steps = int(self._trackpad_remainder / self.PX_PER_STEP)
        self._trackpad_remainder -= steps * self.PX_PER_STEP
        if steps and not self.edit.hasFocus() and not self._trackpad_scrubbing:
            self._trackpad_scrubbing = True
            self.scrub_started.emit()
        self._wheel_steps(steps, event.modifiers())

    def _select_on_value(self, obj, event) -> bool:
        """12.25: LMB on the value edits it like a normal text field (drag selects);
        scrubbing stays on the label/padding (LMB) and anywhere with MMB."""
        return (obj is self.edit and event.button() == Qt.MouseButton.LeftButton
                and self.edit.isEnabled() and not self.edit.hasFocus()
                and not (self.ctrl_click
                         and event.modifiers() & Qt.KeyboardModifier.ControlModifier))

    def eventFilter(self, obj, event):
        kind = event.type()
        if kind == QEvent.Type.MouseButtonPress:
            if self._select_on_value(obj, event):
                self._select_press = event.globalPosition().toPoint()
                self.edit.setFocus(Qt.FocusReason.MouseFocusReason)
                return False                 # QLineEdit places the cursor / starts selecting
            return self._press(event)
        if kind == QEvent.Type.MouseMove:
            return self._move(event)
        if kind == QEvent.Type.MouseButtonRelease:
            if obj is self.edit and self._select_press is not None:
                moved = (event.globalPosition().toPoint() - self._select_press).manhattanLength()
                self._select_press = None
                if moved < 3:                # a plain click: the whole value, ready to type
                    QTimer.singleShot(0, self.edit.selectAll)
                return False
            return self._release(event)
        if kind == QEvent.Type.MouseButtonDblClick:
            # Qt delivers the second press of a fast click pair as a double-click.
            if self.clickable_prefix and obj is self.prefix and event.button() == Qt.MouseButton.LeftButton:
                return self._press(event)
            if not self.edit.hasFocus():
                return True
        if kind == QEvent.Type.Wheel:
            self.wheelEvent(event)
            return True
        if obj is self.edit:
            if self.property("focusOutline") and kind in (QEvent.Type.FocusIn, QEvent.Type.FocusOut):
                theme.set_flag(self, "editing", kind == QEvent.Type.FocusIn)
            if kind == QEvent.Type.FocusIn and self._select_press is None:
                QTimer.singleShot(0, self.edit.selectAll)   # mouse: selected on release
            elif kind == QEvent.Type.FocusOut:
                # After editingFinished has been handled: show the applied value.
                QTimer.singleShot(0, self._sync_text)
                self.left.emit()
        return False

    def _finish(self) -> None:
        if self.edit.text() != self._value or self.property("error"):
            self.committed.emit(self.edit.text())

    def _escape(self) -> None:
        self.edit.setText(self._value)
        self.set_error(False)
        self.edit.clearFocus()


class FitField(Field):
    """Fit the displayed value and keep its width steady during editing."""

    def __init__(self, prefix: str, editing_width: int):
        super().__init__(prefix, editing_width)
        self._editing_width = editing_width
        self.edit.setSizePolicy(QSizePolicy.Policy.Ignored, QSizePolicy.Policy.Preferred)
        self.edit.textChanged.connect(self._fit_width)

    def editing_width_reserve(self) -> int:
        return max(0, self._editing_width - self.minimumWidth())

    def _fit_width(self) -> None:
        if self.edit.hasFocus():
            return
        layout = self.layout()
        margins = layout.contentsMargins()
        text_width = self.edit.fontMetrics().horizontalAdvance(self._value)
        fitted = (margins.left() + self.prefix.sizeHint().width() + layout.spacing()
                  + max(text_width, self.edit.fontMetrics().horizontalAdvance("00"))
                  + margins.right() + 6)  # QLineEdit's internal padding and caret
        self.setFixedWidth(fitted)

    def eventFilter(self, obj, event):
        if obj is self.edit and event.type() == QEvent.Type.FocusOut:
            QTimer.singleShot(0, self, self._fit_width)
        return super().eventFilter(obj, event)


# ------------------------------------------------------- special buttons


class PlayButton(QPushButton):
    """▶ / ❚❚ drawn with QPainter (emoji fonts would render them in color)."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setCheckable(True)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedSize(48, theme.H)
        self.setToolTip("Play / Pause")
        self.large_icon = False

    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(("#FFFFFF" if self.underMouse() else theme.TEXT) if self.isEnabled() else theme.DIM))
        c = QPointF(self.rect().center()) + QPointF(0.5, 0.5)
        if self.large_icon:
            p.translate(c)
            p.scale(1.3, 1.3)
            c = QPointF()
        if self.isChecked():  # playing → pause icon
            p.drawRoundedRect(QRectF(c.x() - 4, c.y() - 4.5, 3, 9), 0.5, 0.5)
            p.drawRoundedRect(QRectF(c.x() + 1, c.y() - 4.5, 3, 9), 0.5, 0.5)
        else:
            p.drawPolygon(QPolygonF([
                QPointF(c.x() - 3.5, c.y() - 5),
                QPointF(c.x() + 5, c.y()),
                QPointF(c.x() - 3.5, c.y() + 5),
            ]))
        p.end()


class ProgressButton(QPushButton):
    """Export button: while busy shows the progress with a fill; on hover it turns
    red and reads "Cancel" (T19c) — a click cancels."""

    def __init__(self, text: str, parent=None, *, compact: bool = False):
        super().__init__(text, parent)
        self.idle_text = text
        self._compact = compact
        self._minimum_width = 52 if compact else 64
        self._label_padding = 12 if compact else 28
        self.setMinimumWidth(self._minimum_width)
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.busy = False
        self.percent = 0

    def set_idle_text(self, text: str) -> None:
        """T42: the label follows Save To (Export / Export to…)."""
        self.idle_text = text
        if not self.busy:
            self._show_idle()

    def _show_idle(self) -> None:
        metrics = self.fontMetrics()
        idle_width = metrics.horizontalAdvance(self.idle_text) + self._label_padding
        self.setFixedWidth(max(self._minimum_width, idle_width))
        self.setText(self.idle_text)

    def set_busy(self, busy: bool) -> None:
        self.busy = busy
        self.percent = 0
        if busy:
            self.setText("0%")
        else:
            self._show_idle()
        self.update()

    def set_percent(self, percent: int) -> None:
        self.set_progress(0, 1, percent)

    def set_progress(self, stage: int, total: int, percent: int) -> None:
        """Show overall progress in both the fill and the label."""
        self.percent = round((stage * 100 + percent) / max(1, total))
        self.setText(f"{self.percent}%")
        self.update()

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverLeave):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:
        if not self.busy:
            super().paintEvent(event)
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        path = QPainterPath()
        path.addRoundedRect(QRectF(self.rect()), 12, 12)
        if self.underMouse() and self.isEnabled():
            p.fillPath(path, QColor(theme.ERROR_BG))
            p.setPen(QColor(theme.ERROR_FG))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "Cancel")
            p.end()
            return
        p.fillPath(path, QColor(theme.V2_EXPORT_PROGRESS_TRACK if self._compact else theme.BUTTON))
        p.setClipPath(path)
        fill = QRectF(self.rect())
        fill.setWidth(fill.width() * self.percent / 100)
        p.fillRect(fill, QColor(theme.EXPORT_PROGRESS_FILL))
        p.setClipping(False)
        p.setPen(QColor(theme.V2_EXPORT_PROGRESS_TEXT if self._compact else theme.TEXT))
        p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, self.text())
        p.end()


class CheckBox(QWidget):
    """Small rounded box with ✓ + label (Figma "Frame 47"). Emits `toggled(bool)`."""

    toggled = Signal(bool)
    BOX = 18

    def __init__(self, text: str, parent=None):
        super().__init__(parent)
        self.text = text
        self.checked = False
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setFixedHeight(theme.H)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)

    def sizeHint(self):  # noqa: N802
        from PySide6.QtCore import QSize
        return QSize(self.BOX + 8 + self.fontMetrics().horizontalAdvance(self.text), theme.H)

    def minimumSizeHint(self):  # noqa: N802
        return self.sizeHint()

    def set_checked(self, value: bool) -> None:
        if self.checked != value:
            self.checked = value
            self.update()

    def mousePressEvent(self, event) -> None:
        if event.button() != Qt.MouseButton.LeftButton:
            event.ignore()                    # RMB → the popover drags (B2-2b)
        # LMB stays here (accepted) — a click on the box doesn't drag the popover

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.LeftButton and self.rect().contains(event.position().toPoint()):
            self.set_checked(not self.checked)
            self.toggled.emit(self.checked)

    def event(self, event) -> bool:
        if event.type() in (QEvent.Type.HoverEnter, QEvent.Type.HoverLeave):
            self.update()
        return super().event(event)

    def paintEvent(self, event) -> None:
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        top = (self.height() - self.BOX) / 2
        box = QRectF(0, top, self.BOX, self.BOX)
        path = QPainterPath()
        path.addRoundedRect(box, 4, 4)
        p.fillPath(path, QColor(theme.BUTTON_HOVER if self.underMouse() else theme.BUTTON))
        p.setPen(QColor(theme.TEXT))
        if self.checked:
            p.drawText(box, Qt.AlignmentFlag.AlignCenter, "✓")
        text_rect = self.rect().adjusted(self.BOX + 8, 0, 0, 0)
        p.drawText(text_rect, Qt.AlignmentFlag.AlignVCenter | Qt.AlignmentFlag.AlignLeft, self.text)
        p.end()


class Segmented(QWidget):
    """Row of exclusive buttons. Emits `selected(value)`."""

    selected = Signal(str)

    def __init__(self, options: list[tuple[str, str, str]], parent=None):
        super().__init__(parent)
        layout = QHBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        self.group = QButtonGroup(self)
        self.group.setExclusive(True)
        self.buttons: dict[str, QPushButton] = {}
        for value, text, tip in options:
            b = button(text, checkable=True, tooltip=tip)
            b.setProperty("seg", True)
            b.clicked.connect(lambda _=False, v=value: self.selected.emit(v))
            self.group.addButton(b)
            self.buttons[value] = b
            layout.addWidget(b)
        layout.addStretch(1)

    def set_value(self, value: str) -> None:
        if value in self.buttons:
            self.buttons[value].setChecked(True)

    def setEnabled(self, enabled: bool) -> None:  # noqa: N802
        for b in self.buttons.values():
            b.setEnabled(enabled)


# ------------------------------------------------------------- timeline


class Timeline(QWidget):
    """Playhead + In/Out range + zoom. Click/drag to scrub, drag range edges to trim.

    Click without moving → one exact seek. Dragging → fast (keyframe) seeks through
    the player's queue; release → exact seek on the frame under the cursor.
    Wheel = zoom around the mouse cursor, middle button / horizontal wheel = pan.
    A passive minimap at the top shows the visible window and the playhead.
    """

    seek_requested = Signal(float, bool)   # seconds, exact
    in_dragged = Signal(float)
    out_dragged = Signal(float)
    edge_preview = Signal(float, bool)     # In/Out edge drag: time, final (release)
    inactive_edge_dragged = Signal(str, float, bool)
    inactive_edge_clicked = Signal()
    range_moved = Signal(float, bool)      # T51 Ctrl+Drag: new In (length kept), final

    TRIM_HANDLE = 4
    EDGE = 6          # px grab zone around In/Out edges
    DRAG_START = 3    # px before a click becomes a drag
    MINIMAP_H = 2     # px
    ZOOM_STEP = 1.25  # per wheel notch
    MAX_PX_PER_FRAME = 10
    FRAME_TICK_PX = 4     # T71: frame ticks once frames are at least this far apart
    LABEL_SPACING = 110   # px, minimum distance between ruler labels
    NICE_STEPS = (0.1, 0.2, 0.5, 1, 2, 5, 10, 15, 30, 60, 120, 300, 600, 900, 1800, 3600, 7200)
    NICE_FRAME_STEPS = (1, 2, 5, 10, 25, 50, 100, 250, 500, 1000, 2500, 5000, 10000,
                        25000, 50000, 100000, 250000)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedHeight(theme.H)
        self.setMinimumWidth(120)
        self.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        self.setMouseTracking(True)
        self.duration = 0.0
        self.frame_duration = 1 / 24
        self.position = 0.0
        self.trim_in = 0.0
        self.trim_out = 0.0
        self.trim_enabled = False
        self.trim_preview: tuple[float, float] | None = None
        self.edge_trim = False
        self.hover_ruler = False
        self._ruler_hover = None
        self._ruler_alpha = 0.0
        self._ruler_fade = QVariantAnimation(self)
        self._ruler_fade.setDuration(100)
        self._ruler_fade.valueChanged.connect(self._set_ruler_alpha)
        self.trim_editable = True
        self._trim_hover = None
        self._trim_grab_offset = 0.0
        self._inactive_edge_press = False
        self.view_start = 0.0
        self.view_end = 0.0
        self._minimap_fade = QVariantAnimation(self)
        self._minimap_fade.setDuration(100)
        self._minimap_fade.setStartValue(1.0)
        self._minimap_fade.setEndValue(0.0)
        self._minimap_fade.valueChanged.connect(lambda _: self.update())
        self._minimap_fade_view = (0.0, 0.0)
        self._drag: str | None = None   # "seek" | "in" | "out" | "range"
        self._range0 = (0.0, 0.0)       # T51: (In, Out) when Ctrl+Drag started
        self._press_x = 0.0
        self._moved = False
        self._last_move = 0.0
        self._pan: tuple[float, float] | None = None   # (press x, view_start at press)
        self._trackpad_axis = TrackpadAxis()
        self._trackpad_pan = TrackpadPan(self, self._pan_timeline)
        # Alt+drag: frame-exact scrub, 1 px = 1 frame relative to where Alt went down;
        # after Alt is let go the playhead stays until the mouse moves again (so letting
        # Alt go a moment before the button doesn't lose the frame).
        self.fine = False
        self._fine_anchor: tuple[float, float] | None = None   # (x, t) when Alt went down
        self._park_x: float | None = None                       # x when Alt was let go
        self._warp_origin: QPoint | None = None   # 12.19: hidden cursor returns here
        self._fine_relative_x: float | None = None
        self._seek_offset = 0.0
        self.frames_mode = False        # T39: ruler in frame numbers
        self.frame_offset = 0           # T47: number of frame 0 (sequence file names)

    # --- state
    def set_duration(self, duration: float, frame_duration: float | None = None) -> None:
        """New file: whole file visible again (zoom resets)."""
        self.duration = max(0.0, duration)
        if frame_duration:
            self.frame_duration = frame_duration
        self._minimap_fade.stop()
        self.view_start, self.view_end = 0.0, self.duration
        self.trim_preview = None
        if self._inactive_edge_press:
            self._drag = None
            self._inactive_edge_press = False
        self._trim_hover = None
        self.stop_trackpad_pan()
        self.update()

    def set_position(self, position: float) -> None:
        if self._drag is not None or position == self.position:
            return
        if sys.platform != "darwin":
            if abs(position - self.position) > 1e-4:
                self.position = position
                self.update()
            return
        # Keep exact time even when both painted markers stay on the same pixel.
        old, self.position = self.position, position
        if self.duration > 0 and round(self._x(old)) == round(self._x(position)):
            left = self._track_left()
            scale = self._track_span() / self.duration
            if round(left + old * scale) == round(left + position * scale):
                return
        self.update()

    def show_position(self, position: float) -> None:
        """Set the playhead even during a drag (edge preview / return)."""
        self.position = position
        self.update()

    def set_range(self, trim_in: float, trim_out: float) -> None:
        self.trim_in, self.trim_out = trim_in, trim_out
        self.update()

    def set_trim_enabled(self, enabled: bool) -> None:
        self.trim_enabled = enabled
        self._trim_hover = None
        self.update()

    def set_frame_offset(self, offset: int) -> None:
        self.frame_offset = offset
        self.update()

    def set_frames_mode(self, enabled: bool) -> None:
        self.frames_mode = enabled
        self.update()

    def is_dragging(self) -> bool:
        return self._drag is not None

    def is_zoomed(self) -> bool:
        return self.duration > 0 and self.view_end - self.view_start < self.duration - 1e-9

    def center_on(self, t: float) -> bool:
        """T50: move the visible window (same zoom) so `t` is in the middle — up to the
        file edges. Not zoomed → nothing to move."""
        if not self.is_zoomed():
            return False
        span = self._span()
        self._set_view(t - span / 2, span)
        return True

    # --- mapping (visible window)
    def _span(self) -> float:
        return max(1e-9, self.view_end - self.view_start)

    def _track_left(self) -> int:
        return self.TRIM_HANDLE if self.edge_trim else 0

    def _track_span(self) -> int:
        return max(1, self.width() - 1 - 2 * self._track_left())

    def _x(self, t: float) -> float:
        if self.duration <= 0:
            return 0.0
        return self._track_left() + (t - self.view_start) / self._span() * self._track_span()

    def _t(self, x: float) -> float:
        if self.width() <= 1:
            return 0.0
        t = self.view_start + (x - self._track_left()) / self._track_span() * self._span()
        return max(0.0, min(self.duration, t))

    def _set_view(self, start: float, span: float) -> None:
        was_zoomed = self.is_zoomed()
        previous_view = self.view_start, self.view_end
        span = max(self._min_span(), min(self.duration, span))
        start = max(0.0, min(self.duration - span, start))
        self.view_start, self.view_end = start, start + span
        if self.hover_ruler:
            if self.is_zoomed():
                self._minimap_fade.stop()
            elif was_zoomed:
                self._minimap_fade_view = previous_view
                self._minimap_fade.start()
        self.update()

    def _min_span(self) -> float:
        frames_visible = max(1.0, self._track_span() / self.MAX_PX_PER_FRAME)
        return min(self.duration, frames_visible * self.frame_duration)

    def _trim_edge_x(self, edge: str) -> float:
        index = 0 if edge == "in" else 1
        if self.trim_preview is not None:
            t = self.trim_preview[index]
        elif self.trim_enabled:
            t = (self.trim_in, self.trim_out)[index]
        else:
            t = (self.view_start, self.view_end)[index]
        bound = (self.view_start, self.view_end)[index]
        # A visible boundary can snap half a frame outside the viewport.
        if abs(t - bound) <= self.frame_duration / 2 + 1e-9:
            t = min(self.view_end, max(self.view_start, t))
        return self._x(t)

    def _edge_at(self, x: float) -> str | None:
        if self.edge_trim:
            if self.duration <= 0 or not self.trim_editable:
                return None
            positions = (self._trim_edge_x("in"), self._trim_edge_x("out"))
            left = self._track_left()
            right = left + self._track_span()
            candidates = [(abs(x - px), name) for name, px in zip(("in", "out"), positions)
                          if left <= round(px) <= right and abs(x - px) <= self.EDGE]
            return min(candidates)[1] if candidates else None
        if self.duration <= 0 or not self.trim_enabled:
            return None
        if abs(x - self._x(self.trim_in)) <= self.EDGE:
            return "in"
        if abs(x - self._x(self.trim_out)) <= self.EDGE:
            return "out"
        return None

    def _pointer_edge(self, event) -> str | None:
        return self._hover_edge(event.position(), event.modifiers())

    def _hover_edge(self, pos, modifiers) -> str | None:
        if self.edge_trim and (pos.y() <= self.MINIMAP_H or modifiers & Qt.KeyboardModifier.AltModifier):
            return None
        return self._edge_at(pos.x())

    def sync_fullscreen_cursor(self, pos, modifiers) -> Qt.CursorShape:
        if self._pan is not None:
            return Qt.CursorShape.ClosedHandCursor
        if self._drag is not None:
            return Qt.CursorShape.ArrowCursor if self._drag == "seek" else Qt.CursorShape.SizeHorCursor
        self._set_trim_hover(self._hover_edge(pos, modifiers))
        return self.cursor().shape()

    def _set_trim_hover(self, edge: str | None) -> None:
        shape = Qt.CursorShape.SizeHorCursor if edge else Qt.CursorShape.ArrowCursor
        if self.cursor().shape() != shape:
            self.setCursor(shape)
        if self.edge_trim and edge != self._trim_hover:
            self._trim_hover = edge
            self.update()

    def _set_ruler_alpha(self, value: float) -> None:
        self._ruler_alpha = value
        self.update()

    def _fade_ruler(self, visible: bool) -> None:
        target = float(visible)
        if self._ruler_fade.endValue() == target:
            return
        self._ruler_fade.stop()
        self._ruler_fade.setStartValue(self._ruler_alpha)
        self._ruler_fade.setEndValue(target)
        self._ruler_fade.start()

    def sync_ruler_hover(self, hovered: bool) -> None:
        self._ruler_hover = hovered
        if self.hover_ruler:
            self._fade_ruler(hovered or self.is_dragging())

    def enterEvent(self, event) -> None:
        if self.hover_ruler:
            self.update()
        super().enterEvent(event)

    def leaveEvent(self, event) -> None:
        if self.hover_ruler:
            self.update()
        if self.edge_trim and not self._drag and self._pan is None:
            self._set_trim_hover(None)
        super().leaveEvent(event)

    # --- ruler
    def _frame_label_step(self) -> float:
        px_per_s = self._track_span() / self._span()
        for frames in self.NICE_FRAME_STEPS:
            if frames * self.frame_duration * px_per_s >= self.LABEL_SPACING:
                return frames * self.frame_duration
        return self.NICE_FRAME_STEPS[-1] * self.frame_duration

    def _tc_steps(self, base: int) -> list[int]:
        """T102: label steps in timecode frames — parts of a second that divide it
        evenly (labels stay on whole seconds), then whole seconds."""
        steps = [c for c in (1, 2, 3, 4, 5, 6, 8, 10, 12, 15, 20, 30) if c < base and base % c == 0]
        return steps + [round(s * base) for s in self.NICE_STEPS if s >= 1]

    def _ruler_ticks(self):
        """(time, label) of every ruler label in view."""
        fd = self.frame_duration
        if self.frames_mode:
            step = self._frame_label_step()
            step_frames = max(1, round(step / fd))   # ticks on round numbers of the sequence (T47)
            shift = (self.frame_offset % step_frames) * fd
            t = math.floor((self.view_start + shift) / step) * step - shift
            while t <= self.view_end + step:
                t = round(t / fd) * fd          # exact multiples: no drift over long files
                yield t, str(round(t / fd) + self.frame_offset)
                t = round(t + step, 6)
            return
        # T102: timecode — ticks on timecode labels (23.976 counts 24 per second;
        # drop-frame labels follow the clock)
        base, drop = timecode.base_drop(1 / fd)
        px_per_s = self._track_span() / self._span()
        steps = self._tc_steps(base)
        step = next((n for n in steps if n * fd * px_per_s >= self.LABEL_SPACING), steps[-1])
        start = timecode.frame_to_nominal(max(0, math.floor(self.view_start / fd)), base, drop)
        n = start // step * step
        hours = self.duration >= 3600
        while True:
            t = timecode.nominal_to_frame(n, base, drop) * fd
            if t > self.view_end + step * fd:
                break
            hh, mm, ss, ff = timecode.split(n, base)
            text = f"{hh}:{mm:02d}:{ss:02d}" if hours else f"{mm + hh * 60:02d}:{ss:02d}"
            if step % base:
                text += f"{';' if drop else ':'}{ff:02d}"
            yield t, text
            n += step

    # --- paint
    def paintEvent(self, event) -> None:
        p = QPainter(self)
        w, h = self.width(), self.height()
        left = self._track_left()
        right = left + self._track_span()
        if self.hover_ruler:
            if self.duration <= 0:
                return
            p.setRenderHint(QPainter.RenderHint.Antialiasing)
            p.setPen(Qt.PenStyle.NoPen)
            p.setBrush(QColor(theme.V2_TIMELINE))
            track_bounds = QRectF(0, 9, w, 18)
            p.drawRoundedRect(track_bounds, 5, 5)
        else:
            p.fillRect(self.rect(), QColor(theme.FIELD))
        if self.duration > 0:
            if self.trim_enabled or self.trim_preview is not None:
                start, end = self.trim_preview or (self.trim_in, self.trim_out)
                x1, x2 = self._x(start), self._x(end)
                if self.hover_ruler:
                    track = QPainterPath()
                    track.addRoundedRect(track_bounds, 5, 5)
                    outside = QPainterPath()
                    if x1 > left:
                        outside.addRect(QRectF(0, 9, min(w, x1), 18))
                    if x2 < right:
                        outside.addRect(QRectF(max(0, x2), 9, w - max(0, x2), 18))
                    p.save()
                    p.setClipPath(track.intersected(outside))
                    p.fillRect(self.rect(), QColor("#141414"))
                    stripes = QPen(QColor("#1A1A1A"), 12)
                    stripes.setCapStyle(Qt.PenCapStyle.FlatCap)
                    p.setPen(stripes)
                    for start in range(-h, w, 36):
                        p.drawLine(start, h, start + h, 0)
                    p.restore()
                else:
                    p.fillRect(QRectF(x1, 0, max(2.0, x2 - x1 + 1), h), QColor(theme.TRIM_RANGE))
            if self.hover_ruler:
                hovered = self.underMouse() if self._ruler_hover is None else self._ruler_hover
                self._fade_ruler(hovered or self.is_dragging())
            opacity = 1.0 if not self.hover_ruler or self.is_zoomed() else self._ruler_alpha
            if opacity > 0:
                p.save()
                p.setOpacity(opacity)
                # T71: when single frames are visible — a short dark tick per frame (like a
                # pixel grid), under the ruler ticks
                fd = self.frame_duration
                px_per_frame = fd * self._track_span() / self._span()
                if (not self.hover_ruler or self.is_zoomed()) and px_per_frame >= self.FRAME_TICK_PX:
                    tick = QColor(theme.V2_FRAME_TICK if self.hover_ruler else theme.FRAME_TICK)
                    k = max(0, math.floor(self.view_start / fd))
                    while k * fd <= self.view_end + fd:
                        tx = round(self._x(k * fd))
                        if left <= tx <= right:
                            p.fillRect(QRect(tx, h - 2, 1, 2), tick)
                        k += 1
                # ruler: tick at the bottom + label, no minor ticks
                metrics = p.fontMetrics()
                baseline = (h + metrics.capHeight()) / 2
                ruler = QColor(theme.V2_RULER if self.hover_ruler else theme.RULER)
                label_color = ruler if self.hover_ruler else QColor(theme.DIM)
                for t, label in self._ruler_ticks():
                    x = self._x(t)
                    text_left = left if self.hover_ruler else -metrics.horizontalAdvance("00:00:00:00")
                    if text_left <= x <= right:
                        tx = round(x)
                        p.fillRect(QRect(tx, h - 5, 1, 5), ruler)
                        if not self.hover_ruler or tx + 4 + metrics.horizontalAdvance(label) <= right:
                            p.setPen(label_color)
                            p.drawText(QPointF(tx + 4, baseline), label)
                p.restore()
            if self.edge_trim and (self.trim_enabled or self.trim_editable):
                size = self.TRIM_HANDLE
                for edge in ("in", "out"):
                    x = round(self._trim_edge_x(edge))
                    if not left <= x <= right:
                        continue
                    is_in = edge == "in"
                    if self._drag == edge:
                        color = "#5C5C5C"
                    elif self._trim_hover == edge or self.trim_enabled or self.trim_preview is not None:
                        color = "#4D4D4D"
                    else:
                        continue  # the untouched end blends into the track
                    handle = QRectF(x - size if is_in else x, 9, size, 18)
                    rounded = handle.adjusted(0, 0, size, 0) if is_in else handle.adjusted(-size, 0, 0, 0)
                    p.save()
                    p.setClipRect(handle)
                    p.setPen(Qt.PenStyle.NoPen)
                    p.setBrush(QColor(color))
                    p.drawRoundedRect(rounded, size, size)
                    p.restore()
            zoomed = self.is_zoomed()
            x = round(self._x(self.position))
            start = 9 if self.hover_ruler and zoomed else 0
            if 0 <= x < w:
                p.fillRect(QRect(x, start, 1, h - start), QColor(theme.V2_PLAYHEAD if self.hover_ruler else theme.PLAYHEAD))
            scale = self._track_span() / self.duration
            fading = self._minimap_fade.state() == QVariantAnimation.State.Running
            p.save()
            if fading:
                p.setOpacity(self._minimap_fade.currentValue())
            if zoomed or fading:
                view_start, view_end = self._minimap_fade_view if fading else (self.view_start, self.view_end)
                vx1, vx2 = left + view_start * scale, left + view_end * scale
                top, thickness = (3, 3) if self.hover_ruler else (0, self.MINIMAP_H)
                p.setPen(Qt.PenStyle.NoPen)
                if not self.hover_ruler:
                    p.setBrush(QColor(theme.MINIMAP_TRACK))
                    p.drawRoundedRect(QRectF(left, top, right - left + 1, thickness),
                                      thickness / 2, thickness / 2)
                width = min(right - left + 1, max(4 if self.hover_ruler else 2, vx2 - vx1 + 1))
                start = max(left, min(right + 1 - width, (vx1 + vx2 + 1 - width) / 2))
                p.setBrush(QColor(theme.V2_MINIMAP if self.hover_ruler else theme.MINIMAP_VIEW))
                p.drawRoundedRect(QRectF(start, top, width, thickness), thickness / 2, thickness / 2)
            if not self.hover_ruler or zoomed or fading:
                p.fillRect(QRect(round(left + self.position * scale), 0, 1, 9 if self.hover_ruler else self.MINIMAP_H + 1),
                           QColor(theme.V2_PLAYHEAD if self.hover_ruler else theme.PLAYHEAD))
            p.restore()
        p.end()

    # --- zoom / pan
    def wheelEvent(self, event) -> None:
        if self.duration <= 0:
            return
        if is_macos_trackpad_scroll(event):
            self._trackpad_scroll(event)
            event.accept()
            return
        dx, dy = event.angleDelta().x(), event.angleDelta().y()
        if dy:
            self._zoom_at(event.position().x(), dy / 120)
        elif dx:   # horizontal wheel / trackpad → pan
            self._set_view(self.view_start - dx / 120 * self._span() * 0.1, self._span())
        event.accept()

    def _zoom_at(self, x: float, steps: float) -> None:
        anchor = self._t(x)
        span = self._span() / (self.ZOOM_STEP ** steps)
        span = max(self._min_span(), min(self.duration, span))
        self._set_view(anchor - (x - self._track_left()) / self._track_span() * span, span)

    def _trackpad_scroll(self, event) -> None:
        phase = event.phase()
        if phase == Qt.ScrollPhase.ScrollBegin:
            self.stop_trackpad_pan()
        if phase == Qt.ScrollPhase.ScrollEnd:
            self._trackpad_axis.reset()
            self._trackpad_pan.release()
            return
        if self._drag or self._pan is not None or event.buttons():
            return
        if phase == Qt.ScrollPhase.ScrollMomentum:
            self._trackpad_pan.coast(QPointF(event.pixelDelta().x(), 0))
            return
        motion = self._trackpad_axis.motion(event.pixelDelta())
        if not motion:
            return
        if self._trackpad_axis.horizontal:
            self._trackpad_pan.drag(QPointF(motion, 0))
        else:
            self._zoom_at(event.position().x(), motion / 40)

    def _pan_timeline(self, delta: QPointF) -> bool:
        start, span = self.view_start, self._span()
        self._set_view(start - delta.x() / self._track_span() * span, span)
        return self.view_start != start

    def stop_trackpad_pan(self) -> None:
        self._trackpad_axis.reset()
        self._trackpad_pan.stop()

    # --- mouse
    def mousePressEvent(self, event) -> None:
        if self.duration <= 0:
            return
        x = event.position().x()
        if event.button() == Qt.MouseButton.MiddleButton:
            self._pan = (x, self.view_start)
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
            return
        if event.button() != Qt.MouseButton.LeftButton:
            return
        self._press_x = x
        self._moved = False
        self.fine, self._fine_anchor, self._park_x = False, None, None
        self._seek_offset = 0.0
        if (event.modifiers() & Qt.KeyboardModifier.ControlModifier and self.trim_enabled
                and self.trim_out > self.trim_in and (not self.edge_trim or self.trim_editable)):
            # T51: Ctrl+Drag anywhere moves the Trim range as a whole (a click does nothing)
            self._drag = "range"
            self._range0 = (self.trim_in, self.trim_out)
            self.setCursor(Qt.CursorShape.SizeHorCursor)
            return
        self._drag = self._pointer_edge(event) or "seek"
        if self.edge_trim and self._drag in ("in", "out"):
            self._trim_grab_offset = x - self._trim_edge_x(self._drag)
        else:
            self._trim_grab_offset = 0.0
        self._inactive_edge_press = self.edge_trim and not self.trim_enabled and self._drag != "seek"
        if self.hover_ruler:
            self.update()
        if self.edge_trim:
            self._set_trim_hover(None if self._drag == "seek" else self._drag)
        if self._drag == "seek" and event.modifiers() & Qt.KeyboardModifier.AltModifier:
            # Alt+press: frame scrub from where the playhead is — no jump to the cursor
            self.fine, self._fine_anchor, self._moved = True, (x, self.position), True
            self._begin_fine(event)
            return
        if self._drag == "seek":
            # Exact seek right away — no keyframe preview that flickers back.
            self.position = self._t(x)
            self.update()
            self.seek_requested.emit(self.position, True)

    def mouseMoveEvent(self, event) -> None:
        x = event.position().x()
        if self._pan is not None:
            press_x, start = self._pan
            self._set_view(start - (x - press_x) / self._track_span() * self._span(), self._span())
            return
        if not self._drag:
            self._set_trim_hover(self._pointer_edge(event))
            return
        alt = bool(event.modifiers() & Qt.KeyboardModifier.AltModifier) and self._drag == "seek"
        if alt and self._fine_anchor is None:
            self._fine_anchor = (x, self.position)
            self._park_x = None
            self._moved = True
            self._begin_fine(event)
        elif not alt and self._fine_anchor is not None:
            self._fine_anchor = None
            x = self._end_fine(x)
            self._park_x = x
        self.fine = alt
        if self._fine_relative_x is not None:
            return                         # the native event already delivered the delta
        if self._fine_anchor is not None and self._warp_origin is not None:
            x = self._fine_move()
        if self._park_x is not None:
            if abs(x - self._park_x) < self.DRAG_START:
                return
            self._park_x = None
        if not self._moved and abs(x - self._press_x) < self.DRAG_START:
            return
        self._moved = True
        started = time.perf_counter()
        self._apply(x, final=False)
        if perf_log.ENABLED:
            now = time.perf_counter()
            gap = (now - self._last_move) * 1000 if self._last_move else 0.0
            self._last_move = now
            perf_log.log(f"move   gap={gap:7.1f} ms  handler={(now - started) * 1000:6.2f} ms")

    def mouseReleaseEvent(self, event) -> None:
        if event.button() == Qt.MouseButton.MiddleButton and self._pan is not None:
            self._pan = None
            self.setCursor(Qt.CursorShape.ArrowCursor)
            return
        if not self._drag or event.button() != Qt.MouseButton.LeftButton:
            return
        if self._fine_anchor is not None:
            self._end_fine(event.position().x())
        x = event.position().x()
        if self._moved or (self._inactive_edge_press and abs(x - self._press_x) >= self.DRAG_START):
            if self._fine_anchor is not None or self._park_x is not None:
                self.seek_requested.emit(self.position, True)     # the frame found with Alt
            else:
                self._apply(x, final=True)
        elif self._inactive_edge_press:
            self.inactive_edge_clicked.emit()
        self._inactive_edge_press = False
        if self.edge_trim:
            self._set_trim_hover(self._pointer_edge(event) if self.rect().contains(
                event.position().toPoint()) else None)
            self.update()
        elif self._drag == "range":
            self.setCursor(Qt.CursorShape.SizeHorCursor if self._edge_at(event.position().x())
                           else Qt.CursorShape.ArrowCursor)
        self._drag = None
        self.fine, self._fine_anchor, self._park_x = False, None, None
        self._last_move = 0.0

    # --- Alt scrub uses foreground relative motion on macOS and recentering elsewhere.
    def _begin_fine(self, event) -> None:
        if _is_pen(event):
            return
        if sys.platform == "darwin":
            if relative_drag.begin(self, self._fine_native_move, self._cancel_fine):
                self._fine_relative_x = self._fine_anchor[0]
                QApplication.setOverrideCursor(Qt.CursorShape.BlankCursor)
            return
        self._warp_origin = event.globalPosition().toPoint()
        QApplication.setOverrideCursor(Qt.CursorShape.BlankCursor)

    def _fine_native_move(self, delta: float) -> None:
        if not QApplication.queryKeyboardModifiers() & Qt.KeyboardModifier.AltModifier:
            return
        self._fine_relative_x += delta
        self._apply(self._fine_relative_x, final=False)

    def _cancel_fine(self) -> None:
        self._end_fine()
        self.fine, self._fine_anchor, self._park_x = False, None, None
        self._drag = None
        self._last_move = 0.0
        self.seek_requested.emit(self.position, True)

    def _fine_move(self) -> float:
        """x from the real cursor (queued events may predate a warp); far from the
        origin → put the cursor back and shift the anchor, so the playhead goes on."""
        origin = self._warp_origin
        x = float(self.mapFromGlobal(QCursor.pos()).x())
        if abs(QCursor.pos().x() - origin.x()) > Field.WARP:
            back = float(self.mapFromGlobal(origin).x())
            anchor_x, anchor_t = self._fine_anchor
            self._fine_anchor = (anchor_x + (back - x), anchor_t)
            QCursor.setPos(origin)
            x = back
        return x

    def _end_fine(self, pointer_x: float = 0.0) -> float:
        """Restore the cursor and keep a continued drag anchored at the playhead."""
        if sys.platform == "darwin":
            if self._fine_relative_x is not None:
                relative_drag.end(self)
                self._fine_relative_x = None
                QApplication.restoreOverrideCursor()
            # Keep a plain drag anchored at the playhead without moving the pointer.
            self._seek_offset = self._x(self.position) - pointer_x
            return pointer_x
        if self._warp_origin is None:
            return float(self.mapFromGlobal(QCursor.pos()).x())
        self._warp_origin = None
        QApplication.restoreOverrideCursor()
        x = max(0.0, min(float(self._track_left() + self._track_span()), self._x(self.position)))
        QCursor.setPos(self.mapToGlobal(QPoint(round(x), self.height() // 2)))
        return x

    def _apply(self, x: float, final: bool) -> None:
        if self._drag == "range":
            t_in, t_out = self._range0
            dt = (x - self._press_x) / self._track_span() * self._span()
            new_in = max(0.0, min(self.duration - (t_out - t_in), t_in + dt))
            self.range_moved.emit(new_in, final)
            return
        if self._fine_anchor is not None:
            anchor_x, anchor_t = self._fine_anchor
            t = anchor_t + round(x - anchor_x) * self.frame_duration
            t = max(0.0, min(self.duration, t))
        elif self._drag == "seek":
            t = self._t(x + self._seek_offset)
        else:
            t = self._t(x - self._trim_grab_offset)
        if self._drag == "seek":
            self.position = t
            self.update()
            self.seek_requested.emit(t, final)
        elif self._inactive_edge_press:
            self.inactive_edge_dragged.emit(self._drag, t, final)
        elif self._drag == "in":
            self.in_dragged.emit(t)
            self.edge_preview.emit(self.trim_in, final)
        elif self._drag == "out":
            self.out_dragged.emit(t)
            # Out is the boundary after its frame (AE / Resolve) — show that frame
            self.edge_preview.emit(max(self.trim_in, self.trim_out - self.frame_duration), final)


# -------------------------------------------------------------- popover


def _glyph_font() -> str:
    """Segoe Fluent Icons (Win 11) / MDL2 (Win 10) for ✕; "" → a plain ✕."""
    families = QFontDatabase.families()
    return next((f for f in ("Segoe Fluent Icons", "Segoe MDL2 Assets") if f in families), "")


class _PopoverClose(QPushButton):
    def paintEvent(self, event) -> None:
        super().paintEvent(event)
        size = theme.CAPTION_GLYPH_SIZE
        target = QRect((self.width() - size) // 2, (self.height() - size) // 2, size, size)
        with QPainter(self) as painter:
            if sys.platform == "darwin":
                painter.setRenderHint(QPainter.RenderHint.Antialiasing)
                painter.setPen(QPen(QColor("#FFFFFF" if self.underMouse() else theme.V2_RULER), 1))
                glyph = QRectF(target).adjusted(0.75, 0.75, -0.75, -0.75)
                painter.drawLine(glyph.topLeft(), glyph.bottomRight())
                painter.drawLine(glyph.topRight(), glyph.bottomLeft())
            else:
                painter.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform)
                painter.drawImage(target, theme.caption_glyph("close", self.underMouse()))


class _PopoverTitle(QLabel):
    def paintEvent(self, event) -> None:
        with QPainter(self) as painter:
            painter.setPen(QColor(theme.DIM))
            text = self.text()
            metrics = painter.fontMetrics()
            center = QRectF(self.contentsRect()).center()
            # Align the capitals between the rules; descenders extend below the baseline.
            origin = QPointF(center.x() - QRectF(metrics.tightBoundingRect(text)).center().x(),
                             center.y() + metrics.capHeight() / 2)
            painter.drawText(origin, text)


class Popover(QFrame):
    """Floating panel (Settings, Hotkeys). A click outside doesn't close it (only menus
    close that way); ✕, Esc or its own hotkey (`toggle_keys`) do. T56 (B2): not modal —
    the main window stays usable (no error ding) and its ✕ / Ctrl+Q close it too; an
    owned window, so it stays above the main window."""

    CLOSE = 20
    V2_WIDTH = 252
    V2_BAR_HEIGHT = 31
    toggle_keys: tuple[str, ...] = ()       # e.g. ("Ctrl+K",) — the key that opened it
    toggle_scan: int | None = None          # physical key (scan code) with Ctrl, e.g. /
    QUIT_KEY = "Ctrl+Q"                     # fixed (MENU_SHORTCUTS), not remappable
    config = None                           # B2-2b: Config, to remember the position
    pos_name = ""                           # "settings" / "hotkeys"

    def __init__(self, title: str, parent=None):
        super().__init__(
            parent,
            Qt.WindowType.Dialog
            | Qt.WindowType.FramelessWindowHint
            | Qt.WindowType.NoDropShadowWindowHint,
        )
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
        self._drag = None                   # (button, grab offset) while dragging
        self._anchor: QWidget | None = None
        outer = QVBoxLayout(self)
        outer.setContentsMargins(0, 0, 0, 0)
        self.panel = QFrame()
        self.panel.setObjectName("Panel")
        self.v2 = getattr(parent, "_v2_layout", False)
        self.panel.setProperty("v2Popover", self.v2)
        outer.addWidget(self.panel)
        self.body = QVBoxLayout(self.panel)
        if self.v2:
            self.setFixedWidth(self.V2_WIDTH)
            self.body.setContentsMargins(0, 0, 0, 8)
        else:
            self.body.setContentsMargins(theme.GAP2, 12, theme.GAP2, theme.GAP2)
        self.body.setSpacing(6)
        # 12.9: title centred, ✕ on its line at the right (title colour, lighter on hover)
        mac_v2 = self.v2 and sys.platform == "darwin"
        header = _PopoverTitle(title) if mac_v2 else dim_label(title)
        header.setAlignment(Qt.AlignmentFlag.AlignCenter)
        row = QHBoxLayout()
        row.setContentsMargins(8 if self.v2 else 0, 0, 8 if self.v2 else 0, 0)
        row.setSpacing(0)
        close = (_PopoverClose if self.v2 else QPushButton)("\uE8BB" if _glyph_font() else "✕")
        close.setObjectName("PopoverClose")
        close.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        close.setCursor(Qt.CursorShape.PointingHandCursor)
        close.setFixedSize(self.CLOSE, self.CLOSE)
        if self.v2:
            close.setText("")
            close.setAccessibleName("Close")
            header.setFixedHeight(self.V2_BAR_HEIGHT)
            if mac_v2:
                for widget in (header, close):
                    widget.setAttribute(Qt.WidgetAttribute.WA_LayoutUsesWidgetRect)
        elif _glyph_font():
            font = QFont(_glyph_font())
            font.setPixelSize(12)
            close.setFont(font)
        close.clicked.connect(self.close)
        row.addSpacing(self.CLOSE)                 # keeps the title in the middle
        row.addWidget(header, 1)
        row.addWidget(close, 0, Qt.AlignmentFlag.AlignVCenter)
        if self.v2:
            title_bar = QWidget(self.panel)
            title_bar.setLayout(row)
            title_bar.setFixedHeight(self.V2_BAR_HEIGHT)
            self.body.addWidget(title_bar)
            self.body.setSpacing(0)
            line = QFrame()
            line.setObjectName("PopoverDivider")
            line.setFixedHeight(1)
            self.body.addWidget(line)
        else:
            self.body.addLayout(row)
            self.body.addSpacing(10)

    def showEvent(self, event) -> None:
        super().showEvent(event)
        for child in self.findChildren(QWidget):
            child.installEventFilter(self)

    def eventFilter(self, obj, event) -> bool:
        if (event.type() == QEvent.Type.MouseButtonPress
                and event.button() == Qt.MouseButton.RightButton
                and isinstance(obj, QWidget) and obj.window() is self):
            self.mousePressEvent(event)
            return event.isAccepted()
        return super().eventFilter(obj, event)

    def keyPressEvent(self, event: QKeyEvent) -> None:
        combo = portable_combo(event)
        toggle = combo in self.toggle_keys or (
            self.toggle_scan is not None
            and event.modifiers() == Qt.KeyboardModifier.ControlModifier
            and event.nativeScanCode() == self.toggle_scan)
        # B2-2b: Ctrl+Q (fixed) closes the popover first — like PureRef; a 2nd Ctrl+Q
        # (now on the main window) quits.
        quits = combo == self.QUIT_KEY
        if (event.key() == Qt.Key.Key_Escape and event.modifiers() == Qt.KeyboardModifier.NoModifier) \
                or toggle or quits:
            self.close()
            return
        super().keyPressEvent(event)

    # ---- B2-2b: drag to move — RMB anywhere (like the main window), LMB on empty
    # places (buttons, keys and fields take LMB themselves and don't pass it here).
    def mousePressEvent(self, event) -> None:
        if event.button() in (Qt.MouseButton.LeftButton, Qt.MouseButton.RightButton) \
                and self._drag is None:
            self._drag = (event.button(),
                          event.globalPosition().toPoint() - self.frameGeometry().topLeft())
            if event.button() == Qt.MouseButton.RightButton:
                self.grabMouse()
            event.accept()
            return
        super().mousePressEvent(event)

    def mouseMoveEvent(self, event) -> None:
        if self._drag is not None and not (event.buttons() & self._drag[0]):
            self._drag = None                 # release went elsewhere — stop
        if self._drag is not None:
            self.move(event.globalPosition().toPoint() - self._drag[1])
            event.accept()
            return
        super().mouseMoveEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._drag is not None and event.button() == self._drag[0]:
            self._drag = None
            if QWidget.mouseGrabber() is self:
                self.releaseMouse()
            self._remember()
            event.accept()
            return
        super().mouseReleaseEvent(event)

    def _remember(self) -> None:
        if self.config is None or not self.pos_name or self._anchor is None:
            return
        mid = self.pos() + QPoint(self.width() // 2, self.height() // 2)   # = popup_over's
        offset = mid - self._anchor_center()
        self.config.set_popover_offset(self.pos_name, offset.x(), offset.y())

    def _anchor_center(self) -> QPoint:
        a = self._anchor
        return a.mapToGlobal(a.rect().center())

    def _popup_screen(self, widget: QWidget):
        center = widget.mapToGlobal(widget.rect().center())
        offset = self.config.popover_offset(self.pos_name) if self.config is not None else None
        if offset is not None:
            center += QPoint(*offset)
        return QApplication.screenAt(center) or widget.screen()

    def popup_over(self, widget: QWidget) -> None:
        """Centred over `widget`; once dragged — at the same offset from its centre
        (remembered between launches), kept fully on the screen."""
        self._anchor = widget
        self.adjustSize()
        center = self._anchor_center()
        offset = self.config.popover_offset(self.pos_name) \
            if self.config is not None and self.pos_name else None
        if offset is not None:
            center += QPoint(*offset)
        top_left = center - QPoint(self.width() // 2, self.height() // 2)
        screen = (QApplication.screenAt(center) or widget.screen()).availableGeometry()
        x = max(screen.left(), min(top_left.x(), screen.right() + 1 - self.width()))
        y = max(screen.top(), min(top_left.y(), screen.bottom() + 1 - self.height()))
        self.move(x, y)
        self.show()
        self.activateWindow()
        if sys.platform == "darwin":
            mac = getattr(widget.window(), "_mac_fullscreen_observer", None)
            if mac is not None:
                mac.sync_popover(self)


# ---------------------------------------------------------------- toast


class Toast(QFrame):
    action_clicked = Signal()

    def __init__(self, parent: QWidget, *, native_overlay: bool = False):
        super().__init__(parent)
        if native_overlay:
            # DWM composites the rounded corners directly over the native video.
            self.setWindowFlags(Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus)
            self.setAttribute(Qt.WA_TranslucentBackground)
            self.setAttribute(Qt.WA_ShowWithoutActivating)
            parent.window().installEventFilter(self)
        self.setObjectName("Toast")
        layout = QHBoxLayout(self)
        layout.setContentsMargins(12, 6, 6, 6)
        layout.setSpacing(theme.GAP2)
        self.label = QLabel()
        self.action = button("Show in Folder")
        self.action.clicked.connect(self.action_clicked)
        self.action.clicked.connect(self.hide)
        layout.addWidget(self.label)
        layout.addWidget(self.action)
        self._timer = QTimer(self)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self.hide)
        self.hide()

    def showEvent(self, event):
        super().showEvent(event)
        from .video_backend import USE_IOSURFACE
        if USE_IOSURFACE:
            from .mac_fullscreen import clip_pill_layer
            clip_pill_layer(self, self.height() / 2)

    def paintEvent(self, event):
        with QPainter(self) as painter:
            theme.draw_bubble(painter, self.rect())

    def show_message(self, text: str, action: bool, error: bool = False, ms: int = 6000) -> None:
        self.label.setText(text)
        self.label.setStyleSheet(f"color: {theme.ERROR_FG};" if error else "")
        self.action.setVisible(action)
        self.layout().setContentsMargins(12, 6, 6 if action else 12, 6)
        self.adjustSize()
        self.reposition()
        self.show()
        self.raise_above_video()
        self._timer.start(ms)

    def raise_above_video(self) -> None:
        if not self.isWindow() or not win_frame.ENABLED:
            self.raise_()
        elif self.isVisible() and QApplication.activePopupWidget() is None:
            win_frame.raise_without_owner(self.winId())

    def reposition(self) -> None:
        parent = self.parentWidget()
        anchor = getattr(parent, "toast_anchor", None)
        area = anchor() if anchor else parent.rect()
        position = QPoint(area.center().x() - self.width() // 2,
                          area.bottom() - self.height() - theme.GAP2)
        self.move(parent.mapToGlobal(position) if self.isWindow() else position)

    def eventFilter(self, obj, event):
        if event.type() == QEvent.Move and self.isVisible():
            self.reposition()
        return super().eventFilter(obj, event)
