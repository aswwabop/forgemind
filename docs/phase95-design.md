# Phase 95 · Max-length pairs III (unreleased)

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
length pairs (47.1/43.2/48.1).

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (1357
total tokens); no further rotation needed. It confirmed the
order and secondaries below. Adopted pitfalls: strict stored
types by storage class, not coercibility (numeric-looking
text, real, blob, NULL rejected where inappropriate);
writers' id rule for key/tool including secondary use, never
for state/digest; empty state/digest valid, so 95.3 has a
zero bucket while 95.2 cannot (cost 0 is one digit); cost
decimal digit length, not magnitude; invalid once even when
both grouped columns fail; secondary only on joined rows and
never in the maximum; ignored columns omitted from the
projection so malformed ignored values cannot affect
results; grouping by the maximum alone, with unequal-length,
tie, and same-maximum fixtures; missing vs malformed vs
missing-table kept distinct, read-only, counts only.

## 95.1 Ledger tool+digest max-length breadth (`coordination_ledger_tool_digest_max_length_breadth`, CLI `ledger-tool-digest-max-length-breadth-report`)

Entries grouped by `max(len(tool), len(digest))`; valid tool
id and text-storage digest join. Key-validity secondary
(writers' id rule), classified only for joined rows. State
and cost are neither grouped nor secondary and are ignored
entirely.

## 95.2 Ledger state+cost max-length breadth (`coordination_ledger_state_cost_max_length_breadth`, CLI `ledger-state-cost-max-length-breadth-report`)

Entries grouped by `max(len(state), len(str(cost)))`;
text-storage state and integer-storage cost >= 0 join.
Tool-validity secondary (writers' id rule), classified only
for joined rows. Key and digest are neither grouped nor
secondary and are ignored entirely.

## 95.3 Ledger state+digest max-length breadth (`coordination_ledger_state_digest_max_length_breadth`, CLI `ledger-state-digest-max-length-breadth-report`)

Entries grouped by `max(len(state), len(digest))`;
text-storage state and digest join, including the zero
bucket for empty+empty. Key-validity secondary (writers' id
rule), classified only for joined rows. Tool and cost are
neither grouped nor secondary and are ignored entirely.

Tests: `tests/test_phase95_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary/ignored columns excluded
from the maximum, zero cost one-digit, empty state/digest
shape join including the zero bucket, invalid grouped columns
and strict storage types including integer/real/blob/NULL and
both-columns-invalid counted once, secondary
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).

Next: max-length pairs finish with cost+digest, then singles
and window variants; commit/release still await the owner's
decision.
