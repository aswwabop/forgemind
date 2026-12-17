# Phase 67 · Key+tool+digest, key+state+cost/digest triples + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–66. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 66 finished the both-window pairs and started the
both-window triples (key+tool+state, key+tool+cost). Phase 67
continues the triples: 67.1 key+tool+digest, 67.2
key+state+cost, and 67.3 key+state+digest, each plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary columns: state for 67.1, tool for 67.2 and 67.3,
classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (1232 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
validate windows and strict storage types before any
conversion, both-NULL lifetime and legacy all-lifetime,
per-report field validation (an invalid secondary or
other-report field never suppresses a joined row), combined
sum bucket with intentional collisions, fractional window
truncation, and counts only with no value emitted.

## 67.1 Ledger key+tool+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(digest)` (Python characters) plus both window digit
lengths. A valid window is finite numeric
`window_start >= 0`, `0 < window_seconds <= 366` days,
strict storage types. Key and tool must follow the writers'
id rule with text storage and digest must be text storage
(empty/non-hex joins); invalid key/tool, non-text digest, or
invalid window counts once as `invalid_entries` and state is
never classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime); joined +
lifetime + invalid reconciles to `entries`. State validity
(the writers' four states, text storage) is classified only
for joined rows; `lengths_with_*` overlap.

## 67.2 Ledger key+state+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_key_state_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-state-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)` plus
`len(str(cost))` plus both window digit lengths, same
window/lifetime/legacy rules as 67.1. Key must follow the
writers' id rule with text storage, state must be text
storage (empty/non-writer joins), and cost must be integer
storage >= 0; invalid key, non-text state, invalid cost, or
invalid window counts once as `invalid_entries` and tool is
never classified. Tool validity (the writers' id rule, text
storage) is classified only for joined rows.

## 67.3 Ledger key+state+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_state_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-state-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)` plus
`len(digest)` plus both window digit lengths, same
window/lifetime/legacy rules as 67.1. Key must follow the
writers' id rule with text storage and state/digest must be
text storage (empty/non-writer/non-hex joins); invalid key,
non-text state/digest, or invalid window counts once as
`invalid_entries` and tool is never classified. Tool
validity is classified only for joined rows.

Tests: `tests/test_phase67_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation cases, lifetime/legacy and
one-NULL window rows, zero cost/start and sub-second
one-digit cases, empty/non-writer state and empty/non-hex
digest shape joins, invalid key/tool/state/cost/digest and
strict storage types including integer/real/blob/NULL,
inclusive 366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
