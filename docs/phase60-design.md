# Phase 60 · Ledger key/tool/state+digest + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–59. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, digest, window, or length
value is ever emitted.

Phase 58 started the window-seconds-anchored triples with
the key/tool/state pairs and Phase 59 continued with the
cost triples. Phase 60 continues with the digest triples,
mirroring 56.3/57.1/57.2: 60.1 key+digest, 60.2
tool+digest, 60.3 state+digest, each plus
`len(str(int(window_seconds)))`. Digest contributes
`len(digest)` and every text-storage digest (including
empty/non-hex; shape, not validity) joins. The secondary
column repeats the window-start digest rotation: tool for
60.1, state for 60.2, key for 60.3, classified only for
joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (439 total tokens), so no freegg/OpenMinds
rotation was needed. It confirmed the increments are
consistent and flagged pitfalls adopted in the tests:
strict storage types (integer/real/blob/NULL digest and
state never join), empty digest and empty/non-writer text
state shape joining, one-NULL windows invalid while
both-NULL is lifetime, fractional window-seconds truncation
via `int()` (99.9 contributes two digits), sub-second
windows one digit, the inclusive 366-day boundary, and
secondary validity classified only for joined rows.

## 60.1 Ledger key+digest+window-seconds combined-length breadth (`coordination_ledger_key_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(digest)`
(Python characters) plus `len(str(int(window_seconds)))`.
A valid window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Key must follow the writers' id rule with text storage and
every text-storage digest joins; invalid key, non-text
digest, or invalid window counts once as
`invalid_entries` and tool is never classified. Both
window columns NULL is lifetime, a disjoint non-joining
class (a legacy table without window columns reports
`legacy` and all rows lifetime); joined + lifetime +
invalid reconciles to `entries`. Tool validity is
classified only for joined rows; `lengths_with_*` overlap.

## 60.2 Ledger tool+digest+window-seconds combined-length breadth (`coordination_ledger_tool_digest_window_seconds_combined_length_breadth`, CLI `ledger-tool-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(digest)`
plus `len(str(int(window_seconds)))`, same
window/lifetime/legacy rules as 60.1. Tool must follow the
writers' id rule with text storage and every text-storage
digest joins; invalid tool, non-text digest, or invalid
window counts once as `invalid_entries` and state is never
classified. State validity (the writers' four states, text
storage) is classified only for joined rows.

## 60.3 Ledger state+digest+window-seconds combined-length breadth (`coordination_ledger_state_digest_window_seconds_combined_length_breadth`, CLI `ledger-state-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(digest)` plus `len(str(int(window_seconds)))`, same
window/lifetime/legacy rules as 60.1. Every text-storage
state and digest (including empty and non-writer/non-hex;
shape, not validity) join a valid window; non-text state,
non-text digest, or invalid window counts once as
`invalid_entries` and key is never classified. Key
validity is classified only for joined rows.

Tests: `tests/test_phase60_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment, lifetime/legacy and one-NULL window rows,
fractional window-seconds truncation including the
99.9-collides-only-if-truncated case, sub-second one-digit
seconds, empty digest and empty/non-writer text state
shape joins, invalid key/tool/state/digest and strict
storage types including integer/real/blob/NULL digest and
state, inclusive 366-day window boundary and one second
past it, secondary-column overlap and non-classification
for lifetime/invalid rows, empty/missing/malformed/partial/
CLI/no-values per increment).
