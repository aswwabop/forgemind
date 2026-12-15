# ForgeMind architecture

ForgeMind runs a synchronous workflow in the caller's process. One call to
`submit` inserts a task. One call to `run` coordinates the worker, review
and summary stages. No queue consumer picks up saved tasks automatically.

## Composition

[bootstrap.py](../src/forgemind/bootstrap.py) shares one repository between
Muse and the engine, and one gateway between Muse and the worker runtime.
This is why a single mock script can drive every stage of a run.

| Component | Responsibility |
| --- | --- |
| [Core](../src/forgemind/core/) | Dataclasses, enums, exceptions and structural [protocols](interfaces.md) |
| [Muse](../src/forgemind/muse/controller.py) | Validate submissions, coordinate stages, interpret verdicts and enforce budgets |
| [Registry](../src/forgemind/runtime/registry.py) | Store expert specs, select a worker and resolve the reviewer |
| [Runtime](../src/forgemind/runtime/agent.py) | Build a worker request and attribute its response to the task and expert |
| [Gateways](../src/forgemind/gateway/) | Generate a local reply or make a synchronous HTTP request |
| [Engine](../src/forgemind/tasks/engine.py) | Validate a state change, advance the version and construct its event |
| [Storage](../src/forgemind/storage/sqlite.py) | Read snapshots and commit changes, events and optional records together |

The [scheduler](phase2-plan.md) runs graph nodes through the same Muse stages
and can resume saved nodes. [Events](../src/forgemind/events.py) deliver local
notifications after commit. [Memory](memory.md) shares the repository but
requires explicit writes. The [tool gateway](policy-tools.md) and [sandbox](sandbox.md)
are separate host components. [Evaluation](evaluation.md) uses fresh in-memory controllers.

## Routing and context

The registry lowercases the prompt and counts how many capability strings
occur as substrings. Repeating a word does not increase its score. Positive
ties favor the first worker in registry order. With no matches, the registry
uses `developer` or the first available worker. The ID `reviewer` is excluded
from routing. An empty worker pool raises `ValueError`.

| Default worker in order | Capabilities |
| --- | --- |
| architect | design, architecture |
| developer | code, implement, fix |
| tester | test, qa |
| researcher | research, compare |
| security | security, audit |

Muse routes once. The worker receives the original prompt plus any current
reviewer feedback. A revision does not automatically include the previous
draft. Muse calls the gateway directly for review with the original prompt
and latest submitted draft. The summary receives the same two pieces of
information under a different system prompt, using the worker's model.

Muse trims and lowercases everything before the first colon in the review.
`APPROVED` advances to summary. `REVISION: Add tests` requests another draft
with that whole reply as feedback. `REJECTED` and unknown labels fail review.
For instance, `APPROVED with comments` is an unknown label. The parser checks
a label only. It cannot establish that the draft is correct.

## State machine

The table lists the engine's normal edges. Every nonterminal state also
allows `failed` and `cancelled`. The CLI and Muse expose no cancel command.

| From | To | Muse behavior |
| --- | --- | --- |
| created | assigned | Record the selected worker |
| assigned | running | Increment attempts before calling the worker |
| running | assigned | Retry a worker gateway failure if allowance remains |
| running | submitted | Save the worker record, latest draft and cumulative usage |
| submitted | reviewing | Prepare to call the reviewer |
| reviewing | assigned | Save the decision, increment revisions and replace feedback |
| reviewing | summarizing | Save approval and cumulative usage |
| summarizing | completed | Store the summary and final usage |
| completed, failed, cancelled | None | Engine rejects further transitions |

A successful first draft ends at version 6. Each retry adds two transitions
and each granted revision adds four. Standalone tasks must start in the created state.
The [graph scheduler](phase2-plan.md) resumes graph nodes from their last
committed stage. [Configuration](configuration.md) explains budget boundaries.

## Reading history

Standalone creation inserts only a `tasks` row at version 0. Each subsequent engine
transition appends `task.<destination>`. Muse uses actor `muse` except on
submission, where it uses the worker ID. Initial assignment carries `expert`,
retry carries `retry` (the attempt count), revision carries `feedback` and
failure carries `reason`. Graph retries can also carry `retry_at` and
`interrupted`. The scheduler records `blocked_by` on dependency cancellation.
Other normal Muse transitions use an empty payload.

| SQLite table | What survives a commit |
| --- | --- |
| `graphs` and `graph_nodes` | Graph IDs, node names, task IDs, parent lists, deadlines and retry times |
| `memories` | Content, layer, key, provenance, expiry, verification and parent reference |
| `tasks` | Current prompt, status, expert, counters, version, latest submitted result, feedback, summary, total input/output counts and timestamps |
| `task_events` | Event ID, task ID, type, actor, JSON payload and timestamp |
| `agent_runs` | Worker output, expert and task IDs, record ID, input/output counts and timestamp |
| `reviews` | Decision ID, task and reviewer IDs, verdict, feedback, rationale and timestamp. Reviewer usage contributes to task totals only. |

A worker response that reaches the token limit is saved in `agent_runs`
with the failure transition, without replacing `tasks.result`. A decision
that exhausts a budget is also saved. Gateway errors supply no response
record. A late or over-budget summary contributes usage but leaves the
summary unset. There is no separate summary table. Events alone cannot
reconstruct all the text or individual token counts.

## Consistency and storage lifetime

Muse and the built-in engine reuse a private snapshot within one SQLite
run. Worker runtimes receive a separate snapshot. Public engine transitions
still reload the task before checking a supplied version or running a
mutation callback. SQLite updates only a row matching both ID
and prior version. A stale writer gets `ConcurrencyError`. The transaction
rolls back if the event or associated record insert fails. Model calls occur
outside the transaction, so rollback cannot undo provider activity.

Each repository serializes access to its own connection with a lock. It
requests WAL mode (in-memory databases use memory journaling), enables
foreign keys and creates missing tables and the history index. Graph nodes reference their graph and task by foreign key. Initialization accepts `user_version` 0 or 1 and records version 1.
Other versions raise `ValueError` before schema writes. There is no layout migration. Use a dedicated compatible database. Timestamps come from
`time.time()`, while Muse measures deadlines with `monotonic()`.
