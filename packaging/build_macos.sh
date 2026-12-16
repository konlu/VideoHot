#!/usr/bin/env bash
set -euo pipefail

if [[ "$(uname -s)" != Darwin ]]; then
  echo "Build VideoHot.app on a Mac." >&2
  exit 1
fi

cd "$(dirname "$0")/.."
python_bin="${VIDEOHOT_BUILD_PYTHON:-.venv/bin/python}"
arch="$("$python_bin" -c 'import platform; print(platform.machine())')"
if [[ "$arch" != "$(node -p '({arm64: "arm64", x64: "x86_64"})[process.arch]')" ]]; then
  echo "Use Python and Node.js for the same Mac architecture." >&2
  exit 1
fi

npm ci --prefix tools/local-asr --omit=dev --no-audit --no-fund
"$python_bin" -m PyInstaller --noconfirm packaging/videohot.spec
codesign --verify --deep --strict dist/VideoHot.app

version="$("$python_bin" -c 'from webapp.app_meta import APP_VERSION; print(APP_VERSION)')"
mkdir -p release
archive="release/VideoHot-v${version}-macos-${arch}.zip"
rm -f "$archive"
ditto -c -k --keepParent dist/VideoHot.app "$archive"
shasum -a 256 "$archive"

dmg="release/VideoHot-v${version}-macos-${arch}.dmg"
dmg_stage="build/dmg-stage"
rm -rf "$dmg_stage" "$dmg"
mkdir -p "$dmg_stage"
ditto dist/VideoHot.app "$dmg_stage/VideoHot.app"
ln -s /Applications "$dmg_stage/Applications"
hdiutil create -volname "VideoHot" -srcfolder "$dmg_stage" -ov -format UDZO "$dmg"
rm -rf "$dmg_stage"
shasum -a 256 "$dmg"
