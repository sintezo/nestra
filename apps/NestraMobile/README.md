# Nestra Mobile (iOS / iPadOS — v0.10.0)

Native SwiftUI companion app (Swift 6, iOS 17+, zero third-party dependencies) powered by the local `NestraCore` SwiftPM package.

## Features
- **Zero-Trust Multi-Node Pairing:** Camera QR scan, `nestra://pair` deep link (mandatory confirmation screen — never auto-redeems), or manual code entry. Bearer tokens live exclusively in iOS Keychain (`kSecAttrAccessibleWhenUnlockedThisDeviceOnly`).
- **3-Second Owner Dashboard:** Parallel federated polling across paired Nestra nodes, owner-priority sorting, protected read-only offline summary cache (`NSFileProtectionComplete`), and live authenticated SSE streaming (`Last-Event-ID`).
- **Decision Inbox:** Explicitly distinguishes `Open`, `Queued (HTTP 202)`, and `Committed` decisions. Mandatory Face ID / Touch ID (`deviceOwnerAuthenticationWithBiometrics`) before `decide` / `admin` actions.
- **Project Detail:** Progress bar, milestones, authenticated Living Eyes gallery with pinch-to-zoom, colored What Changed diff viewer, and biometric-gated Start / Resume / Stop.
- **Project Chat (`Consult` + `Vision → Plan`):** Read-only consultation with explicit `model_status`, plus immutable draft creation over registered projects (`GET /api/v1/projects`) and explicit biometric-gated `Approve & Start`.
- **Zero-Content Local Notifications:** Best-effort local alerts (`"Nestra czeka na decyzję"` + opaque `notification_id`, deduplicated by `(node_id, notification_id)`). Native APNs arrives in `v0.10.1`.

## Install on Your Physical iPhone (2 Minutes)
1. Copy the local signing template (gitignored):
   ```bash
   cp apps/NestraMobile/Config/Local.xcconfig.example apps/NestraMobile/Config/Local.xcconfig
   ```
   Set `DEVELOPMENT_TEAM` to your Apple Personal Team or Apple Developer Program Team ID (if using a free Personal Team, optionally add a personal suffix to `PRODUCT_BUNDLE_IDENTIFIER`).
2. Open `apps/NestraMobile/NestraMobile.xcodeproj` in Xcode, connect your iPhone via USB/Wi-Fi, select it as the destination, and press **Run (`Cmd+R`)**.
3. On your Mac host running `nestra ui --port 8787 --public-origin https://<host>.<tailnet>.ts.net` behind `tailscale serve`, generate a pairing QR:
   ```bash
   nestra pair --scopes read,chat,decide --label "iPhone" --origin https://<host>.<tailnet>.ts.net
   ```
4. Scan the QR code from **Nestra Mobile**, verify origin / `node_id` / scopes, and confirm.

## Automated Build & Verification
```bash
# SwiftPM core + Apple CoreImage QR + live Swift-to-Python E2E
cd apps/NestraMobile/Packages/NestraCore && swift test

# Unsigned iOS Simulator build verification
xcodebuild -project apps/NestraMobile/NestraMobile.xcodeproj \
  -scheme NestraMobile \
  -sdk iphonesimulator \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

## Internal TestFlight Promotion (Single Command)

Promote any tagged release from a clean detached worktree using local Xcode Apple Developer signing (no `.p8` API key required; defaults to local verification without uploading):

```bash
# 1. Verify locally without uploading (Swift tests + archive + signature/version/Bundle ID check + local export)
./scripts/promote-testflight.sh v0.11.0 2

# 2. Upload to Apple Internal TestFlight ONLY on explicit owner command
./scripts/promote-testflight.sh v0.11.0 2 --upload
```

See [docs/TESTFLIGHT_RELEASE.md](../../docs/TESTFLIGHT_RELEASE.md) for the complete setup checklist, `Local.xcconfig` configuration, and strict internal-only TestFlight guardrails.
