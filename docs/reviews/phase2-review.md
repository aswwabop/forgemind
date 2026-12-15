# Phase 2 scheduling self-review

December 15, 2026 · Python 3.12.3 · Offline SQLite and mock adapters

Reviewed the working tree against the [Phase 2 plan](../phase2-plan.md). The baseline passed 91 tests. The first nine new regression tests each exposed a failure or error before fixes. The final suite passes 106 tests, including 15 additions in [test_phase2_review.py](../../tests/test_phase2_review.py). All high and medium findings identified in this review were addressed within the single-coordinator execution model. Independent review remains required before merge.

## Findings and fixes

| Severity | Observed risk | Change and verification |
| --- | --- | --- |
| High | Cancellation from a committed event callback could still send task content to a worker, reviewer or summarizer. Slow running callbacks could consume the remaining deadline. | Muse checks the graph snapshot version before each external stage and checks the worker deadline again after notification. Tests verify zero additional calls after each cancellation and expiry during a callback. |
| High | Reentrant scheduling could treat live work as interrupted and repeat a provider call. | One active run per graph per repository instance, including retry waits. A regression forces reentry and checks release on exception. |
| High | A missing deadline could renew a budget. Invalid counters or missing task rows could allow partial dispatch from a damaged graph. | Load from graph membership, check for orphan rows, validate active checkpoints and parent completion before dispatch. Tests include an independent root that must stay idle on invalid recovery. |
| Medium | A reduced attempt limit could be exceeded when resuming an assigned retry. | Check the current attempt and revision allowances before starting a draft. A resumed task with a spent allowance makes no call. |
| Medium | Concurrent cancellation of a blocked child stopped unrelated work. A cancelled retry could remain in the returned snapshot and cause unnecessary sleep. | Accept a version conflict only when cancellation won. Clear terminal retry times and refresh delayed work before returning. Traverse newly blocked descendants in topological order after failed waves. |
| Medium | Nested transitions could notify listeners in reverse order. Wall-clock rollback could reverse journal history. | Each engine queues same-task deliveries in commit order, snapshots listeners at enqueue and invokes them outside locks. SQLite reads by insertion order. Tests cover nested cancellation, subscription changes, backward timestamps and duplicate event IDs. |
| Medium | SQLite could coerce a numeric graph lookup to a text ID. Malformed proposals and oversized retry integers produced inconsistent errors. | Validate graph IDs, mapping inputs, dependency containers and retry bounds before use. |
| Medium | Parallel scripted mock calls could race between testing and consuming the last reply. | Serialize call recording and script selection. Parallel tests use independent outcomes and single-slot tests cover ordered scripts. |

## Additional evidence

- Eight seeded DAGs compare every terminal status to an independent reference calculation. Each worker checks its parents in SQLite. Rerunning each graph preserves all snapshots. Existing tests cover a 3,000-node chain, cycles, duplicate edges, lexical waves and bounded overlap.
- A reopened diamond preserves IDs and cancels the join after one branch is cancelled. Existing fault injection covers all six nonterminal stages and atomic rollback of events, attempts and retry times.
- With 32 failing roots, four slots and four attempts, the fake clock recorded waits of 1, 2 and 4 seconds. Exactly 128 worker calls ran. The dependent join spent zero attempts.
- Existing tests cover independent reviewer identity, rejection, invalid replies, usage limits, listener isolation and rollback silence. Engine events use the transactional journal once. A duplicate standalone event ID fails persistence before notification.

## Reproduction

All 41 Phase 2 tests passed in each of ten runs with different hash seeds. Ruff 0.11.12 and the whitespace check passed.

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests
for seed in $(seq 1 10); do
    PYTHONHASHSEED=$seed PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase2*.py' -q || exit 1
done
ruff check src tests
ruff format --check src tests
git diff --check
~~~

## Operating limits

- Separate repository instances and processes still require external coordination. Stop the previous coordinator before recovery. A crash between a remote call and commit can repeat the call and lose its reported usage. No live provider was used.
- Cancellation after the final version check can race an in-flight call. A sleeping coordinator checks again on wake. Deterministic backoff can synchronize retries. Worker slots and attempts bound concurrency and total calls per graph. Admission limits and shared usage reservations remain necessary before accepting untrusted workloads.
- Engine delivery is best effort. Nested same-task transitions return after enqueue and the active publisher drains the queue. Standalone recursive publishes retain depth-first delivery. Global ordering and durable redelivery remain outside this contract.
- Treat the database, registry, adapters and listeners as trusted. Checkpoint validation detects inconsistent state but cannot authenticate edited history. Protect private prompts, drafts and feedback. Model review grants no authority to merge, access secrets, delete or publish.
