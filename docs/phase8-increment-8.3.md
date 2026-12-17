# Phase 8 增量 8.3：lexical retrieval / FTS

本增量实现 [design §4.1](phase8-design.md#41-eligibility-and-lexical-branch)、
[§4.4](phase8-design.md#44-deduplication-conflicts-and-explanation) 的 exact 分组/citation/explanation、
[§8](phase8-design.md#8-proposed-public-python-api-and-operational-contracts) 和
[§10 的 8.3 行](phase8-design.md#10-proposed-increments-and-acceptance-criteria)。
追溯 [test-plan](phase8-test-plan.md) RET-001..004/007/008/014、SEC-004/006、PERF-001/004、MIG-006。
性能仅覆盖下述轻量正确性，不声称完成 release 性能验收。权威设计/test-plan 保持原文，
下面明确记录草案与最终实现的取舍。

retrieval.py 单独承载读取 DTO、查询和显式索引生命周期，避免把新查询行为塞进兼容 store
或 8.1 合同文件。仅使用标准库，不自动启用索引或迁移，不接线 bootstrap/controller/HTTP/CLI。

## API 与宿主授权

~~~python
from forgemind.storage.sqlite import SqliteTaskRepository
from forgemind.retrieval import MemoryRetriever
from forgemind.memory_service import RetrievalFilters

repo = SqliteTaskRepository("memory.sqlite")
repo.migrate(3)  # 显式；新空库仍初始化为 v1
reader = MemoryRetriever(
    repo, authorized_source_classes={"public/check"},
    allow_legacy_unbound=False, fts_mode="optional",
)
status = reader.enable_fts()  # 显式启用，也可省略而使用 fallback
result = reader.retrieve("cache", filters=RetrievalFilters(), limit=10)
drafts = reader.inspect_working("cache", limit=10)
status = reader.index_status()
status = reader.rebuild_indexes()
status = reader.disable_fts()
repo.close()
~~~

MemoryRetriever 绑定 repository 已拥有的连接和锁，与 legacy memory store、MemoryDeletionCore
共用同一对象；不接受路径/租户参数，不新开业务读连接。:memory: 因而访问同一库。
文件库依靠同连接锁和 SQLite 快照，本轮未实现 design §8 草案的独立读连接池/四 reader 并发。
宿主负责真实认证、授权、来源分类和 assessment 授信，构造 DTO/service 本身不是身份认证。
8.3 没有新的 host-bound stage/verify 写 API；测试 raw SQL 构造的授信夹具不是宿主写 API。

authorized_source_classes 必填，精确匹配。**空授权集允许构造，但 retrieve 和 inspection 都返回空**。
filters.source_allowlist=None 不额外收窄；空 allowlist 返回空；filters 只能收窄宿主授权。
index_status/索引维护是宿主全库管理操作，不受 source 集合收窄，其全库计数不能直接暴露给
没有管理权限的用户或模型。

全部返回 DTO frozen，集合字段为 tuple：

| DTO | 关键字段和边界 |
| --- | --- |
| RetrievalResult | candidates、generation、branch、query_terms、config_version、profile_version、truncated、candidate_limit_reached、branch_reason |
| RetrievalCandidate | id/layer/key、author/author_principal、source_class、verifier_principal、安全 evidence kind/digest 前缀、时间/confidence、完整 content_digest、excerpt/字节偏移/citation、branch rank/raw_score、aliases、explanation |
| RetrievalAlias | id/layer/key/source_class；各 eligible alias 的来源可追溯 |
| WorkingInspection / WorkingCandidate | 独立草稿查看类型，可以返回 working content，没有 long-term citation/可信候选合同 |
| IndexStatus | enabled、profile、tokenizer、indexed_generation、generation、indexed_count、active_count、parity_ok、fts_available |

inspect_working 只查 active、未过期、来源已授权的 working 行，用相同词项校验和 hits 排序。
不要求 assessment、host_bound 或 allow_legacy_unbound，因为它用于未验证草稿；
legacy 草稿仍须显式授权 legacy/unbound source。required FTS 不可用不影响其扫描。
未来 packer 必须拒绝此类型；本轮没有 packer，不声称已运行 packer 拒绝测试。

v1/v2 上 retrieve/inspect/status/enable/rebuild/disable 全抛 UnsupportedMemorySchema。
只读 v3 可 retrieve/inspect/status，enable/rebuild/disable 即使是 no-op 也抛 MemoryAuthorizationError。
各操作拒绝嵌套调用者事务且保留待定写入；写索引还要求 foreign_keys 已开启。

## Eligibility：两档共用一个 SQL 谓词

FTS 和 fallback 使用相同的 _eligibility()，下列全部在候选 LIMIT 前完成。
每次捕获一次 wall-clock now；时钟可注入 ManualClock，测试不靠 sleep 判断 TTL。

| 条件 | 精确语义 |
| --- | --- |
| 可见性 | meta 存在且 state=active；quarantined/superseded/tombstoned 排除 |
| 到期 | expires_at IS NULL OR expires_at>now；等号排除 |
| 层 | filters.layers 内；默认 episodic/semantic/procedural；working 永不进 retrieve |
| 信心 | confidence>=min_confidence；等号包含 |
| 来源 | 宿主授权集 ∩ source_allowlist，逐字精确匹配；public/check 不包含 public/check-extra |
| 创建窗口 | created_at≥created_from 且 created_at<created_before，即 [from,before) |
| 验证窗口 | 对 canonical verified_at 采用同样 [from,before)；NULL 不能满足已设置的窗口 |
| 内容绑定 | assessment 存在；assessment digest=meta digest=对 canonical content 的 SHA-256 重算 |
| 独立身份 | assessment principal 与 author principal 经 NFC+casefold、空白折叠后不相等 |
| 绑定 | 默认只接受 host_bound；显式 allow_legacy_unbound 后接受 legacy_unbound，仍受其他全部条件约束 |

fallback 在 SQL eligibility 后才 Python 打分/选 top 100。FTS JOIN canonical/meta/assessment/shadow，
SQL eligibility 和完整词项命中复核后 ORDER BY bm25 LIMIT 100。
101 条高分 blocked 行不占 target 候选位置，不进入 aliases/rank/explanation/truncated 计算。
无 meta、无 assessment、digest 漂移和规范化同一 principal 的 host_bound 负例两档均排除。
legacy_unbound 开关不是重新认证，legacy/unbound source 仍须在授权集内。

## 词项、排序与 profile 限制

新查询/key/content 使用 NFC → casefold → NFC，再以 Python \w+ 提取词项。
查询 distinct 保序，重复词不加权，无 stopword 表。café 组合/分解式、Straße/STRASSE、
希腊大小写互通；保留重音，cafe 不命中 café。
legacy search 自己的 casefold+\w+ 不增加 NFC，Match/排序及 3.1/1.5 分数保持原样。

blank/whitespace-only 抛安全 MemoryInputError，非空纯标点 !!! 返回空。
这是 RET-004 优先于 design §4.1 草案“blank 也返回空”的选择。
查询上限 4096 UTF-8 字节、32 distinct 词项；limit 默认 10，范围 1..50 int，拒绝 bool。
NUL/lone surrogate/非 str/超限/已知 secret 模式均在 SQL 前拒绝，消息不回显原文。
只接入新查询入口的 secret guard，不宣称 legacy 写入口已获得相同 ingress 防护。

FTS MATCH 对每个词项加双引号、内部引号翻倍，以 OR 连接，SQL 参数化。
cache OR sqlite 的词项为 cache/or/sqlite；OR 自身是字面词项。NEAR/NOT/列选择器同理。
key:cache 查询 key 和 cache，不选择 FTS 列；引号不成为表达式语法。
任一词命中即候选，不要求全部词命中。

| 分支 | 排序 |
| --- | --- |
| fts5 | bm25(memory_fts,4.0,1.0) ASC，key=4.0/content=1.0；confidence DESC、created_at DESC、id ASC |
| lexical_fallback | hits=2×distinct key hits+1×distinct content hits DESC；confidence DESC、created_at DESC、id ASC |

raw_score 是 BM25 或 hits，不是 8.4 fusion S。不承诺跨 SQLite 版本 BM25 浮点值相等，
同机 rebuild 顺序/citation 必须一致。mini-golden 两档均为：q01=[m01]，q02=[m03] aliases=[m11]，
q03=[m04,m03,m09] 且 m11 alias m03，q05=[m06]，q06=[]。
FTS 原始 cache=[m04,m03,m09,m11]、sqlite=[m03,m11]。
保留 test-plan 故意设置的 relevance ideal 与 lexical 实际顺序差异。

中文连续词整词匹配，中文检索不会因查询中文或检索而召回；没有中文分词器、子串索引或词干化。

unicode61 固定 Unicode 6.1，而 Python Unicode 表随运行时变化，两者不是任意 Unicode 的相同
tokenizer。实测 cache_hidden 被 FTS 拆成两 token，Python 视为一词；
FTS 因此在 LIMIT 前用 fm_p8_hits 对 canonical 完整词复核，防止部分匹配占满 top 100。
İ casefold 的组合点、私用字符、新增 Unicode 字母、纯下划线词则可能造成 FTS 漏召回。
检索对 eligible 文本做保守兼容检查：ASCII、常用 Latin/Greek/Cyrillic/CJK 字母数字走 FTS；
未证明兼容的字母范围、组合符、私用/未分配字符、纯下划线词使 optional 明确改走 fallback，
原因 tokenizer_incompatible；required 抛 IndexUnavailable。
检查使用相同授权谓词，隐藏行不会改变降级标记。
此为保守 guard，不是新 tokenizer/schema，也不承诺所有语言获 FTS 加速。
它增加 eligible 全文扫描开销，release profile 必须实测，不能仅凭 FTS 名称声称加速。

## Exact 分组、citation 和 explanation

最多 100 个 eligible branch 候选按 exact content_digest 分组，排名最高者为代表，
其他行以 aliases 保留 id/layer/key/source_class；alias 数量不加分。
同文本行之间存在 contradicts/supersedes edge 时两端各自成组；duplicates edge 不阻止合并。
只看 branch 内 eligible 关系端点，不暴露隐藏 peer。
limit 表示返回组数；rank 保留代表在分组前的 branch 名次，可能为 1、3 等不连续数字。
branch 到达 100 即保守标记 truncated/candidate_limit_reached，即使恰好只有 100 条。
少于 100 时因 result limit 截去组本身不触发该标记；不返回被过滤行数。

本轮没有结构化 claim scope API，不声称已判定不同 claim scope。
near-dup/fusion/RRF/冲突组/关系扩展/packing 属于 8.4。
q04 仅保存 m05/m10 关系夹具，不实现关系扩展 oracle。

excerpt 从 canonical 内容首个命中词位置开始；只有 key 命中时从内容头开始。
上限 **512 UTF-8 字节**，合法 UTF-8 边界截断，原内容不规范化/改写。
excerpt_start/end 是整段 canonical content 的字节偏移，end-exclusive。
完整 content_digest 是整段内容 SHA-256，不是 excerpt digest。
citation=[mem:<id>:<digest前12位>:<start>-<end>]；短 digest 只用于展示。
candidate 不嵌套含 raw source/evidence 的 Memory，也没有这些原始字段。
evidence_kind 只允许安全 token，否则 opaque；合法 SHA-256 才输出 evidence_digest 前12位，
否则空串。key/author/opaque principal/ID 的实际内容仍由宿主负责。
explanation 只有当前候选命中词、branch、权重/排序、rank、config/profile/generation；
没有 8.4 的 R/D/C/S，也没有未授权 ID、特征值或隐藏数量。

## 可选布局与索引生命周期

FTS 为 v3 可选派生物，不进 migration，不改 user_version。_verify_schema 精确接受 v3 无 FTS
或完整 FTS 两布局。v1/v2 带 FTS、缺少 trigger/state、额外表或改写 trigger 均拒绝。
参考布局在独立 :memory: 真建 FTS，核对当前 SQLite 实际 sqlite_master SQL，不猜测内部表 SQL。

| 对象 | 作用 |
| --- | --- |
| memory_fts_docs | memory_id PRIMARY KEY / FK ON DELETE CASCADE，key_text/content_text；active 行的 NFC+casefold shadow |
| memory_fts | FTS5 external-content，content=memory_fts_docs、content_rowid=rowid；unicode61 remove_diacritics 0 |
| memory_fts_ai/ad/au | shadow INSERT/DELETE/UPDATE 同步 FTS；delete/update 使用 old row delete 命令 |
| memory_index_state | id=1、profile、indexed_generation |
| memory_fts_data/idx/docsize/config | SQLite 自动内部表；external-content 模式没有额外 _content 表 |

profile=phase8-lexical-nfc-casefold-v1，ranking config=phase8-lexical-ranking-v1。
只索引 meta.active；working 和过期 active 行也可在物理索引中，是否 retrieve 仍取决于 eligibility。
索引存在不等于获得授权/assessment。

enable/rebuild/disable 用 owned lock、BEGIN IMMEDIATE 单事务，DDL 逐条 execute，无 executescript。
中途失败整体 rollback，测试用 SQLite authorizer 在多个真实 DDL/payload 点拒绝后核对所有布局/行。
FTS probe 可注入，用临时内存库验证，不写宿主库。required 不可用在任何业务写入前失败；
optional 不留下半成品对象。

- enable 幂等为**等价完整 rebuild**，可修复 drift，不承诺零派生写入。
- rebuild 先从旧 shadow 修复倒排，避免缺 posting 使旧行 delete trigger 报损坏；再清空 shadow，
  从 active canonical 全量归一化重建，FTS rebuild/integrity-check，设置 indexed_generation=generation。
- disable 完整移除 trigger、虚拟表/内部表、docs/state；已禁用 no-op。canonical/meta 不动。
- 重启或 rebuild 只读取当前 active canonical，不复活 tombstone/erase/swept 内容。
- enable/rebuild/disable **不推进 collection generation**，旧 deletion plan 仍有效。
- writable/readonly v3 可重开带 FTS 库，migrate(3) 核验后 no-op，保留索引。

fts_mode=disabled 总是 fallback（fts_disabled）；optional 在 unavailable/not enabled/generation stale/
profile mismatch/tokenizer incompatibility 时标注具体原因；required 抛 IndexUnavailable。
纯标点也不掩盖 required 后端失败，working inspection 独立于 FTS，没有 hidden retry。

## 写路径、generation 与 raw SQL 边界

remember/promote 新 active 行同事务写 shadow；verify 文本不变但同步推进 indexed_generation；
tombstone 删除 shadow；restore 为 active 才插入，quarantined 不插入；
erase/sweep 通过 canonical FK cascade + shadow trigger 清除 postings。
Python 变更同事务推进 generation，fresh 索引对应推进 indexed_generation；
已 generation stale 的索引不会被普通写入误标为 fresh。
锁/事务内即时探测索引存在性，不缓存；另一连接 enable/disable 后的旧 store 也正确维护。

trigger 只覆盖 shadow→FTS，**不覆盖 raw SQL canonical/meta 写入**。
generation 不一致时 optional 降级/required 拒绝；raw SQL 可以不推进 generation，
retrieve 不做全量 parity，此时 canonical SQL 仍阻止 inactive 行泄露，但文本改动可能漏召回。
index_status 全量检查 active ID 集、规范化 key/content、generation/profile、FTS integrity-check；
漂移即 parity_ok=False，rebuild 修复。raw SQL parity drift 不会因普通写变成 parity_ok=True，
但只查 indexed_generation=generation 不能声称完全健康。宿主应禁止绕过写 API，或离线 SQL 后 rebuild。

只读 FTS integrity-check 的 INSERT 命令在一致内存 backup 上执行，不放开 query_only、不写源库。
status 会复制库，属于全库管理诊断，不是轻量查询，也不受 lexical 200ms 截止约束。
沿用 8.2 WAL/SHM 协调文件边界，不承诺只读绝对零文件 I/O。
retrieve/inspect 使用 250ms busy timeout 并恢复原值，BUSY/LOCKED 映射 MemoryBusy；
200ms lexical deadline 用 monotonic/progress handler 和扫描行间检查，映射 MemoryDeadlineExceeded。
不强制抢占单个 Python 大文本运算，宿主连接锁等待也无独立时限；测试只注入时钟，不断言噪音计时。

## 信任边界与验证范围

BM25 统计覆盖**同库全部 active 文档**，包括 source filter 排除者。数据库是统计/读取信任边界，
source filter 只在同一宿主边界内收窄，不是敌对租户统计隔离；不同边界须分库。
m12/f08 只在 B 库，A 的结果、计数、explanation、FTS 统计不含它们。
index_status 全库计数是管理信息；retrieve 不返回隐藏行计数。

新增 unittest 使用 TemporaryDirectory、:memory:、ManualClock、Event，无 sleep：

| 追溯 | 可执行覆盖 |
| --- | --- |
| RET-001/014 | q01/q02/q03/q05/q06 两档，raw BM25/ties，aliases/relations/cap/组 limit；rebuild/disable/re-enable citation parity；probe 缺失/required/fallback；legacy 3.1/1.5 |
| RET-002 | 101+1、f01..f08、窗口上下界、confidence/expiry 等号、source 精确/空集；所有 eligibility 负例与 legacy_unbound 双门 |
| RET-003/004 | café/Straße/希腊/中文整词/emoji、literal operator；4096/4097 bytes、32/33 terms、limit/blank/the/repeats；tokenizer 差异回归 |
| RET-007/008 | 多字节偏移、512 bytes UTF-8 边界、完整 digest/citation、frozen DTO、安全 provenance/explanation |
| SEC-004/006 | transient synthetic secret、NUL/surrogate/非 str/超限在 SQL 前安全拒绝，无 echo/log/持久化；注入、B 库 sentinel |
| MIG-006 | probe 零残留、DDL 真故障回滚、三 trigger；全部写路径及两种 restore、只读/重开/no-op、残缺/改写/v1/v2 FTS 拒绝、损坏 posting 修复 |
| generation/连接 | raw SQL parity、generation stale、普通写保持 stale、cross-connection、同 lock/connection、内存库、写事务中间 reader 阻塞、未迁移/只读/嵌套事务拒绝 |
| PERF-001/004 | 2000 行约1KiB内容、50% expired，精确 selective target/rebuild/parity；dbstat 索引非零且 <32MiB，不设置 timing 断言 |

FTS 不可用时只 skip 专属 profile 断言，fallback/required 测试始终运行。
dbstat 页统计含 shadow/内部表/state，宽松 32MiB 上界仅防无界膨胀，不是 3× release amplification 验收。
2026-12-16 实测 SQLite 3.45.1、4096-byte 页的上述 2000 行夹具：canonical key/content
合计 1,930,000 bytes，派生页合计 2,535,424 bytes（约 1.31×）。其中 docs=2,052,096、
data=442,368、docsize=28,672，config/idx/state 各 4,096 bytes；不包含隐式 PK B-tree 的额外页，
也不计 WAL/free-list。这是该夹具的记录，不是所有语料的存储放大上界。
10k p95/100k diagnostic、RSS、前台锁耗时及并发 release profile 留给专门测量。

独立审查先实跑原有相关 99 tests，再运行新增回归观察失败后修复：

1. 101 条 cache_hidden 占满 FTS cap，fallback 不匹配；修为 LIMIT 前完整词复核。
2. 删除倒排 posting 后 status=false，但 rebuild 在 shadow DELETE 抛 database disk image is malformed；
   修为先用旧 shadow 重建 postings，再重建 canonical。
3. İ/纯下划线词 FTS 返回空而 fallback 有结果；修为 eligible 语料兼容检查，明确降级/required 拒绝。

未做 8.4–8.8：fusion/near-dup/关系扩展/packing/向量/评测引擎/导入导出/compaction/备份清单/
controller 集成；不改版本、不 commit/push。已返回 DTO 不可撤回，页/WAL/外部副本不属逻辑 erase
可取证擦除的范围。FTS integrity 损坏由管理 status 检出和 rebuild 修复，retrieve 不逐次复制库验完整性。

测试命令：

~~~sh
PYTHONPATH=src python3 -m unittest tests.test_phase8_retrieval
PYTHONPATH=src python3 -m unittest tests.test_phase8_schema_deletion tests.test_memory
PYTHONPATH=src python3 -m unittest discover -s tests
~~~

2026-12-16 第 2 轮最终验证：新增 **61 tests OK**；8.2/legacy 相关 **99 tests OK**；
全套 **685 tests OK（27.985s），0 failures、0 errors**。
另将模块 probe 与测试 profile 标志同时注入为不可用：61 tests OK、24 个 profile 专属 skip，
其余 37 个测试继续执行；fallback/required 的缺失路径不跳过。
首次新增回归运行确实出现两项失败（partial-match cap、损坏 posting rebuild），
后补 tokenizer 两项回归也先观察失败再修复。
逐字符诊断 guard 放行的 Latin/Greek/Cyrillic/CJK 区间（两侧附 ASCII 字母，逐个查询 Python
词项）未发现 FTS 漏命中；这不是未放行语言的性能或跨 SQLite 版本保证。
本轮内容哈希核对实际只修改 retrieval.py，新增本文件和 test_phase8_retrieval.py；
首轮 memory.py/memory_service.py/storage/sqlite.py 实现及其他原有 dirty 文件均未改写。
