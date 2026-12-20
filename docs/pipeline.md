# Autonomous missions

Every approved build or optimization has a mission card in run details. Check it locally with
`nestra pipeline status --state-dir ~/.nestra/runs/<project>/<run>`. The card separates completion from a verified outcome. A finished search below the requested threshold retains its local work. No release follows from a local approval.

## Read-only T3 activity

Use `t3 thread list --project "$PWD"` to choose a thread. Link it to the matching run directory, or create a standalone observer under a new, non-sensitive display name.

```sh
nestra pipeline mirror --repo "$PWD" --thread "$THREAD_ID" \
  --state-dir "$HOME/.nestra/runs/observers/maintenance"
```

Leave this process running while observing. Use `--once` for one reading. The interval controls polling, independently of worker silence. The CLI asks T3 for project thread metadata and saves only a fingerprint, timestamps, a normalized actor and phase. All paired readers with run access can see those fields and the display name. No title, messages, credentials, tool details or reasoning enter the feed. Stop the observer with Ctrl-C. The last sample goes stale. A lost source cannot kill or restart a worker. Standalone observers have no approval, branch or execution rights.

The call ledger records planning calls associated with a draft turn, workers, retries, reviews and optimization. Usage for custom launchers, prior chat turns, external T3 work and earlier releases can be unavailable. A missing count means the total is unknown. A planning call without an associated draft does not belong to an approved mission. The dashboard does not estimate monetary savings from incomplete figures.

Reliability and latency goals in [the roadmap](vision/autonomous-delivery.md) require a measured pilot. No simulated test or successful CLI sample establishes that either threshold has been met.
