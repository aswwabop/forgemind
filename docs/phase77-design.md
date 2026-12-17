# Phase 77 · Triples + window-start combined-length breadth, continued (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–76. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phases 75–76 started the triples + window-start family
(75.3, 76.1–76.3). Phase 77 continues it with the next
three triples (77.1–77.3); the remaining triples +
window-start variants are left for later phases. The
excluded window-seconds column's validity is still required
but its digit length is excluded from the sum, proven by
same-tuple/same-window-start, different-seconds-length
collision tests. Cost contributes `len(str(cost))` for
integer-storage cost >= 0; state and digest contribute
character length for every text-storage value, including
empty and non-writer/non-hex (shape, not validity); key and
tool must follow the writers' id rule. Secondary tool/key
are classified by the writers' id rule (empty or bad-shape
text is invalid); only for joined rows.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (325 total tokens), so no
freegg/OpenMinds rotation was needed. Its pitfalls, adopted
alongside the standing ones: counts only with no value
disclosure, exact triple grouping, no join fan-out,
secondary classification only for joined rows, careful
window-start digit length for NULL/negative values.
Standing pitfalls also apply: secondary column excluded from
grouping, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 77.1 Ledger key+state+digest+window-start combined-length breadth (`coordination_ledger_key_state_digest_window_start_combined_length_breadth`, CLI `ledger-key-state-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(state)`
plus `len(digest)` plus window-start digit length only;
window-seconds validity still required, its length
excluded. Tool secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

## 77.2 Ledger key+cost+digest+window-start combined-length breadth (`coordination_ledger_key_cost_digest_window_start_combined_length_breadth`, CLI `ledger-key-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus
`len(str(cost))` plus `len(digest)` plus window-start digit
length only; window-seconds validity still required, its
length excluded. Tool secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

## 77.3 Ledger tool+state+cost+window-start combined-length breadth (`coordination_ledger_tool_state_cost_window_start_combined_length_breadth`, CLI `ledger-tool-state-cost-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(str(cost))` plus window-start digit length only;
window-seconds validity still required, its length
excluded. Key secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase77_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-seconds-length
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
