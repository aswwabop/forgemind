# Phase 44 · Resource+expiry / key+state / tombstone name+cursor combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–43. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no resource, owner, key, state, tool, name,
expiry, cursor, or length value is ever emitted.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation): its
ambiguity questions are resolved by the standing conventions —
writers' id rule with strict SQLite storage types before any
length/value test, Python character lengths, combined length
is a sum-of-lengths bucket (different pairs may collide),
invalid rows counted once in explicit non-joining buckets with
the secondary column never classified, duplicate rows counted
as rows, zero is one decimal digit. Expiry uses
`len(str(int(v)))` on finite numeric storage ≥ 0 (0.x is one
digit; -0.5 and non-finite values are invalid), matching 37.1.

None of the three is covered earlier: resource length,
expiry digit length (37.1), resource+owner (39.2),
resource+token (40.1) and owner+expiry (43.1) are other
groupings; key length, state length (36.3), key+tool (38.3),
key+cost (40.2) and state+cost (43.2) likewise; tombstone
name length (31.3), tombstone cursor digit length (34.1)
and live name+cursor (42.1) likewise. None groups by these
sums.

## 44.1 Lease resource+expiry combined-length breadth (`coordination_lease_resource_expiry_combined_length_breadth`, CLI `lease-resource-expiry-combined-length-breadth-report`)

Leases grouped by `len(resource)` plus the decimal digit
length of `int(expires_at)`, emitting no resource, owner,
expiry, or length. Valid resource (writers' id rule, text
storage) and finite numeric-storage expiry ≥ 0 join; either
invalid counts once as `invalid_leases` and owner is never
classified, so joined + invalid reconciles to `leases`.
Owner class (valid / released NULL / invalid) is classified
only for joined rows; `lengths_with_*` overlap.

## 44.2 Ledger key+state combined-length breadth (`coordination_ledger_key_state_combined_length_breadth`, CLI `ledger-key-state-combined-length-breadth-report`)

Entries grouped by `len(key)` plus `len(state)`, emitting no
key, state, tool, or length. Valid key (writers' id rule,
text storage) joins with every text-storage state, including
empty and unknown text; either invalid counts once as
`invalid_entries` and tool is never classified, so joined
+ invalid reconciles to `entries`. Tool validity is
classified only for joined rows; `lengths_with_*` overlap.

## 44.3 Subscription-tombstone name+cursor combined-length breadth (`coordination_subscription_tombstone_name_cursor_combined_length_breadth`, CLI `subscription-tombstone-name-cursor-combined-length-breadth-report`)

Tombstones grouped by `len(name)` plus the decimal digit
length of `cursor` (cursor 0 is one digit), emitting no
name, cursor, or length. Valid name (writers' id rule, text
storage) and integer-storage cursor ≥ 0 join; either invalid
counts once as `invalid_tombstones`, so joined + invalid
reconciles to `tombstones`. No secondary column exists, so
there are no overlap fields.

Tests: `tests/test_phase44_reports.py` (breadth and
reconciliation, sum-bucket collision, secondary-column
overlap and non-classification for invalid rows, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
