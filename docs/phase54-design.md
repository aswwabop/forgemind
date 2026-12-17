# Phase 54 · Ledger state/cost + window-start, key+tool+window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–53. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no state, cost, key, tool, window, or length
value is ever emitted.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered
(518 tokens) proposing an all-fields × window-start
aggregate; that was not adopted because it breaks the
established one-grouping-per-report semantics, so the third
increment is the first three-way combined length instead.
Self-checked against Phase 53 rules: strict SQLite storage
types before any length test, numeric digit length is
`len(str(int(window_start)))` truncating fractional values
toward zero (zero/sub-second is one digit), text length is
Python characters, combined length is a sum-of-lengths
bucket (different pairs/triples may collide), invalid rows
counted once in explicit non-joining buckets with the
secondary column never classified (secondary validity is an
overlapping classification of joined rows, never a join
condition), duplicate rows counted as rows.

54.1/54.2 complete the window-start pairings left open by
Phase 53 (key/tool/digest done there; state/cost now done).
All ledger field pairs and all window pairings are then
covered, so 54.3 starts three-way groupings.

## 54.1 Ledger state+window-start combined-length breadth (`coordination_ledger_state_window_start_combined_length_breadth`, CLI `ledger-state-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` (Python
characters) plus `len(str(int(window_start)))`. A valid
window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Every text-storage state (including empty; shape, not
validity) joins a valid window; non-text state or invalid
window counts once as `invalid_entries` and tool is never
classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime); joined +
lifetime + invalid reconciles to `entries`. Tool validity
is classified only for joined rows; `lengths_with_*`
overlap.

## 54.2 Ledger cost+window-start combined-length breadth (`coordination_ledger_cost_window_start_combined_length_breadth`, CLI `ledger-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(str(cost))` plus
`len(str(int(window_start)))`, same window/lifetime/legacy
rules as 54.1. Cost must be integer storage `>= 0`;
invalid cost or invalid window counts once as
`invalid_entries` and key is never classified. Key
validity is classified only for joined rows.

## 54.3 Ledger key+tool+window-start combined-length breadth (`coordination_ledger_key_tool_window_start_combined_length_breadth`, CLI `ledger-key-tool-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key) + len(tool)` plus
`len(str(int(window_start)))`, same window/lifetime/legacy
rules as 54.1. Key and tool must both follow the writers'
id rule with text storage; invalid key, invalid tool, or
invalid window counts once as `invalid_entries` and state
is never classified. State validity (the writers' four
states `reserved`/`settled`/`released`/`unknown`, text
storage) is classified only for joined rows.

Tests: `tests/test_phase54_reports.py` (breadth and
reconciliation, sum-bucket collision per increment,
lifetime/legacy and one-NULL window rows, fractional
window-start truncation, empty text state shape joins,
invalid cost/state/key/tool and strict storage types,
secondary-column overlap and non-classification for
invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
