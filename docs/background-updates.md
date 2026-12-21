# Background updates in Nestra 0.48

Install the native Mac client once. Its host runs independently, including while the window is closed. Each Mac has its own opt-in and update state. A sleeping Mac can catch up after waking without the other computer being online.

| Component | Delivery | When a change takes effect |
| --- | --- | --- |
| [Direct Mac app](../apps/NestraDesktop/README.md) | Developer ID distribution with Sparkle | On quit, explicit restart or opt-in hidden restart |
| Mac host and managed CLI | Signed stable GitHub Release assets | Compatible workers switch at admission. Shared host changes wait for idle |
| [TestFlight and App Store clients](../apps/NestraMobile/README.md) | Apple automatic updates | Apple controls installation time |

A new host can change planning, prompts and agent behavior within the existing API. The clients refresh supported features and permissions. A new native screen or native behavior requires a client build. No client needs an executable download from a paired Mac.

## Existing installations

Install the 0.48 or newer launcher once to enable live handover. The older 0.47 launcher can deliver an updated host but retains its original schedule and idle handover protocol. From a trusted release checkout, use the same installer target as before, such as `bash install.sh --target all --no-agents-md`. Keep your existing LaunchAgent, port, origins, project folders, pairing and tunnel. If the service uses the managed `~/.local/bin/nestra ui` wrapper, restart that service once **between tasks**. An existing service pointing directly at an old Python file must first be changed to launch the managed wrapper. Launching the raw Python UI directly is a development path without a supervisor.

Run these commands locally on each Mac you want to update.

```sh
nestra update adopt
nestra update status
```

`adopt` and `enable` both grant permission to download and switch to stable host releases. The running 0.48 supervisor observes the change within ten seconds. `nestra update check` performs a foreground check while enabled. `nestra update disable` cancels future checks and staged activation. It leaves the running version and saved work in place. A check already downloading may finish. No remote request can grant this permission.

For a new managed CLI installation on macOS, `nestra update login-on` installs a per-user loopback host at login on port 8787. It takes effect at the next login and refuses to replace an existing Nestra service. `nestra update login-off` removes this login item for future logins. Existing sessions continue. Python 3 and Git must be installed. The direct application takes a private copy of bundled host resources before starting the service so a new application bundle can replace the old one independently.

## What changes during a conversation

The direct Mac app uses [Sparkle’s hourly schedule](https://sparkle-project.org/documentation/customization/). An optional unattended restart requires 90 seconds hidden or minimized with the app inactive, all drafts saved and no pending writes, sheets or terminal. The cooldown is three hours. A visible window stays open. [Restoration and fallback](../apps/NestraDesktop/README.md#what-survives-a-background-restart) describe the checks before quit and the separate helper.

**Worker updates.** A stable release can change the Astra and Neon bridges and the instructions or native card order in `nestra_worker.py`. The managed host checks the signed slot, tests it in a separate Python process with a disposable home and no project, validates its response and checks the slot again. The probe exits. Real calls use the selected release’s subprocesses. No second listener or second copy of the chat database is needed. A new task can start before earlier tasks finish.

**Continuity.** The host keeps the original release number on a turn, negotiation checkpoint, workspace job, draft and approval. It resolves that number against local trusted code before dispatching a continuation. A missing pinned release stops that continuation. No new approval, retry or model call is inferred from an update. The managed host reports its own version and the current `host_update.worker_version` through the node API. The CLI follows a ready worker release immediately. An older, already installed gateway stays in memory until a full change or normal restart.

**Cards.** An optional run detail field such as `"presentation": {"schema": 1, "sections": ["progress", "sessions", "duration", "milestones"]}` orders built-in facts. Native clients pin the layout on first display and update values in place. Unknown schemas, duplicates or empty selections use the legacy view. The host cannot include actions or commands in this hint.

**Resources.** A Mac stages only the newest available version. Below 64 MiB free, the host defers a new archive and retries on a later check. Release directories may still support a paused review or an approved job. Keep them available. Only the active policy and the policies needed by ongoing work stay in memory.

## Shared host updates

1. The supervisor checks when started, every 14–16 minutes and after a long sleep. A network error keeps the current host running and schedules another check in 10–15 minutes.
2. It verifies the manifest against the embedded RSA public key, then checks the archive digest before extracting an allowlisted set of Python and benchmark files. It checks the signed inventory again before activation. A changed or older release cannot silently replace a newer install.
3. For a shared host replacement, an active message, ARCHITECT job, detached task, handoff or accepted write defers handover. During the brief restart, a new mutation can receive HTTP 503 with Retry-After. Clients recover reads and keep unresolved submission IDs for reconciliation. They never replay a write automatically.
4. A private supervisor channel and a loopback node probe check the new process, version, host identity and workspace capability before enabling writes. If startup fails or the process exits during the first minute, the supervisor quarantines that version and restarts the previous host. A newer stable release can recover. An ordinary user-requested stop ends the service.
5. The previous runtime stays available under `~/.nestra/updates`. Auth, runs, drafts and project repositories stay outside the release directories. Rollback changes the runtime only. Release authors must maintain backward-readable persisted state. The bootstrap launcher, trust root and installed provider skill documents are updated by the installer, independently of host slots.

## Publishing a stable host

The repository contains only the verification key. Retain the matching private signing key in a protected signing environment, with a separate secure backup. Never commit it or include it in a release. A key change requires distributing a trusted bootstrap with the new public key.

For manual signing, fetch origin/main and tags, then run the following command on the release machine with a private PEM file readable only by the owner. Omit `--publish` to validate and build locally. The release must already exist for upload.

```sh
python3 -I scripts/host_release.py --tag v0.48.0 --key "$HOST_KEY_PATH" --out "$STAGING" --publish
```

The optional GitHub release step uses the matching protected `NESTRA_HOST_SIGNING_KEY` secret (PEM). Without it the regular release is unchanged and the maintainer signs locally. Use only one signing route. The packager verifies the commit of the remote lightweight or annotated tag and its ancestry on main, builds from the tagged tree, signs the version, archive digest and inventory digest, extracts a verification copy and uploads `nestra-host.zip` and `nestra-host.json` without replacing existing assets. Release a new patch for a correction. While assets are unavailable, installed Macs keep working and retry later.

For app signing and the independent Sparkle feed see the [desktop release instructions](../apps/NestraDesktop/README.md). Never ship a local test build to users.
