"""Qt bridge for the opt-in macOS IOSurface renderer."""
import ctypes as ct
import os
import threading
import time
from contextlib import contextmanager

from PySide6.QtCore import Qt, QTimer
from PySide6.QtGui import QCursor, QImage, QPainter
from PySide6.QtWidgets import QApplication, QWidget

from . import mac_fs_trace as trace
from . import startup_log

_double_pointer = ct.POINTER(ct.c_double)
_resize_callback = ct.CFUNCTYPE(None, ct.c_double, ct.c_double, _double_pointer, _double_pointer)
_resize_notice = ct.CFUNCTYPE(None)
_scroll_callback = ct.CFUNCTYPE(ct.c_bool, *([ct.c_double] * 4), ct.c_int, ct.c_bool)
_startup_frame_callback = ct.CFUNCTYPE(None, ct.c_uint32, ct.c_int, ct.c_int, ct.c_bool)


class IOSurface(QWidget):
    def __init__(self, parent=None):
        super().__init__(parent)
        self._native = None
        self._startup_frame_cb = None
        self._startup_native = None
        self._startup_lock = threading.Lock()
        self._layer_lib = None
        self._view_attached = False
        self._m4 = os.environ.get("QTC_MAC_M4", "").strip() != "0"
        self._resize_view_id = None
        self._scroll_monitor = None
        self._geometry_depth = 0
        self._geometry_key = None
        self._had_overlay = False
        self._fit_crop_key = None
        self._cursor_sync = QTimer(self)
        self._cursor_sync.setSingleShot(True)
        self._cursor_sync.timeout.connect(self._sync_native_cursor)
        self.setAttribute(Qt.WidgetAttribute.WA_DontCreateNativeAncestors)
        self.setAttribute(Qt.WidgetAttribute.WA_NativeWindow)

    def _load_layer_lib(self):
        if self._layer_lib is not None:
            return self._layer_lib
        library = os.environ.get("QTC_MAC_IOSURFACE_LIB")
        if not library:
            raise RuntimeError("Set QTC_MAC_IOSURFACE_LIB to the built render.dylib")
        lib = ct.CDLL(library)
        startup_log.mark("IOSurface: render dylib loaded")
        signatures = {
            "attach": (ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_bool, ct.POINTER(ct.c_int)),
            "begin": (None, ct.c_void_p, ct.c_bool),
            "geometry": (None, ct.c_void_p, *([ct.c_double] * 4), ct.c_bool),
            "overlay": (None, ct.c_void_p, ct.c_void_p, ct.c_size_t, ct.c_size_t, ct.c_size_t,
                        *([ct.c_double] * 4)),
            "fit_crop": (None, ct.c_void_p, *([ct.c_double] * 11),
                         ct.POINTER(ct.c_double), ct.c_size_t, ct.c_uint32, ct.c_uint32),
            "detach": (None, ct.c_void_p),
            "cursor": (None, ct.c_void_p, ct.c_char_p),
        }
        for name, (result, *args) in signatures.items():
            function = getattr(lib, f"chik_layer_{name}")
            function.restype, function.argtypes = result, args
        for name, (result, *args) in {
            "frame_ready": (ct.c_bool, ct.c_void_p),
            "hold_frame": (None, ct.c_void_p, ct.c_bool),
            "prepare": (ct.c_void_p, ct.c_bool),
            "bind_player": (ct.c_bool, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_int)),
            "attach_view": (None, ct.c_void_p, ct.c_void_p),
            "seed_geometry": (None, ct.c_void_p, ct.c_int, ct.c_int),
        }.items():
            if hasattr(lib, f"chik_layer_{name}"):
                function = getattr(lib, f"chik_layer_{name}")
                function.restype, function.argtypes = result, args
        self._layer_lib = lib
        return lib

    def prepare_layer(self):
        if not self._m4:
            return
        lib = self._load_layer_lib()
        if hasattr(lib, "chik_layer_prepare"):
            self._native = lib.chik_layer_prepare(trace.TRACE)

    def bind_layer(self, player):
        lib = self._load_layer_lib()
        if self._m4 and self._native and hasattr(lib, "chik_layer_bind_player"):
            status = ct.c_int()
            if not lib.chik_layer_bind_player(self._native, player.handle, ct.byref(status)):
                lib.chik_layer_detach(self._native)
                self._native = None
                raise RuntimeError(f"IOSurface render context failed ({status.value})")
            startup_log.mark("IOSurface: player bound")
            if startup_log.ENABLED:
                self._install_startup_probes(lib)
            return
        self.attach_layer(player)

    def attach_view(self):
        if not self._native or self._view_attached:
            return
        if hasattr(self._layer_lib, "chik_layer_attach_view"):
            self._layer_lib.chik_layer_attach_view(self._native, int(self.winId()))
            self._view_attached = True

    def seed_layer_geometry(self, frame_size):
        if not self._m4 or not self._native or self.has_video:
            return
        if not hasattr(self._layer_lib, "chik_layer_seed_geometry"):
            return
        if frame_size is None:
            self._layer_lib.chik_layer_seed_geometry(self._native, 0, 0)
            return
        fw, fh = frame_size
        vw, vh = self.width(), self.height()
        if fw <= 0 or fh <= 0 or vw <= 0 or vh <= 0:
            return
        scale = min(vw / fw, vh / fh)
        dpr = self.devicePixelRatioF()
        self._layer_lib.chik_layer_seed_geometry(
            self._native, max(1, round(fw * scale * dpr)), max(1, round(fh * scale * dpr)))

    def showEvent(self, event):
        if self._native and not self._view_attached:
            self.attach_view()
        super().showEvent(event)

    def attach_layer(self, player):
        lib = self._load_layer_lib()
        view_id = int(self.winId())
        startup_log.mark("IOSurface: winId ready")
        status = ct.c_int()
        self._native = lib.chik_layer_attach(view_id, player.handle,
                                             trace.TRACE, ct.byref(status))
        if not self._native:
            raise RuntimeError(f"IOSurface render context failed ({status.value})")
        self._view_attached = True
        startup_log.mark("IOSurface: layer attached")
        if startup_log.ENABLED:
            self._install_startup_probes(lib)

    def _install_startup_probes(self, lib):
        if hasattr(lib, "chik_layer_init_timings"):
            timings = lib.chik_layer_init_timings
            timings.argtypes = (ct.c_void_p, _double_pointer, _double_pointer, _double_pointer)
            timings.restype = None
            dlopen_ms, cgl_ms, mpv_ctx_ms = ct.c_double(), ct.c_double(), ct.c_double()
            timings(self._native, ct.byref(dlopen_ms), ct.byref(cgl_ms), ct.byref(mpv_ctx_ms))
            startup_log.mark(
                f"IOSurface: worker init (dlopen {dlopen_ms.value:.2f} ms, "
                f"CGL {cgl_ms.value:.2f} ms, mpv_ctx {mpv_ctx_ms.value:.2f} ms)"
            )
        if hasattr(lib, "chik_layer_set_startup_callback") and not startup_log._finished:
            set_cb = lib.chik_layer_set_startup_callback
            set_cb.argtypes = (ct.c_void_p, _startup_frame_callback)
            set_cb.restype = None

            @_startup_frame_callback
            def on_frame(frame_id, width, height, non_black):
                startup_log.mark(f"IOSurface: first frame published ({width}x{height})", once=True)
                if non_black:
                    startup_log.finish(
                        f"IOSurface: first non-black frame published (#{frame_id} {width}x{height})"
                    )

            native = self._native

            def disable_probe():
                with self._startup_lock:
                    if self._startup_native == native:
                        set_cb(native, _startup_frame_callback())
                        self._startup_native = None

            with self._startup_lock:
                self._startup_frame_cb = on_frame
                self._startup_native = native
                set_cb(native, on_frame)
            startup_log.on_finish(disable_probe)

    def close_layer(self):
        if self._native:
            with self._startup_lock:
                native = self._startup_native
                self._startup_native = None
                if native is not None and hasattr(self._layer_lib, "chik_layer_set_startup_callback"):
                    self._layer_lib.chik_layer_set_startup_callback(native, _startup_frame_callback())
            if self._scroll_monitor:
                self._layer_lib.chik_layer_remove_scroll_monitor(self._scroll_monitor)
                self._scroll_monitor = None
                self._scroll_callback = None
            if self._resize_view_id is not None:
                self._layer_lib.chik_layer_window_resize(
                    self._resize_view_id, _resize_callback(), _resize_notice())
                self._resize_view_id = None
                self._resize_callback = None
                self._resize_notice = None
            self._layer_lib.chik_layer_detach(self._native)
            self._native = None
            self._startup_frame_cb = None
            self._view_attached = False

    def hold_layer_frame(self, hold: bool) -> None:
        if self._native and self._view_attached:
            toggle = getattr(self._layer_lib, "chik_layer_hold_frame", None)
            if toggle is not None:
                toggle(self._native, hold)

    def startup_frame_ready(self):
        if not self._native or not self._view_attached:
            return False
        ready = getattr(self._layer_lib, "chik_layer_frame_ready", None)
        return ready is None or ready(self._native)  # allow older renderer overrides

    def install_scroll_monitor(self, callback):
        if self._scroll_monitor:
            return
        install = self._layer_lib.chik_layer_monitor_scroll
        install.argtypes = (ct.c_void_p, _scroll_callback)
        install.restype = ct.c_void_p
        remove = self._layer_lib.chik_layer_remove_scroll_monitor
        remove.argtypes = (ct.c_void_p,)
        remove.restype = None
        self._scroll_callback = _scroll_callback(callback)
        self._scroll_monitor = install(int(self.winId()), self._scroll_callback)

    def install_proportional_resize(self, view_id, constrain, reset, align_caption=None):
        install = self._layer_lib.chik_layer_window_resize
        install.argtypes = (ct.c_void_p, _resize_callback, _resize_notice)
        install.restype = None

        @_resize_callback
        def on_resize(frame_width, frame_height, width, height):
            if width and height:
                width[0], height[0] = constrain(width[0], height[0], frame_width, frame_height)
            else:
                reset()

        self._resize_view_id = int(view_id)
        self._resize_callback = on_resize
        self._resize_notice = _resize_notice(align_caption) if align_caption is not None else _resize_notice()
        install(self._resize_view_id, on_resize, self._resize_notice)

    def sync_layer_cursor(self):
        # Apply after Cocoa finishes dispatching the move and its cursor update.
        if not self._cursor_sync.isActive():
            self._cursor_sync.start(0)

    def _sync_native_cursor(self):
        window = self.window()
        if (self._native and self.isActiveWindow() and QApplication.overrideCursor() is None
                and window.childAt(window.mapFromGlobal(QCursor.pos())) is self):
            self._layer_lib.chik_layer_cursor(self._native, self.cursor().shape().name.encode("ascii"))

    def clear_layer_cursor(self):
        self._cursor_sync.stop()
        if self._native:
            self._layer_lib.chik_layer_cursor(self._native, None)

    def _layer_geometry(self):
        rect = self.video_rect() if self.is_fit() else self.rect()
        return (*rect.getRect(), self.has_video and not rect.isEmpty())

    def _end_layer_geometry(self, key):
        try:
            # Publish the mask with the layer frames that its pixels were drawn for.
            self.paint_layer_crop()
        finally:
            trace.mark("iosurface.geometry", key)
            if startup_log.ENABLED and key[4]:
                startup_log.mark(f"IOSurface: first geometry synced ({round(key[2])}x{round(key[3])})", once=True)
            self._layer_lib.chik_layer_geometry(self._native, *key[:5])
            self._geometry_key = key

    def sync_layer_geometry(self, *, repaint_crop=False):
        if not self._native or not self._view_attached or self._geometry_depth:
            return
        key = (*self._layer_geometry(), self.devicePixelRatioF())
        if self._m4 and self._geometry_key is None and not key[4]:
            self._geometry_key = key
            return
        if self._geometry_key == key:
            if repaint_crop:
                self.paint_layer_crop()
            return
        # AppKit can call back into paintEvent during the flush.
        self._geometry_depth += 1
        try:
            self._layer_lib.chik_layer_begin(self._native, False)
            self._end_layer_geometry(key)
        finally:
            self._geometry_depth -= 1

    @contextmanager
    def layer_transition(self):
        if not self._native or not self._view_attached:
            yield
            return
        outer = self._geometry_depth == 0
        self._geometry_depth += 1
        if outer:
            self._layer_lib.chik_layer_begin(self._native, True)
        try:
            yield
        finally:
            try:
                if outer:
                    self._end_layer_geometry((*self._layer_geometry(), self.devicePixelRatioF()))
            finally:
                self._geometry_depth -= 1

    def paint_layer_crop(self):
        if not self._native:
            return
        if self.has_video and not self.size().isEmpty() and self.crop_overlay_visible():
            if self.is_fit():
                self._paint_fit_crop()
                return
            self._fit_crop_key = None
            ratio = self.devicePixelRatioF()
            image = QImage(round(self.width() * ratio), round(self.height() * ratio),
                           QImage.Format.Format_ARGB32_Premultiplied)
            image.setDevicePixelRatio(ratio)
            image.fill(Qt.GlobalColor.transparent)
            with QPainter(image) as painter:
                self._paint_crop(painter)
            pixels = ct.c_char.from_buffer(image.bits())
            self._layer_lib.chik_layer_overlay(self._native, ct.byref(pixels),
                                               image.width(), image.height(), image.bytesPerLine(),
                                               0, 0, 0, 0)
            self._had_overlay = True
        elif self._had_overlay:
            self._layer_lib.chik_layer_overlay(self._native, None, 0, 0, 0, 0, 0, 0, 0)
            self._had_overlay = False
            self._fit_crop_key = None

    def _paint_fit_crop(self):
        started = time.perf_counter()
        shown = self._shown_crop()
        if shown is None:
            if self._had_overlay:
                self._layer_lib.chik_layer_overlay(self._native, None, 0, 0, 0, 0, 0, 0, 0)
                self._had_overlay = False
                self._fit_crop_key = None
            return
        logical_stroke = self._crop_stroke()
        line = self._crop_line(shown, logical_stroke)
        handles = tuple(value for rect in self._crop_handles(line, logical_stroke) for value in rect.getRect())
        hole = (0., 0., 0., 0.)
        picture = self.video_rect()
        if not picture.isEmpty() and (self.crop_enabled or self._draft is not None):
            hole = ((shown.x() - picture.x()) / picture.width(),
                    (shown.y() - picture.y()) / picture.height(),
                    shown.width() / picture.width(), shown.height() / picture.height())
        stroke = logical_stroke if self.edge_crop else 1.0 / self.devicePixelRatioF()
        outline, tabs = self._crop_colors()
        key = (self.height(), stroke, *line.getRect(), *hole, float(not self.edge_crop),
               outline.rgba(), tabs.rgba(), handles)
        if key == self._fit_crop_key:
            return
        boxes = (ct.c_double * len(handles))(*handles)
        self._layer_lib.chik_layer_fit_crop(self._native, *key[:-3], boxes, len(handles) // 4,
                                           outline.rgba(), tabs.rgba())
        self._fit_crop_key = key
        self._had_overlay = True
        if trace.TRACE and self._draft is not None:
            print("iosurface.crop.fit", round((time.perf_counter() - started) * 1000, 3), flush=True)
