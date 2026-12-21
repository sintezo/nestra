# Nestra for Mac

Native macOS 14+ conversations, built with SwiftUI and the shared local NestraCore package. The app talks directly to Nestra hosts. All builds run independently of T3 Code.

## Workspace in 0.51.0 (60)

Open **This Mac** and a project-free conversation. Choose [Mac Session](../../docs/conversation.md#mac-session-in-051) beside the message field. Select a folder, a running Mac app or both. Check the selection before enabling it. The Mac asks for owner authentication once for the session and shows separate decisions for individual actions. **Stop** interrupts work. **Off** ends the session. The standalone one-request folder option is still available.

Start in **General** to ask a question or write code without setting up a project. **Auto** uses lightweight chat for everyday questions and switches to **Agent** for more involved work. You can also pick **Agent** directly.

To work with files, select **This Mac** and choose **Folder…** beside the message field. Keep **Read only** for questions or choose **Edit** to create and update text files. Check the folder and confirm when sending. Access ends with this request. The reply lists any files saved. See [folder limits and recovery](../../docs/conversation.md#work-with-files-on-this-mac) before sharing private documents.

Open a linked task to see the latest layout supplied by your Mac. Session, time and progress values keep updating without moving the controls. Closing and reopening the task picks up the next layout.

Project setup, Mac management, plans, task details and the tool library open over the conversation. Press Escape to close an idle dialog. File selection and authentication use macOS panels.

The window header shows the current project and conversation next to the Mac window controls. Use Control-Command-S to toggle projects and Option-Command-I to toggle **Tasks & tools**. Command-K searches conversations and tasks on this Mac. Use the arrow keys to select, Return to open and Escape to return to the draft. Command-F filters conversations in the sidebar. New project chats offer shortcuts to draft, compare or review. Selecting a shortcut sets the mode and leaves the message unsent. Click it again to return to Auto. In a reply, **Copy** on a code block copies just its contents. The copy button below the reply keeps the original Markdown.

The Mac icon, selected conversation and composer use violet accents in both appearances. The app follows the Mac's light or dark appearance.

## Planning progress

When you choose **Compare approaches**, chat shows the current step as the host plans against a saved revision, checks changes, updates affected steps or reviews the updated plan. The reply explains what changed and what work the host kept. If **Project changed · Progress saved** appears, use **Resume negotiation** on the latest reply when available. Resuming leaves approval and Start as separate decisions.

## TestFlight on macOS

In TestFlight, install **Nestra Studio** for **macOS**. Open **Nestra** and use **This Mac**. The app connects directly to the running host on port 8787. If the host is stopped, start the installed service or run `nestra ui` in Terminal. To change the port, open **Manage hosts…** and expand **Local connection settings**. Pairing is only needed for a different Mac.

This sandboxed client supports conversations, projects, approvals, task results, host-provided changes and selected text attachments. The host runs separately. The bundled Python host launcher, direct filesystem editor, local Git browser and terminal described below are available in the direct and local builds. The sandboxed build keeps separate preferences and local drafts.

## Direct Mac updates

Install the Developer ID release in a writable Applications folder. On first launch choose Mac downloads and host updates independently, or close the panel to leave the settings unchanged. Return through **Nestra → Software Updates…** or the Mac menu in the sidebar.

- **Update Nestra for Mac** enables Sparkle checks about once an hour and automatic downloads from GitHub Releases. The app requires signed feeds and verifies updates before extraction. It stays open while you work. An update marked **Update ready** installs on quit. Turning off future checks leaves an already staged installation in place. If installation needs elevated permissions, install a fresh signed release manually.
- **Restart when hidden or minimized** is a separate choice, off by default. Enable Mac downloads first. After Sparkle stages a signed update, hide Nestra or minimize its window and switch to another app. Every window must stay out of view for at least 90 seconds. Reading an idle window, covering it or switching Spaces never qualifies on its own. Showing the window or waking the Mac resets the wait. Automatic restarts are at least three hours apart. Turning off downloads also turns off automatic restarts.
- **Restart and install** only appears for a staged update. Close project tools first. The client checks pending conversations, active plans, local host operations and draft storage before proceeding. Detached tasks continue on the host while the client relaunches. A disconnected conversation with a pending receipt can delay an immediate restart until you reopen it. The next launch restores the saved selection and drafts under the same identity and permissions.
- **Update the local host** controls the host for your current Mac account, even while viewing a paired Mac. Enabling or disabling it does not restart the host. Each enabled switch has its own **Check now** button. A failed network check keeps your choices intact. **Start local host** is a separate action when This Mac is offline. Existing unmanaged services need the [host migration](../../docs/background-updates.md) before they can switch versions automatically.

### What survives a background restart

Nestra checks again at quit. Open dialogs, project tools, active shells, pending decisions or submissions on any connected account, and drafts that cannot be read back defer the restart. An old unresolved receipt can keep automatic restarts on hold. Ordinary quit still uses Sparkle’s staged installation. The independent host keeps running. The app never replays a submission.

The replacement opens hidden, including when you minimized the old window. Click Nestra in the Dock to return. The app restores the window frame where the display is available, project sidebar and task inspector visibility, selected conversation, draft and attachments. It tries to restore the composer selection and transcript offset for the same conversation and permissions. A changed draft invalidates its selection. Layout changes, new messages and a missing editor can change the exact position. Full-screen windows defer automatic restarts.

Sparkle’s immediate-install callback can bring the app forward. Only the explicit button uses it. For unattended updates, Sparkle installs on quit. A signed helper waits up to 90 seconds for the expected build at the same path and checks the bundle ID and the previous app’s designated code requirement. It requests a hidden, nonactivating launch through macOS and skips launch if another instance is already running. A failed verification or timeout leaves the app closed until you reopen it. The helper has no installer privileges. macOS controls any system security prompts.

### Direct build and release checks

From the checkout root, run

```sh
apps/NestraDesktop/Scripts/build-app.sh --direct-test
apps/NestraDesktop/Scripts/build-app.sh --test-direct
codesign --verify --deep --strict apps/NestraDesktop/dist/direct-test/Nestra.app
```

These modes fetch the pinned [Sparkle 2.11.0 distribution](https://github.com/sparkle-project/Sparkle/releases/tag/2.11.0) on first use and check its SHA-256 on every build. The ad hoc test app uses a separate bundle identifier, a disposable public-key placeholder and an unreachable app feed. Its local host controls still affect the current account. Use a disposable account for manual checks. Set `NESTRA_UPDATES_CAPTURE_DIR` to an absolute directory for light and dark native test captures. The dark fixture simulates an already staged release with background restart enabled. The continuity captures use two offscreen AppKit windows and a disposable offline store. Tests simulate the timer and termination callback, and verify launch options without replacing or launching an installed copy. The default package and the Apple project have no Sparkle dependency.

For a real universal release, provide an existing Developer ID Application identity in `DEVELOPER_ID`, a configured notarytool profile name in `NOTARY_PROFILE`, the persistent Sparkle Ed25519 public key in `SPARKLE_PUBLIC_KEY` and an absolute path to the matching private key export outside the checkout in `SPARKLE_KEY_FILE`. Keep the signing identity and key stable across releases. Run `apps/NestraDesktop/Scripts/build-app.sh --direct-release` on a release Mac. This mode signs the nested helpers and app with hardened runtime, submits to Apple for notarization, staples and verifies the result, then signs and validates the archive and feed. It fails without signing inputs and never publishes to GitHub.

Attach both `dist/direct-release/assets/Nestra-Mac-0.48.0.zip` and `dist/direct-release/assets/appcast.xml` from the desktop directory to the matching stable `v0.48.0` release in `sintezo/nestra`. Publish them together. The client follows the latest stable release’s appcast, and each enclosure names its specific version tag. For subsequent releases bump the version and build number in the build script. Test an actual signed upgrade on a separate Mac before rollout. Keep another app frontmost and verify that it retains focus through the swap. Repeat with a visible window, a last-second unhide and a pending message to confirm each defers the update.

## Local build and launch

From the checkout root with a Swift 6 toolchain and the macOS SDK, run

```sh
apps/NestraDesktop/Scripts/build-app.sh
open apps/NestraDesktop/dist/Nestra.app
```

The build produces a local, ad hoc signed app for the build machine's architecture. It includes the violet Mac icon and a copy of this checkout's Python host scripts. Rebuild after updating the host. This build is for local use and has no distribution signature or notarization.

The app initially tries the existing local owner session at `127.0.0.1:8787`. In **Manage hosts…**, expand **Local connection settings** to change the port or start the bundled loopback host. Choose **Pair a Mac** to enter a single-use HTTPS pairing link for another computer. Confirm the origin and scopes before pairing. Credentials for paired hosts go to the macOS Keychain. Forget removes the local credential. Revoke the device on the host if needed.

Starting the bundled host requires Python 3 and Git. Set up and authenticate the model CLIs on the executing Mac for model-backed work. The host uses normal Nestra folders under `~/.nestra` and remains available after the app closes. The bootstrap binds loopback only. To serve other devices use an independently configured private HTTPS gateway as described in the [repository guide](../../README.md). For shell development with an existing host use `swift run --package-path apps/NestraDesktop NestraDesktop`.

## Work in a conversation

- Use the plus beside **Projects** or Shift-Command-N to create or register a project within the host's named workspaces. Check the target folder and Git changes before accepting. A successful registration opens a conversation. Hover over a project to reveal its pencil, or use Command-N to open another chat in the current project. A violet mark follows the selected conversation.
- **Auto** leaves standard routing to the host. A suggested or explicit **Architect** request opens the goal, path scope and budget editor. Enter paths relative to the project, one per line. Planning, review with experiments, approval and Start are separate actions. Inspect the host, details and revision before authorizing. The host must advertise `conversation_workspace` for these operations and project-specific linking. A 0.37 host still supports ordinary conversations and run inspection.
- Choose **Manage hosts… → Authorization on this device**. **Standard** verifies implementation approvals and skips prompts for planning, linking, stopping and starting already approved, bounded tasks. **Relaxed** is for trusted devices. It keeps the explicit approval dialog and skips the system prompt for bounded internal approvals on this Mac. Approvals on paired Macs still require biometrics. **Strict** also verifies Architect planning, linking and task controls. Chat and negotiation remain available in all profiles.
- New access, pairing, forgetting a host, shell access, experiment review, blocking answers, sensitive Git changes and lowering protection always require fresh verification. Local checks use macOS owner authentication, including passwords on Macs without Touch ID. Protected actions on a paired host require biometrics. Full workspace access needs read, chat, code_read and decide scopes. Mac-only proposals require the executing Mac for review and approval.
- The paperclip in the composer attaches explicitly selected UTF-8 text. Inspect or remove attachments before sending. The combined message, names and contents must fit the host's 4,000-character limit. Binary uploads are unavailable.
- Use **Tasks & tools** to inspect linked results, answer questions, link existing project work, and review Git changes or evidence. **All tasks** shows the selected host's runs. Combine search with **Needs attention**, **Active** or **Completed** to narrow the list. Start, stop and resume go to that host. Closing the client does not cancel a turn or run.
- The host keeps the transcript. Unsent text and attachments stay in private files under Application Support on this Mac. They are scoped to your account, host, permissions, project registration and conversation. The app does not separately encrypt these files. Forgetting the host removes its local drafts and offline history. Relaunch restores the selected conversation and tracks acknowledged turns by ID. An identical retry of an unacknowledged request reuses the saved request ID. The client never automatically resubmits a message on reconnect.

## Local workspace (direct and local builds)

The local tools use the registered project ID and UID in `~/.nestra/auth/projects.json` or the process's `NESTRA_AUTH_DIR`. For a custom host auth directory start the executable with the same environment. Remote projects expose host-provided evidence and diffs only.

Files supports UTF-8 editing up to 1 MB, stale-write detection, Markdown inline formatting, images, PDFs and text preview up to 8 MB. Save with Command-S. Git offers status, working and staged diffs, and recent history. Use the terminal for other Git operations. The terminal starts only on request. It uses macOS `script` to provide a PTY to interactive zsh with line-oriented input and bounded output. It does not emulate full-screen terminal programs. Commands run under the current Mac account with access outside the project. Only open trusted repositories and avoid entering passwords in the visible input field.

## Picking up finished work

The conversation highlights new replies and completed tasks since your last visit. Expand a completed task to inspect its available preview, changed files and limitations. Remote file lists and diffs require code-read permission. Offline, you can still edit a saved draft. Reconnect for fresh results. Inspecting the result never deploys it.

## Verification

```sh
swift test --package-path apps/NestraDesktop
codesign --verify --strict apps/NestraDesktop/dist/Nestra.app
```

Tests use temporary home directories, isolated preferences and ephemeral loopback ports. They exercise project setup, Git, thread continuity through client and host restart, duplicate submission, attachment bounds, stale edits, and a real PTY. The ARCHITECT lifecycle test needs the workspace host module. It uses simulated provider responses and a disposable project, checks decline, stale approvals and linking, and stops before execution. With a 0.37 checkout that test is skipped. To test newer host sources separately, set `NESTRA_DESKTOP_TEST_SCRIPTS` to the absolute path of a trusted checkout's `skill/scripts` directory.

These checks do not drive the GUI, invoke real providers, authenticate with Touch ID, or test a live second Mac or iPhone.
