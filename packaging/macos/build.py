"""Build an arm64 macOS app from this checkout and local media dependencies."""
import argparse
import ast
import platform
import plistlib
import re
import shutil
import subprocess
import sys
from importlib.metadata import distribution, version as package_version
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGING = Path(__file__).resolve().parent
WORK = ROOT / "build" / "macos"
DIST = ROOT / "dist" / "macos"
NAME = "ChikChik"
MAX_DEPLOYMENT_TARGET = (15, 0)
AUDIO_UNIT_FRAMEWORK = "/System/Library/Frameworks/AudioUnit.framework/Versions/A/AudioUnit"


def run(*arguments, capture=False, env=None):
    return subprocess.run(arguments, cwd=ROOT, check=True, text=True,
                          stdout=subprocess.PIPE if capture else None, env=env).stdout


def required(path):
    if not path.is_file():
        raise SystemExit(f"Build input not found: {path}")
    return path


def deployment_targets(load_commands):
    for target in re.findall(r"(?:minos|version) (\d+\.\d+(?:\.\d+)?)\s+sdk ", load_commands):
        major, minor, *patch = map(int, target.split("."))
        yield (major, minor, *patch) if any(patch) else (major, minor)


def check_media_inputs(mpv, media_tools, playback_libs):
    maximum = ".".join(map(str, MAX_DEPLOYMENT_TARGET))
    errors = []
    for binary in (mpv, *media_tools, *playback_libs):
        commands = run("otool", "-arch", "arm64", "-l", binary, capture=True)
        for deployment in deployment_targets(commands):
            if deployment > MAX_DEPLOYMENT_TARGET:
                minimum = ".".join(map(str, deployment))
                errors.append(f"{binary}: needs macOS {minimum}, target is {maximum}")
    if errors:
        raise SystemExit("\n".join(errors))
    check_export_filters(media_tools[0])


def check_export_filters(ffmpeg, env=None):
    filters = run(ffmpeg, "-hide_banner", "-filters", capture=True, env=env)
    names = set(re.findall(r"^\s*[A-Z.]+\s+(\w+)\s+\S+->\S+", filters, re.MULTILINE))
    missing = {"tonemap", "zscale"} - names
    if missing:
        raise SystemExit(f"{ffmpeg}: HDR export needs FFmpeg filters {', '.join(sorted(missing))}")


def check_gifski(contents, env):
    binary = required(contents / "Frameworks" / "gifski" / "gifski")
    required(contents / "Resources" / "licenses" / "gifski-LICENSE.txt")
    notices = contents / "Resources" / "licenses" / "gifski-notices"
    for name in ("packages.txt", "dependencies.txt", "Cargo.lock"):
        if not required(notices / name).stat().st_size:
            raise SystemExit(f"Empty gifski notice: {name}")
    if "gifski 1.34.0" not in run(binary, "--version", capture=True, env=env):
        raise SystemExit("Expected gifski 1.34.0")
    # Use the actual G3 input format and flags. No encoder fallback during packaging.
    frames = subprocess.check_output([
        contents / "Frameworks" / "ffmpeg" / "ffmpeg", "-v", "error",
        "-f", "lavfi", "-i", "testsrc2=s=64x36:r=25", "-frames:v", "5",
        "-pix_fmt", "yuv444p", "-f", "yuv4mpegpipe", "-"], env=env)
    output = WORK / "gifski-check.gif"
    output.unlink(missing_ok=True)
    subprocess.run([binary, "-q", "--fps", "25", "-W", "64", "-H", "36",
                    "--y4m-color-override", "bt709", "--repeat", "0", "-Q", "95",
                    "-o", output, "-"], input=frames, env=env, check=True, timeout=30)
    if not output.read_bytes().startswith(b"GIF89a"):
        raise SystemExit("Invalid gifski output")
    output.unlink()


def inspect_binaries(contents):
    """Check for absolute external dependencies and find the highest embedded target."""
    mach_o = {b"\xcf\xfa\xed\xfe", b"\xfe\xed\xfa\xcf", b"\xca\xfe\xba\xbe", b"\xca\xfe\xba\xbf"}
    minimum = (11, 0)
    incompatible = []
    for binary in sorted(contents.rglob("*")):
        if binary.is_symlink() or not binary.is_file():
            continue
        with binary.open("rb") as file:
            if file.read(4) not in mach_o:
                continue
        commands = run("otool", "-arch", "arm64", "-l", binary, capture=True)
        for command, path in re.findall(
            r"cmd (LC_LOAD\w*_DYLIB|LC_REEXPORT_DYLIB|LC_RPATH)\s+cmdsize \d+\s+"
            r"(?:name|path) (.*?) \(offset \d+\)", commands
        ):
            if path.startswith("/") and not path.startswith(("/System/Library/", "/usr/lib/")):
                raise SystemExit(f"External Mach-O path in {binary.name}: {command} {path}")
        for deployment in deployment_targets(commands):
            minimum = max(minimum, deployment)
            if deployment > MAX_DEPLOYMENT_TARGET:
                target = ".".join(map(str, deployment))
                incompatible.append(f"  {binary.relative_to(contents)}: macOS {target}")
    if incompatible:
        maximum = ".".join(map(str, MAX_DEPLOYMENT_TARGET))
        raise SystemExit(
            f"The bundle must support macOS {maximum}. These binaries need newer macOS versions:\n"
            + "\n".join(incompatible)
            + "\nUse compatible libmpv, FFmpeg and their dependencies, then rebuild."
        )
    return ".".join(map(str, minimum))


def record_dependencies(licenses, media_notices):
    """Record the actual Homebrew kegs collected by PyInstaller."""
    collection = WORK / "freeze" / NAME / "COLLECT-00.toc"
    entries, = ast.literal_eval(collection.read_text())
    packages = {}
    for destination, source, kind in entries:
        if kind != "BINARY":
            continue
        path = Path(source).resolve()
        for parent in path.parents:
            if (parent / "INSTALL_RECEIPT.json").is_file():
                packages.setdefault(parent, []).append(destination)
                break

    inventory = [
        f"Python {platform.python_version()}",
        *(f"{name} {package_version(name)}"
          for name in ("PySide6", "shiboken6", "python-mpv", "pyinstaller")),
        "",
        "Homebrew packages with binaries in this bundle",
    ]
    for keg, binaries in sorted(packages.items()):
        name = keg.parent.name
        inventory.append(f"{name} {keg.name}: {', '.join(sorted(binaries))}")
        notices = licenses / "homebrew" / name
        notices.mkdir(parents=True, exist_ok=True)
        for path in keg.iterdir():
            if path.is_file() and path.name.upper().startswith(
                ("LICENSE", "LICENCE", "COPYING", "COPYRIGHT", "NOTICE")
            ):
                shutil.copy2(path, notices)
        for formula in (keg / ".brew").glob("*.rb"):
            shutil.copy2(formula, notices)
    if media_notices:
        shutil.copytree(media_notices, licenses / "media", dirs_exist_ok=True)
    for name in ("PySide6", "PySide6-Essentials", "PySide6-Addons", "shiboken6",
                 "python-mpv", "pyinstaller"):
        wheel = distribution(name)
        for entry in wheel.files or ():
            if not any(part.endswith(".dist-info") for part in entry.parts):
                continue
            if not entry.name.upper().startswith(("LICENSE", "LICENCE", "COPYING", "NOTICE")):
                continue
            path = wheel.locate_file(entry)
            destination = licenses / "python" / name
            destination.mkdir(parents=True, exist_ok=True)
            shutil.copy2(path, destination)
    (licenses / "macOS-components.txt").write_text("\n".join(inventory) + "\n", encoding="utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--mpv-prefix", type=Path, default=Path("/opt/homebrew/opt/mpv"))
    parser.add_argument("--ffmpeg-prefix", type=Path, default=Path("/opt/homebrew/opt/ffmpeg"))
    parser.add_argument("--playback-ffmpeg-prefix", type=Path, default=Path("/opt/homebrew/opt/ffmpeg"),
                        help="shared FFmpeg used by libmpv, separate from the static export tools")
    parser.add_argument("--media-notices", type=Path, help="license and source notices for custom media builds")
    parser.add_argument("--identity", default="-", help="codesign identity (default: ad hoc)")
    args = parser.parse_args()

    if sys.platform != "darwin" or platform.machine() != "arm64":
        parser.error("Use a native arm64 Python on macOS.")
    mpv = required(args.mpv_prefix.resolve() / "lib" / "libmpv.2.dylib")
    ffmpeg = args.ffmpeg_prefix.resolve()
    media_tools = [required(ffmpeg / "bin" / name) for name in ("ffmpeg", "ffprobe")]
    dependencies = run("otool", "-arch", "arm64", "-L", mpv, capture=True)
    if AUDIO_UNIT_FRAMEWORK not in dependencies:
        raise SystemExit(f"{mpv}: expected direct linkage to {AUDIO_UNIT_FRAMEWORK}")
    header = required(mpv.parent.parent / "include" / "mpv" / "client.h")
    WORK.mkdir(parents=True, exist_ok=True)
    playback = args.playback_ffmpeg_prefix.resolve()
    av_libs = [required(playback / "lib" / f"lib{name}.dylib")
               for name in ("avformat", "avcodec", "avutil")]
    gifski = required(ROOT / "gifski" / "gifski")
    check_media_inputs(mpv, [*media_tools, gifski], av_libs)
    # Match the versioned install names, even when both prefixes use symlinks.
    linked = {Path(line.split(" (compatibility version")[0].strip()).name
              for line in dependencies.splitlines()[1:]}
    for lib in av_libs:
        name = Path(run("otool", "-arch", "arm64", "-D", lib, capture=True).strip().splitlines()[-1]).name
        if name not in linked:
            raise SystemExit(f"{mpv}: expected playback dependency {name} from {playback}")
    renderer = WORK / "chikchik-render.dylib"
    run("xcrun", "clang++", "-std=c++17", "-arch", "arm64", "-mmacosx-version-min=15.0",
        "-O2", "-dynamiclib", "-fobjc-arc", "-Wno-deprecated-declarations",
        "-I", header.parents[1], "-I", playback / "include",
        ROOT / "chikchik" / "mac_iosurface.mm", ROOT / "chikchik" / "mac_playback.mm", mpv,
        *av_libs,
        "-framework", "AVFoundation", "-framework", "VideoToolbox",
        "-framework", "CoreVideo", "-framework", "CoreMedia",
        "-framework", "AppKit", "-framework", "Foundation", "-framework", "CoreGraphics",
        "-framework", "IOSurface", "-framework", "OpenGL", "-framework", "QuartzCore",
        "-o", renderer)
    audio = WORK / "chikchik-audio.dylib"
    run("xcrun", "clang", "-arch", "arm64", "-mmacosx-version-min=11.0",
        "-O3", "-dynamiclib", ROOT / "chikchik" / "mac_audio_gain.c",
        "-install_name", "@loader_path/chikchik-audio.dylib",
        "-Wl,-reexport_framework,AudioUnit", "-framework", "AudioToolbox",
        "-o", audio)

    command = [sys.executable, "-m", "PyInstaller", "--noconfirm", "--windowed", "--noupx",
               "--name", NAME, "--target-architecture", "arm64",
               "--osx-bundle-identifier", "com.olegkulinich.chikchik",
               "--specpath", WORK, "--workpath", WORK / "freeze", "--distpath", DIST,
               "--runtime-hook", PACKAGING / "pyi_rth_chikchik.py",
               "--icon", ROOT / "assets" / "icons" / "icon.icns"]
    if args.identity != "-":
        command.extend(["--codesign-identity", args.identity])
    for binary, destination in [(mpv, "."), (renderer, "."), (audio, "."),
                                (gifski, "gifski"), *((tool, "ffmpeg") for tool in media_tools)]:
        command.extend(["--add-binary", f"{binary}:{destination}"])
    for source, destination in [("assets/fonts", "fonts"), ("assets/icons/v2", "icons/v2"),
                                ("assets/icons/icon.ico", "."), ("LICENSE", "licenses"),
                                ("LICENSE.LGPL-3.0", "licenses"),
                                ("assets/icons/LICENSE-FluentEmoji.txt", "licenses"),
                                ("assets/fonts/LICENSE-Inter.txt", "licenses"),
                                ("gifski/gifski-LICENSE.txt", "licenses"),
                                ("gifski/gifski-notices", "licenses/gifski-notices"),
                                ("THIRD-PARTY.txt", "licenses")]:
        command.extend(["--add-data", f"{ROOT / source}:{destination}"])
    run(sys.executable, ROOT / "tools" / "build_info.py")
    run(*command, ROOT / "app.py")

    bundle = DIST / f"{NAME}.app"
    contents = bundle / "Contents"
    bundled_mpv = required(contents / "Frameworks" / "libmpv.2.dylib")
    bundled_audio = required(contents / "Frameworks" / "chikchik-audio.dylib")
    bundled_mpv.chmod(bundled_mpv.stat().st_mode | 0o200)
    run("install_name_tool", "-change", AUDIO_UNIT_FRAMEWORK,
        "@loader_path/chikchik-audio.dylib", bundled_mpv)
    if "@loader_path/chikchik-audio.dylib" not in run("otool", "-arch", "arm64", "-L", bundled_mpv, capture=True):
        raise SystemExit(f"{bundled_mpv}: failed to link @loader_path/chikchik-audio.dylib")
    minimum = inspect_binaries(contents)
    record_dependencies(contents / "Resources" / "licenses", args.media_notices)
    plist = contents / "Info.plist"
    metadata = plistlib.loads(plist.read_bytes())
    version = run(sys.executable, "-c", "from chikchik.version import VERSION; print(VERSION)",
                  capture=True).strip()
    metadata.update(CFBundleShortVersionString=version, CFBundleVersion=version,
                    LSMinimumSystemVersion=minimum, CFBundleDocumentTypes=[{
                        "CFBundleTypeName": "Video and image sequences",
                        "CFBundleTypeExtensions": ["mp4", "mkv", "mov", "m4v", "avi", "webm",
                                                   "mts", "ts", "png", "jpg", "jpeg"],
                        "CFBundleTypeRole": "Viewer",
                        "LSHandlerRank": "Alternate",
                    }])
    plist.write_bytes(plistlib.dumps(metadata))

    flags = ["--options", "runtime", "--timestamp"] if args.identity != "-" else []
    bundled_gifski = required(contents / "Frameworks" / "gifski" / "gifski")
    for binary in (bundled_audio, bundled_mpv, bundled_gifski):
        run("codesign", "--force", "--sign", args.identity, *flags, binary)
    run("codesign", "--force", "--sign", args.identity, *flags, bundle)
    run("codesign", "--verify", "--deep", "--strict", bundle)
    clean_env = {"PATH": "/usr/bin:/bin:/usr/sbin:/sbin"}
    for tool in media_tools:
        run(contents / "Frameworks" / "ffmpeg" / tool.name, "-version", capture=True, env=clean_env)
    check_export_filters(contents / "Frameworks" / "ffmpeg" / "ffmpeg", env=clean_env)

    check_gifski(contents, clean_env)
    print(f"{bundle} (arm64, macOS {minimum}+ based on the bundled binaries)")


if __name__ == "__main__":
    main()
