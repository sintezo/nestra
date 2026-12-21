# Nestra for iPhone and iPad

Open **Chat** and choose a Mac. Start without a project for ordinary questions or select a project for a build. **Auto** switches between lightweight chat, **Agent** for more demanding requests and specialist modes. Use **Work** to find results, link existing tasks and return to the same conversation. One-request folder selection is available on the executing Mac. [Project conversations](../../docs/conversation.md) covers ARCHITECT approvals, host requirements and retries.

## Task cards in 0.48.0 (57)

Open a linked task to see its progress, milestones, session count and elapsed time. The host can choose the order of those facts. The layout stays fixed during your visit, even when the numbers change. Reopen the task to see a new layout. An older Mac or an unknown layout keeps the original display. Controls for decisions and starting or stopping work stay local to the app.

## Automatic updates and reconnecting

Apple installs the app itself. To enable automatic updates, choose the setting for your installation.

- **[TestFlight](https://testflight.apple.com/)** — Open Nestra’s page in TestFlight. Enable **Automatic Updates** under **App Information** on iPhone or iPad, or **App Settings** on Mac. This per-app choice also applies to an existing installation. Beta builds expire after up to 90 days.
- **[App Store](https://support.apple.com/en-us/102629)** — On iPhone or iPad, open **Settings → Apps → App Store → App Updates**. On Mac, open **App Store → Settings → Automatic Updates**. These settings apply to App Store installations.

Apple controls when an available build installs. No Apple-distributed client downloads executable updates from your Mac. Updating the Mac host separately can make supported features available without installing another phone build. Features that require new client code still need an Apple update.

When you return to the app or a Mac reconnects, Nestra checks that Mac’s current permissions and features. Older hosts can omit update information. If a restart interrupts a read, the client waits briefly and retries. During a longer outage, cached summaries remain read-only. Unsent drafts stay on this device for the same pairing, permissions and project registration.

If sending or approving was interrupted, check the thread or plan after reconnecting. Nestra reads back the result and never automatically resends a message, approval or Start request. If the message is still unsent, retrying it unchanged uses its original request ID. Editing it creates a new request.

## Studio on iOS in 0.46.0 (55)

The Mac and iPhone apps share the folded violet mark, welcome artwork and code highlighting. In an empty project conversation, tap **Plan**, **Compare** or **Review** to set a method. Tap the selected shortcut again to return to **Auto**. You can also use the method menu beside Send. Changing a method leaves your message unsent.

Use the sidebar icon to search conversations and task titles on the selected Mac. With **All** selected, matching conversations come first and tasks appear separately when the Mac is online. Filtering to a project searches just its conversations. Opening a task takes you to its details and preserves the chat draft.

## Planning progress in 0.46.0 (50)

During **Compare approaches**, chat shows the current planning step. Tap **Earlier steps** to see how the Mac checked changes, updated affected steps or reviewed the plan. The reply explains which work the Mac kept. If **Project changed · Progress saved** appears, tap **Resume negotiation** on the latest reply when available. This leaves approval and Start as separate decisions.

## Finding conversations and projects in 0.45

Tap the sidebar icon to search this Mac’s chats by title, preview or project. Open **All** and choose the current project to narrow the list. Use the compose icon to start a new conversation in the same project.

Tap the chat title or switch to **Projects** to see projects grouped by Mac. The checkmark identifies the current selection. Use **+** to add a project or **General** to chat without one. If you have paired several Macs, choose the destination for either action. The menu shows which Macs are offline or require access.

## Returning to work in 0.43 and 0.44

Reopen a thread to recover its unsent draft and check for new replies. The draft stays on this device under the same pairing, permission revision and project registration. After an interrupted submission, retry the same request to reuse its identifier. Restoring a draft sends nothing.

Tap **View result** on a completed task to inspect its screenshots and file changes. Open a screenshot for a closer look. Code requires the host’s code-read permission. A completed task can have only a report. A preview does not imply that anything has been deployed.

## Review and repair in 0.33.0 (36)

[Follow a rejected proposal through repair](../../docs/hill-climbing.md#reproducing-a-veto-and-repairing-it-in-033). On new built-in routing missions the Mac checks both authors against public PL/EN requests. A reproducible objection can use the next approved trial for a replacement by the same author. Inspect the original example and fresh verdict on iPhone or in Mission Control. Run `nestra climb-replay --state-dir "$STATE" --trial 1` on the Mac to reproduce the differences locally.

## Final review in 0.32.0 (35)

Open a hill-climb mission on iPhone to see who authored the accepted changes and who reviewed the final revision. The host checks the built-in Codex and Antigravity routes, distinct temporary workspaces and the full chain of accepted edits. A co-author reviewing a cumulative diff, custom workers, or missing evidence cannot establish separation. A veto blocks handoff even if it has no reason code. See the [review evidence contract](../../docs/hill-climbing.md#final-review-evidence).

## Queues and evidence in 0.31.0 (34)

[Queue approved missions on the Mac](../../docs/queue.md) with dependencies and a shared deadline. Open Work on iPhone to check progress and see which missions need evidence. Use the offline export on a physical iPhone running a Release build to collect observations. Simulation data cannot certify a release. A policy change still requires measured reliability, paired evaluation and an explicit owner decision.

## Verified delivery in 0.30.0 (33)

[Review one mission on Mac](../../docs/pipeline.md#composed-missions-in-030) to combine a build with optional optimization and final checks. The default result is a local branch. Authorize GitHub and internal TestFlight steps individually on the Mac. The phone shows progress, pending steps and delivery evidence. Internal distribution requires a trusted builder and confirmation from Apple.

## Mission outcomes in 0.29.0 (32)

Open **Work** on iPhone or select a run in Mission Control to see the goal, acceptance checks, next step, time and token coverage. A verified outcome requires intact Git evidence. Missing usage stays unknown. [Link a T3 observation](../../docs/pipeline.md) from the Mac to see its current activity without copying messages or granting control. If the source disconnects, Nestra keeps the last observation and marks it stale.

## Agent quality and token use in 0.28.0 (31)

Ask **Optymalizuj routing czatu do 98% przez 30 minut, zwięzły kontekst** in a selected project. Change the draft with **Pełny kontekst** or **Balanced context** before approval. The mission chart shows trial scores, token counts, and coverage by role. Missing measurements stay separate. See the [policy comparison guide](../../docs/efficiency.md) to compare matched tasks and inspect the evidence required for a savings claim.

## App performance in 0.27.0 (30)

Ask **Przyspiesz otwieranie czatu do 25 ms przez 30 minut** in a selected Nestra project. Check the scenario, target, scope and budget before approval. Inspect the p50 and p95 measurements, phase times and source in the mission chart. The built-in chat profile measures the Mac's conversation processing. Startup and chart profiles require calibration on your project. [Measurement guide](../../docs/app-performance.md).

## Experimental optimization in 0.26.0 (29)

Use an updated Mac with a registered profile. From the selected project ask **Optymalizuj routing czatu do 98% przez 30 minut**. Check the metric, budget and protected behavior in the plan before approval. The live chart in mission details distinguishes measured attempts from the best version retained. The final owner decision leaves integration under your control. See the [owner guide](../../docs/hill-climbing.md).


Native SwiftUI companion app (Swift 6, iOS 17+, zero third-party dependencies) powered by the local `NestraCore` SwiftPM package.

## Design system

`Sources/NestraMobile/Theme.swift` defines Deep Archival Slate and Warm Archival Paper. Use
`NestraTheme.canvas`, `surface` and `secondarySurface` for depth, `ink` and `muted` for
text, and `NestraTheme.Typography` for Dynamic Type. Use `.nestraCard()` and
`NestraPrimaryButtonStyle` or `NestraSecondaryButtonStyle` for controls.
`StatusPill` pairs human-readable states with signal colors and symbols. Blue and burnt orange
identify Neon and Astra. Emerald signals agreement, amber calls for attention and rose marks errors.
Use `.studioThumbCapsule()` for floating controls over the solid canvas.

`NestraBrandMark` and the app icon share the folded N artwork in
`scripts/render_app_icon.swift`. Run the following from the repository root on macOS
to regenerate the opaque 1024 × 1024 RGB source in the AppIcon asset catalog.

```bash
swift apps/NestraMobile/scripts/render_app_icon.swift
```

## Mac projects

Use the project menu or ask in chat, in English or Polish. For example, try “Załóż nowy projekt o nazwie Faktury w folderze Projects” or “Add folder Projects/Invoices as a project”. The folders live on the selected Mac. You can cancel at the preview without creating a directory or changing Git.

1. Pick a folder or name a new one inside an allowed workspace. By default the Mac offers `Projects` and creates it on confirmation if needed.
2. Check the preview and confirm on the phone. A preview is valid on that device for ten minutes. Request a fresh one if the Mac restarts, the folder changes or permissions change.
3. Continue in the new project chat. You can type “Przygotuj plan” without repeating the project name. Launch still requires a separate plan review and approval.

Nestra reuses existing Git history and opens an existing registration for the same folder. If the folder needs Git, the Mac initializes it and creates an **empty first commit**. It preserves staged changes and leaves your files untouched. Only files committed to Git are available in a mission's separate worktree. Review and commit any existing files you want to include. Setup never pushes code or starts a mission.

Requires a v0.24 or newer Mac host and the `read`, `chat`, `code_read` and `decide` scopes. The picker shows up to 250 child folders per level. It skips hidden folders, symbolic links and common build directories, and stops at repository boundaries. Select a folder inside a workspace, not the workspace itself. Linked Git worktrees and bare repositories are unsupported. See [host configuration](../../README.md#v024--add-a-mac-project-from-iphone) for custom workspaces.

### Shared folders

With a v0.25.0 host, type **“Wybierz folder na Macu”** or **“Browse Mac folders”** in chat. Navigate Home or a mounted volume, select the parent of the projects you want, then review and confirm with Face ID. You can also open the browser from **Shared Folders** or the project picker’s **Manage Shared Folders** button. Browsing only requests folder names and never changes sharing. With explicit `NESTRA_MOBILE_PROJECT_ROOTS`, only configured choices are available.

For suggestions or manual entry with v0.24.1 and later, open **Macs → your Mac → Shared Folders**. Pick a suggestion or enter an existing location such as `~/Work` or `/Volumes/SSD/Clients`. Confirm with Face ID, then select a child folder in New Project. A Mac with an explicit workspace policy allows changes only within the configured list.

In chat try **“Pokaż udostępnione katalogi”**, **“Udostępnij folder ~/Work”** or **“Przestań udostępniać folder Work”**. You can cancel before confirmation. Changes apply to all owner devices on the Mac. Stopping sharing keeps your files and existing project access intact.

## Authorization on this device

Choose a profile in **Hosts & Pairing**. It applies to this device across paired Macs. Host permissions, revision checks and the explicit confirmation of scope and budget still apply.

- **Standard** is the default. Approving implementation requires verification. Planning, negotiation, linking, archiving, muting, stopping and starting approved work within its limits skip the system prompt.
- **Relaxed** is for trusted devices. You still confirm implementation. A bounded internal plan with a ready execution gate and no requested secrets can skip biometric verification.
- **Strict** also verifies Architect planning, task controls, linking and organization changes. Ordinary conversation stays prompt-free.

Pairing, unpairing, project and shared-folder access, experiments, blocking answers, destructive actions and lowering protection always require fresh verification. Unknown actions and incomplete approval details also require verification.

## Features
- **Nestra** opens on a fresh conversation. The project menu selects a Mac and project. Use **Threads** to reopen a saved conversation. The strip above the thread shows a pending decision or a delivery that’s active or ready.
- **Explore** in **Work → Saved Ideas** starts a project conversation immediately. Use **+ → Attach Idea** to choose an idea and write your own question. The removable chip and message tag show context stored separately from your words.
- **Live replies** arrive over server-sent events. Expand **Earlier steps** for host activity or tap **Stop** to cancel. A dropped stream resumes from the last event after checking the saved turn. Pull down to reconnect after going offline.
- **Plans** appear inline. Ask for a plan or reply “Tak” or “Yes” to a plan offer. In General, the host uses the sole registered project or asks which one to use. Reply with the project name or ID in the same conversation. You can also type “Revise the plan”, “Resume negotiation” or “Plan status”. **Review & Launch** checks the draft fingerprint and opens Plan Review. Confirm the reviewed revision before launch.
- **Chat actions** include “Show projects”, “Show ideas” and “Project status”. “Save idea – remind me to water the garden” adds an entry to Saved Ideas. If the agent proposes an idea, it shows the text and waits for confirmation. These actions also work in Polish.
- **Work** groups runs by attention, activity, morning digests and recent wins. Browse plan drafts, capture ideas or open a mission to see evidence. Long-press a stopped run to archive it with `decide` or `admin` access. Restore it on the Mac with `nestra archive --state-dir <dir> --undo`.
- **Macs** manages paired hosts. Scan a QR, review a `nestra://pair` link or enter a code. Tokens stay in Keychain. Optional `code_read` access lets the host inspect project code for chat. It does not grant editing or approval access.
- **Resolve** lets you drag the seam or tap either reviewer to compare evidence. Only the separate approval button requests biometric confirmation. Text questions support suggested and custom answers.
- **Mission** shows live worker activity, milestones, the Living Eyes gallery and a diff of the changes. Strict verifies each start, resume and stop.
- **Saved Ideas** includes owner notes, agent observations and recurring friction patterns.
- **Notifications** use APNs when configured on the Mac and local alerts during foreground polling. Alerts omit project details.

## Install on Your Physical iPhone (2 Minutes)
1. Copy the local signing template (gitignored):
   ```bash
   cp apps/NestraMobile/Config/Local.xcconfig.example apps/NestraMobile/Config/Local.xcconfig
   ```
   Set `DEVELOPMENT_TEAM` to your Apple Personal Team or Apple Developer Program Team ID (if using a free Personal Team, optionally add a personal suffix to `PRODUCT_BUNDLE_IDENTIFIER`).
2. Open `apps/NestraMobile/NestraMobile.xcodeproj` in Xcode, connect your iPhone via USB/Wi-Fi, select it as the destination, and press **Run (`Cmd+R`)**.
3. On your Mac host running `nestra ui --port 8787 --public-origin https://<host>.<tailnet>.ts.net` behind `tailscale serve`, generate a pairing QR:
   ```bash
   nestra pair --scopes read,code_read,chat,decide --label "iPhone" --origin https://<host>.<tailnet>.ts.net
   ```
4. Scan the QR code in **Nestra**, verify origin / `node_id` / scopes, and confirm.

## Agent journeys on the simulator

Run all eight XCUITest journeys on a disposable simulator from the repository root.

```bash
bash apps/NestraMobile/scripts/verify_journey_ux.sh --output-dir apps/NestraMobile/.build/journeys --appearances light,dark
```

The test server uses a synthetic project and scripted model replies. Pairing,
project reads, durable turn submission, event streams and plan drafts use the
real host endpoints. Each appearance captures pairing, idea exploration through
plan review, Seam comparison through mission evidence and Mac management,
negotiation recovery, a single candidate saved from intervention history,
General chat recovery and project setup. Journey 6 interrupts both the
event stream and the first status read. It checks that “Tak” creates one draft
from the original conversation on a single-project Mac. “Show ideas” then
retrieves a saved idea in the same chat. Neither step uses an action button.
Journey 7 (`--journeys project_setup`) creates a folder, connects an existing one,
cancels and reopens a Polish chat request, then drafts a plan in the new chat.
Journey 8 (`--journeys shared_folders`) manages workspaces from the Mac settings and chat.
Journey 9 (`--journeys folder_browser`) covers browsing, confirmation and project selection without entering a path.
Only the debug simulator uses simulated biometrics for loopback QA.
The workspace and optimization journeys exercise explicit approvals against synthetic fixtures. Inspect the storyboard PNGs,
individual frames and `manifest.json` in the output directory.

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
| `living_eyes_02_command_dark.png` | Nestra with a pending decision |
| `living_eyes_03_command_light.png` | Same content on Warm Archival Paper |
| `living_eyes_04_projects_dark.png` | Both projects and their missions |
| `living_eyes_05_ideas_dark.png` | Quick capture, filters and idea provenance |
| `living_eyes_06_detail_dark.png` | Live milestone rail and activity |
| `living_eyes_07_app_icon.png` | Original RGB asset, copied without resampling |
| `living_eyes_08_chat_dark.png` | Inline plan card on Deep Archival Slate |
| `living_eyes_09_chat_light.png` | Inline plan card on Warm Archival Paper |

For interactive inspection on a simulator, add the following arguments to the
Xcode scheme under **Run → Arguments Passed On Launch**.

```text
--demo-preview --demo-screen detail --demo-appearance dark
```

Choose `onboarding`, `command` (default), `chat`, `projects`, `ideas`, `work` or `detail` and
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

### Intervention history and automation ideas

Open **Work → Saved Ideas**, select a project and expand **Friction Insights**.
**Recent interventions** shows up to 20 stops with the time, run, milestone and
worker session when available. The list records when the runner accepted the
answer. A confirmation means the owner selected **Completed**. A retry means a
new worker attempt started. Neither guarantees that the task passed verification.

For a recurring blocker, **Save as candidate** adds just that suggestion to
**Candidates**. The Mac requires two matching occurrences and ignores duplicates,
including previously archived suggestions. Owner decisions never offer this
button. The reader needs `read` and saving also needs `chat`. Older hosts
continue to show the pattern summary without the new controls. Changing a
project registration keeps its previous history separate.

The synthetic `--journeys 5` test covers both appearances with a shared project.
It checks that one candidate survives two submissions and that no draft is
linked, no owner decision is sent and no mission starts.

### Resumable negotiation (v0.21.1)

When a partner stops responding, the chat reports the affected stage, partner,
attempt, elapsed time and time limit. Ask “Czemu Astra unavailable?” or
“Why did Astra time out?” in that thread for a local explanation. The answer
uses the recorded negotiation, without a model call or a code search. Older
turns may lack a recorded cause.

Choose **Resume negotiation** or type **Wznów negocjacje** in the same thread
to reuse successful responses. **Plan without comparing** is an explicit separate
choice. Only two approvals for the same complete plan hash yield a negotiated
draft. Resuming never approves a draft or starts a mission.

- Each negotiation or explicit resume has 300 seconds including synthesis and
  retries. R0, R1, planning and R2 have ceilings of 100, 120, 100 and 90
  seconds respectively. The host shortens calls as the remaining budget falls.
  The launcher reserves up to three seconds for shutdown.
- Timeouts and empty or malformed replies get one automatic retry per affected
  call if time permits, at most two retries overall. Quota, missing programs,
  disabled models and vetoes require a user decision.
- The Mac atomically stores one private checkpoint per thread under the host
  auth directory. It contains redacted intermediate responses and possibly an
  unpublished draft. The phone receives only the summary and recovery actions.
  The original request, host, project identity and code access must still
  match. A compatible Mac can check changes since the saved Git revision.
  Older hosts may require a fresh comparison if the revision changed.
  Progress expires after 24 hours and is replaced by a fresh
  negotiation or cleared on final approval, veto or switching to SOLO.
  After a host restart, type **Resume negotiation** if no button was delivered.

## Internal TestFlight Promotion (Single Command)

Promote any tagged release from a clean detached worktree using local Xcode Apple Developer signing (no `.p8` API key required; defaults to local verification without uploading):

```bash
# 1. Verify locally without uploading (Swift tests + archive + signature/version/Bundle ID check + local export)
./scripts/promote-testflight.sh v0.11.0 2

# 2. Upload to Apple Internal TestFlight ONLY on explicit owner command
./scripts/promote-testflight.sh v0.11.0 2 --upload
```

See [docs/TESTFLIGHT_RELEASE.md](../../docs/TESTFLIGHT_RELEASE.md) for the complete setup checklist, `Local.xcconfig` configuration, and strict internal-only TestFlight guardrails.
