# Phase 27 · Flag/window/payload breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–26. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, payloads, tuples, durations, or lengths are
emitted — counts only. Category counts reconcile to the rows
examined in every report. Design self-checked via the
Apifuli relay (`gpt-6.3-astra`): validate exact SQLite
storage types, make flag-combination classes a disjoint
partition, group durations by numeric equality (60 and 60.0
are one), keep lifetime disjoint from duration groups, and
classify topic validity only for blob-payload events.

None of the three is covered by an earlier report: delivery
states count rows per state, not per exact flag combination;
window-by-state (22.2) splits lifetime vs windowed, not exact
duration; sizes (16.2) buckets payload lengths, not exact
length groups.

## 27.1 Delivery flag breadth (`coordination_delivery_flag_breadth`, CLI `delivery-flag-breadth-report`)

Joined deliveries grouped by exact (dead, acked, requeued)
combination — at most eight — emitting no tuple: distinct
combinations, singleton vs multi-delivery combinations,
deliveries in multi-delivery combinations, and max deliveries
per combination. Combination classes partition the
combinations: requeued set means a requeued combination,
otherwise pending/acked/dead/acked-and-dead by (dead, acked);
the five `*_combinations` counts sum to distinct combinations
and the five `deliveries_in_*` counts sum to joined. A row
joins only when well-typed as in 26.1 (valid sub id, integer
seq ≥ 1, integer attempts ≥ 0, integer flags in {0,1}); other
rows count once as `skipped_deliveries`. A legacy table
without `requeued` treats it as 0 and reports `legacy` true.

## 27.2 Ledger window breadth (`coordination_ledger_window_breadth`, CLI `ledger-window-breadth-report`)

Windowed ledger rows grouped by exact `window_seconds`
duration, emitting no value: distinct durations, singleton vs
multi-row durations, rows in multi-row durations, and max rows
per duration. Durations group by numeric equality (integer 60
and real 60.0 are one). `lifetime_rows` (both window columns
NULL) is a disjoint row class, never a duration group. The
`durations_with_*` counts overlap;
`durations_with_multiple_states` counts durations carrying two
or more writer states. Classification precedence: invalid tool
(`skipped_ledger_rows`), then unknown state
(`unknown_state_rows`), then window validity as in 22.2
(both NULL lifetime; finite numeric start with
0 < seconds ≤ 366 days joins; else `invalid_window_rows`), so
lifetime + duration + skipped + unknown + invalid reconciles
to `ledger_rows`. A legacy table without window columns
reports `legacy` true and every eligible row as lifetime.
Keys, digests, and costs are never read.

## 27.3 Outbox payload breadth (`coordination_outbox_payload_breadth`, CLI `outbox-payload-breadth-report`)

Events grouped by exact payload byte length, emitting no
length: distinct lengths, singleton vs multi-event lengths,
events in multi-event lengths, max events per length, and
`zero_length_events` — an overlapping subset of joined. Only
`length(payload)` is read, never payload content. An event
joins only when payload storage type is blob; every other
type, NULL included, counts once as
`invalid_payload_events`. Topic validity is classified only
for joined events: `lengths_with_valid_topic` /
`lengths_with_invalid_topic` overlap, and
`lengths_with_multiple_topic_states` counts lengths carrying
both classes. Event ids and digests are never read.

Tests: `tests/test_phase27_reports.py` (breadth and
reconciliation, precedence, numeric equality, legacy,
empty/missing/malformed/partial/CLI/no-names-or-values per
increment).
