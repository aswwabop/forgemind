# Phase 29 · Resource/key/name-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–28. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
resources, digests, payloads, cursor values, or lengths are
emitted — counts only. Category counts reconcile to the rows
examined in every report. Design self-checked via the
Apifuli relay (`gpt-6.3-astra`): keep the row universe and
precedence explicit per report, require exact SQLite storage
types (blob/text lookalikes and numeric-looking text never
pass), define length only for valid ids (ASCII id rule, so
no embedded NUL or unicode-length ambiguity), keep writer
state `unknown` distinct from the catch-all `unknown_state`,
and count duplicate-identity rows as rows, not identities.

None of the three is covered by an earlier report: lease
owner breadth (24.3) groups by exact owner, token breadth
(26.3) by exact token and expiry breadth (28.1) by exact
expiry instant, none by resource length; ledger tool
breadth (24.1) groups by exact tool and cost/window
breadths (26.2/27.2/28.2) by exact cost or window value,
none by key length; subscription cursor breadth (25.2)
groups by exact cursor value, not name length. Topic-length
breadth (28.3) is the outbox analogue of this phase's shape.

## 29.1 Lease resource-length breadth (`coordination_lease_resource_length_breadth`, CLI `lease-resource-length-breadth-report`)

Valid-resource leases grouped by exact resource length in
characters, emitting no resource or length: distinct
lengths, singleton vs multi-lease lengths, leases in
multi-lease lengths, and max leases per length. A valid
resource (writers' id rule, text storage only) joins
whatever its token or expiry look like (that validity is
19.3/23.3, overlapping, not rechecked); other rows count
once as `invalid_resource_leases`, so joined + invalid
reconciles to `leases`. Duplicate resources — impossible
under the writers' primary key, possible in a non-PK
schema — each join: totals count rows, not distinct
resources. The `lengths_with_*` counts overlap by owner
class (valid owner / NULL released floor / invalid owner,
as in 24.3/28.1, mutually exclusive per lease);
`lengths_with_multiple_owner_states` counts lengths
spanning two or more classes. Token and expiry are never
read.

## 29.2 Ledger key-length breadth (`coordination_ledger_key_length_breadth`, CLI `ledger-key-length-breadth-report`)

Valid-key ledger rows grouped by exact key length in
characters, emitting no key or length: distinct lengths,
singleton vs multi-row lengths, rows in multi-row lengths,
and max rows per length. Classification precedence: an
invalid key (writers' id rule, text storage only) counts
once as `invalid_key_rows` and its state is never
classified; a valid key joins whatever its tool, cost,
digest or window look like (that validity overlaps
18.3/22.x, not rechecked; the tool column is never read),
so joined + invalid reconciles to `ledger_rows`.
Duplicate keys each join, as in 29.1. Writer state is
classified only for joined rows, exactly one class per row
by exact text storage: `reserved` / `settled` / `released`
/ `unknown` (the writers' own uncertain-outcome state),
and every other value or storage type (NULL, blob
lookalikes, numbers, unrecognized text) as the separate
`unknown_state` class, never merged with writer `unknown`.
The `lengths_with_*` counts overlap;
`lengths_with_multiple_states` counts lengths carrying two
or more classes, `unknown_state` included. Digests and
costs are never read.

## 29.3 Subscription name-length breadth (`coordination_subscription_name_length_breadth`, CLI `subscription-name-length-breadth-report`)

Valid-name subscriptions grouped by exact name length in
characters, emitting no name, length or cursor value:
distinct lengths, singleton vs multi-subscription lengths,
subscriptions in multi-subscription lengths, and max
subscriptions per length. A valid name (writers' id rule,
text storage only) joins whatever its cursor looks like;
other rows count once as `invalid_name_subscriptions`, so
joined + invalid reconciles to `subscriptions`. Unlike
25.2, duplicate names each join — the grouping key is
length, not identity — so totals count rows, not distinct
names, and there is no duplicate class. Cursor class is
classified only for joined rows, exactly one per row, by
the 25.2 validity definition (integer storage, ≥ 0) split
in two: zero cursor, positive cursor, or invalid cursor
(negative, real storage including 1.0, numeric-looking
text, NULL, blob). The `lengths_with_*` counts overlap;
`lengths_with_multiple_cursor_states` counts lengths
carrying two or more classes.

Tests: `tests/test_phase29_reports.py` (breadth and
reconciliation, owner/state/cursor overlap, invalid-first
precedence, strict storage types, duplicate rows,
empty/missing/malformed/partial/CLI/no-names per
increment).
