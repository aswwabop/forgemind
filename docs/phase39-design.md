# Phase 39 · Tombstone/lease/delivery combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–38. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No ids, topics,
resources, owners, subs, digests, tokens, seqs, attempts,
or lengths are emitted — counts only. Category counts
reconcile to the rows examined in every report. Design
self-checked via the Apifuli relay (`gpt-6.3-astra`, after
星驰 returned `client_not_allowed`, freegg `model_not_found`,
OpenMinds `stream_required`): strict SQLite storage types
before any length/value test, combined length is a
sum-of-lengths bucket (different pairs may collide),
invalid rows stay in explicit non-joining buckets with the
secondary column never classified, duplicate rows counted
as rows.

None of the three is covered earlier: live id+topic
combined length (38.2) is another population and tombstone
id/topic length (32.1/33.1) group by one length alone;
resource/owner length (29.1/30.1) and sub length / seq
digit length (30.3/32.3) are marginals, none by the sum.

## 39.1 Outbox tombstone id+topic combined-length breadth (`coordination_outbox_tombstone_id_topic_combined_length_breadth`, CLI `outbox-tombstone-id-topic-combined-length-breadth-report`)

Outbox tombstones grouped by `len(event_id) + len(topic)`
characters, emitting no id, topic, or length. Both must
pass the writers' id rule with text storage to join;
either invalid (including empty, non-text, NULL) counts
once as `invalid_id_tombstones` and digest is never
classified, so joined + invalid reconciles to
`tombstones`. Digest class (valid 64-char lowercase hex /
other text / non-text) is classified only for joined
rows; `lengths_with_*` overlap.

## 39.2 Lease resource+owner combined-length breadth (`coordination_lease_resource_owner_combined_length_breadth`, CLI `lease-resource-owner-combined-length-breadth-report`)

Leases grouped by `len(resource) + len(owner)` characters,
emitting no resource, owner, or length. Precedence:
invalid resource counts as `invalid_id_leases`; then NULL
owner is `released_leases`, a disjoint non-joining class
(never coalesced to length 0); then invalid non-NULL
owner is `invalid_id_leases`. Token class (integer ≥ 1
valid / other including NULL, real, text, ≤ 0) is
classified only for joined rows; `lengths_with_*`
overlap. Joined + released + invalid reconciles to
`leases`.

## 39.3 Delivery sub+seq combined-length breadth (`coordination_delivery_sub_seq_combined_length_breadth`, CLI `delivery-sub-seq-combined-length-breadth-report`)

Deliveries grouped by `len(sub)` plus the decimal digit
length of `seq` (seq 0 is one digit), emitting no sub,
seq, or length. Valid sub (writers' id rule, text
storage) and integer-storage seq ≥ 0 join; either invalid
counts once as `invalid_deliveries` and attempts is never
classified, so joined + invalid reconciles to
`deliveries`. Attempts class (integer 0 / integer > 0 /
other including negative, NULL, real, text) is classified
only for joined rows; `lengths_with_*` overlap.

Tests: `tests/test_phase39_reports.py` (breadth and
reconciliation, invalid/released precedence, digest/
token/attempts overlap, strict storage types,
empty/missing/malformed/partial/CLI/no-values per
increment).
