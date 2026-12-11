"""Build the Windows and macOS ✌️ icons from Microsoft Fluent Emoji 3D.

Dev-only (needs Pillow). Builds use the committed icons in assets/icons.
    python tools/make_icons.py
"""
from pathlib import Path

from PIL import Image, ImageFilter

ROOT = Path(__file__).resolve().parent.parent
ICONS = ROOT / "assets" / "icons"
SIZES = (16, 20, 24, 32, 40, 48, 64, 128, 256)


def frames(source: Path) -> list[Image.Image]:
    image = Image.open(source).convert("RGBA")
    out = []
    for size in SIZES:
        frame = image.resize((size, size), Image.Resampling.LANCZOS)
        if size <= 32:
            # downscaling a 3D render softens it; a light unsharp keeps small sizes readable
            frame = frame.filter(ImageFilter.UnsharpMask(radius=0.6, percent=60, threshold=0))
        out.append(frame)
    return out


def write_ico(source: Path, target: Path) -> None:
    images = frames(source)
    largest = images[-1]
    largest.save(target, format="ICO", sizes=[im.size for im in images], append_images=images[:-1])
    print(f"{target.relative_to(ROOT)}: {', '.join(str(s) for s in SIZES)}")


if __name__ == "__main__":
    source = ICONS / "victory_hand_3d.png"
    write_ico(source, ICONS / "icon.ico")
    with Image.open(source) as image:
        image.convert("RGBA").save(ICONS / "icon.icns")
