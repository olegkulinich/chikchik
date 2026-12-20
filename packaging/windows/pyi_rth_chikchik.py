"""F build 4 + W2 (pre-Python boot): PyInstaller runtime hook, passed by build.bat.

Custom runtime hooks run before PyInstaller's own ones, and `pyi_rth_pyside6` imports
PySide6.QtCore (Qt6Core.dll + shiboken) before app.py starts. Starting the startup log,
GPU warm-up and initial `ffprobe` here lets both overlap QtCore loading (before: they
started only after QtCore). `gl_warm.start()` is idempotent; `app.py` calls it again.

Hidden switches:
  QTC_EARLY_WARM=0  — skip early GPU warm-up (starts in app.py instead)
  QTC_EARLY_PROBE=0 — skip early ffprobe (starts in app.py's Probe thread instead)
Not used when running from source (python app.py).
"""
import os

_early_warm = os.environ.get("QTC_EARLY_WARM", "").strip() != "0"
_early_probe = os.environ.get("QTC_EARLY_PROBE", "").strip() != "0"

if _early_warm or _early_probe:
    from chikchik import startup_log

    if _early_warm:
        os.environ.setdefault("QT_OPENGL", "desktop")   # same default as app.py
        startup_log.mark("boot: runtime hook (early warm)")
        from chikchik import gl_warm

        gl_warm.start()
    if _early_probe:
        from chikchik import early_probe

        early_probe.start()
