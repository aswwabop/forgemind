# Phase 59 · Ledger key/tool/state+cost + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–58. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, window, or length
value is ever emitted.

Phase 58 started the window-seconds-anchored triples with
the key/tool/state pairs. Phase 59 continues with the cost
triples, mirroring 55.3/56.1/56.2: 59.1 key+cost, 59.2
tool+cost, 59.3 state+cost, each plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` and must be integer storage `>= 0` (zero
is one digit). The secondary column is state for 59.1/59.2
and key for 59.3, classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (726 total tokens), so no freegg/OpenMinds
rotation was needed. It confirmed the increments are
consistent and flagged pitfalls adopted in the tests:
strict integer cost (integral-real, text, blob, NULL, and
negative cost never join), zero cost, empty/non-writer text
state shape joining in 59.3, one-NULL windows invalid while
both-NULL is lifetime, fractional window-seconds truncation
via `int()` (99.9 contributes two digits), sub-second
windows one digit, the inclusive 366-day boundary, and
secondary validity classified only for joined rows.

## 59.1 Ledger key+cost+window-seconds combined-length breadth (`coordination_ledger_key_cost_window_seconds_combined_length_breadth`, CLI `ledger-key-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` (Python characters)
plus `len(str(cost))` plus `len(str(int(window_seconds)))`.
A valid window is finite numeric `window_start >= 0`,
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

## 59.2 Ledger tool+cost+window-seconds combined-length breadth (`coordination_ledger_tool_cost_window_seconds_combined_length_breadth`, CLI `ledger-tool-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus
`len(str(cost))` plus `len(str(int(window_seconds)))`, same
window/lifetime/legacy rules as 59.1. Tool must follow the
writers' id rule with text storage and cost must be integer
storage `>= 0`; invalid tool, invalid cost, or invalid
window counts once as `invalid_entries` and state is never
classified. State validity is classified only for joined
rows.

## 59.3 Ledger state+cost+window-seconds combined-length breadth (`coordination_ledger_state_cost_window_seconds_combined_length_breadth`, CLI `ledger-state-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(cost))` plus `len(str(int(window_seconds)))`, same
window/lifetime/legacy rules as 59.1. Every text-storage
state (including empty and non-writer; shape, not validity)
and integer-storage cost `>= 0` join a valid window;
non-text state, invalid cost, or invalid window counts once
as `invalid_entries` and key is never classified. Key
validity is classified only for joined rows.

Tests: `tests/test_phase59_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment, lifetime/legacy and one-NULL window rows,
fractional window-seconds truncation including the
99.9-collides-only-if-truncated case, sub-second one-digit
seconds, zero cost, empty/non-writer text state shape
joins, invalid key/tool/state/cost and strict storage types
including integral-real/text/blob/NULL cost, inclusive
366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
