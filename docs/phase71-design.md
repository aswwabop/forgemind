# Phase 71 · Tool/state/cost/digest quadruple, key+tool+state+cost+digest quintuple + window-start + window-seconds, quintuple + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–70. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 70 continued the quadruples among
key/tool/state/cost/digest and left tool+state+cost+digest
and the quintuple. Phase 71 finishes the quadruples with
71.1 tool+state+cost+digest (secondary key), then the
quintuple key+tool+state+cost+digest: 71.2 plus both window
digit lengths and 71.3 plus `len(str(int(window_start)))`
only. Cost contributes `len(str(cost))` for integer-storage
cost >= 0; state and digest contribute character length for
every text-storage value, including empty and
non-writer/non-hex (shape, not validity); key and tool must
follow the writers' id rule. The quintuple has no secondary
column left, so 71.2/71.3 carry no `lengths_with_*` fields.
71.3 still requires a valid window (both columns, strict
types, 366-day cap) but excludes the window-seconds digit
length from the sum; the quintuple + window-seconds variant
is left for a later phase.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered on
the first attempt (333 total tokens), so no freegg/OpenMinds
rotation was needed. Its suggested window-pair coverage
report diverged from the established combined-length pattern
and was not adopted; its pitfalls were: boundary lengths,
invalid/missing secondary key, duplicate rows versus
distinct buckets, and reports leaving ledger state unchanged
(read-only snapshot). Adopted alongside the standing
pitfalls: secondary column excluded from grouping and
classified only for joined rows, empty state/digest joins,
invalid ids and negative/non-integer cost rejected,
both-NULL lifetime disjoint from one-NULL/malformed invalid
counted once, legacy schema without window columns all
lifetime, summed-length buckets with intentional collisions
and fractional truncation, and counts only.

## 71.1 Ledger tool+state+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_tool_state_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus `len(state)`
plus `len(str(cost))` plus `len(digest)` (Python characters)
plus both window digit lengths. A valid window is finite
numeric `window_start >= 0`, `0 < window_seconds <= 366`
days, strict storage types. Tool must follow the writers' id
rule with text storage; state/digest must be text storage
(empty/non-writer/non-hex joins); cost must be integer
storage >= 0; invalid grouped column or invalid window
counts once as `invalid_entries` and key is never
classified. Both window columns NULL is lifetime, a disjoint
non-joining class (a legacy table without window columns
reports `legacy` and all rows lifetime); joined + lifetime +
invalid reconciles to `entries`. Key validity (the writers'
id rule, text storage) is classified only for joined rows;
`lengths_with_*` overlap. This completes the five
quadruples among key/tool/state/cost/digest.

## 71.2 Ledger key+tool+state+cost+digest+window-start+window-seconds combined-length breadth (`coordination_ledger_key_tool_state_cost_digest_window_start_window_seconds_combined_length_breadth`, CLI `ledger-key-tool-state-cost-digest-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(str(cost))` plus `len(digest)` plus
both window digit lengths, same window/lifetime/legacy rules
as 71.1. No secondary column remains, so there are no
`lengths_with_*` fields.

## 71.3 Ledger key+tool+state+cost+digest+window-start combined-length breadth (`coordination_ledger_key_tool_state_cost_digest_window_start_combined_length_breadth`, CLI `ledger-key-tool-state-cost-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by the quintuple lengths plus
`len(str(int(window_start)))` only, same
window/lifetime/legacy rules as 71.1: window-seconds
validity is still required but its digit length is excluded
from the sum (proven by a same-quintuple/same-start,
different-seconds-length collision test). No secondary
column. The quintuple + window-seconds variant is left for a
later phase.

Tests: `tests/test_phase71_reports.py` (breadth and
reconciliation, three-bucket collision per increment
including fractional truncation cases, lifetime/legacy and
one-NULL window rows, zero cost/start and sub-second
one-digit cases, empty/non-writer state and empty/non-hex
digest shape joins, invalid key/tool/state/cost/digest and
strict storage types including integer/real/blob/NULL,
inclusive 366-day window boundary and one second past it,
secondary-key overlap and non-classification for
lifetime/invalid rows, window-seconds-length exclusion for
71.3, empty/missing/malformed/partial/CLI/no-values per
increment).
