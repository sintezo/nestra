#!/usr/bin/env bash
# Headless TestFlight archive & upload script using App Store Connect API Key (.p8).
# Zero secrets stored in repo; works identically on local macOS and GitHub Actions macos-15.
set -euo pipefail

TEAM_ID=""
BUNDLE_ID=""
VERSION="0.10.0"
BUILD_NUM="1"
KEY_PATH=""
KEY_ID=""
ISSUER_ID=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --team-id) TEAM_ID="$2"; shift 2 ;;
    --bundle-id) BUNDLE_ID="$2"; shift 2 ;;
    --version) VERSION="$2"; shift 2 ;;
    --build) BUILD_NUM="$2"; shift 2 ;;
    --key-path) KEY_PATH="$2"; shift 2 ;;
    --key-id) KEY_ID="$2"; shift 2 ;;
    --issuer-id) ISSUER_ID="$2"; shift 2 ;;
    *) echo "Unknown argument: $1" >&2; exit 2 ;;
  esac
done

for req in TEAM_ID BUNDLE_ID KEY_PATH KEY_ID ISSUER_ID; do
  if [[ -z "${!req}" ]]; then
    echo "Missing required parameter: --$(echo "$req" | tr '[:upper:]_' '[:lower:]-')" >&2
    exit 2
  fi
done

if [[ ! -f "$KEY_PATH" ]]; then
  echo "App Store Connect API key file not found: $KEY_PATH" >&2
  exit 2
fi

REPO_ROOT="$(cd "$(dirname "$0")/../../.." && pwd)"
PROJECT="$REPO_ROOT/apps/NestraMobile/NestraMobile.xcodeproj"
WORK_DIR="$(mktemp -d -t nestra-tf-XXXXXX)"
trap 'rm -rf "$WORK_DIR"' EXIT

ARCHIVE_PATH="$WORK_DIR/NestraMobile.xcarchive"
EXPORT_PATH="$WORK_DIR/export"
EXPORT_PLIST="$WORK_DIR/ExportOptions.plist"

cat > "$EXPORT_PLIST" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>method</key>
  <string>app-store-connect</string>
  <key>destination</key>
  <string>upload</string>
  <key>signingStyle</key>
  <string>automatic</string>
  <key>teamID</key>
  <string>${TEAM_ID}</string>
  <key>uploadSymbols</key>
  <true/>
</dict>
</plist>
EOF

echo "==> Archiving NestraMobile ($BUNDLE_ID v$VERSION build $BUILD_NUM)..."
xcodebuild archive \
  -project "$PROJECT" \
  -scheme NestraMobile \
  -configuration Release \
  -destination 'generic/platform=iOS' \
  -archivePath "$ARCHIVE_PATH" \
  -allowProvisioningUpdates \
  -authenticationKeyPath "$KEY_PATH" \
  -authenticationKeyID "$KEY_ID" \
  -authenticationKeyIssuerID "$ISSUER_ID" \
  DEVELOPMENT_TEAM="$TEAM_ID" \
  PRODUCT_BUNDLE_IDENTIFIER="$BUNDLE_ID" \
  MARKETING_VERSION="$VERSION" \
  CURRENT_PROJECT_VERSION="$BUILD_NUM"

echo "==> Uploading archive to App Store Connect / TestFlight..."
xcodebuild -exportArchive \
  -archivePath "$ARCHIVE_PATH" \
  -exportPath "$EXPORT_PATH" \
  -exportOptionsPlist "$EXPORT_PLIST" \
  -allowProvisioningUpdates \
  -authenticationKeyPath "$KEY_PATH" \
  -authenticationKeyID "$KEY_ID" \
  -authenticationKeyIssuerID "$ISSUER_ID"

echo "==> Upload complete! Build $VERSION ($BUILD_NUM) will appear in TestFlight after Apple processing."
