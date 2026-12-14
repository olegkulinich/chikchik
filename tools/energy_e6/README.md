# macOS energy and audio prototype · E7

Review only. Stacked on #59 (E6.1, 49861f1). No production entry point, Windows, or packaging changes. The directory retains its E6 name to make the diff readable.

## Review map

- [player.py](player.py) uses E53View and LoopWindow from #59, with E6.2–6.3 UI polling, hover, timeline and exact timecode changes. AudioWindow filters known unsupported formats before native open. AudioView adds a wake gate, paused replacement handling and an 18 ms timer for live swaps. Trace through the inherited VideoView and MainWindow methods in chikchik/.
- [native.mm](native.mm) is unchanged. Include it in the review, especially e53_info(22), publication, loop memory, timestamp handling and teardown.
- [gain.c](gain.c) wraps AudioOutputUnitStart in a private copy of libmpv. The post-render callback processes interleaved Float32 output. It uses a 4 ms attack and replacement fade, and decays the last sample into digital silence over 2 ms. This is experimental and assumes one player.
- [run.zsh](run.zsh) assembles the renderer and audio wrapper in a temporary directory. It patches and ad-hoc signs only a disposable copy of Homebrew libmpv. Requires Apple Silicon, Xcode command line tools, Homebrew mpv and FFmpeg under /opt/homebrew, and the project Python environment. The local libmpv must link AudioUnit directly.

From the repository root run `zsh tools/energy_e6/run.zsh --check` to compile, load and import without opening a window. Pass a clip path instead of --check for interactive playback. Starts muted. This source adaptation omits the diagnostic recorder, benchmark driver and local paths. Measurements used separately packaged builds.

## Battery results · M4 Pro · 14 Dec 2026

Whole-system watts on battery, audio decoding active at zero output. One pass per player per row, starting at 02:00. Interpolated battery accumulator deltas over matching intervals. No reported frame losses during those intervals. Fullscreen VLC losses verified from raw stats because the parser missed its labels.

| Workload and order | 1.1.0 | E7 | VLC | CPU 1.1.0 → E7 (% of one core) |
|---|---:|---:|---:|---:|
| H.264 1080p MKV, 960 × 540 pt at 2×, E7 → release → VLC, 85–310 s of 350 s | 7.72 | 6.63 | 7.38 | 47.1 → 26.0 |
| HEVC 4K MKV, fullscreen, VLC → release → E7, 175–425 s of 480 s | 5.92 | 4.11 | 4.15 | 22.9 → 9.8 |

H.264 release used software decode, E7 used VideoToolbox. Both HEVC paths used VideoToolbox. The previous windowed VLC run measured 5.78 W. Reverse the order within each workload before claiming a lead over VLC. These data do not isolate the audio changes.

## Audio and remaining issues

- Forced early sync in E6.3 forwarded 1.003 s after a held 0.800 s position. No multi-frame jump observed in that baseline. E7 passed 24 accelerated wake cycles with a maximum forward step of one frame. The normal ten-minute idle timeout was not tested in real time.
- Two PCM tones, 331 and 463 Hz. Maximum peak-normalized absolute second difference around pause fell from 1.0 to 0.045. A duplicate 128 ms segment on paused replacement disappeared in both repeats. Also exercised H.264/AAC ↔ ProRes/PCM, loop wrap and canceled wake. Callback metrics do not prove acoustic quality. The user heard one possible glitch in roughly 20 switches.
- Existing visual regression also in 1.1.0. The outgoing picture briefly shrinks before the new picture appears. Inspect frame_size/reset_zoom and layer geometry before the first incoming frame. No transition fix included.
