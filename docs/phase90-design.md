# Phase 90 · Max-length triples II (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
continuing the max-length triples opened in 89.3. All open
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
first and refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already
known invalid from earlier phases, so Apifuli `gpt-6.3-astra`
was asked and answered in one reply (921 total tokens); no
further rotation needed. It confirmed the 90.1–90.3 order and
secondaries, plus pitfalls: missing vs unavailable vs
missing-table kept distinct, integer storage distinguished
from numeric text/real/blob/NULL, empty state/digest valid
with length zero, key/tool writers' rule not loosened,
multiple invalid dimensions count once, secondaries only for
joined rows, tied maxima from different argmax columns,
`lengths_with_*` overlap is not a partition, ignored fields
must not affect the report, counts only. All adopted.

## 90.1 Ledger key+tool+cost max-length breadth (`coordination_ledger_key_tool_cost_max_length_breadth`, CLI `ledger-key-tool-cost-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(str(cost)))`;
valid key/tool ids and integer-storage cost >= 0 join.
State-class secondary (known / other text incl. empty /
non-text), classified only for joined rows. Digest is
neither grouped nor secondary and is ignored entirely.

## 90.2 Ledger key+tool+digest max-length breadth (`coordination_ledger_key_tool_digest_max_length_breadth`, CLI `ledger-key-tool-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(digest))`;
valid key/tool ids and text-storage digest join.
Cost-validity secondary (integer storage >= 0, zero valid),
classified only for joined rows. State is neither grouped
nor secondary and is ignored entirely.

## 90.3 Ledger key+state+cost max-length breadth (`coordination_ledger_key_state_cost_max_length_breadth`, CLI `ledger-key-state-cost-max-length-breadth-report`)

Entries grouped by `max(len(key), len(state), len(str(cost)))`;
valid key id, text-storage state, and integer-storage
cost >= 0 join. Tool-validity secondary (writers' id rule),
classified only for joined rows. Digest is neither grouped
nor secondary and is ignored entirely.

Tests: `tests/test_phase90_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary/ignored column excluded
from the maximum, ignored column storage type has no effect,
zero cost one-digit, empty state/digest shape joins, invalid
grouped columns and strict storage types including
integer/real/blob/NULL, secondary non-classification for
invalid rows, empty/missing/malformed/partial/CLI/no-values
per increment).

Next: max-length triples can continue (key+state+digest,
key+cost+digest, tool+state+cost, …), then pairs/singles and
window variants; commit/release still await the owner's
decision.
