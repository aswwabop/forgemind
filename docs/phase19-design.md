# Phase 19 · Subscription, outbox, lease audits (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–18. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, or payloads are emitted — counts only. Identity
validity reuses the writers' id rule; a missing table
reports zeros.

## 19.1 Subscription audit (`coordination_subscription_audit`, CLI `subscriptions-audit-report`)

Row-level cursor validity only; lag (14.2), coverage (15.3)
and cursor-vs-span position (17.3) live elsewhere.
`invalid_names` are non-text or fail the id rule;
`invalid_cursors` are non-integer or negative. Zero/positive
split, min/max, distinct and shared-cursor groups cover
valid cursors only; sharing a cursor is normal (several
subscriptions caught up together), counted, not corruption.

## 19.2 Outbox audit (`coordination_outbox_audit`, CLI `outbox-audit-report`)

Row-level event validity only; topic aggregates (13.2),
payload sizes (16.2) and sequence span (17.3) live elsewhere.
Invalid event ids/topics fail the id rule; `invalid_seqs`
are non-integer or < 1; `invalid_digests` are not 64-char
lowercase hex. `invalid_payloads` are non-blob, empty, over
the writer's size cap, or not JSON (inspected in memory,
never emitted). `digest_mismatches` counts blob payloads
whose sha256 differs from a well-formed stored digest. A
row may count in several buckets; `distinct_topics` covers
valid topics only.

## 19.3 Lease audit (`coordination_lease_audit`, CLI `leases-audit-report`)

Identity/token validity only; expiry distribution (17.1)
lives elsewhere, so no now-relative categories.
`invalid_resources`/`invalid_owners` fail the id rule; a
NULL owner is the released fencing floor (`ownerless`), not
invalid. `invalid_tokens` are non-integer or < 1;
distinct/shared cover valid tokens only, and equal tokens on
different resources are normal. `invalid_expiries` are
non-numeric, non-finite, or negative;
`owned_without_expiry` counts owner-set rows with expiry
exactly 0, which no writer produces.

Tests: `tests/test_phase19_reports.py` (cursor
validity/shared/empty/missing/partial-schema/CLI/no-names,
event id/topic/seq/digest/payload/mismatch/empty/CLI/
no-payloads, lease identity/token/shared/expiry/empty/
missing/CLI/no-names).
