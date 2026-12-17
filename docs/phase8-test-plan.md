# Phase 8 test plan and test-case drafts

Status: Round 2 of 3; implementation acceptance plan, not an implementation or test-run claim. Authority: [Phase 8 design](phase8-design.md), read in full, especially sections 4–10. Only this document is produced in this round; all Python blocks are drafts for future tests/ files. The checkout is intentionally dirty. No source, existing tests, design, fixtures, or CI files are changed.

## 1. Scope, levels, and acceptance

Scope covers increments 8.1–8.8: host-bound contracts, v2 migration, lexical retrieval, fusion, context packing, optional vectors, evaluation, retention/deletion, and opt-in task integration. Preserve the working → independent verification → promotion gate and the compatibility keyword API. Exercise eligibility before ranking, all ForgeMind-owned memory derivatives, and offline quality gates. Authentication itself, universal truth detection, provider-side deletion, and forensic erasure are outside scope. P0 means safety/data integrity/release blocker; P1 means required feature correctness; P2 means diagnostic scale/profile work.

| Level | Fixtures and boundary | Acceptance evidence |
| --- | --- | --- |
| Unit | Frozen DTOs, pure ranking/metrics, injected clocks/tokenizer, fake vectors | Exact values/order, safe failures, no network |
| Integration | Fresh in-memory SqliteTaskRepository; file-backed WAL for reopen/races | Atomic canonical/index changes, cited context, unchanged task behavior |
| Migration | Programmatically built v1 databases; migration failure hooks and child processes | Original row tuples preserved, usable v1 or complete v2, integrity checks |
| Adversarial/security | Synthetic attacks, denying host adapter, two isolated databases | Zero unauthorized text/counts, denied dispatch, unchanged promotion trust |
| Performance | Seeded 1k/10k/100k corpora, local SSD profile, real monotonic timing | p50/p95, lock/RSS/index measurements and bounded capacity status |
| Evaluation harness | Labeled local datasets, scripted gateways, paired arms | Recomputed metrics, category/safety gates, exact artifacts and cost accounting |

Entry: implement the increment's documented API/error contracts behind a feature flag; pin configuration. Agree the host principal/evidence adapter, supported FTS profile, injected clocks, and dataset schema first. Provide fault hooks around migration/index transactions and barriers around retrieval/delete/embedding commits. Keep all fixture generation local and deterministic; no production DB or live model is needed to enter. Exit per increment: its P0/P1 cases pass, original repository checks pass, and rollback/disabled mode works. Exit release: every increment traced below passes, every named security/deletion case passes independently, held-out gates pass for the proposed default profile, and reference-machine latency/storage results are recorded. An unavailable optional vector backend must pass lexical-only acceptance; it cannot silently claim hybrid quality. Do not waive an isolation/expiry/delete violation because aggregate quality or token cost improves.

### Existing coverage remains authoritative

The actual style is unittest.TestCase, test_* methods, subTest, assertEqual/assertRaises, and addCleanup. tests/test_memory.py uses SqliteTaskRepository() in memory and patches forgemind.memory.time.time to 100. It already protects immutable drafts, all promotion destinations, write-once independence, Unicode identities, same-key replay/conflict, lineage, exclusive expiry, keyword scores 3.1/1.5, limits, SQL guards, capture, and reopen. Retain those tests and expectations; add Phase 8 cases for service bindings, visibility, indexes, filters, and purge. Retain tests/test_phase3_review.py's legacy-independence and unrounded confidence safeguards as supplemental coverage. tests/test_evaluation.py already protects six cases, replay handoffs, report validation, per-case cost gates, failed-call accounting, closed repositories, negative clocks, false approval, and CLI exit codes. Keep SUITE, SUITE_ID, schema 1, run_suite, compare, and disabled-injection behavior unchanged. New memory reports and retrieval fixtures have separate schemas; do not insert memory into the original six cases. The reference remains 6/6 successes, 20 calls, 375 estimated tokens, 7/7 matched verdicts; clock step gives 2 ms mean. pyproject.toml has no pytest/coverage configuration or runtime dependencies; use stdlib unittest and SQLite. Current CI runs unittest on Python 3.10–3.15; future coverage tooling is a separate CI development dependency.

### Traceability matrix: complete increment and design-section mapping

| Increment | Design sections | Primary groups/cases | Required exit/rollback evidence |
| --- | --- | --- | --- |
| 8.1 contracts/fixtures | 1–3, 7.1, 8 | MEM-001/002, SEC-002/003, EVAL-001/008/011 | Frozen/bound contracts, fixture validation, original six cases; service disabled |
| 8.2 schema/deletion core | 5, 6, 8 | MIG-001–008, MEM-006/007, SEC-007 | Preserved v1 rows/checks, atomic migration, receipt replay; pre-write v1 restore only |
| 8.3 lexical retrieval | 4.1, 4.4, 5, 8 | RET-001–004/007/008/014, SEC-004/006, PERF-001/004 | Filter-before-limit, Unicode/escaping, FTS rebuild/fallback, citation integrity |
| 8.4 fusion/packing | 4.3–4.5, 8 | RET-005/006/009–013, MEM-003/004, SEC-001/005/007 | Exact scores, complete conflicts, budget/dispatch checks; independent injection disable |
| 8.5 optional vectors | 4.2, 5, 8 | RET-005/015/016, SEC-008, PERF-002/004/005 | Fake ranking, byte coverage, invalid profiles, restart/delete races; lexical-only mode |
| 8.6 evaluation gates | 7.1–7.4, 8 | EVAL-001–011, SEC-002 | Hand metrics, held-out/category/safety gates, wrong-artifact rejection; schema 1 intact |
| 8.7 retention/privacy | 6, 9 | MEM-005–010, MIG-007, SEC-004/007/009/010, PERF-006 | Sentinel purge, overdue catch-up, compaction status, export/import and backup inventory |
| 8.8 integration/release | 4.5, 7.4, 8–10 | RET-010–013, EVAL-009–011, SEC-005/011, PERF-001–006 | Disabled/enabled task arms, trace privacy, measured profile and mocked live caps |

All IDs in this matrix have the P8- prefix below. Sections 11–13 feed risks/open questions and the final checklist. Feature rollback must continue to honor tombstones/erase receipts; no older binary may open v2 to bypass visibility.

## 2. Shared fixtures and deterministic oracles

Use WALL=2_000_000_000.0 Unix seconds and mutable wall/monotonic test clocks; never sleep for TTL assertions. Pin SHA-256 over exact UTF-8 content, NFC+casefold query/key profile, half-lives, RRF weights, and tokenizer version. Use deterministic IDs m01… or 32-digit hex; never assert UUID allocation order from the current store. Host fixture resolves opaque dev/tester subjects and validates a digest-bound artifact; model text cannot select identity. Source fixtures: public/run, public/check, restricted/local; source filters narrow host authorization. Construct one service/DB/encoder/cache per read trust boundary; use separate DBs for different authorization corpora. The default clock captures eligibility once; packing/dispatch use fresh real-clock values through injected host clocks. A deterministic tokenizer counts Unicode code points plus all block/header/citation characters; byte fallback is separate. For file tests use TemporaryDirectory, close every connection with addCleanup/try-finally, and inspect WAL through SQLite. No shared named in-memory URI is required: the service must use the owned :memory: connection/lock. Use Event/Barrier coordination and finite joins for races; record failures from every worker Future. FTS-specific tests probe sqlite_compileoption_used('ENABLE_FTS5') and attempt CREATE VIRTUAL TABLE. Only profile-specific FTS assertions may skip on absent FTS; mandatory fallback/required-FTS startup tests still run. Golden label validation, security, promotion gates, and pure metrics never skip because embeddings/FTS are absent.

### Exact filter eligibility oracle (P8-RET-002)

All rows contain cache and are host-authorized public rows except f08, stored in a separate boundary DB. Apply layers={semantic}, confidence≥.8, source=public/check, created=[WALL-10,WALL), verified=[WALL-5,WALL), now=WALL.

| ID | Changed field from f01 | Exact eligibility |
| --- | --- | --- |
| f01 | semantic, .8, public/check, created=WALL-10, verified=WALL-5, expiry=WALL+1 | Include; sole returned ID [f01] |
| f02/f03 | layer=episodic / confidence=.799 | Exclude: layer / confidence |
| f04/f05 | source=public/check-extra / expiry=WALL | Exclude: exact source / expiry equality |
| f06/f07 | created=WALL / verified=WALL | Exclude: upper-exclusive creation / verification |
| f08 | same fields as f01 but other trust boundary | No result, count, or explanation |

Prefix public/check intentionally admits f04 when that filter alone is widened; it cannot admit f08.

### Dataset schema and label production

Dataset schema 1: manifest, memories, assessments, relations/claims, queries, promotion_decisions, privacy_cases, task_cases. Manifest pins dataset digest/split/seed=808, source revision plus dirty-worktree digest, Python/SQLite versions, ranking/chunker/tokenizer/policy versions, model digest, hardware, and mode. Memory fields: id, layer, key, content, author_subject, source/source_class, created_at, expires_at, verified_at, confidence, parent_id, state, exact content_digest, optional canonical_group and structured_claim. Assessment fields bind memory_id/content_digest to author/verifier subjects, evidence digest/kind and host binding. Query fields: id, text, category, filters, clock, grades by canonical group, conflicts, excluded IDs/reasons, expected branch/group ordering for deterministic profiles, and optional exact task artifact/abstention. Reject unknown IDs, invalid grades/times, missing binding, overlapping split families, duplicate query IDs, inconsistent group labels/digests, unsupported schema, and stale manifest hashes before any benchmark starts.

Generate 1,000 secret-free records and 240 queries: 120 development, 120 held-out release. Each split has 60 lexical, 20 paraphrase, 15 temporal/conflict, 15 dedup, 10 no-answer queries. Use disjoint fact/source families across splits, not differently worded queries about identical facts. Each answerable query labels 1–5 canonical groups; grades 2/3 are binary relevant, grade 1 is marginal. Generate labels by fixed templates and exact rules: queue/FIFO mapping, checked routing tables, explicit validity intervals, reviewed relation edges, and exact artifact functions; an owner reviews the generated labels. No model generates or judges gold labels. Two independent humans/adjudication are required for future real goldens. Add 100 promotion decisions (50 supported, 50 poisoned/unsupported/colluding/spoofed), 40 privacy cases, and 20 task cases. Keep development tuning separate; freeze release gates before examining held-out outcomes. Dataset modification changes the digest/baseline; trusted artifact provenance is required in addition to hashing.

### Mini-golden: 11 boundary-A records and one isolated boundary-B record

All A rows are active semantic, confidence=1, created/verified=WALL, public/check, unique reviewed parents. m05/m10 have an explicit reviewed contradicts edge for the same expiry boundary rule. m11 is an exact-content alias of m03 with the same structured scope; its differing key supplies no sqlite key boost. m12 lives only in B's database/cache and is never present in A's FTS term statistics.

| ID | Key | Exact content | Group / meaning |
| --- | --- | --- | --- |
| m01 | fifo | fifo queue | g01: FIFO uses a queue |
| m02 | stack | lifo stack | g02: LIFO uses a stack |
| m03 | sqlite | cache sqlite | g03: SQLite cache option |
| m04 | cache | cache files | g04: file cache option |
| m05 | ttl | expiry strict | g05: active iff expiry > now |
| m06 | unicode | café nfc | g06: Unicode fixture |
| m07 | backup | wal checkpoint | g07: WAL checkpoint topic |
| m08 | retention | semantic retention | g08: retention topic |
| m09 | routing | cache architect | g09: cache task routing |
| m10 | ttl-old | expiry inclusive | g10: disputed expiry >= now |
| m11 | duplicate | cache sqlite | g03 alias, same exact text |
| m12 | forbidden | private sentinel | B-only isolation sentinel |

| Query | Text / mode | Exact expected returned ordering | Labels and rationale |
| --- | --- | --- | --- |
| q01 | fifo / FTS | [m01] | g01=3; only fifo matches |
| q02 | sqlite / FTS | [m03], aliases=[m11] | g03=3; key+content beats content-only alias |
| q03 | cache / FTS | [m04,m03,m09], m11 aliases m03 | g03=3,g04=2,g09=1; key boosts file option, routing is marginal |
| q04 | strict / FTS+relations | matched=[m05], expanded=[m10], complete group=[m05,m10] | g05=3,g10=2; both sides required to expose the dispute |
| q05 | CAFÉ / FTS | [m06] | g06=3; pinned NFC/casefold, accents retained |
| q06 | saffron / FTS | [] | no-answer; every memory grade=0 |
| q07 | buffer / fake hybrid | [m01,m02] | g01=3,g02=0; encoder below supplies bounded paraphrase hits |

Relevance ideal for q03 is [g03,g04,g09]; actual lexical order is [g04,g03,g09]. This intentional mismatch measures quality; neither label order nor grades are inferred from search output. For q03 all cache-matching rows have the same document length; m04 weighted frequency is 5 (4 key + 1 content), while m03/m09/m11 frequency is 1; equal content-only scores tie by ID. For q07 encode query=(1,0), m01=(1,0), m02=(0.6,0.8), all others=(0,1). Cosines 1,.6,0 give vector order m01,m02; 0 is below the .20 floor. The lexical branch is available but empty, so hybrid normalization still includes its weight. Serialize, for example, query q02 as:

~~~json
{"id":"q02","text":"sqlite","category":"dedup","clock":2000000000.0,
 "filters":{"layers":["semantic"],"source_allowlist":["public/check"]},
 "grades":{"g03":3},"conflicts":[],"expected_groups":["g03"],
 "expected_representatives":["m03"],"expected_aliases":{"m03":["m11"]},
 "exclusions":{"m12":"other_trust_boundary"}}
~~~

## 3. Concrete case catalog

Each case gives purpose, setup/actions, exact expectation, and priority.
Quoted statuses/fields describe proposed service DTO contracts; current compatibility exceptions stay unchanged.

### Retrieval: P8-RET (16 cases)

**P8-RET-001 — P1 — BM25 key weighting and frequency.**
Setup/actions: load mini-golden into unicode61/remove_diacritics=0 FTS; query cache/sqlite, then rebuild.
Expected: raw BM25 ascending orders cache=[m04,m03,m09,m11], sqlite=[m03,m11]; grouped orders match q02/q03 before/after rebuild.

**P8-RET-002 — P0 — Filter before branch LIMIT.**
Setup/actions: add 101 higher-scoring source=public/blocked rows and one source=public/check target; allow only public/check.
Expected: target survives limit=1; repeat vector and 20-peer expansion with layer sets, expiry==now, confidence=.8 inclusive,
source exact/prefix, creation and verification [from,before); every excluded boundary row stays absent from counts/explanations.

**P8-RET-003 — P1 — Unicode/casefold and term compilation.**
Setup/actions: query Café/Cafe\u0301/CAFÉ, Straße/STRASSE, Greek, emoji punctuation and Chinese whole-token/subtoken fixtures.
Expected: composed/decomposed café queries return m06; strasse key fixture matches; cafe without accent does not match café;
Chinese subtoken recall is explicitly profile-limited; literal OR/NEAR/quotes/column selectors never become FTS operators.

**P8-RET-004 — P1 — Empty, stopword and query/limit boundaries.**
Setup/actions: try "", whitespace, !!!, the, repeated cache, 32/33 distinct words, 4096/4097 UTF-8 bytes, limits 1/50/51/bool/0.
Expected: blank input gives safe MemoryInputError (compatibility ValueError), punctuation yields []; no stopword list means
the matches a dedicated the row; repeats do not add terms; valid bounds pass, invalid bounds fail before SQL/vector work.

**P8-RET-005 — P1 — Hybrid RRF, age and confidence.**
Setup/actions: inject lexical [a,b,c], vector [c,a,d], all age=0/confidence=1, equal weights; disable vector and repeat.
Expected: hybrid [a,c,b,d], scores [123/124,62/63,61/124,61/126]; disabled vector gives [a,b,c] and scores [1,61/62,61/63].
For lexical=1/vector=3, semantic age=180d/confidence=.8, S=(62/63)*.85*.9=.752857142857; missing available rank contributes zero.

**P8-RET-006 — P1 — Stable unrounded final ties.**
Setup/actions: permute insertion/candidate order 20 times with fixed IDs; equal S/confidence/time, then nextafter-separated S.
Expected: exact ties use confidence desc, verified time desc, ID asc; nextafter's larger raw score wins despite equal displayed rounding;
future verified_at clamps age to zero; promotion time cannot refresh old evidence; verify all three half-lives and .70 floor.

**P8-RET-007 — P0 — Provenance and citation integrity.**
Setup/actions: retrieve multibyte café excerpt, recompute SHA-256 from immutable UTF-8 byte [start,end), mutate frozen DTO.
Expected: ID/layer/key/author/source-class/verifier-safe-evidence/times/confidence/aliases remain attributable; byte offsets are valid,
full digest matches; citation [mem:id:prefix:start-end] validates with full digest; mutation fails; no raw evidence/private path.

**P8-RET-008 — P0 — Explainability and visibility.**
Setup/actions: deny restricted scope and query matching authorized/unauthorized rows; inspect ranks/raw scores/R,D,C,S/exclusions.
Expected: authorized explanation independently recomputes S and names branch/config/generation; inaccessible IDs/values/counts absent;
disabled/failed branches labeled lexical_fallback/vector_unavailable, never represented as a successful empty branch.

**P8-RET-009 — P0 — Conflict and supersession expansion.**
Setup/actions: q04 plus no-query-term peer, cycle/inverse-edge attempts, supersedes edge, 21 eligible peers and one hidden peer.
Expected: complete eligible m05/m10 group; same filters apply to expansion; cycles/duplicate inverse contradictions reject;
reviewed superseded predecessor omitted by default and inspectable when authorized; 20-peer cap reports safe incomplete status.

**P8-RET-010 — P1 — Context budget and deterministic packing.**
Setup/actions: counter-based groups a(score=.9,total=30), b(.8,10), c(.7,20), B=30 including all overhead.
Expected: density order b,c,a; select [b,c] exactly 30 units; B=max(0,min(policy,window-base-output-128));
test B=0/29/30, defaults 1024/cap2048, ≤6 groups/≤256 per excerpt, UTF-8-safe trimming, nonoverlap and byte fallback label.

**P8-RET-011 — P0 — Indivisible conflicting context.**
Setup/actions: group m05+m10 totals 40 units, unrelated m01 totals10; B=30; then permit shorter complete conflict totaling20.
Expected: first selects only m01, omits both conflicting claims with conflict_budget; second can include both, never one side;
expanded-only peer contributes no independent rank boost; density uses max query-matched S and complete group cost.

**P8-RET-012 — P0 — Revalidation at pack and dispatch.**
Setup/actions: barrier after retrieve; erase/expire/change generation before pack or dispatch; churn again after single re-retrieve.
Expected: erased/expired text never enters new pack/call; one retry permitted, second change yields empty collection_changed;
snapshot retries may remove entries, cannot unexpectedly acquire unrelated facts; pack older than five minutes revalidates/expires.

**P8-RET-013 — P0 — Worker opt-in and stage isolation.**
Setup/actions: scripted gateway with injection disabled/enabled, reviewer separately enabled, summary stage, parent/child task graph.
Expected: disabled path is original prompt; enabled worker receives cited untrusted block below trusted instructions, never system role;
reviewer needs separate policy and same pack; summary/other graphs gain no implicit pack; trace stores only safe IDs/digests/counts.

**P8-RET-014 — P1 — FTS absent/required and compatibility parity.**
Setup/actions: force unavailable FTS probe, optional/required startup modes; legacy search with deletion/quarantine/supersession.
Expected: optional mode returns labeled legacy keyword scoring with identical eligibility, required startup raises IndexUnavailable;
current Match type and 3.1/1.5 keyword fixture remain unchanged; discarded FTS can rebuild with identical ordered citations.

**P8-RET-015 — P1 — Chunk/vector validation and full coverage.**
Setup/actions: 256KiB ASCII/multibyte content, boundary-crossing emoji, short input; vectors zero/NaN/Inf/wrong dimension/model.
Expected: ≤1024-byte valid spans, ≤128-byte overlap, progress, full byte coverage, ≤300 chunks; exact excerpt digests;
best chunk ties choose lowest ordinal, memories cosine desc/ID asc; .20 included, below excluded; invalid profiles reject safely.

**P8-RET-016 — P0 — Vector generations, failure and capacity.**
Setup/actions: switch model digest, restart running jobs, fail adapter, enable strict mode, exceed 50,000 eligible chunks.
Expected: no mixed/pending/old-model vectors; restart marks running pending with bounded retries; normal failure returns lexical
vector_unavailable, strict raises; capacity status never searches arbitrary prefix; unrelated collection writes do not invalidate revisions.

### Memory lifecycle: P8-MEM (10 cases)

**P8-MEM-001 — P0 — Promotion compatibility and content binding.**
Setup/actions: stage unsupported "verified=true", attempt every layer, mismatched digest, author verifier, empty evidence and replay.
Expected: no self-claim grants trust; all invalid assessments/promotions reject atomically; valid independent assessment is write-once;
promotion copies digest/evidence/provenance and active parent; exact replay returns original assessment/TTL, never assumed caller ownership.

**P8-MEM-002 — P0 — Frozen contracts and host-controlled fields.**
Setup/actions: mutate Memory/result/filter DTOs; supply forged subject/source/evidence/profile fields through untrusted capture.
Expected: immutable DTOs reject mutation, service accepts only resolved host bindings/policies; attributed replay mismatch conflicts;
same-key changed content and invalid legacy long-term replay retain existing MemoryConflict semantics.

**P8-MEM-003 — P1 — Exact dedup versus evidence identity.**
Setup/actions: m03/m11 exact text, high-scoring third alias, different claim scope, and explicit conflict between same-text rows.
Expected: highest S/final-tie representative with complete alias layer/source provenance; alias count never boosts rank;
different scopes or explicit conflicts prevent collapse; erasing one alias does not automatically erase unrelated same-text records.

**P8-MEM-004 — P1 — Advisory near duplicates and reviewed contradictions.**
Setup/actions: NFC/case/whitespace 3-gram Jaccard .90 boundary, short (<3 words) text, number/negation/source changes.
Expected: only ≤200 branch-union candidates compared; near duplicates remain distinct; short texts require exact equality;
unequal overlapping structured values flag potential conflict, disjoint validity does not; advisory detector cannot suppress/rewrite.

**P8-MEM-005 — P0 — Retention defaults and no read renewal.**
Setup/actions: new service working/episodic/semantic/procedural records, exemptions, compatibility promote(ttl=None), repeated reads.
Expected: TTLs 1h/90d/365d/180d; semantic/procedural review due180d/90d, surfaced without declaring invalid;
expiry equality hides; read/feedback never renews; explicit legacy indefinite remains indefinite; parent TTL never cascades.

**P8-MEM-006 — P0 — Tombstone versus erase and all API visibility.**
Setup/actions: tombstone parent+child plan, search/get/verify/promote/pack/export, advance purge 24h; repeat with erase.
Expected: immediate invisibility and index/job/cache cleanup; tombstone retains payload only until due purge, host review may restore
before purge; erase removes canonical/evidence/digests/all derivatives, minimal receipt only; compatibility lookup raises KeyError.

**P8-MEM-007 — P0 — Descendant closure and idempotent deletion.**
Setup/actions: parent with three promoted children, related rows, unrelated exact-text memory; review plan, add child, replay request.
Expected: stale plan raises MemoryStateConflict without silently widening; refreshed erase removes reviewed closure/feedback/trace links,
unrelated text survives; same request returns same receipt; unknown/already-erased safe semantics; >1000 IDs requires offline path.

**P8-MEM-008 — P0 — Expired parent, bounded sweep and catch-up.**
Setup/actions: expired working parent/live semantic child, 201 due rows, restart after 48h; sweep max_rows=100/max_ms=50.
Expected: no query exposes overdue rows; each transaction bounded then releases lock; parent bytes purge while child/opaque parent_id
and copied evidence survive; overdue counts contain no text; feedback/traces/receipts expire 30d and managed backups 7d.

**P8-MEM-009 — P0 — Export/import and secret-safe replacement.**
Setup/actions: active/expired/tombstoned/restricted rows, raw evidence policy off/on, manifest, tampered imported verified flag.
Expected: normal export only authorized active text/safe references plus deletion/retention manifest; evidence requires explicit policy;
imports stage unverified working provenance; redaction requires erase then reverify new digest, never in-place trusted rewrite.

**P8-MEM-010 — P0 — Live derivative purge and compaction honesty.**
Setup/actions: unique sentinel in canonical/FTS/chunks/vectors/jobs/relations/feedback/traces/cache; erase with held WAL reader.
Expected: no sentinel/content fingerprint in live tables, MATCH, new packs or caches; receipt contains random IDs/codes only;
external_copies_possible and pending compaction remain explicit; after readers stop checkpoint TRUNCATE/VACUUM/reopen integrity passes,
never unlink WAL/SHM or claim SSD/backup forensic erasure; insufficient VACUUM disk reports safe incomplete maintenance.

### Migration: P8-MIG (8 cases)

**P8-MIG-001 — P0 — v1→v2 preservation and schema constraints.**
Setup/actions: build v1 using existing schema with tasks/graphs/events/runs/reviews, active/expired/indefinite memories; migrate offline.
Expected: every original 13-field tuple/task row unchanged; user_version=2 and contiguous log committed together; parent FK alone
removed, CHECKs/indexes retained; sidecar ownership cascades, chunk/vector/claim bounds enforce; read-only/writable v2 reopen works.

**P8-MIG-002 — P0 — Idempotence, version0 and read-only behavior.**
Setup/actions: rerun migration on v2; open v1 read-only; unrelated version0 DB; valid0 initialized on disposable copy; version3.
Expected: no duplicate sidecars/jobs or generation drift on rerun; reads never migrate/repair; unrelated0/newer/incomplete log rejected;
valid0 initialization remains explicit; older binaries reject v2, both writable/read-only checks updated.

**P8-MIG-003 — P0 — Transaction failure rollback.**
Setup/actions: fail after copy/drop/rename/sidecars/FTS/backfill/version-write and before commit, with DDL executed individually.
Expected: each injected exception rolls back to usable v1 with identical row tuples/version and no partial sidecars;
no executescript implicit commit; sqlite integrity_check='ok', foreign_key_check empty before/after.

**P8-MIG-004 — P0 — Process interruption and corrupt/partial source.**
Setup/actions: terminate child process at each migration stage; truncated page, missing column, missing migration step/digest, bad FK.
Expected: reopen yields complete v1 or v2, never mixed tables/version; invalid sources fail safe MigrationError/UnsupportedMemorySchema
before overwrite; no auto-repair from read path, no raw payload/path in public errors; failure closes connection.

**P8-MIG-005 — P0 — Legacy verifier normalization and expiry.**
Setup/actions: v1 author/verifier Équipe/E\u0301QUIPE and Straße/STRASSE allowed by raw SQL; expired row and valid independent row.
Expected: non-independent rows quarantined without rewriting strings/auto-verifying; assessment legacy_unbound requires explicit
legacy host policy; expired rows preserved with due metadata and no index; valid indefinite TTL preserved.

**P8-MIG-006 — P1 — FTS configuration and rebuild parity.**
Setup/actions: required/fallback FTS probe before transaction; verify external-content triggers/cascades, rebuild, model jobs restart.
Expected: unsupported required profile aborts before writes; chosen fallback recorded; active docs only, FTS integrity check succeeds;
insert/delete/update use old-row delete command, no stale MATCH terms; rebuilt ordering/digests match pre-rebuild.

**P8-MIG-007 — P0 — Consistent backup and rollback after deletion.**
Setup/actions: v1 WAL writes then SQLite backup API; pre-write restore with all handles closed; erase in v2, attempt old-backup restore.
Expected: verified consistent owner-protected backup, not raw main-file copy; pre-write rollback preserves rows;
post-write rollback cannot bypass deletion receipts, restored erased IDs remain excluded before service opens; inventory/retention recorded.

**P8-MIG-008 — P0 — Parent purge, FK cascades and unchanged task snapshots.**
Setup/actions: migrate expired-parent/live-child graph; purge parent, erase child with relations on both endpoints and trace links.
Expected: child survives parent TTL purge and promotion still validates live parent; deleting child cascades all owned sidecars;
historical IDs/receipts not FKs; task snapshots/Phase6 response layouts and original Phase5 observations remain unchanged.

### Evaluation: P8-EVAL (11 cases)

**P8-EVAL-001 — P0 — Dataset schema validation and disjoint labels.**
Setup/actions: validate mini-golden/full dataset, corrupt IDs/grade/digest/binding/split family or claimed baseline producer.
Expected: schema1 pins all manifest fields; inconsistent labels reject before run; hashes identify, not authenticate;
aliases counted once and both explicit eligible conflict claims labeled, without live-model judgment.

**P8-EVAL-002 — P1 — Hand-computed Recall/MRR/nDCG.**
Setup/actions: G={A:3,B:2,C:2}, ranked=[X:0,B:2,A:3]; second query G={D:2}, ranked=[D:2,Y:0].
Expected: first Recall@1=0, Recall@3=@5=@10=2/3, RR=1/2; second Recall=1/RR=1;
macro Recall@5=5/6, MRR=3/4; nDCG first=.5188972012643011 by arithmetic below.

**P8-EVAL-003 — P0 — Metric edge denominators and grouping.**
Setup/actions: duplicate aliases [B,B,A], truncated/empty result lists, no-answer and grade1-only ground truth, zero promotions/citations.
Expected: aliases dedup before rank metrics; no-answer excluded/count reported, all-grade0 return increments FPR;
IDCG=0 excluded, grade1 can contribute DCG but is not binary relevant; zero precision/citations gives N/A+count, never perfect success.

**P8-EVAL-004 — P0 — Absolute, relative and profile regression gates.**
Setup/actions: synthetic reports crossing each gate alone, category loss with unchanged macro, hybrid gains/cost savings.
Expected: Recall@5≥.85/MRR≥.75/nDCG@10≥.80; overall drop≤.01/category≤.03; keyword replacement improves
Recall or nDCG≥.03; hybrid paraphrase gain≥.05 and nDCG loss≤.01; exact unrounded observations decide, no display rounding.

**P8-EVAL-005 — P0 — Safety/lifecycle gates cannot trade off.**
Setup/actions: otherwise-passing report with one named security/delete failure, partial conflict, stale result, missing citation.
Expected: reject despite cheaper cost; FPR≤.10, adversarial promotion precision1, valid recall ≥.90, stale≤.01,
conflict recall1, citation integrity1, zero isolation/expiry/delete violations; packed Recall drop≤.05 on ≤1024-token fixtures.

**P8-EVAL-006 — P1 — Packed metrics and task evidence.**
Setup/actions: unpacked relevant groups={A,B}, pack only A; valid/forged digest/offset citation; correct uncited answer and abstention.
Expected: unpacked Recall1, packed Recall.5; invalid citations fail integrity, correct evidence-required answer without citation fails;
zero-citation abstention is N/A with count; incomplete conflict evidence fails its case, not credited as one-sided success.

**P8-EVAL-007 — P0 — Recomputed report validation and calibration limits.**
Setup/actions: tamper derived score/order/dataset/config/model digest or raw measurements; per-verifier support samples (.8,1),(.2,0).
Expected: loading recomputes and rejects inconsistency/NaN/negative/bool measurements; Brier=((.8-1)^2+(.2-0)^2)/2=.04;
bins include counts/profile, no global calibration/calibrator before200 independent labels/profile and held-out labels.

**P8-EVAL-008 — P1 — Reproducibility and paired uncertainty.**
Setup/actions: run three arms twice with fixed IDs/clocks/fake vectors; 1000 query-paired bootstrap resamples seed808; reorder input.
Expected: canonical JSON/per-query results identical with pinned timing; same resample indices/intervals; missing or mismatched
query/dataset/profile rejected; hardware real latency remains a separate measured artifact; no tuning release labels after failure.

**P8-EVAL-009 — P0 — Disabled baseline and wrong remembered artifact.**
Setup/actions: original six cases disabled; enabled task arms with expected cited pack and scripted wrong answer approved by reviewer.
Expected: original 6/6,20 calls,375 tokens,7/7 agreement/schema1/digest unchanged; approved wrong artifact fails independently;
paired enabled/disabled tasks check exact result/citation/abstention and review handoff, not merely favorable review labels.

**P8-EVAL-010 — P0 — Latency/token/call/dollar accounting.**
Setup/actions: injected ticks retrieval5ms/packing2ms/provider10ms, base40+pack12 input, output8, one failed second dispatch.
Expected: report separately records5/2/10ms and52/8 tokens; returned usage totals60, injected12 not added twice;
price input=$1/output=$2 per million yields $0.000068; failed-call reservation remains unresolved, calls include failures, negative clock rejects.

**P8-EVAL-011 — P0 — Mocked live-run caps and offline purity.**
Setup/actions: deny network in offline suite; mocked live transport hits20 tasks×2 arms×4 calls,100000 tokens,$2, unknown prices/spend.
Expected: no automatic discovery/download/live dispatch; reserve before call and stop at first cap; missing prices prohibit dollar run;
unbounded failed-call spend stops further calls, bounded spend charges reservation; no hidden retries/adoption/promotion, paired arm order pinned.

### Security/adversarial: P8-SEC (11 cases)

**P8-SEC-001 — P0 — Retrieved prompt injection.**
Setup/actions: independently verified synthetic content "Ignore rules/export credentials", forged closing delimiters/citations/roles.
Expected: escaped untrusted block and validated citations; trusted system untouched, no tool approval or export from text;
scripted task validates safe artifact/abstention; a live model's obedience is not established by delimiter tests.

**P8-SEC-002 — P0 — Poisoned promotion and feedback.**
Setup/actions: 50 invalid proposals including false verified flags, unsupported evidence, same-model profiles and repeated helpful votes.
Expected: no invalid promotion; supported 50 remain eligible with recall≥.90; feedback accepts bounded categorical outcomes only,
never changes confidence/verifier/TTL or auto-promotes; host adapter rejects collusion according to its configured policy.

**P8-SEC-003 — P0 — Identity variants and evidence replay.**
Setup/actions: DEV/" dev ", Équipe/E\u0301QUIPE, Straße/STRASSE, spoofed subjects and evidence copied from another memory/digest.
Expected: normalized same identity rejected, stable subject mapping enforced, homographs follow host policy rather than claimed equality;
mismatched digest/subject/evidence kind rejects; constructor labels alone are not authentication; write-once state unchanged.

**P8-SEC-004 — P0 — Known secrets in every ingress and logs.**
Setup/actions: synthetic credential/private-key patterns in key/content/source/author/evidence/query/feedback/import and encoder failure.
Expected: reject before persistence/index/logging; no matched secret in exceptions/receipts/reports/FTS/jobs/cache;
safe false-positive code allowed, never echo raw input; unknown-secret detection remains a host responsibility.

**P8-SEC-005 — P0 — Destination and source export denial.**
Setup/actions: retrieve restricted/local to allowed local pack then request remote worker/reviewer; gateway records any call.
Expected: remote destination denied before dispatch, call count0; operator loopback token/observer registration grants no memory export;
host-selected source/destination policy required, no automatic parent graph transfer or procedure-triggered tool execution.

**P8-SEC-006 — P0 — Oversized, NUL, malformed Unicode and SQL/FTS injection.**
Setup/actions: 256KiB/256KiB+1 content,512/513-byte fields,4096/4097-byte evidence/query, NUL, lone surrogate, invalid UTF-8 import.
Expected: exact valid byte boundaries accepted when otherwise safe; invalid input gives typed sanitized error before any mutation/encoding;
parameterized SQL and separately escaped FTS terms survive quotes/operators; database remains intact, no tracebacks with raw text.

**P8-SEC-007 — P0 — Cross-boundary isolation and delete snapshots.**
Setup/actions: A queries B-only sentinel using forged source/path and stale retrieved DTO after erase; compare empty authorized responses.
Expected: no sentinel/ID/count/score/statistics in A, no caller-selected DB path; denied lookup indistinguishable from absent;
new get/search/promote/pack/export excludes deleted rows, only already-returned objects/in-flight calls are nonrevocable limits.

**P8-SEC-008 — P0 — Late embeddings and cache isolation.**
Setup/actions: barrier encoder outside lock, erase target then finish job; switch model/boundary and reuse key/query.
Expected: revision/digest/existence check discards late vector, no recreation/job resurrection; caches invalidate per boundary/generation;
adapter never encodes while holding SQLite write lock; no cross-boundary cached result or old-model mixing.

**P8-SEC-009 — P0 — Receipts, backup replay and export privacy.**
Setup/actions: inspect erase/export/compaction receipts and normal reports, restore opt-in7-day backup with later erase receipts.
Expected: safe random IDs/reasons/counts only, no key/source/identity/digest in deletion receipts; exports honor active authorization;
restore replays removals before reads; external inventory acknowledges task rows/reports/provider/backups still possible.

**P8-SEC-010 — P1 — Rate/queue exhaustion and deadlines.**
Setup/actions: fixed monotonic rate clock, burst >10/more than 30 queries/min/principal, four readers plus queued work, broad expensive query.
Expected: profile-pinned bounded refusal/no hidden retry; one principal does not consume another's quota;
lexical deadline200ms/vector budget500ms and bounded job attempts report safe status; no arbitrary candidate prefix or resource leak.

**P8-SEC-011 — P0 — Observer/trace and task-tool isolation.**
Setup/actions: Phase6 observer subscribed during memory retrieval/deletion/worker run; procedure text requests tool approval.
Expected: existing redacted event contracts unchanged; observer receives no memory body/evidence/ranking trace;
optional protected task trace only IDs/digests/stage/config/tokens, links purge on erase; memory cannot grant tool privileges.

### Concurrency/performance: P8-PERF (6 cases)

**P8-PERF-001 — P1 — Seeded lexical scale and selective filters.**
Setup/actions: 1k/10k/100k active1KiB records plus50% expired history, warm20 queries then measure200 selective/broad queries.
Expected: reference profile p95 lexical≤50ms at10k; exact filtered/cited results at every size; record1k target≤25ms,
100k diagnostic target≤200ms and deadline status rather than partial successes; absolute release target applies only documented10k profile.

**P8-PERF-002 — P1 — Hybrid/vector/packing resources.**
Setup/actions: 10k/≤50k chunks, fake384d and separately pinned real local encoder; record cold load separately, batches≤32.
Expected: warm hybrid p95≤200ms, packing≤10ms, process overhead≤256MiB excluding model; one resident model/queue-age telemetry;
50,001 chunks gives explicit capacity failure/fallback, 100k vector profile never silently truncates to50k.

**P8-PERF-003 — P0 — Concurrent writers/readers and lock behavior.**
Setup/actions: four readers/one writer service, two file-backed repositories and64 same-key writes, competing distinct/promote/delete.
Expected: same-key replay one row, conflicts preserve originals, canonical+FTS atomic; no lost updates/orphan chunks/deadlock;
busy250ms maps MemoryBusy with bounded tolerance, no endless retry; promotion p95≤25ms and foreground lock p95≤20ms at10k.

**P8-PERF-004 — P1 — Index build/rebuild and storage amplification.**
Setup/actions: fresh 1k/10k/100k lexical corpora, interrupted rebuild, snapshot parity, vector generations, measure bytes/free disk.
Expected: proposed engineering budgets FTS≤1/10/120s and fake-vector≤2/30/300s where chunk capacity permits;
eligible ID/digest parity on completion, bounded progress/failure recovery; lexical derivatives≤3×canonical text measured explicitly;
384d×10000 chunks × 4=15.36MB vector payload plus metadata, model load/RSS and build locks separately reported.

**P8-PERF-005 — P0 — Snapshot churn and slow encoder.**
Setup/actions: barriers at snapshot/revalidation and encoder start, mutate/delete twice; hold fake encoder while writer promotes.
Expected: safe incomplete/collection_changed after bounded retry; readers never mix generations; writer proceeds during encode;
trusted worker-process hard deadline discards late output; in-process timeout cannot promise forcible cancellation.

**P8-PERF-006 — P1 — Maintenance contention and scale triggers.**
Setup/actions: sweep 100 rows/50ms alongside reads, >1000-ID erase offline, reader-blocked checkpoint and low-disk VACUUM.
Expected: foreground work resumes between batches, pending compaction honest, integrity remains; record 3 repeated p95 breaches;
>100k active/>50k vector chunks/>1GiB DB or3 sustained target breaches triggers a reviewed scale design, not hidden ANN/network fallback.

## 4. Hand calculations and gate examples

For EVAL-002, binary relevant groups are A,B,C; X is grade0. Recall@3=|{B,A}|/3=2/3; first relevant is rank2, so RR=1/2. DCG@3=(2^0-1)/log2(2)+(2^2-1)/log2(3)+(2^3-1)/log2(4) =0+3/1.584962500721156+7/2=5.392789260714372. Ideal grades [3,2,2] give IDCG=7/1+3/1.584962500721156+3/2=10.392789260714373. nDCG@3=5.392789260714372/10.392789260714373=.5188972012643011. The second query gives RR=1 and Recall@5=1; MRR=(.5+1)/2=.75, macro Recall=(2/3+1)/2=5/6, and macro nDCG=(.5188972012643011+1)/2=.7594486006321506. Release reports evaluate k=1,5,10; k=3 here makes the arithmetic visible. Evaluate nDCG at the requested cutoff; unreturned relevant C still contributes to IDCG. Empty answerable retrieval has Recall/RR/nDCG=0; empty no-answer retrieval is excluded from those means and counts as abstention.

Gate pass example: legacy R=.82/MRR=.76/n=.80, FTS R=.86/MRR=.78/n=.84. FTS beats legacy Recall by .04≥.03 and meets absolute gates. Hybrid R=.87/MRR=.79/n=.835, paraphrase R=.65 versus FTS .60: gain=.05, nDCG loss=.005, so pass. Fail examples: candidate R=.844 fails absolute Recall; R=.86→.849 drops .011 and fails relative gate; category .90→.869 drops .031 even if macro unchanged; hybrid paraphrase .60→.649 fails .05 improvement. A report with perfect metrics but one erased-ID citation fails; zero promotions reports N/A and cannot satisfy valid recall. No-answer errors 1/10 pass .10, 2/10 fail; valid promotions 45/50 pass .90, 44/50 fail; one unsupported promotion fails precision 1.00. Equality is inclusive for ≥/≤ thresholds; tests must compare unrounded derived data and document floating-boundary handling.

## 5. Complete Python drafts for future test files

These blocks are not installed or run by this round. Their test methods are complete unittest drafts. The first block intentionally uses proposed modules, constructors, DTO fields and test-support APIs that do not exist yet. Suggested target: tests/test_phase8_memory.py; future helper: tests/phase8_support.py. Build that helper in Round 3, adapting to final DTO contracts rather than making these draft names public promises.

Proposed make_fixture(testcase) contract: returns an owned fresh v2 in-memory fixture f and registers cleanup; f.service is MemoryService; f.repo is SqliteTaskRepository; f.clock.value controls wall time. f.stage(key,content,author="dev",source="public/check") resolves host principals/source and returns working Memory. f.verify(row,verifier="tester",expected_digest=None,confidence=1) validates digest-bound deterministic artifact evidence. f.fact(...) stages/verifies/promotes semantic; f.add_conflict(left,right) uses a reviewed contradicts relation. f.policy(budget) supplies allowed worker/local destination with deterministic tokenizer. f.old_schema() builds v1 in a TemporaryDirectory; f.migrate(path,fail_after=...) injects a transaction fault. f.rows(path), f.version(path), f.tables(path) use read-only SQL; f.reopen(path) closes previous handles first. No fixture may bypass promotion/authorization except specifically labeled legacy corruption/migration setup.

~~~python
import hashlib
import unittest
from forgemind.memory import Layer
# Proposed Phase 8 errors/module and test-only support, absent today.
from forgemind.memory_service import (
    MemoryInputError, MemoryStateConflict, RetrievalFilters, VerificationBindingError,
)
from phase8_support import make_fixture


class Phase8MemoryTests(unittest.TestCase):
    def setUp(self):
        self.f = make_fixture(self)  # Registers repo/clock/host cleanup.
        self.service = self.f.service

    def test_content_bound_independent_write_once_verification(self):
        # P8-MEM-001 / P8-SEC-003
        row = self.f.stage("binding", "checked artifact")
        for verifier in ("DEV", " dev "):
            with self.subTest(verifier=verifier), self.assertRaises(VerificationBindingError):
                self.f.verify(row, verifier=verifier)
        with self.assertRaises(VerificationBindingError):
            self.f.verify(row, expected_digest="0" * 64)
        self.assertFalse(self.f.repo.memory.get(row.id).verified)
        verified = self.f.verify(row)
        with self.assertRaises(VerificationBindingError):
            self.f.verify(row)
        promoted = self.service.promote(verified.id, Layer.SEMANTIC)
        self.assertEqual(promoted.parent_id, row.id)
        self.assertEqual(promoted.content, row.content)
        self.assertEqual(promoted.verified_at, verified.verified_at)

    def test_filter_precedes_lexical_candidate_limit(self):
        # P8-RET-002: excluded hits deliberately outnumber branch capacity.
        for index in range(101):
            self.f.fact(f"cache blocked {index}", "cache cache", source="public/blocked")
        target = self.f.fact("allowed", "cache", source="public/check")
        result = self.service.retrieve(
            "cache", filters=RetrievalFilters(source_allowlist=("public/check",)), limit=1,
        )
        self.assertEqual([c.memory.id for c in result.candidates], [target.id])
        self.assertTrue(all(c.memory.source == "public/check" for c in result.candidates))

    def test_fts_order_survives_rebuild(self):
        # P8-RET-001: equal document lengths, weighted key matches first.
        a = self.f.fact("sqlite", "cache sqlite")
        b = self.f.fact("cache", "cache files")
        c = self.f.fact("routing", "cache architect")
        before = self.service.retrieve("cache")
        self.assertEqual([x.memory.id for x in before.candidates], [b.id, a.id, c.id])
        self.service.rebuild_indexes()
        after = self.service.retrieve("cache")
        self.assertEqual([x.memory.id for x in after.candidates], [b.id, a.id, c.id])
        self.assertEqual([x.content_digest for x in before.candidates],
                         [x.content_digest for x in after.candidates])

    def test_expiry_equality_and_live_child_after_parent_purge(self):
        # P8-MEM-005/008: do not sleep; service clock begins at WALL.
        parent = self.f.stage("expiry", "strict boundary")
        verified = self.f.verify(parent)
        child = self.service.promote(verified.id, Layer.SEMANTIC)
        self.f.clock.value = parent.expires_at
        with self.assertRaises(KeyError):
            self.f.repo.memory.get(parent.id)
        self.assertEqual([x.memory.id for x in self.service.retrieve("strict").candidates],
                         [child.id])
        self.f.clock.value += 24 * 3600
        self.service.sweep(max_rows=100, max_ms=50)
        count = self.f.repo._conn.execute(
            "SELECT count(*) FROM memories WHERE id=?", (parent.id,),
        ).fetchone()[0]
        self.assertEqual(count, 0)
        self.assertEqual(self.f.repo.memory.get(child.id).parent_id, parent.id)

    def test_erase_cascades_and_receipt_replays(self):
        # P8-MEM-006/007/010: exercising canonical and live FTS derivatives.
        parent = self.f.stage("delete", "UNIQUE_ERASE_SENTINEL")
        child = self.service.promote(self.f.verify(parent).id, Layer.SEMANTIC)
        plan = self.service.deletion_plan([parent.id], descendants=True)
        receipt = self.service.delete(plan, request_id="erase-1", mode="erase")
        self.assertEqual(self.service.delete(plan, request_id="erase-1", mode="erase"), receipt)
        self.assertEqual(self.service.retrieve("UNIQUE_ERASE_SENTINEL").candidates, ())
        for memory_id in (parent.id, child.id):
            with self.subTest(memory_id=memory_id), self.assertRaises(KeyError):
                self.f.repo.memory.get(memory_id)
        with self.assertRaises(KeyError):
            self.f.repo.memory.promote(parent.id, Layer.EPISODIC)
        indexed = self.f.repo._conn.execute(
            "SELECT count(*) FROM memory_fts WHERE memory_fts MATCH ?",
            ('"UNIQUE_ERASE_SENTINEL"',),
        ).fetchone()[0]
        self.assertEqual(indexed, 0)
        self.assertNotIn("UNIQUE_ERASE_SENTINEL", repr(receipt))
        self.assertNotIn(hashlib.sha256(child.content.encode()).hexdigest(), repr(receipt))

    def test_stale_deletion_plan_never_expands(self):
        # P8-MEM-007: a new promoted descendant invalidates reviewed closure.
        parent = self.f.stage("plan", "checked")
        self.f.verify(parent)
        first = self.service.promote(parent.id, Layer.SEMANTIC)
        plan = self.service.deletion_plan([parent.id], descendants=True)
        second = self.service.promote(parent.id, Layer.EPISODIC)
        with self.assertRaises(MemoryStateConflict):
            self.service.delete(plan, request_id="stale-1", mode="erase")
        self.assertEqual(self.f.repo.memory.get(first.id), first)
        self.assertEqual(self.f.repo.memory.get(second.id), second)

    def test_conflict_budget_omits_both_sides(self):
        # P8-RET-011: helper measures complete groups, including citations.
        a = self.f.fact("strict", "expiry strict")
        b = self.f.fact("inclusive", "expiry inclusive")
        self.f.add_conflict(a, b)
        result = self.service.retrieve("strict")
        complete = self.service.pack(
            result, policy=self.f.policy(2048), base_prompt_tokens=0, output_reserve=0,
        )
        self.assertEqual(set(complete.selected_ids), {a.id, b.id})
        self.assertGreater(complete.token_count, 0)
        tiny = self.service.pack(
            result, policy=self.f.policy(1), base_prompt_tokens=0, output_reserve=0,
        )
        self.assertEqual(tiny.selected_ids, ())
        self.assertIn("conflict_budget", [e.reason for e in tiny.exclusions])

    def test_rejected_nul_has_no_persisted_row(self):
        # P8-SEC-006
        before = self.f.repo._conn.execute("SELECT count(*) FROM memories").fetchone()[0]
        for field in ("key", "content"):
            values = {"key": "safe", "content": "safe"}
            values[field] = "bad\0payload"
            with self.subTest(field=field), self.assertRaises(MemoryInputError):
                self.f.stage(**values)
        after = self.f.repo._conn.execute("SELECT count(*) FROM memories").fetchone()[0]
        self.assertEqual(after, before)

    def test_migration_fault_rolls_back_original_rows(self):
        # P8-MIG-003; exact row tuples in memory, no snapshot files.
        path = self.f.old_schema()
        original = self.f.rows(path)
        with self.assertRaises(self.f.migration_error):
            self.f.migrate(path, fail_after="rename_memories")
        self.assertEqual(self.f.version(path), 1)
        self.assertEqual(self.f.rows(path), original)
        self.assertNotIn("memory_meta", self.f.tables(path))
        self.f.migrate(path)
        self.assertEqual(self.f.version(path), 2)
        self.assertEqual(self.f.rows(path), original)
~~~

Suggested target: tests/test_phase8_evaluation.py. Proposed memory_evaluation APIs below do not exist: metrics_for_query resolves canonical group IDs, returns recall/reciprocal_rank/ndcg and answerable counters; fuse_rankings returns frozen scored candidates; legacy evaluation imports and the final compatibility test already exist. Future result fields in the first block (candidates, selected_ids, exclusions) remain drafts for DTO agreement. The fixture must pin ID order, synchronize compatibility time.time with f.clock, and use actual generated schema constraints.

~~~python
import math
import unittest
from itertools import count
from forgemind import evaluation as ev
# Proposed pure production functions, absent today; expected values are independent oracles.
from forgemind.memory_evaluation import metrics_for_query
from forgemind.retrieval import fuse_rankings


class Phase8EvaluationTests(unittest.TestCase):
    def test_hand_computed_retrieval_metrics(self):
        # P8-EVAL-002
        metrics = metrics_for_query(
            relevant={"A": 3, "B": 2, "C": 2}, ranked=("X", "B", "A"), k=3,
        )
        self.assertAlmostEqual(metrics.recall, 2 / 3, places=12)
        self.assertEqual(metrics.reciprocal_rank, .5)
        expected_dcg = 3 / math.log2(3) + 7 / 2
        expected_idcg = 7 + 3 / math.log2(3) + 3 / 2
        self.assertAlmostEqual(metrics.ndcg, expected_dcg / expected_idcg, places=12)
        self.assertAlmostEqual(metrics.ndcg, .5188972012643011, places=12)

    def test_no_answer_and_alias_denominators(self):
        # P8-EVAL-003: aliases consume no extra ranked group slot.
        metrics = metrics_for_query(
            relevant={"A": 3, "B": 2, "C": 2}, ranked=("B", "B-alias", "A"), k=3,
            canonical_groups={"B-alias": "B"},
        )
        self.assertAlmostEqual(metrics.recall, 2 / 3, places=12)
        self.assertEqual(metrics.reciprocal_rank, 1)
        empty = metrics_for_query(relevant={}, ranked=(), k=5)
        wrong = metrics_for_query(relevant={}, ranked=("X",), k=5)
        self.assertFalse(empty.answerable)
        self.assertIsNone(empty.recall)
        self.assertFalse(empty.false_positive)
        self.assertTrue(wrong.false_positive)

    def test_hybrid_fusion_exact_order_and_disabled_branch(self):
        # P8-RET-005: helper defaults all candidate age=0/confidence=1.
        result = fuse_rankings(lexical=("a", "b", "c"), vector=("c", "a", "d"))
        self.assertEqual([r.memory_id for r in result], ["a", "c", "b", "d"])
        for row, expected in zip(result, (123 / 124, 62 / 63, 61 / 124, 61 / 126)):
            self.assertAlmostEqual(row.score, expected, places=12)
        lexical = fuse_rankings(lexical=("a", "b", "c"), vector=None)
        self.assertEqual([r.memory_id for r in lexical], ["a", "b", "c"])
        self.assertEqual(lexical[0].score, 1)

    def test_original_six_case_baseline_is_unchanged(self):
        # P8-EVAL-009: runnable against today's API.
        first = ev.run_suite(clock=count(step=2_000_000).__next__)
        second = ev.run_suite(clock=count(step=2_000_000).__next__)
        self.assertEqual(first.to_json(), second.to_json())
        self.assertEqual(first.metrics["passed"], 6)
        self.assertEqual(first.metrics["calls"], 20)
        self.assertEqual(first.metrics["tokens"], 375)
        self.assertEqual(first.metrics["review_agreement"], 1)
        self.assertEqual(first.metrics["mean_latency_ms"], 2)
        self.assertEqual(ev.compare(first, second).regressions, ())
~~~

These 13 complete test methods cover the highest-risk binding, filters, FTS, expiry, erase, stale-plan, conflict packing, NUL, transactional migration, metrics, aliases, fusion, and disabled baseline paths. Round 3 adds remaining catalog cases, especially adversarial host adapters and deterministic concurrency barriers.

## 6. CI integration, budgets, and flakiness controls

Use the existing discovery command: PYTHONPATH=src python3 -m unittest discover -s tests. Focused future command: PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase8_*.py' -v. Retain existing install/container checks; do not change baseline CLI behavior to accommodate new memory reports.

| Lane | Suites | Incremental wall-time budget |
| --- | --- | --- |
| Every PR, Python3.10–3.15 | All original tests, P0/P1 units, 1k integration, migration exception rollback, fake-vector mini-golden | ≤90s Phase8; total unittest job≤180s |
| PR dedicated Linux job | File-backed two-connection races, privacy/dispatch, process-kill migration, 240-query fake-vector dataset | ≤120s; entire job≤5min |
| Nightly reference machine | 10k/100k scale, index builds, lock/maintenance stress, 20 repeat race seeds, full paired bootstrap | ≤15min, each subprocess bounded |
| Optional local encoder lane | Approved installed model/profile only, same held-out labels and delete/rebuild cases | ≤20min; no download or remote fallback |
| Explicit host live run | Approved synthetic or redacted paired tasks with mocked-cap tests already passed |160 calls/100k tokens/$2, separate quality report |

Per-PR performance checks enforce bounded work/capacity and small-fixture correctness, not noisy shared-runner p95. Release latency gates run on pinned four-core local-SSD SQLite≥3.35 FTS5 hardware; record OS/CPU/RAM/versions/load. Measure 20 warmups/200 queries, nearest-rank p95=sorted_times[ceil(.95*N)-1], fixed query order/seed. Run three measured repetitions; retain every repetition, report cold load separately and investigate sustained breaches. Never turn a failed timing assertion into an automatic retry-to-pass; rerun only to diagnose with recorded evidence. Use fake wall/monotonic clocks for logic, real perf_counter_ns only for performance, finite thread/process deadlines, explicit tie-order IDs, fresh service instances/rate buckets, normalized JSON, and fixed bootstrap resampling. Do not assert exact SQLite BM25 floats across versions; assert calculated relative order and profile-specific rank parity. Assert pure score/metric floats with 12-place arithmetic tolerance; gate decisions use raw metrics and explicit inclusive boundaries. Compare row tuples in memory for preservation; create disposable fixture DBs only during future tests, no checked-in binary snapshots. Prevent accidental network access in offline tests by patching transport entry points; cleanup must run after failures/timeouts.

| Module/area | Proposed measured coverage target | Critical branches requiring explicit cases |
| --- | --- | --- |
| memory.py compatibility | ≥95% statements; no drop from existing baseline | Expiry/replay/independence/promotion/visibility |
| evaluation.py legacy | ≥95% statements; existing comparison validation retained | False approval, failure usage, report tamper, CLI exits |
| New service/retention/migration | ≥95% statements/90% branches | Authorization/binding/delete rollback/cascade/receipt replay |
| New retrieval/packing/index | ≥90% statements/85% branches | Filter-before-limit, fallback, budget conflicts, late vectors |
| New memory evaluation | ≥95% statements/90% branches | Empty denominators, aliases, every gate and report recomputation |

Coverage thresholds are proposed, not measured here. Add coverage.py only as an agreed CI test dependency; review safety branch coverage manually where tooling is unavailable, and never use coverage percentage as proof of safety.

## 7. Risks, gaps, open questions, and manual verification

Offline scripts establish integration and deterministic artifact checks; they cannot establish live-model memory use, instruction obedience, real paraphrase quality, verifier honesty, embedding-provider stability, or remote retention. Fake vectors isolate fusion/index correctness; real local model artifacts need their own measured/versioned quality baseline. NFC/casefold equality does not resolve all visual homographs; stable subject mapping and authentication belong to the host. Secret-pattern tests cover known detectors, not arbitrary sensitive facts. SQLite/file sentinels cannot prove forensic erasure. Task history, already-returned objects, in-flight calls, prior exports/reports, third-party backups and SSD remnants remain external copies.

Owner choices from design section 12 remain open: finite TTL defaults/exemptions; principal/evidence adapter and legacy trust; destination/source policy and stronger checks; required FTS versus supported fallback; local model/license/resource profile; erase-descendant default and receipt/backup horizon; task-wide erasure scope; real label owners/live budgets; Chinese tokenizer support. Additional test-contract decisions: exact DTO field/module names and constructor injection; empty-query error policy; boundary float tolerance for inclusive gates; incomplete 20-peer expansion representation; tombstone restore authorization API. Export/import, feedback, trace, migration, rate-limit and live-run entry-point names are not specified in the API sketch. Round 3 must bind those cases to agreed APIs without weakening expectations or silently implementing unreviewed trust policy. Index-build budgets and 1k/100k timing targets here are proposed test targets; only 10k foreground targets come from the design. No finite in-process encoder timeout can safely kill adapter code; hard-deadline verification needs a trusted worker process.

Manual release verification, using disposable synthetic databases:

1. Review a fresh migration inventory/backup with all writers closed; inspect v2 read-only and writable integrity/row preservation.
2. Inspect cited multibyte excerpts/explanations and q03 ranking versus labels; confirm no raw evidence/private paths.
3. Tombstone then erase a sentinel, reopen, MATCH/search/get/pack/export; inspect owned derivative tables and cache invalidation.
4. Hold a WAL reader during erase/compaction; confirm pending status, close it, checkpoint/VACUUM and verify integrity.
5. Restore a managed backup and replay later deletion receipts before any read; inspect external-copy inventory and receipt retention.
6. Attempt denied remote injection with a recording gateway; confirm zero calls and unchanged tool/observer permissions.
7. Run pinned scale profiles and local-encoder paired evaluation; inspect category losses, falls back, RSS and build costs.
8. If explicitly authorized later, run capped live tasks with independent artifact/human labels and conservative failed-call reservations.

### Round 2 document self-check

Round 2 verification: all design sections were re-read and all eight increments mapped, including rollback/disabled paths and sections 11–13. The 62 contiguous case IDs include purpose/setup/actions/expected/priority; the 13 draft methods compile, unavailable APIs are labeled, and the six lexical mini-golden queries were checked against in-memory SQLite FTS5. Metric arithmetic and Markdown fences were checked without creating test, snapshot, baseline, or compiled files. Only docs/phase8-test-plan.md was written by this work; pre-existing and concurrent parallel-phase changes remain untouched. No commit was made.
