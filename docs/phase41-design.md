# Phase 41 · Owner+token / tool+cost / topic+seq combined-length breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–40. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed/partial schema is
`coordination_db_unavailable`; a missing table is zeros).
Counts only: no owner, resource, tool, topic, token, cost,
seq, digest, state, or length value is ever emitted.

Design self-checked via the Apifuli relay (`gpt-6.3-astra`,
after 星驰 chat-completions disabled with
`client_not_allowed`, freegg token invalid, OpenMinds
stream-required): strict SQLite storage types before any
length/value test, combined length is a sum-of-lengths
bucket (different pairs may collide), invalid rows stay in
explicit non-joining buckets with the secondary column
never classified, duplicate rows counted as rows, lengths
are Python character counts on text that passed the
writers' id rule, and NULL-owner leases stay disjoint from
both joined and invalid rows.

None of the three is covered earlier: owner length (30.1),
token digit length (33.3), resource+owner (39.2) and
resource+token (40.1) are other groupings; tool length
(30.2), cost digit length (35.3), key+tool (38.3) and
key+cost (40.2) likewise; topic length, seq digit length
(35.2), id+topic (38.1) and tombstone topic+seq (40.3)
likewise. None groups by these sums.

## 41.1 Lease owner+token combined-length breadth (`coordination_lease_owner_token_combined_length_breadth`, CLI `lease-owner-token-combined-length-breadth-report`)

Leases grouped by `len(owner)` plus the decimal digit
length of `token`, emitting no owner, resource, token, or
length. NULL owner is `released_leases` first (disjoint,
never coalesced to length 0, token never classified);
valid owner (writers' id rule, text storage) and
integer-storage token ≥ 1 join; either invalid (including
empty, non-text, real, text, ≤ 0) counts once as
`invalid_leases` and resource is never classified, so
joined + released + invalid reconciles to `leases`.
Resource class (valid / invalid) is classified only for
joined rows; `lengths_with_*` overlap.

## 41.2 Ledger tool+cost combined-length breadth (`coordination_ledger_tool_cost_combined_length_breadth`, CLI `ledger-tool-cost-combined-length-breadth-report`)

Ledger entries grouped by `len(tool)` plus the decimal
digit length of `cost` (cost 0 is one digit), emitting no
tool, cost, state, or length. Valid tool (writers' id
rule, text storage) and integer-storage cost ≥ 0 join;
either invalid counts once as `invalid_entries` and state
is never classified, so joined + invalid reconciles to
`entries`. State class (known reserved/settled/released/
unknown text / other text including empty / non-text) is
classified only for joined rows; `lengths_with_*` overlap.

## 41.3 Outbox topic+seq combined-length breadth (`coordination_outbox_topic_seq_combined_length_breadth`, CLI `outbox-topic-seq-combined-length-breadth-report`)

Outbox events grouped by `len(topic)` plus the decimal
digit length of `seq` (seq 0 is one digit), emitting no
topic, seq, digest, or length. Valid topic (writers' id
rule, text storage) and integer-storage seq ≥ 0 join;
either invalid counts once as `invalid_events` and digest
is never classified, so joined + invalid reconciles to
`events`. Digest class (valid 64-char lowercase hex /
other text / non-text) is classified only for joined
rows; `lengths_with_*` overlap.

Tests: `tests/test_phase41_reports.py` (breadth and
reconciliation, released-owner precedence including
invalid token, resource/state/digest overlap, strict
storage types, empty/missing/malformed/partial/CLI/
no-values per increment).
