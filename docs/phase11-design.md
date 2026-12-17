# Phase 11 · Durable cross-process coordination (unreleased)

Local, offline increments moving three guarantees past the process
boundary. Nothing here claims exactly-once end to end, and none of it
is wired in by default — hosts opt in (11.4–11.6).

## 11.1 Leases with fencing (`LeaseStore`)

Per-resource lease rows in SQLite (WAL, `BEGIN IMMEDIATE`). The
fencing token only increases — release keeps the row, takeover after
expiry increments — and same-owner renewal keeps the token. Expiry is
a liveness mechanism, not proof the old owner stopped: correctness
comes from `guard(resource, token)` at every protected write, so a
paused coordinator resuming after takeover is refused with
`stale_fencing_token`. Caveats: `guard` then acting elsewhere is a
check/use race for external side effects (the downstream must check
the token itself); owner ids should be unique per process incarnation;
wall-clock skew can expire leases early/late, fencing bounds the harm.
Local filesystem only; network filesystems unsupported.

## 11.2 Durable outbox (`Outbox`)

Append is idempotent by `event_id` (same payload digest returns the
original seq; different payload/topic is `event_id_conflict`).
Subscriptions have durable cursors; delivery is at-least-once and
consumers must be idempotent. `ack` marks one event and the cursor
advances only over a contiguous run of acked/dead-lettered events, so
acking ahead cannot skip work. `nack` records a failure (polling is
not a failure) and dead-letters at `max_attempts`; a dead letter is
terminal for that subscription and the cursor may pass it. Ordering
is global by seq. Payloads are bounded (64 KiB canonical JSON).

## 11.3 Durable tool accounting (`ToolLedger`)

Quota reservations persist with lifecycle
`reserved -> settled | released | unknown`. Reserve is atomic:
concurrent requests cannot exceed quota through check-then-increment.
Idempotency keys carry a request digest; reuse with a different
request is `idempotency_conflict`. `unknown` (crash after the tool may
have acted) still counts against quota and cannot silently release —
only explicit `reconcile` settles or releases it. Quota is a lifetime
total per tool in this increment; time windows landed in 11.4
without double-charging across rollover.

## Tests

`tests/test_phase11_coordination.py`: takeover/fencing, concurrent
single-winner acquire, concurrent quota boundary, idempotent
append/reserve, contiguous ack, dead-letter cursor pass, unknown
non-refund, persistence across reopen.

## 11.4 Quota time windows (`ToolLedger.reserve(window_seconds=...)`)

Fixed buckets `floor(now/window)*window`; a reservation counts only
in its own bucket, so rollover never double-charges and the next
bucket starts with full quota. `max_calls` caps reservation count
per bucket. Lifetime rows (no window, incl. pre-11.4 ledgers, whose
digests still replay) count in every bucket — conservative.
Idempotent replay after rollover returns the original row
(`fresh=False`) and charges nothing; a `released` row may be
re-reserved into the current bucket. `prune(before=...)` deletes
only settled/released old-bucket rows and leaves tombstones:
replaying a pruned key is `key_retired`, never re-execution.
Reserved/unknown rows are never pruned. Wall-clock skew shifts
bucket boundaries; it cannot create quota inside a bucket.

## 11.5 ToolGateway durable wiring (opt-in)

`ToolGateway(..., ledger=ToolLedger(...), outbox=Outbox(...))`
replaces the in-memory budget/rate scope with the durable ledger
(budget=quota, window/max_calls from `ToolSpec`), so quota holds
across processes. `invoke(..., idempotency_key=...)`: replay of a
dispatched/uncertain key is denied `duplicate_call` without
executing; same key with different arguments is
`idempotency_conflict` (only an arguments digest is stored).
Success settles; sandbox error/invalid output marks `unknown`
(never silently refunded; host `reconcile` decides, after which a
released key may retry). One best-effort `tool.outcome` outbox
event per dispatched call. Default (no ledger) is unchanged.

## 11.6 Scheduler lease wiring (opt-in)

`Scheduler(..., lease_store=LeaseStore(...), lease_owner=...,
lease_ttl=30)` holds a per-graph lease (resource is a hash of the
graph id) around `run`/`poll`/`run_ready`, on top of the
repository's in-process `coordinate()`. A heartbeat thread renews
at ttl/3; each wave is fencing-guarded before dispatch, so a
coordinator that lost its lease refuses the next wave
(`ConcurrencyError`/`stale_fencing_token`). Held-by-other raises
`ConcurrencyError` immediately (no waiting). Honest limit: a lease
can expire mid-wave — heartbeat plus version-checked task commits
bound the harm; this is not exactly-once dispatch. Default (no
lease store) is unchanged.

Tests: `tests/test_phase11_wiring.py` (rollover/no-double-charge,
max_calls, tombstone prune, cross-gateway quota, duplicate-key
no-execute, unknown-on-failure, lease conflict/takeover/release).

## 11.7 Outbox consumer (`OutboxConsumer`)

Serial per-subscription runner: handler first, ack only after it
returns (crash in between redelivers — handlers must be idempotent,
dedupe on `event_id`); handler exception or unhandled topic nacks
toward dead-letter. `run_until_idle` drains bounded batches and
stops on the first nack so a failing event is not repolled
immediately to burn its attempts; backoff is the caller's policy.
With a `LeaseStore`, each batch acquires the per-subscription lease
(single active consumer across processes, `lease_held` otherwise)
and fencing-guards before every ack/nack, so a consumer that lost
its lease stops instead of acking. The lease bounds concurrency; it
does not replace handler idempotency.

## 11.8 Bootstrap wiring (`build_coordination` / `coordination_db`)

`build_coordination(path)` opens lease/outbox/ledger on one file as
a `CoordinationBundle` (context manager, `close()` releases all).
`build_controller(..., coordination_db=...)` is opt-in: the
controller gains `coordination` and a lease-holding `scheduler`;
unset, both are `None` and behaviour is unchanged. Opening failure
propagates — no silent in-memory fallback. `build_scheduler`
exposes the same wiring for an existing controller.

## 11.9 Coordination CLI (`forgemind coordination`)

`--db PATH status|lag|lease` are read-only (SQLite `mode=ro`; a
missing file is `coordination_db_missing`, exit 2, nothing created).
`subscribe`/`append` are the explicit writes; append is idempotent
by event id and payloads are never echoed in errors. There is no
CLI consume/ack-all: acking requires a real handler (11.7).

Tests: `tests/test_phase11_consumer_cli.py` (ack-after-handler,
redelivery, dead-letter, lease held/lost-mid-batch, bootstrap
default-off and wiring, CLI read-only/write roundtrip).

## 11.10 Unknown-ledger admin (`list_unknown` / CLI `unknown`+`reconcile`)

Operators can now see and resolve the `unknown` rows 11.3/11.5
leave behind, explicitly and one at a time. `ToolLedger.
list_unknown(limit=100)` is read-only: `unknown` rows only,
ordered by key (deterministic; there is no creation-time column
and age must not imply an outcome), limit 1..1000
(`invalid_limit`), request digests never exposed. CLI
`unknown [--limit N]` joins the 11.9 read-only set (`mode=ro`,
missing file is `coordination_db_missing` creating nothing, a
DB without a ledger table lists empty, a malformed ledger table
is `coordination_db_unavailable`); output `count` is rows
returned, `truncated` says more exist. CLI
`reconcile --key K --outcome settled|released` is the explicit
write reusing `ToolLedger.reconcile`: only `unknown` rows
transition; repeating the same outcome is idempotent (exit 0,
same row), the opposite outcome or a `reserved` row is
`invalid_transition` (exit 2, state unchanged), absent key is
`unknown_key`, bad outcome/key are `invalid_outcome`/
`invalid_id` (outcome validated before key and before the
missing-file check; a missing DB is refused, never created).
Concurrent opposite reconciles serialize on the ledger
transaction: exactly one wins. There is still no automatic
retry, deletion, bulk reconcile, or age-based inference — the
operator attests what actually happened, per key.

Tests: `tests/test_phase11_admin.py` (listing order/limit/
read-only, settled+released idempotent repeat vs opposite
refusal, reserved/unknown-key/bad-input codes, concurrent
opposite reconcile single winner, CLI missing-DB/no-create,
truncated listing, reconcile roundtrip and error hygiene).

## 11.11 Dead-letter admin + outbox retention (`dead`/`requeue`/`prune`)

Dead-letter delivery rows are now retained when the cursor passes
them (previously deleted, so pre-11.11 dead letters are
unrecoverable; a `requeued` column migrates in place).
`Outbox.list_dead_letters(subscription=None, limit=100)` is
read-only, ordered by (subscription, seq), payload included in the
API but never shown by the CLI. `Outbox.requeue(subscription, seq)`
is the explicit write: only a dead delivery qualifies
(`not_dead_letter` otherwise; `unknown_subscription`/
`unknown_event`/`invalid_seq` for bad targets), attempts/acked/dead
reset for exactly that subscription+seq, and `poll`/`lag` include
it even though the cursor already passed it — the original
event_id/topic/payload are preserved, it may dead-letter again,
and acking a dead letter directly dismisses it. Requeue is **not
exactly-once**: earlier attempts may already have caused external
side effects and redelivery may repeat them; handlers must dedupe
on `event_id` or the operator accepts the duplicate. Concurrent
requeues serialize: exactly one wins.

`Outbox.prune(dry_run=False, limit=1000)` is conservative retention:
an event is deleted only if at least one subscription exists
(no subscriptions → nothing deleted), every subscription cursor
has passed it, and no unacked delivery remains — so a retained
dead letter or requeued-pending event blocks pruning until
resolved (a from-now subscription that skipped it does not block).
`dry_run` returns the eligible count and deletes nothing. Pruned
ids leave tombstones (`outbox_tombstones`): re-appending the same
id with the same topic/payload is `event_retired`, with a
different one `event_id_conflict` — a pruned event is never
resurrected under a new seq (that would redeliver acked work); a
genuinely new event needs a fresh id. Cursor advance now jumps
pruned seq gaps (AUTOINCREMENT gaps never refill), so a
from-beginning subscription created after pruning still acks
contiguously over what remains — but it will never see pruned
events, so only prune when that history is truly disposable.
Subscribe/prune races serialize on the transaction; whichever
commits first defines the history the new subscription gets.

CLI `dead [--subscription S] [--limit N]` joins the read-only set
(`mode=ro`, missing file creates nothing, no outbox tables lists
empty, unknown filter is `unknown_subscription`, `count`/
`truncated` as in 11.10, payloads omitted); `status` gains
`dead_letters` and `lag` counts requeued-pending events.
`requeue --subscription S --seq N` and `prune [--limit N]` are
explicit writes refusing a missing DB; `prune --dry-run` is
read-only (`mode=ro`, eligibility mirrored in SQL, creates no
tables). Limit validation precedes the missing-file check.

Tests: `tests/test_phase11_outbox_admin.py` (listing order/filter/
read-only, requeue past cursor + dead-again + refusals + concurrent
single winner + consumer redelivery + ack-elsewhere regression,
prune no-subscription/cursor/dead-block/limit/tombstone/gap-crossing,
legacy schema migration, CLI roundtrip and missing-DB hygiene).

## 11.12 Consistent backup / restore (`backup`/`restore`)

`backup_coordination(source, destination)` takes a consistent
snapshot with the SQLite online backup API — never a file copy of a
live WAL database, so it is safe while writers are active. The
source is validated first (missing source is
`coordination_db_missing` and creates nothing; `integrity_check`
must return `ok`; the schema must be a compatible coordination
schema, below). The destination must not exist and is never
overwritten (`backup_destination_exists`): the snapshot is written
to a same-directory temporary file (mode 0600), switched to DELETE
journal mode so the backup is one self-contained file with no
sidecars, re-validated (integrity + schema, table list matching the
source), fsynced, and published with `os.link`, so a racing creator
wins instead of being clobbered; the directory is then fsynced. Any
failure removes the temporary and leaves no destination. A
destination naming the source or one of its `-wal`/`-shm`/`-journal`
sidecars is `invalid_destination`, and orphan sidecars beside a
fresh destination are `destination_sidecars_present` (they would
pair with the new file on open).

Schema compatibility is structural and fail-closed: the table set
must be a union of store groups (`leases`; `outbox` +
`subscriptions` + `deliveries` with `outbox_tombstones` optional for
pre-11.11 databases; `tool_ledger` with
`tool_ledger_tombstones` optional for pre-11.4 ones, legacy
`deliveries.requeued` and ledger window columns likewise optional),
with exact column names/types/primary keys/NOT NULL/defaults, only
the expected indexes, no views/triggers/foreign keys, and
`outbox.seq` AUTOINCREMENT. Extra tables/columns/indexes — e.g. a
newer schema or a different application's database — are
`incompatible_schema`, not guessed at; an empty file is likewise
refused, a non-database or corrupt file is
`integrity_check_failed`. Validation also checks the data
invariants the stores maintain (fencing tokens ≥ 1, ledger states
in the lifecycle set, blob payloads, 64-char digests, 0/1 delivery
flags, non-negative cursors/costs): a structurally plausible file
violating them is `integrity_check_failed`, not a state restore may
resurrect. A source with a hot rollback journal or uncheckpointed
WAL backs up its logical (rolled-back / WAL-inclusive) state via
the read-only connection, without modifying the source.

`restore_coordination(source, destination, confirm=..., quiesced=...,
pre_restore_backup=...)` is disaster recovery, **not time travel**:
it rolls coordination state back to the backup while the external
world keeps its effects. Events acked after the backup redeliver,
dead letters and pruned tombstones regress, idempotency keys
recorded after the backup are forgotten (a replay can execute
again), settled quota is refunded, and lease fencing tokens go
backwards — a token a downstream already saw can be reissued to a
different owner, defeating downstream fencing records that key on
the token alone. Restore therefore fails closed:

- `confirm` and `quiesced` must both be exactly `True`
  (`restore_not_confirmed` / `restore_not_quiesced`, checked before
  any file is touched). Quiesced attests every coordinator,
  consumer and tool executor is stopped, nothing holds the
  destination open, and no pre-restore owner, token or connection
  will ever resume; rotate owner ids after a restore and reopen
  every store. An idle open connection holds no lock and cannot be
  detected portably — `os.replace` would leave it writing to the
  unlinked old inode — so the attestation, not the lock probe
  below, is the real guard.
- The source backup is integrity/schema validated before anything
  is touched; a missing source creates nothing.
- Overwriting an existing destination additionally requires
  `pre_restore_backup` (a new file, never overwritten): the current
  destination is online-backed-up there first, and any failure —
  including the destination not itself being a valid coordination
  DB, which the operator must move aside manually — aborts with the
  destination untouched. Supplying a pre-restore backup for a fresh
  destination is `pre_restore_backup_not_applicable`. A symlink or
  non-file destination, and source/destination/pre-backup
  collisions (including sidecar names), are `invalid_destination`;
  orphan sidecars beside a fresh destination are refused.
- A momentary exclusive-lock probe refuses an actively-writing
  destination (`destination_in_use`) before the pre-restore backup
  and again before publishing.
- The restored copy is prepared and validated in a same-directory
  temporary file; restored leases are invalidated (owner cleared,
  expiry zeroed, token kept as a floor, count reported as
  `leases_invalidated`) so a restored holder can never guard-pass —
  restore is therefore deliberately not byte-exact for leases, and
  the token-reuse risk above remains. Stale destination sidecars
  are removed before publishing (their contents are captured in
  the pre-restore backup; an old WAL left beside the new file would
  corrupt it), publishing is an atomic `os.replace` plus directory
  fsync, and the result is re-validated. Failures before the
  replace clean the temporary and leave the destination untouched
  (the pre-restore backup remains as evidence); a failure after it
  reports `restore_failed` with the pre-restore backup left in
  place for manual recovery. Crash windows: the prepared copy is
  fsynced before publishing, so a crash after `os.replace` leaves
  the complete restored file; a crash between sidecar removal and
  the replace leaves the old main file missing any WAL-only
  commits — recover by restoring the pre-restore backup, which
  captured them. There is no window where the new file sits beside
  the old WAL, unless a writer violates the quiesce attestation and
  recreates sidecars mid-restore.

Outbox cursors, dead letters, tombstones and ledger rows restore
exactly as of the backup: expect redelivery, forgotten keys and
refunded quota relative to the external world, and reconcile
manually (handlers stay idempotent on `event_id`, `unknown` rows
still need explicit reconcile). Neither operation encrypts or
signs anything: a backup contains payloads, so store it like the
database itself.

CLI: `backup --to PATH` (source is `--db`) and `restore --from PATH
--confirm --quiesced [--pre-restore-backup PATH]` (target is
`--db`), with the usual hygiene — missing files create nothing,
errors are fixed codes on stderr with exit 2, payloads never
echoed; success output lists the tables, size, and (restore)
`leases_invalidated`.

Tests: `tests/test_phase11_backup_restore.py` (snapshot contents/
live-WAL/subset/legacy schemas, existing/colliding/sidecar
destinations, missing/empty/text/other-app/corrupt sources creating
nothing, incompatible-schema variants, publish-failure cleanup,
concurrent same-destination single winner, restore flag refusal,
lease invalidation + token floor, pre-restore backup required/
used/misused, stale-sidecar removal, symlink and in-use refusal,
replace-failure cleanup, fencing-token-regression characterization,
CLI roundtrip and missing-file/flag hygiene).
