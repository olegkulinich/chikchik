"""Renderer selection, also used before Qt loads in the frozen runtime hook."""
import os
import sys


USE_D3D11 = (sys.platform == "win32" and not os.environ.get("QTC_SAFE_GL")
             and os.environ.get("QTC_VIDEO_BACKEND", "").lower() != "opengl")

USE_IOSURFACE = (sys.platform == "darwin" and os.environ.get("QTC_MAC_IOSURFACE") == "1")

# Keep copy-back overrides for comparing or diagnosing the IOSurface backend.
MAC_DIRECT_HEVC = (USE_IOSURFACE and not os.environ.get("QTC_SAFE_GL")
                   and os.environ.get("QTC_MAC_DIRECT_HEVC", "1") == "1")
MAC_DIRECT_PRORES = (USE_IOSURFACE and not os.environ.get("QTC_SAFE_GL")
                     and os.environ.get("QTC_MAC_DIRECT_PRORES", "1") == "1")
