# Phase 48 · State+digest / topic+digest / tombstone event-id+digest combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–47. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, digest, state, topic, event id, or length
value is ever emitted; payload is never read.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation):
strict SQLite storage types before any length test, Python
character lengths (full string, not SQLite `length()`),
combined length is a sum-of-lengths bucket (different pairs
may collide), invalid rows counted once in explicit
non-joining buckets with the secondary column never
classified (secondary validity is an overlapping
classification of joined rows, never a join condition),
duplicate rows counted as rows. State and digest are shape
columns: every text-storage value joins, including empty
and non-hex, matching 45.2/46.x/47.x.

None of the three is covered earlier: state length, digest
length (31.2), key+digest (46.1), tool+digest (47.1),
tool+state (45.2) and state+cost are other groupings; topic
length, id+topic (38.1), topic+seq, topic+payload-digit
(46.2) and event-id+digest (47.2) likewise; tombstone
id+topic, id+seq, topic+seq and topic+digest (46.3)
likewise. None groups by these sums.

## 48.1 Ledger state+digest combined-length breadth (`coordination_ledger_state_digest_combined_length_breadth`, CLI `ledger-state-digest-combined-length-breadth-report`)

Entries grouped by `len(state)` plus `len(digest)`. Every
text-storage state joins with every text-storage digest;
either non-text counts once as `invalid_entries` and key is
never classified, so joined + invalid reconciles to
`entries`. Key validity is classified only for joined rows;
`lengths_with_*` overlap.

## 48.2 Outbox topic+digest combined-length breadth (`coordination_outbox_topic_digest_combined_length_breadth`, CLI `outbox-topic-digest-combined-length-breadth-report`)

Events grouped by `len(topic)` plus `len(digest)`; payload
is never read. Valid topic joins with every text-storage
digest; either invalid counts once as `invalid_events` and
event id is never classified. Event-id validity is
classified only for joined rows.

## 48.3 Outbox-tombstone event-id+digest combined-length breadth (`coordination_outbox_tombstone_event_id_digest_combined_length_breadth`, CLI `outbox-tombstone-event-id-digest-combined-length-breadth-report`)

Tombstones grouped by `len(event_id)` plus `len(digest)`.
Valid event id joins with every text-storage digest; either
invalid counts once as `invalid_tombstones` and topic is
never classified. Topic validity is classified only for
joined rows.

Tests: `tests/test_phase48_reports.py` (breadth and
reconciliation, sum-bucket collision, shape-only state,
secondary-column overlap and non-classification for invalid
rows, strict storage types, empty/missing/malformed/partial/
CLI/no-values per increment).
