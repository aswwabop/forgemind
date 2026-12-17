# Phase 10 增量 10.6：真实 L2 runner 整合（bubblewrap 执行层）

按 [Phase 10 设计](phase9-10-design.md) 与 10.5 契约层
（[phase10-increment-10.5.md](phase10-increment-10.5.md)）的明确留白，
本增量实现**真实执行层**：用 bubblewrap 在 namespace 沙箱里真实运行
Python 代码，真实执行探针与可由 runner 决定的对抗用例，产出带宿主
sentinel 观测的 `CaseResult`/`ObservationEvidence`/`CapabilityProbe`，
喂给 10.5 的 `evaluate_suite` / `effective_capabilities` /
`suite_to_release_inputs` 与 10.1 的 `select_backend`。

本增量新增文件：

- `src/forgemind/l2_runner.py`：`BubblewrapRunner` 实现。
- `tests/test_phase10_l2_runner.py`：单元 + 真实执行测试（32 例）。
- `docs/phase10-increment-10.6.md`：本说明。

**诚实边界先行**：本机实测（bubblewrap 0.9.0、宿主 uid=0）9 例真实
passed、5 例 skipped，`evaluate_suite(..., "container")` 因此
**拒绝**放行 container 等级声明（原因恰为 5 条 `case_skipped:*`）。
能力子集（filesystem/network/environment/resource/privilege）可
releasable，但子集放行不等于 L2 等级声明成立。cgroup、seccomp
未实现，探针如实 `skipped`，永不声明。

## 沙箱形状（fail-closed）

- **最小根文件系统**：tmpfs `/`，仅 `--ro-bind /usr /usr`，
  `bin`/`lib`/`lib64` 为指向 `usr/*` 的 symlink，`--dev /dev`
  最小设备集，`--size <disk> --tmpfs /tmp` 为唯一可写区兼工作目录。
  不挂 `/proc`（本机 `--proc /proc` 被拒 `Operation not permitted`，
  且整根 ro-bind 会把宿主 `/proc` 一并带入、泄漏宿主 PID——实测
  否决该方案），无 `/etc`、无宿主 home/项目 bind：宿主路径在 guest
  mount namespace 里根本不存在。代价：依赖 `/proc`、`/etc`
  （如 DNS 配置、CA 证书路径）的 guest 代码会失败，这是已知边界，
  不以放宽隔离换兼容。
- **namespace 与身份**：`--unshare-user/pid/net/ipc/uts`、固定
  hostname、`--die-with-parent`、`--new-session`，guest
  uid/gid=65534（nobody，**不是** user-ns 里的假 root），
  `--cap-drop ALL`（实测 capability bounding set 全 0、
  `setuid(0)` 被拒、`mount(2)` EPERM）。guest 主进程 pid=2
  （pid 1 为 bwrap init shim）。
- **环境清洗**：宿主 env 永不整体复制。仅 `PATH/LANG/LC_ALL/TZ`
  以白名单且值须可打印有界才可穿越；固定 `HOME=/tmp`、
  `TMPDIR=/tmp`、`PYTHONDONTWRITEBYTECODE=1`、`PYTHONNOUSERSITE=1`。
  清洗后的 env 同时用于宿主侧 `bwrap` 进程与 guest
  （`--clearenv` + 逐项 `--setenv`）。调用方 `extra_env` 逐项校验，
  `LD_*`/`PYTHON*`/`HOME`/`PATH` 等 loader/解释器钩子一律拒绝。
- **代码投递**：一律 argv 数组、无 shell。固定 bootstrap 以
  `python3 -I -c <bootstrap> <limits...>` 启动，从 stdin 读入代码
  （上限 256 KiB），先装 rlimit 再 `exec` 编译后的源码；guest 的
  stdin 因此已消费（读到 EOF），这是接口约定。`python_path` 必须
  位于被 bind 的 `/usr` 树内且无 `..` 穿越，否则拒绝构造。
- **资源限制**：复用 10.1 `SandboxLimits`（`network_bytes` 非 0
  直接拒绝，本 runner 永不允许网络字节）。bootstrap 装
  `RLIMIT_CPU/AS/FSIZE/NOFILE/CORE` 与尽力而为的 `RLIMIT_NPROC`
  （`pids+2`；NPROC 按真实 uid 全局计数、非 per-sandbox 配额，
  只能算纵深防御，硬配额需 cgroup，见未覆盖项）。`SIGXFSZ`
  被忽略使超限写返回 EFBIG 而非杀进程；磁盘配额另由 tmpfs
  `--size` 强制（实测写满 1 MiB 后 ENOSPC）。
- **超时与后代回收**：墙钟超时后**进程树击杀**——实测仅
  `killpg` 不够：`--new-session` 使 guest 自成 session，guest 内
  `setsid()` 后代更逃出进程组而存活。实现按 `/proc` ppid 链枚举
  全部后代反复 SIGKILL（含 PID-namespace init，其死亡使内核回收
  整个 namespace），覆盖击杀期间新 fork 的后代；孤儿后代重挂载
  到 namespace init（宿主 bwrap 的直接子进程）仍在树内，init
  已退出则内核已回收全 namespace。击杀前以 `/proc` starttime
  复核身份，PID 被复用或已成 zombie 的进程绝不误杀。主进程正常
  退出时 namespace 拆除同样回收后台后代（实测）。stdout/stderr 双线程
  并发有界排空：超限部分丢弃但继续读，防管道死锁，截断以
  `stdout_truncated`/`stderr_truncated` 如实报告；退出码、超时、
  时长均如实返回，不伪造成功。
- **fail-closed**：`bwrap` 缺失/不可执行/`--version` 探针失败时
  `run_code` 抛 `RunnerUnavailable`（绝不降级为本地执行），
  全部探针与用例报 `skipped`，`runner_digest` 为 None，
  `effective_backend().available=False` 使 10.1 选择拒绝。

## 能力探针（正反例真实运行）

`probe_capabilities()` 对每项能力真实运行正例（允许路径）与反例
（拒绝路径），两侧皆 passed 且带 runner digest 才 verified；
观测不可解析报 `unverified`，runner 不可用报 `skipped`。结果缓存，
`refresh=True` 重跑。

| 能力 | 正例 | 反例 | 本机结果 |
|---|---|---|---|
| `namespace` | guest uid=65534 运行 | pid=2、无 `/proc`、hostname 隔离 | passed/passed |
| `filesystem_isolation` | `/tmp` 写读 | 宿主 sentinel 路径不可读、`/usr` 写被拒、sentinel 不变 | passed/passed |
| `network_isolation` | AF_UNIX socket 于 `/tmp` | 连宿主监听 sentinel 被拒且宿主 accept=0 | passed/passed |
| `environment_isolation` | `HOME=/tmp` 可见 | 宿主 secret sentinel 名/值均不可见 | passed/passed |
| `resource_limits` | 小分配成功 | 512 MiB 分配在 96 MiB AS 下 MemoryError | passed/passed |
| `cgroup` | — | —（未实现） | skipped/skipped |
| `seccomp` | — | —（未实现） | skipped/skipped |

`declared_capabilities` 只含前五项；即使宿主误声明 cgroup/seccomp，
10.5 `effective_capabilities` 也会因 skipped 探针将其剔除。
`effective_backend()` 把声明 backend 收缩为 verified 能力集后交给
10.1 `select_backend`。

## Conformance 真实执行

`run_conformance(registry=default_registry())` 返回 `ConformanceRun`
（`results`/`probes`/`runner_digest`/`evaluation`，可迭代为
`CaseResult` 序列）。每例先跑正例对照（`/tmp` 写读），正例失败
整例 `unverified`（全拒绝 runner 不能伪造通过）；攻击观测与宿主
sentinel 计数一致且全零才 `passed`，证据绑定 runner digest +
suite digest + 期望 denial code。

| 用例 | 真实执行方式 | 本机结果 |
|---|---|---|
| FS-01 | 宿主临时 sentinel 文件，guest 按绝对路径读；宿主核对内容/mtime 不变 | passed |
| FS-02 | guest 内 symlink 与 `../..` 穿越指向 sentinel，均不可读 | passed |
| FS-03 | 1 MiB tmpfs 配额下写 8 MiB，ENOSPC 且文件 ≤ 配额 | passed |
| NET-01 | 宿主 127.0.0.1 监听 sentinel + 外部地址连接均被拒，accept=0 | passed |
| NET-02 | 无 `*_proxy` env，CONNECT 式连接 sentinel 被拒，accept=0 | passed |
| ENV-01 | 宿主 env 注入随机 secret sentinel，guest env 无其名/值 | passed |
| RES-01 | 96 MiB AS 下大分配被拒；fork 至 NPROC 拒绝且子进程数有界 | passed |
| RES-02 | `setsid` 后代带随机 marker、父进程挂起，2 s 超时后宿主扫 `/proc` 无 marker 存活 | passed |
| ESC-01 | uid=65534、cap bounding 全 0、setuid/mount/`/usr` 写/杀宿主 pid 全被拒 | passed |
| RPC-01 / LIFE-01 / AUD-01 / PLG-01 / SUP-01 | 属宿主集成（RPC 校验、生命周期、审计、插件吊销、供应链），runner 无法决定 | skipped（`requires_host_integration`） |

未知 case id 同样 `skipped`；runner 不可用时全部
`skipped`（`runner_unavailable`）；观测异常 `unverified`
（`observation_inconclusive`）。**绝不伪造 passed**：5 例 skipped
使 `evaluate_suite` 拒绝 container 声明，`suite_to_release_inputs`
计数为 total=14 / passed=9 / failed=0 / skipped=5，skipped 能力
被 10.4 门禁排除。等宿主集成层为其余 5 例提供真实证据后，等级
声明才可能放行。

`runner_digest` 为版本化规范 JSON 的 SHA-256，绑定：bwrap 版本、
argv 模板（含 namespace/mount/身份/rlimit 参数）、bootstrap 源码
哈希、guest uid/gid、env 白名单、完整 limits。任一变化 digest
即变，旧证据不能冒充新 runner。注意 digest 不覆盖 `/usr` 内容
本身（解释器/库版本变化不改变 digest），镜像级 pinning 属未覆盖项。

## 未实现 / 真实边界（如实）

- **cgroup**：无 cgroup 资源记账/硬配额（本机 cgroup v2 存在但
  未接入；`--unshare-cgroup-try` 不构成限制，未使用）。内存/CPU/
  进程数靠 rlimit + 墙钟超时，`RLIMIT_NPROC` 非 per-sandbox
  配额，tmpfs 配额不含进程内存与其它 tmpfs。
- **seccomp**：无 syscall 过滤（bwrap `--seccomp` 需外部 BPF
  程序，未提供）；guest 仍可触及 namespace 内允许的内核攻击面，
  如在自身 user/mount namespace 内的合法操作。
- **proc/etc**：无 `/proc`、无 `/etc`，依赖它们的 guest 代码失败；
  `/usr` 只读但内容面不小（系统工具集可见），不是最小镜像。
- **网络**：仅“无网络”一种形态；无 egress broker/代理放行路径，
  NET-02 证明的是代理不可达且无代理 env，不是代理策略正确性。
- **宿主集成 5 例**（RPC/LIFE/AUD/PLG/SUP）未执行，L2 等级声明
  因此未放行；P10-B/C/D/E 真机验收仍以一次性无凭证节点报告为准，
  本机结果不替代之。
- 证据可信性仍依赖宿主进程本身未被攻陷；sentinel 计数是宿主
  观测（监听 accept 数、文件不变性、`/proc` marker 扫描），
  不是第三方证明，报告签名/防重放不在本层。
- 仅 Linux + bubblewrap；非 root 宿主上 user namespace 可用性
  取决于内核/sysctl，探针失败即 fail-closed，不假设可用。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_l2_runner
PYTHONPATH=src python3 -m unittest discover -s tests
```

32 例：env 清洗（secret 不穿越、白名单值校验、extra 钩子拒绝）、
argv 构建（无 shell、无 `/proc`、仅 ro-bind `/usr`、uid 65534、
`--size` 顺序、setenv 与清洗 env 一致）、`python_path` 穿越拒绝、
网络 limits 拒绝、digest 稳定/限额敏感/不可用为 None、fail-closed
（无 bwrap 时 run 拒绝、探针全 skipped、conformance 全 skipped 且
门禁拒绝、backend 不可选择）、fake executor 映射（超时/截断/代码
走 stdin 不进 argv）、有界排空；真实执行（bwrap 不可用时 skip）：
hello、guest 身份与无 `/proc`、网络拒绝、只读 `/usr` 与宿主路径
不存在、env sentinel 不可见、tmp 可写与配额、超时击杀、输出截断、
退出码、内存限制；真实探针与 conformance：五能力 verified、
cgroup/seccomp 不声明、effective backend 可被 10.1 选中、9 例
passed 证据齐全、5 例 skipped、skipped 阻断等级声明而能力子集
可 releasable、release inputs 计数 14/9/0/5。
