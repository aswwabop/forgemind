# Phase 57 · Ledger tool/state/cost+digest + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–56. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no tool, state, cost, key, digest, window, or
length value is ever emitted.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (619 total tokens), so no freegg/OpenMinds
rotation was needed. It confirmed the secondary-column
rotation below is consistent — each secondary is a column
not participating in its increment — and flagged pitfalls
adopted in the tests: strict SQLite storage types before
any length test (including integral-real and blob cost,
blob tool/state/digest), empty text joining only where the
rule is text-shape (state/digest; an empty tool still fails
the writers' id rule), sum-bucket collisions, the inclusive
366-day window-seconds boundary, one-NULL windows counting
invalid while both-NULL is lifetime, and secondary validity
classified only for joined rows with overlapping
`lengths_with_*`. Self-checked against Phase 56 rules:
numeric digit length is `len(str(int(window_start)))`
truncating fractional values toward zero (zero/sub-second
is one digit), text length is Python characters, combined
length is a sum-of-lengths bucket (different triples may
collide), invalid rows counted once in explicit non-joining
buckets with the secondary column never classified,
duplicate rows counted as rows.

56.3 started the digest triples anchored on window-start
with key+digest; 57.1–57.3 complete them with the remaining
tool/state/cost pairings. The secondary column repeats the
56 rotation state → key → tool, so each increment classifies
a distinct non-participating column: 57.1 (tool+digest)
classifies state, 57.2 (state+digest) classifies key, and
57.3 (cost+digest) classifies tool.

## 57.1 Ledger tool+digest+window-start combined-length breadth (`coordination_ledger_tool_digest_window_start_combined_length_breadth`, CLI `ledger-tool-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool) + len(digest)`
(Python characters) plus `len(str(int(window_start)))`. A
valid window is finite numeric `window_start >= 0`,
`0 < window_seconds <= 366` days, strict storage types.
Tool must follow the writers' id rule with text storage and
every text-storage digest (including empty/non-hex; shape,
not validity) joins a valid window; invalid tool, non-text
digest, or invalid window counts once as `invalid_entries`
and state is never classified. Both window columns NULL is
lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime); joined + lifetime + invalid reconciles to
`entries`. State validity (the writers' four states
`reserved`/`settled`/`released`/`unknown`, text storage) is
classified only for joined rows; `lengths_with_*` overlap.

## 57.2 Ledger state+digest+window-start combined-length breadth (`coordination_ledger_state_digest_window_start_combined_length_breadth`, CLI `ledger-state-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(state) + len(digest)` plus
`len(str(int(window_start)))`, same window/lifetime/legacy
rules as 57.1. Every text-storage state and digest
(including empty and non-writer/non-hex; shape, not
validity) join a valid window; non-text state, non-text
digest, or invalid window counts once as `invalid_entries`
and key is never classified. Key validity is classified
only for joined rows.

## 57.3 Ledger cost+digest+window-start combined-length breadth (`coordination_ledger_cost_digest_window_start_combined_length_breadth`, CLI `ledger-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(str(cost)) + len(digest)`
plus `len(str(int(window_start)))`, same
window/lifetime/legacy rules as 57.1. Cost must be integer
storage `>= 0` and every text-storage digest (including
empty/non-hex; shape, not validity) joins a valid window;
invalid cost, non-text digest, or invalid window counts
once as `invalid_entries` and tool is never classified.
Tool validity is classified only for joined rows.

Tests: `tests/test_phase57_reports.py` (breadth and
reconciliation, three-triple sum-bucket collision per
increment, lifetime/legacy and one-NULL window rows,
fractional window-start truncation including the
99.9-collides-only-if-truncated case, empty/non-writer text
state and empty/non-hex digest shape joins, invalid
tool/state/cost/digest and strict storage types including
blob and integral-real cost, inclusive 366-day window
boundary, secondary-column overlap and non-classification
for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
