"""Mac SDR playback. mpv owns audio, transport and the fallback video path."""
from __future__ import annotations

import ctypes as ct
import os
import time
from collections import deque
from pathlib import Path

from PySide6.QtCore import Qt, QTimer

from . import startup_log
from .video_view import VideoView


class MacVideoView(VideoView):
    native_video = None
    waking = None
    wake_events = None
    resume_floor = None
    reanchor = False
    held = None
    rate = 1.0
    pending_preview = None
    drag_preview = False

    def __init__(self, *args, **kwargs):
        super().__init__(*args, **kwargs)
        lib = self._layer_lib
        self._native_enabled = (hasattr(lib, "chik_playback_open")
                                and os.getenv("QTC_MAC_NATIVE", "1") == "1"
                                and not os.getenv("QTC_SAFE_GL"))
        if self._native_enabled:
            ptr, dbl, num = ct.c_void_p, ct.c_double, ct.c_int
            for name, signature in {
                "open": (ptr, ptr, ct.c_char_p, ptr, dbl, num, num),
                "close": (None, ptr),
                "preview": (None, ptr, dbl, num),
                "loop": (None, ptr, dbl, dbl),
                "set": (None, ptr, dbl, dbl, ct.c_bool),
                "info": (dbl, ptr, num),
            }.items():
                fn = getattr(lib, "chik_playback_" + name)
                fn.restype, fn.argtypes = signature[0], signature[1:]
        self.refine = QTimer(self, interval=115, singleShot=True)
        self.refine.timeout.connect(self.refine_preview)
        self.watch = QTimer(self, interval=150)
        self.watch.timeout.connect(self.sync_audio)
        self.wake_timer = QTimer(self, interval=3)
        self.wake_timer.timeout.connect(self.check_wake)
        self.preview_timer = QTimer(self, interval=24, singleShot=True, timerType=Qt.TimerType.PreciseTimer)
        self.preview_timer.timeout.connect(self.send_preview)

    def supports_native(self, path, info):
        # The worker verifies the stream count, timestamps, SAR, rotation and
        # decoded frames. Reject known mismatches before touching mpv preload.
        return (self._native_enabled and info is not None and info.sequence is None
                and info.codec in ("hevc", "h264") and 14 < info.fps < 61
                and len(info.audio) == 1 and not info.subtitles
                and info.pix_fmt in ("yuv420p", "yuv420p10le")
                and info.color_transfer in ("", "bt709") and info.color_primaries in ("", "bt709")
                and Path(path).suffix.lower() in (".mkv", ".mov", ".mp4", ".m4v"))

    def load(self, path, frame_size, aid, sid=None, *, media_info=None, **options):
        self.stop_native()
        self.loop_range = None
        self.rate = 1.0
        if aid and not sid and self.supports_native(path, media_info):
            self.fd = media_info.frame_duration
            self.clip_length = media_info.duration
            self.saved = ((path, frame_size, aid, sid), options.copy())
            self.cancel_preload()
            self.native_video = self._layer_lib.chik_playback_open(
                self._native, os.fsencode(path), self.player.handle, self.fd, *frame_size)
            if self.native_video:
                self._geometry_key = None
                options["decoder"] = "vid=no"
                self.held = 0.0
                self.watch.start()
        super().load(path, frame_size, aid, sid, **options)
        self.sync_layer_geometry()

    def stop_native(self):
        self.cancel_wake()
        self.resume_floor = None
        self.reanchor = False
        self.cancel_preview()
        self.drag_preview = False
        self.refine.stop()
        self.watch.stop()
        if self.native_video:
            handle, self.native_video = self.native_video, None
            self._layer_lib.chik_playback_close(handle)
            self.held = None
            self._geometry_key = None

    def unload(self):
        self.stop_native()
        super().unload()

    def shutdown(self):
        self.stop_native()
        super().shutdown()

    def native_info(self, field):
        if self.native_video:
            return self._layer_lib.chik_playback_info(self.native_video, field)
        return -2

    def startup_frame_ready(self):
        if self.native_video:
            return self._view_attached and self.native_info(0) > 0
        return super().startup_frame_ready()

    def _layer_geometry(self):
        if not self.native_video:
            return super()._layer_geometry()
        rect = self.video_rect()
        return (*rect.getRect(), self.has_video and not rect.isEmpty())

    def display_size(self):
        return self.frame_size if self.native_video else super().display_size()

    def _restore_mpv(self, *, disable_audio=False, subtitle=None, resume=False):
        # Read the held clock before invalidating the wake mailbox. Give the
        # retry a new token so a late audio-only restart cannot release it.
        position = self.time_pos or 0.0
        args, options = self.saved
        path, size, aid, sid = args
        options["autoplay"] = resume or self.playing
        if self._audio_swap is not None and self._audio_load is None:
            self._audio_swap = object()
            self._audio_entry = None
            self._audio_timeout.start()
        if position > 0:
            start = f"start={max(0, position - self.fd / 4):.7f}"
            options["decoder"] = ",".join(filter(None, (options.get("decoder"), start)))
        startup_log.mark(f"native fallback: stage {self.native_info(9)} at {position:.3f}")
        self.stop_native()
        super().load(path, size, None if disable_audio else aid, subtitle or sid, **options)
        self.sync_layer_geometry()

    def set_audio(self, aid):
        if self.native_video and not aid:
            return self._restore_mpv(disable_audio=True)
        super().set_audio(aid)

    def set_subtitle(self, sid):
        if self.native_video and sid:
            return self._restore_mpv(subtitle=sid)
        super().set_subtitle(sid)

    def set_loop(self, enabled, start=None, end=None):
        if self.native_video:
            a, b = start or 0.0, end or self.clip_length
            self.loop_range = (a, b) if enabled and b > a else None
            self._layer_lib.chik_playback_loop(self.native_video, *(self.loop_range or (0.0, 0.0)))
        super().set_loop(enabled, start, end)

    def _clock(self, position, speed, hard=True):
        self._layer_lib.chik_playback_set(self.native_video, max(0.0, position), speed, hard)

    def sync_audio(self):
        if not self.native_video or self._audio_gated or self.waking is not None:
            return
        if self.native_info(0) < 0:
            self._restore_mpv()
        elif not self.drag_preview:
            if self.playing and not self.seek_busy():
                pos = super().time_pos
                if pos is not None:
                    self.held = None
                    self._clock(pos, self.rate, False)
            elif not self.playing and self.held is None:
                if self.at_end and self.rate > 1 and self.pin_picture() is not None:
                    return
                self._hold(super().time_pos or 0.0)

    def _finish_audio_swap(self, swap):
        current = swap is not None and swap is self._audio_swap
        # A failed native setup must replace the audio-only entry while PCM
        # is still gated. Only retry a live replacement, never a stale token.
        if (current and self.native_video and self._audio_gated and self._audio_load is None
                and self._audio_entry == (self._playing_entry, swap)
                and self._playing_entry != self._last_audio_end and self.native_info(0) < 0):
            return self._restore_mpv()
        super()._finish_audio_swap(swap)
        if current and self.native_video:
            self.sync_audio()

    def _hold(self, position):
        self.held = max(0, round(position / self.fd)) * self.fd
        self._clock(self.held, 0)

    @property
    def time_pos(self):
        if not self.native_video:
            return super().time_pos
        if self.waking is not None:
            return self.waking
        if self.rate > 1 and self.playing:
            shown = self.native_info(10)
            if shown >= 0:
                return shown * self.fd
        if self.held is not None and not self.playing:
            return self.held
        if self.loop_range and self.playing and not self.seek_busy():
            # mpv can already report the next iteration during the audio tail.
            a, b = self.loop_range
            now = self.native_info(4)
            if a <= now < b:
                return now
        pos = super().time_pos
        if self.resume_floor is not None:
            target, until = self.resume_floor
            if time.monotonic() >= until or not self.playing:
                self.resume_floor = None
            elif pos is not None and 0 < target - pos < .080:
                return target
        return pos

    def _set_pause(self, paused):
        if not self.native_video or (self._audio_gated and self._audio_load is None):
            return super()._set_pause(paused)
        if paused:
            self.resume_floor = None
            self.cancel_wake(paused=True)
            was_playing = self.playing
            if self.at_end and self.rate > 1 and self.pin_picture() is not None:
                return super()._set_pause(True)
            pos = self.native_info(4) if was_playing else self.time_pos
            if was_playing and self.loop_range:
                a, b = self.loop_range
                if a <= pos < b:
                    shown = self.native_info(10) * self.fd
                    pos = shown if a - .001 <= shown < b - .001 else int(pos / self.fd) * self.fd
            self._hold(pos or 0.0)
            super()._set_pause(True)
            if was_playing:
                self._queue_seek((self.held, True))
            return
        if self.waking is not None:
            return
        if (self._silence_off or self.reanchor) and self.held is not None:
            self._resume_after = False
            self.waking = self.held
            self.wake_entry = self._playing_entry
            self.wake_started = time.monotonic()
            self._silence_timer.stop()
            self.wake_phase = "drain"
            self.wake_timer.start()
            self.check_wake()
            return
        self._clock(self.time_pos or 0.0, self.rate)
        self.held = None
        super()._set_pause(False)

    def set_speed(self, speed):
        self.rate = speed
        if self.native_video and speed > 1 and self.playing:
            self._clock(super().time_pos or 0.0, speed, False)
        super().set_speed(speed)

    def seek_relative(self, delta):
        if self.native_video:
            return self.seek((self.time_pos or 0.0) + delta)
        super().seek_relative(delta)

    def frame_step(self, backward):
        if not self.native_video:
            return super().frame_step(backward)
        if self.playing:
            self.pause()
        self.seek_relative(-self.fd if backward else self.fd)

    def seek(self, position, exact=True):
        if not self.native_video:
            return super().seek(position, exact)
        self.resume_floor = None
        self.cancel_wake(paused=True)
        t = max(0, round(position / self.fd)) * self.fd
        if self.drag_preview and not exact:
            self.pending_preview = t
            if not self.preview_timer.isActive():
                self.send_preview()
            return
        self.cancel_preview()
        if self.drag_preview:
            self.held = t
            self._layer_lib.chik_playback_preview(self.native_video, t, 2)
            self.refine.start()
            return
        if self.playing:
            self._clock(t, self.rate)
        else:
            self._hold(t)
        self._queue_seek((t, True))

    def set_scrub_mode(self, enabled):
        if not self.native_video:
            return super().set_scrub_mode(enabled)
        self.cancel_preview()
        self.drag_preview = enabled

    def refine_preview(self):
        if self.native_video and self.drag_preview and self.held is not None:
            self._clock(self.held, 0.0)

    def send_preview(self):
        target, self.pending_preview = self.pending_preview, None
        if target is not None and self.native_video and self.drag_preview:
            self.refine.stop()
            self.held = target
            self._layer_lib.chik_playback_preview(self.native_video, target, 1)
            self.preview_timer.start()

    def cancel_preview(self):
        self.refine.stop()
        self.preview_timer.stop()
        self.pending_preview = None

    def reverse_preview(self, position):
        shown = self.native_info(10)
        if shown >= 0:
            self.held = shown * self.fd
        if not self.native_info(23):
            target = max(0, round(position / self.fd)) * self.fd
            self._layer_lib.chik_playback_preview(self.native_video, target, 4)

    def pin_picture(self, resume=False):
        self.cancel_preview()
        index = self.native_info(24 if resume else 22)
        if index >= 0:
            self.held = index * self.fd
            return self.held

    def end_shuttle(self, forward, play_on, muted):
        if forward:
            super()._set_pause(True)
        else:
            self.drop_pending_seek()
        self.set_speed(1.0)
        self.set_mute(muted)
        # Space can arrive before mpv reports the seek away from EOF.
        if not forward and self.at_end and self.held < self.clip_length - self.fd:
            self._state["eof-reached"] = False
        self._queue_seek((self.held, True))
        if play_on:
            self.resume_after_seek()

    def _on_event(self, event):
        box = self.wake_events
        if box is not None and self._playing_entry == self.wake_entry:
            ids = self._mpv.MpvEventID
            if event.event_id.value in (ids.SEEK, ids.PLAYBACK_RESTART, ids.AUDIO_RECONFIG):
                box.append(event.event_id.value)
        super()._on_event(event)

    def cancel_wake(self, paused=False):
        if self.waking is None:
            return
        self.wake_events = None
        self.waking = None
        self.wake_timer.stop()
        if paused:
            self.reanchor = True
            self._on_pause_changed(True)

    def seek_busy(self):
        return self.waking is not None or super().seek_busy()

    def _queue_seek(self, target):
        self.resume_floor = None
        self.cancel_wake(paused=True)
        super()._queue_seek(target)

    def toggle_pause(self):
        if self.waking is not None and (not self._audio_gated):
            self.pause()
        else:
            super().toggle_pause()

    def wake_command(self, phase, *args):
        # Each command owns its mailbox. Late replies cannot advance a new wake.
        box = self.wake_events = deque()
        self.wake_phase = phase

        def done(error, data):
            box.append('error' if error else 'ok')
        try:
            self.player.command_async(*args, callback=done)
        except Exception:
            box.append('error')

    def wake_seek(self):
        self.wake_command('seek', 'seek', f'{self.waking:.9f}', 'absolute+exact')

    def check_wake(self):
        t = self.waking
        if t is None:
            return
        if self.wake_entry != self._playing_entry:
            self.cancel_wake(paused=True)
            return
        if time.monotonic() - self.wake_started > 1.5:
            self._restore_mpv(resume=True)
            return
        if self.wake_phase == 'drain':
            if super().seek_busy():
                return
            if self._silence_off:
                self._silence_off = False
                self._command('set', 'audio-stream-silence', 'yes')
                self.wake_command('reload', 'ao-reload')
            else:
                self.wake_seek()
            return
        ids = self._mpv.MpvEventID
        while self.wake_events:
            event = self.wake_events.popleft()
            phase = self.wake_phase
            if event == 'error':
                self.wake_phase = 'failed'
                self._restore_mpv(resume=True)
                return
            elif phase == 'reload' and event == 'ok':
                self.wake_seek()
                return
            elif phase == 'seek' and event == 'ok':
                self.wake_phase = 'accepted'
            elif phase in ('accepted', 'landed') and event == ids.SEEK:
                self.wake_phase = 'seeking'
            elif phase == 'seeking' and event == ids.PLAYBACK_RESTART:
                self.wake_phase = 'landed'
            elif phase in ('seeking', 'landed') and event == ids.AUDIO_RECONFIG:
                self.wake_seek()
                return
        pos = self._state.get('time-pos')
        if self.wake_phase == 'landed' and pos is not None and (abs(pos - t) < self.fd * 0.5):
            # The seek can finish before a long GOP has reached the screen.
            shown = self.native_info(10)
            if shown >= 0 and abs(shown - round(t / self.fd)) > 1:
                return
            self._landed = (t, True)
            self.reanchor = False
            self.cancel_wake()
            self._set_pause(False)
            self.resume_floor = (t, time.monotonic() + 0.08)
