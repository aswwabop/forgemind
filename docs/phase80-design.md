# Phase 80 · Key+tool triples + window-seconds combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–79. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 79 added key+state+cost, key+state+digest, and
key+cost+digest plus window-seconds. Phase 80 adds the
three key+tool triples plus window-seconds (80.1–80.3),
leaving tool+state+cost, tool+state+digest,
tool+cost+digest, and state+cost+digest plus window-seconds
for later phases. The excluded window-start column's
validity is still required but its digit length is excluded
from the sum, proven by same-tuple/same-window-seconds,
different-start-length collision tests. Cost contributes
`len(str(cost))` for integer-storage cost >= 0; state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); key and tool must follow the writers' id rule.
Secondary cost is classified by integer-storage >= 0
validity; secondary state by the writers' four states
(empty or non-writer text is invalid); only for joined rows.

GPT rotation this phase: 星驰 was already known hanging and
freegg's token invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked first and answered on the first
attempt (273 total tokens); no further rotation needed. Its
adopted advice: keep window-start validity filtering while
excluding its length, include only window-seconds digit
length in the sum, classify the secondary only after
joining, and keep reports read-only and counts-only.
Standing pitfalls also apply: secondary column excluded
from grouping, empty state/digest joins, invalid ids and
negative/non-integer cost rejected, both-NULL lifetime
disjoint from one-NULL/malformed invalid counted once,
legacy schema without window columns all lifetime,
summed-length buckets with intentional collisions and
fractional truncation.

## 80.1 Ledger key+tool+state+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)`
plus `len(state)` plus window-seconds digit length only;
window-start validity still required, its length excluded.
Cost secondary (integer-storage >= 0 validity), classified
only for joined rows; `lengths_with_*` overlap.

## 80.2 Ledger key+tool+cost+window-seconds combined-length breadth (`coordination_ledger_key_tool_cost_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-cost-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)`
plus `len(str(cost))` plus window-seconds digit length
only; window-start validity still required, its length
excluded. State secondary (writers' four states),
classified only for joined rows; `lengths_with_*` overlap.

## 80.3 Ledger key+tool+digest+window-seconds combined-length breadth (`coordination_ledger_key_tool_digest_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)`
plus `len(digest)` plus window-seconds digit length only;
window-start validity still required, its length excluded.
State secondary (writers' four states), classified only
for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase80_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation, excluded-start-length
proof per increment, lifetime/legacy and one-NULL window
rows, zero cost/start and sub-second one-digit cases,
empty/non-writer state and empty/non-hex digest shape joins,
secondary invalid cost/state, invalid grouped columns and
strict storage types including integer/real/blob/NULL,
inclusive 366-day window boundary and one second past it,
secondary overlap and non-classification for
lifetime/invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).
