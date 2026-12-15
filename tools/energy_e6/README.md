# macOS playback prototype · E8.1c

Review only. This snapshot builds on #60 (E7) and #59 (E6.1). Keep the stack unmerged. Use this directory as the source baseline for E8.2. The normal application, Windows build and packaging are unchanged.

## Run on Apple Silicon

Use the project Python environment, Xcode command line tools and Homebrew mpv and FFmpeg under /opt/homebrew. The local libmpv must link AudioUnit directly. From the repository root run `zsh tools/energy_e6/run.zsh --check` to compile, load and import without opening a window. Replace `--check` with a clip path for interactive playback. The launcher uses isolated temporary settings, starts muted and patches only a temporary copy of libmpv. Local recording probes and timing diagnostics are excluded.

## Changes since E7

- [player.py](player.py) and [gain.c](gain.c) fade the outgoing audio before file probing and match the incoming playlist entry before restoring playback. Check interrupted swaps, unsupported output layouts, device changes and fallback.
- After long pauses the player waits for the audio reload, exact seek and matching playback restart. Cancellation invalidates pending replies. A brief guard limits backward time updates on resume.
- [native.mm](native.mm) serializes renderer writes on the worker and checks the request version before publishing. Field 22 retains the displayed buffer when a newer frame has already been queued. Releasing after a rest reuses the pinned index.
- ScrubView samples coarse drag requests every 24 ms while motion continues. Rest and release discard pending previews. Fine seeks bypass sampling. AudioWindow restores the E1-Trim hover fix retained in E2 using the existing poll. The experimental E1 surface pool and E2 hidden-overlay optimization remain excluded.

## Regression checks

These observations come from separately packaged local builds on an M4 Pro. The source runner passed compilation and import. Its Homebrew libmpv targeted macOS 27.2 while the linker targeted 27.0. Older systems remain unverified.

1. Drag rapidly in both directions on a long H.264 MKV, stop briefly and release. The picture should stay put and the playhead should follow it. In two E8.1b runs all 96 drags updated the preview and settled on the pinned frame. Six briefly reported a different renderer buffer in early samples. Screen visibility remains unconfirmed.
2. Check exact zoomed and Alt seeks, then release during playback. All 20 exact seeks landed within 494 ms on the test clip. All 12 playback resumes succeeded. Verify both Trim edges after Hide UI, pointer exit and re-entry. The E8.1c hover test passed and the user confirmed the fix.
3. Switch between H.264 and ProRes during playback and pause. Listen for clicks. E7.1c passed a local listening check. E7.2 passed 120 accelerated wakes and a ten-minute pause. Repeat audio tests on the integrated build.
4. E8.2 covers zoom memory, 10-bit loops, fallback, JKL, timestamp handling and shutdown. E9 covers the outgoing picture shrinking on replacement.

## Battery results · M4 Pro · 14 Dec 2026

Whole-system watts on battery, audio decoding active at zero output. One pass per player per row, starting at 02:00. Interpolated battery accumulator deltas over matching intervals. No reported frame losses during those intervals. Fullscreen VLC losses verified from raw stats because the parser missed its labels.

| Workload and order | 1.1.0 | E7 | VLC | CPU 1.1.0 → E7 (% of one core) |
|---|---:|---:|---:|---:|
| H.264 1080p MKV, 960 × 540 pt at 2×, E7 → release → VLC, 85–310 s of 350 s | 7.72 | 6.63 | 7.38 | 47.1 → 26.0 |
| HEVC 4K MKV, fullscreen, VLC → release → E7, 175–425 s of 480 s | 5.92 | 4.11 | 4.15 | 22.9 → 9.8 |

H.264 release used software decode, E7 used VideoToolbox. Both HEVC paths used VideoToolbox. The previous windowed VLC run measured 5.78 W. Reverse the order within each workload before claiming a lead over VLC. These data do not isolate the audio changes.
