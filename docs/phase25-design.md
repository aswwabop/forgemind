# Phase 25 · Topic/cursor/tombstone breadth (unreleased)

Read-only operator increments on the Phase 11 coordination DB,
building on Phases 13–24. All open `mode=ro` in one snapshot
(missing file is `coordination_db_missing` and creates
nothing; malformed or partial-schema — a present table
missing a column the report reads — is
`coordination_db_unavailable`). Findings never fail these
reports: exit 0 on a successful read, 2 unable/invalid.
Nothing here repairs, prunes, or rewrites. No names, keys,
digests, payloads, or cursor values are emitted — counts
only. Category counts reconcile to the rows examined in
every report. Design reviewed via the Apifuli relay
(`gpt-6.3-astra`, after 星驰 refused the client): keep
strictly additive breadth views, declare overlap vs
precedence explicitly, never emit grouped values.

None of the three is covered by an earlier report: topics
(13.2) names each topic and the outbox audit (19.2) counts
only distinct/invalid topics; the subscription audit (19.1)
counts distinct/shared cursors over every valid-cursor row
(including invalid-name rows) and emits min/max cursor;
tombstone reconciliation (18.2) and the identity audit
(20.3) are per-table, with no cross-table identity grouping.

## 25.1 Outbox topic breadth (`coordination_outbox_topic_breadth`, CLI `outbox-topic-breadth-report`)

Count-only concentration view beside the named topics
report (13.2): distinct valid topics carrying events,
singleton vs multi-event topics, events in multi-event
topics, max events per topic. Grouping is by topic validity
alone (writers' id rule, no normalization): a row with a
valid topic joins whatever its seq, event id, payload or
digest look like — that row validity is 19.2, overlapping
this report, not rechecked — and invalid-topic rows count
once as `invalid_topic_events`, so joined + invalid
reconciles to `events` and singleton + multi-event
reconciles to `distinct_topics`. Only the topic column is
read; payloads, event ids and digests are never read.

## 25.2 Subscription cursor breadth (`coordination_subscription_cursor_breadth`, CLI `subscription-cursor-breadth-report`)

Valid subscriptions grouped by cursor value, emitting no
cursor value: distinct values, singleton vs
multi-subscription values, subscriptions in
multi-subscription values, max subscriptions per value, and
`zero_cursor_subscriptions` — an overlapping subset of the
valid subscriptions, not a disjoint category (sharing a
cursor, zero included, is normal). `valid_subscriptions`
counts rows that actually join (the first valid row per
name), not every row with a valid name and cursor. Rows
that cannot join count once in precedence order: invalid name
(`invalid_name_subscriptions`), then invalid cursor
(`invalid_cursor_subscriptions`, non-integer or negative),
then a repeat of an already-joined name
(`duplicate_subscription_rows`, as in 23.2/24.2; a name
whose earlier row failed validity has not joined, so its
first valid row still joins). Valid + invalid-name +
invalid-cursor + duplicate reconciles to `subscriptions`;
singleton + multi-subscription reconciles to
`distinct_cursors`.

## 25.3 Tombstone breadth (`coordination_tombstone_breadth`, CLI `tombstone-breadth-report`)

The three tombstone tables counted per table (rows, invalid
identities, distinct valid identities each) and valid
identities grouped across tables: identities appearing in
exactly one, two, or all three tables. Identity is the
exact string (writers' id rule, no normalization) in each
table's identity column — event id, subscription name,
ledger key. Those are different namespaces, so a shared
string is exact-name overlap only, explicitly non-causal
(as in 21.3). Grouping is by identity validity alone;
topic, digest, seq and cursor metadata are never read, so
a valid-identity row joins whatever its metadata looks
like (metadata validity is 18.2/20.3, overlapping, not
rechecked). Each identity counts at most once per table
(`identity_table_memberships`); rows repeating an identity
already seen in the same table — impossible under the
writers' primary keys, possible in a non-PK schema — count
as `duplicate_identity_rows` and add no membership. Valid
+ invalid reconciles to `tombstones`, valid = memberships
+ duplicates, memberships = the per-table distinct sum =
one-table + 2·two-table + 3·three-table identities, and
one + two + three reconciles to `distinct_identities`.
Missing tables report zeros independently.

Tests: `tests/test_phase25_reports.py` (breadth and
reconciliation, metadata-overlap joins, name/cursor/
duplicate precedence, duplicate identities, empty/missing/
malformed/partial/CLI/no-names per increment).
