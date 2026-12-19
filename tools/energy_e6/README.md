# macOS playback prototype · E9.4

Review only. This prototype builds on #62 (E9.1, d941c28), #61 (E8.1c, 72f1120), #60 (E7) and #59 (E6.1). Keep the stack unmerged. The normal application, Windows build and packaging are unchanged.

## Run on Apple Silicon

Use the project Python environment, Xcode command line tools and Homebrew mpv and FFmpeg under /opt/homebrew. The local libmpv must link AudioUnit directly. From the repository root run `zsh tools/energy_e6/run.zsh --check` to compile, load and import without opening a window. Replace `--check` with a clip path for interactive playback. The launcher uses isolated temporary settings, starts muted and patches only a temporary copy of libmpv. Local recording probes and timing diagnostics are excluded.

## Reverse shuttle in E9.4

- During J prefetch, serve exact hits and finish work that covers the latest target. Cancel obsolete work on an overshoot, loop wrap, pin or switch. Drain at most 32 queued VideoToolbox submissions at a time outside the UI lock. The 288 MiB limit covers additional cached surfaces only. Decoder pools and the rest of the process require separate memory.
- Reject the affected range on EOF, an open GOP, an excessive distance from the keyframe or an irregular timestamp. Retry on subsequent ranges. Session and surface failures can still disable the fast path for that clip. Pass BT.709 color metadata to the hardware decoder even when only the container carries it.
- Field 24 pins the shown frame for automatic J release to 1×. Field 22 pins without a forward buffer for K, paused release and scrub. Verify K followed by a delayed Space and J release near EOF. Repeat 8× and 16× across a loop boundary, switch files and close during a long batch. Check a >600-frame GOP followed by normal GOPs and a container-only BT.709 source.

## Switching files in E9.3

- On replacement or native fallback keep the last visible layer at its original geometry over an opaque backing. The new layer can reset zoom behind it. A newer load replaces only the pending layer. Disable implicit changes and discard outstanding GL submissions for the old layer.
- Match the incoming mpv playlist entry and restart. For GL request a new render and wait for its surface. For native playback check the presentation layer and displayed pixel buffer. Allow 100 ms from native readiness behind the cover, overlapping mpv load. On M4 Pro the first trial without this guard showed a visible fade in two of twelve switches. The guard is empirical and needs checking on other Macs. The 8 ms check timer runs only during replacement.
- A failed probe keeps the existing clip. After a 3.5 s picture deadline a stalled native renderer with a live entry gets one mpv retry. A failed entry or terminal timeout releases the cover, stops playback and restores the empty window. Native handoff owns the deadline while waiting for the first picture. Gated mpv retry gets a fresh 3 s audio timeout. Stop that timer at restart and keep audio paused through reveal on both paths. Start the native clock at reveal. During the wait, Space changes the requested playback state.
- After mpv restart, query the entry ID and both display dimensions together before GL redraw. Ignore superseded requests. Use the rotated crop size when the reported axes are exactly reversed.
- Retest paused and playing, Fit and zoom, landscape and portrait, silent clips, fast repeated opens and a canceled or damaged file. Look for black flashes, old frames at the new size, color changes, stale pictures, clicks and sync on real clips. The separate window capture test samples the central area at up to 60 Hz and does not verify physical display refresh or sound.

## Playback limits in E8.2d

- During native playback the layer still follows zoom and pan. The GL worker receives a zero-sized target for both redraw and pending mpv updates. Ordinary mpv playback keeps its viewport.
- The additional loop and preview budget uses plane strides, pixel buffer size and IOSurface allocation. Pinning releases the decoder's scratch frame as well as the preview queues. FFmpeg checks cancellation during interruptible input operations.
- A shuttle speed change updates the presentation clock in place. At high speed the worker can skip forward to an indexed keyframe already due. Release repositions audio at the presented frame.
- Holding J on compatible progressive H.264 (8-bit limited-range BT.709, AVC configuration with 4-byte lengths, up to 1920 × 1080) uses asynchronous VideoToolbox batches from an IDR. The worker serves exact hits while preparing older frames within the 288 MiB additional buffer limit. Returning to 1× outside a loop can use a short forward buffer while FFmpeg catches up. Unsupported streams or rejected batches keep the existing decoder path. HEVC, mpv and mouse scrub keep their existing decoding paths.
- A fallback during a gated file swap carries the requested play state into a new playlist entry. Check both paused and playing replacements. Retain strict timestamp checks. A VFR gap or a MOV edit can trigger mpv fallback on seek.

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
4. Check zoom and pan at 4×, 8×, 16× and 32× while playing 1080p and paused on 10-bit HEVC. Compare 10- and 16-frame loops. Check fallback on multiple tracks, subtitles, PQ, HLG, rotation, non-square pixels and VFR. Check both directions of JKL, K, release and resume on long GOPs.
5. On the full 25-minute MKV hold J from 01:10 through 00:48 at 2×–16×. Repeat from play and pause. Include K near 01:09. Six holds on M4 Pro reduced the longest interval between changes in the sampled display buffer from 1041 ms to 130 ms. Intervals over 200 ms fell from 23 to zero. All three play-origin releases advanced within 122 ms. Check motion and sound manually.

## Battery results · M4 Pro · 14 Dec 2026

Whole-system watts on battery, audio decoding active at zero output. One pass per player per row, starting at 02:00. Interpolated battery accumulator deltas over matching intervals. No reported frame losses during those intervals. Fullscreen VLC losses verified from raw stats because the parser missed its labels.

| Workload and order | 1.1.0 | E7 | VLC | CPU 1.1.0 → E7 (% of one core) |
|---|---:|---:|---:|---:|
| H.264 1080p MKV, 960 × 540 pt at 2×, E7 → release → VLC, 85–310 s of 350 s | 7.72 | 6.63 | 7.38 | 47.1 → 26.0 |
| HEVC 4K MKV, fullscreen, VLC → release → E7, 175–425 s of 480 s | 5.92 | 4.11 | 4.15 | 22.9 → 9.8 |

H.264 release used software decode, E7 used VideoToolbox. Both HEVC paths used VideoToolbox. The previous windowed VLC run measured 5.78 W. Reverse the order within each workload before claiming a lead over VLC. These data do not isolate the audio changes.
