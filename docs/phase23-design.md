# Phase 23 · Ledger cost/state, subscription breadth, lease state/token (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–22. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, or payloads are emitted — counts only. Category
counts reconcile to the rows examined in every report.

## 23.1 Ledger cost by state (`coordination_ledger_cost_state`, CLI `ledger-cost-state-report`)

Zero vs positive `cost` crossed with the four writer states,
plus per-state cost sum and maximum over joined rows; usage
sums by tool/state/window are 13.3 and row validity is 18.3.
Writer semantics were verified against `ToolLedger` before
classifying: `reserve` accepts cost 0 (call-count metering
via `max_calls`), and transitions never rewrite cost, so
every cell is legitimate — a released positive-cost row is a
refunded reservation, not spend, and a settled zero-cost row
still consumed a call. Rows that cannot join count once in
precedence order: invalid tool (`skipped_ledger_rows`),
unknown state (`unknown_state_rows`), then non-integer or
out-of-range cost (`invalid_cost_rows`). Keys and digests
are never read.

## 23.2 Subscription delivery breadth (`coordination_subscription_delivery_breadth`, CLI `subscription-breadth-report`)

How many valid subscriptions carry any joined delivery in
each flag state (18.1 precedence) — the count-only breadth
view beside the named lag report (14.2), separating one
stuck subscription from a fleet-wide backlog without naming
either. The `with_*` counts overlap; `with_requeued` is an
overlapping subset, not a fifth state. No joined deliveries
is normal (caught up and pruned, or subscribed at the tail;
acking through the cursor deletes the rows it passes).
Invalid subscription rows count as `skipped_subscriptions`,
extra rows repeating a valid name as
`duplicate_subscription_rows`; malformed deliveries as
`skipped_deliveries` and well-typed deliveries naming no
valid subscription as `unknown_subscription_deliveries`. A
legacy deliveries table without `requeued` reports `legacy`
true.

## 23.3 Lease state by token validity (`coordination_lease_state_token`, CLI `lease-state-token-report`)

Lease state (17.1 precedence: invalid expiry, released,
active, expired; `now` captured once) crossed with token
validity (19.3 alone). A token is valid when it is an
integer >= 1 — the only values the writer stores, since
tokens start at 1 and only increase, even across release.
An invalid token on a released row still matters, because
the released row is the fencing floor; an expired lease
with a valid token is normal lazy takeover, not a failure.
Owner and resource values are never emitted.

Tests: `tests/test_phase23_reports.py` (cost/state cells,
sums, maxima and precedence; breadth overlap, cursor-delete
retention, legacy/duplicate subscriptions; lease state/token
cells and precedence; empty/missing/malformed/CLI/no-names
per increment).
