# Phase 103 · Max-length key+state+cost+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
103.1–103.3 finish the max-length window quadruples (Phase 98
quintuple, Phase 99 tool+state+cost+digest, Phase 100
key+tool+state+cost, Phase 101 key+tool+state+digest, Phase
102 key+tool+cost+digest) with the last quadruple,
key+state+cost+digest, in all three window modes. Window
digit lengths are additional axes inside the row-wise
maximum: both windows, window-start only, window-seconds
only. The excluded window column's validity is still
required; only its digit length stays out of the maximum.
Tool is the remaining column and is the secondary: writers'
id validity classified only on joined rows, never entering
the maximum and never making a row invalid. All open
`mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, state, cost,
digest, tool, window, or length value is ever emitted. Both
window NULL is lifetime, disjoint and unclassified (legacy
tables without window columns are all lifetime); one-NULL is
invalid; joined+lifetime+invalid reconciles. Key must pass
the writers' id rule; state and digest contribute character
length for every text-storage value, including empty and
non-writer/non-hex (shape, not validity); cost is integer
storage >= 0 (integral reals and numeric text invalid, no
cast coercion) counted by digit length, zero one digit;
valid window is finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(zero start and sub-second one digit). An invalid grouped
column or invalid window counts once and tool is never
classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — chat refused `chat_completions_disabled` (client
restriction, not key failure; responses was already known
HTTP 403 `client_not_allowed` from earlier phases); freegg's
token was already known invalid, so Apifuli `gpt-6.3-astra`
was asked and answered in one reply (1540 total tokens); no
further rotation needed. Adopted: strict storage types
before any coercion, field rules kept distinct (id rule for
key/tool, any-text shape for state/digest, integer cost with
zero one digit), window validity separated from length
participation, both-NULL lifetime disjoint with one-NULL
invalid once, secondary only on joined rows, max-not-sum
collision and digit-length exclusion proofs, 366-day
boundary (31,622,400 seconds) inclusive, counts-only output.
Not adopted: its reading of tool secondary as a join against
a tool table with fan-out risk — here tool is a column of
the same ledger row, classified per joined row as in every
earlier phase, so no join exists.

## 103.1 Ledger key+state+cost+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_state_cost_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-state-cost-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(state),
len(str(cost)), len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; tool validity secondary.

## 103.2 Ledger key+state+cost+digest+window-start max-length breadth (`coordination_ledger_key_state_cost_digest_window_start_max_length_breadth`, CLI `ledger-key-state-cost-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; tool validity
secondary.

## 103.3 Ledger key+state+cost+digest+window-seconds max-length breadth (`coordination_ledger_key_state_cost_digest_window_seconds_max_length_breadth`, CLI `ledger-key-state-cost-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; tool validity
secondary.

Tests: `tests/test_phase103_reports.py` (12 tests: breadth
and reconciliation per variant with 16 grouped-column
invalid rows, 9 invalid-window rows including
excluded-column invalidity, 2 lifetime rows and tool
secondary counts; max-not-sum collisions reaching the
bucket via digest, start digits and seconds digits with
valid/invalid tool overlap and an overlong valid secondary
tool; digit-length exclusion proofs for both single-window
variants; 366-day boundary; empty state/digest shape join;
zero cost/start and sub-second; legacy; empty/missing/
malformed/partial/CLI/no-values per variant).

Next: max-length window variants for triples, then
pairs/singles; commit/release still await the owner's
decision.
