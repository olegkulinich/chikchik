from __future__ import annotations

import json
import math
import os
import re
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections.abc import Callable, Sequence
from dataclasses import dataclass, field, replace
from functools import lru_cache
from pathlib import Path

from PySide6.QtCore import QThread, Signal

from . import early_probe
from .video_backend import MAC_DIRECT_HEVC, MAC_DIRECT_PRORES

CREATE_NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)

HDR_TRANSFERS = ("smpte2084", "arib-std-b67")
PRECISE_CONTAINERS = (".mp4", ".mkv", ".mov", ".m4v")
SCALES = (1.0, 0.75, 0.5, 1 / 3, 0.25)
DEFAULT_GIF_QUALITY = 95
GIFSKI_MAX_FPS = 50.0   # GIF browsers clamp 1 cs (10 ms) to 100 ms; gifski min delay is 2 cs (50 fps)
SUB_CODECS = {
    "subrip": "srt", "ass": "ass", "ssa": "ssa", "mov_text": "text", "webvtt": "vtt",
    "hdmv_pgs_subtitle": "pgs", "dvd_subtitle": "vobsub", "dvb_subtitle": "dvb",
}


# ---------------------------------------------------------------- data


@dataclass(frozen=True)
class AudioTrack:
    index: int          # absolute stream index in the file
    number: int         # 1-based number among audio tracks (= mpv "aid")
    codec: str
    channels: int
    language: str
    title: str
    default: bool

    def label(self) -> str:
        parts = [str(self.number)]
        if self.language and self.language != "und":
            parts.append(self.language)
        parts.append(self.codec)
        if self.channels:
            parts.append(
                {1: "mono", 2: "stereo", 6: "5.1", 8: "7.1"}.get(
                    self.channels, f"{self.channels}ch"
                )
            )
        text = " · ".join(parts)
        if self.title:
            text += f" — {self.title}"
        return text


@dataclass(frozen=True)
class SubtitleTrack:
    index: int          # absolute stream index in the file
    number: int         # 1-based number among subtitle tracks (= mpv "sid")
    codec: str
    language: str
    title: str
    default: bool
    forced: bool

    def label(self) -> str:
        parts = [str(self.number)]
        if self.language and self.language != "und":
            parts.append(self.language)
        parts.append(SUB_CODECS.get(self.codec, self.codec))
        if self.forced:
            parts.append("forced")
        text = " · ".join(parts)
        if self.title:
            text += f" — {self.title}"
        return text


# ------------------------------------------------------------ sequences (T36)

SEQUENCE_EXTENSIONS = (".png", ".jpg", ".jpeg")
SEQUENCE_FPS = 25.0
_TRAILING_NUMBER = re.compile(r"^(.*?)(\d+)$")


@dataclass(frozen=True)
class ImageSequence:
    """PNG/JPG frames numbered in the name. Frame i has number `first + i`; a missing
    number is None and plays as a black frame — the timing stays honest (the program
    doesn't decide that a gap is a cut)."""
    files: tuple[Path | None, ...]
    first: int                     # number of frame 0
    prefix: str                    # name before the number ("shot_")
    digits: int                    # width of the number in the first file
    suffix: str                    # ".png"
    placeholder: Path | None = None   # black frame for the gaps (made by probe_sequence)

    @property
    def numbers(self) -> tuple[int, ...]:
        return tuple(range(self.first, self.first + len(self.files)))

    @property
    def display_name(self) -> str:
        """shot_####.png — how compositing apps show a sequence."""
        return f"{self.prefix}{'#' * self.digits}{self.suffix}"

    @property
    def stem(self) -> str:
        """Base for export names: "shot_" → "shot" (an all-number name → "sequence")."""
        return self.prefix.rstrip(" ._-") or "sequence"

    def frame(self, index: int) -> Path:
        """The file of frame `index`, the black placeholder for a gap."""
        path = self.files[index]
        return path if path is not None else (self.placeholder or self.first_file)

    @property
    def first_file(self) -> Path:
        return next(f for f in self.files if f is not None)

    def missing(self) -> list[tuple[int, int]]:
        """Gaps as (first, last) number ranges."""
        gaps: list[tuple[int, int]] = []
        for i, path in enumerate(self.files):
            if path is not None:
                continue
            number = self.first + i
            if gaps and gaps[-1][1] == number - 1:
                gaps[-1] = (gaps[-1][0], number)
            else:
                gaps.append((number, number))
        return gaps


def find_sequence(path: Path) -> ImageSequence:
    """Any frame → the whole sequence: same folder, prefix and extension, a number at
    the end of the name (any start, any zero padding). A name without a number → one
    frame."""
    suffix = path.suffix
    match = _TRAILING_NUMBER.match(path.stem)
    if not match:
        return ImageSequence((path,), 0, path.stem, 0, suffix)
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
    return ImageSequence(
        files=tuple(by_number.get(n) for n in range(first, last + 1)), first=first,
        prefix=prefix, digits=len(match.group(2)), suffix=suffix,
    )


def is_image(path: Path) -> bool:
    return path.suffix.lower() in SEQUENCE_EXTENSIONS


def format_ranges(ranges: list[tuple[int, int]], limit: int = 3) -> str:
    """1012–1015, 1020 (+2 more)"""
    parts = [f"{a}–{b}" if b > a else f"{a}" for a, b in ranges[:limit]]
    more = len(ranges) - limit
    return ", ".join(parts) + (f" (+{more} more)" if more > 0 else "")


INTRA_CODECS = {"prores", "png", "qtrle", "mjpeg", "dnxhd", "cfhd", "rawvideo", "v210",
                "tiff", "dpx", "exr", "utvideo", "hap", "jpeg2000", "ffv1"}
RGB_PIX_FMTS = ("rgb", "bgr", "argb", "abgr", "gbr", "pal8", "ya", "gray", "monob", "monow")
ALPHA_PIX_FMTS = ("yuva", "rgba", "bgra", "argb", "abgr", "gbrap", "ya")


@dataclass(frozen=True)
class MediaInfo:
    duration: float
    width: int            # frame size AFTER rotation (what crop works on)
    height: int
    fps: float
    codec: str
    video_index: int
    pix_fmt: str
    color_transfer: str
    color_primaries: str
    color_space: str
    color_range: str
    audio: tuple[AudioTrack, ...] = field(default_factory=tuple)
    subtitles: tuple[SubtitleTrack, ...] = field(default_factory=tuple)
    sequence: ImageSequence | None = None      # T36: PNG/JPG frames instead of a file
    profile: str = ""                          # codec profile ("XQ", "4444", "HQ"… for ProRes)

    @property
    def intra_only(self) -> bool:
        """Every frame is a keyframe (sequences, ProRes, PNG/QuickTime Animation, DNxHD…):
        an exact seek costs the same as a keyframe one."""
        return self.sequence is not None or self.codec in INTRA_CODECS

    @property
    def prores(self) -> bool:
        """T46: ProRes is intra-only — Original with crop/scale/fps re-encodes into the
        same ProRes profile (alpha kept) instead of falling back to .mp4."""
        return self.codec == "prores" and self.sequence is None

    @property
    def large_prores_xq(self) -> bool:
        return (self.prores and self.profile.lower() == "xq"
                and max(self.width, self.height) >= 3840)

    @property
    def alpha(self) -> bool:
        """Transparency (PNG sequences, ProRes 4444 / 4444 XQ, QuickTime Animation…):
        checkerboard in the view, black in .mp4/.gif, kept in .png and Copy Frame."""
        fmt = self.pix_fmt
        if fmt.startswith(ALPHA_PIX_FMTS):
            return True
        return self.sequence is not None and fmt == "pal8"    # PNG palette with tRNS

    @property
    def rgb_pixels(self) -> bool:
        """Frames are decoded as RGB (PNG/JPG sequences, PNG-in-MOV, QuickTime Animation…)."""
        return self.sequence is not None or self.pix_fmt.startswith(RGB_PIX_FMTS)

    @property
    def rgb_tagged_yuv(self) -> bool:
        """YUV frames whose matrix tag says RGB ("gbr") — e.g. ProRes 4444 from After Effects.
        FFmpeg can't write that tag back (-colorspace has no "gbr"): treated as BT.709."""
        return self.color_space == "gbr" and not self.rgb_pixels

    @property
    def hdr(self) -> bool:
        return self.color_transfer in HDR_TRANSFERS

    @property
    def frame_duration(self) -> float:
        return 1.0 / self.fps if self.fps > 0 else 0.0

    def default_audio(self) -> AudioTrack | None:
        for track in self.audio:
            if track.default:
                return track
        return self.audio[0] if self.audio else None


@dataclass(frozen=True)
class CropRect:
    x: int
    y: int
    width: int
    height: int


@dataclass(frozen=True)
class ExportJob:
    source: Path
    info: MediaInfo
    temporary_output: Path
    final_output: Path
    start: float
    duration: float
    crop: CropRect | None
    fast: bool
    crf: int
    preset: str
    audio: AudioTrack | None
    subtitle: SubtitleTrack | None = None
    scale: float = 1.0
    fps: float | None = None          # output frame rate; None = keep the source rate
    kind: str = "mp4"                 # mp4 | copy | gif | png | prores (T46)
    start_number: int = 0             # PNG only: number of the first frame (source frame of In)
    palette: Path | None = None       # GIF only: temporary palette next to the output
    output_size: tuple[int, int] | None = None  # Explicit W mode
    requested_width: int | None = None         # W before clamping to export geometry
    gif_quality: int = DEFAULT_GIF_QUALITY     # GIF only: gifski -Q (1–100)


@dataclass(frozen=True)
class PipeStage:
    """Two-process binary pipe (producer stdout -> consumer stdin).

    Producer writes binary stream to stdout and -progress pipe:2 + errors to stderr.
    Consumer writes errors to stderr. Optional fallback returns single-process stages
    to run when the consumer fails without user cancellation."""
    producer: list[str]
    consumer: list[str]
    consumer_name: str = "gifski"
    cleanup_path: Path | None = None
    fallback: Callable[[], list[list[str]]] | None = None


# ------------------------------------------------------------- helpers


def _bundle_dirs() -> list[Path]:
    """Folders that may hold our own ffmpeg\\ copy: install dir, PyInstaller dir, source dir."""
    dirs: list[Path] = []
    if getattr(sys, "frozen", False):
        dirs.append(Path(sys.executable).resolve().parent)
        bundle = getattr(sys, "_MEIPASS", None)
        if bundle:
            dirs.append(Path(bundle))
    dirs.append(Path(__file__).resolve().parent.parent)
    return dirs


@lru_cache(maxsize=None)
def executable(name: str) -> str:
    """Bundled ffmpeg\\<name>.exe first (known build with zscale), PATH only as a fallback."""
    filename = name + (".exe" if os.name == "nt" else "")
    for directory in _bundle_dirs():
        candidate = directory / "ffmpeg" / filename
        if candidate.is_file():
            return str(candidate)
    result = shutil.which(name)
    if not result:
        raise RuntimeError(f"{name} not found (neither bundled nor in PATH)")
    return result


def gifski_executable() -> str | None:
    """Return bundled gifski path (gifski/, ffmpeg/, or bundle root), else PATH, else None."""
    filename = "gifski.exe" if os.name == "nt" else "gifski"
    for directory in _bundle_dirs():
        for subdir in ("gifski", "ffmpeg", ""):
            candidate = (directory / subdir / filename) if subdir else (directory / filename)
            if candidate.is_file():
                return str(candidate)
    return shutil.which("gifski")


def gif_encoder(env=os.environ) -> str:
    """Selected GIF encoder: 'gifski' when available unless QTC_GIF_ENCODER=ffmpeg."""
    if env.get("QTC_GIF_ENCODER", "").strip().lower() == "ffmpeg":
        return "ffmpeg"
    return "gifski" if gifski_executable() is not None else "ffmpeg"


def seconds(value: float) -> str:
    return f"{max(0.0, value):.6f}"


def _timeout_error(command: list[str], exc: subprocess.TimeoutExpired) -> RuntimeError:
    name = Path(command[-1]).name if command else "file"
    return RuntimeError(f"Timed out after {int(exc.timeout)} s while reading {name}.")


def _run(command: list[str], timeout: float | None = 30, on_process=None) -> subprocess.CompletedProcess:
    # macOS Python lacks POSIX_SPAWN_CLOSEFROM; default close_fds=True falls
    # back to fork(), stalling CoreAudio's real-time render thread by 15-30 ms.
    close_fds = sys.platform != "darwin"
    if on_process is None:
        try:
            return subprocess.run(
                command,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=timeout,
                close_fds=close_fds,
                creationflags=CREATE_NO_WINDOW,
            )
        except subprocess.TimeoutExpired as exc:
            raise _timeout_error(command, exc) from exc
    proc = subprocess.Popen(
        command,
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
        close_fds=close_fds,
        creationflags=CREATE_NO_WINDOW,
    )
    on_process(proc)
    try:
        stdout, stderr = proc.communicate(timeout=timeout)
    except subprocess.TimeoutExpired as exc:
        proc.kill()
        proc.communicate()
        raise _timeout_error(command, exc) from exc
    finally:
        on_process(None)
    return subprocess.CompletedProcess(command, proc.returncode, stdout, stderr)


def _float(value) -> float:
    try:
        return float(value)
    except (TypeError, ValueError):
        return 0.0


def _fps(value: str | None) -> float:
    if not value or value == "0/0":
        return 0.0
    try:
        if "/" in value:
            numerator, denominator = value.split("/", 1)
            return float(numerator) / float(denominator)
        return float(value)
    except (TypeError, ValueError, ZeroDivisionError):
        return 0.0


def _rotation(stream: dict) -> int:
    for item in stream.get("side_data_list", []) or []:
        if "rotation" in item:
            return int(_float(item["rotation"]))
    return int(_float((stream.get("tags") or {}).get("rotate")))


def _known(value) -> str:
    value = str(value or "")
    return "" if value in ("", "unknown", "unspecified", "reserved") else value


@lru_cache(maxsize=None)
def ffmpeg_has_filter(name: str) -> bool:
    try:
        result = _run([executable("ffmpeg"), "-hide_banner", "-filters"])
    except Exception:
        return False
    return any(
        len(line.split()) > 1 and line.split()[1] == name
        for line in result.stdout.splitlines()
    )


# --------------------------------------------------------------- probe


def probe_media(path: Path, *, keyframes_first: bool = False, on_process=None,
                cloud: bool | None = None) -> MediaInfo:
    try:
        result = early_probe.take_media(path)
    except subprocess.TimeoutExpired as exc:
        raise _timeout_error([str(path)], exc) from exc
    if result is not None:
        return _parse_media(result)

    is_cloud = early_probe.is_cloud_placeholder(path) if cloud is None else cloud
    timeout = None if is_cloud else 30
    command = [executable("ffprobe"), "-v", "error"]
    fields = ["-show_format", "-show_streams", "-of", "json", str(path)]
    if keyframes_first:
        # Some MP4s put many video packets before the first audio packet.
        # Keep the full stream scan but skip decoding inter frames during it.
        quick = _run([*command, "-skip_frame:v", "nokey", *fields], timeout=timeout, on_process=on_process)
        if not quick.returncode and not quick.stderr.strip():
            try:
                info = _parse_media(quick)
            except (ValueError, TypeError, KeyError, AttributeError, OverflowError, RuntimeError):
                pass
            else:
                # A cut without a usable keyframe can lack T97's pixel format.
                if (info.pix_fmt and info.codec != "unknown" and info.width > 0
                        and info.height > 0 and info.fps > 0):
                    return info
    return _parse_media(_run([*command, *fields], timeout=timeout, on_process=on_process))


def _parse_media(result: subprocess.CompletedProcess) -> MediaInfo:
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "FFprobe could not open the file")

    data = json.loads(result.stdout)
    streams = data.get("streams", [])

    # Skip cover art (attached pictures) — it is also a "video" stream.
    video = next(
        (
            s for s in streams
            if s.get("codec_type") == "video"
            and not (s.get("disposition") or {}).get("attached_pic")
        ),
        None,
    )
    if video is None:
        raise RuntimeError("No video stream found")

    duration = _float(data.get("format", {}).get("duration"))
    if duration <= 0:
        duration = _float(video.get("duration"))
    if duration <= 0:
        raise RuntimeError("Could not determine video duration")

    width = int(video.get("width") or 0)
    height = int(video.get("height") or 0)
    if abs(_rotation(video)) % 180 == 90:
        width, height = height, width

    audio = []
    for stream in streams:
        if stream.get("codec_type") != "audio":
            continue
        tags = stream.get("tags") or {}
        audio.append(
            AudioTrack(
                index=int(stream.get("index", 0)),
                number=len(audio) + 1,
                codec=str(stream.get("codec_name") or "?"),
                channels=int(stream.get("channels") or 0),
                language=str(tags.get("language") or ""),
                title=str(tags.get("title") or ""),
                default=bool((stream.get("disposition") or {}).get("default")),
            )
        )

    subtitles = []
    for stream in streams:
        if stream.get("codec_type") != "subtitle":
            continue
        tags = stream.get("tags") or {}
        disposition = stream.get("disposition") or {}
        subtitles.append(
            SubtitleTrack(
                index=int(stream.get("index", 0)),
                number=len(subtitles) + 1,
                codec=str(stream.get("codec_name") or "?"),
                language=str(tags.get("language") or ""),
                title=str(tags.get("title") or ""),
                default=bool(disposition.get("default")),
                forced=bool(disposition.get("forced")),
            )
        )

    return MediaInfo(
        duration=duration,
        width=width,
        height=height,
        fps=_fps(video.get("avg_frame_rate")) or _fps(video.get("r_frame_rate")),
        codec=str(video.get("codec_name") or "unknown"),
        profile=str(video.get("profile") or ""),
        video_index=int(video.get("index", 0)),
        pix_fmt=str(video.get("pix_fmt") or ""),
        color_transfer=_known(video.get("color_transfer")),
        color_primaries=_known(video.get("color_primaries")),
        color_space=_known(video.get("color_space")),
        color_range=_known(video.get("color_range")),
        audio=tuple(audio),
        subtitles=tuple(subtitles),
    )


def probe_sequence(sequence: ImageSequence, fps: float = SEQUENCE_FPS, on_process=None,
                   cloud: bool | None = None) -> MediaInfo:
    """T36: size/pixel format from the first frame; length = frames / fps."""
    try:
        result = early_probe.take_image(sequence.first_file)
    except subprocess.TimeoutExpired as exc:
        raise _timeout_error([str(sequence.first_file)], exc) from exc
    if result is None:
        is_cloud = (early_probe.is_cloud_placeholder(sequence.first_file)
                    if cloud is None else cloud)
        timeout = None if is_cloud else 30
        result = _run([
            executable("ffprobe"), "-v", "error", "-select_streams", "v:0",
            "-show_entries", "stream=width,height,pix_fmt,codec_name", "-of", "json",
            str(sequence.first_file),
        ], timeout=timeout, on_process=on_process)
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "FFprobe could not open the image")
    streams = json.loads(result.stdout).get("streams", [])
    if not streams:
        raise RuntimeError("No image found")
    image = streams[0]
    width, height = int(image.get("width") or 0), int(image.get("height") or 0)
    pix_fmt = str(image.get("pix_fmt") or "")
    if any(f is None for f in sequence.files):
        sequence = replace(sequence, placeholder=_black_frame(sequence, width, height, pix_fmt))
    return MediaInfo(
        duration=len(sequence.files) / fps, width=width, height=height, fps=fps,
        codec=str(image.get("codec_name") or "png"), video_index=0,
        pix_fmt=pix_fmt, color_transfer="", color_primaries="",
        color_space="", color_range="", sequence=sequence,
    )


def _black_frame(sequence: ImageSequence, width: int, height: int, pix_fmt: str) -> Path:
    """An opaque black frame in the sequence's own format and pixel format (concat and
    mpv's mf want one codec and one size)."""
    handle, name = tempfile.mkstemp(prefix="chikchik-gap-", suffix=sequence.suffix.lower())
    os.close(handle)
    fmt = pix_fmt if pix_fmt and sequence.suffix.lower() == ".png" else ""
    chain = f"format={fmt}" if fmt else "null"
    result = _run([
        executable("ffmpeg"), "-v", "error", "-f", "lavfi",
        "-i", f"color=c=black:s={width}x{height}", "-frames:v", "1",
        "-vf", chain, "-y", name,
    ])
    if result.returncode != 0:
        raise RuntimeError(result.stderr.strip() or "Could not make a frame for the gaps")
    return Path(name)


def with_fps(info: MediaInfo, fps: float) -> MediaInfo:
    """The same sequence at another rate."""
    return replace(info, fps=fps, duration=len(info.sequence.files) / fps)


def _concat_escape(path: Path) -> str:
    return str(path).replace("\\", "/").replace("'", "'\\''")


def sequence_list(sequence: ImageSequence, first: int, count: int, fps: float) -> Path:
    """FFmpeg concat list of frames [first, first + count) — the exact frames, glued
    over gaps, each 1/fps long. (The usual trick of repeating the last file adds a
    frame; the output is cut with -frames:v instead.)"""
    lines = []
    for index in range(first, min(len(sequence.files), first + count)):
        lines.append(f"file '{_concat_escape(sequence.frame(index))}'")
        lines.append(f"duration {1.0 / fps:.9f}")
    handle, name = tempfile.mkstemp(prefix="chikchik-seq-", suffix=".txt")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write("ffconcat version 1.0\n" + "\n".join(lines) + "\n")
    return Path(name)


def mpv_list(sequence: ImageSequence) -> Path:
    """mpv mf://@list — one frame path per line."""
    handle, name = tempfile.mkstemp(prefix="chikchik-mf-", suffix=".txt")
    with os.fdopen(handle, "w", encoding="utf-8") as stream:
        stream.write("\n".join(str(sequence.frame(i)) for i in range(len(sequence.files)))
                     + "\n")
    return Path(name)


def validate_video(path: Path) -> None:
    if not path.is_file() or path.stat().st_size == 0:
        raise RuntimeError("FFmpeg did not create the output file")

    result = _run([
        executable("ffprobe"),
        "-v", "error",
        "-select_streams", "v:0",
        "-show_entries", "stream=codec_name",
        "-of", "json",
        str(path),
    ])
    if result.returncode != 0:
        raise RuntimeError("Output file failed FFprobe check:\n" + result.stderr.strip())
    try:
        streams = json.loads(result.stdout).get("streams", [])
    except json.JSONDecodeError as exc:
        raise RuntimeError("Invalid FFprobe response") from exc
    if not streams:
        raise RuntimeError("Output file has no video stream")


# ---------------------------------------------------------------- crop


def normalize_crop(crop: CropRect, frame_width: int, frame_height: int) -> CropRect:
    """Clamp crop to the frame and make geometry even (yuv420p)."""
    max_width = frame_width - frame_width % 2
    max_height = frame_height - frame_height % 2
    if max_width < 2 or max_height < 2:
        raise RuntimeError("Frame is too small to crop")

    x = max(0, min(crop.x, max_width - 2)) // 2 * 2
    y = max(0, min(crop.y, max_height - 2)) // 2 * 2
    width = max(2, min(crop.width, max_width - x)) // 2 * 2
    height = max(2, min(crop.height, max_height - y)) // 2 * 2
    return CropRect(x=x, y=y, width=max(2, width), height=max(2, height))


def clamp_crop(crop: CropRect, frame_width: int, frame_height: int) -> CropRect:
    """Clamp only — exact pixels for RGB outputs (PNG, GIF, Copy Frame), which
    don't need the even geometry of yuv420p."""
    x = max(0, min(crop.x, frame_width - 1))
    y = max(0, min(crop.y, frame_height - 1))
    width = max(1, min(crop.width, frame_width - x))
    height = max(1, min(crop.height, frame_height - y))
    return CropRect(x=x, y=y, width=width, height=height)


def scaled_size(width: int, height: int, scale: float) -> tuple[int, int]:
    """Output size after scaling, rounded to even numbers (yuv420p)."""
    def even(value: float) -> int:
        return max(2, int(round(value / 2)) * 2)
    if scale == 1.0:
        return width // 2 * 2, height // 2 * 2
    return even(width * scale), even(height * scale)


# ------------------------------------------------------------- command


def format_fps(value: float) -> str:
    return f"{value:.3f}".rstrip("0").rstrip(".")


def color_tags(info: MediaInfo, rgb_converted: bool) -> list[str]:
    """Color tags for a YUV output. FFprobe calls the RGB matrix "gbr", which FFmpeg's
    -colorspace doesn't accept (and an H.264/ProRes stream is YUV anyway): frames that went
    through RGB are converted with BT.709 into TV range and tagged so."""
    space = info.color_space
    color_range = info.color_range
    if rgb_converted:
        space, color_range = "bt709", "tv"
    elif space == "gbr":
        space = "bt709"
    tags: list[str] = []
    for flag, value in (("-colorspace", space), ("-color_primaries", info.color_primaries),
                        ("-color_trc", info.color_transfer), ("-color_range", color_range)):
        if value:
            tags += [flag, value]
    return tags


SCALE_MATRICES = {"bt709": "bt709", "smpte170m": "bt601", "bt470bg": "bt601", "fcc": "fcc",
                  "smpte240m": "smpte240m", "bt2020nc": "bt2020", "bt2020c": "bt2020"}


def _input_color_params(info: MediaInfo) -> tuple[str, str]:
    """Source YUV matrix and range matching mpv's interpretation."""
    matrix = SCALE_MATRICES.get(info.color_space)
    if matrix is None:
        matrix = "bt709" if info.rgb_tagged_yuv or info.width >= 1280 or info.height > 576 else "bt601"
    color_range = info.color_range if info.color_range in ("tv", "pc") else "tv"
    return matrix, color_range


def to_rgb(info: MediaInfo, pix_fmt: str) -> list[str]:
    """Conversion into an RGB format with the source's matrix and range spelled out: older
    FFmpeg converts YUV → RGB as BT.601 whatever the tags say. Untagged — as mpv shows it
    (HD → BT.709, SD → BT.601); tagged "gbr" on YUV frames — BT.709."""
    if info.rgb_pixels:
        return [f"format={pix_fmt}"]
    matrix, color_range = _input_color_params(info)
    return [f"scale=in_color_matrix={matrix}:in_range={color_range}", f"format={pix_fmt}"]


def video_filters(info: MediaInfo, crop: CropRect | None, scale: float = 1.0,
                  fps: float | None = None, gif: bool = False,
                  keep_alpha: bool = False, *,
                  output_size: tuple[int, int] | None = None) -> tuple[list[str], list[str], str]:
    """Return (filters, color tag args, warning). `keep_alpha` — PNG and Copy Frame keep
    transparency; .mp4/.gif get it over black."""
    filters: list[str] = []
    rgb_converted = info.rgb_pixels
    if info.alpha and not keep_alpha:
        rgb_converted = True
        # T36: transparent frames over black — premultiplied color is black where alpha is 0
        filters += ["premultiply=inplace=1", *to_rgb(info, "rgb24")]
    if fps:
        filters.append(f"fps={format_fps(fps)}")   # first: fewer frames for everything after
    if crop:
        filters.append(f"crop={crop.width}:{crop.height}:{crop.x}:{crop.y}")
    if output_size is not None or scale != 1.0:
        base_w, base_h = (crop.width, crop.height) if crop else (info.width, info.height)
        width, height = output_size or scaled_size(base_w, base_h, scale)
        filters.append(f"scale={width}:{height}:flags=lanczos")

    warning = ""
    tags: list[str] = []

    if info.hdr:
        if ffmpeg_has_filter("zscale") and ffmpeg_has_filter("tonemap"):
            filters.extend([
                "zscale=t=linear:npl=100",
                "format=gbrpf32le",
                "zscale=p=bt709",
                "tonemap=tonemap=hable:desat=0",
                "zscale=t=bt709:m=bt709:r=tv",
            ])
            tags = [
                "-colorspace", "bt709",
                "-color_primaries", "bt709",
                "-color_trc", "bt709",
                "-color_range", "tv",
            ]
        else:
            warning = (
                "HDR source: this FFmpeg build has no zscale filter, "
                "colors will look washed out"
            )
    else:
        tags = color_tags(info, rgb_converted)

    if gif:
        return filters, [], warning
    if rgb_converted and not info.hdr:
        # explicit matrix: swscale's default for RGB → YUV is BT.601, players assume BT.709
        filters.append("scale=out_color_matrix=bt709:out_range=tv")
    filters.append("format=yuv420p")
    # Also protects H.264/yuv420p from odd source dimensions.
    filters.append("scale=trunc(iw/2)*2:trunc(ih/2)*2")
    return filters, tags, warning


PRORES_PROFILES = {"proxy": 0, "lt": 1, "standard": 2, "hq": 3, "4444": 4, "xq": 5}


def prores_args(info: MediaInfo, crop: CropRect | None, scale: float,
                fps: float | None, *, output_size: tuple[int, int] | None = None) -> list[str]:
    """T46: re-encode into the source's ProRes profile. 4444 / XQ keep 4:4:4 and alpha
    (prores_ks takes 10-bit); 422 profiles need an even width."""
    profile = PRORES_PROFILES.get(info.profile.lower(), 3)
    four44 = profile >= 4
    filters: list[str] = []
    if fps:
        filters.append(f"fps={format_fps(fps)}")
    if crop:
        filters.append(f"crop={crop.width}:{crop.height}:{crop.x}:{crop.y}")
    if output_size is not None or scale != 1.0:
        base_w, base_h = (crop.width, crop.height) if crop else (info.width, info.height)
        width, height = output_size or scaled_size(base_w, base_h, scale)
        filters.append(f"scale={width}:{height}:flags=lanczos")
    pix_fmt = ("yuva444p10le" if info.alpha else "yuv444p10le") if four44 else "yuv422p10le"
    filters.append(f"format={pix_fmt}")
    if not four44:
        filters.append("scale=trunc(iw/2)*2:ih")
    tags = color_tags(info, info.rgb_pixels)
    # No "-vendor apl0": the file honestly says it was written by FFmpeg, not Apple.
    args = ["-vf", ",".join(filters), "-c:v", "prores_ks", "-profile:v", str(profile), *tags]
    if info.alpha and four44:
        args += ["-alpha_bits", "16"]
    return args


def build_ffmpeg_command(job: ExportJob) -> tuple[list[str], str]:
    """Return (command, warning)."""
    if job.duration <= 0:
        raise RuntimeError("Out must be later than In")
    if job.fast and job.crop is not None:
        raise RuntimeError("Crop is not possible in Copy mode")
    if job.fast and (job.scale != 1.0 or job.output_size is not None):
        raise RuntimeError("Scale is not possible in Copy mode")
    if job.fast and job.fps:
        raise RuntimeError("Changing fps is not possible in Copy mode")

    command = [
        executable("ffmpeg"),
        "-hide_banner",
        "-nostdin",
        "-loglevel", "error",
        "-progress", "pipe:1",
        "-nostats",
    ]
    if job.info.sequence is not None:
        command += _input_args(job)
    else:                                    # unchanged for files (frame-exact, checked)
        if job.start > 0:
            command += ["-ss", seconds(job.start)]
        command += ["-i", str(job.source), "-t", seconds(job.duration)]

    command += ["-map", f"0:{job.info.video_index}"]
    if job.audio is not None:
        command += ["-map", f"0:{job.audio.index}"]

    warning = ""
    suffix = job.final_output.suffix.lower()

    if job.kind == "prores":
        command += [*prores_args(job.info, job.crop, job.scale, job.fps,
                                 output_size=job.output_size),
                    "-c:a", "copy", "-map_metadata", "0", "-map_chapters", "-1"]
    elif job.fast:
        if suffix == ".mkv" and job.subtitle is not None:
            # Only the subtitle track picked in the menu + attached fonts (anime releases).
            command += [
                "-map", f"0:{job.subtitle.index}", "-map", "0:t?",
                "-disposition:s:0", "default",
            ]
        command += [
            "-c", "copy",
            "-avoid_negative_ts", "make_zero",
            "-map_metadata", "0",
            "-map_chapters", "-1",
            "-ignore_unknown",
        ]
    else:
        filters, tags, warning = video_filters(
            job.info, job.crop, job.scale, job.fps, output_size=job.output_size)
        channels = job.audio.channels if job.audio else 2
        command += [
            "-vf", ",".join(filters),
            "-c:v", "libx264",
            "-preset", job.preset,
            "-crf", str(job.crf),
            *tags,
            "-c:a", "aac",
            "-b:a", "384k" if channels > 2 else "192k",
            "-map_chapters", "-1",
        ]

    if job.info.sequence is not None and not job.fps:
        command += ["-r", format_fps(job.info.fps)]     # constant rate from the frame list
    if suffix in (".mp4", ".m4v", ".mov"):
        command += ["-movflags", "+faststart"]

    command += ["-y", str(job.temporary_output)]
    return command, warning


def sequence_range(info: MediaInfo, start: float, duration: float) -> tuple[int, int]:
    """(first frame index, frame count) of a time range in a sequence."""
    total = len(info.sequence.files)
    first = max(0, min(total - 1, int(math.floor(start * info.fps + 0.5))))
    count = max(1, min(total - first, int(round(duration * info.fps))))
    return first, count


def _input_args(job: ExportJob) -> list[str]:
    if job.info.sequence is not None:
        # T36: exactly the frames of the range, no seeking
        first, count = sequence_range(job.info, job.start, job.duration)
        listing = sequence_list(job.info.sequence, first, count, job.info.fps)
        return ["-f", "concat", "-safe", "0", "-i", str(listing)]
    args = ["-ss", seconds(job.start)] if job.start > 0 else []
    return args + ["-t", seconds(job.duration), "-i", str(job.source)]


def gif_output_size(job: ExportJob) -> tuple[int, int]:
    """Exact target dimensions (W, H) for GIF export."""
    base_w, base_h = (job.crop.width, job.crop.height) if job.crop else (job.info.width, job.info.height)
    if job.output_size is not None:
        width, height = job.output_size
    elif job.scale != 1.0:
        width, height = scaled_size(base_w, base_h, job.scale)
    else:
        width, height = base_w, base_h
    return max(1, width), max(1, height)


def _gifski_fps(value: float) -> str:
    return f"{value:.6f}".rstrip("0").rstrip(".")


def build_ffmpeg_gif_commands(job: ExportJob) -> tuple[list[list[str]], str]:
    """Two-pass FFmpeg GIF (palettegen → paletteuse). Return ([pass1, pass2], warning).

    Pass 1 also writes a null output: palettegen emits its single frame only at the
    end, so without it FFmpeg would report no progress for the whole first pass.
    """
    if job.duration <= 0:
        raise RuntimeError("Out must be later than In")
    if job.palette is None:
        raise RuntimeError("No palette path for the GIF export")
    filters, _tags, warning = video_filters(
        job.info, job.crop, job.scale, job.fps, gif=True, output_size=job.output_size)
    if not job.info.alpha and not job.info.hdr:
        filters += to_rgb(job.info, "rgb24")     # palettegen works in RGB: right matrix first
    chain = ",".join(filters) if filters else "null"
    base = [
        executable("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
    ]
    video = f"0:{job.info.video_index}"
    first = base + _input_args(job) + [
        "-filter_complex", f"[{video}]{chain},split[a][b];[a]palettegen[p]",
        "-map", "[p]", "-update", "1", "-frames:v", "1", "-y", str(job.palette),
        "-map", "[b]", "-f", "null", "-",
    ]
    second = base + _input_args(job) + [
        "-i", str(job.palette),
        "-filter_complex", f"[{video}]{chain}[x];[x][1:v]paletteuse",
        "-an", "-f", "gif", "-y", str(job.temporary_output),
    ]
    return [first, second], warning


def build_gifski_stage(job: ExportJob, gifski_path: str | None = None, *,
                       allow_fallback: bool = True) -> tuple[PipeStage, str]:
    """Single-pass FFmpeg -> binary Y4M pipe -> gifski stage."""
    if job.duration <= 0:
        raise RuntimeError("Out must be later than In")
    binary = gifski_path or gifski_executable()
    if not binary:
        raise RuntimeError("gifski not found")

    source_fps = job.info.fps if job.info.fps > 0 else SEQUENCE_FPS
    requested_fps = job.fps or source_fps
    effective_fps = min(requested_fps, GIFSKI_MAX_FPS)
    # Image sequences (concat demuxer defaults to 25:1 in Y4M) and >50 fps sources
    # need an explicit fps filter so the Y4M stream rate matches gifski --fps.
    filter_fps: float | None = None
    if job.fps is not None or job.info.sequence is not None or requested_fps > GIFSKI_MAX_FPS:
        filter_fps = effective_fps

    filters, _tags, warning = video_filters(
        job.info, job.crop, job.scale, filter_fps, gif=True, output_size=job.output_size)
    if job.info.hdr:
        filters.append("format=yuv444p")
    elif job.info.alpha or job.info.rgb_pixels:
        filters.extend(["scale=out_color_matrix=bt709:out_range=tv", "format=yuv444p"])
    else:
        matrix, color_range = _input_color_params(job.info)
        filters.extend([
            f"scale=in_color_matrix={matrix}:in_range={color_range}:out_color_matrix=bt709:out_range=tv",
            "format=yuv444p",
        ])

    out_w, out_h = gif_output_size(job)
    quality = max(1, min(100, int(job.gif_quality)))

    producer = [
        executable("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:2", "-nostats",
        *_input_args(job),
        "-map", f"0:{job.info.video_index}", "-an", "-sn",
        "-vf", ",".join(filters),
        "-f", "yuv4mpegpipe", "-",
    ]
    consumer = [
        binary,
        "-q",
        "--fps", _gifski_fps(effective_fps),
        "-W", str(out_w),
        "-H", str(out_h),
        "--y4m-color-override", "bt709",
        "--repeat", "0",
        "-Q", str(quality),
        "-o", str(job.temporary_output),
        "-",
    ]
    fallback = (
        (lambda: build_ffmpeg_gif_commands(job)[0])
        if allow_fallback and job.palette is not None
        else None
    )
    stage = PipeStage(
        producer=producer,
        consumer=consumer,
        consumer_name="gifski",
        cleanup_path=job.temporary_output,
        fallback=fallback,
    )
    return stage, warning


def build_gif_commands(job: ExportJob, *, env=os.environ) -> tuple[list[list[str] | PipeStage], str]:
    """Build GIF export stages: FFmpeg -> gifski pipe when available, else 2-pass FFmpeg."""
    if job.duration <= 0:
        raise RuntimeError("Out must be later than In")
    if gif_encoder(env) == "gifski":
        gifski_path = gifski_executable()
        if gifski_path is not None:
            stage, warning = build_gifski_stage(job, gifski_path)
            return [stage], warning
    return build_ffmpeg_gif_commands(job)


def png_pattern(folder: Path, stem: str, frame_count: int) -> Path:
    """T19b: name_0300.png … — at least 4 digits, more for long sources."""
    digits = max(4, len(str(max(0, frame_count))))
    return folder / f"{stem}_%0{digits}d.png"


def build_png_command(job: ExportJob) -> tuple[list[str], str]:
    """PNG sequence straight into the target folder (frames written so far stay on cancel).
    `job.final_output` is the pattern (…/name_%04d.png)."""
    if job.duration <= 0:
        raise RuntimeError("Out must be later than In")
    filters, _tags, warning = video_filters(job.info, job.crop, job.scale, job.fps, gif=True,
                                            keep_alpha=True, output_size=job.output_size)
    filters += to_rgb(job.info, "rgba" if job.info.alpha else "rgb24")
    command = [
        executable("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
        "-progress", "pipe:1", "-nostats",
        *_input_args(job),
        "-map", f"0:{job.info.video_index}", "-an", "-sn",
        "-vf", ",".join(filters),
        *(["-start_number", str(job.start_number)] if "%" in job.final_output.name
          else ["-frames:v", "1", "-update", "1"]),         # 12.21a: one frame, one file
        *(["-fps_mode", "passthrough"] if job.info.sequence is not None else []),
        "-f", "image2", "-y", str(job.final_output),
    ]
    return command, warning


def build_frame_command(source: Path, info: MediaInfo, time: float,
                        crop: CropRect | None, scale: float, *,
                        output_size: tuple[int, int] | None = None) -> list[str]:
    """T19a: one exact frame as PNG on stdout (Copy Frame)."""
    filters, _tags, _warning = video_filters(
        info, crop, scale, None, gif=True, keep_alpha=True, output_size=output_size)
    filters += to_rgb(info, "rgba" if info.alpha else "rgb24")
    if info.sequence is not None:          # T36: the frame's own file
        total = len(info.sequence.files)
        index = max(0, min(total - 1, int(math.floor(time * info.fps + 0.75))))
        seek = ["-i", str(info.sequence.frame(index))]
    else:
        seek = ["-ss", seconds(time), "-i", str(source)]
    return [
        executable("ffmpeg"), "-hide_banner", "-nostdin", "-loglevel", "error",
        *seek,
        "-map", f"0:{info.video_index}", "-an", "-sn",
        "-vf", ",".join(filters), "-frames:v", "1",
        "-f", "image2pipe", "-c:v", "png", "-",
    ]


def palette_path(target: Path) -> Path:
    return unique_path(target.with_name(f"{target.stem}.palette-tmp.png"))


# --------------------------------------------------------------- files


def temporary_output(target: Path) -> Path:
    return target.with_name(f".{target.stem}.qtc-{uuid.uuid4().hex[:8]}.tmp{target.suffix}")


def same_path(first: Path, second: Path) -> bool:
    return os.path.normcase(os.path.abspath(first)) == os.path.normcase(os.path.abspath(second))


def unique_path(path: Path) -> Path:
    candidate = path
    counter = 2
    while candidate.exists():
        candidate = path.with_name(f"{path.stem}-{counter}{path.suffix}")
        counter += 1
    return candidate


def replace_with_retry(source: Path, target: Path, attempts: int = 15, delay: float = 0.2) -> None:
    """os.replace that waits for players / antivirus / Dropbox to release the file."""
    for attempt in range(attempts):
        try:
            os.replace(source, target)
            return
        except PermissionError:
            if attempt == attempts - 1:
                raise
            time.sleep(delay)


def commit_output(temporary: Path, target: Path) -> None:
    """Move the verified file into place. Raises if it fails; temp file is kept."""
    replace_with_retry(temporary, target)


# -------------------------------------------------------------- worker


_PIPE_WRITE_ERROR_MARKERS = (
    "broken pipe",
    "error submitting a packet to the muxer",
    "error muxing a packet",
    "error writing trailer",
    "error closing file",
    "yuv4mpegpipe",
    "terminating thread with return code",
    "task finished with error code",
    "last message repeated",
)


def _is_pipe_write_error(lines: list[str]) -> bool:
    """True when FFmpeg stderr contains only downstream broken-pipe / muxer errors."""
    if not lines:
        return True
    return all(any(marker in line.lower() for marker in _PIPE_WRITE_ERROR_MARKERS) for line in lines)


def _drain_stream(stream, lines: list[str], limit: int = 50) -> None:
    try:
        for raw in stream:
            text = raw.decode("utf-8", "replace").strip() if isinstance(raw, bytes) else raw.strip()
            if text:
                lines.append(text)
                if len(lines) > limit:
                    del lines[:-limit]
    except OSError:
        pass
    finally:
        try:
            stream.close()
        except OSError:
            pass


class ExportWorker(QThread):
    progress_changed = Signal(int, int, int)   # stage (0-based), stage count, percent
    completed = Signal(bool, str)

    def __init__(self, commands: Sequence[list[str] | PipeStage], duration: float, parent=None):
        super().__init__(parent)
        self.commands = list(commands)
        self.duration = max(0.001, duration)
        self._proc_lock = threading.Lock()
        self._processes: list[subprocess.Popen] = []
        self._cancelled = False

    def cancel(self) -> None:
        with self._proc_lock:
            self._cancelled = True
            processes = list(self._processes)
        for process in processes:
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass

    @staticmethod
    def _finish_process(process: subprocess.Popen, *, cancelled: bool) -> int:
        if cancelled:
            try:
                return process.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                try:
                    process.kill()
                except OSError:
                    pass
                return process.wait()
        return process.wait()

    @staticmethod
    def _parse_out_time(value: str) -> float:
        try:
            hours, minutes, secs = value.split(":")
            return int(hours) * 3600 + int(minutes) * 60 + float(secs)
        except (ValueError, TypeError):
            return 0.0

    def _consume_progress_line(self, line: str, last_percent: int, stage: int, total: int,
                               log_lines: list[str]) -> int:
        current = None
        if line.startswith("out_time_ms="):
            # Despite the name, FFmpeg reports microseconds here.
            try:
                current = int(line.split("=", 1)[1]) / 1_000_000
            except ValueError:
                pass
        elif line.startswith("out_time="):
            current = self._parse_out_time(line.split("=", 1)[1])

        if current is not None:
            percent = max(0, min(99, round(current / self.duration * 100)))
            if percent > last_percent:
                last_percent = percent
                self.progress_changed.emit(stage, total, percent)
            return last_percent

        if "=" in line and line.split("=", 1)[0].replace("_", "").isalnum() \
                and " " not in line.split("=", 1)[0]:
            return last_percent  # other -progress keys
        log_lines.append(line)
        return last_percent

    def run(self) -> None:
        try:
            total = len(self.commands)
            for stage, command in enumerate(self.commands):
                if self._cancelled:
                    self.completed.emit(False, "")
                    return
                if isinstance(command, PipeStage):
                    ok, error, fallback_ok = self._run_pipe_stage(command, stage, total)
                    if not ok and fallback_ok and not self._cancelled and command.fallback is not None:
                        if command.cleanup_path is not None:
                            try:
                                command.cleanup_path.unlink(missing_ok=True)
                            except OSError:
                                pass
                        fallback_commands = command.fallback()
                        ok, error = self._run_stages(fallback_commands)
                    if not ok:
                        self.completed.emit(False, "" if self._cancelled else error)
                        return
                else:
                    ok, error = self._run_stage(command, stage, total)
                    if not ok:
                        self.completed.emit(False, "" if self._cancelled else error)
                        return
            self.completed.emit(True, "")
        except Exception as exc:
            self.completed.emit(False, str(exc))
        finally:
            with self._proc_lock:
                self._processes.clear()

    def _run_stages(self, commands: list[list[str]]) -> tuple[bool, str]:
        total = len(commands)
        for stage, command in enumerate(commands):
            if self._cancelled:
                return False, ""
            ok, error = self._run_stage(command, stage, total)
            if not ok:
                return False, error
        return True, ""

    def _run_stage(self, command: list[str], stage: int, total: int) -> tuple[bool, str]:
        log_lines: list[str] = []
        last_percent = -1
        self.progress_changed.emit(stage, total, 0)
        process = subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=CREATE_NO_WINDOW,
        )
        with self._proc_lock:
            self._processes = [process]
            cancelled = self._cancelled
        if cancelled:
            self.cancel()

        assert process.stdout is not None
        for raw_line in process.stdout:
            line = raw_line.strip()
            if line:
                last_percent = self._consume_progress_line(line, last_percent, stage, total, log_lines)

        return_code = self._finish_process(process, cancelled=self._cancelled)
        with self._proc_lock:
            self._processes.clear()
        if self._cancelled:
            return False, ""
        if return_code != 0:
            details = "\n".join(log_lines[-25:])
            return False, details or f"FFmpeg exited with code {return_code}"
        return True, ""

    def _run_pipe_stage(self, pipe: PipeStage, stage: int, total: int) -> tuple[bool, str, bool]:
        """Run producer -> consumer binary pipe. Return (ok, error, fallback_eligible)."""
        producer_logs: list[str] = []
        consumer_logs: list[str] = []
        last_percent = -1
        self.progress_changed.emit(stage, total, 0)

        producer = subprocess.Popen(
            pipe.producer,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            creationflags=CREATE_NO_WINDOW,
        )
        assert producer.stdout is not None and producer.stderr is not None
        try:
            consumer = subprocess.Popen(
                pipe.consumer,
                stdin=producer.stdout,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.PIPE,
                creationflags=CREATE_NO_WINDOW,
            )
        except OSError as exc:
            try:
                producer.stdout.close()
                producer.stderr.close()
            except OSError:
                pass
            try:
                producer.terminate()
            except OSError:
                pass
            self._finish_process(producer, cancelled=True)
            return False, f"Could not start {pipe.consumer_name}: {exc}", not self._cancelled

        # Release parent's read handle so EOF and broken-pipe propagate cleanly.
        producer.stdout.close()
        with self._proc_lock:
            self._processes = [producer, consumer]
            cancelled = self._cancelled
        if cancelled:
            self.cancel()

        assert consumer.stderr is not None
        drain = threading.Thread(
            target=_drain_stream, args=(consumer.stderr, consumer_logs), daemon=True,
        )
        drain.start()

        try:
            for raw_bytes in producer.stderr:
                line = raw_bytes.decode("utf-8", "replace").strip()
                if line:
                    last_percent = self._consume_progress_line(
                        line, last_percent, stage, total, producer_logs,
                    )
        finally:
            try:
                producer.stderr.close()
            except OSError:
                pass

        producer_rc = self._finish_process(producer, cancelled=self._cancelled)
        consumer_rc = self._finish_process(consumer, cancelled=self._cancelled)
        drain.join(timeout=2.0)
        with self._proc_lock:
            self._processes.clear()

        if self._cancelled:
            return False, "", False
        if producer_rc == 0 and consumer_rc == 0:
            return True, "", False
        if producer_rc != 0 and not _is_pipe_write_error(producer_logs):
            details = "\n".join(producer_logs[-25:])
            return False, details or f"FFmpeg exited with code {producer_rc}", False
        if consumer_rc != 0:
            details = "\n".join(consumer_logs[-25:])
            return False, details or f"{pipe.consumer_name} exited with code {consumer_rc}", True
        details = "\n".join(producer_logs[-25:])
        return False, details or f"FFmpeg exited with code {producer_rc}", False


# E4 (T97): decoder per file. Hardware decoder init costs ~110–130 ms before the first
# frame; for ≤ 1080p 8-bit H.264 & co. the CPU decodes the first frame sooner (bench
# 2026-11-15: 1080p −50…−110 ms, 4K +80 ms with hwdec=no). Bigger / HEVC / AV1 / 10-bit
# keep the hardware decoder.
SOFTWARE_CODECS = {"h264", "mpeg4", "vp8", "vp9"}
SOFTWARE_MAX_PIXELS = 1920 * 1088
_DEEP_PIX_FMT = re.compile(r"p0\d\d|\d{2}(le|be)$")      # yuv420p10le, p010le, …


def mpv_opts_env(env=os.environ) -> dict[str, str]:
    """QTC_MPV_OPTS="name=value name2=value2" (or ';'-separated — the bench's --env splits
    on spaces) → {name_with_underscores: value}."""
    result = {}
    for item in env.get("QTC_MPV_OPTS", "").replace(";", " ").split():
        name, _, value = item.partition("=")
        if name.strip():
            result[name.strip().replace("-", "_")] = value.strip() or "yes"
    return result


def hwdec_for(info: MediaInfo | None, env=os.environ, cpus: int | None = None) -> str | None:
    """mpv `hwdec` for this file as a per-file loadfile option, or None = the global
    default (auto-copy). QTC_HWDEC=<value> forces one value for every file; hwdec given
    in QTC_MPV_OPTS (older bench commands) or QTC_SAFE_GL (tests) turn the choice off."""
    forced = env.get("QTC_HWDEC", "").strip()
    if forced:
        return forced
    if env.get("QTC_SAFE_GL") or "hwdec" in mpv_opts_env(env):
        return None
    if info is None or info.sequence is not None:      # unknown yet / images: default
        return None
    if (MAC_DIRECT_HEVC and info.codec == "hevc" and info.width >= 3840
            and info.pix_fmt in ("yuv420p", "yuv420p10le", "nv12", "p010le")):
        return "videotoolbox"
    if MAC_DIRECT_PRORES and info.prores:
        # Direct VT can stall for ~200 ms on 4K XQ even when mpv reports no drops.
        return "auto-copy" if info.large_prores_xq else "videotoolbox"
    if (cpus or os.cpu_count() or 1) < 4:               # weak CPU: keep the GPU decoding
        return "auto-copy"
    fmt = info.pix_fmt or ""
    if (info.codec in SOFTWARE_CODECS and fmt and not _DEEP_PIX_FMT.search(fmt)
            and info.width * info.height <= SOFTWARE_MAX_PIXELS):
        return "no"
    return "auto-copy"


# E4 build 2: intra-only sources (ProRes, PNG sequences…) open sooner with 4 decoder
# threads than with mpv's auto (one per core): bench 2026-11-15 — 2160² ProRes −53 ms,
# sequence −21 ms to the first frame; long-GOP H.264 got slower (+46 ms) → intra only.
INTRA_THREADS = 4


def decoder_options(info: MediaInfo | None, env=os.environ, cpus: int | None = None) -> str:
    """Per-file loadfile options for the decoder ("hwdec=no,vd-lavc-threads=4"), "" = the
    global defaults. vd-lavc-threads in QTC_MPV_OPTS turns the thread choice off."""
    parts = []
    hwdec = hwdec_for(info, env, cpus)
    if hwdec:
        parts.append(f"hwdec={hwdec}")
    # The four-thread startup preset could not sustain 24 fps on 4K ProRes XQ.
    # Leave thread selection to mpv for these clips, as for other large sources.
    if info is not None and info.intra_only and not info.large_prores_xq:
        parts.append(intra_threads_option(env, cpus))
    return ",".join(p for p in parts if p)


def intra_threads_option(env=os.environ, cpus: int | None = None) -> str:
    """vd-lavc-threads for intra-only sources (ProRes, sequences…), "" = mpv's auto. Also
    used for a sequence preloaded before its probe is done (T96: always intra-only)."""
    if "vd_lavc_threads" in mpv_opts_env(env) or (cpus or os.cpu_count() or 1) <= INTRA_THREADS:
        return ""
    return f"vd-lavc-threads={INTRA_THREADS}"


class Probe:
    """E2 (55c): ffprobe in a background thread, started before the window is built.

    `result()` waits for it (normally already finished) and re-raises its error."""

    def __init__(self, path: Path, *, sequence: ImageSequence | None = None,
                 cloud: bool | None = None):
        import threading

        self.path = path.expanduser().resolve()
        self._info: MediaInfo | None = None
        self._error: BaseException | None = None
        self._lock = threading.Lock()
        self._proc = None
        self._cancelled = False
        # T96: the frame list, set by the thread before its ffprobe (a preload needs no
        # more than the list) — read without waiting via `sequence`.
        self.sequence: ImageSequence | None = sequence
        # T151: sticky cloud-wait state across the probe lifecycle, even if the OS
        # clears the cloud attribute while ffprobe is still running.
        self._cloud = bool(cloud) or early_probe.is_cloud_probe(self.path) or early_probe.is_cloud_placeholder(self.path)
        if sequence is not None and not self._cloud:
            self._cloud = early_probe.is_cloud_placeholder(sequence.first_file)
        self._cloud_known = threading.Event()
        if not is_image(self.path) or sequence is not None or self._cloud:
            self._cloud_known.set()
        self._thread = threading.Thread(target=self._run, name="ffprobe", daemon=True)
        self._thread.start()

    def _set_process(self, proc) -> None:
        with self._lock:
            if self._cancelled and proc is not None:
                try:
                    proc.terminate()
                except OSError:
                    pass
                return
            self._proc = proc

    def _run(self) -> None:
        from . import startup_log

        try:
            if is_image(self.path):
                if self.sequence is not None:
                    sequence = self.sequence
                else:
                    raw_sequence = early_probe.take_sequence(self.path)
                    sequence = (ImageSequence(*raw_sequence) if raw_sequence is not None
                                else find_sequence(self.path))  # E4 (T99): where seq time goes
                    self.sequence = sequence
                    startup_log.mark(f"probe thread: sequence listed, {len(sequence.files)} frames")
                if not self._cloud:
                    self._cloud = (early_probe.is_cloud_probe(self.path)
                                   or early_probe.is_cloud_placeholder(sequence.first_file))
                self._cloud_known.set()
                self._info = probe_sequence(sequence, on_process=self._set_process,
                                            cloud=self._cloud)
                startup_log.mark("probe thread: sequence probed")
            else:
                if not self._cloud:
                    self._cloud = early_probe.is_cloud_probe(self.path)
                self._cloud_known.set()
                quick = sys.platform == "darwin" and self.path.suffix.lower() == ".mp4"
                self._info = probe_media(self.path, keyframes_first=quick,
                                         on_process=self._set_process, cloud=self._cloud)
                startup_log.mark("probe thread: ffprobe done")
        except BaseException as exc:      # handed to the GUI thread in result()
            self._error = exc
        finally:
            self._cloud_known.set()

    def is_cloud(self) -> bool:
        return self._cloud or early_probe.is_cloud_probe(self.path)

    def wait_cloud_known(self) -> bool:
        """Wait for fast metadata-only sequence discovery if needed, then return is_cloud()."""
        self._cloud_known.wait()
        return self.is_cloud()

    def done(self) -> bool:
        return not self._thread.is_alive()

    def cancel(self) -> None:
        with self._lock:
            self._cancelled = True
            proc = self._proc
        if proc is not None:
            try:
                proc.terminate()
            except OSError:
                pass
        early_probe.cancel(self.path)

    def peek(self) -> MediaInfo | None:
        """The result if the thread is already done (never waits), else None."""
        if self._thread.is_alive() or self._error is not None:
            return None
        return self._info

    def ready_within(self, timeout: float) -> bool:
        """Wait at most timeout seconds for a successful startup probe."""
        self._thread.join(timeout)
        return self.peek() is not None

    def result(self) -> MediaInfo:
        self._thread.join()
        if self._error is not None:
            raise self._error
        assert self._info is not None
        return self._info
