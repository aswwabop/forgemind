# Phase 14 · Coordination comparison, lag breakdown, alerts (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on the Phase 13 reports. All open `mode=ro` (missing
file is `coordination_db_missing` and creates nothing; malformed
is `coordination_db_unavailable`, never a silently empty
report). Nothing here transitions, retries, prunes, or repairs
state.

## 14.1 Manifest diff (`coordination_diff`, CLI `diff --other`)

Table-level comparison of two manifests: per known table
`added` / `removed` / `changed` / `unchanged`, row counts on
both sides (null when absent), and `row_delta`. Exit 0 when
identical, 1 when different, 2 when unable to check.

Honest limits: aggregate counts+digests cannot identify which
rows were added, removed, or edited — there is no row-level
detail. Each side is its own snapshot transaction; the pair is
not atomic, so diffing two live DBs does not describe a
simultaneous state. Unknown tables are ignored on both sides,
as in 13.1. A failure on either side fails the whole diff.

## 14.2 Lag breakdown (`coordination_lag`, CLI `lag-report`)

Per subscription, ordered by name, bounded by `--limit`
(1..1000) with explicit `truncated` and totals over every
subscription: `cursor`, `tail`, `behind`
(`max(tail-cursor, 0)` in sequence space), `past_cursor`,
`acked_ahead`, `requeued`, `dead_letters`, `lag`, `unacked`.

`lag` keeps the established definition (past-cursor events plus
requeued dead letters at/below the cursor, counted once) and
therefore includes acked-ahead events. `unacked` is stricter:
past-cursor events neither acked-ahead nor dead-lettered, plus
requeued at/below the cursor. `behind` can differ from both
when sequences have gaps or events were pruned; it is not owed
work. Dead letters are not owed until explicitly requeued.

## 14.3 Threshold alerts (`coordination_alerts`, CLI `alerts`)

Thresholds over the 12.2 health metrics: `--max-dead` and
`--max-unknown` default to 0 (mirroring `attention`);
`--max-lag` and `--max-reserved` are unchecked unless given,
because acceptable values are deployment-specific. A metric
violates when its value is strictly greater than its threshold;
violations carry metric, measured value, and threshold. Exit 0
no violations, 1 violations, 2 unable to check (including
`invalid_threshold`, validated before any file access).

Point-in-time only: no violations now is not proof of health,
and a violation says nothing about cause.

Tests: `tests/test_phase14_reports.py` (diff
identical/changed/same-count/added/removed/missing/redaction/CLI,
lag breakdown/requeue/truncation/cursor-beyond-tail/subset,
alerts defaults/strict-greater/disabled/invalid/CLI).
