# Sandbox execution

The trusted Python host can connect one approved Python tool to the
[tool gateway](policy-tools.md). Muse and the CLI still return text by default.
The adapters use the Python standard library.

| Provider | Behavior in this checkout |
| --- | --- |
| `E2BSandbox` | The first default provider reads `E2B_API_KEY`. Inject a dedicated key through the host environment and check provider spending limits before use. |
| `DaytonaSandbox` | The second default provider is a placeholder. It always reports unavailable and reads no credentials. |
| `LocalSandbox` | Explicit opt-in for trusted Linux checks on a disposable, unprivileged host. |
| `BubblewrapSandboxProvider` | Container-level provider for untrusted code, gated on a fresh combined conformance report bound to the current runner and host. Build it only through `conformance_gate.build_untrusted_router` / `select_untrusted_backend`; gate refusal never falls back to a weaker provider. See [phase10-increment-10.8.md](phase10-increment-10.8.md). |
| `ContainerPluginRunner` | Catalog plugins whose manifest isolation minimum is `container`, executed in the same gated bubblewrap guest (payload read-only at `/plugin`, RPC on an inherited socketpair fd). Build it only through `plugin_container.open_plugin_runner` / `ContainerPluginRunner.from_catalog` with conformance evidence; gate failure refuses with a fixed code and never downgrades to the subprocess runner. See [phase10-increment-10.9.md](phase10-increment-10.9.md). Since Phase 10.10 the combined conformance suite evidences that bind/fd path directly (PLG-02, fifteen cases); reports recorded against the fourteen-case suite fail closed and must be re-run. See [phase10-increment-10.10.md](phase10-increment-10.10.md). Since Phase 10.11 the per-call gate revalidation caches only the immutable allow conclusion (keyed on all bound digests/limits, 30s TTL capped at report expiry, revocation and wall clock still checked every call), and the shipped terminal-counter example declares container support. See [phase10-increment-10.11.md](phase10-increment-10.11.md). |

A Render deployment would need a separate authenticated HTTP wrapper. This
checkout provides library and CLI entry points only. Keep durable state and
shared quotas outside disposable instances. Never expose a public code runner.
Render plays no role in provider selection.

## Wire the gateway

Run from a checkout with `PYTHONPATH=src python3`. Approving this example can
consume E2B credits. The prompt is for a trusted interactive operator only.

```python
from forgemind.sandbox import SandboxRouter
from forgemind.tools import ToolGateway, ToolPolicy, ToolRegistry, ToolSpec

router = SandboxRouter(timeout=10, budget_seconds=30)

def approve(call):
    print(call.agent_id, call.tool.name, ascii(call.arguments_json))
    return input("Approve this run? [y/N] ") == "y"

gateway = ToolGateway(
    ToolRegistry([ToolSpec("python", max_calls=3, window_seconds=60, budget=3)]),
    ToolPolicy(allow={"tester": {"python"}}),
    sandbox=router,
    human_approval=approve,
)
result = gateway.invoke("tester", "python", {"code": "print(6 * 7)"})
print(result.outcome, result.reason, ascii(result.output))
print(router.audit_log())
```

For trusted Linux tests only, import `LocalSandbox` and replace the router with
`SandboxRouter((LocalSandbox(),), timeout=10, budget_seconds=30)`.
Keep the gateway and router alive across requests. Calling provider `run`
directly bypasses approval, accounting and audit.

## Selection and spending

- The host sets provider order. The default tries E2B then Daytona. Only an
  unavailable provider is skipped. E2B availability checks for a nonblank key
  without making a request. A rejected key, timeout, quota error or cleanup
  failure ends the attempt. Never replay a potentially completed operation.
- The router starts with **zero seconds**. Set a positive budget explicitly.
  Every dispatch reserves its full timeout under a lock, including failures.
  The example permits three ten-second reservations across all agents. Each
  timeout must be an integer from 1 to 60 seconds. The gateway separately
  charges its tool units before calling the router, even if no provider starts.
- Seconds measure reserved runtime. Actual charges depend on the provider and
  resources. Check dashboard usage, disable automatic purchases where available,
  and set provider spending limits. The router cannot read the credit balance.
  Restarting or replacing it resets its budget and log. Multiple processes
  need shared accounting to enforce one cap.
- Correlate gateway and router records by call ID. The router retains the last
  4096 events with UTC time, provider, outcome and seconds charged. Source,
  credentials, output and exception text are omitted. The gateway reports
  adapter failures as `sandbox_error`.

## Execution boundary

Allow only the exact `python` operation with a single `code` string. Keep secrets,
customer data and credentials out of source and output. Review the actual code
before approval. No automatic secret scanner is provided. Treat returned text
as untrusted. Validate proposals independently before applying any change.
Source and captured output are each limited to 64 KiB. For E2B the response
limit includes JSON framing. Use `print` for portable text output.

The E2B adapter requests a fresh `code-interpreter-v1` sandbox per call, requests disabled
internet access and private ingress, and uses sandbox-scoped headers for the
interpreter. The account key goes only to the control API. The adapter attempts
deletion once it has a valid ID, including on errors. The creation request includes the timeout as a lifetime limit.
Offline tests do not establish provider enforcement or successful deletion.
HTTP socket timeouts apply per operation, so total controller time can exceed
that lifetime. Check the dashboard after ambiguous failures.

Local execution starts isolated-mode Python in a temporary directory with a
minimal environment. It limits wall time, CPU, address space (256 MiB), file
size, descriptors and core dumps, and kills the process group on exit.
**Local code retains host filesystem and network access.** Limits apply per
process and cannot contain hostile code. Never route untrusted model output to
this provider, even as fallback. Use a separate machine without secrets.

## Offline verification

Run `PYTHONPATH=src python3 -m unittest discover -s tests`. The sandbox tests
mock HTTPS and run real local subprocess checks on Linux. No provider account
is needed.
