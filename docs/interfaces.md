# Python interfaces

[core/interfaces.py](../src/forgemind/core/interfaces.py) defines six
`typing.Protocol` contracts. The concrete classes can be used directly.
The protocols describe method shapes. Implementations still need to honor
the semantics below. All calls are synchronous.

## Graph execution

The [Phase 2 plan and example](phase2-plan.md) describe Scheduler, TaskGraph,
RetryPolicy and EventBus. Pass event_bus to build_controller for post-commit
notifications. Graph recovery requires registry.get(expert_id) and the SQLite
graph repository. Use Scheduler.run(graph_id) for graph nodes.

## Controller

Use `forgemind.bootstrap.build_controller` for default wiring and
[limits](configuration.md). For custom components, instantiate
`forgemind.muse.MuseController` with repository, engine, registry, runtime
and gateway in that order. Bind the engine to the same repository.

| Method | Contract |
| --- | --- |
| `submit(prompt: str) -> Task` | Validate nonblank text and UTF-8 size, preserve the original prompt, insert the new task and return it. Invalid prompts raise `ValueError`. |
| `run(task_id: str) -> Task` | Load a newly created standalone task, coordinate execution and return the final snapshot. A missing ID raises `KeyError` in SQLite. A graph node or a task already past creation raises `InvalidTransition`. |

Check `task.status` before using `task.result` or `task.summary`. Handled
gateway failures, rejections and budget failures return a failed task. Muse
does not raise the defined `BudgetExhausted` exception. Storage exceptions,
concurrency conflicts and arbitrary adapter exceptions can propagate.

With the built-in event bus attached, Muse rechecks the task version after
notifications and before each model call. If a listener cancels a standalone
task at that point, `ConcurrencyError` propagates and the cancelled snapshot
stays in SQLite. Cancellation after the check can still race with dispatch.

## ModelGateway and AgentRuntime

`generate(request: ModelRequest) -> ModelResponse` handles one model call.
A request contains `model`, `system`, `prompt` and `max_output_tokens`.
Return `ModelResponse(text, usage, model)`. Use `GatewayError` from
`forgemind.core.errors` for failures Muse should handle. A worker error
can cause a retry. Other stages have one attempt per call.

`ModelResponse` validates text and usage on construction. Text must be a
nonblank UTF-8 encodable string of at most 256 KiB. Both counts must be
plain integers from 0 through 2,147,483,647. Invalid values raise
`GatewayError`. Omitted usage defaults to zero and model defaults to `mock`.
`Usage.total` sums input and output. Addition produces a new `Usage`.

`execute(expert: ExpertSpec, task: Task) -> AgentResult` runs one worker
attempt. Muse passes copies of the selected expert and task. Return an
`AgentResult` for both supplied IDs with the same output and usage limits
as `ModelResponse`. Invalid results fail once with `invalid worker result`
and contribute no run record or usage. Leave
state transitions to the engine. `ExpertRuntime` uses the expert's system
prompt or a role-based fallback. Muse handles review and summary separately.
The registry protocol requires `route(prompt)`, `reviewer()` and
`get(expert_id)` returning specs. Muse treats a reviewer with the worker’s ID
as a review gateway failure. The built-in registry expects a spec keyed by `reviewer`.

### Exercise a custom gateway

From the checkout root, this adapter returns three fixed replies. The
assertions check a first-pass approval, usage accumulation and event count.

```bash
PYTHONPATH=src python3 - <<'PY'
from forgemind.bootstrap import build_controller
from forgemind.core.models import ModelRequest, ModelResponse, Usage

class FixtureGateway:
    def __init__(self):
        self.replies = iter(["Draft", "APPROVED", "Summary"])

    def generate(self, request: ModelRequest) -> ModelResponse:
        return ModelResponse(next(self.replies), Usage(2, 1), request.model)

ctl = build_controller(gateway=FixtureGateway())
task = ctl.run(ctl.submit("test the parser").id)
assert (task.status.value, task.expert_id, task.summary) == ("completed", "tester", "Summary")
assert task.usage.total == 9
assert task.version == len(ctl.repo.events(task.id)) == 6
ctl.repo.close()
PY
```

For scripted tests, `MockGateway(script=None)` also logs requests in `calls`.
After consuming the script, it checks the lowercased system message for
`reviewer expert` then `summar`, otherwise echoing the first 120 prompt
characters with a prefix. It estimates each count as character length
divided by four, rounded down, plus one. Input excludes the system message.

## TaskEngine

`transition(task_id, to_status, actor="system", payload=None, mutate=None, *, expected_version=None, record=None) -> Task`

1. Read a fresh snapshot. A supplied stale version raises `ConcurrencyError`
   before the [edge check](architecture.md). Illegal edges and non-`TaskStatus` destinations raise `InvalidTransition`.
2. If supplied, call `mutate(task)` for in-place field updates. Changing task ID, graph ID, status, creation time or
   version raises `ValueError`. The engine sets the destination `TaskStatus`,
   increments version and updates the timestamp.
3. Commit the task, event and optional record with the prior version. Return
   the updated snapshot. Use JSON-serializable dictionary payloads for SQLite.

## TaskRepository

| Method | Expected behavior |
| --- | --- |
| `create(task: Task) -> None` | Insert a task snapshot. No event is created. |
| `get(task_id: str) -> Task` | Return a fresh snapshot. Editing it alone does not persist changes. |
| `commit(task, event, expected_version, *, record=None) -> None` | Atomically replace mutable task fields, append the event and optionally insert one `AgentResult` or `ReviewDecision`. |

SQLite raises `ValueError` for mismatched event or record task IDs and
`ConcurrencyError` when no row matches the expected version or the
new version is not exactly one integer step above it. Call `close()` on the
SQLite repository when finished. Direct repository
writes bypass the engine's transition rules. The SQLite-specific
`events(task_id)` returns dictionaries containing `type`, `actor` and decoded
`payload` in SQLite row ID order. `verdicts(task_id)` returns a tuple of verdicts
in row ID order. The `record_event`, `record_run` and `record_review` helpers
write independently of transitions.

## Optional Python components

- `repo.load_graph(graph_id)` returns task and parent mappings keyed by name.
  `Scheduler.run_ready` drains runnable work without sleeping for future retries.
- `build_controller()` exposes `repo.memory` as `muse.memory`. A manually wired
  Muse needs a store for `remember_result(task_id)`. See [memory](memory.md).
- Hosts construct [ToolGateway](policy-tools.md) separately. Its `Sandbox`
  protocol takes `execute(call)`. The [router](sandbox.md) implements that
  protocol and selects a provider with `available()` and `run(code, timeout=…)`.
- [Evaluation](evaluation.md) creates fresh controllers for its cases.

## Domain records

[core/models.py](../src/forgemind/core/models.py) defines mutable dataclasses.
Task, event, worker result and decision IDs default to UUID4 hex strings.

- `Task` starts at `TaskStatus.CREATED` with zero attempts, revisions, version
  and usage. Expert ID, result, feedback and summary start as `None`.
- `ExpertSpec` groups ID, role, capabilities, system prompt and model.
- `AgentResult` carries task ID, expert ID, output and usage. `ReviewDecision`
  carries task ID, reviewer ID, `Verdict`, feedback, rationale and usage.
  Muse keeps the entire reply as rationale and clears decision feedback on approval.
- `TaskEvent` carries task ID, type, actor and payload. A task's latest
  feedback can remain set after approval because it records the last revision request.
