"""Opt-in macOS E9 review entry point. Run via run.zsh."""
import ctypes as ct
import os
from pathlib import Path
import time

from PySide6.QtCore import QSettings, QTimer, Qt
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
    ending_shuttle=False
    reverse_tick=False
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        lib=self._layer_lib
        ptr=ct.c_void_p
        for n,sig in dict(open=(ptr,ptr,ct.c_char_p,ptr,ct.c_double,ct.c_int,ct.c_int),close=(None,ptr),
                          preview=(None,ptr,ct.c_double,ct.c_int),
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
        # While a replacement is gated, mpv is temporarily paused even
        # when autoplay was requested. Give the fallback its own entry
        # token so replies from the rejected audio-only load cannot win.
        if getattr(self,'gated',False) and self._audio_load is None:
            kw['autoplay']=self.pending_play
            self._audio_swap=object()
            self._audio_entry=None
            self._audio_timeout.start()
        else:
            kw['autoplay']=self.playing
        path,size,aid,sid=args
        if aid_override:aid=None
        if sid_override:sid=sid_override
        if t>0:
            kw['decoder']=','.join(filter(None,[kw.get('decoder'),f'start={max(0,t-self.fd/4):.7f}']))
        self.begin_picture_swap()
        self.stop_native()
        super().load(path,size,aid,sid,**kw)
        self.sync_layer_geometry()
    def preload(self,url,*args,**kw):
        if not callable(url) and Path(str(url)).suffix.lower() in (".mkv",".mov",".mp4",".m4v"):return
        return super().preload(url,*args,**kw)
    def load(self,path,frame_size,aid,sid=None,**kw):
        self.begin_picture_swap()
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
        size=super().display_size()
        # mpv can report the encoded axes on a quarter-turn MOV/MP4. The
        # probed crop space already accounts for rotation. Preserve SAR sizes.
        if size==self.frame_size[::-1]:return self.frame_size
        return size
    def _layer_geometry(self):
        if not self.native_video:return super()._layer_geometry()
        r=self.video_rect()
        return (*r.getRect(),self.has_video and not r.isEmpty())
    def hold(self,t):
        self.held=max(0,round(t/self.fd))*self.fd
        self.tell(self.held,0)
    @property
    def time_pos(self):
        if self.native_video and self.rate>1 and self.playing:
            shown=self.info5(10)
            if shown>=0:return shown*self.fd
        if self.native_video and self.held is not None and not self.playing:return self.held
        if self.native_video and self.loop_range and self.playing and not self.seek_busy():
            a,b=self.loop_range
            now=self.info5(4)
            # mpv can advertise the next iteration while the audio device still
            # plays the preceding one. Keep the playhead on the presentation clock.
            if a<=now<b:return now
        return super().time_pos
    def _set_pause(self,paused):
        if self.ending_shuttle and paused:
            return super()._set_pause(True)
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
        if self.reverse_tick:
            # Keep the ramp clock advancing while the decoder is occupied.
            # Only submit another target once the last one has finished.
            shown=self.info5(10)
            if shown>=0:self.held=shown*self.fd
            if not self.info5(23):
                self._layer_lib.e53_preview(self.native_video,t,4)
            return
        if self.drag_preview:
            self.held=t
            self._layer_lib.e53_preview(self.native_video,t,2 if exact else 1)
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
        if self.native_video and speed>1 and self.playing:
            self.tell(super().time_pos or 0.,speed,False)
        super().set_speed(speed)
    def unload(self):
        self.stop_native()
        super().unload()
    def shutdown(self):
        self.stop_native()
        super().shutdown()

main_window.VideoView=E53View
class LoopWindow(main_window.MainWindow):
    def _jkl_tick(self):
        # Let the current reverse preview finish even on a long GOP.
        v=self.video
        if not v.native_video:return super()._jkl_tick()
        v.reverse_tick=True
        try:super()._jkl_tick()
        finally:v.reverse_tick=False

    def _jkl_end(self,resume=True):
        v=self.video
        state=self._jkl
        if state is None or not v.native_video or v.at_end:
            return super()._jkl_end(resume)
        # Stop on the presented frame, not the faster audio clock or a
        # reverse seek that is still decoding. Resume only after audio lands.
        play_on=resume and state['was_playing']
        picture=self._pin_picture(resume=play_on and state['mode']=='seek')
        if picture is None:return super()._jkl_end(resume)
        v.ending_shuttle=True
        try:
            super()._jkl_end(resume=False)
        finally:
            v.ending_shuttle=False
        v._queue_seek((picture,True))
        if play_on:v.resume_after_seek()

    def _pin_picture(self,resume=False):
        v=self.video
        v.cancel_preview();index=v.info5(24 if resume else 22)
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
if not gain.e71_available():
    raise RuntimeError("AudioUnit wrapper unavailable")
if gain:
    for name in ('e71_gate','e71_pause'):
        fn=getattr(gain,name)
        fn.argtypes=[ct.c_int]
        fn.restype=None

class AudioView(E53View):
    waking=None
    skip_unpause=False
    gated=False
    pending_play=False
    last_end=None
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        self.swap_timer=QTimer(self,interval=1,timerType=Qt.TimerType.PreciseTimer)
        self.swap_timer.timeout.connect(self.check_fade)
        self.wake_timer=QTimer(self,interval=3)
        self.wake_timer.timeout.connect(self.check_wake)
        self._audio_timeout.timeout.disconnect()
        self._audio_timeout.timeout.connect(self.expire_swap)
        lib=self._layer_lib
        ptr=ct.c_void_p
        lib.e9_hold.argtypes,lib.e9_hold.restype=(ptr,),ct.c_bool
        lib.e9_redraw.argtypes,lib.e9_redraw.restype=(ptr,),None
        lib.e9_reveal.argtypes,lib.e9_reveal.restype=(ptr,ptr,ct.c_bool),ct.c_bool
        self.picture_timer=QTimer(self,interval=8,timerType=Qt.TimerType.PreciseTimer)
        self.picture_timer.timeout.connect(self.check_picture)

    picture_swap=None

    def begin_picture_swap(self):
        if not self.has_video or not self._layer_lib.e9_hold(self._native):return
        self._geometry_key=None
        self.picture_swap={"entry":None,"redraw":False,"deadline":time.monotonic()+3.5}
        self.picture_timer.start()

    def end_picture_swap(self,cancel=False):
        self.picture_timer.stop()
        self.picture_swap=None
        if cancel and self._native:
            self._layer_lib.e9_reveal(self._native,None,True)

    def request_display_size(self,swap):
        # Observed dimensions may still belong to the outgoing file. Unchanged
        # properties need not emit a notification. Read both in one mpv command.
        swap["querying"]=True
        def reply(error,text):
            if self.picture_swap is not swap:return
            if not error and isinstance(text,str):
                fields=text.split('|')
                if len(fields)==3 and all(v.isdecimal() for v in fields):
                    entry,w,h=map(int,fields)
                    if entry==swap["entry"] and w and h:
                        swap["size"]=(w,h)
            swap["querying"]=False
        try:
            self.player.command_async('expand-text','${playlist/0/id}|${dwidth}|${dheight}',callback=reply)
        except Exception:
            reply(True,None)

    def check_picture(self):
        swap=self.picture_swap
        if swap is None:return
        entry=swap["entry"]
        expired=time.monotonic()>=swap["deadline"]
        if entry is False or expired or (entry is not None and entry==self.last_end):
            # Avoid indefinite stale video. Native decode gets one mpv retry.
            if expired and self.native_video and entry is not None and entry!=self.last_end:
                self.restore()
                return
            self.unload()
            self.has_video=False
            self.sync_layer_geometry()
            self.window().picture_failed()
            return
        if self.native_video:
            # On M4 Pro the AV layer can fade in for several refreshes even
            # with a displayed pixel buffer. Pre-roll behind the old picture
            # while mpv loads, without delaying independent GL replacements.
            ready=self.info5(0)
            if ready<0:
                self.restore()
                return
            if ready!=1:
                swap.pop("ready_at",None)
                return
            now=time.monotonic()
            if now-swap.setdefault("ready_at",now)<.100:return
        if entry is None or entry!=self._playing_entry or entry!=self._last_audio_restart:return
        if not self.native_video and not swap["redraw"]:
            if "size" not in swap:
                if not swap.get("querying"):self.request_display_size(swap)
                return
            self._state['dwidth'],self._state['dheight']=swap["size"]
            self.sync_layer_geometry()
            self._layer_lib.e9_redraw(self._native)
            swap["redraw"]=True
            return
        if self._layer_lib.e9_reveal(self._native,self.native_video,False):
            self.end_picture_swap()
            if "resume" in swap:self._finish_audio_swap(swap["resume"])

    def fade_for_replacement(self,load,*,outgoing_audio):
        # No outgoing track means there is no AudioUnit to acknowledge a fade.
        # Keep mpv at the requested volume. The incoming unit handles its own
        # sample ramp even if the old unit has already been disposed.
        use_pcm=gain and (gain.e71_active() or not outgoing_audio)
        if not self.gated and (self._audio_swap is not None or not use_pcm):
            return super().fade_for_replacement(load,outgoing_audio=outgoing_audio)
        self.swap_timer.stop()
        self._audio_timeout.stop()
        self._audio_fade.stop()
        if self._audio_gain!=1:self._set_audio_gain(1.)
        self._audio_swap=object()
        self._audio_entry=None
        self._audio_load=load
        self.pending_play=False
        self.gated=True
        gain.e71_gate(1)
        self.deadline=time.monotonic()+.035
        if outgoing_audio and self._volume and not self._muted and self.playing and not gain.e71_closed():
            self.swap_timer.start()
        else:self.check_fade(force=True)

    def check_fade(self,force=False):
        if not self.gated or self._audio_load is None:return
        if not force and not gain.e71_closed() and time.monotonic()<self.deadline:return
        self.swap_timer.stop()
        load,self._audio_load=self._audio_load,None
        token=self._audio_swap
        self._audio_timeout.start()
        try:
            if not load():self._finish_audio_swap(token)
        except Exception:
            self._finish_audio_swap(token)
            raise

    def _loadfile(self,url,options,aid=E53View._KEEP,sid=E53View._KEEP,*,replacement=None):
        picture=self.picture_swap
        if not self.gated and picture is None:
            return super()._loadfile(url,options,aid,sid,replacement=replacement)
        token=self._audio_swap
        def current():
            if picture is not None:return picture is self.picture_swap
            return token is self._audio_swap
        def tracked(error,data):
            if not current():return
            entry=data.get('playlist_entry_id') if isinstance(data,dict) else None
            if error:
                if picture is not None:picture["entry"]=False
                if token is not None:self._audio_file_ready.emit(token)
                return
            if entry is None:
                # Older mpv replies. Ask for the selected playlist item in command order.
                def selected(err,text):
                    if err or not current() or not isinstance(text,str):return
                    number,_,path=text.partition('|')
                    if number.isdecimal() and path==url:bind(int(number))
                try:self.player.command_async('expand-text','${playlist/0/id}|${playlist/0/filename}',callback=selected)
                except Exception:pass
                return
            bind(entry)
        def bind(entry):
            if not current() or entry is None:return
            if picture is not None:picture["entry"]=entry
            if token is None or token is not self._audio_swap:return
            self._audio_entry=(entry,token)
            if entry in (self._last_audio_restart,self.last_end):
                self._audio_file_ready.emit(token)
        def reply(err,data):
            if not current():return
            if not err:return tracked(err,data)
            try:
                self.player.command_async('loadfile',url,'replace',callback=tracked)
                if aid is not self._KEEP:self.set_audio(aid)
                if sid is not self._KEEP:self.set_subtitle(sid)
            except Exception:tracked(True,None)
        try:self.player.command_async('loadfile',url=url,flags='replace',options=options,callback=reply)
        except Exception:reply(True,None)

    def _on_event(self,event):
        if event.event_id.value==self._mpv.MpvEventID.END_FILE:
            self.last_end=event.data.playlist_entry_id
        box=self.wake_events
        if box is not None and self._playing_entry==self.wake_entry:
            ids=self._mpv.MpvEventID
            if event.event_id.value in (ids.SEEK,ids.PLAYBACK_RESTART,ids.AUDIO_RECONFIG):
                box.append(event.event_id.value)
        super()._on_event(event)

    def expire_swap(self):
        # A live native replacement owns its own deadline even if the
        # audio-only load has not yet reported PLAYBACK_RESTART.
        if self.gated and self.native_video and self.picture_swap is not None:return
        if self.gated:
            self._command('stop')
            self.pending_play=False
        self._finish_audio_swap(self._audio_swap)

    def _finish_audio_swap(self,swap):
        if swap is None or swap is not self._audio_swap:return
        if not self.gated:return super()._finish_audio_swap(swap)
        entry=self._audio_entry
        resume=self.pending_play and entry and entry[0]==self._playing_entry and entry[0]!=self.last_end
        # Once the entry has restarted, only the picture deadline owns the wait.
        # Hold audio through both native and GL reveals, including the mpv retry.
        self._audio_timeout.stop()
        if (entry and entry[0]==self._playing_entry and entry[0]!=self.last_end
                and self.picture_swap is not None
                and self.picture_swap["entry"]==entry[0]):
            self.picture_swap["resume"]=swap
            return
        self.swap_timer.stop()
        self._audio_swap=self._audio_entry=self._audio_load=None
        self.gated=self.pending_play=False
        gain.e71_gate(0)
        if resume:
            if self.native_video:
                self.tell(self.held or 0.,self.rate)
                self.held=None
            self._state['pause']=False
            self._set('pause',False)

    def preload(self,*args,**kw):
        if not self.has_video and not self.gated:
            return super().preload(*args,**kw)

    def load(self,*args,**kw):
        if self.gated and self._preloaded is not None:
            self.cancel_preload()
        self.skip_unpause=bool(self.has_video and not self.playing and kw.get('autoplay'))
        try:super().load(*args,**kw)
        finally:self.skip_unpause=False

    def _command(self,*args):
        if len(args)==3 and args[:2]==('set','pause'):
            if self.gated:
                # Load paused. Queue unpause only after gain is ready for sample zero.
                self.pending_play=args[2]=='no'
                self._state['pause']=True
                args=('set','pause','yes')
            if gain:gain.e71_pause(args[2]=='yes')
        super()._command(*args)

    def _set(self,name,value):
        if not self.gated and self.skip_unpause and name=='pause' and not value:
            self.skip_unpause=False
            return
        super()._set(name,value)

    def unload(self):
        self.end_picture_swap(cancel=True)
        self.pending_play=False
        super().unload()
        self._finish_audio_swap(self._audio_swap)

    def shutdown(self):
        self.end_picture_swap(cancel=True)
        self.swap_timer.stop()
        self._audio_timeout.stop()
        self._audio_swap=self._audio_entry=self._audio_load=None
        super().shutdown()

    resume_floor=None
    wake_events=None
    reanchor=False

    def stop_native(self):
        self.cancel_wake()
        self.resume_floor=None
        self.reanchor=False
        super().stop_native()

    def cancel_wake(self,paused=False):
        if self.waking is None:return
        self.wake_events=None
        self.waking=None
        self.wake_timer.stop()
        if paused:
            self.reanchor=True
            self._on_pause_changed(True)

    @property
    def time_pos(self):
        if self.waking is not None:return self.waking
        pos=super().time_pos
        if self.resume_floor is not None:
            target,until=self.resume_floor
            # CoreAudio can subtract output latency on its first clock update.
            # Leave real discontinuities (including loop wraps) alone.
            if time.monotonic()>=until or not self.playing:
                self.resume_floor=None
            elif pos is not None and 0 < target-pos < .080:
                return target
        return pos

    def sync_audio(self):
        if self.gated or self.picture_swap is not None:return
        if self.waking is None:super().sync_audio()

    def seek_busy(self):
        return self.waking is not None or super().seek_busy()

    def _queue_seek(self,target):
        self.resume_floor=None
        self.cancel_wake(paused=True)
        super()._queue_seek(target)

    def seek(self,*a,**kw):
        self.resume_floor=None
        self.cancel_wake(paused=True)
        super().seek(*a,**kw)

    def _set_pause(self,paused):
        if self.gated and self.picture_swap is not None:
            self.pending_play=not paused
            return
        if paused:self.resume_floor=None
        if self.waking is not None:
            if not paused:return
            self.cancel_wake(paused=True)
        if self.native_video and not paused and (self._silence_off or self.reanchor) and self.held is not None:
            self._resume_after=False
            self.waking=self.held
            self.wake_entry=self._playing_entry
            self.started=time.monotonic()
            self._silence_timer.stop()
            self.wake_phase='drain'
            self.wake_timer.start()
            self.check_wake()
            return
        super()._set_pause(paused)

    def toggle_pause(self):
        if self.gated and self.picture_swap is not None:
            self.pending_play=not self.pending_play
            return
        if self.waking is not None:self.pause()
        else:super().toggle_pause()

    def wake_command(self,phase,*args):
        # Replies and events arrive on the same mpv thread. Each command owns
        # a fresh mailbox so canceled replies cannot advance a later wake.
        from collections import deque
        box=self.wake_events=deque()
        self.wake_phase=phase
        def done(error,data):
            box.append('error' if error else 'ok')
        try:self.player.command_async(*args,callback=done)
        except Exception:box.append('error')

    def wake_seek(self):
        self.wake_command('seek','seek',f'{self.waking:.9f}','absolute+exact')

    def check_wake(self):
        t=self.waking
        if t is None:return
        if self.wake_entry!=self._playing_entry:
            self.cancel_wake(paused=True)
            return
        if time.monotonic()-self.started>1.5:
            # restore reads time_pos before stop_native clears the held target.
            self._state['pause']=False
            self.restore()
            return
        if self.wake_phase=='drain':
            if super().seek_busy():return
            if self._silence_off:
                self._silence_off=False
                self._command('set','audio-stream-silence','yes')
                self.wake_command('reload','ao-reload')
            else:self.wake_seek()
            return
        ids=self._mpv.MpvEventID
        while self.wake_events:
            event=self.wake_events.popleft()
            phase=self.wake_phase
            if event=='error':self.wake_phase='failed'
            elif phase=='reload' and event=='ok':
                self.wake_seek()
                return
            elif phase=='seek' and event=='ok':self.wake_phase='accepted'
            elif phase in ('accepted','landed') and event==ids.SEEK:self.wake_phase='seeking'
            elif phase=='seeking' and event==ids.PLAYBACK_RESTART:self.wake_phase='landed'
            elif phase in ('seeking','landed') and event==ids.AUDIO_RECONFIG:
                self.wake_seek()
                return
        pos=self._state.get('time-pos')
        if self.wake_phase=='landed' and pos is not None and abs(pos-t)<self.fd*.5:
            # A seek near the end of a long GOP can still be decoding.
            # Wait for the actual surface when it has a known frame index.
            shown=self.info5(10)
            if shown>=0 and abs(shown-round(t/self.fd))>1:return
            self._landed=(t,True)
            self.reanchor=False
            self.cancel_wake()
            super()._set_pause(False)
            self.resume_floor=(t,time.monotonic()+.080)

class AudioWindow(main_window.MainWindow):
    def picture_failed(self):
        self.source=self.info=self.audio=self.subtitle=None
        self.timeline.set_duration(0.)
        self.timeline.set_position(0.)
        self._set_media_title()
        self.video.update()
        self._sync_window_recents()
        self._update_enabled()
        self.toast.show_message("Could not display video",action=False,ms=3500)


    def _sync_mac_timeline_hover(self) -> None:
        pos = QCursor.pos()
        timeline = self.timeline
        hovered = (self._controls_window_active() and QApplication.activePopupWidget() is None
                   and self.childAt(self.mapFromGlobal(pos)) is timeline)
        timeline.sync_ruler_hover(hovered)
        # AppKit can drop Qt mouse moves and leave events after a Hide UI
        # style change. Use the same hit test as fullscreen, without a new timer.
        if self._fullscreen or self._mac_fs_pending is not None:
            return
        if hovered and self._window_drag_button is None and QWidget.mouseGrabber() in (None, timeline):
            timeline.sync_fullscreen_cursor(timeline.mapFromGlobal(pos), QApplication.queryKeyboardModifiers())
        elif timeline._trim_hover is not None and not timeline.is_dragging() and timeline._pan is None:
            timeline._set_trim_hover(None)

    # Finish the outgoing envelope before ffprobe, filesystem work or UI changes.
    # _open_info normally starts a fade after probing. Consume that one here.
    early_token=None
    def open_path(self,path,probe=None):
        v=self.video
        if (self.worker is not None or self.info is None or self.audio is None
                or not gain or not gain.e71_active()
                or (v._audio_swap is not None and not v.gated)):
            return super().open_path(path,probe)
        def open_after_fade():
            token=v._audio_swap
            self.early_token=token
            try:
                super(AudioWindow,self).open_path(path,probe)
                return self.early_token is None
            finally:
                if self.early_token is token:self.early_token=None
        v.fade_for_replacement(open_after_fade,outgoing_audio=True)

    def _error(self,*args,**kw):
        if self.early_token is not None:
            self.video._finish_audio_swap(self.early_token)
        return super()._error(*args,**kw)

    def _open_info(self,path,info,keep=None):
        if keep is None and self.early_token is not None:
            token,self.early_token=self.early_token,None
            if token is self.video._audio_swap:
                if not self._apply_open_info(path,info,keep):
                    self.video._finish_audio_swap(token)
            return
        return super()._open_info(path,info,keep)

    def _apply_open_info(self,path,info,*a,**kw):
        self.video.control_run=(info.codec not in ('h264','hevc') or len(info.audio)!=1
            or info.pix_fmt not in ('yuv420p','yuv420p10le'))
        return super()._apply_open_info(path,info,*a,**kw)
main_window.MainWindow=AudioWindow
main_window.VideoView=AudioView
# Sample coarse mouse motion without cancelling every in-flight keyframe.
class ScrubView(AudioView):
    pending_preview=None
    def __init__(self,*args,**kw):
        super().__init__(*args,**kw)
        self.preview_timer=QTimer(self,interval=24,singleShot=True,timerType=Qt.TimerType.PreciseTimer)
        self.preview_timer.timeout.connect(self.send_preview)
    def send_preview(self):
        target,self.pending_preview=self.pending_preview,None
        if target is not None and self.native_video and self.drag_preview:
            super().seek(target,False)
            self.preview_timer.start()
    def cancel_preview(self):
        self.preview_timer.stop()
        self.pending_preview=None
    def seek(self,position,exact=True):
        if self.native_video and self.drag_preview and not exact:
            self.pending_preview=position
            if not self.preview_timer.isActive():self.send_preview()
            return
        self.cancel_preview()
        super().seek(position,exact)
    def set_scrub_mode(self,enabled):
        self.cancel_preview()
        super().set_scrub_mode(enabled)
    def stop_native(self):
        self.cancel_preview()
        super().stop_native()
main_window.VideoView=ScrubView
raise SystemExit(app.main())
