# Phase 58 · Ledger key/tool/state pairs + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–57. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, window, or length value is
ever emitted.

Phases 54–57 completed all ten ledger pair triples anchored
on window-start digit length. Phase 58 starts the same
triples anchored on window-seconds digit length instead,
mirroring 54.3/55.1/55.2: 58.1 key+tool, 58.2 key+state,
58.3 tool+state, each plus `len(str(int(window_seconds)))`.
The secondary column is the remaining member of the
key/tool/state trio, classified only for joined rows:
58.1 classifies state, 58.2 tool, 58.3 key.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (894 total tokens), so no freegg/OpenMinds
rotation was needed. It confirmed the secondary rotation is
consistent and flagged pitfalls adopted in the tests:
fractional seconds truncate via `int()` (99.9 contributes
two digits, not three), sub-second windows contribute one
digit, the inclusive 366-day boundary, sum-bucket
collisions, strict SQLite storage types (blob key/tool/state
never join), and secondary validity classified only for
joined rows. One GPT suggestion was rejected against the
established rules: one-NULL windows are invalid, not
lifetime — only both-NULL is lifetime.

## 58.1 Ledger key+tool+window-seconds combined-length breadth (`coordination_ledger_key_tool_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key) + len(tool)` (Python
characters) plus `len(str(int(window_seconds)))`. A valid
window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Key and tool must follow the writers' id rule with text
storage; invalid key, invalid tool, or invalid window
counts once as `invalid_entries` and state is never
classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime);
joined + lifetime + invalid reconciles to `entries`. State
validity (the writers' four states, text storage) is
classified only for joined rows; `lengths_with_*` overlap.

## 58.2 Ledger key+state+window-seconds combined-length breadth (`coordination_ledger_key_state_window_seconds_combined_length_breadth`, CLI `ledger-key-state-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key) + len(state)` plus
`len(str(int(window_seconds)))`, same window/lifetime/legacy
rules as 58.1. Valid key (writers' id rule) and every
text-storage state (including empty and non-writer; shape,
not validity) join a valid window; invalid key, non-text
state, or invalid window counts once as `invalid_entries`
and tool is never classified. Tool validity is classified
only for joined rows.

## 58.3 Ledger tool+state+window-seconds combined-length breadth (`coordination_ledger_tool_state_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool) + len(state)` plus
`len(str(int(window_seconds)))`, same window/lifetime/legacy
rules as 58.1. Valid tool (writers' id rule) and every
text-storage state (including empty and non-writer; shape,
not validity) join a valid window; invalid tool, non-text
state, or invalid window counts once as `invalid_entries`
and key is never classified. Key validity is classified
only for joined rows.

Tests: `tests/test_phase58_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment, lifetime/legacy and one-NULL window rows,
fractional window-seconds truncation including the
99.9-collides-only-if-truncated case, sub-second one-digit
seconds, empty/non-writer text state shape joins, invalid
key/tool/state and strict storage types including blob,
inclusive 366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
