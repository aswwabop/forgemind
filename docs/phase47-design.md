# Phase 47 · Tool+digest / event-id+digest / ledger-tombstone key+digest combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–46. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, digest, tool, topic, event id, or length
value is ever emitted; payload is never read.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation):
strict SQLite storage types before any length test, Python
character lengths, combined length is a sum-of-lengths bucket
(different pairs may collide), invalid rows counted once in
explicit non-joining buckets with the secondary column never
classified (secondary validity is an overlapping
classification of joined rows, never a join condition),
duplicate rows counted as rows. Digest is a shape column:
every text-storage digest joins, including empty and
non-hex, matching 31.2/33.2/46.x.

None of the three is covered earlier: tool length, digest
length (31.2), key+tool (38.3), tool+cost, tool+state and
key+digest (46.1) are other groupings; event-id length,
id+topic (38.1), id+seq and topic+payload-digit (46.2)
likewise; ledger-tombstone key length and digest length
likewise. None groups by these sums.

## 47.1 Ledger tool+digest combined-length breadth (`coordination_ledger_tool_digest_combined_length_breadth`, CLI `ledger-tool-digest-combined-length-breadth-report`)

Entries grouped by `len(tool)` plus `len(digest)`. Valid
tool (writers' id rule, text storage) joins with every
text-storage digest; either invalid counts once as
`invalid_entries` and key is never classified, so joined +
invalid reconciles to `entries`. Key validity is classified
only for joined rows; `lengths_with_*` overlap.

## 47.2 Outbox event-id+digest combined-length breadth (`coordination_outbox_event_id_digest_combined_length_breadth`, CLI `outbox-event-id-digest-combined-length-breadth-report`)

Events grouped by `len(event_id)` plus `len(digest)`;
payload is never read. Valid event id joins with every
text-storage digest; either invalid counts once as
`invalid_events` and topic is never classified. Topic
validity is classified only for joined rows.

## 47.3 Ledger-tombstone key+digest combined-length breadth (`coordination_ledger_tombstone_key_digest_combined_length_breadth`, CLI `ledger-tombstone-key-digest-combined-length-breadth-report`)

Tombstones grouped by `len(key)` plus `len(digest)`. Valid
key joins with every text-storage digest; either invalid
counts once as `invalid_tombstones`. The table has no
secondary column, so no overlapping subsets are reported
rather than inventing a classification.

Tests: `tests/test_phase47_reports.py` (breadth and
reconciliation, sum-bucket collision, secondary-column
overlap and non-classification for invalid rows, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
