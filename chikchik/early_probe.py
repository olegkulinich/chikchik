"""Early background ffprobe started from the Windows PyInstaller runtime hook (W2).

Runs before PyInstaller's `pyi_rth_pyside6` imports QtCore so `ffprobe` overlaps Qt
loading and finishes ~100 ms sooner, keeping T97 per-file decoder hits ahead of preload.

No Qt imports: `packaging/windows/pyi_rth_chikchik.py` imports this before PySide6.
Hidden switch: `QTC_EARLY_PROBE=0` disables the early start (falls back to `backend.Probe`).
"""
from __future__ import annotations

import os
import sys
import threading
from pathlib import Path

from . import startup_log

SEQUENCE_EXTENSIONS = (".png", ".jpg", ".jpeg")

_INVALID_FILE_ATTRIBUTES = 0xFFFFFFFF
# FILE_ATTRIBUTE_OFFLINE | FILE_ATTRIBUTE_RECALL_ON_OPEN | FILE_ATTRIBUTE_RECALL_ON_DATA_ACCESS
_CLOUD_PLACEHOLDER_MASK = 0x00441000
_get_file_attributes = None

_lock = threading.Lock()
_started = False
_target_key: str | None = None
_target_is_image = False
_probe_cloud = False
_active_proc = None
_cancelled = False

_seq_done = threading.Event()
_seq_consumed = False
_seq_result: tuple | None = None
_seq_error: BaseException | None = None

_probe_done = threading.Event()
_probe_consumed = False
_probe_key: str | None = None
_probe_kind: str | None = None
_probe_result = None
_probe_error: BaseException | None = None


def _norm_path(path: Path) -> str:
    return os.path.normcase(os.path.abspath(path))


def is_cloud_placeholder(path: Path | str) -> bool:
    """Return True for Windows online-only cloud placeholders (Dropbox, OneDrive).

    Uses GetFileAttributesW so reading the file flags never triggers CFAPI hydration.
    """
    if sys.platform != "win32":
        return False
    global _get_file_attributes
    if _get_file_attributes is None:
        import ctypes

        fn = ctypes.windll.kernel32.GetFileAttributesW
        fn.argtypes = [ctypes.c_wchar_p]
        fn.restype = ctypes.c_uint32
        _get_file_attributes = fn
    raw = str(path)
    try:
        attrs = _get_file_attributes(raw)
        if attrs == _INVALID_FILE_ATTRIBUTES and len(raw) >= 248 and not raw.startswith("\\\\?\\"):
            full = os.path.abspath(raw)
            extended = ("\\\\?\\UNC\\" + full[2:]) if full.startswith("\\\\") else ("\\\\?\\" + full)
            attrs = _get_file_attributes(extended)
    except Exception:
        return False
    return attrs != _INVALID_FILE_ATTRIBUTES and bool(attrs & _CLOUD_PLACEHOLDER_MASK)


def _find_ffprobe() -> str | None:
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            dirs.append(Path(bundle))
    dirs.append(Path(__file__).resolve().parent.parent)
    for directory in dirs:
        candidate = directory / "ffmpeg" / "ffprobe.exe"
        if candidate.is_file():
            return str(candidate)
    import shutil

    return shutil.which("ffprobe")


def _scan_sequence(path: Path) -> tuple[tuple[Path | None, ...], int, str, int, str]:
    import re

    suffix = path.suffix
    match = re.match(r"^(.*?)(\d+)$", path.stem)
    if not match:
        return ((path,), 0, path.stem, 0, suffix)
    prefix = match.group(1)
    found: list[tuple[int, Path]] = []
    pattern = re.compile(re.escape(prefix) + r"(\d+)$", re.IGNORECASE)
    try:
        entries = list(os.scandir(path.parent))
    except OSError:
        entries = []
    for entry in entries:
        name, ext = os.path.splitext(entry.name)
        if ext.lower() != suffix.lower() or not entry.is_file():
            continue
        m = pattern.match(name)
        if m:
            found.append((int(m.group(1)), Path(entry.path)))
    if not found:
        found = [(int(match.group(2)), path)]
    by_number = dict(found)
    first, last = min(by_number), max(by_number)
    files = tuple(by_number.get(n) for n in range(first, last + 1))
    return (files, first, prefix, len(match.group(2)), suffix)


def _run(target: Path, is_image: bool) -> None:
    global _seq_result, _seq_error, _probe_key, _probe_kind, _probe_result, _probe_error
    global _probe_cloud, _active_proc
    try:
        import subprocess

        create_no_window = getattr(subprocess, "CREATE_NO_WINDOW", 0)
        if is_image:
            try:
                raw = _scan_sequence(target)
                _seq_result = raw
                first_file = next(f for f in raw[0] if f is not None)
                if is_cloud_placeholder(first_file):
                    with _lock:
                        _probe_cloud = True
                startup_log.mark(f"early probe: sequence listed, {len(raw[0])} frames")
            except BaseException as exc:
                _seq_error = exc
                return
            finally:
                _seq_done.set()

            ffprobe = _find_ffprobe()
            if not ffprobe:
                return
            _probe_key = _norm_path(first_file)
            _probe_kind = "image"
            command = [
                ffprobe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=width,height,pix_fmt,codec_name", "-of", "json",
                str(first_file),
            ]
            done_mark = "early probe: sequence probed"
        else:
            _seq_done.set()
            ffprobe = _find_ffprobe()
            if not ffprobe:
                return
            _probe_key = _norm_path(target)
            _probe_kind = "media"
            command = [
                ffprobe,
                "-v", "error",
                "-show_format",
                "-show_streams",
                "-of", "json",
                str(target),
            ]
            done_mark = "early probe: ffprobe done"

        probe_target = first_file if is_image else target
        with _lock:
            cloud = _probe_cloud
        timeout = None if cloud else 30
        if cloud:
            startup_log.mark("early probe: cloud placeholder (waiting without 30 s limit)")
        proc = subprocess.Popen(
            command,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            creationflags=create_no_window,
        )
        with _lock:
            if _cancelled:
                proc.terminate()
                try:
                    proc.wait(timeout=2)
                except Exception:
                    proc.kill()
                return
            _active_proc = proc
        try:
            stdout, stderr = proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            proc.kill()
            proc.communicate()
            raise RuntimeError(
                f"Timed out after {int(exc.timeout)} s while reading {probe_target.name}."
            ) from exc
        finally:
            with _lock:
                if _active_proc is proc:
                    _active_proc = None
        _probe_result = subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)
        startup_log.mark(done_mark)
    except BaseException as exc:
        _probe_error = exc
    finally:
        _seq_done.set()
        _probe_done.set()


def cancel(path: Path | None = None) -> None:
    """Terminate an in-flight early ffprobe (e.g. closing while a cloud file downloads)."""
    global _cancelled
    with _lock:
        if not _started:
            return
        if path is not None and _norm_path(path) != _target_key:
            return
        _cancelled = True
        proc = _active_proc
    if proc is not None:
        try:
            proc.terminate()
        except OSError:
            pass


def is_cloud_probe(path: Path | str) -> bool:
    """Return True if the early probe for `path` entered cloud-wait mode.

    Sticky across the probe lifecycle even if the OS clears the cloud flag mid-probe.
    """
    with _lock:
        if not _started or not _probe_cloud:
            return False
        key = _norm_path(Path(path))
        return key == _target_key or key == _probe_key


def start(argv: list[str] | None = None) -> bool:
    """Start the background ffprobe for the first CLI file (idempotent, Windows only)."""
    global _started, _target_key, _target_is_image, _probe_cloud
    if sys.platform != "win32" or os.environ.get("QTC_EARLY_PROBE", "").strip() == "0":
        return False
    with _lock:
        if _started:
            return False
        raw_args = sys.argv[1:] if argv is None else argv
        paths = [a for a in raw_args if a.strip() and a != "--gif"]
        if not paths:
            return False
        try:
            target = Path(paths[0]).expanduser().resolve()
            key = _norm_path(target)
        except OSError:
            return False
        is_image = target.suffix.lower() in SEQUENCE_EXTENSIONS
        _started = True
        _target_key = key
        _target_is_image = is_image
        _probe_cloud = is_cloud_placeholder(target)
    threading.Thread(target=_run, args=(target, is_image), name="early-ffprobe", daemon=True).start()
    startup_log.mark("early probe: thread started")
    return True


def take_sequence(path: Path) -> tuple[tuple[Path | None, ...], int, str, int, str] | None:
    """Consume the early sequence scan once if it matches `path`, else None."""
    global _seq_consumed, _seq_result, _seq_error
    if not _started or _seq_consumed or not _target_is_image:
        return None
    if _norm_path(path) != _target_key:
        return None
    _seq_done.wait()
    with _lock:
        if _seq_consumed:
            return None
        _seq_consumed = True
        result, error = _seq_result, _seq_error
        _seq_result = None
        _seq_error = None
    if error is not None:
        raise error
    return result


def _take_probe(path: Path, kind: str):
    global _probe_consumed, _probe_result, _probe_error
    if not _started or _probe_consumed:
        return None
    if (kind == "image") != _target_is_image:
        return None
    key = _norm_path(path)
    if kind == "media" and key != _target_key:
        return None
    _probe_done.wait()
    with _lock:
        if _probe_consumed or _probe_kind != kind or _probe_key != key:
            return None
        _probe_consumed = True
        result, error = _probe_result, _probe_error
        _probe_result = None
        _probe_error = None
    if error is not None:
        raise error
    return result


def take_media(path: Path):
    """Consume the early media ffprobe CompletedProcess once if it matches `path`, else None."""
    return _take_probe(path, "media")


def take_image(path: Path):
    """Consume the early image ffprobe CompletedProcess once if it matches `path`, else None."""
    return _take_probe(path, "image")


def _reset() -> None:
    """Reset module state (for tests only)."""
    global _started, _target_key, _target_is_image, _probe_cloud, _active_proc, _cancelled
    global _seq_consumed, _seq_result, _seq_error
    global _probe_consumed, _probe_key, _probe_kind, _probe_result, _probe_error
    with _lock:
        _started = False
        _target_key = None
        _target_is_image = False
        _probe_cloud = False
        _active_proc = None
        _cancelled = False
        _seq_done.clear()
        _seq_consumed = False
        _seq_result = None
        _seq_error = None
        _probe_done.clear()
        _probe_consumed = False
        _probe_key = None
        _probe_kind = None
        _probe_result = None
        _probe_error = None
