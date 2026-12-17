# Phase 30 · Owner/tool/sub-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–29. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, tools,
lengths, or values are emitted — counts only. Category
counts reconcile to the rows examined in every report.
Design self-checked via the Apifuli relay
(`gpt-6.3-astra`): exact SQLite storage types before any
value test (blob/text lookalikes and numeric-looking text
never pass), length defined only for valid ids (ASCII id
rule, so no embedded NUL or unicode-length ambiguity),
writer state `unknown` kept distinct from the catch-all
`unknown_state`, and duplicate-identity rows counted as
rows, not identities.

None of the three is covered by an earlier report: lease
owner breadth (24.3) groups by exact owner and
resource-length breadth (29.1) by resource length, none by
owner length; ledger tool breadth (24.1) groups by exact
tool and key-length breadth (29.2) by key length, none by
tool length; delivery attempts/flag breadths (26.1/27.1)
group by attempts value or flag combination and
subscription name-length breadth (29.3) covers the
subscriptions table, none groups deliveries by sub length.

## 30.1 Lease owner-length breadth (`coordination_lease_owner_length_breadth`, CLI `lease-owner-length-breadth-report`)

Valid-owner leases grouped by exact owner length in
characters, emitting no owner or length: distinct lengths,
singleton vs multi-lease lengths, leases in multi-lease
lengths, and max leases per length. NULL owner is the
released fencing floor and counts once as
`released_leases`; every other invalid owner (bad id,
non-text storage) counts once as `invalid_owner_leases`;
neither joins, so joined + released + invalid reconciles
to `leases`. Duplicate owners each join: totals count
rows, not distinct owners. Resource validity (writers' id
rule, text storage only) is classified only for joined
leases; the `lengths_with_*` counts overlap and
`lengths_with_multiple_resource_states` counts lengths
spanning both classes. Token and expiry are never read.

## 30.2 Ledger tool-length breadth (`coordination_ledger_tool_length_breadth`, CLI `ledger-tool-length-breadth-report`)

Valid-tool ledger rows grouped by exact tool length in
characters, emitting no tool or length: distinct lengths,
singleton vs multi-row lengths, rows in multi-row lengths,
and max rows per length. Classification precedence: an
invalid tool (writers' id rule, text storage only) counts
once as `invalid_tool_rows` and its state is never
classified; a valid tool joins whatever its key, cost,
digest or window look like (never read), so joined +
invalid reconciles to `ledger_rows`. Duplicate tools each
join, as in 30.1. Writer state is classified only for
joined rows, exactly one class per row by exact text
storage: `reserved` / `settled` / `released` / `unknown`
(the writers' own uncertain-outcome state), and every
other value or storage type as the separate
`unknown_state` class, never merged with writer `unknown`.
The `lengths_with_*` counts overlap;
`lengths_with_multiple_states` counts lengths carrying two
or more classes, `unknown_state` included.

## 30.3 Delivery sub-length breadth (`coordination_delivery_sub_length_breadth`, CLI `delivery-sub-length-breadth-report`)

Valid-sub deliveries grouped by exact sub length in
characters, emitting no sub or length: distinct lengths,
singleton vs multi-delivery lengths, deliveries in
multi-delivery lengths, and max deliveries per length. An
invalid sub counts once as `invalid_sub_deliveries` and
its attempts are never classified; a valid sub joins
whatever its seq or flags look like (never read), so
joined + invalid reconciles to `deliveries`. Duplicate
subs each join. Attempts class is classified only for
joined rows, exactly one per row: zero attempts, positive
attempts (integer storage, ≥ 0 split in two), or invalid
attempts (negative, real storage including 1.0,
numeric-looking text, NULL, blob). The `lengths_with_*`
counts overlap; `lengths_with_multiple_attempt_states`
counts lengths carrying two or more classes.

Tests: `tests/test_phase30_reports.py` (breadth and
reconciliation, released/invalid precedence, state/attempts
overlap, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-names per
increment).
