#!/bin/bash
set -euo pipefail
stage="$(mktemp -d)"
trap 'rm -rf "$stage"' EXIT
mkdir "$stage/Nestra.iconset"
icon="$stage/Nestra.png"
SDKROOT="$(xcrun --sdk macosx --show-sdk-path)" xcrun swift -D DESKTOP_ICON "$1" "$icon"
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$icon" --out "$stage/Nestra.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$((size*2))" "$((size*2))" "$icon" --out "$stage/Nestra.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$stage/Nestra.iconset" -o "$2"
