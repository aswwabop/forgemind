# Phase 35 · Live cursor/seq/cost digit-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–34. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, names,
topics, tools, cursors, seqs, costs, or lengths are
emitted — counts only. Category counts reconcile to the
rows examined in every report. Design self-checked via
the Apifuli relay (`gpt-6.3-astra`, after 星驰 direct
calls returned `chat_completions_disabled` /
`client_not_allowed`): digit-length histograms complement
exact-value counts, the live outbox population differs
from delivery/tombstone seq reports, exact SQLite storage
types are tested before any value test, invalid grouping
values stay in explicit non-joining buckets with the
secondary column never classified, and duplicate rows are
counted as rows.

None of the three is covered by an earlier report:
subscription cursor breadth (25.2) groups live
subscriptions by exact cursor and subscription
name-length breadth by name length, none by cursor digit
length (34.1 covers subscription tombstones); delivery
seq-digit (32.3) and outbox-tombstone seq-digit (34.2)
cover other populations, none live outbox events; ledger
cost breadth (26.2) groups by exact cost and
key/tool/digest length breadths by text length, none by
cost digit length.

## 35.1 Subscription cursor-digit-length breadth (`coordination_subscription_cursor_digit_length_breadth`, CLI `subscription-cursor-digit-length-breadth-report`)

Live subscriptions grouped by the decimal digit length
of cursor, emitting no name, cursor, or digit length:
distinct digit lengths, singleton vs multi-subscription
digit lengths, subscriptions in multi-subscription digit
lengths, and max subscriptions per digit length. Only
integer-storage cursor ≥ 0 joins (0 is one digit); an
invalid cursor (negative, real storage including 1.0,
numeric-looking text, NULL, blob) counts once as
`invalid_cursor_subscriptions` and its name is never
classified, so joined + invalid reconciles to
`subscriptions`. Duplicate cursors each join. Name
validity (writers' id rule, text storage only) is
classified only for joined rows; the
`digit_lengths_with_*` counts overlap and
`digit_lengths_with_multiple_name_states` counts digit
lengths spanning both classes.

## 35.2 Outbox seq-digit-length breadth (`coordination_outbox_seq_digit_length_breadth`, CLI `outbox-seq-digit-length-breadth-report`)

Live outbox events grouped by the decimal digit length
of seq, emitting no topic, seq, or digit length:
distinct digit lengths, singleton vs multi-event digit
lengths, events in multi-event digit lengths, and max
events per digit length. Only integer-storage seq ≥ 1
joins (seqs are AUTOINCREMENT-born, so 0 does not join);
an invalid seq (0, negative, real storage including 1.0,
numeric-looking text, NULL, blob) counts once as
`invalid_seq_events` and its topic is never classified,
so joined + invalid reconciles to `events`. Duplicate
seqs each join. Topic validity (writers' id rule, text
storage only) is classified only for joined rows; the
`digit_lengths_with_*` counts overlap and
`digit_lengths_with_multiple_topic_states` counts digit
lengths spanning both classes.

## 35.3 Ledger cost-digit-length breadth (`coordination_ledger_cost_digit_length_breadth`, CLI `ledger-cost-digit-length-breadth-report`)

Ledger entries grouped by the decimal digit length of
cost, emitting no tool, cost, or digit length: distinct
digit lengths, singleton vs multi-entry digit lengths,
entries in multi-entry digit lengths, and max entries
per digit length. Only integer-storage cost ≥ 0 joins
(0 is one digit); an invalid cost (negative, real
storage including 1.0, numeric-looking text, NULL, blob)
counts once as `invalid_cost_entries` and its tool is
never classified, so joined + invalid reconciles to
`entries`. Duplicate costs each join. Tool validity
(writers' id rule, text storage only) is classified only
for joined rows; the `digit_lengths_with_*` counts
overlap and `digit_lengths_with_multiple_tool_states`
counts digit lengths spanning both classes.

Tests: `tests/test_phase35_reports.py` (breadth and
reconciliation, invalid precedence, name/topic/tool
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
