"""Python loader for the macOS CoreAudio AudioUnit render-notify wrapper (E7.1c).

The packaged macOS app links its bundled libmpv.2.dylib against
`@loader_path/chikchik-audio.dylib` and sets `QTC_MAC_AUDIO_LIB`. When the
wrapper is unavailable, disabled (`QTC_MAC_AUDIO_GAIN=0`), or on non-macOS
platforms, `load()` returns `None` and callers fall back to mpv volume ramps.
"""
from __future__ import annotations

import ctypes as ct
import os
import sys


class MacAudioGain:
    """Thin ctypes handle around `chikchik-audio.dylib`."""

    def __init__(self, lib: ct.CDLL) -> None:
        self._lib = lib
        self._active = lib.e71_active
        self._active.argtypes = []
        self._active.restype = ct.c_int

        self._closed = lib.e71_closed
        self._closed.argtypes = []
        self._closed.restype = ct.c_int

        self._gate = lib.e71_gate
        self._gate.argtypes = [ct.c_int]
        self._gate.restype = None

        self._pause = lib.e71_pause
        self._pause.argtypes = [ct.c_int]
        self._pause.restype = None

    def active(self) -> bool:
        return bool(self._active())

    def closed(self) -> bool:
        return bool(self._closed())

    def gate(self, close: bool) -> None:
        self._gate(1 if close else 0)

    def set_pause(self, paused: bool) -> None:
        self._pause(1 if paused else 0)


def load() -> MacAudioGain | None:
    """Return the active CoreAudio wrapper, or `None` for safe fallback."""
    if sys.platform != "darwin":
        return None
    if os.environ.get("QTC_MAC_AUDIO_GAIN", "").strip() == "0":
        return None
    library = os.environ.get("QTC_MAC_AUDIO_LIB", "").strip()
    if not library:
        return None
    try:
        lib = ct.CDLL(library)
        available = lib.e71_available
        available.argtypes = []
        available.restype = ct.c_int
        if not available():
            return None
        gain = MacAudioGain(lib)
        # Opt in once per process, before the first loadfile. The linked
        # wrapper otherwise leaves all PCM untouched, including cold starts.
        enable = lib.e71_enable
        enable.argtypes = []
        enable.restype = None
        enable()
        return gain
    except (OSError, AttributeError):
        return None
