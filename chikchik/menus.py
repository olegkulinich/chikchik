"""Player popups and error dialog. MainWindow owns the actions and media state."""
from __future__ import annotations

import sys
from collections.abc import Callable
from pathlib import Path
from typing import TYPE_CHECKING

from PySide6.QtCore import QLocale, QPoint, QSize, Qt, QTimer
from PySide6.QtGui import QColor, QCursor, QFontMetrics, QIntValidator, QPainter
from PySide6.QtWidgets import (
    QApplication,
    QHBoxLayout,
    QLabel,
    QMenu,
    QMessageBox,
    QPushButton,
    QStackedLayout,
    QStyle,
    QStyleOptionButton,
    QWidget,
    QWidgetAction,
)

from . import theme
from .backend import SCALES
from .config import MENU_SHORTCUTS, SCALE_HOTKEYS, display_key
from .widgets import Field, button, dim_label

if TYPE_CHECKING:
    from .backend import AudioTrack, SubtitleTrack
    from .main_window import MainWindow


def _short_track(track: AudioTrack | SubtitleTrack | None) -> str:
    """T40a: the current track in a few characters — "1 · rus", "None"."""
    if track is None:
        return "None"
    lang = track.language if track.language and track.language != "und" else track.codec
    return f"{track.number} · {lang}"


class MenuRow(QWidget):
    """Menu item with a dim shortcut on the right (QMenu can't color it)."""

    def __init__(self, menu: QMenu, text: str, hint: str = "", enabled: bool = True,
                 checked: bool = False, callback=None, check_column: bool = False,
                 cells: list[tuple[str, int, str, int]] | None = None,
                 sub: str = "", submenu: bool = False, root: QMenu | None = None,
                 remove_callback=None, recent_columns: tuple[int, int] | None = None,
                 folder_button: QPushButton | None = None):
        """`cells` replaces the right side: (text, fixed width, color or "", gap before).
        `sub` — dim text right after the label (Open Recent: the folder).
        `submenu` — the row opens a submenu (▸, a click doesn't close the menu).
        `root` — for rows inside a submenu: the top menu, closed too on click."""
        super().__init__(menu)
        self.setAttribute(Qt.WidgetAttribute.WA_Hover)
        self.setMouseTracking(True)
        self.menu, self.callback, self.enabled = menu, callback, enabled
        self.submenu, self.root = submenu, root
        layout = QHBoxLayout(self)
        layout.setContentsMargins(14, 5, 16, 5)
        layout.setSpacing(24)
        label = QLabel(text)
        self.choice_label = label
        compact = bool(menu.property("compactMenu"))
        if compact:
            self.setMinimumHeight(24)
            layout.setContentsMargins(11, 0, 11, 0)
            layout.setSpacing(12)
        left_check = bool(menu.property("exportChoices"))
        if left_check:
            layout.setContentsMargins(8, 5, 12, 5)
            layout.setSpacing(6)
            mark = dim_label("✓" if checked else "")
            mark.setFixedWidth(12)
            self.choice_mark = mark
            layout.addWidget(mark)
        if not enabled:
            if compact:
                label.setStyleSheet("color: #7F7F7F;")
            else:
                label.setProperty("dim", True)
        if recent_columns:
            assert folder_button is not None
            layout.setContentsMargins(6, 5, 14, 5)
            layout.setSpacing(8)
            shortcut = self._recent_shortcut = dim_label(hint)
            shortcut.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
            self._recent_remove = self._remove_button(text, remove_callback)
            self._recent_remove.setFixedWidth(16)
            policy = self._recent_remove.sizePolicy()
            policy.setRetainSizeWhenHidden(True)
            self._recent_remove.setSizePolicy(policy)
            self._recent_remove.hide()
            layout.addWidget(self._recent_remove)
            layout.addWidget(label)
            name_width, folder_width = recent_columns
            label.setFixedWidth(name_width)
            folder = dim_label(sub)
            folder.setFixedWidth(folder_width)
            layout.addWidget(folder)
            trailing = QWidget(self)
            shortcut.setFixedWidth(92)
            self._recent_trailing = QStackedLayout(trailing)
            layout.addWidget(trailing)
            self._recent_trailing.addWidget(shortcut)
            self._recent_trailing.addWidget(folder_button)
            return
        layout.addWidget(label)
        layout.addStretch(1)
        if submenu:
            right = QHBoxLayout()
            right.setSpacing(8)
            if hint:
                right.addWidget(dim_label(hint))     # the current choice (T40a)
            arrow = QLabel("▸")
            if not enabled:
                arrow.setProperty("dim", True)
            right.addWidget(arrow)
            layout.addLayout(right)
            return
        if cells is not None:
            right = QHBoxLayout()
            right.setSpacing(0)
            for index, (cell_text, width, color, gap) in enumerate(cells):
                right.addSpacing(gap)
                cell = QLabel(cell_text)
                cell.setFixedWidth(width)
                if left_check and index == 0:
                    cell.setContentsMargins(2, 0, 0, 0)
                cell.setAlignment((Qt.AlignmentFlag.AlignLeft if left_check else Qt.AlignmentFlag.AlignRight)
                                  | Qt.AlignmentFlag.AlignVCenter)
                if color:
                    cell.setStyleSheet(f"color: {color};")
                right.addWidget(cell)
            layout.addLayout(right)
            return
        right = QHBoxLayout()
        right.setSpacing(8)              # hint and ✓ sit closer than text and hint
        if hint and (check_column or not checked):
            right.addWidget(dim_label(hint))
        if (checked or check_column) and not left_check:
            check = QLabel("✓" if checked else "")
            if check_column:
                check.setFixedWidth(10)
            right.addWidget(check)
        layout.addLayout(right)

    @staticmethod
    def _remove_button(text: str, callback) -> QPushButton:
        remove = button("×", tooltip="Remove from Open Recent")
        remove.setObjectName("RecentRemove")
        remove.setAccessibleName(f"Remove {text} from Open Recent")
        remove.setFixedSize(20, 20)
        remove.clicked.connect(callback)
        return remove

    def set_recent_shortcut(self, text: str) -> None:
        self._recent_shortcut.setText(text)

    def set_hot(self, hot: bool) -> None:
        if hasattr(self, "_recent_remove"):
            self._recent_remove.setVisible(hot)
            self._recent_trailing.setCurrentIndex(int(hot))
        self.update()

    # Highlight = the menu's "hot" row, set by a cursor poll (_MenuHover): Qt's hover,
    # leave and activeAction go stale once submenus open and grab the mouse (#12).
    def paintEvent(self, event):
        if self.enabled and getattr(self.menu, "_hot_row", None) is self:
            with QPainter(self) as painter:
                painter.fillRect(self.rect(), QColor(theme.BUTTON_HOVER))

    def mouseReleaseEvent(self, event):
        if self.submenu:
            return                               # Qt opens the submenu on hover
        if self.enabled and event.button() == Qt.MouseButton.LeftButton:
            if self.menu.property("exportChoices"):
                self.menu.setProperty("pickedChoice", True)
            self.menu.close()
            if self.root is not None:
                self.root.close()
            if self.callback:
                QTimer.singleShot(0, self.callback)


class _DropDownMenu(QMenu):
    def __init__(self, parent, trigger):
        super().__init__(parent)
        self._trigger = trigger
        self.export_target: QPushButton | None = None
        self._export_pressed = False

    def _over_export(self, point: QPoint) -> bool:
        target = self.export_target
        return (target is not None and target.isVisible() and target.isEnabled()
                and target.rect().contains(target.mapFromGlobal(point)))

    def mousePressEvent(self, event) -> None:
        global_pos = event.globalPosition().toPoint()
        if event.button() == Qt.MouseButton.LeftButton and self._over_export(global_pos):
            self._export_pressed = True
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
            event.accept()
            return
        point = self._trigger.mapFromGlobal(global_pos)
        if (event.button() == Qt.MouseButton.LeftButton
                and self._trigger.rect().contains(point)):
            # Qt would otherwise send the dismissing click back to the button.
            self.setAttribute(Qt.WidgetAttribute.WA_NoMouseReplay)
            event.accept()
            self.close()
            return
        super().mousePressEvent(event)

    def mouseReleaseEvent(self, event) -> None:
        if self._export_pressed and event.button() == Qt.MouseButton.LeftButton:
            self._export_pressed = False
            activate = self._over_export(event.globalPosition().toPoint())
            target = self.export_target
            event.accept()
            self.close()  # Apply pending W before invoking Export.
            if activate and target is not None:
                QTimer.singleShot(0, target, target.click)
            return
        super().mouseReleaseEvent(event)


class _MenuHover:
    """Exactly one lit row per menu: the enabled row under the cursor; with the cursor
    elsewhere — the row whose submenu is open; otherwise none. Polled while shown."""

    def __init__(self, menu: QMenu):
        self.menu = menu
        self.timer = QTimer(menu)
        self.timer.setInterval(30)
        self.timer.timeout.connect(self.tick)
        menu.aboutToShow.connect(self._start)
        menu.aboutToHide.connect(self._stop)
        menu._hot_row = None

    def _start(self):
        self.timer.start()

    def _stop(self):
        self.timer.stop()
        self._set(None)

    def tick(self):
        pos = QCursor.pos()
        hot = None
        open_owner = None
        for row in self.menu.findChildren(MenuRow):
            if row.menu is not self.menu or not row.isVisible():
                continue
            if row.enabled and row.rect().contains(row.mapFromGlobal(pos)):
                hot = row
            sub = getattr(row, "sub_menu", None)
            if sub is not None and sub.isVisible():
                open_owner = row
        self._set(hot or open_owner)

    def _set(self, row):
        old = getattr(self.menu, "_hot_row", None)
        if old is row:
            return
        self.menu._hot_row = row
        if old is not None:
            old.set_hot(False)
        if row is not None:
            row.set_hot(True)


def _new_menu(window: QWidget, *, trigger: QPushButton | None = None, root: QMenu | None = None) -> QMenu:
    menu = _DropDownMenu(window, trigger) if trigger is not None else QMenu(window)
    if root is not None:
        # Submenus share the window as their Qt parent, but live only as long as the root.
        root.destroyed.connect(menu.deleteLater)
    menu.setObjectName("V2DropDown")
    menu.setWindowFlags(menu.windowFlags() | Qt.WindowType.FramelessWindowHint
                        | Qt.WindowType.NoDropShadowWindowHint)
    menu.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground)
    menu._hover = _MenuHover(menu)
    return menu


def _menu_header(menu: QMenu, text: str) -> None:
    header = QWidgetAction(menu)
    label = dim_label(text)
    label.setParent(menu)
    label.setContentsMargins(11, 4, 11, 2)
    header.setDefaultWidget(label)
    menu.addAction(header)


def _menu_choice(menu: QMenu, text: str, checked: bool, callback, enabled: bool = True,
                 hint: str = "", check_column: bool = False, root: QMenu | None = None) -> None:
    action = QWidgetAction(menu)
    action.setDefaultWidget(MenuRow(menu, text, hint, enabled, checked=checked,
                                    callback=callback, check_column=check_column, root=root))
    menu.addAction(action)


def show_menu(window: MainWindow, pos: QPoint) -> None:
    menu = _new_menu(window)
    menu.setProperty("compactMenu", True)
    loaded = window.info is not None and window.worker is None

    def row(key: str, enabled: bool = True, title: str = ""):
        default_title, shortcut = MENU_SHORTCUTS[key]
        title = title or default_title
        action = QWidgetAction(menu)
        action.setDefaultWidget(MenuRow(menu, title, display_key(shortcut), enabled,
                                        callback=window._menu_handlers[key]))
        menu.addAction(action)

    def submenu_row(title: str, hint: str, sub: QMenu, enabled: bool = True):
        action = QWidgetAction(menu)
        menu_row = MenuRow(menu, title, hint, enabled, submenu=True)
        action.setDefaultWidget(menu_row)
        action.setEnabled(enabled)
        if enabled:
            action.setMenu(sub)
            menu_row.sub_menu = sub
        menu.addAction(action)

    row("hotkeys")
    row("settings")
    menu.addSeparator()
    row("open", window.worker is None)
    row("copy_frame", window.info is not None)
    row("export", loaded)                                               # T42
    row("export_to", loaded)
    menu.addSeparator()                                                 # T29
    _menu_header(menu, "View")
    row("fit", window.info is not None, title="Fit Video")
    row("actual_size", window.info is not None)
    row("fit_window", window.info is not None and not window._fullscreen, title="Fit Window")
    # Toggles name what a click will do (Fullscreen ↔ Exit Fullscreen) — no checkmarks
    _menu_choice(menu, "Exit Fullscreen" if window._fullscreen else "Fullscreen", False,
                 window.toggle_fullscreen, hint=window._key_text("fullscreen"))
    # T27: names say what a click does
    row("hide_ui", title="Show UI" if window._ui_mode == "hidden" else "Hide UI")
    row("pin", title="Unpin" if window._pinned() else "Pin on Top")      # T45
    if window.info is not None and (window.info.audio or window.info.subtitles):
        # T40a: tracks in submenus (films can carry 20 subtitle tracks); the row shows
        # the current choice. Each row only when the file has such tracks (no sound —
        # no Audio Track and no Mute, as with Subtitles).
        idle = window.worker is None
        menu.addSeparator()
        if window.info.audio:
            audio = _new_menu(window, root=menu)
            audio.setProperty("compactMenu", True)
            tracks: list[AudioTrack | None] = [*window.info.audio, None]
            for track in tracks:
                _menu_choice(audio, track.label() if track else "None",
                             track == window.audio, lambda t=track: window.set_audio(t),
                             idle, root=menu)
            submenu_row("Audio Track", _short_track(window.audio), audio)
            # T111: names what a click does (principle 10), key follows remapping
            _menu_choice(menu, "Unmute" if window._muted else "Mute", False,
                         window.toggle_mute, hint=window._key_text("mute"))
        if window.info.subtitles:
            subs_menu = _new_menu(window, root=menu)
            subs_menu.setProperty("compactMenu", True)
            subs: list[SubtitleTrack | None] = [None, *window.info.subtitles]
            for sub in subs:
                _menu_choice(subs_menu, sub.label() if sub else "None",
                             sub == window.subtitle, lambda s=sub: window.set_subtitle(s),
                             idle, root=menu)
            submenu_row("Subtitles", _short_track(window.subtitle), subs_menu)
    menu.addSeparator()
    row("quit")
    menu.setFixedWidth(200)
    menu.aboutToHide.connect(menu.deleteLater)
    screen = QApplication.screenAt(pos) or window.screen()
    height = menu.sizeHint().height()
    bounds = screen.availableGeometry()
    if pos.y() + height > bounds.bottom() and pos.y() - height >= bounds.top():
        pos = QPoint(pos.x(), pos.y() - height)
    menu.popup(pos)


def recent_menu(window: MainWindow, *, trigger: QPushButton | None, make_tooltip, make_icon) -> QMenu:
    """Use the window's shared tooltip and icon widgets without importing the window."""
    sub = _new_menu(window, trigger=trigger)
    # The popup must own the hint. On Windows a hint owned by the
    # main window can raise that window over a still-active menu.
    sub._recent_tooltip = make_tooltip(sub)

    def show_folder(path: Path) -> None:
        sub.close()
        window._reveal_file(path)

    def folder_button(path: Path) -> QPushButton:
        control = button()
        control.setObjectName("RecentFolder")
        control.setAccessibleName("Show in Folder")
        layout = QHBoxLayout(control)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(6)
        layout.addStretch()
        label = QLabel("Show in Folder", control)
        label.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
        layout.addWidget(label)
        layout.addWidget(make_icon(control, "folder", QSize(15, 16)))
        control.setMinimumWidth(layout.minimumSize().width())
        control.clicked.connect(lambda: show_folder(path))
        return control

    metrics = QFontMetrics(window.font())
    shortcut = display_key(MENU_SHORTCUTS["open_recent"][1])
    columns = (190, min(245, max(120, window.width() - 370)))
    actions: dict[Path, QWidgetAction] = {}

    def remove(path: Path) -> None:
        action = actions.pop(path, None)
        if action is None:
            return
        window.config.remove_recent(str(path))
        sub._recent_tooltip.dismiss()
        sub._hover._set(None)
        items = window._recent()
        if not items:
            sub.close()
        sub.removeAction(action)
        action.deleteLater()
        if items:
            for i, remaining in enumerate(items):
                if remaining not in actions:
                    add_row(remaining, shortcut if i == 0 else "")
            actions[items[0]].defaultWidget().set_recent_shortcut(shortcut)
            sub.resize(sub.sizeHint())
            sub._hover.tick()
        window._sync_window_recents()

    def queue_remove(path: Path) -> None:
        QTimer.singleShot(0, sub, lambda: remove(path))

    def add_row(path: Path, hint: str) -> None:
        folder = metrics.elidedText(str(path.parent), Qt.TextElideMode.ElideMiddle, columns[1])
        name = metrics.elidedText(path.name, Qt.TextElideMode.ElideMiddle, columns[0])
        action = QWidgetAction(sub)
        row = MenuRow(sub, name, hint,
                      callback=lambda: window.open_recent(path),
                      sub=folder,
                      remove_callback=lambda: queue_remove(path),
                      recent_columns=columns, folder_button=folder_button(path))
        action.setDefaultWidget(row)
        row.setToolTip(str(path))
        actions[path] = action
        sub.addAction(action)

    for i, path in enumerate(window._recent()):
        add_row(path, shortcut if i == 0 else "")
    return sub


def show_format_menu(window: MainWindow, formats: tuple[str, ...]) -> None:
    menu = _new_menu(window, trigger=window.format_button)
    menu.setProperty("exportChoices", True)
    idle = window.worker is None
    reencode = window._needs_reencode()
    for fmt in formats:
        blocked = fmt == "copy" and reencode and not window._prores_original()
        label = "Original" if fmt == "copy" else fmt.upper()
        _menu_choice(menu, label, fmt == window.fmt, lambda f=fmt: window.set_format(f),
                     idle and not blocked, check_column=True)
    _exec_export_menu(menu, window.format_button)


def show_scale_menu(window: MainWindow, format_scale: Callable[[float], str]) -> None:
    """Keep the resolution and shortcut columns aligned across scale choices."""
    menu = _new_menu(window, trigger=window.scale_button)
    menu.setProperty("exportChoices", True)
    keys = {value: display_key(window.config.hotkey(action_id))
            for action_id, value in SCALE_HOTKEYS.items()
            if window.config.hotkey(action_id)}
    sizes = {value: window._output_size(value) for value in SCALES}
    res_text = {v: f"{s[0]}×{s[1]}" if s else "" for v, s in sizes.items()}
    metrics = QFontMetrics(window.font())
    res_width = max((metrics.horizontalAdvance(t) for t in res_text.values()), default=0)
    key_width = max((metrics.horizontalAdvance(k) for k in keys.values()), default=0)
    res_width = max(res_width, metrics.horizontalAdvance("0000×0000") + 12)
    for value in SCALES:
        cells = [(res_text[value], res_width, theme.DIM, 0)]
        if key_width:
            cells.append((keys.get(value, ""), key_width, theme.HOTKEY_DIM, 14))
        action = QWidgetAction(menu)
        action.setDefaultWidget(MenuRow(
            menu, format_scale(value), checked=window._scale_width is None and value == window.scale,
            enabled=window.worker is None, callback=lambda v=value: window.set_scale(v), cells=cells))
        menu.addAction(action)
    menu.export_target = window.export_button
    window._add_custom_scale_row(menu, res_width, key_width)
    _exec_export_menu(menu, window.scale_button)


def add_custom_scale_row(window: MainWindow, menu: QMenu, resolution_width: int, key_width: int) -> None:
    row = QWidget(menu)
    layout = QHBoxLayout(row)
    layout.setContentsMargins(8, 3, 12, 3)
    layout.setSpacing(6)
    mark = dim_label("✓" if window._scale_width is not None else "")
    mark.setFixedWidth(12)
    layout.addWidget(mark)
    choose_width = button("W")
    choose_width.setObjectName("CustomScaleChoice")
    choose_width.setAccessibleName("Use custom export width")
    layout.addWidget(choose_width, 1)

    # Extend the pill left by the additional padding, keeping its text in the column.
    column_width = resolution_width + 5
    field = Field("", column_width, row)
    field.setProperty("customScale", True)
    field.scrub_while_editing = True
    field.layout().setContentsMargins(6, 0, 6, 0)
    field.layout().setSpacing(0)
    width = field.edit
    width.setObjectName("CustomScaleWidth")
    width.setAccessibleName("Export width in pixels")
    width.setToolTip("Width in pixels. Enter applies. Use the wheel, arrow keys or middle drag to adjust.")
    actual_size = window._output_size(1.0)
    max_width = actual_size[0] if actual_size else 1
    validator = QIntValidator(1, 2147483647, width)
    locale = validator.locale()
    locale.setNumberOptions(QLocale.NumberOption.RejectGroupSeparator)
    validator.setLocale(locale)
    width.setValidator(validator)
    width.setMaxLength(10)
    width.setAlignment(Qt.AlignmentFlag.AlignLeft | Qt.AlignmentFlag.AlignVCenter)
    if sys.platform == "darwin":
        # Match the adjacent QLabel baseline. At 1x Cocoa rounds the
        # line edit's vertical center down by one pixel for an even box.
        width.setFixedHeight(field.height() - int(window.devicePixelRatioF() < 1.5))
    height = dim_label("")
    height.setStyleSheet("color: #949494;")
    height.setCursor(Qt.CursorShape.SizeHorCursor)
    height.installEventFilter(field)
    field.layout().addWidget(height)
    slot = QWidget(row)
    slot.setFixedWidth(column_width)
    slot_layout = QHBoxLayout(slot)
    slot_layout.setContentsMargins(0, 0, 0, 0)
    slot_layout.addWidget(field)
    slot_layout.addStretch()
    right = QHBoxLayout()
    right.setSpacing(0)
    right.addWidget(slot)
    if key_width:
        right.addSpacing(key_width + 14)
    layout.addLayout(right)
    row.setEnabled(window._editable())

    def update(text: str) -> None:
        size = window._custom_output_size(min(int(text), max_width)) if width.hasAcceptableInput() else None
        height.setText(f"×{size[1]}" if size else "×—")
        height_width = height.sizeHint().width()
        edit_width = width.fontMetrics().horizontalAdvance(text or "0") + 3
        width.setFixedWidth(min(max(12, column_width - 12 - height_width), edit_width))
        field.setFixedWidth(min(column_width, width.width() + height_width + 12))
        height.setToolTip(f"Output: {size[0]} × {size[1]} px" if size else "")

    size = window._output_size(window.scale)
    start = window._scale_width or window.config.custom_width() or (size[0] if size else None)
    value = min(start, max_width) if start is not None else 1
    width.textChanged.connect(update)
    field.setText(str(value) if start is not None else "")
    pending_text: str | None = None

    def remember_edit(text: str) -> None:
        nonlocal pending_text
        pending_text = text

    width.textEdited.connect(remember_edit)

    def stage(text: str) -> None:
        nonlocal value
        valid = width.hasAcceptableInput()
        field.set_error(not valid)
        if valid:
            value = min(int(text), max_width)
            field.setText(str(value))

    def apply(steps: int, coarse: bool) -> None:
        nonlocal value, pending_text
        pending_text = None
        previous = value
        value = max(1, min(max_width, value + steps * (10 if coarse else 1)))
        text = str(value)
        field.setText(text)
        width.setText(text)
        preferred = window._scale_width or window.config.custom_width()
        retain = value == previous and preferred is not None and min(preferred, max_width) == value
        window.set_scale(1.0, width=preferred if retain else value)
        mark.setText("✓")
        for action in menu.actions():
            item = action.defaultWidget()
            if isinstance(item, MenuRow):
                item.choice_mark.clear()

    def commit(text: str) -> bool:
        if validator.validate(text, len(text))[0] != QIntValidator.State.Acceptable:
            return False
        requested = int(text)
        preferred = window._scale_width or window.config.custom_width()
        if preferred is not None and requested == min(preferred, max_width):
            requested = preferred
        window.set_scale(1.0, width=requested)
        return True

    def confirm() -> None:
        nonlocal pending_text
        if commit(width.text()):
            pending_text = None
            menu.close()

    def cancel() -> None:
        nonlocal pending_text
        pending_text = None
        menu.close()

    def finish() -> None:
        field.cancel_mouse_scrub()
        if pending_text is not None and not menu.property("pickedChoice"):
            commit(pending_text)

    field.committed.connect(stage)
    field.nudged.connect(apply)
    choose_width.clicked.connect(confirm)
    width.returnPressed.connect(confirm)
    width.escaped.connect(cancel)
    menu.aboutToHide.connect(finish)
    action = QWidgetAction(menu)
    action.setDefaultWidget(row)
    menu.addAction(action)


def _exec_export_menu(menu: QMenu, trigger: QPushButton) -> None:
    menu.setMinimumWidth(trigger.width())
    height = menu.sizeHint().height()
    theme.set_flag(trigger, "popupOpen", True)
    try:
        option = QStyleOptionButton()
        trigger.initStyleOption(option)
        content = trigger.style().subElementRect(QStyle.SubElement.SE_PushButtonContents, option, trigger)
        action = menu.actions()[0]
        row = action.defaultWidget()
        action_rect = menu.actionGeometry(action)
        row.layout().activate()
        x = content.left() - action_rect.left() - row.choice_label.x()
        menu.exec(trigger.mapToGlobal(QPoint(x, -height - theme.HGAP)))
    finally:
        theme.set_flag(trigger, "popupOpen", False)
        menu.deleteLater()


def show_error(parent: QWidget, title: str, text: str) -> None:
    box = QMessageBox(QMessageBox.Icon.NoIcon, title, text, QMessageBox.StandardButton.Ok, parent)
    box.setTextFormat(Qt.TextFormat.PlainText)
    box.setTextInteractionFlags(
        Qt.TextInteractionFlag.TextSelectableByMouse
        | Qt.TextInteractionFlag.TextSelectableByKeyboard
    )
    for label in box.findChildren(QLabel):
        label.setWordWrap(True)
    box.exec()
