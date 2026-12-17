# Phase 28 · Expiry/window-start/topic-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–27. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, payloads, topics, instants, or lengths are
emitted — counts only. Category counts reconcile to the rows
examined in every report. Design self-checked via the
Apifuli relay (`gpt-6.3-astra`): require exact SQLite
storage types (numeric-looking text is not numeric),
reject infinities explicitly, keep owner classes mutually
exclusive per lease, apply ledger precedence including
one-bound-NULL windows, and define topic length only for
valid topics (ASCII id rule, so no embedded NUL).

None of the three is covered by an earlier report: lease
expiry (17.1) buckets time-to-expiry and state-by-token
(23.3) crosses expiry state with token validity, neither
groups by exact expiry instant; window duration breadth
(27.2) groups by exact duration, not exact start; topic
breadth (25.1) groups by exact topic and payload breadth
(27.3) by payload length, neither by topic length.

## 28.1 Lease expiry breadth (`coordination_lease_expiry_breadth`, CLI `lease-expiry-breadth-report`)

Leases grouped by exact `expires_at` instant, emitting no
value: distinct instants, singleton vs multi-lease
instants, leases in multi-lease instants, and max leases
per instant. Instants group by numeric equality (integer
1000 and real 1000.0 are one). A lease joins only with a
finite numeric expiry (integer/real storage; text, NULL,
blob and infinities count once as
`invalid_expiry_leases`), whatever its owner or token, so
joined + invalid reconciles to `leases`. The
`expiries_with_*` counts overlap by owner class (valid
owner / NULL released floor / invalid owner, as in
24.3/26.3); `expiries_with_multiple_owner_states` counts
instants spanning two or more classes. Resource and token
are never read.

## 28.2 Ledger window-start breadth (`coordination_ledger_window_start_breadth`, CLI `ledger-window-start-breadth-report`)

Windowed ledger rows grouped by exact `window_start`
instant, emitting no value: distinct starts, singleton vs
multi-row starts, rows in multi-row starts, and max rows
per start. Starts group by numeric equality (integer 1000
and real 1000.0 are one). `lifetime_rows` (both window
columns NULL) is a disjoint row class, never a start
group. The `starts_with_*` counts overlap;
`starts_with_multiple_states` counts starts carrying two
or more writer states. Classification precedence: invalid
tool (`skipped_ledger_rows`), then unknown state
(`unknown_state_rows`), then window validity as in
22.2/27.2 (both NULL lifetime; finite numeric start with
0 < seconds ≤ 366 days joins; else `invalid_window_rows`,
one bound NULL included), so lifetime + windowed +
skipped + unknown + invalid reconciles to `ledger_rows`.
A legacy table without window columns reports `legacy`
true and every eligible row as lifetime. Keys, digests,
and costs are never read.

## 28.3 Outbox topic-length breadth (`coordination_outbox_topic_length_breadth`, CLI `outbox-topic-length-breadth-report`)

Valid-topic events grouped by exact topic length in
characters, emitting no topic or length: distinct
lengths, singleton vs multi-event lengths, events in
multi-event lengths, and max events per length. A valid
topic (writers' id rule) joins whatever its seq, event id
or digest look like (that validity is 19.2, overlapping,
not rechecked); other rows count once as
`invalid_topic_events`, so joined + invalid reconciles to
`events`. Payload storage class is classified only for
joined events (only `typeof(payload)` is read, never
content): `lengths_with_blob_payload` /
`lengths_with_invalid_payload` overlap, and
`lengths_with_multiple_payload_states` counts lengths
carrying both classes. Event ids and digests are never
read.

Tests: `tests/test_phase28_reports.py` (breadth and
reconciliation, numeric equality, precedence, legacy,
empty/missing/malformed/partial/CLI/no-names-or-values per
increment).
