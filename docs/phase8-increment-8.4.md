# Phase 8 增量 8.4：融合 / 打包 / 关系展开

本增量实现 [design §4.3](phase8-design.md) 融合公式、[§4.4](phase8-design.md)
dedup/near-dup/冲突与 explanation、[§4.5](phase8-design.md) opt-in context packing、
[§8](phase8-design.md) API 合同与 [§10 的 8.4 行](phase8-design.md)。
追溯 [test-plan](phase8-test-plan.md) RET-005/006/009–013、MEM-003/004、SEC-001/005/007。
权威设计/test-plan 保持原文；下面记录草案与最终实现的取舍。

`src/forgemind/fusion.py` 单独承载纯融合数学、关系展开与 packer（stdlib only），
`MemoryRetriever` 只新增薄入口。8.3 `retrieve()` 语义/DTO/mini-golden 不变；
不接线 bootstrap/controller/HTTP/CLI/gateway（8.8），无 encoder（8.5），无评测引擎（8.6）。

## API

```python
from forgemind.fusion import MemoryContextPacker, MemoryContextPolicy, fusion_score
from forgemind.memory_service import HostPrincipal

result = reader.retrieve_fused(
    "cache", limit=10,
    vector_ranks=("m03", "m04"),      # synthetic 有序 ID，见下
    include_superseded=False,
)
reader.add_relation("m05", "m10", "contradicts",
                    reviewer_principal=HostPrincipal("reviewer-1"),
                    evidence_ref="review:42")
policy = MemoryContextPolicy(
    enabled=True, stage="worker", destination="local",
    allowed_source_destinations=(("public/check", "local"),),
    budget=1024, max_groups=6,
)
packer = MemoryContextPacker(reader, policy=policy)  # tokenizer 可注入
pack = packer.pack(result, context_window=8192,
                   base_prompt_tokens=2000, output_reserve=1000)
pack = packer.revalidate(pack)        # dispatch 前必调用
```

全部 DTO frozen、集合为 tuple：`FusionScore(rrf,R,age_days,D,C,S)`、
`FusedCandidate`（继承 8.3 `RetrievalCandidate`，加 lexical/vector rank 与 raw score、
`scores`、`effective_verified_at`、`query_matched`、`near_duplicates`、
`conflict_pending`、`superseded`、config/generation）、
`ConflictGroup(id,members,relations,group_score,rank,incomplete)`、
`FusedRetrievalResult(groups,generation,config_version,ranking_config,branch,
branch_reason,vector_status,query_terms,expansion_truncated,
candidate_limit_reached,truncated,retrieved_at)`（`candidates`/`conflicts` 为派生属性）、
`ReviewedRelation`、`NearDuplicate(id,jaccard)`、
`MemoryContextPolicy`、`ContextPack(text,groups,omissions,tokens,budget,
estimate_kind,reason,generation,created_at,stage,destination,config_version,trace)`、
`PackedGroup/PackedExcerpt/PackOmission/PackTrace`。
结果/pack 携带不引用连接对象的内部 owner token；跨 retriever/packer 混用被拒绝。

`RankingConfig` 经 `MemoryRetriever(..., ranking_config=...)` 宿主注入，
version 进结果与 explanation。v1/v2 上 fused/add_relation/pack 抛
`UnsupportedMemorySchema`；只读 v3 可 fused retrieve 与 pack（读操作），
`add_relation` 拒绝（与 8.2/8.3 只读语义对齐）。

## 融合公式（§4.3，逐字）

```text
RRF(m) = Σ_b w_b / (rrf_k + rank_b(m))          # 缺席的 available branch 贡献 0
R(m)   = RRF(m) / Σ_{available b} w_b / (rrf_k + 1)
age    = max(0, now - verified_at) / 86400     # 天；future 钳 0
D(m)   = decay_floor + (1-decay_floor) * 2**(-age / half_life(layer))
C(m)   = 0.50 + 0.50 * confidence
S(m)   = R(m) * D(m) * C(m)
```

默认 `rrf_k=60`、lexical/vector 权重 1.0、half-life episodic 30d / semantic 180d /
procedural 90d、`decay_floor=0.70`。unavailable/disabled branch 从分子分母同时移除。
最终序：S desc（未舍入，nextafter 级差异有效）、confidence desc、
effective verified_at desc、id asc。`verified_at` 为 NULL 时回退 assessment
`assessed_at`（现有 schema 对 long-term 行要求 verified_at 非 NULL，回退为防御路径）；
promotion 时间不刷新旧证据年龄。手算夹具（RET-005）：lexical[a,b,c]+vector[c,a,d]
等权 age0/conf1 → 序 [a,c,b,d]、S=[123/124, 62/63, 61/124, 61/126]；
vector disabled → [a,b,c]、[1, 61/62, 61/63]；lexical rank1/vector rank3、
semantic age180d/conf0.8 → R=62/63、D=0.85、C=0.90、S=0.752857142857。
explanation 含 branch ranks/raw scores、RRF/R/D/C/S、age、confidence、
config/generation、vector_status、near_dup/conflict/conflict_pending/superseded，
可独立重算 S；未授权行不出现在结果/计数/explanation。

### Synthetic vector ranks（8.5 边界）

本轮无 encoder/chunk/vector index。`vector_ranks` 是宿主注入的有序 memory ID
序列（list/tuple，≤100，拒绝重复/非文本/secret 模式），顺序即 rank。
**先过滤再编号**：只有通过与 lexical 完全相同 eligibility（授权 source、filters、
expiry、assessment 绑定等）的 ID 才入 branch union 并获得 rank；
未知/未授权/ineligible ID 不造候选、不影响 rank/计数、不泄露存在性。
`vector_ranks=None` 且 `vector_enabled=True` → `vector_status='vector_unavailable'`；
`vector_enabled=False` → `'vector_disabled'`；注入时 `'synthetic_ranks'`。
unavailable 不伪装成成功的空 branch。

## Dedup 与 near-dup advisory（§4.4 / MEM-003/004）

Exact dedup 在融合后按 `content_digest` 分组：代表 = 最高 S、再按最终 tie 序；
aliases 保留 id/layer/key/source_class，alias 数不加分；同文本间
contradicts/supersedes edge 阻止合并（各自成组），duplicates 不阻止。
结构化 claim scope 仍无 API，不声称已判定不同 scope。erase 一个 alias
不自动 erase 其他同文本记录。

Near-dup 仅 advisory、永远 distinct：NFC→casefold→whitespace 规范化后
word 3-grams Jaccard ≥0.90（整数比较 `10*∩ ≥ 9*∪`，恰 0.90 包含）；
只比较 ≤200 个 branch-union 候选（lexical≤100 + vector≤100）；
任一文本 <3 词时只用规范化 exact equality。数字序列不同（数字提取保留
`10kg`/`v2` 中的数字 lexeme）、否定词序列不同（no/not/never/none/neither/
nor/without/cannot/can't/don't/doesn't/isn't/won't，含弯引号归一）、
source_class 不同、或存在 contradicts/supersedes relation 时不发 advisory。
标记为 `NearDuplicate(id, jaccard)`，不合并/抑制/改写。

## 关系写 API 与展开（RET-009）

`add_relation(left_id, right_id, kind, *, reviewer_principal, evidence_ref)`
是宿主管理写操作（与 `index_status` 同信任边界）：kind ∈
contradicts/supersedes/duplicates；reviewer 必须是 `HostPrincipal`；
evidence_ref 只接受 opaque label（`[A-Za-z0-9_.:-]+`，≤128 字节）；
全部字段过 secret guard 且不回显。拒绝：self-edge、完全重复、
contradicts/duplicates 逆边重复、supersedes 环（含多跳，递归 CTE 以 UNION
终止、raw SQL 已造环也不死循环）、端点不存在（统一 `MemoryStateConflict`，
不区分哪端缺失）。成功同事务推进 collection generation。

`retrieve_fused` 沿 contradicts/supersedes 做确定性 BFS 展开（duplicates
不展开、只影响分组）：peer 即使无 query 词项也入组；展开 cap 20 条，
超限 `expansion_truncated=True` 且组 `incomplete=True`，不泄露隐藏 peer
数/身份。展开 peer 用与主查询完全相同的 eligibility 谓词（授权、filters、
expiry、confidence、窗口）；hidden peer 不进结果/计数/explanation，
仅 meta `conflict_pending=1` 时保留该标志本身。冲突组为连通分量，
`group_score` = 组内 query-matched 成员的最大 S（展开 peer 无独立 boost）；
组按 group_score、首成员最终序、组 id 排序，`limit` 为返回组数。
supersedes 的 predecessor 默认抑制（`superseded` 标记），
`include_superseded=True` 时可查；无 newest-wins。raw SQL 绕过写 API
造的环/逆边在 retrieve 时防御性处理（不死循环、不重复展开）；
宿主应禁止绕过写 API。

## Context packer（§4.5 / RET-010–013 / SEC-001/005）

Opt-in：`MemoryContextPolicy(enabled=False)` 为默认，disabled 时 pack 返回
空包 `reason='disabled'`、不产生注入文本（可独立关闭注入）。
policy 绑定单一 stage（仅 `worker`/`reviewer`，summary 等在构造时拒绝；
reviewer 需自己的 policy，worker policy 不能 pack reviewer stage——pack 的
stage/destination 参数与 policy 不符时拒绝/空包）、单一 destination 与
显式 `(source_class, destination)` 允许配对；配对不符的组以
`source_denied`/`destination_denied` 省略、整包 destination 不符返回空包，
均在任何 dispatch 前（本轮无 gateway）。`budget` 默认 1024、范围 0..2048
（超限构造拒绝，不钳制）；`max_groups` 1..6。

预算 `B = max(0, min(policy.budget, context_window - base_prompt_tokens -
output_reserve - 128))`；128 安全储备及 header/citation/provenance/conflict
全部计入。tokenizer 宿主注入 callable（须返回非负 int，含非加性计数也不超预算）；
未注入时用 UTF-8 字节数并标注 `estimate_kind='utf8_bytes'`
（注入时 `'host_tokenizer'`），不以 chars/4 作硬界。贪心按
`group_score / total_group_tokens` 密度、tie 按组 rank/id（RET-010：
a(.9,30) b(.8,10) c(.7,20)、B=30 → 选 [b,c] 恰 30）；≤6 组；
每 excerpt ≤256 token 单位，UTF-8 安全截断、非重叠、含 mandatory
provenance 与系统生成 citation。预算 0 → 空包。

冲突组不可分割：整组计价，按收缩阶梯 `(256,128,64,32,16,8,1)` token
上限尝试更短的完整 excerpt，仍超预算则整组省略
`reason='conflict_budget'`（单成员组为 `excerpt_budget`/`budget`），
永不只选一边（RET-011）。展开截断的组以 `conflict_incomplete` 省略——
残缺冲突绝不当完整单条打包。`WorkingInspection`/`WorkingCandidate`
传给 packer 类型拒绝。

注入文本为固定包裹块 `<forgemind-memory-context>` …
`</forgemind-memory-context>`，首行声明 untrusted reference data；
excerpt 经 HTML entity + 语法/控制字符转义（`[]:\`|、换行、Cc/Cf/Zl/Zp 等
转为数字 entity），伪造 closing delimiter/citation/role 不逃逸；
citation 中 ID 经 percent-encode，只有系统生成的 citation 语法存活。
trace 只含 ids/digests/stage/config version/token counts，无记忆原文。
delimiter 是纵深防御，不保证模型不被注入（SEC-001）。

## Revalidation（RET-012 / SEC-007）

pack 前重读 generation/digests/visibility/expiry：generation 变化时自动
re-retrieve 一次（保留原 snapshot 的 digest 约束）再 pack；第二次仍变 →
空包 `reason='collection_changed'`。erase/expire 的文本不入新包。
`revalidate(pack)` 为 dispatch 前复核：pack 年龄 >300 秒 →
空包 `pack_expired`（即使未变）；generation/digest/visibility 变化 →
整包失效 `collection_changed`，不返回 stale 文本、不新增事实
（snapshot 只可移除、不可新增）；pack 带 HMAC 完整性封印，
`dataclasses.replace` 篡改文本/scope 被检出。已返回 DTO 本身不可撤回，
是 SEC-007 记录的边界。

## 验证范围与未做项

新增 `tests/test_phase8_fusion_packing.py`（unittest、ManualClock 不 sleep、
TemporaryDirectory + `:memory:`，host_bound 夹具经 raw SQL 构造并注明）：
RET-005 手算三组与非等权/自定义 config、RET-006 permute/nextafter/tie/
half-life/floor、MEM-003 exact 分组与 alias erase、MEM-004 Jaccard 边界与
阻断规则、RET-009 展开/cap/hidden peer/superseded/add_relation 拒绝矩阵/
raw SQL 环、RET-010 密度与预算边界、RET-011 不可分割冲突、
RET-012 revalidation/过期/snapshot、RET-013/SEC-005 stage/destination 拒绝、
SEC-001 转义、SEC-007/RET-008 sentinel 与 explanation 重算、兼容
（8.3 mini-golden、legacy 3.1/1.5、v1/v2 拒绝、只读语义、DTO frozen）。

未做 8.5 encoder/vector index、8.6 评测、8.7 导出/compaction、
8.8 controller/gateway 接线；不改版本号、不 commit/push。

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase8_fusion_packing
PYTHONPATH=src python3 -m unittest tests.test_phase8_retrieval tests.test_memory
PYTHONPATH=src python3 -m unittest discover -s tests
```

2026-12-16 验证：新增 111 tests OK；全套 796 tests OK（685 基线 + 111，26.9s），
0 failures、0 errors。
