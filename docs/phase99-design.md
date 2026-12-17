# Phase 99 · Max-length tool+state+cost+digest window variants (unreleased)

Read-only operator increments on the Phase 11 coordination DB.
99.1–99.3 continue the max-length window variants opened by
Phase 98 (quintuple both/start/seconds) with the first
quadruple, tool+state+cost+digest (the 87.3 non-window
quadruple), in all three window modes. Window digit lengths
are additional axes inside the row-wise maximum: both windows,
window-start only, window-seconds only. The excluded window
column's validity is still required; only its digit length
stays out of the maximum. Key is the remaining column and is
the secondary: writers' id validity classified only on joined
rows, never entering the maximum and never making a row
invalid. All open `mode=ro` in one snapshot (missing file is
`coordination_db_missing` and creates nothing;
malformed/partial schema is `coordination_db_unavailable`; a
missing table is zeros). Counts only: no key, tool, state,
cost, digest, window, or length value is ever emitted. Both
window NULL is lifetime, disjoint and unclassified (legacy
tables without window columns are all lifetime); one-NULL is
invalid; joined+lifetime+invalid reconciles. Tool must pass
the writers' id rule; state/digest contribute character
length for every text-storage value, including empty and
non-writer/non-hex (shape, not validity); cost contributes
`len(str(cost))` for integer-storage cost >= 0 (zero one
digit); valid window is finite `window_start >= 0` and
`0 < window_seconds <= 366 days` with strict storage types,
fractional values truncating toward zero for digit length
(sub-second one digit). An invalid grouped column or invalid
window counts once and key is never classified for it.

GPT rotation this phase: 星驰 `gpt-6.3-astra` was tried first —
responses refused HTTP 403 `client_not_allowed` (client
restriction, not key failure); freegg's token was already
known invalid from earlier phases, so Apifuli `gpt-6.3-astra`
was asked and answered in one reply (1085 total tokens); no
further rotation needed. Adopted: the first quadruple
tool+state+cost+digest in both/start/seconds modes without
rotating quadruples between increments, key validity as
secondary on joined rows only, excluded window column still
validated, strict storage types with no cast coercion,
366-day boundary inclusive, max-not-sum collision proofs with
different argmax axes, digit-length exclusion proofs for the
single-window variants, overlong secondary key proving it
neither invalidates nor enters the maximum.

## 99.1 Ledger tool+state+cost+digest+window-start+window-seconds max-length breadth (`coordination_ledger_tool_state_cost_digest_window_start_window_seconds_max_length_breadth`, CLI `ledger-tool-state-cost-digest-window-start-window-seconds-max-length-breadth-report`)

Windowed entries grouped by `max(len(tool), len(state),
len(str(cost)), len(digest), len(str(int(window_start))),
len(str(int(window_seconds))))`; key validity secondary.

## 99.2 Ledger tool+state+cost+digest+window-start max-length breadth (`coordination_ledger_tool_state_cost_digest_window_start_max_length_breadth`, CLI `ledger-tool-state-cost-digest-window-start-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-start digit length; window-seconds validity is still
required, its digit length excluded; key validity secondary.

## 99.3 Ledger tool+state+cost+digest+window-seconds max-length breadth (`coordination_ledger_tool_state_cost_digest_window_seconds_max_length_breadth`, CLI `ledger-tool-state-cost-digest-window-seconds-max-length-breadth-report`)

Windowed entries grouped by the same maximum with only the
window-seconds digit length; window-start validity is still
required, its digit length excluded; key validity secondary.

Tests: `tests/test_phase99_reports.py` (12 tests: breadth and
reconciliation per variant with 16 grouped-column invalid
rows, 9 invalid-window rows including excluded-column
invalidity, 2 lifetime rows and key secondary counts;
max-not-sum collisions reaching the bucket via state, start
digits and seconds digits with valid/invalid key overlap and
an overlong invalid secondary key; digit-length exclusion
proofs for both single-window variants; 366-day boundary;
empty state/digest shape join; zero cost/start and
sub-second; legacy; empty/missing/malformed/partial/CLI/
no-values per variant).

Next: max-length window variants for the remaining
quadruples (key+tool+state+cost both/start/seconds first),
then triples/pairs/singles; commit/release still await the
owner's decision.
