# Phase 73 · Remaining quadruples + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–72. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 72.2/72.3 started the quadruples + window-start-only
family (key+tool+state+cost with digest secondary,
key+tool+state+digest with cost secondary). Phase 73
completes that family with the three remaining quadruples.
The excluded window-seconds column's validity is still
required but its digit length is excluded from the sum,
proven by same-tuple/same-window-start,
different-seconds-length collision tests. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary state is classified by text-storage shape
(empty valid); secondary tool/key are classified by the
writers' id rule, not generic text shape (empty or
bad-shape text is invalid), only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (786 total tokens), so no freegg/OpenMinds
rotation was needed. Its pitfalls, adopted alongside the
standing ones: secondary key/tool use the writer-ID rule
rather than text shape, secondary state accepts empty text
(no truthiness check), secondary classified only for joined
rows, window validity applied once per row, counts only.
Standing pitfalls also apply: secondary column excluded from
grouping, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 73.1 Ledger key+tool+cost+digest+window-start combined-length breadth (`coordination_ledger_key_tool_cost_digest_window_start_combined_length_breadth`, CLI `ledger-key-tool-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(str(cost))` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. State secondary (text-storage shape, empty
valid), classified only for joined rows; `lengths_with_*`
overlap.

## 73.2 Ledger key+state+cost+digest+window-start combined-length breadth (`coordination_ledger_key_state_cost_digest_window_start_combined_length_breadth`, CLI `ledger-key-state-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)` plus
`len(str(cost))` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Tool secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

## 73.3 Ledger tool+state+cost+digest+window-start combined-length breadth (`coordination_ledger_tool_state_cost_digest_window_start_combined_length_breadth`, CLI `ledger-tool-state-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)` plus
`len(str(cost))` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Key secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.
This completes the quadruples + window-start family; the
quadruples + window-seconds family is left for later phases.

Tests: `tests/test_phase73_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-seconds-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary empty/bad-shape tool/key invalid vs empty state
valid, invalid grouped columns and strict storage types
including integer/real/blob/NULL, inclusive 366-day window
boundary and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
