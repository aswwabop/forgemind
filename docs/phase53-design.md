# Phase 53 · Ledger key/tool/digest + window-start combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–52. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no key, tool, digest, window, or length value
is ever emitted.

GPT rotation this phase: Apifuli `gpt-6.3-astra` answered
(1485 tokens) proposing window-start paired with key, tool,
and digest (all adopted); its distinct-pair counting sketch
was adapted locally to the established combined-length
breadth semantics of Phases 38–52 and self-checked against
the Phase 52 rules: strict SQLite storage types before any
length test, numeric digit length is
`len(str(int(window_start)))` truncating fractional values
toward zero (zero/sub-second is one digit), text length is
Python characters, combined length is a sum-of-lengths
bucket (different pairs may collide), invalid rows counted
once in explicit non-joining buckets with the secondary
column never classified (secondary validity is an
overlapping classification of joined rows, never a join
condition), duplicate rows counted as rows.

None of the three is covered earlier: key+tool, key+cost,
key+state, key+digest (46.1), key+window-seconds (52.1),
tool+state (45.2), tool+digest (47.1),
tool+window-seconds (51.3), digest+window-seconds (52.3),
and window-start+window-seconds (51.1) are other
groupings. None groups by these sums. (State+window-start
and cost+window-start remain uncovered for a later phase.)

## 53.1 Ledger key+window-start combined-length breadth (`coordination_ledger_key_window_start_combined_length_breadth`, CLI `ledger-key-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(key)` (Python characters)
plus `len(str(int(window_start)))`. A valid window is
finite numeric `window_start >= 0`, `0 < window_seconds <=
366` days, strict storage types; a valid key follows the
writers' id rule with text storage. Both window columns
NULL is lifetime, a disjoint non-joining class (a legacy
table without window columns reports `legacy` and all rows
lifetime); one-NULL, invalid window, or invalid key counts
once as `invalid_entries` and tool is never classified, so
joined + lifetime + invalid reconciles to `entries`. Tool
validity is classified only for joined rows;
`lengths_with_*` overlap.

## 53.2 Ledger tool+window-start combined-length breadth (`coordination_ledger_tool_window_start_combined_length_breadth`, CLI `ledger-tool-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(tool)` plus
`len(str(int(window_start)))`, with the same window,
lifetime, and legacy rules as 53.1. A valid tool follows
the writers' id rule with text storage; invalid tool or
invalid window counts once as `invalid_entries` and key
is never classified. Key validity is classified only for
joined rows.

## 53.3 Ledger digest+window-start combined-length breadth (`coordination_ledger_digest_window_start_combined_length_breadth`, CLI `ledger-digest-window-start-combined-length-breadth-report`)

Windowed entries grouped by `len(digest)` plus
`len(str(int(window_start)))`, with the same window,
lifetime, and legacy rules as 53.1. Every text-storage
digest (including empty/non-hex; shape, not validity)
joins a valid window; non-text digest or invalid window
counts once as `invalid_entries` and tool is never
classified. Tool validity is classified only for joined
rows.

Tests: `tests/test_phase53_reports.py` (breadth and
reconciliation, sum-bucket collision, lifetime/legacy and
one-NULL window rows, fractional window-start truncation,
empty/non-hex text shape joins, invalid key/tool and
strict storage types, secondary-column overlap and
non-classification for invalid rows,
empty/missing/malformed/partial/CLI/no-values per
increment).
