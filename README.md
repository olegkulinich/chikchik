# ChikChik! ✌️

An everyday video player with pro tools that show up when you need them. Watch a movie, review a ProRes render or play a PNG sequence frame by frame.

[Download for Windows or macOS](https://github.com/olegkulinich/chikchik/releases/latest) · Free and open source

![Stuntcat falling towards the camera in ChikChik](media/stuntcat.png)

## Find the right frame.

Scroll over the timeline to zoom in, then pan to explore nearby frames. The **minimap** shows which part of the video you’re looking at.

![Zooming into the timeline and panning while the minimap tracks the visible range](media/zoom.webp)

Click the clock to switch between timecode and frames. At 24 fps, `1:30` means 1 second and 30 frames. That’s frame `54`. Add `+187` and press Enter to jump to frame `241`.

![Entering 1:30, switching to frames and adding 187 to 54](media/clock.webp)

You can also type a full timecode like `00:01:12:14`, jump to `1.5` seconds or frame `120f`, or go back 12 frames with `-12`.

## Trim. Crop. Export.

Drag the trim handles to pick a range. Scroll over the picture to zoom in, press **C** and drag the crop edges around your subject. Press **E**, choose a scale and click **Export**.

![Trimming a shot, zooming in on the fly, cropping the picture and exporting a half-size GIF](media/cut.webp)

Use **I** and **O** to set the start and end. Already zoomed in? Press **T** to trim to the visible timeline or **C** to crop to the visible picture.

## Copy a frame. Keep the alpha.

Press **⌘C** on Mac or **Ctrl+C** on Windows. Paste the frame into a design with its transparency intact. Copy Frame uses the current crop and scale, too.

![The same transparent Gus render on a checkerboard and a pink background](media/alpha.png)

## Keep a reference in sight.

Trim a shot, turn on **Loop** and choose **Pin on Top**. Use **Hide UI** to keep just the moving picture above your work.

![Stuntcat playing above the Cinema 4D viewport with ChikChik’s controls hidden](media/reference.webp)

*Footage by Petrick · Stuntcat, Maneki-neko, Fly and the unofficial Gus Dapperton video.*

Right-click anywhere in the viewer to find commands and open **Hotkeys**.

## Install

**HDR playback** — This release targets SDR displays on Windows and macOS. On macOS, HDR video is tone-mapped to SDR. Native HDR output on Windows has not been verified.

### Windows

1. Download the Windows installer (`.exe`) from the [latest release](https://github.com/olegkulinich/chikchik/releases/latest).
2. Run the installer. Windows SmartScreen may show a warning because the installer is unsigned. The release includes a `.sha256` file you can use to verify the download.

### macOS (Apple Silicon)

Download the macOS ZIP from the [latest release](https://github.com/olegkulinich/chikchik/releases/latest), extract it, and move `ChikChik.app` to **Applications**. This build targets macOS 15 or later on Apple Silicon and has an ad hoc signature. It has not been notarized by Apple.

If macOS blocks the first launch because it cannot verify the developer, go to **System Settings → Privacy & Security**, scroll down, and select **Open Anyway** for ChikChik. Confirm the prompt. Use the ZIP from the official release and check it against the accompanying `.sha256` file. [Apple’s first-launch instructions](https://support.apple.com/en-us/102445)

### Updates

ChikChik checks GitHub for updates once a day by default. The update button opens the release page in your browser. You can turn off automatic checks or check manually in **Settings → Updates**.

## Build from source

**Windows.** Install 64-bit Python 3.14 and Inno Setup 6. Place `libmpv-2.dll` and `LICENSE.LGPL` from the linked libmpv LGPL build in the repository root. Copy `ffmpeg.exe`, `ffprobe.exe`, and `LICENSE` from the linked FFmpeg essentials build into `ffmpeg/`. See [THIRD-PARTY.txt](THIRD-PARTY.txt) for both downloads.

Run `build.bat` to create the installer in `dist/`. To run from source after setup, use `.venv\Scripts\python.exe app.py`. Application modules are in [`chikchik/`](chikchik/), Windows packaging files are in [`packaging/windows/`](packaging/windows/), and app icons and fonts are in [`assets/`](assets/). The [GitHub Actions workflow](.github/workflows/build.yml) pins the versions and shows how the release build is assembled.

**macOS (Apple Silicon).** Follow the [macOS workflow](.github/workflows/sequoia-test.yml) on macOS 15 with Xcode Command Line Tools, Homebrew and native arm64 Python 3.13. It installs dependencies, builds FFmpeg and runs [build.py](packaging/macos/build.py) to create `dist/macos/ChikChik.app`. To rebuild with a different libmpv or FFmpeg installation, pass its prefix via `--mpv-prefix` or `--ffmpeg-prefix` in the build step.

## License

ChikChik is licensed under the [GNU General Public License v3.0](LICENSE). See [THIRD-PARTY.txt](THIRD-PARTY.txt) for bundled components and their licenses.

