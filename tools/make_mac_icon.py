"""Build the macOS icon from the original Fluent asset with PySide6 and PNG frames."""
from pathlib import Path
import struct
import tempfile
from PySide6.QtCore import Qt
from PySide6.QtGui import QImage, QPainter, QColor

icons = Path(__file__).resolve().parents[1] / "assets/icons"
hand = QImage(str(icons / "victory_hand_3d.png"))
if hand.isNull():
    raise FileNotFoundError("Missing victory_hand_3d.png")
base = QImage(1024, 1024, QImage.Format.Format_ARGB32_Premultiplied)
base.fill(Qt.GlobalColor.transparent)
p = QPainter(base)
p.setRenderHints(QPainter.RenderHint.Antialiasing | QPainter.RenderHint.SmoothPixmapTransform)
p.setPen(Qt.PenStyle.NoPen)
p.setBrush(QColor("#222222"))
p.drawRoundedRect(100, 100, 824, 824, 185, 185)
p.drawImage(164, 164, hand.scaled(696, 696, Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation))
p.end()
with tempfile.TemporaryDirectory() as tmp:
    folder = Path(tmp) / "icon.iconset"
    folder.mkdir()
    for size in (16, 32, 128, 256, 512):
        for scale in (1, 2):
            suffix = "@2x" if scale == 2 else ""
            frame = base.scaledToWidth(size * scale, Qt.TransformationMode.SmoothTransformation)
            if not frame.save(str(folder / f"icon_{size}x{size}{suffix}.png")):
                raise IOError("Failed to write icon frame")
    chunks = bytearray()
    for kind, size in zip("icp4 ic11 icp5 ic12 ic07 ic13 ic08 ic14 ic09 ic10".split(),
                          ("16", "16@2x", "32", "32@2x", "128", "128@2x", "256", "256@2x", "512", "512@2x")):
        data = (folder / f"icon_{size.split('@')[0]}x{size}.png").read_bytes()
        chunks.extend(struct.pack(">4sI", kind.encode(), len(data)+8) + data)
    (icons / "icon.icns").write_bytes(struct.pack(">4sI", b"icns", len(chunks)+8) + chunks)
