# Phase 52 · Ledger key/state/digest + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–51. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, state, digest, tool, window, or length
value is ever emitted.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered
(796 tokens) proposing ledger key+window-seconds and
state+window-seconds (adopted) and outbox id+digest
(rejected: already covered as event-id+digest, 47.2); the
third increment, digest+window-seconds, was chosen locally
as the remaining uncovered ledger pairing and self-checked
against the Phase 51 rules: strict SQLite storage types
before any length test, numeric digit length is
`len(str(int(n)))` truncating fractional window values
toward zero (sub-second is one digit), text length is
Python characters, combined length is a sum-of-lengths
bucket (different pairs may collide), invalid rows counted
once in explicit non-joining buckets with the secondary
column (tool) never classified (tool validity is an
overlapping classification of joined rows, never a join
condition), duplicate rows counted as rows.

None of the three is covered earlier: key+tool, key+cost,
key+state, key+digest (46.1), tool+state (45.2),
state+cost, state+digest (48.1), tool+digest (47.1),
cost+digest (49.1), cost+window-seconds (50.1),
window-start+window-seconds (51.1) and
tool+window-seconds (51.3) are other groupings. None groups
by these sums.

## 52.1 Ledger key+window-seconds combined-length breadth (`coordination_ledger_key_window_seconds_combined_length_breadth`, CLI `ledger-key-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` (Python characters)
plus `len(str(int(window_seconds)))`. A valid window is
finite numeric `window_start >= 0`, `0 < window_seconds <=
366` days, strict storage types; a valid key follows the
writers' id rule with text storage. Both window columns
NULL is lifetime, a disjoint non-joining class (a legacy
table without window columns reports `legacy` and all rows
lifetime); one-NULL, invalid window, or invalid key counts
once as `invalid_entries` and tool is never classified, so
joined + lifetime + invalid reconciles to `entries`. Tool
validity is classified only for joined rows;
`lengths_with_*` overlap.

## 52.2 Ledger state+window-seconds combined-length breadth (`coordination_ledger_state_window_seconds_combined_length_breadth`, CLI `ledger-state-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(int(window_seconds)))`, with the same window,
lifetime, and legacy rules as 52.1. Every text-storage
state (including empty; shape, not validity) joins a valid
window; non-text state or invalid window counts once as
`invalid_entries` and tool is never classified. Tool
validity is classified only for joined rows.

## 52.3 Ledger digest+window-seconds combined-length breadth (`coordination_ledger_digest_window_seconds_combined_length_breadth`, CLI `ledger-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(digest)` plus
`len(str(int(window_seconds)))`, with the same window,
lifetime, and legacy rules as 52.1. Every text-storage
digest (including empty/non-hex; shape, not validity)
joins a valid window; non-text digest or invalid window
counts once as `invalid_entries` and tool is never
classified. Tool validity is classified only for joined
rows.

Tests: `tests/test_phase52_reports.py` (breadth and
reconciliation, sum-bucket collision, lifetime/legacy and
one-NULL window rows, sub-second window, empty/non-hex
text shape joins, invalid key and strict storage types,
secondary-column overlap and non-classification for
invalid rows, empty/missing/malformed/partial/CLI/no-values
per increment).
