# Phase 92 · Max-length triples IV (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
finishing the max-length triples from 89.3–91.3: all ten
{key, tool, state, cost, digest} triples now have a max-length
report. All open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, tool, state,
cost, digest, window, or length value is ever emitted.
Non-window increments have no lifetime/legacy split and ignore
window columns entirely; joined+invalid reconciles.
State/digest contribute character length for every
text-storage value, including empty and non-writer/non-hex
(shape, not validity); cost contributes `len(str(cost))` for
integer-storage cost >= 0 (zero cost one digit); key/tool must
pass the writers' id rule. One omitted column is the
secondary, classified only for joined rows; the other omitted
column is ignored entirely (not even selected). Secondary
failure never makes a joined row invalid, and `lengths_with_*`
overlap.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — chat refused `chat_completions_disabled` (client
restriction, not key failure); freegg's token was already
known invalid from earlier phases, so Apifuli `gpt-6.3-astra`
was asked and answered in one reply (627 total tokens); no
further rotation needed. It confirmed the 92.1–92.3 order and
secondaries, plus pitfalls: writers' id rule for key/tool
wherever validated and never for state/digest, state/digest
any text incl. empty/non-writer/non-hex by shape, cost
integer storage >= 0 only with zero one digit and numeric
text/real rejected, invalid counted once with joined+invalid
reconciliation, secondary classified only after joining and
never retroactively invalidating, ignored column not
selected/validated/depended on, read-only counts-only, and
missing vs malformed vs missing-table kept distinct. All
adopted.

## 92.1 Ledger tool+state+digest max-length breadth (`coordination_ledger_tool_state_digest_max_length_breadth`, CLI `ledger-tool-state-digest-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(state), len(digest))`;
valid tool id and text-storage state/digest join.
Key-validity secondary (writers' id rule), classified only
for joined rows. Cost is neither grouped nor secondary and is
ignored entirely.

## 92.2 Ledger tool+cost+digest max-length breadth (`coordination_ledger_tool_cost_digest_max_length_breadth`, CLI `ledger-tool-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(str(cost)), len(digest))`;
valid tool id, integer-storage cost >= 0, and text-storage
digest join. Key-validity secondary (writers' id rule),
classified only for joined rows. State is neither grouped nor
secondary and is ignored entirely.

## 92.3 Ledger state+cost+digest max-length breadth (`coordination_ledger_state_cost_digest_max_length_breadth`, CLI `ledger-state-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(state), len(str(cost)), len(digest))`;
text-storage state/digest and integer-storage cost >= 0
join. Tool-validity secondary (writers' id rule), classified
only for joined rows. Key is neither grouped nor secondary
and is ignored entirely.

Tests: `tests/test_phase92_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary/ignored column excluded
from the maximum, zero cost one-digit, empty state/digest
shape joins, invalid grouped columns and strict storage types
including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).

Next: max-length pairs/singles and window variants can
follow; commit/release still await the owner's decision.
