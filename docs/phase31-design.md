# Phase 31 · Event-id/digest/tombstone-name length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–30. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, topics,
digests, names, or lengths are emitted — counts only.
Category counts reconcile to the rows examined in every
report. Design self-checked via the Apifuli relay
(`gpt-6.3-astra`): exact SQLite storage types before any
value test, invalid grouping values kept in explicit
non-joining buckets, duplicate rows counted as rows, and
the digest report kept a shape report rather than silently
equating text storage with a valid 64-hex digest.

None of the three is covered by an earlier report: topic
breadth (25.1) groups by exact topic and topic-length
breadth (28.3) by topic length, none by event-id length;
key/tool-length breadths (29.2/30.2) group ledger rows by
key or tool length, none by digest length; subscription
name-length breadth (29.3) covers live subscriptions and
tombstone breadth (25.3) groups tombstone identities
across tables, none groups subscription tombstones by
name length.

## 31.1 Outbox event-id-length breadth (`coordination_outbox_event_id_length_breadth`, CLI `outbox-event-id-length-breadth-report`)

Valid-event-id events grouped by exact event-id length in
characters, emitting no id or length: distinct lengths,
singleton vs multi-event lengths, events in multi-event
lengths, and max events per length. An invalid event id
(writers' id rule, text storage only) counts once as
`invalid_event_id_events` and its topic is never
classified; a valid id joins whatever its seq, payload or
digest look like (never read), so joined + invalid
reconciles to `events`. Duplicate ids each join. Topic
validity (writers' id rule, text storage only) is
classified only for joined rows; the `lengths_with_*`
counts overlap and `lengths_with_multiple_topic_states`
counts lengths spanning both classes.

## 31.2 Ledger digest-length breadth (`coordination_ledger_digest_length_breadth`, CLI `ledger-digest-length-breadth-report`)

Ledger rows grouped by exact digest length in characters,
emitting no digest or length: distinct lengths, singleton
vs multi-row lengths, rows in multi-row lengths, and max
rows per length. This is a shape report, not a validity
report: every text-storage digest joins, including the
empty string (length 0) and non-hex or wrong-length text;
a non-text digest (NULL, integer, real, blob) counts once
as `invalid_digest_rows` and its state is never
classified, so joined + invalid reconciles to
`ledger_rows`. Duplicate digests each join. Writer state
is classified only for joined rows, exactly one class per
row by exact text storage: `reserved` / `settled` /
`released` / `unknown` (the writers' own
uncertain-outcome state), and every other value or
storage type as the separate `unknown_state` class, never
merged with writer `unknown`. The `lengths_with_*` counts
overlap; `lengths_with_multiple_states` counts lengths
carrying two or more classes, `unknown_state` included.

## 31.3 Subscription-tombstone name-length breadth (`coordination_subscription_tombstone_name_length_breadth`, CLI `subscription-tombstone-name-length-breadth-report`)

Valid-name subscription tombstones grouped by exact name
length in characters, emitting no name or length:
distinct lengths, singleton vs multi-tombstone lengths,
tombstones in multi-tombstone lengths, and max tombstones
per length. An invalid name counts once as
`invalid_name_tombstones` and its cursor is never
classified, so joined + invalid reconciles to
`tombstones`. Duplicate names each join. Cursor class is
classified only for joined rows, exactly one per row: zero
cursor, positive cursor (integer storage, ≥ 0 split in
two), or invalid cursor (negative, real storage including
1.0, numeric-looking text, NULL, blob). The
`lengths_with_*` counts overlap;
`lengths_with_multiple_cursor_states` counts lengths
carrying two or more classes.

Tests: `tests/test_phase31_reports.py` (breadth and
reconciliation, invalid precedence, topic/state/cursor
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
