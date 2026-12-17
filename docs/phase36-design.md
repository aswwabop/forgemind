# Phase 36 · Attempts-digit / live digest / state length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–35. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, names,
topics, tools, states, digests, attempts, or lengths are
emitted — counts only. Category counts reconcile to the
rows examined in every report. Design self-checked via
the Apifuli relay (`gpt-6.3-astra`, after 星驰 direct
calls returned `client_not_allowed`): strict SQLite
storage types are tested before any value test, invalid
grouping values stay in explicit non-joining buckets with
the secondary column never classified, and duplicate rows
are counted as rows. (A proposed ledger-tombstone
digest-length increment was dropped on local check:
33.2 already covers that population; 36.3 covers ledger
state length instead.)

None of the three is covered by an earlier report:
delivery attempts breadth groups deliveries by exact
attempts and delivery seq-digit breadth (32.3) by seq
digit length, none by attempts digit length; ledger
digest-length (31.2) and tombstone digest-length
(33.2/34.3) cover other populations, none live outbox
events; state-classifying reports group ledger entries
by known state, none by state length.

## 36.1 Delivery attempts-digit-length breadth (`coordination_delivery_attempts_digit_length_breadth`, CLI `delivery-attempts-digit-length-breadth-report`)

Deliveries grouped by the decimal digit length of
attempts, emitting no sub, attempts, or digit length:
distinct digit lengths, singleton vs multi-delivery
digit lengths, deliveries in multi-delivery digit
lengths, and max deliveries per digit length. Only
integer-storage attempts ≥ 0 joins (0 is one digit); an
invalid attempts (negative, real storage including 1.0,
numeric-looking text, NULL, blob) counts once as
`invalid_attempts_deliveries` and its sub is never
classified, so joined + invalid reconciles to
`deliveries`. Duplicate attempts each join. Sub validity
(writers' id rule, text storage only) is classified only
for joined rows; the `digit_lengths_with_*` counts
overlap and `digit_lengths_with_multiple_sub_states`
counts digit lengths spanning both classes.

## 36.2 Outbox digest-length breadth (`coordination_outbox_digest_length_breadth`, CLI `outbox-digest-length-breadth-report`)

Live outbox events grouped by the character length of
digest, emitting no topic, digest, or length: distinct
lengths, singleton vs multi-event lengths, events in
multi-event lengths, and max events per length. Shape
report: every text-storage digest joins, including the
empty string (length 0) and non-hex text; a non-text
digest (NULL, integer, real, blob) counts once as
`invalid_digest_events` and its topic is never
classified, so joined + invalid reconciles to `events`.
Duplicate digests each join. Topic validity (writers'
id rule, text storage only) is classified only for
joined rows; the `lengths_with_*` counts overlap and
`lengths_with_multiple_topic_states` counts lengths
spanning both classes.

## 36.3 Ledger state-length breadth (`coordination_ledger_state_length_breadth`, CLI `ledger-state-length-breadth-report`)

Ledger entries grouped by the character length of
state, emitting no tool, state, or length: distinct
lengths, singleton vs multi-entry lengths, entries in
multi-entry lengths, and max entries per length. Shape
report: every text-storage state joins, including the
empty string (length 0) and unknown text; a non-text
state (NULL, integer, real, blob) counts once as
`invalid_state_entries` and its tool is never
classified, so joined + invalid reconciles to
`entries`. Duplicate states each join. Tool validity
(writers' id rule, text storage only) is classified only
for joined rows; the `lengths_with_*` counts overlap and
`lengths_with_multiple_tool_states` counts lengths
spanning both classes.

Tests: `tests/test_phase36_reports.py` (breadth and
reconciliation, invalid precedence, sub/topic/tool
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
