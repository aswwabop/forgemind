# Phase 64 · Key/tool/state+cost + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–63. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, window, or length
value is ever emitted.

Phase 63 started the both-window quadruples with the
key/tool/state pairs. Phase 64 continues with the cost
quadruples, mirroring 59.1–59.3: 64.1 key+cost, 64.2
tool+cost, and 64.3 state+cost, each plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` and must be integer storage `>= 0` (zero
is one digit). Secondary columns follow 59: state for
64.1/64.2, key for 64.3, classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (1004 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
strict storage types before any conversion (numeric-text,
integral-real, blob, NULL, and negative cost never join),
window validated before `int()` truncation, one-NULL never
lifetime and invalid counted exactly once, secondary
classified only for joined rows, legacy tables without
window columns all lifetime, and counts only with no value
emitted.

## 64.1 Ledger key+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_key_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` (Python characters)
plus `len(str(cost))` plus both window digit lengths. A
valid window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Key must follow the writers' id rule with text storage and
cost must be integer storage `>= 0`; invalid key, invalid
cost, or invalid window counts once as `invalid_entries`
and state is never classified. Both window columns NULL is
lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime); joined + lifetime + invalid reconciles to
`entries`. State validity (the writers' four states, text
storage) is classified only for joined rows;
`lengths_with_*` overlap.

## 64.2 Ledger tool+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus
`len(str(cost))` plus both window digit lengths, same
window/lifetime/legacy rules as 64.1. Tool must follow the
writers' id rule with text storage and cost must be integer
storage `>= 0`; invalid tool, invalid cost, or invalid
window counts once as `invalid_entries` and state is never
classified. State validity is classified only for joined
rows.

## 64.3 Ledger state+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_state_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-state-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(cost))` plus both window digit lengths, same
window/lifetime/legacy rules as 64.1. Every text-storage
state (including empty and non-writer; shape, not validity)
and integer-storage cost `>= 0` join a valid window;
non-text state, invalid cost, or invalid window counts once
as `invalid_entries` and key is never classified. Key
validity is classified only for joined rows.

Tests: `tests/test_phase64_reports.py` (breadth and
reconciliation, three-quadruple sum-bucket collision per
increment including fractional truncation cases, lifetime/
legacy and one-NULL window rows, zero cost/start and
sub-second one-digit cases, empty/non-writer state shape
joins, invalid key/tool/state/cost and strict storage types
including integral-real/text/blob/NULL/negative cost,
inclusive 366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
