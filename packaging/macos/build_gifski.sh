#!/bin/bash
# Run from the checkout root with native Apple Silicon Rust and Xcode CLT.
set -euo pipefail
test "$(uname -m)" = arm64
revision=1060eab4500a20f27e2fa3ab7e85473d0e921cbd
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
git -C "$work" init -q
git -C "$work" fetch --depth=1 https://github.com/ImageOptim/gifski.git "$revision"
git -C "$work" checkout -q --detach "$revision"
(
    cd "$work"
    export MACOSX_DEPLOYMENT_TARGET=11.0 CARGO_PROFILE_RELEASE_STRIP=symbols
    export CARGO_TARGET_DIR="$work/target"
    cargo tree --locked -e normal > dependencies.txt
    if grep -i ffmpeg dependencies.txt; then exit 1; fi
    cargo build --locked --release --bin gifski --message-format=json-render-diagnostics > artifacts.jsonl
    target/release/gifski --version | grep -F 'gifski 1.34.0'
    lipo target/release/gifski -verify_arch arm64
)
python3 packaging/macos/gifski_notices.py "$work/notices" < "$work/artifacts.jsonl"
sed "1s| (.*||" "$work/dependencies.txt" > "$work/notices/dependencies.txt"
cp "$work/Cargo.lock" "$work/notices/"
mkdir -p gifski
install -m 755 "$work/target/release/gifski" gifski/gifski
cp "$work/LICENSE" gifski/gifski-LICENSE.txt
rm -rf gifski/gifski-notices
cp -R "$work/notices" gifski/gifski-notices
