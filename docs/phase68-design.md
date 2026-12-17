# Phase 68 · Key+cost+digest, tool+state+cost/digest triples + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–67. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phases 66–67 started the both-window triples (key+tool+state,
key+tool+cost, key+tool+digest, key+state+cost,
key+state+digest). Phase 68 continues: 68.1 key+cost+digest,
68.2 tool+state+cost, and 68.3 tool+state+digest, each plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary columns: tool for 68.1, key for 68.2 and 68.3,
classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (1610 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
typeof/storage checks before numeric bounds (SQLite coercion),
both-NULL lifetime disjoint from mixed-NULL invalid, legacy
schema without window columns all lifetime, secondary-column
validity only for joined rows, zero start and inclusive
366-day boundary, and counts only with no value emitted.

## 68.1 Ledger key+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(str(cost))`
plus `len(digest)` (Python characters) plus both window digit
lengths. A valid window is finite numeric
`window_start >= 0`, `0 < window_seconds <= 366` days,
strict storage types. Key must follow the writers' id rule
with text storage, cost must be integer storage >= 0, and
digest must be text storage (empty/non-hex joins); invalid
key/cost/digest or invalid window counts once as
`invalid_entries` and tool is never classified. Both window
columns NULL is lifetime, a disjoint non-joining class (a
legacy table without window columns reports `legacy` and all
rows lifetime); joined + lifetime + invalid reconciles to
`entries`. Tool validity (the writers' id rule, text
storage) is classified only for joined rows; `lengths_with_*`
overlap.

## 68.2 Ledger tool+state+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_state_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(str(cost))` plus both window digit lengths, same
window/lifetime/legacy rules as 68.1. Tool must follow the
writers' id rule with text storage, state must be text
storage (empty/non-writer joins), and cost must be integer
storage >= 0; invalid tool, non-text state, invalid cost, or
invalid window counts once as `invalid_entries` and key is
never classified. Key validity (the writers' id rule, text
storage) is classified only for joined rows.

## 68.3 Ledger tool+state+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_state_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(digest)` plus both window digit lengths, same
window/lifetime/legacy rules as 68.1. Tool must follow the
writers' id rule with text storage and state/digest must be
text storage (empty/non-writer/non-hex joins); invalid tool,
non-text state/digest, or invalid window counts once as
`invalid_entries` and key is never classified. Key validity
is classified only for joined rows.

Tests: `tests/test_phase68_reports.py` (breadth and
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
