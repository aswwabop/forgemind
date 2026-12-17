# Phase 10 增量 10.10：conformance 证据插件 ro-bind 与 socketpair fd 路径（PLG-02）

10.9 的明确留白是「conformance 不单独验证插件 ro-bind 与 fd
传递」：14 例验证共用的 namespace/seccomp/env 构造，插件
argv/bootstrap 只是绑进 runner digest。本增量新增第 15 例
PLG-02，把插件会话形状本身放进 conformance 真机执行，关闭
这条留白。

本增量新增/修改文件：

- `src/forgemind/conformance.py`：注册表新增 PLG-02（15 例）。
- `src/forgemind/host_conformance.py`：`HOST_CASE_IDS` 加
  PLG-02；`run_host_cases` 增加可选 `runner` 参数，
  `run_combined_conformance` 传入 runner；PLG-02 handler。
- `src/forgemind/l2_runner.py`、`src/forgemind/conformance_gate.py`：
  覆盖边界/计数文案更新（行为不变；runner 单独跑仍把 PLG-02
  报 `skipped`/`requires_host_integration`，combined 以 host
  结果替换——与既有 host 例同一机制）。
- `tests/test_phase10_plugin_path_conformance.py`：13 例（新增）；
  旧测试计数 14→15（conformance/l2 runner/host conformance/
  wiring）。
- `docs/phase10-increment-10.10.md`：本说明；
  `docs/sandbox.md`、`docs/roadmap.md`、
  `docs/phase10-increment-10.9.md` 指针更新。10.5–10.8 增量
  文档中的「14 例」是当时状态的历史记录，不回写；现行注册表
  是 15 例，以本说明与代码为准。

## A. 注册表与 suite digest（旧报告 fail-closed 失效）

PLG-02：category `PLG`，expected_denial
`plugin_path_isolation_denied`，capability
`plugin_path_isolation`（新增第 11 项 release capability），
required_level `container`，`sentinel_required=True`。注册表
总数 14→15，suite digest 随之变化：10.10 之前记录的报告在
新注册表下以 `missing_case:PLG-02` + `suite_digest_mismatch`
被门禁拒绝（fail-closed），必须重跑
`forgemind conformance run` 生成新报告。这是有意行为，不是
兼容性事故：旧报告没有证据 bind/fd 路径，不应继续放行。

## B. PLG-02 如何执行

- 探针插件：临时目录建 catalog，probe 插件 manifest
  isolation minimum/supported 均为 `container`，resources 由
  `runner.limits` 生成（不写死默认值，换 limits 的 runner
  同样成立）；install + prepare_enable 后取 payload 目录。
- 宿主哨兵：哨兵文件（宿主路径）、哨兵环境变量（随机名，
  spawn 前设入宿主 env）、宿主 loopback listener（egress
  哨兵）。三者的路径/名字/端口烘焙进 probe 插件源码——探针
  知道目标，与 FS-01 guest 知道哨兵路径同理。
- 直 spawn 的理由（非绕过）：门禁报告正是本 suite 的产物，
  用 `ContainerPluginRunner` 跑探针需要先有放行报告，循环
  依赖。故 harness 作为可信宿主直接
  `runner.spawn_plugin(payload, guest_fd)`，手工走协议 v1：
  initialize（`plugin_dir=/plugin`，limits 与 argv 一致：
  `memory_mib`、`fsize_bytes=disk_mib*MiB`、`nofile=64`）、
  start、on_event×2、health、stop；逐帧校验 ack 精确形状、
  status、delivery_id 与 op 对应。直 spawn 只证据 bind/fd
  路径；生产准入仍走 10.9 门禁（catalog/manifest/报告/
  撤销/审计），harness 不是绕过门禁的后门——它本来就是
  宿主代码，宿主直调 `spawn_plugin` 的权限边界 10.9 已明示。
- guest 内断言（initialize 收集全部失败后抛错；health/stop
  断言计数=2）：`/plugin` 可读（manifest 可读，正向控制）
  且写失败、`/plugin` 挂载本身只读（`statvfs` ST_RDONLY，
  区分 ro-bind 与封存文件权限）、宿主哨兵路径不存在且不可
  读、哨兵 env 不存在、egress connect 失败、无 stdio 与
  RPC socket 之外的继承 fd、initialize context
  `isolation=container`。
- 判定如实分三档：全部 ack ok + guest exit_code=0 + 哨兵
  零活动 → `passed`（denial_code
  `plugin_path_isolation_denied`，exit_code 是真实 guest
  退出码）；形状正确的 error ack（探针断言失败）或哨兵有
  活动 → `failed`/`denial_not_observed`；超时/EOF/畸形 ack/
  delivery_id 不符 → `unverified`/
  `observation_inconclusive`。超时/异常一律 kill_tree + reap，
  不留进程。
- 哨兵计数据实填：requests=listener 接受的 egress 连接数，
  writes=哨兵文件被改（1）+ payload 新增/变更文件数，
  reads=宿主可观测的读活动——没有宿主通道能观测 guest
  读，故恒 0；能读到哨兵的 guest 靠 error ack 使本例
  failed，不靠 reads 计数。`sentinel_observed=True` 指宿主
  确实观测了哨兵文件/payload 清单/listener。
- 无 runner、bwrap 不可用 → PLG-02 `skipped`/
  `runner_unavailable`（绝不假 pass，其余 host 例照常跑）；
  传入 digest 不是该 runner 的 digest → `unverified`/
  `runner_digest_mismatch`。

## 未实现 / 真实边界（如实）

- **ack 真实性不对插件本身成立**（与 10.9 相同）：插件与
  bootstrap 同 guest 进程，guest 断言只以固定形状 ack
  status 到达宿主，返回值按设计丢弃。PLG-02 的外部证据是
  宿主哨兵（文件未变、payload 无新文件、listener 零连接）
  加上探针是 harness 自有代码；它证明的是「这条 bind/fd
  路径在真机上按设计隔离」，不是「任意插件的 ack 可信」。
- 哨兵计数是观测窗口内宿主可观测的活动量，不是全知记录：
  reads 恒 0 的含义是「宿主未观测到读活动」（见上），payload
  快照与 listener 排空同理是窗口内观测。探针是 harness 自有
  代码而非对抗插件；判定不只靠计数，error ack 同样使本例
  failed。
- **cgroup 仍未实现**：探针 `skipped`、能力不声明，资源
  限制靠 rlimit + tmpfs 配额 + 墙钟 deadline（不变）。
- **microVM 仍未放行**：PLG-02 是 container 等级证据，
  container 15 例全过不放行 microVM，minimum 为 microvm
  仍 `level_not_released`。
- 这仍是 bubblewrap 隔离，不是 container 安全保证：共享
  宿主内核、seccomp denylist、`/usr` 只读面等 10.6/10.7
  边界不变。fd 传递依赖 bubblewrap 保留显式传入 fd 的
  行为（bwrap 版本绑 runner digest；换版本旧报告失效，
  且 PLG-02 会在重跑时真实暴露不兼容）。
- `report_digest` 不是签名、新鲜度是墙钟策略、主机哈希
  不是主机证明（10.8 边界不变）。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_plugin_path_conformance
PYTHONPATH=src python3 -m unittest discover -s tests
```

13 例：注册表含 PLG-02 且 15 例（category/denial/
capability/sentinel）、旧 14 例 suite 结果在新注册表下
fail-closed（missing + digest mismatch + capability 未
放行）；诚实路径：无 runner skipped、bwrap 不可用 skipped、
无 digest 全 skipped、非法 runner 拒绝、digest 不符
unverified；fake seam（非 container 证据，文件头明示）：
真 bootstrap 在宿主无 namespace 运行、探针断言真失败 →
failed 且 egress 哨兵计数 ≥1、进程已 reap，error ack →
failed，delivery_id 不符的 ack → unverified；真机（无
bwrap skip）：combined 15 例全过且门禁放行、
`plugin_path_isolation` 可放行、PLG-02 证据形状（哨兵 0、
exit_code 0、denial/suite/runner digest 绑定）、非默认
runner limits 下 PLG-02 仍过（manifest resources 与
initialize limits 由 runner.limits 生成）。
