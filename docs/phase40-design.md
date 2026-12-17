# Phase 40 · Resource+token / key+cost / topic+seq combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–39. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No resources,
owners, keys, topics, digests, tokens, costs, seqs, states,
or lengths are emitted — counts only. Category counts
reconcile to the rows examined in every report. Design
self-checked via the Apifuli relay (`gpt-6.3-astra`, after
星驰 chat-completions disabled, freegg token invalid on
responses, OpenMinds responses-only): strict SQLite storage
types before any length/value test, combined length is a
sum-of-lengths bucket (different pairs may collide),
invalid rows stay in explicit non-joining buckets with the
secondary column never classified, duplicate rows counted
as rows, lengths are Python character counts on text that
passed the writers' id rule.

None of the three is covered earlier: resource length
(29.1), token digit length (33.3) and resource+owner
combined (39.2) are other groupings; key length (29.2),
cost digit length (35.3) and key+tool combined (38.3)
likewise; tombstone topic length (33.1), seq digit length
and id+topic combined (39.1) likewise. None groups by
these sums.

## 40.1 Lease resource+token combined-length breadth (`coordination_lease_resource_token_combined_length_breadth`, CLI `lease-resource-token-combined-length-breadth-report`)

Leases grouped by `len(resource)` plus the decimal digit
length of `token`, emitting no resource, owner, token, or
length. Valid resource (writers' id rule, text storage)
and integer-storage token ≥ 1 join; either invalid
(including empty, non-text, NULL, real, text, ≤ 0) counts
once as `invalid_leases` and owner is never classified, so
joined + invalid reconciles to `leases`. Owner class
(valid / released NULL / invalid) is classified only for
joined rows — released rows join here, unlike 39.2 where
owner is part of the sum; `lengths_with_*` overlap.

## 40.2 Ledger key+cost combined-length breadth (`coordination_ledger_key_cost_combined_length_breadth`, CLI `ledger-key-cost-combined-length-breadth-report`)

Ledger entries grouped by `len(key)` plus the decimal
digit length of `cost` (cost 0 is one digit), emitting no
key, cost, state, or length. Valid key (writers' id rule,
text storage) and integer-storage cost ≥ 0 join; either
invalid counts once as `invalid_entries` and state is
never classified, so joined + invalid reconciles to
`entries`. State class (known reserved/settled/released/
unknown text / other text including empty / non-text) is
classified only for joined rows; `lengths_with_*` overlap.

## 40.3 Outbox tombstone topic+seq combined-length breadth (`coordination_outbox_tombstone_topic_seq_combined_length_breadth`, CLI `outbox-tombstone-topic-seq-combined-length-breadth-report`)

Outbox tombstones grouped by `len(topic)` plus the decimal
digit length of `seq` (seq 0 is one digit), emitting no
topic, seq, digest, or length. Valid topic (writers' id
rule, text storage) and integer-storage seq ≥ 0 join;
either invalid counts once as `invalid_tombstones` and
digest is never classified, so joined + invalid reconciles
to `tombstones`. Digest class (valid 64-char lowercase hex
/ other text / non-text) is classified only for joined
rows; `lengths_with_*` overlap.

Tests: `tests/test_phase40_reports.py` (breadth and
reconciliation, released-owner joining, state/digest
overlap, strict storage types,
empty/missing/malformed/partial/CLI/no-values per
increment).
