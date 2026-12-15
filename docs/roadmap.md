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
