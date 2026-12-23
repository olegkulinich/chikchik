"""Colors, sizes and the global stylesheet (values from the Figma mockup)."""
from __future__ import annotations

import sys
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QRectF, Qt
from PySide6.QtGui import QColor, QFont, QFontDatabase, QIcon, QImage, QPainter, QPainterPath, QPixmap, QRegion
from PySide6.QtWidgets import QApplication, QWidget

# Colors
WINDOW = "#1E1E1E"
PANEL = "#222222"        # menus/popovers: a touch lighter than the window
BUTTON = "#2C2C2C"
BUTTON_HOVER = "#3B3B3B"
ACTIVE = "#1B3032"
ACTIVE_HOVER = "#23403F"
ERROR_BG = "#3A1C1D"
ERROR_FG = "#E05555"
FIELD = "#151515"
STROKE = "#333333"
TEXT = "#E6E6E6"         # T28: values ~11–14:1 — quieter, focus on the video
DIM = "#757575"          # T28: labels, hints, disabled ~3–4:1
HOTKEY_DIM = DIM
MINIMAP_TRACK = "#383838"   # timeline minimap: whole file
MINIMAP_VIEW = DIM    # timeline minimap: visible window
RULER = DIM               # timeline ruler ticks
FRAME_TICK = "#3D3D3D"    # T71: per-frame ticks when zoomed in (darker, shorter)
VIDEO_BG = "#000000"
V2_EMPTY = "#2A2A2A"
V2_BUTTON_ACCENT = "#7CC4F8"
V2_BUTTON_ACTIVE = "#353C54"
V2_EXPORT_PROGRESS_TRACK = "#383838"
V2_EXPORT_PROGRESS_TEXT = "#EBEBEB"
EXPORT_PROGRESS_FILL = "#0C8CE9"
V2_CROP = "#0C8CE9"
CROP = "#00F0FF"
CROP_HANDLE = "#FFFFFF"
V2_TIMELINE = "#383838"
V2_RULER = "#949494"
V2_FRAME_TICK = "#666666"
V2_MINIMAP = "#545454"
V2_PLAYHEAD = "#349CEC"
PLAYHEAD = "#FF2A2A"
HOVER_EDGE = "#D9D9D9"
TRIM_RANGE = ACTIVE   # same teal as the active Crop button

# Sizes (everything on the 8 px grid)
H = 24
RADIUS = 8
GAP = 8
HGAP = 6     # between buttons/fields in a row
GAP2 = 16
FONT_PX = 12
PILL_RADIUS = 18
PILL_FILL = "#2C2C2C"
PILL_BORDER = "#3B3B3B"
CAPTION_GLYPH_SIZE = 10

_CAPTION_GLYPHS = {
    "minimize": (
        "..........", "..........", "..........", "..........", "+########+",
        "..........", "..........", "..........", "..........", "..........",
    ),
    "maximize": (
        "+########+",
        "#........#",
        "#........#",
        "#........#",
        "#........#",
        "#........#",
        "#........#",
        "#........#",
        "#........#",
        "+########+",
    ),
    "restore": (
        "..########",
        "..#......#",
        "########.#",
        "#......#.#",
        "#......#.#",
        "#......#.#",
        "#......#.#",
        "#......###",
        "#......#..",
        "########..",
    ),
}
_CAPTION_ALPHA = {".": 0, "+": 165, "#": 255}

FONT_FAMILY = "Inter"
EMOJI_FAMILY = "Segoe UI Emoji" if sys.platform == "win32" else "Noto Color Emoji"


@lru_cache(maxsize=8)
def caption_glyph(name: str, hovered: bool) -> QImage:
    size = CAPTION_GLYPH_SIZE
    image = QImage(size, size, QImage.Format.Format_ARGB32_Premultiplied)
    image.fill(Qt.GlobalColor.transparent)
    ink = QColor("#FFFFFF" if hovered else "#949494")
    for y in range(size):
        for x in range(size):
            if name == "close":
                # Equal coverage on the two diagonals and at all four tips.
                distance = min(abs(x - y), abs(x + y - (size - 1)))
                alpha = (245, 56)[distance] if distance < 2 else 0
                if x in (0, size - 1) and y in (0, size - 1):
                    alpha = 178
            else:
                alpha = _CAPTION_ALPHA[_CAPTION_GLYPHS[name][y][x]]
            ink.setAlpha(alpha)
            image.setPixelColor(x, y, ink)
    return image


def pill_path(rect, inset=0) -> QPainterPath:
    path = QPainterPath()
    radius = PILL_RADIUS - inset
    path.addRoundedRect(QRectF(rect).adjusted(inset, inset, -inset, -inset), radius, radius)
    return path


def pill_interior(rect) -> QRegion:
    # Leave the stroke and the antialiased edge to the translucent overlay.
    return QRegion(pill_path(rect, 2).toFillPolygon().toPolygon())


def draw_bubble(painter: QPainter, rect, *, radius: float | None = None) -> None:
    bounds = QRectF(rect).adjusted(0.5, 0.5, -0.5, -0.5)
    if radius is None:
        radius = min(bounds.width(), bounds.height()) / 2
    painter.setRenderHint(QPainter.RenderHint.Antialiasing)
    painter.setPen(QColor(STROKE))
    painter.setBrush(QColor(BUTTON))
    painter.drawRoundedRect(bounds, radius, radius)


def asset_path(source_path: str, bundled_path: str | None = None) -> Path:
    if hasattr(sys, "_MEIPASS"):
        return Path(sys._MEIPASS) / (bundled_path or source_path)
    return Path(__file__).resolve().parent.parent / "assets" / source_path


_ICON_APP: QApplication | None = None
_APP_ICON: QIcon | None = None
_V2_ICONS: dict[tuple[str, bool], QIcon] = {}


def _icon_cache_ready() -> bool:
    global _ICON_APP, _APP_ICON
    app = QApplication.instance()
    if app is None:
        return False
    if app is not _ICON_APP:
        _ICON_APP = app
        _APP_ICON = None
        _V2_ICONS.clear()
    return True


def v2_icon(name: str, *, checkable: bool = False) -> QIcon:
    key = (name, checkable)
    cache = _icon_cache_ready()
    if cache and key in _V2_ICONS:
        return QIcon(_V2_ICONS[key])
    icon = QIcon(str(asset_path(f"icons/v2/{name}.svg")))
    disabled = asset_path(f"icons/v2/{name}-disabled.svg")
    has_disabled = disabled.exists()
    if has_disabled:
        icon.addFile(str(disabled), mode=QIcon.Mode.Disabled, state=QIcon.State.Off)
    if checkable:
        icon.addFile(str(asset_path(f"icons/v2/{name}-active.svg")),
                     mode=QIcon.Mode.Normal, state=QIcon.State.On)
        icon.addFile(str(disabled if has_disabled else asset_path(f"icons/v2/{name}.svg")),
                     mode=QIcon.Mode.Disabled, state=QIcon.State.On)
    if cache:
        _V2_ICONS[key] = icon
        return QIcon(icon)
    return icon


def load_fonts(app: QApplication) -> None:
    global FONT_FAMILY
    families: list[str] = []
    for name in ("Inter-Regular.otf", "Inter-Medium.otf"):
        font_id = QFontDatabase.addApplicationFont(str(asset_path(f"fonts/{name}")))
        if font_id >= 0:
            families += QFontDatabase.applicationFontFamilies(font_id)
    FONT_FAMILY = families[0] if families else "Segoe UI"
    font = QFont(FONT_FAMILY)
    font.setWeight(QFont.Weight.Medium)
    font.setPixelSize(FONT_PX)
    font.setHintingPreference(QFont.HintingPreference.PreferNoHinting)
    app.setFont(font)


def app_icon() -> QIcon:
    """Load the Fluent Emoji 3D app icon, with a glyph fallback."""
    global _APP_ICON
    cache = _icon_cache_ready()
    if cache and _APP_ICON is not None:
        return QIcon(_APP_ICON)
    path = asset_path("icons/icon.ico", "icon.ico")
    icon: QIcon | None = None
    if path.exists():
        candidate = QIcon(str(path))
        if not candidate.isNull():
            icon = candidate
    if icon is None:
        icon = emoji_icon("✌️")
    if cache:
        _APP_ICON = icon
        return QIcon(icon)
    return icon


def emoji_icon(emoji: str, size: int = 256) -> QIcon:
    pixmap = QPixmap(size, size)
    pixmap.fill(Qt.GlobalColor.transparent)
    painter = QPainter(pixmap)
    font = QFont(EMOJI_FAMILY)
    font.setPixelSize(int(size * 0.78))
    painter.setFont(font)
    painter.drawText(pixmap.rect(), Qt.AlignmentFlag.AlignCenter, emoji)
    painter.end()
    return QIcon(pixmap)


def repolish(widget: QWidget) -> None:
    widget.style().unpolish(widget)
    widget.style().polish(widget)
    widget.update()


def set_flag(widget: QWidget, name: str, value: bool) -> None:
    if bool(widget.property(name)) != value:
        widget.setProperty(name, value)
        repolish(widget)


def dark_title_bar(widget: QWidget) -> None:
    """Windows 10/11: dark native title bar in the window color."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        hwnd = int(widget.winId())
        dwm = ctypes.windll.dwmapi
        on = ctypes.c_int(1)
        dwm.DwmSetWindowAttribute(hwnd, 20, ctypes.byref(on), ctypes.sizeof(on))
        color = QColor(WINDOW)
        caption = ctypes.c_int(color.red() | color.green() << 8 | color.blue() << 16)
        dwm.DwmSetWindowAttribute(hwnd, 35, ctypes.byref(caption), ctypes.sizeof(caption))
        text = QColor(DIM)
        text_ref = ctypes.c_int(text.red() | text.green() << 8 | text.blue() << 16)
        dwm.DwmSetWindowAttribute(hwnd, 36, ctypes.byref(text_ref), ctypes.sizeof(text_ref))
    except Exception:
        pass


def cloak(widget: QWidget, on: bool) -> None:
    """T38, Windows: keep the window invisible to DWM until Qt has drawn it.

    The whole window is drawn through OpenGL (QOpenGLWidget), so without this
    Windows shows an uncleared light-gray surface for a split second on start."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        value = ctypes.c_int(1 if on else 0)
        ctypes.windll.dwmapi.DwmSetWindowAttribute(
            int(widget.winId()), 13, ctypes.byref(value), ctypes.sizeof(value))  # DWMWA_CLOAK
    except Exception:
        pass


def dwm_flush() -> None:
    """E3 (T91): block until DWM's next composition (QTC_UNCLOAK_FLUSH=1)."""
    if sys.platform != "win32":
        return
    try:
        import ctypes

        ctypes.windll.dwmapi.DwmFlush()
    except Exception:
        pass


def stylesheet() -> str:
    return f"""
* {{
    font-family: "{FONT_FAMILY}";
    font-size: {FONT_PX}px;
    font-weight: 500;
    color: {TEXT};
    outline: none;
}}
QMainWindow, QDialog, QMessageBox {{ background: {WINDOW}; }}
QLabel {{ background: transparent; }}
QLabel[dim="true"] {{ color: {DIM}; }}

QPushButton {{
    background: {BUTTON};
    border: none;
    border-radius: 12px;
    padding: 0 10px;
    min-height: {H}px; max-height: {H}px;
}}
QPushButton:hover {{ background: {BUTTON_HOVER}; }}
QPushButton:disabled {{ background: {BUTTON}; color: {DIM}; }}
QPushButton:checked {{ background: {ACTIVE}; }}
QPushButton:checked:hover {{ background: {ACTIVE_HOVER}; }}
QPushButton[error="true"] {{ background: {ERROR_BG}; color: {ERROR_FG}; }}

QPushButton[seg="true"]:hover {{ background: {BUTTON_HOVER}; }}
QPushButton[seg="true"]:checked {{ background: {ACTIVE}; }}
QPushButton[seg="true"]:disabled {{ color: {DIM}; background: {BUTTON}; }}
QPushButton[seg="true"]:checked:disabled {{ color: {DIM}; background: {ACTIVE}; }}   /* T25: the pick stays visible */

/* T68 (B2): key caps look like input fields (recessed), not buttons */
QPushButton[keycap="true"] {{ background: {FIELD}; color: {TEXT}; padding: 0 8px; }}
QPushButton[keycap="true"][empty="true"] {{ color: {DIM}; }}
QWidget#Panels[overlay="true"] {{ background: {WINDOW}; }}
QWidget#FloatingTool {{ background: {PILL_FILL}; border: 1px solid {PILL_BORDER}; border-radius: {PILL_RADIUS}px; }}
QPushButton#CaptionLight {{ min-height: 14px; max-height: 14px; padding: 0; }}
QPushButton#V2Clear {{ background: transparent; padding: 0; border-radius: 12px; }}
QPushButton#V2Clear:hover:enabled {{ background: transparent; }}
QPushButton#V2TitleTool {{ background: transparent; padding: 0; border-radius: 12px; }}
QPushButton#V2TitleTool:hover:enabled:!checked,
QPushButton#V2TitleTool[hovered="true"]:enabled:!checked {{ background: {BUTTON_HOVER}; }}
QPushButton#V2TitleTool:checked {{ background: {V2_BUTTON_ACTIVE}; }}
QWidget#TitleStrip {{ background: {WINDOW}; }}
QPushButton#TitleButton, QPushButton#TitleClose {{
    background: transparent; border: none; border-radius: 0; padding: 0; color: {DIM};
    min-height: 32px; max-height: 32px;
}}
QPushButton#TitleButton:hover, QPushButton#TitleButton[hovered="true"] {{ background: {BUTTON_HOVER}; color: {TEXT}; }}
QPushButton#TitleClose:hover, QPushButton#TitleClose[hovered="true"] {{ background: #C42B1C; color: #FFFFFF; }}
QPushButton#RecentRemove {{ background: transparent; border: none; color: {DIM}; padding: 0;
    min-height: 20px; max-height: 20px; }}
QPushButton#RecentRemove:hover {{ background: transparent; color: #FFFFFF; }}
QPushButton#RecentFolder {{ background: transparent; color: {TEXT}; padding: 0; }}
QPushButton#RecentFolder:hover {{ background: transparent; }}
QPushButton#RecentFolder:hover QLabel {{ color: #FFFFFF; }}
QPushButton#WindowRecents, QPushButton#WindowPlay, QPushButton#WindowLoop, QPushButton#EmptyOpen {{
    background: transparent;
}}
QPushButton#WindowPlay, QPushButton#WindowLoop, QPushButton#EmptyOpen {{ padding: 0; }}
QPushButton#WindowRecents {{ color: {TEXT}; }}
QPushButton#WindowLoop:hover:enabled:!checked,
QPushButton#WindowLoop[hovered="true"]:enabled:!checked,
QPushButton#EmptyOpen[hovered="true"]:enabled,
QPushButton#EmptyOpen:hover {{ background: {BUTTON_HOVER}; }}
QPushButton#WindowLoop:checked {{ background: {V2_BUTTON_ACTIVE}; }}
QPushButton#WindowLoop:checked:disabled {{ background: {BUTTON_HOVER}; }}
QPushButton#WindowPlay:hover, QPushButton#WindowPlay:checked {{ background: transparent; }}
QPushButton#WindowRecents:disabled {{ color: {DIM}; background: transparent; }}
QPushButton#WindowRecents:hover:enabled,
QPushButton#WindowRecents[hovered="true"]:enabled,
QPushButton#WindowRecents[popupOpen="true"]:enabled, QPushButton#WindowRecents:pressed {{
    background: {BUTTON_HOVER};
}}
QPushButton#EmptyOpen {{ min-height: 40px; max-height: 40px; }}
QWidget#WindowTransport, QWidget#WindowTitle {{ background: #2C2C2C; }}
QWidget#FloatingTool QFrame#Field {{ background: {V2_TIMELINE}; }}
QWidget#FloatingTool QFrame#Field[error="true"] {{ background: {ERROR_BG}; }}
QWidget#FloatingTool QPushButton[exportChoice="true"] {{ padding: 0 6px; text-align: left; }}
QWidget#FloatingTool QPushButton[exportChoice="true"][popupOpen="true"] {{ background: {BUTTON_HOVER}; }}
QWidget#WindowTransport QPushButton#ExportSettings {{
    color: #949494; font-size: 10px; padding: 0 6px; border-radius: 12px;
}}
QWidget#WindowTransport QPushButton#ExportSettings:checked {{ color: {V2_BUTTON_ACCENT}; }}
QWidget#WindowTransport {{ border-top: 1px solid #3B3B3B; }}
QWidget#WindowTitle {{ border-bottom: 1px solid #3B3B3B; }}
QWidget#WindowTransport[emptyCanvas="true"], QWidget#WindowTitle[emptyCanvas="true"],
QWidget#TitleStrip[emptyCanvas="true"] {{ background: {V2_EMPTY}; border: none; }}
QWidget#WindowTransport QPushButton#WindowExport {{ padding: 0 6px; }}
QWidget#WindowTransport QPushButton#WindowExport,
QWidget#WindowTransport QPushButton#ExportSettings {{ background: transparent; }}
QWidget#WindowTransport QPushButton#WindowExport:hover:enabled,
QWidget#WindowTransport QPushButton#WindowExport[hovered="true"]:enabled,
QWidget#WindowTransport QPushButton#ExportSettings[hovered="true"]:enabled:!checked,
QWidget#WindowTransport QPushButton#ExportSettings:hover:enabled:!checked {{ background: {BUTTON_HOVER}; }}
QWidget#WindowTransport QPushButton#ExportSettings:checked {{ background: {V2_BUTTON_ACTIVE}; }}
QFrame#Field[windowTime="true"] {{ background: {V2_TIMELINE}; border-radius: 12px; }}
QPushButton#PopoverClose {{ background: transparent; border: none; color: {DIM}; padding: 0;
    min-width: 20px; max-width: 20px; min-height: 20px; max-height: 20px; }}
QPushButton#PopoverClose:hover {{ background: transparent; color: {TEXT}; }}
QScrollArea#HotkeysScroll, QScrollArea#HotkeysScroll > QWidget > QWidget {{ background: transparent; border: none; }}
QScrollBar:vertical {{ background: transparent; width: 4px; margin: 0; }}
QScrollBar::handle:vertical {{ background: {BUTTON_HOVER}; border-radius: 2px; min-height: 24px; }}
QScrollBar::add-line:vertical, QScrollBar::sub-line:vertical {{ height: 0; }}
QScrollBar::add-page:vertical, QScrollBar::sub-page:vertical {{ background: transparent; }}
QPushButton[keycap="true"][v2Keycap="true"] {{
    min-height: 28px; max-height: 28px; padding: 0;
}}
QPushButton[keycap="true"]:hover {{ background: {FIELD}; color: {TEXT}; }}
QPushButton[keycap="true"][capturing="true"] {{ background: {ACTIVE}; color: {TEXT}; }}
QPushButton[keycap="true"][error="true"] {{ background: {ERROR_BG}; color: {ERROR_FG}; }}

/* No outline: a 1px rounded stroke renders unevenly at 125/150% on Windows.
   Fields are darker than the window ("recessed"), buttons lighter. */
QFrame#Field {{
    background: {FIELD};
    border: none;
    border-radius: 12px;
}}
QFrame#Field[error="true"] {{ background: {ERROR_BG}; }}
/* Match the idle outline to the fill so rounded fields color the full 24 px.
   The border width stays constant when editing. */
QFrame#Field[focusOutline="true"] {{ border: 1px solid {V2_TIMELINE}; }}
QFrame#Field[focusOutline="true"][error="true"] {{ border-color: {ERROR_BG}; }}
QFrame#Field[focusOutline="true"][editing="true"] {{ border-color: #404040; }}
QFrame#Field[focusOutline="true"] QLineEdit {{ selection-background-color: #506199; }}
QFrame#Field[seg="first"] {{ border-top-right-radius: 0; border-bottom-right-radius: 0; }}
QFrame#Field[seg="mid"] {{ border-radius: 0; }}
QFrame#Field[seg="last"] {{ border-top-left-radius: 0; border-bottom-left-radius: 0; }}
QFrame#Field QLineEdit {{
    background: transparent; border: none; padding: 0;
    selection-background-color: {ACTIVE};
}}
QFrame#Field QLineEdit:disabled {{ color: {DIM}; }}
QFrame#Field[error="true"] QLineEdit {{ color: {ERROR_FG}; }}

QFrame#Panel {{
    background: {PANEL};
    border: 1px solid {STROKE};
    border-radius: {RADIUS}px;
}}
QFrame#Panel[v2Popover="true"] {{ border-radius: 12px; }}
QScrollArea#PopoverScroll {{ border: 0; background: transparent; }}
QWidget#SettingsContent, QWidget#HotkeysContent {{ background: {PANEL}; }}
QFrame#PopoverDivider {{ background: {STROKE}; }}
QPushButton#PopoverFooterButton {{ background: transparent; }}
QPushButton#PopoverFooterButton:hover:enabled {{ background: {BUTTON_HOVER}; }}
QWidget[v2SettingsChoices="true"] QPushButton[seg="true"] {{ background: transparent; padding: 0 8px; }}
QWidget#DefaultScaleChoices QPushButton[seg="true"] {{ padding: 0 5px; }}
QWidget[v2SettingsChoices="true"] QPushButton[seg="true"]:hover:enabled:!checked {{ background: {BUTTON_HOVER}; }}
QWidget[v2SettingsChoices="true"] QPushButton[seg="true"]:checked {{
    color: {V2_BUTTON_ACCENT}; background: {V2_BUTTON_ACTIVE};
}}
QWidget[v2SettingsChoices="true"] QPushButton[seg="true"]:disabled {{ color: {V2_RULER}; }}
QWidget[v2SettingsChoices="true"] QPushButton[seg="true"]:checked:disabled {{
    color: {V2_RULER}; background: {V2_TIMELINE};
}}
QFrame#Field[customScale="true"] {{ background: {V2_TIMELINE}; }}
QFrame#Field[customScale="true"] QLineEdit {{ selection-background-color: #506199; }}
QPushButton#CustomScaleChoice {{ background: transparent; padding: 0; text-align: left; }}
QPushButton#CustomScaleChoice:hover:enabled {{ color: #FFFFFF; }}
QScrollBar#HotkeysScrollIndicator:vertical {{ width: 3px; }}
QScrollBar#HotkeysScrollIndicator::handle:vertical {{ background: {V2_MINIMAP}; border-radius: 1px; }}
QScrollBar#HotkeysScrollIndicator::add-page:vertical,
QScrollBar#HotkeysScrollIndicator::sub-page:vertical {{ background: transparent; }}
QFrame#Toast QPushButton {{ background: {BUTTON_HOVER}; }}
QFrame#Toast QPushButton:hover {{ background: #4A4A4A; }}

QMenu {{
    background: {PANEL};
    border: 1px solid {STROKE};
    border-radius: {RADIUS}px;
    padding: 6px 0;
}}
QMenu#V2DropDown {{ border-radius: 12px; }}
QMenu[compactMenu="true"] QLabel[dim="true"] {{ font-weight: 400; }}
QMenu[compactMenu="true"]::separator {{ margin: 6px 0; }}
QMenu::item {{ padding: 5px 16px 5px 14px; background: transparent; }}
QMenu[compactMenu="true"]::item {{ padding: 5px 11px; }}
QMenu[compactMenu="true"]::item:disabled {{ color: #7F7F7F; }}
QMenu::item:selected {{ background: {BUTTON_HOVER}; }}
QMenu::item:disabled {{ color: {DIM}; }}
QMenu::separator {{ height: 1px; background: {STROKE}; margin: 6px 12px; }}
QMenu::indicator {{ width: 0; }}
QMenu::right-arrow {{ width: 8px; }}

QToolTip {{
    background: {BUTTON}; color: {TEXT};
    border: 1px solid {STROKE}; padding: 4px 6px;
}}
QMessageBox QLabel {{ min-width: 280px; }}
QMessageBox QPushButton {{ min-width: 64px; }}
"""
