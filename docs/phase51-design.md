# Phase 51 · Ledger window-pair / outbox digest+payload-digit / ledger tool+window combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–50. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no window, digest, tool, key, topic, payload,
or length value is ever emitted; payload content is never
read, only `length(payload)`.

GPT rotation this phase: Apifuli `gpt-6.3-astra` timed out,
OpenMinds required streaming, freegg returned 401 invalid
token, 星驰 remained unavailable per standing rotation; the
design was self-checked locally against the Phase 50 rules:
strict SQLite storage types before any length test, numeric
digit length is `len(str(int(n)))` truncating fractional
window values toward zero (sub-second is one digit), text
length is Python characters, combined length is a
sum-of-lengths bucket (different pairs may collide), invalid
rows counted once in explicit non-joining buckets with the
secondary column never classified (secondary validity is an
overlapping classification of joined rows, never a join
condition), duplicate rows counted as rows.

None of the three is covered earlier: window-start digit
length, window-seconds digit length (37.2) and
cost+window-seconds (50.1) are other groupings; digest
length, payload-length digit length (37.3),
topic+payload-digit (46.2) and seq/id+payload-digit
(50.2/50.3) likewise; tool length, tool+cost, tool+digest
(47.1) and cost+window-seconds (50.1) likewise. None groups
by these sums.

## 51.1 Ledger window-start+window-seconds combined-length breadth (`coordination_ledger_window_start_window_seconds_combined_length_breadth`, CLI `ledger-window-start-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(str(int(window_start)))`
plus `len(str(int(window_seconds)))`. A valid window is
finite numeric `window_start >= 0`, `0 < window_seconds <=
366` days, strict storage types. Both window columns NULL
is lifetime, a disjoint non-joining class (a legacy table
without window columns reports `legacy` and all rows
lifetime); one-NULL or invalid window counts once as
`invalid_entries` and key is never classified, so joined +
lifetime + invalid reconciles to `entries`. Key validity is
classified only for joined rows; `lengths_with_*` overlap.

## 51.2 Outbox digest+payload-length-digit combined-length breadth (`coordination_outbox_digest_payload_length_digit_combined_length_breadth`, CLI `outbox-digest-payload-length-digit-combined-length-breadth-report`)

Events grouped by `len(digest)` plus the decimal digit
length of the payload byte length; only `length(payload)`
is read, never content, and zero-length payload is one
digit and an overlapping subset (`zero_length_events`).
Valid digest joins with blob-storage payload; either
invalid counts once as `invalid_events` and topic is never
classified. Topic validity is classified only for joined
rows.

## 51.3 Ledger tool+window-seconds combined-length breadth (`coordination_ledger_tool_window_seconds_combined_length_breadth`, CLI `ledger-tool-window-seconds-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` (Python characters)
plus `len(str(int(window_seconds)))`, with the same window,
lifetime, and legacy rules as 51.1. Valid tool joins with a
valid window; either invalid counts once as
`invalid_entries` and key is never classified. Key validity
is classified only for joined rows.

Tests: `tests/test_phase51_reports.py` (breadth and
reconciliation, sum-bucket collision, lifetime/legacy and
one-NULL window rows, sub-second window, zero-length
payload subset, invalid digest/tool and strict storage
types, secondary-column overlap and non-classification for
invalid rows, empty/missing/malformed/partial/CLI/no-values
per increment).
