# Phase 56 · Ledger tool/state+cost, key+digest + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–55. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no tool, state, cost, key, digest, window, or
length value is ever emitted.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (400 total tokens), so no freegg/OpenMinds
rotation was needed. Asked to pick the third increment after
the two remaining cost triples, it chose
key+digest+window-start over key+tool+window-seconds and
key+tool+state, as the continuation of the window-anchored
triples adding a distinct integrity field; adopted.
Self-checked against Phase 55 rules: strict SQLite storage
types before any length test (including integral-real and
blob cost, blob tool/state/digest), state and digest are
text-shape requirements only (empty and non-writer/non-hex
text joins), numeric digit length is
`len(str(int(window_start)))` truncating fractional values
toward zero (zero/sub-second is one digit), text length is
Python characters, combined length is a sum-of-lengths bucket
(different triples may collide), invalid rows counted once in
explicit non-joining buckets with the secondary column never
classified, secondary validity classified only for joined rows
with overlapping `lengths_with_*`, duplicate rows counted as
rows, inclusive 366-day window-seconds boundary.

55.1–55.3 continued three-way groupings anchored on
window-start; 56.1/56.2 complete the cost triples among
key/tool/state/cost, and 56.3 starts the digest triples.

## 56.1 Ledger tool+cost+window-start combined-length breadth (`coordination_ledger_tool_cost_window_start_combined_length_breadth`, CLI `ledger-tool-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` (Python characters)
plus `len(str(cost))` plus `len(str(int(window_start)))`. A
valid window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Tool must follow the writers' id rule with text storage and
cost must be integer storage `>= 0`; invalid tool, invalid
cost, or invalid window counts once as `invalid_entries` and
state is never classified. Both window columns NULL is
lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime); joined + lifetime + invalid reconciles to
`entries`. State validity (the writers' four states
`reserved`/`settled`/`released`/`unknown`, text storage) is
classified only for joined rows; `lengths_with_*` overlap.

## 56.2 Ledger state+cost+window-start combined-length breadth (`coordination_ledger_state_cost_window_start_combined_length_breadth`, CLI `ledger-state-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(cost))` plus `len(str(int(window_start)))`, same
window/lifetime/legacy rules as 56.1. Every text-storage
state (including empty; shape, not validity) and
integer-storage cost `>= 0` join a valid window; non-text
state, invalid cost, or invalid window counts once as
`invalid_entries` and key is never classified. Key validity
is classified only for joined rows.

## 56.3 Ledger key+digest+window-start combined-length breadth (`coordination_ledger_key_digest_window_start_combined_length_breadth`, CLI `ledger-key-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key) + len(digest)` plus
`len(str(int(window_start)))`, same window/lifetime/legacy
rules as 56.1. Key must follow the writers' id rule with
text storage and every text-storage digest (including
empty/non-hex; shape, not validity) joins a valid window;
invalid key, non-text digest, or invalid window counts once
as `invalid_entries` and tool is never classified. Tool
validity is classified only for joined rows.

Tests: `tests/test_phase56_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment, lifetime/legacy and one-NULL window rows,
fractional window-start truncation including the
99.9-collides-only-if-truncated case, empty/non-writer text
state and empty/non-hex digest shape joins in 56.2/56.3,
invalid tool/state/key/cost/digest and strict storage types
including blob and integral-real cost, inclusive 366-day
window boundary, secondary-column overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
