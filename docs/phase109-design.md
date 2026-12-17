# Phase 109 · Max-length key+cost+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
109.1–109.3 continue the max-length window triples (Phase 104
key+tool+state, Phase 105 key+tool+cost, Phase 106
key+tool+digest, Phase 107 key+state+cost, Phase 108
key+state+digest) with the sixth triple, key+cost+digest, in
all three window modes. Window digit lengths are additional
axes inside the row-wise maximum: both windows, window-start
only, window-seconds only. The excluded window column's
validity is still required; only its digit length stays out
of the maximum. Tool is the secondary: writers' id validity
classified only on joined rows, never entering the maximum
and never making a row invalid. State is not selected at
all. All open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`;
a missing table is zeros). Counts only: no key, cost,
digest, tool, window, or length value is ever emitted. Both
window NULL is lifetime, disjoint and unclassified (legacy
tables without window columns are all lifetime); one-NULL
is invalid; joined+lifetime+invalid reconciles. Key must
pass the writers' id rule; cost must be integer storage
>= 0 measured as `len(str(cost))` (zero one digit; integral
real and numeric text invalid, no coercion); digest joins
on text-storage shape only (empty and non-hex included);
valid window is finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(zero start and sub-second one digit). An invalid grouped
column or invalid window counts once and tool is never
classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid, so Apifuli `gpt-6.3-astra` was asked
and answered in one reply (900 total tokens); no further
rotation needed. Adopted: confirmed key+cost+digest order
both/start/seconds with tool-validity secondary only on
joined rows and state not selected or validated; validate
both window columns before admitting a windowed row even
when one digit length is excluded; strict storage types
(no numeric-text or REAL cost, empty TEXT digest accepted);
fractional truncation only for digit length, not validity;
both-NULL lifetime with one-NULL invalid once; legacy
no-window all lifetime; counts-only output. Its join
fan-out reminder does not apply: tool is a column of the
same row, classified per joined row.

## 109.1 Ledger key+cost+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_cost_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-cost-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(str(cost)),
len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; tool validity secondary.

## 109.2 Ledger key+cost+digest+window-start max-length breadth (`coordination_ledger_key_cost_digest_window_start_max_length_breadth`, CLI `ledger-key-cost-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; tool validity
secondary.

## 109.3 Ledger key+cost+digest+window-seconds max-length breadth (`coordination_ledger_key_cost_digest_window_seconds_max_length_breadth`, CLI `ledger-key-cost-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; tool validity
secondary.

Tests: `tests/test_phase109_reports.py` (12 tests: breadth
and reconciliation per variant with 12 grouped-column
invalid rows including negative/text/integral-real cost, 9
invalid-window rows including excluded-column invalidity,
2 lifetime rows and tool-validity secondary counts;
malformed state values joining because state is not
selected; max-not-sum collisions reaching the bucket via
digest length, start digits and seconds digits with
valid/invalid tool overlap and a huge secondary tool;
digit-length exclusion proofs for both single-window
variants; 366-day boundary; empty digest, zero cost/start
and sub-second; legacy without state column;
empty/missing/malformed/partial/CLI/no-values per variant).

Next: remaining max-length window triples (tool+state+cost,
tool+state+digest, tool+cost+digest, state+cost+digest),
then pairs/singles; commit/release still await the owner's
decision.
