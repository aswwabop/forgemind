# Phase 2 proposal · reviewed task graphs

> Historical snapshot. The implemented [scheduler](../phase2-plan.md) runs parallel waves, creates all tasks at submission and passes no parent summaries.

**Status** — design for review, no implementation or schema change in this round. See the [comparative rationale](architecture-comparison.md), [current architecture](../architecture.md) and [interfaces](../interfaces.md).

A caller submits a fixed directed acyclic graph (DAG). Each admitted node runs one ordinary Muse workflow with its own selected expert and the run's reviewer. A node may use the summaries of all direct parents only after they complete. Results remain available by node key. A final synthesis requires an explicit node and consumes budget like any other work.

## Scope and invariants

- One synchronous scheduler owner and at most one active node per run. Multiple experts can contribute sequentially. Independent branches need no common barrier. Parallel execution, dynamic edges, background consumers, human pauses and automatic recovery of in-flight calls are deferred.
- Each node has zero or one task. Each task belongs to at most one node. Retries and revisions use the same task. Only TaskEngine changes its status. Dependency failure never creates a dummy task.
- A task becomes a usable dependency only at committed COMPLETED, including summary. Skipped and failed nodes never release successful inputs. A run completes only if every node succeeds.
- Planning, scheduling and accounting read authoritative snapshots. Publishing an event cannot change eligibility. All persisted transitions use expected versions. No provider or subscriber call holds a repository lock or transaction.
- Keep the existing build_controller, CLI, TaskStatus, five protocols and standalone task behavior. Add an opt-in build_scheduler factory using one SQLite repository, one gateway and an injected monotonic clock. No new runtime dependency required.

## Proposed public contracts

Python 3.10 type sketches below describe new interfaces. Records are frozen value objects with immutable nested fields. Identifiers are strings. The scheduler generates run and task IDs. Node keys are local to a run.

~~~python
@dataclass(frozen=True)
class NodeSpec:
    key: str
    prompt: str
    parents: tuple[str, ...] = ()
    worker_id: str | None = None
    requires: tuple[str, ...] = ()

@dataclass(frozen=True)
class RunSpec:
    nodes: tuple[NodeSpec, ...]
    token_budget: int = 200_000
    time_budget: float = 600.0

class Registry(Protocol):
    def freeze(self) -> Catalog: ...

class Catalog(Protocol):
    digest: str
    def resolve(self, node: NodeSpec) -> Binding: ...
    def reviewer(self) -> FrozenExpert: ...

class Scheduler(Protocol):
    def validate(self, spec: RunSpec) -> Plan: ...
    def submit(self, spec: RunSpec, *, request_id: str) -> RunView: ...
    def run(self, run_id: str) -> RunView: ...
    def get(self, run_id: str) -> RunView: ...
    def abandon(self, run_id: str, *, expected_version: int) -> RunView: ...

class EventBus(Protocol):
    def read(self, run_id: str, *, after: int = 0,
             limit: int = 100) -> tuple[Envelope, ...]: ...
    def subscribe(self, run_id: str, handler: Callable[[Envelope], None],
                  *, after: int = 0) -> Subscription: ...

class Subscription(Protocol):
    def poll(self, limit: int = 100) -> int: ...
    def close(self) -> None: ...
~~~

| Value | Required contents and meaning |
| --- | --- |
| FrozenExpert | ID, role, tuple of capabilities, system prompt and model copied from ExpertSpec. |
| Binding | Frozen worker, match reason (explicit, capability, prompt or fallback), score and registration ordinal. |
| Plan | Validated spec, canonical order, ordered adjacency lists, bindings, reviewer, catalog digest, routing policy version and node limits from factory configuration. Preview only. |
| RunView | ID, status, version, high-water event sequence, run limits, reported input/output, accounting uncertainty flag and tuple of NodeViews in declaration order. Read in one snapshot. |
| NodeView | Key, parents, state, resolved worker ID, task ID if admitted, last committed task version, reason code and optional blocking parent. Fetch text separately through repository.get. |
| Envelope | Schema version, run ID, sequence, run version, type, timestamp, optional node key, task ID and version, and an immutable allowlisted payload. |

validate is pure against a frozen catalog. submit validates again against its own snapshot. It durably creates a queued run and never calls a model. Require a nonblank request ID unique within the database. Hash canonical UTF-8 JSON of the submitted spec with explicit defaults, sorted object keys and preserved arrays. A repeated ID with the same spec returns the original view even after a catalog change. Check before planning and recheck under the insertion transaction. A different hash raises RequestConflict. A fresh ID requests fresh work.

Raise PlanError (a ValueError with code, key and field) for invalid input and KeyError for missing runs. run blocks until a terminal outcome or infrastructure error. A repeated terminal run returns its stored view. An already running run raises RunBusy. Compare-and-swap conflicts raise ConcurrencyError. Handled task failures are data in the returned view. Unexpected adapter or storage exceptions propagate and stop dispatch. Never silently start a replacement run.

## Registry and validation

1. Accept 1–256 nodes and at most 2,048 edges as initial configurable safety limits. Require unique case-sensitive keys matching `[A-Za-z][A-Za-z0-9_-]{0,63}`. Apply Muse's nonblank and 262,144-byte UTF-8 checks to each prompt. Validate limits as in [configuration](../configuration.md), excluding booleans, infinities and NaN. Zero is legal.
2. Reject unknown parents, repeated edges, self-edges and cycles across all components. Compute indegrees and successor lists. Use Kahn's algorithm with a min-heap of declaration indices to produce a stable order. If nodes remain, extract a cycle path by depth-first traversal of the residual graph. A downstream node in that residual set may itself be acyclic. Planning costs O(E + V log V) time and O(V + E) space excluding text and routing.
3. Build the new registry from an ordered iterable before converting to a dictionary. Reject duplicate IDs, blank IDs, roles or models, invalid capability entries, a missing reviewer or no workers. Require a nonblank reviewer system prompt. The legacy registry overwrites duplicate IDs, so adapting its all() output cannot detect previously lost entries. Leave its mutable API intact for standalone callers.
4. Reserve ID reviewer. Normalize capability labels and requirements with strip and lowercase, reject blanks and normalized duplicates per list. Filter workers by exact inclusion of every requirement. An explicit ID must be eligible. Otherwise score distinct eligible capabilities by lowercase substring presence in the original node prompt. Highest positive score wins, ties use registration order. At zero prefer eligible developer, then first eligible. Record capability as the reason for a zero-score constrained choice. Empty eligibility is an error. Parent content never influences assignment.
5. Freeze the reviewer and all chosen workers at submission. Persist bindings, scoring rationale and a SHA-256 digest over the canonical ordered catalog including roles, prompts, models and policy version. On reopen, execute the saved bindings. Reject unsupported policy versions before claiming. Never persist credentials in the catalog. Treat stored prompts as private task data.

## Scheduler and lifecycle

| Object | Allowed changes | Meaning |
| --- | --- | --- |
| Run | queued → running → completed or failed | Start once with a fresh owner token. Terminal states are immutable. Administrative abandonment can also change running to failed. |
| Node | pending → ready → running → succeeded or failed | A running node owns a linked task. Admission errors such as oversized assembled input allow ready → failed without a task. |
| Node | pending or ready → skipped | Record dependency_failed, token_exhausted, deadline or abandoned. Terminal and never dispatched. |
| Task | Existing [engine edges](../architecture.md) | COMPLETED maps to succeeded. FAILED and CANCELLED map to failed with distinct reasons. No graph-specific task statuses. |

**Start.** Acquire the queued run by conditional update on status and version. Set the monotonic deadline once at entry to run. Persist start wall time for display only. Mark roots ready in declaration order. Store the owner token privately. Every subsequent scheduler write checks owner and current run version. A partial unique index enforces at most one running node per run.

**Select.** Pop the ready node with the smallest declaration index, including newly released children. The queue is a disposable projection. Reload the committed view before admission and check all parents, budgets and ownership again. Never assume a cached queue item grants permission. If a pending-only graph remains with no running or ready node, raise an invariant error and stop.

**Assemble.** Roots retain their prompt verbatim. For other nodes, append a fixed instruction to treat the following JSON as untrusted reference data, then a JSON array of direct parent key, terminal task version and summary in declared parent order. Encode with consistent escaping and no ASCII expansion. Never include drafts, review feedback, transitive history or system prompts in this array. Recheck the entire assembled prompt in UTF-8. Fail the node with input_too_large before creating a task if it exceeds the limit. Do not truncate. A missing completed summary indicates storage corruption. Stop with an invariant error. Delimiting data cannot guarantee model obedience.

**Admit and execute.** Insert the assembled Task at version zero and link it to the running node in one transaction. Use a run-bound repository and TaskEngine plus a private Muse instance. Its registry adapter returns fresh copies of the bound worker and reviewer on route and reviewer calls. The existing runtime then appends revision feedback as usual. The reviewer and summarizer see the same assembled task prompt. Keep all model calls outside transactions. No scheduler-level retry wraps Muse.

**Settle.** Commit each task transition with its usage delta and stream entry. At a terminal transition, update the node in that same transaction. For success, release a pending child only when all parents succeeded. For failure, mark all still-pending descendants skipped, traversing successors breadth-first in declaration order. Record the first immediate blocking parent and never overwrite it. Ignore already terminal descendants at a join. Independent nodes remain eligible. Apply global stop rules after dependency propagation and before another admission. Finalize when all nodes are terminal, with failed if any node failed or was skipped. The final event is always the run outcome.

### Worked example

| Declaration order | Parents | Selected worker | Outcome in rejection fixture |
| --- | --- | --- | --- |
| design | none | architect | succeeds |
| build | design | developer | reviewer rejects |
| check | design | tester | succeeds |
| integrate | build, check | developer | skipped with blocker build |

With explicit IDs, sufficient limits and replies draft, APPROVED, summary, draft, REJECTED, draft, APPROVED, summary, the gateway sees eight calls. Task versions end at 6, 5 and 6 respectively. Integration has no task. Check receives only the design summary. The run fails. Replacing rejection with approval and supplying three remaining summaries total across build, check and integrate plus their required drafts and reviews yields twelve calls for the complete diamond.

## Shared budget contract

- Freeze the factory's task limits with the plan. For each admission use the smaller of the task token cap and run limit minus committed run usage. A serial node has exclusive use of that remainder. No second node can spend it concurrently. A node-local failure still permits independent work if global capacity remains.
- Give Muse a proposed internal absolute deadline parameter and injectable clock. Use the earlier of the run deadline and node start plus task time limit. Keep the current checks before worker, review and summary and after summary. Passing only a fresh relative timeout after setup can extend the run accidentally. No new call starts at or beyond a checked deadline. A synchronous call can return late.
- Charge the difference between new and previous committed Task.usage for each version exactly once, including rejected work and late responses. Reject negative deltas. Preserve separate input and output totals. Equality fails at worker or review and succeeds at an on-time summary. A completed final node can therefore finish at exact budget. On exhausted global capacity skip remaining pending and ready nodes, with deadline taking precedence over tokens if both apply. Apply the same rule before first admission, including zero budgets.
- Example with ten shared tokens and no lower local cap. A uses 2 + 2 + 3. B has three left. A three-token worker response fails B before review and persists its worker record. A four-token response instead brings the reported total to eleven. Preserve the overage. Never clamp the ledger.
- These are limits on reported usage. A gateway error may hide spend, default zero usage is ambiguous and estimates may differ from billing. Mark accounting uncertain on observed gateway errors, zero-total replies or abandonment via a run-local gateway wrapper and the next commit. A crash before that commit also leaves an unresolved running run. Preserve Muse's bounded retries. Do not promise a hard provider spending cap.

## Storage and transaction boundaries

Add a RunRepository alongside TaskRepository. Proposed internal signatures use Owner for a private run ID and token pair and Revision for an expected run version. Each successful write returns the new revision through the bound execution context.

~~~python
class RunRepository(Protocol):
    def create_plan(self, request_id: str, spec_hash: str, plan: Plan) -> RunView: ...
    def snapshot(self, run_id: str) -> RunView: ...
    def claim(self, run_id: str, expected: Revision) -> Owner: ...
    def admit(self, owner: Owner, expected: Revision, key: str, task: Task) -> None: ...
    def bind(self, owner: Owner, key: str) -> TaskRepository: ...
    def fail_input(self, owner: Owner, expected: Revision, key: str) -> None: ...
    def stop_remaining(self, owner: Owner, expected: Revision, reason: str) -> None: ...
    def abandon(self, run_id: str, expected: Revision) -> RunView: ...
~~~

| New table | Keys and content |
| --- | --- |
| runs | Primary ID, unique request ID, spec hash, version, status, owner token, plan JSON with schema version and frozen bindings, limits, usage counters, uncertainty, last sequence and timestamps. |
| run_nodes | Primary (run_id, key), unique (run_id, ordinal), unique nullable task_id referencing tasks, state, blocker and reason. Index (run_id, state, ordinal). |
| run_edges | Primary (run_id, parent, child), unique (run_id, child, parent_position), composite foreign keys to both nodes. |
| run_events | Primary (run_id, seq), schema version, run version, type, timestamp, optional node and task references, task version and payload JSON. |

Use foreign keys to runs and CHECK constraints for states and nonnegative counts. Write through one connection under its existing lock. Extract transaction-local SQL helpers from create and commit. Calling the public locking methods from inside another locked transaction could deadlock or commit early. Reject unbound writes to linked tasks, including standalone Muse assignment and direct record helpers. Reads remain available. An old binary lacks these guards.

Each write transaction increments run version once, beginning at 1 on creation. Assign contiguous sequences from the stored last sequence within that transaction. A bound commit checks ownership, running node, linked ID, run revision and task version. Write the existing task snapshot, task event and optional record, update run counters, settle any graph changes and append envelopes before commit. Roll back all on any error. TaskEngine remains responsible for legal transitions. When Muse returns a terminal task the scheduler reloads the run and never charges it again.

**Migration.** Replace the current unconditional user_version write with explicit detection before initialization. On an empty version-zero database create both layouts at version 2. On a verified version-one layout add run tables and indexes in one explicit transaction and set user_version last. Execute individual DDL statements under that transaction. Reject unknown layouts, nonempty version zero and higher versions. Verify required columns and indexes on reopen. Preserve old task rows, events and records without inventing memberships. Back up before upgrade and prohibit mixed-version writers. Rollback to the old binary requires restoring the backup, which excludes later runs.

**Interruption.** A queued run can start after reopen. A running run stays visible and cannot be reclaimed automatically, even between nodes. After independently confirming the owner has stopped, an operator may abandon the exact observed revision. In one transaction fence the old token, use an engine bound to transaction-local helpers to fail any active nonterminal task with interrupted, fail its node, skip all unfinished nodes with abandoned and mark the run failed with uncertain accounting. Suppress normal release during this operation. A stale writer cannot commit. Fencing cannot retract an external request. Starting a new run requires a fresh request ID and an explicit decision about possible duplicate work.

## Event bus contract

The durable stream doubles as the local event bus. Readers pull committed rows. No separate broker, delivery thread or scheduling callback is required.

| Event family | When and what |
| --- | --- |
| run.queued, run.running | Plan committed, then ownership acquired. Include node count and policy version. |
| node.ready, node.running | Eligibility and admission respectively. Admission includes worker ID and task ID at version zero. |
| task.&lt;destination&gt; | One sanitized projection per existing engine event. Include task version, actor ID and usage delta. Preserve the original task history separately. |
| node.succeeded, node.failed, node.skipped | Terminal node outcome, controlled reason code and blocking key where applicable. |
| run.completed, run.failed | Final counts by state, usage totals and uncertainty flag. |

Within a commit order the triggering event first, then its node outcome, then dependent changes, then any global skips in declaration order and finally the run outcome. Sequence starts at 1 per run. Timestamps have no ordering authority. Never forward raw TaskEvent.payload, provider errors, prompts, reviewer text, owner tokens or results. Map unknown reasons to other. Treat identifiers as private metadata.

read returns the next ascending page strictly after a nonnegative sequence, with a limit of 1–1,000. A cursor beyond the high-water mark is invalid. Keep all events for the run in this phase. To follow from a snapshot, use its high-water sequence. To audit, begin at zero. Events support inspection and incremental views. Full task reconstruction requires the repository.

subscribe creates a caller-driven cursor. poll reads a page, releases locks, invokes the handler in order and returns the last acknowledged sequence. Advance only after each successful return. On error propagate to that subscriber and leave the failed event eligible for redelivery. Other subscribers and the scheduler continue independently. close is idempotent and later polls raise SubscriptionClosed. The caller persists the cursor for restart and deduplicates effects by (run_id, seq). Delivery requires polling and can repeat after a crash. A slow listener delays only its own polling caller.

## Rollout and offline test plan

Implement in reviewable increments. First land immutable routing and pure graph planning. Then migrate SQLite and prove rollback of bound commits. Next add serial scheduling, deadline plumbing and failure propagation. Finally expose event readers and the factory. Keep the existing controller suite green at each step. Use standard-library unittest, a strict scripted gateway that raises on unexpected calls, an injected clock and temporary file databases. MockGateway's fallback approval can conceal missing fixtures.

| Suite | Cases and required observations |
| --- | --- |
| Planner | Empty graph, maximum and over-limit sizes, missing and duplicate parents, repeated keys, self-edge, disconnected cycle with tail, invalid UTF-8 and invalid limits. No writes or gateway calls. Report an actual cycle. |
| Registry | Explicit mismatch, reviewer as worker, missing reviewer, duplicate IDs, exact requirements, mixed case, repeated matches, ties and fallback. Mutate source experts and reopen a queued run. Models, prompts and selected IDs remain frozen. |
| Ordering | Chain, isolated roots, wide fan-out, diamond and newly ready lower ordinal. Each admitted node runs once. Reverse parent declaration order and check serialized inputs. Oversized joined input fails before a gateway call. |
| Propagation | Run the eight-call fixture and twelve-call success case. Fail both parents and assert one skip, stable immediate blocker and no child task. Fail a summary after approval. Preserve independent outputs. |
| Muse parity | Single root matches standalone task history, usage and model order. Exercise worker retry then revision, unknown verdict, exhausted revision limit and reviewer error. No scheduler retries. |
| Budgets | Zero global limits, ten-token example, exact summary fit with and without remaining work, smaller local cap and zero usage. Advance clock during worker, review, summary and between nodes. Assert precise calls, uncertainty and totals after reopen. |
| Atomicity | Inject failure at record, graph update and stream insert. After reopen compare task version, history, counters, node states and high-water mark to the previous commit. No externally visible rolled-back sequence. |
| Contention | Two SQLite connections synchronized with barriers submit the same request ID and race to claim. One run and one owner. Different spec conflicts. Unbound writes and stale revisions fail before work is repeated. |
| Recovery | Interrupt before claim, after admission, after a provider reply and between nodes. Only queued work starts. Abandon once, reject a stale owner commit and confirm no replay or invented usage. |
| Event bus | Equal timestamps, small pages, invalid cursors, handler reads repository, handler raises then retries, duplicate delivery, close twice and independent readers. Search serialized envelopes for sentinel secrets and feedback. |
| Migration | Populate all four legacy tables, upgrade twice and compare rows. Force DDL failure and verify version 1 remains usable. Reject a future version and a mismatched layout without changing them. |

Add a seeded small-graph test that generates DAGs by permuting keys and allowing only forward edges. With generous budgets and scripted failures, compare the admitted set to an independent ancestor traversal. Assert that every started child follows all parent successes, every terminal run has no unfinished nodes, stream sequences are contiguous and run usage equals the sum of linked task snapshots. Report the seed on failure.

**Exit criteria.** Run `PYTHONPATH=src python3 -m unittest discover -s tests -v` offline against the existing and proposed suites. Demonstrate the diamond, rollback and restart fixtures on disk. Verify standalone CLI output and legacy history are unchanged. Defer parallel dispatch until per-call reservations, independent runtime instances and concurrent crash tests can establish the same invariants.
