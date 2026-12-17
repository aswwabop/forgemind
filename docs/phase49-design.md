# Phase 49 · Ledger cost+digest / outbox seq+digest / tombstone seq+digest combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–48. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no cost, seq, digest, key, event id, topic, or
length value is ever emitted; payload is never read.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation):
strict SQLite storage types before any length test, numeric
digit length is `len(str(n))` for integer-storage `n >= 0`
(negative, real, and numeric-text values are invalid),
digest is a shape column (every text-storage value joins,
including empty and non-hex, matching 46.x–48.x), combined
length is a sum-of-lengths bucket (different pairs may
collide), invalid rows counted once in explicit non-joining
buckets with the secondary column never classified
(secondary validity is an overlapping classification of
joined rows, never a join condition), duplicate rows
counted as rows.

None of the three is covered earlier: ledger key+cost
(40.2), tool+cost, state+cost, key+digest (46.1),
tool+digest (47.1) and state+digest (48.1) are other
groupings; outbox id+seq (42.3), topic+seq,
topic+payload-digit (46.2), event-id+digest (47.2) and
topic+digest (48.2) likewise; tombstone id+seq (43.3),
topic+seq, topic+digest (46.3) and event-id+digest (48.3)
likewise. None groups by these sums.

## 49.1 Ledger cost+digest combined-length breadth (`coordination_ledger_cost_digest_combined_length_breadth`, CLI `ledger-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(str(cost))` plus `len(digest)`.
Integer-storage non-negative cost joins with every
text-storage digest; either invalid counts once as
`invalid_entries` and key is never classified, so joined +
invalid reconciles to `entries`. Key validity is classified
only for joined rows; `lengths_with_*` overlap.

## 49.2 Outbox seq+digest combined-length breadth (`coordination_outbox_seq_digest_combined_length_breadth`, CLI `outbox-seq-digest-combined-length-breadth-report`)

Events grouped by `len(str(seq))` plus `len(digest)`;
payload is never read. Integer-storage non-negative seq
joins with every text-storage digest; either invalid counts
once as `invalid_events` and event id is never classified.
Event-id validity is classified only for joined rows.

## 49.3 Outbox-tombstone seq+digest combined-length breadth (`coordination_outbox_tombstone_seq_digest_combined_length_breadth`, CLI `outbox-tombstone-seq-digest-combined-length-breadth-report`)

Tombstones grouped by `len(str(seq))` plus `len(digest)`.
Integer-storage non-negative seq joins with every
text-storage digest; either invalid counts once as
`invalid_tombstones` and topic is never classified. Topic
validity is classified only for joined rows.

Tests: `tests/test_phase49_reports.py` (breadth and
reconciliation, sum-bucket collision, negative/real/text
numeric and strict storage types, secondary-column overlap
and non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
