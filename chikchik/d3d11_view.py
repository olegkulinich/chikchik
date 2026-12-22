"""Windows presentation. mpv owns the video pixels, Qt owns the crop and input."""
import ctypes
import os
import time
from ctypes import wintypes

from PySide6.QtCore import QEvent, QPoint, QPointF, QRect, QRectF, Qt, QTimer, Signal, QVariantAnimation
from PySide6.QtGui import QColor, QImage, QPainter, QPalette, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QLabel, QWidget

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
        self._align_after_flush.timeout.connect(self._after_flush)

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

    def _after_flush(self):
        if self.isVisible():
            self.align_if_visible()
            self.view._finish_pill_handoffs(*self._painted_handoffs)

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setClipRegion(self.view.exposed)
        if self.view._replacement_image is not None:
            self.view._paint_replacement(painter)
        elif self.view.crop_overlay_visible():
            # The swap chain and this layered window can resize on different frames.
            # Shading the whole viewport covers either video extent, including rounded edges.
            self.view._paint_crop(painter, shade_bounds=QRectF(self.rect()))
        self.view._paint_pills(painter)
        painter.end()
        self._painted_handoffs = (self.view._pill_entering.copy(), self.view._pill_returning.copy())
        # Qt's layered-window flush can round the screen origin again at fractional DPI.
        if not self._align_after_flush.isActive():
            self._align_after_flush.start(0)


class D3D11Surface(QWidget):
    CROP_DRAG_PANEL_OPACITY = 0.66
    CROP_DRAG_PANEL_FADE_MS = 100

    surface_ready = Signal()
    first_frame_ready = Signal()
    _replacement_ready = Signal(object)
    _replacement_paused = Signal(object)
    _replacement_captured = Signal(object, object)
    _fullscreen_paused = Signal(object, bool)
    _fullscreen_captured = Signal(object, object)
    _fullscreen_refresh_captured = Signal(object, object)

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
        self.owner = self.window()
        self.output_options = dict(vo="gpu-next", gpu_context="d3d11")
        self._output_size = self._initial_output_size()
        if self.composition is not None:
            # A composition visual keeps the old buffer at its native size
            # while mpv draws a new one. A window swap chain can stretch it.
            self.output_options.update(d3d11_output_mode="composition",
                                       d3d11_composition_size=self._output_size)
        else:
            self.output_options["wid"] = str(hwnd)
        self.layer = CropLayer(self)
        self.exposed = QRegion()
        self._pills = []
        self._pill_fades = {}
        self._pill_entering = set()
        self._pill_returning = set()
        self._pill_render_ready = False
        self._pill_warmup = QTimer(self, singleShot=True, interval=120)
        self._pill_warmup.timeout.connect(self._warm_pill_render)
        self.controls = []
        self._resize_sync = QTimer(self, singleShot=True)
        self._resize_sync.timeout.connect(self.sync_surface)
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
        self._fullscreen_refresh = None
        self.live_fullscreen_enabled = os.environ.get("QTC_LIVE_FULLSCREEN", "1") == "1"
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
        self._fullscreen_refresh_captured.connect(self._apply_fullscreen_refresh, Qt.QueuedConnection)
        self._composition_needs_attach = self.composition is not None
        self._missing_swapchain_logged = False
        self._seek_done.connect(self._show_rendered_surface, Qt.QueuedConnection)

    def transition_fullscreen(self, change) -> bool:
        if self._fullscreen_change is not None:
            return True
        self._fullscreen_refresh = None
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
            if self.crop_overlay_visible() or self._pills:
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
        if self.crop_overlay_visible():
            self._paint_crop(painter, shade_bounds=QRectF(self.rect()))
        self._paint_pills(painter)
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

    def _resize_under_cover(self, change, previous, *, refresh_reference=None):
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
        self._wait_for_fullscreen_present(change, previous, time.monotonic() + 0.18,
                                          refresh_reference=refresh_reference)

    def _wait_for_fullscreen_present(self, change, previous, deadline, *, refresh_reference=None):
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
            if refresh_reference is not None and (current is None or current[0] != self._output_size):
                # If mpv has not resized yet, reveal the original fitted buffer.
                self._output_size = previous[0]
                self._live_reference = refresh_reference
                self._command("set", "d3d11-composition-size", self._output_size)
                self.sync_surface()
                startup_log.mark("T114 fullscreen refresh timed out")
            self._reveal_fullscreen(change)
        else:
            QTimer.singleShot(8, self, lambda: self._wait_for_fullscreen_present(
                change, previous, deadline, refresh_reference=refresh_reference))

    def _reveal_fullscreen(self, change):
        if self._fullscreen_change is change:
            if self.owner._frame_hidden:
                self.owner.prepare_window_reveal(redraw=True)
            theme.dwm_flush()
            refresh = (self._fullscreen_mirror is not None and self.owner.isFullScreen()
                       and self._output_size != self._physical_size()
                       and os.environ.get("QTC_FULLSCREEN_REFRESH", "1") == "1")
            self.finish_fullscreen_transition()
            if refresh:
                ticket = self._fullscreen_refresh = object()
                # Give DWM a full refresh with the live mirror removed.
                QTimer.singleShot(self._two_refreshes_ms(), self,
                                  lambda: self._capture_fullscreen_refresh(ticket))

    def _can_refresh_fullscreen(self, ticket):
        return (ticket is self._fullscreen_refresh and not self._closing
                and self._fullscreen_change is None and self.owner.isFullScreen()
                and self.composition is not None and self._live_reference is not None
                and self._scale is None and self.frame_size == self._live_frame_size
                and self._replacement_token is None
                and self._output_size != self._physical_size())

    def _capture_fullscreen_refresh(self, ticket):
        if not self._can_refresh_fullscreen(ticket):
            self._cancel_refresh_capture(ticket)
            return

        def captured(error, data):
            self._fullscreen_refresh_captured.emit(ticket, None if error else data)

        try:
            self.player.command_async("screenshot-raw", "window", callback=captured)
        except Exception as exc:
            self._fullscreen_refresh = None
            startup_log.mark(f"T114 fullscreen refresh capture: {exc}")
        else:
            QTimer.singleShot(240, self, lambda: self._cancel_refresh_capture(ticket))

    def _cancel_refresh_capture(self, ticket):
        if ticket is self._fullscreen_refresh and self._fullscreen_change is None:
            self._fullscreen_refresh = None

    def _apply_fullscreen_refresh(self, ticket, data):
        if not self._can_refresh_fullscreen(ticket):
            self._cancel_refresh_capture(ticket)
            return
        image = self._screenshot_image(data)
        previous = self.composition.present_state()
        if (image is None or previous is None
                or f"{image.width()}x{image.height()}" != previous[0]
                or previous[0] != self._output_size):
            self._fullscreen_refresh = None
            return
        reference = self._live_reference

        def refresh():
            self._live_reference = None
            self.composition.set_transform(1, 0, 0)
            self.sync_surface()
            startup_log.mark(f"T114 fullscreen refresh requested {self._output_size}")

        self._fullscreen_change = refresh
        self._show_fullscreen_cover(image, video_source=reference)
        QTimer.singleShot(self._two_refreshes_ms(), self,
                          lambda: self._resize_under_cover(
                              refresh, previous, refresh_reference=reference))

    def _release_fullscreen_hold(self):
        if self._fullscreen_holding:
            self._fullscreen_holding = False
            if not self._closing:
                self._set_pause(bool(self._state.get("pause")))

    def finish_fullscreen_transition(self):
        self._fullscreen_refresh = None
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

    def _show_fullscreen_cover(self, image, *, video_source=None):
        # Keep the outgoing pixels at their original screen bounds while Qt
        # changes the owner geometry and mpv renders into the new swap chain.
        origin = self.mapTo(self.owner, QPoint())
        frame = self.owner.grab()
        if image is not None:
            painter = QPainter(frame)
            painter.translate(origin)
            painter.setClipRegion(self.exposed)
            if video_source is None:
                painter.drawImage(self.rect(), image)
            else:
                painter.fillRect(self.rect(), QColor(theme.VIDEO_BG))
                painter.setRenderHint(QPainter.SmoothPixmapTransform, True)
                painter.drawImage(self.video_rect(), image, video_source)
            if self.crop_overlay_visible():
                self._paint_crop(painter, shade_bounds=QRectF(self.rect()))
            self._paint_pills(painter)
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
            self.update()
            self.first_frame_ready.emit()

    def prepare_file_replacement(self, open_file):
        """Deliver a snapshot of the outgoing viewport without waiting on mpv in Qt."""
        if self._fullscreen_mirror is not None or self._fullscreen_refresh is not None:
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

    def _initial_output_size(self) -> str:
        """Seed mpv's initial composition size from saved geometry instead of Qt's 100x30 default."""
        if os.environ.get("QTC_D3D11_INIT_SIZE", "").strip() == "0":
            return self._physical_size()
        owner = self.owner
        config = getattr(owner, "config", None)
        if config is None:
            return self._physical_size()
        probe = QWidget()
        probe.resize(1100, 720)
        saved = config.geometry()
        restored = saved is not None and probe.restoreGeometry(saved)
        if restored and (probe.windowState() & Qt.WindowFullScreen):
            probe.setWindowState(probe.windowState() & ~Qt.WindowFullScreen)
        screen = (QApplication.screenAt(probe.geometry().center())
                  or probe.screen() or QApplication.primaryScreen())
        dpr = screen.devicePixelRatio() if screen is not None else self.devicePixelRatioF()
        if restored and (probe.windowState() & Qt.WindowMaximized) and screen is not None:
            avail = screen.availableGeometry()
            width, height = avail.width(), avail.height()
        else:
            width, height = probe.width(), probe.height()
        # Windows V2 chrome is 32 px title bar + 37 px transport bar in both Normal and Hide UI.
        chrome_h = 69 if getattr(owner, "_v2_layout", True) else 96
        height = max(1, height - chrome_h)
        return f"{max(1, round(width * dpr))}x{max(1, round(height * dpr))}"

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

    def watch_control(self, control, *, pill=False):
        self.controls.append((control, pill))
        control.installEventFilter(self)

    def _warm_pill_render(self):
        if self._pill_render_ready or not self.layer.isVisible() or not self._pills:
            return
        if QApplication.mouseButtons() or self._press is not None:
            self._pill_warmup.start()
            return
        # The first offscreen render of a visible panel can stall Qt. Pay that
        # cost after the panel appears and while no pointer gesture is in progress.
        control, _ = self._pills[0]
        self._render_pill(control, self.layer.devicePixelRatioF())

    def _render_pill(self, control, dpr):
        rect = control.rect()
        panel = QPixmap(rect.size() * dpr)
        panel.setDevicePixelRatio(dpr)
        panel.fill(Qt.transparent)
        painter = QPainter(panel)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        painter.fillPath(theme.pill_path(rect), QColor(theme.PILL_BORDER))
        painter.fillPath(theme.pill_path(rect, 1), QColor(theme.PILL_FILL))
        painter.setClipRegion(theme.pill_interior(rect))
        control.render(painter, QPoint(), QRegion(),
                       QWidget.DrawWindowBackground | QWidget.DrawChildren | QWidget.IgnoreMask)
        painter.end()
        self._pill_render_ready = True
        return panel

    def _paint_pills(self, painter):
        if not self._pills:
            return
        painter.save()
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        border, fill = QColor(theme.PILL_BORDER), QColor(theme.PILL_FILL)
        for control, rect in self._pills:
            fade = self._pill_fades.get(control)
            if fade is not None:
                # Composite the complete panel once, including its current field values.
                # Keep drawing the full panel while transferring it between layers.
                panel = self._render_pill(control, painter.device().devicePixelRatioF())
                painter.setOpacity(fade.currentValue())
                painter.drawPixmap(rect.topLeft(), panel)
                painter.setOpacity(1.0)
            else:
                painter.fillPath(theme.pill_path(rect), border)
                painter.fillPath(theme.pill_path(rect, 1), fill)
        painter.restore()

    def _release_pill(self, control):
        self._pill_entering.discard(control)
        self._pill_returning.discard(control)
        fade = self._pill_fades.pop(control)
        fade.stop()
        fade.deleteLater()
        control.set_composited(False)

    def _sync_pill_fades(self, drag, *, layer_visible=True, resizing=False):
        """Use the crop layer for fades and for complete pills during native resize."""
        visible = {control for control, _ in self._pills} if layer_visible else set()
        overlapping = set()
        if layer_visible and not resizing and drag is not None:
            pointer, bounds = drag
            for control, rect in self._pills:
                path = theme.pill_path(rect)
                if path.contains(pointer) or path.intersects(bounds):
                    overlapping.add(control)
        composited = visible if resizing else overlapping
        for control in composited - self._pill_fades.keys():
            fade = QVariantAnimation(self)
            fade.setDuration(self.CROP_DRAG_PANEL_FADE_MS)
            fade.setStartValue(1.0)
            fade.setEndValue(1.0)
            fade.valueChanged.connect(lambda _: self.layer.update())
            fade.finished.connect(self.sync_surface)
            self._pill_fades[control] = fade
            self._pill_entering.add(control)
        for control, fade in tuple(self._pill_fades.items()):
            target = self.CROP_DRAG_PANEL_OPACITY if control in overlapping else 1.0
            current = fade.currentValue()
            if control not in visible:
                self._release_pill(control)
            elif control not in composited and current == 1.0:
                if control in self._pill_entering:
                    self._release_pill(control)
                else:
                    if fade.endValue() != 1.0:
                        fade.stop()
                        fade.setEndValue(1.0)
                    self._pill_returning.add(control)
            else:
                if control in self._pill_returning:
                    self._pill_returning.remove(control)
                    self._pill_entering.add(control)
                if fade.endValue() != target:
                    fade.stop()
                    fade.setCurrentTime(0)
                    fade.setStartValue(current)
                    fade.setEndValue(target)
                    if control not in self._pill_entering:
                        fade.start()

    def _finish_pill_handoffs(self, painted_entries, painted_returns):
        entering = self._pill_entering & painted_entries
        returning = self._pill_returning & painted_returns
        if not (entering or returning):
            return
        # The layered window has submitted an opaque copy. Paint the restored
        # widgets into the owner before removing that copy from the layer.
        for control in returning:
            control.repaint()
            if control in self._pill_returning:
                self._release_pill(control)
        for control in entering:
            if control in self._pill_entering:
                self._pill_entering.remove(control)
                control.set_composited(True)
                fade = self._pill_fades[control]
                if fade.startValue() != fade.endValue():
                    fade.start()
        self.sync_surface()

    def eventFilter(self, obj, event):
        if (obj is self.owner and event.type() == QEvent.WindowStateChange
                and self.owner.isMinimized()):
            self.finish_fullscreen_transition()
        if event.type() in (QEvent.Move, QEvent.Resize, QEvent.Show, QEvent.Hide,
                            QEvent.WindowStateChange, QEvent.DevicePixelRatioChange):
            self._sync_geometry()
        return super().eventFilter(obj, event)

    def _sync_geometry(self):
        if self.owner._native_resizing:
            # A native resize step can move the canvas, title and multiple pills.
            # Read their settled geometry once before updating the native masks.
            if not self._resize_sync.isActive():
                self._resize_sync.start(0)
        else:
            self.sync_surface()

    def sync_surface(self):
        self._resize_sync.stop()
        if getattr(self, "_changing_canvas", False):
            return
        if self._closing or not self.isVisible() or self.owner.isMinimized():
            self._sync_pill_fades(None, layer_visible=False)
            self.layer.hide()
            return
        region = QRegion(self.rect())
        origin = self.mapToGlobal(QPoint())
        self._pills = []
        for control, pill in self.controls:
            if control.isVisible():
                corner = control.mapToGlobal(QPoint()) - origin
                rect = QRect(corner, control.size())
                if not rect.intersects(self.rect()):
                    continue
                if pill:
                    self._pills.append((control, rect))
                else:
                    region -= QRegion(rect)
        # Keep the native child mapped at its real size during preroll.
        # During a captured replacement the overlay covers it without moving it.
        # If capture failed, clip it past the edge of its actual native parent.
        frozen = self._replacement_image is not None
        preroll = not (self._ready and self._first_frame_ready) or (
            self._replacement_token is not None and not frozen)
        layer_visible = not preroll and getattr(self, "has_video", False)
        self._sync_pill_fades(
            self.crop_drag_geometry() if layer_visible and not frozen else None,
            layer_visible=layer_visible, resizing=self.owner._native_resizing and not frozen)
        host_region = QRegion(region)
        for control, rect in self._pills:
            interior = theme.pill_interior(rect)
            if control not in self._pill_fades:
                region -= interior
            if (control not in self._pill_fades or control in self._pill_entering
                    or control in self._pill_returning):
                # Once a pill has moved into the layer, the video under it
                # can resize without moving a separate hole for its interior.
                host_region -= interior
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
        mask = QRegion() if host_region == QRegion(self.rect()) else host_region
        if mask != self.host.mask():
            if mask.isEmpty():
                self.host.clearMask()
            else:
                self.host.setMask(mask)
        video = layer_visible and not host_region.isEmpty()
        self.host.setVisible(preroll or video)
        for control in self._pill_returning:
            control.set_composited(False)
        if video and (frozen or self.crop_overlay_visible() or self._pills):
            moved = self.layer.align_to(self.host)
            self.layer.show()
            if moved and not (frozen or self.owner._native_resizing):
                # Refresh immediately for one-off moves. During a live resize,
                # submit the settled layer through the normal Qt paint pass.
                self.layer.repaint()
                self.layer.align_to(self.host)
            else:
                self.layer.update()
            if self._pills and not self._pill_render_ready and not self._pill_warmup.isActive():
                self._pill_warmup.start()
        else:
            self.layer.hide()

    def moveEvent(self, event):
        super().moveEvent(event)
        self._sync_geometry()

    def hideEvent(self, event):
        self._sync_pill_fades(None, layer_visible=False)
        self.layer.hide()
        super().hideEvent(event)

    def paintEvent(self, event):
        self._sync_geometry()
        painter = QPainter(self)
        painter.fillRect(self.rect(), QColor(
            theme.VIDEO_BG if (self.has_video and self._first_frame_ready) else self.empty_background))
        if not self.has_video:
            painter.setPen(QColor(theme.DIM))
            painter.drawText(self.rect(), Qt.AlignCenter, self.empty_text)
        painter.end()
        if not self._ready:
            self._ready = True
            if self._first_frame_ready:
                self.sync_surface()
            self.surface_ready.emit()

    def update(self, *args):
        super().update(*args)
        # A native child can cover the entire Qt backing store. Crop changes
        # must still reach its independent translucent window while paused.
        if hasattr(self, "layer"):
            self._sync_geometry()
