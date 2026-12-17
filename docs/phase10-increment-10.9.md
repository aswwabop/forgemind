# Phase 10 增量 10.9：插件进 container（gated bubblewrap 执行）

10.7/10.8 的明确留白是「插件未进 container」：manifest isolation
minimum 为 `container` 的插件照旧被 subprocess runner 以
`isolation_unsupported` 拒绝。本增量把这类插件真正放进 10.6/10.7
的 bubblewrap guest 执行，且只有 10.8 门禁放行时才执行；门禁未过
以固定原因码拒绝，绝不降级 subprocess。minimum 为 `subprocess`
的可信插件保持原路径不变。

本增量新增/修改文件：

- `src/forgemind/plugin_container.py`：`ContainerPluginRunner` 与
  路由入口 `open_plugin_runner`（新增）。
- `src/forgemind/l2_runner.py`：插件会话 guest 形状
  （`spawn_plugin`/`build_plugin_argv`/`kill_tree`、插件 bootstrap、
  runner digest 纳入插件 argv 模板与 bootstrap 哈希）（修改；
  one-shot 代码路径行为不变）。
- `src/forgemind/plugin_runner.py`：子类钩子（spawn 前/启动后
  检查、guest 目录、initialize limits、worker 内最终准入检查、
  teardown/shutdown 通知、kill 方式、op 超时）、`RunnerError.reasons`、
  `RunnerStats.dropped_revoked`（修改；可信 subprocess 行为不变，
  仅 worker 失败 outcome 改为击杀/reap 完成后才 resolve）。
- `src/forgemind/conformance_gate.py`、`docs/sandbox.md`：指针更新。
- `tests/test_phase10_plugin_container.py`：31 例（新增）。
- `docs/phase10-increment-10.9.md`：本说明。

## A. 路由与准入（fail-closed，固定原因码）

`open_plugin_runner(catalog, plugin_id, host_minimum=..., ...)` 按
`max(host_minimum, manifest minimum)` 路由：≤`subprocess` 走原
`SubprocessPluginRunner`（此时若传了 container 参数以
`invalid_config` 拒绝，防止调用方误以为拿到了 container 隔离）；
`container` 走 `ContainerPluginRunner.from_catalog`；`microvm`
以 `level_not_released` 拒绝。manifest peek 只做路由，被选中的
runner 重新校验 catalog 状态与 digest。

`ContainerPluginRunner.from_catalog` 准入顺序固定，任一失败抛
`RunnerError`（`code` 固定，门禁/策略子原因在 `reasons`）：

1. catalog：未知 `not_found`、隔离 `quarantined`、未启用
   `not_enabled`；`catalog.verify` 重验 artifact/payload digest
   （不符按 catalog 码拒绝并隔离）。`start` 前再验一次并核对
   sha256 未变，绑定的是刚验过的字节。
2. 等级：host/plugin minimum 高于 `container` →
   `level_not_released`；`container` 不在 manifest supported →
   `isolation_unsupported`。minimum 低于 container 但 host 要求
   container 且 manifest 支持时可进 container（更强，不更弱）。
3. 能力（见 C）：required 非空 → `capability_unavailable`；
   宿主请求 grant 超出 manifest `requested` →
   `capability_not_declared`；已声明但本后端给不了 →
   `capability_unavailable`。
4. 资源：manifest 的 memory/cpu/pids/disk 必须与 bubblewrap
   runner limits 相等（这些值烘焙在 digest 绑定的 argv 模板里，
   报告只覆盖那一组），帧上限必须为固定 32 KiB 且
   `output_bytes` 不小于它；不符 → `limits_mismatch`。补救是按
   manifest limits 构造 runner 并对该 digest 重跑 conformance。
5. 门禁：`evaluate_gate` + `select_untrusted_backend` 必须放行；
   无证据 `conformance_report_missing`、过期 `report_expired`、
   digest 不符 `runner_digest_mismatch` 等原样透传。没有从这里
   到 subprocess runner 的任何代码路径。

门禁在构造、`start`、以及每次新调用前都重验（enqueue 快速检查
+ worker 在 RPC 前最终检查，排队中的调用也逃不过撤销/过期）。
会话中途门禁失效：拒绝新调用并终止会话，不 grandfather。
`wall_seconds`（manifest 与 runner limits 取小）封顶每次 RPC
deadline，不是会话寿命。

## B. 插件如何进入 guest，RPC 如何跨界

- 代码：catalog payload 目录只读绑定到固定 guest 路径
  `/plugin`（`--ro-bind <host payload> /plugin`）。宿主路径只
  出现在宿主侧 bwrap argv 里，不进 guest env、不进协议帧
  （initialize 的 `plugin_dir` 恒为 `/plugin`，bootstrap 校验
  不符即拒绝且不 import 插件）。catalog 提取拒绝 symlink 且
  payload 封存只读（0444/0555）；guest 内 symlink 也只在 guest
  mount namespace 内解析。残余 TOCTOU 与此前一致：同用户宿主
  写者在 spawn 前复验与 bind 之间调包封存 payload，不在本层
  威胁模型内。
- namespace/seccomp/env 与 one-shot 代码路径共用同一构造
  （`_argv_template(plugin=True)` 只多一个 ro-bind 与不同的
  guest bootstrap/argv 尾）：tmpfs 根、`/usr` 只读、`/tmp`
  限额 tmpfs、unshare user/pid/net/ipc/uts、uid/gid 65534、
  cap-drop ALL、seccomp denylist、`--clearenv` + allowlist
  `--setenv`（`clean_env`，宿主密钥不跨界）。
- RPC：沿用 protocol v1（有界 JSON-lines、固定形状 ack、插件
  返回值丢弃、无 pickle），通道是继承的 socketpair fd——
  bubblewrap 把显式 `pass_fds` 的 fd 传进 guest（参考机实测；
  bwrap 版本绑进 runner digest，版本变化使旧报告失效）。
  `close_fds=True` 且只传 RPC fd 与 seccomp fd。插件
  stdin/stdout/stderr 为 DEVNULL，print 不能污染帧。bootstrap
  在 import 插件前按 argv 安装 rlimits（hard=soft，插件不能
  抬高），并校验 initialize 帧的 limits 与 argv 完全一致。
  context 的 `isolation` 为 `container`。
- digest：`runner_digest` 新增插件 argv 模板、插件 bootstrap
  哈希、guest 目录、帧上限与 RPC 方式。10.9 之前的报告因此
  fail-closed 失效（`runner_digest_mismatch`），须重跑
  `forgemind conformance run`。

## C. 能力声明对照（fs/net/env 与 manifest）

没有 broker，guest 形状即全部授权：

| 面 | 实际授予 | manifest 对照 |
|---|---|---|
| fs | `/plugin` 只读、`/tmp` 限额 tmpfs 可写、`/usr` 只读；宿主路径不存在 | 无 fs 能力字段；`state.read/write` required → 拒绝，requested 不 grant |
| net | 独立 net namespace，无 egress、无 broker | `network.egress` required → 拒绝；requested 不 grant，插件须自理 |
| env | allowlist 重建（PATH/LANG/LC_ALL/TZ + 固定 HOME/TMPDIR 等） | 无 env 能力字段；宿主 env 值不跨界 |
| tool/secret | 无 | `tool.invoke`/`secret.use` 同上 |

资源语义如实：`RLIMIT_AS` 地址空间、累积 `RLIMIT_CPU`、
单文件 `RLIMIT_FSIZE` + tmpfs size 封顶总可写量、
`RLIMIT_NPROC`；不是 cgroup 记账（见边界）。

## D. 生命周期、撤销、审计

- 队列/worker/串行投递/溢出丢弃计数与 subprocess runner 共用
  同一实现（子类复用，不重写协议机器）。单次使用：失败/撤销/
  过期/shutdown 后不重启、不重放。
- 超时（或协议错误/子进程退出）：击杀整个后代进程树
  （`l2_runner._kill_tree`，含 setsid 逃逸者；杀 PID namespace
  init 使内核回收整个 namespace），outcome 在击杀/reap 完成后
  才 resolve——返回 timeout 即进程树已死。排队投递以同一码失败。
- 撤销：`RevocationRegistry`（session/principal/generation）
  或 `runner.revoke()`。撤销后新调用以 `revoked` 拒绝
  （`dropped_revoked` 计数）、会话终止；health 只回快照不探活，
  drain 拒绝；shutdown/清理恒允许且幂等。启动前撤销则
  `start` 以 `revoked` 拒绝且不 spawn。
- 审计（可选 `AuditSpool`，会话粒度，固定事件码）：门禁拒绝
  `refused_no_backend`、能力拒绝 `refused_capability`、limits
  拒绝 `refused_limits`、initialize/start 真正 ack 后 `started`
  （spawn 前先查 `can_start_new_job`，spool 不可用以
  `audit_unavailable` 拒绝启动，绝不无审计运行；`started`
  落盘失败同样 teardown 拒绝）、干净 shutdown `finished`、
  超时 `deadline_exceeded`+`terminated`、撤销 `revoked`。
  `artifact_digest`=插件 sha256，`policy_digest`=报告 digest，
  level=`container`。拒绝路径的审计 append 是 best-effort，
  不掩盖原始拒绝码；record 未知前的拒绝（未知/未启用插件）
  无 artifact digest 可记，不落审计（如实）。

## 未实现 / 真实边界（如实）

- **cgroup 仍未实现**：探针 `skipped`、能力不声明；资源限制
  靠 rlimit + tmpfs 配额 + 墙钟 deadline。**microVM 仍未放行**：
  minimum 为 microvm 一律 `level_not_released`，container 证据
  不放行更强等级。
- **conformance 覆盖边界**：14 例验证的是共用的
  namespace/seccomp/env 构造，不单独验证插件 ro-bind 与 fd
  传递。插件 argv/bootstrap 已绑进 runner digest（旧报告失效），
  但报告不是「bind/fd 路径被 conformance 测过」的证据。fd
  传递依赖 bubblewrap 保留显式传入 fd 的行为（参考机实测，
  版本绑 digest）；换 bwrap 版本须重跑 conformance 且插件
  真实例会暴露不兼容。（**10.10 已关闭此留白**：新增 PLG-02
  共 15 例，bind/fd 路径进 conformance 真机证据；14 例旧报告
  fail-closed 失效须重跑。见
  [phase10-increment-10.10.md](phase10-increment-10.10.md)。）
- **这是 bubblewrap 隔离，不是 container 安全保证**：共享宿主
  内核，seccomp 是 denylist 不是 allowlist，`/usr` 只读面、
  无 egress broker 等 10.6/10.7 边界不变。P10 真机验收仍以
  一次性无凭证节点报告为准。
- ack 真实性不对插件本身成立（插件与 bootstrap 同 guest
  进程，与 subprocess runner 相同）；插件可伪造 ack 形状内
  的状态码，但拿不到宿主数据——事件仍是四字段脱敏投影，
  返回值仍被丢弃。
- `report_digest` 不是签名、新鲜度是墙钟策略、主机哈希不是
  主机证明（10.8 边界不变）。宿主仍可绕过本模块直接调
  `runner.spawn_plugin`——那是宿主代码权限；本层保证提供的
  生产路径 fail-closed。
- 每调用重验门禁有成本（重算报告 digest 与 suite evaluation，
  两次：decision + selection；参考机实测 fake seam 下约
  7 ms/投递，含 RPC）。观察者事件率低时可接受；高频
  场景的缓存必须保持「过期即停」语义，后续再做，不在本增量
  偷工。（**10.11 已关闭此留白**：单条目有界缓存，撤销/墙钟
  每调用仍查，实测见
  [phase10-increment-10.11.md](phase10-increment-10.11.md)。）
- 示例 `terminal_counter` 的 manifest 只声明 subprocess
  支持，按规则不能进 container；测试用同形状的最小计数插件
  （minimum=container）做真实例。把示例 manifest 改为支持
  container 是发布决策，不在本增量擅自改。（**10.11 已执行
  该发布决策**：supported 增加 container，minimum 不变，见
  [phase10-increment-10.11.md](phase10-increment-10.11.md)。）

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_plugin_container
PYTHONPATH=src python3 -m unittest discover -s tests
```

31 例：门禁放行（fake 报告+spawn seam）执行与生命周期、无证据/
过期/digest 不符拒绝且插件副作用文件不存在（不降级）、无
bubblewrap runner 拒绝、microVM `level_not_released`、supported
不含 container 拒绝、超声明 grant `capability_not_declared`、
已声明不可 grant 与 required `capability_unavailable`、
requested 未 grant 可准入、limits/帧不符 `limits_mismatch`、
未启用/未知/隔离拒绝；路由：subprocess minimum 保持可信路径、
container minimum 无证据不降级、host container 升级 supported
插件、subprocess 路由传 container 参数拒绝；生命周期：start
时过期拒绝不 spawn、会话中途过期拒绝并终止、撤销/外部 registry
撤销拒绝新调用并终止、启动前撤销拒绝、超时击杀进程树（含
后代 pid 确认死亡）；审计：started/finished 与哈希链、门禁/
能力/limits 拒绝落审计、revoked 与 deadline_exceeded+terminated、
spool 损坏拒绝启动；argv 形状（ro-bind /plugin、unshare-net、
env 无密钥、宿主路径仅 bind 源一处）、无 bwrap/无 payload
spawn 拒绝；真实例（无 bwrap skip）：combined conformance 真
证据 → container-minimum 插件在真实 bwrap 执行（guest 内断言
isolation=container、/plugin 只读、/home 不存在、env 无密钥、
net egress 拒绝、计数 health 断言）→ drain/shutdown/audit
finished、真实门禁失败不降级、真实超时击杀。单元例的 fake
报告/spawn seam 不是 container 证据，文件头已明示。
