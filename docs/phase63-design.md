# Phase 63 · Key/tool/state pairs + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–62. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, window, or length value is
ever emitted.

Phases 61–62 completed the both-window triples (one primary
column plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`). Phase 63 starts the
both-window quadruples with the first three primary pairs:
key+tool, key+state, and tool+state, each plus both window
digit lengths. Secondary columns follow the earlier pair
reports: state for 63.1, tool for 63.2, key for 63.3,
classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (1399 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
each row counted exactly once (joined/lifetime/invalid
reconcile), one-NULL never lifetime, legacy tables without
window columns all lifetime, strict storage types, zero
start and sub-second window_seconds one digit, fractional
truncation, inclusive 366-day boundary, secondary validity
classified only for joined rows, and no value emitted. (Its
suggestion to group by tuple instead of the sum was not
adopted: the established convention since the combined-length
reports is the sum bucket, quadruples may collide.)

## 63.1 Ledger key+tool+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)`
(Python characters) plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. A valid window is finite
numeric `window_start >= 0`, `0 < window_seconds <= 366`
days, strict storage types. Key and tool must follow the
writers' id rule with text storage; invalid key, invalid
tool, or invalid window counts once as `invalid_entries` and
state is never classified. Both window columns NULL is
lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime); joined + lifetime + invalid reconciles to
`entries`. State validity (the writers' four states, text
storage) is classified only for joined rows;
`lengths_with_*` overlap.

## 63.2 Ledger key+state+window-start+window-seconds combined-length breadth (`coordination_ledger_key_state_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-state-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)`
plus both window digit lengths, same window/lifetime/legacy
rules as 63.1. Key must follow the writers' id rule with
text storage; every text-storage state (including
empty/non-writer; shape, not validity) joins. Invalid key,
non-text state, or invalid window counts once as
`invalid_entries` and tool is never classified. Tool
validity is classified only for joined rows.

## 63.3 Ledger tool+state+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_state_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus both window digit lengths, same window/lifetime/legacy
rules as 63.1. Tool must follow the writers' id rule with
text storage; every text-storage state (including
empty/non-writer; shape, not validity) joins. Invalid tool,
non-text state, or invalid window counts once as
`invalid_entries` and key is never classified. Key validity
is classified only for joined rows.

Tests: `tests/test_phase63_reports.py` (breadth and
reconciliation, three-quadruple sum-bucket collision per
increment including fractional truncation cases, lifetime/
legacy and one-NULL window rows, zero start and sub-second
one-digit cases, empty/non-writer state shape joins, invalid
key/tool/state and strict storage types, inclusive 366-day
window boundary and one second past it, secondary-column
overlap and non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).
