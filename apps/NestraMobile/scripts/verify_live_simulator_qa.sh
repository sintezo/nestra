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
udid=
server=
runner=
cleanup() {
    if [[ -n $runner ]]; then
        touch "$work/finish"
        wait "$runner" || true
    fi
    if [[ -n $server ]]; then
        kill "$server" 2>/dev/null || true
        wait "$server" || true
    fi
    if [[ -n $udid ]]; then
        xcrun simctl shutdown "$udid" 2>/dev/null || true
        xcrun simctl delete "$udid" || echo "Could not remove temporary simulator" >&2
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

echo "Building NestraMobile for iPhone 17 Pro (iOS 26.5)"
udid=$(xcrun simctl create "Nestra Live QA $$" com.apple.CoreSimulator.SimDeviceType.iPhone-17-Pro \
    com.apple.CoreSimulator.SimRuntime.iOS-26-5)
xcodebuild -quiet -project "$mobile/NestraMobile.xcodeproj" -scheme NestraMobile \
    -configuration Debug -destination "platform=iOS Simulator,id=$udid" \
    -derivedDataPath "$work/BuildData" PRODUCT_BUNDLE_IDENTIFIER="$bundle" \
    CODE_SIGNING_ALLOWED=NO build
xcrun simctl bootstatus "$udid" -b >/dev/null
xcrun simctl ui "$udid" appearance dark
xcrun simctl status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
    --wifiMode active --wifiBars 3 --cellularMode active --cellularBars 4
xcrun simctl install "$udid" "$work/BuildData/Build/Products/Debug-iphonesimulator/NestraMobile.app"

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

verify_screen() {
    local name=$1
    # A successful request can precede the SwiftUI navigation transition.
    local deadline=$((SECONDS + 15))
    while true; do
        sleep 1
        xcrun simctl io "$udid" screenshot --type=png "$work/living_eyes_$name.png"
        if swift "$mobile/scripts/verify_simulator_screenshots.swift" "$work" --live "$name"; then
            break
        fi
        if (( SECONDS >= deadline )); then exit 1; fi
    done
}
capture() {
    local index=$1 screen=$2 code
    code=$(python3 "$helper" code "$work")
    echo "Syncing $screen"
    xcrun simctl launch "$udid" "$bundle" --qa-live-origin "$origin" --qa-live-code "$code" \
        --qa-screen "$screen" -AppleLanguages '(en)' -AppleLocale en_US >/dev/null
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
    xcrun simctl terminate "$udid" "$bundle"
}
capture 1 command
capture 2 chat
capture 3 detail
kill "$server"
wait "$server"
server=
python3 "$helper" check "$work" 3
mv -f "$work"/living_eyes_live_*.png "$work/live_http_trace.json" "$out/"
echo "Verified five live captures and saved the HTTP trace in $out"
