# Phase 94 · Max-length pairs II (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
continuing the max-length pairs opened in Phase 93. All open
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
secondary, classified only for joined rows; the other two
omitted columns are ignored entirely (not even selected).
Secondary failure never makes a joined row invalid, and
`lengths_with_*` overlap. Secondaries mirror the combined-
length pairs (46.1/45.2/41.2).

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (796
total tokens); no further rotation needed. It confirmed the
order and secondaries below. Adopted pitfalls: max-not-sum
fixtures with unequal lengths, ties, and empty text;
key/tool writers' id rule vs state/digest any text incl.
empty by storage class, NULL/non-text tested separately;
cost integer storage >= 0 only (negative/real/numeric-text/
NULL rejected), zero one digit; a row invalid in both
grouped columns counts invalid once; secondary only on
joined rows; `lengths_with_*` overlap, not a partition;
ignored columns omitted from the projection so malformed or
extreme ignored values cannot affect results; read-only
counts-only including error paths, missing vs malformed vs
missing-table kept distinct with no file creation.

## 94.1 Ledger key+digest max-length breadth (`coordination_ledger_key_digest_max_length_breadth`, CLI `ledger-key-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(digest))`; valid key id
and text-storage digest join. Tool-validity secondary
(writers' id rule), classified only for joined rows. State
and cost are neither grouped nor secondary and are ignored
entirely.

## 94.2 Ledger tool+state max-length breadth (`coordination_ledger_tool_state_max_length_breadth`, CLI `ledger-tool-state-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(state))`; valid tool
id and text-storage state join. Key-validity secondary
(writers' id rule), classified only for joined rows. Cost
and digest are neither grouped nor secondary and are ignored
entirely.

## 94.3 Ledger tool+cost max-length breadth (`coordination_ledger_tool_cost_max_length_breadth`, CLI `ledger-tool-cost-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(str(cost)))`; valid
tool id and integer-storage cost >= 0 join. State-class
secondary (known reserved/settled/released/unknown text /
other text incl. empty / non-text), classified only for
joined rows. Key and digest are neither grouped nor
secondary and are ignored entirely.

Tests: `tests/test_phase94_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary/ignored columns excluded
from the maximum, zero cost one-digit, empty state/digest
shape join, invalid grouped columns and strict storage types
including integer/real/blob/NULL and both-columns-invalid
counted once, secondary non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).

Next: max-length pairs continue (tool+digest, state+cost,
state+digest, cost+digest), then singles and window
variants; commit/release still await the owner's decision.
