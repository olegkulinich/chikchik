"""Regression tests for T151 (Windows online-only cloud placeholder opening)."""
from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from chikchik import backend, early_probe


def _fake_media_json() -> str:
    return json.dumps({
        "format": {"duration": "2.0"},
        "streams": [{
            "index": 0,
            "codec_type": "video",
            "codec_name": "prores",
            "profile": "HQ",
            "width": 1920,
            "height": 1080,
            "pix_fmt": "yuv422p10le",
            "avg_frame_rate": "24/1",
        }],
    })


def _fake_image_json() -> str:
    return json.dumps({
        "streams": [{
            "width": 640,
            "height": 360,
            "pix_fmt": "rgb24",
            "codec_name": "png",
        }],
    })


def _make_stub_window():
    """Minimal MainWindow stand-in for testing _open_path_now / _preload_sequence_url."""
    from chikchik.main_window import MainWindow

    waited: list[tuple[Path, object]] = []
    opened: list[tuple[Path, backend.MediaInfo]] = []
    errors: list[tuple[str, str]] = []
    win = SimpleNamespace(
        worker=None,
        _probe=None,
        _preload_list=None,
        _cancel_pending_open=lambda: None,
        _jkl_end=lambda: None,
        _wait_for_cloud_probe=lambda path, probe: waited.append((path, probe)),
        _open_info=lambda path, info: opened.append((path, info)),
        _sequence_fps=lambda: 25.0,
        _error=lambda title, text: errors.append((title, text)),
        _format_open_error=MainWindow._format_open_error,
        video=SimpleNamespace(cancel_preload=lambda: None),
    )
    return MainWindow, win, waited, opened, errors


class CloudOpenTests(unittest.TestCase):
    def setUp(self) -> None:
        early_probe._reset()
        self._tmp = tempfile.TemporaryDirectory(prefix="chikchik_t151_test_")
        self.tmp = Path(self._tmp.name).resolve()

    def tearDown(self) -> None:
        early_probe.cancel()
        early_probe._reset()
        self._tmp.cleanup()

    def test_cloud_placeholder_flags(self) -> None:
        sample = self.tmp / "clip.mov"
        sample.write_bytes(b"0")
        with mock.patch.object(early_probe.sys, "platform", "win32"):
            for attrs, expected in [
                (0x00000020, False),  # ARCHIVE
                (0x00001000, True),   # OFFLINE
                (0x00040000, True),   # RECALL_ON_OPEN
                (0x00400000, True),   # RECALL_ON_DATA_ACCESS
                (0x00400020, True),   # ARCHIVE | RECALL_ON_DATA_ACCESS
                (0xFFFFFFFF, False),  # INVALID_FILE_ATTRIBUTES
            ]:
                with mock.patch.object(early_probe, "_get_file_attributes", lambda _p, a=attrs: a):
                    self.assertIs(early_probe.is_cloud_placeholder(sample), expected, f"0x{attrs:x}")
        with mock.patch.object(early_probe.sys, "platform", "darwin"):
            self.assertFalse(early_probe.is_cloud_placeholder(sample))

    def test_timeout_error_is_human_readable(self) -> None:
        with self.assertRaises(RuntimeError) as ctx:
            backend._run([sys.executable, "-c", "import time; time.sleep(5)", "big_prores.mov"], timeout=0.15)
        msg = str(ctx.exception)
        self.assertIn("Timed out", msg)
        self.assertIn("big_prores.mov", msg)
        self.assertNotIn("Command '[", msg)
        self.assertNotIn(sys.executable, msg)

    def test_mixed_sequence_direct_open_does_not_block_gui(self) -> None:
        """Finding #1 (direct open): local frame opened, first frame is cloud-only."""
        f1 = self.tmp / "shot_0001.png"
        f2 = self.tmp / "shot_0002.png"
        f1.write_bytes(b"png1")
        f2.write_bytes(b"png2")

        gate = threading.Event()
        seen_timeouts: list[float | None] = []

        def slow_run(command, timeout=30, on_process=None):
            seen_timeouts.append(timeout)
            gate.wait(timeout=5.0)
            return subprocess.CompletedProcess(command, 0, _fake_image_json(), "")

        MainWindow, win, waited, opened, errors = _make_stub_window()
        with (
            mock.patch.object(early_probe, "is_cloud_placeholder",
                              side_effect=lambda p: Path(p).name == "shot_0001.png"),
            mock.patch.object(backend, "executable", return_value="ffprobe"),
            mock.patch.object(backend, "_run", side_effect=slow_run),
        ):
            t0 = time.monotonic()
            MainWindow._open_path_now(win, f2, probe=None)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.5, "GUI thread blocked on mixed-availability sequence")
            self.assertEqual(len(waited), 1)
            self.assertEqual(len(opened), 0)
            self.assertEqual(len(errors), 0)
            probe = waited[0][1]
            self.assertTrue(probe.is_cloud())
            self.assertFalse(probe.done())
            gate.set()
            info = probe.result()
            self.assertEqual(info.width, 640)
            self.assertEqual(seen_timeouts, [None])

    def test_mixed_sequence_startup_probe_skips_preload_and_waits_async(self) -> None:
        """Finding #1 (startup probe): Probe(local_frame) detects cloud first_file."""
        f1 = self.tmp / "shot_0001.png"
        f2 = self.tmp / "shot_0002.png"
        f1.write_bytes(b"png1")
        f2.write_bytes(b"png2")

        gate = threading.Event()
        seen_timeouts: list[float | None] = []

        def slow_run(command, timeout=30, on_process=None):
            seen_timeouts.append(timeout)
            gate.wait(timeout=5.0)
            return subprocess.CompletedProcess(command, 0, _fake_image_json(), "")

        MainWindow, win, waited, opened, errors = _make_stub_window()
        with (
            mock.patch.object(early_probe, "is_cloud_placeholder",
                              side_effect=lambda p: Path(p).name == "shot_0001.png"),
            mock.patch.object(backend, "executable", return_value="ffprobe"),
            mock.patch.object(backend, "_run", side_effect=slow_run),
        ):
            probe = backend.Probe(f2)
            self.assertTrue(probe.wait_cloud_known())
            win._probe = probe
            # Preload must refuse to build an mf:// list when the sequence is cloud-backed.
            self.assertIsNone(MainWindow._preload_sequence_url(win))

            t0 = time.monotonic()
            MainWindow._open_path_now(win, f2, probe=probe)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.5, "GUI thread blocked on startup mixed-availability sequence")
            self.assertEqual(len(waited), 1)
            self.assertIs(waited[0][1], probe)
            self.assertEqual(len(opened), 0)
            self.assertEqual(len(errors), 0)
            gate.set()
            info = probe.result()
            self.assertEqual(info.width, 640)
            self.assertEqual(seen_timeouts, [None])

    def test_early_probe_mixed_sequence_sticky_cloud_survives_flag_clear(self) -> None:
        """Combined #1 + #2: early_probe on local frame with cloud first_file, flag clears mid-probe."""
        f1 = self.tmp / "seq_0001.png"
        f2 = self.tmp / "seq_0002.png"
        f1.write_bytes(b"p1")
        f2.write_bytes(b"p2")

        first_is_cloud = True
        started = threading.Event()
        gate = threading.Event()
        seen_timeouts: list[float | None] = []

        class FakeProc:
            returncode = 0

            def communicate(self, timeout=None):
                seen_timeouts.append(timeout)
                started.set()
                gate.wait(timeout=5.0)
                return (_fake_image_json(), "")

            def terminate(self):
                gate.set()

            def kill(self):
                gate.set()

        MainWindow, win, waited, opened, errors = _make_stub_window()
        with (
            mock.patch.object(early_probe.sys, "platform", "win32"),
            mock.patch.object(
                early_probe, "is_cloud_placeholder",
                side_effect=lambda p: first_is_cloud and Path(p).name == "seq_0001.png",
            ),
            mock.patch.object(early_probe, "_find_ffprobe", return_value="ffprobe"),
            mock.patch("subprocess.Popen", return_value=FakeProc()),
        ):
            self.assertTrue(early_probe.start([str(f2)]))
            self.assertTrue(started.wait(timeout=2.0))
            # Cloud flag clears on seq_0001.png while early_probe's ffprobe is still running.
            first_is_cloud = False
            self.assertTrue(early_probe.is_cloud_probe(f2))
            self.assertTrue(early_probe.is_cloud_probe(f1))

            probe = backend.Probe(f2)
            self.assertTrue(probe.wait_cloud_known())

            t0 = time.monotonic()
            MainWindow._open_path_now(win, f2, probe=probe)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.5)
            self.assertEqual(len(waited), 1)
            self.assertIs(waited[0][1], probe)
            gate.set()
            info = probe.result()
            self.assertEqual(info.width, 640)
            self.assertEqual(seen_timeouts, [None])

    def test_cloud_flag_clears_mid_probe_stays_nonblocking(self) -> None:
        """Finding #2: cloud flag clears while Probe is running with timeout=None."""
        clip = self.tmp / "big_prores.mov"
        clip.write_bytes(b"mov")

        is_cloud_now = True
        started = threading.Event()
        gate = threading.Event()
        seen_timeouts: list[float | None] = []

        def slow_run(command, timeout=30, on_process=None):
            seen_timeouts.append(timeout)
            started.set()
            gate.wait(timeout=5.0)
            return subprocess.CompletedProcess(command, 0, _fake_media_json(), "")

        MainWindow, win, waited, opened, errors = _make_stub_window()
        with (
            mock.patch.object(early_probe, "is_cloud_placeholder", side_effect=lambda _p: is_cloud_now),
            mock.patch.object(backend, "executable", return_value="ffprobe"),
            mock.patch.object(backend, "_run", side_effect=slow_run),
        ):
            probe = backend.Probe(clip)
            self.assertTrue(started.wait(timeout=2.0))
            # OS clears the cloud placeholder flag while ffprobe is still running.
            is_cloud_now = False
            self.assertFalse(early_probe.is_cloud_placeholder(clip))
            self.assertTrue(probe.is_cloud())

            t0 = time.monotonic()
            MainWindow._open_path_now(win, clip, probe=probe)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.5, "GUI thread fell back to blocking probe.result()")
            self.assertEqual(len(waited), 1)
            self.assertIs(waited[0][1], probe)
            self.assertEqual(len(opened), 0)
            self.assertEqual(len(errors), 0)
            gate.set()
            info = probe.result()
            self.assertEqual(info.width, 1920)
            self.assertEqual(seen_timeouts, [None])

    def test_early_probe_sticky_cloud_state_survives_flag_clear(self) -> None:
        """Finding #2 (early_probe handoff): cloud flag clears before Probe() is created."""
        clip = self.tmp / "early_cloud.mov"
        clip.write_bytes(b"mov")

        is_cloud_now = True
        started = threading.Event()
        gate = threading.Event()
        seen_timeouts: list[float | None] = []

        class FakeProc:
            returncode = 0

            def communicate(self, timeout=None):
                seen_timeouts.append(timeout)
                started.set()
                gate.wait(timeout=5.0)
                return (_fake_media_json(), "")

            def terminate(self):
                gate.set()

            def kill(self):
                gate.set()

        MainWindow, win, waited, opened, errors = _make_stub_window()
        with (
            mock.patch.object(early_probe.sys, "platform", "win32"),
            mock.patch.object(early_probe, "is_cloud_placeholder", side_effect=lambda _p: is_cloud_now),
            mock.patch.object(early_probe, "_find_ffprobe", return_value="ffprobe"),
            mock.patch("subprocess.Popen", return_value=FakeProc()),
        ):
            self.assertTrue(early_probe.start([str(clip)]))
            self.assertTrue(started.wait(timeout=2.0))
            # Flag clears BEFORE Probe() is even constructed.
            is_cloud_now = False
            self.assertTrue(early_probe.is_cloud_probe(clip))

            probe = backend.Probe(clip)
            self.assertTrue(probe.is_cloud())

            t0 = time.monotonic()
            MainWindow._open_path_now(win, clip, probe=probe)
            elapsed = time.monotonic() - t0

            self.assertLess(elapsed, 0.5)
            self.assertEqual(len(waited), 1)
            self.assertIs(waited[0][1], probe)
            gate.set()
            info = probe.result()
            self.assertEqual(info.width, 1920)
            self.assertEqual(seen_timeouts, [None])

    def test_local_files_keep_fast_sync_path_and_30s_timeout(self) -> None:
        """Normal local video and sequence stay synchronous with timeout=30."""
        clip = self.tmp / "local.mov"
        clip.write_bytes(b"mov")
        f1 = self.tmp / "loc_0001.png"
        f2 = self.tmp / "loc_0002.png"
        f1.write_bytes(b"p1")
        f2.write_bytes(b"p2")

        seen_timeouts: list[float | None] = []

        def fast_run(command, timeout=30, on_process=None):
            seen_timeouts.append(timeout)
            payload = _fake_image_json() if command[-1].endswith(".png") else _fake_media_json()
            return subprocess.CompletedProcess(command, 0, payload, "")

        MainWindow, win, waited, opened, errors = _make_stub_window()
        with (
            mock.patch.object(early_probe, "is_cloud_placeholder", return_value=False),
            mock.patch.object(backend, "executable", return_value="ffprobe"),
            mock.patch.object(backend, "_run", side_effect=fast_run),
        ):
            MainWindow._open_path_now(win, clip, probe=None)
            MainWindow._open_path_now(win, f2, probe=None)

        self.assertEqual(len(waited), 0)
        self.assertEqual(len(opened), 2)
        self.assertEqual(len(errors), 0)
        self.assertEqual(seen_timeouts, [30, 30])

    def test_probe_cancel_terminates_cloud_subprocess(self) -> None:
        clip = self.tmp / "cancel_cloud.mov"
        clip.write_bytes(b"mov")

        def slow_probe(path, *, keyframes_first=False, on_process=None, cloud=None):
            self.assertTrue(cloud)
            backend._run(
                [sys.executable, "-c", "import time; time.sleep(10)", str(path)],
                timeout=None,
                on_process=on_process,
            )
            raise RuntimeError("cancelled")

        with (
            mock.patch.object(early_probe, "is_cloud_placeholder", return_value=True),
            mock.patch.object(backend, "probe_media", side_effect=slow_probe),
        ):
            t0 = time.monotonic()
            probe = backend.Probe(clip)
            time.sleep(0.15)
            self.assertFalse(probe.done())
            probe.cancel()
            deadline = time.monotonic() + 3.0
            while not probe.done() and time.monotonic() < deadline:
                time.sleep(0.02)
            self.assertTrue(probe.done())
            self.assertLess(time.monotonic() - t0, 2.0)


if __name__ == "__main__":
    unittest.main()
