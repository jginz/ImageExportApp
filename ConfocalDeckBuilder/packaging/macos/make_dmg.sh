#!/usr/bin/env bash
# Usage: make_dmg.sh <path/to/App.app> <out.dmg>
# Makes a compressed disk image with the app and an Applications shortcut to drag it onto.
set -euo pipefail
app="$1"
out="$2"
name="$(basename "$app" .app)"
stage="$(mktemp -d)"
cp -R "$app" "$stage/"
ln -s /Applications "$stage/Applications"
mkdir -p "$(dirname "$out")"
hdiutil create -volname "$name" -srcfolder "$stage" -ov -format UDZO "$out"
rm -rf "$stage"
echo "Wrote $out"
