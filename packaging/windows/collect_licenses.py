"""Stage runtime notices in the app tree copied recursively by Inno Setup."""

import shutil
import sys
from importlib.metadata import distribution
from pathlib import Path


def copy_notice(source: Path, target: Path) -> None:
    if not source.is_file() or not source.stat().st_size:
        raise FileNotFoundError(f"Missing or empty license: {source}")
    target.parent.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(source, target)


def collect(output: Path) -> None:
    # A virtual environment uses the base interpreter's license.
    root = Path(sys.base_prefix)
    license_path = root / "LICENSE.txt"
    if not license_path.is_file():
        license_path = root / "Lib" / "LICENSE.txt"
    copy_notice(license_path, output / "CPython-LICENSE.txt")

    for name, filenames in (
        ("python-mpv", ("LICENSE.GPL", "LICENSE.LGPL")),
        ("pyinstaller", ("COPYING.txt",)),
    ):
        package = distribution(name)
        for filename in filenames:
            entry = next((p for p in package.files or () if p.name == filename), None)
            if entry is None:
                raise FileNotFoundError(f"{name} {package.version} lacks {filename}")
            copy_notice(package.locate_file(entry), output / name / filename)


if __name__ == "__main__":
    collect(Path(sys.argv[1]))
