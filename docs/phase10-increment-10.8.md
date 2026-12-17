# Phase 10 增量 10.8：生产接线（conformance 门禁 → 后端选择/执行）

10.7 的明确留白是「没有单一生产调用路径把每个 gate 串到每次
调用前」。本增量补这条路径：combined conformance 的结果落成
digest 绑定的持久化报告，后端选择与代码执行都必须先过这道
门禁，过不了就 fail-closed 拒绝，绝不静默降级到
`LocalSandbox` 执行不可信代码。

本增量新增/修改文件：

- `src/forgemind/conformance_gate.py`：报告、持久化、校验、
  后端选择接线、执行 provider 与单 provider 路由（新增）。
- `src/forgemind/cli.py`：`forgemind conformance run/report/verify`
  子命令（修改；原任务/serve 路径不变）。
- `tests/test_phase10_wiring.py`：36 例（新增）。
- `docs/phase10-increment-10.8.md`：本说明；`docs/sandbox.md`
  增加接线入口指针。

`sandbox.py`（`SandboxRouter`/`LocalSandbox`/默认 provider）、
`sandbox_policy.py`（`select_backend`）、`plugin_runner.py`
均未修改：可信代码路径保持原行为，插件仍是 subprocess-only。

## A. 后端选择接线

`select_untrusted_backend(runner, evidence, ...)` 是不可信代码
选择 container 后端的唯一生产入口。`evidence` 三种形态：
持久化 `ConformanceReport`（通常 `load_report` 读入）、刚跑完
的 combined `ConformanceRun`、或 `None`。流程固定：

1. 目标等级检查：host/plugin minimum 高于 `container` 直接
   `level_not_released`（container 证据不放行 microVM）。
2. 门禁校验（见 B）：任一绑定不符即抛
   `ConformanceGateError`，`code` 为固定原因码，`reasons`
   为全部原因（主因在前）。`None` 证据为
   `conformance_report_missing`。
3. 只有门禁放行，才把单个 gated `BackendCapability`
   （name=`bubblewrap`、level=`container`、能力为报告探针
   验证过的 effective 集合）交给既有 `select_backend`，
   等级/supported 集/required capability 规则照旧生效
   （如要求 `cgroup` 仍 `capability_unavailable` 拒绝）。

候选列表里永远没有更弱的后端：拒绝是唯一替代结果，不存在
「container 不行就用 local/subprocess」的路径。

执行接线：`BubblewrapSandboxProvider` 把 runner 适配到
`SandboxProvider` 协议，构造时先验门禁（fail fast），每次
`run` 再按当前时钟重验（报告过期后执行立即停，不 grandfather）。
`available()` 恒为 True 是刻意的：它是被指定的不可信后端，
返回 False 会诱使 `SandboxRouter` 的「首个可用」语义落到更弱
provider；门禁拒绝改从 `run` 以固定原因码抛出。
`build_untrusted_router(runner, evidence, budget_seconds=...)`
只装这一个 provider，路由层无处可降级。执行 timeout 必须
等于 `runner.limits.wall_seconds`（runner digest 绑定 limits，
用证据未覆盖的 limits 执行以 `limits_mismatch` 拒绝）；
`budget_seconds` 必须宿主显式给出（router 按 timeout 全额预留）。

## B. 报告持久化与校验

报告 JSON（schema v1）字段：`level`、`runner_digest`、
`suite_digest`、`host_id_hash`（machine-id 或 hostname 的
SHA-256，原始标识不落盘）、`created_at_epoch` + `created_at`
（ISO，两者必须一致）、`declared_capabilities`、14 例结果
（含证据）、探针、存储的 evaluation、以及覆盖其余全部字段
canonical JSON 的 `report_digest`。

写入原子化：目标同目录建临时文件（0600）→ fsync → `os.replace`
→ 目录 fsync；失败删临时文件、不留半成品。加载只读且严格：
拒绝 symlink/非普通文件、他人所有、group/world 可访问
（`report_permissions`）、超 1 MiB、非法 UTF-8/JSON、重复键、
未知/缺失键、类型或形状偏差（`report_invalid`）；文件不存在
为 `report_missing`。

`verify_report` 不信任任何存储值，逐项重算重验：

| 检查 | 拒绝原因码 |
|---|---|
| `report_digest` 与重算不符（改任一字段未重算 digest） | `report_tampered` |
| level 不是 `container`（含 microvm 报告） | `level_not_released` |
| 当前 runner 不可用 / digest 与报告不符 | `runner_unavailable` / `runner_digest_mismatch` |
| suite digest 与当前注册表不符 | `suite_digest_mismatch` |
| 主机标识哈希不符（跨主机复用） | `host_mismatch` |
| 超出新鲜度窗口 / 创建时间超前过多 | `report_expired` / `report_from_future` |
| 声明能力与当前 runner 不符 | `declared_capabilities_mismatch` |
| 探针未验证/重复/绑定异 runner | `capability_not_verified[:能力:原因]` |
| 重算 evaluation 与存储不一致（改后重算 digest 的内部矛盾编辑） | `report_tampered` |
| 14 例未全 sound passed | `conformance_not_passed` + evaluate_suite 原因 |

新鲜度策略：默认最大年龄 24 小时（可调 60 秒–7 天），年龄
恰等于窗口仍放行、多 1 秒拒绝；创建时间允许超前 300 秒
（时钟偏移容忍），更多拒绝。过期不自动续期，须重跑
`conformance run`。

## C. CLI

```sh
forgemind conformance run    [--report PATH] [--max-age-seconds N]
forgemind conformance report --report PATH
forgemind conformance verify --report PATH [--max-age-seconds N]
```

- `run`：真实执行 combined（runner 9 例 + 宿主 5 例），写
  报告（默认 `forgemind-conformance.json`，0600），输出 JSON
  门禁判定。门禁拒绝时报告照样落盘——拒绝本身也是证据。
- `report`：只读打印存储摘要（`stored_evaluation_allowed`
  明示是存储值，不作门禁判定）。
- `verify`：只读，按当前 runner digest/声明能力/主机/新鲜度
  重验并输出判定。
- 退出码：`0` 放行（report 为可读），`1` 门禁拒绝（未全过、
  过期、篡改、digest/主机不符），`2` 操作错误（报告缺失/
  畸形/权限不对、写失败、参数错误）。

## 未实现 / 真实边界（如实）

- **`report_digest` 不是签名**：无密钥 SHA-256 只能发现
  「改了字段没重算 digest」与内部矛盾的编辑；能写报告文件
  且满足 owner/权限检查的人可以伪造自洽报告。信任边界是
  报告文件 owner 与所在目录，与此前各层「宿主断言」一致；
  本层不发明密钥管理。需要抗文件写者的部署应把报告目录
  放在不可信代码够不到的权限域，或后续引入签名。
- **新鲜度是墙钟策略**：时钟回拨可延长窗口，主机标识哈希
  是防误用标识不是主机证明（克隆镜像共享 machine-id）。
  它界定「证据多旧可用」，不证明主机此刻仍如报告所述。
- **cgroup 仍未实现**：探针 `skipped`、能力不声明、要求
  cgroup 的选择被拒；资源限制仍靠 rlimit + 墙钟 + tmpfs
  配额。**microVM 仍未放行**：minimum 或报告 level 为
  microvm 一律 `level_not_released`。
- **插件未进 container**：`plugin_runner` 仍 subprocess-only，
  manifest isolation minimum 为 `container` 的插件照旧
  `isolation_unsupported` 拒绝（不降级）。本接线门禁的是
  Python 代码执行路径（选择 + router），不是插件执行。
- 宿主仍可绕过本模块、手工构造 `BackendCapability` 或直接
  调 `runner.run_code`——那是宿主代码的权限，本层保证的是
  提供的生产路径 fail-closed，不是防宿主自己。
- container 放行含义与 10.7 相同：「14 例在本机以完整证据
  通过」，不是内核逃逸证明；seccomp denylist、`/usr` 只读
  面、无 egress broker 等边界不变。P10 真机验收仍以一次性
  无凭证节点报告为准。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_wiring
PYTHONPATH=src python3 -m unittest discover -s tests
```

36 例：门禁放行可选（能力为 effective 集、无 cgroup）、
无证据/未全过/runner 与 suite digest 不符/主机不符/声明
能力不符/探针失败/microVM minimum 与报告各以固定码拒绝、
新鲜度与未来偏移边界（恰等放行、多 1 秒拒绝）、存储
evaluation 与重算不符判篡改；报告往返 0600、原子替换无
残留、改字段/改时间戳判篡改、缺失/畸形/重复键/未知键/
symlink/宽松权限拒绝；provider 执行、router 只走 gated
provider、构造后过期拒绝且即使误组 local spy 也不降级、
timeout 与 digest 绑定 limits 不符拒绝、失败/超时映射、
可信路径（默认 provider 仍 e2b/daytona、LocalSandbox 照常）
不变；CLI verify/report 退出码与输出、过期与篡改 exit 1、
缺失 exit 2、无 bwrap 时 run exit 1 且报告落盘、真实
combined CLI run 14/14 放行 → verify exit 0 → 持久化报告
门禁选择并真实执行 `print(6*7)` 得 `42`（无 bwrap 时真实
例 skip，单元例用注入 fake 报告）。
