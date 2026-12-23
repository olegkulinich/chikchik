"""Windows Hide UI keeps native moving, sizing and Snap.

V2 clips the native window to the unchanged video canvas. The legacy UI uses
WM_NCCALCSIZE to make the whole window client area. WM_NCHITTEST routes resize
edges and the hover title to Windows in both modes.
"""
from __future__ import annotations

import sys

WM_WINDOWPOSCHANGED = 0x0047
WM_NCCALCSIZE = 0x0083
WM_NCHITTEST = 0x0084
WM_NCPAINT = 0x0085
WM_NCACTIVATE = 0x0086
WM_NCMOUSELEAVE = 0x02A2

HTTRANSPARENT = -1
HTCAPTION = 2
HTMINBUTTON, HTMAXBUTTON, HTCLOSE = 8, 9, 20
HTLEFT, HTRIGHT, HTTOP, HTTOPLEFT, HTTOPRIGHT = 10, 11, 12, 13, 14
HTBOTTOM, HTBOTTOMLEFT, HTBOTTOMRIGHT = 15, 16, 17

ENABLED = sys.platform == "win32"

if ENABLED:
    import ctypes
    from ctypes import wintypes
    from PySide6.QtCore import QAbstractNativeEventFilter, QPoint

    _user32 = ctypes.windll.user32
    _kernel32 = ctypes.windll.kernel32
    _dwm = ctypes.windll.dwmapi
    _kernel32.GetCurrentThreadId.argtypes = ()
    _kernel32.GetCurrentThreadId.restype = wintypes.DWORD
    _user32.DefWindowProcW.argtypes = (wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)
    _user32.DefWindowProcW.restype = ctypes.c_ssize_t
    _user32.GetWindowLongW.argtypes = (wintypes.HWND, ctypes.c_int)
    _user32.GetWindowLongW.restype = wintypes.LONG
    _user32.GetCursorPos.argtypes = (ctypes.POINTER(wintypes.POINT),)
    _user32.GetCursorPos.restype = wintypes.BOOL
    _user32.WindowFromPoint.argtypes = (wintypes.POINT,)
    _user32.WindowFromPoint.restype = wintypes.HWND
    _user32.IsChild.argtypes = (wintypes.HWND, wintypes.HWND)
    _user32.IsChild.restype = wintypes.BOOL
    _user32.GetAsyncKeyState.argtypes = (ctypes.c_int,)
    _user32.GetAsyncKeyState.restype = ctypes.c_short
    _user32.GetForegroundWindow.argtypes = ()
    _user32.GetForegroundWindow.restype = wintypes.HWND
    _user32.SetForegroundWindow.argtypes = (wintypes.HWND,)
    _user32.SetForegroundWindow.restype = wintypes.BOOL
    _user32.BringWindowToTop.argtypes = (wintypes.HWND,)
    _user32.BringWindowToTop.restype = wintypes.BOOL
    _user32.GetFocus.argtypes = ()
    _user32.GetFocus.restype = wintypes.HWND
    _user32.SetFocus.argtypes = (wintypes.HWND,)
    _user32.SetFocus.restype = wintypes.HWND
    _user32.GetClassNameW.argtypes = (wintypes.HWND, wintypes.LPWSTR, ctypes.c_int)
    _user32.GetClassNameW.restype = ctypes.c_int
    _user32.GetWindowThreadProcessId.argtypes = (wintypes.HWND, ctypes.POINTER(wintypes.DWORD))
    _user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    _user32.AttachThreadInput.argtypes = (wintypes.DWORD, wintypes.DWORD, wintypes.BOOL)
    _user32.AttachThreadInput.restype = wintypes.BOOL
    _dwm.DwmExtendFrameIntoClientArea.argtypes = (wintypes.HWND, ctypes.c_void_p)
    _dwm.DwmExtendFrameIntoClientArea.restype = ctypes.c_long
    _dwm.DwmFlush.argtypes = ()
    _dwm.DwmFlush.restype = ctypes.c_long
    _dwm.DwmDefWindowProc.argtypes = (*_user32.DefWindowProcW.argtypes, ctypes.POINTER(ctypes.c_ssize_t))
    _dwm.DwmDefWindowProc.restype = wintypes.BOOL

    class _WINDOWPOS(ctypes.Structure):
        _fields_ = [("hwnd", wintypes.HWND), ("hwndInsertAfter", wintypes.HWND),
                    ("x", ctypes.c_int), ("y", ctypes.c_int),
                    ("cx", ctypes.c_int), ("cy", ctypes.c_int), ("flags", wintypes.UINT)]

    class _NCCALCSIZE_PARAMS(ctypes.Structure):
        _fields_ = [("rgrc", wintypes.RECT * 3), ("lppos", ctypes.POINTER(_WINDOWPOS))]

    class _MARGINS(ctypes.Structure):
        _fields_ = [("left", ctypes.c_int), ("right", ctypes.c_int),
                    ("top", ctypes.c_int), ("bottom", ctypes.c_int)]

    class ResizeInput(QAbstractNativeEventFilter):
        """Let Windows find the main window through native Qt child HWNDs."""

        def __init__(self, window):
            super().__init__()
            self.window = window

        def nativeEventFilter(self, event_type, ptr):
            msg = message(event_type, ptr)
            if msg is not None and msg[0] == WM_NCHITTEST and not self.window.isMaximized():
                _, hwnd, _, lparam = msg
                owner = int(self.window.winId())
                if hwnd != owner and _user32.IsChild(wintypes.HWND(owner), wintypes.HWND(hwnd)):
                    x, y = hit_test_point(self.window, owner, lparam)
                    hit = self.window._resize_hit_test(QPoint(x, y))
                    if hit:
                        # HTTRANSPARENT repeats the hit test on the next HWND in this thread.
                        return True, HTTRANSPARENT
            return False, 0


VK_OEM_5 = 0xDC          # the physical \\ | key on Windows, whatever the layout


def is_backslash_key(event) -> bool:
    """T27: Ctrl+\\ / Ctrl+Shift+\\ by the physical key — with Shift the same key types
    | (EN) or / (RU), and Qt matches shortcuts by the character, so Ctrl+Shift+\\
    never fired. Figma works by the key, so do we."""
    return ENABLED and event.nativeVirtualKey() == VK_OEM_5


SCAN_SLASH = 0x35        # the physical / ? key (US position), whatever the layout


def is_slash_key(event) -> bool:
    """T50b: Ctrl+/ by the physical key. On a Russian layout that key types "." — its
    virtual-key code follows the layout, the scan code doesn't (numpad / is 0x135)."""
    return ENABLED and event.nativeScanCode() == SCAN_SLASH


def message(event_type, message_ptr):
    """(msg id, hwnd, wParam, lParam) of a native Windows message, or None."""
    if not ENABLED or bytes(event_type) != b"windows_generic_MSG":
        return None
    msg = wintypes.MSG.from_address(int(message_ptr))
    return msg.message, msg.hWnd, msg.wParam, msg.lParam


def extend_caption_client(hwnd, wparam, lparam):
    rect = _NCCALCSIZE_PARAMS.from_address(lparam).rgrc[0] if wparam else wintypes.RECT.from_address(lparam)
    top, left = rect.top, rect.left
    _user32.DefWindowProcW(hwnd, WM_NCCALCSIZE, wparam, lparam)
    # Leave the off-screen resize border out of a maximized client.
    rect.top = top + rect.left - left if _user32.IsZoomed(hwnd) else top


def caption_hit(msg):
    kind, hwnd, wparam, lparam = msg
    result = ctypes.c_ssize_t()
    if _dwm.DwmDefWindowProc(hwnd, kind, wparam, lparam, ctypes.byref(result)):
        return result.value
    return None


def caption_button_width(widget):
    hwnd = wintypes.HWND(int(widget.winId()))
    bounds = wintypes.RECT()
    if (_dwm.DwmGetWindowAttribute(hwnd, DWMWA_CAPTION_BUTTON_BOUNDS,
                                  ctypes.byref(bounds), ctypes.sizeof(bounds)) != 0
            or bounds.left >= bounds.right):
        return 138
    return round((bounds.right - bounds.left) / widget.devicePixelRatioF())


def calc_size(hwnd, wparam, lparam) -> bool:
    """WM_NCCALCSIZE: client area = the whole window. A maximized window hangs its
    frame off-screen, so pull the client rect back in by the frame thickness."""
    if not wparam:
        return False
    if _user32.IsZoomed(hwnd):
        params = _NCCALCSIZE_PARAMS.from_address(lparam)
        try:
            dpi = _user32.GetDpiForWindow(hwnd)
            padded = _user32.GetSystemMetricsForDpi(92, dpi)          # SM_CXPADDEDBORDER
            fx = _user32.GetSystemMetricsForDpi(32, dpi) + padded     # SM_CXSIZEFRAME
            fy = _user32.GetSystemMetricsForDpi(33, dpi) + padded     # SM_CYSIZEFRAME
        except Exception:
            padded = _user32.GetSystemMetrics(92)
            fx = _user32.GetSystemMetrics(32) + padded
            fy = _user32.GetSystemMetrics(33) + padded
        rect = params.rgrc[0]
        rect.left += fx
        rect.top += fy
        rect.right -= fx
        rect.bottom -= fy
    return True


DWMWA_BORDER_COLOR = 34            # Windows 11 (build 22000+); error on Windows 10
DWMWA_CAPTION_BUTTON_BOUNDS = 5
DWMWA_COLOR_NONE = 0xFFFFFFFE
DWMWA_COLOR_DEFAULT = 0xFFFFFFFF
DWMWA_NCRENDERING_POLICY = 2
DWMNCRP_USEWINDOWSTYLE, DWMNCRP_DISABLED = 0, 1
DWMWA_WINDOW_CORNER_PREFERENCE = 33
DWMWCP_DEFAULT, DWMWCP_DONOTROUND = 0, 1


def _set_dwm_attribute(hwnd, attribute: int, value: int) -> None:
    # Older versions of Windows return an error for unsupported attributes.
    data = ctypes.c_uint32(value)
    _dwm.DwmSetWindowAttribute(hwnd, attribute, ctypes.byref(data), ctypes.sizeof(data))


def set_transition_animation(widget, enabled: bool) -> None:
    # DWMWA_TRANSITIONS_FORCEDISABLED, independent of desktop animation settings.
    _set_dwm_attribute(wintypes.HWND(int(widget.winId())), 3, int(not enabled))


def capture_caption(widget, width):
    """Copy the visible Win32 caption, which QWidget.grab omits."""
    import struct

    from PySide6.QtGui import QImage

    hwnd = wintypes.HWND(int(widget.winId()))
    window, visible, client = wintypes.RECT(), wintypes.RECT(), wintypes.POINT()
    if not (_user32.GetWindowRect(hwnd, ctypes.byref(window))
            and _user32.ClientToScreen(hwnd, ctypes.byref(client))
            and _dwm.DwmGetWindowAttribute(
                hwnd, 9, ctypes.byref(visible), ctypes.sizeof(visible)) == 0):
        return None
    stride = (window.right - window.left) * 4
    height = client.y - window.top
    left = client.x - window.left
    top = max(0, visible.top - window.top)
    if height <= top or left < 0 or left + width > stride // 4:
        return None

    gdi = ctypes.windll.gdi32
    gdi.CreateCompatibleDC.restype = wintypes.HDC
    gdi.CreateDIBSection.restype = wintypes.HBITMAP
    gdi.SelectObject.restype = wintypes.HANDLE
    dc = wintypes.HDC(gdi.CreateCompatibleDC(None))
    if not dc:
        return None
    bits = ctypes.c_void_p()
    # BITMAPINFOHEADER for a top-down, 32-bit RGB DIB.
    header = struct.pack("<IiiHHIIiiII", 40, stride // 4, -height, 1, 32,
                         0, 0, 0, 0, 0, 0)
    bitmap = wintypes.HBITMAP(gdi.CreateDIBSection(dc, header, 0,
                                                 ctypes.byref(bits), None, 0))
    try:
        if not bitmap:
            return None
        previous = wintypes.HANDLE(gdi.SelectObject(dc, bitmap))
        try:
            if not _user32.PrintWindow(hwnd, dc, 2):  # PW_RENDERFULLCONTENT
                return None
            pixels = ctypes.string_at(bits, stride * height)
            caption = QImage(pixels, stride // 4, height, stride, QImage.Format_RGB32)
            return caption.copy(left, top, width, height - top)
        finally:
            gdi.SelectObject(dc, previous)
    finally:
        if bitmap:
            gdi.DeleteObject(bitmap)
        gdi.DeleteDC(dc)


def _set_rect_region(hwnd, left: int, top: int, right: int, bottom: int, *, redraw=False) -> bool:
    gdi = ctypes.windll.gdi32
    gdi.CreateRectRgn.restype = wintypes.HRGN
    region = gdi.CreateRectRgn(left, top, right, bottom)
    if not region:
        return False
    if _user32.SetWindowRgn(hwnd, wintypes.HRGN(region), redraw):
        return True  # Windows owns the region after success.
    gdi.DeleteObject(wintypes.HRGN(region))
    return False


def activate_without_frame_paint(hwnd, active) -> int:
    # Keep the activation change while suppressing the hidden native caption paint.
    return _user32.DefWindowProcW(hwnd, WM_NCACTIVATE, active, -1)


def set_canvas_region(widget, canvas, *, redraw=False) -> bool:
    """Clip a window to its canvas without changing its native geometry."""
    hwnd = wintypes.HWND(int(widget.winId()))
    if canvas is None:
        return bool(_user32.SetWindowRgn(hwnd, None, redraw))
    frame = wintypes.RECT()
    client = wintypes.POINT()
    if not (_user32.GetWindowRect(hwnd, ctypes.byref(frame))
            and _user32.ClientToScreen(hwnd, ctypes.byref(client))):
        return False
    dpr = widget.devicePixelRatioF()
    left = client.x - frame.left + round(canvas.x() * dpr)
    top = client.y - frame.top + round(canvas.y() * dpr)
    return _set_rect_region(hwnd, left, top, left + round(canvas.width() * dpr),
                            top + round(canvas.height() * dpr), redraw=redraw)


def refresh(widget, hidden: bool, *, clean: bool = False,
            recalculate: bool = True, caption_height: int = 0) -> None:
    """Apply the frame appearance and, for legacy Hide UI, recalculate its client area."""
    if not ENABLED:
        return
    hwnd = wintypes.HWND(int(widget.winId()))
    margins = _MARGINS(0, 0, round(caption_height * widget.devicePixelRatioF()), 0)
    _dwm.DwmExtendFrameIntoClientArea(hwnd, ctypes.byref(margins))
    _set_dwm_attribute(hwnd, DWMWA_BORDER_COLOR,
                       DWMWA_COLOR_NONE if hidden else DWMWA_COLOR_DEFAULT)
    if clean:
        _set_dwm_attribute(hwnd, DWMWA_NCRENDERING_POLICY,
                           DWMNCRP_DISABLED if hidden else DWMNCRP_USEWINDOWSTYLE)
        _set_dwm_attribute(hwnd, DWMWA_WINDOW_CORNER_PREFERENCE,
                           DWMWCP_DONOTROUND if hidden else DWMWCP_DEFAULT)
    if recalculate:
        # NOSIZE | NOMOVE | NOZORDER | NOACTIVATE | FRAMECHANGED
        _user32.SetWindowPos(hwnd, None, 0, 0, 0, 0, 0x0037)


def edge_hit(x: int, y: int, width: int, height: int, band: int) -> int:
    """Resize edges / corners for a point in window coordinates, 0 inside."""
    left, right = x < band, x >= width - band
    top, bottom = y < band, y >= height - band
    if top and left:
        return HTTOPLEFT
    if top and right:
        return HTTOPRIGHT
    if bottom and left:
        return HTBOTTOMLEFT
    if bottom and right:
        return HTBOTTOMRIGHT
    if left:
        return HTLEFT
    if right:
        return HTRIGHT
    if top:
        return HTTOP
    if bottom:
        return HTBOTTOM
    return 0


def hit_test_point(widget, hwnd: int, lparam: int) -> tuple[int, int]:
    """Decode WM_NCHITTEST's screen point to logical pixels in the widget."""
    x = ctypes.c_short(lparam & 0xFFFF).value
    y = ctypes.c_short((lparam >> 16) & 0xFFFF).value
    point = wintypes.POINT(x, y)
    _user32.ScreenToClient(wintypes.HWND(hwnd), ctypes.byref(point))
    scale = widget.devicePixelRatioF()
    return round(point.x / scale), round(point.y / scale)


# ------------------------------------------------ T44 / T45 (group 6: window as PiP)
WM_SIZING = 0x0214
WMSZ_LEFT, WMSZ_RIGHT, WMSZ_TOP, WMSZ_TOPLEFT = 1, 2, 3, 4
WMSZ_TOPRIGHT, WMSZ_BOTTOM, WMSZ_BOTTOMLEFT, WMSZ_BOTTOMRIGHT = 5, 6, 7, 8
_VK_SHIFT = 0x10


def shift_down() -> bool:
    """Shift held right now (WM_SIZING carries no key state)."""
    return ENABLED and bool(_user32.GetAsyncKeyState(_VK_SHIFT) & 0x8000)


def sizing_rect(lparam):
    """The RECT that WM_SIZING lets us change in place (window rect, physical px)."""
    return wintypes.RECT.from_address(int(lparam))


WM_ENTERSIZEMOVE, WM_EXITSIZEMOVE = 0x0231, 0x0232


def drag_aspect(video_w: int, video_h: int, video_aspect: float | None) -> float | None:
    """T106 (B2): the proportions Shift keeps = the video area as it is right now (no
    jump on the first move). If that area already fits the picture (± 2 px rounding,
    e.g. after Ctrl+Shift+R), the picture's exact aspect — no drift."""
    if video_w <= 0 or video_h <= 0:
        return video_aspect
    if video_aspect and abs(video_w - video_h * video_aspect) <= 2:
        return video_aspect
    return video_w / video_h


def proportional_size(w: int, h: int, extra_w: int, extra_h: int, aspect: float,
                      min_w: int, min_h: int, max_w: int, max_h: int,
                      by_width: bool) -> tuple[int, int]:
    """Constrain the canvas aspect while accounting for the window chrome."""
    free_w, free_h = w, h
    if by_width:
        h = round(max(1, w - extra_w) / aspect) + extra_h
    else:
        w = round(max(1, h - extra_h) * aspect) + extra_w
    # not past the screen: the window stops growing there (keeps the aspect)
    if h > max_h:
        h = max_h
        w = round((h - extra_h) * aspect) + extra_w
    if w > max_w:
        w = max_w
        h = round((w - extra_w) / aspect) + extra_h
    # at the minimum size: stop at the smallest window that still keeps the aspect
    if w < min_w:
        w = min_w
        h = round((w - extra_w) / aspect) + extra_h
    if h < min_h:
        h = min_h
        w = round((h - extra_h) * aspect) + extra_w
    if w > max_w or h > max_h:           # min and screen disagree: a plain resize
        w, h = min(free_w, max_w), min(free_h, max_h)
    return max(w, min_w), max(h, min_h)


def keep_aspect(rect, edge: int, extra_w: int, extra_h: int, aspect: float,
                min_w: int, min_h: int, max_w: int, max_h: int) -> None:
    """T44: change the dragged RECT so the video area (window minus `extra`) keeps
    `aspect` (w/h). The dragged edge leads: left/right → width, top/bottom → height,
    a corner → whichever moved more. The opposite edge/corner stays put. At the
    window's minimum it stops at the smallest size that keeps the aspect, at the
    screen's size it stops growing; when the two disagree (a tall video with the full
    panels) the aspect can't be kept and it's a plain resize."""
    w, h = rect.right - rect.left, rect.bottom - rect.top
    free_w, free_h = w, h                # the plain drag, if the aspect can't be kept
    vw, vh = max(1, w - extra_w), max(1, h - extra_h)
    if edge in (WMSZ_LEFT, WMSZ_RIGHT):
        by_width = True
    elif edge in (WMSZ_TOP, WMSZ_BOTTOM):
        by_width = False
    else:   # corner: the axis that moved further from the aspect leads
        by_width = vw / aspect >= vh
    if by_width:
        h = round(max(1, w - extra_w) / aspect) + extra_h
    else:
        w = round(max(1, h - extra_h) * aspect) + extra_w
    # not past the screen: the window stops growing there (keeps the aspect)
    if h > max_h:
        h = max_h
        w = round((h - extra_h) * aspect) + extra_w
    if w > max_w:
        w = max_w
        h = round((w - extra_w) / aspect) + extra_h
    # at the minimum size: stop at the smallest window that still keeps the aspect
    if w < min_w:
        w = min_w
        h = round((w - extra_w) / aspect) + extra_h
    if h < min_h:
        h = min_h
        w = round((h - extra_h) * aspect) + extra_w
    if w > max_w or h > max_h:           # min and screen disagree: a plain resize
        w, h = min(free_w, max_w), min(free_h, max_h)
    w, h = max(w, min_w), max(h, min_h)
    # anchor the opposite side
    if edge in (WMSZ_LEFT, WMSZ_TOPLEFT, WMSZ_BOTTOMLEFT):
        rect.left = rect.right - w
    else:
        rect.right = rect.left + w
    if edge in (WMSZ_TOP, WMSZ_TOPLEFT, WMSZ_TOPRIGHT):
        rect.top = rect.bottom - h
    else:
        rect.bottom = rect.top + h


def raise_without_owner(hwnd) -> None:
    """Raise an overlay without restacking its owner."""
    if ENABLED and hwnd:
        # HWND_TOP, NOSIZE | NOMOVE | NOACTIVATE | NOOWNERZORDER
        _user32.SetWindowPos(wintypes.HWND(int(hwnd)), None, 0, 0, 0, 0, 0x0213)


def set_topmost(hwnd, on: bool) -> None:
    """T45: Pin on Top through WinAPI — Qt's WindowStaysOnTopHint re-creates the
    native window, which breaks the OpenGL view and the Hide UI frame."""
    if not ENABLED or not hwnd:
        return
    swp_nosize, swp_nomove, swp_noactivate = 0x0001, 0x0002, 0x0010
    after = wintypes.HWND(-1 if on else -2)       # HWND_TOPMOST / HWND_NOTOPMOST
    _user32.SetWindowPos(wintypes.HWND(int(hwnd)), after, 0, 0, 0, 0,
                         swp_nosize | swp_nomove | swp_noactivate)


def is_topmost(hwnd) -> bool:
    return bool(_user32.GetWindowLongW(hwnd, -20) & 0x0008)  # GWL_EXSTYLE, WS_EX_TOPMOST


def any_mouse_button_down() -> bool:
    """Whether any primary/secondary/middle mouse button is physically pressed."""
    if not ENABLED:
        return False
    return any(_user32.GetAsyncKeyState(vk) & 0x8000 for vk in (0x01, 0x02, 0x04))


def cursor_over_window(widget) -> bool:
    """Whether the physical cursor hits `widget` (or its child HWND) without occlusion."""
    if not ENABLED or not widget.isVisible() or widget.isMinimized():
        return False
    from PySide6.QtCore import Qt

    if not widget.testAttribute(Qt.WidgetAttribute.WA_WState_Created):
        return False
    point = wintypes.POINT()
    if not _user32.GetCursorPos(ctypes.byref(point)):
        return False
    hit = _user32.WindowFromPoint(point)
    if not hit:
        return False
    owner = int(widget.winId())
    return int(hit) == owner or bool(_user32.IsChild(wintypes.HWND(owner), wintypes.HWND(hit)))


_SHELL_FOREGROUND_CLASSES = frozenset({
    "Shell_TrayWnd",
    "Shell_SecondaryTrayWnd",
    "Progman",
    "WorkerW",
})


def ensure_startup_foreground(widget) -> bool:
    """If the Windows Taskbar or Desktop kept foreground across cloaked startup,
    reclaim foreground for the newly uncloaked window without stealing from user apps."""
    if not ENABLED or not widget.isVisible() or widget.isMinimized():
        return False
    hwnd = int(widget.winId())
    handle = wintypes.HWND(hwnd)
    fg = int(_user32.GetForegroundWindow() or 0)
    if fg == hwnd:
        focus = int(_user32.GetFocus() or 0)
        if focus != hwnd and not (focus and _user32.IsChild(handle, wintypes.HWND(focus))):
            _user32.SetFocus(handle)
        return False
    if not fg:
        _dwm.DwmFlush()
        _user32.SetForegroundWindow(handle)
        return int(_user32.GetForegroundWindow() or 0) == hwnd
    buf = ctypes.create_unicode_buffer(64)
    if not _user32.GetClassNameW(wintypes.HWND(fg), buf, 64) or buf.value not in _SHELL_FOREGROUND_CLASSES:
        return False
    # Let DWM commit DWMWA_CLOAK=0 so the Taskbar sees an uncloaked window on activation.
    _dwm.DwmFlush()
    if _user32.SetForegroundWindow(handle) and int(_user32.GetForegroundWindow() or 0) == hwnd:
        return True
    my_tid = _kernel32.GetCurrentThreadId()
    fg_tid = _user32.GetWindowThreadProcessId(wintypes.HWND(fg), None)
    attached = False
    if fg_tid and fg_tid != my_tid:
        attached = bool(_user32.AttachThreadInput(my_tid, fg_tid, True))
    try:
        _user32.BringWindowToTop(handle)
        _user32.SetForegroundWindow(handle)
        _user32.SetFocus(handle)
    finally:
        if attached:
            _user32.AttachThreadInput(my_tid, fg_tid, False)
    return int(_user32.GetForegroundWindow() or 0) == hwnd


def window_size(hwnd) -> tuple[int, int, int, int] | None:
    """(width, height, invisible_w, invisible_h) of the native window in physical px.
    The size is the same box WM_SIZING hands us — with Windows 11's invisible resize
    borders (Qt's frameGeometry doesn't match it); invisible_* is how much of it
    isn't drawn (DWM's extended frame bounds), so the visible window can fill the screen."""
    if not ENABLED or not hwnd:
        return None
    handle = wintypes.HWND(int(hwnd))
    rect = wintypes.RECT()
    if not _user32.GetWindowRect(handle, ctypes.byref(rect)):
        return None
    w, h = rect.right - rect.left, rect.bottom - rect.top
    shown = wintypes.RECT()
    dwmwa_extended_frame_bounds = 9
    if _dwm.DwmGetWindowAttribute(handle, dwmwa_extended_frame_bounds,
                                  ctypes.byref(shown), ctypes.sizeof(shown)) != 0:
        return w, h, 0, 0
    return w, h, w - (shown.right - shown.left), h - (shown.bottom - shown.top)

