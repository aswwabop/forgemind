# Phase 110 · Max-length tool+state+cost window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
110.1–110.3 continue the max-length window triples (Phase 104
key+tool+state, Phase 105 key+tool+cost, Phase 106
key+tool+digest, Phase 107 key+state+cost, Phase 108
key+state+digest, Phase 109 key+cost+digest) with the
seventh triple, tool+state+cost, in all three window modes.
Window digit lengths are additional axes inside the row-wise
maximum: both windows, window-start only, window-seconds
only. The excluded window column's validity is still
required; only its digit length stays out of the maximum.
Key is the secondary: writers' id validity classified only
on joined rows, never entering the maximum and never making
a row invalid. Digest is not selected at all. All open
`mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`;
a missing table is zeros). Counts only: no tool, state,
cost, key, window, or length value is ever emitted. Both
window NULL is lifetime, disjoint and unclassified (legacy
tables without window columns are all lifetime); one-NULL
is invalid; joined+lifetime+invalid reconciles. Tool must
pass the writers' id rule; state joins on text-storage
shape only (empty and non-writer included); cost must be
integer storage >= 0 measured as `len(str(cost))` (zero one
digit; integral real and numeric text invalid, no
coercion); valid window is finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(zero start and sub-second one digit). An invalid grouped
column or invalid window counts once and key is never
classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid, so Apifuli `gpt-6.3-astra` was asked
and answered in one reply (1218 total tokens); no further
rotation needed. Adopted: confirmed tool+state+cost order
both/start/seconds with key-validity secondary only on
joined rows, never filtering or altering primary counts or
maxima, and digest not selected; validate both window
columns before admitting a windowed row even when one digit
length is excluded; strict storage types (no numeric-text
or REAL cost, empty TEXT state accepted, no ID-like shape
imposed on state); fractional truncation only for digit
length, not validity; both-NULL lifetime with one-NULL
invalid once; legacy no-window all lifetime; counts-only
output. Its join fan-out reminder does not apply: key is a
column of the same row, classified per joined row.

## 110.1 Ledger tool+state+cost+window-start+window-seconds max-length breadth (`coordination_ledger_tool_state_cost_window_start_window_seconds_max_length_breadth`, CLI `ledger-tool-state-cost-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(tool), len(state),
len(str(cost)), len(str(int(window_start))),
len(str(int(window_seconds))))`; key validity secondary.

## 110.2 Ledger tool+state+cost+window-start max-length breadth (`coordination_ledger_tool_state_cost_window_start_max_length_breadth`, CLI `ledger-tool-state-cost-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; key validity
secondary.

## 110.3 Ledger tool+state+cost+window-seconds max-length breadth (`coordination_ledger_tool_state_cost_window_seconds_max_length_breadth`, CLI `ledger-tool-state-cost-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; key validity
secondary.

Tests: `tests/test_phase110_reports.py` (12 tests: breadth
and reconciliation per variant with 12 grouped-column
invalid rows including negative/text/integral-real cost, 9
invalid-window rows including excluded-column invalidity,
2 lifetime rows and key-validity secondary counts;
malformed digest values joining because digest is not
selected; max-not-sum collisions reaching the bucket via
state length, start digits and seconds digits with
valid/invalid key overlap and a huge secondary key;
digit-length exclusion proofs for both single-window
variants; 366-day boundary; empty state, zero cost/start
and sub-second; legacy without digest column;
empty/missing/malformed/partial/CLI/no-values per variant).

Next: the owner decided on 2026-12-17 to batch-release to
GitHub after Phase 110 rather than continue new phases;
remaining max-length window triples (tool+state+digest,
tool+cost+digest, state+cost+digest) and pairs/singles are
deferred unless the owner reopens them. Commit/release
await the owner's go-ahead.
