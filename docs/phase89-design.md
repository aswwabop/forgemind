# Phase 89 · Max-length final quadruple, quintuple, first triple (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
continuing the max-length family opened in 87.3. All open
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
pass the writers' id rule. The omitted column is the
secondary, classified only for joined rows; secondary failure
never makes a joined row invalid, and `lengths_with_*`
overlap.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first and refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already
known invalid from earlier phases, so Apifuli `gpt-6.3-astra`
was asked and answered in one reply (1219 total tokens); no
further rotation needed. It confirmed the 89.1–89.3 order and
secondaries, plus pitfalls: secondary columns never enter the
maximum (test a very long secondary), grouped cost strict
integer storage with no coercion, invalid grouped rows count
once, character not byte lengths, empty text valid with
length zero, zero cost one digit, missing vs unavailable vs
missing-table kept distinct, counts only, and in 89.3 digest
is neither grouped nor secondary so changing it (including
storage type) must not affect the report. All adopted.

## 89.1 Ledger key+state+cost+digest max-length breadth (`coordination_ledger_key_state_cost_digest_max_length_breadth`, CLI `ledger-key-state-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(state), len(str(cost)),
len(digest))`; valid key id, text-storage state/digest, and
integer-storage cost >= 0 join. Tool-validity secondary
(writers' id rule), classified only for joined rows. This
completes the five max-length quadruples.

## 89.2 Ledger key+tool+state+cost+digest max-length breadth (`coordination_ledger_key_tool_state_cost_digest_max_length_breadth`, CLI `ledger-key-tool-state-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(state),
len(str(cost)), len(digest))`; valid key/tool ids,
text-storage state/digest, and integer-storage cost >= 0
join. No secondary column remains, so no `lengths_with_*`
fields.

## 89.3 Ledger key+tool+state max-length breadth (`coordination_ledger_key_tool_state_max_length_breadth`, CLI `ledger-key-tool-state-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(state))`;
valid key/tool ids and text-storage state join.
Cost-validity secondary (integer storage >= 0, zero valid),
classified only for joined rows. Digest is neither grouped
nor secondary and is ignored entirely (not even selected),
opening the max-length triples.

Tests: `tests/test_phase89_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, very long secondary excluded from the maximum,
quintuple has no secondary fields, digest storage type
ignored in 89.3, zero cost one-digit, empty state/digest shape
joins, invalid grouped columns and strict storage types
including integer/real/blob/NULL, secondary non-classification
for invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).

Next: max-length triples can continue (key+tool+cost,
key+tool+digest, key+state+cost, …), then pairs/singles and
window variants; commit/release still await the owner's
decision.
