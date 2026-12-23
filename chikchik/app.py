from __future__ import annotations

from . import startup_log  # noqa: I001 — first: T55a timestamps start here

startup_log.mark("python: app.py started")   # F build 4: frozen app may start the log earlier

import locale
import os
import sys
from pathlib import Path

from . import gl_warm  # noqa: I001 — E2 (A): before PySide6, so the warm-up overlaps the imports
from . import mac_warm
from .video_backend import USE_D3D11, USE_IOSURFACE

# E4: desktop OpenGL straight away — skips Qt's GPU blacklist probe (bench: native window
# −6 ms, window −10…−20 ms). Set QT_OPENGL=angle / software by hand to override.
os.environ.setdefault("QT_OPENGL", "desktop")

gl_warm.start()
mac_warm.start()
if startup_log.ENABLED:          # which hidden switches this run had (bench variants)
    _switches = " ".join(f"{k}={v}" for k, v in sorted(os.environ.items())
                         if (k.startswith("QTC_") and k != "QTC_STARTUP_LOG")
                         or k == "QT_OPENGL")
    startup_log.mark(f"env: {_switches or '-'}")

from PySide6.QtCore import QEvent, Qt, QTimer
from PySide6.QtGui import QSurfaceFormat
from PySide6.QtWidgets import QApplication, QMessageBox

from .version import VERSION

startup_log.mark("python: PySide6 imported")
startup_log.cpu("PySide6 imported")


class MacApplication(QApplication):
    """Queue Finder requests until the player and any CLI file are ready."""

    def __init__(self, arguments):
        self._pending_files = []
        self._player = None
        self._opening = False
        super().__init__(arguments)

    def event(self, event):
        if event.type() == QEvent.Type.FileOpen and event.file():
            file_path = Path(event.file())
            if startup_log.ENABLED:
                startup_log.mark(f"Finder: FileOpen ({file_path.name})", once=True)
            self._pending_files.append(file_path)
            self._drain_files()
            return True
        return super().event(event)

    def take_initial_file(self) -> Path | None:
        if not self._pending_files:
            self.processEvents()
        return self._pending_files.pop(0) if self._pending_files else None

    def bind_player(self, window):
        self._player = window
        self._drain_files()

    def _drain_files(self):
        window = self._player
        if window is None or self._opening:
            return
        self._opening = True
        try:
            while self._pending_files:
                path = self._pending_files.pop(0)
                if window.source is None and window.worker is None:
                    window.open_path(path)
                else:
                    self._new_instance(path)
        finally:
            self._opening = False

    def _new_instance(self, path):
        from PySide6.QtCore import QProcess

        # Use the exact running bundle, even with several versions installed.
        # --args passes the path via argv rather than another Finder event.
        if getattr(sys, "frozen", False):
            bundle = Path(sys.executable).parents[2]
            program = "/usr/bin/open"
            args = ["-n", "-a", str(bundle), "--args", str(path)]
        else:
            program = sys.executable
            args = [str(Path(__file__).resolve().parents[1] / "app.py"), str(path)]
        started, _ = QProcess.startDetached(program, args)
        if not started:
            QMessageBox.warning(self._player, "ChikChik!", f"Could not open a new window for {path.name}.")


def install_qt_trace() -> None:
    """E4 (T95, QTC_GL_TRACE=1): Qt's OpenGL / window debug messages with timestamps into
    the startup log — what winId and the GL context creation spend their time on."""
    from PySide6.QtCore import QLoggingCategory, qInstallMessageHandler

    def handler(_mode, context, message) -> None:
        category = context.category or "qt"
        if category.startswith("qt.qpa"):
            startup_log.trace(category, message)
        else:
            sys.stderr.write(message + "\n")

    QLoggingCategory.setFilterRules("qt.qpa.gl=true\nqt.qpa.window=true")
    qInstallMessageHandler(handler)
    startup_log.on_finish(lambda: QLoggingCategory.setFilterRules(
        "qt.qpa.gl=false\nqt.qpa.window=false"))

BASE_DIR = Path(__file__).resolve().parent.parent
_DLL_DIRECTORY_HANDLES = []


def prepare_mpv_dll() -> None:
    """Add the folder with mpv-2.dll to the DLL search path before importing mpv."""
    candidates = [BASE_DIR]
    if getattr(sys, "frozen", False):
        candidates.insert(0, Path(sys.executable).resolve().parent)
        bundle_dir = getattr(sys, "_MEIPASS", None)
        if bundle_dir:
            candidates.insert(0, Path(bundle_dir))

    for directory in candidates:
        if not directory.is_dir():
            continue
        if not any((directory / n).exists() for n in ("mpv-2.dll", "libmpv-2.dll", "mpv-1.dll")):
            continue
        os.environ["PATH"] = str(directory) + os.pathsep + os.environ.get("PATH", "")
        if os.name == "nt" and hasattr(os, "add_dll_directory"):
            try:
                _DLL_DIRECTORY_HANDLES.append(os.add_dll_directory(str(directory)))
            except OSError:
                pass
        break


def main() -> int:
    prepare_mpv_dll()
    startup_log.mark("mpv dll path ready")

    # ChikChik.exe [--gif] [video]   (--gif: "Trim / Crop → GIF" context menu item)
    args = [a for a in sys.argv[1:] if a.strip()]
    gif = "--gif" in args
    paths = [a for a in args if a != "--gif"]
    # E2 (55c): ffprobe runs in a thread while Qt and the window start up.
    probe = None
    preload = None
    if paths:
        from .backend import Probe

        probe = Probe(Path(paths[0]))
        startup_log.mark("ffprobe thread started")
        preload = probe.path                  # T96: sequences too (frame list from the probe thread)

    if startup_log.TRACE:
        install_qt_trace()
    if USE_D3D11:
        if os.environ.get("QTC_NO_NATIVE_SIBLINGS", "").strip() != "0":
            QApplication.setAttribute(Qt.ApplicationAttribute.AA_DontCreateNativeWidgetSiblings)
    else:
        fmt = QSurfaceFormat.defaultFormat()
        fmt.setSwapInterval(1)
        QSurfaceFormat.setDefaultFormat(fmt)
        QApplication.setAttribute(Qt.ApplicationAttribute.AA_ShareOpenGLContexts)

    app = MacApplication(sys.argv) if sys.platform == "darwin" else QApplication(sys.argv)
    if sys.platform == "darwin":
        from .mac_relative_drag import install
        install(app)
        startup_log.mark("mac: relative_drag installed")
    app.setApplicationName("ChikChik")
    app.setOrganizationName("ChikChik")
    app.setApplicationVersion(VERSION)
    # B2-2b: tooltips appear at once — no slide-down / fade (it flickered)
    app.setEffectEnabled(Qt.UIEffect.UI_AnimateTooltip, False)
    app.setEffectEnabled(Qt.UIEffect.UI_FadeTooltip, False)
    locale.setlocale(locale.LC_NUMERIC, "C")   # required by libmpv
    startup_log.mark("QApplication created")
    startup_log.cpu("QApplication created")

    # Cocoa can deliver the initial file on the next event pass. Let it
    # start dispatching while there is no window to re-enter.
    finder_launch = isinstance(app, MacApplication) and not paths
    if finder_launch:
        app.processEvents()
        startup_log.mark("Finder: processEvents pass 1")

    from . import theme

    theme.load_fonts(app)
    startup_log.mark("theme: fonts loaded")
    app.setStyleSheet(theme.stylesheet())
    # Keep the bundle ICNS in the Dock instead of replacing it with the Windows ICO.
    if sys.platform != "darwin" or not getattr(sys, "frozen", False):
        app.setWindowIcon(theme.app_icon())
    startup_log.mark("theme: fonts, stylesheet, icon")

    from .backend import executable

    missing = []
    for name in ("ffmpeg", "ffprobe"):
        try:
            executable(name)
        except RuntimeError:
            missing.append(name)
    startup_log.mark("ffmpeg/ffprobe found")
    if missing:
        QMessageBox.critical(
            None, "ChikChik!",
            "Not found: " + ", ".join(missing) + "\n\nReinstall ChikChik!, or put FFmpeg "
            "into the ffmpeg folder next to the program, or add it to PATH.",
        )
        return 1

    if finder_launch:
        # One more non-blocking pass after setup. Late arrivals still go
        # through bind_player. Only the first file follows the CLI preload.
        path = app.take_initial_file()
        if startup_log.ENABLED:
            startup_log.mark(f"Finder: take_initial_file ({'hit' if path is not None else 'none'})")
        if path is not None:
            from .backend import Probe

            paths.append(str(path))
            probe = Probe(path)
            preload = probe.path
            startup_log.mark("Finder: ffprobe thread started")

    try:
        from .main_window import MainWindow

        startup_log.mark("main_window imported")
        window = MainWindow(preload=preload, probe=probe)
        startup_log.mark("MainWindow created")
    except Exception as exc:
        detail = str(exc)
        if sys.platform == "win32":
            detail += ("\n\nPut mpv-2.dll (or libmpv-2.dll) next to app.py, "
                       "or reinstall ChikChik!.\nPython and the DLL must both be 64-bit.")
        QMessageBox.critical(None, "ChikChik! — startup error", detail)
        return 1

    # T38: show the window only after its first frame is drawn (no light flash).
    theme.cloak(window, True)
    uncloaked = False
    # Only gate the initial file. Keep the native show/focus sequence intact
    # and let late Finder events use the already visible empty window.
    wait_for_surface = (USE_IOSURFACE and probe is not None
                        and os.environ.get("QTC_MAC_M5", "").strip() != "0")
    if wait_for_surface:
        window.setWindowOpacity(0.0)

    flush = os.environ.get("QTC_UNCLOAK_FLUSH") == "1"     # E3 (T91) experiment, default off

    def uncloak(source: str = "first frame swapped") -> None:
        nonlocal uncloaked
        if not uncloaked:
            uncloaked = True
            window.prepare_window_reveal()
            if USE_D3D11 or flush:      # T91: wait until DWM has composed the swapped frame (≤ 1 vsync)
                theme.dwm_flush()
                startup_log.mark("DwmFlush before uncloak")
            if wait_for_surface:
                window.setWindowOpacity(1.0)
            theme.cloak(window, False)
            if sys.platform == "win32":
                from . import win_frame

                if win_frame.ensure_startup_foreground(window):
                    startup_log.mark("window foreground restored from Shell")
            startup_log.mark(f"window uncloaked ({source})")
            if paths or not USE_D3D11:
                gl_warm.release()
            if not paths:
                mac_warm.release()
                startup_log.finish("done: no file")
            elif sys.platform == "darwin":
                QTimer.singleShot(1500, mac_warm.release)

    def uncloak_timer() -> None:
        if wait_for_surface and not window.isVisible():
            return
        if not uncloaked:
            startup_log.mark("uncloak by 1 s safety timer (no frame yet)")
        uncloak("1 s safety timer")

    if USE_D3D11:
        # The video widget paints inside Qt's backing-store update. Wait until
        # that event returns and the complete window has been flushed to DWM.
        def show_initial_surface():
            video = window.video
            if not video._ready:
                return
            if paths and video.has_video and not video._first_frame_ready:
                return
            uncloak("Qt backing store flushed")

        window.video.surface_ready.connect(show_initial_surface, Qt.QueuedConnection)
        if paths:
            window.video.first_frame_ready.connect(show_initial_surface, Qt.QueuedConnection)
        else:
            # Keep the warm D3D11 device alive until the first video actually loads into
            # the empty window so mpv doesn't have to re-initialize the driver on drop/Ctrl+Shift+O.
            window.video.first_frame_ready.connect(gl_warm.release, Qt.QueuedConnection)
        if startup_log.ENABLED and paths:
            def finish_native_trace():
                if uncloaked and window.video._startup_restart:
                    startup_log.finish("D3D11: window shown and mpv ready (screen timed externally)")

            window.video.surface_ready.connect(finish_native_trace, Qt.QueuedConnection)
            window.video.first_frame_ready.connect(finish_native_trace, Qt.QueuedConnection)
    elif USE_IOSURFACE:
        if not wait_for_surface:
            QTimer.singleShot(0, window, lambda: uncloak("IOSurface window shown"))
    else:
        window.video.frameSwapped.connect(lambda: uncloak())
    QTimer.singleShot(1000, window, uncloak_timer)    # safety net if no frame arrives
    window.show()
    startup_log.mark("window.show()")
    startup_log.cpu("window.show()")
    if paths:
        # open_path already joins the probe. Bound the transparent part of
        # that same wait, since the GUI timer cannot run during a join.
        if wait_for_surface and not probe.ready_within(0.2):
            uncloak("slow or failed probe")
        window.open_path(Path(paths[0]), probe=probe)
        startup_log.mark("open_path returned")
    if wait_for_surface and not uncloaked:
        from PySide6.QtCore import QObject

        # A preloaded surface can beat Qt's first paint. Start checking after
        # the backing-store pass has returned, including the child controls.
        class FirstPaint(QObject):
            def eventFilter(self, obj, event):
                if event.type() == QEvent.Type.Paint:
                    obj.removeEventFilter(self)
                    self.deleteLater()
                    QTimer.singleShot(0, window, reveal_surface)
                return False

        # A black opening frame is valid. Stop polling on reveal or timeout.
        def reveal_surface():
            if uncloaked or not window.isVisible():
                return
            if not window.video.has_video:
                uncloak("no video")
            # Cocoa can still be laying out a 640×480 central widget at first paint.
            elif (window.centralWidget().size() == window.contentsRect().size()
                  and window.video.startup_frame_ready()):
                uncloak("IOSurface frame ready")
            else:
                QTimer.singleShot(4, window, reveal_surface)

        first_paint = FirstPaint(window)
        window.installEventFilter(first_paint)
        window.update()
    if isinstance(app, MacApplication):
        app.bind_player(window)
    if gif:          # after open_path: it sets the default format (T25)
        window.set_format("gif")
    if startup_log.ENABLED:
        QTimer.singleShot(0, lambda: startup_log.mark("event loop running"))
        QTimer.singleShot(15000, lambda: startup_log.finish("gave up: 15 s without a video frame"))
    try:
        return app.exec()
    finally:
        gl_warm.release()
        mac_warm.release()
        if USE_D3D11:
            import shiboken6
            player = window.video.player
            try:
                window.video.close_composition()
            finally:
                try:
                    shiboken6.delete(app)
                finally:
                    player.terminate()


if __name__ == "__main__":
    raise SystemExit(main())
