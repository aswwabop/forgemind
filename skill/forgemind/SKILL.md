---
name: forgemind
description: Route a text task through specialist agents with a separate reviewer approving each draft, trace every transition in SQLite, and resume dependency graphs after a restart. Use when a job needs multi-agent drafting plus independent review, auditable task history, or a local read-only console to inspect a run.
---

# ForgeMind

One controller routes a task to a specialist agent, a separate reviewer
approves, requests changes, or rejects each draft, and approved work is
summarized. Python enforces workflow rules and budgets; SQLite records every
transition so a decision can be traced or a graph resumed after a restart.

## Requirements

- Python 3.10 or newer. Runtime dependencies: standard library only.
- Install the forgemind Python package from its source repository first (pip, Python 3.10+).
- A model gateway key is optional; offline scripted runs need no key.

## Run one task

```bash
forgemind --db :memory: "design a cache layer"
```

Or use the bundled entry point, which delegates to the installed package:

```bash
python3 scripts/run_forgemind.py --db :memory: "design a cache layer"
```

## Inspect a run (local console)

```bash
FORGEMIND_OPERATOR_TOKEN=<operator-token> forgemind serve --db forgemind.db
```

Open the printed loopback URL, enter a task or graph ID plus the operator
token. The console is read-only: dependency graph (SVG), node status,
attempts, retry time, failure reason, and paginated task events. The token
stays in the browser tab until you lock or leave.

## Failure handling and retries

Only transient failures retry automatically (timeout, connection drop,
HTTP 429/5xx, temporary resource shortage, lock conflict): at most 3
retries with 1s → 2s → 4s exponential backoff, capped at 30s, honoring
upstream `Retry-After`. Permanent failures (bad input, configuration,
permission, failed prerequisite, cycle, cancellation, non-idempotent side
effects) fail immediately. Every failure carries an operator-facing reason:
error type, sanitized message, attempt count, retryable flag, next retry
time, blocking prerequisite, and a fix suggestion. See
`references/retry-policy.md`.

## References

- `references/orchestration.md` — routing, review loop, graphs, budgets.
- `references/retry-policy.md` — retry classification and reason fields.
- `assets/example-workflow.json` — example graph definition.

## Limits

- Approval by the reviewer does not by itself establish correctness.
- The default workflow returns text and does not modify project files.
- Console is single-operator, loopback only, read-only.
