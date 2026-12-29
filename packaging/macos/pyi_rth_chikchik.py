"""Point the frozen macOS app at its own libmpv and IOSurface renderer."""
import ctypes.util
import os
import sys
from pathlib import Path

bundle = Path(sys._MEIPASS)
os.environ.setdefault("QTC_MAC_WARM", "both")
os.environ.setdefault("QTC_MAC_IOSURFACE", "1")
os.environ.setdefault("QTC_MAC_IOSURFACE_LIB", str(bundle / "chikchik-render.dylib"))
os.environ.setdefault("QTC_MAC_AUDIO_LIB", str(bundle / "chikchik-audio.dylib"))

_startup_log = None
if os.environ.get("QTC_STARTUP_LOG", "").strip() not in ("", "0"):
    from chikchik import startup_log as _startup_log

    _startup_log.mark("boot: runtime hook (macOS)")

# python-mpv resolves libmpv via ctypes.util.find_library during import.
system_find_library = ctypes.util.find_library


def find_library(name):
    if name == "mpv":
        return str(bundle / "libmpv.2.dylib")
    return system_find_library(name)


ctypes.util.find_library = find_library
try:
    import mpv
finally:
    ctypes.util.find_library = system_find_library
if _startup_log is not None:
    _startup_log.mark("boot: mpv imported")

if os.environ.get("QTC_MAC_WARM", "").strip().lower() in ("1", "audio", "vt", "both", "all"):
    from chikchik import mac_warm

    mac_warm.start()
