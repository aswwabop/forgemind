# Phase 62 · State/cost/digest + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–61. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 61 started the both-window triples with key and tool
plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Phase 62 completes that
family with the remaining three primary columns: state,
cost, and digest. Secondary columns follow the earlier
pair reports: tool for 62.1/62.3, key for 62.2, classified
only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (871 total tokens), so no freegg/OpenMinds
rotation was needed. It flagged that the state join rule
must be explicit and not silently mixed: per the established
convention since the state-anchored reports (52.2/54.1/59.3/
60.3), every text-storage state — including empty and
non-writer values — joins by shape, not validity; the
writers' four states matter only when state is the
secondary column. Its other pitfalls were adopted in the
tests: sum-bucket (not tuple) collisions, strict storage
types, zero cost/start and sub-second window_seconds one
digit, empty digest joining, negative/real/text/blob/NULL
primary values never joining, fractional truncation,
inclusive 366-day boundary, one-NULL invalid while both-NULL
is lifetime, and secondary validity classified only for
joined rows.

## 62.1 Ledger state+window-start+window-seconds combined-length breadth (`coordination_ledger_state_window_start_window_seconds_combined_length_breadth`, CLI `ledger-state-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` (Python characters)
plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. A valid window is finite
numeric `window_start >= 0`, `0 < window_seconds <= 366`
days, strict storage types. Every text-storage state
(including empty/non-writer; shape, not validity) joins;
non-text state or invalid window counts once as
`invalid_entries` and tool is never classified. Both window
columns NULL is lifetime, a disjoint non-joining class (a
legacy table without window columns reports `legacy` and all
rows lifetime); joined + lifetime + invalid reconciles to
`entries`. Tool validity is classified only for joined rows;
`lengths_with_*` overlap.

## 62.2 Ledger cost+window-start+window-seconds combined-length breadth (`coordination_ledger_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-cost-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(str(cost))` plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`, same window/lifetime/legacy
rules as 62.1. Integer-storage cost `>= 0` joins; invalid
cost or invalid window counts once as `invalid_entries` and
key is never classified. Key validity is classified only for
joined rows.

## 62.3 Ledger digest+window-start+window-seconds combined-length breadth (`coordination_ledger_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(digest)` (Python
characters) plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`, same window/lifetime/legacy
rules as 62.1. Every text-storage digest (including
empty/non-hex; shape, not validity) joins; non-text digest
or invalid window counts once as `invalid_entries` and tool
is never classified. Tool validity is classified only for
joined rows.

Tests: `tests/test_phase62_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment including fractional truncation cases, lifetime/
legacy and one-NULL window rows, zero cost/start and
sub-second one-digit cases, empty/non-writer state and empty
digest shape joins, invalid cost/state/digest and strict
storage types, inclusive 366-day window boundary and one
second past it, secondary-column overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).
