# Phase 104 · Max-length key+tool+state window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
104.1–104.3 open the max-length window triples (Phase 98
quintuple and Phases 99–103 all five quadruples, each in both /
window-start / window-seconds modes) with the first triple,
key+tool+state, in all three window modes. Window digit
lengths are additional axes inside the row-wise maximum: both
windows, window-start only, window-seconds only. The excluded
window column's validity is still required; only its digit
length stays out of the maximum. Cost is the secondary:
integer-storage validity (>= 0; integral reals and numeric
text invalid, no cast coercion) classified only on joined
rows, never entering the maximum and never making a row
invalid. Digest is not selected at all. All open `mode=ro` in
one snapshot (missing file is `coordination_db_missing` and
creates nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, state, cost, window, or length
value is ever emitted. Both window NULL is lifetime, disjoint
and unclassified (legacy tables without window columns are
all lifetime); one-NULL is invalid; joined+lifetime+invalid
reconciles. Key and tool must pass the writers' id rule; state
contributes character length for every text-storage value,
including empty and non-writer (shape, not validity); valid
window is finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(zero start and sub-second one digit). An invalid grouped
column or invalid window counts once and cost is never
classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid, so Apifuli `gpt-6.3-astra` was asked
and answered in one reply (742 total tokens); no further
rotation needed. Adopted: confirmed triple order
both/start/seconds with cost secondary, strict storage types
before any coercion, secondary and excluded-window lengths
never leaking into max selection, both-NULL lifetime disjoint
with one-NULL invalid once, counts-only output. Its remark
that state/digest accept any text shape applies here to state
only; digest is not selected in this triple.

## 104.1 Ledger key+tool+state+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_state_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool),
len(state), len(str(int(window_start))),
len(str(int(window_seconds))))`; cost validity secondary.

## 104.2 Ledger key+tool+state+window-start max-length breadth (`coordination_ledger_key_tool_state_window_start_max_length_breadth`, CLI `ledger-key-tool-state-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; cost validity secondary.

## 104.3 Ledger key+tool+state+window-seconds max-length breadth (`coordination_ledger_key_tool_state_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; cost validity secondary.

Tests: `tests/test_phase104_reports.py` (12 tests: breadth
and reconciliation per variant with 12 grouped-column invalid
rows, 9 invalid-window rows including excluded-column
invalidity, 2 lifetime rows and cost secondary counts;
max-not-sum collisions reaching the bucket via state, start
digits and seconds digits with valid/invalid cost overlap and
an overlong valid secondary cost; digit-length exclusion
proofs for both single-window variants; 366-day boundary;
empty state shape join; zero start and sub-second; legacy
without digest column; empty/missing/malformed/partial/CLI/
no-values per variant).

Next: remaining max-length window triples (key+tool+cost,
key+tool+digest, key+state+cost, …), then pairs/singles;
commit/release still await the owner's decision.
