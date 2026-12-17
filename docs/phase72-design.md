# Phase 72 · Quintuple + window-seconds, quadruples + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–71. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 71 finished the both-window quadruples and the
quintuple with both window digit lengths (71.2) and with
window-start only (71.3), leaving the quintuple +
window-seconds variant. Phase 72.1 completes the quintuple
window variants, then 72.2/72.3 start the quadruples +
window-start-only family (key+tool+state+cost with digest
secondary, key+tool+state+digest with cost secondary). The
excluded window column's validity is still required but its
digit length is excluded from the sum, proven by
same-tuple/same-included-window, different-excluded-length
collision tests. Cost contributes `len(str(cost))` for
integer-storage cost >= 0; state and digest contribute
character length for every text-storage value, including
empty and non-writer/non-hex (shape, not validity); key and
tool must follow the writers' id rule. Secondary digest is
classified by text-storage shape, secondary cost by
integer-storage >= 0 validity, only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (692 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls, adopted alongside the
standing ones: don't infer windowing from one NULL field,
don't let an invalid excluded window column fall through to
lifetime, don't group on the excluded column, don't coerce
storage types, don't double-count invalid rows, counts only.
Standing pitfalls also apply: secondary column excluded from
grouping and classified only for joined rows, empty
state/digest joins, invalid ids and negative/non-integer
cost rejected, both-NULL lifetime disjoint from
one-NULL/malformed invalid counted once, legacy schema
without window columns all lifetime, summed-length buckets
with intentional collisions and fractional truncation.

## 72.1 Ledger key+tool+state+cost+digest+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by the quintuple lengths plus
`len(str(int(window_seconds)))` only; window-start validity
still required but its digit length excluded. No secondary
column, so no `lengths_with_*` fields. Both window columns
NULL is lifetime, disjoint (legacy table without window
columns reports `legacy`, all rows lifetime); joined +
lifetime + invalid reconciles to `entries`.

## 72.2 Ledger key+tool+state+cost+window-start combined-length breadth (`coordination_ledger_key_tool_state_cost_window_start_combined_length_breadth`, CLI `ledger-key-tool-state-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(str(cost))` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Digest secondary (text-storage shape),
classified only for joined rows; `lengths_with_*` overlap.

## 72.3 Ledger key+tool+state+digest+window-start combined-length breadth (`coordination_ledger_key_tool_state_digest_window_start_combined_length_breadth`, CLI `ledger-key-tool-state-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Cost secondary (integer-storage >= 0
validity), classified only for joined rows;
`lengths_with_*` overlap. Remaining quadruple +
window-start variants are left for later phases.

Tests: `tests/test_phase72_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-window-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
invalid grouped columns and strict storage types including
integer/real/blob/NULL, inclusive 366-day window boundary
and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
