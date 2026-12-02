"""Windows presentation. mpv owns the video pixels, Qt owns the crop and input."""
import ctypes
import os
import time
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPixmap, QRegion
from PySide6.QtWidgets import QLabel, QWidget

from . import startup_log
from . import theme, win_frame
from .win_composition import CompositionTarget


class CropLayer(QWidget):
    def __init__(self, view):
        super().__init__(view, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowDoesNotAcceptFocus
                         | Qt.WindowTransparentForInput)
        self.view = view
        self.setAttribute(Qt.WA_TranslucentBackground)
        self.setAttribute(Qt.WA_ShowWithoutActivating)
        self._native_clip = None
        self._align_after_flush = QTimer(self, singleShot=True)
        self._align_after_flush.timeout.connect(self.align_if_visible)

    def align_to(self, host: QWidget) -> bool:
        """Place the top-level alpha layer over the native child in screen pixels."""
        user32 = ctypes.windll.user32
        layer_handle = wintypes.HWND(int(self.winId()))
        host_handle = wintypes.HWND(int(host.winId()))
        layer_rect, host_rect = wintypes.RECT(), wintypes.RECT()
        if not (user32.GetWindowRect(layer_handle, ctypes.byref(layer_rect))
                and user32.GetWindowRect(host_handle, ctypes.byref(host_rect))):
            return False
        moved = False
        if bytes(layer_rect) != bytes(host_rect):
            # SWP_NOZORDER | SWP_NOACTIVATE
            moved = bool(user32.SetWindowPos(layer_handle, None, host_rect.left, host_rect.top,
                                             host_rect.right - host_rect.left,
                                             host_rect.bottom - host_rect.top, 0x0014))
            if moved:
                user32.GetWindowRect(layer_handle, ctypes.byref(layer_rect))
        self._clip_to_owner(layer_handle, layer_rect)
        return moved

    def _clip_to_owner(self, layer_handle, rect):
        # The crop shade is a separate HWND. Windows clips the video child to
        # its owner, but can composite the shade into the invisible resize border.
        owner = wintypes.HWND(int(self.view.owner.winId()))
        visible = wintypes.RECT()
        dwm = ctypes.windll.dwmapi
        if dwm.DwmGetWindowAttribute(owner, 9, ctypes.byref(visible), ctypes.sizeof(visible)) != 0:
            return
        # DWM's frame bounds can still include pixels excluded by Hide UI.
        # The owner's custom region is relative to the native window, not its client.
        user32 = ctypes.windll.user32
        region, frame = wintypes.RECT(), wintypes.RECT()
        if (user32.GetWindowRgnBox(owner, ctypes.byref(region))
                and user32.GetWindowRect(owner, ctypes.byref(frame))):
            visible.left = max(visible.left, frame.left + region.left)
            visible.top = max(visible.top, frame.top + region.top)
            visible.right = min(visible.right, frame.left + region.right)
            visible.bottom = min(visible.bottom, frame.top + region.bottom)
            if self.view.owner._clip_resize_edge and self.devicePixelRatioF() % 1:
                # Qt can round the alpha HWND's origin one pixel to the right
                # when it submits the next bitmap during a fractional-DPI drag.
                visible.right -= 1
        width, height = rect.right - rect.left, rect.bottom - rect.top
        left = max(0, visible.left - rect.left)
        top = max(0, visible.top - rect.top)
        right = min(width, visible.right - rect.left)
        bottom = min(height, visible.bottom - rect.top)
        clip = (left, top, max(left, right), max(top, bottom))
        if clip == (0, 0, width, height):
            clip = None
        if clip == self._native_clip:
            return
        gdi = ctypes.windll.gdi32
        gdi.CreateRectRgn.restype = wintypes.HRGN
        region = gdi.CreateRectRgn(*clip) if clip is not None else None
        if clip is not None and not region:
            return
        # The bitmap already contains the full layer. Redrawing on a region
        # change lets Qt round the layered HWND origin again at fractional DPI.
        if user32.SetWindowRgn(layer_handle, wintypes.HRGN(region), False):
            self._native_clip = clip  # Windows owns the region after success.
        elif region:
            gdi.DeleteObject(wintypes.HRGN(region))

    def align_if_visible(self):
        if self.isVisible():
            self.align_to(self.view.host)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setClipRegion(self.view.exposed)
        if self.view._replacement_image is not None:
            self.view._paint_replacement(painter)
        elif self.view.crop_overlay_visible():
            # The swap chain and this layered window can resize on different frames.
            # Shading the whole viewport covers either video extent, including rounded edges.
            self.view._paint_crop(painter, shade_bounds=QRectF(self.rect()))
        painter.end()
        # Qt's layered-window flush can round the screen origin again at fractional DPI.
        self._align_after_flush.start(0)


class D3D11Surface(QWidget):
    surface_ready = Signal()
    _replacement_ready = Signal(object)
    _replacement_paused = Signal(object)
    _replacement_captured = Signal(object, object)
    _fullscreen_paused = Signal(object, bool)
    _fullscreen_captured = Signal(object, object)

    def __init__(self, parent):
        super().__init__(parent)
        self.host = QWidget(self)
        self.host.setAttribute(Qt.WA_DontCreateNativeAncestors)
        self.host.setAttribute(Qt.WA_TransparentForMouseEvents)
        palette = self.host.palette()
        palette.setColor(QPalette.Window, QColor(theme.VIDEO_BG))
        self.host.setPalette(palette)
        self.host.setAutoFillBackground(True)
        self.host.hide()
        hwnd = int(self.host.winId())
        # mpv creates another child below this HWND. Let Windows route input
        # past both, to the Qt video widget (also while Crop is off).
        enable_window = ctypes.windll.user32.EnableWindow
        enable_window.argtypes = [wintypes.HWND, wintypes.BOOL]
        enable_window.restype = wintypes.BOOL
        enable_window(hwnd, False)
        self.composition = None
        if os.environ.get("QTC_D3D11_WINDOW") != "1":
            try:
                self.composition = CompositionTarget(hwnd)
            except OSError as exc:
                startup_log.mark(f"DirectComposition unavailable: {exc}")
        self.output_options = dict(vo="gpu-next", gpu_context="d3d11")
        self._output_size = self._physical_size()
        if self.composition is not None:
            # A composition visual keeps the old buffer at its native size
            # while mpv draws a new one. A window swap chain can stretch it.
            self.output_options.update(d3d11_output_mode="composition",
                                       d3d11_composition_size=self._output_size)
        else:
            self.output_options["wid"] = str(hwnd)
        self.layer = CropLayer(self)
        self.exposed = QRegion()
        self.controls = []
        self.owner = self.window()
        self.owner.installEventFilter(self)
        self._ready = False
        self._closing = False
        self._first_frame_ready = False
        self._replacement_token = None
        self._replacement_capture = None
        self._replacement_image = None
        self._fullscreen_change = None
        self._fullscreen_cover = None
        self._fullscreen_cloaked = False
        self._fullscreen_holding = False
        self.live_fullscreen_enabled = os.environ.get("QTC_LIVE_FULLSCREEN") == "1"
        self._fullscreen_mirror = None
        self._fullscreen_crop_cover = None
        self._live_reference = None
        self._live_frame_size = None
        self._reveal_timer = QTimer(self)
        self._reveal_timer.setSingleShot(True)
        self._reveal_timer.timeout.connect(self._release_replacement_image)
        self._replacement_paused.connect(self._capture_paused_frame, Qt.QueuedConnection)
        self._replacement_captured.connect(self._finish_capture, Qt.QueuedConnection)
        self._replacement_ready.connect(self._finish_replacement, Qt.QueuedConnection)
        self._fullscreen_paused.connect(self._capture_fullscreen, Qt.QueuedConnection)
        self._fullscreen_captured.connect(self._switch_fullscreen, Qt.QueuedConnection)
        self._composition_needs_attach = self.composition is not None
        self._missing_swapchain_logged = False
        self._seek_done.connect(self._show_rendered_surface, Qt.QueuedConnection)

    def transition_fullscreen(self, change) -> bool:
        if self._fullscreen_change is not None:
            return True
        if (self.composition is None or not self._first_frame_ready or not self.has_video
                or self._replacement_token is not None or not self.isVisible()
                or self.owner.isMinimized()):
            return False
        self._fullscreen_change = change
        if (self.live_fullscreen_enabled and self._scale is None
                and self._start_live_fullscreen(change)):
            return True
        if not self.playing:
            self._capture_fullscreen(change, True)
            return True

        self._fullscreen_holding = True

        def paused(error, _data):
            self._fullscreen_paused.emit(change, not error)

        try:
            self.player.command_async("set", "pause", "yes", callback=paused)
        except Exception:
            self._capture_fullscreen(change, False)
        QTimer.singleShot(240, self, lambda: self._switch_fullscreen(change, None))
        return True

    def _physical_video_rect(self):
        rect = self.video_rect()
        dpr = self.devicePixelRatioF()
        return QRectF(rect.x() * dpr, rect.y() * dpr,
                      rect.width() * dpr, rect.height() * dpr)

    @staticmethod
    def _map_live_video(target, reference, destination):
        scale = destination.width() / reference.width()
        target.set_transform(scale, destination.x() - reference.x() * scale,
                             destination.y() - reference.y() * scale)

    def _start_live_fullscreen(self, change):
        previous = self.composition.present_state()
        outgoing = self._physical_video_rect()
        if (previous is None or previous[0] != self._output_size or outgoing.isEmpty()
                or self.exposed.isEmpty()):
            return False
        reference = self._live_reference if self._live_reference is not None else outgoing
        try:
            self._show_fullscreen_cover(None)
            cover = self._fullscreen_cover
            host = QWidget(cover)
            screen_origin = self.mapToGlobal(QPoint())
            host.setGeometry(QRect(cover.mapFromGlobal(screen_origin), self.size()))
            host.setMask(self.exposed)
            self._fullscreen_mirror = self.composition.mirror_to(int(host.winId()))
            self._map_live_video(self._fullscreen_mirror, reference, outgoing)
            host.show()
            if self.crop_overlay_visible():
                theme.cloak(cover, True)
                self._show_live_crop_cover(cover, screen_origin)
            cover.show()
            cover.repaint()
            theme.dwm_flush()
        except OSError as exc:
            startup_log.mark(f"T114 live cover unavailable: {exc}")
            self._remove_fullscreen_cover()
            return False
        self._live_reference = reference
        self._live_frame_size = self.frame_size
        if self._fullscreen_crop_cover is not None:
            # Let Qt deliver the first expose and submit the layered bitmap
            # before the mirror and its Crop layer replace the outgoing view.
            QTimer.singleShot(0, self, lambda: self._reveal_live_crop_cover(change, previous))
        else:
            self._queue_live_fullscreen_resize(change, previous)
        return True

    def _reveal_live_crop_cover(self, change, previous):
        if self._fullscreen_change is not change:
            return
        theme.cloak(self._fullscreen_crop_cover, False)
        theme.cloak(self._fullscreen_cover, False)
        theme.dwm_flush()
        self._queue_live_fullscreen_resize(change, previous)

    def _queue_live_fullscreen_resize(self, change, previous):
        startup_log.mark("T114 live cover shown")
        QTimer.singleShot(self._two_refreshes_ms(), self,
                          lambda: self._resize_under_cover(change, previous))

    def _show_live_crop_cover(self, cover, screen_origin):
        # Crop is a separate layered HWND. Keep a copy in the outgoing
        # viewport while the original layer follows the resized video host.
        dpr = self.devicePixelRatioF()
        extent = self.size() * dpr
        frame = QPixmap(extent)
        frame.setDevicePixelRatio(dpr)
        frame.fill(Qt.transparent)
        painter = QPainter(frame)
        painter.setClipRegion(self.exposed)
        clip = self.layer._native_clip
        if clip is not None:
            left, top, right, bottom = clip
            painter.setClipRect(QRectF(left / dpr, top / dpr,
                                       (right - left) / dpr, (bottom - top) / dpr),
                                Qt.IntersectClip)
        self._paint_crop(painter, shade_bounds=QRectF(self.rect()))
        painter.end()

        overlay = QLabel(cover, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                         | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        overlay.setAttribute(Qt.WA_TranslucentBackground)
        overlay.setAttribute(Qt.WA_ShowWithoutActivating)
        overlay.setMargin(0)
        overlay.setPixmap(frame)
        overlay.setGeometry(QRect(screen_origin, self.size()))
        self._fullscreen_crop_cover = overlay
        win_frame.set_transition_animation(overlay, False)
        theme.cloak(overlay, True)
        overlay.show()
        overlay.repaint()

    def _capture_fullscreen(self, change, paused):
        if self._closing or self._fullscreen_change is not change or self._fullscreen_cloaked:
            return
        if self._fullscreen_holding and paused:
            # mpv has stopped advancing. Let its last queued presents reach DWM
            # before capturing, so the stop frame never precedes the visible frame.
            QTimer.singleShot(self._two_refreshes_ms(), self,
                              lambda: self._request_fullscreen_snapshot(change))
        else:
            self._request_fullscreen_snapshot(change)

    def _request_fullscreen_snapshot(self, change):
        if self._closing or self._fullscreen_change is not change or self._fullscreen_cloaked:
            return

        def captured(error, data):
            self._fullscreen_captured.emit(change, None if error else data)

        try:
            self.player.command_async("screenshot-raw", "window", callback=captured)
        except Exception:
            self._switch_fullscreen(change, None)
        else:
            QTimer.singleShot(120, self, lambda: self._switch_fullscreen(change, None))

    def _switch_fullscreen(self, change, data):
        if self._closing or self._fullscreen_change is not change:
            return
        if self._fullscreen_cover is not None or self._fullscreen_cloaked:
            return
        previous = self.composition.present_state() if self.composition is not None else None
        if previous is None or self._replacement_token is not None:
            self.finish_fullscreen_transition()
            change()
            return
        image = self._screenshot_image(data)
        if image is not None:
            self._show_fullscreen_cover(image)
            QTimer.singleShot(self._two_refreshes_ms(), self,
                              lambda: self._resize_under_cover(change, previous))
        else:
            self._resize_under_cover(change, previous)

    def _resize_under_cover(self, change, previous):
        if self._fullscreen_change is not change:
            return
        self._fullscreen_cloaked = True
        win_frame.set_transition_animation(self.owner, False)
        theme.cloak(self.owner, True)
        if self._fullscreen_crop_cover is not None:
            theme.cloak(self.layer, True)
        # Let DWM consume the cloak before Qt changes the HWND or starts
        # submitting the new output size to mpv.
        theme.dwm_flush()
        try:
            change()
            self.owner.repaint()
        except Exception:
            self.finish_fullscreen_transition()
            raise
        self._release_fullscreen_hold()
        if self._fullscreen_mirror is not None:
            QTimer.singleShot(self._two_refreshes_ms(), self,
                              lambda: self._reveal_fullscreen(change))
            return
        self._wait_for_fullscreen_present(change, previous, time.monotonic() + 0.18)

    def _wait_for_fullscreen_present(self, change, previous, deadline):
        if self._fullscreen_change is not change:
            return
        current = self.composition.present_state() if self.composition is not None else None
        ready = current and current[0] == self._output_size and (
            current[0] == previous[0] or current[1] != previous[1])
        if ready:
            # DXGI's count advances on submission. Keep the old image visible
            # across two display refreshes so DWM can pick up the new buffer.
            QTimer.singleShot(self._two_refreshes_ms(), self,
                              lambda: self._reveal_fullscreen(change))
        elif time.monotonic() >= deadline:
            self._reveal_fullscreen(change)
        else:
            QTimer.singleShot(8, self, lambda: self._wait_for_fullscreen_present(
                change, previous, deadline))

    def _reveal_fullscreen(self, change):
        if self._fullscreen_change is change:
            if self.owner._frame_hidden:
                self.owner.prepare_window_reveal(redraw=True)
            theme.dwm_flush()
            self.finish_fullscreen_transition()

    def _release_fullscreen_hold(self):
        if self._fullscreen_holding:
            self._fullscreen_holding = False
            if not self._closing:
                self._set_pause(bool(self._state.get("pause")))

    def finish_fullscreen_transition(self):
        if self._fullscreen_change is None:
            return
        self._fullscreen_change = None
        self._release_fullscreen_hold()
        restored_hidden_frame = False
        if self._fullscreen_cloaked:
            self._fullscreen_cloaked = False
            cover = self._fullscreen_cover
            restored_hidden_frame = cover is not None and self.owner._frame_hidden
            if self._fullscreen_mirror is not None:
                win_frame.set_topmost(self.owner.winId(),
                                      self.owner.isFullScreen() or self.owner._pinned())
                if restored_hidden_frame:
                    win_frame.set_topmost(cover.winId(), True)
            elif cover is not None and self.owner.isFullScreen():
                # On entry the new fullscreen window spans the whole cover.
                # Put it directly above the cover for the first visible frame.
                ctypes.windll.user32.SetWindowPos(
                    wintypes.HWND(int(cover.winId())), wintypes.HWND(int(self.owner.winId())),
                    0, 0, 0, 0, 0x0013)  # SWP_NOSIZE | SWP_NOMOVE | SWP_NOACTIVATE
            elif cover is not None:
                # The normal window may have been raised when Qt restored it.
                # Keep the fullscreen cover above it until the handoff.
                win_frame.set_topmost(cover.winId(), True)
            theme.cloak(self.owner, False)
            if self._fullscreen_crop_cover is not None:
                self.layer.repaint()
                self.layer.align_if_visible()
                theme.cloak(self.layer, False)
            if cover is not None:
                theme.dwm_flush()
            if restored_hidden_frame:
                # Give DWM another refresh to compose the restored canvas
                # underneath the still-visible fullscreen cover.
                theme.dwm_flush()
            else:
                win_frame.set_transition_animation(self.owner, True)
        if self._fullscreen_mirror is not None:
            startup_log.mark("T114 live cover removed")
        self._remove_fullscreen_cover()
        if restored_hidden_frame:
            win_frame.set_transition_animation(self.owner, True)

    def _remove_fullscreen_cover(self):
        overlay, self._fullscreen_crop_cover = self._fullscreen_crop_cover, None
        if overlay is not None:
            overlay.hide()
        cover, self._fullscreen_cover = self._fullscreen_cover, None
        if cover is not None:
            cover.hide()
        if self._fullscreen_mirror is not None:
            mirror, self._fullscreen_mirror = self._fullscreen_mirror, None
            try:
                mirror.close()
            except OSError as exc:
                startup_log.mark(f"T114 live cover cleanup: {exc}")
        if cover is not None:
            cover.deleteLater()

    def _show_fullscreen_cover(self, image):
        # Keep the outgoing pixels at their original screen bounds while Qt
        # changes the owner geometry and mpv renders into the new swap chain.
        origin = self.mapTo(self.owner, QPoint())
        frame = self.owner.grab()
        if image is not None:
            painter = QPainter(frame)
            painter.translate(origin)
            painter.setClipRegion(self.exposed)
            painter.drawImage(self.rect(), image)
            if self.crop_overlay_visible():
                self._paint_crop(painter, shade_bounds=QRectF(self.rect()))
            painter.end()

        window_rect = QRect(self.owner.mapToGlobal(QPoint()), self.owner.size())
        if not (self.owner.isFullScreen() or self.owner._frame_hidden):
            caption = win_frame.capture_caption(self.owner, frame.width())
            if caption is not None:
                dpr = frame.devicePixelRatio()
                combined = QPixmap(frame.width(), frame.height() + caption.height())
                combined.setDevicePixelRatio(dpr)
                caption.setDevicePixelRatio(dpr)
                caption_height = caption.height() / dpr
                painter = QPainter(combined)
                painter.drawImage(QPoint(), caption)
                painter.drawPixmap(QPointF(0, caption_height), frame)
                painter.end()
                frame = combined
                window_rect.setTop(window_rect.top() - round(caption_height))

        cover = QLabel(None, Qt.Tool | Qt.FramelessWindowHint | Qt.WindowStaysOnTopHint
                       | Qt.WindowTransparentForInput | Qt.WindowDoesNotAcceptFocus)
        cover.setAttribute(Qt.WA_ShowWithoutActivating)
        if image is not None:
            cover.setAttribute(Qt.WA_TranslucentBackground)
        cover.setMargin(0)
        cover.setPixmap(frame)
        cover.setGeometry(window_rect)
        if self.owner._frame_hidden:
            # QWidget.grab() includes the reserved title and transport slots.
            # The outgoing HWND only exposes the canvas in Hide UI.
            cover.setMask(QRegion(QRect(origin, self.size())))
        win_frame.set_transition_animation(cover, False)
        self._fullscreen_cover = cover
        if image is not None:
            cover.show()
            cover.repaint()
            theme.dwm_flush()

    def _show_rendered_surface(self):
        if self._closing:
            return
        if self._composition_needs_attach:
            self._composition_needs_attach = False
            swapchain = getattr(self.player, "display_swapchain", None)
            if not swapchain:
                self._composition_needs_attach = True
                if not self._missing_swapchain_logged:
                    import logging

                    self._missing_swapchain_logged = True
                    message = "DirectComposition: mpv did not expose a display swap chain"
                    startup_log.mark(message)
                    logging.getLogger(__name__).warning(message)
                return
            self.composition.set_swapchain(swapchain)
        if not self._first_frame_ready:
            self._first_frame_ready = True
            self.sync_surface()

    def prepare_file_replacement(self, open_file):
        """Deliver a snapshot of the outgoing viewport without waiting on mpv in Qt."""
        if self._fullscreen_mirror is not None:
            self.finish_fullscreen_transition()
        pending = self._replacement_capture
        was_playing = pending[2] if pending is not None else self.playing
        request = object()
        self._replacement_capture = (request, open_file, was_playing)
        if self._replacement_image is not None:
            self._finish_capture(request, self._replacement_image)
            return
        if not (self._first_frame_ready and self.has_video and self._scale is not None
                and self.isVisible() and not self.owner.isMinimized()):
            self._finish_capture(request, None)
            return

        def paused(error, _data):  # mpv event thread
            if error:
                self._replacement_captured.emit(request, None)
            else:
                self._replacement_paused.emit(request)

        try:
            self.player.command_async("set", "pause", "yes", callback=paused)
        except Exception:
            self._finish_capture(request, None)
        else:
            # A missing acknowledgement or screenshot must not block the open.
            QTimer.singleShot(120, self, lambda: self._finish_capture(request, None))

    def _capture_paused_frame(self, request):
        # Let the last queued presents reach the visible HWND before copying it.
        QTimer.singleShot(self._two_refreshes_ms(), self, lambda: self._capture_frame(request))

    def _capture_frame(self, request):
        pending = self._replacement_capture
        if self._closing or pending is None or request is not pending[0]:
            return

        def captured(error, data):  # mpv event thread
            self._replacement_captured.emit(request, None if error else data)

        try:
            self.player.command_async("screenshot-raw", "window", callback=captured)
        except Exception:
            self._finish_capture(request, None)

    def _finish_capture(self, request, data):
        pending = self._replacement_capture
        if self._closing or pending is None or request is not pending[0]:
            return
        _, open_file, was_playing = pending
        self._replacement_capture = None
        if open_file(self._screenshot_image(data)) is False and was_playing:
            self._set("pause", False)

    @staticmethod
    def _screenshot_image(data):
        image = data if isinstance(data, QImage) else None
        if isinstance(data, dict) and data.get("format") == "bgr0":
            try:
                # bgr0 has an unused high byte. Copy only the color channels so
                # the translucent crop layer composites the snapshot as opaque.
                raw = QImage(data["data"], data["w"], data["h"], data["stride"],
                             QImage.Format_RGB32)
                image = raw.convertToFormat(QImage.Format_RGB888)
            except (KeyError, TypeError, ValueError):
                pass
            if image is not None and image.isNull():
                image = None
        return image

    def begin_replacement(self, image):
        self._reveal_timer.stop()
        self._replacement_token = object()
        self._replacement_image = image
        self.sync_surface()
        if image is not None:
            self.layer.raise_()
            self.layer.repaint()
        else:
            self.repaint()
        theme.dwm_flush()
        return self._replacement_token

    def _finish_replacement(self, token):
        if self._closing or token is not self._replacement_token:
            return
        # The HWND stays mapped under the snapshot throughout the transition.
        # Wait for the incoming frame to reach DWM, then remove the cover once.
        self._reveal_timer.start(self._two_refreshes_ms())

    def _two_refreshes_ms(self):
        refresh_rate = self.screen().refreshRate() or 60.0
        return round(2000 / refresh_rate)

    def _release_replacement_image(self):
        self._replacement_token = None
        had_image = self._replacement_image is not None
        self._replacement_image = None
        if had_image:
            # A hidden layered HWND keeps its submitted bitmap. Paint out
            # the snapshot before hiding so a later show cannot replay it.
            if self.layer.isVisible():
                self.layer.repaint()
            else:
                # A minimized window cannot repaint until it is shown again.
                self.layer.destroy()
        self.sync_surface()
        self.update()

    def _paint_replacement(self, painter):
        painter.fillRect(self.rect(), QColor(theme.VIDEO_BG))
        size = self._replacement_image.size().scaled(self.size(), Qt.KeepAspectRatio)
        target = QRect(QPoint(), size)
        target.moveCenter(self.rect().center())
        painter.drawImage(target, self._replacement_image)

    def _physical_size(self):
        dpr = self.devicePixelRatioF()
        width = max(1, round(self.width() * dpr))
        height = max(1, round(self.height() * dpr))
        return f"{width}x{height}"

    def close_composition(self):
        if self.composition is not None:
            try:
                self.composition.close()
            except OSError as exc:
                startup_log.mark(f"DirectComposition teardown: {exc}")
            finally:
                self.composition = None
                self._composition_needs_attach = False

    def watch_control(self, control):
        self.controls.append(control)
        control.installEventFilter(self)

    def eventFilter(self, obj, event):
        if (obj is self.owner and event.type() == QEvent.WindowStateChange
                and self.owner.isMinimized()):
            self.finish_fullscreen_transition()
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide,
                            QEvent.WindowStateChange, QEvent.DevicePixelRatioChange):
            self.sync_surface()
        return super().eventFilter(obj, event)

    def sync_surface(self):
        if getattr(self, "_changing_canvas", False):
            return
        if self._closing or not self.isVisible() or self.owner.isMinimized():
            self.layer.hide()
            return
        region = QRegion(self.rect())
        origin = self.mapToGlobal(QPoint())
        for control in self.controls:
            if control.isVisible():
                corner = control.mapToGlobal(QPoint()) - origin
                region -= QRegion(QRect(corner, control.size()))
        # Keep the native child mapped at its real size during preroll.
        # During a captured replacement the overlay covers it without moving it.
        # If capture failed, clip it past the edge of its actual native parent.
        frozen = self._replacement_image is not None
        preroll = not self._first_frame_ready or (
            self._replacement_token is not None and not frozen)
        geometry = self.rect()
        if preroll:
            left_margin = max(0, self.mapTo(self.owner, QPoint()).x())
            geometry.moveLeft(-geometry.width() - left_margin)
        if self.composition is not None and hasattr(self, "player"):
            size = self._physical_size()
            if (self._live_reference is not None and self._fullscreen_mirror is None
                    and (self._scale is not None or self.frame_size != self._live_frame_size
                         or size == self._output_size)):
                self._live_reference = None
                self.composition.set_transform(1, 0, 0)
            if self._live_reference is not None:
                destination = self._physical_video_rect()
                if not destination.isEmpty():
                    self._map_live_video(self.composition, self._live_reference, destination)
            elif size != self._output_size:
                self._output_size = size
                self._command("set", "d3d11-composition-size", size)
        self.host.setGeometry(geometry)
        self.exposed = region
        # The same exposed rectangle can mean either a full surface or a
        # clipped one when the video grows underneath the overlay controls.
        mask = QRegion() if region == QRegion(self.rect()) else region
        if mask != self.host.mask():
            if mask.isEmpty():
                self.host.clearMask()
            else:
                self.host.setMask(mask)
        video = not preroll and getattr(self, "has_video", False) and not region.isEmpty()
        self.host.setVisible(preroll or video)
        if video and (frozen or self.crop_overlay_visible()):
            moved = self.layer.align_to(self.host)
            self.layer.show()
            if moved and not frozen:
                # Replace the retained layered-window bitmap before this geometry change returns.
                self.layer.repaint()
                self.layer.align_to(self.host)
            else:
                self.layer.update()
        else:
            self.layer.hide()

    def moveEvent(self, event):
        super().moveEvent(event)
        self.sync_surface()

    def hideEvent(self, event):
        self.layer.hide()
        super().hideEvent(event)

    def paintEvent(self, event):
        self.sync_surface()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(theme.VIDEO_BG))
        if not self.has_video:
            painter.setPen(QColor(theme.DIM))
            painter.drawText(self.rect(), Qt.AlignCenter, self.empty_text)
        painter.end()
        if not self._ready:
            self._ready = True
            self.surface_ready.emit()

    def update(self, *args):
        super().update(*args)
        # A native child can cover the entire Qt backing store. Crop changes
        # must still reach its independent translucent window while paused.
        if hasattr(self, "layer"):
            self.sync_surface()
