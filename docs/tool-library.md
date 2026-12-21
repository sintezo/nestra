# A private Git library for reusable tools

Use `nestra library status --project PROJECT_UID` on the Mac that will run the job. From a checkout, replace `nestra library` with `python3 skill/scripts/nestra_library.py`. Python 3.9+ and Git with SHA-1 repository support are required. The commands below work with disposable local paths.

## Decide what belongs in the library

A conversation can suggest a concrete improvement before work starts. A recorder could capture a different app tomorrow. The camera path across a bridge, solver results and client files belong in the bridge project. Check the catalog before making another recorder.

```sh
nestra library classify --project bridge --tool recorder --project-bound --separable --rights-clear
nestra library decide --project bridge project
nestra library decide --project bridge defer
```

The last two commands are alternatives. Both persist the choice and suppress the prompt. They leave ordinary project work available. Switch back with an approved setup, or `decide --project bridge library` when already configured. New projects inherit the configured library. Each activation still requires a separate owner decision.

Classification returns existing revisions plus a reason. Owner actions such as signing in stay with the owner. Private data, unknown reuse rights and project-specific dependencies keep code local. A separable interface can be extracted and reviewed. An independent candidate needs clear rights and two neutral examples. Frequency alone gives no authority.

## Preview and approve setup

Use one host-private state directory per library. Its default is `$NESTRA_LIBRARY_HOME` or `~/.nestra/library`. Pass `--home PATH` before the subcommand to override it. Keep state and the bare repository on local storage outside projects and synchronized folders. Only the exchange directory is shared.

```sh
D="$(mktemp -d)"
mkdir "$D/exchange" "$D/package"
first() { nestra library --home "$D/first-state" "$@"; }
second() { nestra library --home "$D/second-state" "$@"; }
first setup --project bridge --host alpha --peer beta --library personal \
  --repo "$D/alpha.git" --folder "$D/exchange"
```

Read the JSON preview, including the location, hosts, contents, synchronization and intended visibility. After review, repeat the same command with `--approve DIGEST` using its `approval` value. Each digest binds one preview to the reviewed inputs. Only the local owner should authorize operations. Never let a model read a digest and approve its own request.

Repeat on the receiving Mac with `second`, its own repository, `--host beta --peer alpha`, and the same library slug and exchange. Both can run on one Mac for a rehearsal. Host and tool slugs use lowercase letters, digits and hyphens and begin with a letter.

- Omit both transport options for local-only use. To change transport or add a peer, preview setup again with `--existing`, the same host, library and repository, and the complete list of peers. Retain the origin hosts of historical versions.
- Use `--existing` for a dedicated bare library with the default Git configuration. Existing versions are checked before attachment. A different Mac uses a fresh replica. Project repositories and unrelated history are rejected.
- Use `--remote ssh://git@example.org/owner/tools.git` for an existing Git server. Clean HTTPS URLs and dedicated local bare paths also work. To test offline, run `git init --bare "$D/remote.git"` and give both hosts `--remote "$D/remote.git"`. Use SSH with preconfigured noninteractive access for private servers. Global Git configuration and interactive credential prompts are disabled.
- Visibility defaults to `private`. Use `--visibility public` only after deciding to share publicly. This label records owner intent. Verify the actual server or folder access controls separately. Setup never creates a hosted repository or transmits a version.

## Review a minimal package

Stage only three standalone UTF-8 files, each at most 128 KiB. This counter changes two independent inputs. Replace the example with your reviewed implementation. Set the rights, scope and review declarations only after checking them.

```sh
cat > "$D/package/manifest.json" <<'JSON'
{
  "tool": "offset",
  "purpose": "Move an integer counter forward by one",
  "input": "integer",
  "output": "integer",
  "second_use": "Advance a page index",
  "review": "approved",
  "rights": "cleared",
  "scope": "independent",
  "rollback": "Restore the previous tested pin",
  "dependencies": ["python3.9+-stdlib"],
  "platform": "any",
  "permissions": []
}
JSON
cat > "$D/package/tests.json" <<'JSON'
[
  {"context":"counter", "input":1, "expected":2},
  {"context":"page-index", "input":8, "expected":9}
]
JSON
cat > "$D/package/tool.py" <<'PY'
def run(value):
    return value + 1
PY
first propose --project bridge --directory "$D/package"
first publish --project bridge --directory "$D/package" --approve DIGEST
```

Inspect all content, permissions and parents in the proposal. Changing any reviewed bytes invalidates approval. Keep recordings, conversation excerpts, accounts, customer data, secrets and local paths out of every file. Pattern checks catch common mistakes. Only a human can verify the meaning, provenance and reuse rights of the examples and code.

The host tests `run(value)` with JSON input and output in 2–16 separate processes. It requires different named contexts, at least two distinct inputs and exact expected results. Each process receives the source and a single input. Platform choices are `any`, `darwin` and `linux`. The current runner supports Python standard-library tools. Tests have a temporary working directory, isolated Python, an empty environment and time and output limits. On macOS they also require the system sandbox profile with restricted file access and networking. Linux process isolation alone cannot contain hostile code. Execute only code you trust.

A successful publication creates a local Git commit with a neutral identity, the three files and same-tool parents. No project index, worktree history, project ID or local state enters the commit. The result gives the origin host and full commit SHA. Publication leaves the current pin untouched.

## Exchange and resolve differences

```sh
first send --tool offset --sha FULL_SHA
first send --tool offset --sha FULL_SHA --approve SEND_DIGEST
second list
second receive --tool offset --host alpha --sha FULL_SHA
second status --project other
```

Review the destination and entire history being sent. Each immutable reference uses `refs/heads/nestra/LIBRARY/TOOL/HOST/SHA`. A folder carries one complete `LIBRARY.TOOL.HOST.SHA.bundle` per send. An existing reference or bundle is never overwritten. The exchange folder must support hard links for atomic publication. To recover a partial copy, wait for the full file to synchronize and retry receive.

**Obtain the expected SHA from the trusted sending Mac over an independently trusted channel.** Listings are unverified hints. The origin label is a consistency check, with no signature or host authentication of its own. Every import fetches into a fresh, empty Git repository and checks the fetched ref, object integrity, exact SHA, library, tool, allowed origins, parent history and package structure. Bundle verification alone can accept a truncated pack. Only a successful fetch and validation make a revision available locally. Neither listing nor importing runs package code.

If the hosts edit offline, send and receive both tips. Status reports the conflict while running jobs retain their pins. Inspect each SHA separately. Prepare the reviewed combined result and propose it again. Publication records every displayed tip as a parent. A newly received tip invalidates the previous proposal. Transfer the resulting merge as usual.

## Activate, capture a job pin and roll back

```sh
second inspect --project other --tool offset --sha FULL_SHA
second activate --project other --tool offset --sha FULL_SHA --approve ACTIVATION_DIGEST
second pin --project other --tool offset
second rollback --project other --tool offset --sha BAD_SHA --target-sha PREVIOUS_SHA
```

Inspect includes the exact source, examples, origin, destination project, current pin and requested permissions. Repeat `--allow NAME` once for every declared permission and only those permissions. An empty list requires no flags. Confirm actual access on the destination Mac before doing this. Declarations and owner confirmation do not grant operating-system privileges. Neutral tests must work without real accounts or protected inputs.

Activation retests the exact revision and saves a separate read-only file set by SHA. A failed test leaves the previous pin in place. Capture the path and SHA once when a job starts. Revalidate with `pin` for subsequent jobs. No global installation or automatic execution occurs. The rollback example requires two successful activations. It changes only that project's current pin, refuses stale requests, and cannot restore additional permissions. Use a fresh inspection and explicit activation when access would expand.

### Host integration

Use `status(project, home=...)` and `recommendation(project, benefit="", home=...)` for conversation context. They read local state without running Git or creating files. Use the same stable project UID on every call. Keep all mutations behind explicit owner actions. Keep the private state directory writable only by the owner.

For measured trials, capture `pin(project, tool, home=...)` once per job and record only the tool slug and `sha` in the metrics. After owner authorization, call `rollback(project, tool, expected_sha, target_sha=baseline_sha, home=...)`. It returns `project`, `tool`, restored `sha` and `reverted`. The comparison and update share a lock. A refusal raises `LibraryError` and local I/O failures may raise `OSError`. Preserve the evidence and request a new owner decision if the pin changed.

Run the disposable acceptance suite with `python3 -m unittest discover -s tests -p test_nestra_library.py -v`.
