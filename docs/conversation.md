# One conversation for a project

Use [Nestra Desktop](../apps/NestraDesktop/README.md) or [Nestra Mobile](../apps/NestraMobile/README.md). The host on the executing Mac owns the project registration, conversation, approvals and worktree. Connect both clients to that same host to follow one thread. Pairing another Mac as a client lets it read that history. A different execution host has its own projects and threads.

## From a message to a result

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
