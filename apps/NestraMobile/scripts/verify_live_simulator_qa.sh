#!/bin/bash
# Real Mission Control + native app. Never reuse a developer's paired simulator.
set -euo pipefail
set +x
umask 077
if [[ $# != 2 || $1 != --output-dir || -z $2 ]]; then
    echo "Usage: $0 --output-dir DIR" >&2
    exit 64
fi
mobile=$(cd "$(dirname "$0")/.." && pwd)
helper="$mobile/scripts/live_simulator_server.py"
mkdir -p -- "$2"
out=$(cd -- "$2" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/nestra-live.XXXXXXXX")
bundle=dev.nestra.mobile.liveqa
# This private device set never sees the developer's simulators. Cache only a
# clean, shut-down OS image, before installing the app or creating any pairing.
devices="$HOME/Library/Caches/$bundle/iOS-26-5"
build="$mobile/.build/live-qa"
mkdir -p "$devices"
simulator() { xcrun simctl --set "$devices" "$@"; }
udid=
server=
runner=
boot=
vision=
cleanup() {
    for pid in "$boot" "$vision"; do
        if [[ -n $pid ]]; then wait "$pid" || true; fi
    done
    if [[ -n $runner ]]; then
        touch "$work/finish"
        wait "$runner" || true
    fi
    if [[ -n $server ]]; then
        kill "$server" 2>/dev/null || true
        wait "$server" || true
    fi
    if [[ -n $udid ]]; then
        simulator shutdown "$udid" 2>/dev/null || true
        simulator delete "$udid" || echo "Could not remove temporary simulator" >&2
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

echo "Building NestraMobile for iPhone 17 Pro (iOS 26.5)"
template=$(cat "$devices/template" 2>/dev/null || true)
if [[ ! $template =~ ^[0-9A-F-]{36}$ || ! -d "$devices/$template" ]]; then
    udid=$(simulator create "Clean iPhone 17 Pro" com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro \
        com.apple.CoreSimulator.SimRuntime.iOS-26-5)
    simulator bootstatus "$udid" -b >/dev/null
    simulator shutdown "$udid"
    template=$udid
    udid=
    echo "$template" > "$devices/template"
fi
udid=$(simulator clone "$template" "Nestra Live QA $$")
# Boot the fresh device while building, and compile the Vision check once for
# all five screens. Both jobs must succeed before we install or capture.
simulator bootstatus "$udid" -b >/dev/null &
boot=$!
xcrun swiftc "$mobile/scripts/verify_simulator_screenshots.swift" -o "$work/verify-screen" &
vision=$!
xcodebuild -quiet -project "$mobile/NestraMobile.xcodeproj" -scheme NestraMobile \
    -configuration Debug -destination "generic/platform=iOS Simulator" ARCHS="$(uname -m)" \
    -derivedDataPath "$build" PRODUCT_BUNDLE_IDENTIFIER="$bundle" \
    COMPILER_INDEX_STORE_ENABLE=NO CODE_SIGNING_ALLOWED=NO build
# No inherited auth, project roots, Git configuration or model commands.
touch "$work/server.log"
env -i HOME="$work" PATH="$PATH" python3 "$helper" serve "$work" >"$work/server.log" &
server=$!
deadline=$((SECONDS + 30))
until origin=$(grep -Eo 'http://127\.0\.0\.1:[0-9]+' "$work/server.log"); do
    if ! kill -0 "$server" 2>/dev/null || (( SECONDS >= deadline )); then
        echo "Mission Control did not start" >&2
        exit 1
    fi
    sleep 0.2
done

wait "$boot"
boot=
wait "$vision"
vision=
simulator ui "$udid" appearance dark
simulator status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
    --wifiMode active --wifiBars 3 --cellularMode active --cellularBars 4
simulator install "$udid" "$build/Build/Products/Debug-iphonesimulator/NestraMobile.app"

verify_screen() {
    local name=$1
    # A successful request can precede the SwiftUI navigation transition.
    local deadline=$((SECONDS + 15))
    while true; do
        sleep 0.4
        simulator io "$udid" screenshot --type=png "$work/living_eyes_$name.png"
        if "$work/verify-screen" "$work" --live "$name"; then
            break
        fi
        if (( SECONDS >= deadline )); then exit 1; fi
    done
}
capture() {
    local index=$1 screen=$2 code
    code=$(python3 "$helper" code "$work")
    echo "Syncing $screen"
    simulator launch --terminate-running-process "$udid" "$bundle" --qa-live-origin "$origin" --qa-live-code "$code" \
        --qa-mock-biometrics --qa-screen "$screen" -AppleLanguages '(en)' -AppleLocale en_US >/dev/null
    python3 "$helper" check "$work" "$index"
    verify_screen "live_0${index}_${screen}"
    if [[ $screen == detail ]]; then
        # Stay on the same screen and connection as the run starts and stops.
        env -i HOME="$work" PATH="$PATH" NESTRA_AUTH_DIR="$work/auth" \
            GIT_AUTHOR_NAME=Simulator GIT_COMMITTER_NAME=Simulator \
            GIT_AUTHOR_EMAIL=qa@example.invalid GIT_COMMITTER_EMAIL=qa@example.invalid \
            python3 "$helper" run "$work" >"$work/runner.log" &
        runner=$!
        verify_screen live_04_pulse
        touch "$work/finish"
        wait "$runner"
        runner=
        verify_screen live_05_completed
    fi
}
capture 1 command
capture 2 chat
capture 3 detail
simulator terminate "$udid" "$bundle"
kill "$server"
wait "$server"
server=
python3 "$helper" check "$work" 3
mv -f "$work"/living_eyes_live_*.png "$work/live_http_trace.json" "$out/"
echo "Verified five live captures and saved the HTTP trace in $out"
