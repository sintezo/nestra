#!/usr/bin/env bash
# Repeatable internal-only TestFlight archive, verification, and export/upload script.
# Supports:
#   1) Local Xcode Apple Developer account signing (default — NO .p8 API key required)
#   2) Headless App Store Connect API Key (.p8) signing (optional — e.g. GitHub Actions)
#
# Safety defaults:
#   - Internal TestFlight ONLY (testFlightInternalTestingOnly = true, manageAppVersionAndBuildNumber = false)
#   - NEVER uploads unless --upload is explicitly passed (defaults to local export verification)
#   - Zero secrets or Team IDs stored in repository
set -euo pipefail

TEAM_ID="${APPLE_TEAM_ID:-}"
BUNDLE_ID="${APPLE_BUNDLE_ID:-}"
VERSION=""
BUILD_NUM=""
KEY_PATH="${ASC_KEY_PATH:-}"
KEY_ID="${ASC_KEY_ID:-}"
ISSUER_ID="${ASC_ISSUER_ID:-}"
INTERNAL_GROUP="${ASC_INTERNAL_GROUP:-}"
ASC_CONFIG="${ASC_CONFIG_PATH-$HOME/.nestra/asc.json}"
DO_UPLOAD=0
PLATFORM=ios
PROJECT_DIR=""
LOCAL_XCCONFIG=""
KEEP_EXPORT_DIR=""
DRY_RUN_PLIST=""
WRITE_PLIST_REQUESTED=0

XCODEBUILD_BIN="${XCODEBUILD_BIN:-xcodebuild}"
CODESIGN_BIN="${CODESIGN_BIN:-codesign}"
PLISTBUDDY_BIN="${PLISTBUDDY_BIN:-/usr/libexec/PlistBuddy}"

require_opt_arg() {
  if [[ $# -lt 2 || -z "$2" ]]; then
    echo "ERROR: Option $1 requires a non-empty value." >&2
    exit 2
  fi
}

usage() {
  cat <<'EOF'
Usage:
  apps/NestraMobile/scripts/upload_testflight.sh [options]

Required (via CLI, env vars, or gitignored apps/NestraMobile/Config/Local.xcconfig):
  --team-id <ID>          Apple Developer Team ID (or APPLE_TEAM_ID / Local.xcconfig DEVELOPMENT_TEAM)
  --bundle-id <ID>        Registered App ID (or APPLE_BUNDLE_ID / Local.xcconfig PRODUCT_BUNDLE_IDENTIFIER)
  --version <X.Y.Z>       Marketing version (CFBundleShortVersionString), e.g. 0.11.0
  --build <N>             Monotonic positive integer build number (CFBundleVersion), e.g. 2

Authentication (choose ONE):
  Local Xcode account     Default when --key-path is omitted; uses Xcode's signed-in Apple Developer account
                          with -allowProvisioningUpdates (no .p8 key required).
  ASC API Key (.p8)       Provide ALL THREE: --key-path <file> --key-id <ID> --issuer-id <UUID>

Mode & safety options:
  --platform ios|macos    Archive the mobile client (default) or the native macOS client.
  --upload                Explicitly upload to Apple Internal TestFlight (destination = upload).
                          Without --upload, runs local export verification ONLY (destination = export).
  --group <NAME>          Optional Internal TestFlight group name (e.g. PR) to auto-assign via ASC API
                          after upload finishes processing (requires .p8 credentials or ~/.nestra/asc.json).
  --asc-config <file>     Optional local JSON config with key_path, key_id, issuer_id, group
                          (default: ~/.nestra/asc.json if present).
  --export-only           Alias for default local verification without uploading.
  --project-dir <dir>     Path to apps/NestraMobile directory to archive (default: this repo's apps/NestraMobile).
  --local-xcconfig <file> Optional path to gitignored Local.xcconfig to read DEVELOPMENT_TEAM / PRODUCT_BUNDLE_IDENTIFIER.
  --write-plist <file>    Write the generated ExportOptions.plist to <file> and exit (no xcodebuild).
  --export-dir <dir>      Copy local exported artifacts to <dir> when running without --upload.
  -h, --help              Show this help message.
EOF
}

while [[ $# -gt 0 ]]; do
  case "$1" in
    --platform) require_opt_arg "$@"; PLATFORM="$2"; shift 2 ;;
    --team-id) require_opt_arg "$@"; TEAM_ID="$2"; shift 2 ;;
    --bundle-id) require_opt_arg "$@"; BUNDLE_ID="$2"; shift 2 ;;
    --version) require_opt_arg "$@"; VERSION="$2"; shift 2 ;;
    --build) require_opt_arg "$@"; BUILD_NUM="$2"; shift 2 ;;
    --key-path) require_opt_arg "$@"; KEY_PATH="$2"; shift 2 ;;
    --key-id) require_opt_arg "$@"; KEY_ID="$2"; shift 2 ;;
    --issuer-id) require_opt_arg "$@"; ISSUER_ID="$2"; shift 2 ;;
    --group) require_opt_arg "$@"; INTERNAL_GROUP="$2"; shift 2 ;;
    --asc-config) require_opt_arg "$@"; ASC_CONFIG="$2"; shift 2 ;;
    --upload) DO_UPLOAD=1; shift ;;
    --export-only) DO_UPLOAD=0; shift ;;
    --project-dir) require_opt_arg "$@"; PROJECT_DIR="$2"; shift 2 ;;
    --local-xcconfig) require_opt_arg "$@"; LOCAL_XCCONFIG="$2"; shift 2 ;;
    --write-plist) WRITE_PLIST_REQUESTED=1; require_opt_arg "$@"; DRY_RUN_PLIST="$2"; shift 2 ;;
    --export-dir) require_opt_arg "$@"; KEEP_EXPORT_DIR="$2"; shift 2 ;;
    -h|--help) usage; exit 0 ;;
    *) echo "ERROR: Unknown argument: $1" >&2; usage >&2; exit 2 ;;
  esac
done

SCRIPT_PATH="$(python3 -c 'import os,sys; print(os.path.realpath(sys.argv[1]))' "${BASH_SOURCE[0]}")"
SCRIPT_DIR="$(cd "$(dirname "$SCRIPT_PATH")" && pwd)"
DEFAULT_MOBILE_DIR="$(cd "$SCRIPT_DIR/.." && pwd)"
if [[ -z "$PROJECT_DIR" ]]; then
  PROJECT_DIR="$DEFAULT_MOBILE_DIR"
fi
if [[ -z "$LOCAL_XCCONFIG" ]]; then
  LOCAL_XCCONFIG="$DEFAULT_MOBILE_DIR/Config/Local.xcconfig"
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

if [[ -z "$TEAM_ID" || "$TEAM_ID" == "YOUR_APPLE_TEAM_ID" ]]; then
  echo "ERROR: Missing Apple Developer Team ID." >&2
  echo "Set DEVELOPMENT_TEAM in gitignored apps/NestraMobile/Config/Local.xcconfig," >&2
  echo "export APPLE_TEAM_ID, or pass --team-id <TEAM_ID>." >&2
  exit 2
fi
if [[ ! "$TEAM_ID" =~ ^[A-Z0-9]{10}$ ]]; then
  echo "ERROR: Invalid --team-id format (expected 10 uppercase alphanumeric characters)." >&2
  exit 2
fi

if [[ -z "$BUNDLE_ID" ]]; then
  echo "ERROR: Missing Bundle ID. Set PRODUCT_BUNDLE_IDENTIFIER in gitignored Local.xcconfig, APPLE_BUNDLE_ID, or --bundle-id." >&2
  exit 2
fi
if [[ ! "$BUNDLE_ID" =~ ^[A-Za-z0-9-]+(\.[A-Za-z0-9-]+)+$ ]]; then
  echo "ERROR: Invalid --bundle-id '$BUNDLE_ID' (expected reverse-DNS identifier)." >&2
  exit 2
fi

if [[ -z "$VERSION" || ! "$VERSION" =~ ^[0-9]+\.[0-9]+(\.[0-9]+)?$ ]]; then
  echo "ERROR: Invalid or missing --version '$VERSION' (expected MAJOR.MINOR or MAJOR.MINOR.PATCH, e.g. 0.11.0)." >&2
  exit 2
fi

if [[ -z "$BUILD_NUM" || ! "$BUILD_NUM" =~ ^[1-9][0-9]*$ ]]; then
  echo "ERROR: Invalid or missing --build '$BUILD_NUM' (expected positive integer >= 1)." >&2
  exit 2
fi

# Load optional local ~/.nestra/asc.json defaults ONLY when user didn't supply partial .p8 credentials.
if [[ -z "$KEY_PATH" && -z "$KEY_ID" && -z "$ISSUER_ID" && -n "$ASC_CONFIG" && -f "$ASC_CONFIG" ]]; then
  while IFS='=' read -r k v; do
    case "$k" in
      key_path) [[ -z "$KEY_PATH" ]] && KEY_PATH="$v" ;;
      key_id) [[ -z "$KEY_ID" ]] && KEY_ID="$v" ;;
      issuer_id) [[ -z "$ISSUER_ID" ]] && ISSUER_ID="$v" ;;
      group) [[ -z "$INTERNAL_GROUP" ]] && INTERNAL_GROUP="$v" ;;
    esac
  done < <(python3 - "$ASC_CONFIG" <<'PY'
import json, pathlib, sys
p = pathlib.Path(sys.argv[1]).expanduser()
if p.is_symlink():
    raise SystemExit("ERROR: ASC config must not be a symlink")
data = json.loads(p.read_text(encoding="utf-8"))
if isinstance(data, dict):
    for key in ("key_path", "key_id", "issuer_id", "group"):
        val = data.get(key)
        if isinstance(val, str) and val.strip():
            out = str(pathlib.Path(val.strip()).expanduser()) if key == "key_path" else val.strip()
            print(f"{key}={out}")
PY
  )
fi

# Validate authentication mode cleanly: either local Xcode account (0 key args) OR complete .p8 trio (all 3 args).
AUTH_MODE="xcode-account"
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
  AUTH_MODE="asc-api-key"
fi
if [[ "$DO_UPLOAD" -eq 1 && -n "$INTERNAL_GROUP" && "$AUTH_MODE" != "asc-api-key" ]]; then
  echo "ERROR: --group '$INTERNAL_GROUP' auto-distribution requires App Store Connect API (.p8) credentials." >&2
  echo "Configure ~/.nestra/asc.json or pass --key-path, --key-id, and --issuer-id." >&2
  exit 2
fi

EXPORT_DESTINATION="export"
if [[ "$DO_UPLOAD" -eq 1 ]]; then
  EXPORT_DESTINATION="upload"
fi

write_export_options_plist() {
  local target_plist="$1"
  local dest="$2"
  cat > "$target_plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key>
  <string>app-store-connect</string>
  <key>destination</key>
  <string>${dest}</string>
  <key>signingStyle</key>
  <string>automatic</string>
  <key>teamID</key>
  <string>${TEAM_ID}</string>
  <key>testFlightInternalTestingOnly</key>
  <true/>
  <key>manageAppVersionAndBuildNumber</key>
  <false/>
  <key>uploadSymbols</key>
  <true/>
</dict>
</plist>
EOF
}

if [[ "$WRITE_PLIST_REQUESTED" -eq 1 ]]; then
  if [[ -z "$DRY_RUN_PLIST" ]]; then
    echo "ERROR: --write-plist requires a non-empty output path." >&2
    exit 2
  fi
  write_export_options_plist "$DRY_RUN_PLIST" "$EXPORT_DESTINATION"
  echo "Wrote ExportOptions.plist ($EXPORT_DESTINATION, internal-only) to $DRY_RUN_PLIST"
  exit 0
fi

case "$PLATFORM" in
  ios) SCHEME=NestraMobile; SDK=iOS; ASC_PLATFORM=IOS; APP_PATH=NestraMobile.app; CONTENTS="" ;;
  macos) SCHEME=NestraDesktop; SDK=macOS; ASC_PLATFORM=MAC_OS; APP_PATH=Nestra.app; CONTENTS=Contents/ ;;
  *) echo "Invalid --platform (expected ios or macos)" >&2; exit 2 ;;
esac
PROJECT="$PROJECT_DIR/NestraMobile.xcodeproj"
if [[ ! -d "$PROJECT" ]]; then
  echo "ERROR: Xcode project not found at $PROJECT" >&2
  exit 2
fi

WORK_DIR="$(mktemp -d -t nestra-tf-XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT

ARCHIVE_PATH="$WORK_DIR/$SCHEME.xcarchive"
EXPORT_PATH="$WORK_DIR/export"
EXPORT_PLIST="$WORK_DIR/ExportOptions.plist"
write_export_options_plist "$EXPORT_PLIST" "$EXPORT_DESTINATION"

AUTH_ARGS=()
if [[ "$AUTH_MODE" == "asc-api-key" ]]; then
  AUTH_ARGS=(
    -authenticationKeyPath "$KEY_PATH"
    -authenticationKeyID "$KEY_ID"
    -authenticationKeyIssuerID "$ISSUER_ID"
  )
fi

echo "==> Mode     : ${AUTH_MODE} | destination=${EXPORT_DESTINATION} | internalTestingOnly=true"
echo "==> Target   : ${BUNDLE_ID} v${VERSION} (build ${BUILD_NUM})"
echo "==> Archiving $SCHEME..."

if [[ "${#AUTH_ARGS[@]}" -gt 0 ]]; then
  "$XCODEBUILD_BIN" archive \
    -project "$PROJECT" \
    -scheme "$SCHEME" \
    -configuration Release \
    -destination "generic/platform=$SDK" \
    -archivePath "$ARCHIVE_PATH" \
    -allowProvisioningUpdates \
    "${AUTH_ARGS[@]}" \
    DEVELOPMENT_TEAM="$TEAM_ID" \
    PRODUCT_BUNDLE_IDENTIFIER="$BUNDLE_ID" \
    MARKETING_VERSION="$VERSION" \
    CURRENT_PROJECT_VERSION="$BUILD_NUM"
else
  "$XCODEBUILD_BIN" archive \
    -project "$PROJECT" \
    -scheme "$SCHEME" \
    -configuration Release \
    -destination "generic/platform=$SDK" \
    -archivePath "$ARCHIVE_PATH" \
    -allowProvisioningUpdates \
    DEVELOPMENT_TEAM="$TEAM_ID" \
    PRODUCT_BUNDLE_IDENTIFIER="$BUNDLE_ID" \
    MARKETING_VERSION="$VERSION" \
    CURRENT_PROJECT_VERSION="$BUILD_NUM"
fi

# Mandatory pre-export verification gate: verify Bundle ID, Version, Build, Export Compliance & Code Signature!
APP_BUNDLE="$ARCHIVE_PATH/Products/Applications/$APP_PATH"
APP_PLIST="$APP_BUNDLE/${CONTENTS}Info.plist"
if [[ ! -f "$APP_PLIST" ]]; then
  echo "ERROR: Archived app Info.plist not found at $APP_PLIST" >&2
  exit 1
fi

ACTUAL_BUNDLE_ID="$("$PLISTBUDDY_BIN" -c "Print :CFBundleIdentifier" "$APP_PLIST")"
ACTUAL_VERSION="$("$PLISTBUDDY_BIN" -c "Print :CFBundleShortVersionString" "$APP_PLIST")"
ACTUAL_BUILD="$("$PLISTBUDDY_BIN" -c "Print :CFBundleVersion" "$APP_PLIST")"
ACTUAL_ENCRYPTION="$("$PLISTBUDDY_BIN" -c "Print :ITSAppUsesNonExemptEncryption" "$APP_PLIST" 2>/dev/null || echo "missing")"

echo "==> Verifying archived app metadata..."
if [[ "$ACTUAL_BUNDLE_ID" != "$BUNDLE_ID" ]]; then
  echo "ERROR: CFBundleIdentifier mismatch: expected '$BUNDLE_ID', got '$ACTUAL_BUNDLE_ID'" >&2
  exit 1
fi
if [[ "$ACTUAL_VERSION" != "$VERSION" ]]; then
  echo "ERROR: CFBundleShortVersionString mismatch: expected '$VERSION', got '$ACTUAL_VERSION'" >&2
  exit 1
fi
if [[ "$ACTUAL_BUILD" != "$BUILD_NUM" ]]; then
  echo "ERROR: CFBundleVersion mismatch: expected '$BUILD_NUM', got '$ACTUAL_BUILD'" >&2
  exit 1
fi
if [[ "$ACTUAL_ENCRYPTION" != "false" && "$ACTUAL_ENCRYPTION" != "NO" && "$ACTUAL_ENCRYPTION" != "0" ]]; then
  echo "ERROR: ITSAppUsesNonExemptEncryption must be false, got '$ACTUAL_ENCRYPTION'" >&2
  exit 1
fi

echo "==> Verifying archive code signature, Identifier & Team ID..."
"$CODESIGN_BIN" --verify --deep --strict --verbose=2 "$APP_BUNDLE"
if ! SIGN_INFO="$("$CODESIGN_BIN" -dvv "$APP_BUNDLE" 2>&1)"; then
  echo "ERROR: codesign -dvv failed on $APP_BUNDLE" >&2
  printf '%s\n' "$SIGN_INFO" >&2
  exit 1
fi
if ! printf '%s\n' "$SIGN_INFO" | grep -Fxq "TeamIdentifier=${TEAM_ID}"; then
  echo "ERROR: Code signature TeamIdentifier does not match expected team." >&2
  printf '%s\n' "$SIGN_INFO" | grep -E "^(Authority|TeamIdentifier|Identifier)=" >&2 || true
  exit 1
fi
if ! printf '%s\n' "$SIGN_INFO" | grep -Fxq "Identifier=${BUNDLE_ID}"; then
  echo "ERROR: Code signature Identifier does not match expected Bundle ID '${BUNDLE_ID}'." >&2
  printf '%s\n' "$SIGN_INFO" | grep -E "^(Authority|TeamIdentifier|Identifier)=" >&2 || true
  exit 1
fi

if [[ "$DO_UPLOAD" -eq 1 ]]; then
  echo "==> Exporting & uploading archive to Apple Internal TestFlight (testFlightInternalTestingOnly=true)..."
else
  echo "==> Exporting signed build locally WITHOUT uploading (pass --upload to send to Apple TestFlight)..."
fi

if [[ "${#AUTH_ARGS[@]}" -gt 0 ]]; then
  "$XCODEBUILD_BIN" -exportArchive \
    -archivePath "$ARCHIVE_PATH" \
    -exportPath "$EXPORT_PATH" \
    -exportOptionsPlist "$EXPORT_PLIST" \
    -allowProvisioningUpdates \
    "${AUTH_ARGS[@]}"
else
  "$XCODEBUILD_BIN" -exportArchive \
    -archivePath "$ARCHIVE_PATH" \
    -exportPath "$EXPORT_PATH" \
    -exportOptionsPlist "$EXPORT_PLIST" \
    -allowProvisioningUpdates
fi

if [[ "$DO_UPLOAD" -eq 1 ]]; then
  echo "==> Upload complete! Build ${VERSION} (${BUILD_NUM}) for ${BUNDLE_ID} sent to Internal TestFlight."
  if [[ -n "$INTERNAL_GROUP" && "$AUTH_MODE" == "asc-api-key" ]]; then
    echo "==> Waiting for Apple processing and assigning build to Internal TestFlight group '${INTERNAL_GROUP}'..."
    python3 "$SCRIPT_DIR/distribute_testflight.py" \
      --platform "$ASC_PLATFORM" \
      --bundle-id "$BUNDLE_ID" \
      --version "$VERSION" \
      --build "$BUILD_NUM" \
      --group "$INTERNAL_GROUP" \
      --key-path "$KEY_PATH" \
      --key-id "$KEY_ID" \
      --issuer-id "$ISSUER_ID" \
      --asc-config ""
  fi
else
  if [[ -n "$KEEP_EXPORT_DIR" ]]; then
    mkdir -p "$KEEP_EXPORT_DIR"
    cp -R "$EXPORT_PATH/." "$KEEP_EXPORT_DIR/"
    echo "==> Local export saved to $KEEP_EXPORT_DIR (NOT uploaded)."
  else
    echo "==> Local signed export verified successfully (NOT uploaded; re-run with --upload when ready)."
  fi
fi
