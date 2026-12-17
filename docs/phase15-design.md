# Phase 15 · Schema, retention dry-run, coverage (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–14. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed is `coordination_db_unavailable`). Nothing
here migrates, prunes, repairs, or cleans up.

## 15.1 Schema compatibility (`coordination_schema`, CLI `schema-report`)

Each known table is compared with the structural contract
(columns type/pk/notnull/default, expected indexes):
`compatible`, `incompatible` (a present table mismatches), or
`unknown` (no known table at all — never silently compatible).
Absent known tables are a valid subset. Optional legacy
columns absent (`deliveries.requeued`, ledger window columns)
are listed as `legacy_absent` and do not break compatibility;
extra columns/indexes and unknown tables are reported but
alone do not fail. Exit 0 compatible, 1 incompatible/unknown,
2 unable to check. Declared structure only: row invariants
remain `verify`'s job, and compatibility does not prove
migration safety or future-writer acceptance.

## 15.2 Retention dry-run (`coordination_retention`, CLI `retention-report`)

Candidate counts only, deletes nothing, no ids. Outbox
eligibility is the exact `Outbox.prune` predicate; cursor-
passed events held by an unacked delivery are `outbox_blocked`.
Ledger eligibility needs an explicit `--ledger-before` cutoff
(no horizon is invented; without one it is null) and then is
the exact `ToolLedger.prune` predicate — reserved, unknown,
and lifetime rows are never eligible. Expired/inactive lease
counts and tombstone counts (retained by design, never
candidates) round out the report. A dry run is a snapshot, not
a lock, and eligibility does not decide whether pruning is
acceptable for future from-beginning subscriptions or key
replay after the horizon.

## 15.3 Coverage / orphans (`coordination_coverage`, CLI `coverage-report`)

Subscriptions consume every topic (no topic binding in this
design), so topics are covered exactly when a subscription
exists; with none, all topics are uncovered. Orphan deliveries
(absent subscription or absent event seq) are diagnostic only —
retention or a dropped subscription can leave them
legitimately — never a cleanup instruction. Idle subscriptions
(no delivery rows) may simply be caught up. Lists are bounded
by `--limit` with explicit `truncated`; totals cover
everything. Exit 0 covered with no orphans, 1 findings,
2 unable to check.

Tests: `tests/test_phase15_reports.py` (schema
compatible/unknown/mismatch/legacy/missing/CLI, retention
prune-parity/blocked/ledger-cutoff/leases/invalid/CLI,
coverage covered/uncovered/orphans/truncation/CLI).
