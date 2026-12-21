# Nestra internal TestFlight release guide

Use this workflow to distribute a tagged build of **Nestra** to internal TestFlight testers. App Store Connect controls the TestFlight name. The installed app uses **Nestra** on iPhone, iPad and Mac. The iOS scheme produces `NestraMobile.app`. The native macOS scheme `NestraDesktop` produces `Nestra.app`. Both share the same App Store Connect record and bundle identifier.

## Native Mac beta

Use the shared project and local signing config below. Verify the signed package first. With an Apple account signed into Xcode, use the following commands from the repository root. Set `VERSION` and `BUILD` to the intended version and build number.

```bash
swift test --package-path apps/NestraDesktop
ASC_CONFIG_PATH='' apps/NestraMobile/scripts/upload_testflight.sh --platform macos --version "$VERSION" --build "$BUILD" --export-only
```

For an approved internal upload, replace `--export-only` with `--upload`. Setting `ASC_CONFIG_PATH` to an empty string disables automatic loading of API credentials during packaging. Leave the ASC key environment variables unset to let Xcode sign the Mac installer with the local account. After a successful upload, use the configured App Store Connect API credentials and internal group to verify processing and assignment.

```bash
python3 apps/NestraMobile/scripts/distribute_testflight.py --platform MAC_OS --version "$VERSION" --build "$BUILD"
```

Always specify the Mac platform in both commands. The default is iOS, which can have the same version and build. The tagged promotion workflow below covers iOS.

## Release Guardrails (Non-Negotiable)

- **Internal TestFlight ONLY:** Every generated `ExportOptions.plist` enforces:
  - `method = app-store-connect`
  - `destination = upload` (only when `--upload` is explicitly passed; defaults to `export` for local verification)
  - `signingStyle = automatic`
  - `testFlightInternalTestingOnly = true`
  - `manageAppVersionAndBuildNumber = false`
- **No App Store publication & no external testers:** Never submit builds for App Store Review or External TestFlight groups.
- **No automatic upload on push:** `.github/workflows/testflight.yml` is strictly `workflow_dispatch` (manual), and local scripts default to **no upload** unless `--upload` is explicitly passed.
- **Explicit owner approval required:** Agents must **never** pass `--upload` unless the owner explicitly instructs them to upload a specific tag and build number.
- **Public repository hygiene:** Never commit Apple Team IDs, Apple IDs, `.p8` API keys, provisioning profiles, or `apps/NestraMobile/Config/Local.xcconfig`.

---

## One-Time Setup on a Release Mac (Local Xcode Signing — No `.p8` Required)

1. **Install the iOS platform in Xcode:**
   Open **Xcode → Settings → Components** (or run `xcodebuild -downloadPlatform iOS`) and ensure the iOS platform matching your Xcode SDK is installed.
2. **Sign into your Apple Developer account in Xcode:**
   Open **Xcode → Settings → Accounts → `+` → Apple Account**, sign in interactively (with 2FA), and confirm your Apple Developer team appears under **Manage Certificates**.
3. **Create the gitignored local signing config:**
   ```bash
   cp apps/NestraMobile/Config/Local.xcconfig.example apps/NestraMobile/Config/Local.xcconfig
   ```
   Edit `apps/NestraMobile/Config/Local.xcconfig` (strictly gitignored) and set:
   ```xcconfig
   DEVELOPMENT_TEAM = <YOUR_10_CHAR_APPLE_TEAM_ID>
   PRODUCT_BUNDLE_IDENTIFIER = <YOUR_REGISTERED_BUNDLE_ID>
   ```
   *(Alternatively pass `--team-id` / `--bundle-id` or export `APPLE_TEAM_ID` / `APPLE_BUNDLE_ID` in your shell.)*

---

## Promoting a Release Tag (Single Command)

All promotions run from a **clean detached Git worktree** at the requested tag so your active checkout and working tree are never modified.

### Step 0 — Whole-Journey Visual & UX Review (Before Cutting Mobile Releases)

Before promoting a mobile release that changes screens, navigation, themes, or owner actions, run the interactive Light + Dark journey capture against the synthetic live server and review the chronological Storyboards with a blind multimodal `ux-journey` CHALLENGE:

```bash
bash apps/NestraMobile/scripts/verify_journey_ux.sh --output-dir /tmp/nestra-journey-qa
```

- Inspect the generated `storyboard_*_light.png`, `storyboard_*_dark.png`, full-resolution step captures, and `manifest.json` via a blind multimodal reviewer (`--lens ux-journey --image ...`).
- Do **not** recommend a TestFlight upload if the visual journey review returns `FIX_REQUIRED` / `BLOCKED` (unintended Dark/Light flip, obscured primary CTA, raw code/technical leak dominating ordinary screens) or `UNVERIFIED` (incomplete journey, stale capture, or reviewer lacked pixel access).

### Step 1 — Local Verification Without Uploading (Always Run First)

```bash
# Full local archive + signature/version/Bundle ID verification + local signed export (NO upload):
./scripts/promote-testflight.sh v0.11.0 2

# Preflight-only verification (Swift tests, Info.plist, 1024x1024 RGB AppIcon,
# ExportOptions.plist contract, Swift 6 arm64-apple-ios17.0 compile, Mac signing diagnostics):
./scripts/promote-testflight.sh v0.11.0 2 --preflight-only
```

What the promoter verifies automatically before any upload is allowed:
1. Resolves `<tag>` cleanly and checks out a temporary detached `git worktree` (always removed on exit).
2. Derives Apple-compliant `CFBundleShortVersionString` (`v0.11.0` → `0.11.0`, `v0.10.0-rc.2` → `0.10.0`; override with `--version X.Y.Z` if needed) and validates strictly positive integer `<build-number>`.
3. Runs `swift test` in `apps/NestraMobile/Packages/NestraCore`.
4. Validates `project.pbxproj`, `Info.plist`, `ITSAppUsesNonExemptEncryption = false`, and the 1024×1024 RGB no-alpha `AppIcon-1024.png`.
5. Generates and validates `ExportOptions.plist` (`method=app-store-connect`, `signingStyle=automatic`, `testFlightInternalTestingOnly=true`, `manageAppVersionAndBuildNumber=false`).
6. Runs `xcodebuild archive -allowProvisioningUpdates` using the Mac's signed-in Xcode Apple Developer account (or optional `.p8` key if supplied).
7. Verifies the archived `.app` bundle **before** `-exportArchive`:
   - `CFBundleIdentifier` matches expected Bundle ID
   - `CFBundleShortVersionString` matches expected version
   - `CFBundleVersion` matches expected build number
   - `ITSAppUsesNonExemptEncryption` is `false`
   - `codesign --verify --deep --strict` succeeds and `TeamIdentifier` matches expected Team ID
8. Runs `xcodebuild -exportArchive -allowProvisioningUpdates` with `destination = export` (no upload) or `destination = upload` (only with `--upload`).

### Step 2 — Upload to Internal TestFlight (Explicit Owner Command Only)

Only after Step 1 passes **and** the owner explicitly asks to upload:

```bash
./scripts/promote-testflight.sh v0.11.0 2 --upload
```

Optional overrides (for example, promoting a pre-release tag or using an optional `.p8` API key instead of local Xcode signing):

```bash
# Override marketing version explicitly:
./scripts/promote-testflight.sh v0.11.0-rc.1 2 --version 0.11.0 --upload

# Optional headless App Store Connect API Key (.p8) mode:
./scripts/promote-testflight.sh v0.11.0 2 \
  --key-path ~/.appstoreconnect/private_keys/AuthKey_XXXXXXXXXX.p8 \
  --key-id XXXXXXXXXX \
  --issuer-id 00000000-0000-0000-0000-000000000000 \
  --upload
```

### Recover an uploaded build

If Xcode reported a successful upload, keep the same build number. With local
App Store Connect credentials and an internal group configured, run the
distribution step alone from the repository root. Replace the example version
and number with the uploaded pair.

```bash
python3 apps/NestraMobile/scripts/distribute_testflight.py --version 0.21.1 --build 23
```

A newly valid build can take longer to appear at the group assignment endpoint.
The script retries a 404 that specifically identifies the missing build within
the original timeout. It checks the exact build ID against the internal group
before reporting success, including after a conflict. An unconfirmed assignment
is a distribution error. Retrying this command never re-uploads an archive.

---

## Troubleshooting

- **Missing Apple Developer login in Xcode:** `promote-testflight.sh` exits with code `3` and tells you to sign into Xcode → Settings → Accounts before archiving.
- **`error: iOS XX.Y is not installed`:** Open Xcode → Settings → Components (or run `xcodebuild -downloadPlatform iOS`) to install the iOS platform image for your Xcode version.
- **Duplicate build number rejected by Apple:** Increment the second argument (`<build-number>`, e.g., `2` → `3`) — Apple requires monotonically increasing `CFBundleVersion` per marketing version train.
- **Native APNs Push Notifications:** `NestraMobile.entitlements` enables `aps-environment`. On each Mac host, configure an APNs Auth Key (`.p8`) locally via `nestra push configure --key-path <path> --key-id <key-id> --team-id <team-id> --bundle-id <bundle-id>` (never commit keys or IDs to git).
