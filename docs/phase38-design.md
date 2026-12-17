# Phase 38 · Window-start digit-length / combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–37. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, names,
topics, tools, keys, digests, states, values, or lengths are
emitted — counts only. Category counts reconcile to the rows
examined in every report. Design self-checked via the
Apifuli relay (`gpt-6.3-astra`): strict SQLite storage types
before any value test, digit counts via `len(str(int(v)))`
never `log10`, combined length is a sum-of-lengths bucket
(different pairs may collide) in characters, invalid rows
stay in explicit non-joining buckets with the secondary
column never classified, duplicate rows counted as rows.

None of the three is covered earlier: window-start breadth
(28.2) groups by exact instant and window-seconds
digit-length breadth (37.2) by duration digits, neither by
start digit length; event-id/topic and key/tool length
breadth group by one length alone, none by the sum.

## 38.1 Ledger window-start digit-length breadth (`coordination_ledger_window_start_digit_length_breadth`, CLI `ledger-window-start-digit-length-breadth-report`)

Windowed ledger rows grouped by digit length of the integer
part of `window_start`, emitting no tool or value. Both
window columns NULL is `lifetime_entries`, a disjoint
non-joining class; a legacy table without window columns
reports `legacy` true and every row lifetime. Finite numeric
start ≥ 0 with 0 < seconds ≤ 366 days joins (sub-unit start
is one digit); one-NULL, negative, numeric-looking text,
blob, infinite start, or bad seconds is
`invalid_window_entries` and tool is never classified, so
joined + lifetime + invalid reconciles to `entries`. Tool
validity classified only for joined rows;
`digit_lengths_with_*` overlap.

## 38.2 Outbox id+topic combined-length breadth (`coordination_outbox_id_topic_combined_length_breadth`, CLI `outbox-id-topic-combined-length-breadth-report`)

Live outbox events grouped by `len(event_id) + len(topic)`
characters, emitting no id, topic, or length. Both ids must
pass the writers' id rule with text storage to join; either
invalid (including empty, non-text, NULL) counts once as
`invalid_id_events` and digest is never classified, so
joined + invalid reconciles to `events`. Digest class
(valid 64-char lowercase hex / other text / non-text) is
classified only for joined rows; `lengths_with_*` overlap.

## 38.3 Ledger key+tool combined-length breadth (`coordination_ledger_key_tool_combined_length_breadth`, CLI `ledger-key-tool-combined-length-breadth-report`)

Ledger entries grouped by `len(key) + len(tool)` characters,
emitting no key, tool, or length. Both must pass the
writers' id rule with text storage to join; either invalid
counts once as `invalid_id_entries` and state is never
classified, so joined + invalid reconciles to `entries`.
State class (known reserved/settled/released/unknown text /
other text including empty / non-text) is classified only
for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase38_reports.py` (breadth and
reconciliation, invalid precedence, digest/state/tool
overlap, strict storage types, legacy ledger,
empty/missing/malformed/partial/CLI/no-values per
increment).
