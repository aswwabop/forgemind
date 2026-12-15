# Lessons from Phases 1–5 and sandbox execution

These are engineering decisions from this checkout. The linked tests exercise
failure cases offline. They do not measure a live model or remote provider.

## 1 · Check the artifact separately from the verdict

In the [evaluation regression](../../tests/test_evaluation.py), a scripted
reviewer approves `5` for `double(3)`. The summary says “Six.” The task completes
and costs fewer estimated tokens, yet the draft is wrong. Agreement across the
suite drops from 7/7 to 5/7 because the expected revision and later approval
are both lost. A different test gets the verdict right and the artifact wrong.

[Muse](../../src/forgemind/muse/controller.py) checks worker attribution,
response shape, limits and the review label. A different reviewer ID can still
use the same underlying model. For a prompt or model change, keep the exact
artifact check, retain the rejection case and examine each lost success before
accepting savings. For generated code, run independent tests in an appropriate
environment. The [replay harness](../evaluation.md) exercises the handoffs only.

## 2 · Preserve the reason for the next attempt

Both a transient worker failure and a revision return a task to `assigned`.
A revision carries feedback and grants another planned draft. A gateway retry
uses the existing allowance. With the default limits, two revisions and one
retry can produce four worker calls. A failed task may still hold a prior draft.
Show status, attempts, revisions and the latest committed reason together.
See [controller edges](../../tests/test_controller_edges.py) and
[recovery tests](../../tests/test_phase2_recovery.py).

## 3 · Recover from commits and treat notifications as hints

Creation has no event. A callback can trigger a nested transition, and the
wall clock can move backwards. The [engine](../../src/forgemind/tasks/engine.py)
queues nested delivery per task and the [repository](../../src/forgemind/storage/sqlite.py)
reads events in row ID order. A consumer that misses a notification should
reload the snapshot. Event count alone cannot reconstruct usage or text.
[Tests](../../tests/test_phase2_review.py) cover reentry, clock rollback and
cancellation before provider calls.

The same tests show why graph ownership matters. The coordination guard lives
on one repository instance. A second connection can race the first. A version
check can reject a stale write after an external call already ran. Stop the old
coordinator before recovery. A node saved as `reviewing` may repeat review,
while a node saved as `summarizing` already has its approval.

## 4 · Bind evidence to the stored proposal

A caller can stage the same text under an existing key. Ordinary replay keeps
the first attribution. Task capture requires matching author and source as
well. The [memory regressions](../../tests/test_phase3_review.py) also cover
canonically equivalent verifier names, competing verifiers and confidence
values whose displayed scores round to the same number.

Inspect the returned record before verifying its ID. Authenticate the verifier
in the host, record reproducible evidence and use a new key for disputed
content. [Expiry](../memory.md) controls retrieval. Data removal needs its own
policy for database files and backups.

## 5 · Account for each execution boundary

| Observation | What to check |
| --- | --- |
| A [gateway](../../tests/test_tools.py) denial has no charge | Check the grant, approval and quota reason before trying again. |
| An allowed call can fail before a provider starts | Compare gateway units and router seconds by call ID. A zero router budget can still cost gateway units. |
| A [sandbox](../../tests/test_sandbox.py) timeout or cleanup failure can follow execution | Retain the reservation and investigate the remote outcome before considering another call. |
| Local tests pass with restricted resources | The subprocess still shares the host filesystem and network. Use trusted inputs only. |

Keep token counts, tool units and reserved seconds separate in any console.
The last two are instance-local and the audit buffers can roll over. A missing
record after restart cannot establish zero spend.

## Reproduce the evidence

From the repository root, run the [contributor checks](../../CONTRIBUTING.md)
and the [paired evaluation](../evaluation.md). Save the revision, any working
tree changes and the fixture digest with both reports. Check that the `reject`
case passes with task status `failed` for the intended reason. Use these cases
as fixtures for the [Phase 6 plan](next-steps.md).
