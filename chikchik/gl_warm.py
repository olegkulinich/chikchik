"""Background GPU driver warm-up while Python imports Qt (Windows only).

OpenGL path (QTC_VIDEO_BACKEND=opengl, QTC_GL_WARM):
  0 — off
  1 — load opengl32.dll + pick a pixel format on a hidden window (loads the driver ICD)
  2 / unset — 1 + create a dummy GL context, make it current, read GL_RENDERER, delete it

D3D11 path (default on Windows, QTC_D3D11_WARM):
  0 — off
  1 — create a hardware D3D11 device on a background thread and keep it alive until
      `release()` (after uncloak / exit) so the D3D11 driver stays loaded across Qt's
      first `winId()` and mpv's `vo=gpu-next` initialization
  2 / unset — 1 + preload mpv-2.dll / libmpv-2.dll in the same background thread

No Qt imports: app.py starts this before PySide6 — in the frozen app already from
`packaging/windows/pyi_rth_chikchik.py`, before PyInstaller's own hooks load QtCore.
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path
from .video_backend import USE_D3D11

from . import startup_log

_value = os.environ.get("QTC_GL_WARM", "").strip()
LEVEL = int(_value) if _value.isdigit() else 2

_d3d11_value = os.environ.get("QTC_D3D11_WARM", "").strip()
D3D11_LEVEL = int(_d3d11_value) if _d3d11_value.isdigit() else 2

_d3d11_lock = threading.Lock()
_d3d11_held: list = []
_d3d11_released = False
_mpv_dll_handle = None


def _warm(level: int) -> None:
    import ctypes
    from ctypes import wintypes as wt

    class PFD(ctypes.Structure):                       # PIXELFORMATDESCRIPTOR, 40 bytes
        _fields_ = [("nSize", ctypes.c_uint16), ("nVersion", ctypes.c_uint16), ("dwFlags", ctypes.c_uint32),
                    ("iPixelType", ctypes.c_ubyte), ("cColorBits", ctypes.c_ubyte),
                    ("cRedBits", ctypes.c_ubyte), ("cRedShift", ctypes.c_ubyte),
                    ("cGreenBits", ctypes.c_ubyte), ("cGreenShift", ctypes.c_ubyte),
                    ("cBlueBits", ctypes.c_ubyte), ("cBlueShift", ctypes.c_ubyte),
                    ("cAlphaBits", ctypes.c_ubyte), ("cAlphaShift", ctypes.c_ubyte),
                    ("cAccumBits", ctypes.c_ubyte), ("cAccumRedBits", ctypes.c_ubyte),
                    ("cAccumGreenBits", ctypes.c_ubyte), ("cAccumBlueBits", ctypes.c_ubyte),
                    ("cAccumAlphaBits", ctypes.c_ubyte), ("cDepthBits", ctypes.c_ubyte),
                    ("cStencilBits", ctypes.c_ubyte), ("cAuxBuffers", ctypes.c_ubyte),
                    ("iLayerType", ctypes.c_ubyte), ("bReserved", ctypes.c_ubyte),
                    ("dwLayerMask", ctypes.c_uint32), ("dwVisibleMask", ctypes.c_uint32),
                    ("dwDamageMask", ctypes.c_uint32)]

    HGLRC = wt.HANDLE                                   # not in ctypes.wintypes
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)
    opengl32 = ctypes.WinDLL("opengl32", use_last_error=True)
    startup_log.mark("GL warm: opengl32.dll loaded")

    user32.CreateWindowExW.restype = wt.HWND
    user32.CreateWindowExW.argtypes = [wt.DWORD, wt.LPCWSTR, wt.LPCWSTR, wt.DWORD,
                                       ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
                                       wt.HWND, wt.HMENU, wt.HINSTANCE, wt.LPVOID]
    user32.GetDC.restype = wt.HDC
    user32.GetDC.argtypes = [wt.HWND]
    user32.ReleaseDC.argtypes = [wt.HWND, wt.HDC]
    user32.DestroyWindow.argtypes = [wt.HWND]
    gdi32.ChoosePixelFormat.restype = ctypes.c_int
    gdi32.ChoosePixelFormat.argtypes = [wt.HDC, ctypes.POINTER(PFD)]
    gdi32.SetPixelFormat.restype = wt.BOOL
    gdi32.SetPixelFormat.argtypes = [wt.HDC, ctypes.c_int, ctypes.POINTER(PFD)]
    opengl32.wglCreateContext.restype = HGLRC
    opengl32.wglCreateContext.argtypes = [wt.HDC]
    opengl32.wglMakeCurrent.restype = wt.BOOL
    opengl32.wglMakeCurrent.argtypes = [wt.HDC, HGLRC]
    opengl32.wglDeleteContext.argtypes = [HGLRC]
    opengl32.glGetString.restype = ctypes.c_char_p
    opengl32.glGetString.argtypes = [ctypes.c_uint]

    WS_POPUP = 0x80000000
    hwnd = user32.CreateWindowExW(0, "STATIC", "ChikChik GL warm-up", WS_POPUP,
                                  0, 0, 1, 1, None, None, None, None)
    if not hwnd:
        startup_log.mark("GL warm: no window")
        return
    hdc = user32.GetDC(hwnd)
    try:
        pfd = PFD()
        pfd.nSize = ctypes.sizeof(PFD)
        pfd.nVersion = 1
        pfd.dwFlags = 0x4 | 0x20 | 0x1          # DRAW_TO_WINDOW | SUPPORT_OPENGL | DOUBLEBUFFER
        pfd.cColorBits, pfd.cAlphaBits, pfd.cDepthBits, pfd.cStencilBits = 32, 8, 24, 8
        index = gdi32.ChoosePixelFormat(hdc, ctypes.byref(pfd))
        startup_log.mark(f"GL warm: pixel format {index} (driver loaded)")
        if level < 2 or not index or not gdi32.SetPixelFormat(hdc, index, ctypes.byref(pfd)):
            return
        ctx = opengl32.wglCreateContext(hdc)
        if not ctx:
            startup_log.mark("GL warm: no context")
            return
        try:
            if opengl32.wglMakeCurrent(hdc, ctx):
                renderer = opengl32.glGetString(0x1F01) or b"?"          # GL_RENDERER
                startup_log.mark(f"GL warm: context current · {renderer.decode(errors='replace')}")
                opengl32.wglMakeCurrent(None, None)
        finally:
            opengl32.wglDeleteContext(ctx)
    finally:
        user32.ReleaseDC(hwnd, hdc)
        user32.DestroyWindow(hwnd)


def _run(level: int) -> None:
    try:
        _warm(level)
        startup_log.mark("GL warm: done")
    except Exception as exc:                     # never let the warm-up hurt the start
        startup_log.mark(f"GL warm: failed · {exc}")


def _com_release(ptr) -> None:
    import ctypes

    if ptr and ptr.value:
        vtbl = ctypes.cast(ptr, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p))).contents
        ctypes.WINFUNCTYPE(ctypes.c_uint32, ctypes.c_void_p)(vtbl[2])(ptr)
        ptr.value = None


def _find_mpv_dll() -> Path | None:
    candidates = [Path(__file__).resolve().parent.parent]
    if getattr(sys, "frozen", False):
        candidates.insert(0, Path(sys.executable).resolve().parent)
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            candidates.insert(0, Path(bundle_dir))
    for directory in candidates:
        if not directory.is_dir():
            continue
        for name in ("mpv-2.dll", "libmpv-2.dll", "mpv-1.dll"):
            path = directory / name
            if path.is_file():
                return path
    return None


def _warm_d3d11(level: int) -> None:
    import ctypes

    global _mpv_dll_handle

    d3d11 = ctypes.WinDLL("d3d11")
    d3d11.D3D11CreateDevice.restype = ctypes.c_long
    d3d11.D3D11CreateDevice.argtypes = [
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_void_p,
        ctypes.c_uint32,
        ctypes.c_uint32,
        ctypes.POINTER(ctypes.c_void_p),
        ctypes.POINTER(ctypes.c_uint32),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    dev = ctypes.c_void_p()
    ctx = ctypes.c_void_p()
    # D3D_DRIVER_TYPE_HARDWARE = 1, D3D11_SDK_VERSION = 7
    hr = d3d11.D3D11CreateDevice(None, 1, None, 0, None, 0, 7,
                                 ctypes.byref(dev), None, ctypes.byref(ctx))
    if hr < 0:
        startup_log.mark(f"D3D11 warm: create failed (HRESULT 0x{hr & 0xffffffff:08x})")
    else:
        release_now = False
        with _d3d11_lock:
            if _d3d11_released:
                release_now = True
            else:
                _d3d11_held.extend((ctx, dev))
        if release_now:
            _com_release(ctx)
            _com_release(dev)
        startup_log.mark("D3D11 warm: device ready")

    if level >= 2:
        dll = _find_mpv_dll()
        if dll is not None:
            _mpv_dll_handle = ctypes.CDLL(str(dll))
            startup_log.mark(f"D3D11 warm: {dll.name} loaded")


def _run_d3d11(level: int) -> None:
    try:
        _warm_d3d11(level)
        startup_log.mark("D3D11 warm: done")
    except Exception as exc:                     # never let the warm-up hurt the start
        startup_log.mark(f"D3D11 warm: failed · {exc}")


def release() -> None:
    """Release the held warm-up D3D11 device once mpv has initialized (or on exit)."""
    global _d3d11_released
    if sys.platform != "win32":
        return
    with _d3d11_lock:
        _d3d11_released = True
        objs, _d3d11_held[:] = list(_d3d11_held), []
    for obj in objs:
        try:
            _com_release(obj)
        except Exception:
            pass


_started = False


def start() -> None:
    """Idempotent: F build 4 calls it from the PyInstaller runtime hook, app.py again."""
    global _started
    if sys.platform != "win32" or _started:
        return
    if USE_D3D11:
        if D3D11_LEVEL <= 0:
            return
        _started = True
        threading.Thread(target=_run_d3d11, args=(D3D11_LEVEL,), name="d3d11-warm", daemon=True).start()
        startup_log.mark(f"D3D11 warm: thread started (level {D3D11_LEVEL})")
        return
    if LEVEL <= 0:
        return
    _started = True
    threading.Thread(target=_run, args=(LEVEL,), name="gl-warm", daemon=True).start()
    startup_log.mark(f"GL warm: thread started (level {LEVEL})")
