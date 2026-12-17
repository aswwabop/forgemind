# Phase 34 · Tombstone cursor/seq-digit-length / digest-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–33. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, names,
topics, digests, cursors, seqs, or lengths are emitted —
counts only. Category counts reconcile to the rows examined
in every report. Design self-checked via the Apifuli relay
(`gpt-6.3-astra`, after 星驰 direct calls returned
`client_not_allowed`): the three dimensions are not redundant
with earlier reports, exact SQLite storage types are tested
before any value test, invalid grouping values stay in
explicit non-joining buckets with the secondary column never
classified, digest length is Python length (embedded NUL
counted, unlike SQLite `length()`), and duplicate rows are
counted as rows.

None of the three is covered by an earlier report:
subscription-tombstone name-length breadth (31.3) groups
those tombstones by name length and subscription cursor
breadth (25.2) groups live subscriptions by exact cursor,
none by tombstone cursor digit length; outbox-tombstone
event-id/topic-length breadths (32.1/33.1) group those
tombstones by id or topic length and delivery seq-digit
breadth (32.3) covers deliveries, none by tombstone seq
digit length; ledger-tombstone digest-length breadth
(33.2) covers ledger tombstones, none groups outbox
tombstones by digest length. There is no delivery
tombstone table in the schema, so no such report is
invented. With 34.2/34.3 every `outbox_tombstones` column
(event_id, topic, digest, seq) has a length/digit breadth.

## 34.1 Subscription-tombstone cursor-digit-length breadth (`coordination_subscription_tombstone_cursor_digit_length_breadth`, CLI `subscription-tombstone-cursor-digit-length-breadth-report`)

Subscription tombstones grouped by the decimal digit
length of cursor, emitting no name, cursor, or digit
length: distinct digit lengths, singleton vs
multi-tombstone digit lengths, tombstones in
multi-tombstone digit lengths, and max tombstones per
digit length. Only integer-storage cursor ≥ 0 joins
(0 is one digit, matching the tombstone audit rule); an
invalid cursor (negative, real storage including 1.0,
numeric-looking text, NULL, blob) counts once as
`invalid_cursor_tombstones` and its name is never
classified, so joined + invalid reconciles to
`tombstones`. Duplicate cursors each join. Name validity
(writers' id rule, text storage only) is classified only
for joined rows; the `digit_lengths_with_*` counts
overlap and `digit_lengths_with_multiple_name_states`
counts digit lengths spanning both classes.

## 34.2 Outbox-tombstone seq-digit-length breadth (`coordination_outbox_tombstone_seq_digit_length_breadth`, CLI `outbox-tombstone-seq-digit-length-breadth-report`)

Outbox tombstones grouped by the decimal digit length of
seq, emitting no id, seq, or digit length: distinct
digit lengths, singleton vs multi-tombstone digit
lengths, tombstones in multi-tombstone digit lengths,
and max tombstones per digit length. Only
integer-storage seq ≥ 1 joins (seqs are
AUTOINCREMENT-born and the tombstone audit treats
seq < 1 as invalid, so 0 does not join here, unlike
delivery seq in 32.3); an invalid seq (0, negative,
real storage including 1.0, numeric-looking text, NULL,
blob) counts once as `invalid_seq_tombstones` and its
event id is never classified, so joined + invalid
reconciles to `tombstones`. Duplicate seqs each join.
Event-id validity (writers' id rule, text storage only)
is classified only for joined rows; the
`digit_lengths_with_*` counts overlap and
`digit_lengths_with_multiple_event_id_states` counts
digit lengths spanning both classes.

## 34.3 Outbox-tombstone digest-length breadth (`coordination_outbox_tombstone_digest_length_breadth`, CLI `outbox-tombstone-digest-length-breadth-report`)

Outbox tombstones grouped by exact digest length in
characters (Python length, embedded NUL counted),
emitting no digest, topic, or length: distinct lengths,
singleton vs multi-tombstone lengths, tombstones in
multi-tombstone lengths, and max tombstones per length.
Shape report: every text-storage digest joins, including
empty and non-hex; a non-text digest (NULL, integer,
real, blob) counts once as `invalid_digest_tombstones`
and its topic is never classified, so joined + invalid
reconciles to `tombstones`. Duplicate digests each join.
Topic validity (writers' id rule, text storage only) is
classified only for joined rows; the `lengths_with_*`
counts overlap and `lengths_with_multiple_topic_states`
counts lengths spanning both classes.

Tests: `tests/test_phase34_reports.py` (breadth and
reconciliation, invalid precedence, name/event-id/topic
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
