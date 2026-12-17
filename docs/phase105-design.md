# Phase 105 · Max-length key+tool+cost window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
105.1–105.3 continue the max-length window triples (Phase 104
key+tool+state) with the second triple, key+tool+cost, in all
three window modes. Window digit lengths are additional axes
inside the row-wise maximum: both windows, window-start only,
window-seconds only. The excluded window column's validity is
still required; only its digit length stays out of the maximum.
State is the secondary: known/other-text/non-text category
classified only on joined rows, never entering the maximum and
never making a row invalid. Digest is not selected at all. All
open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, tool, cost,
state, window, or length value is ever emitted. Both window
NULL is lifetime, disjoint and unclassified (legacy tables
without window columns are all lifetime); one-NULL is invalid;
joined+lifetime+invalid reconciles. Key and tool must pass the
writers' id rule; cost must be integer storage >= 0 (integral
reals and numeric text invalid, no cast coercion, zero cost one
digit); valid window is finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length (zero
start and sub-second one digit). An invalid grouped column or
invalid window counts once and state is never classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried first —
chat refused `chat_completions_disabled`, responses refused
HTTP 403 `client_not_allowed` (client restriction, not key
failure); freegg's token was already known invalid, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (1022 total
tokens); no further rotation needed. Adopted: confirmed triple
order both/start/seconds with state-category secondary,
validate/classify before computing the bucket, strict storage
types before any coercion, truncation only for digit length
after range validation, secondary and excluded-window lengths
never leaking into max selection, both-NULL lifetime disjoint
with one-NULL invalid once, counts-only output, digest never
selected. Its join fan-out remark does not apply: state is a
column of the same row, classified per joined row.

## 105.1 Ledger key+tool+cost+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_cost_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-cost-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool),
len(str(cost)), len(str(int(window_start))),
len(str(int(window_seconds))))`; state category secondary.

## 105.2 Ledger key+tool+cost+window-start max-length breadth (`coordination_ledger_key_tool_cost_window_start_max_length_breadth`, CLI `ledger-key-tool-cost-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; state category secondary.

## 105.3 Ledger key+tool+cost+window-seconds max-length breadth (`coordination_ledger_key_tool_cost_window_seconds_max_length_breadth`, CLI `ledger-key-tool-cost-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; state category secondary.

Tests: `tests/test_phase105_reports.py` (12 tests: breadth and
reconciliation per variant with 12 grouped-column invalid rows,
9 invalid-window rows including excluded-column invalidity, 2
lifetime rows and state-category secondary counts; max-not-sum
collisions reaching the bucket via cost digits, start digits
and seconds digits with known/other/non-text overlap and an
overlong secondary state; digit-length exclusion proofs for
both single-window variants; 366-day boundary; zero cost, zero
start and sub-second; legacy without digest column;
empty/missing/malformed/partial/CLI/no-values per variant).

Next: remaining max-length window triples (key+tool+digest,
key+state+cost, key+state+digest, key+cost+digest,
tool+state+cost, …), then pairs/singles; commit/release still
await the owner's decision.
