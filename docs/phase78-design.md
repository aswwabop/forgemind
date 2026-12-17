# Phase 78 · Triples + window-start combined-length breadth, final triples (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–77. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phases 75–77 covered seven of the ten triples from
{key, tool, state, cost, digest} plus window-start. Phase 78
completes the family with the final three triples
(78.1–78.3), so all ten triples + window-start variants now
exist. The excluded window-seconds column's validity is
still required but its digit length is excluded from the
sum, proven by same-tuple/same-window-start,
different-seconds-length collision tests. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary key/tool are classified by the writers' id rule
(empty or bad-shape text is invalid); only for joined rows.
For 78.3 neither key nor tool is grouped, so tool is the
secondary (per GPT rotation advice below).

GPT rotation this phase: 星驰 was already known hanging and
freegg's token invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked first and answered on the first
attempt (585 total tokens); no further rotation needed. Its
adopted advice: counts-only read-only aggregates, no row
contents, and tool as the secondary for state+cost+digest.
Standing pitfalls also apply: secondary column excluded
from grouping, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 78.1 Ledger tool+state+digest+window-start combined-length breadth (`coordination_ledger_tool_state_digest_window_start_combined_length_breadth`, CLI `ledger-tool-state-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(digest)` plus window-start digit length only;
window-seconds validity still required, its length
excluded. Key secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

## 78.2 Ledger tool+cost+digest+window-start combined-length breadth (`coordination_ledger_tool_cost_digest_window_start_combined_length_breadth`, CLI `ledger-tool-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus
`len(str(cost))` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Key secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

## 78.3 Ledger state+cost+digest+window-start combined-length breadth (`coordination_ledger_state_cost_digest_window_start_combined_length_breadth`, CLI `ledger-state-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(cost))` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Tool secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase78_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-seconds-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary empty/bad-shape key/tool invalid, invalid grouped
columns and strict storage types including
integer/real/blob/NULL, inclusive 366-day window boundary
and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
