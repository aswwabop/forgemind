# Phase 2 · Recoverable multi-agent scheduling

## Scope and ownership

`Scheduler.submit` accepts a proposed graph of named text tasks. Deterministic Python validates the entire proposal before storing any work. Edges mean finish-to-start with successful completion required. They do not copy arbitrary upstream output into prompts. [Memory](memory.md) can stage completed outputs explicitly. The scheduler does not inject them into child prompts. The core runs offline with the mock gateway and keeps the Phase 1 CLI and single-task retry behavior intact.

Muse owns assignment, revision, independent review and summarization. The runtime executes drafts and the gateway handles provider I/O. The scheduler decides which nodes can enter Muse. Only TaskEngine advances status and SQLite checks versions. Scheduling and recovery require no planning model calls. Give experts room for repeated critique, correction and tests within explicit budgets. An approval in task history never authorizes a merge, tool action, secret access, deletion or publication. Require independent code review and passing tests before merge and human approval for sensitive actions. Keep Python first and Apache-2.0.

## Core Python interfaces

Run from the checkout with `PYTHONPATH=src python3`.

~~~python
from forgemind.bootstrap import build_controller
from forgemind.events import EventBus
from forgemind.scheduler import Scheduler, RetryPolicy

bus = EventBus()
unsubscribe = bus.subscribe("task.completed", lambda event: print(event.task_id))
muse = build_controller(event_bus=bus)
try:
    scheduler = Scheduler(muse, max_workers=2, retry=RetryPolicy(initial=1, cap=30))
    scheduler.submit("demo", {
        "design": "Design an API",
        "code": "Implement an API",
        "audit": "Audit risks",
        "tests": "Test the API",
    }, {"code": ["design"], "audit": ["design"], "tests": ["code", "audit"]})
    tasks = scheduler.run("demo")
    print({name: task.status.value for name, task in tasks.items()})
finally:
    unsubscribe()
    muse.repo.close()
~~~

For durable execution pass a file path to build_controller. Reopen with the same registry, gateway and limits and call run with the original graph ID. Never resubmit on restart. Use run_ready to drain eligible work without waiting for future retries. It returns snapshots keyed by node name, possibly still assigned or waiting for dependencies. run waits through backoff. Both recover automatically. Missing IDs raise KeyError and duplicate submissions fail atomically.

## Graph and execution contract

1. TaskGraph takes a mapping of node names to direct prerequisites. Validate nonblank unique names, unknown endpoints, duplicate edges and cycles including self edges. Use iterative topological sorting so a long chain cannot exhaust the call stack. Revalidate on load. Store all vertices, including isolated roots.
2. Read committed snapshots. In topological order cancel any unfinished node with a failed or cancelled parent and record the blocker. Continue independent components. A join needs every parent completed after review and summary. A waiting child stays created and spends no attempts or runtime budget.
3. Select ready names in lexical order up to max_workers. Dispatch a wave to a bounded thread pool and join before selecting again. For a fixed snapshot, clock and capacity the selected names are reproducible. Provider latency, global event order and generated text can vary. Use thread-safe adapters and listeners, or one slot for ordered scripts. No worker waits on another worker's future.
4. Recompute eligibility after a wave. A delayed node releases its slot. When only timers remain, wait until the first retry or deadline. A model call already in progress can exceed the deadline. Apply gateway timeouts and check budgets before subsequent calls and accepting final output.

## Storage, retry and recovery

Add graph IDs and node rows (name, task ID, JSON prerequisite names, absolute deadline and retry time) alongside the version 1 tables. Create the graph and tasks in one transaction. Commit timing changes in the same transaction as the version, event and optional draft or review. Preserve existing task rows and reject unknown schema versions. Use wall time in storage and translate remaining time to a monotonic budget on dispatch. Downtime counts. Clock changes across restarts can perturb timers.

| Durable status | Action after restart |
| --- | --- |
| created | Check parents and route once. Start the per-node deadline on first assignment. |
| assigned | Respect retry time, reuse the recorded expert and feedback. |
| running | Count the interrupted attempt. Schedule a bounded retry or fail if spent. |
| submitted | Enter review using the saved draft. |
| reviewing | Repeat the uncommitted review. |
| summarizing | Repeat only the summary using the approved draft. |
| completed, failed, cancelled | Preserve snapshots, records and history. |

Retry only worker GatewayError and interrupted work. Delay after failure k is min(cap, initial × 2^(k−1)). Count failures separately from planned revisions. max_attempts includes the initial attempt and each accepted revision adds one planned draft. Invalid runtime output, exhausted budgets, rejected reviews and review or summary gateway failures terminate the node. Unexpected adapter or database exceptions surface to the caller. Fix the cause and resume. Persist cumulative reported usage per node. A crash after a remote call and before commit may repeat the call and lose its usage. Provider idempotency keys and reconciliation are needed before supporting billable side effects.

## Events and registry

EventBus accepts exact task event types and a wildcard (*). Each subscription returns an idempotent unsubscribe function. Publish standalone events through an optional persistence callback before notifying observers. Engine events already have a transactional journal so deliver them after commit without a second insert. Snapshot subscriptions in registration order, release locks and isolate payloads and callback failures. Delivery is synchronous and best effort. A crash can skip a notification. Rebuild from SQLite snapshots and inspect repo.events(task_id) for history. Treat payloads including feedback as private. Future durable consumers need persisted offsets and deduplication by event ID.

Retain keyword routing and stable tie breaks. Validate unique expert IDs, keep the reviewer out of worker selection, prohibit same-ID approval and resolve persisted assignments by ID. For the next registry milestone add immutable versioned expert profiles, required capability filters, model health, per-expert concurrency counters and deterministic tie breaking by availability then registration order. Reserve capacity before dispatch and release in finally. Reject unsatisfiable capability requests before submission. Pin model and profile versions for reproducibility across upgrades.

## Milestones and release gates

| Increment | Acceptance evidence |
| --- | --- |
| 2.1 Graph and repository | Invalid graphs write nothing. Reopen a diamond and recover all edges and task IDs. |
| 2.2 Events and assignment | Subscribers see committed records, rollback stays silent, independent reviewer enforced. |
| 2.3 Scheduling | Barrier tests demonstrate overlap and the slot bound. Failed branches cancel descendants only. |
| 2.4 Backoff and recovery | Fake clock tests verify exact wakeups, exhaustion and deadlines. Restart at each nonterminal state without replaying completed stages. |
| 2.5 Operational hardening (follow-up) | Profile pinning, shared budget reservations, cancellation wakeups and multi-process leases with fencing pass contention and crash tests. Benchmark wide and deep graphs before replacing wave barriers with incremental dispatch. |

Use one active coordinator per graph. The guard rejects overlap on the same repository instance only. Version checks prevent stale writes but cannot prevent duplicate external calls by competing coordinators. Stop the old coordinator before recovery. Restrict direct engine access to trusted code. Per-node budgets scale with graph size. Before accepting untrusted plans enforce admission limits on graph size, reserve estimated usage atomically and reconcile against actual usage. Slow listeners and stragglers delay waves. Measure queue time, retries by reason, blocked nodes, usage, recovery count and listener errors without logging prompts.

Run PYTHONPATH=src python3 -m unittest discover -s tests -v offline. Include seeded graph permutations, long chains, rollback injection, reopened temporary databases, scripted revision and rejection, and event mutation and reentrancy. Repeat concurrency tests without timing-based assertions. Review changed files independently and check git diff --check before merge. No release or publication is part of this phase.
