# Phase 8 增量 8.5：本地可选向量 encoder / exact index / jobs

本增量实现 [design §4.2](phase8-design.md) 的本地可选向量 profile、
[§8](phase8-design.md) 的 `EmbeddingProvider` 协议草案与错误合同、
[§10 的 8.5 行](phase8-design.md)。追溯
[test-plan](phase8-test-plan.md) RET-005/015/016、SEC-008，
PERF-002/004/005 只落有界/容量/锁语义的确定性测试（不跑大规模计时）。
权威设计/test-plan 保持原文；下面记录实现取舍。

核心不捆绑模型权重、不下载、不 import 第三方包、不做远程 fallback。
宿主注入本地 encoder；另提供 stdlib-only 确定性 hashing encoder 作为
本地可选基线，**无语义/释义质量声明**，真实模型的质量门仍按 §4.2
由 owner 另行批准与评测（8.6）。

## API

```python
from forgemind.retrieval import MemoryRetriever
from forgemind.vector import EmbeddingProfile, HashingEmbeddingProvider

reader = MemoryRetriever(
    repo, authorized_source_classes={'public/check'},
    embedding_provider=HashingEmbeddingProvider(dimension=384),
)
reader.vector_status()          # VectorIndexStatus（只读）
reader.rebuild_vector_index()   # 显式启用/重建（宿主维护写操作）
reader.enqueue_vector_jobs()    # 为缺失/过期行建 pending jobs
reader.process_vector_jobs(32)  # 有界处理 jobs
result = reader.retrieve_fused('cache buffer')                 # 真实向量 branch
result = reader.retrieve_fused('cache buffer', strict_vector=True)
```

`src/forgemind/vector.py`（stdlib only）承载 profile/provider/chunking/
向量校验/exact cosine/侧表/jobs；`MemoryRetriever` 只加构造注入与薄入口；
`fusion.py` 只做 branch 接线。8.3 `retrieve()` 与 8.4 synthetic
`vector_ranks` 语义不变；不接线 bootstrap/controller/HTTP/CLI/gateway（8.8）。

## Profile 与 provider

`EmbeddingProfile` frozen，构造严格校验：`model_digest` 64 位小写 hex、
`dimension` 1..4096（默认推荐 384）、`chunker_version='phase8-chunker-v1'`、
`normalization='l2'`、`similarity_floor` 默认 0.20（-1..1）、
`max_chunks` ≤50000、`batch_size` ≤32、可选 `max_input_bytes`
（编码文本超限拒绝，绝不静默截断）。任一字段变化都是新 profile
（`identity` 为全字段 SHA-256），旧向量与新 profile 永不混用。

Provider 协议：`profile: EmbeddingProfile` +
`encode(texts) -> Sequence[Sequence[float]]`。返回长度须与输入一致；
向量拒绝 str/bytes、维度错、bool/非数值、NaN/Inf、zero norm；
插入与 query 都 L2 归一化，存储 float32 little-endian blob，读回再校验。
Provider 抛出的任何异常（含其自称的 `EmbeddingProfileError`）都包装为
`IndexUnavailable('embedding provider failed')`，不回显原文；encode
期间 profile 被更换同样拒绝。`HashingEmbeddingProvider`：NFC+casefold `\w+` 词项
signed feature hashing（SHA-256 派生桶/符号），无词项用 exact-text
hash fallback 保证非零，`model_digest` 由算法版本+dimension 派生。

## Chunking（RET-015）

content 按 UTF-8 字节切 ≤1024 字节 span（最长合法前缀），下一 span
起点为 ≥end-128 的第一个 UTF-8 边界（overlap ≤128），始终前进、
覆盖每一字节，256KiB ≤300 spans；空 content 无 chunk。Chunk 记
ordinal、字节偏移（end-exclusive）、excerpt 与其 SHA-256。
编码文本恒为 `key + "\n" + excerpt`；query 侧编码原文（已过长度/
secret/term 校验），不对称在此钉住。key/content/query 过 secret
guard 后才送 provider，secret 模式文本不送、不回显。

## 侧表、jobs 与 rebuild（RET-016）

Opt-in 派生表（不改 `user_version=3`，构造/retrieve 不建表，仅显式
维护调用建表）：`memory_vector_state`（profile 身份、active/pending
generation、status）、`memory_vector_docs`（memory_id FK cascade、
generation、content_digest、revision、chunk_count）、
`memory_vector_chunks`（FK cascade、generation、ordinal、偏移、
excerpt_digest、float32 blob）、`memory_vector_jobs`（FK cascade、
state pending/running/failed、attempts、last_error_code）。
只读重开的 layout 校验与 FTS 一样识别该可选侧表
（`storage/sqlite.py` 最小扩展）；部分表/列缺失判 `index_corrupt`，
rebuild 可丢弃残缺派生表重建（不碰 canonical）。

可索引行：meta active、layer≠working、assessment 与 meta/content
digest 绑定、principal 独立、未过期；legacy/host_bound 都可索引，
search 时由 `allow_legacy_unbound` eligibility 决定。维护是宿主
DB 级操作（与 `index_status` 同信任边界）；search 先授权/eligibility
过滤再排名，未授权行不进结果/计数/explanation。

Rebuild：快照可索引行后释放锁，chunk+encode 锁外分批（≤32），
staging 写 pending generation，提交复核每行仍 active/digest/revision
一致（变化/删除行跳过不复活），单事务 flip active 并清旧 generation
与 jobs；encode 失败不 flip，旧 active 仍可用（profile 已切换时
search 如实 `profile_mismatch`）。Chunks 总数超 `max_chunks` 抛
capacity 错误，不产生 ready index、不搜任意前缀。

Jobs：enqueue 幂等为缺失/过期行建 pending；process 有界 claim
（running、attempts+1），encode 锁外，提交复核
state/digest/revision/generation/profile 后写 docs/chunks 并删 job；
失败回 pending，attempts 达 3 置 failed+安全 error code；restart
时 running 回收为 pending（达上限置 failed）。Profile 不匹配时
enqueue/process 抛 `IndexUnavailable` 要求 rebuild。

完整性：向量 branch 可用要求 state ready、profile 完全一致、且
当前 query 的 eligible 行全部有完整 current-generation docs/chunks；
缺失/pending/failed/capacity/损坏一律 `vector_unavailable`+reason，
绝不静默 partial search。无关写（add_relation 推进 collection
generation）不使已有向量失效。

## Search、融合与 fallback

Query encode 在任何 store lock 外；快照读事务内取 lexical candidates
与 eligible 行的 active chunks（blob 复制出事务），锁外算 exact
cosine；每 memory 折叠最高 cosine chunk（tie 最低 ordinal），
floor 包含边界（cosine==floor 入选），cosine desc/id asc，cap 100。
返回前二次 eligibility 复核：erase/expire、或 content_digest/
revision/key 已变化的 lexical 与 vector 候选一律剔除并重新编号
rank，新行不补入（snapshot 语义，result generation 为快照
generation，packer 据此 re-retrieve）。Eligible chunks 超
`max_chunks` 给 `capacity_exceeded`，不搜前缀。

`retrieve_fused` 优先级：`vector_enabled=False` →
`vector_disabled` 不调用 provider（与 `strict_vector=True` 矛盾抛
`MemoryInputError`）；显式 `vector_ranks` → 8.4 `synthetic_ranks`
不调用 provider；无 provider/未建 index/profile 不匹配/pending/
capacity/encoder 失败 → lexical-only 融合，`vector_status=
'vector_unavailable'` + `vector_reason` 安全 code
（`no_provider`/`not_enabled`/`index_incomplete`/`profile_mismatch`/
`capacity_exceeded`/`index_corrupt`/`encoder_failed`/`empty_query`），
公式中 vector branch 分子分母同时移除；`strict_vector=True` 时
抛 `IndexUnavailable`（向量/profile 非法抛 `EmbeddingProfileError`）。
空/punctuation query 不调用 provider（strict 时抛 `IndexUnavailable`）。成功时
`vector_status='vector_ready'`，`FusedCandidate.vector_raw_score`
为真实 cosine、`vector_chunk_ordinal` 为最佳 chunk，explanation
含 rank/raw score/chunk 可独立重算。Packer re-retrieve 重新
encode/检索并保留 strict 语义与 snapshot 只移除不新增约束。

## 删除与隔离（SEC-008）

Canonical 删除经 FK cascade 清 docs/chunks/jobs；meta state 变非
active（tombstone/quarantine/superseded）、meta digest/revision
变化、memories key/content 更新经 trigger 清该行派生。Tombstone
restore 不自动恢复向量（状态如实 incomplete，需 enqueue/rebuild）。
Late job：encode 锁外，提交复核失败即丢弃且不复活 job/向量。
无 in-process query/vector cache，每次 search 读当前快照；
provider 对象跨 DB 复用是宿主责任，结果不缓存。只读 v3 可
vector search/status，维护拒绝（`MemoryAuthorizationError`）；
v1/v2 上 fused/维护抛 `UnsupportedMemorySchema`（encode 前判定）。

## 验证范围与未做项

新增 `tests/test_phase8_vector.py`（unittest、ManualClock 不 sleep、
TemporaryDirectory 真文件库、host_bound raw SQL 夹具注明）：
RET-015 chunking 覆盖/边界/secret、向量校验/float32/floor/tie/cap、
q07 式混合序与手算 S、hashing 确定性、RET-016 profile 切换/
pending/restart/retries/capacity/无关写、SEC-008 erase/tombstone/
late job/encode 不持锁、fallback/strict/synthetic/disabled/空 query、
只读与 v2 拒绝、损坏侧表修复、pack 真实向量结果。

未做 8.6 评测引擎、8.7 导出/compaction、8.8 controller/gateway
接线；无真实模型质量声明；不改版本号、不 commit/push。

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase8_vector
PYTHONPATH=src python3 -m unittest discover -s tests
```
