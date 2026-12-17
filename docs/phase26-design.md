# Phase 26 · Attempts/cost/token breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–25. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, payloads, or grouped attempt/cost/token values are
emitted — counts only. Category counts reconcile to the rows
examined in every report. Design self-checked via the
Apifuli relay (`gpt-6.3-astra`): define validity by exact
SQLite type (no coercion of text/NULL into numbers), declare
zero subsets as overlapping rather than disjoint, keep
missing-table zeros distinct from partial-schema
unavailable, and never emit the grouped values themselves.

None of the three is covered by an earlier report:
attempts-by-state (22.1) splits only zero vs positive;
cost-by-state (23.1) splits zero vs positive and sums;
state-by-token (23.3) crosses expiry state with token
validity. None groups rows by the exact attempts, cost, or
token value.

## 26.1 Delivery attempts breadth (`coordination_delivery_attempts_breadth`, CLI `delivery-attempts-breadth-report`)

Joined deliveries grouped by exact attempts value, emitting
no value: distinct values, singleton vs multi-delivery
values, deliveries in multi-delivery values, max deliveries
per value, and `zero_attempt_deliveries` — an overlapping
subset of joined, not a disjoint category. The
`values_with_*` counts overlap (one value may carry pending
and acked rows); `values_with_multiple_states` counts
values spanning two or more flag states, requeued being a
subset flag, not a state. A row joins only when well-typed
as in 22.1 (valid sub id, integer seq ≥ 1, integer
attempts ≥ 0, flags in {0,1}); other rows count once as
`skipped_deliveries`, so joined + skipped reconciles to
`deliveries` and singleton + multi reconciles to
`distinct_attempt_values`. Subscription existence is not
checked (that join is 23.2/24.2). A legacy table without
`requeued` reports `legacy` true.

## 26.2 Ledger cost breadth (`coordination_ledger_cost_breadth`, CLI `ledger-cost-breadth-report`)

Joined ledger rows grouped by exact cost value, emitting no
value or sum: distinct costs, singleton vs multi-row costs,
rows in multi-row costs, max rows per cost, and
`zero_cost_rows` — an overlapping subset of joined (zero
cost is legitimate call-count metering, as in 23.1). The
`costs_with_*` counts overlap; `costs_with_multiple_states`
counts costs carrying two or more writer states. A row
joins only with a valid tool id, a known state, and a valid
cost (integer in [0, 10¹²], the 23.1 rule). Rows that
cannot join count once in precedence order: invalid tool
(`skipped_ledger_rows`), then unknown state
(`unknown_state_rows`), then invalid cost
(`invalid_cost_rows`), so joined + skipped + unknown +
invalid reconciles to `ledger_rows` and singleton + multi
reconciles to `distinct_costs`. Window validity is 22.2,
not rechecked; keys and digests are never read.

## 26.3 Lease token breadth (`coordination_lease_token_breadth`, CLI `lease-token-breadth-report`)

Leases grouped by exact token value, emitting no value:
distinct tokens, singleton vs multi-lease tokens, leases in
multi-lease tokens, and max leases per token. Sharing a
token across resources is normal (tokens are per-resource
fencing counters), so this is concentration only, not an
anomaly. A lease joins only with a valid token (integer
≥ 1, the 23.3 rule) whatever its owner or expiry — a
released floor's token still matters — and other rows count
once as `invalid_token_leases`, so joined + invalid
reconciles to `leases` and singleton + multi reconciles to
`distinct_tokens`. The `tokens_with_*` counts overlap by
owner class (valid owner / NULL released floor / invalid
owner, as in 24.3); `tokens_with_multiple_owner_states`
counts tokens spanning two or more classes. Resource and
expiry are never read.

Tests: `tests/test_phase26_reports.py` (breadth and
reconciliation, precedence, legacy, empty/missing/
malformed/partial/CLI/no-names-or-values per increment).
