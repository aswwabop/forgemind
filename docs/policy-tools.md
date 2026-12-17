# Phase 4 · Tool policy and execution

The Python host owns the registry, permissions, agent identity and execution
adapter. The built-in Muse workflow and CLI still treat model replies as text.
The gateway has no built-in tool registrations. Omitting the adapter disables
execution even for an explicitly permitted tool. The optional [sandbox router](sandbox.md)
handles Python code and needs a separate runtime budget.

## Offline example

Run with `PYTHONPATH=src python3` from the checkout. This trusted adapter
handles one fixed operation entirely in memory.

```python
import json
from forgemind.tools import ToolCall, ToolGateway, ToolPolicy, ToolRegistry, ToolSpec

class Counter:
    def execute(self, call: ToolCall) -> str:
        args = json.loads(call.arguments_json)
        if call.tool.name != "count" or set(args) != {"text"}:
            raise ValueError("unsupported request")
        if type(args["text"]) is not str:
            raise ValueError("expected text")
        return str(len(args["text"]))

registry = ToolRegistry([
    ToolSpec("count", max_calls=2, window_seconds=60, budget=4, cost=2,
             requires_approval=False),
])
policy = ToolPolicy(
    allow={"developer": {"count"}, "tester": {"count"}},
    deny={"tester": {"count"}},
)
gateway = ToolGateway(registry, policy, sandbox=Counter())
assert gateway.invoke("tester", "count", {}).reason == "permission_denied"
result = gateway.invoke("developer", "count", {"text": "ForgeMind"})
assert result.output == "9"
assert gateway.audit_log()[-1].call_id == result.call_id
```

## Authorization and approval

1. Derive the agent ID from the assigned expert in trusted host code. Never let
   model output supply identity, policy, cost or approval. Use non-sensitive
   identifiers matching `[A-Za-z0-9_][A-Za-z0-9_.-]{0,127}` for agents and tools.
2. Register unique tool names before constructing the gateway. It snapshots
   the registry. Policy copies its rules and matches exact case-sensitive
   pairs. Missing grants and explicit denials both block access. A denial wins
   if both rules match. There are no wildcards.
3. Provide a plain dictionary containing JSON data with string keys and finite
   numbers. The gateway freezes the request as bounded JSON before asking for
   approval. Arguments and returned output are each limited to 256 KiB, with a
   maximum nesting depth of 64.
4. Tools require approval by default. **Keep approval enabled for all secret
   access, deletion and publishing operations.** The host must classify tools
   by their actual effects, including any privileged modes. Reserve opt-out for
   reviewed, harmless operations. The gateway cannot infer effects from names.
5. Supply `human_approval` as a trusted function that presents the specific
   `ToolCall` to an authorized human and returns literal `True` only after their
   consent. Missing callbacks, exceptions and other values deny the call.
   Each invocation needs a fresh decision. Approval never overrides policy or
   quotas. The sandbox receives the same immutable call the human reviewed.

## Limits and audit

Each gateway shares one sliding window and one cumulative budget per tool
across all agents and threads. Defaults allow 10 dispatches in 60 seconds,
with a cost of 1 unit against 100 total units. A zero budget blocks dispatch.
These units are independent of task token limits. A start expires exactly
one window after its monotonic timestamp. The cumulative budget never refills.

After approval the gateway checks budget then rate, charges the fixed cost and
records the decision under one lock. A concurrent call can consume capacity
while approval is pending. Denied calls cost nothing. Failed executions consume
both limits since side effects may already have occurred. Callbacks and
sandbox execution run outside the lock and must support concurrent use.

`invoke` returns a `ToolResult` with a unique call ID, outcome and reason.
Only `succeeded` includes string output. Inspect `denied` reasons such as
`approval_required`, `rate_limited` and `budget_exceeded` before retrying.
A `failed` result means the adapter raised an exception or returned invalid output.

`audit_log()` returns an immutable snapshot. A denial produces one entry.
Dispatch produces an `allowed` entry with the charge followed by a completion
entry. Correlate by call ID across threads. Entries include UTC time, agent,
tool, outcome and reason. Arguments, output and exception messages are omitted.
The oldest entries roll off after `audit_capacity` entries (default 4096).
Audit and quotas live in memory and reset on gateway replacement or restart.
Use shared external controls for durable or cross-process enforcement.

## Isolation boundary

`Sandbox.execute(call)` is a protocol. Python adapters run with host privileges.
Only install trusted adapters. Validate the operation and arguments, restrict
resources and enforce timeouts and output limits at the execution boundary.
Use a separate isolation service for untrusted workloads. Limit input size
before invocation and treat tool outputs as untrusted data. See the
[security guide](security.md) for storage and credential handling.
