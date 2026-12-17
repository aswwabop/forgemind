# Phase 108 · Max-length key+state+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
108.1–108.3 continue the max-length window triples (Phase 104
key+tool+state, Phase 105 key+tool+cost, Phase 106
key+tool+digest, Phase 107 key+state+cost) with the fifth
triple, key+state+digest, in all three window modes. Window
digit lengths are additional axes inside the row-wise maximum:
both windows, window-start only, window-seconds only. The
excluded window column's validity is still required; only its
digit length stays out of the maximum. Tool is the secondary:
writers' id validity classified only on joined rows, never
entering the maximum and never making a row invalid. Cost is
not selected at all. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, state, digest, tool, window, or length
value is ever emitted. Both window NULL is lifetime, disjoint
and unclassified (legacy tables without window columns are
all lifetime); one-NULL is invalid; joined+lifetime+invalid
reconciles. Key must pass the writers' id rule; state and
digest join on text-storage shape only (empty, non-writer and
non-hex included); valid window is finite `window_start >= 0`
and `0 < window_seconds <= 366 days` with strict storage
types, fractional values truncating toward zero for digit
length (zero start and sub-second one digit). An invalid
grouped column or invalid window counts once and tool is
never classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid, so Apifuli `gpt-6.3-astra` was asked
and answered in one reply (953 total tokens); no further
rotation needed. Adopted: confirmed key+state+digest order
both/start/seconds with tool-validity secondary only on
joined rows; strict storage types before measuring, no cast
coercion; state/digest any text shape including empty;
both-NULL lifetime with one-NULL invalid once; excluded
window column still validated; 366-day boundary preserved;
legacy no-window all lifetime, distinct from partial schema;
counts-only output. Its join fan-out reminder does not apply:
tool is a column of the same row, classified per joined row.

## 108.1 Ledger key+state+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_state_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-state-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(state),
len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; tool validity secondary.

## 108.2 Ledger key+state+digest+window-start max-length breadth (`coordination_ledger_key_state_digest_window_start_max_length_breadth`, CLI `ledger-key-state-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; tool validity
secondary.

## 108.3 Ledger key+state+digest+window-seconds max-length breadth (`coordination_ledger_key_state_digest_window_seconds_max_length_breadth`, CLI `ledger-key-state-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; tool validity
secondary.

Tests: `tests/test_phase108_reports.py` (12 tests: breadth
and reconciliation per variant with 12 grouped-column
invalid rows, 9 invalid-window rows including
excluded-column invalidity, 2 lifetime rows and
tool-validity secondary counts; max-not-sum collisions
reaching the bucket via digest length, start digits and
seconds digits with valid/invalid tool overlap and a huge
secondary tool; digit-length exclusion proofs for both
single-window variants; 366-day boundary; empty state and
digest, zero start and sub-second; legacy without cost
column; empty/missing/malformed/partial/CLI/no-values per
variant).

Next: remaining max-length window triples (key+cost+digest,
tool+state+cost, tool+state+digest, tool+cost+digest,
state+cost+digest), then pairs/singles; commit/release
still await the owner's decision.
