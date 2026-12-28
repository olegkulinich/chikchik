"""Collect notices from the exact packages used in the native gifski build."""
import json
import shutil
import sys
import tomllib
from pathlib import Path


def collect(artifacts, destination):
    manifests = {Path(event["manifest_path"]) for event in map(json.loads, artifacts)
                 if event["reason"] == "compiler-artifact"}
    rows = []
    for manifest in manifests:
        package = tomllib.loads(manifest.read_text(encoding="utf-8"))["package"]
        name, version = package["name"], package["version"]
        if name == "gifski":  # Its license is shipped separately.
            continue
        folder = destination / f"{name}-{version}"
        folder.mkdir(parents=True, exist_ok=True)
        for path in manifest.parent.iterdir():
            if path.is_file() and path.name.upper().startswith(
                    ("LICENSE", "LICENCE", "COPYING", "COPYRIGHT", "NOTICE")):
                shutil.copyfile(path, folder / path.name)
        # Some crates (e.g. gif-dispose) publish only Cargo metadata.
        source = f"https://crates.io/crates/{name}/{version}"
        rows.append(f"{name} {version} | {package['license']} | {source} | "
                    + ", ".join(package.get("authors", [])))
    if not rows:
        raise SystemExit("No gifski dependencies found")
    (destination / "packages.txt").write_text("\n".join(sorted(rows)) + "\n", encoding="utf-8")


if __name__ == "__main__":
    collect(sys.stdin, Path(sys.argv[1]))
