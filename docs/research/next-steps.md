# Phase 6 proposal · Local console, Python SDK and trusted plugins

**Status — proposed.** The paths, schemas and client methods below are design
choices for future work. Today the [CLI](../configuration.md) submits one task
and the [Python interfaces](../interfaces.md) run in process. No server or
plugin discovery step is required to use ForgeMind.

The first operator should be able to answer “Why did this node stop?” using
a graph ID, even after a restart. Begin with one trusted operator, one local
database and read-only access. Keep the current CLI, import paths and offline
demo working throughout. Each numbered increment can be reviewed separately.

## 6.1 · Define the read contract

Add immutable response types and a query service independent of HTTP. Use a
host-supplied repository. A request must never choose a database path. Build
synthetic fixtures with [Muse](../../src/forgemind/muse/controller.py) and the
[scheduler](../../src/forgemind/scheduler.py) before building any screens.

| Proposed read | Current source | Fields to return |
| --- | --- | --- |
| `GET /v1/tasks/{id}` | `repo.get` | ID, status, version, expert ID, attempts, revisions, input and output counts, deadline and retry time where present |
| `GET /v1/tasks/{id}/events` | New bounded query over `task_events` | Stable event ID, type, timestamp, safe reason code and optional next cursor |
| `GET /v1/graph?graph_id=…` | `repo.load_graph` | Node names, parent names and task snapshots from the same graph read |

Use a query parameter for graph IDs because valid names may contain slashes.
Treat graph names, node names and expert IDs as operator-visible data. Escape
them as text and omit them from request logs. Exclude prompts, drafts, feedback,
summary text, raw payloads, memory, tool arguments and exception messages.
Map known failure reasons to fixed codes and use `unknown` for anything else.
Represent absent timers as JSON null and persisted times as Unix seconds.

The current [events helper](../../src/forgemind/storage/sqlite.py) exposes
only type, actor and payload. Add a separate query that pages by insertion
order. Resolve an opaque cursor to the last event ID within the requested task.
Look up its row ID and read the next page in one snapshot. Never expose row IDs
as durable offsets. Default to 50 events, cap at 200 and reject invalid or
cross-task cursors. Include the observed task version on each page so clients
can detect a concurrent change and refresh. Keep reads free of schema changes.

**Acceptance** — cover a version-zero task with empty history, a revision,
a rejected draft, equal or decreasing timestamps, an append between pages,
and an unknown task. A database reopened after a graph run must yield the same
terminal snapshots. Check serialized responses against private sentinel text.

## 6.2 · Add an opt-in service and console

Serve static assets and JSON from one loopback origin. Require explicit startup,
a host-provided operator credential and authentication before all data reads.
Reject unexpected hosts and cross-origin reads. Keep credentials out of URLs,
browser storage and logs. Disable caching of task responses. Bound request size,
concurrent reads and graph size. Return a clear size error for oversized graphs.
Do not expose a public deployment or a shell, model or tool endpoint.

- Start with a task or graph lookup. Show dependency edges and a keyboard-accessible
  table with the same information. Distinguish waiting for parents, delayed
  retry, active stages, failure and cancellation using text as well as color.
- Show version, usage and the transition list on the task page. Derive blocked
  parents from graph state. Label timers as estimates. A task can have a saved
  draft after failure. Leave raw text out of the initial view.
- Poll while work is active, back off on read failures and display last refresh
  time. Ignore responses older than the displayed task version. Reload after
  reconnect. A local [EventBus](../../src/forgemind/events.py) listener may
  request a refresh later. Never perform network I/O inside the listener.

**Acceptance** — drive a diamond graph with one rejected branch and a cancelled
join. Disconnect during review, reopen the database, reconnect and compare the
screen with the saved tasks. Test unauthorized reads, literal display of markup,
missing IDs, empty history, stale responses and keyboard navigation. Verify
that inspecting a graph makes zero provider calls and advances no versions.

## 6.3 · Publish the same contract through a Python client

Start with a synchronous client using an injectable transport and explicit
timeout. Propose `get_task(id)`, `get_graph(graph_id)` and
`iter_events(id, page_size=50)`. Return immutable values independent of mutable
core dataclasses. Stop iteration at the last page and detect repeated cursors.
Allow additive optional fields within v1. Reject missing required fields and
unsupported major versions. Preserve unknown status strings for display and
avoid inferring completion from them.

| Service response | SDK behavior |
| --- | --- |
| 400 or 413 | Raise an input error with a safe code |
| 401 or 403 | Stop and report an authorization error |
| 404 | Report the missing resource |
| 409 for a stale cursor | Signal that the caller must refresh history |
| 503 or transport timeout | Report temporary unavailability and leave retry policy to the caller |

**Acceptance** — run the console and client against the same versioned JSON
fixtures. Compare decoded values with direct repository reads. Test a timeout
on page two, malformed JSON, extra fields and a graph ID containing Unicode
and a slash. Install in a clean environment and run a read example without a
model key. Keep the SDK optional for existing library users.

## 6.4 · Add one trusted observer plugin

Start with a host-supplied factory for a counter of terminal transitions.
Require a unique plugin ID, plugin version, supported API major and declared
event types. Validate descriptors before calling factories. Reject duplicate
IDs, incompatible versions and undeclared capabilities. Disable discovery by
default. Never import code named in a task, HTTP request or model reply.

Pass only the redacted event contract through a bounded queue. Keep the bus
callback short. Count dropped notifications and callback errors, isolate faulty
observers and unsubscribe on shutdown. Document best-effort delivery and let
observers reconcile from history by event ID. Python plugins run with host
privileges. Restricted arguments cannot isolate untrusted Python.

A later tool plugin could propose a [ToolSpec](../policy-tools.md) before the
gateway snapshots its registry. Require explicit host registration, separate
policy grants, approval and a configured [adapter](../sandbox.md). Observer
registration must never create tool permissions or allocate sandbox seconds.

**Acceptance** — test duplicate registration, failed initialization with
cleanup, queue overflow, an exception in a callback, repeated shutdown and
restart with plugins disabled. Compare task history and evaluation results
with the observer enabled and disabled.

## Rollout and deferred writes

Run the [full suite and demo](../../CONTRIBUTING.md) plus a [paired offline
comparison](../evaluation.md) after each increment. Add contract tests for
the proposed routes and a browser smoke test before enabling the console.
Test against a disposable copy of an existing version 1 database. The current
repository initializes tables on open, so a standalone viewer promising a
read-only file must first implement a separate read-only connection path.
Roll back by stopping the service and disabling plugin registration. Keep the
original CLI usable without migrating data.

Defer submission, cancellation, resume and approval controls to a separate
write design. Require authenticated roles, admission limits, durable request
IDs, version conflicts and one coordinator per graph across processes. Test a
lost response after a successful commit and a cancellation racing a provider
call. A replayed request must never silently authorize a second tool operation.
Resolve retention and durable audit ownership before exposing memory or tool
history. See the [lessons](lessons.md) for the motivating cases.
