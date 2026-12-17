# Phase 74 · Quadruples + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–73. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 73 completed the quadruples + window-start family.
Phase 74 starts the quadruples + window-seconds family with
the first three quadruples. The excluded window-start
column's validity is still required but its digit length is
excluded from the sum, proven by same-tuple/same-window-
seconds, different-start-length collision tests. Cost
contributes `len(str(cost))` for integer-storage cost >= 0;
state and digest contribute character length for every
text-storage value, including empty and non-writer/non-hex
(shape, not validity); key and tool must follow the writers'
id rule. Secondary digest/state are classified by
text-storage shape (empty valid); secondary cost by
integer-storage >= 0 validity; only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (486 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls, adopted alongside the
standing ones: strictly read-only report path, group by the
sum of lengths plus `len(str(int(window_seconds)))` (not a
concatenated value or raw seconds representation), require
valid window-start without adding its length, no loose
validity/conversion, classify the fifth column only after
the row joins, counts only. Standing pitfalls also apply:
secondary column excluded from grouping, empty state/digest
joins, invalid ids and negative/non-integer cost rejected,
both-NULL lifetime disjoint from one-NULL/malformed invalid
counted once, legacy schema without window columns all
lifetime, summed-length buckets with intentional collisions
and fractional truncation.

## 74.1 Ledger key+tool+state+cost+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_cost_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(str(cost))` plus window-seconds digit
length only; window-start validity still required, its
length excluded. Digest secondary (text-storage shape, empty
valid), classified only for joined rows; `lengths_with_*`
overlap.

## 74.2 Ledger key+tool+state+digest+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(digest)` plus window-seconds digit
length only; window-start validity still required, its
length excluded. Cost secondary (integer-storage >= 0
validity), classified only for joined rows;
`lengths_with_*` overlap.

## 74.3 Ledger key+tool+cost+digest+window-seconds combined-length breadth (`coordination_ledger_key_tool_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(str(cost))` plus `len(digest)` plus window-seconds
digit length only; window-start validity still required,
its length excluded. State secondary (text-storage shape,
empty valid), classified only for joined rows;
`lengths_with_*` overlap. The remaining two quadruples +
window-seconds variants are left for later phases.

Tests: `tests/test_phase74_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-start-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
invalid grouped columns and strict storage types including
integer/real/blob/NULL, inclusive 366-day window boundary
and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
