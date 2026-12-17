# Phase 37 · Expiry/window-seconds/payload-length digit-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–36. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, names,
topics, tools, owners, values, or lengths are emitted —
counts only. Category counts reconcile to the rows examined
in every report. Design self-checked via the Apifuli relay
(`gpt-6.3-astra`): strict SQLite storage types before any
value test, digit counts via `len(str(int(v)))` never
`log10` (boundary-safe, zero/sub-unit is one digit),
invalid rows stay in explicit non-joining buckets with the
secondary column never classified, payload content never
read (only `length(payload)`), duplicate rows counted as
rows.

None of the three is covered earlier: lease expiry breadth
(28.1) groups by exact instant, none by its digit length;
ledger window breadth (27.2) groups by exact duration, none
by duration digit length; outbox payload breadth (27.3)
groups by exact byte length, none by that length's digit
length.

## 37.1 Lease expiry digit-length breadth (`coordination_lease_expiry_digit_length_breadth`, CLI `lease-expiry-digit-length-breadth-report`)

Leases grouped by decimal digit length of the integer part
of `expires_at`, emitting no owner, expiry, or length:
distinct digit lengths, singleton vs multi-lease digit
lengths, leases in multi-lease digit lengths, max leases
per digit length. Only finite numeric-storage expiry ≥ 0
joins (0.x is one digit); negative, numeric-looking text,
NULL, blob, and infinities count once as
`invalid_expiry_leases` and owner is never classified, so
joined + invalid reconciles to `leases`. Owner class
(valid id / NULL released floor / invalid) is classified
only for joined rows; `digit_lengths_with_*` overlap and
`digit_lengths_with_multiple_owner_states` counts digit
lengths spanning ≥2 classes.

## 37.2 Ledger window-seconds digit-length breadth (`coordination_ledger_window_seconds_digit_length_breadth`, CLI `ledger-window-seconds-digit-length-breadth-report`)

Windowed ledger rows grouped by digit length of the integer
part of `window_seconds`, emitting no tool or value. Both
window columns NULL is `lifetime_entries`, a disjoint
non-joining class; a legacy table without window columns
reports `legacy` true and every row lifetime. Finite
numeric start with 0 < seconds ≤ 366 days joins
(sub-second is one digit); anything else is
`invalid_window_entries` and tool is never classified, so
joined + lifetime + invalid reconciles to `entries`. Tool
validity classified only for joined rows;
`digit_lengths_with_*` overlap.

## 37.3 Outbox payload-length digit-length breadth (`coordination_outbox_payload_length_digit_length_breadth`, CLI `outbox-payload-length-digit-length-breadth-report`)

Live outbox events grouped by digit length of payload byte
length, emitting no topic or length. Only
`length(payload)` is read, never content. Blob storage
joins (zero length is one digit; `zero_length_events` an
overlapping subset of joined); text/integer/real/NULL
payload counts once as `invalid_payload_events` and topic
is never classified, so joined + invalid reconciles to
`events`. Topic validity classified only for joined rows;
`digit_lengths_with_*` overlap.

Tests: `tests/test_phase37_reports.py` (breadth and
reconciliation, invalid precedence, owner/tool/topic
overlap, strict storage types, legacy ledger,
empty/missing/malformed/partial/CLI/no-values per
increment).
