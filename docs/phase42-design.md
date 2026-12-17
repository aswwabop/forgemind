# Phase 42 · Name+cursor / sub+attempts / id+seq combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–41. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no name, sub, event id, cursor, attempts, seq,
digest, or length value is ever emitted.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`,
after 星驰 `/v1/responses` again returned 403
`client_not_allowed`): strict SQLite storage types before any
length/value test, combined length is a sum-of-lengths
bucket (different pairs may collide), invalid rows stay in
explicit non-joining buckets with the secondary column
never classified, duplicate rows counted as rows, lengths
are Python character counts on text that passed the
writers' id rule (ASCII only, so no embedded NUL), and
zero is one decimal digit.

None of the three is covered earlier: name length (29.3)
and cursor digit length (35.1) are other groupings; sub
length (30.3), attempts digit length (36.1) and sub+seq
(39.3) likewise; event-id length (31.1), seq digit length
(35.2), id+topic (38.1) and topic+seq (41.3) likewise.
None groups by these sums.

## 42.1 Subscription name+cursor combined-length breadth (`coordination_subscription_name_cursor_combined_length_breadth`, CLI `subscription-name-cursor-combined-length-breadth-report`)

Subscriptions grouped by `len(name)` plus the decimal digit
length of `cursor` (cursor 0 is one digit), emitting no
name, cursor, or length. Valid name (writers' id rule, text
storage) and integer-storage cursor ≥ 0 join; either
invalid counts once as `invalid_subscriptions`, so joined
+ invalid reconciles to `subscriptions`. The table has no
secondary column to classify.

## 42.2 Delivery sub+attempts combined-length breadth (`coordination_delivery_sub_attempts_combined_length_breadth`, CLI `delivery-sub-attempts-combined-length-breadth-report`)

Deliveries grouped by `len(sub)` plus the decimal digit
length of `attempts` (attempts 0 is one digit), emitting no
sub, attempts, seq, or length. Valid sub (writers' id rule,
text storage) and integer-storage attempts ≥ 0 join; either
invalid counts once as `invalid_deliveries` and seq is
never classified, so joined + invalid reconciles to
`deliveries`. Seq class (integer 0 / integer > 0 / other
including negative, NULL, real, text) is classified only
for joined rows; `lengths_with_*` overlap.

## 42.3 Outbox id+seq combined-length breadth (`coordination_outbox_id_seq_combined_length_breadth`, CLI `outbox-id-seq-combined-length-breadth-report`)

Outbox events grouped by `len(event_id)` plus the decimal
digit length of `seq` (seq 0 is one digit), emitting no
event id, seq, digest, or length. Valid event_id (writers'
id rule, text storage) and integer-storage seq ≥ 0 join;
either invalid counts once as `invalid_events` and digest
is never classified, so joined + invalid reconciles to
`events`. Digest class (valid 64-char lowercase hex /
other text / non-text) is classified only for joined rows;
`lengths_with_*` overlap.

Tests: `tests/test_phase42_reports.py` (breadth and
reconciliation, sum-bucket collision, secondary-column
overlap and non-classification for invalid rows, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
