# Phase 33 · Tombstone secondary-length / token-digit-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–32. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, topics,
keys, digests, owners, tokens, or lengths are emitted —
counts only. Category counts reconcile to the rows examined
in every report. Design self-checked via the Apifuli relay
(`gpt-6.3-astra`): exact SQLite storage types before any
value test, invalid grouping values kept in explicit
non-joining buckets with the secondary column never
classified, token digit length computed without floating
point, and duplicate rows counted as rows.

None of the three is covered by an earlier report: outbox
topic-length breadth (28.3) covers live events and tombstone
event-id-length breadth (32.1) groups tombstones by event-id
length, none groups outbox tombstones by topic length;
ledger digest-length breadth (31.2) covers live ledger rows
and tombstone key-length breadth (32.2) groups tombstones by
key length, none groups ledger tombstones by digest length;
lease token breadth (26.3) groups by exact token and
owner-length breadth (30.1) by owner length, none by token
digit length.

## 33.1 Outbox-tombstone topic-length breadth (`coordination_outbox_tombstone_topic_length_breadth`, CLI `outbox-tombstone-topic-length-breadth-report`)

Valid-topic outbox tombstones grouped by exact topic length
in characters, emitting no topic or length: distinct
lengths, singleton vs multi-tombstone lengths, tombstones
in multi-tombstone lengths, and max tombstones per length.
An invalid topic (writers' id rule, text storage only)
counts once as `invalid_topic_tombstones` and its event id
is never classified, so joined + invalid reconciles to
`tombstones`. Duplicate topics each join. Event-id validity
(writers' id rule, text storage only) is classified only
for joined rows; the `lengths_with_*` counts overlap and
`lengths_with_multiple_event_id_states` counts lengths
spanning both classes.

## 33.2 Ledger-tombstone digest-length breadth (`coordination_ledger_tombstone_digest_length_breadth`, CLI `ledger-tombstone-digest-length-breadth-report`)

Ledger tombstones grouped by exact digest length in
characters (Python length, embedded NUL counted), emitting
no digest, key, or length: distinct lengths, singleton vs
multi-tombstone lengths, tombstones in multi-tombstone
lengths, and max tombstones per length. Shape report:
every text-storage digest joins, including empty and
non-hex; a non-text digest (NULL, integer, real, blob)
counts once as `invalid_digest_tombstones` and its key is
never classified, so joined + invalid reconciles to
`tombstones`. Duplicate digests each join. Key validity
(writers' id rule, text storage only) is classified only
for joined rows; the `lengths_with_*` counts overlap and
`lengths_with_multiple_key_states` counts lengths spanning
both classes.

## 33.3 Lease token-digit-length breadth (`coordination_lease_token_digit_length_breadth`, CLI `lease-token-digit-length-breadth-report`)

Leases grouped by the decimal digit length of token,
emitting no token or digit length: distinct digit lengths,
singleton vs multi-lease digit lengths, leases in
multi-lease digit lengths, and max leases per digit length.
Only integer-storage token ≥ 1 joins (writers' fencing
tokens start at 1); an invalid token (0, negative, real
storage including 1.0, numeric-looking text, NULL, blob)
counts once as `invalid_token_leases` and its owner is
never classified, so joined + invalid reconciles to
`leases`. Duplicate tokens each join. Owner class is
classified only for joined rows, exactly one per row:
owned (valid id, text storage only), released (NULL owner
floor), or invalid owner. The `digit_lengths_with_*`
counts overlap; `digit_lengths_with_multiple_owner_states`
counts digit lengths carrying two or more classes.

Tests: `tests/test_phase33_reports.py` (breadth and
reconciliation, invalid precedence, event-id/key/owner
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
