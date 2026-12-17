# Phase 18 · Delivery states, tombstones, ledger audit (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–17. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed is `coordination_db_unavailable`). Findings
never fail these reports: exit 0 on a successful read, 2
unable/invalid. Nothing here repairs, prunes, or rewrites.
No names, keys, digests, or payloads are emitted — counts only.

## 18.1 Delivery states (`coordination_delivery_states`, CLI `delivery-states-report`)

Mutually exclusive flag-state matrix in precedence order:
`invalid` (dead/acked/requeued not integer 0/1, or attempts
not a non-negative integer), `acked_and_dead` (both flags set
— a contradiction no writer here produces), `dead`, `acked`,
`pending`. `requeued` counts valid rows with the flag set,
split by pending/acked/dead; a legacy deliveries table
without the column reports `legacy` true and zero requeued.
Orphan references stay with coverage-report (15.3) and are
not repeated here.

## 18.2 Tombstone reconciliation (`coordination_tombstones`, CLI `tombstones-report`)

Counts the outbox/subscription/ledger tombstone tables and
how many tombstoned identities are also live — an overlap no
writer here produces, since tombstoning removes the live row.
Overlap metadata mismatches compare only well-typed fields
(event topic/digest/seq, subscription cursor, ledger digest).
Tombstone digests that are not 64-char lowercase hex count as
`invalid_digests`; non-integer tombstone seq/cursor storage
counts as `invalid_values`. Identities are counted, never
named.

## 18.3 Ledger audit (`coordination_ledger_audit`, CLI `ledger-audit-report`)

Row-level validity only; usage totals (13.3) and window ages
(17.2) live elsewhere. States outside
reserved/settled/released/unknown fold into `unknown_states`.
`invalid_costs` are non-integer or outside 0..10^12, the range
`reserve` accepts; `invalid_digests` are not 64-char lowercase
hex; `invalid_windows` counts rows whose window_seconds is
non-numeric, non-finite, or outside (0, 366 days], a set
window_seconds without a finite numeric window_start, or a
window_start set without window_seconds. Legacy tables
without window columns report `legacy` true. A row may count
in several invalid buckets.

Tests: `tests/test_phase18_reports.py` (state matrix/invalid/
legacy/CLI/no-names, tombstone overlaps/mismatches/invalid/
empty/CLI/no-identities, ledger audit states/costs/digests/
windows/legacy/missing/CLI/no-keys).
