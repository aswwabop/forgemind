# Phase 50 · Ledger cost+window-seconds / outbox seq+payload-digit / event-id+payload-digit combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–49. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no cost, window, seq, event id, topic, payload,
or length value is ever emitted; payload content is never
read, only `length(payload)`.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation):
strict SQLite storage types before any length test, numeric
digit length is `len(str(n))` for integer-storage `n >= 0`
(negative, real, and numeric-text values are invalid),
fractional window seconds truncate toward zero via
`int()` (sub-second is one digit), event-id length is
Python characters, combined length is a sum-of-lengths
bucket (different pairs may collide), invalid rows counted
once in explicit non-joining buckets with the secondary
column never classified (secondary validity is an
overlapping classification of joined rows, never a join
condition), duplicate rows counted as rows.

None of the three is covered earlier: cost digit length,
window-seconds digit length (37.2), key+cost (40.2) and
cost+digest (49.1) are other groupings; seq digit length,
payload-length digit length (37.3), id+seq (42.3),
topic+payload-digit (46.2) and seq+digest (49.2) likewise;
event-id length, id+topic, topic+payload-digit (46.2) and
event-id+digest (47.2) likewise. None groups by these sums.

## 50.1 Ledger cost+window-seconds combined-length breadth (`coordination_ledger_cost_window_seconds_combined_length_breadth`, CLI `ledger-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(str(cost))` plus
`len(str(int(window_seconds)))`. Integer-storage
non-negative cost joins only with a valid window (finite
numeric `window_start >= 0`, `0 < window_seconds <= 366`
days, strict storage types). Both window columns NULL is
lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime, cost unclassified); one-NULL, invalid window, or
invalid cost counts once as `invalid_entries` and key is
never classified, so joined + lifetime + invalid
reconciles to `entries`. Key validity is classified only
for joined rows; `lengths_with_*` overlap.

## 50.2 Outbox seq+payload-length-digit combined-length breadth (`coordination_outbox_seq_payload_length_digit_combined_length_breadth`, CLI `outbox-seq-payload-length-digit-combined-length-breadth-report`)

Events grouped by `len(str(seq))` plus the decimal digit
length of the payload byte length; only `length(payload)`
is read, never content, and zero-length payload is one
digit and an overlapping subset (`zero_length_events`).
Integer-storage non-negative seq joins with blob-storage
payload; either invalid counts once as `invalid_events`
and event id is never classified. Event-id validity is
classified only for joined rows.

## 50.3 Outbox event-id+payload-length-digit combined-length breadth (`coordination_outbox_event_id_payload_length_digit_combined_length_breadth`, CLI `outbox-event-id-payload-length-digit-combined-length-breadth-report`)

Events grouped by `len(event_id)` (Python characters) plus
the decimal digit length of the payload byte length, with
the same zero-length subset rule. Valid event id joins
with blob-storage payload; either invalid counts once as
`invalid_events` and topic is never classified. Topic
validity is classified only for joined rows.

Tests: `tests/test_phase50_reports.py` (breadth and
reconciliation, sum-bucket collision, lifetime/legacy and
one-NULL window rows, sub-second window, zero-length
payload subset, negative/real/text numeric and strict
storage types, secondary-column overlap and
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
