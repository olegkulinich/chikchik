#!/bin/zsh
# Local source runner only. Nothing is installed or written into the app bundle.
set -eu
here=${0:A:h}
repo=${here:h:h}
export E6_WORK=$(mktemp -d "${TMPDIR:-/tmp}/chikchik-e6.XXXXXXXX")
trap 'rm -rf -- "$E6_WORK"' EXIT
export QTC_MAC_IOSURFACE=1 QTC_MAC_IOSURFACE_LIB="$E6_WORK/render.dylib"
mpv=/opt/homebrew/opt/mpv
ff=/opt/homebrew/opt/ffmpeg

# Only patch an isolated copy. Use the same library for Python and the renderer.
copy="$E6_WORK/libmpv.2.dylib"
cp "$mpv/lib/libmpv.2.dylib" "$copy"
chmod u+w "$copy"
clang -O3 -dynamiclib "$here/gain.c" -o "$E6_WORK/e7.dylib" -install_name @loader_path/e7.dylib -Wl,-reexport_framework,AudioUnit -framework AudioToolbox
unit=/System/Library/Frameworks/AudioUnit.framework/Versions/A/AudioUnit
otool -L "$copy" | grep -Fq "$unit"
install_name_tool -id "$copy" -change "$unit" @loader_path/e7.dylib "$copy"
codesign -fs - "$E6_WORK/e7.dylib"
codesign -fs - "$copy"

# Keep the baseline renderer untouched. Resize the native child with its host.
sed '/^    self.video.frame = CGRectMake/a\
    CALayer *first = self.video.sublayers.firstObject;\
    const bool nativeVideo = [first.name isEqualToString:@"E53Video"];\
    if (nativeVideo) first.frame = self.video.bounds;
/^    const int width = visible /i\
    // A pending mpv callback can bypass redraw. Zero both GL dimensions\
    // in the same geometry snapshot without hiding the native layer.\
    if (nativeVideo) visible = false;
' "$repo/chikchik/mac_iosurface.mm" > "$E6_WORK/layer.mm"
grep -q 'if (nativeVideo) visible = false;' "$E6_WORK/layer.mm"
cat "$here/native.mm" >> "$E6_WORK/layer.mm"
xcrun clang++ -std=c++17 -arch arm64 -O2 -dynamiclib -fobjc-arc -Wno-deprecated-declarations \
    -I"$mpv/include" -I"$ff/include" "$E6_WORK/layer.mm" "$copy" \
    -L"$ff/lib" -lavformat -lavcodec -lavutil -framework AppKit -framework Foundation \
    -framework CoreGraphics -framework IOSurface -framework OpenGL -framework QuartzCore \
    -framework AVFoundation -framework VideoToolbox -framework CoreVideo -framework CoreMedia -o "$QTC_MAC_IOSURFACE_LIB"

export PYTHONPATH="$repo${PYTHONPATH:+:$PYTHONPATH}"
export DYLD_FALLBACK_LIBRARY_PATH="$mpv/lib:/opt/homebrew/lib:/usr/local/lib:/usr/lib"
if [[ ${1:-} == --check ]]; then
    python3 -c 'import ctypes, os, PySide6, runpy
from chikchik import app
app.main = lambda: 0
lib = ctypes.CDLL(os.environ["QTC_MAC_IOSURFACE_LIB"])
for name in ("open", "close", "preview", "loop", "set", "info"):
    getattr(lib, "e53_" + name)
print("Renderer loaded and all six E53 symbols resolved.")
runpy.run_module("tools.energy_e6.player", run_name="__main__")'
else
    python3 -m tools.energy_e6.player "$@"
fi
