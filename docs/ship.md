# Nestra v0.30 — Trusted Delivery Engine (`nestra_ship`)

`skill/scripts/nestra_ship.py` and `skill/scripts/nestra_ship_adapters.py` implement the v0.30 trusted delivery engine and production GitHub + Internal TestFlight adapters defined by [autonomous-delivery.md](vision/autonomous-delivery.md), using only Python 3.9+ stdlib and trusted host executables.

## Security & Trust Boundary

1. **Trusted state outside checkout:** `state` must be a directory outside the repository checkout (and outside git toplevel / `.git`), with zero symlink traversal and `0o700` directory / `0o600` file permissions, serialized via `flock` and atomic `fsync` writes.
2. **No repo scripts with release credentials:** Production adapters never execute scripts or git hooks from the mutable target repository (such as `scripts/promote-testflight.sh`, `apps/NestraMobile/scripts/*`, `scripts/github-release.py`, or `.git/hooks/*`). Git is invoked with `-c core.hooksPath=/dev/null -c core.fsmonitor=false -c protocol.ext.allow=never` and a scrubbed minimal environment.
3. **Caller-enforced authority & live `recheck()`:** The caller verifies candidate quality and owner approval before calling `advance()`. `advance()` invokes `recheck()` at entry and immediately before every external mutation. Any revocation permanently latches `revoked=true` on the state directory (never auto-restored), stops further mutations, and preserves prior confirmed delivery records.
4. **Durable operation intent + reconciliation:** Before every external mutation, the engine durably fsyncs `status="intent_recorded"` and appends to `delivery_journal.jsonl`. On restart or after an ambiguous error, the engine reconciles against the external service first and **never** blindly repeats an uncertain mutation.
5. **Fail closed on scope and provenance:** Unknown grant fields, implicit tag-to-release triggers, external TestFlight groups, tampered provenance signatures, stale PR checks/approvals, and post-merge source-tree divergence all fail closed.

---

## Python API

### `validate_grant(grant: dict) -> dict`

Validates and returns the exact normalized owner delivery mandate (idempotent: `validate_grant(validate_grant(g)) == validate_grant(g)`).

- `{}` represents a **local-only** mandate (zero external mutations).
- Unknown fields, duplicate actions, or embedded secrets raise `ValueError`.

#### Canonical Actions (`actions`)

Actions execute in canonical pipeline order and have explicit prerequisites (no implicit permission escalation):

| Action | Prerequisites | Behavior |
|---|---|---|
| `push_branch` | `repo` | Non-force push of exact `head` commit to `head_branch` (never `target_branch`). |
| `open_pr` | `push_branch`, `target_branch`, non-empty `checks` | Opens/reconciles PR for exact `head` SHA, requires all named `checks` to pass on exact `head` SHA and code review requirements to pass. |
| `merge_pr` | `open_pr`, `require_review=True` | Merges PR using GitHub's `sha` head guard (`expected_head_sha=head`) and verifies post-merge source-tree parity (`merge_tree_sha == head_tree_sha`) when commit SHA changes. |
| `push_tag` | `repo`, `target_branch`, `tag` | Verifies ancestry on `target_branch` and creates remote tag ref atomically. **Implicit release guard:** pushing a tag matching `v*.*.*` (or any `.github/workflows/*.yml` `push.tags` trigger at runtime) is rejected unless `github_release` is also granted. |
| `github_release` | `repo`, `target_branch`, stable `tag` (`vMAJOR.MINOR.PATCH`) | Verifies tag points to `effective_sha`, waits for an active release workflow rather than racing it, refuses to edit drafts, or creates the release when no workflow runs. |
| `testflight_upload` | `version`, `build`, `bundle_id`, `team_id`, `internal_only=True`, `artifact` | Verifies prebuilt `.ipa` SHA-256, cryptographic provenance attestation (`nestra.artifact_provenance.v1`), `Info.plist` metadata (`ITSAppUsesNonExemptEncryption == false`), and `codesign` Team/Bundle ID, then uploads once via trusted `xcrun altool`. Waits until Apple reports `processingState == "VALID"`. Never re-uploads on restart. |
| `testflight_group` | `version`, `build`, `bundle_id`, `group`, `internal_only=True` | Verifies target group has `isInternalGroup == true` (refuses external groups with zero POSTs), waits for `VALID` build, assigns build, handles Apple 404 missing-build replication lag without re-uploading, and confirms exact `build_id` membership via the group-filtered builds query (including on HTTP 409). |

Internal-only TestFlight (`["testflight_upload", "testflight_group"]`) and group-recovery (`["testflight_group"]`) grants do **not** require `push_tag` or `github_release`.

#### Documented Grant Fields

| Field | Type | Rules |
|---|---|---|
| `actions` | `list[str]` | Required for non-empty grants; subset of canonical actions above. |
| `repo` | `str` | Exact `owner/repo` slug; required for GitHub actions. |
| `remote` | `str` | Git remote name (default `"origin"`); remote URL must match `repo`. |
| `target_branch` | `str` | Safe git ref name (e.g. `"main"`). |
| `head_branch` | `str` | Optional safe git ref name (must differ from `target_branch`; defaults to `nestra/delivery-<head[:12]>`). |
| `checks` | `list[str]` | Required non-empty list of CI check run / commit status names for `open_pr` and `merge_pr`. |
| `require_review` | `bool` | Default `True` for PR actions; must be `True` for `merge_pr`. |
| `min_approvals` | `int` | Default `1` when `require_review=True`; integer `>= 1`. |
| `merge_method` | `str` | `"squash"` (default), `"merge"`, or `"rebase"`. |
| `pr_title`, `pr_body` | `str` | Optional PR metadata overrides. |
| `tag` | `str` | Safe tag name; `vMAJOR.MINOR.PATCH` required for `github_release`. |
| `version` | `str` | `MAJOR.MINOR` or `MAJOR.MINOR.PATCH`; must match `tag` if both present. |
| `build` | `int \| str` | Positive integer `>= 1`, normalized to `str`. |
| `bundle_id` | `str` | Reverse-DNS Apple bundle identifier. |
| `team_id` | `str` | 10-char uppercase alphanumeric Apple Team ID. |
| `group` | `str` | Exact internal TestFlight beta group name. |
| `internal_only` | `bool` | Default `True` for TestFlight actions; `False` is always rejected. |
| `artifact` | `dict` | Required for `testflight_upload`: `{"path": "<abs .ipa outside repo>", "sha256": "<64-hex>", "provenance_path": "<abs json outside repo>"}`. |
| `grant_id` | `str` | Optional owner approval identifier. |

---

### `advance(state: Path, repo: Path, head: str, grant: dict, *, recheck: Callable[[], Any], adapter=None) -> dict`

Executes one non-blocking delivery step and returns:

```python
{
    "status": "completed" | "waiting" | "blocked",
    "next_action": str,
    "delivery": [
        {"action": str, "status": "pending" | "waiting" | "completed" | "blocked", "url": str | None}
    ],
}
```

- `head` must be a full 40-character lowercase hex commit SHA present in `repo`.
- `recheck()` is called with zero arguments at entry and immediately before each external mutation.
  - Raising `TimeoutError` pauses delivery (`status="blocked"`) while preserving prior confirmed effects; the owner may resume after extending the deadline.
  - Raising `PermissionError` (or any other exception, or returning `False`) permanently revokes the state (`revoked=true`, `status="blocked"`), halts further mutations, preserves prior confirmed effects, and refuses auto-resumption.
- Mutating `head` or `grant` against an already-initialized `state` returns `status="blocked"` with zero external mutations.

---

### `snapshot(state: Path) -> dict | None`

Strictly read-only inspection of `state / "delivery_state.json"`.

- Returns `None` if `state` or `delivery_state.json` does not exist (never creates directories, lock files, or state files).
- Rejects symlinks (`ValueError`).
- Returns a deep copy of the durable delivery record (`schema`, `status`, `next_action`, `head`, `effective_sha`, `grant`, `delivery`, `operations`, `revoked`, `blocked_reason`, `updated_at`).

---

## Host Production Configuration

Production adapters load host-only configuration from `~/.nestra/ship.json` (or `NESTRA_SHIP_CONFIG`) and optional `~/.nestra/asc.json`. All config files, keys, artifacts, provenance manifests, and executables must reside **outside** the repository checkout and must not traverse symlinks.

Example `~/.nestra/ship.json` (`chmod 600`):

```json
{
  "github": {
    "git_bin": "/usr/bin/git",
    "gh_bin": "/opt/homebrew/bin/gh",
    "timeout_s": 30
  },
  "testflight": {
    "asc_config": "~/.nestra/asc.json",
    "provenance_key_path": "~/.nestra/keys/builder-provenance.pub.pem",
    "provenance_alg": "ES256",
    "xcrun_bin": "/usr/bin/xcrun",
    "codesign_bin": "/usr/bin/codesign",
    "openssl_bin": "/usr/bin/openssl"
  }
}
```

### Prebuilt Artifact Provenance (`nestra.artifact_provenance.v1`)

Before uploading to Internal TestFlight, the trusted build host signs a provenance manifest for the prebuilt `.ipa` using an ES256 P-256 keypair (or HMAC-SHA256 host key):

```bash
python3 skill/scripts/nestra_ship.py attest-artifact \
  --artifact /var/lib/nestra/artifacts/NestraMobile-0.30.0-32.ipa \
  --provenance-out /var/lib/nestra/artifacts/NestraMobile-0.30.0-32.provenance.json \
  --commit "$HEAD_SHA" \
  --tree-sha "$TREE_SHA" \
  --bundle-id dev.example.nestra \
  --team-id ABCDE12345 \
  --version 0.30.0 \
  --build 32 \
  --key ~/.nestra/keys/builder-provenance.p8 \
  --alg ES256
```

`TestFlightProductionAdapter` verifies the cryptographic signature, exact IPA SHA-256, `commit` / post-merge `tree_sha` parity, `internal_only == true`, safe ZIP structure, `Info.plist` (`CFBundleIdentifier`, `CFBundleShortVersionString`, `CFBundleVersion`, `ITSAppUsesNonExemptEncryption == false`), and `codesign --verify --deep --strict` + `TeamIdentifier`/`Identifier` before invoking `xcrun altool --upload-app`.

---

## CLI & Python Usage Examples

### Python

```python
from pathlib import Path
from nestra_ship import advance, snapshot, validate_grant

grant = validate_grant({
    "repo": "sintezo/nestra",
    "target_branch": "main",
    "head_branch": "nestra/chat-p95",
    "actions": ["push_branch", "open_pr"],
    "checks": ["CI / test", "SwiftPM"],
    "require_review": True,
})

def check_authority() -> None:
    if owner_revoked():
        raise PermissionError("owner revoked delivery mandate")
    if deadline_expired():
        raise TimeoutError("overnight delivery window ended")

result = advance(
    state=Path("/var/lib/nestra/runs/mission-42/delivery"),
    repo=Path("/Users/owner/work/nestra"),
    head=verified_commit_sha,
    grant=grant,
    recheck=check_authority,
)
state_view = snapshot(Path("/var/lib/nestra/runs/mission-42/delivery"))
```

### CLI

```bash
# 1. Validate a delivery grant
python3 skill/scripts/nestra_ship.py validate-grant --grant /path/to/grant.json

# 2. Advance one delivery step (exits 0 for completed/waiting, 1 for blocked)
python3 skill/scripts/nestra_ship.py advance \
  --state ~/.nestra/runs/mission-42/delivery \
  --repo /path/to/repo \
  --head "$VERIFIED_SHA" \
  --grant /path/to/grant.json \
  --config ~/.nestra/ship.json \
  --revocation-file ~/.nestra/runs/mission-42/revoked

# 3. Read-only snapshot
python3 skill/scripts/nestra_ship.py snapshot --state ~/.nestra/runs/mission-42/delivery
```


## Signing a build after the mission starts

For an approved build whose binary does not exist yet, set the exact absolute IPA and provenance paths in the grant and use the explicit value `"sha256": "attested"`. This selects the configured trusted builder as the source of the digest. For a build that already exists, pin its SHA-256 directly. Both modes require a valid signature that covers the IPA digest, candidate commit, source tree, app, team, marketing version, build number and internal distribution. Keep the builder and keys outside the project. The trusted builder must deposit the IPA first and atomically publish the signed provenance file last. The pipeline waits for that handoff within the original deadline. A build number already present in Apple without a recorded upload cannot complete the deferred handoff.

Use `nestra pipeline` for approved missions. The lower-level adapter CLI is a separate local administrator operation and does not inherit mission consent.
