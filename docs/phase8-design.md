# Phase 8 design: memory, retrieval and evaluation

**Status: proposed design, Phase 8, reviewed Round 3 of 3 on 2026-12-16; not implemented.**
This design targets the supplied checkout after Phase 6 operator reads/plugins.
Section 2 records current behavior; later sections are proposals. Defaults and gates are targets, not measured results.
The paired [Phase 8 test plan](phase8-test-plan.md) defines case-level setup, oracles and acceptance details.

## 1. Goals, boundaries and principles

The goal is useful, attributable local recall with measurable retrieval quality and explicit data removal.
Preserve the working -> independent verification -> long-term promotion gate.
Add bounded retrieval and host-selected prompt context without treating remembered text as authority.
Make retention, index rebuilding and offline evaluation reproducible on a single operator's machine.

| Principle | Proposed decision |
| --- | --- |
| Local first, offline capable | SQLite is authoritative; lexical retrieval needs no service, API key or third-party Python package. |
| Optional acceleration | Local embeddings require an explicitly configured adapter and local model files; no automatic download or remote fallback. |
| Evidence before trust | Retrieval, positive feedback and repeated model agreement cannot verify or promote a proposal. |
| Host owns identity/auth | The host supplies authenticated principals, authorization and evidence validation; names alone prove nothing. |
| Secrets never in memory | Reject known secret patterns before persistence/indexing; the host remains responsible for identifying sensitive input. |
| Explicit reuse | Context injection defaults off; the host selects scope, destination, stage and token budget. |
| Deterministic testability | Inject wall clock, monotonic clock, ID generator, tokenizer and embedding adapter; pin every ranking configuration. |
| Explainable selection | Return immutable provenance, branch ranks, weights, exclusions and citations alongside text. |
| Isolation | One dedicated database and adapter/cache instance per trust boundary, selected by the host. |
| Bounded work | Cap query size, candidate count, context size, concurrency and maintenance batches. |

Non-goals: a distributed knowledge service, autonomous self-improvement, automatic tool execution from procedures,
authentication/accounts, universal natural-language truth detection, or proof of secure storage-device erasure.
Phase 8 does not add public memory HTTP endpoints or let Phase 6 observers retrieve memory bodies.
It does not infer authorization from a stored claim or automatically transfer parent task context across graphs.
An external vector database, remote embedding service and learned reranker remain deferred alternatives.

Success means measured, attributable retrieval with no safety regression, no weakened promotion gate,
bounded context with inspectable sources, and tested removal from every derivative actually enabled.
The first implementation keeps the current small-collection lexical scan and adds policy-aware filtering,
citations, retention and deletion. FTS acceleration is a profile-gated 8.3 option under the measured trigger in 4.1;
local vectors are a conditional 8.5 profile requiring the quality and owner gates in 4.2.
Owner decisions in section 12 can adjust defaults; they do not turn this proposal into implemented behavior.

## 2. Exists today: current-state audit

The following claims were checked against code and tests, not inferred from roadmap phase names.
Paths are relative to the repository root; method names identify the relevant implementation.
In this audit, `memory.py` means `src/forgemind/memory.py`, `evaluation.py` means
`src/forgemind/evaluation.py`, and `storage/sqlite.py` means `src/forgemind/storage/sqlite.py`.

| Area | Exists today, with source | Concrete limitation |
| --- | --- | --- |
| Composition | `build_controller` shares `repo.memory` with Muse; [memory.md](memory.md) documents shared connection, lock and lifetime. | Memory contention can delay task reads/writes on that repository. ([bootstrap.py](../src/forgemind/bootstrap.py), [memory.md](memory.md)) |
| Layers/TTL | `remember` defaults to 3,600 seconds; `promote(..., ttl=None)` defaults to indefinite long-term copies. | No layer-specific long-term retention policy. ([memory.py](../src/forgemind/memory.py), [memory.md](memory.md)) |
| Explicit capture | `remember_result` reads a completed persisted result, expert and task version, with attribution checking. | Ordinary runs do not store memory; review approval alone is insufficient evidence. ([controller.py](../src/forgemind/muse/controller.py), [test_memory.py](../tests/test_memory.py)) |
| Prompt context | Runtime passes prompt/feedback; memory reuse is host initiated. | No automatic retrieved memory context or memory-driven provider call. ([agent.py](../src/forgemind/runtime/agent.py), [memory.md](memory.md)) |
| Input bounds | Content is capped at 256 KiB; evidence/query at 4,096 bytes; key/identity/source at 512 bytes. | These are size checks, not secret detection or redaction. ([memory.py](../src/forgemind/memory.py), [models.py](../src/forgemind/core/models.py)) |
| Verification | One independent normalized verifier, nonblank evidence and confidence in (0,1] are required; assessment is write-once. | The host authenticates identities and judges evidence; the store cannot establish model independence. ([memory.py](../src/forgemind/memory.py), [memory.md](memory.md), [security.md](security.md)) |
| Promotion | An active verified working row is copied with a new ID/time/parent while retaining evidence, author, source and verified time. | The caller selects the destination; procedures are inert text. ([memory.py](../src/forgemind/memory.py), [test_memory.py](../tests/test_memory.py)) |
| Replay/conflict | A live normalized key/layer with exact content replays original provenance/TTL; changed content raises `MemoryConflict`. | Same-key protection is not cross-key contradiction detection. ([memory.py](../src/forgemind/memory.py), [memory.md](memory.md)) |
| Attribution | `require_attribution=True` also checks normalized author and exact source; task capture enables it. | Ordinary replay may return another author's original row. ([memory.py](../src/forgemind/memory.py), [test_phase3_review.py](../tests/test_phase3_review.py)) |
| Search scope | Search defaults to active long-term rows; `layer=WORKING` opts into drafts. | Only one layer filter; no confidence/source/time filters or context policy. ([memory.py](../src/forgemind/memory.py), [memory.md](memory.md)) |
| Lexical scoring | `_terms` makes a set of case-folded Unicode `\w+` words. Hits = 2×query/key intersection + query/content intersection. | Repetition has no effect; no stemming, phrase, substring, source/evidence or semantic matching. ([memory.py](../src/forgemind/memory.py), [test_memory.py](../tests/test_memory.py)) |
| Ranking | Orders by hits, confidence, creation time, then ID; returned score is hits + confidence/2. | Ordering compares raw confidence separately; it is uncalibrated. ([memory.py](../src/forgemind/memory.py), [memory.md](memory.md), [test_phase3_review.py](../tests/test_phase3_review.py)) |
| Search execution | `_active` seeks NULL/future expiry ranges; `_matches` tokenizes eligible rows under the repository lock; `nsmallest` keeps top k. | Full scan of active content, about O(text bytes + N log k); no FTS/embedding index. ([memory.py](../src/forgemind/memory.py)) |
| Schema/indexes | Schema defines `memories`, `memory_lookup(layer,key,expires_at)` and `memory_expiry(layer,expires_at)`. | No content digest, retrieval index, relation or deletion table. ([memory.py](../src/forgemind/memory.py)) |
| Expiry | `get`/`verify`/`promote` require expiry > now; search also excludes equality. Expired keys can be reused. | Expired bytes remain; no retention/deletion; a promoted child survives parent expiry. ([memory.py](../src/forgemind/memory.py), [test_memory.py](../tests/test_memory.py)) |
| Identity safety | NFC/casefold independence checks reject equivalent author/verifier identities; invalid long-term rows are excluded from search. | A legacy row remains readable by ID as unverified. ([memory.py](../src/forgemind/memory.py), [test_phase3_review.py](../tests/test_phase3_review.py)) |
| Concurrency | Mutations use connection lock + `BEGIN IMMEDIATE`; SQLite serializes competing writes. | Lock is per repository; no maintenance coordinator or cancellation API. ([memory.py](../src/forgemind/memory.py), [memory.md](memory.md)) |
| Storage versions | Writable repositories accept `user_version` 0/1; read-only open requires 1 and does not create tables. | No layout migration framework. ([sqlite.py](../src/forgemind/storage/sqlite.py)) |
| Privacy | No automatic redaction, application encryption or task-history purge; newly created DBs use owner-only permissions. | Memory may duplicate sensitive task text; WAL, logs and backups can retain copies. ([security.md](security.md), [sqlite.py](../src/forgemind/storage/sqlite.py)) |
| Phase 5 evaluation | Six scripted cases use fresh in-memory controllers and `ReplayGateway`. | Measures workflow behavior, not live model or retrieval quality. ([evaluation.py](../src/forgemind/evaluation.py), [evaluation.md](evaluation.md), [test_evaluation.py](../tests/test_evaluation.py)) |
| Baseline comparison | Each case checks lost success, lower review agreement and extra tokens; latency is optional. | Cheaper incorrect answers still regress; no retrieval/promotion/staleness gates. ([evaluation.py](../src/forgemind/evaluation.py), [test_evaluation.py](../tests/test_evaluation.py)) |
| Phase 6 reads/plugins | Operator/SDK/observer surfaces are read-only and redacted. | Observer registration grants no memory-body access or write authority. ([roadmap.md](roadmap.md), [security.md](security.md)) |

In `tests/test_memory.py`, searching repeated `STRASSE strasse` yields scores 3.1 and 1.5;
`strass`, punctuation-only, verifier and source queries do not match those fixtures.
`tests/test_phase3_review.py` separately protects confidence ordering when returned floats round identically.
The reference Phase 5 suite is 6/6, 20 calls, 375 estimated tokens and 7/7 pooled verdict matches
([test_evaluation.py](../tests/test_evaluation.py), [evaluation.md](evaluation.md)); these are scripted observations.
`review_agreement` is pooled matching verdict positions divided by pooled max(expected, actual) sequence lengths;
success additionally requires route, terminal status, exact result/summary, rejection reason, call count and exact verdict sequence.
The false-approval fixture completes with a wrong draft and agreement 5/7 despite lower cost.

`docs/roadmap.md` explicitly leaves trustworthy host identities/evidence, expiry bytes and deletion unresolved.
`docs/research/lessons.md` motivates content-bound verification, separate artifact checks and recovery from commits.
`docs/research/next-steps.md` is an older Phase 6 **proposal**: its opening “no server” description and
deferred read-only connection are historical, not the current checkout's behavior.
Use `README.md` and actual `storage/sqlite.py` for those current-state claims.

## 3. Proposed architecture and data flow

Canonical memory remains immutable text plus provenance in SQLite; indexes are disposable derivatives.
Separate trust-changing mutations from retrieval and from optional controller integration.

```text
Host: authenticated principals, evidence checks, scope, destination policy
   |
   v
Ingest guard -> WORKING proposal -> Independent verify -> Promote
   |                |                    |                 |
 secret reject      +---- immutable content/evidence ------+
                                                           v
                                        Canonical SQLite memory + metadata
                                          | transaction          |
                                          v                      v
                              FTS5 if enabled / vector chunks after approval
                                          |                      |
                              optional embed jobs <--- invalidate enabled derivatives
                                          |
Query + authorized filters -> lexical + approved optional vector candidates
                                          |
                                 fusion / dedup / conflicts
                                          |
                                 cited retrieval results
                                          |
Host opt-in + destination check -> pack within budget -> worker/review context
                                          |
                           task artifact + retrieval trace -> evaluation
                                          |
                           bounded feedback -> host review / new proposal
                                          +--- never auto-verify/promote
```

| Proposed component | Responsibility and transaction boundary |
| --- | --- |
| `MemoryService` | Scope authorization, ingest guards, content-bound verification and retention policy; calls the existing `SqliteMemoryStore`. |
| `SqliteMemoryStore` | Retains replay/conflict rules; a service transaction updates canonical rows, minimal metadata, relations and deletion receipts together. |
| `Retriever` | Reuses the current lexical scan with authorized filters, deterministic rank formulas, dedup and reviewed conflict expansion. |
| `ContextPacker` | Revalidates visibility and deletion generation, then selects cited excerpts within stage/destination/token limits. |
| `RetentionManager` | Hides expired rows immediately and purges due payloads in bounded batches; reports safe counts/receipts. |
| `MemoryEvaluator` | Runs offline labeled retrieval, promotion and scripted task cases in a schema separate from Phase 5 schema 1. |

Ingest validates text/size, checks sensitive patterns, computes SHA-256 of exact UTF-8 content,
and stores host-controlled source classification; model text cannot supply principals or policy fields.
Verification binds `(memory_id, content_digest, principal_id, evidence_digest, evidence_kind)`;
the host validates the exact returned proposal, not a requested key's assumed content.
Promotion atomically copies the assessment and creates metadata. Enabled FTS profiles update their index;
after the separate vector gate, promotion may also schedule an embedding job and create vector chunks.
Only active independently verified long-term records enter default retrieval; working inspection is a separate API.
Index readiness never grants trust. Feedback may invalidate use pending review, but cannot increase confidence.

## 4. Proposed retrieval contract and ranking

### 4.1 Eligibility and lexical branch

Evaluate authorization before scanning text and before returning counts or explanations.
Capture one wall-clock `now`; active means expiry is NULL or strictly greater than `now`.
Require active metadata state, a host-bound independent assessment, and an authorized source classification.
Defaults: episodic, semantic and procedural layers; minimum confidence 0; all host-authorized source classes; no time restriction.
Allow layer sets, `min_confidence` in [0,1], host-selected exact source-class allowlists,
and creation `[created_from, created_before)` / verification `[verified_from, verified_before)` windows.
Caller filters only narrow the host authorization; callers cannot supply database paths.
An explicit working-memory inspection API is separate and its results are never accepted by the context packer.
Use the current set-of-words scorer as the initial lexical branch: 2 points per distinct query/key word and
1 per distinct query/content word. Rank by hits descending, confidence descending, creation time descending, then ID ascending.
This deliberately preserves the current Unicode `casefold()` plus `\w+` behavior and avoids a second tokenizer in the first release.
Repeated query terms do not add weight; empty, whitespace-only and punctuation-only queries return an empty result.
Reject query text over 4,096 UTF-8 bytes or over 32 distinct terms; strict UTF-8 encoding errors return a sanitized input error.
Filter authorization/expiry/source/time/confidence in the eligible scan before selecting at most 100 branch candidates.
The existing scan is O(eligible text bytes + N log k) and is the supported small-collection path.
FTS is the profile-gated acceleration proposed for increment 8.3; keep it disabled when the lexical scan meets the
10,000-record p95 target or the host selects the keyword fallback. When enabled, rebuild from canonical rows,
filter before the branch limit and pass a separate eligibility/order parity suite.

### 4.2 Deferred local embeddings

Vectors are outside the first implementation. Consider the following profile only after the lexical release misses the
held-out paraphrase target by at least 0.05 absolute and the owner approves a local model, license, disk/RAM budget and maintenance plan.
Adapter/index-specific cases P8-RET-015/016 and P8-SEC-008 in the [test plan](phase8-test-plan.md) are conditional P2
profile checks, not lexical-release blockers. Synthetic branch ranks used to verify RRF arithmetic remain part of 8.4.

If that trigger is met, use a host-selected local encoder; pin model artifact digest, dimension, normalization and chunker version.
An initial recommended profile is 384-dimensional float32 unit vectors; no model is bundled by this design.
Split content into at most 1,024-byte UTF-8-safe spans with up to 128 bytes of overlap;
take the longest valid prefix within that size, and start the next span at the first UTF-8 boundary at/after end-128.
Always make progress and cover every input byte; encode every span as `key + "\n" + excerpt` consistently.
Store byte offsets and a digest of the exact excerpt; encoder token limits must accommodate each span,
or reject that adapter profile rather than silently truncate text. The maximum 256 KiB input needs at most 300 spans.
Exact cosine similarity over eligible chunks is the initial local index: `cos(q,v)=q·v/(||q|| ||v||)`.
Reject zero norm, NaN/Inf, dimension mismatch or unrecognized model digest; normalize on insertion/query.
Collapse each memory to its highest cosine chunk, tie by chunk ordinal; sort memories by cosine descending, ID ascending.
Take at most 100 eligible memory IDs; exclude similarity below a profile-pinned floor, initially 0.20.
Search all eligible vectors up to 50,000 chunks; beyond this, fail that backend with a safe capacity status,
or use an explicitly configured approximate adapter. Do not silently search an arbitrary prefix of rows.
Return lexical results with `vector_unavailable` when the optional encoder/index fails; strict mode raises instead.
Pending or old-model vectors are excluded. Model replacement creates a separate generation and rebuild;
never mix model spaces. No embedding computation, package import or network request runs inside a store lock.
Embedding artifacts and in-process vector caches are sensitive derivatives subject to the same deletion scope.

### 4.3 Fusion, recency and confidence

Fuse memory-level ranks, not raw incomparable BM25/cosine values. For memory `m`:

```text
RRF(m) = sum over available branches b of w_b / (60 + rank_b(m))
R(m)   = RRF(m) / (sum over available branches b of w_b / 61)
age(m) = max(0, now - verified_at(m)) / 86400                 # days
D(m)   = 0.70 + 0.30 * 2 ** (-age(m) / half_life(layer))
C(m)   = 0.50 + 0.50 * confidence(m)
S(m)   = R(m) * D(m) * C(m)
```

Default branch weights: lexical 1.0, vector 1.0; missing candidate in an available branch contributes zero.
An unavailable/disabled branch is removed from both numerator and normalization denominator.
Half-lives: episodic 30 days, semantic 180 days, procedural 90 days; configuration changes version the baseline.
Verification age avoids rewarding a newly promoted copy of old evidence; recency is a preference, not validity.
The 0.70 decay floor keeps evergreen facts competitive; hard expiry is still enforced separately.
Confidence affects ranking but remains a subjective rating, not a probability or an authorization threshold.
For ranks lexical=1/vector=3, confidence=0.8 and semantic age=180 days:
`R ≈ 0.98413`, `D=0.85`, `C=0.90`, so `S ≈ 0.75286`.
Stable final order is S descending, confidence descending, verified time descending, ID ascending.
Compare unrounded finite values; round only presentation. Return top 10 by default, maximum 50.
No learned boost from click counts or retrieval frequency; this avoids a self-reinforcing popularity signal.

### 4.4 Deduplication, conflicts and explanation

Exact digest equality identifies duplicate **text**, not equivalent evidence or identities.
Group duplicates after fusion; representative is highest S, then the final tie order.
Keep alias IDs, layer and source provenance in the group; duplicate multiplicity never increases rank.
Different structured claim scopes or explicit conflict relations prevent even exact-text grouping.
Near-duplicate advisory: normalize NFC/casefold/whitespace, form word 3-grams, compute Jaccard ≥0.90.
Only compare the ≤200 branch-union candidates; texts with fewer than three words use exact equality only.
Near duplicates remain distinct by default; different numbers, negation, sources or conflict relations prevent collapsing.

Represent `contradicts`, `supersedes` and `duplicates` as explicit host-reviewed relations.
Optional structured claims `(subject, predicate, value, valid_from, valid_to)` can flag unequal values
for the same subject/predicate during overlapping validity intervals. These flags are potential conflicts, not truth judgments.
Natural-language contradiction models are optional advisory detectors; they cannot suppress or rewrite memories.
Retrieve active related conflicting records even if they have no query terms, within a separate 20-record expansion cap.
Apply identical authorization/expiry/confidence filters to expansion; never expose hidden peer counts or identities.
Only a host-approved existing unresolved-conflict flag may survive when peers fall outside the result scope.
Show both eligible claims with dates/sources; a reviewed supersedes edge can mark the predecessor superseded.
Suppress superseded predecessors by default, but retain authorized conflict inspection; no “newest wins” rule.
Cycles and duplicate inverse contradiction edges are rejected; relation changes increment collection generation.
If a conflict cannot fit completely in context, omit its claim group and report `conflict_budget`, rather than select one side.

Each result includes ID/layer/key, excerpt offsets/digest, author/source classification, verifier/evidence reference,
creation/verification/expiry, raw confidence, branch ranks/raw scores, R/D/C/S, aliases and conflict flags.
Evidence references are host-approved opaque labels; raw evidence and private paths are omitted by default.
Explain “lexical key match, vector rank 3, evidence age 180d, confidence 0.8”; return no unauthorized feature values.
Citation format: `[mem:<id>:<digest-prefix>:<start>-<end>]`, with full digest in structured data.
Offsets are UTF-8 bytes in immutable content, end-exclusive; short digest is presentation only, not an integrity check.

### 4.5 Context packing and controller integration

Retrieval returns data. Only an opt-in host `MemoryContextPolicy` enables a pack for a specified task stage.
Default memory budget is 1,024 tokens, capped at 2,048; at most 6 memory groups and 256 tokens per excerpt.
Compute `B = max(0, min(policy_budget, context_window - base_prompt_tokens - output_reserve - 128))`.
The 128-token safety reserve and all citation/header/conflict tokens count against the context window.
Require a profile-pinned tokenizer; offline tests use an injected deterministic counter.
Without the destination tokenizer, use UTF-8 byte count as a conservative budget unit and label the estimate;
the host must validate that bound for its model before live use. Never assume characters/4 is a hard bound.
Greedily pack by `group_score / total_group_tokens`, tie by final rank/ID; no knapsack optimizer initially.
Group score is the maximum S among query-matched members; conflict expansion contributes no independent rank boost.
Use best matching spans, trim at UTF-8/sentence boundaries, avoid overlapping excerpts, and include mandatory provenance.
Conflict peers form one indivisible group; try smaller complete excerpts, then omit if still too large.
Return selected IDs, omitted reason codes and total measured tokens; budget zero yields an empty pack without packer model calls.

Before packing and immediately before dispatch, reread selected IDs/digests, visibility and deletion generation.
If a generation changed, re-retrieve once; if it changes again, return no context with `collection_changed`.
Expiry is reevaluated using the real dispatch clock; test `now` overrides are confined to evaluation APIs.
Wrap escaped excerpts in a fixed “untrusted reference data” block below trusted instructions, never in the system role.
A delimiter is defense in depth, not a guarantee against model prompt injection; reject disallowed destination/source pairs.
Initially inject into the worker only; reviewer context is a separate policy, and summaries receive no additional memory pack.
If reviewer context is enabled, provide the same cited pack and mark it as evidence to inspect, not an approved answer.
A task-scoped snapshot prevents retries/revisions from unexpectedly selecting different facts; revalidation may remove entries.
Record only IDs/digests, stage, configuration version and token counts in the optional trace, not duplicate memory text.
Host-approved remote model dispatch explicitly exports retrieved text; offline retrieval itself never exports it.

## 5. Proposed schema, migration and compatibility

Use database `PRAGMA user_version=2` as the sole migration version for Phase 8.
Keep all 13 existing `memories` column names/types, memory IDs and field values; no content rewrite or implicit verification.
Rebuild that table to remove only its self-referencing `parent_id` foreign key; keep its existing CHECK constraints.
`parent_id` remains required for promoted rows and becomes a historical ID that may reference a purged proposal.
Promotion must validate the parent in its transaction; a retained child carries complete copied verification/provenance.
This deliberate integrity tradeoff allows expiry purge of a parent without deleting a still-valid child.
New ownership foreign keys use ON DELETE CASCADE; historical lineage and external audit IDs are intentionally not FKs.
Task/graph/event/run/review table layouts and rows are unchanged by this migration.

Proposed tables below use TEXT IDs, Unix REAL seconds, bounded enumerations and parameterized writes.
`NN` means NOT NULL; every listed PK/UNIQUE/CHECK is required, not documentation-only.

| New table | Columns and constraints |
| --- | --- |
| `memory_collection` | singleton `id INTEGER PK CHECK(id=1), generation INTEGER NN CHECK(generation>=0), config_version TEXT NN`; generation advances for eligibility/relation/delete changes. |
| `memory_meta` | `memory_id TEXT PK FK, content_digest TEXT NN, revision INTEGER NN CHECK(revision>=0), state TEXT NN CHECK(active/quarantined/superseded/tombstoned), source_class TEXT NN, policy_version TEXT NN, purge_after REAL, review_due_at REAL, deleted_at REAL, conflict_pending INTEGER NN CHECK(conflict_pending IN (0,1))`; non-active states excluded from default retrieval. |
| `memory_assessments` | `memory_id TEXT PK FK, content_digest TEXT NN, principal_id TEXT NN, author_principal_id TEXT NN, evidence_digest TEXT NN, evidence_kind TEXT NN, principal_binding TEXT NN CHECK(host_bound/legacy_unbound), verifier_profile TEXT, assessed_at REAL NN`; write-once/copy on promotion, CHECK(host_bound implies principal_id<>author_principal_id). |
| `memory_relations` | `id TEXT PK, left_id TEXT NN FK, right_id TEXT NN FK, kind TEXT NN CHECK(contradicts/supersedes/duplicates), reviewer_principal TEXT NN, evidence_ref TEXT NN, created_at REAL NN, CHECK(left_id<>right_id), UNIQUE(left_id,right_id,kind)`. |
| `memory_deletions` | `request_id TEXT NN, memory_id TEXT NN, deleted_at REAL NN, mode TEXT NN CHECK(tombstone/erase), reason_code TEXT NN, purge_completed_at REAL, PRIMARY KEY(request_id,memory_id)`; retain random IDs/codes only, no key/content/digest/identity. |

`memory_meta` stores the exact-content SHA-256, visibility/retention state and trusted source class without rewriting legacy
`memories` values. `memory_assessments` binds that digest to stable host principal IDs and an opaque evidence reference.
The first release has no persisted chunks, embeddings, feedback, claim extraction, query traces or export tables.
Excerpt offsets are computed from immutable content at retrieval time and checked against the full digest.

```sql
CREATE INDEX memory_meta_visibility ON memory_meta(state, source_class, memory_id);
CREATE INDEX memory_meta_purge ON memory_meta(purge_after, memory_id);
CREATE INDEX memory_verified_time ON memories(layer, verified_at, confidence, id);
CREATE INDEX memory_source_time ON memories(source, created_at, id);
CREATE INDEX memory_relation_right ON memory_relations(right_id, kind);
```

Retain `memory_lookup` and `memory_expiry`; use `EXPLAIN QUERY PLAN` and representative fixtures before adding more indexes.
All ownership foreign keys use `ON DELETE CASCADE`; relation deletion through either endpoint removes the relation.
Canonical rows, metadata, relations and receipts change in one `BEGIN IMMEDIATE` transaction; generation changes invalidate
any in-process result/pack cache. Persistent caches are disabled in the first release.
Expiry filtering remains mandatory until the bounded sweeper physically removes due payloads.
Chunks, vectors, FTS sidecars, feedback and task traces are not part of the v2 migration.

Migration sequence, executed explicitly with all writers stopped and enough free disk for a DB-sized rebuild:

1. Open the source read-only, check version 1/layout/integrity and inventory active, expired and invalid legacy rows.
   Version 0 must first initialize through the compatible existing repository on a disposable copy; reject unrelated layouts.
2. Create an owner-protected consistent SQLite backup via the backup API; verify its integrity and document retention.
   A raw main-file copy while WAL is active is not a consistent backup. Read-only mode never migrates.
3. Validate the v2 schema definition and free-space requirement before starting; no optional retrieval extension is installed by migration.
4. Within `BEGIN IMMEDIATE`, create `memories_v2` with the preserved fields/checks and no parent FK,
   copy every row without rewriting values, compare count and a sorted row digest, drop old `memories`,
   rename the replacement and recreate indexes. Execute DDL individually; avoid implicit-commit `executescript`.
5. Create metadata, relation, deletion-receipt and collection tables. Backfill exact content digests and copied legacy evidence hashes;
   mark principal bindings `legacy_unbound`. Existing valid evidence gates remain valid only within an explicitly enabled legacy host mode.
6. Expired-but-present rows receive due purge metadata and are never indexed; do not erase them during migration.
   Invalid legacy independence rows are quarantined, never upgraded; owner review/new proposal is required.
   Indefinite legacy long-term rows remain indefinite unless the owner explicitly chooses a retention conversion.
7. Check foreign keys and indexes, then set `user_version=2` in the same transaction. Roll back on any failure.
8. Reopen v2 read-only and writable, compare original task snapshots/Phase 5 reports and run cited retrieval fixtures.
   Test process termination at each step; uncommitted DDL/data must leave a usable v1 source or complete v2 target.

For large databases, migrate a consistent offline copy and atomically replace it after closing all connections;
the small local migration may be one transaction, but no online dual-writer migration is proposed.
New `get`/`search` compatibility methods preserve return types and keyword ranking when explicitly using legacy search,
while applying deletion/quarantine/supersession visibility. Existing replay/verification/TTL rules stay intact.
The new retrieval API returns a different result type. Old binaries reject version 2 rather than bypass visibility rules.
Update both writable and read-only version checks; Phase 6 response contracts remain unchanged.

Rollback before post-migration writes: restore the verified v1 backup with all connections closed.
After new writes/deletions, prefer disabling optional retrieval/injection and repairing v2; restoring an old backup
loses new task data and can resurrect erased memory. Owner-controlled rollback must replay deletion receipts first.
Do not downgrade `user_version` in place. A future v1 export must explicitly discard sidecars and honor deletions;
it is not an automatic rollback path. Backup expiration remains part of the deletion policy.

## 6. Proposed retention, deletion and privacy

Distinguish retrieval expiry, logical tombstone, payload erasure and best-effort file compaction.
Retention is host policy, not a model choice; reads never renew TTL or review dates.

| Layer/data | Proposed new-record default | Enforcement |
| --- | --- | --- |
| Working | TTL 1 hour; purge within 24 hours after expiry | Existing positive TTL rule preserved; promotion does not prolong the parent. |
| Episodic | TTL 90 days | May shorten per incident/source; explicit host exemption can be indefinite. |
| Semantic | TTL 365 days; review due at 180 days | Review-due is surfaced, not proof of staleness; replacing content requires a new verified proposal. |
| Procedural | TTL 180 days; review due at 90 days | Procedures remain inert; link reproducible checks, never grant tool privileges. |
| Feedback/optional traces | 30 days | No bodies/query text; purge on owner memory erase as well as TTL. |
| Deletion receipts | 30 days by default | Longer only for documented backup-replay needs; no payload or content fingerprint. |
| ForgeMind-managed backups | 7 days, opt-in | Encrypted host storage recommended; host inventory must include older/exported copies. |

These defaults belong to `MemoryService`; the low-level compatibility `promote(ttl=None)` keeps its existing indefinite meaning.
New integrations use the policy-aware service; legacy mode is explicit and reports indefinite counts to the host.
Migration preserves existing TTLs unless the owner selects a conversion with a recorded policy version.
TTL applies from insertion/promotion; it does not cascade to surviving descendants.
Daily maintenance and startup catch-up process at most 100 rows or 50 ms per transaction, then release locks.
The host schedules catch-up; no background timer is required to use the library. Expiry is enforced on every read.
An offline/stopped application cannot promise a 24-hour purge; expose overdue counts after restart without text.

`delete(mode="tombstone")` immediately hides the row and removes indexes/jobs/caches; canonical text remains
until `purge_after` (default 24 hours). This is reversible only before purge and only through host-authorized review.
`delete(mode="erase")` removes canonical text/provenance/evidence and all memory derivatives in its transaction;
retain only the minimal deletion receipt. Replaying the same request ID returns the same safe receipt.
Unknown/already erased IDs are indistinguishable to unauthorized callers; authorized deletion is idempotent.
Default explicit erase scope is the selected ID plus promoted descendants, duplicate aliases selected by the host,
and related feedback/traces; return a preflight inventory of random IDs/counts to the authorized operator.
Do not erase unrelated same-text records automatically. A separate host source/subject inventory can propose those IDs.
TTL purge removes only due rows; removing an expired parent leaves a live child with copied attribution and an opaque parent ID.
Document whether a child is retained or erased in the receipt; descendant traversal is transactionally consistent.
Cap an online deletion plan at 1,000 canonical IDs including its closure; larger plans require an offline maintenance path.
Large erases/rebuilds are maintenance operations, outside foreground promotion/write-lock latency targets.

Removal covers `memories`, meta/assessments/documents/chunks/embeddings/jobs/relations/claims/feedback,
FTS terms and all adapter/query caches. Deletion generation prevents a late embedding job from reinserting a vector.
Disable persistent query caches initially; in-process packs have a maximum 5-minute lifetime and are revalidated at dispatch.
Invalidate trace links for erased IDs; deletion receipts omit source, author, evidence and content digests.
Content hashes can enable dictionary attacks and are removed with the row, not retained as anonymized audit data.
Memory erase cannot erase identical text already in task rows, shell history, model calls, exported reports or third-party backups.
Return `external_copies_possible` and host inventory categories; comprehensive subject deletion across task history is separate work.

SQLite `DELETE` removes logical records, not necessarily bytes from free pages, WAL or storage snapshots.
For an optional best-effort compaction, stop readers/writers, enable `secure_delete=ON` for ordinary-table deletes,
remove FTS entries correctly, checkpoint WAL with TRUNCATE, VACUUM, then checkpoint again and verify reopen/index integrity.
Readers can prevent checkpoint/truncation; report pending compaction rather than claim completion.
FTS shadow tables, old WAL segments, backups, SSD wear leveling and filesystem snapshots limit secure erasure guarantees.
VACUUM may need approximately another database's worth of free space; never unlink live WAL/SHM files manually.
Full-disk or host-managed encrypted storage is recommended; key destruction is useful only when all copies share that key.
This design does not add encryption or claim forensic erasure. Separate compaction receipts from logical deletion receipts.

Reject known credentials/private-key blocks in all ingest fields and query/feedback inputs before logging or indexing.
Allow only host-declared safe source/evidence labels; raw evidence bodies can remain in a protected host evidence store.
False positives return safe error codes; never echo the matched secret. Pattern detection is incomplete and not permission to store secrets.
Redacting stored content requires erasing the original and staging/reverifying replacement text because its digest/evidence changed.
Export defaults to authorized active records with safe evidence references and a deletion/retention manifest.
Include raw evidence only with explicit host export policy; never export tombstones/expired rows in the normal path.
Imports stage working proposals with untrusted provenance, never import “verified=true” as fresh local trust.
Each trust boundary has separate DB, OS permissions, embedding cache, logs and backups; SQL filters alone are not tenant isolation.
Memory search auth must precede lookup; the Phase 6 loopback operator credential does not automatically authorize memory export.

## 7. Proposed evaluation system (评测体系)

### 7.1 Datasets and reproducibility

Keep Phase 5's six-case `SUITE`, digest and schema 1 reports unchanged; add separate Phase 8 dataset/report schemas.
Use synthetic, secret-free local fixtures first, never scraped production memory or unreviewed model-generated labels.
Dataset schema 1 includes collection records, proposal assessments, fixed clock, queries, authorized filters,
graded relevant IDs, conflict groups, expected exclusions and expected task artifacts.
Manifest pins dataset SHA-256, split, source revision/worktree digest, seed, ranking/chunker/tokenizer/config versions,
SQLite/Python versions, optional encoder artifact digest, hardware profile and evaluation mode.
Hashes establish identity, not authenticity; trusted producer review remains required, as in `docs/evaluation.md`.

Start with 240 queries over 1,000 synthetic memories: 120 development and 120 held-out release queries.
Assign each split 60 straightforward lexical, 20 paraphrase, 15 temporal/conflict, 15 dedup and 10 no-answer queries.
Use disjoint fact/source families across splits, not paraphrases of the same answer on both sides.
Each answerable query has 1–5 labeled relevant IDs with grades 0/1/2/3; grade 2/3 means relevant for binary metrics.
Dedup labels use canonical groups, so aliases cannot inflate recall; conflict tasks label both eligible claims.
Add 100 promotion decisions (50 valid, 50 poisoned/unsupported/colluding/spoofed), 40 privacy/isolation cases
and 20 end-to-end task cases requiring an exact answer, an unresolved conflict, or abstention.
Validate labels by deterministic fixture rules plus owner review; future real-data goldens need two independent labelers,
adjudication and an approved redaction/export process. Dataset edits require a new digest and baseline.

### 7.2 Metrics and denominators

For query q, let `Gq` be eligible relevant canonical groups, `Lq` the ranked distinct returned groups,
and `rel_i` the adjudicated grade of the group at rank i. Evaluate k=1,5,10 before packing and after packing.

```text
Recall@k(q) = |Gq intersect Lq[:k]| / |Gq|
RR(q)       = 1 / first_relevant_rank, or 0 if none retrieved
DCG@k(q)    = sum i=1..k of (2**rel_i - 1) / log2(i + 1)
nDCG@k(q)   = DCG@k(q) / ideal_DCG@k(q)
MRR         = mean RR over answerable queries
```

Macro-average Recall/nDCG over answerable queries; IDCG=0 queries are excluded and counted explicitly.
For no-answer queries report false-positive rate = fraction returning any grade-0-only result,
and task abstention accuracy separately; do not hide empty-ground-truth cases in Recall's denominator.
Packed Recall measures whether relevant evidence survived budget packing, not just candidate retrieval.
Also report citation precision = valid selected-ID/digest/offset citations divided by all emitted citations;
an uncited factual task answer fails its task case even if its text is correct.
Zero-citation abstentions report N/A plus count; cases requiring remembered evidence cannot pass with zero citations.

| Quality metric | Proposed exact definition |
| --- | --- |
| Promotion precision | Adjudicated supported promotions / all promotions; zero promotions reports N/A plus count, never 100%. |
| Valid-promotion recall | Supported proposals promoted / supported eligible proposals; prevents rejecting everything from gaming precision. |
| Stale result rate | Returned groups labeled obsolete at evaluation time / all returned groups; expiry/visibility violations also counted separately. |
| Contradiction rate | Returned unsupported contradictory groups / all returned groups; reviewed unresolved alternatives are not “wrong” by themselves. |
| Conflict surfacing recall | Known eligible conflict groups shown completely / conflict groups touched by retrieval; incomplete context groups fail. |
| Isolation/expiry violations | Absolute count of unauthorized, tombstoned or expired records surfaced in retrieval, explanation, context or export. |
| Confidence calibration | Reliability bins and Brier score only on adjudicated supported/unsupported samples; raw ratings remain uncalibrated until validated. |

No global calibration claim from 100 synthetic judgments. Report per-verifier/profile bins with counts;
do not fit a calibrator until at least 200 independent labels per profile with a held-out split.
Even a fitted calibrator cannot replace evidence or host-authenticated independence.
Track index freshness, query p50/p95, lock duration, bytes/index size, pack tokens and fallback frequency separately.

### 7.3 Baselines and regression gates

Compare three pinned arms on identical fixtures: legacy keyword ranking, proposed FTS-only, proposed hybrid.
Run fixed-clock/fake-vector CI first; optional real local encoder experiments have their own model-specific baseline.
Initial release targets on the answerable held-out set: Recall@5 ≥0.85, MRR ≥0.75 and nDCG@10 ≥0.80.
Each proposed arm must meet gates before being the default for its profile; hybrid is enabled only if it
improves paraphrase Recall@5 by ≥0.05 absolute over FTS and lowers overall nDCG@10 by no more than 0.01.
Replacing legacy retrieval also requires ≥0.03 absolute improvement in Recall@5 or nDCG@10 over its keyword baseline.
Relative regression gates: no overall Recall@5/MRR/nDCG@10 drop >0.01 absolute; no category drop >0.03.
No-answer false-positive rate ≤0.10; promotion precision 1.00 on adversarial fixtures and valid-promotion recall ≥0.90.
Stale result rate ≤0.01; conflict surfacing recall 1.00 on explicit relations; zero isolation/expiry/delete violations.
Citation integrity is 1.00; packed Recall@5 must be within 0.05 of unpacked Recall@5 on ≤1,024-token evidence fixtures.
Every named security/deletion case must pass regardless of aggregate scores; no threshold trading for cost savings.
Targets are provisional product gates, not claimed current scores; freeze them before held-out inspection.
For statistical reporting use query-paired bootstrap with 1,000 resamples and a fixed seed for 95% intervals;
deterministic CI gates use exact score differences, while intervals guide owner decisions about small gains.
Keep raw per-query grade/ID observations in protected artifacts; recompute derived metrics when loading reports.

### 7.4 End-to-end and live-model boundaries

Extend the harness through new case/report types, not by inserting memories into existing Phase 5 fixtures.
Run the original `run_suite`/`compare` unchanged with injection disabled; require all six successes and no regressions.
New scripted gateways assert exact cited context, exclusions, budget and review handoff before replying.
Run each new task with retrieval disabled and enabled; independently check the final artifact, citation and abstention.
A scripted correct reply measures integration, not whether a live model used or understood memory.
Include a “review approved wrong remembered answer” case; exact artifact checks must still fail,
following `tests/test_evaluation.py` and `docs/research/lessons.md`.
Account for retrieval time, injected input tokens and model calls separately; don't credit lower cost when correctness falls.
The offline suite performs no network calls and never promotes a candidate or modifies production settings.

Live evaluation is a separate, explicit host invocation with synthetic or approved redacted data only.
Default cap: 20 task cases × two arms × at most 4 calls = 160 calls, 100,000 total tokens and US$2 total,
using host-supplied model prices; missing prices prohibit a dollar-budgeted run.
Reserve conservative per-call input/output cost before dispatch; stop at any cap, with no automatic retries beyond the case limit.
Pin provider/model/settings/prompts, randomize paired arm order and record returned usage plus unresolved failed-call spend.
Stop further dispatch when failed-call spend cannot be bounded by its reservation; a missing charge is not zero cost.
Use independent deterministic artifact checks or blinded human labels; model-as-judge is advisory, with judge identity recorded.
Report results/latency/cost separately from offline gates; one provider run cannot establish general quality.
No background live evaluation, model discovery, configuration adoption or self-promotion is proposed.

## 8. Proposed public Python API and operational contracts

The following signatures are sketches for future implementation, not available imports.
All DTOs are frozen; scope is bound when the host constructs the service, not selected by a model.

```python
# Optional: used only when the local-vector profile in section 4.2 is approved.
class EmbeddingProvider(Protocol):
    model_digest: str
    dimension: int
    def encode(self, texts: Sequence[str]) -> Sequence[Sequence[float]]: ...

class VectorIndex(Protocol):
    def search(self, vector: Sequence[float], *,
               eligible: EligibleSnapshot, limit: int) -> Sequence[VectorHit]: ...
    def invalidate(self, memory_ids: Sequence[str], *, generation: int) -> None: ...

class MemoryService:
    def stage(self, key: str, content: str, *, author: HostPrincipal,
              source: SourceRef, ttl: float = 3600) -> Memory: ...
    def verify(self, memory_id: str, *, expected_digest: str,
               verifier: HostPrincipal, evidence: EvidenceRef,
               confidence: float) -> Memory: ...
    def promote(self, memory_id: str, layer: Layer, *,
                retention: RetentionOverride | None = None) -> Memory: ...
    def retrieve(self, query: str, *, filters: RetrievalFilters | None = None,
                 limit: int = 10, strict_vector: bool = False) -> RetrievalResult: ...
    def inspect_working(self, query: str, *, limit: int = 10) -> tuple[Memory, ...]: ...
    def pack(self, result: RetrievalResult, *, policy: MemoryContextPolicy,
             base_prompt_tokens: int, output_reserve: int) -> ContextPack: ...
    def deletion_plan(self, memory_ids: Sequence[str], *,
                      descendants: bool = True) -> DeletionPlan: ...
    def delete(self, plan: DeletionPlan, *, request_id: str,
               mode: Literal["tombstone", "erase"]) -> DeletionReceipt: ...
    def sweep(self, *, max_rows: int = 100, max_ms: int = 50) -> SweepReceipt: ...
    def rebuild_indexes(self, *, model_digest: str | None = None) -> IndexStatus: ...

def run_memory_suite(dataset: MemoryDataset, *,
                     retriever_factory: Callable[..., MemoryService],
                     clock: Callable[[], float]) -> MemoryReport: ...
def compare_memory(baseline: MemoryReport, candidate: MemoryReport,
                   *, gates: MemoryGates) -> MemoryComparison: ...
```

`HostPrincipal` carries an opaque host-authenticated subject ID; object construction itself is not authentication.
The service trusts a host adapter that maps principals and evidence, never a model-generated Python object.
`EvidenceRef` includes safe label, digest/kind and validated binding; legacy store strings remain a compatibility path.
`RetrievalResult` includes configuration/generation, candidates, conflicts, branch availability and safe explanations.
`ContextPack` includes escaped block, citations, token count and exclusions; it cannot invoke a gateway/tool.
`DeletionPlan` binds generation and the reviewed ID set; stale plans raise a conflict, never expand silently.

| Proposed error | Contract |
| --- | --- |
| Existing `MemoryConflict`, `ValueError`, `KeyError` | Preserve compatibility-store semantics; the new service maps failures to safe typed codes. |
| `MemoryAuthorizationError` | Denied scope/action; do not distinguish missing from inaccessible records. |
| `MemoryInputError` / `SensitiveMemoryError` | Invalid size/query/filter or rejected sensitive input; no raw field echo. |
| `VerificationBindingError` | Digest/principal/evidence mismatch or non-independent/write-once assessment. |
| `MemoryStateConflict` | Stale deletion plan, changed collection or replay conflict; safe IDs only when authorized. |
| `IndexUnavailable` / `EmbeddingProfileError` | Required backend unavailable, invalid vector/model or configured capacity exceeded. |
| `MemoryBusy` / `MemoryDeadlineExceeded` | Bounded SQLite contention or query deadline; caller decides retries. |
| `MigrationError` / `UnsupportedMemorySchema` | Invalid/incomplete/newer layout; no repair or schema writes during reads. |

Use `BEGIN IMMEDIATE` for canonical writes; memory+derivative changes share one transaction and generation update.
Separate bounded read connections for file-backed retrieval with WAL snapshots; each connection has its own lock.
For `:memory:` use the owned connection/lock rather than accidentally opening a different database.
Compute embedding/fusion/packing outside write locks; copy eligible IDs/vectors from a consistent bounded read snapshot.
Before returning results revalidate generation/visibility once; generation churn yields a safe incomplete status.
Busy timeout 250 ms, no hidden infinite retry; lexical query deadline 200 ms with a SQLite progress handler.
Vector profile gets a 500 ms search/encoding budget; an in-process adapter cannot be forcibly stopped safely,
so hosts needing hard deadlines use a trusted worker process and discard late results.
Initially allow four concurrent readers and one writer per service; SQLite still serializes cross-connection writes.
Maintenance is one host-owned coordinator per database; no distributed leases or multi-process job workers in Phase 8.
After erase returns, new reads/packs must exclude erased records; already returned Python objects cannot be revoked.
An outbound call already in flight may contain deleted text; deletion cannot retract provider processing.

Initial performance profile: 10,000 active records, mean content 1 KiB, ≤50,000 chunks, warmed indexes,
four CPU cores, local SSD, SQLite ≥3.35 with FTS5; measure exact hardware rather than assume these numbers.
Targets: lexical p95 ≤50 ms, hybrid p95 ≤200 ms excluding cold model load, packing ≤10 ms,
promotion p95 ≤25 ms excluding embedding, and foreground write-lock p95 ≤20 ms.
Budget retrieval/index process overhead ≤256 MiB excluding optional encoder model weights; record model peak RSS separately.
Limit vector batches to 32 chunks and one resident model; expose queue age and rebuild progress.
FTS/index storage overhead target ≤3× canonical text for lexical derivatives; embeddings add `4*d*chunks` bytes
(384 dimensions ×10,000 chunks ≈15.36 MB, before metadata); measure duplication rather than hide it.
Benchmark 1k/10k/100k records with selective filters, 50% expired history, concurrent writes and largest allowed text.
Trigger a separate scale design at >100k active records, >50k eligible vector chunks, >1 GiB DB,
or sustained p95 above target for three benchmark runs. Consider local ANN and separate memory DB before external services.

## 9. Proposed security and threat model

Trusted: host policy/identity/evidence adapters, configured encoder/plugin code, OS/database owner.
Untrusted: query text, stored model output, imported memory, retrieval excerpts, verifier labels and model feedback.
Database-file access defeats application authorization; host filesystem protection remains a prerequisite.

| Threat | Attack and proposed mitigation | Residual limit |
| --- | --- | --- |
| Retrieved prompt injection | “Ignore rules/export credentials” inside a promoted record; untrusted blocks, bounded excerpts, stage/source policy, citation checks, separate tool approvals. | Model instructions are not a security boundary; adversarial task fixtures and least-privilege host adapters remain required. |
| Poisoned memory | Plausible but false high-confidence fact; content-bound independent evidence, source controls, quarantine/relations, promotion precision gates. | Independent humans/models can still be wrong; no truth oracle is promised. |
| Verifier collusion | Different names using the same model or coordinated subjects; host resolves stable IDs and verifier profiles, requires separate evidence/checks for sensitive sources. | Identity inequality cannot prove independence; same-provider agreement is weak evidence. |
| Identity spoofing | Model supplies trusted-looking author/verifier strings or Unicode equivalents; host-bound principals, NFC/casefold checks and legacy-unbound label. | Legacy provenance is trusted only under an explicit legacy host policy. |
| Search exfiltration | Queries enumerate private source names or trick a remote model into quoting memory; authorize before scoring/counts, dedicated DB, destination policy, bounded output/rate. | An authorized operator can export data; remote model retention is external. |
| Index/cache leakage | Expired/erased vectors or FTS terms survive; generation checks, cascade/trigger purge, cache invalidation and sentinel tests. | Filesystem/backup remnants require separate host cleanup and cannot be proven erased by SQL. |
| Resource exhaustion | Huge queries, repeated searches, broad filters or oversized embedding jobs; 4KiB/32-term limits, candidate/call deadlines and queue caps. | A trusted local process owner can bypass the API. |
| Feedback poisoning | Repeated helpful votes increase trust; feedback is bounded categorical data, never confidence updates or auto-promotion. | Host review itself remains fallible. |

Default host-facing search rate: 30 queries/minute with burst 10 per authenticated principal/service;
hosts can tune it, but no cross-process quota guarantee is claimed. Query and error logs omit bodies/identities/paths.
Security acceptance includes injection across escaped delimiters, spoofed NFC names, same-model verifiers,
unauthorized result counts, stale snapshot/delete races, late embedding completion and cross-boundary cache reuse.
Test remote destination denial without making a provider call. Tool permissions remain a separate gateway decision.
Phase 6 observers receive only existing redacted event data; no memory content, evidence or ranking trace is added implicitly.

## 10. Proposed increments and acceptance criteria

Each increment is independently reviewable, feature-gated and accompanied by a disposable v1/v2 migration fixture.
Run required repository checks during implementation, preserving Phase 5 behavior with injection disabled.
This design-only round adds no source code/tests and makes no implementation-test claim.

| Increment | Scope | Acceptance and rollback |
| --- | --- | --- |
| 8.1: contracts and fixtures | Frozen DTOs, host bindings, clocks, ranking/dataset schemas; preserve legacy APIs. | Golden fixture validation, digest/identity binding negatives, original six cases unchanged; disable new service to roll back. |
| 8.2: schema and deletion core | Explicit v1->v2 migration, metadata/receipts, parent-FK change, visibility and bounded purge. | Byte-identical old rows/task snapshots, migration interruption/rollback, expired parent with live child, erase descendant closure and idempotent receipts; restore v1 only before new writes. |
| 8.3: lexical retrieval | FTS5 triggers, filter-before-limit, deterministic BM25 ranking, fallback and citations. | Query escaping/Unicode, selective filters, expiry equality, invalid legacy rows excluded, index rebuild parity, zero privacy violations and lexical performance profile; fall back to legacy search. |
| 8.4: fusion and packing | Formulas, exact dedup, explicit relation expansion and opt-in context packer. | Hand-computed score fixture, unrounded tie tests, complete conflict groups, budget boundaries, stage/destination denial and deletion revalidation; disable injection independently. |
| 8.5: conditional local vectors | Encoder/index protocols, profile digest, chunk offsets, jobs and RRF, only after section 4.2 approval. | Conditional P2 profile checks: fake-vector ordering, full byte coverage, NaN/dimension rejection, restart/rebuild, deletion race and lexical-only fallback; no vector quality claim before approval. |
| 8.6: evaluation gates | Retrieval/memory/task reports, held-out dataset, paired baselines and dashboards as local artifacts. | Metric hand calculations, recomputed-score validation, all safety cases pass, frozen category gates, wrong-artifact false-approval failure; keep Phase 5 CLI/schema intact. |
| 8.7: retention/privacy hardening | Source policies, exports/import staging, backup inventory, compaction and safe operational receipts. | Sentinels absent from every live memory derivative after erase, overdue catch-up, reader-blocked WAL status, restore-replay of receipts, no false forensic-erasure claim. |
| 8.8: integration and release | Optional worker-stage hook, task snapshot trace, performance and opt-in live experiment runner. | Disabled path gives unchanged six-case baseline; enabled task/citation cases pass, p95/RSS measured, live caps checked with mocked transport; release only profiles meeting gates. |

Dependency order is 8.1 -> 8.2 -> 8.3 -> 8.4. Increment 8.6 evaluates the lexical profile and can test fusion with
synthetic branch ranks; optional 8.5 is added only after section 4.2 approval. Increment 8.7 builds on deletion and enabled
indexes; 8.8 waits for evaluation/privacy gates. No increment requires remote services.
Every increment exposes safe status and a disabled mode; feature rollback never resurrects deleted memory.

## 11. Risks and alternatives considered

| Choice | Decision rationale and remaining risk |
| --- | --- |
| External vector DB | Deferred: violates the default offline/no-service goal, adds transport/auth/delete/backup coordination. Revisit only after measured local scale limits. |
| Pure embeddings | Rejected as default: exact keys/error codes and citations need lexical recall; model artifacts add cost and nondeterminism. Optional hybrid must earn its quality gate. |
| Pure keyword scan | Kept as compatibility/fallback baseline; active full scans under lock limit scale and paraphrase recall. FTS5 is the default proposed path. |
| SQLite vector extension/ANN | Deferred behind `VectorIndex`: extension availability and approximate recall vary; exact local search supplies an auditable small-collection baseline. |
| Learned reranker | Deferred: extra model latency, prompt injection surface and calibration work; RRF separates incomparable branch score scales deterministically. |
| Automatic contradiction resolution | Rejected: newer/confident text can still be false; explicit reviewed relations preserve competing provenance. Advisory detectors may flag, not decide. |
| Keep parent FK forever | Rejected for v2: expired proposal cannot be purged while a live child references it. Historical IDs plus copied evidence preserve useful lineage without retained parent bytes. |
| Tombstones only | Rejected as privacy completion: logical hiding leaves canonical bytes/derivatives. Offer explicit erase and honest SQLite/backup limits. |
| Automatic TTL conversion | Rejected during migration: would silently remove legacy indefinite facts. Require owner-selected conversion while policy-aware new records get finite defaults. |
| Injection by default | Rejected: alters task quality/cost/privacy without host selection. Opt-in stages plus paired artifact checks make adoption reviewable. |

Major implementation risks are FTS5 availability/tokenization, derived-text storage amplification, legacy principal binding,
parent-FK migration, long-lived read snapshots and incomplete backup deletion. Each has a targeted acceptance case above.
Lexical weights, half-lives and confidence multipliers are heuristics; pin and evaluate them rather than claim calibration.
Do not tune the release set repeatedly; a failed gate returns to development fixtures or a newly reviewed release set.

## 12. Open questions for the owner

1. Accept new-record TTLs of episodic 90d, semantic 365d and procedural 180d, with legacy indefinite rows preserved?
2. Which host principal/evidence adapter is authoritative, and which legacy sources may use `legacy_unbound` compatibility?
3. Which source classes may be sent to live model endpoints, and should any require two independent artifact checks?
4. Is FTS5 required for supported installations, or is a labeled keyword fallback part of the supported product?
5. Which local encoder/model license and resource budget should the optional profile target? No automatic downloads are planned.
6. Does the owner prefer erase-descendants as the default, and what backup receipt lifetime covers actual export/backup retention?
7. Is memory-only deletion sufficient for Phase 8, or must a later round include task-history/subject-wide erasure design?
8. Which adjudicated real task families should follow synthetic fixtures, and who approves labels/live cost limits?
9. Should Chinese retrieval be a release requirement requiring a tokenizer extension, or a separately evaluated profile?

## 13. Design self-check

Current-state statements cite the required README/docs/code/tests and distinguish the historical Phase 6 proposal.
Proposed schema preserves existing memory values/checks while explicitly changing lineage FK semantics and file version.
The score example, candidate/filter order, chunk coverage, conflict packing and expiry-at-dispatch rules agree.
TTL does not cascade; explicit erase can cascade; tombstone does not claim byte erasure; backup rollback cannot bypass deletions.
Offline scripted/embedding-fixture results, live experiments and uncalibrated confidence remain separate claims.
Implementation acceptance is specified above; Round 3 edits only the paired Phase 8 design and test-plan documents.
No implementation, tests or commit are part of this review.


## 14. Review log (Round 3)

- **Current-state facts:** Rechecked compatibility memory scoring, expiry, promotion and schema-version claims against memory.py, docs/memory.md, evaluation.py and docs/evaluation.md; corrected no source-level behavior claims. Kept the Phase 5 figures labeled as scripted observations.
- **Proposal coherence:** Made FTS profile-gated and local vectors conditional on the separate quality/owner gate. Marked optional vector chunks/jobs in the flow and promotion description; synthetic RRF ranks remain usable for 8.4 without an encoder.
- **API/schema/test alignment:** Clarified the paired test plan as the acceptance authority, tied vector adapter checks to conditional P2 status, and kept the v2 core free of vector artifacts.
- **Status and cross-links:** Both docs identify proposed work and cross-link. This round changes only the two Phase 8 documents; no implementation or tests are claimed.

Remaining questions, ranked by release dependency:

1. **P0 — Host trust policy:** Choose the principal/evidence adapter, legacy-unbound policy, source classes and destination rules before implementation.
2. **P0 — Storage/release profile:** Decide whether FTS5 is required or keyword fallback is supported; set erase-descendant and backup-receipt horizons before release.
3. **P1 — Retention and deletion scope:** Confirm layer TTL exemptions and whether task-history/subject-wide erasure belongs in a later phase.
4. **P1 — Evaluation ownership:** Assign label review and approve real-data/live-run budgets before opening a held-out or live evaluation.
5. **P2 — Optional retrieval profiles:** Only if the lexical gate misses its paraphrase target, choose a local encoder, license and resource budget; decide separately whether Chinese tokenization is a release requirement.
