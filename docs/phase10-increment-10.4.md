# Phase 10 增量 10.4：插件与发布契约（P10-D 契约部分）

按 [Phase 10 设计](phase9-10-design.md) §2.5–§2.7、§3.10 的
P10-D 与 §4 发布验收清单，本增量实现插件与发布的**契约层**：
generation 快照、升级计划与执行状态机纯逻辑、撤销（yank）
判定、发布/容量报告与门禁。设计 P10-D 验收还要求 API 2 整合、
真实安装/升级/回滚与实测 §4.5 性能指标；本增量没有 runner、
不安装任何插件、不测量任何指标，**P10-D 验收未完成**，不得
据此宣称升级失败已在真实环境只恢复完整 generation，或性能
目标已达成。

本增量新增文件：

- `src/forgemind/generation.py`：契约实现，纯标准库、无 I/O。
- `tests/test_phase10_generation.py`：unittest 正反例、拓扑确定
性、循环/缺失、非法转换、回滚完整性、门禁各拒绝原因。
- `docs/phase10-increment-10.4.md`：本说明。

**本层不执行代码、不启动/停止插件、不切换 live generation、
不证明报告证据为真。** 快照 digest 只绑定规范序列化列出的
字段，不认证发布者、不证明 `artifact_digest` 背后存在对应
字节；撤销集合、测试计数、指标值、观测到的 generation 都是
宿主断言，本层只按给定值判定。与 plugin runner、注册表、
`audit_spool.py` 的接线属后续整合；发布门禁与升级执行是两个
独立判定：门禁决定「能否发布」，状态机决定「升级如何推进」，
宿主必须在启用新 generation 前强制执行门禁，本层不替宿主
把两者绑在一起。

## Generation 快照

- `PluginSnapshot(plugin_id, version, artifact_digest,
policy_digest)`：`plugin_id` 为 ASCII 标识，`version` 必须
严格 SemVer（复用 `plugin_manifest.SemVer`；build metadata
保留在字符串中但不构成新版本），两个 digest 必须 64 位
小写 hex。
- `GenerationSnapshot(number, plugins)`：构造时按 `plugin_id`
ASCII 序规范化为冻结 tuple，不保留可变输入引用，输入顺序
不影响相等性与 digest。编号 `0..2^63-1`（bool 不算 int），
由宿主单调分配、升级时由 planner 校验严格递增。重复
`plugin_id` 拒绝（`duplicate_plugin_id`），超过 64 个插件
拒绝（`plugin_limit_exceeded`，设计 §2.6 默认上限）。
- 空插件集是合法快照（无插件启用），有自己的 digest，与
「缺少快照」不同；升级到空集即全部禁用，planner 允许。
- 快照 digest 为版本化（`v=1`）排序键紧凑 JSON 规范序列化
（含编号与全部插件字段，不含 digest 自身）的 SHA-256。

## 升级计划 planner

- `plan_upgrade(current, target, edges, current_edges=None,
revoked_generations=..., operator_override=False)` 返回冻结
`UpgradePlan`：目标图拓扑启动序（分层 Kahn，同层按
`plugin_id` ASCII 序）、严格逆序的停止序、diff；传入
`current_edges` 时另给旧 generation 的回滚启动/停止序，
不传则为 `None`，本层不猜旧图顺序。边方向：`plugin_id`
依赖 `depends_on`，依赖先启动、后停止。
- 拒绝优先级固定，同一输入恒得同一错误码：类型 → 编号单调
（`generation_not_monotonic`）→ 目标已被 yank
（`yanked_generation`，operator override 也不放行升级到
yanked）→ 同版本换字节 → 图校验（边数上限 256
`edge_limit_exceeded` → 重复边 `duplicate_dependency_edge`
→ 缺失依赖 `missing_dependency`，任一端点不在目标集内都
算 → 循环 `dependency_cycle`，自依赖亦然 → 深度上限
`depth_limit_exceeded`）。深度按最长依赖链的边数计：9 个
插件的链深度 8 允许，10 个（深度 9）拒绝。
- `diff_generations` 给出互斥的 added/removed/changed/
unchanged（均排序）。changed 标记 `version_changed`
（SemVer 相等性，忽略 build metadata）、`artifact_replaced`、
`policy_changed`。同版本（含仅 build metadata 不同）但
artifact digest 不同即制品替换：diff 标记
`same_version_artifact_replacement`，planner 以同名错误码
拒绝，必须发布新版本（设计 §2.6）。仅 policy digest 变化
是宿主策略变化、不是新字节，不要求升版本。
- `UpgradePlan` 值本身自校验：直接构造也必须编号递增、启动
序为目标插件的恰好一个排列、停止序为严格逆序、diff 与
快照一致，否则拒绝；顺序是否满足某组边仍是 planner 的
检查（计划不保留边）。

## 升级执行状态机（纯逻辑）

- `UpgradeExecution(plan)` 不可变，转换返回新值：
`planned → starting → health_check → committed`；失败
`→ failed → rolling_back → rolled_back`；回滚失败
`→ quarantined`。非 `planned` 状态不能直接构造，只能经
转换到达，`committed`/`rolled_back` 无捷径。
- 每次转换 CAS 式校验 `expected` 状态：不符先报
`stale_expected_state` 再判合法性（`invalid_transition`），
迟到的健康结果不能覆盖已失败/已回滚状态。`quarantined`
后任何转换报 `quarantined`。
- 失败原因码固定且绑定阶段：`dependency_start_failed` 仅
`starting`、`health_check_failed` 仅 `health_check`、
`upgrade_timeout` 两者皆可；错阶段或未知原因报
`invalid_failure_reason`。
- 完整性：提交前活动 generation 恒为完整旧 generation，
`committed` 后才是完整目标 generation，部分新部分旧的
mixed 状态永远不能成为 committed/active。
`complete_rollback(restored_digest)` 仅当 restored digest
与旧快照 digest 逐字相等才进入 `rolled_back`，否则
`rollback_incomplete` 且状态不变。回滚失败进入
`quarantined`：`active_generation` 为 `None`（不假设任何
generation 完好运行），`allows_new_enablement` 为 False
（仅 `committed`/`rolled_back` 允许新启用）；解除隔离的
运维流程不在本层建模。

## 撤销衔接

- `check_generation_target(number, revoked_generations,
purpose="upgrade"|"rollback", operator_override=False)` 纯
判定，不执行、不读外部状态。yanked generation 永远不能
作升级目标，override 也不例外；作回滚目标默认拒绝
（`yanked_rollback_target`），仅显式 `operator_override=True`
的紧急回滚放行，判定携带 `emergency_rollback_override`
原因码，宿主必须写入审计。状态机 `begin_rollback` 内置
同一检查并把 override 原因码记录在执行值上。撤销集合只
按 generation 编号判定，编号不得复用（宿主责任，同 10.3
撤销注册表约定）；集合的持久化与来源不在本层。

## 发布/容量报告与门禁

- `ReleaseReport` 冻结结构：artifact/policy/suite digest
（可为 `None` 表示证据缺失，由门禁拒绝而非构造时掩盖）、
`TestCounts(total/passed/failed/skipped)`（构造时校验非负、
bool 不算 int、三者之和等于 total）、`capabilities`、
`metrics`、`required_metrics`（默认
`DEFAULT_REQUIRED_METRICS`：设计 §4.5 的 publisher p95
增量、job cold-start p95、终止时间、事件吞吐四项目标；
这些是待测目标、不是测量结果）、`generation_digest` 与
`observed_generation_digests`（验证期间观测到的全部活动
generation digest，宿主断言）。
- `MetricResult(name, value, unit, target, direction)`：
`value=None` 即 unmeasured，永不算达标；`at_most` 要求
`value <= target`、`at_least` 要求 `value >= target`，恰好
等于目标算达标；非有限数值（NaN/无穷）构造时拒绝。
- `CapabilityResult(name, skipped, failed)`：skipped>0 的
能力标记 `not_released`（skip 不是通过，设计 §3.9）。
语义分层明确：整体门禁与能力级发布是两个结果——skipped
全部归因到具体能力时，该能力被排除、其余可发布；skipped
无归因或归因不足时无法判断什么不能发布，门禁整体拒绝
（`unattributed_skipped_tests`）。
- `evaluate_release_gate(report)` fail-closed，收集全部适用
原因、固定顺序：artifact/policy/suite digest 缺失或格式
错误（`missing_*_digest`/`invalid_*_digest`）；generation
digest 缺失/格式错误；观测证据为空
（`missing_generation_evidence`）、格式错误、多个不同值
（`mixed_generation`）、与目标不一致
（`generation_mismatch`）；无测试证据
（`no_test_evidence`）或 `failed>0`（`failed_tests`）；
能力重复、能力计数与总计数矛盾
（`invalid_capability_counts`）、skipped 未完全归因；
指标重复、未声明必需指标（`no_required_metrics`，不许以
空集静默豁免容量基线）；每个必需指标未测
（`metric_unmeasured:<name>`）、单位不符
（`metric_unit_mismatch:<name>`）或未达标
（`metric_target_missed:<name>`）。门禁通过只证明所给证据
完整自洽，不证明证据为真；§4 清单的构建、安装、矩阵、
真机报告等其余项不在本层。

## 未实现 / 明确边界

- 无 API 2 整合、无安装/升级/回滚执行、无健康探针、无
generation 实际切换（首期重启切换，设计 §2.5）；状态机
决策不被任何执行路径强制。
- 无注册表/签名/撤销来源校验（设计 §2.9–§2.10）：digest 与
撤销集合均为宿主断言；无容量实测，§4.5 指标仍且，报告结构不替代 benchmark。
- 设计 §3.9 的 PLG/SUP 对抗用例未在真实隔离环境运行；本
增量测试是契约正反例，不是 sentinel 观测证据，P10-D
验收未完成。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_generation
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：快照 digest 与输入顺序无关、字段/编号敏感、空集
语义、重复 id、digest/id/version/编号形状、64 插件上限、
冻结与输入拷贝；diff 四类与同版本换字节（含 build metadata）
标记；拓扑同层 ASCII 序、停止严格逆序、输入置换确定性、
空目标禁用、编号不单调、缺失依赖、循环与自依赖、重复边、
256 边上限、深度 8/9 边界、回滚序仅在给旧边时产出、yanked
目标 override 也不放行；撤销判定升级/回滚/override/非法
输入；状态机全路径、不可变、非法转换、CAS 过期、失败原因
阶段绑定、迟到健康结果、回滚只认完整旧 digest、回滚失败
隔离且禁新启用、回滚到 yanked 需 override 并记录、非
planned 状态不可直接构造、计划值自校验；门禁完整证据通过、
各 digest 缺失/格式错误、failed 与无证据、计数不一致、
skipped 能力排除而其余可发布、skipped 未归因拒绝、能力
计数矛盾、指标未测/未达标/边界/单位不符/重复/无必需指标、
mixed/mismatch/无观测证据、原因固定顺序、指标值形状。
