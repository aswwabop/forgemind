# Phase 20 · Cursor consistency, delivery/tombstone audits (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–19. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, or payloads are emitted — counts only. Identity
validity reuses the writers' id rule; a missing table
reports zeros.

## 20.1 Cursor consistency (`coordination_cursor_consistency`, CLI `cursor-consistency-report`)

The cross-table check the row audits do not do. Writers prune
non-dead, non-requeued delivery rows at or below the cursor
when it advances, so `acked_at_or_below_cursor` and
`pending_at_or_below_cursor` are rows no writer leaves
behind. `acked_beyond_cursor` (non-contiguous acks),
`requeued_at_or_below_cursor` (redelivery) and
`dead_at_or_below_cursor` (retained for listing/requeue) are
normal, counted, not corruption. Only well-typed rows join;
invalid subscriptions/deliveries count as `skipped_*`, and
deliveries naming no live subscription count as
`unknown_subscription` (orphan detail stays in 15.3).

## 20.2 Delivery audit (`coordination_delivery_audit`, CLI `deliveries-audit-report`)

Identity/shape only; flag states (18.1), attempts (16.3) and
orphans (15.3) live elsewhere. `invalid_subs` fail the id
rule; `invalid_seqs` are non-integer or < 1. Duplicate
(sub, seq) pairs are impossible under the writer's primary
key, so groups/rows are counted for hand-built or corrupted
tables. Distinct/shared cover valid subs/seqs only; one seq
delivered to many subscriptions is normal.

## 20.3 Tombstone audit (`coordination_tombstone_audit`, CLI `tombstones-audit-report`)

Identity validity only; live overlap/mismatch and digest
validity (18.2) live elsewhere. Event ids, topics,
subscription names and ledger keys are checked against the
id rule per table; `invalid_seqs`/`invalid_cursors` are
non-integer or out of writer range (seq >= 1, cursor >= 0).
Distinct counts cover valid identities only.

Tests: `tests/test_phase20_reports.py` (stale acked/pending,
normal requeued/dead/beyond, unknown/skipped, empty/missing/
CLI/no-names, delivery duplicates, tombstone identity).
