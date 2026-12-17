# Phase 93 · Max-length pairs I (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
opening the max-length pairs after the triples completed in
89.3–92.3. All open `mode=ro` in one snapshot (missing file is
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
secondary, classified only for joined rows; the other two
omitted columns are ignored entirely (not even selected).
Secondary failure never makes a joined row invalid, and
`lengths_with_*` overlap. Secondaries mirror the combined-
length pairs (38.3/44.2/40.2).

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (2233
total tokens); no further rotation needed. Its first table
treated key as identity rather than a length axis, but its
own scope check corrected that: with five length axes the
canonical pairs begin (key,tool), (key,state), (key,cost),
with three omitted columns. Adopted pitfalls: exact writers'
id rule with no trimming/substitute regex, state/digest any
text incl. empty by storage class, cost integer storage
>= 0 only with zero one digit and negative/real/text
rejected, invalid counted once even with multiple defects,
secondary evaluated only on joined rows and never
retroactively invalidating, ignored columns not
selected/validated/depended on (changing their values/types
must not change results), read-only counts-only including
diagnostics, and missing vs malformed vs missing-table kept
distinct with no sidecar creation on the missing path.

## 93.1 Ledger key+tool max-length breadth (`coordination_ledger_key_tool_max_length_breadth`, CLI `ledger-key-tool-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool))`; valid key and
tool ids join. State-class secondary (known
reserved/settled/released/unknown text / other text incl.
empty / non-text), classified only for joined rows. Cost and
digest are neither grouped nor secondary and are ignored
entirely.

## 93.2 Ledger key+state max-length breadth (`coordination_ledger_key_state_max_length_breadth`, CLI `ledger-key-state-max-length-breadth-report`)

Entries grouped by `max(len(key), len(state))`; valid key id
and text-storage state join. Tool-validity secondary
(writers' id rule), classified only for joined rows. Cost
and digest are neither grouped nor secondary and are ignored
entirely.

## 93.3 Ledger key+cost max-length breadth (`coordination_ledger_key_cost_max_length_breadth`, CLI `ledger-key-cost-max-length-breadth-report`)

Entries grouped by `max(len(key), len(str(cost)))`; valid
key id and integer-storage cost >= 0 join. State-class
secondary (known / other text incl. empty / non-text),
classified only for joined rows. Tool and digest are neither
grouped nor secondary and are ignored entirely.

Tests: `tests/test_phase93_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary/ignored columns excluded
from the maximum, zero cost one-digit, empty state shape
join, invalid grouped columns and strict storage types
including integer/real/blob/NULL, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).

Next: max-length pairs continue (key+digest, tool+state,
tool+cost, …), then singles and window variants;
commit/release still await the owner's decision.
