# Phase 16 · Capacity, sizes, attempts (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–15. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed is `coordination_db_unavailable`). Nothing
here vacuums, prunes, repairs, or cleans up. (Integrity and
semantic invariants are already `verify`'s job, Phase 12.4;
Phase 16 deliberately does not duplicate them.)

## 16.1 Capacity (`coordination_capacity`, CLI `capacity-report`)

Page size/count and freelist pages from PRAGMAs inside the
snapshot, with derived allocated/free/used bytes and
`free_ratio`. Freelist space is reusable by this DB, not
filesystem-free space and not returned to the OS without
VACUUM/auto_vacuum. Per-known-table allocated bytes come from
`dbstat` when the SQLite build provides it (table pages plus
its indexes, attributed via `sqlite_master.tbl_name`);
allocated space is not row/payload size. Without dbstat the
per-table figures are null and `dbstat_available` is false —
the rest of the report still stands. `other_allocated_bytes`
covers sqlite-internal and unknown tables/indexes. Journal
mode, auto_vacuum, encoding, and user_version ride along.
`file_bytes` and `-wal`/`-shm`/`-journal` sidecar sizes are
filesystem observations beside the snapshot and need not
reconcile exactly under concurrent writers. Exit 0, or 1 when
an explicitly supplied `--max-free-ratio` (0..1, equal is not
over) is exceeded — no threshold is invented; 2 unable to
check / invalid threshold (refused before any file access).

## 16.2 Payload sizes (`coordination_sizes`, CLI `sizes-report`)

Distribution of `length(payload)` over retained outbox rows:
count, total, min/max/mean (mean/min/max are null with no
events, never a fake zero), fixed-edge buckets
(0/64/256/1K/4K/16K/64K+, lower-inclusive) so reports stay
comparable across snapshots, and per-topic aggregates ordered
by payload bytes descending, bounded by `--limit` with
explicit `truncated`; totals cover everything. Pruned or
tombstoned events carry no payload and are excluded — this is
what is stored now, not what flowed through. No payload,
event id, or digest is carried. Exit 0, 2 unable/invalid.

## 16.3 Delivery attempts (`coordination_attempts`, CLI `attempts-report`)

One bucket per distinct `attempts` value among retained
delivery rows, with dead/acked/requeued counts per bucket and
overall (`pending` is dead=0 and acked=0, so a corrupt
dead+acked row is neither pending nor double-counted).
Legacy tables without `requeued` report 0. Acked rows the
cursor passed are deleted, so this is the retained residue,
not lifetime history, and a high-attempt bucket is not by
itself a failure verdict (max_attempts is consumer
configuration, not stored in the DB). Buckets are bounded by
`--limit`, lowest attempts first, with explicit `truncated`;
totals cover everything. Exit 0, 2 unable/invalid.

Tests: `tests/test_phase16_reports.py` (capacity
arithmetic/dbstat/freelist/threshold-edge/invalid/missing/
malformed/CLI, sizes buckets-edges/empty/truncation/CLI,
attempts distribution/legacy/empty/truncation/CLI/read-only).
