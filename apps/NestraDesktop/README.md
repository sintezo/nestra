# Nestra for Mac

Native macOS 14+ project conversations, built with SwiftUI and the shared local NestraCore package. The app talks directly to Nestra hosts. Both builds run independently of T3 Code.

## Workspace in 0.46.0 (54)

Project setup, Mac management, plans, task details and the tool library open over the conversation. Press Escape to close an idle dialog. File selection and authentication use macOS panels.

The window header shows the current project and conversation next to the Mac window controls. Use Control-Command-S to toggle projects and Option-Command-I to toggle **Tasks & tools**. Command-K searches conversations and tasks on this Mac. Use the arrow keys to select, Return to open and Escape to return to the draft. Command-F filters conversations in the sidebar. New project chats offer shortcuts to draft, compare or review. Selecting a shortcut sets the mode and leaves the message unsent. Click it again to return to Auto. In a reply, **Copy** on a code block copies just its contents. The copy button below the reply keeps the original Markdown.

The Mac icon, selected conversation and composer use violet accents in both appearances. The app follows the Mac's light or dark appearance.

## Planning progress

When you choose **Compare approaches**, chat shows the current step as the host plans against a saved revision, checks changes, updates affected steps or reviews the updated plan. The reply explains what changed and what work the host kept. If **Project changed · Progress saved** appears, use **Resume negotiation** on the latest reply when available. Resuming leaves approval and Start as separate decisions.

## TestFlight on macOS

In TestFlight, install **Nestra Studio** for **macOS**. Open **Nestra** and use **This Mac**. The app connects directly to the running host on port 8787. If the host is stopped, start the installed service or run `nestra ui` in Terminal. To change the port, open **Manage hosts…** and expand **Local connection settings**. Pairing is only needed for a different Mac.

This sandboxed client supports conversations, projects, approvals, task results, host-provided changes and selected text attachments. The host runs separately. The bundled Python host launcher, direct filesystem editor, local Git browser and terminal described below are exclusive to the local build. The two builds have separate preferences and local drafts.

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
- Local decisions use macOS owner authentication, including password authentication on Macs without Touch ID. Paired decisions require the shared biometric gate. Full workspace access needs read, chat, code_read and decide scopes. Mac-only proposals require the executing Mac for review and approval.
- The paperclip in the composer attaches explicitly selected UTF-8 text. Inspect or remove attachments before sending. The combined message, names and contents must fit the host's 4,000-character limit. Binary uploads are unavailable.
- Use **Tasks & tools** to inspect linked results, answer questions, link existing project work, and review Git changes or evidence. **All tasks** shows the selected host's runs. Combine search with **Needs attention**, **Active** or **Completed** to narrow the list. Start, stop and resume go to that host. Closing the client does not cancel a turn or run.
- The host keeps the transcript. Unsent text and attachments stay in private files under Application Support on this Mac. They are scoped to your account, host, permissions, project registration and conversation. The app does not separately encrypt these files. Forgetting the host removes its local drafts and offline history. Relaunch restores the selected conversation and tracks acknowledged turns by ID. An identical retry of an unacknowledged request reuses the saved request ID. The client never automatically resubmits a message on reconnect.

## Local workspace (local build only)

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
