# Phase 13 · Coordination operator reports (unreleased)

Read-only reporting increments on the Phase 11 coordination DB.
All three open `mode=ro` (a missing file is
`coordination_db_missing` and creates nothing; a malformed table
is `coordination_db_unavailable`, never a silently empty report)
and read inside one snapshot transaction, so every number in a
report describes the same instant even while writers commit.
Absent store tables are a valid subset. Nothing here transitions,
retries, prunes, or repairs state, and no report proves anything
about external side effects.

## 13.1 Redacted manifest (`coordination_manifest`, CLI `manifest`)

Per known table: row count and a SHA-256 digest over its rows in
deterministic (all-columns) order with type-tagged values, plus a
whole-manifest digest over the per-table entries and the file
size. No ids, payloads, keys, owners, or topics are carried, and
unknown tables are ignored rather than hashed into the report.
Scanning is bounded at 1,000,000 rows per table
(`report_too_large`, no partial manifest).

Honest limit: a digest proves two snapshots match; it is **not
anonymization**. Equality across manifests is visible, and
low-entropy rows can be guessed against a digest. Treat
manifests as operator data, like a backup inventory.

## 13.2 Topic statistics (`coordination_topics`, CLI `topics`)

Per-topic event counts with dead-letter and retained-acked
delivery counts (acked rows the cursor has passed are already
deleted by cursor advance, so `acked_deliveries` counts only
acked-ahead rows still retained). Bounded by `--limit`
(1..1000, `invalid_limit`); truncation is explicit
(`truncated: true`) and `total_topics`/`total_events` always
cover every row. Topic names are operator-chosen labels, but
counts reveal activity — operator data, not a public metric.

## 13.3 Usage report (`coordination_usage`, CLI `usage`)

Ledger aggregates grouped by tool/state/window length: row
count, total cost, and distinct window buckets (0 for lifetime
rows; pre-11.4 ledgers without window columns report as
lifetime). No keys or request digests. `reserved` cost is
charged-unresolved, not proof of active execution; `unknown`
still awaits explicit reconcile (11.10). Bounded and
truncation-explicit like 13.2, with grand totals over all rows.

## 13.4 Combined snapshot (`coordination_snapshot`, CLI `snapshot`)

Manifest, topics, and usage read inside one snapshot transaction,
so cross-section totals describe the same instant. Any section
failing (including `report_too_large`) fails the whole report; no
partial bundle is returned.

Tests: `tests/test_phase13_reports.py` (manifest stability/
redaction/change/subset/malformed/CLI, topic aggregates/
truncation/limits, usage groups/windowed/pre-window/truncation).
