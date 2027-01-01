# macOS playback energy experiment · E6.1

Review snapshot against the corrected macOS 1.1.0 source (52fc828). No changes to the normal entry point, packaging, or Windows. Keep this draft separate from integration.

## Reading the prototype

1. Start in [player.py](player.py). E53View.load tries native video with mpv handling audio. Follow sync_audio, restore and stop_native for drift, fallback and teardown. LoopWindow pins the displayed picture at the end of keyframe scrubbing. Compare with [VideoView](../../chikchik/video_view.py) and [MainWindow](../../chikchik/main_window.py).
2. [native.mm](native.mm) contains the FFmpeg demux and VideoToolbox decode worker, sample buffer display layer, synchronizer, loop buffering and displayed-frame tracking. The E53 names are intentional. E6 profiled the E5.3 playback path. E6.1 adds the exact audio seek in _set_pause after the final audio output reload, before Play.
3. [run.zsh](run.zsh) assembles the renderer in a temporary directory using [mac_iosurface.mm](../../chikchik/mac_iosurface.mm) plus the child resize line and native.mm. The Python overrides, temporary settings and source launcher are for review only. Production integration needs explicit ownership, failure handling and dependency packaging.

## Optional local check

Use an Apple Silicon Mac with a recent macOS SDK, Xcode command line tools, Homebrew mpv and FFmpeg under /opt/homebrew, and an active Python environment with the repository requirements. Run from the repository root.

```sh
zsh tools/energy_e6/run.zsh --check
zsh tools/energy_e6/run.zsh /absolute/path/to/clip.mkv
```

The check compiles and loads the dylib, resolves the six entry points and imports the Python overrides without opening a window. The player starts muted with temporary settings. The source runner uses local Homebrew libraries. Measurements below used isolated packaged diagnostic builds, so this launcher is not a reproduction of the battery harness.

## Measurements and limits

M4 Pro, whole-system battery power, audio active and muted, one run per player in each comparison. Compare within rows only. No additional video drops during the measured intervals.

| Workload | Ordinary mpv path | Prototype | VLC |
|---|---:|---:|---:|
| Windowed 1080p H.264 MKV, 960 × 540 pt at 2× | 7.43 W | E6 6.41 W | 5.78 W |
| Fullscreen 4K HEVC MKV, reverse order | 7.00 W | E5.3 4.71 W | 4.90 W |

The ordinary H.264 path used software decoding. Native playback used VideoToolbox. Compare the costs of decode and presentation separately before attributing the 1.01 W difference. The 4K result is close to VLC within the limits of this test.

Short E6 CPU probes (% of one core) measured 22.96 playing, 22.35 inactive, 6.83 minimized playing, 2.33 minimized paused, 3.52 paused and 2.22 empty. Stopping the 30 ms UI timer diagnostically reduced paused to 0.41 and empty to 0.08. This also disables UI duties. It is not a safe default. The accelerated silence timeout released CoreAudio but the two reloads moved the audio clock ahead by about 0.44 s. E6.1 reduced the largest observed frame step on resume from 8–9 to 1 in two accelerated trials. Power was not remeasured on E6.1.

## Review questions

- What still wakes when idle, paused or minimized? Which work can wait for an event while preserving hover, frame stepping, scrubbing, loop boundaries and background audio?
- Which controlled comparison could explain the 0.63 W windowed gap to VLC? Separate decoder choice, display queue, UI refresh and audio. Specify one change at a time, a measurable outcome and rejection criteria.
- Check lifetime and thread safety on rapid replacement, fallback, seek, loop wrap, timeout and shutdown. Review the loop memory budget, timestamps, unsupported streams and the handoff back to mpv.
- Identify regressions separately from power ideas. Audio discontinuities on replacement and pause also occur on the ordinary release path. Audio smoothing is a separate follow-up.
