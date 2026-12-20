#!/usr/bin/env bash
# Single-command repeatable promoter for Nestra Mobile -> Apple Internal TestFlight.
#
# Examples:
#   # 1. Verify tag locally WITHOUT uploading (default safe mode):
#   ./scripts/promote-testflight.sh v0.11.0 2
#
#   # 2. Verify preflight checks (Swift tests, plist, AppIcon, Swift 6 iOS compile, ExportOptions)
#   #    even before Xcode Apple ID login / iOS platform download is finished:
#   ./scripts/promote-testflight.sh v0.11.0 2 --preflight-only
#
#   # 3. Promote and upload to Apple Internal TestFlight (explicit owner command ONLY):
#   ./scripts/promote-testflight.sh v0.11.0 2 --upload
#
# Guardrails:
#   - Internal TestFlight ONLY (testFlightInternalTestingOnly = true, manageAppVersionAndBuildNumber = false)
#   - NEVER uploads unless --upload is explicitly passed
#   - Archives from a clean detached git worktree at <tag> (zero mutation to your working tree)
#   - Zero secrets or Team IDs stored in public repository
set -euo pipefail

usage() {
  cat <<'EOF'
Usage:
  ./scripts/promote-testflight.sh <git-tag-or-ref> <build-number> [options]

Positional arguments:
  <git-tag-or-ref>        Git tag or commit to promote (e.g. v0.11.0 or v0.10.0-rc.2)
  <build-number>          Monotonic positive integer build number (e.g. 2)

Options:
  --upload                Upload signed build to Apple Internal TestFlight (OFF by default!)
  --preflight-only        Run Swift tests, metadata/icon checks, ExportOptions.plist validation,
                          and Xcode readiness diagnostics without running xcodebuild archive
  --version <X.Y.Z>       Override marketing version (defaults to tag stripped of 'v' and '-rc.*')
  --team-id <ID>          Apple Developer Team ID (default: APPLE_TEAM_ID or Local.xcconfig)
  --bundle-id <ID>        Registered App ID (default: APPLE_BUNDLE_ID or Local.xcconfig)
  --key-path <file>       Optional .p8 API key (omit for local Xcode Apple Developer account signing)
  --key-id <ID>           Optional ASC API Key ID (required only with --key-path)
  --issuer-id <UUID>      Optional ASC Issuer ID (required only with --key-path)
  --group <NAME>          Optional Internal TestFlight group (e.g. PR) to auto-assign via ASC API after upload
  --export-dir <dir>      Optional output directory to retain local IPA when not uploading
  -h, --help              Show this help message
EOF
}

if [[ $# -lt 1 ]]; then
  usage >&2
  exit 2
fi
if [[ "$1" == "-h" || "$1" == "--help" ]]; then
  usage
  exit 0
fi
if [[ $# -lt 2 ]]; then
  echo "ERROR: Both <git-tag-or-ref> and <build-number> are required." >&2
  usage >&2
  exit 2
fi

TAG="$1"
BUILD_NUM="$2"
shift 2

DO_UPLOAD=0
PREFLIGHT_ONLY=0
VERSION_OVERRIDE=""
TEAM_ID="${APPLE_TEAM_ID:-}"
BUNDLE_ID="${APPLE_BUNDLE_ID:-}"
KEY_PATH="${ASC_KEY_PATH:-}"
KEY_ID="${ASC_KEY_ID:-}"
ISSUER_ID="${ASC_ISSUER_ID:-}"
INTERNAL_GROUP="${ASC_INTERNAL_GROUP:-}"
EXPORT_DIR=""

require_opt_arg() {
  if [[ $# -lt 2 || -z "$2" ]]; then
    echo "ERROR: Option $1 requires a non-empty value." >&2
    exit 2
  fi
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --upload) DO_UPLOAD=1; shift ;;
    --preflight-only) PREFLIGHT_ONLY=1; shift ;;
    --version) require_opt_arg "$@"; VERSION_OVERRIDE="$2"; shift 2 ;;
    --team-id) require_opt_arg "$@"; TEAM_ID="$2"; shift 2 ;;
    --bundle-id) require_opt_arg "$@"; BUNDLE_ID="$2"; shift 2 ;;
    --key-path) require_opt_arg "$@"; KEY_PATH="$2"; shift 2 ;;
    --key-id) require_opt_arg "$@"; KEY_ID="$2"; shift 2 ;;
    --issuer-id) require_opt_arg "$@"; ISSUER_ID="$2"; shift 2 ;;
    --group) require_opt_arg "$@"; INTERNAL_GROUP="$2"; shift 2 ;;
    --export-dir) require_opt_arg "$@"; EXPORT_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown option: $1" >&2; usage >&2; exit 2 ;;
  esac
done

if [[ "$DO_UPLOAD" -eq 1 && "$PREFLIGHT_ONLY" -eq 1 ]]; then
  echo "ERROR: --upload and --preflight-only cannot be combined." >&2
  exit 2
fi

if [[ -n "$KEY_PATH" || -n "$KEY_ID" || -n "$ISSUER_ID" ]]; then
  if [[ -z "$KEY_PATH" || -z "$KEY_ID" || -z "$ISSUER_ID" ]]; then
    echo "ERROR: Partial App Store Connect API key credentials provided." >&2
    echo "Provide ALL THREE (--key-path, --key-id, --issuer-id) or omit all three to use local Xcode account signing." >&2
    exit 2
  fi
  if [[ ! -f "$KEY_PATH" ]]; then
    echo "ERROR: App Store Connect API key file not found: $KEY_PATH" >&2
    exit 2
  fi
fi

if [[ ! "$BUILD_NUM" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: <build-number> must be a positive integer >= 1 (got '$BUILD_NUM')." >&2
  exit 2
fi

SCRIPT_PATH="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
REPO_ROOT="$(cd "$SCRIPT_DIR/.." && pwd)"
UPLOAD_SCRIPT="$REPO_ROOT/apps/NestraMobile/scripts/upload_testflight.sh"
LOCAL_XCCONFIG="$REPO_ROOT/apps/NestraMobile/Config/Local.xcconfig"

# Verify target ref/tag resolves cleanly to a commit in this repo.
if ! TARGET_COMMIT="$(git -C "$REPO_ROOT" rev-parse --verify "${TAG}^{commit}" 2>/dev/null)"; then
  echo "ERROR: Git tag or ref '$TAG' does not resolve to a valid commit." >&2
  echo "Hint: run 'git fetch --tags' or check 'git tag -l'." >&2
  exit 2
fi

# Derive Apple-compliant marketing version (MAJOR.MINOR.PATCH) from tag unless --version is given.
if [[ -n "$VERSION_OVERRIDE" ]]; then
  VERSION="$VERSION_OVERRIDE"
else
  STRIPPED="${TAG#v}"
  VERSION="${STRIPPED%%-*}"
  if [[ ! "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
    echo "ERROR: Could not derive Apple marketing version (MAJOR.MINOR.PATCH) from ref '$TAG'." >&2
    echo "Pass --version X.Y.Z explicitly (e.g. --version 0.11.0)." >&2
    exit 2
  fi
fi

read_xcconfig_var() {
  local file="$1"
  local key="$2"
  [[ -f "$file" ]] || return 0
  awk -v k="$key" '
    {
      sub(/\r$/, "")
      sub(/\/\/.*$/, "")
      if ($0 ~ "^[[:space:]]*" k "[[:space:]]*=") {
        sub("^[[:space:]]*" k "[[:space:]]*=[[:space:]]*", "")
        sub(/[[:space:]]*$/, "")
        if ((substr($0, 1, 1) == "\"" && substr($0, length($0), 1) == "\"") ||
            (substr($0, 1, 1) == "'"'"'" && substr($0, length($0), 1) == "'"'"'")) {
          $0 = substr($0, 2, length($0) - 2)
        }
        val = $0
      }
    }
    END { if (val != "") print val }
  ' "$file"
}

if [[ -z "$TEAM_ID" ]]; then
  TEAM_ID="$(read_xcconfig_var "$LOCAL_XCCONFIG" "DEVELOPMENT_TEAM")"
fi
if [[ -z "$BUNDLE_ID" ]]; then
  BUNDLE_ID="$(read_xcconfig_var "$LOCAL_XCCONFIG" "PRODUCT_BUNDLE_IDENTIFIER")"
fi

if [[ "$PREFLIGHT_ONLY" -eq 0 ]]; then
  if [[ -z "$TEAM_ID" || "$TEAM_ID" == "YOUR_APPLE_TEAM_ID" ]]; then
    echo "ERROR: Missing Apple Developer Team ID." >&2
    echo "Create gitignored apps/NestraMobile/Config/Local.xcconfig from Local.xcconfig.example" >&2
    echo "with DEVELOPMENT_TEAM and PRODUCT_BUNDLE_IDENTIFIER, or pass --team-id / --bundle-id." >&2
    exit 2
  fi
  if [[ -z "$BUNDLE_ID" ]]; then
    echo "ERROR: Missing Bundle ID. Set PRODUCT_BUNDLE_IDENTIFIER in Local.xcconfig or pass --bundle-id." >&2
    exit 2
  fi
fi

WORK_ROOT="$(mktemp -d -t nestra-promote-XXXXXX)"
WT_DIR="$WORK_ROOT/worktree"
cleanup() {
  git -C "$REPO_ROOT" worktree remove --force "$WT_DIR" >/dev/null 2>&1 || true
  rm -rf "$WORK_ROOT"
}
trap cleanup EXIT

echo "================================================================"
echo " Nestra Mobile — Internal TestFlight Promotion"
echo " Ref / Commit : ${TAG} (${TARGET_COMMIT:0:12})"
echo " Version      : ${VERSION} (build ${BUILD_NUM})"
echo " Bundle ID    : ${BUNDLE_ID:-<unset: preflight only>}"
echo " Upload       : $( [[ "$DO_UPLOAD" -eq 1 ]] && echo "YES (Internal TestFlight ONLY)" || echo "NO (local verification only)" )"
echo "================================================================"

echo "==> [1/5] Checking out clean detached worktree at ${TAG}..."
git -C "$REPO_ROOT" worktree add --detach "$WT_DIR" "$TARGET_COMMIT" >/dev/null

MOBILE_DIR="$WT_DIR/apps/NestraMobile"
if [[ ! -d "$MOBILE_DIR/NestraMobile.xcodeproj" ]]; then
  echo "ERROR: Tag '$TAG' does not contain apps/NestraMobile/NestraMobile.xcodeproj." >&2
  exit 1
fi

echo "==> [2/5] Running NestraCore SwiftPM test suite..."
(cd "$MOBILE_DIR/Packages/NestraCore" && swift test)

echo "==> [3/5] Validating Xcode project, Info.plist, Export Compliance & 1024x1024 RGB AppIcon..."
plutil -lint "$MOBILE_DIR/NestraMobile.xcodeproj/project.pbxproj"
plutil -lint "$MOBILE_DIR/Info.plist"
ENCRYPTION_FLAG="$(/usr/libexec/PlistBuddy -c "Print :ITSAppUsesNonExemptEncryption" "$MOBILE_DIR/Info.plist" 2>/dev/null || echo "missing")"
if [[ "$ENCRYPTION_FLAG" != "false" && "$ENCRYPTION_FLAG" != "NO" && "$ENCRYPTION_FLAG" != "0" ]]; then
  echo "ERROR: ITSAppUsesNonExemptEncryption in Info.plist must be false (got '$ENCRYPTION_FLAG')." >&2
  exit 1
fi

ICON_FILE="$MOBILE_DIR/Resources/Assets.xcassets/AppIcon.appiconset/AppIcon-1024.png"
if [[ ! -f "$ICON_FILE" ]]; then
  echo "ERROR: Missing 1024x1024 AppIcon at $ICON_FILE" >&2
  exit 1
fi
python3 - "$ICON_FILE" <<'PY'
import struct, sys
from pathlib import Path

raw = Path(sys.argv[1]).read_bytes()
if raw[:8] != b"\x89PNG\r\n\x1a\n" or raw[12:16] != b"IHDR":
    raise SystemExit("ERROR: AppIcon-1024.png is not a valid PNG")
width, height, bit_depth, color_type = struct.unpack(">IIBB", raw[16:26])
if (width, height) != (1024, 1024):
    raise SystemExit(f"ERROR: AppIcon must be 1024x1024, got {width}x{height}")
if color_type != 2:
    raise SystemExit(f"ERROR: AppIcon must be RGB without alpha (color_type=2), got {color_type}")
print(f"  [ok] AppIcon-1024.png verified ({width}x{height}, {bit_depth}-bit RGB, no alpha)")
PY

echo "==> [4/5] Verifying ExportOptions.plist contract (internal-only TestFlight)..."
PREVIEW_PLIST="$WORK_ROOT/ExportOptions.preview.plist"
if [[ -n "$TEAM_ID" && "$TEAM_ID" != "YOUR_APPLE_TEAM_ID" && "$TEAM_ID" =~ ^[A-Z0-9]{10}$ ]]; then
  PLIST_TEAM="$TEAM_ID"
else
  PLIST_TEAM="0000000000"
fi
if [[ -n "$BUNDLE_ID" && "$BUNDLE_ID" =~ ^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]]; then
  PLIST_BUNDLE="$BUNDLE_ID"
else
  PLIST_BUNDLE="dev.nestra.mobile"
fi
if [[ "$DO_UPLOAD" -eq 1 ]]; then
  bash "$UPLOAD_SCRIPT" --team-id "$PLIST_TEAM" --bundle-id "$PLIST_BUNDLE" --version "$VERSION" --build "$BUILD_NUM" --upload --write-plist "$PREVIEW_PLIST" >/dev/null
  EXPECTED_DEST="upload"
else
  bash "$UPLOAD_SCRIPT" --team-id "$PLIST_TEAM" --bundle-id "$PLIST_BUNDLE" --version "$VERSION" --build "$BUILD_NUM" --export-only --write-plist "$PREVIEW_PLIST" >/dev/null
  EXPECTED_DEST="export"
fi
plutil -lint "$PREVIEW_PLIST"
python3 - "$PREVIEW_PLIST" "$EXPECTED_DEST" <<'PY'
import plistlib, sys
from pathlib import Path

data = plistlib.loads(Path(sys.argv[1]).read_bytes())
expected_dest = sys.argv[2]
checks = {
    "method": "app-store-connect",
    "destination": expected_dest,
    "signingStyle": "automatic",
    "testFlightInternalTestingOnly": True,
    "manageAppVersionAndBuildNumber": False,
}
for k, expected in checks.items():
    actual = data.get(k)
    if actual != expected:
        raise SystemExit(f"ERROR: ExportOptions.plist mismatch for {k}: expected {expected!r}, got {actual!r}")
print(f"  [ok] ExportOptions.plist verified: method=app-store-connect, destination={expected_dest}, signingStyle=automatic, testFlightInternalTestingOnly=true, manageAppVersionAndBuildNumber=false")
PY

count_xcode_accounts() {
  local legacy modern
  legacy="$(defaults read com.apple.dt.Xcode DVTDeveloperAccountManagerAccounts 2>/dev/null | grep -icE 'username|identifier' || true)"
  modern="$(defaults read com.apple.dt.Xcode DVTDeveloperAccountManagerAppleIDLists 2>/dev/null | grep -icE 'username|identifier' || true)"
  printf '%s\n' $(( ${legacy:-0} + ${modern:-0} ))
}

if [[ "$PREFLIGHT_ONLY" -eq 1 ]]; then
  echo "==> [5/5] Preflight-only mode: compiling Swift 6 iOS Device target & checking Mac signing readiness..."
  DEV_SDK="$(xcrun --sdk iphoneos --show-sdk-path)"
  BUILD_TMP="$WORK_ROOT/swift6-dev"
  mkdir -p "$BUILD_TMP"
  xcrun --sdk iphoneos swiftc -swift-version 6 -wmo -sdk "$DEV_SDK" -target arm64-apple-ios17.0 \
    -module-name NestraCore -emit-module -emit-module-path "$BUILD_TMP/NestraCore.swiftmodule" \
    -emit-library -o "$BUILD_TMP/libNestraCore.dylib" \
    "$MOBILE_DIR"/Packages/NestraCore/Sources/NestraCore/*.swift
  # The iOS target shares its vector artwork with the icon generator.
  # Older releases predate this source in the app target.
  app_sources=("$MOBILE_DIR"/Sources/NestraMobile/*.swift)
  if grep -Fq 'render_app_icon.swift in Sources' "$MOBILE_DIR/NestraMobile.xcodeproj/project.pbxproj"; then
    app_sources+=("$MOBILE_DIR/scripts/render_app_icon.swift")
  fi
  xcrun --sdk iphoneos swiftc -swift-version 6 -wmo -sdk "$DEV_SDK" -target arm64-apple-ios17.0 \
    -I "$BUILD_TMP" -L "$BUILD_TMP" -lNestraCore \
    -o "$BUILD_TMP/NestraMobile" \
    "${app_sources[@]}"
  echo "  [ok] Swift 6 arm64-apple-ios17.0 compile & link passed."

  # Non-blocking host readiness diagnostics for Xcode signing & iOS platform runtime
  ID_COUNT="$(security find-identity -v -p codesigning 2>/dev/null | awk '/valid identities found/ {print $1}' | head -n 1 || true)"
  ID_COUNT="${ID_COUNT:-0}"
  XCODE_ACCT_LINES="$(count_xcode_accounts)"
  echo "  [info] Local Keychain codesigning identities : ${ID_COUNT}"
  echo "  [info] Xcode signed-in account entries       : ${XCODE_ACCT_LINES}"
  echo "  [info] Local.xcconfig present                : $( [[ -f "$LOCAL_XCCONFIG" ]] && echo "yes" || echo "no" )"
  if [[ -z "$TEAM_ID" || "$TEAM_ID" == "YOUR_APPLE_TEAM_ID" || ( "$ID_COUNT" == "0" && "$XCODE_ACCT_LINES" == "0" && -z "$KEY_PATH" ) ]]; then
    echo "  [action needed for signed archive/upload] Sign into Apple Developer in Xcode (Settings -> Accounts), ensure iOS platform is installed (Xcode -> Settings -> Components), and configure gitignored apps/NestraMobile/Config/Local.xcconfig."
  fi
  echo "==> Preflight passed cleanly (NO archive upload performed)."
  exit 0
fi

# Check local Xcode account / signing prerequisites before invoking xcodebuild archive
if [[ -z "$KEY_PATH" ]]; then
  ID_COUNT="$(security find-identity -v -p codesigning 2>/dev/null | awk '/valid identities found/ {print $1}' | head -n 1 || true)"
  ID_COUNT="${ID_COUNT:-0}"
  XCODE_ACCT_LINES="$(count_xcode_accounts)"
  if [[ "$ID_COUNT" == "0" && "$XCODE_ACCT_LINES" == "0" ]]; then
    echo "ERROR: Local Xcode signing selected (no --key-path), but no Apple Developer account or signing identity is configured on this Mac." >&2
    echo "Next step: Open Xcode -> Settings -> Accounts -> Sign in with your Apple Developer ID (and install iOS platform under Settings -> Components), then re-run." >&2
    exit 3
  fi
fi

echo "==> [5/5] Running archive, signature verification & $( [[ "$DO_UPLOAD" -eq 1 ]] && echo "Internal TestFlight upload" || echo "local signed export (no upload)" )..."
UPLOAD_ARGS=(
  --project-dir "$MOBILE_DIR"
  --local-xcconfig "$LOCAL_XCCONFIG"
  --team-id "$TEAM_ID"
  --bundle-id "$BUNDLE_ID"
  --version "$VERSION"
  --build "$BUILD_NUM"
)
if [[ "$DO_UPLOAD" -eq 1 ]]; then
  UPLOAD_ARGS+=(--upload)
else
  UPLOAD_ARGS+=(--export-only)
  if [[ -n "$EXPORT_DIR" ]]; then
    UPLOAD_ARGS+=(--export-dir "$EXPORT_DIR")
  fi
fi
if [[ -n "$KEY_PATH" ]]; then
  UPLOAD_ARGS+=(--key-path "$KEY_PATH" --key-id "$KEY_ID" --issuer-id "$ISSUER_ID")
fi
if [[ -n "$INTERNAL_GROUP" ]]; then
  UPLOAD_ARGS+=(--group "$INTERNAL_GROUP")
fi

bash "$UPLOAD_SCRIPT" "${UPLOAD_ARGS[@]}"
