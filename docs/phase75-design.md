# Phase 75 · Remaining quadruples + window-seconds, triple + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–74. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 74 started the quadruples + window-seconds family with
the first three quadruples. Phase 75 completes that family
with the remaining two quadruples (75.1/75.2), then starts
the triples + window-start family with key+tool+state
(75.3). The excluded window column's validity is still
required but its digit length is excluded from the sum,
proven by same-tuple/same-included-window,
different-excluded-length collision tests. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary tool/key are classified by the writers' id rule,
not generic text shape (empty or bad-shape text is invalid);
secondary cost by integer-storage >= 0 validity; only for
joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (1136 total tokens), so no
freegg/OpenMinds rotation was needed. Its generic SQL sketch
was not adopted; its pitfalls, adopted alongside the
standing ones: no implicit type coercion, validate the
excluded window column rather than treating non-NULL as
valid, classify the secondary column only for joined rows,
read-only report path, counts only. Standing pitfalls also
apply: secondary column excluded from grouping, empty
state/digest joins, invalid ids and negative/non-integer
cost rejected, both-NULL lifetime disjoint from
one-NULL/malformed invalid counted once, legacy schema
without window columns all lifetime, summed-length buckets
with intentional collisions and fractional truncation.

## 75.1 Ledger key+state+cost+digest+window-seconds combined-length breadth (`coordination_ledger_key_state_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-state-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)`
plus `len(str(cost))` plus `len(digest)` plus window-seconds
digit length only; window-start validity still required, its
length excluded. Tool secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

## 75.2 Ledger tool+state+cost+digest+window-seconds combined-length breadth (`coordination_ledger_tool_state_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(str(cost))` plus `len(digest)` plus window-seconds
digit length only; window-start validity still required, its
length excluded. Key secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.
This completes the quadruples + window-seconds family.

## 75.3 Ledger key+tool+state+window-start combined-length breadth (`coordination_ledger_key_tool_state_window_start_combined_length_breadth`, CLI `ledger-key-tool-state-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus window-start digit length only;
window-seconds validity still required, its length excluded.
Cost secondary (integer-storage >= 0 validity), classified
only for joined rows; `lengths_with_*` overlap. The
remaining triples + window-start variants are left for later
phases.

Tests: `tests/test_phase75_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-window-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary empty/bad-shape tool/key invalid, invalid grouped
columns and strict storage types including
integer/real/blob/NULL, inclusive 366-day window boundary
and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
