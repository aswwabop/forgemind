# Phase 82 · Final window-seconds triple + non-window triples (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–81. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 81 left state+cost+digest plus window-seconds as the
last window-bearing triple; 82.1 completes it, and 82.2–82.3
open the non-window triple family (key+tool+state,
key+tool+cost), leaving the remaining non-window triples,
quadruples, and quintuple for later phases. For 82.1 the
excluded window-start column's validity is still required
but its digit length is excluded from the sum, proven by
same-tuple/same-window-seconds, different-start-length
collision tests; cost contributes `len(str(cost))` for
integer-storage cost >= 0 (zero cost one digit); state and
digest contribute character length for every text-storage
value, including empty and non-writer/non-hex (shape, not
validity); window-seconds contributes its digit length with
fractional truncation (sub-second one digit). Secondary
tool is classified by the writers' id rule
(`lengths_with_valid/invalid/multiple_tool_states`), only
for joined rows, mirroring the window-start version (78.3).
Non-window increments have no lifetime/legacy split and
ignore window columns entirely; joined+invalid reconciles.

GPT rotation this phase: 星驰 was already known hanging and
freegg's token invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (859
tokens); no further rotation needed. Its adopted advice:
82.1 closes the last window-bearing gap with secondary
outside the grouping, secondary is never another length
contribution, and reports stay counts-only/read-only. It
proposed completing all remaining 17 combinations in one
phase; that was not adopted — the established three-
increment phase rhythm was kept, so 82.2–82.3 start the
non-window triples with cost-validity and state-class
secondaries mirroring the pair reports (38.3/40.2/41.2).
Standing pitfalls also apply: empty state/digest joins,
invalid ids and negative/non-integer cost rejected,
both-NULL lifetime disjoint from one-NULL/malformed invalid
counted once, legacy schema without window columns all
lifetime (82.1), summed-length buckets with intentional
collisions and fractional truncation.

## 82.1 Ledger state+cost+digest+window-seconds combined-length breadth (`coordination_ledger_state_cost_digest_window_seconds_combined_length_breadth`, CLI `ledger-state-cost-digest-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(state)` plus
`len(str(cost))` plus `len(digest)` plus window-seconds
digit length only; window-start validity still required,
its length excluded. Tool secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

## 82.2 Ledger key+tool+state combined-length breadth (`coordination_ledger_key_tool_state_combined_length_breadth`, CLI `ledger-key-tool-state-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(state)`; valid key/tool ids and text-storage state
join. Cost-validity secondary (integer-storage >= 0),
classified only for joined rows; `lengths_with_*` overlap.

## 82.3 Ledger key+tool+cost combined-length breadth (`coordination_ledger_key_tool_cost_combined_length_breadth`, CLI `ledger-key-tool-cost-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(str(cost))`; valid key/tool ids and integer-storage
cost >= 0 join. State-class secondary (known/other
text/non-text), classified only for joined rows;
`lengths_with_*` overlap.

Tests: `tests/test_phase82_reports.py` (breadth and
reconciliation, collision per increment including
fractional truncation and excluded-start-length proof for
82.1, lifetime/legacy and one-NULL window rows, zero
cost/start and sub-second one-digit cases, empty/non-writer
state and empty/non-hex digest shape joins, secondary
invalid tool/cost and state classes, invalid grouped
columns and strict storage types including
integer/real/blob/NULL, inclusive 366-day window boundary
and one second past it, secondary overlap and
non-classification for lifetime/invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
