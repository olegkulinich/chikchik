# ChikChik!

**Find the moment. Trim it, crop it, export it.**

ChikChik! is a lightweight video viewer for Windows and macOS. Scrub long MKVs, ProRes renders, and PNG sequences frame by frame. Trim and crop the shot, then export it to MP4, GIF, or a PNG sequence.

- **Pull a reference from a film.** Jump to the scene on the timeline, scrub frame by frame to find the cut, then trim and crop the clip and export it as an MP4, GIF, or PNG sequence.
- **Turn a render sequence into a preview.** Open any PNG in the sequence, set the frame rate, and export a smaller MP4 to share.

[Download ChikChik! for Windows or macOS](https://github.com/olegkulinich/chikchik/releases/latest)

https://github.com/user-attachments/assets/59ae083b-e37c-4e13-9830-47ca2c9894f6

## Find the frame you’re looking for

Open a feature-length MKV and jump to the scene on the timeline. Scroll over the timeline to zoom into that part of the film, then drag on the picture to scrub frame by frame.

## Trim, crop, and export

Use **I** and **O** to mark the range. Scroll over the picture to zoom in and press **C** to crop. Press **E** to open Export Settings. Choose the format, scale and frame rate, then click **Export**. To copy the current frame, press **Ctrl+C** on Windows or **⌘C** on macOS.

## Keep a video reference in view 

Use **Pin on Top** and **Hide UI** to keep a clip above other windows. Enable **Loop** to keep it playing. Drag with the right mouse button to move the window.

https://github.com/user-attachments/assets/1e89c8df-1919-44f1-b2af-e53c1379f514

*Both demos use footage from The General (1926), directed by Buster Keaton and Clyde Bruckman. The [Wikimedia Commons copy](https://commons.wikimedia.org/wiki/File%3AThe_General_%281926%29.webm) runs 1 h 15 min 52 s.*

## Time input

Timecode starts at the beginning of the clip. Click the clock to switch between timecode and frame numbers.

| Input         | Meaning                                                                                          |
| ------------- | ------------------------------------------------------------------------------------------------ |
| `00:01:12:14` | 1 minute, 12 seconds, and 14 frames                                                              |
| `1:30`        | 1 second and 30 frames, which becomes `00:00:02:05` at 25 fps                                    |
| `1.5`         | 1.5 seconds                                                                                      |
| `120f`        | Frame 120                                                                                        |
| `+N` / `-N`   | Move N frames forward or back. You can also append the offset to the value already in the field. |

Right-click anywhere in the viewer to find commands and open **Hotkeys**.

## Install

### Windows

1. Download the Windows installer (`.exe`) from the [latest release](https://github.com/olegkulinich/chikchik/releases/latest).
2. Run the installer. Windows SmartScreen may show a warning because the installer is unsigned. The release includes a `.sha256` file you can use to verify the download.

### macOS (Apple Silicon)

Starting with version 1.1.0, download the macOS ZIP from the [latest release](https://github.com/olegkulinich/chikchik/releases/latest), extract it, and move `ChikChik.app` to **Applications**. This build targets macOS 15 or later on Apple Silicon and has an ad hoc signature. It has not been notarized by Apple.

If macOS blocks the first launch because it cannot verify the developer, go to **System Settings → Privacy & Security**, scroll down, and select **Open Anyway** for ChikChik. Confirm the prompt. Use the ZIP from the official release and check it against the accompanying `.sha256` file. [Apple’s first-launch instructions](https://support.apple.com/en-us/102445)

### Updates

ChikChik checks GitHub for updates once a day by default. The update button opens the release page in your browser. You can turn off automatic checks or check manually in **Settings → Updates**.

## Build from source

On Windows, install 64-bit Python 3.14 and Inno Setup 6. Place `libmpv-2.dll` and `LICENSE.LGPL` from the linked libmpv LGPL build in the repository root. Copy `ffmpeg.exe`, `ffprobe.exe`, and `LICENSE` from the linked FFmpeg essentials build into `ffmpeg/`. See [THIRD-PARTY.txt](THIRD-PARTY.txt) for both downloads.

Run `build.bat` to create the installer in `dist/`. Launch from source with `python app.py`. Application modules are in [`chikchik/`](chikchik/), Windows packaging files are in [`packaging/windows/`](packaging/windows/), and app icons and fonts are in [`assets/`](assets/). The [GitHub Actions workflow](.github/workflows/build.yml) pins the versions and shows how the release build is assembled.

## License

ChikChik is licensed under the [GNU General Public License v3.0](LICENSE). See [THIRD-PARTY.txt](THIRD-PARTY.txt) for bundled components and their licenses.
