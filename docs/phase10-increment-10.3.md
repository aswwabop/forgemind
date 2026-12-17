# Phase 10 增量 10.3：失败与审计契约（P10-C 契约部分）

按 [Phase 10 设计](phase9-10-design.md) §3.6–§3.8、§3.10 的
P10-C，本增量实现失败与审计的**契约层**：持久审计 spool、启动
门禁、watchdog lease 纯逻辑、unknown 对账、权限撤销注册表。
设计 P10-C 验收还要求在真实 runner 上注入 LIFE/AUD/RPC 故障点；
本增量没有 runner，**P10-C 验收未完成**，不得据此宣称外部执行
次数 ≤1 已在真实环境成立。

本增量新增文件：

- `src/forgemind/audit_spool.py`：契约实现，纯标准库。
- `tests/test_phase10_audit.py`：unittest 正反例、重开持久性、
  篡改/截断检出、并发 append、故障注入。
- `docs/phase10-increment-10.3.md`：本说明。

**本层不执行代码、不终止进程、不证明隔离。** watchdog 的
`terminate`/`quarantine` 只是给未来 runner 的决策；spool 是本地
sqlite 文件，能写该文件的进程就能改它（见下「信任边界」）。
与 plugin runner、`sandbox.py`、账本的整合属 P10-D；本层只通过
纯逻辑接口与 `ReservationLedger` 衔接，未接线到任何执行路径。

## 持久审计 spool

- `AuditSpool(path, max_records=1_000_000, emergency_path=None)`：
  sqlite 存储，WAL + `synchronous=FULL` + busy timeout；append 在
  `BEGIN IMMEDIATE` 事务内分配连续 `seq` 并提交，提交成功才算
  已审计。`FULL` 不是绝对持久保证：文件系统/硬件掉电行为仍
  影响结果，部署需自行验证恢复行为。
- hash chain：每条含 `prev_hash` 与自身 `record_hash`，
  `record_hash = sha256(prev_hash + "\n" + canonical)`，canonical
  为版本化（`v=1`）排序键紧凑 JSON，覆盖全部字段。`verify()`
  重算全链并检查 seq 连续、prev 衔接、canonical 可往返解析
  （语义字段校验），改行、删中间行都会被检出。
- checkpoint 与截断：`checkpoint()` 返回最高 `seq` + hash，
  **调用方必须把副本存到 spool 之外**。删尾行后内部链仍自洽，
  只有 `verify(expected_checkpoint)` 能检出截断；能同时改 spool
  与 checkpoint 副本者可伪造自洽链，checkpoint 本身被回滚也
  无法检出。宿主 root 不在防护范围内（设计 §3.7）。
- 有界字段：`SpoolEvent` 无自由文本字段——不存在 code、
  stdout/stderr、URL、密钥、原始异常的承载位置；`event` 只能取
  固定枚举 `SPOOL_EVENT_CODES`（含 10.1 的 reason codes 与
  `emergency_terminated`/`replay_refused`/`revoked`/
  `watchdog_*`/`reconciled_*`/`still_unknown`/`escalated`）；
  ID 拒绝控制字符/空白/超长，digest 必须 64 位小写 hex，
  bool 不算 int。`append_audit(AuditRecord)` 桥接 10.1 记录。
- 重复语义（明确）：同一 `(call_id, event)` 且 canonical 逐字节
  相同 → 幂等，返回已存记录不写新行；字段不同 →
  `duplicate_conflict` 拒绝且不写。数据库 `UNIQUE(call_id,
  event)` 兜底并发。
- 重开持久性：关闭后重开同一路径，记录与 call_id 不丢失，
  `verify()` 通过；`UnknownRegistry.restore_from_spool` 可据此
  重建未对账的 unknown ticket（不自动重放任何东西）。

## 启动门禁与紧急通道

- `can_start_new_job()` fail-closed：spool 无法打开/创建（只读
  目录、父路径不可写、文件损坏）、已满（`max_records`）、写入
  失败或链校验失败时一律为 False——日志故障后新 guest 启动数
  为 0 是调用方遵守本门禁的结果，本层不启动任何 guest。
  注意门禁检查与后续预留/启动不是原子操作，整合层（P10-D）
  须在启动事务内复检，本层不冒充原子性。
- 构造不因存储问题抛错：坏 spool 以 broken 状态返回，
  `append` 拒绝、`can_start_new_job()` 为 False；参数非法仍抛错。
- 紧急通道：构造时预创建独立 emergency sqlite 文件（默认
  `<path>.emergency`），`append_emergency` 只接受终止类代码
  （`emergency_terminated`/`terminated`/`watchdog_*`），主 spool
  满/损坏时仍可写紧急终止记录，且**永不**使门禁变绿、不能当
  通用审计旁路。边界：预创建只预留文件与 schema，不预留磁盘
  块；同一文件系统全满或 emergency 文件本身损坏时紧急写入仍
  可失败，此时调用方仍须执行终止（设计 §3.8：不能因审计故障
  放弃终止危险执行域），只是失去该条记录。

## Watchdog lease 纯逻辑

- `Lease` 绑定 call_id、monotonic deadline、心跳超时、签发时
  配对的 monotonic/wall 读数与 skew 容差（默认 5 秒）；本层
  不读时钟，全部时间由宿主传入。
- `evaluate_lease(...)` 决策：正常 → `continue`；deadline 到期
  或 controller 心跳丢失 → `terminate`（runner 应清理整个
  执行域）；job 已 `unknown` 时改为 `quarantine`（保留 slot
  待对账，不凭猜测释放）。
- 时钟异常 fail-closed：wall 与 monotonic 推算值偏差超容差
  （回拨或跳变）、monotonic 小于签发值、心跳时间在未来、
  非有限输入 → `quarantine`。边界：monotonic 跨重启重置、
  wall 本身不可信，本逻辑只能检出不一致，不能建立可信时间；
  持久化 deadline 跨重启的语义属整合层。

## Unknown 对账

- `UnknownRegistry.register(call_id, ticket_id=..., ledger=...)`：
  登记 ticket；给账本时要求账本状态确为 `unknown`（slot 与
  内存继续占用，超时不释放）。同 call_id 重复登记同 ticket
  幂等、不同 ticket 拒绝。
- 对账结论枚举：`terminated_attested` → 账本
  `unknown → finished`（释放 slot、保留 charge 语义）；
  `no_side_effect` → `unknown → released`；`still_unknown` →
  ticket 与 slot 保留、尝试计数 +1。attestation 是受信宿主
  断言，本层只记录不验真；谁有权断言、证据新鲜度与 job 绑定
  由宿主对账流程负责，伪造/过期断言不在本层防护内。
- 禁止自动重放：`request_replay` 一律拒绝（`replay_refused`）
  并记录——首条拒绝写入 spool（受 `(call_id, event)` 唯一性
  约束，后续尝试只在内存计数，重启后计数丢失；如需逐次持久
  证据，整合层须另设尝试记录）。外部执行次数 ≤1 靠调用方
  永不重放 + 本拒绝共同成立，本层不执行任何东西。
- 人工对账超时：`check_escalations(now)` 把超
  `escalation_after_seconds`（默认 3600）的 open ticket 标记
  `escalated` 并返回新升级者；升级只是标记，不释放 slot、
  不授权重放、不终止任何东西，运维响应属宿主流程。

## 权限撤销注册表

- `RevocationRegistry`：`revoke_session` / `revoke_principal` /
  `revoke_generation`（别名 `yank_generation`，覆盖该 generation
  及更旧者；更新 generation 需宿主重新授权，本注册表只记录
  撤销、从不授予权限，generation 必须由宿主单调分配不复用）。
- `check`/`require` 按 action 类别区分：撤销后 `rpc`/
  `new_call`/`egress`/`file_broker` 拒绝；清理类 `cleanup`/
  `terminate`/`audit_read`/`reconcile` 仍允许（设计 §3.8：
  fail-closed 仍允许禁用/销毁/清理），但身份字段形状仍校验，
  不是匿名旁路；未知 action 一律拒绝。清理动作本身的授权
  范围（只能清理已授权对象）由整合层负责。
- 撤销不改写已完成审计：spool 记录与链校验不受影响（测试
  覆盖）。注册表为内存状态，重启丢失撤销记录——持久化与
  跨进程一致性属整合层，在此之前不得把本注册表当跨重启的
  撤销证明。

## 未实现 / 明确边界

- 无真实 runner/watchdog 进程：lease 决策不被任何执行路径
  强制，controller 退出后 runner 自行清理（设计 §3.8）未实现。
- spool 无签名、无独立保留域出口、无保留期限管理；checkpoint
  的外部保存由调用方负责，本层不上传任何东西。
- unknown ticket 与撤销注册表为内存状态（ticket 可由 spool
  重建，撤销不可）；跨进程 spool 并发 writer 未做压力验证，
  单进程多线程 append 已测。
- 设计 §3.9 对抗清单（LIFE/AUD/RPC 等）未在真实隔离环境
  运行；本增量测试是契约正反例，不是 sentinel 观测证据。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_audit
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：append 链与 checkpoint、重开持久性与 ticket 重建、
duplicate 幂等/冲突、有界字段与自由文本拒绝、篡改与删中间行
检出、截断仅靠外部 checkpoint 检出、32 线程并发 append seq
唯一、spool 满门禁关闭且 emergency 可写、损坏文件与不可写
位置 fail-closed、AuditRecord 桥接、watchdog continue/
deadline/心跳丢失/unknown quarantine、wall 回拨与跳变、
monotonic 异常、unknown 保留 slot 与三种对账结论、重放全拒
并记录、升级标记不释放、session/principal/generation 撤销、
yank 后新调用拒而清理允许、未知 action 拒绝、撤销不影响审计。
