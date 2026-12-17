# Phase 76 · Triples + window-start combined-length breadth, continued (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–75. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 75 started the triples + window-start family with
key+tool+state (75.3). Phase 76 continues it with the next
three triples (76.1–76.3); the remaining triples +
window-start variants are left for later phases. The
excluded window-seconds column's validity is still required
but its digit length is excluded from the sum, proven by
same-tuple/same-window-start, different-seconds-length
collision tests. Cost contributes `len(str(cost))` for
integer-storage cost >= 0; state and digest contribute
character length for every text-storage value, including
empty and non-writer/non-hex (shape, not validity); key and
tool must follow the writers' id rule. Secondary state is
classified by the writers' four states (empty or non-writer
text is invalid); secondary tool by the writers' id rule;
only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (363 total tokens), so no
freegg/OpenMinds rotation was needed. Its pitfalls, adopted
alongside the standing ones: counts only with no value
disclosure, character (not byte) length semantics, the
excluded window-seconds column still validated, no implicit
SQLite type coercion, secondary classification only for
joined rows, strictly read-only report path. Standing
pitfalls also apply: secondary column excluded from
grouping, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 76.1 Ledger key+tool+cost+window-start combined-length breadth (`coordination_ledger_key_tool_cost_window_start_combined_length_breadth`, CLI `ledger-key-tool-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)`
plus `len(str(cost))` plus window-start digit length only;
window-seconds validity still required, its length
excluded. State secondary (writers' four states),
classified only for joined rows; `lengths_with_*` overlap.

## 76.2 Ledger key+tool+digest+window-start combined-length breadth (`coordination_ledger_key_tool_digest_window_start_combined_length_breadth`, CLI `ledger-key-tool-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)`
plus `len(digest)` plus window-start digit length only;
window-seconds validity still required, its length
excluded. State secondary (writers' four states),
classified only for joined rows; `lengths_with_*` overlap.

## 76.3 Ledger key+state+cost+window-start combined-length breadth (`coordination_ledger_key_state_cost_window_start_combined_length_breadth`, CLI `ledger-key-state-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)`
plus `len(str(cost))` plus window-start digit length only;
window-seconds validity still required, its length
excluded. Tool secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase76_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-seconds-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary empty/non-writer state and empty/bad-shape tool
invalid, invalid grouped columns and strict storage types
including integer/real/blob/NULL, inclusive 366-day window
boundary and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
