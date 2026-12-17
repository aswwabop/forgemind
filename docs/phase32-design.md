# Phase 32 · Tombstone-length / seq-digit-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–31. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, keys,
topics, digests, seqs, or lengths are emitted — counts only.
Category counts reconcile to the rows examined in every
report. Design self-checked via the Apifuli relay
(`gpt-6.3-astra`): exact SQLite storage types before any
value test, invalid grouping values kept in explicit
non-joining buckets with the secondary column never
classified, and duplicate rows counted as rows.

None of the three is covered by an earlier report: outbox
event-id-length breadth (31.1) covers live events and
tombstone breadth (25.3) groups tombstone identities across
tables, none groups outbox tombstones by event-id length;
ledger key-length breadth (29.2) covers live ledger rows,
none groups ledger tombstones by key length; delivery seq
breadth (24.2) groups by exact seq and sub-length breadth
(30.3) by sub length, none by seq digit length.

## 32.1 Outbox-tombstone event-id-length breadth (`coordination_outbox_tombstone_event_id_length_breadth`, CLI `outbox-tombstone-event-id-length-breadth-report`)

Valid-event-id outbox tombstones grouped by exact event-id
length in characters, emitting no id or length: distinct
lengths, singleton vs multi-tombstone lengths, tombstones
in multi-tombstone lengths, and max tombstones per length.
An invalid event id (writers' id rule, text storage only)
counts once as `invalid_event_id_tombstones` and its topic
is never classified, so joined + invalid reconciles to
`tombstones`. Duplicate ids each join. Topic validity
(writers' id rule, text storage only) is classified only
for joined rows; the `lengths_with_*` counts overlap and
`lengths_with_multiple_topic_states` counts lengths
spanning both classes.

## 32.2 Ledger-tombstone key-length breadth (`coordination_ledger_tombstone_key_length_breadth`, CLI `ledger-tombstone-key-length-breadth-report`)

Valid-key ledger tombstones grouped by exact key length in
characters, emitting no key, digest, or length: distinct
lengths, singleton vs multi-tombstone lengths, tombstones
in multi-tombstone lengths, and max tombstones per length.
An invalid key (writers' id rule, text storage only)
counts once as `invalid_key_tombstones` and its digest is
never classified, so joined + invalid reconciles to
`tombstones`. Duplicate keys each join. Digest class is
classified only for joined rows, exactly one per row:
valid digest (text storage, 64-char lowercase hex), other
text digest (text storage, anything else including empty
and uppercase hex), or non-text digest (NULL, integer,
real, blob). The `lengths_with_*` counts overlap;
`lengths_with_multiple_digest_states` counts lengths
carrying two or more classes.

## 32.3 Delivery seq-digit-length breadth (`coordination_delivery_seq_digit_length_breadth`, CLI `delivery-seq-digit-length-breadth-report`)

Deliveries grouped by the decimal digit length of seq,
emitting no seq or digit length: distinct digit lengths,
singleton vs multi-delivery digit lengths, deliveries in
multi-delivery digit lengths, and max deliveries per digit
length. Only integer-storage seq ≥ 0 joins (0 is one
digit); an invalid seq (negative, real storage including
1.0, numeric-looking text, NULL, blob) counts once as
`invalid_seq_deliveries` and its attempts are never
classified, so joined + invalid reconciles to
`deliveries`. Duplicate seqs each join. Attempts class is
classified only for joined rows, exactly one per row: zero
attempts, positive attempts (integer storage, ≥ 0 split in
two), or invalid attempts (negative, real, text, NULL,
blob). The `digit_lengths_with_*` counts overlap;
`digit_lengths_with_multiple_attempt_states` counts digit
lengths carrying two or more classes.

Tests: `tests/test_phase32_reports.py` (breadth and
reconciliation, invalid precedence, topic/digest/attempts
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
