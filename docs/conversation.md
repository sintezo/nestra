# One conversation on your Mac

Use [Nestra for Mac](../apps/NestraDesktop/README.md) or [Nestra for iPhone and iPad](../apps/NestraMobile/README.md). The host on the executing Mac owns the project registration, conversation, approvals and worktree. Connect both clients to that same host to follow one thread. Pairing another Mac as a client lets it read that history. A different execution host has its own projects and threads.

## Mac Session in 0.51

Use the native Mac app and host, both at 0.51 or newer. In **This Mac**, start a general conversation and choose **Mac Session** beside the message field. Select a folder, a running application or both. Folder access begins read-only. Choose **Read & edit** only for folders where Agent can make changes without another prompt. Check the selection and start the session.

The selection is local to this chat. The app remembers your authorization in memory for up to ten minutes. While the conversation is open and connected, the Mac requests Stop at the ten-minute mark, even for a message just sent. Starting a new session requires a fresh confirmation. If you leave the conversation or disconnect, the host may still finish an accepted task. Each task has a separate upper limit of 12 model calls and ten minutes on the host. Nothing runs just because you select a target. You can still use the one-message folder option below.

### Try a small task

1. Choose a folder with a small Python module and a standard-library test. Ask “Find the total function and explain why the test fails.” Agent can list files, search for literal text, read line ranges and report available space on that volume.
2. With editing enabled, ask “Fix total without changing the tests.” Check the saved file names in the reply. The host writes at the end of the turn, so use a separate message to test the saved changes.
3. Ask “Run python3 -m unittest here.” Inspect the command, folder and filtered file count. **Allow once** runs that check. **Deny** ends the request. The decision expires after at most two minutes.
4. To work with an app, choose a running application with a standard Mac window. Ask “What buttons can you see?” and then “Press the Next button once.” Confirm the window and target before allowing the action. If the app or control changes during review, the host stops.

### What gets shared

The model provider receives the conversation, file names, requested file contents, matching lines, command output and supported labels from the selected app's main window. Select only material suitable for sharing. Filtering and redaction cannot recognize all private content. Paired readers with code access can see the conversation. A paired device cannot start a Mac Session, approve a computer action or undo a save.

The host uses macOS Accessibility for app controls. Its permission is separate from the Mac app's folder selection. If unavailable, remove the app selection to keep using files. Nestra never grants itself permission. Supported actions include pressing labeled buttons, replacing the entire contents of eligible fields with one printable line, and scrolling where the app exposes a supported action. Some custom interfaces expose no usable controls. The view is bounded to 96 elements. Password fields and sensitive applications are excluded. There is no screen capture, synthetic keyboard or coordinate fallback.

### Checks and limits

Finder can reveal a selected file or folder after confirmation. The supported checks use Apple Python from Command Line Tools or Xcode with the macOS sandbox. They are limited to `python3 -m unittest`, `python3 -m unittest discover` (optionally `-s tests`), `python3 -m py_compile FILE.py` and `python3 -m compileall .`. The host revalidates the inputs after approval. Checks run in a filtered copy with up to 256 Python files totaling 2 MiB, a 15-second deadline and 16 KiB of output. They cannot use the network, spawn child processes or access the original folder. Projects needing packages, other files or a full build should use a project plan. Check the number of tests that ran.

File edits cover up to eight UTF-8 files of at most 512 KiB each. Searches are bounded and can miss results. Agent must read a file before replacing it or read the exact unique text before patching it. Only existing folders can receive files. Hidden, linked and sensitive files are excluded.

### Stop and recovery

**Stop** cancels remaining work. An action already sent to an application may still take effect. Check the app before retrying. Approval requests are held only in the active host process. Closing a window is not a cancellation. A lost response can be reconciled using the same request identifier.

**Undo changes** covers the saved file edits for that turn. It restores overwritten text and removes unchanged new files. It cannot reverse app or Finder actions. The host checks all file identities before starting and refuses to overwrite a later edit. The latest eight restore records on a host last up to ten minutes in memory and disappear at restart. A batch can stop partway through if a file changes during the operation. Previous contents are also kept in private turn backups as described below.

### Native Mac verification for contributors

Run `python3 -B tests/mac_session_smoke.py` from a checkout on an interactive Mac with Swift. This optional probe builds a temporary counter app, verifies its process and bundle, then targets only its own **Increment** button. It verifies the changed button label after dispatch. If the calling process lacks Accessibility permission, the probe checks the denial and reports the button test as skipped. It never requests or changes permission. The calling process and an installed host can have different permissions.

## Chat and Agent in 0.50

Start a general conversation without adding a repository. **Auto** uses Astra at low reasoning effort for ordinary questions. Asking for code, a review of a design or substantial writing usually switches to **Agent** at high effort. Short follow-ups can keep the last mode. The choice uses language cues in English and Polish. Select **Agent** yourself for a difficult question that looks simple. An existing custom chat provider can override the default. Review, comparison, optimization and project planning remain available.

### Work with files on this Mac

1. On the Mac running a 0.50 or newer host, select **This Mac** and open a conversation without a project.
2. Choose a folder by the message field. The initial setting allows reading. Enable editing only if the message calls for file changes.
3. For example, ask “Read notes.txt and put the open questions into questions.md.” Check the folder and permission when sending. The host can list subfolders and read UTF-8 files. With edit access it can also create files or replace files it has just read.
4. Check the list of saved files in the reply. If a batch stops partway through, check the reported files before trying again. Each save is atomic. The whole batch is not. Previous contents are kept with the private turn record on the host as `original-<index>.json`. A changed file or folder requires a new request.

The folder selection covers one request, for at most ten minutes and five model calls. The host sends names and requested content to the provider. The resulting chat is visible to paired readers with code access. Select only folders you are comfortable sharing with this audience. A paired device cannot grant itself access to another folder.

This workflow supports up to eight file changes per request, in existing directories, with a 64 KiB limit per file. It skips hidden files, known sensitive paths, symbolic links, hard-linked files and binary content. It does not expose a shell, delete files or run a build. For a build, tests or a reviewed change in an isolated worktree, use the project flow below.

## Confirmation profiles

In the host settings on Mac or iPhone, choose how often that device verifies your identity. A change affects only that installation. It never grants access on the host.

- **Standard** verifies plan approval. Routine planning, linking, archiving, stopping and starting an already approved task with a confirmed budget do not repeat the identity check.
- **Relaxed** keeps a separate confirmation for eligible bounded internal plans on a trusted device, without another identity prompt. Approving a plan from one Mac on another Mac still requires biometrics.
- **Strict** also verifies routine controls.

New access, sensitive actions, experiment review and lowering protection still require fresh verification. Missing or ambiguous evidence can also trigger a prompt. Apple may request Touch ID, Face ID or local Mac authentication depending on the device and action.

## From a project message to a result

1. Select the host and a registered Git project. Create one if necessary. Only a paired device with read, chat, code_read and decide access can use the full project workspace.
2. Start a conversation. Try “Build a desktop app for planning a garden”. Auto suggests ARCHITECT for broad build requests. Choose a method explicitly when the suggestion misses your intent. Auto routes each new request. An active approved execution retains its original limits and permissions.
3. Edit the goal, permitted paths and limits. Planning can make five model calls. Inspect the proposed dependencies, decisions, checks and experiments. The [readiness report](readiness.md) groups shared obstacles. Asking both agents to predict missing prerequisites adds two calls. Login and device availability require fresh host evidence.
4. Review the exact commands. Authorizing experiments and review can make another four model calls. Some commands require review on the executing Mac. Approval binds the reviewed revision. Start is a separate action. A changed project or revision requires another inspection.
5. Open **Tasks** on iPhone or **Tasks & tools** on Mac to follow results or attach older tasks from the same project. Closing the client leaves work on the host. A retry of the same request ID returns existing work. If the host stopped during planning, check for interrupted work before requesting another paid plan. Since 0.43, unsent drafts are saved on this device for the original host, account, permission revision and conversation. They do not travel to another device.
6. In 0.44, open a completed task from the conversation. Its screenshots and Git changes belong to that task’s worktree, which can differ from the main project folder. A task may have only a report. Looking at results never approves a merge or deployment.

The Mac also offers a [Git tool library](tool-library.md). Choosing project-only work or deferring keeps ordinary chat available. Storage setup, publication, activation, [comparisons and rollback](improvements.md) are local Mac decisions. Use the CLI for individual revision operations.

## Bring in an earlier conversation

An optional local import accepts an explicitly exported UTF-8 JSON file up to 512 KiB. Example for a registered project named bridge

```json
{"title":"Bridge design","messages":[{"role":"user","content":"Compare two layouts"},{"role":"assistant","text":"Here are the alternatives."}]}
```

```sh
nestra import-chat --project bridge --file exported.json
```

The importer keeps user and assistant text, marks the history as requiring code access, and ignores tool calls and permissions. Review sensitive material before import. Importing the same text twice reuses the thread. This is a one-time copy with no live connection to T3.

## Planning while the project changes in 0.46

**Compare approaches** reads the selected Git commit. The two proposals and the joint plan see the same version. Uncommitted edits and the staging area are excluded. You can continue committing on that branch.

- If the branch advances, the host checks the committed changes before offering a plan. Identical trees require no model call. For a readable diff Astra assesses the impact, and can add implementation and verification guidance to named steps only. Both agents review the resulting plan. The owner sees the affected step IDs. The goal, executable checks, permissions and limits stay fixed.
- Each comparison turn has at most nine calls, including any retries and impact assessment. If the first change arrives during final voting, an unrelated change can keep the votes for the identical plan. A changed plan requires two fresh votes. Select **Resume negotiation** to finish those votes without repeating the proposals. If the repository changes again, the host saves progress instead of restarting in a loop.
- The private comparison checkpoint lasts 24 hours. An ambiguous response, divergent history, private file, binary change, or diff above 60 paths or 24,000 bytes pauses review. Resolve the obstacle before resuming. Switching branches, replacing a project registration or losing access prevents reuse across targets. Approval still requires the exact current commit and plan. No planning action starts execution.
- A direct chat draft uses its original planner for one impact assessment when needed. Its retry action can reuse a saved draft for the same project and revision context.
- **ARCHITECT** keeps its five planning calls. The host compares tracked paths, maps changes to tasks and downstream dependencies, and shows which steps need attention. This is a scope check. Dependencies outside the declared paths may require human inspection. A revised blueprint needs fresh explicit review before any experiment or approval. An ambiguous change keeps the original draft available for inspection on the Mac.
