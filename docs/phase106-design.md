# Phase 106 · Max-length key+tool+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
106.1–106.3 continue the max-length window triples (Phase 104
key+tool+state, Phase 105 key+tool+cost) with the third
triple, key+tool+digest, in all three window modes. Window
digit lengths are additional axes inside the row-wise
maximum: both windows, window-start only, window-seconds
only. The excluded window column's validity is still
required; only its digit length stays out of the maximum.
Cost is the secondary: integer-storage validity (>= 0,
integral reals and numeric text invalid, no cast coercion)
classified only on joined rows, never entering the maximum
and never making a row invalid. State is not selected at
all. All open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, tool, digest,
cost, window, or length value is ever emitted. Both window
NULL is lifetime, disjoint and unclassified (legacy tables
without window columns are all lifetime); one-NULL is
invalid; joined+lifetime+invalid reconciles. Key and tool
must pass the writers' id rule; digest joins on text-storage
shape only (empty and non-hex included); valid window is
finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(zero start and sub-second one digit). An invalid grouped
column or invalid window counts once and cost is never
classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid, so Apifuli `gpt-6.3-astra` was asked
and answered in one reply (983 total tokens); no further
rotation needed. Adopted: confirmed triple order
both/start/seconds with cost-validity secondary as an
independent diagnostic, not an eligibility filter; window
validity mode-independent (excluded column still validated);
strict storage types before any coercion; truncation only
for digit length after range validation; both-NULL lifetime
disjoint with one-NULL invalid once; counts-only output;
state never selected. Its lifetime remark (no window digit
lengths) matches the established disjoint-unclassified
contract; join fan-out does not apply, cost is a column of
the same row classified per joined row.

## 106.1 Ledger key+tool+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool),
len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; cost validity secondary.

## 106.2 Ledger key+tool+digest+window-start max-length breadth (`coordination_ledger_key_tool_digest_window_start_max_length_breadth`, CLI `ledger-key-tool-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; cost validity
secondary.

## 106.3 Ledger key+tool+digest+window-seconds max-length breadth (`coordination_ledger_key_tool_digest_window_seconds_max_length_breadth`, CLI `ledger-key-tool-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; cost validity
secondary.

Tests: `tests/test_phase106_reports.py` (12 tests: breadth
and reconciliation per variant with 12 grouped-column
invalid rows, 9 invalid-window rows including
excluded-column invalidity, 2 lifetime rows and
cost-validity secondary counts; max-not-sum collisions
reaching the bucket via digest length, start digits and
seconds digits with valid/invalid cost overlap and a huge
secondary cost; digit-length exclusion proofs for both
single-window variants; 366-day boundary; empty digest,
zero start and sub-second; legacy without state column;
empty/missing/malformed/partial/CLI/no-values per variant).

Next: remaining max-length window triples (key+state+cost,
key+state+digest, key+cost+digest, tool+state+cost, …),
then pairs/singles; commit/release still await the owner's
decision.
