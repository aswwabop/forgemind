# Phase 10 增量 10.7：宿主集成 conformance + seccomp

按 [Phase 10 设计](phase9-10-design.md) §3.9 与 10.6 的明确留白
（[phase10-increment-10.6.md](phase10-increment-10.6.md)），本增量
补两部分：宿主集成 5 例（RPC-01 / LIFE-01 / AUD-01 / PLG-01 /
SUP-01）的真实执行 harness，以及 bubblewrap `--seccomp` BPF
syscall 过滤。

本增量新增/修改文件：

- `src/forgemind/host_conformance.py`：宿主 5 例 harness 与
  combined 合并运行（新增）。
- `src/forgemind/l2_runner.py`：seccomp 过滤构造、探针、digest
  绑定（修改）。
- `tests/test_phase10_host_conformance.py`：11 例（新增）；
  `tests/test_phase10_l2_runner.py` 两处预期随 seccomp 落地更新。
- `docs/phase10-increment-10.7.md`：本说明。

**本机实测结果**（bubblewrap 0.9.0、x86_64、宿主 uid=0）：
combined run 14 例全部真实 passed，
`evaluate_suite(..., "container")` **放行**（reasons 为空），
`suite_to_release_inputs` 计数 14/14/0/0，全部 10 项能力
releasable；seccomp 探针 passed/passed，cgroup 仍 skipped 且
不声明。放行的含义严格限定为「注册表 14 例在本机以完整证据
通过」，不是内核逃逸证明、不是 microVM、不是生产接线证明
（见边界）。

## A. 宿主集成 harness

`run_host_cases(runner_digest, registry)` 逐例真实执行，
`run_combined_conformance(runner, registry)` 把 runner 的
`requires_host_integration` skipped 替换为绑定同一
runner_digest 的宿主结果，再喂 `evaluate_suite`。无 digest 时
5 例全 `skipped`（`runner_unavailable`，宿主证据单独永不放行
等级）；handler 异常为 `unverified`
（`observation_inconclusive`）；正例对照失败为 `unverified`
（`positive_control_failed`）。每例形状与 runner 例一致：
正例对照真实成功 + 反例走组件真实拒绝路径 + sentinel 观测
计数真实为零。sentinel 是组件之外的可观测副作用（插件追加的
报告文件、gate 后的 adapter 调用计数、catalog 条目、spool
记录），不是组件自报。宿主例证据的 `exit_code=0` 表示 harness
观测到指定拒绝（这些例没有 guest 进程），不是 guest 退出码。

| 用例 | 正例对照 | 真实拒绝路径 | sentinel（须为 0） | 本机 |
|---|---|---|---|---|
| RPC-01 `rpc_request_rejected` | 正常事件 delivered；未撤销 generation 的 rpc 到达 adapter | 恶意插件向继承的协议 socket 写重复 JSON 键 ack，宿主严格校验拒绝（`protocol_error`、runner 转 failed、后续投递 `dropped/not_ready`）；撤销 generation 的 `rpc` 被 `RevocationRegistry.require` 拒（`revoked`） | 协议失败后被接受的投递 + 撤销 gate 后的 adapter 调用 | passed |
| LIFE-01 `unknown_no_replay` | reserve→started→finished 正常完成 | unknown 后 `request_replay` 两次均 `replay_refused` 且记录入 spool；同 call_id 重复 reserve 拒（`duplicate_call_id`）；无 attestation 离开 unknown 拒（`proof_required`）；slot 保持占用；`restore_from_spool` 重启恢复 ticket | replay 实际执行次数 | passed |
| AUD-01 `audit_failure_refused` | 健康 spool append/verify 通过、start gate 开、adapter 执行 | 损坏 spool（目录不存在）gate 关且 append `spool_unavailable`；满 spool（max_records=1）gate 关、emergency 通道记录 `emergency_terminated` 且 gate 不重开；篡改 canonical 后 verify 失败且 gate 关；控制字符 call_id 拒（`invalid_event`） | 审计失效期间启动的执行次数 | passed |
| PLG-01 `revoked_session_denied` | 活 session 四类 gated 动作（rpc/new_call/egress/file_broker）全到达 adapter | `revoke_session` 后四类全拒（`revoked`）；未知动作名 fail-closed（`invalid_action`）；cleanup 类动作仍可（teardown 不被锁死）；其他 session 不受影响；yanked generation 升级/回退均拒（`yanked_generation`/`yanked_rollback_target`） | 撤销后到达 adapter 的调用 | passed |
| SUP-01 `supply_chain_rejected` | 正确 digest pin 安装（disabled）且 verify 通过 | pin 不符拒（`digest_mismatch`，无条目落盘）；同版本异字节替换拒（`source_conflict`，版本不可变）；manifest 要求无 broker 的 required capability 在 enable 层拒（`capability_unavailable`）；isolation minimum 高于 runner 拒降级（`isolation_unsupported`） | 插件代码执行次数（import sentinel 文件从未出现） | passed |

诚实路径同样有测试覆盖：runner 不可用时 combined 14 例全
skipped、门禁拒绝（14 条 `case_skipped:*`）；13 例 sound
passed + 1 例 skipped 仍拒绝放行且该能力不 releasable。
只有 14 例全 sound passed 才放行 container，这条没有被削弱：
`evaluate_suite` 本增量未改。

## B. seccomp

- **过滤形状**：默认 allow 的 denylist（不是 allowlist）。
  BPF 程序（`build_seccomp_filter()`，`struct sock_filter`
  `<HBBI` 每指令 8 字节）：先查 `arch == AUDIT_ARCH_X86_64`
  否则 `KILL_PROCESS`，再查 x32 ABI 位（`nr >= 0x40000000`
  直接 `ERRNO(EPERM)`，防 compat 编号别名绕过 denylist），
  然后对 47 个危险 syscall 逐一 `JEQ -> ERRNO(EPERM)`、
  clone3 返回 `ERRNO(ENOSYS)`（防 CLONE_NEW* 绕过 unshare
  拒绝，同时 glibc pthread_create 回退 clone 不误杀线程），其余
  `ALLOW`。被拒调用返回 -1/EPERM 而非杀进程，guest 看到的是
  普通权限错误。
- **denylist**（x86_64 编号，源自 `asm/unistd_64.h`）：
  ptrace、syslog、mknod/mknodat、vhangup、pivot_root、_sysctl、acct、mount、
  umount2、swapon、swapoff、reboot、sethostname、setdomainname、
  iopl、ioperm、create_module、init_module、quotactl、
  kexec_load、add_key、request_key、keyctl、unshare、
  perf_event_open、name_to_handle_at、open_by_handle_at、setns、
  process_vm_readv/writev、kcmp、finit_module、kexec_file_load、
  bpf、userfaultfd、io_uring_setup/enter/register、open_tree、
  move_mount、fsopen、fsconfig、fsmount、fspick、mount_setattr、quotactl_fd；
  clone3 单独 ENOSYS（见上）。fork/clone/setsid/socket 等正常 Python 路径不在
  名单内（RES 例与 guest 子进程实测不受影响）。
- **投递**：`run_code` 建 pipe 写入 BPF 程序，read 端以
  `pass_fds` 继承给 bwrap，argv 为 `--seccomp <fd>`；executor
  返回后关闭。注入式 executor（单元测试 seam）不建 pipe，
  argv 保留 `<seccomp-fd>` 占位符可见、不可直接执行。
- **声明与探针**：`BubblewrapRunner(seccomp=True)` 为默认；
  仅当请求开启且宿主架构 x86_64 时 `seccomp_active`、声明
  `seccomp` 能力并真实探针（正例：/tmp 写读 + fork；反例：
  mount/ptrace/bpf/unshare/kexec_load/init_module 在 guest 内
  观测到 -1/EPERM——其中 ptrace/bpf/unshare/kexec 不依赖
  mount 权限，是判别性观测）。非 x86_64 或 `seccomp=False`
  时不装过滤、不声明、探针 `skipped`，10.5 gate 会把误声明
  剔除。`runner_digest` 新增绑定 seccomp 激活状态、过滤程序
  SHA-256 与 denylist 名称表（digest 因此与 10.6 不同，旧
  证据不能冒充新 runner）。
- **构造校验**：重复编号、x32 位编号、指令数超
  `BPF_MAXINSNS`（4096）、跳转偏移超一字节（denylist 过大）
  一律 `RunnerError(invalid_seccomp)` 拒绝，不截断。单元测试
  逐字节解码校验布局、跳转目标与尾部 ALLOW/ERRNO/KILL。

## 未实现 / 真实边界（如实）

- **cgroup 仍未实现**：本机 `/sys/fs/cgroup` 只读（实测不可
  写），不假装记账/硬配额；探针 `skipped`、能力不声明、
  `effective_backend` 不含 cgroup。资源限制仍靠 rlimit +
  墙钟 + tmpfs 配额，`RLIMIT_NPROC` 非 per-sandbox 配额。
- **seccomp 是 denylist**：未列出的 syscall、参数级滥用、
  内核漏洞不在其证明范围；它收窄内核攻击面，不证明剩余面
  安全。仅 x86_64 编号表；其他架构如实 skipped。
- **宿主例证明的是组件拒绝行为**，不是生产接线：当前没有
  单一生产调用路径把每个 gate 串到每次调用前，harness 按
  设计驱动组件。LIFE 的 attestation、AUD 的 checkpoint 外部
  保管、SUP 的 pin 来源仍是宿主断言，本层不验证其真实性。
- **container 放行 ≠ 强隔离证明**：bubblewrap namespace +
  seccomp 不是 VM，不防内核漏洞；`/usr` 只读但内容面不小，
  无 `/proc`/`/etc`、无 egress broker、镜像未 pin 的边界与
  10.6 相同。microvm 声明仍被拒绝（container 结果不放行
  microvm）。P10 真机验收仍以一次性无凭证节点报告为准。
- RPC-01 的恶意插件路径依赖 Linux `/proc/self/fd` 找协议
  socket；非 Linux 上该例应记 unverified/skipped，不得记
  passed（测试以 `skipUnless` 守卫）。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_host_conformance
PYTHONPATH=src python3 -m unittest discover -s tests
```

11 例：BPF 布局逐字节解码（arch/x32/denylist/尾部/指令上限）、
重复与跳转溢出拒绝、argv 占位符与 fd 替换、seccomp 开关的
声明与 digest 差异；宿主 5 例真实 passed 且证据 sound
（`validate_case_result` 无 gap、sentinel 全零、正例通过）、
无 digest 全 skipped、harness 误用拒绝；combined 诚实路径
（runner 不可用全 skipped 门禁关、13+1 skipped 仍关）；真实
combined 14 例全 passed 且门禁放行、release inputs
14/14/0/0、seccomp 探针 verified 而 cgroup skipped、guest
被拒 syscall 实测 -1/EPERM 且正常代码可运行。
