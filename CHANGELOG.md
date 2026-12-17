# Changelog

## [0.3.0](docs/releases/v0.3.0.md) · Phases 7–110

Batch release on top of v0.2.0: DAG/FIFO scheduling, memory
search and retention, plugins with sandbox/egress policy and a
bubblewrap L2 runner, cross-process leases, persistent outbox,
tool ledger quotas, backup/restore, and the Phases 13–110 family
of read-only, counts-only coordination reports (combined-length
and max-length breadth views). Full suite: 2568 tests OK. See
[the v0.3.0 release notes](docs/releases/v0.3.0.md).

## [0.2.0](docs/releases/v0.2.0.md) · Phase 6

Changes in the working tree relative to `68e72e0`.

### Phase 1 · Behavior and compatibility

- Muse validates prompt size and controller limits, checks a monotonic
  deadline and requires a newly created task. Worker attempts now include
  the initial call. Revisions share the remaining retry allowance.
- Review parsing matches the label before the first colon. Rejection and
  unknown labels fail the task. Only a revision verdict requests changes.
- The registry excludes the reviewer from worker routing and isolates default
  specs between instances. Bootstrap preserves a supplied falsey gateway.
- Engine transitions accept an expected version and an optional record.
  Repository adapters must support the keyword-only `record` argument for
  transitions that save a worker result or decision. SQLite commits these
  records with the task update and event.
- SQLite accepts schema versions 0 and 1 and rejects other versions on open.
  Each commit must advance the task version by one. Callers can release the
  repository connection with `close()`.
- Muse checks worker attribution and validates returned usage before saving
  it. The built-in engine reuses a private SQLite snapshot during a run.
- Model responses validate text and usage counts. The HTTP adapter bounds
  response size and checks completion status. Invalid submitted prompts
  produce CLI usage errors.

### Phase 2 · Graph scheduling and events

- Added [Scheduler](docs/phase2-plan.md) with atomic graph submission, bounded
  parallel waves, cancellation of blocked descendants and checkpoint recovery.
  Graph nodes must run through the scheduler. Registry adapters now need
  `get(expert_id)` to resolve saved assignments.
- Added `graphs` and `graph_nodes`, including per-node deadline and retry times.
  Optional EventBus listeners receive committed transitions. SQLite event
  history now follows row ID order even if the wall clock moves backwards.
- Standalone runs now check for listener cancellation before each model call
  and recheck the worker deadline after the running transition.

### Phase 3 · Memory

- Added [SQLite memory](docs/memory.md) on the repository connection.
  `remember_result` stages completed worker text with attribution checks.
  Verification records a distinct verifier, evidence and confidence before
  promotion. Search defaults to active long-term entries.
- Graph and memory tables are created on open without a schema version bump.
  Back up existing data before opening a file with newer code.

### Phase 4 · Tool policy and sandbox extension

- Added a [host-managed tool gateway](docs/policy-tools.md) with explicit grants,
  overriding denials, per-call approval by default, per-tool limits and bounded
  audit history. Neither Muse nor the CLI invokes tools automatically.
- Added a [Python sandbox router](docs/sandbox.md) with a zero-second default
  budget, an E2B adapter, a Daytona placeholder and an explicitly selected
  Linux subprocess for trusted code. Dispatch failures retain their charges.

### Phase 5 · Evaluation core

- Added `python3 -m forgemind.evaluation` with six offline cases, Markdown
  output and reusable JSON reports. Comparisons check success, review
  agreement and tokens per case, with an optional latency threshold.
- Documented [lessons](docs/research/lessons.md) and a [Phase 6 proposal](docs/research/next-steps.md).

### Phase 6.3 · Python read SDK

- Added [`forgemind.client.Client`](docs/sdk.md) for immutable task, graph
  and event reads with per-request timeouts, cursor checks and typed errors.
  Run `python3 examples/read_client.py` offline using synthetic responses.
- Fixed service reads returning HTTP 503 when no console assets are registered.

### Phase 6.4 · Trusted observer plugins

- Added an opt-in [plugin host](docs/plugins.md) with validated factories,
  per-observer queues, redacted events and delivery, drop and error counts.
  Run `python3 examples/terminal_counter.py` offline to count terminal transitions.

### Phase 6 · Packaging and release

- Added [install instructions](docs/install.md), `forgemind --version` and a
  non-root Docker image with an offline demo and loopback console example.
- CI checks the source and installed CLI. Matching version tags build a wheel
  and source archive for GitHub Releases.

### Tests and documentation

- Included the full Apache License 2.0 text in place of the short notice.
- Added regression coverage for controller limits, routing, response parsing,
  CLI output, state transitions, rollback and reopened databases.
- Expanded the English and Chinese README, architecture and Python contracts.
  Added hands-on setup, configuration, security, roadmap and contribution
  guides. Clarified HTTP credential precedence in the gateway docstring.

## Phase 1 baseline

- `301d0d7` introduced the Muse workflow, expert runtime, model gateways,
  task engine, SQLite repository, CLI and demo.
- `68e72e0` updated budget and gateway failure handling, reviewer usage
  accounting and transaction rollback.
