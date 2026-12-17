# Phase 96 · Max-length cost+digest pair and key/tool singles (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
96.1 finishes the max-length pairs opened in Phase 93; 96.2–96.3
open the max-length singles. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, tool, state, cost,
digest, window, or length value is ever emitted. Non-window
increments have no lifetime/legacy split and ignore window
columns entirely; joined+invalid reconciles. State/digest
contribute character length for every text-storage value,
including empty and non-writer/non-hex (shape, not validity);
cost contributes `len(str(cost))` for integer-storage cost >= 0
(zero cost one digit); key/tool must pass the writers' id rule.
One omitted column is the secondary, classified only for joined
rows; the remaining omitted columns are ignored entirely (not
even selected). Secondary failure never makes a joined row
invalid, and `lengths_with_*` overlap. The 96.1 secondary
mirrors the combined-length pair (49.1).

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried first —
responses refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already known
invalid from earlier phases, so Apifuli `gpt-6.3-astra` was
asked and answered in one reply (1514 total tokens); no further
rotation needed. It confirmed the order and secondaries below,
noting the singles add key→tool and tool→key views rather than
repeating the existing state-secondary key/tool length breadths
(29.2/30.2). Adopted pitfalls: storage type before content, no
coercion of cost (real/text/blob/NULL/negative rejected, zero
one digit); writers' id rule for key/tool including secondary
use, never for state/digest, empty digest valid; 96.1 groups by
the maximum alone, not sum or a two-dimensional bucket; invalid
once even when both grouped columns fail; secondary only on
joined rows, never in the maximum, `lengths_with_*` not a
partition; only grouped plus secondary columns selected, so
malformed ignored values cannot affect results; missing vs
malformed vs missing-table kept distinct, read-only, counts
only. Its snapshot note is already satisfied by the shared
`_ro_snapshot` helper; each report reads in one query.

## 96.1 Ledger cost+digest max-length breadth (`coordination_ledger_cost_digest_max_length_breadth`, CLI `ledger-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(str(cost)), len(digest))`;
integer-storage cost >= 0 and text-storage digest join.
Key-validity secondary (writers' id rule), classified only for
joined rows. Tool and state are neither grouped nor secondary
and are ignored entirely. This completes the ten max-length
pairs.

## 96.2 Ledger key max-length breadth (`coordination_ledger_key_max_length_breadth`, CLI `ledger-key-max-length-breadth-report`)

Entries grouped by `len(key)` (the single-column maximum);
valid key id joins. Tool-validity secondary (writers' id
rule), classified only for joined rows. State, cost and digest
are neither grouped nor secondary and are ignored entirely.

## 96.3 Ledger tool max-length breadth (`coordination_ledger_tool_max_length_breadth`, CLI `ledger-tool-max-length-breadth-report`)

Entries grouped by `len(tool)` (the single-column maximum);
valid tool id joins. Key-validity secondary (writers' id
rule), classified only for joined rows. State, cost and digest
are neither grouped nor secondary and are ignored entirely.

Tests: `tests/test_phase96_reports.py` (12 tests: breadth and
reconciliation, max-not-sum / same-length collision with
secondary overlap per increment, very long secondary/ignored
columns excluded from the grouping, zero cost one-digit, empty
digest shape join, invalid grouped columns and strict storage
types including integer/real/blob/NULL and both-columns-invalid
counted once, secondary non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per increment).

Next: max-length singles finish with state/cost/digest, then
window variants; commit/release still await the owner's
decision.
