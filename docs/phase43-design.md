# Phase 43 · Owner+expiry / state+cost / tombstone id+seq combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–42. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no owner, resource, state, tool, event id,
expiry, cost, seq, digest, or length value is ever emitted.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation):
strict SQLite storage types before any length/value test,
combined length is a sum-of-lengths bucket (different pairs
may collide), invalid rows stay in explicit non-joining
buckets with the secondary column never classified,
duplicate rows counted as rows, lengths are Python character
counts, and zero is one decimal digit. Expiry uses
`len(str(int(v)))` on finite numeric storage ≥ 0 (0.x is one
digit), matching 37.1.

None of the three is covered earlier: owner length,
expiry digit length (37.1), resource+owner (39.2),
resource+token (40.1) and owner+token (41.1) are other
groupings; state length (36.3), cost digit length (35.3),
key+cost (40.2) and tool+cost (41.2) likewise; tombstone
id length (31.2), tombstone seq digit length (34.2),
id+topic (39.1), topic+seq (40.3) and live id+seq (42.3)
likewise. None groups by these sums.

## 43.1 Lease owner+expiry combined-length breadth (`coordination_lease_owner_expiry_combined_length_breadth`, CLI `lease-owner-expiry-combined-length-breadth-report`)

Leases grouped by `len(owner)` plus the decimal digit
length of `int(expires_at)`, emitting no owner, resource,
expiry, or length. Valid owner (writers' id rule, text
storage; a NULL released owner does not join) and finite
numeric-storage expiry ≥ 0 join; either invalid counts
once as `invalid_leases` and resource is never classified,
so joined + invalid reconciles to `leases`. Resource
validity is classified only for joined rows;
`lengths_with_*` overlap.

## 43.2 Ledger state+cost combined-length breadth (`coordination_ledger_state_cost_combined_length_breadth`, CLI `ledger-state-cost-combined-length-breadth-report`)

Entries grouped by `len(state)` plus the decimal digit
length of `cost` (cost 0 is one digit), emitting no state,
tool, cost, or length. Shape report: every text-storage
state joins, including empty and unknown text, with
integer-storage cost ≥ 0; either invalid counts once as
`invalid_entries` and tool is never classified, so joined
+ invalid reconciles to `entries`. Tool validity is
classified only for joined rows; `lengths_with_*` overlap.

## 43.3 Outbox tombstone id+seq combined-length breadth (`coordination_outbox_tombstone_id_seq_combined_length_breadth`, CLI `outbox-tombstone-id-seq-combined-length-breadth-report`)

Tombstones grouped by `len(event_id)` plus the decimal
digit length of `seq` (seq 0 is one digit), emitting no
event id, seq, digest, or length. Valid event_id (writers'
id rule, text storage) and integer-storage seq ≥ 0 join;
either invalid counts once as `invalid_tombstones` and
digest is never classified, so joined + invalid reconciles
to `tombstones`. Digest class (valid 64-char lowercase
hex / other text / non-text) is classified only for joined
rows; `lengths_with_*` overlap.

Tests: `tests/test_phase43_reports.py` (breadth and
reconciliation, sum-bucket collision, secondary-column
overlap and non-classification for invalid rows, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
