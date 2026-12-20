"""Point the frozen macOS app at its own libmpv and IOSurface renderer."""
import ctypes.util
import os
import sys
from pathlib import Path

bundle = Path(sys._MEIPASS)
os.environ.setdefault("QTC_MAC_IOSURFACE", "1")
os.environ.setdefault("QTC_MAC_IOSURFACE_LIB", str(bundle / "chikchik-render.dylib"))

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

if os.environ.get("QTC_MAC_WARM", "").strip().lower() not in ("", "0", "off", "none"):
    from chikchik import mac_warm

    mac_warm.start()
