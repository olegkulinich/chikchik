"""Opt-in macOS E6.1 review entry point. Run via run.zsh."""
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

raise SystemExit(app.main())
