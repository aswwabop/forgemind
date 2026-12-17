# Phase 12 · Coordination operator admin (unreleased)

Local, offline operator increments on the Phase 11 coordination DB.
All default-off/opt-in; nothing here claims exactly-once, and no
admin action stops a running holder or undoes external effects.

## 12.1 Lease admin (`list_leases` / `force_expire`, CLI `leases`/`force-expire`)

`LeaseStore.list_leases(limit=100)` is read-only, ordered by
resource, and includes inactive rows — their token is the fencing
floor an operator must see before acting. CLI `leases [--limit N]`
joins the read-only set (`mode=ro`, missing file creates nothing,
`count`/`truncated` as in 11.10).

`force_expire(resource, expected_token=...)` is the explicit write
for a wedged holder. `expected_token` is mandatory: the operator
attests which incarnation they inspected, so a lease renewed or
taken over since listing is `lease_changed` and untouched — never
blindly killed. Absent resource is `unknown_lease`, a bad token
`invalid_token`. On success, in one transaction: owner cleared,
expiry zeroed, token incremented, so the old holder's next
`guard` fails immediately and its token is never reissued.
Already inactive with the expected token is idempotent (no second
bump). Concurrent force-expires serialize: exactly one wins.
CLI additionally requires `--confirm`
(`force_expire_not_confirmed`) and refuses a missing DB.

Honest limit: force-expire does not stop a running holder; it
fences its next guarded write. Unguarded external side effects
remain possible until the holder next checks, exactly as with
natural expiry. Knowing a token is not authorization — hosts must
gate who can call this, as with `reconcile`/`requeue`.

## 12.2 Coordination health (`coordination_health`, CLI `health`)

Read-only point-in-time aggregate: active/inactive leases, events,
dead letters, subscriptions, total lag (owed deliveries; one event
owed to two subscriptions counts twice, requeued dead letters
included), reserved/unknown ledger rows, ledger/outbox tombstone
counts. `attention` is true iff dead letters or unknown rows exist
— both need an explicit operator decision. CLI exit codes: 0
clean, 1 attention, 2 unable to check (missing file
`coordination_db_missing` creating nothing, malformed table
`coordination_db_unavailable`, never silently zero). Absent store
tables count zero (subset DBs are valid, 11.12). Output carries
`"snapshot": true`: a clean snapshot can go stale immediately and
says nothing about external effects or future operations.

## 12.3 Ledger prune CLI (`ledger-prune`, bounded `ToolLedger.prune`)

`ToolLedger.prune(before=..., limit=None, dry_run=False)` gains a
bound and a dry-run; `limit=None` keeps the original unbounded API
behaviour, the CLI always passes a bound (default 1000,
1..100000). Eligibility unchanged: settled/released rows from
buckets starting strictly before the cutoff, deterministic
(window_start, key) order, select+delete+tombstone in one
transaction. Reserved/unknown rows and lifetime (bucketless) rows
are never pruned. Dry-run counts the same bounded eligible set
and deletes nothing (CLI dry-run is `mode=ro`). Pruned keys leave
tombstones forever — there is no tombstone deletion, so a pruned
key can never re-execute (`key_retired`); `tombstone_count()` and
the CLI output report how many are retained, scoped to this file
only, not a complete execution history. Missing DB is refused,
never created, for both dry-run and write.

Tests: `tests/test_phase12_admin_health.py` (listing incl.
inactive/limit, force-expire fencing/idempotent/refusals/concurrent
single winner, CLI confirm + missing-DB hygiene, health counts/
attention/exit codes/subset/malformed, prune limit/dry-run/
tombstone/key_retired/CLI roundtrip).

## 12.4 Verify (`coordination_verify`, CLI `verify`)

Read-only (`mode=ro`, missing file creates nothing, malformed
table `coordination_db_unavailable`) integrity + cross-table
invariant check. Unlike backup validation it never refuses the
file outright: every violation is a `(code, count)` problem —
SQLite integrity, lease token/owner-expiry shape, subscription
cursor negative or beyond the tail (outbox + tombstone seqs),
orphan deliveries, dead+acked / dead+requeued, ledger
state/cost/window shape, and key/event/subscription rows that
are also tombstoned. No ids, payloads, keys, or SQLite message
text are reported. Absent store tables are a valid subset and
skip their checks, except rows referencing an absent store.
Exit codes: 0 ok, 1 problems, 2 unable to check. It repairs
nothing, and a clean verdict proves internal consistency only —
not external effects, holder behaviour, or outcome truth.

## 12.5 Subscription admin (`list_subscriptions` / `drop_subscription`)

`list_subscriptions(limit=100)` is read-only, ordered by name,
with cursor, lag (owed deliveries, as `lag`), and dead-letter
count. CLI `subscriptions` joins the read-only set and also
reports `retired_names`.

`drop_subscription(name, expected_cursor=...)` retires a
subscription: `expected_cursor` is mandatory (progressed since
listing is `subscription_changed`, untouched), dead letters
block (`subscription_has_dead_letters`, never silently
discarded), and on success one transaction deletes delivery
rows + subscription and tombstones the name forever —
re-subscribing it is `subscription_retired`, a new consumer
needs a fresh name. The result reports lag discarded. CLI
additionally requires `--confirm` and refuses a missing DB.
The tombstone table is part of the backup/restore schema
contract, so retired names stay retired across restore.

Honest limits: owed deliveries are abandoned and dropping can
make events prune-eligible for the remaining subscriptions —
an explicit retention decision. Dropping the last subscription
still prunes nothing. Stop the consumer first; a running
consumer's next poll/ack fails `unknown_subscription` and
already-held deliveries may still cause side effects.

## 12.6 Ledger listing (`list_ledger`, CLI `ledger`)

Read-only listing by optional `state`/`tool`, ordered by key,
bounded 1..1000, digests not exposed. There is no creation-time
column: age/outcome must not be inferred from position.
`reserved` is charged-unresolved, not proof of active
execution; `unknown` still awaits reconcile. Listing never
transitions, retries, prunes, or deletes.

Tests: `tests/test_phase12_verify_subscriptions_ledger.py`
(verify clean/subset/missing/problems/no-id-leak/tombstone
overlap/malformed, subscription list/drop/refusals/dead-letter
block/concurrent single winner/backup-restore retirement,
ledger filters/refusals/CLI/missing/subset).
