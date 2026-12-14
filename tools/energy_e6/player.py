"""Opt-in macOS E7 review entry point. Run via run.zsh."""
import ctypes as ct
import os
from pathlib import Path
import time

from PySide6.QtCore import QSettings, QTimer
from chikchik import app, config, main_window

settings = QSettings(str(Path(os.environ["E6_WORK"]) / "review.ini"), QSettings.IniFormat)
settings.setValue("export/update_auto", "0")
settings.setValue("export/muted", "1")
config.QSettings = lambda *_: settings



import ctypes.util
work = Path(os.environ["E6_WORK"])
find_library = ctypes.util.find_library
try:
    ctypes.util.find_library = lambda name: str(work / "libmpv.2.dylib") if name == "mpv" else find_library(name)
    import mpv
finally:
    ctypes.util.find_library = find_library

class E53View(main_window.VideoView):
    native_video=None
    held=None
    rate=1.
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        lib=self._layer_lib
        ptr=ct.c_void_p
        for n,sig in dict(open=(ptr,ptr,ct.c_char_p,ptr,ct.c_double,ct.c_int,ct.c_int),close=(None,ptr),
                          preview=(None,ptr,ct.c_double,ct.c_bool),
                          loop=(None,ptr,ct.c_double,ct.c_double),
                          set=(None,ptr,ct.c_double,ct.c_double,ct.c_bool),
                          info=(ct.c_double,ptr,ct.c_int)).items():
            f=getattr(lib,'e53_'+n)
            f.restype,f.argtypes=sig[0],sig[1:]
        self.drag_preview=False
        self.refine=QTimer(self,interval=115,singleShot=True)
        self.refine.timeout.connect(self.refine_preview)
        self.watch=QTimer(self,interval=150)
        self.watch.timeout.connect(self.sync_audio)
    def stop_native(self):
        self.drag_preview=False
        self.refine.stop()
        self.watch.stop()
        if self.native_video:
            p,self.native_video=self.native_video,None
            self._layer_lib.e53_close(p)
            self.held=None
            self._geometry_key=None
    def info5(self,i):
        return self._layer_lib.e53_info(self.native_video,i) if self.native_video else -2
    def tell(self,t,speed,hard=True):
        if self.native_video:
            self._layer_lib.e53_set(self.native_video,max(0.,t),speed,hard)
    def sync_audio(self):
        if not self.native_video:return
        if self.info5(0)<0:
            self.restore()
            return
        if self.drag_preview:return
        if self.playing and not self.seek_busy():
            t=super().time_pos
            if t is not None:
                self.held=None
                self.tell(t,self.rate,False)
        elif not self.playing and self.held is None:
            self.hold(super().time_pos or 0.)
    def restore(self,aid_override=False,sid_override=None):
        t=self.time_pos or 0.
        args,kw=self.saved
        kw['autoplay']=self.playing
        path,size,aid,sid=args
        if aid_override:aid=None
        if sid_override:sid=sid_override
        if t>0:
            kw['decoder']=','.join(filter(None,[kw.get('decoder'),f'start={max(0,t-self.fd/4):.7f}']))
        self.stop_native()
        super().load(path,size,aid,sid,**kw)
        self.sync_layer_geometry()
    def preload(self,url,*args,**kw):
        if not callable(url) and Path(str(url)).suffix.lower() in (".mkv",".mov",".mp4",".m4v"):return
        return super().preload(url,*args,**kw)
    def load(self,path,frame_size,aid,sid=None,**kw):
        self.stop_native()
        self.loop_range=None
        self.rate=1.
        fd=kw.get('frame_duration') or 0.
        if (not getattr(self,"control_run",False) and aid and not sid and not kw.get('sequence_fps')
                and 1/61 < fd < 1/14 and Path(str(path)).suffix.lower() in (".mkv",".mov",".mp4",".m4v")):
            self.fd=fd
            self.saved=((path,frame_size,aid,sid),kw.copy())
            self.cancel_preload()
            self.native_video=self._layer_lib.e53_open(self._native,os.fsencode(path),self.player.handle,fd,*frame_size)
            self._geometry_key=None
            kw['decoder']='vid=no'
            self.held=0.
            self.watch.start()
        super().load(path,frame_size,aid,sid,**kw)
        self.sync_layer_geometry()
    def set_loop(self,enabled,start=None,end=None):
        duration=getattr(self,'clip_length',0.)
        if self.native_video:
            a,b=(start or 0.),(end or duration)
            self.loop_range=(a,b) if enabled and b>a else None
            self._layer_lib.e53_loop(self.native_video,*(self.loop_range or (0.,0.)))
        super().set_loop(enabled,start,end)
    def set_audio(self,aid):
        if not aid and self.native_video:return self.restore(aid_override=True)
        super().set_audio(aid)
    def set_subtitle(self,sid):
        if sid and self.native_video:return self.restore(sid_override=sid)
        super().set_subtitle(sid)
    def display_size(self):
        if self.native_video:return self.frame_size
        return super().display_size()
    def _layer_geometry(self):
        if not self.native_video:return super()._layer_geometry()
        r=self.video_rect()
        return (*r.getRect(),self.has_video and not r.isEmpty())
    def hold(self,t):
        self.held=max(0,round(t/self.fd))*self.fd
        self.tell(self.held,0)
    @property
    def time_pos(self):
        if self.native_video and self.held is not None and not self.playing:return self.held
        if self.native_video and self.loop_range and self.playing and not self.seek_busy():
            a,b=self.loop_range
            now=self.info5(4)
            # mpv can advertise the next iteration while the audio device still
            # plays the preceding one. Keep the playhead on the presentation clock.
            if a<=now<b:return now
        return super().time_pos
    def _set_pause(self,paused):
        if self.native_video:
            if paused:
                was_playing=self.playing
                pos=self.info5(4) if was_playing else self.time_pos
                if was_playing and self.loop_range:
                    a,b=self.loop_range
                    if a<=pos<b:
                        # Rounding late in the last frame would land on Out.
                        shown=self.info5(10)
                        pos=shown*self.fd if a-.001<=shown*self.fd<b-.001 else int(pos/self.fd)*self.fd
                self.hold(pos or 0.)
                if was_playing:
                    super()._set_pause(True)
                    self._queue_seek((self.held,True))
                    return
            else:
                # mpv is audio-only here. Both ao-reloads can advance its
                # clock while the picture stays held. Re-anchor after the
                # final reload, before unpausing, in mpv command order.
                if self._silence_off and self.held is not None:
                    self._wake_audio()
                    self._command("seek", f"{self.held:.9f}", "absolute+exact")
                self.tell(self.time_pos or 0.,self.rate)
                self.held=None
        super()._set_pause(paused)
    def set_scrub_mode(self,enabled):
        if not self.native_video:return super().set_scrub_mode(enabled)
        self.drag_preview=enabled
        self.refine.stop()
    def refine_preview(self):
        if self.native_video and self.drag_preview and self.held is not None:
            self.tell(self.held,0.)
    def seek(self,position,exact=True):
        if not self.native_video:return super().seek(position,exact)
        t=max(0,round(position/self.fd))*self.fd
        if self.drag_preview:
            self.held=t
            self._layer_lib.e53_preview(self.native_video,t,exact)
            if exact:self.refine.start()
            else:self.refine.stop()
            return
        if not self.playing:self.hold(t)
        else:self.tell(t,self.rate)
        self._queue_seek((t,True))
    def seek_relative(self,delta):
        if self.native_video:return self.seek((self.time_pos or 0.)+delta)
        super().seek_relative(delta)
    def frame_step(self,backward):
        if not self.native_video:return super().frame_step(backward)
        if self.playing:self.pause()
        self.seek((self.time_pos or 0.)+(-1 if backward else 1)*self.fd)
    def set_speed(self,speed):
        self.rate=speed
        super().set_speed(speed)
    def unload(self):
        self.stop_native()
        super().unload()
    def shutdown(self):
        self.stop_native()
        super().shutdown()

main_window.VideoView=E53View
class LoopWindow(main_window.MainWindow):
    def _pin_picture(self):
        v=self.video
        index=v.info5(22)
        if index<0:return None
        v.held=index*v.fd
        self.timeline.show_position(v.held)
        self.time_field.setText(self._fmt(v.held))
        self._nudge_target,self._nudge_stamp=v.held,time.monotonic()
        return v.held
    def _scrub_rest(self):
        if self.video.native_video and self._kf_drag and self._scrub_active:
            self._pin_picture()
            return
        super()._scrub_rest()
    def _timeline_seek(self,t,final):
        v=self.video
        if final and v.native_video and self._kf_drag:
            picture=self._pin_picture()
            if picture is not None:
                # Only reposition mpv audio. Preserve the T18 follow-picture
                # branch and T115 playback resume in the shared handler.
                v._queue_seek((picture,True))
                t=picture
            else:self._kf_drag=False
        super()._timeline_seek(t,final)
    def _update_loop(self):
        if self.info is not None:self.video.clip_length=self.info.duration
        super()._update_loop()
main_window.MainWindow=LoopWindow
def set_position(self, position):
    if self._drag is not None or position == self.position:
        return
    old, self.position = self.position, position
    if self.duration <= 0 or round(self._x(old)) != round(self._x(position)):
        self.update()
        return
    scale = self._track_span() / self.duration
    left = self._track_left()
    if round(left + old * scale) != round(left + position * scale):
        self.update()
from PySide6.QtGui import QCursor
from PySide6.QtWidgets import QApplication, QWidget

class HoverWindow(main_window.MainWindow):
    _poll_hover = False
    _last_hover = None
    _refresh_after = 0.
    def _poll_inner(self):
        self._poll_hover = True
        try:
            super()._poll_inner()
        finally:
            self._poll_hover = False

    def _sync_mac_button_hover(self):
        if self._poll_hover:
            pos = QCursor.pos()
            key = (pos, self._controls_window_active(), QApplication.activePopupWidget(),
                   self._central.childAt(self._central.mapFromGlobal(pos)), self._ui_mode,
                   self._fullscreen, self.isMinimized())
            now = time.monotonic()
            if (key == self._last_hover and now < self._refresh_after
                    and QWidget.mouseGrabber() is None and not QApplication.mouseButtons()
                    and self._window_drag_button is None and self._mac_fs_pending is None):
                return
            self._last_hover = key
            self._refresh_after = now + .15
        else:
            self._last_hover = None
        super()._sync_mac_button_hover()
from PySide6.QtCore import QEvent

class Window63(HoverWindow):
    _suspended_poll = False

    def __init__(self,*a,**kw):
        super().__init__(*a,**kw)
        field=self.time_field
        original=field.setText
        def changed_text(text):
            if field._value!=text or field.edit.text()!=text:
                original(text)
        field.setText=changed_text

    def changeEvent(self,event):
        super().changeEvent(event)
        if event.type()!=QEvent.Type.WindowStateChange or not getattr(self,'_ui_ready',False):
            return
        if not self.isMinimized() and self._suspended_poll:
            self._suspended_poll=False
            self.poll.start()
            self._last_hover=None
            QTimer.singleShot(0,self,self._poll_inner)

    def _poll_inner(self):
        super()._poll_inner()
        # Finish any in-flight pointer/release or fullscreen handling first.
        if (self.isMinimized() and self.poll.isActive() and self._mac_fs_pending is None
            and self._window_drag_button is None and not self._fullscreen
            and self._fullscreen_scrub_field is None and self.video._press is None
            and self.video._pan is None and not self._video_scrub
            and not self.timeline.is_dragging() and not self.time_field.is_busy()
            and not QApplication.mouseButtons() and QWidget.mouseGrabber() is None):
            self._suspended_poll=True
            self.poll.stop()
main_window.MainWindow=Window63
main_window.Timeline.set_position=set_position

gain=ct.CDLL(str(work/'e7.dylib'))
gain.e7_close_gain.argtypes=[ct.c_int]
gain.e7_close_gain.restype=None

class AudioView(E53View):
    waking=None
    skip_unpause=False
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        self.swap_timer=QTimer(self,singleShot=True,interval=18)
        self.swap_timer.timeout.connect(self.finish_swap)
        self.wake_timer=QTimer(self,interval=3)
        self.wake_timer.timeout.connect(self.check_wake)

    def fade_for_replacement(self,load,*,outgoing_audio):
        self.swap_timer.stop()
        self.next_load=load
        if outgoing_audio and self._volume and not self._muted and self.playing:
            gain.e7_close_gain(1)
            self.swap_timer.start()
        else:self.finish_swap()

    def finish_swap(self):
        load,self.next_load=self.next_load,None
        try:load()
        finally:gain.e7_close_gain(0)

    def load(self,*args,**kw):
        # Preserve pause on the outgoing file until the loadfile command.
        self.skip_unpause=bool(self.has_video and not self.playing and kw.get('autoplay'))
        try:super().load(*args,**kw)
        finally:self.skip_unpause=False

    def _set(self,name,value):
        if self.skip_unpause and name=='pause' and not value:
            self.skip_unpause=False
            return
        super()._set(name,value)

    def stop_native(self):
        self.cancel_wake()
        super().stop_native()

    def cancel_wake(self):
        self.waking=None
        self.wake_timer.stop()

    @property
    def time_pos(self):
        if self.waking is not None:return self.waking
        return super().time_pos

    def sync_audio(self):
        if self.waking is None:super().sync_audio()

    def seek_busy(self):
        return self.waking is not None or super().seek_busy()

    def seek(self,*a,**kw):
        self.cancel_wake()
        super().seek(*a,**kw)

    def _set_pause(self,paused):
        if self.waking is not None:
            if not paused:return
            self.cancel_wake()
        if self.native_video and not paused and self._silence_off and self.held is not None:
            self._resume_after=False
            self.waking=self.held
            self._wake_audio()
            self._queue_seek((self.held,True))
            self.started=time.monotonic()
            self.wake_timer.start()
            return
        super()._set_pause(paused)

    def toggle_pause(self):
        if self.waking is not None:self.pause()
        else:super().toggle_pause()

    def check_wake(self):
        t=self.waking
        if t is None:return
        # ao-reload also posts playback-restart. Require the target position
        # as well as a drained seek queue before releasing the picture.
        pos=self._state.get('time-pos')
        if not super().seek_busy() and self._landed==(t,True) and pos is not None and abs(pos-t)<self.fd*.5:
            self.cancel_wake()
            super()._set_pause(False)
        elif time.monotonic()-self.started>1.5:
            self.cancel_wake()
            self._state['pause']=False
            self.restore()

class AudioWindow(main_window.MainWindow):
    def _apply_open_info(self,path,info,*a,**kw):
        self.video.control_run=(info.codec not in ('h264','hevc') or len(info.audio)!=1
            or info.pix_fmt not in ('yuv420p','yuv420p10le'))
        return super()._apply_open_info(path,info,*a,**kw)
main_window.MainWindow=AudioWindow
main_window.VideoView=AudioView

raise SystemExit(app.main())
