# Phase 91 · Max-length triples III (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
continuing the max-length triples from 89.3–90.3. All open
`mode=ro` in one snapshot (missing file is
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
first — chat refused `chat_completions_disabled`, responses
refused HTTP 403 `client_not_allowed` (client restriction,
not key failure); freegg's token was already known invalid
from earlier phases, so Apifuli `gpt-6.3-astra` was asked and
answered in one reply (798 total tokens); no further rotation
needed. It confirmed the 91.1–91.3 order and secondaries, plus
pitfalls: key/tool writers' rule wherever classified,
state/digest any text incl. empty with no content rules, cost
integer storage only with no coercion from numeric text/real
and zero width one, primary-invalid counted once with
joined+invalid reconciliation, secondary only for joined rows
and never altering primary validity, ignored column untouched
(not selected/validated/measured), read-only counts-only, and
missing vs malformed vs missing-table kept distinct. All
adopted.

## 91.1 Ledger key+state+digest max-length breadth (`coordination_ledger_key_state_digest_max_length_breadth`, CLI `ledger-key-state-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(state), len(digest))`;
valid key id and text-storage state/digest join.
Tool-validity secondary (writers' id rule), classified only
for joined rows. Cost is neither grouped nor secondary and is
ignored entirely.

## 91.2 Ledger key+cost+digest max-length breadth (`coordination_ledger_key_cost_digest_max_length_breadth`, CLI `ledger-key-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(str(cost)), len(digest))`;
valid key id, integer-storage cost >= 0, and text-storage
digest join. Tool-validity secondary (writers' id rule),
classified only for joined rows. State is neither grouped nor
secondary and is ignored entirely.

## 91.3 Ledger tool+state+cost max-length breadth (`coordination_ledger_tool_state_cost_max_length_breadth`, CLI `ledger-tool-state-cost-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(state), len(str(cost)))`;
valid tool id, text-storage state, and integer-storage
cost >= 0 join. Key-validity secondary (writers' id rule),
classified only for joined rows. Digest is neither grouped
nor secondary and is ignored entirely.

Tests: `tests/test_phase91_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary/ignored column excluded
from the maximum, zero cost one-digit, empty state/digest
shape joins, invalid grouped columns and strict storage types
including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).

Next: max-length triples can continue (tool+state+digest,
tool+cost+digest, state+cost+digest), then pairs/singles and
window variants; commit/release still await the owner's
decision.
