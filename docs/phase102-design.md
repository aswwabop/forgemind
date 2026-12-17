# Phase 102 · Max-length key+tool+cost+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
102.1–102.3 continue the max-length window variants (Phase 98
quintuple, Phase 99 tool+state+cost+digest, Phase 100
key+tool+state+cost, Phase 101 key+tool+state+digest) with
the fourth quadruple, key+tool+cost+digest, in all three
window modes. Window digit lengths are additional axes inside
the row-wise maximum: both windows, window-start only,
window-seconds only. The excluded window column's validity is
still required; only its digit length stays out of the
maximum. State is the remaining column and is the secondary:
text-storage validity (empty valid; non-text invalid)
classified only on joined rows, never entering the maximum
and never making a row invalid. All open `mode=ro` in one
snapshot (missing file is `coordination_db_missing` and
creates nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, cost, digest, state, window, or
length value is ever emitted. Both window NULL is lifetime,
disjoint and unclassified (legacy tables without window
columns are all lifetime); one-NULL is invalid;
joined+lifetime+invalid reconciles. Key/tool must pass the
writers' id rule; cost is integer storage >= 0 (integral
reals and numeric text invalid, no cast coercion) counted by
digit length, zero one digit; digest contributes character
length for every text-storage value, including empty and
non-hex (shape, not validity); valid window is finite
`window_start >= 0` and `0 < window_seconds <= 366 days`
with strict storage types, fractional values truncating
toward zero for digit length (zero start and sub-second one
digit). An invalid grouped column or invalid window counts
once and state is never classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (1160
total tokens); no further rotation needed. Adopted:
key+tool+cost+digest in both/start/seconds order without
rotating quadruples between increments, state text-storage
validity as secondary on joined rows only (empty valid,
length never in the maximum; cost and digest are now primary
axes, unlike Phase 101), excluded window column still
validated, strict storage types checked before any
conversion, 366-day boundary (31,622,400 seconds) inclusive,
max-not-sum collision proofs with different argmax axes,
digit-length exclusion proofs for the single-window
variants, overlong valid secondary state proving it neither
invalidates nor enters the maximum, counts-only output. Not
adopted: its remark that secondary counts partition the
joined count — `lengths_with_*` are per-bucket overlap
counts as in every earlier phase, so a bucket holding both
state classes counts in both.

## 102.1 Ledger key+tool+cost+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_cost_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-cost-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool),
len(str(cost)), len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; state validity secondary.

## 102.2 Ledger key+tool+cost+digest+window-start max-length breadth (`coordination_ledger_key_tool_cost_digest_window_start_max_length_breadth`, CLI `ledger-key-tool-cost-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; state validity
secondary.

## 102.3 Ledger key+tool+cost+digest+window-seconds max-length breadth (`coordination_ledger_key_tool_cost_digest_window_seconds_max_length_breadth`, CLI `ledger-key-tool-cost-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; state validity
secondary.

Tests: `tests/test_phase102_reports.py` (12 tests: breadth
and reconciliation per variant with 16 grouped-column
invalid rows, 9 invalid-window rows including
excluded-column invalidity, 2 lifetime rows and state
secondary counts; max-not-sum collisions reaching the
bucket via digest, start digits and seconds digits with
valid/invalid state overlap and an overlong valid secondary
state; digit-length exclusion proofs for both single-window
variants; 366-day boundary; empty digest shape join; zero
cost/start and sub-second; legacy; empty/missing/
malformed/partial/CLI/no-values per variant).

Next: max-length window variants for the remaining
quadruple (key+state+cost+digest both/start/seconds),
then triples/pairs/singles; commit/release still await the
owner's decision.
