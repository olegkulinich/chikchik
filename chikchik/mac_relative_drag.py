"""Relative primary-button drag for the foreground macOS window."""
import ctypes as ct
from collections import deque

from PySide6.QtCore import QAbstractNativeEventFilter, Qt
from PySide6.QtWidgets import QApplication

from .mac_fullscreen import (
    _class, _event_class, _get_word, _message, _pressed_buttons, _selector, _send,
)

_core_graphics = ct.CDLL("/System/Library/Frameworks/CoreGraphics.framework/CoreGraphics")
_associate = _core_graphics.CGAssociateMouseAndMouseCursorPosition
_associate.argtypes = [ct.c_bool]
_associate.restype = ct.c_int
_event_type = _selector(b"type")
_delta_x = _selector(b"deltaX")
_get_float = _send(ct.c_double)
_application_class = _class(b"NSApplication")
_shared_application = _selector(b"sharedApplication")
_current_event = _selector(b"currentEvent")
_subtype = _selector(b"subtype")
_get_short = _send(ct.c_short)
_LEFT_DOWN = 1
_LEFT_UP = 2
_LEFT_DRAGGED = 6
TOUCH_SUBTYPE = 3  # NSEventSubtypeTouch
_timestamp = _selector(b"timestamp")
# Qt can deliver a press after NSApp.currentEvent has advanced. Match the
# original down by uptime, never by the device of the previous gesture.
_recent_presses = deque(maxlen=8)


def primary_press_subtype(press) -> int | None:
    if press is not None:
        stamp = press.timestamp()
        for when, subtype in reversed(_recent_presses):
            if abs(when - stamp) <= 1:
                return subtype
    # Fallback for events delivered without a native filter callback.
    app = _message(_application_class, _shared_application)
    event = _message(app, _current_event)
    if event and _get_word(event, _event_type) == _LEFT_DOWN:
        return _get_short(event, _subtype)
    return None


class RelativeDrag(QAbstractNativeEventFilter):
    def __init__(self):
        super().__init__()
        self.owner = None
        self._on_motion = None
        self._on_cancel = None

    def begin(self, owner, on_motion, on_cancel) -> bool:
        if (self.owner is not None
                or QApplication.applicationState() != Qt.ApplicationState.ApplicationActive
                or not _get_word(_event_class, _pressed_buttons) & 1):
            return False
        if _associate(False):
            return False
        self.owner = owner
        self._on_motion = on_motion
        self._on_cancel = on_cancel
        return True

    def end(self, owner) -> None:
        if self.owner is owner:
            _associate(True)
            self.owner = self._on_motion = self._on_cancel = None

    def cancel(self) -> bool:
        if self.owner is None:
            return False
        on_cancel = self._on_cancel
        self.end(self.owner)
        on_cancel()
        return True

    def nativeEventFilter(self, event_type, message):
        if event_type == b"mac_generic_NSEvent":
            event = int(message)
            kind = _get_word(event, _event_type)
            if kind == _LEFT_DOWN:
                when = int(_get_float(event, _timestamp) * 1000)
                _recent_presses.append((when, _get_short(event, _subtype)))
            if self.owner is None:
                return False, 0
            if kind == _LEFT_DRAGGED:
                self._on_motion(_get_float(event, _delta_x))
            elif kind == _LEFT_UP:
                self.cancel()
        return False, 0


relative_drag = RelativeDrag()


def install(app: QApplication) -> None:
    app.installNativeEventFilter(relative_drag)
    app.aboutToQuit.connect(relative_drag.cancel)
    app.applicationStateChanged.connect(
        lambda state: relative_drag.cancel() if state != Qt.ApplicationState.ApplicationActive else None)
