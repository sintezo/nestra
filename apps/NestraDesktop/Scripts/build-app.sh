#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
swift build -c release
bin="$(swift build -c release --show-bin-path)"
mkdir -p dist
stage="$(mktemp -d "$PWD/.build/package.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
app="$stage/Nestra.app"
resources="$app/Contents/Resources"
mkdir -p "$resources/host" "$app/Contents/MacOS" "$stage/Nestra.iconset"
cp "$bin/NestraDesktop" "$app/Contents/MacOS/"
cp ../../skill/scripts/*.py "$resources/host/"
cp Scripts/bootstrap.sh "$resources/"
cp ../../LICENSE "$resources/LICENSE"
icon="../NestraMobile/Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png"
for size in 16 32 128 256 512; do
    sips -z "$size" "$size" "$icon" --out "$stage/Nestra.iconset/icon_${size}x${size}.png" >/dev/null
    sips -z "$((size*2))" "$((size*2))" "$icon" --out "$stage/Nestra.iconset/icon_${size}x${size}@2x.png" >/dev/null
done
iconutil -c icns "$stage/Nestra.iconset" -o "$resources/Nestra.icns"
cat > "$app/Contents/Info.plist" <<'PLIST'
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Nestra</string>
<key>CFBundleDisplayName</key><string>Nestra</string>
<key>CFBundleIdentifier</key><string>dev.nestra.desktop</string>
<key>CFBundleExecutable</key><string>NestraDesktop</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>0.46.0</string>
<key>CFBundleVersion</key><string>50</string>
<key>CFBundleIconFile</key><string>Nestra.icns</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSLocalNetworkUsageDescription</key><string>Connect to the Nestra Macs you pair.</string>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
plutil -lint "$app/Contents/Info.plist"
codesign --force --sign - "$app"
codesign --verify --strict "$app"
if [[ -e dist/Nestra.app ]]; then mv dist/Nestra.app "$stage/previous.app"; fi
mv "$app" dist/
printf 'Built %s/dist/Nestra.app\n' "$PWD"
