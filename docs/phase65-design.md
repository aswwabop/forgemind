# Phase 65 · Key/tool/state+digest + window-start + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–64. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, digest, window, or length
value is ever emitted.

Phases 63–64 covered the both-window quadruples for the
key/tool/state pairs and the cost pairs. Phase 65 continues
with the digest pairs, mirroring 56.3/57.1/57.2: 65.1
key+digest, 65.2 tool+digest, and 65.3 state+digest, each
plus `len(str(int(window_start)))` plus
`len(str(int(window_seconds)))`. Digest contributes
`len(digest)` and every text-storage digest joins, including
empty and non-hex (shape, not validity). Secondary columns
follow 56.3/57.1/57.2: tool for 65.1, state for 65.2, key
for 65.3, classified only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (568 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls were adopted in the tests:
strict storage types before any conversion (non-text digest
never joins), one-NULL never lifetime and invalid counted
exactly once, secondary classified only for joined rows,
legacy tables without window columns all lifetime, character
(not byte) lengths, and counts only with no value emitted.

## 65.1 Ledger key+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(digest)`
(Python characters) plus both window digit lengths. A valid
window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types. Key
must follow the writers' id rule with text storage and digest
must be text storage; invalid key, non-text digest, or
invalid window counts once as `invalid_entries` and tool is
never classified. Both window columns NULL is lifetime, a
disjoint non-joining class (a legacy table without window
columns reports `legacy` and all rows lifetime); joined +
lifetime + invalid reconciles to `entries`. Tool validity
(the writers' id rule, text storage) is classified only for
joined rows; `lengths_with_*` overlap.

## 65.2 Ledger tool+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(digest)`
plus both window digit lengths, same window/lifetime/legacy
rules as 65.1. Tool must follow the writers' id rule with
text storage and digest must be text storage; invalid tool,
non-text digest, or invalid window counts once as
`invalid_entries` and state is never classified. State
validity is classified only for joined rows.

## 65.3 Ledger state+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_state_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-state-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus `len(digest)`
plus both window digit lengths, same window/lifetime/legacy
rules as 65.1. Every text-storage state (including empty and
non-writer; shape, not validity) and text-storage digest
join a valid window; non-text state, non-text digest, or
invalid window counts once as `invalid_entries` and key is
never classified. Key validity is classified only for
joined rows.

Tests: `tests/test_phase65_reports.py` (breadth and
reconciliation, three-quadruple sum-bucket collision per
increment including fractional truncation cases, lifetime/
legacy and one-NULL window rows, zero start and sub-second
one-digit cases, empty/non-hex digest and empty/non-writer
state shape joins, invalid key/tool/state/digest and strict
storage types including integer/real/blob/NULL digest,
inclusive 366-day window boundary and one second past it,
secondary-column overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
