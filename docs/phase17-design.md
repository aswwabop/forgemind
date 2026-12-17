# Phase 17 · Lease expiry, ledger windows, sequence span (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–16. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed is `coordination_db_unavailable`). Findings
never fail these reports: exit 0 on a successful read, 2
unable/invalid. Nothing here renews, expires, prunes, or
repairs.

## 17.1 Lease expiry (`coordination_leases`, CLI `leases-report`)

Mutually exclusive categories in precedence order: `invalid`
(non-numeric/non-finite `expires_at`), `released` (owner NULL —
a fencing floor, not a holder, whatever its expiry), `active`
(owner set, expiry > now), `expired` (owner set, expiry <=
now; expiring exactly at now is expired). `now` is captured
once and reported. Active remaining-time buckets are (0,60s],
(60s,1h], (1h,1d], >1d (the last is unreachable through
`LeaseStore`'s TTL cap and only appears for foreign writers);
expired-age buckets are [0,1h), [1h,1d), >=1d. Distinct owners
are counted, never named; token min/max cover integer tokens
only, other storage types count as `invalid_tokens`. An
expired lease is not by itself a failure — takeover is lazy.

## 17.2 Ledger windows (`coordination_windows`, CLI `windows-report`)

`lifetime` rows have NULL `window_start` (a legacy table
without window columns reports all-lifetime with `legacy`
true); `windowed` rows carry a finite numeric start; anything
else is `invalid` and excluded from age buckets. Age is
now − window_start with buckets future (<0, usually writer
clock skew — reported, not corrected), [0,1h), [1h,1d),
[1d,7d), >=7d, each with row count and integer-cost sum.
Non-integer costs count as `invalid_costs` and contribute 0.
Per-state rows/cost/windowed/lifetime fold unknown states into
`other`, keeping output bounded. Retained rows only: pruned
history is gone, so this is not lifetime spend.

## 17.3 Sequence span (`coordination_sequence`, CLI `sequence-report`)

Retained outbox seq min/max, span, `missing_in_span`, and
density (events/span, null when empty). Pruning and
tombstoning remove rows legitimately, so missing-in-span is
observed density, never proof of loss. Tombstone count/span
and tombstones inside the retained span ride along; tombstone
span implies neither contiguity nor completeness. Subscription
cursors are counted before-min / within / at-or-after-max
relative to the retained span (before-min usually just means
pruning passed the cursor). Non-integer seq/cursor storage
counts as invalid.

Tests: `tests/test_phase17_reports.py` (leases
distribution/buckets/boundary/invalid/missing/CLI/no-names,
windows distribution/future/invalid/other-state/legacy/CLI,
sequence span/density/tombstones/cursors/gap/empty/CLI,
read-only mtime).
