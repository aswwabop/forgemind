# Phase 8 增量 8.2：schema 迁移与删除核心

本轮实现 [设计 §5](phase8-design.md#5-proposed-schema-migration-and-compatibility)、
[§6](phase8-design.md#6-proposed-retention-deletion-and-privacy)、
[§8](phase8-design.md#8-proposed-public-python-api-and-operational-contracts) 与
[§10 的 8.2 行](phase8-design.md#10-proposed-increments-and-acceptance-criteria)。
测试对应 [test-plan 追溯矩阵 8.2](phase8-test-plan.md#traceability-matrix-complete-increment-and-design-section-mapping)
与 P8-MIG-001..008、P8-MEM-006/007/008、P8-SEC-007 中属于 schema/删除核心的部分。
权威设计和 test-plan 保持原文；下面明确记录版本适配及覆盖边界。

## 版本适配与显式迁移

设计稿把 Phase 8 放在 `user_version=2`，但 Phase 7 scheduler/budget 旁表已经使用 v2。
本增量因此使用 **`user_version=3`**，包括与任务调度数据共存的严格 v3 期望布局。
`migrate()` 无参仍默认迁移到 2；`migrate(3)` 才执行 Phase 8 迁移。
不修改包版本号，不自动迁移，不接线 bootstrap/controller/HTTP/CLI。

~~~python
from forgemind.storage import SqliteTaskRepository

repo = SqliteTaskRepository("memory.sqlite")  # 新空库仍只初始化 v1
repo.migrate(3)                             # 显式 v1/v2 → v3
repo.migrate(3)                             # 核验布局、完整性后 no-op
repo.close()
~~~

构造函数的可写/只读模式均接受经过严格布局核验的 v1/v2/v3。非空 v0、未知版本、
缺表/多表/错误列/CHECK/索引的布局会拒绝；空库初始化仍沿用原 v1 行为。
打开只读仓库永不初始化或迁移；只读 v1/v2 的 `migrate(3)` 抛 `ValueError` 且不写入，
只读 v3 的 `migrate(3)` 核验后 no-op。v3 上 `migrate()`/`migrate(2)` 拒绝降级。
旧二进制拒绝 v3 是预期行为，不提供改写 `user_version` 的降级路径。
迁移包括 v3 no-op 均拒绝调用方已经开启的事务，不提交或回滚调用方待定写入。
另一个连接已完成迁移时，成功的 no-op 会同步本 repository 的缓存版本，不改数据库。

只读的保证是主库与 WAL payload 字节不变、没有业务/DDL 写入，**不是绝对零文件 I/O**。
沿用 v1/v2 的 SQLite `mode=ro` 连接：WAL 模式下，关闭后的库可能新建空 `-wal`
和 `-shm`，已有 writer 时可能更新 SHM 的协调信息。本轮实测这两种情形并验证
主库/WAL payload 不变。不能把长期只读连接改为 `immutable=1` 来消除此现象，
因为库仍允许其他连接后续写入；只读连接必须看到它们的新 tombstone/erase。
若验收要求连协调文件也绝不创建/更新，这一严格要求本轮没有达成；
需要另行约定停写快照或只读 SQLite VFS，而不是宣称只读连接绝不触碰文件。

保留现有仓库迁移的 `ValueError` 风格：无效版本、布局、完整性和只读迁移均为
`ValueError`；执行过程中的真实 SQLite 故障保留 `sqlite3.DatabaseError` 子类。
服务层未迁移错误使用 `UnsupportedMemorySchema`，不改变 8.1 的错误继承关系。

迁移前检查实际 `user_version`、精确 schema、`integrity_check` 与 `foreign_key_check`。
取得 `BEGIN IMMEDIATE` 写锁后再次核验，防止另一个连接在预检后修改库。
v1 路径在同一事务内先建 Phase 7 全部旁表，随后执行 Phase 8；v2 旁表及行原样保留。
DDL 逐条 `execute`，整个迁移及期望布局构造均不使用 `executescript`。

表重建顺序为：事务外暂时关闭连接的 FK enforcement → `BEGIN IMMEDIATE` →
建立 `memories_v3` → 按列名复制全部 13 列 → 比较行数 → drop 旧表 → rename →
重建原索引 → 建旁表/新索引 → 回填 → 同事务写版本及最终核验 → commit。
源/目标均通过 FK 与 integrity 检查。成功或失败均恢复原 FK pragma。
不需要改变 `legacy_alter_table`：新 ownership 表在 rename 后创建，旧库中只有被替换表
自身引用 `memories`，没有其他表引用它。任一步失败都 rollback，包括 v1 路径先建的
Phase 7 表、全部行、旧表结构和 `user_version`；不会留下 `memories_v3` 或半成品旁表。

迁移要求所有业务写入停止，并预留表重建磁盘空间；本轮没有在线双写迁移。
迁移不自动创建备份，也没有本轮范围外的备份清单/回滚命令。
宿主应在迁移前用 SQLite backup API 制作并验证一致备份，避免只复制 WAL 模式的主文件。
回到 v1/v2 只能在关闭连接后恢复迁移前对应版本的备份。
迁移后尚无新写入时，这能恢复旧数据；发生新任务/记忆写入或删除后，恢复旧备份会
丢掉新数据并可能**复活已经删除的内容**。库不自动重放跨备份删除回执；
宿主必须管理备份保留期和删除清单，优先修复 v3，不能把旧备份恢复称为安全撤销。

## 新表和回填

`memories` 的全部 13 列名、类型、值与现有 CHECK 保留，仅移除
`parent_id REFERENCES memories(id)`。long-term 的 `parent_id` 仍由原 CHECK 要求非空，
但现在是可悬空的历史 ID。保留 `memory_lookup`、`memory_expiry`。

| 表 | 本轮用途 |
| --- | --- |
| `memory_collection` | `id=1` 单行，`generation>=0`，配置版本 |
| `memory_meta` | exact content digest、revision、可见性、来源/策略、清理/复核/删除时间、冲突标志 |
| `memory_assessments` | 内容及 evidence digest、作者与评估者、绑定类型、时间；验证后 write-once，promote 时复制 |
| `memory_relations` | 两端记忆所有权、关系类型、reviewer/evidence 及时间；暂不提供关系写入/展开 API |
| `memory_deletions` | request ID + memory ID 的复合主键和最小历史删除回执；无 FK |

列及 PK/UNIQUE/CHECK 按设计 §5：meta 的 revision/state/conflict_pending、
assessment 的 binding/host_bound 独立性、relation 的 kind/不同端点/三元组唯一性、
deletion 的 mode 均在 SQLite 层约束。meta/assessment 的 `memory_id` 和 relations 的
`left_id`/`right_id` 都 `REFERENCES memories(id) ON DELETE CASCADE`。
新增 `memory_meta_visibility`、`memory_meta_purge`、`memory_verified_time`、
`memory_source_time`、`memory_relation_right` 五个设计索引；不添加 parent 索引或 FTS。

回填与兼容写路径固定使用：

- `config_version='phase8-memory-v1'`，迁移后 `generation=0`。
- `source_class='legacy/unbound'`，`policy_version='legacy-v1'`。
- `content_digest=sha256(content.encode('utf-8'))`，不 trim、不做 Unicode 规范化。
- `revision=0`、`conflict_pending=0`、`review_due_at=NULL`、`deleted_at=NULL`。
- `purge_after=expires_at`；NULL 保留 indefinite，不擅自转换 TTL。
- long-term author/verifier 按现有 `_independent`（casefold + NFC）不独立时为
  `quarantined`，其他行为 `active`。旧字符串全部不变，不自动验证。
- verifier 非 NULL 时写 assessment，保持 verifier/author/verified_at 的原始值，
  `evidence_digest=sha256(evidence UTF-8)`，`evidence_kind='legacy'`，
  `principal_binding='legacy_unbound'`，`verifier_profile=NULL`。未验证 working 行无 assessment。

迁移保留过期行，清理完全交给显式 sweep。底层 `memory.py` 使用与
`memory_service.content_digest` 等价的 SHA-256 运算，避免服务层导入 `Layer` 导致循环依赖；
迁移哈希不额外施加 8.1 的内容入口校验，因此 raw SQL 旧行也能按原字节保留。
`legacy_unbound` 明确不是宿主身份认证或重新授信。

## legacy 写路径与可见性

`SqliteMemoryStore` 在所持锁/事务中探测实际 schema，迁移前保存的 store 引用、
其他已打开仓库的 memory store、只读 v3 都能识别 v3。v1/v2 不写不存在的旁表。

v3 remember 在同事务写 active meta；重放返回旧行，不重复 meta。
verify 在同事务写 assessment，原先的独立性与 write-once 规则保持。
promote 先验证父行 active 且未过期，新子行 meta 使用子 TTL，逐列复制父 assessment
（仅替换 memory ID）；父 assessment 缺失时事务回滚。promote 重放不重复写入。
`promote(ttl=None)` 仍表示 indefinite。

v3 get/search/verify/promote 仅允许 meta `state='active'` 且未过期的行。
quarantined、superseded、tombstoned 和**缺少 meta 的行**都不可见；get/verify/promote
抛 `KeyError`，search 不返回。`expires_at<=now` 从读取中排除，与是否 sweep 无关。
keyword search 的 token、排序、打分、层级与过期规则保持原样，仅增加可见性谓词。
不新增 retrieve/pack/export API；已经返回给 Python 调用方的对象无法撤回。

## 删除、恢复和 sweep API

~~~python
from forgemind.memory_service import MemoryDeletionCore

core = MemoryDeletionCore(repo)   # 绑定 repo 自有连接和锁，默认 SystemClock
plan = core.deletion_plan([memory_id], descendants=True)
receipt = core.delete(plan, request_id="host-opaque-request", mode="tombstone")
count = core.restore([memory_id])
swept = core.sweep(max_rows=100, max_ms=50)
~~~

宿主负责授权；构造对象不代表身份认证。服务绑定单个 repository，不接受调用方数据库
路径/租户选择参数，不新开连接，因此 `:memory:` 也始终访问同一个数据库。
各方法调用时检查 v3，v1/v2 抛 `UnsupportedMemorySchema`。只读 v3 可以 plan；
delete（包括回执重放）/restore/sweep 一律抛 `MemoryAuthorizationError`。
所有状态改变使用同一个连接/锁及 `BEGIN IMMEDIATE`。plan 使用只读事务获取一致快照。
拒绝嵌套调用方事务；写操作还要求 FK enforcement 已开启，避免遗漏 ownership cascade。

三个返回 DTO 全部 frozen，集合字段冻结成 tuple：

| DTO | 字段 |
| --- | --- |
| `DeletionPlan` | `root_ids, memory_ids, generation, descendants` |
| `DeletionReceipt` | `request_id, memory_ids, mode, deleted_at, purge_after, purge_completed_at, generation, external_copies_possible=True` |
| `SweepReceipt` | `purged_ids, remaining_due, generation` |

ID/request ID 必须为非空非空白、无 NUL、合法 UTF-8 且至多 512 字节。
ID 序列拒绝 str/bytes/generator，去重保留 root 顺序；空序列拒绝。
root 和 closure 均最多 1000 个 ID；超过抛 `MemoryInputError` 并要求离线路径，
本轮不实现该离线 API。计划中的 closure 按 ID 确定性排序，含所有状态、
已过期及 tombstone 的后代；历史 parent_id 可传递遍历，循环使用 UNION 终止。
plan 遇未知 ID 抛安全 `KeyError('unknown memory id')`，消息不回显原输入；plan 不改变 generation。

delete 首先查 request ID：mode 与 ID 集合相同即返回原回执，即使 generation 已变、
目标行已被 erase/sweep 或 tombstone 后又 restore，也不重新执行删除。
mode 或 ID 集合不同抛 `MemoryStateConflict`。新请求必须 generation 相等且重算
closure 与计划完全一致，否则抛 `MemoryStateConflict`，不静默扩大删除范围。

- **tombstone**：meta 置 `tombstoned`，`deleted_at=now`、`purge_after=now+86400`，
  立即不可见但 canonical、meta digest、assessment 和 relations 在清理前保留。
  本轮没有 FTS/jobs/cache 派生物；所有读取先执行可见性过滤。回执的 `purge_completed_at=NULL`。
  同 request ID 重放仍直接返回原回执；新 request ID 若闭包内任一行已经 tombstoned，
  在任何更新前抛 `MemoryStateConflict`，generation、purge_after、回执和其他行都不变，
  不能通过重复 tombstone 延期清除。闭包缺 meta 也在更新前拒绝。
- **erase**：删除 canonical，ownership FK 同事务 cascade meta、assessment、relations；
  其他同文本行保留。`purge_after=None`、`purge_completed_at=deleted_at=now`，
  表示逻辑 payload 删除完成，不表示磁盘取证擦除。对 tombstoned 行仍允许以新请求升级 erase。
- 历史回执表只含设计规定的 request ID/memory ID/时间/mode/reason code，不保留
  key/content/digest/identity。为在后续写入及重启后仍精确重放回执 generation，
  `reason_code` 明确编码为 **`host_request:generation:N`**，不增加设计表列。
  成功回执的 N 是非负 SQLite INTEGER 的十进制表示，至多 19 位，整个 reason code
  至多 43 UTF-8 字节；测试覆盖 N=9223372036854775807。没有自由文本 reason 入口。
  宿主仍必须提供不夹带内容/身份的 opaque request/memory ID，服务只校验格式/长度，
  不替宿主证明 ID 不含个人信息；generation 也会透露集合变更的先后信息。
  tombstone 的回执 purge_after 从原删除时间 +86400 重建；sweep 不改原请求回执。
- **restore**：整批严格语义；所有 ID 都必须存在、state 为 tombstoned 且
  purge_after>now，否则 `MemoryStateConflict`、整批零恢复。成功返回去重后恢复行数，
  重新判定 canonical 的身份独立性：long-term 且 author/verifier 按 `_independent`
  不独立时恢复为 quarantined，其他行恢复为 active；deleted_at=NULL，
  purge_after 恢复为原 expires_at，不删历史回执。隔离行无法借恢复绕过 get/search 的隐藏。
  过期行恢复后仍不可读，且可立即被 sweep。restore 不改验证字符串或创建新评估；
  本轮不保存 tombstone 前的原状态，独立的原 superseded 行也会恢复为 active，
  宿主必须审核这类恢复，不能把 restore 当作重新授信。

**sweep** 只清理 `purge_after IS NOT NULL AND purge_after<=now`，按 purge_after、ID 排序。
`max_rows` 是 1..1000 的 int，拒绝 bool；`max_ms` 是有限正 int/float，拒绝 bool/NaN/inf。
单事务最多处理 max_rows；取本次固定 wall 截止时间，monotonic 时限在行间检查，
到达或超过即停止。有 due 行时至少处理一行，无 due 行处理 0 行。
这是协作时限：不能中断单次 SQLite DELETE、锁等待、候选查询或 remaining_due 的计数。
`remaining_due` 是同一截止时刻、同一事务中删除后尚待清理的数量。
没有 sleep、后台线程、启动自动清理或 hidden retry，调度由宿主负责。
TTL sweep 不代表 host 删除请求，因此不写 deletion 回执。
清掉过期父行后，未到期/indefinite 子行、历史 parent ID、子 meta/assessment 均保留。

generation 的保守规则：迁移回填为 0；v3 remember 新行、verify 新评估、promote
新子行各 +1；每次成功的新删除请求 +1；restore 实际恢复一批 +1；sweep 真正删除一批 +1。
plan、读取、remember/promote replay、delete replay、空 sweep 不增。
因此**无关记忆的写入也会使旧 deletion plan 过期**，宿主必须重新 plan。
本轮没有 relation 写 API；测试 raw SQL 仅作为夹具，不是可绕过 generation 的业务入口。

## 测试覆盖与边界

新增 `tests/test_phase8_schema_deletion.py`，84 个 unittest 方法（第 1 轮 64 + 第 2 轮新增 20），使用 TemporaryDirectory 文件库和 `:memory:`，
时钟使用 ManualClock；legacy time.time 在测试中适配同一时钟，不 sleep。

- MIG-001/002/005/008：13 列及全部工作流表逐字保留、v1/v2 路径、Phase 7 旁表行、
  全部 10 张 Phase 7 旁表有数据及 sqlite_sequence 的保留、严格 CHECK/UNIQUE/FK、
  Unicode 隔离、过期/indefinite 回填、只读与可写重开、后写入再 no-op、拒绝降级。
- MIG-003：SQLite authorizer 在 create/copy/drop/rename/index/旁表/backfill/
  user_version/COMMIT 等执行点真实拒绝，使每个中间状态 rollback；不是会被 sqlite3
  吞掉异常的 trace callback。v1/v2 × FK 初始开/关 × 13 个拒绝点共 52 个子用例，
  断言原布局/行/版本/FK pragma 恢复，随后迁移成功；另测调用方事务和跨连接 no-op。
- MIG-004：子进程在 drop/rename/建旁表/backfill/版本/commit 前 `os._exit`，
  重开仍是完整旧库且可重新迁移；CHECK 损坏、FK 孤儿、缺表与未知版本预检拒绝。
- MIG-007：测试 SQLite backup API 的一致迁移前备份及无后续写入时恢复。
  不实现备份清单或跨备份 deletion replay；后写入恢复风险如上明确记录。
- MEM-006/007/008：所有 legacy 读/写入口的隐藏、恢复边界、完整后代闭包、
  请求幂等及重启重放、stale plan、1000/1001 上限、级联、单事务故障回滚、
  有界 sweep、跨连接状态及 generation。201 行、max_rows=100 正确需要三次
  （100+100+1），remaining_due 为 101、1、0；原要求“两次清完”为算术笔误。
- SEC-007：服务绑定数据库隔离、删除后新 get/search/promote 不可见、
  不承诺撤回已返回 Python 对象。认证、pack/export 属于后续增量。

第 2 轮先复现后修复：

- quarantined→tombstone→restore：v1/v2 来源均复现 get 泄露，修复后仍隔离；
  有限 TTL 的隔离行恢复后保留原到期时间，仍可 sweep。普通 active 恢复测试继续保留。
- 新请求重复 tombstone：单行及混合闭包均复现延期，修复为预检拒绝，
  用完整快照加 total_changes 验证零写入；同 ID 重放和新请求 erase 升级均保留。
- v3 migrate no-op 接受调用方事务：FK 开/关均复现，修复为提前拒绝且保留待定行。
- 跨连接迁移后的 no-op 缓存版本滞后：复现缓存仍为 1，修复为核验后同步到 3。

其他补测：各 long-term 层的全部非 active 状态、相同/不同文本同 key 的新建行、
purge 后 restore 拒绝、最大整数 generation 的回执有界性、真实线程在 legacy 写事务
中间争用同一 lock/connection、FK 关闭时已有到期行/relations/assessments 的全入口拒绝。
线程测试用 Event 同步，不使用 sleep；只读文件验证的 WAL/SHM 边界如上明确保留。

MIG-006 的 FTS 配置/重建在 8.3，本轮不声称覆盖；MIG-007 的备份清单及
删除后跨备份修复、SEC-007 的 pack/export 也未实现。
未做 8.3 检索/FTS、8.4 融合/打包/关系展开、8.5 向量、8.6 评测、
8.7 导入导出/compaction/备份清单、8.8 控制器集成。
SQLite 页/WAL/SSD/任务行/外部调用/导出/第三方备份中的副本不由 erase 撤回，
所以回执固定 `external_copies_possible=True`。删除回执保留策略和文件压缩属于后续工作。

测试命令：

~~~sh
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase8_schema_deletion.py'
PYTHONPATH=src python3 -m unittest discover -s tests
~~~

第 2 轮仅同步一个既有测试：`tests/test_phase7_schema.py` 的
`test_migration_target_and_readonly_write_rejected` 非法 target 元组中 `3` 改为 `4`；
True/0/1/2.0/"2"、只读报 writable 及 layout 不变的原断言全部保留。
v3 拒绝默认/显式降级、只读 v3 no-op、只读 v1/v2 拒绝迁到 3 均由本增量测试覆盖。

2026-12-16 第 2 轮最终实跑：Phase 8.2 **84 tests OK（3.123s）**；
Phase 7 schema **19 tests OK**；全套 **624 tests OK（22.400s），0 failures、0 errors**。
开始本轮时先独立确认原 64 tests 全过；两个指定缺陷和两处额外迁移缺陷均在
修复前运行新增测试观察到失败，再修复验证。全套通过不代表上面明确保留的
“只读连接绝对零文件 I/O”要求已经达成，也不代表完成 8.3–8.8。
