# Phase 45 · Token+expiry / tool+state / seq+attempts combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–44. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no token, expiry, owner, tool, state, key, seq,
attempts, sub, or length value is ever emitted.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`;
星驰 remained unavailable per the standing rotation): its
ambiguity questions are resolved by the standing conventions —
strict SQLite storage types before any length/value test,
Python character lengths, combined length is a sum-of-lengths
bucket (different pairs may collide), invalid rows counted
once in explicit non-joining buckets with the secondary column
never classified, duplicate rows counted as rows, zero is one
decimal digit. Token is integer storage ≥ 1; expiry uses
`len(str(int(v)))` on finite numeric storage ≥ 0 (0.x is one
digit; negative and non-finite values are invalid), matching
37.1/44.1. Seq and attempts are integer storage ≥ 0.

None of the three is covered earlier: token digit length
(33.3), expiry digit length (37.1), resource+token (40.1),
owner+token (41.1), owner+expiry (43.1) and resource+expiry
(44.1) are other groupings; tool length (30.2), state length
(36.3), key+tool (38.3), tool+cost (41.2), state+cost (43.2)
and key+state (44.2) likewise; seq digit length (32.3),
attempts digit length (36.1), sub+seq (39.3) and sub+attempts
(42.2) likewise. None groups by these sums.

## 45.1 Lease token+expiry combined-length breadth (`coordination_lease_token_expiry_combined_length_breadth`, CLI `lease-token-expiry-combined-length-breadth-report`)

Leases grouped by the decimal digit length of `token` plus the
decimal digit length of `int(expires_at)`, emitting no token,
expiry, owner, or length. Integer-storage token ≥ 1 and finite
numeric-storage expiry ≥ 0 join; either invalid counts once as
`invalid_leases` and owner is never classified, so joined +
invalid reconciles to `leases`. Owner class (valid / released
NULL / invalid) is classified only for joined rows;
`lengths_with_*` overlap.

## 45.2 Ledger tool+state combined-length breadth (`coordination_ledger_tool_state_combined_length_breadth`, CLI `ledger-tool-state-combined-length-breadth-report`)

Entries grouped by `len(tool)` plus `len(state)`, emitting no
tool, state, key, or length. Valid tool (writers' id rule, text
storage) joins with every text-storage state, including empty
and unknown text; either invalid counts once as
`invalid_entries` and key is never classified, so joined +
invalid reconciles to `entries`. Key validity is classified
only for joined rows; `lengths_with_*` overlap.

## 45.3 Delivery seq+attempts combined-length breadth (`coordination_delivery_seq_attempts_combined_length_breadth`, CLI `delivery-seq-attempts-combined-length-breadth-report`)

Deliveries grouped by the decimal digit length of `seq` plus
the decimal digit length of `attempts` (zero is one digit),
emitting no seq, attempts, sub, or length. Integer-storage
seq ≥ 0 and integer-storage attempts ≥ 0 join; either invalid
counts once as `invalid_deliveries` and sub is never
classified, so joined + invalid reconciles to `deliveries`.
Sub validity is classified only for joined rows;
`lengths_with_*` overlap.

Tests: `tests/test_phase45_reports.py` (breadth and
reconciliation, sum-bucket collision, secondary-column
overlap and non-classification for invalid rows, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
