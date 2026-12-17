# Phase 55 · Ledger key/tool+state+window-start, key+cost+window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–54. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, window, or length
value is ever emitted.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (964 total tokens), so no freegg/OpenMinds
rotation was needed. It confirmed the three increments are
internally consistent — state is deliberately only a
text-shape requirement in 55.1/55.2 but a secondary
four-state validity classification in 55.3 — and flagged
pitfalls adopted in the tests: strict SQLite storage types
checked before any length test (including integral-real and
blob cost, blob key/tool/state), the inclusive 366-day
window-seconds boundary, fractional window-start truncation
toward zero rather than rounding, and secondary validity
classified only for joined rows with overlapping
`lengths_with_*`. Self-checked against Phase 54 rules:
numeric digit length is `len(str(int(window_start)))`
(zero/sub-second is one digit), text length is Python
characters, combined length is a sum-of-lengths bucket
(different triples may collide), invalid rows counted once
in explicit non-joining buckets with the secondary column
never classified, duplicate rows counted as rows.

54.3 started three-way groupings with key+tool+window-start;
55.1–55.3 continue them with the remaining state/cost
triples anchored on window-start.

## 55.1 Ledger key+state+window-start combined-length breadth (`coordination_ledger_key_state_window_start_combined_length_breadth`, CLI `ledger-key-state-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key) + len(state)` (Python
characters) plus `len(str(int(window_start)))`. A valid
window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Key must follow the writers' id rule with text storage and
every text-storage state (including empty; shape, not
validity) joins a valid window; invalid key, non-text
state, or invalid window counts once as `invalid_entries`
and tool is never classified. Both window columns NULL is
lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime); joined + lifetime + invalid reconciles to
`entries`. Tool validity is classified only for joined
rows; `lengths_with_*` overlap.

## 55.2 Ledger tool+state+window-start combined-length breadth (`coordination_ledger_tool_state_window_start_combined_length_breadth`, CLI `ledger-tool-state-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool) + len(state)` plus
`len(str(int(window_start)))`, same window/lifetime/legacy
rules as 55.1. Tool must follow the writers' id rule with
text storage and every text-storage state joins; invalid
tool, non-text state, or invalid window counts once as
`invalid_entries` and key is never classified. Key
validity is classified only for joined rows.

## 55.3 Ledger key+cost+window-start combined-length breadth (`coordination_ledger_key_cost_window_start_combined_length_breadth`, CLI `ledger-key-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key) + len(str(cost))`
plus `len(str(int(window_start)))`, same
window/lifetime/legacy rules as 55.1. Key must follow the
writers' id rule with text storage and cost must be
integer storage `>= 0`; invalid key, invalid cost, or
invalid window counts once as `invalid_entries` and state
is never classified. State validity (the writers' four
states `reserved`/`settled`/`released`/`unknown`, text
storage) is classified only for joined rows.

Tests: `tests/test_phase55_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment, lifetime/legacy and one-NULL window rows,
fractional window-start truncation including the
99.9-collides-only-if-truncated case, empty/non-writer text
state shape joins in 55.1/55.2, invalid key/tool/state/cost
and strict storage types including blob and integral-real
cost, inclusive 366-day window boundary, secondary-column
overlap and non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
