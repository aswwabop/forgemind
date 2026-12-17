# Phase 69 · Tool/state+cost+digest triples, key+tool+state+cost quadruple + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–68. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phases 66–68 covered eight of the ten both-window triples
among key/tool/state/cost/digest. Phase 69 finishes the
triples and starts the quadruples: 69.1 tool+cost+digest,
69.2 state+cost+digest, and 69.3 key+tool+state+cost, each
plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary columns: key for 69.1 and 69.2 (id validity),
digest for 69.3 (text-storage shape, empty valid),
classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (854 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
empty text valid but NULL/non-text state/digest invalid,
negative/fractional/non-integer cost rejected with zero and
large-integer digit lengths, both-NULL lifetime disjoint
from one-NULL/malformed invalid counted once, legacy schema
without window columns all lifetime, summed-length buckets
with intentional collisions and fractional truncation,
secondary validity only for joined rows, and counts only
with no value emitted.

## 69.1 Ledger tool+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(str(cost))`
plus `len(digest)` (Python characters) plus both window digit
lengths. A valid window is finite numeric
`window_start >= 0`, `0 < window_seconds <= 366` days,
strict storage types. Tool must follow the writers' id rule
with text storage, cost must be integer storage >= 0, and
digest must be text storage (empty/non-hex joins); invalid
tool/cost/digest or invalid window counts once as
`invalid_entries` and key is never classified. Both window
columns NULL is lifetime, a disjoint non-joining class (a
legacy table without window columns reports `legacy` and all
rows lifetime); joined + lifetime + invalid reconciles to
`entries`. Key validity (the writers' id rule, text storage)
is classified only for joined rows; `lengths_with_*` overlap.

## 69.2 Ledger state+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_state_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-state-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(cost))` plus `len(digest)` plus both window digit
lengths, same window/lifetime/legacy rules as 69.1. State
and digest must be text storage (empty/non-writer/non-hex
joins) and cost must be integer storage >= 0; non-text
state/digest, invalid cost, or invalid window counts once
as `invalid_entries` and key is never classified. Key
validity is classified only for joined rows.

## 69.3 Ledger key+tool+state+cost+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_cost_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-cost-window-start-window-seconds-combined-length-breadth-report`)

First both-window quadruple. Windowed entries grouped by
`len(key)` plus `len(tool)` plus `len(state)` plus
`len(str(cost))` plus both window digit lengths, same
window/lifetime/legacy rules as 69.1. Key and tool must
follow the writers' id rule with text storage, state must
be text storage (empty/non-writer joins), and cost must be
integer storage >= 0; invalid key/tool/state/cost or
invalid window counts once as `invalid_entries` and digest
is never classified. Digest shape (text storage, empty
valid; non-text invalid) is classified only for joined rows.

Tests: `tests/test_phase69_reports.py` (breadth and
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
