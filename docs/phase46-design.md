# Phase 46 · Key+digest / topic+payload-digit / tombstone topic+digest combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–45. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, digest, tool, topic, payload, event id,
or length value is ever emitted; payload content is never
read, only `length(payload)`.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation): its
ambiguity questions are resolved by the standing conventions —
strict SQLite storage types before any length test, Python
character lengths, combined length is a sum-of-lengths bucket
(different pairs may collide), invalid rows counted once in
explicit non-joining buckets with the secondary column never
classified (secondary validity is an overlapping
classification of joined rows, never a join condition),
duplicate rows counted as rows, zero is one decimal digit.
Digest is a shape column: every text-storage digest joins,
including empty and non-hex, matching 31.2/33.2.

None of the three is covered earlier: key length (29.2),
digest length (31.2), key+tool (38.3), key+cost (40.2) and
key+state (44.2) are other groupings; topic length (28.3),
payload-length digit length (37.3), id+topic (38.1) and
topic+seq (41.3) likewise; tombstone topic length (33.1),
tombstone digest length (34.3), tombstone id+topic (39.1),
tombstone topic+seq (40.3) and tombstone id+seq (43.3)
likewise. None groups by these sums.

## 46.1 Ledger key+digest combined-length breadth (`coordination_ledger_key_digest_combined_length_breadth`, CLI `ledger-key-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(digest)`, emitting no
key, digest, tool, or length. Valid key (writers' id rule,
text storage) joins with every text-storage digest, including
empty and non-hex; either invalid counts once as
`invalid_entries` and tool is never classified, so joined +
invalid reconciles to `entries`. Tool validity is classified
only for joined rows; `lengths_with_*` overlap.

## 46.2 Outbox topic+payload-length-digit combined-length breadth (`coordination_outbox_topic_payload_length_digit_combined_length_breadth`, CLI `outbox-topic-payload-length-digit-combined-length-breadth-report`)

Events grouped by `len(topic)` plus the decimal digit length
of the payload byte length (zero-length payload is one digit
and an overlapping `zero_length_events` subset), emitting no
topic, payload, event id, or length. Valid topic (writers'
id rule, text storage) joins with blob-storage payload; only
`length(payload)` is read. Either invalid counts once as
`invalid_events` and event id is never classified, so joined
+ invalid reconciles to `events`. Event-id validity is
classified only for joined rows; `lengths_with_*` overlap.

## 46.3 Outbox tombstone topic+digest combined-length breadth (`coordination_outbox_tombstone_topic_digest_combined_length_breadth`, CLI `outbox-tombstone-topic-digest-combined-length-breadth-report`)

Tombstones grouped by `len(topic)` plus `len(digest)`,
emitting no topic, digest, event id, or length. Valid topic
(writers' id rule, text storage) joins with every
text-storage digest, including empty and non-hex; either
invalid counts once as `invalid_tombstones` and event id is
never classified, so joined + invalid reconciles to
`tombstones`. Event-id validity is classified only for
joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase46_reports.py` (breadth and
reconciliation, sum-bucket collision, secondary-column
overlap and non-classification for invalid rows, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
