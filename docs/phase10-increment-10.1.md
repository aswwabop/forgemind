# Phase 10 增量 10.1：沙盒策略与账本契约（P10-A）

按 [Phase 10 设计](phase9-10-design.md) §3.3–§3.8、§3.10 的 P10-A，
本增量实现契约层纯逻辑：等级选择、`SandboxJob` 冻结、资源预留
账本、审计记录结构。

本增量新增文件：

- `src/forgemind/sandbox_policy.py`：契约实现，纯标准库、纯逻辑。
- `tests/test_phase10_policy.py`：unittest 正反例与并发用例。
- `docs/phase10-increment-10.1.md`：本说明。

**本层不执行任何代码，不实现 container/microVM。** 等级与 backend
名称只是宿主声明的标签：选择函数只拒绝声明不足者，不能证明某
backend 真的具备 namespace/cgroup/seccomp 等强制能力；声明必须
来自真实探针与 conformance（P10-B），在此之前不得把
`select_backend` 的结果当作隔离证明。现有 `sandbox.py` 的
Local/E2B 路径与本模块**未接线**，Local 未被重新分类或自动选中。

## 等级选择（fail-closed，不降级）

- 等级序：`trusted_inprocess < subprocess < container < microvm`，
  与 manifest `isolation` 命名一致。
- 要求等级 = `max(host_minimum, plugin_minimum)`；候选必须
  `available`、等级不低于要求、在插件 `supported_levels` 内
  （若提供）、且携带全部 `required_capabilities`。取满足者中最弱
  的，(等级, 名称) 破平局，确定性选择。
- 无满足者报 `no_satisfying_backend`；有等级满足但能力缺失报
  `capability_unavailable`。**不存在降级路径**：要求 container 时
  只有 subprocess/local backend 就拒绝，远程失败也不回落 Local
  （本层没有重试/回落概念）。
- `SandboxPolicy.host_minimum` 默认 `container`（设计 §3.3 首期
  目标）；宿主想跑 subprocess 必须显式声明，降级是宿主决策，
  不是选择函数的兜底。

## SandboxJob 冻结

- `freeze_job(policy, ...)`：先查 limits 不超过 policy 天花板
  （超限报 `limits_exceeded`，**拒绝而非钳制**）、网络字节需
  `allow_network`（否则 `network_not_allowed`），再选 backend，
  冻结 call_id、principal、artifact/policy digest、backend、等级、
  limits、monotonic deadline、generation、plugin id/version。
- ID 校验拒绝 NUL、空白、控制字符与超长（正则构造性拒绝）；
  digest 必须 64 位小写 hex；generation 为非负 int（bool 拒绝）；
  deadline 必须有限正数。`SandboxJob` 为 frozen dataclass，
  直接构造同样全量校验。`is_expired(now)` 只比较宿主传入的
  monotonic 值，本层不读时钟。
- `SandboxLimits` 默认值按设计 §3.4（256 MiB、2 CPU 秒、5 墙钟秒、
  16 pids、64 MiB 磁盘、64 KiB 输出、0 网络字节），各字段有硬
  上限；bool 不算 int。

## 资源预留账本（内存版，线程安全）

- `ReservationLedger(max_jobs=4, max_memory_mib=1024)`：宿主总额
  默认同时 4 jobs / 1 GiB job 内存（设计 §3.4）。`reserve(job)`
  在锁内原子检查并同时收取槽位与内存，超额报
  `capacity_exceeded`，不部分收取。
- 状态：`reserved → started → finished`，`reserved/started →
  unknown`，`reserved/unknown → released`，`unknown → finished`。
  `reserved`/`started`/`unknown` 占用槽位与内存；
  `finished`/`released` 不占用。
- 转换是 CAS 式：调用方给出 `expected` 当前状态，不符或非法
  状态对报 `invalid_transition` 且**不改变任何状态**；终态不可变。
- **unknown 不释放**：超时本身不释放槽位/内存。离开 unknown 必须
  `host_attested_terminated=True`；`released`（退款）还必须
  `host_attested_no_side_effect=True`，缺失报 `proof_required`。
  创建前失败且证明无副作用才退款、发送后未知保持 charge，符合
  设计 §3.4；禁止自动重试由调用方遵守（duplicate call_id 拒绝
  是本层的配合）。
- duplicate `call_id` 永远拒绝（含已 finished/released），防重放；
  保留量由 `max_entries`（默认 100000）封顶，满时新预留报
  `ledger_full` fail-closed，**不淘汰历史**。
- 并发：64 线程并发预留时至多接纳 `max_jobs` 且内存总额不超；
  同一 call_id 并发只有一胜（测试覆盖）。

账本边界（明示）：

- **仅单进程、单实例、无持久性**。重启丢失预留与 duplicate
  记录；多进程 writer 各自持有账本会突破宿主总额。持久账本与
  跨进程事务 CAS 属 P10-C，本层不冒充。
- attestation 是**受信宿主/backend 的断言**，本层只记录不验真；
  谁有权断言「已终止/无副作用」由宿主的 backend 探针与对账
  流程决定，调用方自报 bool 不构成证据。
- 账本单位只有 jobs 与 memory MiB；CPU 秒、墙钟秒、tool cost、
  provider 金额不混入（设计 §3.4），与既有 tool quota 分别对账。

## 审计记录结构

- `AuditRecord`/`make_audit(job, reason_code, timestamp=...)`：
  有界字段（时间戳、call/principal、generation、等级、固定
  reason code、artifact/policy digest、预留内存、duration、
  plugin id/version），`to_dict()` 输出同名字段。
- **结构上不存在** code、stdout/stderr、config、URL、密钥、原始
  异常字段；reason code 只能取固定集合，自由文本报
  `invalid_audit`。时间戳拒绝控制字符（防日志注入）。
- 本层只定义记录形状：持久 spool、hash chain、出口与保留期限
  属 P10-C，未实现；不要把内存中的记录当合规审计。

## 未实现 / 明确边界

- 无 L2/L3 backend：namespace/cgroup/seccomp、文件/网络 broker、
  限制探针、watchdog、unknown 对账流程均未实现（P10-B/C）。
  设计 §3.9 对抗清单（FS/NET/ENV/RES/ESC/RPC/LIFE/AUD/PLG/SUP）
  一例未跑，不得宣称通过。
- 未与 plugin runner（9.3）或 `sandbox.py` 接线：runner 不查
  账本，账本不启动任何东西；整合属 P10-D。
- 能力字符串只做形状校验，不对照能力注册表；backend 声明的
  真实性由宿主探针负责。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_policy
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：最弱满足选择、host/plugin minimum 取高、不降级 Local、
不可用 backend、supported 集合、能力缺失拒绝、确定性破平局、
freeze 成功与超限/网络拒绝、ID/digest/generation/deadline 校验、
limits bool 与上限、账本预留/启动/完成释放、内存总额、duplicate
拒绝、unknown 保留与 proof 门槛、非法转换不变状态、ledger 满
fail-closed、64 线程并发不超总额、同 ID 并发一胜、审计字段有界
与自由文本拒绝。
