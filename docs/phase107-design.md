# Phase 107 · Max-length key+state+cost window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
107.1–107.3 continue the max-length window triples (Phase 104
key+tool+state, Phase 105 key+tool+cost, Phase 106
key+tool+digest) with the fourth triple, key+state+cost, in
all three window modes. Window digit lengths are additional
axes inside the row-wise maximum: both windows, window-start
only, window-seconds only. The excluded window column's
validity is still required; only its digit length stays out
of the maximum. Tool is the secondary: writers' id validity
classified only on joined rows, never entering the maximum
and never making a row invalid. Digest is not selected at
all. All open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, state, cost,
tool, window, or length value is ever emitted. Both window
NULL is lifetime, disjoint and unclassified (legacy tables
without window columns are all lifetime); one-NULL is
invalid; joined+lifetime+invalid reconciles. Key must pass
the writers' id rule; state joins on text-storage shape only
(empty and non-writer included); cost is integer storage
>= 0 counted by decimal digit length (zero one digit,
integral reals and numeric text invalid, no cast coercion);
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
and answered in one reply (715 total tokens); no further
rotation needed. Adopted: confirmed triple order
both/start/seconds with tool-validity secondary evaluated
only on joined rows (never a pre-join filter, which would
silently change the primary result); digest unselected and
irrelevant even when malformed; excluded window column
still validated; both-NULL lifetime disjoint with one-NULL
invalid once; strict storage types with coercible-looking
values, NULLs, empty text, blobs, reals and negatives
tested; counts-only output.

## 107.1 Ledger key+state+cost+window-start+window-seconds max-length breadth (`coordination_ledger_key_state_cost_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-state-cost-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(state),
len(str(cost)), len(str(int(window_start))),
len(str(int(window_seconds))))`; tool validity secondary.

## 107.2 Ledger key+state+cost+window-start max-length breadth (`coordination_ledger_key_state_cost_window_start_max_length_breadth`, CLI `ledger-key-state-cost-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; tool validity
secondary.

## 107.3 Ledger key+state+cost+window-seconds max-length breadth (`coordination_ledger_key_state_cost_window_seconds_max_length_breadth`, CLI `ledger-key-state-cost-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; tool validity
secondary.

Tests: `tests/test_phase107_reports.py` (12 tests: breadth
and reconciliation per variant with 12 grouped-column
invalid rows, 9 invalid-window rows including
excluded-column invalidity, 2 lifetime rows and
tool-validity secondary counts; max-not-sum collisions
reaching the bucket via state length, start digits and
seconds digits with valid/invalid tool overlap and a huge
secondary tool; digit-length exclusion proofs for both
single-window variants; 366-day boundary; empty state,
zero cost/start and sub-second; legacy without digest
column; empty/missing/malformed/partial/CLI/no-values per
variant).

Next: remaining max-length window triples (key+state+digest,
key+cost+digest, tool+state+cost, …), then pairs/singles;
commit/release still await the owner's decision.
