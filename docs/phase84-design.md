# Phase 84 · Non-window triples III (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–83. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 82–83 opened the non-window triple family
(key+tool+state/cost/digest, key+state+cost/digest); 84.1
completes the key-led triples and 84.2–84.3 open the
tool-led family, leaving tool+cost+digest and
state+cost+digest (plus quadruples/quintuple) for later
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
84.1 key+cost+digest with tool-validity secondary, then
tool+state+cost with key-validity secondary and
tool+state+digest with cost-validity secondary, secondary
classified only for joined rows, counts-only/read-only.
Standing pitfalls also apply: empty state/digest joins,
invalid ids and negative/non-integer cost rejected, strict
storage types, summed-length buckets with intentional
collisions, secondary never classified for invalid rows,
secondary failure never makes a joined row invalid.

## 84.1 Ledger key+cost+digest combined-length breadth (`coordination_ledger_key_cost_digest_combined_length_breadth`, CLI `ledger-key-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(str(cost))` plus
`len(digest)`; valid key id, integer-storage cost >= 0 and
text-storage digest join. Tool-validity secondary
(writers' id rule), classified only for joined rows;
`lengths_with_*` overlap.

## 84.2 Ledger tool+state+cost combined-length breadth (`coordination_ledger_tool_state_cost_combined_length_breadth`, CLI `ledger-tool-state-cost-combined-length-breadth-report`)

Entries grouped by `len(tool)` plus `len(state)` plus
`len(str(cost))`; valid tool id, text-storage state, and
integer-storage cost >= 0 join. Key-validity secondary
(writers' id rule), classified only for joined rows;
`lengths_with_*` overlap.

## 84.3 Ledger tool+state+digest combined-length breadth (`coordination_ledger_tool_state_digest_combined_length_breadth`, CLI `ledger-tool-state-digest-combined-length-breadth-report`)

Entries grouped by `len(tool)` plus `len(state)` plus
`len(digest)`; valid tool id and text-storage state/digest
join. Cost-validity secondary (integer-storage >= 0),
classified only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase84_reports.py` (breadth and
reconciliation, collision and secondary overlap per
increment, zero cost one-digit, empty/non-writer state and
empty/non-hex digest shape joins, secondary invalid
tool/key/cost, invalid grouped columns and strict storage
types including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
