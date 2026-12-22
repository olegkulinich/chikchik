"""Background CoreAudio HAL and VideoToolbox warm-up on macOS (M2).

Runs on daemon threads during Python/Qt startup so `coreaudiod` HAL bootstrap and
VideoToolbox XPC/ProRes decoder initialization overlap Qt and Finder boot instead
of blocking `loadfile -> playback-restart`.

Hidden switch `QTC_MAC_WARM` (default off until benchmarked):
  0 / unset — off
  audio     — CoreAudio HAL query + unstarted AUHAL initialize/dispose (never starts audio)
  vt        — VideoToolbox pro-decoder registration + held ProRes VTDecompressionSession
  both / 1  — audio + vt in parallel

No Qt imports: `packaging/macos/pyi_rth_chikchik.py` calls `start()` before PySide6.
"""
from __future__ import annotations

import os
import struct
import sys
import threading

from . import startup_log

_VALID_MODES = {
    "audio": (True, False),
    "vt": (False, True),
    "both": (True, True),
    "1": (True, True),
    "all": (True, True),
}


def mode(env=os.environ) -> tuple[bool, bool]:
    """Return (warm_audio, warm_vt) for the current `QTC_MAC_WARM` setting."""
    raw = env.get("QTC_MAC_WARM", "").strip().lower()
    return _VALID_MODES.get(raw, (False, False))


def _fourcc(code: str) -> int:
    return struct.unpack(">I", code.encode("ascii"))[0]


_lock = threading.Lock()
_started = False
_released = False
_held_vt: list[tuple[object, object, object, object]] = []  # (vt, cf, sess, fmt)


def _warm_audio() -> None:
    import ctypes as ct

    class AudioObjectPropertyAddress(ct.Structure):
        _fields_ = [
            ("mSelector", ct.c_uint32),
            ("mScope", ct.c_uint32),
            ("mElement", ct.c_uint32),
        ]

    class AudioComponentDescription(ct.Structure):
        _fields_ = [
            ("componentType", ct.c_uint32),
            ("componentSubType", ct.c_uint32),
            ("componentManufacturer", ct.c_uint32),
            ("componentFlags", ct.c_uint32),
            ("componentFlagsMask", ct.c_uint32),
        ]

    ca = ct.CDLL("/System/Library/Frameworks/CoreAudio.framework/CoreAudio")
    at = ct.CDLL("/System/Library/Frameworks/AudioToolbox.framework/AudioToolbox")

    ca.AudioObjectGetPropertyData.argtypes = [
        ct.c_uint32, ct.POINTER(AudioObjectPropertyAddress),
        ct.c_uint32, ct.c_void_p, ct.POINTER(ct.c_uint32), ct.c_void_p,
    ]
    ca.AudioObjectGetPropertyData.restype = ct.c_int32

    # kAudioObjectSystemObject = 1, kAudioHardwarePropertyDefaultOutputDevice = 'dOut'
    addr = AudioObjectPropertyAddress(_fourcc("dOut"), _fourcc("glob"), 0)
    dev_id = ct.c_uint32(0)
    size = ct.c_uint32(ct.sizeof(dev_id))
    err_hal = ca.AudioObjectGetPropertyData(1, ct.byref(addr), 0, None, ct.byref(size), ct.byref(dev_id))
    startup_log.mark(f"mac warm: CoreAudio HAL ready (dev={dev_id.value}, err={err_hal})")

    at.AudioComponentFindNext.argtypes = [ct.c_void_p, ct.POINTER(AudioComponentDescription)]
    at.AudioComponentFindNext.restype = ct.c_void_p
    at.AudioComponentInstanceNew.argtypes = [ct.c_void_p, ct.POINTER(ct.c_void_p)]
    at.AudioComponentInstanceNew.restype = ct.c_int32
    at.AudioUnitInitialize.argtypes = [ct.c_void_p]
    at.AudioUnitInitialize.restype = ct.c_int32
    at.AudioUnitUninitialize.argtypes = [ct.c_void_p]
    at.AudioUnitUninitialize.restype = ct.c_int32
    at.AudioComponentInstanceDispose.argtypes = [ct.c_void_p]
    at.AudioComponentInstanceDispose.restype = ct.c_int32

    # kAudioUnitType_Output = 'auou', kAudioUnitSubType_HALOutput = 'ahal', Apple = 'appl'.
    # Never start the AudioUnit (no AudioOutputUnitStart) so no audio samples or clicks occur.
    desc = AudioComponentDescription(_fourcc("auou"), _fourcc("ahal"), _fourcc("appl"), 0, 0)
    comp = at.AudioComponentFindNext(None, ct.byref(desc))
    if not comp:
        startup_log.mark("mac warm: AUHAL component not found")
        return
    unit = ct.c_void_p()
    err_new = at.AudioComponentInstanceNew(comp, ct.byref(unit))
    if err_new != 0 or not unit.value:
        startup_log.mark(f"mac warm: AUHAL new failed ({err_new})")
        return
    try:
        err_init = at.AudioUnitInitialize(unit)
        if err_init == 0:
            at.AudioUnitUninitialize(unit)
        startup_log.mark(f"mac warm: AUHAL ready (err={err_init})")
    finally:
        at.AudioComponentInstanceDispose(unit)


def _run_audio() -> None:
    try:
        _warm_audio()
    except Exception as exc:
        startup_log.mark(f"mac warm: audio failed · {exc}")


def _dispose_vt(vt, cf, sess, fmt) -> None:
    try:
        if sess is not None and sess.value:
            vt.VTDecompressionSessionInvalidate(sess)
            cf.CFRelease(sess)
            sess.value = None
    finally:
        if fmt is not None and fmt.value:
            cf.CFRelease(fmt)
            fmt.value = None


def _warm_vt() -> None:
    import ctypes as ct

    vt = ct.CDLL("/System/Library/Frameworks/VideoToolbox.framework/VideoToolbox")
    cm = ct.CDLL("/System/Library/Frameworks/CoreMedia.framework/CoreMedia")
    cf = ct.CDLL("/System/Library/Frameworks/CoreFoundation.framework/CoreFoundation")

    if hasattr(vt, "VTRegisterProfessionalVideoWorkflowVideoDecoders"):
        vt.VTRegisterProfessionalVideoWorkflowVideoDecoders.argtypes = []
        vt.VTRegisterProfessionalVideoWorkflowVideoDecoders.restype = None
        vt.VTRegisterProfessionalVideoWorkflowVideoDecoders()
        startup_log.mark("mac warm: VT pro decoders registered")

    vt.VTIsHardwareDecodeSupported.argtypes = [ct.c_uint32]
    vt.VTIsHardwareDecodeSupported.restype = ct.c_bool
    vt.VTIsHardwareDecodeSupported(_fourcc("ap4x"))
    vt.VTIsHardwareDecodeSupported(_fourcc("hvc1"))

    cm.CMVideoFormatDescriptionCreate.argtypes = [
        ct.c_void_p, ct.c_uint32, ct.c_int32, ct.c_int32, ct.c_void_p, ct.POINTER(ct.c_void_p),
    ]
    cm.CMVideoFormatDescriptionCreate.restype = ct.c_int32
    vt.VTDecompressionSessionCreate.argtypes = [
        ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.c_void_p, ct.POINTER(ct.c_void_p),
    ]
    vt.VTDecompressionSessionCreate.restype = ct.c_int32
    vt.VTDecompressionSessionInvalidate.argtypes = [ct.c_void_p]
    vt.VTDecompressionSessionInvalidate.restype = None
    cf.CFRelease.argtypes = [ct.c_void_p]
    cf.CFRelease.restype = None

    fmt = ct.c_void_p()
    err_fmt = cm.CMVideoFormatDescriptionCreate(None, _fourcc("ap4x"), 1920, 1080, None, ct.byref(fmt))
    if err_fmt != 0 or not fmt.value:
        startup_log.mark(f"mac warm: VT format desc failed ({err_fmt})")
        return

    sess = ct.c_void_p()
    err_sess = vt.VTDecompressionSessionCreate(None, fmt, None, None, None, ct.byref(sess))
    if err_sess != 0 or not sess.value:
        _dispose_vt(vt, cf, None, fmt)
        startup_log.mark(f"mac warm: VT session failed ({err_sess})")
        return

    release_now = False
    with _lock:
        if _released:
            release_now = True
        else:
            _held_vt.append((vt, cf, sess, fmt))
    if release_now:
        _dispose_vt(vt, cf, sess, fmt)
    startup_log.mark("mac warm: VT session ready")


def _run_vt() -> None:
    try:
        _warm_vt()
    except Exception as exc:
        startup_log.mark(f"mac warm: VT failed · {exc}")


def start() -> bool:
    """Idempotent: start enabled macOS warm-up worker thread(s)."""
    global _started
    if sys.platform != "darwin":
        return False
    warm_audio, warm_vt = mode()
    if not (warm_audio or warm_vt):
        return False
    with _lock:
        if _started:
            return False
        _started = True
    if warm_audio:
        threading.Thread(target=_run_audio, name="mac-audio-warm", daemon=True).start()
    if warm_vt:
        threading.Thread(target=_run_vt, name="mac-vt-warm", daemon=True).start()
    parts = [n for n, on in (("audio", warm_audio), ("vt", warm_vt)) if on]
    startup_log.mark(f"mac warm: started ({'+'.join(parts)})")
    return True


def release() -> None:
    """Release any held VideoToolbox warm-up session (idempotent)."""
    global _released
    if sys.platform != "darwin":
        return
    with _lock:
        _released = True
        items, _held_vt[:] = list(_held_vt), []
    for vt, cf, sess, fmt in items:
        try:
            _dispose_vt(vt, cf, sess, fmt)
        except Exception:
            pass
