# Phase 97 · Max-length state/cost/digest singles (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
97.1–97.3 finish the max-length singles opened in Phase 96; with
key/tool from 96.2–96.3, all five max-length singles are complete
and the max-length family covers every non-empty subset of
{key, tool, state, cost, digest} without window columns. All open
`mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing; malformed/partial
schema is `coordination_db_unavailable`; a missing table is
zeros). Counts only: no key, tool, state, cost, digest, window,
or length value is ever emitted. Non-window increments have no
lifetime/legacy split and ignore window columns entirely;
joined+invalid reconciles. State/digest contribute character
length for every text-storage value, including empty and
non-writer/non-hex (shape, not validity); cost contributes
`len(str(cost))` for integer-storage cost >= 0 (zero cost one
digit); key/tool secondaries must pass the writers' id rule. One
omitted column is the secondary, classified only for joined rows;
the remaining omitted columns are ignored entirely (not even
selected). Secondary failure never makes a joined row invalid,
and `lengths_with_*` overlap. Secondaries are chosen to add new
views rather than repeat the plain length breadths: state and
cost take key validity (plain state-length 36.3 and
cost-digit-length 35.3 use tool), digest takes tool validity
(plain digest-length 31.2 uses state categories).

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried first —
responses refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already known
invalid from earlier phases, so Apifuli `gpt-6.3-astra` was
asked and answered in one reply (1039 total tokens); no further
rotation needed. It confirmed the state→cost→digest order. Its
proposed secondaries were length-bucket rotations, which do not
match this family's validity-classification secondary shape, so
they were not adopted; the key/key/tool validity secondaries
above were picked locally against the plain-length secondaries.
Adopted pitfalls: shape not semantics for state/digest (empty
text is a real zero-length bucket, distinct from no eligible
rows); storage type before content, no coercion of cost
(real including 100.0, numeric text, blob, NULL, negative
rejected; zero one digit); secondary only on joined rows, never
in the grouping, `lengths_with_*` not a partition; only grouped
plus secondary columns selected, so malformed ignored values
cannot affect results; missing vs malformed vs missing-table
kept distinct, read-only, counts only. Its snapshot note is
already satisfied by the shared `_ro_snapshot` helper; each
report reads in one query.

## 97.1 Ledger state max-length breadth (`coordination_ledger_state_max_length_breadth`, CLI `ledger-state-max-length-breadth-report`)

Entries grouped by `len(state)` (the single-column maximum);
every text-storage state joins. Key-validity secondary (writers'
id rule), classified only for joined rows. Tool, cost and digest
are neither grouped nor secondary and are ignored entirely.

## 97.2 Ledger cost max-length breadth (`coordination_ledger_cost_max_length_breadth`, CLI `ledger-cost-max-length-breadth-report`)

Entries grouped by `len(str(cost))` (the single-column maximum);
integer-storage cost >= 0 joins. Key-validity secondary
(writers' id rule), classified only for joined rows. Tool, state
and digest are neither grouped nor secondary and are ignored
entirely.

## 97.3 Ledger digest max-length breadth (`coordination_ledger_digest_max_length_breadth`, CLI `ledger-digest-max-length-breadth-report`)

Entries grouped by `len(digest)` (the single-column maximum);
every text-storage digest joins. Tool-validity secondary
(writers' id rule), classified only for joined rows. Key, state
and cost are neither grouped nor secondary and are ignored
entirely.

Tests: `tests/test_phase97_reports.py` (12 tests: breadth and
reconciliation, same-length collision with secondary overlap per
increment, very long secondary/ignored columns excluded from the
grouping, empty state/digest shape join, zero cost one-digit,
invalid grouped columns and strict storage types including
integer/real/blob/NULL, secondary non-classification for invalid
rows, empty/missing/malformed/partial/CLI/no-values per
increment).

Next: max-length window variants (subsets × window-start /
window-seconds / both), then commit/release still await the
owner's decision.
