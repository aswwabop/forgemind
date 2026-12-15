# Round 4 · Architecture comparison and decisions for Phases 2–6

> Historical snapshot. For implemented scope and open work, see the [roadmap](../roadmap.md).

**Recommendation.** Keep Muse as the unit of reviewed work. Schedule a fixed graph of Muse tasks, publish committed outcomes, and make the inputs to each worker explicit. A user should be able to answer three questions from one database. Why did this worker run? Which approved inputs did it see? How much of the remaining allowance did it consume?

This is a design review of the working tree and selected Python framework surfaces. The external references below are primary documentation, source modules and a paper. They describe mechanisms available in those surfaces. No framework was benchmarked, and a missing feature in a selected pattern does not imply an ecosystem-wide limitation. The [roadmap](../roadmap.md) is tentative. The [Phase 2 specification](phase2-design.md) and later recommendations here are proposals.

## Baseline and decision criteria

[Bootstrap](../../src/forgemind/bootstrap.py) shares a repository and a synchronous gateway. [Muse](../../src/forgemind/muse/controller.py) routes once, requests a draft, interprets a reviewer label, allows bounded revisions and summarizes with the worker model. [ExpertRegistry](../../src/forgemind/runtime/registry.py) counts substring matches, breaks positive ties by registration order and falls back to developer or the first worker. Registry entries are mutable. A revision sees the latest feedback and original prompt, with no automatic copy of the prior draft. An approval label alone cannot validate the artifact.

[TaskEngine](../../src/forgemind/tasks/engine.py) validates edges. [SQLite](../../src/forgemind/storage/sqlite.py) compares versions and commits a snapshot, event and optional record together. Creation produces no event. A failed task can retain a draft. Review usage is folded into task totals and summaries have no separate record. Neither an event scan nor the existence of output proves completion. [Muse accepts only created tasks](../interfaces.md). A crash after a provider call can leave both the outcome and the bill uncertain.

The comparison favors reproducible routing, inspectable failure, limited context exposure, explicit cost boundaries and the existing offline Python workflow. An application prioritizing conversational exploration, distributed execution or human pauses would weight these differently.

## What controls work?

| Surface | Scheduling and authority | Review and stopping | Extension point |
| --- | --- | --- | --- |
| ForgeMind today | Caller starts one task. Muse owns stage order. | One reviewer, exact label before the first colon, revisions, then summary. Unknown labels reject. | Structural protocols for controller, runtime, gateway, engine and repository. Registry is duck typed. |
| LangGraph · Graph API [L] | Nodes read state and emit updates. Static and conditional edges, dynamic sends and parallel super-steps support loops and joins. | Conditional edges can route evaluator feedback back to a generator. Interrupts allow external decisions. | Node functions, state schemas, per-key reducers, checkpointers and stores. |
| AutoGen · AgentChat [A] | Round-robin or selector teams choose speakers. Experimental GraphFlow also expresses parallel branches, joins and conditional cycles. | A critic can exchange messages with a writer until a termination condition fires. The application decides what constitutes acceptance. | Custom agents, message filters, selection rules and composable conditions. |
| CrewAI · Crews and Flows [C] | Sequential or manager-led crews organize roles. Flow starts, listeners, joins and routers coordinate methods around state. | Task guardrails can return feedback for another attempt. Manager delegation and validation are separate choices. | Task functions, structured outputs, tools, flow methods and listeners. |
| OpenAI Agents SDK · Runner [O] | A model turn can finish, invoke tools or hand control to another agent. Calling a specialist as a tool keeps the manager in charge. | Output guardrails can stop a run. Tool approvals can pause it. A draft/revise policy belongs in orchestration. | Function tools, handoff filters, hooks, session implementations and trace processors. |
| MetaGPT · Team and SOP pattern [M] | A team advances an environment in rounds. Roles observe relevant messages and perform actions according to a procedure. | Structured intermediate work enables specialist review, testing and correction at chosen stages. | Roles, watched action types, actions and artifact formats. |
| CAMEL · Workforce [W] | A coordinator and task agent can decompose and assign work. Pipeline mode can follow predefined dependencies. | Quality checks and failure strategies can retry or change the plan. Pipeline recovery can forward a failed dependency's error. | Worker types, coordinator configuration, failure handling and callbacks. |

## What survives and what is bounded?

| Surface | Context and memory | Persistence and recovery unit | Budget mechanism and remaining risk |
| --- | --- | --- | --- |
| ForgeMind today | Task-local prompt, draft and feedback. No cross-task retrieval. | Task snapshots and records survive file reopen. No stage restart. | Task-wide attempts, revisions, monotonic deadline and reported input plus output. A synchronous call can cross a limit. |
| LangGraph [L] | Thread state plus separately namespaced cross-thread stores. Reducers define how concurrent writes combine. | A checkpointer saves thread checkpoints at super-step boundaries. Pending writes can preserve successful peers when a step fails. | Recursion limit counts super-steps. Wide fan-out can spend many calls in one step. |
| AutoGen [A] | Conversation and agent model context, optional memory providers. Filters can narrow what a graph participant receives. | Agent or team state can be exported and loaded. The application must retain the snapshot and compatible components. | Message, timeout and token conditions can compose. Usage-based termination depends on participants reporting usage. |
| CrewAI [C] | Explicit task context and optional scoped recall. Flow state can be structured. | Flow persistence can save state by ID with SQLite or a custom backend. A saved state alone gives no receipt for an external effect. | Iteration, time, rate and guardrail retry limits have different scopes. Repeated delegation can multiply work. |
| OpenAI Agents SDK [O] | Sessions maintain history across runs. Application context can be kept outside model input. | A session backend stores conversation items. Serialized run state can carry an interrupted approval across processes with compatible definitions. | Runner turn limits and usage reporting address different questions. One turn can request several tools. |
| MetaGPT [M] | Roles retain observations and exchange artifacts through the environment. | Team serialization and project artifacts capture different aspects of progress. A saved file alone cannot certify review. | Team checks accumulated cost against investment between rounds. Several actions can consume funds before the next check. |
| CAMEL [W] | Agent memory can optionally be shared across coordinator, task agent and workers. | Workforce's snapshot helper retains pending and completed tasks, dependencies and assignees in an in-process list. Durable recovery needs a separate storage decision. | Failure and quality retries bound some paths. Recovery analysis and new subtasks also consume calls. |

## Stress case · two branches and one rejected prerequisite

Suppose a design feeds an implementation and a test plan. Integration requires both. The implementation gets a revision, then approval, then its summary times out. The test plan succeeds. The most consequential design choice is which fact releases integration.

- **LangGraph** makes the join and merge policy explicit. A reducer that appends drafts in completion order still needs a rule for superseded drafts. Use parent keys and terminal versions. A global super-step barrier would also hold unrelated successors behind a slow peer. Revisit a checkpoint runtime if mid-node pauses become common.
- **AutoGen** makes a critic conversation easy to express. A stop phrase in quoted material could terminate a broad text match. Restrict verdict authority to the assigned reviewer and associate the decision with a particular attempt. Keep an independent limit even when the critic never agrees. GraphFlow is the closer comparator for a known topology.
- **CrewAI** separates the flow from role collaboration. Keep this separation so a worker retry cannot fire a second join. Where a deterministic schema check suffices, run it before paying for another critique. A failed validation must consume a bounded allowance.
- **OpenAI Agents SDK** distinguishes delegation with a return value from transfer of control. Muse needs the return value to charge usage and close review. An SDK adapter that hides a nested loop behind one gateway response would obscure attempts and budgets. Require per-call accounting before permitting that adapter.
- **MetaGPT** suggests a named artifact at each handoff. A reviewed implementation and its presentation summary are different products. ForgeMind currently makes the summary mandatory, so integration must wait for completion. If summary failures dominate, introduce a separately versioned artifact acceptance policy after measuring them. Avoid silently changing the existing success predicate.
- **CAMEL** illustrates the utility of routing errors to a repair worker. Forwarding the same error as input to an ordinary integration worker risks producing plausible output with a missing prerequisite. Reserve recovery edges for a later explicit input type with its own allowance and acceptance criteria.

**Proposed outcome.** Preserve the test plan, fail implementation, skip integration and fail the run. Keep the approved draft available for inspection. Charge all known usage, including the late summary. The cost is lost opportunity to salvage a valid artifact. The benefit is that every dependency has one testable success condition.

## Cost model and alternatives

Let A be the configured worker attempt allowance and R the revision allowance. Each granted revision adds one planned worker call. A task can therefore use at most A + R worker calls, R + 1 reviews and one summary under today's controller. At defaults that is 4 + 3 + 1 = 8 gateway calls. Four tasks can make 32 calls even without recursive delegation. These are invocation bounds for the built-in one-call runtime. They say nothing about prompt lengths, provider-side retries or money. See [boundary rules](../configuration.md).

For the four-node diamond with equal task durations d and no retries, serial time is 4d. Two worker slots could reach 3d if storage and dispatch were free. Both branches reading the same 100 remaining tokens and each using 70 would instead consume 140. Start serially. Before enabling parallel calls, reserve disjoint allowances atomically, charge actual usage, retain unknown charges for reconciliation and measure queue time against the serial baseline. Even reservations need an enforceable request bound for a hard spending guarantee.

| Choice | Benefit | Cost and trigger to revisit |
| --- | --- | --- |
| Small scheduler over Muse | Reuses tested lifecycle, mocks and one SQLite transaction boundary. | ForgeMind owns recovery and migration tests. Reassess LangGraph if durable interrupts and nested graphs become core requirements. |
| Framework as outer runtime | Rich routing or ready-made team composition. | Two independent state stores can disagree after a crash. Require a prototype proving one authoritative commit and no duplicate provider call on restart. |
| Model planner as dispatcher | Adapts when work is unknown up front. | Plan size, capability selection and spend depend on outputs. First evaluate a planner that emits a proposed static graph for ordinary validation. |

## Decisions by phase

### Phase 2 · dependency scheduling

Adopt explicit joins from graph workflows, bounded criticism from team patterns and named outputs from role pipelines. Add a scheduler, registry snapshot and transactional event stream beside the [existing protocols](../interfaces.md). Keep the graph immutable and the bus observational. Avoid model-selected control flow and subscriber-driven scheduling. A dropped notification must have no effect on eligibility. Add run tables alongside version 1 history. Prove a rejected branch skips its descendants exactly once while another root finishes. See the [implementation and test proposal](phase2-design.md).

### Phase 3 · layered memory

Separate transient request context, run-local approved artifacts and opt-in reusable facts. Borrow LangGraph's distinction between thread state and a store, plus scoped recall from CrewAI. Define a MemoryStore with put, search and forget operations. Store owner, project, source task/version, consent, expiry and content hash alongside each fact. Filter by authorization and expiry before ranking, break ties by ID, and pack a bounded selection after required inputs. Record selected IDs and versions for evaluation. Start with SQLite and deterministic matching.

Avoid broadcasting transcripts or indexing old tasks by default. A model can repeat a stale or private fact even after its index entry disappears. Tombstone immediately, invalidate caches and derived indexes, then purge content under a stated retention policy. Explain separately that prior task snapshots may contain copies. Offline, create identical terms in two projects, revoke one grant, reopen and verify neither cross-project recall nor stale cached recall. Measure relevant facts retrieved per added input token against an empty-memory control.

### Phase 4 · tools and authorization

Borrow explicit approval interruptions from the Agents SDK. Introduce a ToolGateway with prepare, authorize, execute and reconcile operations. Bind an approval to principal, run, task version, normalized argument digest, tool version, scope and expiry. Persist intents and receipts in additive tables. Admit only allowlisted tools with isolated resources, bounded output, elapsed time and invocation quotas. A pending approval needs a durable continuation and deadline policy before asynchronous approvals ship.

Avoid equating reviewer approval, registry capability or retrieved text with permission. An external operation can succeed before a receipt commits. Use a stable operation ID and provider idempotency where available. Otherwise stop for reconciliation. Old tasks confer no grants. With a fake tool, change the arguments after approval and assert zero calls. Simulate lost acknowledgement and verify a second request cannot repeat the effect.

### Phase 5 · evaluation and improvement proposals

Combine MetaGPT-style intermediate deliverables with independent task validators. Add an Evaluator that scores a frozen case, candidate configuration and artifact. Persist dataset hash, model and prompt versions, registry digest, case outcomes and usage in separate evaluation tables. Label legacy traces with missing stage counts as incomplete. Replay fixtures for control-flow regressions and use separately authorized fresh generations to assess changed prompts. Replaying fixed replies cannot measure prompt quality.

Avoid letting a reviewer promote its own replacements. Compare paired cases on task correctness, false approvals, rejection of good drafts, skipped descendants, calls and tokens per successful run. Require no new critical failures and a stated cost allowance before human promotion. Keep the previous configuration addressable for rollback. Hold out cases to detect overfitting. Offline, a candidate that always approves must lose on a deliberately incorrect artifact despite fewer revisions.

### Phase 6 · command center and SDKs

Expose versioned snapshot reads, cursor-based events and idempotent submission through an application service. Add cancellation only with a persisted request, explicit acknowledgement and defined behavior for in-flight calls. Use distinct permissions for metadata and artifact reads. Project legacy tasks as standalone records with unavailable run fields. Avoid exposing SQLite rows, prompts or raw callback payloads as a public protocol.

Borrow streaming visibility from agent runtimes while keeping durable sequence numbers authoritative. A reconnect can duplicate events or encounter a retention gap. Deduplicate by run and sequence, then fetch a snapshot on gaps. Offline, interrupt a client after the first delivery, reconnect twice, and compare its final view to a direct snapshot. Test that a metadata-only client cannot read reviewer text. Version schemas before supporting multiple SDKs.

## Primary reading guide

These source locators identify the specific surfaces compared above. Documentation and branch heads can change. Pin package revisions before an integration experiment.

- **[L]** LangChain Python documentation, LangGraph *Graph API overview* (reducers, edges and recursion limit), *Persistence* (threads, pending writes and checkpoints), *Interrupts* and *Memory*.
- **[A]** Microsoft AutoGen stable AgentChat guide, *Teams*, *Termination*, *Managing State*, *GraphFlow (Workflows)* and *Memory and RAG*. Scope excludes the older two-agent API.
- **[C]** CrewAI documentation, *Flows* (listeners, routers and persistence), *Tasks* (context and guardrails), *Agents*, *Processes* and *Memory*.
- **[O]** OpenAI Agents SDK for Python, *Running agents*, *Agent orchestration*, *Guardrails*, *Human-in-the-loop* (long-running approvals), *Sessions*, *Usage* and *Tracing*.
- **[M]** Hong et al., *MetaGPT: Meta Programming for A Multi-Agent Collaborative Framework*, arXiv 2308.00352v7. FoundationAgents/MetaGPT, `metagpt/team.py`, Team.run, investment checks and serialization.
- **[W]** camel-ai/camel, `camel/societies/workforce/workforce.py`, Workforce.save_snapshot, _sync_shared_memory, _post_ready_tasks and _handle_failed_task. The snapshot observation applies specifically to this helper.
