# Phase 70 · Key/tool/state/digest, key/tool/cost/digest, key/state/cost/digest quadruples + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–69. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 69 finished the both-window triples and started the
quadruples with key+tool+state+cost. Phase 70 continues the
quadruples among key/tool/state/cost/digest: 70.1
key+tool+state+digest, 70.2 key+tool+cost+digest, and 70.3
key+state+cost+digest, each plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary columns: cost for 70.1 (integer >= 0), state for
70.2 (text-storage shape, empty valid), tool for 70.3 (id
validity), classified only for joined rows and never part
of the length sum.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (884 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
secondary column excluded from grouping and classified only
for joined rows, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime (kept
consistent with earlier phases), summed-length buckets with
intentional collisions and fractional truncation, and
counts only with no value emitted.

## 70.1 Ledger key+tool+state+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(digest)` (Python characters) plus both
window digit lengths. A valid window is finite numeric
`window_start >= 0`, `0 < window_seconds <= 366` days,
strict storage types. Key/tool must follow the writers' id
rule with text storage; state/digest must be text storage
(empty/non-writer/non-hex joins); invalid grouped column or
invalid window counts once as `invalid_entries` and cost is
never classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime); joined +
lifetime + invalid reconciles to `entries`. Cost validity
(integer storage >= 0) is classified only for joined rows;
`lengths_with_*` overlap.

## 70.2 Ledger key+tool+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(str(cost))` plus `len(digest)` plus both window digit
lengths, same window/lifetime/legacy rules as 70.1. State
shape (text storage, empty valid; non-text invalid) is
classified only for joined rows.

## 70.3 Ledger key+state+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_state_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-state-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)` plus
`len(str(cost))` plus `len(digest)` plus both window digit
lengths, same window/lifetime/legacy rules as 70.1. Tool
validity (the writers' id rule, text storage) is classified
only for joined rows. The remaining quadruple
tool+state+cost+digest and the quintuple are left for a
later phase.

Tests: `tests/test_phase70_reports.py` (breadth and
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
