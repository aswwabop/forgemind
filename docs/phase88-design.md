# Phase 88 · Max-length key-led quadruples (unreleased)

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
was asked and answered in one reply (1097 total tokens); no
further rotation needed. It confirmed the 88.1–88.3 order and
complementary secondaries, plus pitfalls: prove max-not-sum
with unequal rows, ties across different argmax columns and
secondary states without fan-out, empty text valid with
length zero, zero cost one digit with strict integer storage
(also when cost is the secondary), writers' id rule not
applied to state/digest, secondary classified only on joined
rows, missing vs unavailable vs missing-table kept distinct,
counts only. All adopted; its window-matrix remark does not
apply to these non-window increments.

## 88.1 Ledger key+tool+state+cost max-length breadth (`coordination_ledger_key_tool_state_cost_max_length_breadth`, CLI `ledger-key-tool-state-cost-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(state),
len(str(cost)))`; valid key/tool ids, text-storage state, and
integer-storage cost >= 0 join. Digest-validity secondary
(text storage, empty valid), classified only for joined rows.

## 88.2 Ledger key+tool+state+digest max-length breadth (`coordination_ledger_key_tool_state_digest_max_length_breadth`, CLI `ledger-key-tool-state-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(state),
len(digest))`; valid key/tool ids and text-storage
state/digest join. Cost-validity secondary (integer storage
>= 0, zero valid), classified only for joined rows.

## 88.3 Ledger key+tool+cost+digest max-length breadth (`coordination_ledger_key_tool_cost_digest_max_length_breadth`, CLI `ledger-key-tool-cost-digest-max-length-breadth-report`)

Entries grouped by `max(len(key), len(tool), len(str(cost)),
len(digest))`; valid key/tool ids, integer-storage cost >= 0,
and text-storage digest join. State-validity secondary (text
storage, empty valid), classified only for joined rows.

Tests: `tests/test_phase88_reports.py` (12 tests: breadth and
reconciliation, max-not-sum collision with secondary overlap
per increment, zero cost one-digit, empty state/digest shape
joins, invalid grouped columns and strict storage types
including integer/real/blob/NULL, secondary non-classification
for invalid rows, empty/missing/malformed/partial/CLI/
no-values per increment).

Next: max-length family can continue with the remaining
quadruple (key+state+cost+digest), the quintuple, then
triples and window variants; commit/release still await the
owner's decision.
