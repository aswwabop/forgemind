# Phase 85 · Non-window triples IV + first quadruple (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–84. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

85.1–85.2 complete the ten non-window triples
(tool+cost+digest, state+cost+digest); 85.3 opens the
non-window quadruple family with key+tool+state+cost,
leaving the other quadruples and the quintuple for later
phases. Non-window increments have no lifetime/legacy split
and ignore window columns entirely; joined+invalid
reconciles. State/digest contribute character length for
every text-storage value, including empty and
non-writer/non-hex (shape, not validity); cost contributes
`len(str(cost))` for integer-storage cost >= 0 (zero cost
one digit); key/tool must pass the writers' id rule.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first and refused with HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (1279
tokens); no further rotation needed. Its adopted advice:
85.1 tool+cost+digest with state-validity secondary, 85.2
state+cost+digest with tool-validity secondary completing
the triples, then 85.3 key+tool+state+cost with
digest-validity secondary as the first quadruple reusing
the same contract, secondary classified only for joined
rows, counts-only/read-only. Standing pitfalls also apply:
empty state/digest joins, invalid ids and
negative/non-integer cost rejected, strict storage types,
summed-length buckets with intentional collisions,
secondary never classified for invalid rows, secondary
failure never makes a joined row invalid.

## 85.1 Ledger tool+cost+digest combined-length breadth (`coordination_ledger_tool_cost_digest_combined_length_breadth`, CLI `ledger-tool-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(tool)` plus `len(str(cost))` plus
`len(digest)`; valid tool id, integer-storage cost >= 0 and
text-storage digest join. State-validity secondary (text
storage), classified only for joined rows;
`lengths_with_*` overlap.

## 85.2 Ledger state+cost+digest combined-length breadth (`coordination_ledger_state_cost_digest_combined_length_breadth`, CLI `ledger-state-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(state)` plus `len(str(cost))` plus
`len(digest)`; text-storage state/digest and
integer-storage cost >= 0 join. Tool-validity secondary
(writers' id rule), classified only for joined rows;
`lengths_with_*` overlap.

## 85.3 Ledger key+tool+state+cost combined-length breadth (`coordination_ledger_key_tool_state_cost_combined_length_breadth`, CLI `ledger-key-tool-state-cost-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(str(cost))`; valid key/tool ids,
text-storage state, and integer-storage cost >= 0 join.
Digest-validity secondary (text storage), classified only
for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase85_reports.py` (breadth and
reconciliation, collision and secondary overlap per
increment, zero cost one-digit, empty/non-writer state and
empty/non-hex digest shape joins, secondary invalid
state/tool/digest, invalid grouped columns and strict
storage types including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
