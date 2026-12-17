# Nestra Mobile for iPhone and iPad

Native SwiftUI companion app (Swift 6, iOS 17+, zero third-party dependencies) powered by the local `NestraCore` SwiftPM package.

## Design system

`Sources/NestraMobile/Theme.swift` defines Deep Archival Slate and Warm Archival Paper. Use
`NestraTheme.canvas`, `surface` and `secondarySurface` for depth, `ink` and `muted` for
text, and `NestraTheme.Typography` for Dynamic Type. Use `.nestraCard()` and
`NestraPrimaryButtonStyle` or `NestraSecondaryButtonStyle` for controls.
`StatusPill` pairs human-readable states with signal colors and symbols. Blue and burnt orange
identify Neon and Astra. Emerald signals agreement, amber calls for attention and rose marks errors.
Use `.studioThumbCapsule()` for floating controls over the solid canvas.

`NestraBrandMark` and the app icon share the twin-orbit artwork in
`scripts/render_app_icon.swift`. Run the following from the repository root on macOS
to regenerate the opaque 1024 × 1024 RGB source in the AppIcon asset catalog.

```bash
swift apps/NestraMobile/scripts/render_app_icon.swift
```

## Features
- **Chat and Consult** show your message and a thinking card immediately. You can type a follow-up while you wait. A failed send restores the original draft if the composer is still empty.
- **Archive** hides a stopped mission from Today and Morning Digests. Long-press the card or use the archive box in Mission. The Mac must be online and the device needs `decide` or `admin` access and biometric confirmation. Restore the mission on the Mac with `nestra archive --state-dir <dir> --undo`.
- **Zero-Trust Multi-Node Pairing:** Camera QR scan, `nestra://pair` deep link (mandatory confirmation screen — never auto-redeems), or manual code entry. Bearer tokens live exclusively in iOS Keychain (`kSecAttrAccessibleWhenUnlockedThisDeviceOnly`).
- **Today** prioritizes decisions across paired Macs. Filter by studio, open the featured image to inspect a mission, or expand Details for branch, sessions, retries, elapsed time and milestones. Offline summaries are read-only.
- **Resolve** lets you drag the seam or tap either reviewer to compare evidence. Only the separate approval button requests biometric confirmation. Text questions support suggested and custom answers.
- **Steer** opens from **What’s next?** with the featured mission pinned. Switch between Chat and Ideas or draft a plan from a conversation.
- **Project Detail & Happening Now Live Pulse (`v0.15.0`):** Real-time humanized worker steps streamed over SSE from active runs (`Astra` / `Neon` / `Nestra`), milestones, authenticated Living Eyes gallery with pinch-to-zoom, colored What Changed diff viewer, and biometric-gated Start / Resume / Stop.
- **First-Class Multi-Turn Chat (`v0.13.0`–`v0.14.0`):** Continuous cluster-wide and project-scoped conversations with rendered Markdown, automatic local host LLM discovery (no opt-in flag required), explicit unavailable-model feedback, and 1-tap `Draft Plan` → biometric `Approve & Start`.
- **Idea Hive & User Intervention Insights (`v0.11.0` / `v0.15.0`):** Frictionless thought capture, agent observations, and recurring friction pattern insights separating genuine owner decisions from automatable busywork.
- **Native APNs Push Notifications (`v0.13.0`):** Zero-secret time-sensitive APNs alerts via `NestraMobile.entitlements` + local `nestra push configure` on each Mac host (with zero-content local fallback).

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

## Live-server Simulator QA

Run this from the repository root on macOS with Git, Python 3, Xcode, the
iPhone 17 Pro device type and the iOS 26.5 Simulator runtime installed.

```bash
apps/NestraMobile/scripts/verify_live_simulator_qa.sh --output-dir apps/NestraMobile/.build/evidence
```

The harness builds the Debug app on a disposable simulator and starts
`nestra ui --port 0` on loopback. It creates a temporary Git repository,
approves a garden journal mission and saves a project idea and chat turn.
Only the model reply is scripted via `NESTRA_CHAT_LLM_ARGV`. A temporary
host name keeps your Mac's name out of the screenshots.

Each launch redeems a fresh single-use code and syncs runs, projects, ideas
and chat threads. The harness also checks the chat messages and mission
detail requests. Apple Vision reads the captured pixels locally to confirm
that the mission goal, assistant reply and milestone title reached the UI.
A failed check exits nonzero. Each run deletes its Simulator clone and temporary
server data on exit. The harness keeps an unpaired iOS template under
`~/Library/Caches/dev.nestra.mobile.liveqa` and incremental Xcode build data
under `apps/NestraMobile/.build/live-qa`. It installs the app only on the clone.
The output directory receives these files on success.

| File | Evidence |
| --- | --- |
| `live_http_trace.json` | HTTP paths in request order, excluding query strings, headers and bodies |
| `living_eyes_live_01_command.png` | Approved garden journal mission |
| `living_eyes_live_02_chat.png` | Saved conversation about spring flowers |
| `living_eyes_live_03_detail.png` | Mission details and first milestone |
| `living_eyes_live_04_pulse.png` | Live test activity on the same mission |
| `living_eyes_live_05_completed.png` | Completed mission with live indicators cleared |

The launch arguments `--qa-live-origin`, `--qa-live-code` and `--qa-screen`
are compiled only for Debug Simulator builds. They require a numeric
`http://127.0.0.1:PORT` origin and use isolated in-memory pairing storage.

## Preview-only Living Eyes captures

On macOS with Xcode, Python 3 and the iOS 26.5 Simulator runtime installed, run
the following from the repository root. For a Nestra run, use its `evidence`
directory as the output directory so the gallery picks up the PNGs.

```bash
apps/NestraMobile/scripts/capture_simulator_screenshots.sh --output-dir apps/NestraMobile/.build/evidence
```

The harness creates a temporary iPhone 17 Pro on iOS 26.5 when available.
It can use a different installed runtime or another available iPhone. The
unsigned build targets that simulator by its unique ID. Each capture waits
for the app to become active, then uses `simctl io` to save a full-resolution
PNG with the status bar set to 9:41.

Before publishing, `verify_simulator_screenshots.swift` checks resolution and
brightness and uses Apple Vision locally to find a distinctive label on each
screen. Update the expected labels alongside intentional copy changes.
A failed launch, timeout, missing image or failed check exits nonzero. On exit,
the harness terminates the app and removes its temporary device and build files.
A successful run replaces these nine files.

| Living Eyes file | What to check |
| --- | --- |
| `living_eyes_01_onboarding_dark.png` | Twin orbits, headline and QR action |
| `living_eyes_02_command_dark.png` | Today with the featured decision |
| `living_eyes_03_command_light.png` | Same content on Warm Archival Paper |
| `living_eyes_04_projects_dark.png` | Both projects and their missions |
| `living_eyes_05_ideas_dark.png` | Quick capture, filters and idea provenance |
| `living_eyes_06_detail_dark.png` | Live milestone rail and activity |
| `living_eyes_07_app_icon.png` | Original RGB asset, copied without resampling |
| `living_eyes_08_chat_dark.png` | Sample conversation on Deep Archival Slate |
| `living_eyes_09_chat_light.png` | Sample conversation on Warm Archival Paper |

For interactive inspection on a simulator, add the following arguments to the
Xcode scheme under **Run → Arguments Passed On Launch**.

```text
--demo-preview --demo-screen detail --demo-appearance dark
```

Choose `onboarding`, `command` (default), `chat`, `projects`, `ideas` or `detail` and
`dark` (default) or `light`. The environment variable `NESTRA_DEMO_PREVIEW=1`
or the argument `NESTRA_DEMO_PREVIEW` also enables preview. Screen and appearance
flags alone never enable it. Device builds exclude the fixtures.

Open **Diff** and **Eyes** on the running mission to inspect the patch and zoom
the sample trail card. Open **Share a field journal → Digest** for the paused
mission. Preview uses isolated in-memory stores and blocks pairing and network
requests. It skips notifications, background refresh, foreground polling and
pairing links. Remove the opt-in flag or variable to resume normal launches.

## Automated Build & Verification
```bash
# SwiftPM core + Apple CoreImage QR + live Swift-to-Python E2E
swift test --package-path apps/NestraMobile/Packages/NestraCore
python3 -m unittest tests/test_testflight_promotion.py

# Unsigned iOS Simulator build verification
xcodebuild -project apps/NestraMobile/NestraMobile.xcodeproj \
  -scheme NestraMobile \
  -sdk iphonesimulator \
  -destination 'generic/platform=iOS Simulator' \
  CODE_SIGNING_ALLOWED=NO build
```

## Native Push Notifications (APNs) & Live Mobile Chat

Configure Apple Push Notification Service locally on each Mac host (credentials are stored under `~/.nestra/` with `0600` permissions — NEVER commit `.p8` keys, Key IDs, or Team IDs):

```bash
nestra push configure \
  --key-path ~/.nestra/AuthKey_XXXXXXXXXX.p8 \
  --key-id XXXXXXXXXX \
  --team-id YOUR_APPLE_TEAM_ID \
  --bundle-id dev.example.nestra

nestra push status
```

Live multi-turn mobile **Chat** connects to `/api/v1/chat/threads` on paired Mac hosts.
The host automatically uses an available local `run_neon.py` or `run_astra.py`
adapter with its installed CLI. Set `NESTRA_CHAT_LLM_DISABLED=1` on the host
to disable model calls.

## Internal TestFlight Promotion (Single Command)

Promote any tagged release from a clean detached worktree using local Xcode Apple Developer signing (no `.p8` API key required; defaults to local verification without uploading):

```bash
# 1. Verify locally without uploading (Swift tests + archive + signature/version/Bundle ID check + local export)
./scripts/promote-testflight.sh v0.11.0 2

# 2. Upload to Apple Internal TestFlight ONLY on explicit owner command
./scripts/promote-testflight.sh v0.11.0 2 --upload
```

See [docs/TESTFLIGHT_RELEASE.md](../../docs/TESTFLIGHT_RELEASE.md) for the complete setup checklist, `Local.xcconfig` configuration, and strict internal-only TestFlight guardrails.
