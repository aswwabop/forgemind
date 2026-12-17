# Phase 100 · Max-length key+tool+state+cost window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
100.1–100.3 continue the max-length window variants (Phase 98
quintuple, Phase 99 tool+state+cost+digest) with the second
quadruple, key+tool+state+cost (the 85.3 non-window
quadruple), in all three window modes. Window digit lengths
are additional axes inside the row-wise maximum: both windows,
window-start only, window-seconds only. The excluded window
column's validity is still required; only its digit length
stays out of the maximum. Digest is the remaining column and
is the secondary: text-storage validity (empty valid)
classified only on joined rows, never entering the maximum
and never making a row invalid. All open `mode=ro` in one
snapshot (missing file is `coordination_db_missing` and
creates nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, digest, window, or
length value is ever emitted. Both window NULL is lifetime,
disjoint and unclassified (legacy tables without window
columns are all lifetime); one-NULL is invalid;
joined+lifetime+invalid reconciles. Key/tool must pass the
writers' id rule; state contributes character length for
every text-storage value, including empty and non-writer
(shape, not validity); cost contributes `len(str(cost))` for
integer-storage cost >= 0 (zero one digit); valid window is
finite `window_start >= 0` and `0 < window_seconds <= 366
days` with strict storage types, fractional values truncating
toward zero for digit length (sub-second one digit). An
invalid grouped column or invalid window counts once and
digest is never classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried first —
chat refused `chat_completions_disabled`, responses refused
HTTP 403 `client_not_allowed` (client restriction, not key
failure); freegg's token was already known invalid from
earlier phases, so Apifuli `gpt-6.3-astra` was asked and
answered in one reply (801 total tokens); no further rotation
needed. Adopted: key+tool+state+cost in both/start/seconds
modes without rotating quadruples between increments, digest
text-storage validity as secondary on joined rows only (not
digest length, not a max axis; key is now a primary axis,
unlike Phase 99), excluded window column still validated,
strict storage types checked before any conversion with no
cast coercion, 366-day boundary (31,622,400 seconds)
inclusive, max-not-sum collision proofs with different argmax
axes, digit-length exclusion proofs for the single-window
variants, overlong valid secondary digest proving it neither
invalidates nor enters the maximum, counts-only output.

## 100.1 Ledger key+tool+state+cost+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_state_cost_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-cost-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool),
len(state), len(str(cost)), len(str(int(window_start))),
len(str(int(window_seconds))))`; digest validity secondary.

## 100.2 Ledger key+tool+state+cost+window-start max-length breadth (`coordination_ledger_key_tool_state_cost_window_start_max_length_breadth`, CLI `ledger-key-tool-state-cost-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; digest validity
secondary.

## 100.3 Ledger key+tool+state+cost+window-seconds max-length breadth (`coordination_ledger_key_tool_state_cost_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-cost-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; digest validity
secondary.

Tests: `tests/test_phase100_reports.py` (12 tests: breadth
and reconciliation per variant with 16 grouped-column invalid
rows, 9 invalid-window rows including excluded-column
invalidity, 2 lifetime rows and digest secondary counts;
max-not-sum collisions reaching the bucket via state, start
digits and seconds digits with valid/invalid digest overlap
and an overlong valid secondary digest; digit-length
exclusion proofs for both single-window variants; 366-day
boundary; empty state shape join; zero cost/start and
sub-second; legacy; empty/missing/malformed/partial/CLI/
no-values per variant).

Next: max-length window variants for the remaining
quadruples (key+tool+state+digest both/start/seconds first),
then triples/pairs/singles; commit/release still await the
owner's decision.
