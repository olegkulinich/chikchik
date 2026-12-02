"""AppKit window presentation and native fullscreen notifications."""
from __future__ import annotations

import ctypes as ct
import platform


_objc = ct.CDLL("/usr/lib/libobjc.A.dylib")
_appkit = ct.CDLL("/System/Library/Frameworks/AppKit.framework/AppKit")
_pointer = ct.c_void_p
_message = ct.CFUNCTYPE(_pointer, _pointer, _pointer)(("objc_msgSend", _objc))
_add_observer = ct.CFUNCTYPE(None, _pointer, _pointer, _pointer, _pointer, _pointer,
                            _pointer)(("objc_msgSend", _objc))
_remove_observer = ct.CFUNCTYPE(None, _pointer, _pointer, _pointer)(("objc_msgSend", _objc))
_callback = ct.CFUNCTYPE(None, _pointer, _pointer, _pointer)


def _bind(name, result, *args):
    function = getattr(_objc, name)
    function.restype = result
    function.argtypes = args
    return function


_class = _bind("objc_getClass", _pointer, ct.c_char_p)
_selector = _bind("sel_registerName", _pointer, ct.c_char_p)
_allocate_class = _bind("objc_allocateClassPair", _pointer, _pointer, ct.c_char_p, ct.c_size_t)
_register_class = _bind("objc_registerClassPair", None, _pointer)
_add_method = _bind("class_addMethod", ct.c_bool, _pointer, _pointer, _callback, ct.c_char_p)
_observers = {}


def _deliver(observer, notification, fullscreen):
    view_id, on_transition, _ = _observers[observer]
    view = view_id()
    if view and _message(view, _selector(b"window")) == _message(notification, _selector(b"object")):
        on_transition(fullscreen)


@_callback
def _enter(observer, _command, notification):
    _deliver(observer, notification, True)


@_callback
def _exit(observer, _command, notification):
    _deliver(observer, notification, False)


class _Point(ct.Structure):
    _fields_ = [("x", ct.c_double), ("y", ct.c_double)]


class _Size(ct.Structure):
    _fields_ = [("width", ct.c_double), ("height", ct.c_double)]


class _Rect(ct.Structure):
    _fields_ = [("origin", _Point), ("size", _Size)]


def _send(result, *arguments):
    return ct.CFUNCTYPE(result, _pointer, _pointer, *arguments)(("objc_msgSend", _objc))


_get_word = _send(ct.c_ulong)
_set_word = _send(None, ct.c_ulong)
_set_frame = _send(None, _Rect, ct.c_bool, ct.c_bool)
_button = _send(_pointer, ct.c_ulong)
_get_bool = _send(ct.c_bool)
_set_bool = _send(None, ct.c_bool)
_first_responder = _send(ct.c_bool, _pointer)
_set_pointer = _send(None, _pointer)
if platform.machine() == "x86_64":
    _frame_return = ct.CFUNCTYPE(None, ct.POINTER(_Rect), _pointer, _pointer)(
        ("objc_msgSend_stret", _objc))

    def _frame(obj):
        rect = _Rect()
        _frame_return(ct.byref(rect), obj, _selector(b"frame"))
        return rect
else:
    _frame_return = _send(_Rect)

    def _frame(obj):
        return _frame_return(obj, _selector(b"frame"))


@_callback
def _green(observer, _command, sender):
    _observers[observer][2]()


class FullscreenObserver:
    def __init__(self, view_id, on_transition, toggle=None):
        name = b"ChikChikFullscreenObserver"
        observer_class = _class(name)
        if not observer_class:
            observer_class = _allocate_class(_class(b"NSObject"), name, 0)
            _add_method(observer_class, _selector(b"chikchikWillEnter:"), _enter, b"v@:@")
            _add_method(observer_class, _selector(b"chikchikWillExit:"), _exit, b"v@:@")
            _add_method(observer_class, _selector(b"chikchikToggle:"), _green, b"v@:@")
            _register_class(observer_class)
        self._observer = _message(observer_class, _selector(b"new"))
        self._center = _message(_class(b"NSNotificationCenter"), _selector(b"defaultCenter"))
        self._view_id = view_id
        self._toggle = toggle
        self._saved = None
        self._original_target = self._original_action = None
        _observers[self._observer] = (view_id, on_transition, toggle)
        self._install_green_button()
        for event, method in (("NSWindowWillEnterFullScreenNotification", b"chikchikWillEnter:"),
                              ("NSWindowWillExitFullScreenNotification", b"chikchikWillExit:")):
            notification_name = _pointer.in_dll(_appkit, event)
            _add_observer(self._center, _selector(b"addObserver:selector:name:object:"),
                          self._observer, _selector(method), notification_name, None)

    @property
    def active(self):
        return self._saved is not None

    def _window(self):
        view = self._view_id()
        return _message(view, _selector(b"window")) if view else None

    def _install_green_button(self):
        if self._toggle is None:
            return
        button = _button(self._window(), _selector(b"standardWindowButton:"), 2)
        if button and _message(button, _selector(b"target")) != self._observer:
            self._original_target = _message(button, _selector(b"target"))
            self._original_action = _message(button, _selector(b"action"))
            _set_pointer(button, _selector(b"setTarget:"), self._observer)
            _set_pointer(button, _selector(b"setAction:"), _selector(b"chikchikToggle:"))

    def enter(self):
        window = self._window()
        screen = _message(window, _selector(b"screen"))
        if not screen or self.active:
            return False
        app = _message(_class(b"NSApplication"), _selector(b"sharedApplication"))
        options = _get_word(app, _selector(b"presentationOptions"))
        style = _get_word(window, _selector(b"styleMask"))
        transparent = _get_bool(window, _selector(b"titlebarAppearsTransparent"))
        title = _get_word(window, _selector(b"titleVisibility"))
        buttons = [_button(window, _selector(b"standardWindowButton:"), i) for i in range(3)]
        hidden = [_get_bool(b, _selector(b"isHidden")) for b in buttons]
        self._saved = (_frame(window), style, app, options, transparent, title, hidden)
        # Hide Dock and menu bar in this Space. Keep the same NSWindow, NSView
        # and mpv render context throughout the switch.
        _set_word(app, _selector(b"setPresentationOptions:"), (options & ~15) | 10)
        # A titled window can remain key. Extend the Qt surface underneath the
        # transparent caption and hide its controls instead of stripping that capability.
        _set_word(window, _selector(b"setStyleMask:"), style | 1 | (1 << 15))
        _set_bool(window, _selector(b"setTitlebarAppearsTransparent:"), True)
        _set_word(window, _selector(b"setTitleVisibility:"), 1)
        for b in buttons:
            _set_bool(b, _selector(b"setHidden:"), True)
        _set_frame(window, _selector(b"setFrame:display:animate:"), _frame(screen), True, False)
        self._focus_window(window)
        return True

    def _focus_window(self, window):
        _set_pointer(window, _selector(b"makeKeyAndOrderFront:"), None)
        _first_responder(window, _selector(b"makeFirstResponder:"), self._view_id())

    def leave(self):
        if not self.active:
            return
        frame, style, app, options, transparent, title, hidden = self._saved
        window = self._window()
        _set_word(app, _selector(b"setPresentationOptions:"), options)
        _set_word(window, _selector(b"setStyleMask:"), style)
        _set_bool(window, _selector(b"setTitlebarAppearsTransparent:"), transparent)
        _set_word(window, _selector(b"setTitleVisibility:"), title)
        for i, was_hidden in enumerate(hidden):
            b = _button(window, _selector(b"standardWindowButton:"), i)
            _set_bool(b, _selector(b"setHidden:"), was_hidden)
        _set_frame(window, _selector(b"setFrame:display:animate:"), frame, True, False)
        self._focus_window(window)
        self._saved = None
        self._install_green_button()

    def close(self):
        self.leave()
        if self._toggle is not None:
            button = _button(self._window(), _selector(b"standardWindowButton:"), 2)
            if button and _message(button, _selector(b"target")) == self._observer:
                _set_pointer(button, _selector(b"setAction:"), self._original_action)
                _set_pointer(button, _selector(b"setTarget:"), self._original_target)
        if self._observer is not None:
            _remove_observer(self._center, _selector(b"removeObserver:"), self._observer)
            del _observers[self._observer]
            _message(self._observer, _selector(b"release"))
            self._observer = None
