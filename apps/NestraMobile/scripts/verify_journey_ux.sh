#!/bin/bash
# Interactive whole-journey Light + Dark UX capture via XCUITest against a synthetic live server.
# Uses a disposable simulator UUID and never touches a developer's paired simulator.
set -euo pipefail
set +x
umask 077

usage() {
    echo "Usage: $0 --output-dir DIR [--journeys all|1,2,3,4,5,6,7,8,9,10,11] [--appearances light,dark]" >&2
    exit 64
}

out_arg=""
journeys_arg="all"
appearances_arg="light,dark"

while [[ $# -gt 0 ]]; do
    case "$1" in
        --output-dir)
            [[ $# -ge 2 ]] || usage
            out_arg="$2"
            shift 2
            ;;
        --journeys)
            [[ $# -ge 2 ]] || usage
            journeys_arg="$2"
            shift 2
            ;;
        --appearances)
            [[ $# -ge 2 ]] || usage
            appearances_arg="$2"
            shift 2
            ;;
        -h|--help)
            usage
            ;;
        *)
            usage
            ;;
    esac
done
[[ -n "$out_arg" ]] || usage

mobile=$(cd "$(dirname "$0")/.." && pwd)
repo=$(cd "$mobile/../.." && pwd)
helper="$mobile/scripts/live_simulator_server.py"
sb_swift="$mobile/scripts/journey_storyboard.swift"
sb_py="$mobile/scripts/journey_storyboard.py"
mkdir -p -- "$out_arg"
out=$(cd -- "$out_arg" && pwd)
work=$(mktemp -d "${TMPDIR:-/tmp}/nestra-journey.XXXXXXXX")
build="$mobile/.build/journey-qa"
udid=""
server=""

cleanup() {
    rm -f "$build"/Build/Products/journey_*_$$.xctestrun 2>/dev/null || true
    if [[ -n "$server" ]]; then
        kill "$server" 2>/dev/null || true
        wait "$server" 2>/dev/null || true
    fi
    if [[ -n "$udid" ]]; then
        xcrun simctl shutdown "$udid" 2>/dev/null || true
        xcrun simctl delete "$udid" || echo "Could not remove temporary simulator $udid" >&2
    fi
    rm -rf -- "$work"
}
trap cleanup EXIT
trap 'exit 130' INT
trap 'exit 143' TERM
trap 'exit 129' HUP

git_sha=$(git -C "$repo" rev-parse --short=12 HEAD 2>/dev/null || echo "unknown")

# Select best available iPhone simulator runtime (prefer iPhone 17 Pro / iOS 26.5).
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
device_name="${model##*.}"
os_name="${runtime##*.}"
echo "Preparing Journey UX QA on $device_name ($os_name) @ $git_sha"

# Compile Storyboard + synthetic PNG helper once
sb_bin="$work/journey_storyboard"
xcrun swiftc "$sb_swift" -o "$sb_bin"
"$sb_bin" --make-synthetic-png "$work/garden.png"

# Create disposable simulator UUID (never reuses developer's paired simulator!)
udid=$(xcrun simctl create "Nestra Journey QA $$" "$model" "$runtime")
xcrun simctl bootstatus "$udid" -b >/dev/null
xcrun simctl status_bar "$udid" override --time 9:41 --batteryState charged --batteryLevel 100 \
    --wifiMode active --wifiBars 3 --cellularMode active --cellularBars 4

# Build app + NestraMobileUITests once for testing
echo "Building NestraMobile + NestraMobileUITests..."
xcodebuild -quiet -project "$mobile/NestraMobile.xcodeproj" -scheme NestraMobile \
    -configuration Debug -destination "platform=iOS Simulator,id=$udid" \
    -derivedDataPath "$build" \
    COMPILER_INDEX_STORE_ENABLE=NO CODE_SIGNING_ALLOWED=NO build-for-testing

xctestrun=$(find "$build/Build/Products" -maxdepth 1 -name 'NestraMobile_*.xctestrun' | head -n 1)
if [[ -z "$xctestrun" || ! -f "$xctestrun" ]]; then
    echo "Missing .xctestrun bundle after build-for-testing" >&2
    exit 1
fi

# Start synthetic owner-scoped Mission Control server (zero inherited secrets/env!)
touch "$work/server.log"
env -i HOME="$work" PATH="$PATH" python3 "$helper" journey-serve "$work" >"$work/server.log" 2>&1 &
server=$!
deadline=$((SECONDS + 30))
until origin=$(grep -Eo 'http://127\.0\.0\.1:[0-9]+' "$work/server.log" | head -n 1); do
    if ! kill -0 "$server" 2>/dev/null || (( SECONDS >= deadline )); then
        echo "Synthetic Mission Control server failed to start:" >&2
        cat "$work/server.log" >&2
        exit 1
    fi
    sleep 0.2
done
echo "Synthetic server ready at $origin"

# Resolve selected test filters
all_journeys=(
    onboarding_pairing
    chat_plan_review
    mission_detail_hosts
    negotiate_recovery
    intervention_history
    general_plan_recovery
    project_setup
    shared_folders
    folder_browser
    hill_climb
    autonomous_delivery
)
test_flags=()
selected_journeys=()
if [[ "$journeys_arg" != "all" ]]; then
    IFS=',' read -r -a j_list <<< "$journeys_arg"
    for item in "${j_list[@]}"; do
        case "$item" in
            1|onboarding_pairing)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testOnboardingPairing"
                ;;
            2|chat_plan_review)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testChatPlanReview"
                ;;
            3|mission_detail_hosts)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testMissionDetailHosts"
                ;;
            4|negotiate_recovery)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testNegotiateRecovery"
                ;;
            5|intervention_history)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testInterventionHistory"
                ;;
            6|general_plan_recovery)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testGeneralPlanRecovery"
                ;;
            7|project_setup)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testProjectSetup"
                ;;
            8|shared_folders)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testSharedFolders"
                ;;
            9|folder_browser)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testFolderBrowser"
                ;;
            10|hill_climb)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testHillClimb"
                ;;
            11|autonomous_delivery)
                flag="-only-testing:NestraMobileUITests/NestraMobileJourneyTests/testAutonomousDelivery"
                ;;
            *)
                echo "Unknown journey selector: $item" >&2
                exit 64
                ;;
        esac
        already_selected=0
        for existing in "${selected_journeys[@]+"${selected_journeys[@]}"}"; do
            if [[ "$existing" == "$flag" ]]; then
                already_selected=1
                break
            fi
        done
        if [[ "$already_selected" -eq 0 ]]; then
            selected_journeys+=("$flag")
            test_flags+=("$flag")
        fi
    done
fi

IFS=',' read -r -a app_list <<< "$appearances_arg"
for style in "${app_list[@]}"; do
    if [[ "$style" != "light" && "$style" != "dark" ]]; then
        echo "Unsupported appearance: $style (expected light or dark)" >&2
        exit 64
    fi
    echo "=== Running interactive journeys in ${style} mode ==="
    xcrun simctl ui "$udid" appearance "$style"
    style_out="$work/raw/$style"
    mkdir -p "$style_out"
    run_xctestrun="$build/Build/Products/journey_${style}_$$.xctestrun"
    python3 "$helper" journey-config "$work" "$origin" "$xctestrun" "$run_xctestrun" "$style_out"
    xcodebuild test-without-building -parallel-testing-enabled NO \
        -xctestrun "$run_xctestrun" \
        -destination "platform=iOS Simulator,id=$udid" \
        ${test_flags[@]+"${test_flags[@]}"} \
        >"$work/xcode_${style}.log" 2>&1 || {
            echo "XCUITest failed in ${style} mode! Log tail:" >&2
            tail -n 60 "$work/xcode_${style}.log" >&2
            exit 1
        }
    expected=${#selected_journeys[@]}
    if [[ "$journeys_arg" == "all" ]]; then expected=${#all_journeys[@]}; fi
    observed=$(find "$style_out" -name steps.jsonl | wc -l | tr -d ' ')
    if [[ "$observed" -ne "$expected" ]]; then
        echo "Missing journey captures in $style mode (expected $expected, observed $observed)." >&2
        exit 1
    fi
done

python3 "$helper" journey-check "$work"

# Assemble chronological Storyboards + advisory manifest.json
python3 "$sb_py" \
    --raw-dir "$work/raw" \
    --output-dir "$out" \
    --git-sha "$git_sha" \
    --device "$device_name" \
    --os-version "$os_name" \
    --scopes "read,code_read,chat,decide" \
    --helper-bin "$sb_bin"

echo "Whole-journey UX captures ready in $out"
