# Phase 66 · Cost+digest pair, key+tool+state/cost triples + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–65. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phases 63–65 covered nine of the ten both-window pairs among
key/tool/state/cost/digest. Phase 66 finishes the pairs and
starts the both-window triples: 66.1 cost+digest, 66.2
key+tool+state, and 66.3 key+tool+cost, each plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; digest and
state contribute character length for every text-storage
value, including empty and non-hex/non-writer (shape, not
validity). Secondary columns: key for 66.1, cost for 66.2,
state for 66.3, classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (1047 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
strict storage types before any conversion, intentional
length-sum collisions sharing one bucket, one-NULL never
lifetime and invalid counted exactly once, secondary
classified only for joined rows, legacy tables without
window columns all lifetime, character (not byte) lengths,
and counts only with no value emitted. Its suggested
secondary `window_class` column was not adopted, to keep the
established secondary-validity shape of Phases 63–65.

## 66.1 Ledger cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(str(cost))` plus
`len(digest)` (Python characters) plus both window digit
lengths. A valid window is finite numeric
`window_start >= 0`, `0 < window_seconds <= 366` days,
strict storage types. Cost must be integer storage >= 0 and
digest text storage; invalid cost, non-text digest, or
invalid window counts once as `invalid_entries` and key is
never classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime); joined +
lifetime + invalid reconciles to `entries`. Key validity
(the writers' id rule, text storage) is classified only for
joined rows; `lengths_with_*` overlap.

## 66.2 Ledger key+tool+state+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus both window digit lengths, same
window/lifetime/legacy rules as 66.1. Key and tool must
follow the writers' id rule with text storage and state must
be text storage (empty/non-writer joins); invalid key/tool,
non-text state, or invalid window counts once as
`invalid_entries` and cost is never classified. Cost
validity (integer storage >= 0) is classified only for
joined rows.

## 66.3 Ledger key+tool+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(str(cost))` plus both window digit lengths, same
window/lifetime/legacy rules as 66.1. Key and tool must
follow the writers' id rule with text storage and cost must
be integer storage >= 0; invalid key/tool/cost or invalid
window counts once as `invalid_entries` and state is never
classified. State validity (the writers' four states, text
storage) is classified only for joined rows.

Tests: `tests/test_phase66_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation cases, lifetime/legacy and
one-NULL window rows, zero cost/start and sub-second
one-digit cases, empty/non-hex digest and empty/non-writer
state shape joins, invalid key/tool/state/cost/digest and
strict storage types including integer/real/blob/NULL,
inclusive 366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
