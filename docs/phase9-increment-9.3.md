# Phase 9 增量 9.3：subprocess runner 故障隔离（P9-C 部分）

按 [Phase 9–10 设计](phase9-10-design.md) §2.7、§2.8、§2.12、§2.14 的
P9-C，本增量实现 subprocess 等级的插件 runner：生命周期、串行投递、
deadline 强停、崩溃不重放。

本增量新增文件：

- `src/forgemind/plugin_runner.py`：runner 实现，纯标准库。
- `tests/test_phase9_runner.py`：真实子进程 unittest（无网络）。
- `docs/phase9-increment-9.3.md`：本说明。

**这只是可信插件的故障隔离，不是恶意代码隔离，不是 container。**
子进程与宿主共享文件系统、网络与内核，以同一用户运行，能读该用户
能读的一切。边界只有：清理过的环境、新建临时工作目录、尽力而为的
rlimit、有界协议帧、deadline 与进程组终止。第三方/不可信插件仍需
Phase 10 的 container/microVM 后端（未实现）；P9-C 的 broker 与
container 验收（设计 §2.14 要求 P10-B 正反例）**未完成**，不得据此
开放第三方自动启用。现有 `PluginHost` 可信进程内路径不变，本模块
未接线到宿主启动流程。

## 准入：只有 catalog 一条路

- 唯一构造入口 `SubprocessPluginRunner.from_catalog(catalog, plugin_id)`；
  **没有任意模块路径 API**，直接构造被拒绝。
- 插件必须为 catalog `enabled`；`disabled`/`quarantined`/未知分别报
  `not_enabled`/`quarantined`/`not_found`。启动前调用
  `catalog.verify()` 复核 wheel 与 payload 逐文件 digest，篡改报
  catalog 的 `digest_mismatch` 并由 catalog 自动隔离。
- manifest `isolation.minimum` 高于 `subprocess`、或 `supported`
  不含 `subprocess`，报 `isolation_unsupported`；宿主
  `host_minimum` 高于 `subprocess` 同样拒绝，绝不降级冒充。
- `capabilities.required` 非空报 `capability_unavailable`：没有
  broker 就无法强制，拒绝而非假装授权。`requested` 但非 required
  的能力**不授予**，插件拿不到任何 broker 通道。
- config 按 manifest `config_schema` 校验（未知键、缺失无默认值、
  类型/enum 不符报 `invalid_config`），默认值补齐后经协议帧传入；
  不进 env/argv。宿主不得把秘密放进 config——子进程能读到它。
- 依赖插件不由 runner 自动启动：宿主逐个 `from_catalog` + `start`
  （catalog 已保证必需依赖 enabled）。逆依赖顺序停止是宿主职责。

残余 TOCTOU：digest 复核绑定的是复核时刻的字节；payload 为只读
权限（0444/0555），但同用户写者仍可在复核与 import 之间改写。
这在故障隔离威胁模型之外，文档明示，不宣称已绑定。

## 子进程与协议

- `sys.executable -I -S -B -c <bootstrap>`，`start_new_session`，
  `close_fds`，cwd/HOME/TMPDIR 为新建 0700 临时目录（shutdown 清理）。
- env 从空集合按 allowlist 构造：`PATH=/usr/bin:/bin`、`LANG`、
  `LC_ALL`、`TZ=UTC`、`HOME`、`TMPDIR`、`PYTHONDONTWRITEBYTECODE`。
  不复制宿主 env 再删键；operator token、provider key、代理配置、
  宿主 `PYTHONPATH` 均不传入（测试以哨兵密钥验证子进程 env 键集合
  与值均无泄漏）。
- 协议走专用 socketpair fd；子进程 stdin/stdout/stderr 均为
  DEVNULL，插件 `print` 无法污染帧，插件输出被丢弃（不进日志）。
- 协议 v1 JSON-lines，双向帧上限默认 32 KiB（`RunnerLimits` 可调，
  1 KiB–1 MiB）；严格 JSON（重复键、非有限常量拒绝）、字段集合
  精确匹配、版本与单调 `delivery_id` 关联；ack 恰为
  `{v, delivery_id, op, status, code}`，固定错误码
  `ok`/`plugin_error`/`invalid_request`/`limit_failed`。多余字节、
  坏帧、错序/伪造 ack 均终止子进程并计 `protocol_errors`。
  bootstrap 不用 pickle。
- ops：`initialize(context, config)`、`start`、`on_event`、
  `health`、`drain(deadline_seconds)`、`stop(reason)`，另有兼容
  `close()`（每次进程生命最多一次，stop 时调用）。API 1 风格
  （只有 `on_event`/`close`）自动映射，其余钩子缺省为 no-op。
- 事件是脱敏四字段投影 `{id, type, created_at, reason_code}`，
  原始 `TaskEvent` payload 不出宿主；插件收到带同名字段的对象
  （亦可下标访问）。未订阅事件类型在宿主侧丢弃并计数。
- 插件返回值与 `health()` 返回在子进程内丢弃，永不回宿主；
  插件异常只回固定码 `plugin_error`，不回异常文本，runner 继续。

## 投递与故障语义

- 单 worker 线程串行投递，有界队列（默认 64）；overflow 丢弃并计
  `dropped_overflow`（best-effort observer 语义，设计 §2.7）。
  控制帧（health/drain/stop）绕过队列容量，不会被满队列堵住。
- 每事件 deadline（默认 5 s）覆盖整帧写+读（绝对 monotonic，
  partial IO 在同一 deadline 内）；initialize/start 用
  `startup_timeout`，health/drain/stop 用 `control_timeout`。
- 超时、坏帧、子进程退出：SIGKILL 整个进程组、回收子进程、
  `crashes` +1、排队与在途投递标记 `failed`、状态 `failed`。
  **不自动重启、不重放**——崩溃不能成为重复外部副作用的理由；
  runner 单次使用，再运行须新建。调用 setsid 的后代可逃逸进程组
  终止，这是故障隔离的已知边界（cgroup 清理属 P10-B）。
- `drain(timeout)`：停收新事件（计 `dropped_not_ready`），等队列
  与在途投递完成，发送 drain 帧；超时返回 False。
- `shutdown(timeout)`：限时发送 stop 帧等 ack，超时杀进程组；
  返回是否干净退出；幂等，失败后调用安全。shutdown 时排在 stop
  前的已接受事件会先投递，但总时长受 shutdown deadline 约束。
- `deliver(event, timeout=...)` 的 timeout 只限调用方等待，超时抛
  `TimeoutError`，投递本身继续并仍受每事件 deadline 约束。
- 统计 `RunnerStats`：delivered、dropped_overflow、
  dropped_not_ready、dropped_not_subscribed、plugin_errors、
  protocol_errors、timeouts、crashes、failed。

## rlimit（尽力而为，非沙盒）

bootstrap 在 import 插件前设置，失败回 `limit_failed` 并拒绝启动：
`RLIMIT_AS` = max(manifest `memory_mib`, 256) MiB（虚拟内存口径，
地板保证解释器可启动）、`RLIMIT_FSIZE` = manifest `disk_mib`、
`RLIMIT_NOFILE=64`、`RLIMIT_CORE=0`。**不强制** CPU 秒、进程数、
磁盘总额、网络；rlimit 是每进程而非执行域总额。manifest
`resources` 的其余字段仍只是声明。

## 未实现 / 明确边界

- 无 broker：`state.*`/`network.egress`/`tool.invoke`/`secret.use`
  均不可用；插件状态目录未挂载，插件写文件走的是宿主文件系统
  权限（故障隔离不防此事），宿主不得把 runner 当权限边界。
- 无 container/microVM、无 namespace/cgroup/seccomp、无网络代理、
  无审计 spool；`health` 只是宿主侧状态与计数。
- 插件 stderr 被丢弃，排障靠固定错误码与计数；这是防日志注入的
  取舍，不是遗漏。
- 未接线 `PluginHost`/`EventBus`：宿主需自行把事件投影为
  `PluginEvent`（`from_task_event`/`from_snapshot`）并投递。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase9_runner
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：完整生命周期与脱敏事件、API 1 风格插件、插件异常不杀
runner、initialize 失败拒绝、未订阅丢弃、卡死 deadline 杀进程组
（含后代进程）、崩溃后排队投递失败且不重放、坏帧终止、overflow
计数、hung 时 shutdown 限时、env allowlist 无哨兵泄漏、
disabled/quarantined/隔离等级/required 能力/config 准入拒绝、
启用后篡改 digest 拒绝并隔离。
