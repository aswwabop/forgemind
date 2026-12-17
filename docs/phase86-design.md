# Phase 86 · Non-window quadruples II (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–85. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

86.1–86.3 continue the non-window quadruple family opened by
85.3 (key+tool+state+cost), leaving tool+state+cost+digest
and the quintuple for later phases. Non-window increments
have no lifetime/legacy split and ignore window columns
entirely; joined+invalid reconciles. State/digest contribute
character length for every text-storage value, including
empty and non-writer/non-hex (shape, not validity); cost
contributes `len(str(cost))` for integer-storage cost >= 0
(zero cost one digit); key/tool must pass the writers' id
rule. The omitted fifth column is the secondary, classified
only for joined rows; secondary failure never makes a joined
row invalid, and `lengths_with_*` overlap.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first and refused with HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (996
total tokens); no further rotation needed. It confirmed the
order and secondaries below and the standing pitfalls:
secondary checked only for joined rows, invalid counted once
per report even when several fields fail, writers' exact id
rule (not generic nonempty text), state/digest any text
storage including empty, cost integer storage >= 0 with
`len(str(cost))` and no coercion/casting, missing vs
unavailable vs missing-table kept distinct, counts only.

## 86.1 Ledger key+tool+state+digest combined-length breadth (`coordination_ledger_key_tool_state_digest_combined_length_breadth`, CLI `ledger-key-tool-state-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(digest)`; valid key/tool ids and
text-storage state/digest join. Cost-validity secondary
(integer storage >= 0), classified only for joined rows;
`lengths_with_*` overlap.

## 86.2 Ledger key+tool+cost+digest combined-length breadth (`coordination_ledger_key_tool_cost_digest_combined_length_breadth`, CLI `ledger-key-tool-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(str(cost))` plus `len(digest)`; valid key/tool ids,
integer-storage cost >= 0, and text-storage digest join.
State-validity secondary (text storage), classified only for
joined rows; `lengths_with_*` overlap.

## 86.3 Ledger key+state+cost+digest combined-length breadth (`coordination_ledger_key_state_cost_digest_combined_length_breadth`, CLI `ledger-key-state-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(state)` plus
`len(str(cost))` plus `len(digest)`; valid key id,
text-storage state/digest, and integer-storage cost >= 0
join. Tool-validity secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase86_reports.py` (breadth and
reconciliation, collision and secondary overlap per
increment, zero cost one-digit, empty/non-writer state and
empty/non-hex digest shape joins, secondary invalid
cost/state/tool, invalid grouped columns and strict storage
types including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
