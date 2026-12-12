"""AppKit window presentation and native fullscreen notifications."""
from __future__ import annotations

import ctypes as ct
import platform

from . import mac_fs_trace as trace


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
_get_level = _send(ct.c_long)
_set_level = _send(None, ct.c_long)
_NORMAL_WINDOW_LEVEL = 0
_FLOATING_WINDOW_LEVEL = 3
_event_class = _class(b"NSEvent")
_pressed_buttons = _selector(b"pressedMouseButtons")
_set_word = _send(None, ct.c_ulong)
_set_frame = _send(None, _Rect, ct.c_bool, ct.c_bool)
_button = _send(_pointer, ct.c_ulong)
_get_bool = _send(ct.c_bool)
_set_bool = _send(None, ct.c_bool)
_first_responder = _send(ct.c_bool, _pointer)
_set_pointer = _send(None, _pointer)
_send_void = _send(None)
if platform.machine() == "x86_64":
    _frame_return = ct.CFUNCTYPE(None, ct.POINTER(_Rect), _pointer, _pointer)(
        ("objc_msgSend_stret", _objc))

    def _rect(obj, selector):
        rect = _Rect()
        _frame_return(ct.byref(rect), obj, selector)
        return rect
else:
    _frame_return = _send(_Rect)

    def _rect(obj, selector):
        return _frame_return(obj, selector)


def _frame(obj):
    return _rect(obj, _selector(b"frame"))


@_callback
def _green(observer, _command, sender):
    _observers[observer][2]()


def clip_pill_layer(widget, radius):
    view = int(widget.winId())
    _set_bool(view, _selector(b"setWantsLayer:"), True)
    layer = _message(view, _selector(b"layer"))
    _send(None, ct.c_double)(layer, _selector(b"setCornerRadius:"), radius)
    _set_bool(layer, _selector(b"setMasksToBounds:"), True)


def set_panel_opacity(widget, opacity):
    view = int(widget.winId())
    _send(None, ct.c_double)(view, _selector(b"setAlphaValue:"), opacity)


class FullscreenObserver:
    def is_key_window(self):
        return bool(_get_bool(self._window(), _selector(b"isKeyWindow")))

    @staticmethod
    def mouse_buttons_down():
        return _get_word(_event_class, _pressed_buttons)

    @staticmethod
    def drag_button_down(secondary):
        # AppKit can translate Control-left into a secondary click.
        mask = 3 if secondary else 1
        return bool(FullscreenObserver.mouse_buttons_down() & mask)

    def __init__(self, view_id, on_transition, toggle=None, *, borderless=False):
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
        self._borderless = borderless
        self._appearance = None
        self._windowed_chrome = None
        self._saved = None
        self._deferred_presentation = None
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

    def set_pinned(self, pinned: bool) -> None:
        window = self._window()
        level = _FLOATING_WINDOW_LEVEL if pinned else _NORMAL_WINDOW_LEVEL
        if window and _get_level(window, _selector(b"level")) != level:
            _set_level(window, _selector(b"setLevel:"), level)

    def sync_popover(self, panel, minimized=False, active=True):
        # AppKit child windows move with their parent. These panels must
        # keep their screen coordinates and follow only the player's level.
        view = panel.effectiveWinId()
        window = _message(int(view), _selector(b"window")) if view else None
        owner = self._window()
        if not window or not owner or window == owner:
            return
        if minimized:
            _set_pointer(window, _selector(b"orderOut:"), None)
            return
        # A same-level window can cover the panel for a frame on mouse down.
        # Keep the panel one level higher while active or pinned, and return
        # unpinned panels to normal when another application takes focus.
        owner_level = _get_level(owner, _selector(b"level"))
        level = owner_level + int(active or owner_level >= _FLOATING_WINDOW_LEVEL)
        if _get_level(window, _selector(b"level")) != level:
            _set_level(window, _selector(b"setLevel:"), level)
        if active and not _get_bool(window, _selector(b"isVisible")):
            _set_pointer(window, _selector(b"orderFront:"), None)

    def in_live_resize(self):
        view = self._view_id()
        return bool(view and _get_bool(view, _selector(b"inLiveResize")))

    @staticmethod
    def sync_overlay_cursor(shape):
        selector = {
            "ArrowCursor": b"arrowCursor",
            "SizeHorCursor": b"resizeLeftRightCursor",
            "ClosedHandCursor": b"closedHandCursor",
            "IBeamCursor": b"IBeamCursor",
            "PointingHandCursor": b"pointingHandCursor",
        }.get(shape)
        if selector is None:
            return
        cursor_class = _class(b"NSCursor")
        cursor = _message(cursor_class, _selector(selector))
        if cursor != _message(cursor_class, _selector(b"currentCursor")):
            _send_void(cursor, _selector(b"set"))

    def fullscreen_notch_right(self):
        """Offset of the right safe area from the screen's left edge, in points."""
        window = self._window()
        screen = _message(window, _selector(b"screen")) if window else None
        selector = _selector(b"auxiliaryTopRightArea")
        if not screen or not _first_responder(screen, _selector(b"respondsToSelector:"), selector):
            return None
        area = _rect(screen, selector)
        if not (area.size.width > 0 and area.size.height > 0):
            return None
        return area.origin.x - _frame(screen).origin.x, area.size.height

    def align_caption_buttons(self, center_y):
        window = self._window()
        if not window:
            return
        view = self._view_id()
        convert = _send(_Point, _Point, _pointer)
        for index in range(3):
            button = _button(window, _selector(b"standardWindowButton:"), index)
            if not button or _get_bool(button, _selector(b"isHidden")):
                continue
            frame = _frame(button)
            parent = _message(button, _selector(b"superview"))
            center = _Point(frame.origin.x + frame.size.width / 2,
                            frame.origin.y + frame.size.height / 2)
            point = convert(parent, _selector(b"convertPoint:toView:"), center, view)
            if abs(center_y - point.y) >= 0.25:
                target = convert(view, _selector(b"convertPoint:toView:"),
                                 _Point(point.x, center_y), parent)
                frame.origin.y += target.y - center.y
                _send(None, _Point)(button, _selector(b"setFrameOrigin:"), frame.origin)

    def _install_green_button(self):
        if self._toggle is None:
            return
        button = _button(self._window(), _selector(b"standardWindowButton:"), 2)
        if button and _message(button, _selector(b"target")) != self._observer:
            self._original_target = _message(button, _selector(b"target"))
            self._original_action = _message(button, _selector(b"action"))
            _set_pointer(button, _selector(b"setTarget:"), self._observer)
            _set_pointer(button, _selector(b"setAction:"), _selector(b"chikchikToggle:"))

    def _make_borderless(self, window, style):
        background = _message(window, _selector(b"backgroundColor"))
        _message(background, _selector(b"retain"))
        appearance = background, _get_bool(window, _selector(b"hasShadow"))
        _set_word(window, _selector(b"setStyleMask:"), style)
        black = _message(_class(b"NSColor"), _selector(b"blackColor"))
        _set_pointer(window, _selector(b"setBackgroundColor:"), black)
        _set_bool(window, _selector(b"setHasShadow:"), False)
        return appearance

    def _restore_appearance(self, window, appearance):
        background, shadow = appearance
        _set_pointer(window, _selector(b"setBackgroundColor:"), background)
        _send_void(background, _selector(b"release"))
        _set_bool(window, _selector(b"setHasShadow:"), shadow)

    def set_windowed_chrome_hidden(self, hidden):
        if self.active or hidden == (self._windowed_chrome is not None):
            return
        window = self._window()
        if not window:
            return
        frame = _frame(window)
        if hidden:
            style = _get_word(window, _selector(b"styleMask"))
            buttons = [_button(window, _selector(b"standardWindowButton:"), i) for i in range(3)]
            visibility = [_get_bool(button, _selector(b"isHidden")) for button in buttons]
            # Keep AppKit's edge resizing while removing the titled frame.
            appearance = self._make_borderless(window, style & (1 << 3))
            self._windowed_chrome = style, appearance, visibility
        else:
            style, appearance, visibility = self._windowed_chrome
            _set_word(window, _selector(b"setStyleMask:"), style)
            self._restore_appearance(window, appearance)
            self._windowed_chrome = None
            for i, was_hidden in enumerate(visibility):
                button = _button(window, _selector(b"standardWindowButton:"), i)
                _set_bool(button, _selector(b"setHidden:"), was_hidden)
            self._install_green_button()
        _set_frame(window, _selector(b"setFrame:display:animate:"), frame, False, False)

    def restore_windowed_focus(self):
        self.restore_control_tracking(restore_responder=True)

    def restore_control_tracking(self, *, restore_responder=False):
        window = self._window()
        app = _message(_class(b"NSApplication"), _selector(b"sharedApplication"))
        key_window = _message(app, _selector(b"keyWindow"))
        if (window and _get_bool(app, _selector(b"isActive"))
                and key_window in (None, window)):
            if restore_responder or not self.is_key_window():
                self._focus_window(window)
            _send_void(self._view_id(), _selector(b"updateTrackingAreas"))
            _set_bool(window, _selector(b"setAcceptsMouseMovedEvents:"), True)

    def enter_steps(self):
        window = self._window()
        screen = _message(window, _selector(b"screen"))
        if not screen or self.active:
            return False
        screen_frame = _frame(screen)
        app = _message(_class(b"NSApplication"), _selector(b"sharedApplication"))
        if self._deferred_presentation is not None:
            _, options = self._deferred_presentation
            self._deferred_presentation = None
        else:
            options = _get_word(app, _selector(b"presentationOptions"))
        style = _get_word(window, _selector(b"styleMask"))
        transparent = _get_bool(window, _selector(b"titlebarAppearsTransparent"))
        title = _get_word(window, _selector(b"titleVisibility"))
        buttons = [_button(window, _selector(b"standardWindowButton:"), i) for i in range(3)]
        hidden = [_get_bool(b, _selector(b"isHidden")) for b in buttons]
        self._saved = (_frame(window), style, app, options, transparent, title, hidden)
        # Hide Dock and menu bar in this Space. Keep the same NSWindow, NSView
        # and mpv render context throughout the switch.
        with trace.span("appkit.presentation"):
            _set_word(app, _selector(b"setPresentationOptions:"), (options & ~15) | 10)
        yield
        window = self._window()
        # A titled window can remain key. Extend the Qt surface underneath the
        # transparent caption and hide its controls instead of stripping that capability.
        expanded_style = style | 1 | (1 << 15)
        if style != expanded_style:
            with trace.span("appkit.style"):
                _set_word(window, _selector(b"setStyleMask:"), expanded_style)
        if not transparent:
            with trace.span("appkit.transparent"):
                _set_bool(window, _selector(b"setTitlebarAppearsTransparent:"), True)
        if title != 1:
            with trace.span("appkit.title"):
                _set_word(window, _selector(b"setTitleVisibility:"), 1)
        for i in range(3):
            b = _button(window, _selector(b"standardWindowButton:"), i)
            with trace.span("appkit.button"):
                _set_bool(b, _selector(b"setHidden:"), True)
        yield
        window = self._window()
        if self._borderless:
            self._appearance = self._make_borderless(window, 0)
        with trace.span("appkit.frame"):
            _set_frame(window, _selector(b"setFrame:display:animate:"), screen_frame, False, False)
        yield
        window = self._window()
        with trace.span("appkit.focus"):
            self._focus_window(window)
        return True

    def _focus_window(self, window):
        _set_pointer(window, _selector(b"makeKeyAndOrderFront:"), None)
        _first_responder(window, _selector(b"makeFirstResponder:"), self._view_id())

    def leave_steps(self, *, presentation_after_frame=False, defer_presentation=False, flush=False):
        if not self.active:
            return
        frame, style, app, options, transparent, title, hidden = self._saved
        window = self._window()
        def restore_presentation():
            with trace.span("appkit.presentation"):
                _set_word(app, _selector(b"setPresentationOptions:"), options)

        if not presentation_after_frame and not defer_presentation:
            restore_presentation()
        yield
        window = self._window()
        if _get_word(window, _selector(b"styleMask")) != style:
            with trace.span("appkit.style"):
                _set_word(window, _selector(b"setStyleMask:"), style)
        if self._appearance is not None:
            self._restore_appearance(window, self._appearance)
            self._appearance = None
        if not transparent:
            with trace.span("appkit.transparent"):
                _set_bool(window, _selector(b"setTitlebarAppearsTransparent:"), False)
        if title != 1:
            with trace.span("appkit.title"):
                _set_word(window, _selector(b"setTitleVisibility:"), title)
        yield
        window = self._window()
        with trace.span("appkit.frame"):
            _set_frame(window, _selector(b"setFrame:display:animate:"), frame, False, False)
        if flush:
            with trace.span("appkit.transaction.flush"):
                _send_void(_class(b"CATransaction"), _selector(b"flush"))
        if defer_presentation:
            self._deferred_presentation = app, options
        elif presentation_after_frame:
            restore_presentation()
        yield
        window = self._window()
        with trace.span("appkit.focus"):
            self._focus_window(window)
        for i, was_hidden in enumerate(hidden):
            button = _button(window, _selector(b"standardWindowButton:"), i)
            _set_bool(button, _selector(b"setHidden:"), was_hidden)
        self._saved = None
        self._install_green_button()

    def restore_presentation_after_exit(self):
        if self._deferred_presentation is not None and not self.active:
            app, options = self._deferred_presentation
            self._deferred_presentation = None
            with trace.span("appkit.presentation.deferred"):
                _set_word(app, _selector(b"setPresentationOptions:"), options)

    def close(self):
        for _ in self.leave_steps():
            pass
        self.restore_presentation_after_exit()
        self.set_windowed_chrome_hidden(False)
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
