# Phase 24 · Tool/seq/owner breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–23. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, or payloads are emitted — counts only. Category
counts reconcile to the rows examined in every report.
Design reviewed via the Apifuli relay (`gpt-6.3-astra`):
keep strictly additive breadth views, declare overlap vs
precedence explicitly, never emit grouped values.

## 24.1 Ledger tool breadth (`coordination_ledger_tool_breadth`, CLI `ledger-tool-breadth-report`)

Count-only concentration view beside the named usage report
(13.3): distinct valid tools carrying joined rows,
singleton vs multi-row tools, rows in multi-row tools, max
rows per tool, and how many tools carry each writer state.
The `tools_with_*` counts overlap (one tool may hold
reserved and settled rows); `tools_with_multiple_states`
counts tools spanning two or more states. A row joins only
with a valid tool id (writers' id rule, no normalization)
and a known state; non-joining rows count once, invalid
tool (`skipped_ledger_rows`) before unknown state
(`unknown_state_rows`), so joined + unknown + skipped
reconciles to `ledger_rows`. Cost/window validity stays in
18.3/22.2/23.1. Keys and digests are never read.

## 24.2 Delivery seq breadth (`coordination_delivery_seq_breadth`, CLI `delivery-seq-breadth-report`)

Mirror of subscription breadth (23.2), grouping joined
deliveries by the global outbox `seq` across subscriptions
instead of by subscription: one event stuck for many
subscribers vs many events each stuck for one. Joining,
subscription validity/duplicate/skipped counting,
unknown-subscription and skipped deliveries, flag-state
precedence (`acked_and_dead` is its own exclusive state,
as in 18.1/23.2; `seqs_with_requeued` overlaps any state)
and the legacy no-`requeued` flag all follow 23.2, so
joined + unknown + skipped reconciles to `deliveries` and
singleton + multi reconciles to `distinct_seqs`. Whether a
seq still has an outbox event is 21.1, not rechecked.

## 24.3 Lease owner breadth (`coordination_lease_owner_breadth`, CLI `lease-owner-breadth-report`)

Count-only owner concentration beside per-lease expiry
(17.1), audit (19.3) and state/token (23.3): distinct valid
owners, singleton vs multi-lease owners, max leases per
owner, and owners holding active / expired / invalid-expiry
leases (`now` captured once; `owners_with_*` overlap,
`owners_with_multiple_states` spans two or more). Grouping
is by owner, so ownerless rows cannot join: owner NULL is
`released_leases` (the fencing floor, whatever its expiry —
unlike 23.3, where invalid expiry precedes released because
that cross is by state), and a non-NULL owner failing the
id rule is `invalid_owner_leases`. Owned + released +
invalid reconciles to `leases`. Resource and token values
are never read.

Tests: `tests/test_phase24_reports.py` (breadth overlap and
concentration, precedence, legacy/duplicate subscriptions,
released/invalid owners, empty/missing/malformed/CLI/
no-names per increment).
