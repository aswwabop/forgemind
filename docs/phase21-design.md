# Phase 21 · Event/delivery, topic, lease/ledger consistency (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–20. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, or payloads are emitted — counts only. Identity
validity reuses the writers' id rule; a missing table
reports zeros for that side; legacy deliveries without
`requeued` still audit.

## 21.1 Event/delivery consistency (`coordination_event_delivery_consistency`, CLI `event-delivery-consistency-report`)

Whether each valid delivery's seq still has a valid outbox
event (identity-level validity: integer seq >= 1, valid
event_id/topic; payload/digest validity stays in 19.2).
Writer semantics were verified against `Outbox.prune`
before classifying: pruning deletes an event and its
delivery rows in the same transaction, only once every
cursor passed the event and no unacked delivery remains —
so a missing event is never normal prune residue, in any
state, including acked and dead. Severity differs:
`missing_event_pending`/`missing_event_requeued` is owed
work `poll` can no longer return (it joins the outbox),
`missing_event_dead` can neither be listed nor requeued,
and `missing_event_acked` is a harmless leftover of
finished work. State precedence matches 20.1 (dead, acked,
requeued, pending). `seq_beyond_max_event` is the subset of
missing deliveries past the largest valid event seq — every
valid delivery when no valid event exists — and overlaps
the `missing_event_*` counts. Invalid rows count as
`skipped_deliveries`/`skipped_events`.

## 21.2 Topic coverage consistency (`coordination_topic_coverage_consistency`, CLI `topic-coverage-report`)

The subscriptions schema is `(name, cursor)` only — no topic
column, no per-topic subscription: every subscription is a
global cursor over all topics, so this report does not
invent per-topic subscribers. The real cross is cursor
position against each topic's largest valid seq.
`topics_with_subscribers` is every topic when at least one
valid subscription exists and zero otherwise (mirror:
`topics_without_subscribers`); `cursor_beyond_topic_max` /
`cursor_at_topic_max` / `cursor_behind_topic_max` count
(subscription, topic) pairs by position only — behind does
not prove unacked work on that topic (non-contiguous acks,
20.1), and beyond is ordinary once later topics advance the
cursor past an older topic's last event. A topic with no
events cannot appear, so that case is reported from the
other side as `subscriptions_with_no_topics`.
`topics_passed_by_all_subscriptions` is cursor-position
prune eligibility only; unacked deliveries can still block
pruning.

## 21.3 Lease/ledger consistency (`coordination_lease_ledger_consistency`, CLI `lease-ledger-consistency-report`)

`leases` and `tool_ledger` share no key or foreign key: a
lease resource (often `outbox-consumer/<hash>`) and a ledger
tool name are independent namespaces, and the ledger's quota
window has no defined relation to a lease's expiry, so no
window/expiry cross is reported — comparing them would
fabricate a linkage the writers do not maintain. The report
counts only exact name overlap between valid lease resources
and valid ledger tool names (`shared_names` /
`lease_only_names` / `ledger_only_names`), owned vs
ownerless valid leases split by that overlap, and ledger
rows by state split the same way. Overlap is a naming
coincidence to eyeball, not evidence a lease guards a tool
or caused a reservation. Valid lease = resource passes the
id rule, owner NULL or valid (token/expiry is 19.3); valid
ledger row = tool valid, state known (key/digest/cost/window
is 18.3; keys/digests are never read).

Tests: `tests/test_phase21_reports.py` (missing-event states
and beyond-max, legacy/no-event, topic pair positions,
no-subscriptions/no-topics, lease/ledger overlap and state
split, empty/missing/malformed/CLI/no-names per increment).
