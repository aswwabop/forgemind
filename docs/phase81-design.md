# Phase 81 · Tool triples + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–80. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 79 added key+state+cost, key+state+digest, and
key+cost+digest plus window-seconds; Phase 80 added the
three key+tool triples plus window-seconds. Phase 81 adds
the three tool triples plus window-seconds (81.1–81.3),
leaving state+cost+digest plus window-seconds for a later
phase. The excluded window-start column's validity is still
required but its digit length is excluded from the sum,
proven by same-tuple/same-window-seconds,
different-start-length collision tests. Cost contributes
`len(str(cost))` for integer-storage cost >= 0 (zero cost
one digit); state and digest contribute character length
for every text-storage value, including empty and
non-writer/non-hex (shape, not validity); tool must follow
the writers' id rule. Window-seconds contributes its digit
length with fractional truncation (sub-second one digit).
Secondary key is classified by the writers' id rule
(`lengths_with_valid/invalid/multiple_key_states`), only
for joined rows, mirroring the window-start versions
(77.3/78.1/78.2).

GPT rotation this phase: 星驰 was already known hanging and
freegg's token invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (679
tokens); no further rotation needed. Its adopted advice:
keep reports counts-only, keep strict window validation
(window-start validity still required while its length is
excluded, only window-seconds digit length in the sum),
and keep the secondary column out of the grouping,
classifying it only after joining; the secondary mapping
follows the existing pattern (key validity). Standing
pitfalls also apply: empty state/digest joins, invalid ids
and negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 81.1 Ledger tool+state+cost+window-seconds combined-length breadth (`coordination_ledger_tool_state_cost_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(str(cost))` plus window-seconds digit length
only; window-start validity still required, its length
excluded. Key secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

## 81.2 Ledger tool+state+digest+window-seconds combined-length breadth (`coordination_ledger_tool_state_digest_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(digest)` plus window-seconds digit length only;
window-start validity still required, its length excluded.
Key secondary (writers' id rule), classified only for
joined rows; `lengths_with_*` overlap.

## 81.3 Ledger tool+cost+digest+window-seconds combined-length breadth (`coordination_ledger_tool_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-tool-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus
`len(str(cost))` plus `len(digest)` plus window-seconds
digit length only; window-start validity still required,
its length excluded. Key secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase81_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-start-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary invalid key, invalid grouped columns and strict
storage types including integer/real/blob/NULL, inclusive
366-day window boundary and one second past it, secondary
overlap and non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
