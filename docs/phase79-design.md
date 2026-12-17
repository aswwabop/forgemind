# Phase 79 · Triples + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–78. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 78 completed all ten triples from
{key, tool, state, cost, digest} plus window-start. Of the
same ten triples plus window-seconds, only key+tool+state
and key+tool+cost existed. Phase 79 adds the next three
(79.1–79.3), leaving five triples + window-seconds for
later phases. The excluded window-start column's validity
is still required but its digit length is excluded from the
sum, proven by same-tuple/same-window-seconds,
different-start-length collision tests. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key must follow the writers' id rule. Tool is
the secondary for all three (key is grouped, tool is not),
classified by the writers' id rule (empty or bad-shape text
is invalid) only for joined rows.

GPT rotation this phase: 星驰 was already known hanging and
freegg's token invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked first and answered on the first
attempt (407 total tokens); no further rotation needed. Its
adopted advice: define length canonically (digit length of
the truncated integer, fractional seconds truncate toward
zero), keep window-start validation separate from its
excluded length, classify the secondary only after joining,
and never conflate NULL/empty/malformed/zero. Standing
pitfalls also apply: secondary column excluded from
grouping, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 79.1 Ledger key+state+cost+window-seconds combined-length breadth (`coordination_ledger_key_state_cost_window_seconds_combined_length_breadth`, CLI `ledger-key-state-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)`
plus `len(str(cost))` plus window-seconds digit length
only; window-start validity still required, its length
excluded. Tool secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

## 79.2 Ledger key+state+digest+window-seconds combined-length breadth (`coordination_ledger_key_state_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-state-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)`
plus `len(digest)` plus window-seconds digit length only;
window-start validity still required, its length excluded.
Tool secondary (writers' id rule), classified only for
joined rows; `lengths_with_*` overlap.

## 79.3 Ledger key+cost+digest+window-seconds combined-length breadth (`coordination_ledger_key_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus
`len(str(cost))` plus `len(digest)` plus window-seconds
digit length only; window-start validity still required,
its length excluded. Tool secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase79_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-start-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary empty/bad-shape tool invalid, invalid grouped
columns and strict storage types including
integer/real/blob/NULL, inclusive 366-day window boundary
and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
