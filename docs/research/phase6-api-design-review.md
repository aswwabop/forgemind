# Phase 6 API design review

**15 December 2026 · Proposed read API for the local console and Python client**

## Verdict

Keep the three operations in [Phase 6.1](next-steps.md). A task, a page of
its history and a graph of embedded tasks cover the [restart investigation](phase6-console-comparison.md#the-incident).
The Python projections are a good basis for fixtures. Hold the HTTP release
until the host can bound work, control visible strings and authenticate every
read. A response assembled from frozen values can still be oversized or carry
private text in a field the caller named.

The most consequential design choice is the unit of consistency. **One graph
is a coherent read. One event page is a coherent read. An investigation spans
several reads.** Do not promise a graph revision, a stable event count or an
as-of view across requests. A task's version alone cannot validate history.

| Priority | Finding | Recommended disposition | Decision owner |
| --- | --- | --- | --- |
| Before listening | The host supplies a repository, but opening the current SQLite repository can write. | Start with a host-owned instance. Make any file-level promise a separate change. | Host and storage |
| Before listening | Graphs load all task rows, including private text. History limits constrain rows only. | Bound work before materializing large content and measure interference with writes. | Storage |
| Before listening | A stored string or object in the parent column can become a plausible tuple of names. | [Check the decoded container](#validate-the-parent-list-before-conversion) before projecting edges. | Storage |
| Before listening | Event types and identifiers cross the projection verbatim. | Establish a visible identifier policy and restrict event labels at the transport boundary. | Host and API |
| Before listening | Repository exceptions are narrowed, but some projection failures occur outside that handling. | Add a final safe error boundary and verify response shape before sending bytes. | API |
| Before publishing v1 | An independent event can use an engine label at version zero. | Keep journal observations separate from current task status and counts. | API and clients |
| Before publishing v1 | One exception covers several cursor failures. | Adopt one restart response for unusable tokens. Never guess the cause from its message. | API and clients |
| Before publishing v1 | The proposed event iterator hides page metadata. | Preserve a page operation for inspection and expose iteration as a convenience. | SDK |
| Later | Cross-request snapshots, discovery and writes require stronger guarantees. | Require separate use cases and designs before expanding authority. | Product and host |

### How to read this review

- [Existing boundary](#existing-boundary) describes the checkout and its tests.
- [Proposed v1 requests](#proposed-v1-requests) cover routing and admission decisions.
- [Response contract](#response-contract) specifies presence, identity and redaction.
- [History and concurrent reads](#history-and-concurrent-reads) defines traversal and recovery.
- [Error contract](#error-contract) maps Python behavior to proposed HTTP and client outcomes.
- [Resource limits](#resource-limits) separates output size from storage work.
- [Compatibility and client behavior](#compatibility-and-client-behavior) covers versioning and iteration.
- [Verification and rollout](#verification-and-rollout) gives acceptance fixtures and release decisions.
- [Python to HTTP decisions](#decisions-needed-at-the-python-to-http-boundary) identify checks that lose information if deferred.
- [Reference exchange](#reference-exchange-for-the-three-reads) follows one graph through detail and a changing page size.
- [Failure precedence](#failure-precedence-and-client-recovery) resolves overlapping errors and conflicting responses.
- [Review checklist](#review-checklist-by-release-boundary) includes a two-connection consistency exercise.

## Existing boundary

[ReadService](../../src/forgemind/readmodel.py) accepts a
[SqliteTaskRepository](../../src/forgemind/storage/sqlite.py) instance. It
has no HTTP dependency and takes no path. It constructs frozen, slotted
values containing scalars and tuples. The nested graph tasks use the same
projection as an individual task. Callers never receive a mutable core Task
through these methods.

| Method | Repository operation | Unit observed | Consequence for the caller |
| --- | --- | --- | --- |
| `get_task` | `get` joins one task to optional graph metadata | A committed task at one read | No graph identifier, node name or parent list is returned. |
| `get_events` | `event_window` joins task, anchor and rows | One ordered window with that read's version | A page can contain older transitions than the observed task state. |
| `get_graph` | `load_graph` joins nodes and tasks ordered by node name | One graph result from one statement | Re-fetching each task would lose the shared observation. |

The repository serializes access to its connection with a lock. Task commits
check the prior version, write the new snapshot and insert an event together.
Graph timers and an optional worker or review record participate in that
transaction. The separate `record_event` operation can append to the journal
without advancing a task. The [engine](../../src/forgemind/tasks/engine.py)
adds an event on transitions. Creation alone adds no event.

### What read-only means here

| Claim | Supported by this checkout? | Boundary |
| --- | --- | --- |
| The three queries do not dispatch work | Yes | No scheduler, gateway, bus publication or mutation is required by the read methods. |
| The service opens no database | Yes | Its caller supplies an already constructed repository. |
| The database file is opened read-only | No such guarantee | Construction configures WAL, initializes schemas and sets the user version. |
| No private text enters the reader process | No | Task and graph reads materialize full tasks. A failure can require parsing a payload. |
| The journal is a tamper-proof audit log | No | A file owner can modify it. The viewer reports observations of the selected store. |
| Graph and history share one transaction | No | The service exposes independent calls. |
| A server, SDK and plugin loader are available | No | These remain [roadmap](../roadmap.md) items. |

Use “inspection makes no task changes” for the first release. For a separate
file viewer, require a connection path that cannot create missing files,
change journaling mode, initialize tables or migrate versions. Test it against
an existing database with WAL state and a missing database. The existing
constructor cannot establish those guarantees.

### Direct evidence and remaining gaps

The [read model tests](../../tests/test_phase6_readmodel.py) cover creation,
empty history, frozen task assignment, missing resources, insertion order,
task-scoped cursors, page limits and failure reason filtering. They use an
in-memory repository. They do not by themselves establish graph consistency
across a restart, concurrent append behavior across connections, HTTP privacy,
request admission or browser compatibility.

The [scheduler tests](../../tests/test_phase2_graph.py) and
[recovery tests](../../tests/test_phase2_recovery.py) provide scenarios for
future projection fixtures. The [security notes](../security.md) describe the
sensitive data still present at rest. Keep those concerns visible when a test
passes solely because a field was left out of a serialized response.

## Proposed v1 requests

The following routes are design recommendations. The checkout has no route
handlers. Preserve the names from [next steps](next-steps.md) and use GET for
all three. A successful response is a single UTF-8 JSON object corresponding
to a projection. Omit a redundant success wrapper. Return a fixed error object
on a failed application request. Disable caching on both paths.

| Request | Required input | Optional input | Success | Absent resource |
| --- | --- | --- | --- | --- |
| `GET /v1/tasks/{id}` | One task ID path segment | None | 200 with TaskSnapshot | 404 |
| `GET /v1/tasks/{id}/events` | Same path segment | `limit` and `cursor` | 200 with EventPage, including when empty | 404 |
| `GET /v1/graph?graph_id=…` | One `graph_id` value | None | 200 with GraphSnapshot | 404 |

An empty event array carries the observed version. A bodyless success would
lose that distinction. Pagination uses a representation field and a normal
200 response. Clients never have to reconstruct a route from a returned link.

### Identifier decisions

**Graph ID.** [TaskGraph and Scheduler](../../src/forgemind/scheduler.py)
accept nonblank names and preserve the original string. A slash is legal.
Use one query value with UTF-8 percent encoding. For `release/東京` the
encoded value is `release%2F%E6%9D%B1%E4%BA%AC`. Decode once. Reject an
absent, repeated, invalidly encoded or all-whitespace value. Keep significant
spaces, case and Unicode normalization intact. A literal plus must survive
as a plus. Send it as `%2B` and encode spaces as `%20`.

Include an ID containing `&` and `=` in the fixture set. The entire value
must round-trip as one ID. An ID containing the literal characters `%2F` must
remain distinguishable from a slash. Log the route template without values.

**Task ID.** [Core models](../../src/forgemind/core/models.py) generate UUID
hex strings by default. A Python caller can provide a different string.
Avoid claiming that the repository enforces UUID syntax. For v1 propose a
single, nonempty segment of ASCII letters, digits, hyphen and underscore.
It covers generated IDs and rules out path ambiguity. Reject unsupported
custom IDs at the wire boundary. Check the same rule for graph-embedded IDs
so a successful graph cannot contain an unreachable task link.

The cost is reduced coverage for custom repositories. Inventory real IDs
before freezing the route. If other IDs are common, change the task locator
to a query value before v1 ships. Never silently trim, split or rename a task.
An operator should be able to paste a visible task ID into lookup unchanged.

**Event ID.** Require a nonempty, bounded string with a stable identity within
the store. Event IDs are never separate routes. Preserve them exactly during
presentation and cursor resolution. A repeated type or timestamp is valid.
A repeated ID in a traversal warrants investigation.

### Request validation order

1. The host rejects framing and target sizes beyond its configured limits.
   Check the configured authority and browser origin policy before any data
   access. A rejected request may terminate before reaching an API handler.
2. Require authentication for the data namespace before looking up a resource
   or resolving a cursor. Refuse unsupported methods. If returning 405, send
   the allowed method information described in [HTTP semantics](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.6).
3. Reject bodies, unknown query keys and repeated keys. Distinguish an omitted
   value from an empty one. Avoid treating repeated keys as an ordered list
   from which different components could pick different values.
4. Validate the ID and the size of the decoded parameters. For history, parse
   the limit as one to three ASCII decimal digits and pass an actual integer.
   Omission means 50. Reject a leading zero, a sign, fractions, whitespace and
   values above 200. Treat a present empty cursor as an unusable token.
5. Enforce read admission, call exactly the selected operation and validate
   the complete result before writing a success response. Encode only the
   approved fields. Never fall back to generic serialization of a Task.

For a valid ID with both an invalid limit and a bad cursor, report the limit
first. That matches the service. A malformed cursor can fail before a task
lookup. A syntactically valid token for a missing task reaches the repository
and yields missing resource. Test those paths separately.

### Local transport profile

Follow the [console sign-in sequence](phase6-console-comparison.md#authentication-and-local-access).
Use a dedicated host-issued bearer credential over trusted loopback HTTPS.
Keep the authority fixed in the SDK and browser. Decline redirects. A Python
client without an Origin header still supplies its credential. An explicitly
foreign browser origin is refused. Keep the listener off when configuration
is missing. Do not silently widen the bind address to make setup easier.

| Channel | Required control | Failure to exercise |
| --- | --- | --- |
| Request | Credential only in the authorization header | Credential in a query value cannot authorize a read. |
| Response | JSON media type and `Cache-Control: no-store` | Missing task and failed sign-in receive the same cache controls as success. |
| Diagnostics | Fixed route name, safe category and coarse timing | Framework errors and access logs omit request targets, IDs, headers and responses. |
| Shutdown | Retire the credential and stop admission | An old tab cannot continue to read a newly selected database. |

These are additional transport requirements. The in-process Python service
has no credential parameter and delegates access to the embedding host.

## Response contract

All fields below are required in v1, including those marked nullable. Omission
is a schema error. Tuples become arrays on the wire. A missing timer is JSON
null. Zero is an actual instant or count. Require finite Unix seconds for
times, including fractional values. Do not guess milliseconds from magnitude.

For portability, propose limiting counts and versions to exact nonnegative
integers through 9,007,199,254,740,991. This follows the interoperability
range in [RFC 8259 section 6](https://www.rfc-editor.org/rfc/rfc8259.html#section-6).
Reject booleans as counts. Reject invalid Unicode, duplicate object keys,
nonfinite numbers and out-of-range values before accepting the object.
Never silently round a version. These checks extend beyond the annotations
on the Python dataclasses.

### TaskSnapshot

| Field | JSON value | Meaning and validation |
| --- | --- | --- |
| `id` | String | Exact task identity. Match the request for a direct read. |
| `status` | String | The persisted stage. Preserve a future value for display. |
| `version` | Integer | Optimistic version local to this task, initially zero under normal creation. |
| `expert_id` | String or null | Visible expert identifier. Null means no expert ID is recorded. |
| `attempts` | Integer | Committed draft attempts. A call need not have returned. |
| `revisions` | Integer | Committed revision count. No feedback text accompanies it. |
| `input_tokens` | Integer | Recorded cumulative input usage for this task. |
| `output_tokens` | Integer | Recorded cumulative output usage for this task. |
| `deadline_at` | Number or null | Persisted deadline if present. Do not derive a remaining budget from absence. |
| `retry_at` | Number or null | Persisted retry time if present. Eligibility still depends on the coordinator. |

[TaskStatus](../../src/forgemind/core/models.py) currently includes `created`,
`assigned`, `running`, `submitted`, `reviewing`, `summarizing`, `completed`,
`failed` and `cancelled`. Only the last three are terminal. A newer server
could send an unfamiliar string to an older client. That client should display
it without inferring completion. The current SQLite decoder itself constructs
a TaskStatus and can reject unfamiliar stored values before projection.

Neither a failed task nor zero returned usage proves that no external work
occurred. [Muse](../../src/forgemind/muse/controller.py) can persist a worker
record on a budget failure. Model calls may fail before usage is available.
Keep billing, tool quotas and sandbox seconds outside the task totals.

### EventSnapshot and EventPage

| Object | Field | JSON value | Semantics |
| --- | --- | --- | --- |
| EventSnapshot | `id` | String | Stable identity for display and comparison. Preserve exact spelling. |
| EventSnapshot | `type` | String | The Python service preserves the stored label. Restrict public labels as discussed below. |
| EventSnapshot | `created_at` | Number | Recorded wall time. May tie or decrease between adjacent events. |
| EventSnapshot | `reason_code` | String or null | A mapped code or `unknown` for failure. Null for other event types. |
| EventPage | `task_version` | Integer | Task version observed in the page query. No individual event version is implied. |
| EventPage | `events` | Array of EventSnapshot | Zero through the requested limit, in insertion order. |
| EventPage | `next_cursor` | String or null | Continue only when a nonempty token is supplied. Null ends this traversal at this read. |

The task ID is implicit in the request. A client must associate the response
with that request even if the current selection changes. Neither object
contains actor, payload, review text, SQL position, total event count or
page number. Avoid guessing the number of remaining pages.

### Exact failure mapping

[The read model](../../src/forgemind/readmodel.py) checks the event type
first. Only `task.failed` qualifies. These are the complete current keys.
The left column describes internal input and never needs to cross the wire.

| Stored reason | Public code | Operator interpretation |
| --- | --- | --- |
| token budget exhausted | `token_budget_exhausted` | The controller applied a token limit. |
| time budget exhausted | `time_budget_exhausted` | A time check reached the configured limit. |
| draft budget exhausted | `draft_budget_exhausted` | The draft allowance prevented further work. |
| revision budget exhausted | `revision_budget_exhausted` | The requested revision exceeded the allowance. |
| worker interrupted | `worker_interrupted` | The controller recorded an interruption on recovery. |
| invalid worker result | `invalid_worker_result` | The returned result failed validation. |
| expert gateway error | `expert_gateway_error` | The worker path recorded a gateway failure. |
| review gateway error | `review_gateway_error` | The review path recorded a gateway failure. |
| summary gateway error | `summary_gateway_error` | The summary path recorded a gateway failure. |
| review rejected | `review_rejected` | The controller recorded rejection. |

The interpretations assume a normal controller transition. A public code
identifies a recognized value on a record. It cannot certify authorship or
show that the task still has a particular status. See the [independent append
case](phase6-console-comparison.md#when-the-journal-and-task-disagree).

A missing field, non-string, malformed JSON payload or unrecognized string
on a failed event normally yields `unknown`. A suffix or different case must
also fall through. Do not trim a reason, search inside it or include it in
a fallback error. On all other events, including `task.cancelled`, return
null even if a reason field was supplied.

### GraphSnapshot and GraphNode

| Object | Field | JSON value | Semantics |
| --- | --- | --- | --- |
| GraphSnapshot | `graph_id` | String | Exact decoded lookup value. The service uses the supplied argument. |
| GraphSnapshot | `nodes` | Array of GraphNode | The complete stored graph from one read. |
| GraphNode | `name` | String | Unique lookup key among nodes within this graph. |
| GraphNode | `parents` | Array of strings | Direct prerequisite names in the same graph. An empty array identifies a root. |
| GraphNode | `task` | TaskSnapshot | Exactly the same field contract as a direct task response. |

The SQLite query orders nodes by name. Scheduler input validation sorts
parents. Keep clients independent of that order. Use the names to resolve
edges and task IDs for history. Any table sorting is a presentation choice.
A dependency can refer to a node that appears later in the array.

Require a nonempty node set with distinct task IDs and names. Validate that
all parents resolve, no prerequisite is duplicated and the graph is acyclic.
[Scheduler validation](../../src/forgemind/scheduler.py) covers normal input,
but reading a graph does not rerun that validation. A manually altered store
can contain invalid topology. Fail a bad graph as a whole. A missing parent
would turn a blocked child into an apparently independent root.

### The remaining privacy decision

The proposed encoder should admit the engine's known transition labels and
use a fixed `other` label for unapproved standalone event types. Keep the
same ID and time. Reserve `task.failed` handling for the existing exact
match. A caller can still create a standalone event with a familiar label.
Treat the journal as recorded evidence without asserting verified authorship.

That transformation would be new at the wire boundary. [Today's projection](../../src/forgemind/readmodel.py)
copies type, event ID, task ID, graph names and expert ID. Define a host policy
for the provenance and size of those identifiers. Refuse unsupported identity
values without echoing them. An event ID must be safe to disclose in both the
returned row and its reversible cursor. Compare direct and wire fixtures with
this one proposed label transformation explicitly accounted for.

## History and concurrent reads

### What a continuation promises today

The service accepts an exact Python integer from 1 through 200. A boolean,
a float or a numeric string fails that check. An omitted cursor begins the
traversal. The implementation currently encodes the last returned event ID
as unpadded, URL-safe Base64 of UTF-8 with a `v1.` prefix. The decoder checks
ASCII, the prefix, a nonempty decoded ID and a canonical re-encoding. This is
an implementation detail for reviewers. Clients must preserve tokens verbatim.

The token contains no task version or durable row position. Storage resolves
the event ID and task together. It reads rows after the anchor by SQLite row
ID and requests one more than the requested limit. The service includes a
cursor only when that extra row exists. It encodes the last returned ID and
leaves the extra event for the next read.

| Observation | Service outcome | Consumer decision |
| --- | --- | --- |
| Existing task, no events | Empty tuple, observed version, null cursor | Show an empty history at this read. |
| Exactly 50 rows at the default limit | 50 rows and null cursor | End without issuing a speculative request. |
| 51 rows at the default limit | 50 rows and a continuation | Follow once to retrieve row 51 in a quiet store. |
| 201 rows at limit 200 | 200 rows and a continuation | Follow to retrieve the last row. |
| Anchor present at the current tail | Empty result and null cursor | Finish this traversal. |
| Wrong prefix, bad encoding or empty token | InvalidCursor before a query | Discard the token and offer restart. |
| Existing task with an absent or foreign anchor | InvalidCursor after the query | Give the same recovery instruction. |
| Missing task with a well-formed token | KeyError with a safe category | Leave the history view and resolve the task. |

A token can be constructed from a known event ID. It does not authenticate
its sender, encrypt identifiers, prove that a previous page was fetched or
bind a caller to a particular page size. The scoped lookup and access check
are essential. Do not ask clients to persist cursors as permanent bookmarks.

### Interleavings worth specifying

| Initial observation | Change between requests | Correct next observation | Unsafe shortcut |
| --- | --- | --- | --- |
| Graph embeds task at 4 | Review rejects and commits 5 | Detail can show 5. Refresh graph separately. | Update one node inside the earlier graph. |
| First page observed 4 | Another transition commits 5 | Continuation can carry 5 and older events. | Assign version 5 to every returned event. |
| First page observed 4 | A standalone event is appended | A later page can include it at version 4. | Suppress the read because the version is unchanged. |
| Final page has null cursor | Another event commits | A new traversal can see it. | Keep requesting the null cursor as though it meant “after the end”. |
| Page request times out | Events are appended before retry | Retrying the same cursor can return a different tail. | Append two replies for the same logical request. |
| Saved anchor no longer resolves | The database was replaced or edited | An unusable cursor can trigger a restart. | Claim a specific deletion or recover by row number. |

A successful traversal can extend while producers are active. Under normal
append-only operation, continuing from the last ID avoids replaying the
previous page. There is no fixed end marker for a changing journal. An export
requiring a reproducible cutoff would need its own design. A stable event ID
also cannot detect all external database edits or substitution of a store.

### Refresh rules for consumers

Use request identity as well as observed versions. A late equal-version
response can contain less history. Retire outstanding requests when task,
credential or traversal changes. During one session, keep the newest accepted
version per task. Handle contradictory snapshots of the same task at the same
version as an inconsistency requiring a new read.

Keep local receipt times for graph, task and page separate. None of these
responses supplies a server observation timestamp. A page version can
prompt a task refresh without changing its stored status on screen. A graph
has no top-level version. Taking the maximum of its child versions loses
changes to every other child. Reject a regressing graph as a whole. Avoid
conditional history reads keyed solely by task version.

The [console example](phase6-console-comparison.md#pagination-and-freshness)
walks through two page boundaries, a backwards clock and a post-tail append.
Use that example to check both SDK traversal and browser recovery.

## Error contract

### Existing Python distinctions

`_read` converts a KeyError raised by a repository call into a fresh
KeyError carrying `not_found`. Other ordinary repository exceptions become
ReadError carrying `read_failed`. The replacement is raised outside the
handler so the original exception context stays out of the public error.
The service raises ValueError for `invalid_limit` and a specific InvalidCursor
subclass of ValueError for `invalid_cursor`.

Two subtleties affect adapters. First, a broad ValueError handler would
swallow InvalidCursor and could misclassify a projection fault as bad input.
Second, graph assembly, scalar copying and cursor encoding occur outside
`_read`. A malformed result can still fail there. Only known input failures
should receive client error codes. Catch unexpected output failures at the
outer boundary and discard their text. A repository that uses KeyError for an
internal fault could also obscure that distinction. Reserve it for absence.

### Recommended wire mapping

Use an error object with a single required string field `code`. Let clients
choose translated text and recovery from the status and bounded code. No raw
reason, submitted value, nested exception, traceback or echoed URL belongs
in a public error. Host-level framing errors may lack JSON. Clients must be
able to fail safely without rendering a raw response body.

| Condition | HTTP | Proposed code | Browser or SDK action |
| --- | ---: | --- | --- |
| Missing or invalid ID syntax, duplicate or unsupported parameter | 400 | `invalid_request` | Correct input. |
| Invalid event limit | 400 | `invalid_limit` | Use an integer in range. |
| Missing, invalid or expired credential | 401 | `unauthorized` | Stop reads, clear private state and request a fresh credential. |
| Authority, origin or access policy denied by the host | 403 | `forbidden` | Stop reads, clear private state and review host configuration. |
| Resource absent | 404 | `not_found` | Check the ID. Do not manufacture empty data. |
| Unsupported method on a read route | 405 | `method_not_allowed` | Correct the caller. |
| Unusable cursor, including a missing anchor | 409 | `invalid_cursor` | Discard the cursor and begin again explicitly. |
| Request content exceeds the admitted size | 413 | `request_too_large` | Correct the request. These GET operations require no content. |
| Request target exceeds the admitted size | 414 | `uri_too_long` | Correct the locator or report an unsupported ID. |
| Graph exceeds the configured representation limit | 409 | `graph_too_large` | Offer direct task lookup. A history restart would be unrelated. |
| Unexpected projection, topology or encoding fault | 500 | `read_failed` | Stop automatic reads and report a safe category. |
| Repository read failed without a reliable transient classification | 500 | `read_failed` | Stop automatic reads. A later manual retry is possible. |
| Known temporary overload or unavailable host | 503 | `unavailable` | Browser backs off. SDK reports temporary failure to the caller. |

Include the appropriate bearer challenge on 401 as required by
[HTTP authentication semantics](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.2).
Return a generic refusal when rejection happens before the application can
identify a route. Never route an unsupported API version to the HTML shell.

Check the status before attempting to interpret the error object. A 401 or
403 ends the sign-in that issued the request even if the body is missing or
malformed. For 409, match both the operation and the code. An unknown pair
should produce a generic failure and stop automatic retries. Never use the
body of an error as a successful partial result.

### Three deliberate choices for review

1. **Cursor errors share one outcome.** The [plan](next-steps.md) mentions
   409 for stale cursors. The service does not distinguish stale from malformed
   or foreign tokens. Use a uniform restart instruction for InvalidCursor.
   A duplicate cursor parameter still fails ordinary query validation at 400.
2. **Graph size has a distinct code.** [HTTP 413](https://www.rfc-editor.org/rfc/rfc9110.html#section-15.5.14)
   concerns request content. An oversized stored graph can have a short ID.
   Propose 409 for a conflict with the graph's current size under this viewer
   policy. This is an application choice. Branch on `code` as well as status.
   A client that treats every 409 as a stale cursor needs updating before v1.
3. **Temporary failure requires evidence.** The repository wrapper deliberately
   hides diagnostics. A corrupt persisted value and a transient storage issue
   may look identical. Reserve 503 for failures the host can identify safely.
   Extending internal error categories later could improve retry decisions
   without exposing storage messages.

## Resource limits

### Where a small response can still require a large read

The task query selects a full task row including content later discarded.
The graph query fetches all matching task rows, the raw parent arrays and
the same private columns. A graph with few nodes can still have large
prompts and drafts. A graph with modest labels can have many edges. Counting
nodes after the current `load_graph` returns protects neither the database
connection nor the memory already allocated by the host.

The event query bounds returned rows with a lookahead. Failure payloads can
still be large. The schema's history index is on task ID and creation time,
while the window orders by row ID. A returned page of 50 carries no guarantee
that only 51 rows were examined. Inspect actual query plans and lock duration
at the beginning and end of large histories before promising latency.

### Recommended admission points

| Resource | Check before | Decision if exhausted | Measure in the prototype |
| --- | --- | --- | --- |
| Encoded request target and headers | Parsing and decoding | Refuse at the host boundary. | Bytes accepted and parser memory. |
| Decoded names, IDs and cursor | Repository lookup | Reject input outside the documented profile. | Largest legitimate fixture in UTF-8 bytes. |
| Concurrent work | Waiting for the repository lock | Return temporary unavailability when the queue is full. | Reader wait, writer delay and outstanding operations. |
| Node and parent data | Full graph materialization | Return a whole-graph size error. | Node count, edge count, aggregate bytes and peak allocation. |
| Stored failure content | Decoding a payload | Bound extraction or fail the read safely. | Largest payload parsed, including malformed data. |
| Serialized result | Committing success headers | Fail atomically if the bounded representation cannot be produced. | Exact transmitted bytes after JSON escaping. |
| Client traversal | Fetching another page | Respect timeout, cancellation and an optional page budget. | Requests, events retained and cumulative elapsed time. |

Choose host ceilings from measurements on the target machine. Apart from the
existing 50 and 200 page sizes, these are proposed controls. Avoid claiming
specific graph capacities without observing the contention they cause.

### Storage decisions before exposure

Prefer narrow read queries that select only projected columns. For graphs,
check bounded counts and bytes and retrieve the accepted rows in a common
snapshot. A separate count followed by an unrelated read can approve one
state and return another. Include edge data and per-field bounds. Reject the
entire graph if any bound fails. An omitted parent can change the diagnosis.

For events, avoid substituting the older `events` helper. It loads actor and
payload dictionaries for the entire journal and omits stable IDs and times.
Keep the task-scoped anchor and the one-row lookahead. Ensure any field bound
on an emitted event ID also permits its longer encoded cursor on the next
request. Test the largest legal ID through two pages.

A reasonable initial deployment limits expensive reads per repository and
coalesces refresh requests. A client timeout only ends the client's wait.
The host must account for work still running and release capacity when it
really finishes. Test with an active writer and an operator repeatedly
opening the same graph. Compare with the same writer workload alone.

## Compatibility and client behavior

### Keep four version concepts separate

| Version | Scope | Appropriate action |
| --- | --- | --- |
| HTTP major in `/v1` | Request and response interpretation | Choose a supported route and reject an unsupported major. |
| Task version | One task in one repository | Detect a committed state change or a regressing reply. |
| Cursor encoding prefix | Private continuation format | Send the token unchanged and handle an unusable token by restarting. |
| SQLite user version | Local storage format | Let the host decide whether it can open the repository safely. |

The Python package version is also independent of these values. A v1 client
can ignore an additive optional field. It must reject a missing required field,
an incompatible type, a changed unit or an invalid graph. An unfamiliar status
or future reason code is a display case. Avoid inferring completion or taking
a workflow action from an unfamiliar string.

Use the route major as the authoritative version in this proposal. Clients
select v1 explicitly. A URL with another major or a redirect to it must fail
before decoding. The bare success object has no independent version field.
If fixtures circulate outside their route context, record the route major in
the fixture manifest so consumers can reject mismatched data.

### Synchronous Python client

Keep the [planned client](next-steps.md) optional. Start with a supplied
transport, an explicit timeout and immutable return values. No task engine,
provider key, live model or database path is required to consume the API.
The same fixtures should be readable from an offline test transport.

| Proposed operation | Result | Tradeoff |
| --- | --- | --- |
| `get_task(id)` | One TaskSnapshot | No parent context. |
| `get_graph(graph_id)` | One complete GraphSnapshot | One bounded response can be refused for size. |
| `get_events(id, cursor, limit)` | One EventPage, with cursor optional and limit defaulting to 50 | Adds a public page operation beyond the initial SDK sketch. |
| `iter_events(id, page_size=50)` | Ordered EventSnapshot values | Convenient for scanning. Page versions and resumable boundaries are hidden. |

The page operation is useful when exact retry boundaries or observed versions
matter. Iteration can build on it. No automatic retry on a transport timeout
or 503 is needed. The caller should decide whether to wait or present stale
evidence. Keep redirects, diagnostic bodies and credentials out of exceptions.

### Iterator failure semantics

1. Validate the requested size before making a request. Fetch lazily. Avoid
   reading further when the caller stops consuming the current page.
2. Validate the complete page before yielding its first event. Reject a page
   larger than requested, a non-null continuation on an empty page, an empty
   token or a continuation already seen during this traversal. Check for
   duplicate IDs within the page and against earlier accepted pages.
3. Yield in received order. Equal timestamps and matching labels remain valid.
4. Stop at a null cursor. On timeout after page one, report that the scan was
   interrupted. Previously yielded events stay delivered. Starting a fresh
   iterator can yield those same events again.
5. Signal an invalid continuation explicitly. Silent restart can duplicate
   events and leave the caller unaware that observations came from two scans.

Remembering every ID consumes memory proportional to history length. For very
large journals, prefer the page operation and a caller-managed record of seen
IDs or a finite traversal budget. Never present a budget stop as end of history.
A repeated cursor check alone cannot bound a journal receiving new entries.

### Future observer boundary

The [planned observer](next-steps.md) can use the same redacted event fields
and reconcile known tasks through pages. It also needs a task association.
The current EventSnapshot has none because its caller supplied the task ID.
An observer consuming mixed tasks needs a trusted host envelope identifying
the task or a separate subscription per task. Never infer ownership from the
event type, a graph name or the last task seen by the callback.

If the host drops a notification for an entirely unknown task, the three
reads provide no task discovery mechanism. Recovery then requires the host to
supply the set of task IDs to reconcile. Document this limit before promising
reliable counters. Keep observer delivery, tool grants and write authority
separate from API authentication.

The [current bus](../../src/forgemind/events.py) deep-copies a TaskEvent for
each listener and can log its ID if a callback fails. That copy still holds
actor and payload. Project the event in a trusted host adapter before placing
it on an observer queue. Account for logging outside the viewer as well. A
viewer that promises to omit IDs from its own diagnostics cannot make that
promise on behalf of every subscriber in the host.

## Verification and rollout

The following fixtures are a proposed acceptance plan. They describe expected
observations. They are separate from the existing Python test coverage.

### Reference values for the restart investigation

Use a synthetic four-node graph and a scripted first-review rejection on
`checks`. Stop the coordinator after it settles. Save the expected graph and
individual task fields from the same quiet repository. Reopen a disposable
copy using the host's normal lifecycle. Compare all public fields, including
the IDs generated during setup. Avoid expecting identical random IDs across
two separately created runs.

| Node | Parents as a set | Final status | Version | Event evidence for this fixture |
| --- | --- | --- | ---: | --- |
| prepare | Empty | completed | 6 | Entered summarizing and then completed. |
| checks | prepare | failed | 5 | Entered reviewing and then failed with `review_rejected`. |
| package | prepare | completed | 6 | Completed independently of the rejected sibling. |
| publish | checks, package | cancelled | 1 | A cancellation with null failure code. |

For `checks` at page size two in this quiet fixture, expect assigned and
running, then submitted and reviewing, then failed. Every page observes
version 5. Only the last page has a null cursor. The operator can identify
an unmet prerequisite without access to the review, actor or cancellation
payload. Verify that the API never substitutes graph names for task IDs.

### Fixture matrix

| Case | Setup | Required observation |
| --- | --- | --- |
| Creation | Persist one new standalone task. | Version zero, null expert and timers, zero counters, empty history, successful task read. |
| Revision | Request one revision, then approve with no worker retries. | Two `task.assigned` events record initial assignment and reassignment. Expect two attempts, one revision and completion at version 10 without feedback text. |
| Retry | Schedule a delayed retry on a graph task. | Absolute retry and deadline round-trip separately. Revisions do not advance for that retry. |
| Failure codes | Exercise all ten exact keys plus variants and malformed payloads. | Known codes agree with the mapping. Other failures show `unknown`. Nonfailures show null. |
| Empty versus missing | Read an existing task with no events and a missing task. | Only the former returns a page. |
| Page sizes | For limits 1, 50 and 200 read exactly that many events, then repeat with one extra event. | Only the longer journal has a continuation. The extra event begins the next page. |
| Input types | Use a boolean and a float in process, then omitted, empty, zero-padded and fractional limit values on the wire. | Only absence selects the default. The HTTP grammar rejects zero padding before converting the value to an integer. |
| Clock rollback | Record equal times and a decreasing time across a boundary. | IDs stay in insertion order. |
| Task ownership | Supply a cursor issued for a different existing task. | Same error as another absent anchor. No foreign metadata. |
| Concurrent commit | Write one transition from another connection between pages. | Page versions may advance. No repeated or skipped row in an append-only traversal. |
| Standalone append | Record an event after a full final page. | Null cursor ended the earlier read. A new traversal sees the event at the same version. |
| Graph identity | Use a slash, a literal plus, percent text and Unicode in graph names. | Each request selects its exact record with no double decoding. |
| Broken graph | Introduce a missing parent or cycle in a disposable fixture. | The API refuses the complete result with a safe error. |
| Large result | Independently exceed edge, name and response budgets. | No partial success or misleading root appears. Measure work before rejection. |
| Private content | Insert visible and private markers into their respective fields. | Only the permitted marker appears on authorized surfaces. No markers in diagnostics. |
| Standalone label | Use private free text as an event type. | Current direct read preserves the label. The proposed wire result substitutes `other`. |
| Authentication | Omit credentials, expire them between pages and try a denied origin. | No repository lookup on refusal. Browser clears earlier results. |
| Recovery routing | Return both proposed 409 codes and a 403 with an unreadable body. | Only an unusable history cursor prompts history restart. The graph error offers task lookup. The refusal clears all views. |
| Decoder errors | Return malformed JSON, duplicate keys, invalid numbers or missing required fields. | Reject the response without rendering a raw body or accepting a partial page. |
| Forward compatibility | Add an optional field and an unfamiliar status. | Clients ignore the field, preserve the status and infer no completion. |
| Iterator interruption | Time out on page two or repeat a cursor from two pages earlier. | Report the interruption without silent restart or looping. |
| Quiet inspection | Measure versions, event IDs, provider calls and observer deliveries before and after inspection. | All are unchanged. No recovery operation was invoked. |

### Release sequence and rollback

1. Agree on identifier coverage, event label policy, graph size errors and
   the cursor recovery rule. Record expected values and error classes for
   direct reads and proposed wire reads in one fixture manifest.
2. Demonstrate bounded reads using a disposable version 1 store. Compare
   writer latency, memory and failure behavior with the viewer disabled and
   enabled. Record the host settings that make the comparison reproducible.
3. Exercise the opt-in service and browser against the same cases. Include
   the [keyboard path](phase6-console-comparison.md#keyboard-walkthrough),
   the interrupted review and an offline startup without model credentials.
4. Verify the optional SDK in a clean environment with an injected transport,
   then against the local host. Confirm that an existing library consumer
   still works without importing a client or starting a listener.
5. Run the [contributor checks](../../CONTRIBUTING.md) and the
   [paired offline evaluation](../evaluation.md) for implementation changes.
   Investigate changes in outcomes, usage or provider calls before rollout.
6. On regression, disable the listener, retire its credential, stop queued
   work and clear open views. Leave the original host and CLI usable. Keep
   schema migration out of the first viewer rollout so rollback does not
   require rewriting the store.

### Decisions to defer

A list endpoint would disclose work across graphs and need its own filtering,
retention and authorization policy. An export would need a consistent cutoff,
a policy for identifiers and a destination the operator controls. A live stream
would need reconnection and missed-event semantics beyond local bus delivery.
None is required to complete the known-ID investigation.

Submission, approval, cancellation and recovery change execution authority.
Review them separately with durable request identity, admission limits,
version conflicts, cross-process ownership and a plan for a lost response
after a commit. A read credential must never authorize a repeated provider
call or a tool operation.

## Decisions needed at the Python to HTTP boundary

The safest way to review the proposal is to follow one anonymous fixture
through each layer. The following decisions narrow what the host promises.
They are recommendations for the first HTTP release. The in-process service
continues to have the behavior described in [Existing boundary](#existing-boundary).

| Decision | Keep from Python | Add before publishing HTTP | Consequence for the operator |
| --- | --- | --- | --- |
| Identity | Exact names and IDs | Check that every accepted ID can survive its next use. | A task discovered in a graph is addressable. |
| Topology | One graph read | Validate the stored parent container before conversion and the resulting edges before display. | A malformed list cannot turn a dependent into a root. |
| State | Task fields as recorded | Keep task and page observations independent in both clients. | A journal label alone never changes a status. |
| Disclosure | Explicit field projection and exact failure mapping | Apply a bounded event vocabulary and an identifier policy. | Other event types remain countable without disclosing their text. |
| Failure | Narrow repository diagnostics | Distinguish invalid requests, unavailable storage and unusable output. | The client offers a corrective action only when it has evidence for it. |
| Capacity | Bounded event row count | Admit bounded work before expensive reads and bound the final encoding. | An accepted page can be displayed and continued. |

### Validate the parent list before conversion

[Storage](../../src/forgemind/storage/sqlite.py) decodes the parent column
as JSON. [Graph construction](../../src/forgemind/readmodel.py) then copies
the iterable into a tuple. The decoded value can lose its original type at
that point. The type annotation on the repository method does not inspect
the data already on disk.

Consider a graph with three nodes named `a`, `b` and `join`. These are
hypothetical stored inputs for a disposable fixture. The scheduler's normal
submission path supplies a proper array.

| Stored parent value for join | What can reach the projection | What a late topology check could miss |
| --- | --- | --- |
| An array naming a and b | Two names, a and b | Correct case |
| The string `ab` | Two characters, a and b | The corrupt value now looks like two valid edges. |
| An object with keys a and b | Two keys, a and b | The object values and original container have disappeared. |
| An empty string or empty object | Empty tuple | The join appears to be a root. |
| JSON null | Conversion can raise outside the repository wrapper. | A generic client-input handler could blame the caller. |
| An array naming a twice | Two copies of a | Both names resolve, but the prerequisite is duplicated. |

Validate the decoded container while it is still available. Require an array
of nonblank strings before copying it. Check unique names, distinct parents,
resolvable references, unique task membership and acyclicity on the complete
accepted result. Keep the operation independent of scheduler recovery. A
well-formed public graph cannot prove that a missing node was never deleted
from the store. Limit the guarantee to the data observed in this read.

### A journal row cannot certify a transition

The [five-row console example](phase6-console-comparison.md#when-the-journal-and-task-disagree)
uses an existing fixture in which a version-zero task can have failure rows.
The independent append path matters for compatibility as well as presentation.

- A decoder that enforces “event count equals version” will reject valid data.
- An iterator that stops after seeing the current task version's worth of
  rows can silently omit independent records.
- A validator that treats a known failure label as proof of a failed task
  could reject a legitimate graph or change its parent summary.
- A counter that deduplicates event IDs can count distinct failure records.
  Counting distinct failed tasks requires task identity and a status read.

The [task engine](../../src/forgemind/tasks/engine.py) records the destination
status as the event label on each transition. Its reachable destination
labels are `task.assigned`, `task.running`, `task.submitted`, `task.reviewing`,
`task.summarizing`, `task.completed`, `task.failed` and `task.cancelled`.
Use these eight exact strings for the initial HTTP vocabulary. Creation
itself emits no transition. Map other well-formed labels to `other`. Keep
`reason_code` null for that category. A future addition needs a disclosure
review before joining this list.

### Public values must survive a second request

An ID can pass a local string check and still fail when embedded in a URL.
Review the longest accepted value through the actual routing and encoding
layers. Include the route prefix, other query fields and configured limits
on the whole target. Apply the same exercise to SDK and browser requests.

| Value accepted on a successful read | Next use that must fit |
| --- | --- |
| Task ID in a graph | Both task detail and the longer history route with a maximum permitted query |
| Event ID at a nonfinal page boundary | The cursor carrying its encoded value on the next history request |
| Node name with non-ASCII text | An exact match in every parent reference and in the visible table |
| Graph ID with slash and percent characters | A fresh lookup after a restart with a single decoding step |

For the current encoding, an ID of 32 ASCII bytes occupies 43 characters in
unpadded Base64 and 46 including the prefix. A 33-byte ID takes 44 characters
plus the prefix. Compute the budget from UTF-8 bytes. A rule counting visible
characters would underestimate some legal values. The example explains how
to size the host. The public client should treat the entire cursor as opaque.

## Reference exchange for the three reads

Use this synthetic case to walk through a browser, an SDK and a direct
service read side by side. It specifies values in tables so a reviewer can
check presence, ordering and scope without adopting a serialization library.
The IDs, times and counts are invented. They do not describe the output of a
particular mock provider. Use one stable fixture store throughout the exchange.

### Read one · select a graph

Look up `release/東京` using the [graph query](#identifier-decisions). Expect
a graph object carrying that exact decoded ID. Use the following rows in the
order produced by the current storage query. Clients may display them in a
different order. Validate the full embedded task contract for every row.

| Node | Parents | Task ID | Status | Version | Attempts | Revisions | Input | Output |
| --- | --- | --- | --- | ---: | ---: | ---: | ---: | ---: |
| checks | prepare | t-checks | failed | 5 | 1 | 0 | 20 | 5 |
| package | prepare | t-package | completed | 6 | 1 | 0 | 40 | 10 |
| prepare | Empty array | t-prepare | completed | 6 | 1 | 0 | 30 | 6 |
| publish | checks, package | t-publish | cancelled | 1 | 0 | 0 | 0 | 0 |

All four retry times are null. The three tasks that entered assignment have
expert ID `worker-1` and deadline 700. The unstarted join has a null expert
and a null deadline. The retained deadline on a completed or failed task is
a recorded value. It cannot justify a countdown on a terminal task.

Check that the response contains four tasks, four directed edges and one
root. A traversal starting at the join encounters `prepare` twice along
different paths. Both paths must resolve to the same task ID. The input and
output totals agree with the [worked usage example](phase6-console-comparison.md#a-calculation-that-changes-the-layout).

### Read two · open the unsuccessful parent

Read `t-checks` from its task route. Before issuing that request, select the
ID from the accepted embedded task. The node name `checks` is a different
string and could itself be a legitimate task ID for an unrelated record.

| Consistency check | Expected in this quiet fixture | What would require investigation |
| --- | --- | --- |
| Identity | `t-checks` on both reads | A response identifying another task |
| Status and version | Failed at 5 in both representations | A different status at the same version |
| Counters | One attempt, zero revisions, 20 input and 5 output | An omitted zero or totals changed by rendering |
| Times | Deadline 700, retry null | Converting seconds twice or inventing a retry time |
| Assignment | `worker-1` | Substituting a reviewer identity |
| Field set | Exactly the ten approved fields on the initial producer | Including graph metadata, prompt, feedback or summary |

Use an exact field-set check on the producer's versioned example. A reader's
forward-compatibility check has a different purpose. Give that reader a copy
with an additional optional field and confirm that it ignores the addition.
This allows deliberate evolution while catching accidental disclosure from
generic serialization on the producer.

### Read three · follow a changing page size

Read the events for `t-checks`. For this fixture give the five events the
IDs below. The last two share a time and the third precedes the second by
wall clock. Only the last event has a non-null reason code.

| Event ID | Type | Unix seconds | Reason code |
| --- | --- | ---: | --- |
| e-a | `task.assigned` | 100 | null |
| e-b | `task.running` | 101.5 | null |
| e-c | `task.submitted` | 101 | null |
| e-d | `task.reviewing` | 102 | null |
| e-e | `task.failed` | 102 | `review_rejected` |

| Request | Limit | Expected IDs in order | Version | Continuation |
| --- | ---: | --- | ---: | --- |
| Initial read without cursor | 2 | e-a, e-b | 5 | Token returned after e-b |
| First continuation using that token | 1 | e-c | 5 | Token returned after e-c |
| Second continuation using the new token | 2 | e-d, e-e | 5 | null |
| Independent read with default limit | 50 | e-a, e-b, e-c, e-d, e-e | 5 | null |

The requested size can change because the current cursor resolves an event,
independently of the old limit. Preserve that property in v1 unless a future
cursor design explicitly revises the contract. A convenience iterator may
keep its configured size throughout. The page operation tests this flexibility.

### Change one fact and repeat

Append one new, host-approved synthetic event with ID `e-f` and an unfamiliar
type after the last response. The old response remains valid. Read again
using the earlier token after `e-c` and limit two. The IDs are still `e-d`
and `e-e`. The version is still 5. The response now has a continuation. The
extra read returns `e-f` as `other` with a null reason and ends the traversal.

This is a controlled service experiment. The normal console starts a fresh
traversal after reaching a null cursor. The experiment demonstrates why even
a cache comparing the request, task version and every returned event ID could
miss a change to the continuation field.

## Failure precedence and client recovery

The [error table](#recommended-wire-mapping) names outcomes. The examples
below resolve cases where several outcomes might apply at once. Assume a
recognized v1 data route and a request within framing limits unless the
case says otherwise. These are proposed adapter decisions.

### Inputs that fail more than one check

| Situation | Winning outcome | Data read? | Why the distinction matters |
| --- | --- | --- | --- |
| Oversized target and no credential | Host framing refusal, normally 414 | No | The application might never receive a parsed request. |
| Foreign origin and a missing task | 403 `forbidden` | No | The caller has no right to a resource lookup. |
| Expired credential and a bad limit | 401 `unauthorized` | No | Stop even if the client can repair the limit. |
| Two cursor values and an out-of-range limit | 400 `invalid_request` | No | Query shape is checked before individual values. |
| Bad limit and empty cursor | 400 `invalid_limit` | No | Parameter validation follows the Python operation. |
| Single empty cursor and a missing task | 409 `invalid_cursor` | No | The cursor is unusable before any repository lookup. |
| Canonical nonempty token and a missing task | 404 `not_found` | Yes | Without the task there is no history to restart. |
| Existing task and a well-formed token belonging to another task | 409 `invalid_cursor` | Yes | The anchor cannot be resolved for this task. |
| Graph ID unsupported in the request | 400 `invalid_request` | No | The caller can correct the locator. |
| Supported graph ID with an unusable stored task ID | 500 `read_failed` | Yes | The operator cannot repair a stored value by editing the graph lookup. |
| Oversized graph returned by a small lookup | 409 `graph_too_large` | Bounded check | A graph conflict has no history recovery action. |
| Invalid parent container in an admitted graph | 500 `read_failed` | Yes | The result cannot be interpreted safely. |

The history cases assume read capacity is available. A host refusing new work
under load may reject an operation before the Python decoder runs. Keep that
outcome separate from invalid input. Do not infer whether a task exists from
an admission failure.

### When the status and body disagree

Treat the response as a whole before changing the visible data. Credentials,
identifiers, bodies and intermediate decoder errors stay out of user-facing
diagnostics. An HTTP response with a missing or invalid body can still carry
enough information to stop a read safely.

| Observation | Browser disposition | SDK disposition |
| --- | --- | --- |
| 200 with an HTML page | Keep the prior authorized result dated. Report an unexpected response. | Report a protocol error. |
| 200 with a task on the graph route | Reject the body. Keep the existing graph intact. | Report a protocol error. |
| 200 with an empty cursor string | Reject the entire page. Preserve the previous boundary. | Fail before yielding any row from that page. |
| 200 with a new optional member | Use the required fields and ignore the addition. | Decode only supported members. |
| 401 or 403 with an unreadable body | Apply the refusal to the sign-in that issued the request. | Raise an authorization error. |
| 404 with an HTML shell | Explain that the endpoint could not be confirmed. | Avoid claiming that a specific graph is absent. |
| 409 with a code for the wrong operation | Stop and show a generic conflict. | Report an unexpected response. |
| 503 with an unreadable body | Apply bounded backoff if this view is still active. | Report temporary unavailability. |
| Connection ends midway through a success body | Keep prior data and offer retry. Never commit partial rows. | Report interruption and leave previously yielded pages delivered. |

See the [two scopes for late responses](phase6-console-comparison.md#two-scopes-for-late-responses)
for the case where access ends while the operator changes tasks. Processing
an authentication refusal requires a matching sign-in. A successful body
also needs a matching selection and a current request.

### Representation limits without silent truncation

Use `graph_too_large` only for a measured graph limit. For v1, size the task
and history policies so the largest approved task and a full 200 approved
rows, including a continuation, can be encoded within their response bounds.
If that cannot be achieved on the host, revise the advertised limits before
enabling the profile. Do not silently return fewer events with a null cursor.

If an individual stored field exceeds its approved budget, or an otherwise
accepted task or page cannot be encoded safely, fail that operation with
`read_failed`. This includes private failure content that would exceed a
bounded extraction step. A failure that was never examined is distinct from
a successfully examined failure with an unrecognized reason. Do not ask a
client to keep reducing the page size when one item is unrepresentable.

### Limits on history guarantees across maintenance

The current anchor survives changes to the numeric position of a row only
in the sense that the next query resolves the ID again. Meaningful continued
traversal still assumes a stable task, unchanged relative order and retained
history. An operator cannot identify every replacement of a database from a
task version or a cursor alone.

Make the host responsible for ending the viewer session before changing its
repository. Drain admitted reads against the previous instance and clear the
old access context. After a replacement, require fresh authorization and a
new lookup. A future service meant to survive transparent store substitution
would need an explicit repository identity and a compatible cursor lifetime.

## Review checklist by release boundary

Review the smallest component that can establish each property. The first
column names a proposed exercise. The second identifies observations that
can be made without a browser. The third explains what remains for the next
consumer. Use the [existing tests](../../tests/test_phase6_readmodel.py) as a
starting point. The table makes no claim that the additional checks have run.

| Exercise | Evidence available at this boundary | Evidence still needed |
| --- | --- | --- |
| Direct task read after terminal failure | Compare all projected values against a committed task with a saved draft. | The response encoder and failure logger also exclude the draft. |
| Direct paging through a concurrent transition | Read the same task through a second connection. A page must agree with one committed state. | The client distinguishes its page version from its separate task read. |
| Direct graph read from a reopened fixture | Compare the complete node-to-task mapping, parents and timers against the saved original. | The diagram and table preserve the same relations through filtering. |
| Host admission and shutdown | Observe accepted operations, pending work, writer delay and completion after a client timeout. | An expired or retired sign-in cannot restore a late result. |
| Encoder under size pressure | Check bounded extraction, bytes after escaping and absence of partial success. | The operator sees the correct recovery for the affected operation. |
| SDK with an injected transport | Check discrimination of input, absence, conflict, authorization, temporary and protocol errors. | The real transport respects the same origin, timeout and diagnostic policy. |
| Optional observer | Compare recorded IDs with the pages of a known task after a lost notification. | A host must supply the set of tasks and define exactly what the counter counts. |

### A concurrent read with a falsifiable result

Stop the driver at version 4 in reviewing, with exactly four transition
records. Use a first page of four. Arrange for a second connection to commit
a rejection as the reader asks for that page. Use a fixture with no separate
appends. The order of operations is deliberately unconstrained.

| Task version returned on the page | Visible rows | Continuation | Verdict for this specific fixture |
| ---: | --- | --- | --- |
| 4 | First four | null | Valid observation before the commit |
| 5 | First four | Present | Valid observation after the commit |
| 4 | First four | Present | Inconsistent. The fifth row was not present at version 4. |
| 5 | First four | null | Inconsistent. The commit added the fifth row with the task change. |

Repeat with a standalone append instead of the transition. Both valid
observations now have version 4. This second exercise prevents an overly
strict client from turning a useful concurrency check into a universal rule.
Use a fresh traversal if the earlier response ended without a cursor.

### Release decision

Keep the host-supplied read service as the reference for projection fixtures.
Before exposing a listener, resolve the parent-container check, field admission,
response budgets, credential lifecycle and safe errors. Before calling the
wire contract stable, make both consumers pass the reference exchange and the
failure cases with the same interpretations. The [console experiments](phase6-console-comparison.md#how-to-test-the-ranking-before-committing-to-a-larger-console)
then determine whether a more complex history or notification API would solve
an observed operator problem.
