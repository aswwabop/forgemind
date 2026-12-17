# Phase 10 增量 10.11：门禁重验缓存 + 示例插件 container 支持

关闭 10.9 的两条留白：每调用门禁重验成本（约 7 ms/投递）与示例
`terminal_counter` manifest 只声明 subprocess；另把 cgroup
未实现的显式化补齐到 manifest 侧。不改变任何准入语义：门禁失败
仍以固定码拒绝、绝不降级、过期即停、撤销即时生效。

本增量修改文件：

- `src/forgemind/plugin_container.py`：单条目门禁放行缓存
  （`_gate_now`/`_gate_cache_key`/`_clear_gate_cache`，撤销时清缓存）。
- `examples/terminal_counter_plugin/forgemind-plugin.json`：
  supported 增加 `container`（minimum 保持 `subprocess`，resources
  本已与默认 runner limits 对齐，未改）。
- `examples/terminal_counter_plugin/README.md`、`docs/sandbox.md`、
  `docs/roadmap.md`、`docs/phase10-increment-10.9.md`：说明与指针。
- `tests/test_phase10_plugin_container.py`：新增 14 例（31 → 45）。
- `docs/phase10-increment-10.11.md`：本说明。

## A. 门禁每调用重验缓存（只缓存不可变放行结论）

此前每次准入（enqueue 快速检查 + worker RPC 前最终检查，每投递
两次）都全量重跑 `evaluate_gate` + `select_untrusted_backend`
（后者内部再验一次），即每投递约四次报告 digest 重算与 suite
evaluation 重算。缓存设计刻意保守：

- **只存**：runner 实例内单条目 `(key, deadline, report, decision)`，
  且只存**放行**结论。拒绝从不缓存（新证据/恢复后的 digest 不被
  旧拒绝掩盖），且任何拒绝都清掉已有条目。
- **key 绑定全部不可变输入**：evidence 报告 digest、level、
  runner_digest（报告内与当前 runner 现算各一）、suite_digest、
  host_id_hash（报告内与期望/现算主机哈希各一）、
  declared_capabilities（报告内与当前 runner 各一）、
  created_at_epoch、cases/probes/evaluation 全值（冻结 dataclass
  元组哈希/比较便宜，原地篡改内容即 miss 后由全量门禁报
  tamper）、bubblewrap limits 全字段、
  manifest resources 全字段、isolation minimum/supported、
  host_minimum、max_age、registry（id+digest）。任一变化即 miss
  全量重验。evidence 在构造时固定为冻结的 `ConformanceReport`
  （`ConformanceRun` 在构造时已转换），所以 key 字段即证据身份。
- **过期语义不变**：每次调用先查墙钟。`now >= created+max_age+1`
  （与门禁整数 age 比较一致的第一个拒绝时刻）或早于未来偏差窗
  口时，先清缓存再走全量门禁以固定码 `report_expired`/
  `report_from_future` 拒绝。缓存 deadline 取
  `min(计算时刻+30s, created+max_age+1)`，命中绝不越过报告过期。
- **撤销不进缓存**：`_admission_refusal` 每调用先查
  `RevocationRegistry`/本地撤销，再碰缓存；`revoke()` 同时清缓存。
- **线程安全**：专用 leaf lock 只护条目读写，从不在持锁时调用
  门禁/时钟/撤销表；不复用生命周期 condition，避免持锁重算拖住
  worker 状态迁移与 teardown 的锁序风险。并发 miss 可重复计算，
  结论一致，不串话。
- **异常 fail-closed**：key 构建/时钟/字段类型任何异常都清缓存并
  走全量门禁，绝不凭缓存放行。

### 实测（fake seam 微基准）

口径：参考机 Linux x86_64、4 vCPU VM、Python 3.12；复用
`tests/test_phase10_plugin_container.py` 的 stub digest + fake
spawn seam（guest bootstrap 在宿主跑，**不是 container 证据**，
只测门禁重验成本）；每项 5 轮取中位数，admission 每轮 200 次、
deliver 每轮 100 次（deliver 含 enqueue+worker 两次准入与 RPC）。

| 项 | 优化前 | 优化后 |
|---|---|---|
| `_admission_refusal()` 一次 | 3.72 / 3.85 ms（两轮） | 0.014 ms（stub digest key）；约 0.09 ms（真实 `runner_digest()` 进 key） |
| `deliver()` 一投递 | 8.51 / 8.13 ms（两轮） | 0.12 ms（stub key）；0.35 ms（真实 digest key） |
| 真实 `runner_digest()` 本身 | 0.075–0.079 ms | 同左（key 现算的成本下限） |
| `host_identity_hash()` | 0.018–0.020 ms | 同左（仅期望哈希未给时进 key） |

即真实 key 口径下准入约降 42 倍、投递约降 24 倍，剩余成本主要是
key 里的真实 runner digest 现算与 RPC 本身。构造与 `start` 的
首次准入仍全量重验（缓存从首次放行后生效），不预热。

## B. 示例插件 container 支持（10.9 发布决策，本增量执行）

`examples/terminal_counter_plugin/forgemind-plugin.json` 的
isolation 改为 minimum=`subprocess`、supported=
`["subprocess", "container"]`。resources（256 MiB / 2 cpu-s /
16 pids / 64 MiB disk / 5 wall-s / 65536 output）本已与默认
`SandboxLimits` 逐项相等，满足 10.9 的 `limits_mismatch` 对齐
规则，未改动。默认路由不变（subprocess 可信路径）；宿主以
`open_plugin_runner(..., host_minimum="container",
bubblewrap_runner=..., evidence=...)` 要求时升级进 gated
bubblewrap guest，门禁失败拒绝不降级。manifest 形状/校验允许
此声明，无需最小改动之外的调整。README 已补 container 用法与
边界（bubblewrap 隔离，非 container 安全保证）。

## C. cgroup 显式化

现状核实：探针 `skipped`、能力不声明、文档明示（10.6–10.9）。
profile 侧要求 cgroup 已 fail-closed
（`select_untrusted_backend(required_capabilities={"cgroup"})` →
`capability_unavailable`，`tests/test_phase10_wiring.py`）；探针
skipped/未声明已有
`tests/test_phase10_l2_runner.py` 与
`tests/test_phase10_host_conformance.py` 覆盖。本增量只补
manifest 侧：manifest 能力词表不含 `cgroup`，required/requested
写它在解析期即拒绝；宿主 grant `cgroup` 以
`capability_not_declared` 拒绝；且断言默认 runner
declared_capabilities 不含 cgroup。不重复造已有覆盖。

## 未实现 / 真实边界（如实）

- 缓存不改变信任模型：key 绑定字段全值（含 cases/probes/
  evaluation），字段被改即 miss 重验，存储前还复核 key 未在
  门禁计算期间变化；同进程宿主代码的其余权限（如直接调
  `spawn_plugin`）与 10.9 明示一致。30 秒 TTL 是纵深上限，
  不是新鲜度来源——新鲜度仍由每调用墙钟与报告过期边界决定。
  撤销与在途调用的竞态窗口与 10.9 相同、未被缓存放大：
  enqueue 准入后撤销，worker 在 RPC 前仍复查撤销并拒绝，
  teardown 击杀会话。
- 首次准入（构造/`start`）仍全量重验；高频路径的剩余成本是
  key 现算的真实 runner digest（约 0.08 ms/准入），再优化需缓存
  runner 身份本身，本增量不做（身份变化必须即时 miss）。
- cgroup 仍未实现、microVM 仍未放行、seccomp 仍是 denylist、
  `report_digest` 仍不是签名——10.6–10.10 边界全部不变。示例进
  container 是 bubblewrap 隔离，不是 container 安全保证。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_plugin_container
PYTHONPATH=src python3 -m unittest discover -s tests
```

新增 14 例：缓存命中不重算（计数 seam 包 evaluate/select，含
health/drain）、TTL 过后重算仍放行、会话中途过期拒绝并清缓存
（10.9 回归）、evidence 更换 miss 且过期证据不被旧放行掩盖、
runner digest 变化 miss 并以 `runner_digest_mismatch` 拒绝、
case 内容原地篡改 miss 并以 `report_tampered` 拒绝、
拒绝不缓存（digest 恢复后重新放行）、撤销在暖缓存下即时生效
且无需门禁重算、8 线程×10 并发投递全 delivered 且全命中；
示例 manifest 形状/resources 对齐、subprocess 路径回归、真实
bwrap 下 combined conformance 真证据 + `host_minimum=container`
执行三类终态事件（无 bwrap skip）；cgroup manifest 解析拒绝、
grant 拒绝、未声明断言。
