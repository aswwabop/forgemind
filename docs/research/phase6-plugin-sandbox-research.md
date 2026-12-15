# Phase 6 research on trusted plugins and sandboxed execution

**Design question.** Which extensions may run inside ForgeMind, and what authority should follow a task when its work crosses an execution boundary?

Keep two decisions separate. An operator can admit a particular extension into a deployment. A particular task still needs permission to use it. The execution backend must be able to enforce the restrictions attached to that permission.

**Research note · 15 December 2026.** The baseline below describes the working
checkout. The observer, capability records, durable accounting and additional
providers are design proposals. Provider documentation describes available
controls. No live provider was exercised for this note.

## Decision for Phase 6

Ship one optional, host-selected counter of committed terminal events after
the read contract, console and SDK have compatibility tests. Give it a bounded
queue of projected events. Leave automatic discovery off. A disabled plugin
must cost no model calls, tool units or sandbox seconds.

Keep Python execution behind the existing host gateway. Qualify E2B first
because a request path and mock lifecycle tests already exist. Keep Daytona
unavailable until its adapter passes the same contract. Evaluate Render
Sandboxes separately from hosting ForgeMind on Render. Consider a self-hosted
runtime only with an owner for isolation, capacity, patching and reclamation.
No backend qualifies for sensitive workloads on the strength of this review.

| If the operator needs… | Smallest useful choice | Condition that changes the choice |
| --- | --- | --- |
| A count of completed, failed and cancelled tasks | Recompute from known task histories | Add a trusted observer for low-latency updates |
| A host-defined calculation on public fields | Fixed operation with a narrow input schema | Move to a separate worker when failure must be contained |
| A trusted local smoke check | Explicit Linux subprocess on a disposable host | Decline when source provenance is uncertain |
| A single approved Python calculation from an external author | A qualified, disposable execution service | Keep disabled if any required restriction lacks evidence |
| Shared execution across hosts | Durable admission and reconciliation first | Add capacity only when one logical operation has one owner |

### Reading paths

- For an unexpected debit, start at [the current call path](#the-current-call-path)
  and [the accounting example](#worked-example-with-two-independent-balances).
- For a plugin review, use [isolation choices](#isolation-choices),
  [the observer contract](#the-first-observer) and [authority](#capabilities-and-approval).
- For a backend review, use [the common workload](#one-workload-for-five-options)
  and [the qualification record](#provider-qualification-record).
- For operations, use [audit and recovery](#audit-and-recovery),
  [threat models](#threat-models) and [migration](#migration-and-rollback).
- For release evidence, see the [evaluation design](phase6-evaluation-research.md).

## The current call path

The [sandbox guide](../sandbox.md) documents opt-in host wiring. The
[tool guide](../policy-tools.md) covers approval and budgets. The distinction
matters when interpreting an incident. Muse and the CLI return text by default.
Neither a review verdict nor a Python-looking response submits a tool call.

### The host prepares the gateway

[ToolRegistry, ToolPolicy and ToolGateway](../../src/forgemind/tools.py)
separate the list of operations from the principal allowed to request each one.
The host supplies identity. A string that passes identifier validation carries
no proof of who the caller is. ForgeMind supplies no account system.

1. Build the registry from unique, frozen `ToolSpec` values. Construction of
   the gateway copies the registry. Later registrations affect future gateways.
2. Copy exact, case-sensitive agent and tool pairs into policy. A pair needs
   an allow entry. A matching deny wins. Missing permissions fail closed.
3. Bind a trusted adapter. With no adapter, a permitted request still receives
   `sandbox_disabled`. The host owns the adapter and its configuration.
4. Set approval explicitly. The default requires a callback for every call.
   Only the literal Boolean `True` approves. A missing callback, exception,
   refusal or truthy substitute leaves usage unchanged.
5. Reuse the gateway across requests. Its counters and audit history belong
   to this instance. Creating a fresh one also creates fresh allowances.

### A single invocation

The gateway creates a call ID before validating identifiers. It checks the
registry, policy and adapter before preparing arguments. The input is a plain
dictionary with string keys and plain JSON values. The gateway snapshots
nested data and serializes with sorted keys and finite numbers. Pending human
review cannot mutate the original dictionary into a different approved call.

The reviewer sees the same frozen `ToolCall` that goes to the adapter.
The gateway checks cumulative spend, clock validity and the sliding window
under one lock after approval. It writes the charged `allowed` entry before
calling the adapter outside the lock. A rival invocation may consume the last
slot while the operator is reading. A late approval can still be denied.

A successful adapter returns a string. A non-string from a custom adapter
produces `invalid_output`. An exception from the adapter produces
`sandbox_error`. The latter includes errors the router raises while validating
provider output. These two failures have different diagnostic paths.

### Python dispatch

[SandboxRouter](../../src/forgemind/sandbox.py) implements the adapter protocol
for one operation. The protocol itself grants no isolation. A replacement
adapter is responsible for its own validation, limits and execution boundary.

| Step | Current behavior | Evidence left in the router |
| --- | --- | --- |
| Validate | Exact tool `python` and only `code`, a nonblank string up to 65,536 UTF-8 bytes | `invalid_request` with provider `-` on a rejected shape |
| Select | Walk the configured order while availability returns false | One `unavailable` per skipped candidate |
| Reserve | Require the whole configured timeout under the router lock | `budget_exceeded` or `started` with the full charge |
| Execute | Call the first available provider once outside the lock | A normal return still needs a valid bounded string |
| Finish | Record the adapter outcome in a finally block | `succeeded`, `timeout` or `failed` with no second charge |

The default order is E2B followed by Daytona. E2B availability checks for a
nonblank environment value. It makes no network request and says nothing
about authorization, credit or capacity. Daytona always returns false.
The default router has zero seconds and a ten-second timeout. Supplying a
key alone cannot fund a run. Local execution requires explicit selection.

Once selected, a provider failure ends the attempt. Even an exception named
`SandboxUnavailable` raised inside execution cannot cause another run. A
provider availability check that raises also interrupts selection. The current
router records a skip only for a false return. Keep probes cheap and free of
external effects.

### What can be concluded today

| Observation | Supported conclusion | Still unknown |
| --- | --- | --- |
| Gateway denial | This invocation never reached its adapter | What other gateways did |
| Gateway allowance | Tool units and a window slot were consumed | Whether Python was valid or any provider was available |
| Router start | Seconds were reserved before calling the provider | Whether a remote environment was created |
| Router timeout | The selected provider raised a timeout | Which remote steps completed and what was billed |
| Router success with E2B | The adapter accepted execution and deletion responses | Actual metered cost and provider retention |
| No matching entry after a restart | Local evidence is incomplete | Whether the operation ran |

See [gateway tests](../../tests/test_tools.py) and
[router tests](../../tests/test_sandbox.py) for these distinctions. The
HTTPS tests substitute a transport. The Linux tests run trusted subprocesses.
Neither establishes remote isolation.

## Isolation choices

Use two independent questions during review. How much of the controller can
the extension reach? What can the workload that the extension launches reach?
A reviewed Python adapter can submit an untrusted calculation to a separate
service. The adapter itself still has the privileges of the host process.
Sending its calculation elsewhere does nothing to isolate the import.

| Form | What crosses the boundary | Failure the design can contain | Remaining trust |
| --- | --- | --- | --- |
| Declarative configuration | Values interpreted by fixed host operations | Unknown settings can be rejected before startup | Validator and host implementation |
| Python factory in process | References in the same interpreter | Ordinary exceptions with explicit handling | Entire package, imports and dependencies |
| Separate interpreter or worker process | Framed data over a host-owned channel | A crashed worker can be replaced | OS account, open handles, mounts and network |
| Dedicated container worker | Bounded messages into a configured image | Dependency conflicts and some resource contention | Kernel, runtime, image and deployment policy |
| Restricted module runtime such as WebAssembly | Values and an explicit set of host functions | Calls outside the exposed interface can be denied | Runtime implementation, imports and resource controls |
| Separate sandbox per job | One input and a bounded result | A failed job can be discarded independently | Service operator, execution image and isolation layer |
| Separate service in another administrative domain | Authenticated request and receipt | Host rollout and worker lifecycle can diverge | Remote operator, data handling and reconciliation |

### Choose the smallest interface that solves the problem

A counter needs a finite list of event types and a way to recognize duplicate
notifications. It does not need a database connection. A formatting rule may
need only a template over safe fields. If a static mapping suffices, validate
it as data and avoid an extension lifecycle entirely.

A Python factory makes sense for a reviewed internal extension that shares
release engineering with the host. A queue limits how much pending work it
can create through that interface. A thread cannot reliably stop arbitrary
Python, reclaim leaked state or hide environment variables. Place a requirement
for hard termination on the process boundary during design review.

A worker process is useful when a parser can crash or a dependency conflicts
with the host. Prefer length-bounded, versioned messages with explicit types.
Do not transport Python objects, callable names or executable serialization.
Give the worker a fresh environment and only the channel it needs. A separate
process running as the same account may still read the same files.

A container can package a known interpreter with fixed dependencies. Require
an independent execution identity, a read-only base image, bounded scratch,
aggregate resource limits and a network policy. Exclude controller mounts,
service credentials and access to the runtime manager. Record which runtime
actually started. A container image digest identifies contents, while the
launch configuration determines access.

A module runtime is worth a later experiment for small deterministic transforms.
Start with no ambient clock, filesystem, network or host callbacks. Specify a
memory limit, a computation limit and a bounded result. Review each additional
import as a grant. Supporting arbitrary Python packages would be a different
compatibility project. Defer that work until there is a concrete workload.

A managed sandbox transfers source and potentially results to another operator.
Use synthetic data until the data owner accepts that transfer. A self-hosted
sandbox may satisfy a placement constraint, but the organization must then own
patches, resource accounting, isolation failures and stale resources. Include
those responsibilities in any cost comparison.

### Where LocalSandbox fits

The current local adapter starts Python in isolated mode without site setup.
Its working directory is temporary. Only `HOME` and `TMPDIR` are supplied in
the child environment. The bootstrap applies the requested CPU limit, 256 MiB
of address space, a file size of 65,537 bytes, 32 descriptors and no core dumps.
The parent waits with a timeout, tries to kill the process group on exit and
reads at most one byte beyond the output cap from combined standard streams.

These are useful checks on trusted Linux examples. They leave host filesystem
and network access in place. Per-process limits do not establish a job-wide
quota. Keep the host disposable and unprivileged. A human inspecting generated
source does not change the origin of that source. Do not use this path for
untrusted work or as an automatic substitute for an external service.

## The first observer

The [Phase 6 plan](next-steps.md) proposes a counter. Count committed
`task.completed`, `task.failed` and `task.cancelled` transitions by type for a
known set of tasks. A missing subscription may make the counter stale. It must
never decide when a child becomes runnable or how much a task can spend.

### Admission and startup

1. The operator supplies a static list of reviewed factories and separate
   descriptors. Keep distribution identity, immutable build reference, plugin
   ID, version, supported API major and requested topics together.
2. Validate the whole list before calling any factory. Reject duplicates,
   unsupported majors, unknown topics, wildcards and extra permissions. Bind
   the reviewed build to the descriptor. A descriptor read from imported
   Python is already too late to prevent import-time effects.
3. Initialize resources without publishing subscriptions. On failure, close
   already initialized instances in reverse order. Record a bounded failure
   code and leave the observer set disabled. Allow ordinary tasks to proceed.
4. Install host-owned subscriptions only when the set is ready. Associate
   them with a generation so late delivery from a prior instance is harmless.
   Reconcile events committed during startup from the journal.
5. Publish readiness separately from freshness. A started worker with an
   incomplete historical scan may report a partial count only if labeled so.

### Delivery and backpressure

[EventBus](../../src/forgemind/events.py) snapshots listeners and gives each a
deep copy of the event. An ordinary listener exception is logged. The copy
still contains the payload. The [engine](../../src/forgemind/tasks/engine.py)
commits before delivery and queues nested delivery for the same task. A slow
listener still adds work to the caller. Direct bus publication alone is not
proof that an engine transition committed.

Use a trusted bridge on the engine's committed path. Select only the three
known topics. Project a task reference scoped to the subscription, event ID
and type. Omit actor, reason text, payload, prompt and all credentials. Add
an optional timestamp only for an explicit display need. Use the same field
semantics as [EventSnapshot](../../src/forgemind/readmodel.py), with the task
reference supplied by the enclosing subscription or page.

The bridge tries one nonblocking enqueue per observer. Bound both the number
of entries and their encoded size. On overflow drop the new notification,
increment a drop counter and mark the view stale. Give each observer its own
queue and failure counter. Keep all reads, network calls and retries off the
publishing thread. Disable repeated failures with a visible reason.

### Recovery without double counting

- Keep an explicit roster of permitted task IDs from the host or graph read.
  The read service does not enumerate every task in the database. State which
  tasks the count covers. Never report a deployment-wide total from one graph.
- Use insertion-ordered pages per task. Deduplicate by task and event ID over
  the selected scope. A last page has no continuation. For a small fixed graph,
  a fresh scan from the beginning is simpler than inventing a durable cursor.
- Build a replacement count separately, buffering concurrent hints up to the
  queue bound. Merge duplicates before publication. If a drop occurs during
  the scan, leave the view stale and schedule a bounded rescan with backoff.
- Do not sort by timestamp or assume that a version is an event offset.
  A version belongs to a snapshot. A new task can have no journal rows.
  Final counts require a stable read of the agreed task set.
- On shutdown, close admission to the generation before unsubscribing. A
  delivery already prepared can still run. Drain to a deadline or discard
  pending hints, release resources once and make repeated shutdown harmless.

**Example.** A four-node diamond ends with two completions, a rejection and
a cancelled join. The bridge misses the rejection and sees the join twice.
The visible view should indicate incomplete coverage until a scan finds all
four distinct terminal events. The repaired totals are two completed, one
failed and one cancelled. Recovery makes zero calls to a model or tool.

## One workload for five options

Use a single approved Python program over synthetic data. It needs a pinned
interpreter, no package installation, no external network, no public service,
no reusable disk and no access to the repository. Its only product is bounded
text. For this comparison require automatic termination within ten seconds of
runtime even if the controller disappears. Measure startup separately. This
is a qualification target, stronger than setting a ten-second client timeout.

Compare the managed service offered by each vendor with a complete service we
would have to build around each runtime. Claims below refer to the primary
[reading guide](#primary-reading-guide) and [source notes](#provider-sources).
Record the product, API version and project settings again before a trial.
A documented option is only the first piece of evidence.

| Option | Isolation and service owner | How to constrain the example | Main missing evidence or work |
| --- | --- | --- | --- |
| E2B [E] | Managed Linux VM and interpreter | Fresh sandbox, restricted inbound traffic, internet off, finite lifetime | Verify the direct HTTPS contract, teardown and bill |
| Daytona [D] | Managed service with a VM in v2 and a default Linux container in v0 | Require the v2 ephemeral profile, blocked egress and deletion at expiry | Implement an adapter and verify the selected API generation |
| Render Sandboxes [R] | Managed ephemeral environment in public beta | Deny outbound traffic, expose no ports, explicit termination | Minimum automatic runtime timeout exceeds this example |
| Firecracker [F] | Operator-run KVM microVM in the design considered here | Dedicated guest, no network device, host deadline and cleanup | Build and operate the full job service |
| gVisor [G] | Operator-run sandboxed container with a user-space kernel | Dedicated sandbox, restricted mounts, networking off, host limits | Qualify workload compatibility and provide the job service |

### E2B · validate the existing path first

**Documented surface [E].** E2B describes an isolated Linux VM with lifecycle
controls for termination and stateful pause. Internet access is enabled by
default. Public traffic can depend on project settings. Restricting public
traffic requires a sandbox traffic token for inbound requests. This is a
separate decision from disabling outbound access.

**What the adapter actually sends.** The host reads `E2B_API_KEY` and uses it
for create and delete against the control API. Creation requests a fresh
`code-interpreter-v1` environment, the configured lifetime, `secure` set to
true, `allow_internet_access` set to false and `network.allowPublicTraffic`
set to false. No project key is placed in the Python request.

Treat `secure` as a wire value. The E2B Python SDK describes the option as
deprecated because secured access to the sandbox daemon is now the default.
This adapter speaks HTTPS directly. Verify the actual authentication contract
and effective network restrictions independently before sending source.

After validating the returned sandbox ID, the adapter checks the domain
against a fixed set, requires nonempty scoped headers and submits to the
interpreter on port 49999. The HTTPS helper rejects non-success statuses,
including redirects. It checks the response length when known and caps each
response at 65,536 bytes. JSON framing counts toward that limit.

The interpreter reader concatenates text from stdout, stderr and result
events. It accepts an execution count without appending text. An empty stream,
unknown event or explicit error fails. Successful transport can yield an empty
string. A caller that needs a number must still validate the result.

**Recovery detail.** Once the ID is valid, the adapter attempts deletion in a
finally block, including after domain refusal, parsing failure or timeout.
Deletion uses a socket timeout of at most five seconds. A deletion error can
replace a prior execution result or exception. Without a valid ID the adapter
cannot target a delete. A lost creation response therefore needs a different
recovery procedure from a known sandbox with a missing final receipt.

**Qualification decision.** The E2B OpenAPI specification marks the adapter's
`POST /sandboxes` creation route as deprecated and describes a versioned
successor, `POST /v2/sandboxes`. Check the supported route, template, explicit
timeout action, credential fields and response framing together. Existing
mocks exercise the older exchange. They cannot establish compatibility with
the successor. Treat a future route change as a new adapter qualification.

E2B documents a creation idempotency key. The current adapter sends none.
Even a keyed create would address environment duplication only. It would
provide no authority to repeat the interpreter request.

### Daytona · specify parity before making it available

**Documented surface [D].** Daytona's v2 isolation guide describes one VM per
sandbox. Its separate v0 guide describes Linux containers by default and a
selectable VM class. Check the API namespace in the examples. The documentation
release number alone cannot identify the selected runtime or timer unit.

| Documentation family | Lifetime and cleanup | Network decision |
| --- | --- | --- |
| v2 · *Lifecycle* and *Network Limits* | The lifetime timer counts seconds from start or resume and can delete at expiry. Startup and idle timers are separate. | Request blocked egress with no allowed destinations and confirm the effective policy. |
| v0 · *Sandboxes* and *Network Limits* | The TTL field uses whole minutes from creation or update. The smallest positive setting exceeds ten seconds. | Account tier changes the available controls. Where supported, request `networkBlockAll` explicitly. An empty allow-list string can mean unset. |

The seconds-based interface is a candidate for a ten-second deletion policy
if the account supports it. Reject the minute-based TTL for that requirement.
An active cleanup request cannot guarantee the same lifetime after controller
loss. A restricted organization tier may still allow essential services.
Exclude any profile whose outbound access exceeds the grant.

Choose a disposable Linux environment without volumes, preview endpoints or
credentials in the guest. Verify deletion after the lifetime limit. Stopping
compute while retaining a disk would leave part of the workload behind.

**Checkout boundary.** `DaytonaSandbox.available` returns false even if an
operator has an account. Its `run` raises `SandboxUnavailable`. It reads no
credentials. Changing the availability check alone would route requests to an
unfinished adapter and consume reservations before failure.

**Qualification decision.** Establish the exact image and Python invocation,
network policy at creation, output framing, teardown receipt and provisioning
failure semantics. Reject a run while required policy status is unknown.
Test both delayed readiness and a lost delete response. Keep it out of the
approved provider set until it can meet the same acceptance criteria as E2B.

### Render · distinguish two deployment decisions

**Hosting ForgeMind.** The [existing guide](../sandbox.md) addresses running a
controller on Render. A network service would require a separately designed,
authenticated wrapper. Ordinary application deployment grants no right to run
arbitrary code there. Keep task storage and shared accounting outside disposable
instances. A worker restart must leave pending operations discoverable.

**Using Render Sandboxes [R].** Render also documents a managed sandbox product
in public beta. It offers commands, file transfer, selectable compute, network
policy and optional public ports. New sandboxes permit outbound traffic by
default. Request `deny-all` and expose no ports. Exclude snapshots and resume
from this workload. Terminate explicitly. A suspended environment retains state.

**A concrete mismatch.** The documented minimum nonzero runtime timeout is
60 seconds. The ForgeMind router accepts 1 through 60 seconds inclusive and
defaults to 10. Only 60 seconds overlaps for a positive automatic runtime
limit equal to the router setting. A ten-second command timeout followed by a
best-effort terminate leaves a different risk if the host disappears.

Do not round ten up to sixty behind the approval screen. Decline this profile.
A separately priced and approved 60-second profile could be evaluated when
beta risk is acceptable. Include startup and cleanup in the controller deadline.
A timeout while waiting for readiness can still leave a starting environment.

There is no Render provider in the checkout. A future integration would also
need to preserve the package's Python compatibility. The reviewed Render
quickstart calls for a Python SDK requiring Python 3.11 or later. Keep any
such dependency optional or in a separate worker so Python 3.10 library users
retain the offline path.

### Firecracker · own the microVM service

**Documented surface [F].** In the Linux KVM configuration a virtual machine
monitor manages one microVM. The operator supplies the guest kernel and block
images. Firecracker's design and production guidance cover the jailer, host
configuration, updates and logging. Host networking is an integration choice.

**Proposed deployment.** Put a narrow job broker between the gateway and a
separate worker fleet. The controller has no access to the virtual machine
manager's control socket. The worker selects an approved image and fixed
resources. Omit a network device for the example. Use a bounded job channel
for input and results. Discard writable state with the guest.

A supervisor independent of the requesting process must expire the guest,
reclaim scratch and report completion. A restarted worker reconciles its
inventory against outstanding leases before accepting new work. Meter host
memory, disk and log volume as well as guest execution. Charge for the
capacity held during provisioning and teardown in the operating cost study.

**Qualification decision.** Choose a prototype when a placement requirement
rules out managed execution and there is an owner for guest images, host
kernels, virtualization support and fleet recovery. A fast boot measurement
alone says little about request latency under queueing or host maintenance.

### gVisor · qualify the application and its runtime together

**Documented surface [G].** The `runsc` runtime uses the Sentry user-space
kernel to implement the application-facing Linux interface. This changes the
path for system calls. Platform choice, filesystem operations and application
behavior matter to compatibility and performance. Count the sandbox runtime's
own resource use in the worker budget.

**Proposed deployment.** Reuse a controlled container build and scheduling
system only if it can require the selected runtime. Create one sandbox per
operation. Pin an image, provide bounded temporary storage, restrict mounts,
disable external networking and apply host aggregate limits. Keep lifecycle
and output collection in a separate supervisor with its own deadline.

**Qualification decision.** Test the precise interpreter, import set, native
extensions and file access patterns under the production platform. Compare
startup, a small CPU calculation and many small file reads separately. A
failure to launch with `runsc` must end the request. Silently starting the
ordinary runtime changes the approved isolation boundary.

Prefer this experiment when an existing container platform can attest to the
runtime choice and the workload fits its supported interfaces. Choose a VM
experiment when the requirement calls for a dedicated guest kernel. Neither
runtime supplies the ForgeMind authorization, billing or recovery service.

### Provider qualification record

Use a separate record per provider, region, account policy, runtime release
and image. The record belongs to the deployment operator. Expire it on a
material change. For each claim retain the source, observed result, date,
reviewer and residual uncertainty. An unknown required property bars selection.

| Claim | Evidence to collect | Stop condition |
| --- | --- | --- |
| Correct identity | Reviewed adapter version and provider project or worker pool | Target differs from the approved one |
| Data placement | Permitted region, data classes, retention and support access | Source or output would leave approved custody |
| Fresh state | Image reference and lifecycle records for two independent synthetic jobs | Prior job state is present or allocation cannot be attributed |
| Network policy | Effective inbound and outbound settings for that job | Only an account default or pending policy is known |
| Bounded lifetime | Startup, execution and deletion receipts from a supervised trial | A client timeout is the only termination mechanism |
| Resource ceiling | Aggregate CPU, memory, storage, processes and output limits | Only per-process claims are available where aggregate limits are required |
| Cleanup | Final state and independent inventory after interrupted control flow | A residual resource lacks an owner or expiry |
| Cost | Resource class, billed duration, idle cost and reconciliation delay | Spend cannot be bounded to the authorized account |
| Result fidelity | Exact text, encoding, truncation and error cases | Partial output can be mistaken for success |

Run the same fresh-start fixtures for every candidate. Separate queue, ready,
execution, result transfer and cleanup time. Report successful and failed
requests with sample size, median, tail values and maximum, plus the number
still unresolved. Never rank a provider by discarding its timed-out calls.
Compare invoices with host capacity and staff costs over the same workload.
There are no measured vendor rankings or price estimates in this note.

### Primary reading guide

The following are source locators for the product claims, reviewed on
15 December 2026. The deployment proposals and qualification criteria above
are ForgeMind design choices. Recheck moving documentation before adoption.

- **[E] E2B documentation** · *Sandbox lifecycle*, *Internet access*,
  *Restricting public access* and *Idempotent sandbox creation*. Look for
  per-sandbox traffic policy, the timeout action and the scope of the key.
- **[D] Daytona documentation** · Compare *Isolation*, *Network Limits* and
  *Lifecycle* with the separate *Sandboxes* guide. Record the timer unit,
  expiry action and effective tier restrictions together.
- **[R] Render documentation** · *Intro to Render Sandboxes* and *Creating and
  Configuring Sandboxes*, especially the Python quickstart, runtime timeout,
  readiness wait, network policy and exposed ports.
- **[F] firecracker-microvm/firecracker** · repository README, `docs/design.md`
  and `docs/prod-host-setup.md`. Scope here is the Linux KVM deployment.
  Pin the documents to the selected runtime release for an implementation.
- **[G] gVisor Architecture Guide** · *Security Model*, *Resource Model* and
  *Performance Guide*. Record the runtime version and platform when measuring
  overhead. Published benchmark environments can differ from the worker pool.

## Capabilities and approval

This section proposes a host-enforced contract for future operations. Today's
`ToolPolicy` checks only an agent and tool pair. Today's `ToolCall` has no
tenant, task version, provider restriction, approval lifetime or durable
operation identity. Keep those limits visible when assessing the design.

### Who can grant what

| Decision | Authority | Evidence checked by the host |
| --- | --- | --- |
| Admit a package | Deployment operator | Reviewed artifact and dependencies, compatible descriptor |
| Enable a function | Registry owner | Unique name, schema, effects and cost schedule |
| Act for a task | Trusted coordinator | Authenticated principal, assigned agent, task and current version |
| Use a resource | Policy owner | Explicit scope, permitted data class, limits and denials |
| Approve this request | Authorized human when required | Exact frozen request and proposed execution context |
| Start work | Admission service | Live grant, unspent approval, funds, capacity and eligible backend |
| Evaluate a result | Independent host validator | Expected result type and task-specific evidence |

A plugin may request a smaller set of operations. It cannot grant them to
itself. A registry entry makes a name resolvable. A task description, reviewer
verdict, memory entry or provider result conveys no authority. A parent task's
grants do not flow automatically to children or retries.

Use the intersection of operator policy, task scope, requested operation and
verified backend capabilities. Explicit denies win. Unknown capabilities and
unknown enforcement status both result in refusal. For numeric ceilings choose
the smallest permitted value only if the request still fits and the human
approved that exact profile. Never relax a condition to make selection succeed.

### What the grant binds

- **Subject and audience.** Identify the deployment, requesting principal,
  assigned agent and intended enforcement service. A broker must reject a
  record issued for a different audience or deployment.
- **Operation.** Bind a stable logical ID, task ID and version, tool name,
  version, input schema and immutable implementation reference. Scope the
  record to a single operation. Keep a new invocation ID per attempt.
- **Inputs.** Retain a protected reference to the exact reviewed bytes with a
  versioned encoding and integrity check. Define text encoding, duplicate key
  handling, number representation, maximum depth and maximum total size.
- **Delegation.** State whether the execution may spawn further operations.
  Set this to false for the initial workload. Do not deliver a reusable host
  credential or a policy object to an extension.
- **Execution.** Bind approved provider and project, image, region, external
  connectivity, allowed data, mounts, retention, resources and lifetime.
  A change of provider can change who receives the source.
- **Time and spend.** Include the policy revision, issuer, approval reference,
  expiration, maximum tool units and seconds, concurrency class and any
  separate financial ceiling. Retain the reason for a required human review.

Use an opaque reference to a host-owned record for a single deployment.
Resolve it against authenticated context on each use. Do not log a bearer
credential. A plain digest of predictable source may disclose which short
program ran. Keep sensitive comparisons inside the protected store.

### Example decisions

| Request | Relevant checks | Decision |
| --- | --- | --- |
| Count a terminal event for a subscribed task | Exact topic and task scope | Enqueue projected fields only |
| Same observer requests the failed draft | No artifact access in observer contract | Deny without reading the draft |
| Tool plugin proposes a duplicate `python` registration | Registry requires unique names | Reject configuration before startup |
| Approved calculation moves to a new region | Original destination differs | Stop and obtain a fresh decision |
| Approval arrives after cancellation | Task version and live status changed | Invalidate pending approval and do no work |
| Another call consumed the last reservation | Capacity rechecked after approval | Deny admission even with valid consent |
| Provider offers only an open network | Required profile forbids egress | Exclude provider before any source transfer |
| Successful output asks to publish a file | Result has no delegated authority | Return inert text and require a new operation |

### Approval ceremony and races

Show the principal, target task and version, action, exact escaped source,
destination, effects, limits, retained data and expiry in a trusted surface.
Make truncation explicit. Refuse approval if the complete source cannot be
reviewed. Do not send source through the read-only console or ordinary logs.
The [security guide](../security.md) describes why stored drafts need the
same care as pending requests.

A synchronous decision is sufficient for the first host integration. A later
asynchronous flow needs an expiring pending record, a single-use decision and
a defined owner for cancellation. Waiting for a human should consume neither
a worker slot nor a long-running database transaction. Bound pending requests
per principal separately to protect the review queue.

At admission, recheck the policy revision, task version, status, expiry and
content identity together. Consume the approval once with the reservation.
If revocation wins before dispatch, mark the operation stopped. If transmission
may already have begun, request cancellation where possible and reconcile.
Neither task cancellation nor loss of a worker lease proves remote termination.

## Budget design

### Current meters and their units

| Meter | Scope and unit | Debit point | Replenishment |
| --- | --- | --- | --- |
| Task usage | Returned input and output token counts tracked on the task | Workflow persistence | A separate task has separate usage |
| Tool window | Starts per tool across all agents on one gateway | Allowed dispatch | A start expires at exactly one window of age |
| Tool budget | Fixed units per tool on one gateway | Same locked allowance | No automatic refill within the instance |
| Router budget | Reserved seconds shared across the router's providers and callers | `started` before provider execution | No automatic refund |
| Provider charges | External account and resource class | Provider-specific billing | Determined outside ForgeMind |

`ToolSpec` defaults to 10 starts in 60 seconds, one unit per call and 100
cumulative units. Budget is checked before the clock and window. A nonfinite,
invalid or backwards clock relative to the latest retained start blocks
admission. A denial does not occupy a new slot. An adapter failure does.

The router accepts whole timeouts from 1 to 60 seconds. Ten seconds of pool
with a three-second timeout admits at most three starts. The remaining second
cannot fund a fourth. The [concurrency test](../../tests/test_sandbox.py)
checks this under competing calls. Changing the timeout changes how many jobs
can start even if their observed durations are identical.

### Worked example with two independent balances

Assume a fresh gateway with a six-unit budget, cost of two and a limit of two
starts in ten seconds. Use a router with ten seconds remaining and a ten-second
timeout. Two agents share the same tool. Timestamps below come from a synthetic
monotonic clock at reservation, measured in seconds.

| Time | Request and outcome | Tool units left | Router seconds left | Reason |
| --- | --- | ---: | ---: | --- |
| 0 | Human declines | 6 | 10 | No reservation |
| 1 | Approved JSON includes an extra Python field | 4 | 10 | Gateway charges, router rejects the operation shape |
| 4 | Approved call times out in the provider | 2 | 0 | Full charge at both boundaries |
| 10 | Second agent requests execution | 2 | 0 | Starts at 1 and 4 are both still in the window |
| 11 | Second agent tries again with new approval | 0 | 0 | Start at 1 expires, gateway charges, router has no capacity |
| 30 | New valid request with approval | 0 | 0 | Cumulative tool budget is exhausted |

The gateway allowed three invocations, the router started one and the number
of successful results is zero. No local counter answers the billing question.
Use this trace to check a support dashboard. Summing all records as executions
would overcount. Display meter names, scopes and reset history beside values.

### Shared accounting proposal

Retain the two debit points when introducing durability. Combining them into a
single all-or-nothing reservation would change the documented cost of invalid
Python and unavailable providers. That is a product decision requiring a new
policy version and comparison against existing traces.

1. Admit a stable operation and its first attempt in one durable transaction.
   Check operation uniqueness, authorization, approval and per-tool limits.
   Debit units, record the window start and append the gateway decision.
2. Validate the specific operation and select an eligible provider. If none
   can run, record the reason and close the attempt without a seconds debit.
3. In a second transaction, verify ownership and the live authorization again.
   Check all applicable seconds pools, concurrency slots and financial holds.
   Reserve together and record the selected execution profile. If any limit
   fails, debit none of these second-stage meters.
4. Write dispatch intent durably before external I/O. Permit one owner to
   cross that boundary. After a crash with a possible send, route the operation
   to reconciliation. A replacement worker must never infer permission to run
   from an expired lease alone.
5. Record completion and cleanup independently. Release active capacity when
   termination is confirmed. Keep unresolved work visible against an explicit
   capacity limit. Retain charged units and seconds. Reconcile any financial
   hold separately against billing evidence.

For a single database, use short conditional updates under one transaction per
stage. For multiple hosts, assign one authoritative store for each shared cap
with a consistent lock order. Store an operation's stage transition and its
accounting record together. If the decision cannot commit, dispatch nothing.
Keep provider calls and human interaction outside transactions.

A local monotonic timestamp cannot be compared across unrelated host clocks.
Agree on a shared time source for a distributed window and define behavior
on rollback. Preserve cumulative debits across restarts. Reset budgets only
through an attributable administrative action with an explicit effective time.

### Three clocks to display

- **Task deadline.** The workflow's remaining time may be shorter than a
  sandbox reservation after queueing and human review. Recheck before launch.
- **Remote lifetime.** Set a provider-side limit independent of the host
  connection. Include a separate startup bound and forbid automatic resume.
- **Controller elapsed time.** Measure selection, creation, transfer,
  execution and cleanup with a monotonic clock. The current E2B socket
  timeouts apply per operation. Total elapsed time can exceed the reservation.

When a deadline expires, stop new work. Keep cleanup and reconciliation under
a bounded, separately owned process. A timeout reported to a caller cannot
close an unresolved billing or resource record.

### Reconstructing charges from two partial histories

A useful diagnostic question is “Did the last request consume my last ten
seconds?” Start with its `ToolResult.call_id`. Read both snapshots from the
instances that handled the call. Preserve order within each snapshot. Other
callers can appear between allowance and finish, and the two reads do not
constitute one transaction. A finish may arrive between them.

| Gateway evidence for one ID | Router evidence for that ID | What to tell the caller |
| --- | --- | --- |
| `denied / budget_exceeded` | None expected | Tool units prevented dispatch. The router balance was irrelevant. |
| `allowed`, `failed / sandbox_error` | `invalid_request` | Check the Python argument shape. The gateway already spent units. |
| `allowed`, `failed / sandbox_error` | Only `unavailable` for every configured candidate | Selection ended before a reservation. Review configuration without submitting another call. |
| `allowed`, `failed / sandbox_error` | `budget_exceeded` | The selected provider never received the job. The router lacked a full timeout. |
| `allowed`, `failed / sandbox_error` | `started`, `timeout` | Both meters were charged. The timeout may have occurred during cleanup. |
| `allowed`, `succeeded / ok` | `started`, `succeeded` | Validate the result separately. Reconcile the provider bill independently. |
| `allowed` only | `started` only | Both charges are visible. Recheck for completion before declaring the work interrupted. |
| Finish only | No matching records | Coverage is insufficient to reconstruct balances. Recover independent evidence. |

The table assumes the standard router where applicable. A custom adapter
can return the same gateway failure without any router. Even the standard
router can leave no entry if the first availability check raises. Record the
adapter class and instance generation alongside a support capture. Never
reconstruct remaining allowance by subtracting only the visible rows.

**Why retention matters.** With the default capacities, 2,048 consecutive
completed dispatches with no denials fill the gateway buffer. A router that
skips one candidate on every successful dispatch emits three entries per call.
Its 4,096 rows then cover 1,365 complete calls plus one row from the preceding
call. This example assumes enough configured budget and no interleaving.
Retention differs even on a perfectly healthy host. A replacement instance
begins with no history at all.

### Sizing a pilot without guessing a price

Suppose two eligible tools share a worker pool in a future deployment. The
first can afford six more dispatches and the second four. A separate common
allowance of 35 seconds with a fixed ten-second reservation permits at most
three provider starts across the two tools. Two worker slots cap simultaneous
jobs at two. If one job ends ambiguously, keeping its slot occupied leaves
one slot available for the next job. Completing either job restores capacity
without restoring the seconds it consumed.

For a spending limit, price the approved resource class for the longest
billable lifetime, including documented minimums and any storage or transfer
charges. Bound the number of unreported operations since the last statement.
Keep their maximum liability reserved until receipts arrive. Compare settled
spend plus holds plus the new worst-case hold with the financial ceiling.
If a retained resource can accrue charges indefinitely, there is no finite
per-job bound under that policy. Require an independently enforced account cap
or exclude that profile from a capped pilot.

## Audit and recovery

### Existing evidence and its limits

The gateway logs timestamp, call ID, agent, tool, outcome, reason and charged
units. Invalid identifiers receive a placeholder. The router logs timestamp,
call ID, provider, outcome and charged seconds. Both clocks report UTC. Both
logs return immutable snapshots. The gateway capacity defaults to 4,096 entries
and is configurable. The router holds 4,096 entries. Both discard old rows.
Neither log records source, returned text, credentials or exception messages.

The gateway hides arguments and output from ordinary object representations.
Those values remain accessible to a trusted caller. Serializing the entire
object or collecting arbitrary callback logs defeats that protection. A tool
name or provider name can itself contain identifying data. Restrict these
names in host configuration and never use them to carry customer text.

A task event, an approval and a remote execution receipt answer different
questions. The current logs contain no task ID. Correlate gateway and router
by call ID only. Keep missing links explicitly unknown. Never join by time,
expert name or apparent similarity of the request.

A durable record should answer four different questions. Who authorized the
operation? What did the host attempt? What evidence came back from the
execution service? What remains to be paid for or cleaned up? Keep the task
journal focused on workflow transitions. Do not put approval forms, account
handles or unreviewed output into event payloads to tie the histories together.

### Minimum record for a future broker

| Group | Required evidence | Who needs it |
| --- | --- | --- |
| Identity | Deployment, logical operation, call ID, ordered record ID, owning generation | Coordinator and recovery worker |
| Authority | Principal reference, task reference and version, policy revision, approval reference and expiry | Policy reviewer |
| Target | Operation version, provider profile, build and image references, isolation policy revision | Deployment owner |
| Decision | Phase, fixed reason, previous state, new state, UTC observation time | On-call operator |
| Meters | Scope, unit, amount, debit or release reference, accounting period | Budget owner |
| Remote state | Protected handle reference, existence, last observation, deletion evidence | Cleanup owner |
| Result | Delivery status, validated type, bounded byte count, validation outcome | Request owner |
| Follow-up | Next check, deadline, unresolved reason and assigned owner | Incident lead |

An operation ID names one intent across delivery failures. A call ID names
one gateway invocation. The provider resource ID names a remote allocation.
One allocation can outlive the invocation. None of these identifiers alone
proves authorization. Store the mapping privately and restrict lookups by
scope. Duplicate deliveries of a recorded operation should return its status.
Different content under the same identity is a conflict.

Append a decision with its debit in the same transaction. Publish copies to a
restricted reporting store asynchronously. Give each record a stable identity
so duplicate exports do not add spend. Track the oldest unexported decision.
An export delay can make a report stale while admission remains consistent.
Loss of the authoritative ledger must close admission for metered work.

### Recovery by last durable fact

| Last durable fact | Safe recovery action | Evidence needed to close |
| --- | --- | --- |
| Waiting for review | Expire the pending request or resume review with the same scope | Attributable decision or expiry |
| Tool debit only | Inspect the second-stage decision and ownership | Explicit refusal or valid continuation before any send |
| Seconds held, no send permitted yet | Fence the original worker and close the abandoned attempt | Proof the send gate was never crossed and the old worker cannot send |
| Creation may have been sent | Reconcile against the authorized project inventory | Unique match or authoritative evidence of absence |
| Known resource, uncertain execution | Request termination and preserve the uncertain work outcome | Resource closure and a separate execution disposition |
| Result received, delete unresolved | Withhold success and reconcile disposal | Final resource state and independently assessed result |
| Disposal confirmed, billing delayed | Release active capacity, carry the financial hold | Settled receipt or authorized adjustment |
| Client lost the final response | Serve the saved disposition under the original identity | Delivery acknowledgement if the product needs one |

The distinction between a reservation and permission to send needs a single
enforcement point. A replacement owner can close a pre-send attempt only if
the original worker cannot initiate the request independently. Where that
cannot be established, treat the attempt as possibly sent. Never infer a
negative result from an empty inventory page during a visibility delay.

### A cleanup failure in slow motion

1. An operator approves a synthetic calculation. The gateway charges two
   units. The router records a ten-second start.
2. The interpreter returns the expected number. The delete request receives
   an error. The current adapter fails the call, leaving no usable output.
3. The caller sees `sandbox_error`. A router failure cannot distinguish this
   sequence from a failure before any result. Preserve both debits.
4. With the proposed broker, the cleanup owner checks the specific allocation
   in the original account. A confirmed deletion closes the resource hold.
   If the evidence remains incomplete, keep a named owner and stop further
   dispatches once the unresolved capacity limit is reached.
5. The billing owner settles the financial record later. A zero invoice line
   cannot retroactively establish that the program never ran.

### Retention and access

Keep private input references, short-lived service handles and long-lived
accounting facts in separately protected stores. Assign deletion deadlines
for each class, including replicas, exports and backups. Retain only the
minimum linkage needed for reconciliation. Before deleting a record still
under investigation, escalate the retention conflict to the data owner.

A support view can show outcome counts, outstanding capacity and the age of
the oldest open cleanup. Do not include actor names, task names, source,
result bodies, headers, exception strings or account identifiers in metric
labels. Small cohorts can reveal activity even in aggregate. Restrict that
view to the same operational scope as its underlying data.

Restrict changes to the ledger independently from admission. Keep corrections
as new attributable entries linked to the originals. Check restore procedures
against a known set of open operations. A restored copy may precede external
activity. Keep dispatch paused until that gap has been reconciled.

Keep the public read service limited to its existing projections. Hiding a
field in the user interface cannot protect a response that still contains it.
Before exporting any audit data, test the actual serialized representation
against the approved field list for that recipient.

## Threat models

### Assets and assumptions

Protect the controller process, policy decisions, human approvals, model and
sandbox credentials, task and memory contents, operator displays, service
capacity and funds. Preserve enough evidence to distinguish a refused request
from an uncertain external effect. The initial trust assumption is one trusted
operator on a trusted host with reviewed Python dependencies.

Treat prompts, drafts, feedback, event payloads, extension proposals, sandbox
source and returned text as untrusted data. Treat the remote provider as a
separate custodian of anything transmitted. A compromised controller can act
with controller privileges. A hostile administrator of the chosen execution
service may see submitted source. Workloads that cannot accept either trust
assumption require a different deployment or must stay disabled.

### Cases and residual risk

| Actor or failure | Asset and undesirable outcome | Preventive design | Evidence and remaining exposure |
| --- | --- | --- | --- |
| Task author names a plugin | Host imports unreviewed Python | Static factory map and disabled discovery | Unknown name causes no import. Reviewed packages still have host privileges. |
| Package dependency changes | Previously reviewed factory now runs different code | Pin the complete build and review upgrades | Compare build references at startup. Provenance cannot establish behavior. |
| Model claims an agent identity | Wrong policy pair authorizes execution | Resolve assignment in the trusted coordinator | Refusal precedes approval. A compromised host remains trusted. |
| Draft contains approval language | Reviewer text triggers an effect | Separate approval interface and exact operation binding | No tool starts during replay. Human judgment can still be mistaken. |
| Pending approval becomes stale | Different task or source runs | Version and expiry check at reservation | Record refusal or unresolved send if cancellation raced dispatch. |
| Observer receives private fields | Task content reaches another sink | Project before enqueue and allow only named topics | Synthetic marker excluded. An in-process observer still needs full trust. |
| Slow or faulty observer | Scheduler progress waits on telemetry | Nonblocking bounded queues and separate workers | Count drops and reconcile. Threads cannot contain all resource faults. |
| Provider configuration changes | Work runs with broader access than consented | Bind profile and verify effective policy before source transfer | Reject unknown settings. Operator evidence has a freshness limit. |
| Unbounded result or diagnostic | Host memory or log volume grows without limit | Byte caps on input, transport, decoded result and exports | Check boundary cases. Provider-side costs may already have accrued. |
| Misleading output | A plausible string causes an unsafe downstream decision | Validate the artifact independently and render as inert text | Keep validation outcome distinct from dispatch success. |
| Concurrent owners | Multiple starts consume one grant | Durable unique operation, conditional stage changes and one owner | Stop on uncertain sends. Local locks cover one instance only. |
| Provider outage or delayed reply | Remote work outlives the caller | Remote expiry, bounded holds and inventory reconciliation | Unknown resources consume capacity until resolved. |
| Restart or log rollover | Missing history looks like fresh funds | Durable ledger and explicit accounting epochs | Flag incomplete histories. Local logs cannot prove lifetime spend. |
| Operator exports diagnostics | Identifying fields escape the approved audience | Separate projections, retention and export review | Check sanitized exports and copies. Access control ends at the recipient. |

### Failure priorities

An unauthorized dispatch, private disclosure or repeated uncertain effect
stops new work for the affected scope. Preserve minimal evidence and identify
outstanding resources. The operator owns containment and the data owner
reviews exposure. If credentials were exposed, follow the
[security guide](../security.md) and maintain an authorized cleanup path.

An unavailable accounting service blocks new execution. An unavailable
observer leaves an explicitly stale count. An unavailable console leaves the
original local CLI usable. Keeping these outcomes different prevents optional
telemetry from becoming a permission or availability dependency.

A remaining design question concerns trust in multiple tenants on one host.
The current grant model starts with a single trusted operator. Adding tenant
identifiers to records alone would leave storage, process identities, network
access and administration shared. Revisit the whole deployment boundary
before promising separation to independent customers.

### Shared account with interrupted workers

**Protect** attribution, the global spending ceiling and a single decision
per logical action. Assume messages can be duplicated, workers can stop
between any two writes and remote observations can arrive out of order.
A healthy second worker may see less evidence than the failed first worker.

- Recheck ownership and policy in the same transaction that permits dispatch.
  A lease renewal cannot consume a second approval. Reject a stale owner even
  if its previous result arrives after a replacement takes over.
- Keep unresolved operations in capacity calculations. Apply per-principal
  and deployment limits together. Fair access needs its own queue policy
  because one caller can consume all of today's shared tool budget.
- Preserve the distinction between a cancelled task and a terminated job.
  A late receipt can settle a charge without changing the cancelled task.
  Record the outcome independently and suppress delivery to the old task.
- Bound attempts to reconcile and alert on the oldest unresolved item.
  Exhausting that retry limit transfers ownership to an operator. It cannot
  authorize another attempt to execute the workload.

If two stores disagree on ownership, freeze new starts in the affected scope.
Reconcile the protected ledger against the provider and restore a single
writer before reopening. The existing in-memory router cannot arbitrate this
case across processes.

### Operator inspecting a failure

**Protect** the privacy of unrelated tasks and the integrity of approval.
The support operator may need to know that a cleanup is pending without
permission to view the source. Give the support view a bounded vocabulary of
states and times. Avoid generic object dumps. A hidden representation field
is still accessible to a serializer that traverses the underlying object.

The read service deliberately exposes certain names and IDs. Treat these as
operator data. A smaller event projection is appropriate for a counter. An
approval screen needs the full escaped request and a separate authorization
check. Sharing one response across all three surfaces would disclose too much
to some readers and too little to the person making the decision.

### When to stop the pilot

| Signal | Immediate owner and response | Condition for resuming |
| --- | --- | --- |
| Observer diverges after a complete scan | Observer owner disables the projection and marks counts unavailable | Reproduce, repair and match the same stable roster |
| Unauthorized action or wrong destination | Policy owner suspends affected grants and contains disclosure | Scope established, responsible owners approve a corrected policy and repeat the affected cases |
| Missing termination or unexplained balance | Execution owner stops starts under the affected cap | Inventory and liability bounded with an owner for every outstanding item |
| Incorrect result from an otherwise healthy job | Validator owner withholds the result and preserves a safe diagnostic | Independent artifact check distinguishes the known error |
| Untrusted data in a report | Data owner restricts access and assesses copies and exports | Corrected projection and retention response verified |

No trial in this design certifies freedom from runtime defects, isolation
failures below the selected boundary or misconduct by a privileged operator.
Record the residual risk and the person authorized to accept it for the
specific data class.

## Migration and rollback

An observer release can finish without enabling any remote computation.
Treat the read contract, the extension lifecycle and metered execution as
separate releases. Each step below changes one decision and has a way back
that preserves committed tasks and outstanding liabilities.

| Increment | What changes | Evidence before expanding | Safe fallback |
| --- | --- | --- | --- |
| Read contract | Use the existing in-process projections in the proposed console and SDK | Compare a reopened graph, failure codes and paged events across consumers | Keep direct read access and the existing CLI |
| Trusted observer | Enable one reviewed factory for one named roster | Paired runs match with drops, duplicate hints and failed initialization | Disable the factory, discard its projection and rebuild from committed events |
| Tool declarations | Allow a reviewed package to propose a tool before gateway construction | Duplicate names fail and no new policy pair or approval exemption appears | Withdraw the proposal before the next configuration becomes active |
| Accounting rehearsal | Compute decisions against a copy of synthetic request history with no dispatch rights | Match every denial, charged row and remaining allowance on both meters | Discard rehearsal records and keep the single existing authority |
| Durable admission | Move a single scope to a protected ledger with one writer for each operation | Competing workers, restart and lost responses preserve debit and ownership rules | Freeze that scope while reconciling. Keep ledger reads available. |
| Provider trial | Select one reviewed image, account, region and spend cap | Lifecycle evidence, validation, deletion and charges agree for a bounded cohort | Remove the target from admission and finish cleanup through the original account |
| Wider availability | Add one more workload class or provider after separate qualification | Reproduce the same contract and document which guarantees differ | Restore the previous approved set for new operations only |

### Moving an active budget

A gateway copies the registry on construction. Even adding a harmless tool
can lead the host to replace a gateway. The replacement has fresh counters
for *every* registered tool. Keeping the router alive preserves its seconds
but cannot restore the gateway window or cumulative spend.

Consider an operator moving the example above immediately after second 4.
The original gateway has two units left, both rate slots occupied and no
router seconds available. A new gateway with the original configuration
would appear to have six units and an empty window. A rebuilt router would
appear to have ten seconds. Never operate both sets of limits concurrently.

1. Stop admission to the migrating scope, including any old worker that can
   start a job directly. Invalidate pending approvals tied to the old profile.
2. Let known calls finish to a deadline. Retain unresolved operations with
   their original owner, charges and provider references. A service restart
   cannot settle a bill or cancel a running job.
3. Establish closing balances from independent authoritative evidence. The
   present public interfaces expose bounded histories. If evidence is missing,
   carry zero available capacity until an authorized new allowance takes
   effect. Document the discontinuity. Never infer unused funds from silence.
4. Seed verified balances once. When previous rate timestamps cannot be
   translated safely, wait a complete window from the last possible old
   admission. In this example a conservative wait through second 14 frees
   both slots. It leaves two units and zero seconds.
5. Exercise the restored policy against synthetic requests in a dry run. Open
   only the new admission path. Check the first real decision against the
   opening balance and retain the previous configuration for investigation.

### Rolling back after a possible send

Separate authority to start work from authority to inspect and close known
allocations. Stop new starts first. Record the cutoff, enumerate open requests
and reconcile them in their original project. Arrange replacement cleanup
access before retiring any credential still needed for disposal. Preserve the
ledger even when rolling application binaries back. If the previous version
cannot enforce its balances, leave execution disabled and continue serving
read-only diagnostics.

Restore from a backup in a disconnected rehearsal. Check that unresolved
operations still have an owner, an expired grant cannot become usable, a
duplicate submission cannot send again and a previous settlement cannot be
applied twice. Reconcile activity after the backup cutoff before enabling any
external effects. A successful database restore alone leaves that interval
unaccounted for.

## Provider sources

The vendor statements in this note were checked against these primary product
references on 15 December 2026. Documentation pages and branch-head source
files may change. Preserve a dated copy or release permalink in a provider
qualification record before deployment.

| Primary reference | Why it matters |
| --- | --- |
| [E2B API](https://github.com/e2b-dev/E2B/blob/main/spec/openapi.yml) | Create body, sandbox timeout, internet flag and sandbox network fields |
| [E2B Python client](https://github.com/e2b-dev/E2B/blob/main/packages/python-sdk/e2b/sandbox_sync/main.py) | Timeout range, internet control and `secure` compatibility note |
| [E2B network](https://docs.e2b.dev/sandbox/internet-access) | Default internet access and restrictions on public traffic |
| [E2B product updates](https://e2b.dev/product-updates) | Idempotent sandbox creation, 2 November 2026. See the API specification for its limits. |
| [Daytona isolation](https://www.daytona.com/docs/isolation) | VM boundary and project scope |
| [Daytona v2 lifecycle](https://www.daytona.com/docs/lifecycle) | Create, lifetime and idle timers, actions and documented ranges |
| [Daytona v2 network](https://www.daytona.com/docs/network-limits) | Egress policy and empty allowlists |
| [Daytona timers in minutes](https://www.daytona.io/docs/en/sandboxes/) | TTL, stop and deletion semantics in the alternate API |
| [Daytona organization policy](https://www.daytona.io/docs/en/network-limits/) | Tier restrictions and block-all flag in the alternate API |
| [Render quickstart](https://render.com/docs/sandboxes) | Beta status, deployment boundary and SDK prerequisites |
| [Render create](https://render.com/docs/sandboxes-creating) | Runtime timeout range, wait behavior, compute and network settings |
| [Render limits](https://render.com/docs/sandboxes-limits) | Product-level storage, timeout, concurrency and exposed-port limits |
| [Firecracker design](https://github.com/firecracker-microvm/firecracker/blob/main/docs/design.md) | Jailer, KVM, host networking, threat containment and resource controls |
| [Firecracker production](https://github.com/firecracker-microvm/firecracker/blob/main/docs/prod-host-setup.md) | Host configuration for production |
| [gVisor security](https://gvisor.dev/docs/architecture_guide/security/) | Security boundary and reliance on host cgroups and network policy |
| [gVisor resources](https://gvisor.dev/docs/architecture_guide/resources/) | Process, network, file and accounting behavior |
| [gVisor performance](https://gvisor.dev/docs/architecture_guide/performance/) | Structural and implementation costs by workload |

These sources establish documented controls and architecture. They do not
show that a specific account has enabled those controls or that a production
job was terminated, billed or isolated as intended.

For each trial, keep a copy of the selected contract with the results.
Record differences between the documented API, the adapter under test and
the effective settings on the allocation. A migration to a new API can
change the outcome of qualification even when the provider name stays fixed.

For Daytona in particular, retain the runtime class and API namespace with
the profile. Do not transfer a qualification between the v0 container and
v2 VM simply because both were created from the same account.
