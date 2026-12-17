# ForgeMind roadmap

The table describes the working tree for [0.2.0](releases/v0.2.0.md).
See the [changelog](../CHANGELOG.md) for compatibility notes.

## Implemented scope and remaining work

| Phase | Available now | Still open |
| --- | --- | --- |
| 1 · [Reviewed tasks](architecture.md) | Muse coordinates a worker, reviewer and summary. The CLI and Python API use mock or HTTP model gateways. SQLite retains snapshots and history. | Standalone tasks past creation have no resume API. Model and expert profiles are mutable. |
| 2 · [Scheduling](phase2-plan.md) | A fixed DAG runs in bounded parallel waves. A failed or cancelled parent blocks its descendants. Graph checkpoints retain deadlines and delayed retries. EventBus delivers local notifications after commit. | One coordinator per graph. Cross-process leases, shared token reservations, durable subscriptions and automatic parent context are absent. |
| 3 · [Memory](memory.md) | Working proposals require independent verification for promotion to episodic, semantic or procedural memory. Hosts can search active entries by keyword. | Hosts supply trustworthy identities and evidence. Expiry leaves data on disk. Retention and deletion need a separate design. |
| 4 · [Tools](policy-tools.md) | The host registers operations and checks permissions, approval, rate and cost before dispatch. | Quotas and audit history live in the gateway instance. Durable accounting and cross-process enforcement remain open. |
| [Sandbox extension](sandbox.md) | The Python router reserves seconds per dispatch. E2B has an HTTPS adapter with mocked transport tests. Local Linux execution is opt-in for trusted code. | Daytona is unavailable. Live provider behavior, cost reconciliation and deployment require separate validation. |
| 5 · [Evaluation](evaluation.md) | Six scripted cases check exact outputs and verdicts. Baseline comparison flags regressions per case. | Live model quality, improvement proposals and adoption decisions are outside the harness. |

## Phase 6 · Operator reads and plugins

The [install guide](install.md) covers pip, pipx, Docker and offline checks.
CI tests the installed CLI before tagged builds publish to GitHub Releases.

Start with a single operator inspecting a known task or graph in a local
console. Use the same versioned data contract for the console and Python SDK.
Host-selected observers receive the same redacted event fields.

1. The read model provides redacted snapshots and ordered history.
2. The local service exposes read-only JSON. Verify console refresh after a missed event.
3. The [Python SDK](sdk.md) reads tasks, graphs and paginated events. Tests compare decoded service responses with repository snapshots.
4. [Trusted observers](plugins.md) use bounded queues and explicit host factories. The offline example counts terminal transitions. Tool registration and approval remain separate.
5. Consider write operations separately after testing admission, ownership and duplicate requests.

The [implementation plan](research/next-steps.md) proposes interfaces, tests
and rollback steps. Automatic discovery and durable delivery remain out of scope.
The [lessons](research/lessons.md) explain the failure cases
behind this sequence. See [contributing](../CONTRIBUTING.md) for local checks.

## Phase 9–10 · Local plugin/sandbox increments (unreleased)

The working tree also carries local, offline increments toward the
[Phase 9–10 design](phase9-10-design.md): Phase 9 A–D local pieces
(manifest/resolver contract, local catalog, subprocess runner,
offline conformance suite and the migrated terminal-counter example)
and Phase 10 increments through 10.11 (sandbox policy/ledger,
egress and file-broker policy validation, the bubblewrap L2
runner, the fifteen-case combined conformance suite including
PLG-02's plugin ro-bind/socketpair-fd evidence, the conformance
gate, gated container plugin execution, a per-call gate
revalidation cache that never extends evidence, and container
support in the shipped example plugin). microVM isolation,
cgroup accounting, signatures, TUF, and a plugin registry are
not implemented, a passing conformance report is not a security
certification, and third-party plugins must not be auto-enabled
on this basis. See the increment notes
[9.1](phase9-increment-9.1.md)–[9.4](phase9-increment-9.4.md) and
[10.1](phase10-increment-10.1.md)–[10.11](phase10-increment-10.11.md).

## Phase 11 · Durable coordination (unreleased)

[Phase 11 design](phase11-design.md): cross-process leases with
fencing tokens, a durable at-least-once event outbox with contiguous
ack cursors and dead-lettering, and durable tool quota accounting
where uncertain outcomes are not silently refunded. Opt-in building
blocks, now wired: quota time windows (11.4), ToolGateway durable
ledger/outbox (11.5), Scheduler per-graph lease (11.6), outbox
consumer (11.7), bootstrap bundle (11.8), coordination CLI (11.9),
unknown-ledger listing + explicit reconcile admin (11.10),
dead-letter listing/requeue + tombstoned retention prune (11.11),
consistent online backup + fail-closed quiesced restore with
pre-restore backup and lease invalidation (11.12) —
all default-off, prior behaviour unchanged without them.

## Phase 12 · Coordination operator admin (unreleased)

[Phase 12 design](phase12-design.md): lease listing incl. inactive
fencing floors + expected-token force-expire that bumps the token
(12.1), read-only health snapshot with 0/1/2 exit codes (12.2),
bounded/dry-run ledger prune CLI with retained tombstone counts
(12.3) — all opt-in, prior behaviour unchanged without them.
Force-expire fences the next guarded write; it does not stop a
running holder.

## Phase 13 · Coordination operator reports (unreleased)

[Phase 13 design](phase13-design.md): redacted snapshot manifest
(per-table counts + digests, no ids/payloads/keys; digests prove
equality, not anonymization), per-topic outbox aggregates, and
ledger usage by tool/state/window — all read-only in one snapshot
transaction, bounded with explicit truncation and full totals.

## Phase 14 · Comparison, lag breakdown, alerts (unreleased)

[Phase 14 design](phase14-design.md): table-level manifest diff
between two DBs (no row-level detail, pair not atomic),
per-subscription lag breakdown separating legacy `lag`,
stricter `unacked`, and sequence-space `behind`, and threshold
alerts over health metrics (strictly-greater semantics) — all
read-only, exit codes 0/1/2.

## Phase 15 · Schema, retention dry-run, coverage (unreleased)

[Phase 15 design](phase15-design.md): schema compatibility vs
the structural contract (compatible/incompatible/unknown,
legacy columns tolerated), retention prune dry-run candidate
counts with exact prune predicates (ledger only with an
explicit cutoff), and subscription coverage / orphan-delivery
diagnostics — all read-only, exit codes 0/1/2.

## Phase 16 · Capacity, sizes, attempts (unreleased)

[Phase 16 design](phase16-design.md): page/freelist/per-table
allocated capacity (dbstat when available, explicit
free-ratio threshold only), retained payload-size
distribution with fixed buckets, and retained delivery
attempt distribution — all read-only, exit codes 0/1/2.

## Phase 17 · Lease expiry, ledger windows, sequence span (unreleased)

[Phase 17 design](phase17-design.md): lease expiry distribution
with explicit category precedence and no owner names, ledger
window-age buckets separating lifetime/windowed/invalid rows,
and outbox sequence span/density where missing-in-span is
pruning-aware and never proof of loss — all read-only, findings
exit 0, unable exits 2.

## Phase 18 · Delivery states, tombstones, ledger audit (unreleased)

[Phase 18 design](phase18-design.md): delivery flag-state
matrix with explicit precedence (invalid / acked-and-dead /
dead / acked / pending, requeued split, legacy tolerated),
tombstone/live reconciliation across outbox, subscription and
ledger tombstones with metadata-mismatch counts, and ledger
row-validity audit (states, costs, digests, windows) — all
read-only, counts only, findings exit 0, unable exits 2.

## Phase 19 · Subscription, outbox, lease audits (unreleased)

[Phase 19 design](phase19-design.md): subscription cursor
validity with shared-cursor groups, outbox event validity
including payload JSON and sha256 digest-mismatch counts,
and lease identity/token validity with shared-token groups
and owned-without-expiry — all read-only, counts only,
findings exit 0, unable exits 2.

## Phase 20 · Cursor consistency, delivery/tombstone audits (unreleased)

[Phase 20 design](phase20-design.md): cursor/delivery
consistency separating stale acked/pending rows at or below
the cursor from normal requeued/dead/non-contiguous acks,
delivery identity audit with duplicate-pair counts, and
tombstone identity audit across the three tombstone tables
— all read-only, counts only, findings exit 0, unable
exits 2.

## Phase 21 · Event/delivery, topic, lease/ledger consistency (unreleased)

[Phase 21 design](phase21-design.md): delivery/event
consistency classifying missing events by state (verified
against prune semantics: never normal residue, pending and
requeued most urgent), topic coverage as global-cursor
position against per-topic max seq (subscriptions have no
topic column), and lease/ledger exact-name namespace
overlap with state splits, explicitly non-causal — all
read-only, counts only, findings exit 0, unable exits 2.

## Phase 22 · Attempts/state, ledger window/state, digest groups (unreleased)

[Phase 22 design](phase22-design.md): delivery attempts
crossed with flag state (positive attempts normal everywhere;
dead-with-zero-attempts is the one writer-invariant
violation, requeued an overlapping subset), ledger lifetime
vs windowed rows crossed with writer state (no cell is an
anomaly; non-joining rows count once by precedence), and
outbox stored-digest duplication groups split single- vs
multi-topic (identical payloads are legitimate, digests
never emitted) — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 23 · Ledger cost/state, subscription breadth, lease state/token (unreleased)

[Phase 23 design](phase23-design.md): ledger zero vs positive
cost crossed with writer state (zero cost is legitimate
call-count metering, no cell is an anomaly; non-joining rows
count once by precedence), count-only subscription delivery
breadth beside the named lag report (overlapping `with_*`
counts, requeued a subset), and lease state crossed with
token validity (an invalid token on a released fencing floor
still matters) — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 24 · Tool/seq/owner breadth (unreleased)

[Phase 24 design](phase24-design.md): count-only concentration
views beside the named reports — ledger rows grouped by tool
(overlapping per-state tool counts), joined deliveries grouped
by global seq across subscriptions (mirror of 23.2, same
joining/precedence/legacy rules), and leases grouped by owner
(released floors and invalid owners cannot join a group) — all
read-only, counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 25 · Topic/cursor/tombstone breadth (unreleased)

[Phase 25 design](phase25-design.md): count-only concentration
views beside the named/audit reports — outbox events grouped
by valid topic (payload never read, other row validity
overlaps 19.2), valid subscriptions grouped by cursor value
with no value emitted (invalid name, then invalid cursor,
then duplicate precedence; zero-cursor an overlapping
subset), and tombstone identities grouped across the three
tables by exact string (non-causal namespace overlap,
metadata never read, duplicate-in-table rows add no
membership) — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 26 · Attempts/cost/token breadth (unreleased)

[Phase 26 design](phase26-design.md): count-only concentration
views grouping joined rows by exact value without emitting
any value — deliveries by attempts value (22.1 well-typed
join, zero-attempt an overlapping subset, legacy requeued),
ledger rows by cost value (invalid tool, then unknown
state, then invalid cost precedence; zero-cost an
overlapping subset), and leases by token value (valid token
joins whatever owner/expiry, sharing across resources is
normal, owner-class counts overlap) — all read-only, counts
reconcile to rows examined, findings exit 0, unable exits 2.

## Phase 27 · Flag/window/payload breadth (unreleased)

[Phase 27 design](phase27-design.md): count-only concentration
views grouping joined rows by exact combination/duration/length
without emitting any of them — deliveries by (dead, acked,
requeued) flag combination (classes partition combinations and
joined rows, legacy requeued), ledger rows by window duration
(numeric equality, lifetime a disjoint class, invalid tool then
unknown state then invalid window precedence, legacy all
lifetime), and outbox events by payload byte length (blob-only
join, zero-length an overlapping subset, topic classes overlap)
— all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.

## Phase 28 · Expiry/window-start/topic-length breadth (unreleased)

[Phase 28 design](phase28-design.md): count-only concentration
views grouping joined rows by exact instant/length without
emitting any of them — leases by expiry instant (numeric
equality, finite numeric only, owner classes overlap),
ledger rows by window-start instant (numeric equality,
lifetime a disjoint class, invalid tool then unknown state
then invalid window precedence, legacy all lifetime), and
outbox events by topic character length (valid-topic join,
payload storage classes overlap, content never read)
— all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.

## Phase 29 · Resource/key/name-length breadth (unreleased)

[Phase 29 design](phase29-design.md): count-only concentration
views grouping joined rows by exact identifier length without
emitting any identifier or length — leases by resource length
(owner classes overlap), ledger rows by key length (invalid key
precedence, writer `unknown` distinct from `unknown_state`), and
subscriptions by name length (cursor classes overlap) — all
read-only, counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 30 · Owner/tool/sub-length breadth (unreleased)

[Phase 30 design](phase30-design.md): count-only concentration
views grouping joined rows by exact identifier length without
emitting any identifier or length — leases by owner length
(NULL released floor and invalid owner non-join, resource
classes overlap), ledger rows by tool length (invalid tool
precedence, writer `unknown` distinct from `unknown_state`),
and deliveries by sub length (invalid sub precedence, attempts
classes overlap) — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 31 · Event-id/digest/tombstone-name length breadth (unreleased)

[Phase 31 design](phase31-design.md): count-only concentration
views grouping joined rows by exact identifier/digest length
without emitting any value or length — outbox events by
event-id length (invalid id precedence, topic classes
overlap), ledger rows by digest length (shape report: all
text digests join including empty, non-text non-join, writer
`unknown` distinct from `unknown_state`), and subscription
tombstones by name length (invalid name precedence, cursor
classes overlap) — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 32 · Tombstone-length / seq-digit-length breadth (unreleased)

[Phase 32 design](phase32-design.md): count-only concentration
views grouping joined rows by exact identifier length or seq
digit length without emitting any value or length — outbox
tombstones by event-id length (invalid id precedence, topic
classes overlap), ledger tombstones by key length (invalid
key precedence, digest classes valid/other-text/non-text
overlap), and deliveries by seq digit length (invalid seq
precedence, attempts classes overlap) — all read-only,
counts reconcile to rows examined, findings exit 0, unable
exits 2.

## Phase 33 · Tombstone secondary-length / token-digit-length breadth (unreleased)

[Phase 33 design](phase33-design.md): count-only concentration
views grouping joined rows by exact secondary length or token
digit length without emitting any value or length — outbox
tombstones by topic length (invalid topic precedence,
event-id classes overlap), ledger tombstones by digest
length (shape report: all text digests join including empty,
non-text non-join, key classes overlap), and leases by token
digit length (integer token ≥ 1 join, owner
owned/released/invalid classes overlap) — all read-only,
counts reconcile to rows examined, findings exit 0, unable
exits 2.

## Phase 34–40 · Tombstone/cursor/seq/cost/attempts/digest/state/expiry/window/payload digit- and length-breadth (unreleased)

[Phase 34 design](phase34-design.md),
[Phase 35 design](phase35-design.md),
[Phase 36 design](phase36-design.md),
[Phase 37 design](phase37-design.md),
[Phase 38 design](phase38-design.md),
[Phase 39 design](phase39-design.md),
[Phase 40 design](phase40-design.md): count-only
concentration views grouping joined rows by identifier,
digest, or state character length, or by decimal digit
length of seq/cursor/token/cost/attempts/expiry/
window-seconds/payload byte length, window-start digit
length, or combined id+topic / key+tool /
tombstone id+topic / resource+owner / sub+seq-digit /
resource+token-digit / key+cost-digit /
tombstone topic+seq-digit
character length, without emitting any value or length — strict storage types, invalid rows in
explicit non-joining buckets (secondary column never
classified), secondary classes overlap, lifetime ledger
rows disjoint — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 41–47 · Owner/token/tool/cost/topic/seq/name/cursor/sub/attempts/id/expiry/state/resource/key combined-length breadth (unreleased)

[Phase 41 design](phase41-design.md),
[Phase 42 design](phase42-design.md),
[Phase 43 design](phase43-design.md),
[Phase 44 design](phase44-design.md),
[Phase 45 design](phase45-design.md),
[Phase 46 design](phase46-design.md),
[Phase 47 design](phase47-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of owner+token, tool+cost, topic+seq,
name+cursor, sub+attempts, id+seq, owner+expiry, state+cost,
tombstone id+seq, resource+expiry, key+state, and tombstone
name+cursor, token+expiry, tool+state, seq+attempts, key+digest,
topic+payload-length-digit, tombstone topic+digest, tool+digest,
event-id+digest, and ledger-tombstone key+digest, without emitting any value or length — strict
storage types, invalid rows in explicit non-joining buckets
(secondary column never classified), secondary classes
overlap — all read-only, counts reconcile to rows examined,
findings exit 0, unable exits 2.

## Phase 48–50 · State/topic/id/cost/seq+digest, cost+window, seq/id+payload-digit combined-length breadth (unreleased)

[Phase 48 design](phase48-design.md),
[Phase 49 design](phase49-design.md),
[Phase 50 design](phase50-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of state+digest, topic+digest,
tombstone event-id+digest, ledger cost+digest, outbox
seq+digest, tombstone seq+digest, ledger
cost+window-seconds, outbox seq+payload-length-digit, and
outbox event-id+payload-length-digit, without emitting any
value or length — strict storage types, invalid rows in
explicit non-joining buckets (secondary column never
classified), secondary classes overlap, lifetime ledger
rows disjoint, zero-length payload an overlapping subset
— all read-only, counts reconcile to rows examined,
findings exit 0, unable exits 2.

## Phase 51–53 · Window-pair/digest+payload-digit, tool/key/state/digest+window combined-length breadth (unreleased)

[Phase 51 design](phase51-design.md),
[Phase 52 design](phase52-design.md),
[Phase 53 design](phase53-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of window-start+window-seconds,
outbox digest+payload-length-digit, ledger
tool/key/state/digest+window-seconds, and ledger
key/tool/digest+window-start, without emitting any
value or length — strict storage types, invalid rows in
explicit non-joining buckets (secondary column never
classified), secondary classes overlap, lifetime ledger
rows disjoint, zero-length payload an overlapping subset
— all read-only, counts reconcile to rows examined,
findings exit 0, unable exits 2.

## Phase 54 · State/cost+window-start, key+tool+window-start combined-length breadth (unreleased)

[Phase 54 design](phase54-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of state+window-start,
cost+window-start, and key+tool+window-start, without
emitting any value or length — strict storage types,
invalid rows in explicit non-joining buckets (secondary
column never classified), secondary classes overlap,
lifetime ledger rows disjoint — all read-only, counts
reconcile to rows examined, findings exit 0, unable
exits 2.

## Phase 55 · Key/tool+state+window-start, key+cost+window-start combined-length breadth (unreleased)

[Phase 55 design](phase55-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+state+window-start,
tool+state+window-start, and key+cost+window-start,
without emitting any value or length — strict storage
types, invalid rows in explicit non-joining buckets
(secondary column never classified), secondary classes
overlap, lifetime ledger rows disjoint — all read-only,
counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 56 · Tool/state+cost, key+digest + window-start combined-length breadth (unreleased)

[Phase 56 design](phase56-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of tool+cost+window-start,
state+cost+window-start, and key+digest+window-start,
without emitting any value or length — strict storage
types, invalid rows in explicit non-joining buckets
(secondary column never classified), secondary classes
overlap, lifetime ledger rows disjoint — all read-only,
counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 57 · Tool/state/cost+digest + window-start combined-length breadth (unreleased)

[Phase 57 design](phase57-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of tool+digest+window-start,
state+digest+window-start, and cost+digest+window-start,
without emitting any value or length — strict storage
types, invalid rows in explicit non-joining buckets
(secondary column never classified), secondary classes
overlap, lifetime ledger rows disjoint — all read-only,
counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 58 · Key/tool/state pairs + window-seconds combined-length breadth (unreleased)

[Phase 58 design](phase58-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+tool+window-seconds,
key+state+window-seconds, and tool+state+window-seconds,
without emitting any value or length — strict storage
types, invalid rows in explicit non-joining buckets
(secondary column never classified), secondary classes
overlap, lifetime ledger rows disjoint — all read-only,
counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 59 · Key/tool/state+cost + window-seconds combined-length breadth (unreleased)

[Phase 59 design](phase59-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+cost+window-seconds,
tool+cost+window-seconds, and state+cost+window-seconds,
without emitting any value or length — strict storage
types, invalid rows in explicit non-joining buckets
(secondary column never classified), secondary classes
overlap, lifetime ledger rows disjoint — all read-only,
counts reconcile to rows examined, findings exit 0,
unable exits 2.

## Phase 60 · Key/tool/state+digest + window-seconds combined-length breadth (unreleased)

[Phase 60 design](phase60-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+digest+window-seconds,
tool+digest+window-seconds, and
state+digest+window-seconds, without emitting any value or
length — strict storage types, invalid rows in explicit
non-joining buckets (secondary column never classified),
secondary classes overlap, lifetime ledger rows disjoint —
all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.

## Phase 61 · Ledger cost+digest+window-seconds, key/tool + window-start + window-seconds combined-length breadth (unreleased)

[Phase 61 design](phase61-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of cost+digest+window-seconds,
key+window-start+window-seconds, and
tool+window-start+window-seconds, without emitting any
value or length — strict storage types, invalid rows in
explicit non-joining buckets (secondary column never
classified), secondary classes overlap, lifetime ledger
rows disjoint — all read-only, counts reconcile to rows
examined, findings exit 0, unable exits 2.

## Phase 62 · State/cost/digest + window-start + window-seconds combined-length breadth (unreleased)

[Phase 62 design](phase62-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of state+window-start+window-seconds,
cost+window-start+window-seconds, and
digest+window-start+window-seconds, completing the
both-window triple family, without emitting any value or
length — strict storage types, invalid rows in explicit
non-joining buckets (secondary column never classified),
secondary classes overlap, lifetime ledger rows disjoint —
all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.

## Phase 63 · Key/tool/state pairs + window-start + window-seconds combined-length breadth (unreleased)

[Phase 63 design](phase63-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+tool+window-start+
window-seconds, key+state+window-start+window-seconds, and
tool+state+window-start+window-seconds, starting the
both-window quadruple family, without emitting any value or
length — strict storage types, invalid rows in explicit
non-joining buckets (secondary column never classified),
secondary classes overlap, lifetime ledger rows disjoint —
all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.

## Phase 64 · Key/tool/state+cost + window-start + window-seconds combined-length breadth (unreleased)

[Phase 64 design](phase64-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+cost+window-start+
window-seconds, tool+cost+window-start+window-seconds, and
state+cost+window-start+window-seconds, continuing the
both-window quadruple family, without emitting any value or
length — strict storage types, invalid rows in explicit
non-joining buckets (secondary column never classified),
secondary classes overlap, lifetime ledger rows disjoint —
all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.

## Phase 65 · Key/tool/state+digest + window-start + window-seconds combined-length breadth (unreleased)

[Phase 65 design](phase65-design.md): count-only
concentration views grouping joined rows by combined
character/digit length of key+digest+window-start+
window-seconds, tool+digest+window-start+window-seconds, and
state+digest+window-start+window-seconds, continuing the
both-window quadruple family, without emitting any value or
length — strict storage types, invalid rows in explicit
non-joining buckets (secondary column never classified),
secondary classes overlap, lifetime ledger rows disjoint —
all read-only, counts reconcile to rows examined, findings
exit 0, unable exits 2.
