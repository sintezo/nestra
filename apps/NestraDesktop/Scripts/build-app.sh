#!/bin/bash
set -euo pipefail
cd "$(dirname "$0")/.."
mode=${1:---local}
version=0.48.0
build=57
[[ $# -le 1 ]] || exit 2
case "$mode" in
    --local) output=dist ;;
    --direct-test|--test-direct) output=dist/direct-test ;;
    --direct-release)
        output=dist/direct-release
        [[ "${DEVELOPER_ID:-}" == "Developer ID Application: "* &&
           -n "${NOTARY_PROFILE:-}" && -s "${SPARKLE_KEY_FILE:-}" &&
           -n "${SPARKLE_PUBLIC_KEY:-}" ]] || {
            echo "Require DEVELOPER_ID (Developer ID Application), NOTARY_PROFILE, SPARKLE_KEY_FILE and SPARKLE_PUBLIC_KEY" >&2
            exit 1
        }
        ;;
    *) echo "Usage: $0 [--local|--direct-test|--test-direct|--direct-release]" >&2; exit 2 ;;
esac
mkdir -p .build "$output"
stage="$(mktemp -d "$PWD/.build/package.XXXXXX")"
trap 'rm -rf "$stage"' EXIT
args=(-c release)
sign=(--force --sign -)
if [[ "$mode" != --local ]]; then
    # Keep the offline package graph and Xcode targets completely independent of Sparkle.
    archive="$PWD/.build/Sparkle-2.11.0.tar.xz"
    if [[ ! -f "$archive" ]]; then
        curl --fail --location --proto '=https' --proto-redir '=https' \
            https://github.com/sparkle-project/Sparkle/releases/download/2.11.0/Sparkle-2.11.0.tar.xz -o "$stage/Sparkle.tar.xz"
        mv "$stage/Sparkle.tar.xz" "$archive"
    fi
    echo "34940e60a4f8a0b1c3bcbb8a6ecc15a0708b55d0b667e9a3bfc732df354bb89e  $archive" | shasum -a 256 -c -
    tar xf "$archive" -C "$stage" Sparkle.framework bin LICENSE
    flags=(--scratch-path .build/direct -Xswiftc -DNESTRA_DIRECT -Xswiftc -F -Xswiftc "$stage"
        -Xlinker "-F$stage" -Xlinker -rpath -Xlinker @executable_path/../Frameworks)
    if [[ "$mode" == --test-direct ]]; then
        swift test "${flags[@]}" -Xlinker -rpath -Xlinker "$stage"
        exit
    fi
    args+=("${flags[@]}")
    if [[ "$mode" == --direct-release ]]; then
        sign=(--force --sign "$DEVELOPER_ID" --timestamp --options runtime)
        # Prove the private key signs for the embedded public key before notarizing anything.
        signature=$("$stage/bin/sign_update" -p --ed-key-file "$SPARKLE_KEY_FILE" "$stage/LICENSE")
        xcrun swift Scripts/verify-signature.swift "$SPARKLE_PUBLIC_KEY" "$signature" "$stage/LICENSE"
        key="$SPARKLE_PUBLIC_KEY"
        feed=https://github.com/sintezo/nestra/releases/latest/download/appcast.xml
        args+=(--arch arm64 --arch x86_64)
    else
        key=$(openssl rand -base64 32)
        feed=https://updates.invalid/appcast.xml
    fi
fi
swift build "${args[@]}"
bin="$(swift build "${args[@]}" --show-bin-path)"
app="$stage/Nestra.app"
resources="$app/Contents/Resources"
mkdir -p "$resources/benchmarks" "$resources/host" "$app/Contents/MacOS"
cp "$bin/NestraDesktop" "$app/Contents/MacOS/"
cp ../../skill/scripts/*.py "$resources/host/"
cp ../../benchmarks/{app_perf_chat_*,climb_routing_*}.json "$resources/benchmarks/"
cp Scripts/bootstrap.sh "$resources/"
cp ../../LICENSE "$resources/LICENSE"
bash Scripts/build-icon.sh ../NestraMobile/scripts/render_app_icon.swift "$resources/Nestra.icns"
cat > "$app/Contents/Info.plist" <<PLIST
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0"><dict>
<key>CFBundleName</key><string>Nestra</string>
<key>CFBundleDisplayName</key><string>Nestra</string>
<key>CFBundleIdentifier</key><string>dev.nestra.desktop</string>
<key>CFBundleExecutable</key><string>NestraDesktop</string>
<key>CFBundlePackageType</key><string>APPL</string>
<key>CFBundleShortVersionString</key><string>$version</string>
<key>CFBundleVersion</key><string>$build</string>
<key>CFBundleIconFile</key><string>Nestra.icns</string>
<key>LSMinimumSystemVersion</key><string>14.0</string>
<key>NSHighResolutionCapable</key><true/>
<key>NSLocalNetworkUsageDescription</key><string>Connect to the Nestra Macs you pair.</string>
<key>NSAppTransportSecurity</key><dict><key>NSAllowsLocalNetworking</key><true/></dict>
</dict></plist>
PLIST
plist="$app/Contents/Info.plist"
if [[ "$mode" != --local ]]; then
    mkdir -p "$app/Contents/Helpers"
    helper="$app/Contents/Helpers/HiddenLaunch"
    architectures=("$(uname -m)")
    if [[ "$mode" == --direct-release ]]; then architectures=(arm64 x86_64); fi
    for arch in "${architectures[@]}"; do
        xcrun swiftc -parse-as-library -O -target "$arch-apple-macosx14.0" -DNESTRA_RELAUNCH_HELPER \
            Sources/NestraDesktop/HiddenLaunch.swift -o "$stage/HiddenLaunch.$arch"
    done
    lipo -create "$stage"/HiddenLaunch.* -output "$helper"
    codesign "${sign[@]}" "$helper"
    framework="$app/Contents/Frameworks/Sparkle.framework"
    mkdir -p "$app/Contents/Frameworks"
    ditto "$stage/Sparkle.framework" "$framework"
    cp "$stage/LICENSE" "$resources/Sparkle-LICENSE"
    nested="$framework/Versions/B"
    rm -rf "$nested"/{Headers,PrivateHeaders,Modules} "$framework"/{Headers,PrivateHeaders,Modules}
    for helper in "$nested"/XPCServices/*.xpc "$nested"/Autoupdate "$nested"/Updater.app "$framework"; do
        codesign "${sign[@]}" "$helper"
    done
    plutil -insert SUFeedURL -string "$feed" "$plist"
    plutil -insert SUPublicEDKey -string "$key" "$plist"
    plutil -insert SUEnableAutomaticChecks -bool NO "$plist"
    plutil -insert SUAutomaticallyUpdate -bool NO "$plist"
    plutil -insert SUAllowsAutomaticUpdates -bool YES "$plist"
    plutil -insert SURequireFeedBundleIdentifier -bool YES "$plist"
    plutil -insert SURequireSignedFeed -bool YES "$plist"
    plutil -insert SUVerifyUpdateBeforeExtraction -bool YES "$plist"
    plutil -insert SUAllowsPackageUpdates -bool NO "$plist"
    plutil -insert SUScheduledCheckInterval -integer 21600 "$plist"
    if [[ "$mode" == --direct-test ]]; then
        plutil -replace CFBundleIdentifier -string dev.nestra.desktop.directtest "$plist"
    fi
fi
plutil -lint "$plist"
codesign "${sign[@]}" "$app"
codesign --verify --deep --strict "$app"
if [[ "$mode" == --direct-release ]]; then
    codesign --verify --strict -R='anchor apple generic and certificate leaf[field.1.2.840.113635.100.6.1.13] exists' "$app"
    lipo "$app/Contents/MacOS/NestraDesktop" -verify_arch arm64 x86_64
    ditto -c -k --keepParent "$app" "$stage/submit.zip"
    xcrun notarytool submit "$stage/submit.zip" --keychain-profile "$NOTARY_PROFILE" --wait
    xcrun stapler staple "$app"
    xcrun stapler validate "$app"
    spctl --assess --type execute "$app"
    assets="$stage/assets"
    mkdir "$assets"
    zip="Nestra-Mac-$version.zip"
    ditto -c -k --keepParent "$app" "$assets/$zip"
    prefix="https://github.com/sintezo/nestra/releases/download/v$version/"
    "$stage/bin/generate_appcast" --ed-key-file "$SPARKLE_KEY_FILE" --maximum-deltas 0 \
        --download-url-prefix "$prefix" "$assets"
    "$stage/bin/sign_update" --ed-key-file "$SPARKLE_KEY_FILE" --verify "$assets/appcast.xml"
    signature=$(/usr/bin/python3 - "$assets/appcast.xml" "$prefix$zip" "$build" "$plist" "$assets/$zip" <<'PYTHON'
import os, plistlib, sys, xml.etree.ElementTree as ET
ns = "{http://www.andymatuschak.org/xml-namespaces/sparkle}"
channel = ET.parse(sys.argv[1]).find("./channel")
item, = channel.findall("item")
enclosure = item.find("enclosure")
with open(sys.argv[4], "rb") as f:
    bundle = plistlib.load(f)
if (channel.findtext(ns+"bundleIdentifier") != bundle["CFBundleIdentifier"]
        or item.findtext(ns+"version") != sys.argv[3]
        or enclosure.get("url") != sys.argv[2]
        or int(enclosure.get("length")) != os.stat(sys.argv[5]).st_size
        or not enclosure.get(ns+"edSignature")):
    sys.exit("Missing signature or incorrect appcast metadata")
print(enclosure.get(ns+"edSignature"))
PYTHON
    )
    xcrun swift Scripts/verify-signature.swift "$key" "$signature" "$assets/$zip"
    if [[ -e "$output/assets" ]]; then mv "$output/assets" "$stage/previous-assets"; fi
    mv "$assets" "$output/"
fi
if [[ -e "$output/Nestra.app" ]]; then mv "$output/Nestra.app" "$stage/previous.app"; fi
mv "$app" "$output/"
printf 'Built %s/%s/Nestra.app\n' "$PWD" "$output"
