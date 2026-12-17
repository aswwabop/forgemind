# Phase 101 · Max-length key+tool+state+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
101.1–101.3 continue the max-length window variants (Phase 98
quintuple, Phase 99 tool+state+cost+digest, Phase 100
key+tool+state+cost) with the third quadruple,
key+tool+state+digest, in all three window modes. Window
digit lengths are additional axes inside the row-wise
maximum: both windows, window-start only, window-seconds
only. The excluded window column's validity is still
required; only its digit length stays out of the maximum.
Cost is the remaining column and is the secondary:
integer-storage validity (>= 0; integral reals and numeric
text invalid, no cast coercion) classified only on joined
rows, never entering the maximum and never making a row
invalid. All open `mode=ro` in one snapshot (missing file
is `coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`;
a missing table is zeros). Counts only: no key, tool,
state, digest, cost, window, or length value is ever
emitted. Both window NULL is lifetime, disjoint and
unclassified (legacy tables without window columns are all
lifetime); one-NULL is invalid; joined+lifetime+invalid
reconciles. Key/tool must pass the writers' id rule;
state/digest contribute character length for every
text-storage value, including empty and non-writer/non-hex
(shape, not validity); valid window is finite
`window_start >= 0` and `0 < window_seconds <= 366 days`
with strict storage types, fractional values truncating
toward zero for digit length (zero start and sub-second
one digit). An invalid grouped column or invalid window
counts once and cost is never classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried
first — responses refused HTTP 403 `client_not_allowed`
(client restriction, not key failure); freegg's token was
already known invalid from earlier phases, so Apifuli
`gpt-6.3-astra` was asked and answered in one reply (1039
total tokens); no further rotation needed. Adopted:
key+tool+state+digest in both/start/seconds modes without
rotating quadruples between increments, cost
integer-storage validity as secondary on joined rows only
(not a length axis; digest is now a primary axis, unlike
Phase 100), excluded window column still validated,
strict storage types checked before any conversion,
366-day boundary (31,622,400 seconds) inclusive,
max-not-sum collision proofs with different argmax axes,
digit-length exclusion proofs for the single-window
variants, huge valid secondary cost proving it neither
invalidates nor enters the maximum, counts-only output.
Not adopted: its suggestion that a partially present
window schema be `coordination_db_unavailable` rather
than legacy — the established contract (legacy when the
window columns are not both present, unavailable when
grouped columns are missing) is kept for consistency with
Phases 98–100. One local pitfall found by the new tests:
a 20-digit secondary cost exceeds SQLite int64 and is
stored as REAL (hence invalid cost); the overlong-cost
proof therefore uses a 19-digit int64 value.

## 101.1 Ledger key+tool+state+digest+window-start+window-seconds max-length breadth (`coordination_ledger_key_tool_state_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(key), len(tool),
len(state), len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; cost validity secondary.

## 101.2 Ledger key+tool+state+digest+window-start max-length breadth (`coordination_ledger_key_tool_state_digest_window_start_max_length_breadth`, CLI `ledger-key-tool-state-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; cost validity
secondary.

## 101.3 Ledger key+tool+state+digest+window-seconds max-length breadth (`coordination_ledger_key_tool_state_digest_window_seconds_max_length_breadth`, CLI `ledger-key-tool-state-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; cost validity
secondary.

Tests: `tests/test_phase101_reports.py` (12 tests: breadth
and reconciliation per variant with 16 grouped-column
invalid rows, 9 invalid-window rows including
excluded-column invalidity, 2 lifetime rows and cost
secondary counts; max-not-sum collisions reaching the
bucket via state, start digits and seconds digits with
valid/invalid cost overlap and a huge valid secondary
cost; digit-length exclusion proofs for both single-window
variants; 366-day boundary; empty state/digest shape join;
zero start and sub-second; legacy; empty/missing/
malformed/partial/CLI/no-values per variant).

Next: max-length window variants for the remaining
quadruples (key+tool+cost+digest both/start/seconds
first), then triples/pairs/singles; commit/release still
await the owner's decision.
