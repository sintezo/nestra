# One conversation on your Mac

Use [Nestra for Mac](../apps/NestraDesktop/README.md) or [Nestra for iPhone and iPad](../apps/NestraMobile/README.md). The host on the executing Mac owns the project registration, conversation, approvals and worktree. Connect both clients to that same host to follow one thread. Pairing another Mac as a client lets it read that history. A different execution host has its own projects and threads.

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
