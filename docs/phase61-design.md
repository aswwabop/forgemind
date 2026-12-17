# Phase 61 · Ledger cost+digest+window-seconds, key/tool + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–60. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 60 continued the window-seconds-anchored triples with
the digest pairs. Phase 61.1 completes that family with the
last pair, cost+digest, mirroring 57.3. Phases 61.2/61.3
then start the both-window triples: key and tool each plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`, building on the 51.1
window-start+window-seconds pair. Secondary columns: tool
for 61.1/61.2, state for 61.3, classified only for joined
rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (961 total tokens), so no freegg/OpenMinds
rotation was needed. It confirmed the increments are
consistent and flagged pitfalls adopted in the tests: sum
bucket (not tuple) collisions, strict storage types, cost
zero joining while negative/real/text/blob/NULL cost never
joins, empty text digest joining, zero window_start and
sub-second window_seconds one digit, fractional truncation,
inclusive 366-day boundary, one-NULL invalid while both-NULL
is lifetime, and secondary validity classified only for
joined rows. (Its suggestion that a one-window-column schema
be an error was not adopted: the established convention since
Phase 51 reports such tables `legacy`, all rows lifetime.)

## 61.1 Ledger cost+digest+window-seconds combined-length breadth (`coordination_ledger_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(str(cost))` plus
`len(digest)` (Python characters) plus
`len(str(int(window_seconds)))`. A valid window is finite
numeric `window_start >= 0`, `0 < window_seconds <= 366`
days, strict storage types. Integer-storage cost `>= 0` and
every text-storage digest (including empty/non-hex; shape,
not validity) join; invalid cost, non-text digest, or
invalid window counts once as `invalid_entries` and tool is
never classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime); joined +
lifetime + invalid reconciles to `entries`. Tool validity is
classified only for joined rows; `lengths_with_*` overlap.

## 61.2 Ledger key+window-start+window-seconds combined-length breadth (`coordination_ledger_key_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`, same window/lifetime/legacy
rules as 61.1. Key must follow the writers' id rule with
text storage; invalid key or invalid window counts once as
`invalid_entries` and tool is never classified. Tool
validity is classified only for joined rows.

## 61.3 Ledger tool+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus
`len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`, same window/lifetime/legacy
rules as 61.1. Tool must follow the writers' id rule with
text storage; invalid tool or invalid window counts once as
`invalid_entries` and state is never classified. State
validity (the writers' four states, text storage) is
classified only for joined rows.

Tests: `tests/test_phase61_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment including fractional truncation cases, lifetime/
legacy and one-NULL window rows, zero cost/start and
sub-second one-digit cases, empty digest shape join, invalid
cost/key/tool/digest and strict storage types, inclusive
366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
