# Phase 87 · Combined-length matrix completion + max-length opener (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–86. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted.

87.1–87.2 finish the non-window quadruple/quintuple family:
with them, every subset of {key, tool, state, cost, digest}
× window variants {none, window-start, window-seconds, both}
has a combined-length breadth report. 87.3 opens the
max-length family (per-row maximum component length instead
of the sum), starting from the same quadruple as 87.1 so the
two selectors can be compared. Non-window increments have no
lifetime/legacy split and ignore window columns entirely;
joined+invalid reconciles. State/digest contribute character
length for every text-storage value, including empty and
non-writer/non-hex (shape, not validity); cost contributes
`len(str(cost))` for integer-storage cost >= 0 (zero cost one
digit); key/tool must pass the writers' id rule. The omitted
column, where one remains, is the secondary, classified only
for joined rows; secondary failure never makes a joined row
invalid, and `lengths_with_*` overlap. The quintuple has no
secondary column left, hence no `lengths_with_*` fields.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — chat completions refused `chat_completions_disabled`,
responses refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already
known invalid from earlier phases, so Apifuli `gpt-6.3-astra`
was asked and answered in one reply (847 total tokens); no
further rotation needed. It confirmed 87.1–87.2 close the
matrix and suggested max-length breadth as the third
increment (distinct family, no product overflow or
difference-sign conventions), plus the standing pitfalls:
validate storage/id rules before measuring, empty text valid
with length zero, cost integer storage >= 0 measured as
canonical `str(cost)`, invalid counted once, secondary only
for joined rows, missing vs unavailable vs missing-table
kept distinct, counts only. All adopted.

## 87.1 Ledger tool+state+cost+digest combined-length breadth (`coordination_ledger_tool_state_cost_digest_combined_length_breadth`, CLI `ledger-tool-state-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(tool)` plus `len(state)` plus
`len(str(cost))` plus `len(digest)`; valid tool id,
text-storage state/digest, and integer-storage cost >= 0
join. Key-validity secondary (writers' id rule), classified
only for joined rows; `lengths_with_*` overlap. Last
non-window quadruple.

## 87.2 Ledger key+tool+state+cost+digest combined-length breadth (`coordination_ledger_key_tool_state_cost_digest_combined_length_breadth`, CLI `ledger-key-tool-state-cost-digest-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(tool)` plus
`len(state)` plus `len(str(cost))` plus `len(digest)`; valid
key/tool ids, text-storage state/digest, and integer-storage
cost >= 0 join. No secondary column remains, so no
`lengths_with_*` fields. Completes the combined-length
subset × window matrix.

## 87.3 Ledger tool+state+cost+digest max-length breadth (`coordination_ledger_tool_state_cost_digest_max_length_breadth`, CLI `ledger-tool-state-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(state),
len(str(cost)), len(digest))`; same join rules as 87.1.
Key-validity secondary (writers' id rule), classified only
for joined rows; `lengths_with_*` overlap. Collision test
proves the selector is max, not sum (same max via different
argmax columns, all sums different).

Tests: `tests/test_phase87_reports.py` (breadth and
reconciliation, collision and secondary overlap per
increment, max-not-sum collision, quintuple no-secondary
fields, zero cost one-digit, empty/non-writer state and
empty/non-hex digest shape joins, secondary invalid key,
invalid grouped columns and strict storage types including
integer/real/blob/NULL, secondary non-classification for
invalid rows, empty/missing/malformed/partial/CLI/no-values
per increment).

Next: max-length family can continue over the remaining
subsets × window variants; commit/release still await the
owner's decision.
