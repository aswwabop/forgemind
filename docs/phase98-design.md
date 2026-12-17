# Phase 98 · Max-length quintuple window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
98.1–98.3 open the max-length window variants left by Phase 97
(all non-empty subsets of {key, tool, state, cost, digest}
without windows are complete) with the full quintuple in all
three window modes. Window digit lengths are additional axes
inside the row-wise maximum, mirroring how the combined-length
family adds them to the sum: both windows, window-start only,
window-seconds only. The excluded window column's validity is
still required; only its digit length stays out of the maximum.
All open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing; malformed/partial
schema is `coordination_db_unavailable`; a missing table is
zeros). Counts only: no key, tool, state, cost, digest, window,
or length value is ever emitted. Both window NULL is lifetime,
disjoint and unclassified (legacy tables without window columns
are all lifetime); one-NULL is invalid; joined+lifetime+invalid
reconciles. Key/tool must pass the writers' id rule; state/digest
contribute character length for every text-storage value,
including empty and non-writer/non-hex (shape, not validity);
cost contributes `len(str(cost))` for integer-storage cost >= 0
(zero one digit); valid window is finite `window_start >= 0`
and `0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(sub-second one digit). No secondary column remains, so there
are no `lengths_with_*` fields; an invalid grouped column or
invalid window counts once.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried first —
responses refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already known
invalid from earlier phases, so Apifuli `gpt-6.3-astra` was
asked and answered in one reply (1141 total tokens); no further
rotation needed. Adopted: window digit lengths as extra operands
inside `max()` rather than added afterward, quintuple
both/start/seconds as the first three increments, excluded
window column still validated, strict storage types with no
cast coercion, 366-day boundary inclusive, max-not-sum collision
proofs with different argmax axes, digit-length exclusion proofs
for the single-window variants. Not adopted: its suggestion
that lifetime rows join with window contribution 0 — lifetime
stays disjoint and unclassified, as in every earlier window
family.

## 98.1 Ledger key+tool+state+cost+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_state_cost_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool), len(state),
len(str(cost)), len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`.

## 98.2 Ledger key+tool+state+cost+digest+window-start max-length breadth (`coordination_ledger_key_tool_state_cost_digest_window_start_max_length_breadth`, CLI `ledger-key-tool-state-cost-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded.

## 98.3 Ledger key+tool+state+cost+digest+window-seconds max-length breadth (`coordination_ledger_key_tool_state_cost_digest_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-cost-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded.

Tests: `tests/test_phase98_reports.py` (12 tests: breadth and
reconciliation per variant with 20 grouped-column invalid rows,
9 invalid-window rows including excluded-column invalidity, 2
lifetime rows and no secondary fields; max-not-sum collisions
reaching the bucket via state, start digits and seconds digits;
digit-length exclusion proofs for both single-window variants;
366-day boundary; empty state/digest shape join; zero
cost/start and sub-second; legacy; empty/missing/malformed/
partial/CLI/no-values per variant).

Next: max-length window variants for the remaining subsets
(quadruples both/start/seconds first), then commit/release
still await the owner's decision.
