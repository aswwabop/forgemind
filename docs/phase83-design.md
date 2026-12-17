# Phase 83 · Non-window triples II (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–82. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

Phase 82 opened the non-window triple family
(key+tool+state, key+tool+cost); 83.1 completes the
key+tool family and 83.2–83.3 open the key+state family,
leaving key+cost+digest, the tool-led triples, and
state+cost+digest (plus quadruples/quintuple) for later
phases. Non-window increments have no lifetime/legacy split
and ignore window columns entirely; joined+invalid
reconciles. State/digest contribute character length for
every text-storage value, including empty and
non-writer/non-hex (shape, not validity); cost contributes
`len(str(cost))` for integer-storage cost >= 0 (zero cost
one digit); key/tool must pass the writers' id rule.

GPT rotation this phase: 星驰 was already known hanging and
freegg's token invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (687
tokens); no further rotation needed. Its adopted advice:
83.1 completes key+tool with cost-validity secondary, then
key+state+cost and key+state+digest, secondary classified
only for joined rows, counts-only/read-only. Its proposed
digest-status secondary for 83.2 was not adopted — tool
validity (writers' id rule) mirrors the window-bearing
versions of these triples instead, keeping one secondary
taxonomy. Standing pitfalls also apply: empty state/digest
joins, invalid ids and negative/non-integer cost rejected,
strict storage types, summed-length buckets with
intentional collisions, secondary never classified for
invalid rows.

## 83.1 Ledger key+tool+digest combined-length breadth (`coordination_ledger_key_tool_digest_combined_length_breadth`, CLI `ledger-key-tool-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(digest)`; valid key/tool ids and text-storage digest
join. Cost-validity secondary (integer-storage >= 0),
classified only for joined rows; `lengths_with_*` overlap.

## 83.2 Ledger key+state+cost combined-length breadth (`coordination_ledger_key_state_cost_combined_length_breadth`, CLI `ledger-key-state-cost-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(state)` plus
`len(str(cost))`; valid key id, text-storage state, and
integer-storage cost >= 0 join. Tool-validity secondary
(writers' id rule), classified only for joined rows;
`lengths_with_*` overlap.

## 83.3 Ledger key+state+digest combined-length breadth (`coordination_ledger_key_state_digest_combined_length_breadth`, CLI `ledger-key-state-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(state)` plus
`len(digest)`; valid key id and text-storage state/digest
join. Tool-validity secondary (writers' id rule),
classified only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase83_reports.py` (breadth and
reconciliation, collision and secondary overlap per
increment, zero cost one-digit, empty/non-writer state and
empty/non-hex digest shape joins, secondary invalid
cost/tool, invalid grouped columns and strict storage
types including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
