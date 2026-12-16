#!/bin/bash
# Capture the real SwiftUI app on a disposable phone, never a developer's paired install.
set -euo pipefail

if [[ $# != 2 || $1 != --output-dir || -z $2 ]]; then
    echo "Usage: $0 --output-dir DIR" >&2
    exit 64
fi
mobile=$(cd "$(dirname "$0")/.." && pwd)
mkdir -p -- "$2"
out=$(cd -- "$2" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/nestra-capture.XXXXXXXX")
bundle=dev.nestra.mobile.preview
udid=
cleanup() {
    if [[ -n $udid ]]; then
        xcrun simctl terminate "$udid" "$bundle" 2>/dev/null || true
        xcrun simctl status_bar "$udid" clear 2>/dev/null || true
        xcrun simctl shutdown "$udid" 2>/dev/null || true
        xcrun simctl delete "$udid" || echo "Could not remove temporary simulator $udid" >&2
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

# Select by model identifier even when the owner renamed the device.
choice=$(xcrun simctl list devices available -j | python3 -c '
import json, sys
phones = []
for runtime, devices in json.load(sys.stdin)["devices"].items():
    if ".iOS-" not in runtime:
        continue
    version = tuple(map(int, runtime.split(".iOS-")[1].split("-")))
    for device in devices:
        model = device.get("deviceTypeIdentifier", "")
        if device.get("isAvailable") and ".iPhone-" in model:
            rank = (model.endswith(".iPhone-17-Pro"), version == (26, 5), version)
            phones.append((rank, model, runtime))
if not phones:
    sys.exit("Install an iPhone simulator in Xcode first.")
_, model, runtime = max(phones)
print(model, runtime)
')
read -r model runtime <<< "$choice"
echo "Capturing on ${model##*.} (${runtime##*.})"
udid=$(xcrun simctl create "Nestra Preview $$" "$model" "$runtime")
# Pin the selected iPhone by UDID to avoid ambiguity across installed runtimes.
xcodebuild -quiet -project "$mobile/NestraMobile.xcodeproj" -scheme NestraMobile \
    -configuration Debug -destination "platform=iOS Simulator,id=$udid" \
    -derivedDataPath "$work/BuildData" PRODUCT_BUNDLE_IDENTIFIER="$bundle" \
    CODE_SIGNING_ALLOWED=NO build

xcrun simctl bootstatus "$udid" -b > /dev/null
xcrun simctl status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
    --wifiMode active --wifiBars 3 --cellularMode active --cellularBars 4
xcrun simctl install "$udid" "$work/BuildData/Build/Products/Debug-iphonesimulator/NestraMobile.app"
container=$(xcrun simctl get_app_container "$udid" "$bundle" data)

capture() {
    local index=$1 screen=$2 style=$3
    local ready="$container/tmp/ready-$screen-$style"
    local png="$work/living_eyes_${index}_${screen}_${style}.png"
    xcrun simctl ui "$udid" appearance "$style"
    SIMCTL_CHILD_NESTRA_CAPTURE=1 xcrun simctl launch --terminate-running-process "$udid" "$bundle" \
        --demo-preview --demo-screen "$screen" --demo-appearance "$style" \
        -AppleLanguages '(en)' -AppleLocale en_US
    local deadline=$((SECONDS + 30))
    until [[ -s $ready ]]; do
        if (( SECONDS >= deadline )); then
            echo "Timed out waiting for $screen ($style)" >&2
            exit 1
        fi
        sleep 0.2
    done
    xcrun simctl io "$udid" screenshot --type=png "$png"
    xcrun simctl terminate "$udid" "$bundle"
    if [[ ! -s $png ]]; then
        echo "Missing screenshot: ${png##*/}" >&2
        exit 1
    fi
}

capture 01 onboarding dark
capture 02 command dark
capture 03 command light
capture 04 projects dark
capture 05 ideas dark
capture 06 detail dark
capture 08 chat dark
capture 09 chat light

swift "$mobile/scripts/verify_simulator_screenshots.swift" "$work"

# Publish only a complete fresh set, never count files left by an earlier run.
cp "$mobile/Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png" "$work/living_eyes_07_app_icon.png"
for png in "$work"/living_eyes_*.png; do
    mv -f "$png" "$out/"
done
echo "Living Eyes captures saved in $out"
