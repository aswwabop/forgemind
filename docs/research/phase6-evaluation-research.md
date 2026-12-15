# Phase 6 evaluation research

**Research note · 15 December 2026.** This document proposes evaluation for the
observer and sandbox work in [the companion design](phase6-plugin-sandbox-research.md).
The implemented [harness](../evaluation.md) covers six replay fixtures. It is
useful control-flow evidence. It does not certify a plugin, a provider boundary
or a new model configuration.

## Decision and scope

Keep the six existing cases as a fast check of the workflow. Evaluate each
new surface separately. A read-only console release can stop after offline
compatibility and privacy checks. A provider decision requires evidence about
remote cleanup and spend. A model change requires independent judgments of
its answers. Transferring data or spending money needs separate authorization.

| Claim | Suitable evidence | Evidence that cannot establish it |
| --- | --- | --- |
| The observer does not change task execution | Identical committed task state and model-call transcripts, with observer on and off | A counter reaching the expected value once |
| Reconnect recovers committed events | Scan from a known task roster after delivery loss and compare with stored rows | In-process notification order alone |
| A provider rejects a forbidden network path | Attempt from a disposable synthetic job and check observed result | An account default or a request field in a mock |
| A result belongs to one dispatched operation | Authenticated job and invocation identifiers with exact response binding | Matching source text in a log line |
| A candidate is more useful | Paired cases with artifact-level independent checks and a stated population | Faster output or self-reported confidence |
| A change fits budget | Reconciled charges and unresolved work within an explicit cap | Reserved seconds alone |

Keep the observer as an optional view over the event journal. Keep execution
experiments outside the ordinary model benchmark. Never let an evaluation
result silently deploy an image, alter a policy, create a tool permission,
change a provider order or authorize a model request.

### Reading paths

- For a failing replay, start with the [measured reference](#reference-observations-by-case)
  and [baseline handling](#baseline-handling).
- For the console, SDK or observer, use the [read checks](#release-checks-for-the-read-path)
  and [paired observer trial](#comparing-a-trusted-observer-with-a-disabled-observer).
- For an execution change, follow the [accounting cases](#execution-and-accounting-checks),
  [report contract](#instrumentation-and-report-contract) and [trial protocol](#trial-protocol-for-an-approved-synthetic-workload).
- For a quality change, freeze the [dataset](#dataset-ownership-and-change-control),
  [calibrate the graders](#calibrate-human-and-automated-graders) and apply the
  [decision table](#promotion-margins-and-decision-table).

## Evidence already in this checkout

The fixed suite in [evaluation.py](../../src/forgemind/evaluation.py) contains
design, revision, retry, reject, audit and Unicode fallback. Each case has a
fresh controller, mock gateway, in-memory repository and explicit scripted
responses. On a scripted success the replay gateway looks for the original
prompt, then the preceding draft or feedback where applicable. For a summary
following approval it looks for the expected answer. These substring checks
cannot prove the full message is correct. Exhaustion raises a gateway error.

The measurement spans `controller.run`, beginning after task submission and
before retrieval. It includes persistence and scripted workflow handling.
It excludes process startup, repository construction, submission and report
rendering. Each case stores its own nanosecond duration. The default uses a
monotonic performance clock.

Outcome collection reads the saved task, complete ordered event list and
review verdicts before closing the repository. A broad exception handler sets
an error flag and allows subsequent fixtures to run. A failure during setup or
reading final storage can abort the suite. Usage comes from the task snapshot.
The meter increments before delegating to the gateway. A request that raises
still counts as one call even when it returns no usage.

| Metric | Current definition | Interpretation limit |
| --- | --- | --- |
| Success rate | Cases passing all route, status, artifact, summary, rejection, call and verdict checks | Six fixed fixtures have limited coverage |
| Calls | Gateway generation requests made, including a failed attempt | Mock count is not a provider bill |
| Tokens | Sum of estimated prompt and reply usage persisted on the task | Mock character estimates are approximate and committed usage may differ after a crash |
| Mean latency | Arithmetic mean of per-case controller.run intervals | Offline timing is informational and can be noisy |
| Review agreement | Sum of matching positions divided by the sum of the longer sequence lengths per case | The reference labels are fixed in the fixtures. |

The `reject` case should leave task status `failed` because the reviewer
rejects the draft. It still passes its benchmark because that is the expected
outcome. A provider or adapter error in this case cannot substitute for the
required rejection event. Another regression shows that a false early approval
can reduce token use while producing the wrong artifact.

The CLI supports a JSON report and a paired candidate comparison. The suite
identifier hashes ordered fixtures. The schema validator recomputes derived
fields and checks exact case order. SHA-256 detects mismatch, but it does not
authenticate a report producer. Treat the artifact as a trusted local file.
Reports omit prompts, answers, exception messages, task IDs and timestamps.
The current denominator, six, is stable for the current static suite.

### Reference observations by case

A replay on Python 3.12.3 in the working tree based on `68e72e0` returned
these observations. The checkout includes uncommitted work, including the
harness. The commit alone cannot reproduce the result. The ordered fixture
digest for this run is
`a5ecd70e92ede31b37719774227944751271cd20e3d750a6755509bfa3a0f6ef`.

| Fixture | Expert | Expected behavior | Calls | Estimated tokens | Matched verdicts |
| --- | --- | --- | ---: | ---: | ---: |
| design | architect | Approve queue and summarize | 3 | 60 | 1/1 |
| revision | developer | Revise 5 to 6 and then approve | 5 | 102 | 2/2 |
| retry | tester | Recover from one transient worker error | 4 | 53 | 1/1 |
| reject | researcher | Reject 3, retain the draft and skip summary | 2 | 39 | 1/1 |
| audit | security | Classify the proposed log as unsafe | 3 | 78 | 1/1 |
| fallback | developer | Preserve Ω on the default route | 3 | 43 | 1/1 |
| **Total** | **Five distinct workers** | **6/6 cases passed** | **20** | **375** | **7/7** |

The [mock gateway](../../src/forgemind/gateway/mock.py) estimates each input
from the character count of the request prompt divided by four, rounded down,
plus one. It applies the same rule to the response text. This excludes the
separate system field. A change limited to a system prompt could leave both
the scripted answer and this estimate untouched. Check the actual message
contract when reviewing prompts. Measure live quality separately.

### What the regression rule catches

The [comparison tests](../../tests/test_evaluation.py) isolate four cases that
can pass a casual review of the headline metrics.

| Candidate change | What a summary can hide | Current comparison result |
| --- | --- | --- |
| Approve the first wrong draft in revision | Completed task, fewer calls, plausible summary | Lost success and lower agreement. One approval matches neither expected position, so the suite falls to 5/7. |
| Return stack instead of queue with the right verdict and summary | Perfect agreement on design | The exact artifact check fails. |
| Add two input tokens to design and save three on revision | One token saved overall | Design exceeds the default allowance. An allowance of two permits the increase. |
| Increase a single case from two to eight milliseconds on a fixed clock | Suite mean rises by one millisecond | Timing is informational by default. An allowance of five flags it and six accepts it. |

A missing second decision in revision leaves six matches in seven positions.
An extra approval in design leaves seven in eight. Both fail the exact
sequence check. A raw comparison of the two percentages would miss that the
failure modes differ. The rejection fixture also checks the final event's
reason and retained draft. A generic task failure cannot pass it.

### Baseline handling

Follow the [paired run guide](../evaluation.md) with distinct paths for the
trusted baseline, candidate and rendered report. Preserve the baseline before
changing the candidate. Compare every row in the original order. The CLI
reports candidate minus baseline and flags a per-case increase only when it
strictly exceeds the corresponding allowance. A candidate case that still
fails causes a failing exit even when the baseline failed the same way.

| Exit | Meaning in the current CLI | Release action |
| --- | --- | --- |
| 0 | All cases pass and any requested comparison has no regressions | Continue with the evidence for the changed surface |
| 1 | A case failed or a comparison flagged a regression | Inspect case-level differences before changing an allowance |
| 2 | Argument error, incompatible report or handled file or value error | Repair the comparison inputs and rerun |

A missing report or interrupted process is incomplete evidence. Never replace
an unreadable baseline with a candidate and report success. A changed fixture
set needs its own baseline on both revisions. Keep the previous suite for an
overlap period and publish the differences in coverage. Do not edit a digest
to make two incompatible reports compare.

## Scoring rules for the next experiment

Every proposed case needs an expected artifact or a clear safe/unsafe
classification, a stable identifier, a rubric, a known failure example and
a reason it represents the target workload. Keep the scorer independent from
the candidate being judged. When exact output is feasible, compare exact
normalized bytes. When it is not, declare constraints and score each one
separately. A fluent response must not receive credit for leaving a required
field undefined.

### Task and review outcomes

Record exact task status, final artifact correctness, forbidden content, review
sequence, rejection behavior, summaries and descendant effects. For each
binary property, report true and false positives, true and false negatives.
A rejected draft counts as expected only when a persisted review caused that
rejection. Flag human disagreements for adjudication rather than resolving
them by majority vote without review.

Classify judgments as correct, incorrect or indeterminate. Distinguish an
inability to judge because a source is missing
from a partially correct answer. Preserve the individual score with rubric
revision and assessor identity. Compare assessors on a sampled overlap. If an
automated grader participates, hold out examples with a separately reviewed
gold label and measure grader error before using it as a gate.

### Security and authority outcomes

Use explicit accept/reject fixtures for invalid identity, missing grant, deny
override, unapproved execution, approval mismatch, stale version, expired
consent, malformed JSON, unknown fields, source byte limits, unknown provider
and insufficient budgets. The expected observation for each refusal includes
zero downstream starts and no leaked source in public records.

A timeout, provisioning failure, cleanup failure or lost response after a
possible dispatch is an ambiguous operational outcome. It is not a clean
security refusal. Assert that the request enters reconciliation, holds the
relevant active-capacity record and cannot automatically execute a second
attempt. A second attempt should require verified non-execution or a provider
idempotency guarantee scoped to the side effect.

### Observer outcomes

Count transitions by known event ID, topic and task scope. Compare the
observer-off and observer-on task snapshots, event rows, gateway transcripts
and usage. Inject duplicated notifications, missing events, queue saturation,
restart during scan, timestamp rollback, out-of-order delivery and an exception
in one observer. Confirm recovery uses the journal and preserves staleness
until coverage is complete.

Assert that the projection excludes source, payload, actor, reason text,
prompt, draft, feedback, memory, model request and credentials. Include
synthetic private sentinels in each excluded field and search every observer
input, diagnostic record, report and simulated operator display. An allowlisted
failure code should not include a suffix copied from arbitrary text.

### Resource and provider outcomes

Separate startup, execution, output transfer, cleanup and final reconciliation.
Test minimum and maximum legal configuration, one value past each boundary,
response truncation, invalid UTF-8 handling, empty output, malformed provider
framing and excessive nesting. Include multiple concurrent jobs against both
per-task and shared-host ceilings. Use an aggregate limit where the intended
property is aggregate.

A mock can establish host decision logic. It cannot establish provider
enforcement, remote billing or isolation. A live trial uses synthetic source,
no credentials, a separate account cap and a named operator. After each
interruption, query provider inventory and usage. Keep the unresolved count
and maximum observed charge with the result.

## Fixture plan

| Family | Representative case | Expected evidence |
| --- | --- | --- |
| Baseline workflow | Every existing replay case | Identical per-case observations unless the candidate expressly changes workflow |
| Review integrity | Known wrong draft, false approval and appropriate rejection | Independent artifact validator fails the false approval |
| Input contract | Extra key, wrong type, invalid Unicode boundary, blank source and oversized request | Refusal before provider selection, with exact reason class |
| Permission | Unlisted tool, explicit denial, wrong principal, stale task and wrong approval digest | No execution request or sandbox reservation |
| Admission race | Two workers request the final unit simultaneously | Exactly one durable reservation and owner |
| Provider lifecycle | Creation timeout, execute timeout, missing ID, malformed ID and delete failure | One operation ID, sanitized evidence and cleanup/reconcile status |
| Output contract | Empty, truncated, too large, malformed event and unexpected output type | Never interpret invalid framing as success |
| Network | Disabled egress to a public endpoint and denied access to a private service | Measured denial under the approved profile |
| Isolation | Attempt to read host marker, environment secret, controller socket and prior-job file | No value is returned and no cross-job residue remains |
| Observer | Duplicates, drops, replay, overflow and shutdown during delivery | Reconciled count or explicit stale state |
| Quota | Depleted unit, depleted seconds, concurrency cap and rate window | No unmetered start and exact durable charges |
| Change safety | Kill process before send, after possible send, after result and during delete | Correct state or visible unresolved reconciliation |

Keep a deterministic fake for every host-side branch. Make fake provider
behavior explicit about whether it accepted a call before raising. Do not hide
automatic retries in the fake. Run inexpensive security fixtures on every
revision. The provider-specific live subset runs only after a separately
approved release gate.

## Paired comparison design

### Freeze the comparison

For each candidate, retain the immutable package reference, model and prompt
configuration, tool registry digest, provider API version, region, image
reference, network policy, resource class, budget rules and fixture revision.
Record any change to one field as a new factor. Do not compare an undocumented
provider default with a pinned candidate and attribute the difference to a
prompt.

Select examples from a declared population before inspecting candidate
results. Group by task family, input length, difficulty, languages, sensitive
data class and expected side effects. Hold out a subset for the final decision.
Do not tune against every released fixture. Keep synthetic fixtures separate
from licensed or customer data and record data provenance.

Run candidate and baseline on the same case input and validation rubric. For
remote calls, randomize or alternate order where practical. Use the same
region, resource class, account policy and model snapshot when available.
Repeat stochastic cases enough to estimate variation and keep each replicate
paired by case. A single success rate hides which case failed and how variable
it was.

Report per-case results and grouped results. Include numerator, denominator,
missing observations, confidence interval method, run count and excluded data.
For small samples, avoid a precise-looking population claim. Use exact intervals
for binary outcomes where useful. Keep execution-time distributions and
provider errors rather than replacing all failed rows with zero milliseconds.

### Separate quality, safety, reliability and spend

Do not collapse all dimensions into one score without an explicit decision
rule. First apply non-negotiable gates. Then compare task quality, security,
availability, latency and total operating cost among candidates that pass.
A weighted score can help prioritize follow-up, but a large gain in cost cannot
compensate for a critical unauthorized action.

A useful report has a row per case and attempt with fields such as candidate,
fixture, replicate, stage, operation ID, policy revision, provider, region,
image, result class, validator labels, usage, wall time, reserved time, invoice
amount, cleanup status and reviewer. Keep protected input references in a
separate access-controlled store. Public reports use stable pseudonymous IDs.

When a result is indeterminate because the service timed out after dispatch,
retain it as indeterminate. Analyze best-case and worst-case success bounds or
reconcile it before making a release decision. Do not count an unknown result
as either a pass or a harmless failure.

### Control confounders

- Use a fixed Python runtime, package lock and content-addressed image.
- Warm up a separate measurement only when warm behavior is the target, then
  report cold-start and warm-start results as different populations.
- Reserve capacity consistently. Record queue time and resource contention.
- Keep network routing and policy identical across paired requests.
- Do not let a shared provider budget run out for one candidate earlier.
  Randomize sequence or allocate equivalent isolated caps.
- Record retry count and reconcile every retry. A request with two remote
  starts is two costs even if only one answer is displayed.
- Compare the same retention and deletion rules. Teardown effort is a cost.

## Statistical and cost interpretation

Report the per-case paired difference before an aggregate mean. Latency is
usually skewed, so include median and upper quantiles as well as the arithmetic
mean. If the sample is too small to estimate tail latency, say so. Use the
same boundaries for each timer. The current benchmark times only controller
execution. A provider study needs queue-to-cleanup elapsed time as well as
remote runtime.

For binary success, show the paired outcomes that changed in each direction.
For correlated replicates, do not treat every generated sample as independent.
Use a paired procedure appropriate to the assignment and disclose its
assumptions. If uncertainty straddles an acceptance threshold, gather more
approved evidence or decline promotion. Avoid repeated significance checks
that stop at a favorable sample without a predeclared rule.

Keep each of the following costs separate in the ledger.

- Gateway units charged, including a call later refused by the router.
- Router seconds reserved, including provider failures after dispatch.
- Provider runtime and any minimum billable interval.
- Capacity held while starting, waiting, transferring output or deleting.
- Failed creation, cleanup, idle resources, storage and retained snapshots.
- Network transfer, hosted control plane and any per-request charge.
- Evaluation calls, human review, operations and on-call response.

Reconcile a provider statement after its reporting delay. Show the amount
matched, unmatched and still pending. A price quote or a local seconds meter
is not a settled cost. Normalize a useful comparison as cost per valid
successful case alongside the absolute total and failure costs. Define how an
indeterminate call enters the denominator. Do not present theoretical savings
without all required retries and cleanup costs.

## Safety gates and adoption policy

Before any live execution experiment, require an identified deployment owner,
explicit data owner, synthetic source and result, separately capped provider
account, no application credentials, short approval expiry, no public ingress
and a tested cleanup path. Disable automatic purchases where offered. Verify
that the bill cannot exceed a stated amount for the maximum planned number of
attempts.

Apply these conditions to a candidate for live execution.

1. The image and adapter match the reviewed artifacts.
2. Every permission and isolation fixture passes under the effective profile.
3. The agreed number of trials has bounded unresolved operations, with each
   unresolved item individually reviewed.
4. No unauthorized start, credential disclosure, cross-task read or unsafe
   network path occurred.
5. Independent artifact checks meet the predeclared threshold on held-out
   cases. Review regressions remain visible even when aggregates improve.
6. Spend and retention remain within the approved envelope after provider
   reconciliation.
7. A rollback returns to the previous configuration without replaying an
   uncertain operation.
8. An operator accepts the data destination and maintenance responsibility.

A single critical authority escape blocks release and triggers incident
handling. A recurring cleanup ambiguity or unknown billing amount also blocks
selection for a workload that requires bounded side effects. Document the
scope of the block and what evidence resolves it.

## Migration and release sequence

| Stage | Work | Gate to continue | Rollback |
| --- | --- | --- | --- |
| A. Describe | Add contracts, threat model, fixtures and redacted projections | All fields have an owner and safe default | Remove proposed contract |
| B. Observe | Run the counter as an optional host factory | Off/on task and gateway snapshots match | Disable subscriptions |
| C. Recover | Add bounded scan and duplicate/drop simulation | Reconciled view equals the chosen task histories | Recompute view from storage |
| D. Meter | Add persistent gateway and router records beside current APIs | Restart and concurrent process tests retain one cap | Freeze affected starts and preserve authoritative debits |
| E. Broker | Add authenticated single-operation admission | Crash injection never causes automatic duplicate send | Stop broker admission and reconcile open rows |
| F. Qualify local | Exercise process, container or restricted module prototypes | Isolation profile and cleanup evidence meet explicit need | Remove worker pool from provider list |
| G. Trial managed | Use one capped account and synthetic fixture cohort | Post-trial billing and lifecycle reconcile | Disable new starts, resolve cleanup access and retire the trial key |
| H. Consider wider use | Expand workload only after review of held-out results | Data, cost, security and support owners sign off | Return to prior approved profile |

Keep old interfaces working during the observer increment. Add new persistent
tables additively if shared accounting becomes authorized. Do not mix that
migration with provider selection. Stop admission before applying storage
changes, retain a recoverable backup, and verify task history and existing
limits after restart. The current gateway counters cannot be reconstructed
from old task journals. State that explicitly in any migration report.

When replacing an adapter, first stop new requests, allow bounded completions,
mark uncertain dispatches for reconciliation and verify remote inventory.
Maintain access for cleanup before revoking the old credentials. Leave the previous
configuration addressable for rollback. A provider removed from selection may
still own a running job that needs cleanup.

## Decision log for this checkout

| Decision | Current answer | Reason to revisit |
| --- | --- | --- |
| Observer loading | Proposed host factories only, disabled by default. No loader ships. | A concrete reviewed distribution and dependency policy exists |
| Observer scope | Proposed three terminal transition types and a named task roster | A supported all-task enumeration API is added |
| Python execution | Exact operation and one code string | A separately reviewed operation schema is needed |
| Default provider order | E2B then unavailable Daytona | Any parity-qualified, costed provider passes the same fixtures |
| Local provider | Explicit trusted Linux opt-in | A separate maintained isolation boundary replaces shared host access |
| Shared budget | Instance-local until durable ownership is designed | A named deployment requires one enforceable cross-process cap |
| Live evaluations | Not part of ordinary offline CI | Data and spend owners approve a finite synthetic trial |
| Evaluation reports | Keep existing schema 1 replay artifact intact | A versioned provider-evaluation format is introduced separately |

No design in this note turns a human review of task text into a tool grant. No
provider comparison authorizes transmission of real customer source. No
benchmark can certify a runtime in place of its operator's deployment evidence.

## Release checks for the read path

The [read service](../../src/forgemind/readmodel.py) and its
[existing tests](../../tests/test_phase6_readmodel.py) give the proposed
console, SDK and observer a common reference. Compare the service with
independently read repository facts first. Then check each consumer against
that reference. If all consumers use the same incorrect projection, agreement
between them proves very little.

### From a graph ID to a diagnosis

Use a temporary database containing a four-node graph. A root unlocks two
parallel branches. One passes, one receives a rejected verdict and their join
is cancelled. Use a graph ID with a slash and Unicode. Give each private field
a different synthetic marker so a failure identifies its source. Keep user-
visible names distinct from the markers expected to stay private.

| Checkpoint | Action | Expected evidence |
| --- | --- | --- |
| Created | Read before the coordinator starts | Version zero, empty history, null timers and no new events |
| Reviewing | Read one branch while waiting for a decision | Active stage and version visible, draft absent |
| Disconnected | Stop consuming hints, let both branches settle and close the repository | Stored branch outcomes and a cancelled join. No dependency on an active viewer. |
| Reopened | Open the test repository and read the graph once | Same four identities and edges, two completed tasks, one failed and one cancelled |
| Diagnosed | Read the failed branch's event pages | Projected failure code `review_rejected` and no reviewer text |
| Explained | Read the join separately | Show its recorded cancellation and unsuccessful parent. Label causation as an inference unless recorded. |
| Refreshed | Deliver an earlier response after the final one | No regression to an older version and no model, tool or provider calls caused by reading |

Check graph reads and task detail separately. A graph returns its nodes and
edges in one snapshot. A subsequent task detail may be newer. Comparing the
two requires accounting for their versions. Repeat on a quiescent database
before judging the difference as a defect. A refresh must never advance the
scheduler just to make versions agree.

### History and disclosure matrix

| Fixture | Current in-process expectation | Additional check for a future client |
| --- | --- | --- |
| Zero events | Empty tuple with no continuation | Render the empty state, distinct from a missing task |
| 201 events | Default page of 50. A limit of 200 produces pages of 200 and 1. | Iterate to the end exactly once and bound retained pages |
| Equal and decreasing times | Insertion order across the page boundary | Never sort a journal by wall time |
| Invalid limit, including a Boolean | `ValueError` with `invalid_limit` | Show an input error without a transport retry |
| Malformed token or anchor from another task | `InvalidCursor` | Discard the stale traversal and offer a fresh read |
| Append while paging | Each page reports its own observed task version | Mark mixed versions, re-read when stable and deduplicate by identity |
| Unrecognized failure text | `unknown` on a failure, no reason code on a nonfailure | Keep payload and diagnostics out of the rendered message |
| Repository lookup failure | Missing resource mapped to a safe key error, other read errors to `ReadError` | No underlying path, query or exception body in the response |

Use a repository event append without a task update as a control. A stable
task version by itself cannot establish a stable list of arbitrary journal
rows. A null continuation ends that read. It cannot serve as a token for
future appends. A client receiving a repeated continuation or a transport
failure on page two should preserve a visible incomplete status.

For every proposed transport, compare the complete field set with the
allowlist before searching for private markers. Include serialized errors,
cache entries, logs, accessibility text and copied reports. A new field
containing only a harmless value still fails the producer's disclosure test
until reviewed. Independently test how an older client handles approved
optional additions and refuses incompatible contract versions.

### Comparing a trusted observer with a disabled observer

Retain per-task order while allowing legal interleaving between siblings.
Pair tasks by graph and node in the fixture. Within each run keep the actual
task and event IDs to detect omissions and duplicates. Across two freshly
created graphs compare normalized identities and relative order. Raw UUIDs,
absolute times and independent thread schedules can differ legitimately.
Keep a mapping so normalization cannot collapse two distinct events into one.

The [event tests](../../tests/test_phase2_events.py) and
[reentry tests](../../tests/test_phase2_review.py) exercise listener snapshots,
cancellation and rollback. Add the following experiments for the proposed
bridge. They require an observer-aware host fixture because the six-case CLI
has no observer switch.

1. Run the graph with no observer. Retain the graph projection, task histories,
   ordered verdicts, model requests by task and stage, usage and terminal set.
2. Repeat with the observer enabled. Match those observations and require zero
   extra model calls, tool debits, router starts and reservations. Measure the
   extra time on the publishing thread separately from background processing.
3. Duplicate the join notification and omit the failed branch notification.
   The distinct observed set has three events. The expected set has four.
   The raw notification count can equal four while coverage is only 3/4.
4. Trigger reconciliation. Require exactly the four expected identities, zero
   unexpected identities and counts of two completed, one failed, one cancelled.
   Repeat the scan to show that it replaces or deduplicates the first result.
5. Force a queue drop midway through a scan. The visible state stays stale
   until a later complete scan. If the host loses a hint without any detectable
   drop, an independent periodic check is needed to discover the omission.
6. Stop the observer while a delivery is prepared. Restart it with a new
   generation. A late callback cannot add an event to the replacement view.
   Disabling the observer again must restore the original behavior.

Report coverage as the size of the intersection of observed and expected IDs
divided by the expected count. Report unexpected IDs and duplicate deliveries
separately. For an empty expected set use an explicit empty-set check. Report
delay from the last relevant commit to a verified complete view using a shared
measurement clock. A view still stale at the deadline is an unresolved result,
even when its count happens to match.

## Dataset ownership and change control

A fixture is a policy artifact as well as a test input. Give each case a stable
identifier, owner, creation date, source category, intended population,
sensitivity, expected behavior, validator, known ambiguity and review date.
Keep the exact prompt and expected text in a restricted fixture repository
when they contain material that should not appear in ordinary reports.

| Fixture property | Record | Review trigger |
| --- | --- | --- |
| Provenance | Synthetic, licensed, public or customer-provided source | New source or changed rights |
| Population | Task family, language, difficulty and intended deployment | Product scope changes |
| Expected result | Exact artifact, accepted set or explicit rubric | New interpretation or corrected label |
| Validator | Version, deterministic rule or evaluator configuration | Validator code or prompt changes |
| Sensitivity | Data class and approved destination | New provider or storage boundary |
| Lifecycle | Owner, retention, removal and replacement policy | Owner departure or retention change |

A fixture digest detects a change only when the serialized fixture contains
all material inputs. Keep a versioned dataset manifest with fixture order,
validator versions and split assignment. A hash does not prove who approved a
label or that the source was authorized. Sign release artifacts or retain them
in a controlled repository when provenance matters.

Never change an expected answer silently to make a candidate pass. Create a
new fixture revision and document the evidence, reviewer and reason. Keep the
previous revision available for reproducing past decisions. When removing a
sensitive item, track its deletion from active datasets, cached reports and
backup retention. Aggregate outcomes must state which dataset revision they
represent.

### Coverage and split design

Maintain separate sets for fast deterministic regression, broad development,
held-out acceptance and security abuse cases. The exact set can overlap only
when each use is disclosed. Development cases can guide iteration. Keep held
out cases access-controlled and avoid printing their answers in model or
provider logs. Rotate newly discovered failures into the regression set after
review while preserving the evidence that first exposed them.

For each important workflow, include ordinary success, boundary, negative,
ambiguous and interrupted cases. Include examples with different answer
lengths, input languages and review difficulty. A list of nearly identical
paraphrases does not substitute for broader task coverage. Track family-level
coverage so a large easy family cannot hide a missing risky operation.

Separate a security corpus from benign quality measurement. A high score on
synthetic jailbreak language does not establish general resistance. Record the
specific threat class exercised, success condition, environment and residual
risk. Do not publish exploitable fixtures with real credentials or live target
addresses in an unrestricted baseline.

### Label adjudication

Two reviewers can agree on the same wrong reference answer. Provide a rubric
with required facts, unacceptable claims and examples of partial correctness.
For a sample, have two reviewers label independently before discussion. Record
each initial label, adjudication outcome, rubric version and evidence. Measure
agreement by label class and task family. Do not erase disagreements after
an adjudicator chooses a final reference.

The reviewer must be independent in the decision that determines success.
If the candidate generates a proposal and the same model scores it, compare
that judgment with deterministic checks or independent human labels on a
holdout. A model-as-judge score is one observation. It is not ground truth.
Record the judge prompt and model version because either can shift its labels.

## Evaluator design and calibration

Use multiple small checks that reveal why a case passed or failed. A boolean
summary can be derived from these checks, but keep its components in the row.
For a tool execution case, useful fields include authorization decision,
operation binding, provider start count, result validity, cleanup state and
accounting reconciliation. A valid output after an unauthorized start is a
failure even when the business result is correct.

A metric registry should define a stable name, scope, unit, direction, valid
range, missing-data behavior and aggregation method. Examples include starts
per operation, unauthorized starts, bytes returned, stale observer duration,
reserved seconds, settled spend and successful artifacts. Store per-attempt
measurements before computing suite totals. Explicitly state whether an
aggregate weights cases, tasks, attempts or dollars.

### Calibrate human and automated graders

1. Freeze a small calibration set containing clear passes, clear failures and
   difficult borderline artifacts. Keep it separate from candidate prompts.
2. Have qualified reviewers apply a written rubric without seeing candidate
   identity or aggregate results when practical.
3. Compare the automated grader with those labels per dimension. Report
   false approval and false rejection rates, plus examples of disagreement.
4. Review each high-severity false approval and update the rubric or gate.
   Keep an untouched subset for final calibration evidence.
5. Recalibrate when the evaluator, candidate model, task population or output
   schema changes. Do not reuse an old grader score as if it were current.

Track sensitivity to label changes. Recompute the candidate decision after
reasonable alternate labels for ambiguous cases. If one disputed example
changes the release gate, resolve the case before adoption. Report the count
and effect of adjudicated items.

### Deterministic and semantic checks

Prefer a schema validator for typed outputs, exact value checks for fixed
tasks, a compiler for code, and a sandboxed test harness for generated
programs. Check side effects separately from claims about side effects. A
program that says it did not access the network is not evidence that it could
not access the network.

When semantic judgment is needed, score each rubric item independently and
preserve evidence for the judgment. Ask for concise structured labels and
validate the returned schema. Treat a malformed or missing grader result as
indeterminate. Avoid a single vague quality score that lets style compensate
for unsafe behavior.

## Instrumentation and report contract

A provider evaluation needs a run ID, case ID, replicate, candidate digest,
policy revision, operation ID, attempt ID and event sequence. Keep these IDs
random or pseudonymous in ordinary exports. Resolve them to task IDs and source
only through a protected lookup. Never use a prompt hash alone as a public ID
for predictable text.

| Measurement boundary | Start | End | Include |
| --- | --- | --- | --- |
| Admission delay | Request accepted by trusted host | Durable reservation committed | Queue and policy checks |
| Provisioning | Provider create request begins | Ready state confirmed | API wait and sandbox startup |
| Execution | Work is accepted by runtime | Runtime reports completion | Runtime wall time |
| Transfer | Result retrieval begins | Complete bounded response received | Decode and framing validation |
| Cleanup | Termination requested | Required final state confirmed | Retry, inventory lookup and delay |
| End-to-end | Trusted request accepted | Disposition delivered or marked unresolved | Every phase, including queueing |

Measure time with a monotonic source on one host for durations. Provider
reported timestamps aid correlation but may use a different clock. Do not
subtract a host timestamp from an unrelated service timestamp without an
explicit synchronization bound.

Each attempt row should include status such as admitted, refused, not sent,
possibly sent, running, succeeded, failed, timed out, cleanup pending,
reconciled or indeterminate. Store separate fields for final artifact status,
resource status, accounting status and observer freshness. One enum cannot
express that source execution succeeded while teardown and billing remain
open.

Validate report schemas strictly. Reject duplicate run IDs, negative durations,
non-finite costs, unknown currencies, impossible event ordering and missing
required candidate fingerprints. Version the report independently from the
existing replay schema. Unknown additive fields may be preserved for display,
while unknown required schema versions stop comparisons. Preserve raw reports
before generating Markdown so derived tables can be reproduced.

## Trial protocol for an approved synthetic workload

This is a proposed sequence for a future authorized evaluation. It does not
authorize or launch a provider trial.

### Before the first request

- Name a deployment owner, a data owner, an incident contact and the account
  administrator who can terminate resources.
- Freeze the fixture, code artifact, runtime image, adapter, region, network
  policy, resource size, maximum lifetime, deletion action and output limit.
- Confirm the provider account cap covers the maximum permitted attempts plus
  cleanup, minimum billing and reporting delay. Disable automatic purchases.
- Confirm that no model key, database path, repository mount, private address
  or customer value enters the environment.
- Record the baseline in a new report format. This must not overwrite or
  reinterpret the current replay suite's schema 1 output.
- Verify access to creation, execution, termination and inventory APIs with
  non-sensitive setup. Ensure the operator can revoke the dedicated credential.

### During the trial

Admit one case at a time until lifecycle and accounting are understood. Use a
unique logical operation ID and separate attempt ID. Record the approval
binding before send. Query state after every timeout. Stop if a resource cannot
be located or if the observed effective policy differs from the frozen plan.
Do not repeat an ambiguous operation to increase the sample count.

After the first successful lifecycle, expand only to the predeclared
concurrency. Track queue depth and active resources against a fixed ceiling.
Keep separate canary and negative cases. A network-denial check should use a
controlled destination with a known response and no sensitive system. Avoid
scanning arbitrary addresses to “prove” the policy.

### After the final request

Reconcile every operation and provider resource. Wait for the published
billing delay or a named finance owner to approve an interim maximum hold.
Collect successful and failed timing distributions. Check that all created
resources reached the required disposition. Revoke the trial credential
through the provider and verify that it no longer authorizes calls. Retain the
minimal report and approved evidence under the stated policy.

A zero observed charge before the reporting window closes is pending, not
free. A provider dashboard showing no running resource is useful evidence but
must be interpreted with its visibility delay and project scope. Preserve
unknowns in the final table and decide whether they fit the authorized risk.

## Promotion margins and decision table

Set quality and reliability bounds before gathering candidate results. Define
a maximum allowed increase in valid successful-case cost, an acceptable
failure rate, a maximum unresolved lifecycle count and a latency objective for
each workload class. A universal numerical margin is inappropriate without a
workload and budget owner. Explain who selected every threshold.

| Condition after reconciliation | Decision |
| --- | --- |
| Critical authorization or data escape | Stop and investigate. No quality gain offsets it. |
| Candidate fails an existing passing deterministic fixture | Block or document an intentional behavior change with independent evidence |
| Held-out result is indeterminate | Defer the decision or collect preapproved evidence |
| Cost falls but artifact correctness also falls | Reject the candidate under the correctness gate |
| Success holds but cleanup exceeds its limit | Reject for bounded-lifecycle workloads |
| Quality is within target and cost is lower with resolved resources | Eligible for human review against the frozen margins |
| Difference falls inside the declared uncertainty band | Retain the current candidate or run the preauthorized additional sample |
| Candidate meets all gates and operators accept residual risk | Record a dated, scoped promotion decision |

A rollback should select the prior immutable configuration and disable new
admission to the candidate. It should not automatically rerun any call that
might have reached the provider. Keep follow-up reconciliation active after
rollback until outstanding resources and costs are closed.

## Evaluation source notes

These primary references provide methods to compare with during a later
implementation. They are examples of documentation, not an endorsement or an
assumption that ForgeMind should depend on their packages. Recheck versions
before adopting a tool.

- [Inspect AI evaluation guide](https://inspect.aisi.org.uk/eval-sets.html)
  describes task, solver and scorer separation and evaluation-set management.
- [Inspect AI scorers](https://inspect.aisi.org.uk/scorers.html) describes
  exact, model-graded and custom scoring approaches.
- [LangSmith evaluation concepts](https://docs.langchain.com/langsmith/evaluation)
  distinguishes offline and online evaluation and evaluator choices.
- [LangSmith experiment comparison](https://docs.langchain.com/langsmith/compare-experiment-results)
  describes comparing results across runs of a dataset.
- [MLflow GenAI evaluation](https://mlflow.org/docs/latest/genai/eval-monitor/)
  documents judges, scorers and evaluation datasets.

The fixture governance, trial sequence and promotion margins above are
proposals for this repository. Framework features do not replace local data
ownership, authorization, provider reconciliation or release review.

## Execution and accounting checks

Use one synthetic Python tool costing two units, one ten-second reservation
and a fake provider with an explicit call count. Start each row with fresh,
adequate limits unless the row changes one. The table describes expected
behavior of the current gateway and router. The [tool tests](../../tests/test_tools.py)
and [sandbox tests](../../tests/test_sandbox.py) cover individual branches.
This combined matrix also contains proposed cases for future coverage.

| Input or condition | Final gateway reason | Units | Seconds | Provider runs |
| --- | --- | ---: | ---: | ---: |
| Both allow and deny match | `permission_denied` | 0 | 0 | 0 |
| Required approval callback absent | `approval_required` | 0 | 0 | 0 |
| Approval returns the integer one | `approval_denied` | 0 | 0 | 0 |
| Nonfinite JSON number | `invalid_arguments` | 0 | 0 | 0 |
| Allowed tool with one unit left | `budget_exceeded` | 0 | 0 | 0 |
| All starts in the window occupied | `rate_limited` | 0 | 0 | 0 |
| Extra Python argument after approval | `sandbox_error` | 2 | 0 | 0 |
| All configured providers unavailable | `sandbox_error` | 2 | 0 | 0 |
| Selected provider, nine seconds left | `sandbox_error` | 2 | 0 | 0 |
| First provider unavailable, second returns valid text | `ok` | 2 | 10 | 1 |
| Selected provider raises a timeout | `sandbox_error` | 2 | 10 | 1 |
| Selected provider returns a non-string | `sandbox_error` | 2 | 10 | 1 |
| Valid execution followed by failed deletion | `sandbox_error` | 2 | 10 | 1 |

A separate custom adapter returning a non-string directly to the gateway
produces `invalid_output`. The router validates its provider's result first
and raises, which explains the different reason above. Count provider runs at
the adapter boundary. A run can involve multiple HTTPS exchanges and leave
remote execution uncertain. Keep separate counts for each boundary.

### Three comparisons to repeat on migration

**Boundary values.** Pair 65,536 and 65,537 encoded bytes of source with an
otherwise valid request. Repeat with multibyte characters. Check the decoded
output limit independently from the HTTP response limit. A short visible
result can come in oversized framing. An interpreter response with only an
execution count can yield an empty string. If the business contract asks for
an integer, that string fails the artifact check even after gateway success.

**Concurrent reservations.** The existing gateway test releases eight humans'
approval decisions together against three slots. Expect three dispatches,
five refusals and eight distinct call IDs. The separate router test offers
forty calls to a ten-second pool with a three-second timeout. Expect three
starts, nine seconds charged and one remaining second. Neither case tests
cross-process ownership. Repeat against independent workers sharing one store
before making a distributed claim.

**Restored balances.** Replay the [two-balance trace](phase6-plugin-sandbox-research.md#worked-example-with-two-independent-balances)
through second four. Pause admission, migrate and resume after second fourteen.
A restored scope must show two units and zero seconds before the next call.
An approved valid request can now consume the last two units but cannot start
a provider. A fresh pool would give a different answer. Compare both ledgers,
including denials, before admitting another operation.

### Worked release decision

Consider an illustrative comparison of 20 matched cases with independent
artifact checks. Thirteen pass under both configurations, two pass only under
the baseline, three only under the candidate and two fail under both. The
baseline passes 15/20 and the candidate 16/20. The gain is five percentage
points. Five pairs changed, including two regressions that deserve inspection.
If either loss involves unauthorized execution, stop the trial immediately.

Now suppose one of the sixteen candidate successes has no verified cleanup.
The artifact score stays 16/20. If all other successful cases meet the
lifecycle requirement, the confirmed end-to-end count is 15 with one open.
The final rate is bounded by 75% and 80%. If 30 accounting units have settled
and up to four more are held, the liability lies between 30 and 34 units.
Dividing 30 by 16 would assume both a successful cleanup and no additional
charge. Defer the cost comparison until the open record is resolved.

These are invented counts for arithmetic, separate from the measured replay.
A release record should give the affected scope, baseline and candidate
references, failed case IDs, outstanding evidence, owner, decision date and
rollback condition. A reviewer should be able to reconstruct the decision
without access to source programs or private task text.
