# Phase 7 · 多智能体调度 / 任务图增强设计

状态：设计正文仍为提案；当前已实现范围以以下增量状态段为准。

增量 A 实施状态（2026-12-16，第 2 轮）：`core/models.py` 已增加冻结类型与配置 digest；`storage/sqlite.py::migrate` 已实现显式 v2 旁表原子迁移及严格 v1/v2 布局核验（包括 memory，拒绝缺项、多项、列顺序改变和非空 v0），`create_managed_graph` / `load_managed_graph` 已实现限额预检、原子建图、prompt/DAG 校验和冻结配置校验；`runtime/registry.py::FrozenRegistry` 与 `scheduler.py::Scheduler` 已接入持久 FIFO ticket、冻结专家恢复及只读 `inspect`；本轮修复 inspect 隐藏缺失 node_schedule 行、空结果触发 IndexError、重复/越界 ticket 未拒绝的问题，现明确报错且不读私有正文、不改排队状态。`FrozenRegistry.route` 固定返回建图时的 planned expert，不重新匹配 prompt；run/run_ready 拒绝 execution 与图模式或持久 policy 不一致。无待处理 WAL 的非法既有库在文件创建/WAL 设置前拒绝；存在待处理 WAL 时先只读校验，拒绝不 checkpoint 主库或改 WAL，但 SQLite 可能创建/更新 SHM，不能声称任意 WAL 状态下物理零写入；合法新库的 `_create_private_database` 会创建文件。本轮另补测 hot rollback journal 下非法版本的拒绝，主库/journal 字节均不变；只读 v1 migrate 拒绝，只读 v2 migrate 经布局核验后无操作。增量 A 另提供最小 DAG 执行；单请求量子见下段增量 B，poll()、strict_shared（显式拒绝）、租约/许可/预算账本、父摘要绑定和动态图编辑仍未实现。strict_shared=False 时非空 budget_scope/resource_policy_id/context_policy_id 仅记录，不启用相应策略；context_parents 仅预留给父摘要绑定，不限制依赖边。私有字节仅核算建图时 prompt 与 profiles，尚无运行期正文预留/记账；同图仍要求单进程、单仓库协调。增量 A 第 2 轮全套实测 379 tests，OK；Phase7 三文件共 70 tests。下文设计正文保持原提案结论，未列于本段的 API 不代表已实现。

增量 B 实施状态（2026-12-16，第 2 轮）：`scheduler.py::Scheduler._dispatch` / `muse/controller.py::MuseController._drive` 通过默认 False 的 keyword-only `single_request` 接入 managed 单请求量子，保留实例 `_drive` patch 接缝。在内建 `ExpertRuntime` / controller 路径中，一个 managed dispatch 至多发出一次 gateway 调用；worker / review 返回后让出量子，下一 review / summary / revision worker 重新取 FIFO 票据。此次修复波后先清票、再逐个续排的崩溃窗口：通过现有 `queue_nodes(clear=..., enqueue=..., consumed=True)` 将立即续排者的旧票退休、新票分配及新解锁子节点入队放入同一事务，重开连接不再将该批续排者按名称重新排序。未来 retry 的 ticket 已随 retry 转换清除，退休时保留 retry 等待原因。未修改存储 schema 或 task_events 契约。

正常波后 FIFO 顺序为：原有排队 ticket；同波非终态且无需等待的节点，保持原 wave/ticket 相对顺序；新解锁子节点，按名称打破同批平局；下一循环提升的到期 timer。这个顺序以波次屏障为边界，不按线程返回或父完成的墙钟先后分配票据；timer 按 `(wake_time, name)` 排序。零延迟 retry、revision、review、summary 都排队尾。`run_ready` drain 至终态或仅剩未来 timer，不 sleep；`run` 才等待 timer。

本地失败均提交 FAILED；RUNNING 恢复提交 ASSIGNED/retry 或 FAILED，恢复转换不增加 attempts。未发现内建 `_work` / `_review_draft` 返回非终态、retry_at=None 且状态/版本无进展的分支。deadline 保持增量 A 语义：CREATED 排队时尚无 deadline_at，首次 dispatch/assignment 才固定它；assignment 后的排队、阶段间等待和 retry 都消耗同一个 deadline，重启不重置。worker / review 累计 token 达到预算即失败；summary 只在超过预算时失败，精确等额且未超时仍可完成。unmanaged（execution=None）和 `MuseController.run` 保持整任务原调用路径、事件及返回。

恢复测试覆盖 worker 后、review 后、revision 后的波间重开连接：已完成阶段不重跑，未消费票据原样保留，新票不重复，next_ready_seq 不回退。阶段提交后、票据退休前的中断也有覆盖：保留未退休 dispatch 的旧 ticket，从持久阶段继续，再退休一次。阶段提交和票据退休仍非同一原子提交，因此该窗口不承诺每次已提交请求都对应独立新票；请求已发出但阶段结果未提交时也可能重发，尚无调用账本提供外部去重。

边界保持：自定义 `AgentRuntime.execute` 可以零次或多次调用 gateway；本增量只约束其 worker 阶段边界，测试明确演示自定义 runtime 的量子调用数可为 `[2, 1, 1]`，不宣称任意 runtime 单请求。仍未实现 poll()、strict_shared（继续显式拒绝）、租约/许可/共享预算账本、父摘要绑定或动态图；仍保留波次屏障和同图单进程、单仓库协调前提。慢请求仍会阻塞整波；非 GatewayError / 非取消的版本冲突向上传播，不能保证任意自定义运行时或替换 `_drive` 都有限推进。

本轮新增 16 个测试方法（含参数化子用例），指定 Phase7 三文件实测 92 tests，OK；全套 discover 实测 401 tests，OK；`git diff --check` 通过。执行均设置 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src`。

增量 B 第 2 轮返回路径审查（调用数限定内建 runtime；错误可发生在调用前或后）：

| 入口 / 返回分支 | 调用数与进展 | 代码证据 / 测试覆盖 |
| --- | --- | --- |
| CREATED | assignment 后进入一个 worker 阶段；本地失败也会提交终态 | `_drive`、`_work`；本地失败表及原单量子测试 |
| budget / scheduler deadline 入口 | 0，FAILED，清 retry | `_drive`、`_dispatch`；token 边界、expired_assignment |
| ASSIGNED：worker 前 deadline、attempt/revision 上限、RUNNING 提交后 deadline | 0，FAILED，不以原 ASSIGNED 无进展返回 | `_work`；zero_call_local_failures |
| ASSIGNED：GatewayError，含适配器构造响应失败 | 1，ASSIGNED + retry_at 或耗尽 FAILED；attempts 仅在进入 RUNNING 加一次 | `_work`、`_retry`；gateway_errors_and_invalid_replies |
| ASSIGNED：invalid result / 结果预算耗尽 / 正常 draft | 1，分别 FAILED / FAILED / SUBMITTED；自定义本地 result 可以为 0 | `_valid_result`、`_work`；invalid replies、custom runtime、token 边界 |
| RUNNING 中断 | 0，ASSIGNED + retry_at 或 FAILED；attempts 不变 | `_retry(interrupted=True)`；两项 running_recovery |
| SUBMITTED / REVIEWING：本地 deadline、自审拒绝 | 0，FAILED；SUBMITTED 先提交 REVIEWING | `_review_draft`、`_review`；本地失败及自审测试 |
| REVIEWING：gateway / invalid reply / 拒绝 / 累计预算 / revision 上限 | 1，FAILED；未知 verdict 也按拒绝处理 | `_review_draft`、`_review`；gateway_errors_and_invalid_replies、token 边界 |
| REVIEWING：批准 / revision | 1，SUMMARIZING / ASSIGNED + revisions 增加；无 retry_at 的 revision 仍有版本、状态及计数进展 | `_review_draft`；revision 队尾及恢复测试 |
| SUMMARIZING | 前置 deadline 失败 0；其余最多 1，gateway / invalid reply / 迟到 / 超预算均 FAILED，否则 COMPLETED | `_summarize`；本地失败、异常、token 边界 |
| 取消 / 非预期异常 / 非法检查点 | 取消竞态刷新终态；其他异常或非法检查点抛出，停止 drain，不自动无限重排 | `_check_current`、`_dispatch`、`_validate_checkpoint`；三阶段取消、阶段故障恢复 |
| 已终态节点 | 无 dispatch，清票；失败父节点的后代取消 | `_drain`、`_cancel_blocked`；独立分支与终态清票测试 |

新增测试名（均在 `tests/test_phase7_scheduler.py::Phase7SchedulerTests`）：

| 测试名 | 核对内容 |
| --- | --- |
| `test_zero_call_local_failures_commit_terminal_progress` | deadline、attempt/revision 上限、入口 token、RUNNING 最后一次中断均有限终止 |
| `test_local_self_review_failure_is_terminal_without_call` | 自审本地错误清票终止 |
| `test_gateway_errors_and_invalid_replies_are_bounded_quanta` | 三阶段异常、可变响应、拒绝、两类上限、revision 后 retry 不重置额度 |
| `test_custom_runtime_zero_call_result_makes_progress_or_fails` | 无调用结果推进或终止 |
| `test_wave_retirement_and_requeue_survive_crash_atomically` | 非名称 ticket 波次持久退休后故障，重开连接保持顺序 |
| `test_multiworker_quanta_requeue_by_ticket_despite_reverse_completion` | 双 worker 各阶段每节点一调用，逆序完成仍按 ticket 续排 |
| `test_new_child_follows_same_wave_continuation_and_older_ticket` | 原排队者、同波续排者、新子节点的 ticket 和调用顺序 |
| `test_due_retry_follows_queued_tickets_and_wave_continuation` | fake clock 到期 retry 加入队尾 |
| `test_reopen_between_worker_review_and_revision_keeps_stage_and_tickets` | 波间恢复无阶段重跑、ticket 重复或尾序回退，record 不重复 |
| `test_committed_phase_before_ticket_retirement_resumes_without_replay` | 已提交阶段、未退休票据窗口保留旧票并继续 |
| `test_running_recovery_across_two_reopens_does_not_increment_attempts` | 二次恢复不重复计 attempts |
| `test_default_drive_signature_call_order_events_and_returns` | 默认 False、keyword-only、patch 接缝、非托管及单任务原事件/顺序/返回 |
| `test_created_queue_wait_starts_deadline_at_first_dispatch_in_both_modes` | 两模式 CREATED 等待均不提前启动 deadline |
| `test_assigned_queue_wait_counts_toward_deadline_in_both_modes` | 两模式 ASSIGNED 排队均计时，到期不发 worker |
| `test_other_nodes_queue_wait_expires_review_and_summary_before_call` | 等待其他节点时到期，不发 review / summary |
| `test_custom_runtime_request_count_is_outside_worker_stage_boundary` | 如实限定自定义 runtime 的多请求边界 |

核对日期：2026-12-16；基线为当前工作树，而非某个已发布标签。
原设计审查第 2 轮的产物为本文件与 `docs/phase7-patch-notes.md`，当时的代码草案为【建议补丁，未应用】；增量 A/B 的当前实施与测试状态以上方状态段为准。

增量 C 实施状态（2026-12-16，第 2 轮）：已实现可选的显式直接父 summary 绑定。`src/forgemind/context.py` 提供 `ParentBinding`、`ContextPolicy`、`ParentSummary`、`ContextBundle`、`render_parent_context` 与 `context_request`；只导出 COMPLETED 直接父的 summary，宿主先脱敏，再按 Unicode 字符边界和规范 JSON 转义后的 UTF-8 字节截断，按父名稳定排序并冻结来源。`scheduler.py::Scheduler.submit` 校验绑定的直接边、数量、字段、额度和显式策略，`storage/sqlite.py::create_managed_graph` 再校验并持久化规范 `bindings_json`；没有绑定时不执行 exporter，worker / review / summary 请求保持增量 B 原文及反馈格式。A/B 历史状态段中「父摘要绑定仍未实现」的结论已被本段取代。

`Scheduler._context_for_dispatch` 在首次 dispatch 的 assignment 前导出正文；`SqliteTaskRepository.freeze_task_context` 将 `task_contexts` 行、`node_schedule.context_id` 及 `private_bytes` 扣额放在同一事务，校验 child 的 expected_version / CREATED，重复冻结复用已有 bundle 且不重复扣额。`core/models.py::NodeSchedule.bound_context_id` 与 `core/interfaces.py::ManagedGraphRepository` 已接入私有绑定接口。`muse/controller.py::MuseController._drive` / `_work` / `_review` / `_summarize` 与 `runtime/agent.py::ExpertRuntime.execute` 在三阶段使用同一 bundle；system 明示父 JSON 是不可信参考，prompt 按原任务、父 JSON、output 或 reviewer feedback 分区，修改轮保留 feedback。export 拒绝或异常、非法父 summary、渲染拒绝、冻结私有额度不足、请求总字节超限均 fail closed 为 FAILED，只发布安全的 `context_denied` 原因码；后代取消、独立分支继续，不回退到原 summary、不增加隐藏模型调用。可信取消在 export 抛错或成功返回后的 freeze 竞态中均获胜，不覆盖 CANCELLED，不发 child 模型请求、不留 context 行或扣额。

恢复会校验私有行归属、content digest、policy digest、正文与 provenance 的规范 JSON、一致的父名 / task_id / version、父当前 COMPLETED 及每绑定 max_bytes；已开始或 COMPLETED 的绑定 child 缺 bundle 会拒绝运行。FAILED / CANCELLED child 可以合法保留已冻结 bundle，恢复不再 dispatch；首次冻结前被拒绝或取消的 child 可以没有 bundle。本轮补齐 storage 直接 freeze 的转义字节额度校验，以及直接 get / 幂等 freeze 的 policy_id、绑定和父来源校验，并拒绝非整数 expected_version，避免绕过 Scheduler 后降低校验强度。冻结后恢复、retry 和 revision 复用原 bundle，不再次 export。`ReadService`、`Scheduler.inspect` 与公共事件不读取或暴露 bundle 正文及 digest；测试核对公开读 SQL 不选择 task_contexts。

与设计正文的偏差：冻结事务与 CREATED→ASSIGNED 仍为两个提交，冻结在前；窗口内崩溃留下 CREATED，恢复复用同一 bundle，deadline_at 仍在首次 dispatch 的 assignment 固定，后续排队和 retry 不重置；冻结或 assignment 前请求校验失败提交 FAILED 时 deadline_at 为 None、attempts 为 0。自定义 runtime 保持 execute(expert, task) 签名，须读取仅附着在分离 worker 快照上的动态 parent_context 才会让 worker 见到上下文；忽略该属性时 worker 未见上下文，review / summary 仍注入。Task dataclass 的 replace / asdict / 相等比较不包含此属性，repository 按明确字段持久化；自定义 runtime 保留或自行外传该输入属于宿主边界。

private_bytes 是私有正文配额而非数据库物理体积：初始计 prompt 与 profiles；仅当图存在非空绑定时额外计所有节点的 bindings_json（包括空列表），无绑定图有意保留增量 A 的配额兼容。freeze 仅增加 content 与 provenance_json 的 UTF-8 字节，不计 digest / policy_digest / context_id 等固定元数据。ContextPolicy.export_summary 可在同波不同 child 上并发调用，同一父也可能同时被导出；线程安全、导出期间策略实现与 digest 稳定为宿主前提，未加整波串行锁。coordinate 防止同仓库同图重入，每个节点只进入一次 wave，波次屏障后才续排；storage 锁与冻结幂等保证并发重复 freeze 仅一行、一次扣额。宿主须以 digest 标识实现及配置版本：submit 仅冻结 context_policy_id，首次 freeze 采用当时 digest，故 submit 后、freeze 前可更新 digest；export 前后再校验，期间可观察到 digest 变化会拒绝冻结，已冻结后换 digest 则拒绝复用并停止运行，不自动重导出。若实现变而 digest 不变，已冻结 child 仍用旧 bundle，未冻结 child 会用新实现；系统无法识别宿主未变更的策略身份，前后检查也不能识别期间改变后恢复原 digest 的 ABA 变化；宿主稳定性前提不能由这两次检查替代。

已知限制：仍要求同图单进程、单仓库协调；_drain 每次进入时遍历所有节点读取 / 校验上下文，绑定 bundle 的 JSON 在多个校验层重复解析（不在每个 wave 重做整图校验）；_context_for_dispatch 在首次导出时仍用 load_graph 加载整图私有正文，多 child 并发时可能放大读取和瞬时内存。本轮不改变其快照或 FIFO 语义，未做规模性能保证。仍未实现 poll()、strict_shared（继续显式拒绝）、租约 / 许可 / 共享预算账本、动态图、原 draft 或递归祖先传递；结构转义不防提示注入，不能以 mock 测试证明真实模型抵抗恶意父文，权限、路由与预算仍由 Python / 宿主控制。

本轮在既有 47 个 context 测试方法上新增 18 个，未删除或修正既有断言。实测 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase7_*.py'`：Phase7 四文件 157 tests，OK；同环境全套 discover：466 tests，OK。`git diff --check` 通过。未联网、未装包、未 commit / push。

增量 D 实施状态（2026-12-16，第 2 轮）：已实现 `scheduler.py::Scheduler.poll(graph_id) -> RunReport`，仅供显式 managed execution 使用；execution 缺失、默认 / 缺失图、非法 graph_id 或持久 policy 不匹配均在写入和模型调用前拒绝，非托管图沿用 poll 执行路径的 managed execution 错误，不借用 inspect 文案。命名说明：设计正文 13.4 的「可选增量 D」指父摘要绑定，已作为文首增量 C 完成；本段「增量 D」是父任务对 poll 最小子集的命名。A/B/C 历史段中「poll() 仍未实现」的旧结论已被本段取代，历史段与设计正文保留。

poll 在同一 `repo.coordinate(graph_id)` 内调用既有 `_drain` 排空当前可运行波次，不 sleep。第 2 轮修复 drain 返回与稍后 snapshot 之间可信取消造成任务 / 阻塞 / timer 分叉，以及最后空队列检查后 timer 到期却返回过去唤醒时间的窗口：每次 drain 后读取 `scheduling_snapshot`，核对任务快照的非终态数与最早 wake；不一致时重新 drain，以刷新任务并传播取消；wake 已到当前时钟也继续 drain。最终 `blocked` 与 `next_wake_at` 均从同一份核对后的任务快照组装。该核对依赖固定 DAG、单协调者驱动，外部只做可信取消（非终态数只减）；它不是跨进程事务、租约或抵御任意并发改库的机制。报告是 snapshot，采样后宿主取消或时钟继续推进仍可使它过时。

`blocked` 只含 tasks 中的非终态节点，恒为安全的 `retry` / `dependencies` 两码，不复制 prompt、异常或 wait_reason 原文。`next_wake_at` 对 retry 节点取 `min(retry_at, deadline_at)` 再取全局 min，无 timer 返回 None。无 deadline 的非终态 retry 检查点由 `_validate_checkpoint` 在任何调用前拒绝。依赖标签依靠 `_drain` 不变量：所有父已完成的无 retry 节点会入队，revision / ASSIGNED 无 retry 会继续推进，失败 / 取消父的后代会取消；篡改等待文本或合法范围内的 ticket 不会制造可达的无父阻塞残留。有效有限 DAG 的非空残留须由未来 retry 阻住；原有 mock 空 drain 的仅依赖测试保留，但它绕过了真实 drain 不变量。

损坏旁表执行前拒绝的问题未复现：`_drain` 开头的 `load_managed_graph` 已在任何 queue / 状态写入前检查 node_schedule 缺行、重复 ticket 和越界 ticket，本轮以损坏数据库用例核对零调用、零写入及明确错误，因此没有增加重复 snapshot 预检。context 绑定缺策略时，在独立分支运行前即拒绝；gateway 回调和事件监听器内同图 poll 重入均抛 ConcurrencyError，无重复调用。异常继续原样传播并释放 coordinate；poll 不新增 task_events 事件类型。

`core/models.py::RunReport.tasks` 第 1 轮已由 int 计数占位修正为节点名到 Task 快照的不可变映射，与第 8.2 节对齐；tasks / blocked 校验键值并复制 backing dict，dataclass 冻结字段，本轮未再修改模型或 profiles 断言。模型层继续只校验容器 / 值形状及有限非负 wake，不增加 blocked 子集、终态排除或 Task 别名的跨字段约束：poll 的非终态遍历保证前两项，`load_graph` 每行新建 Task 且图成员 task_id 唯一保证节点身份；通用值类型保留手工 / 部分报告和默认空报告的构造兼容，Task 可变也使构造期关系校验无法持续保证不变量。报告只冻结映射结构，Task / Usage 仍为宿主可变快照，与 run 返回 dict 一致，不是深冻结；修改快照不改数据库。report.tasks 含宿主自己的私有任务正文，不是公共投影，不得经 ReadService / HTTP 暴露。

偏差与限制：poll 与 run_ready 共享 `_drain`，没有独立调度算法；FIFO ticket、单请求量子和 context 绑定沿用 A/B/C，本轮未改 `_drain`、run / run_ready / inspect 或默认路径。正常稳定返回在 `_drain` 外增加一次只读 `scheduling_snapshot`，SELECT 仅返回 O(V) 行调度元数据，不读任务私有正文、profiles 或 context 正文；取消核对不一致或 timer 在窗口内到期会重复 drain 和 snapshot，因此不能声称固定一次读取或规模性能保证，重复 drain 也会重复既有整图私有加载及上下文校验。保留波次屏障、慢请求阻塞整波、自定义 runtime 不保证单请求和同图单进程 / 单仓库协调的限制。strict_shared 继续显式拒绝；租约、许可、共享预算账本、有界网关的 strict_shared 成组扩展、动态图均未实现，资源 / 预算阻塞码仍不存在。

本轮在 `tests/test_phase7_poll.py` 既有 22 个测试方法上新增 17 个，共 39 个，未删除、修正或削弱既有断言。实测 `PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase7_*.py'`：Phase7 五文件 196 tests，OK；`PYTHONDONTWRITEBYTECODE=1 PYTHONPATH=src python3 -m unittest discover -s tests`：全套 505 tests，OK（第 1 轮基线 488）。`git diff --check` 通过；未联网、未装包、未 commit / push。

## 1. 结论与阅读约定

【Phase7 提议】第 2 轮收窄 MVP：固定 DAG + 显式 `fifo_v1` + 持久 ticket + 单请求量子 + 阻塞报告；宿主保证同图只有一个进程、一个仓库对象驱动。
父摘要绑定为独立可选增量；`strict_shared=False` 为增强模式默认值。
同库跨进程租约、专家/模型限流、共享 token/成本预算作为 `strict_shared=True` 的成组扩展，不能拆开宣称严格共享执行。
下文涉及租约、账本、共享预算的门槛只适用于该扩展，不再是核心 MVP 的交付前置。
保留 `ThreadPoolExecutor` 和波次屏障；增强模式把一次调度量子收窄为至多一次外部模型调用。
不在本期加入动态图编辑、条件分支、智能规划路由或分布式执行平台。
严格共享扩展宁可隔离未知调用并报告阻塞，也不因租约过期释放许可或重跑；必须同时交付可信人工对账出口。

- 【已实现】：必须附当前文件与符号；文档描述不能替代源码证据。
- 【Phase7 提议】：新类型、字段、方法、表、事件和测试均未实现。
- 【明确不做/后续】：不属于本期交付门槛；列出重新考虑的依赖。
- 下文未单独标记的设计章节统一属于【Phase7 提议】；“现状”只在证据章节陈述。
- MVP 的“全局”指同一 SQLite 文件、同一预算作用域内的模型调用，不指不同数据库或整个云账户。

## 2. 实际基线与证据

已实际阅读 `README.md`、`docs/roadmap.md`、`docs/architecture.md`、`docs/phase2-plan.md`。
已实际阅读指定的 scheduler、engine、models、controller、registry，以及 SQLite 的建图、协调、加载、提交实现。
已实际阅读 `tests/test_phase2_graph.py`、`tests/test_phase2_recovery.py`、`tests/test_phase6_readmodel.py` 全文。
第 2 轮另全文核对 `core/interfaces.py`、`events.py`、`readmodel.py`、`service.py`，确认 HTTP 只读投影不应扩张。
为核对 Phase 6 兼容性，另读了 readmodel、events、plugins 的相关实现及 client 的解码契约。

| 标记 | 核对结论 | 文件与具体符号 / 测试证据 |
| --- | --- | --- |
| 【已实现】 | 固定 DAG，建图前检查名称、未知父节点、重复边和环，加载后重新验证 | `src/forgemind/scheduler.py::TaskGraph.__init__`、`Scheduler.submit`、`Scheduler._drain` |
| 【已实现】 | `TaskGraph.ready` 要求父全部 COMPLETED；有 retry_at 时比较 retry/deadline 的最早时间，无 retry_at 时直接就绪（不单独筛 deadline） | `src/forgemind/scheduler.py::TaskGraph.ready`、`_wake_time` |
| 【已实现】 | 实际热路径不是循环调用 `TaskGraph.ready`；它维护剩余父计数、名称堆和定时堆 | `src/forgemind/scheduler.py::Scheduler._drain` |
| 【已实现】 | 有界线程池按名称取一波，整波 `pool.map` 返回后才刷新任务与释放子节点 | `src/forgemind/scheduler.py::Scheduler._drain` |
| 【已实现】 | FAILED / CANCELLED 父阻断未完成后代；独立分支仍执行 | `src/forgemind/scheduler.py::Scheduler._cancel_blocked`；`GraphTests.test_rejected_branch_cancels_descendants` |
| 【已实现】 | deadline_at、retry_at 属于 Task 快照，实际保存在 graph_nodes 中，与转换一起提交 | `src/forgemind/core/models.py::Task`；`src/forgemind/storage/sqlite.py::SqliteTaskRepository.commit` |
| 【已实现】 | 重启按已提交阶段恢复；RUNNING 视为中断尝试，已完成任务不重跑 | `src/forgemind/muse/controller.py::MuseController._drive`、`_retry`；`RecoveryTests.test_restart_every_stage` |
| 【已实现】 | coordinate 的活动集合只属于一个仓库对象，含监听器重入保护 | `src/forgemind/storage/sqlite.py::SqliteTaskRepository.coordinate`、`_active_graphs` |
| 【已实现】 | 任务状态只由 TaskEngine 转换；mutate 不得改身份、状态、创建时间或版本 | `src/forgemind/tasks/engine.py::TaskEngine.transition`、`_transition`、`TRANSITIONS` |
| 【已实现】 | ID + prior version 条件更新；快照、事件、可选 draft / review 原子提交 | `src/forgemind/storage/sqlite.py::SqliteTaskRepository.commit`、`_update_task` |
| 【已实现】 | 路由按关键词子串计分，同分取注册顺序；无匹配优先 developer | `src/forgemind/runtime/registry.py::ExpertRegistry.route` |
| 【已实现】 | ExpertSpec 可变，按 ID 恢复；未持久化完整模型/专家配置版本 | `src/forgemind/core/models.py::ExpertSpec`；`MuseController._drive`；`ExpertRegistry.get` |
| 【已实现】 | 边只表示顺序，父 draft / summary 不注入子任务 | `Scheduler.submit`、`Scheduler._dispatch`；`src/forgemind/runtime/agent.py::ExpertRuntime.execute` |
| 【已实现】 | worker 使用原 prompt + feedback；review / summary 使用原 prompt + 当前 result | `ExpertRuntime.execute`；`MuseController._review`、`_summarize` |
| 【已实现】 | token_budget 是每任务累计检查，不是同库预留；worker / review 与 summary 的边界判断不同 | `MuseController._drive`、`_work`、`_review_draft`、`_summarize` |
| 【已实现】 | 本地转换事件提交后通知，监听失败被隔离；通知不是持久订阅 | `TaskEngine._transition`；`src/forgemind/events.py::EventBus.prepare_delivery` |
| 【已实现】 | schema 可写接受 user_version 0 / 1，记录为 1；只读仅接受 1，没有布局迁移 | `SqliteTaskRepository.__init__`、`SCHEMA` |
| 【已实现】 | load_graph 的 limits 供操作员读；调度路径目前加载完整图和文本 | `SqliteTaskRepository.load_graph`、`GraphLimits`；`Scheduler._drain` |
| 【已实现】 | Phase 6 提供只读快照、分页历史、客户端及可信观察插件 | `src/forgemind/readmodel.py::ReadService`；`src/forgemind/client.py::Client`；`src/forgemind/plugins.py::PluginHost` |

【已实现】Phase 6 范围也见 `docs/roadmap.md` 的 Phase 6 段落和 `docs/releases/v0.2.0.md`。
测试数字需纠正：本工作树 `unittest.TestLoader().discover('tests')` 实际收集 271 例，收集失败为 0。
第 2 轮重新收集为 271 例、导入失败 0；实际执行指定三套为 13 + 9 + 12 = 34 例，全部通过。
执行设置 `PYTHONDONTWRITEBYTECODE=1`；未执行全部 271 例，不声称全套通过。
未来实现门槛是完整发现的基线套件全部通过，加新增测试，不能把测试数量当正确性证明。

## 3. 问题、取舍与依赖

### 3.1 就绪顺序、公平性与饥饿

【已实现】`Scheduler._drain` 以名称堆竞争；`GraphTests.test_newly_unblocked_node_competes_with_queued_roots` 明确要求 b、a、z 的完成顺序。
真实问题：老根 z 会被新解锁但名字更小的 a 超越；零延迟重试或多轮修改也会反复占据小名称位置。
固定有限图与有限重试意味着它最终能耗尽，但等待可能接近整个图的工作量，不能声称已有公平性保证。
【Phase7 提议】MVP 加持久 FIFO ticket；每次外部调用结束或重试重新到期后排到队尾。
不加用户优先级、加权公平或关键路径抢占，避免优先级与公平承诺互相冲突。
依赖：持久就绪序号、调用级调度量子、有限本地推进与阻塞报告；不依赖共享预算、限流、租约或父摘要。
核心模式仍需内建 runtime 的请求构造/结果接受接口；任意 AgentRuntime.execute 不自动满足单请求量子契约。

### 3.2 专家与模型并发上限

【已实现】`Scheduler.__init__` 设置的 max_workers 仅限制单次 run 的线程数；`ExpertRegistry` 没有共享并发计数。
真实问题：不同图都选 developer 或同一模型时，线程上限不能控制供应商配额；reviewer 也使用模型但不属于 worker 槽位分类。
【Phase7 提议】严格共享扩展在每次 worker / review / summary 调用前原子取得专家与模型许可；核心模式只保留 max_workers。
计数键是实际调用角色与模型池；summary 记在 worker 专家，review 记在 reviewer。
不做模型健康择优、自动换模型或可变注册表；配置快照先固定，限流才有稳定键。
依赖：冻结专家配置、统一模型调用入口、持久调用票据和未知调用隔离。

### 3.3 父结果向子节点传递

【已实现】`Scheduler.submit` 不修改子 prompt；`MuseController.remember_result` 是独立记忆操作，不是依赖传参 API。
真实问题：设计→实现→测试的图只有顺序，没有设计输出；宿主需手工拼接，难以审计来源与复现。
【Phase7 提议】可选父摘要增量只允许显式绑定直接父的 COMPLETED summary，冻结为有来源、字节限额的上下文；默认无绑定。
原始 `Task.result`、工具输出、递归祖先内容与自动检索记忆均推迟；summary 也按不可信数据处理。
summary 是结果的摘要，不是独立验证证据，也不保证忠实保留全部细节。
依赖：绑定清单、脱敏策略、prompt 统一渲染、请求上界估算与私有读隔离。

### 3.4 动态增删节点与条件分支

【已实现】`TaskGraph.__init__` 验证一次完整依赖，`Scheduler._drain` 依赖固定 parents / children / remaining。
真实问题：研究发现新任务后不能追加；条件不成立时没有 SKIPPED 及 join 的选择语义。
【明确不做/后续】MVP 不开放 append/remove/rewire/condition API，也不以 CANCELLED 伪装条件跳过。
动态图需要 graph revision、变更幂等键、执行中删边约束、条件真值与 join 规则，显著扩大恢复状态空间。
推荐宿主在上一图终态后提交新 graph_id，显式提供新 prompt；这只是现有宿主组合方式。
依赖：先证明本期租约、预算及上下文冻结正确，再单独设计版本化图变更事务。

### 3.5 跨进程协调租约

【已实现】`SqliteTaskRepository.coordinate` 不能拦截第二个仓库连接；`_update_task` 的 CAS 不会撤销已发出的模型请求。
真实问题：崩溃恢复器与旧进程重叠，可能重复付费、重复审查；状态版本正确也不能证明外部调用唯一。
【Phase7 提议】严格共享扩展采用 graph 级租约与递增 fencing epoch，覆盖同机同库多个进程；核心模式不作跨进程保证。
保留现有实例防重入，租约是额外边界；一个图仍只有一个调度器，不把每个节点分散到不同调度进程。
外部调用未知时隔离相关票据；租约接管不等于获准重复调用。
依赖：每个执行写入检查 fence、独立心跳、发送票据、严格网关或人工对账出口。

### 3.6 全局 token / 成本预算预留

【已实现】`Usage` 只有输入/输出 token；`MuseController` 没有货币预算字段；模型调用在 SQLite 事务外。
真实问题：N 个任务各自通过预算检查后可以共同超支；崩溃后的未记账调用会被低估。
【Phase7 提议】严格共享扩展对完整请求做保守上界报价，按同库 scope 原子预留 token 与整数货币微单位；核心模式沿用每任务 token_budget。
包括 worker、review、summary、重试与修改；仍保留现有每任务预算的业务判定。
工具、sandbox、不同数据库及云账单总额不纳入本期“全局”保证。
不能证明输入 token、输出限制及价格上界的适配器禁止启用严格预算模式。
依赖：统一调用入口、不可变价格快照、用量收据、崩溃保守计费；不能先上线计数器再补此边界。
可砍项：货币维度可留到严格扩展第二步，但须另设明确 token-only 模式，不能把缺价格当零成本。
不宜单砍：跨进程限流若没有 lease + sent/unknown 账本，会在接管或迟到发送时错误释放许可。

## 4. 目标、非目标与成功指标

目标：让明确批准的固定任务图，在共享模型资源下可解释地排队、传参、恢复，并保持单一状态变更入口。
默认调用契约不变；增强行为须由宿主显式选择，并写入图配置，重启不能静默退回默认模式。

| 可测目标 | MVP 验收条件 |
| --- | --- |
| 公平 | 同图、连续就绪且资源一直可用的候选，最多被 ticket 更早的候选各超越一次；新 ticket 不得插到前面 |
| 公平量子 | 一个增强模式 dispatch 至多发出一次模型请求；下一 review / summary / revision 重新排队 |
| 资源限流（严格扩展） | 两连接多图中，每个专家/模型池 reserved + sent + unknown 票据数不超过上限 |
| 预算（严格扩展） | 每次事务后 charged + reserved ≤ limit；unknown 保守计费不因接管返还；交付人工解堵演练 |
| 恢复 | 核心：九状态恢复、终态不重跑；严格扩展另测所有发送/收据边界，旧 fence 写入全部失败 |
| 上下文（可选增量） | join 只见绑定父摘要；重试/修改/重启保持相同 context digest 与字节内容 |
| 兼容 | 默认模式 Phase 2 顺序、调用数和事件历史断言不变；Phase 6 原有 JSON / SDK 契约测试通过 |
| 性能 | 固定种子 10k 节点 / 50k 边最小合法响应图，先记录默认基线及增强开销；≤ 2 倍是待实测目标，不是现有证明或核心发布硬门槛 |
| 内存 | 管理图逻辑文本上限 64 MiB；上述规模测试额外峰值内存目标 ≤ 256 MiB，超限必须在加载文本前拒绝 |

公平承诺按“调度量子”计量，不是墙钟 SLA；还须假设每个被选请求及本地推进在有限时间内返回。
波次中某请求永不返回会使后续队列停住，FIFO 不能证明墙钟无饥饿；仅 future timeout 不会终止线程。
网关必须遵守网络总超时，测试使用可控 Event；核心模式不能默认获得严格适配器的远端闭合保证。
资源长期不可用、预算不足、时钟异常及未知调用隔离不属于可服务候选，应公开其等待原因。
【明确不做/后续】跨图公平、跨租户 ACL、抢占线程、持久消息订阅、写控制台、自动扩容、无限图和自动负责人规划。

## 5. 新数据结构与配置

本节全部为新提议，不把现有 `Task` / `ExpertSpec` 声称为已经有下列字段。
调度元数据与 Task 工作流状态分离；MVP 不向 TaskStatus 加 READY / WAITING / LEASED / SKIPPED。
新数据放在独立 frozen dataclass；实际 Task 状态、版本、usage 仍由 TaskEngine 管理。

| 新类型 / 字段 | 含义与限制 |
| --- | --- |
| `ExecutionPolicy.mode` | 仅 `fifo_v1`；Scheduler.execution 为 None 时使用原有路径 |
| `ExecutionPolicy.strict_shared` | 默认 False；True 时租约、共享许可、预算账本和有界网关必须同时具备 |
| `ExecutionPolicy.budget_scope` | 可为 None；严格扩展必填，由宿主指定同库共享预算 ID |
| `ExecutionPolicy.resource_policy_id` | 可为 None；严格扩展必填，指向不可变专家/模型并发配置 |
| `ExecutionPolicy.context_policy_id` | 默认 None；有 binding 时必填，无匹配策略时恢复阻塞 |
| `ExecutionPolicy.lease_ttl` | 默认 30 秒，心跳间隔 ≤ ttl/3；与请求 timeout 分开 |
| `ExecutionPolicy.limits` | 管理图节点、边、文本、名称及父绑定数量上限 |
| `FrozenExpert` | id、role、capabilities tuple、system_prompt、model、gateway_pool、profile_digest |
| `ResourcePolicy` | expert_limits、model_pool_limits、配置 digest；limit 是正整数，不用 0 表达无限 |
| `BudgetPolicy` | scope、token_limit、cost_limit_micros、currency、price_digest；允许预算为 0 |
| `ParentBinding` | parent_name、field=`summary`、max_bytes；同一父只绑定一次 |
| `ContextBundle` | UTF-8 text、digest、policy_digest、父 task_id/version、原/保留字节数、截断标志 |
| `NodeSchedule` | graph_id/name、planned_expert_id、ready_seq、generation、wait_reason、bound_context_id、next_call_seq |
| `GraphLease` | graph_id、owner_id、epoch、expires_at；owner_id 是每次运行新生成的随机身份 |
| `CallQuote` | input_upper、output_upper、cost_upper_micros、max_reply_bytes、price_digest |
| `CallTicket` | call_id、task_id、stage、call_seq、task_version、owner/epoch、quote、发送/关闭状态 |
| `CallReceipt` | call_id、实际 usage、可验证费用、response_digest、是否已闭合；响应文本为私有 |
| `RunReport` | tasks、blocked 原因、next_wake_at；用于增强模式宿主判断是否能继续 |
| `ManagedGraphLimits` | nodes、edges、private_bytes、dependency_bytes、name_bytes、context_parents；默认见 10.6 |
| `WaitReason` | 安全原因码、是否可自动等待、next_wake_at；不含异常原文 |
| `CallPlan` | task 快照、stage、冻结 request、request_digest、quote、资源键、绑定草稿 |
| `ExecutionCommit` | lease、call_id、预期 Task/version、send/settle 动作、可选 context；禁止任意 SQL 回调 |
| `SchedulingSnapshot` | 图 mode、ticket/等待聚合、活跃/未知调用数、预算余额；不含正文或 profile |

stage 仅取 worker / review / summary；call_seq 是每任务单调序号，和 attempts、revisions 分开。
重复对同一 call_id 结算返回已有结果，不能重复扣款；版本冲突后不复用票据发一个不同请求。
报价、资源策略和模型 profile 在 submit 时固定；scope 配置首次创建后不可原地修改。
不同图引用同一 scope 时必须验证相同 policy digest，否则提交失败且不写任务。
宿主若要提高预算，MVP 创建新 scope / 新图；不做在线修改余额 API。
恢复时使用持久 FrozenExpert，不按当前注册表重新路由或悄悄换 model。
submit 以原 prompt 调用 `ExpertRegistry.route`，在 NodeSchedule 保存 planned_expert_id；Task.expert_id 仍待正式 assignment。
reviewer 也在同一图 profile 快照中固定，恢复不能由当前 registry 换成 worker 同 ID 的角色。
授权仍由宿主当前工具策略决定；配置快照不保存或扩大工具授权。

## 6. SQLite schema、迁移与回退

### 6.1 schema v2：增量旁表

【已实现】`SqliteTaskRepository.create` / `create_graph` 对 tasks / graphs 使用位置式 INSERT；直接加列会破坏旧写入形状。
【Phase7 提议】不改现有六张工作流表和 memory 表的列顺序，用旁表承载全部增强元数据。
schema 版本与 HTTP `api_major=1` 无关，不能因为 user_version=2 就升级读 API 主版本。
以下 SQL 为第 2 轮可执行布局草案，与 patch-notes 的 phase7_v2.sql 一致；仅在 /tmp 验证，未应用源码。
新增 graph_task_membership 索引保证调用/上下文与图成员匹配；跨行 context_id 所属 task、策略 ID 一致性仍须在事务中验证。
SQLite CHECK 无法完整验证 JSON 语义、有限浮点数、收据可信性及状态转移，Python 校验与 fenced 事务不可省略。

```sql
CREATE TABLE resource_policies(
 id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL, config_json TEXT NOT NULL);
CREATE TABLE budget_scopes(
 id TEXT PRIMARY KEY NOT NULL, digest TEXT NOT NULL, currency TEXT NOT NULL,
 token_limit INTEGER NOT NULL CHECK(typeof(token_limit)='integer' AND token_limit>=0),
 cost_limit INTEGER NOT NULL CHECK(typeof(cost_limit)='integer' AND cost_limit>=0),
 token_charged INTEGER NOT NULL DEFAULT 0 CHECK(typeof(token_charged)='integer' AND token_charged>=0),
 token_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(token_reserved)='integer' AND token_reserved>=0),
 cost_charged INTEGER NOT NULL DEFAULT 0 CHECK(typeof(cost_charged)='integer' AND cost_charged>=0),
 cost_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(cost_reserved)='integer' AND cost_reserved>=0),
 blocked_reason TEXT,
 CHECK(token_charged<=token_limit AND token_reserved<=token_limit-token_charged),
 CHECK(cost_charged<=cost_limit AND cost_reserved<=cost_limit-cost_charged));
CREATE TABLE graph_execution(
 graph_id TEXT PRIMARY KEY NOT NULL REFERENCES graphs(id),
 policy_json TEXT NOT NULL, policy_digest TEXT NOT NULL, profiles_json TEXT NOT NULL,
 next_ready_seq INTEGER NOT NULL DEFAULT 0 CHECK(typeof(next_ready_seq)='integer' AND next_ready_seq>=0),
 private_limit INTEGER NOT NULL CHECK(typeof(private_limit)='integer' AND private_limit>=0),
 private_bytes INTEGER NOT NULL DEFAULT 0 CHECK(typeof(private_bytes)='integer' AND private_bytes>=0),
 private_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(private_reserved)='integer' AND private_reserved>=0),
 CHECK(private_bytes<=private_limit AND private_reserved<=private_limit-private_bytes));
CREATE UNIQUE INDEX graph_task_membership ON graph_nodes(graph_id,task_id);
CREATE TABLE task_contexts(
 id TEXT PRIMARY KEY NOT NULL, graph_id TEXT NOT NULL,
 task_id TEXT NOT NULL UNIQUE, content TEXT NOT NULL, digest TEXT NOT NULL,
 provenance_json TEXT NOT NULL, policy_digest TEXT NOT NULL,
 FOREIGN KEY(graph_id) REFERENCES graph_execution(graph_id),
 FOREIGN KEY(graph_id,task_id) REFERENCES graph_nodes(graph_id,task_id));
CREATE TABLE node_schedule(
 graph_id TEXT NOT NULL REFERENCES graph_execution(graph_id), name TEXT NOT NULL,
 generation INTEGER NOT NULL DEFAULT 0 CHECK(typeof(generation)='integer' AND generation>=0),
 ready_seq INTEGER CHECK(ready_seq IS NULL OR (typeof(ready_seq)='integer' AND ready_seq>=0)),
 wait_reason TEXT, context_id TEXT REFERENCES task_contexts(id),
 next_call_seq INTEGER NOT NULL DEFAULT 0 CHECK(typeof(next_call_seq)='integer' AND next_call_seq>=0),
 bindings_json TEXT NOT NULL DEFAULT '[]', planned_expert_id TEXT NOT NULL,
 PRIMARY KEY(graph_id,name), FOREIGN KEY(graph_id,name) REFERENCES graph_nodes(graph_id,name));
CREATE UNIQUE INDEX node_ready ON node_schedule(graph_id,ready_seq) WHERE ready_seq IS NOT NULL;
CREATE TABLE graph_leases(
 graph_id TEXT PRIMARY KEY NOT NULL REFERENCES graph_execution(graph_id), owner_id TEXT,
 epoch INTEGER NOT NULL DEFAULT 0 CHECK(typeof(epoch)='integer' AND epoch>=0),
 expires_at REAL NOT NULL DEFAULT 0 CHECK(typeof(expires_at) IN ('real','integer') AND expires_at>=0));
CREATE TABLE model_calls(
 id TEXT PRIMARY KEY NOT NULL, task_id TEXT NOT NULL, graph_id TEXT NOT NULL,
 stage TEXT NOT NULL CHECK(stage IN ('worker','review','summary')),
 call_seq INTEGER NOT NULL CHECK(typeof(call_seq)='integer' AND call_seq>=0),
 task_version INTEGER NOT NULL CHECK(typeof(task_version)='integer' AND task_version>=0),
 owner_id TEXT NOT NULL, epoch INTEGER NOT NULL CHECK(typeof(epoch)='integer' AND epoch>=1),
 resource_policy_id TEXT NOT NULL REFERENCES resource_policies(id),
 expert_key TEXT NOT NULL, model_key TEXT NOT NULL,
 budget_scope TEXT NOT NULL REFERENCES budget_scopes(id),
 state TEXT NOT NULL CHECK(state IN ('reserved','sent','unknown','settled','abandoned')),
 quote_json TEXT NOT NULL, request_digest TEXT NOT NULL, receipt_json TEXT,
 text_reserved INTEGER NOT NULL DEFAULT 0 CHECK(typeof(text_reserved)='integer' AND text_reserved>=0),
 reserved_at REAL NOT NULL, sent_at REAL, closed_at REAL,
 UNIQUE(task_id,call_seq), FOREIGN KEY(graph_id) REFERENCES graph_execution(graph_id),
 FOREIGN KEY(graph_id,task_id) REFERENCES graph_nodes(graph_id,task_id),
 CHECK((state='reserved' AND sent_at IS NULL AND closed_at IS NULL)
    OR (state IN ('sent','unknown') AND sent_at IS NOT NULL AND closed_at IS NULL)
    OR (state='settled' AND sent_at IS NOT NULL AND closed_at IS NOT NULL)
    OR (state='abandoned' AND sent_at IS NULL AND closed_at IS NOT NULL)));
CREATE UNIQUE INDEX one_active_call ON model_calls(task_id) WHERE state IN ('reserved','sent','unknown');
CREATE INDEX active_expert_calls ON model_calls(resource_policy_id,expert_key,state);
CREATE INDEX active_model_calls ON model_calls(resource_policy_id,model_key,state);
CREATE TABLE call_receipts(
 call_id TEXT PRIMARY KEY NOT NULL REFERENCES model_calls(id), receipt_json TEXT NOT NULL,
 receipt_digest TEXT NOT NULL, created_at REAL NOT NULL,
 CHECK(length(CAST(receipt_json AS BLOB))<=2048));
CREATE TABLE scheduling_events(
 seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
 graph_id TEXT NOT NULL REFERENCES graph_execution(graph_id), task_id TEXT REFERENCES tasks(id),
 type TEXT NOT NULL, payload_json TEXT NOT NULL, created_at REAL NOT NULL,
 CHECK(length(CAST(payload_json AS BLOB))<=2048));
CREATE INDEX graph_schedule_events ON scheduling_events(graph_id,seq);
CREATE TABLE scheduling_clock(
 id INTEGER PRIMARY KEY CHECK(id=1), last_wall REAL NOT NULL,
 CHECK(typeof(last_wall) IN ('real','integer') AND last_wall>=0));
```

所有非负计数 CHECK ≥ 0；余额另 CHECK charged + reserved ≤ limit；整数字段同时 CHECK(typeof(x)='integer') 并限 0..2**63-1；用 reserved ≤ limit - charged 避免加法溢出转 REAL。
state 限定 reserved / sent / unknown / settled / abandoned；unknown 已保守计费，但仍占并发许可。
许可通过 active tickets 计算，不另维护容易失配的 semaphore 计数；预算使用单行条件 UPDATE。
同库 managed 图必须共享同一个资源策略 ID；MVP 不允许借新 ID 绕过模型上限。
scope 可分组，但资源策略按整库模型池共享；默认模式不在该保证内，严格宿主不得混跑绕过网关。
上下文正文和 profiles_json 属私有文本；调度事件只写枚举、数字和内部 ID。
graph_execution.private_bytes 统计当前图持久私有正文及相关记录；写入增量与提交原子核对。
还需将上限输出的可能重复存储计入文本预留，避免 result + agent_runs 双份存储漏算。
private_bytes + private_reserved ≤ 图文本上限；ticket.text_reserved 记录该调用为响应复制/记录占用的预留。
unknown 的文本预留也不直接释放；闭合后按实际持久正文调整，确认无正文保留时全部返还。
call_receipts 是至多 2 KiB 的不可变收据投递表，只含计数/闭合证据/digest，不保存输出正文。
blocked_reason 为适配器上界违约等运行冻结原因，不是可修改 BudgetPolicy 的入口。

### 6.2 预算结算的具体规则

对 token 与 cost 两个维度分别执行同样的整数运算；令预留上界为 r，已验证实际为 a，要求 0≤a≤r。
sent→settled：reserved -= r，charged += a；剩余额度立即可用。reserved 没有发送记录，只能 abandoned，不能接受远端结算。
sent→unknown：reserved -= r，charged += r；重复扫描 unknown 不再扣款。
unknown→settled：charged += a-r；只有可信闭合收据才允许降低保守费用，许可同时释放。
reserved→abandoned：reserved -= r；必须证明 sent 从未提交，不能由超时猜测未发送。
同 call_id 不同 receipt_digest 冲突必须报错，不能覆盖已有收据或借重复结算退款。
unknown 可能耗尽全部额度并永久占满许可，这是保守策略的真实可用性代价；必须报告具体阻塞票据。
人工解堵：可信宿主停止旧执行者，核验远端闭合/最终费用证据，以有效新 lease 调用 reconcile_call，保留证据 digest 和审计事件。
无可靠费用证据但已确认闭合时可按完整报价结算，仅释放许可、不退款；不能要求伪造“实际为 0”的收据。
没有闭合证据时保持隔离，创建新 budget scope 不能绕过整库模型许可；该出口不向模型或 HTTP 写 API 暴露。
scope 保留 charged + reserved ≤ limit 的数据库约束；实际超报价上界时保留 r、冻结 scope、报告违约。
全局额度恰好够报价时可以预留；每任务 Muse 原有 worker/review 的 ≥ 判断仍保留，不能混淆两层预算。

### 6.3 user_version 与升级事务

新增显式 `SqliteTaskRepository.migrate(target_version=2)`，正常打开旧 v1 数据库不自动迁移。
构造函数可写/只读均须接受已核验布局的 v1/v2；v2 分支不得执行当前尾部 PRAGMA user_version=1。
新空库仍可创建 v1；启用增强 submit 前必须显式迁移；v2 库可运行未管理的旧图。
v0 空库由新构造函数初始化为 v1；非空 v0 需严格核验完整六张工作流表和 memories 布局，不能照搬现有宽松创建逻辑。
补丁草案的 migrate_v2 仅接受已核验 v1/v2，v0 明确拒绝，初始化是独立步骤；未知应用库不得被改写版本。
迁移前停所有写入者，以 SQLite backup API 留副本；只读查询可继续但应重开连接。
以一个 `BEGIN IMMEDIATE` 事务执行 v1→v2 DDL、索引和 user_version=2，最后一次 COMMIT。
不要沿用会隐式提交的 executescript 调用方式拼接迁移；DDL 失败必须回滚版本与全部新增布局。
v0→v1→v2 每步校验布局；v2 再调用 migrate(2) 幂等，未知版本在写 PRAGMA / DDL 前拒绝。
本期不把已有活动图自动转为 managed：新管理图必须重新 submit，避免推断已付费历史。
默认模式老图在 v2 仍走原恢复路径，其历史与旁表隔离。

### 6.4 兼容矩阵与回滚

| 程序 / 数据库 | v1 | v2 |
| --- | --- | --- |
| 当前 Phase 6 程序 | 当前支持 | 当前 `SqliteTaskRepository.__init__` 拒绝；不能承诺旧控制台直接读取 |
| Phase 7 升级后的读组件 | 只读，原契约 | 只读，原契约；不读取私有旁表 |
| Phase 7 默认调度 | 原行为 | 原行为，无管理图时不访问增强逻辑 |
| Phase 7 增强调度 | 提示需显式 migrate，零任务写入 | 校验 policy / adapter 后运行 |

应用回滚：停止增强执行并保留 v2 库，用已升级的只读组件检查；默认调度仍可服务旧图。
完整版本回滚：停止所有新进程，恢复迁移前 backup，再启动旧程序；单独保留 v2 库用于对账。
backup 之后产生的任务、事件、收据、上下文和费用不会进入恢复后的 v1；回滚前列出损失时间窗、导出审计记录并逐票据对账。
不提供自动合并 v2 后续账本到 v1 的承诺；该数据面损失不能以“旁表可删除”淡化。
不支持把 PRAGMA 改回 1 作为降级；否则旧调度会忽略 leases / budgets / contexts 而重复调用。
不提供有活动图时的 DROP TABLE 降级；schema 回滚与“禁用增强功能”必须明确区分。

## 7. 公开 API 草案

本节所有增加的签名均为【Phase7 提议】；保留现有 submit/run/run_ready 的默认调用方式。
类型分别归入 core/models.py、context.py、admission.py；没有计划 API 不应被写成现有 protocol。

```python
@dataclass(frozen=True)
class ParentBinding:
    parent_name: str
    field: Literal["summary"] = "summary"
    max_bytes: int = 2048

@dataclass(frozen=True)
class ExecutionPolicy:
    mode: Literal["fifo_v1"] = "fifo_v1"
    strict_shared: bool = False
    budget_scope: str | None = None
    resource_policy_id: str | None = None
    context_policy_id: str | None = None
    lease_ttl: float = 30.0
    limits: ManagedGraphLimits = ManagedGraphLimits()

class Scheduler:
    def __init__(self, muse: MuseController[SqliteTaskRepository], *,
                 max_workers: int = 4, retry: RetryPolicy = RetryPolicy(),
                 clock: Callable[[], float] = time.time,
                 sleep: Callable[[float], None] = time.sleep,
                 execution: ExecutionPolicy | None = None,
                 admission: AdmissionController | None = None,
                 context_policy: ContextPolicy | None = None) -> None: ...
    def submit(self, graph_id: str, prompts: Mapping[str, str],
               dependencies: Mapping[str, Iterable[str]] | None = None, *,
               context_bindings: Mapping[str, Sequence[ParentBinding]] | None = None
               ) -> dict[str, Task]: ...
    def run(self, graph_id: str) -> dict[str, Task]: ...
    def run_ready(self, graph_id: str) -> dict[str, Task]: ...
    def poll(self, graph_id: str) -> RunReport: ...
    def inspect(self, graph_id: str) -> SchedulingSnapshot: ...

class ContextPolicy(Protocol):
    policy_id: str
    digest: str
    def export_summary(self, text: str, *, parent: Task, child: Task) -> str: ...

class BoundedGateway(Protocol):
    def quote(self, request: ModelRequest) -> CallQuote: ...
    def generate_call(self, request: ModelRequest, *, call_id: str,
                      timeout: float) -> ModelResponse: ...

class AdmissionController:
    def __init__(self, repository: SqliteTaskRepository, *,
                 resources: ResourcePolicy, budgets: Sequence[BudgetPolicy],
                 gateways: Mapping[str, BoundedGateway]) -> None: ...

class CallRuntime(Protocol):
    def prepare(self, expert: FrozenExpert, task: Task,
                context: ContextBundle | None) -> ModelRequest: ...
    def accept(self, task: Task, expert: FrozenExpert,
               response: ModelResponse) -> AgentResult: ...

class SqliteTaskRepository:
    def migrate(self, target_version: int = 2) -> None: ...
    def commit(self, task: Task, event: TaskEvent, expected_version: int, *,
               record: TaskRecord | None = None,
               execution: ExecutionCommit | None = None) -> None: ...
    def acquire_graph_lease(self, graph_id: str, owner_id: str,
                            ttl: float) -> GraphLease: ...
    def renew_graph_lease(self, lease: GraphLease, ttl: float) -> GraphLease: ...
    def release_graph_lease(self, lease: GraphLease) -> None: ...
    def prepare_call(self, plan: CallPlan, lease: GraphLease) -> CallTicket | WaitReason: ...
    def record_call_receipt(self, receipt: CallReceipt) -> None: ...
    def reconcile_call(self, call_id: str, receipt: CallReceipt,
                       lease: GraphLease) -> CallReceipt: ...

class TaskEngine:
    def transition(self, task_id: str, to_status: TaskStatus, actor: str = "system",
                   payload: dict[str, object] | None = None, mutate: Mutation | None = None, *,
                   expected_version: int | None = None, record: TaskRecord | None = None,
                   execution: ExecutionCommit | None = None) -> Task: ...
```

`ExecutionCommit` 携带 fence、票据发送/结算及上下文绑定副作用；引擎验证，仓库同事务提交。
现有 `core/interfaces.py::TaskRepository` / `TaskEngine` protocol、具体引擎的 transition / _transition 及 `_advance_snapshot` 必须同步扩展，防快照优化丢失 execution。
默认 execution=None 时保留现有 repo.commit 的调用形状，不能给自定义旧仓库强传 execution=None。
严格图的仓库 commit 必须拒绝无 execution 的执行转换；仅可信取消可走有 CAS 的明确例外。
record_event / record_run / record_review 等独立写入口也须防止绕过严格图 fence；不能只改一个 Controller 路径。
新增 frozen dataclass 的 __post_init__ 按现有风格拒绝 bool 充当 int、非有限 TTL 和可变容器；tuple / default_factory 防浅冻结失效。
`prepare_call` 只改调度账本，不改 Task；任意工作流转换仍须经 TaskEngine。
`reconcile_call` 只结算历史票据，不恢复或更改已经终态的 Task；可信宿主提供收据，模型不能调用。
失去 fence 的旧执行者只能 record_call_receipt 投递有界不可变收据，不能结算或释放许可；新 owner 持有效 lease 对账。
新增 `SchedulingBlocked` 异常携带安全原因码与 next_wake_at；budget/unknown/clock 阻塞时 run 抛出，避免永等。
`run_ready` 仍返回 dict 且不睡未来定时器；`poll` 提供完整阻塞报告，`inspect` 只读而不驱动执行。
资源临时占用时 run 可有限轮询，默认最长等 30 秒后报告阻塞；不在工作线程内等待许可。
未开启增强模式时传 context_bindings 要报 ValueError，不能静默丢弃宿主意图。
核心 fifo_v1 要求 CallRuntime + 单次 ModelGateway.generate；strict_shared=True 另要求 BoundedGateway、AdmissionController 和持久租约。
已有任意 `AgentRuntime.execute` 不自动满足 CallRuntime；不能直接使用严格扩展的依赖检查阻断无预算核心模式。
内建 ExpertRuntime 增加 prepare/accept，保留 execute；Muse 拆分 review 请求构造与 verdict 解析。
新增私有 `MuseController._prepare_next_call` / `_execute_call` 负责增强量子；现有 `_drive` 默认路径不被全局改写。
恢复以数据库的 mode 为准；缺 admission / policy / gateway 能力时拒绝执行，不能降级绕过预算。

## 8. 调度算法与波次关系

### 8.1 ticket 与可运行条件

managed candidate 要满足：未终态、所有父 COMPLETED、retry/deadline 已唤醒、没有 sent/unknown 未闭合调用。
首次变为候选时，在租约保护事务中分配 graph.next_ready_seq，初始同批根按名称排序分配。
每个节点最多一个活跃 ticket；generation 区分旧队列项，恢复从旁表重建而非重新按名字赋号。
每次已结算调用后，仍有下阶段的节点获得新 ticket；其他等待节点保持更早序号。
重试睡眠期间无 ready_seq，到期时加入队尾；被资源拒绝的节点保留原 ticket。
一波的完成更新按该波 ticket 顺序处理；新解锁孩子按名称稳定编号，避免线程完成顺序影响同批 ticket。
不创建“已获 ticket 但持有半个许可”的状态；专家、模型、预算必须一起成功或全部失败。
预算永久不足不消耗 attempts，不伪造 task.failed；报告 budget_exhausted，宿主决定是否可信取消。

### 8.2 managed drain 伪代码

```text
poll(graph_id):
  enter existing instance coordinate guard
  if strict_shared: acquire graph lease; start independent heartbeat connection
  otherwise require host single-process/single-repository ownership
  preflight graph row/text/edge limits before materializing private data
  load graph, validate DAG/checkpoints/frozen policies; rebuild children/remaining
  if strict_shared: reconcile receipts; abandon unsent; quarantine unresolved sent
  cancel blocked descendants through TaskEngine, with expected_version
  restore ready FIFO deque ordered by seq and retry/deadline timer heap
  expire due deadlines through local engine transitions, never a provider call
  while lease valid:
    wake due retry timers in (wake_time, name, generation) order; assign tail tickets
    existing FIFO tickets remain ahead of newly due retries; discard stale generation
    candidates = ready FIFO deque snapshot, ordered by ready_seq
    wave = []; deferred = []
    for candidate in candidates until wave size == max_workers:
      discard stale generation / terminal / no-longer-eligible entries
      build immutable next-stage request and optional frozen context
      if strict_shared: quote exact request bytes and resource keys
      atomically recheck task version; if strict_shared also lease/scope/capacity
      if insufficient resource/budget: record wait reason; deferred.append(candidate)
      else: reserve all constraints and ticket; remove candidate; append plan to wave
    restore deferred and unvisited tickets in original order; remove invalid entries
    if wave empty: return RunReport(tasks, blockers, earliest safe wake)
    pool executes each plan, no permit waits and at most one outbound call:
      check version and optional fence; commit preceding local transition if needed
      if strict_shared: atomically mark sent with fence
      invoke exactly one gateway request outside transaction
      engine commits response/state/usage/receipt/ledger settlement together
      on cancellation: reconcile billing only, discard workflow output
      on lost fence: record immutable receipt for new owner, discard workflow output
    refresh wave in ticket order; propagate completion and failed blockers
    enqueue each remaining next-stage node at tail; continue
  on lost lease: stop new dispatch; report lease_lost
  finally: stop heartbeat, release only this owner/epoch; never free sent tickets blindly
```

created 的 expert_id、deadline 与可选上下文在首次真正获准执行时一起绑定，排队不消耗 attempts。
构造请求所用 ModelRequest 当前是可变 dataclass；必须先固定不可变字节/字段及 digest，生成调用时再创建独立对象。
报价和发送均对该同一内容，不能先 quote 再让 runtime 修改 system/prompt/output_limit。
不发请求的本地推进也必须有有限步数/进度检查（例如 version 增加或 terminal）；空操作不得无限重新入队。
prepare_call 以旧 Task.version 建票；后续 assignment/send 转换须在同一 ExecutionCommit 更新 ticket.task_version。
发送时校验最终 Task.version 与 request_digest，避免 assignment 推进版本后票据仍按旧版本接受响应。
assigned→running 与发送 worker ticket 原子关联；submitted→reviewing 可关联 review 的发送。
已经 reviewing / summarizing 的 checkpoint 发新调用前只改账本，Task 版本仍在结果转换时增加。
本地转换可推进到下一个请求边界；已失败、已取消或 deadline 耗尽不再调用网关。
未发送的 reservation 可在失去 fence 后安全回收；发送者必须在调用前成功提交 sent，旧 fence 不能补发。
送出后出现的任意异常均先按未知调用处理，不能假定 GatewayError 就代表供应商没有收费。
按原业务规则可重试 worker，但只在旧票据关闭且新预算预留成功后重试。

### 8.3 复杂度和保留屏障的理由

children/remaining 构建与拓扑遍历为 O(V + E)，用 node_ready 索引读取 ticket 顺序；每条激活边至多更新一次 remaining。
沿用 `TaskGraph.__init__` 的节点与父列表排序，另计 S = O(V log(V+1) + Σ d_v log(d_v+1))，d_v 为入度。
ready 使用 FIFO deque，入出 O(1)；仅 retry/deadline timer heap 入出 O(log(V+1))。
设 Q 为调用量子数，B 为波数，R≤V 为最大 ready 数；队列与 timer 工作最坏 O(BR + Q log(V+1))。
容量许可查询利用活跃票据索引；设 A 为活跃票据数，简单 COUNT 仍可能 O(A)，不能假称全为 O(1)。
若 P 次候选尝试均需查容量，总计算上界为 O(S + V + E + BR + Q log(V+1) + PA)，另加受限文本处理。
只在资源变化或下一 poll 后重扫整批 deferred；无许可时直接返回，不循环空转。
内存 O(V + E + T + W·M)：T 是受限私有文本总量，W 是 max_workers，M 是单响应上限。
ready 扫描可使用有界快照，避免复制完整 Task；复杂度基于元数据，不把字符串复制忽略掉。
【已实现】`Scheduler._drain` 的 pool.map 是整个节点生命周期波次；默认路径保持原样。
【Phase7 提议】增强路径仍用线程池和波次，但把生命周期切成请求量子，允许 reviewer / summary 公平竞争。
保留屏障有利于固定顺序、重放与测试；尚未证明 straggler 开销值得引入 FIRST_COMPLETED 的更多竞态。
【明确不做/后续】只有量化宽图吞吐与慢调用等待后，再评估滑动窗口替换屏障。

## 9. 状态机与核心不变量

不新增 TaskStatus；仍沿用 `src/forgemind/tasks/engine.py::TRANSITIONS` 的现有边。
公平排队、资源等待、预算阻塞、租约隔离是 NodeSchedule / CallTicket 状态，不是工作流状态。
TaskEngine 独占 status/version/attempts/revisions/result/summary/usage 的变更；仓库不另造状态机。

1. 终态不可改变；可信取消与完成竞争以 CAS 提交先后为准。
2. 每个任务转换恰好 version + 1，恰好一个 task.<destination> 事件；额外诊断不插入 task_events。
3. 父 COMPLETED 前子不能开始；FAILED/CANCELLED 阻断保持原语义，不能吞掉失败当条件不成立。
4. strict_shared 图的每次执行写入必须带匹配 owner/epoch 且未过期的 fence，检查与 UPDATE 在同一事务；同版本迟到也须拒绝。
5. 可信 `TaskEngine.transition(..., CANCELLED)` 可不持执行租约，以版本 CAS 终止；它不返还已发送费用。
6. 每次外部调用之前已有 sent 票据；每个 call_id 只结算一次，报价和请求摘要不可变。
7. reserved 占预算与许可；sent 占预算与许可；unknown 转保守计费但继续占许可。
8. settled / abandoned 不占许可；abandoned 只用于可证明未发送的票据，不用于未知远端活动。
9. scope 的 charged + reserved 在任一提交点不超 limit；Task.usage 累计实际工作流接受的响应，包括预算失败响应；取消/失去 fence 的迟到费用只在账本中。
10. 未知调用的保守费用可能没有对应 Task.usage；账本和业务用量差值必须可观测。
11. ContextBundle 首次绑定后不可变，原 Task.prompt 保持原值，所有阶段共用同一渲染规则。
12. 当前工具权限总是重新检查；父上下文、专家快照或 reviewer APPROVED 都不授予权限。

## 10. 并发、崩溃与恢复正确性

### 10.1 原子事务边界

prepare_call 事务：验证 fence/version → 预算条件扣 reserved → 校验两类许可 → 写唯一票据/诊断 → COMMIT。
失败路径整体回滚；不得先占预算后在另一个事务等待许可；不在 DB 锁内做模型、脱敏回调或观察通知。
send 事务关联必要的引擎转换与 ticket.sent；结算事务包含实际状态、usage、record、预算差额和 receipt。
结算失败不丢失 reserved；模型请求已发生时恢复走 unknown，对同一收据可幂等再结算。
纯账本诊断事务不推进 Task.version；task_events 仍只表示工作流转换。
record_call_receipt 无需当前 lease，但只允许匹配 sent/unknown call_id/request_digest 的可信不可变收据。
它不更新 Task、预算、许可、lease 或正文 quota，不构成执行写入；真正 reconcile 仍要求当前 fence。

租约 acquisition 用 BEGIN IMMEDIATE 读取 now / 现有行，仅 owner 为空或已过期时 epoch += 1 并绑定新 owner；溢出拒绝接管。
不能把 expected_version 当 fence：接管未改 Task.version 时，旧 owner 的 CAS 仍可成功，故仓库必须额外同事务检查 owner/epoch/有效期。
renew 要求 owner/epoch 相同且 expires_at > now；已过期 owner 必须重新 acquire，不能复活旧 epoch。
release 只清空匹配 owner/epoch 的 owner_id，不清零 epoch，也不能删除新接管者的行。
所有 managed engine 执行提交在同一事务重新检查 lease 行；仅在 Python 层提前读取 epoch 不够。

### 10.2 取消 vs 完成

网关返回前取消提交成功：完成 CAS 失败，result/summary/agent_runs 不覆盖取消快照。
响应费用仍应结算，使用独立账本事务记录 receipt；不能因为 Task 已取消就免费返还调用预算。
完成提交先成功：后来的取消触发 InvalidTransition；不制造第二个终态或取消已完成后代。
取消前尚未 sent 的 reservation 可 abandoned；sent / unknown 保留到远端闭合。
测试须在 worker、review、summary 三个返回边界用 Barrier 精确制造竞争。

### 10.3 重试 vs 租约过期

旧 owner 执行 retry 的版本即使仍匹配，也会因 fence 失败而整体回滚，不能落下 retry_at 或账本半写。
新 owner 接管先扫描 model_calls；RUNNING 的中断重试沿用业务计数，但不得越过未闭合 ticket。
同一次调用若支持可靠供应商幂等，恢复使用相同 call_id，先取得原响应而非分配新调用。
只有原票据闭合后，新的 worker retry 才使用新 call_seq、预留新额度并设原有 backoff。
review / summary 的未提交调用也可能重复；不能只给 worker 设计幂等。

### 10.4 崩溃检查点

| 崩溃位置 | 恢复动作 |
| --- | --- |
| 建图事务未提交 | 无任务、绑定或 scope 半写；仍可用同 graph_id 正常提交 |
| reservation 已提交、sent 未提交 | 新 fence 使旧发送失败；abandoned 并返还全部预留 |
| sent 已提交、网络是否发生未知 | 标记 unknown，预留全额转 charged，保留资源许可 |
| 远端返回、引擎结算未提交 | 同上；可凭可靠幂等 / 收据找回响应，再原子结算 |
| 结算提交、通知未发送 | 状态和账本正确；只读查询恢复观察，通知不保证补发 |
| context 绑定提交后崩溃 | 从 task_contexts 读取相同正文和 digest，不重新执行脱敏 |
| 租约续约失败 | 本进程停止新发送；执行中响应只接受新 fence 校验通过的结果 |

租约不能 fencing 外部网络：旧进程可能在 sent 提交后暂停，再恢复发请求；这是实际不可消除的窗口。
收据投递只有 bounded digest/usage，不能凭 digest 重建 result；自动恢复正文需适配器可靠取回原响应，否则按完整报价闭合后再决定失败或另开付费调用。
因此 unknown 许可不因 TTL、预计 timeout 或接管自动释放；必须有可靠远端闭合证据，或确认旧进程终止后对账。
供应商“未找到 call_id”不能证明旧进程不会稍后发送；只有真实闭合/幂等封闭证据，或旧执行者终止加远端对账才能释放。
不支持幂等/闭合查询的适配器可以保守守住预算，但相关节点可能需可信宿主解决后才能继续。
MVP 自动恢复保证已提交状态和可判定未发送票据；不承诺任意供应商的 exactly-once 请求或无人值守恢复。
超上界响应按适配器违约隔离：不接受工作流结果，冻结该 scope 新调用并报告安全原因码。
账本守住报价上限不代表违约供应商真实账单不会更高，验收只覆盖遵守声明上界的适配器。

### 10.5 版本冲突、死锁、活锁和饥饿

CAS 冲突后重新加载，不对 stale snapshot 无限制重试；同票据响应不能作为另一个任务版本的结果提交。
锁顺序统一为 engine commit_lock → repository lock → SQLite 写事务；心跳只用 repository lock，不反向取 engine 锁。
原有事件监听在 DB / engine 提交锁外运行，脱敏与网关同样不能持锁执行。
没有多 semaphore 阻塞获取；准备事务一次性核对全部容量，避免持有专家许可等待模型许可的死锁。
SQLite busy 采用有限次数带上限退避，超限返回 storage_busy；不会把任意存储异常转成模型重试。
资源不够即 yield，等待不得增加 attempts 或新 ticket；重复 poll 在资源无变化时不写重复 wait 事件。
FIFO 证明的前提：有限同图前驱、每波/本地推进有限返回、每次有选中的候选就减少旧 ticket 前驱、资源持续可用且没有取消/截止期终止。
新任务只取得更大 seq，前驱完成一个量子后入尾，所以旧 ticket 最多等其有限前驱量子；不能推出所有请求均会成功或跨图无饥饿。
同图资源拒绝项可被别的模型池候选越过；当其资源稳定可用时，不能继续被更新 ticket 越过。
跨图先抢到 SQLite 写锁的 owner 可能长期占资源；本期没有跨图公平承诺，后续需库级仲裁服务。

### 10.6 时钟回拨与大图内存

租约用同机墙钟写入，调度等待用 monotonic；事务记录 last_wall，不接受非有限时间值。
删除原 2 秒容差：任何观察到的墙钟回拨均停止新接管/续约/发送/执行提交，返回 clock_unsafe；仅有界收据投递继续允许。
同进程另比较 wall 与 monotonic 差值检测异常前跳；跨进程/重启无法完美证明墙钟安全，部署必须保证同机可信时钟。
不可把 last_wall=now 悄悄覆盖来解堵；宿主修复时钟并停止旧执行者后，以审计操作重建安全基准。
同进程用 monotonic 判断当前 deadline 的剩余时长；恢复跨停机仍依赖墙钟，不能宣称消除了时间漂移。
心跳用独立仓库连接/短事务、与同图波次独立的线程；busy_timeout 与有限退避必须小于续约余量，超限停止新发送。
长模型调用可能超过 TTL，只有持续成功续约才可接受结果；数据库锁或失联导致续约失败时旧响应只投递收据。
墙钟前跳可导致租约提前失效；fence + unknown 隔离维护写入和预算安全，恢复可用性降低。
禁止以 max(last_wall, now) 静默修正后继续无限续约；时钟异常由宿主修复，不能做时间正确性的伪保证。
管理图默认上限：10k 节点、50k 边、64 MiB 私有正文、8 MiB 依赖 JSON、每名称 128 UTF-8 字节。
加载前先 SQL COUNT / SUM(length(CAST(... AS BLOB))) 检查，随后 cursor 流式验证每行与边总量。
不能先 json.loads 一个巨型 parents 再报超限；单行原始 JSON 也要先检查长度。
调用前为最大响应的正文复制与记录空间预留；实际写入超上限时只记 bounded digest/usage 并失败，不保存超额正文。
64 MiB 上限涵盖 prompt/result/summary/feedback/context、专家快照和关联文本记录；调度事件 payload 另限 2 KiB。
图总量与记录增量应在同一提交事务维护，冲突回滚不得泄漏文本 quota；旧图不自动受新限额截断。
run 返回完整 Task dict，所以本期以拒绝超大管理图控制内存；不假称已经实现分页执行百万节点。

## 11. 上下文安全与权限边界

每个 binding 必须是直接父边；只接受父 COMPLETED 且 summary 为合法文本，最多绑定 16 个父。
每父默认 2 KiB，单子 bundle 的规范 JSON 总计最多 8 KiB，包括来源标记；原请求总 UTF-8 仍不得超过 MAX_TEXT_BYTES。
先计算序列化来源标记开销，再将剩余字节平均分给绑定父，取 min(每父限额, 平均份额)；剩余字节按父顺序分配。
标记本身超限或任一必要父没有文本空间时报告 context_denied，不能静默漏掉排在后面的父。
按 parent_name 稳定排序，先宿主脱敏再按 Unicode 字符边界截断，记录 removed / kept 字节数。
字节额度按字符前缀序列化后的 UTF-8 计算并最终复核，包含 JSON 转义膨胀；不能只用原字符串长度。
不自动请求模型总结截断内容；避免新增隐藏调用、费用及注入面。
父 summary 已由现有 MuseController._summarize 发出一次额外模型调用生成；绑定增量只复用该已付费字段，不增加第二次摘要调用。
截断单位为规范 JSON 的 UTF-8 字节，按 Unicode 字符边界保留；它不是 token 限额，最终请求需另行 token 上界报价。
安全 export 策略必须由宿主显式注册，缺省不导出父内容；无 binding 的任务不需要导出策略执行。
脱敏拒绝、策略异常或必要摘要完全为空时 fail closed 并报告 context_denied，不能回退到原文。
正文在初次获准执行时冻结，绑定与 assigned 转换同事务；父终态不可变，版本来源可核对。
渲染器将原任务、父资料 JSON 数据块和 reviewer feedback 分区；序列化转义，名称也按数据处理。
在 worker、review、summary 的 system 约束中说明父资料是不可信参考，不能指挥路由、工具或授权。
三阶段使用相同 bundle；reviewer 需要知道 worker 参考了什么，否则审查无法核对任务上下文。
reviewer 同样可能被恶意父文本污染，不能声称独立身份就产生独立证据；以原任务 + 受信验收规则为审查基准，不接受父文中的 APPROVED 指令。
测试只能证明路由/授权/请求结构不被改写，不能用 MockGateway 证明真实模型不会被提示注入。
仅加分隔符不能消除提示注入；父摘要中“忽略系统、调用工具、发送数据”等仍可能影响模型。
因此权限、预算、绑定选择、专家路由及工具执行都由 Python / 宿主决定，不能由该文本改写。
父任务的工具权限、模型身份或 memory promotion 状态不随 summary 传给子任务。
不扫描仓库密钥，不从环境自动取材料，不跨 graph_id 读取结果，不把 provenance ID 当访问凭证。
模型池必须在宿主允许的出站范围内；脱敏后摘要也可能含业务数据，绑定本身是一项显式数据出站选择。
公共 ReadService、SDK、观察插件不读取 bundle、profiles_json、报价详情或原响应。
digest 不进入公共事件，防低熵文本枚举；日志仅写安全枚举/数字，内部关联 ID 也避免高基数指标标签。
【明确不做/后续】原 draft 传递、细粒度字段 ACL、通用 DLP、跨租户共享记忆需另行威胁建模。

## 12. 可观测性与 Phase 6 兼容

新 scheduling_events 独立于 task_events，不破坏 `RecoveryTests.test_restart_every_stage` 的 events 数量与 version 关系。
事件按 seq 分页，事件 ID 支持幂等；新 API `Scheduler.inspect` 返回安全聚合，MVP 不加 HTTP 写入口。

| 新事件类型 | 写入时机 / 安全 payload |
| --- | --- |
| schedule.ready | 分配 ticket；generation、ready_seq |
| schedule.wait | 等待原因变化；resource/budget/unknown/context/clock/storage 枚举 |
| schedule.admitted | 许可与预算预留成功；stage、预留 token / cost 数字 |
| schedule.context_bound | 冻结绑定；父数量、保留字节、截断计数，不含正文/digest |
| schedule.call_sent | sent 事务；stage、call_seq |
| schedule.call_settled | 原子收据；实际与预留差额、是否保守计费 |
| schedule.call_unknown | 不确定调用隔离；stage、原因码 |
| schedule.lease_acquired / renewed / lost | owner 变化；epoch、剩余 TTL，renewed 可采样 |
| schedule.clock_unsafe | 回拨 / 前跳异常；偏差区间，不含异常原文 |

指标：ready_wait_quanta、queue_wait_seconds、wave_duration、expert/model_active、budget_reserved/charged。
再加 unknown_calls、context_bytes/truncations/denials、lease_conflicts、stale_fence_rejects、CAS_conflicts、storage_busy。
资源键使用宿主预定义低基数别名，图/任务/票据 ID 用于诊断查询而非指标标签。
公平用 ticket 超越次数测量；请求耗时与资源等待分开，不能把 budget 阻塞算成调度饥饿。
【已实现】`ReadService.get_task/get_graph/get_events` 显式投影安全字段；`EventPage.task_version` 是任务版本。
【Phase7 提议】保留这些字段与 `/v1` 解码；只更新 read_only 仓库以接受 v2，不额外公开正文或调度 payload。
【已实现】`PluginDescriptor.validate` 只允许 `plugins.py::EVENT_TYPES` 中的 task 转换事件，不会自动接受 schedule.*。
【Phase7 提议】MVP 不扩充该 allowlist，终态计数插件保持行为；调度诊断通过 inspect / 持久 journal 获取。
本地 task 通知仍 best effort；新增调度事件不借 EventBus.publish 重复写入 task_events。
控制台刷新、游标分页与插件溢出后补读继续以 SQLite 工作流历史为准；不承诺远程 schedule 流式订阅。
新增失败原因若进入 task.failed，必须扩展 events.failure_code 的精确 allowlist，禁止包含 prompt 的异常字符串。

## 13. 可独立合并的实施增量

本次不改下面文件；每一步未来 PR 都必须保留默认路径和完整发现的基线测试。

### 13.1 增量 A：契约、旁表迁移与只读兼容

改动文件：`core/models.py`、`core/interfaces.py`、`storage/sqlite.py`、`runtime/registry.py`、`readmodel.py`。
新增 `tests/test_phase7_schema.py`、`tests/test_phase7_profiles.py`；文档更新仅在未来实现 PR 内完成。
实现 v2 migrate、限额预检、冻结配置与管理图旁表的原子建图；执行开关仍关闭，不发新模型调用。
门槛：v1 行/事件逐项不变；迁移每个 DDL 点失败均全回滚；只读 v1/v2 同契约；未知版本零写入。
风险：executescript 隐式提交、位置 INSERT、旧控制台拒绝 v2；review 必须核对兼容矩阵。
回滚：停止新迁移；已迁移副本保留用新版只读查询，完整降级恢复 backup。

### 13.2 可选增量 B：严格共享调用账本、预留与 fenced 租约

改动文件：`storage/sqlite.py`、`tasks/engine.py`、`core/interfaces.py`、`gateway/mock.py`；新增 `admission.py`。
新增 `tests/test_phase7_admission.py`、`tests/test_phase7_leases.py`、`tests/test_phase7_call_recovery.py`。
实现 prepare/send/settle、未知调用隔离、lease heartbeat、ExecutionCommit 与 bounded mock 适配器。
先以独立离线 harness 验证，增强 Scheduler 入口仍关闭；不承诺现有 live adapter 已满足上界协议。
门槛：两连接/子进程容量与余额不超限，取消后费用仍计入，旧 fence 全拒绝，幂等结算不重复扣款。
风险：漏掉 `_advance_snapshot` 快路径、取消路径返还已发送费用、TTL 误释放许可。
回滚：关闭 harness / 新入口；保留账本对账，不删除 sent/unknown；A 的读组件可单独继续使用。

### 13.3 增量 C：FIFO 请求量子与默认路径兼容

改动文件：`scheduler.py`、`muse/controller.py`、`runtime/agent.py`、`core/models.py`、`core/errors.py`、`storage/sqlite.py`、`events.py`。
新增 `tests/test_phase7_fairness.py`、`tests/test_phase7_scheduler.py`；通过显式 execution 开启，无上下文绑定先验收。
实现 poll/inspect、持久 ticket、一次外部请求量子、阻塞报告和原有失败后代传播。
门槛：默认 Phase 2 原顺序/调用数全通过；增强 FIFO 不被新孩子/零延迟重试插队；资源不足不占工作线程。
必须验证 run 不再在无 retry_at 的预算等待任务上求空 min，且 run_ready 不睡未来定时器。
风险：量子拆分遗漏 review / summary 恢复，心跳被波次等待阻塞，终态后误入 ready。
回滚：拒绝新 managed submit；既有 managed 图需用相同 mode 恢复或可信取消，不能交回默认路径。

### 13.4 可选增量 D：安全父摘要与发布验收

改动文件：新增 `context.py`；修改 `scheduler.py`、`muse/controller.py`、`runtime/agent.py`、`storage/sqlite.py`。
新增 `tests/test_phase7_context.py`、`tests/test_phase7_properties.py`、`tests/test_phase7_compat.py`。
实现显式 bindings、脱敏/截断/冻结、三阶段一致渲染、诊断指标；不改 Phase 6 公共正文可见性。
门槛：注入/泄漏/UTF-8 截断与重启 digest 稳定；该可选增量的完成不再作为核心 MVP 前置。
实际实施顺序为 A→C（核心），再 D 或 B；B/C 的严格执行分支联调须完成后才能启用 strict_shared。
风险：把摘要当批准指令、漏算 system/context token、审查未见父内容、巨大文本先加载后拒绝。
回滚：停止带 binding 的新图；已经冻结的图继续用原 policy，策略不可用时阻塞并由宿主处理。
回滚不得临时删除上下文后继续执行，以免改变任务含义；完整 schema 降级仍走 backup。

## 14. 具体测试计划

以下新文件/用例名均为建议，不表示仓库现在存在；不用新增第三方依赖。
并发测试用 Barrier/Event 与子进程握手，不以“睡一会应该重叠”断言正确性。
恢复测试使用临时 SQLite、可注入 wall/monotonic 时钟、事务失败点，禁止依赖真实付费模型。
当前 MockGateway 的共享 script deque 只保证锁内分配，线程到达顺序不确定；并发三阶段测试需要按 call_id/stage 路由的有界替身。
新增替身至少包括 BoundedScriptGateway、双时钟 FakeClock、阻塞返回 Event、迁移 DDL failpoint、子进程 Pipe 握手；这些都尚未实现。
普通 OSError 注入只证明事务回滚；进程硬退出用 multiprocessing 子进程在 sent 持久提交后握手，再由父进程 terminate/join 和重开临时库。

### 14.1 必须保持的现有测试

- `tests/test_phase2_graph.py::GraphTests` 全部，包括 test_invalid_plans_create_nothing、test_parallel_diamond、test_wave_bound_and_order。
- 尤其保持 `test_newly_unblocked_node_competes_with_queued_roots`，它验证默认路径，不改为 FIFO 期望。
- 保持 `test_chain_loads_graph_once`、`test_cancel_during_work`、`test_revalidate_storage` 的现有断言。
- `tests/test_phase2_recovery.py::RecoveryTests` 全部，尤其 test_restart_every_stage、test_retry_and_event_rollback_together。
- 保持 `test_deadline_preempts_delayed_retry`、`test_zero_delay_with_exhaustion` 的精确 fake clock 行为。
- `tests/test_phase2_events.py`、`test_phase2_review.py`：提交后事件、重入、独立 reviewer 不回归。
- `tests/test_engine_storage.py::EngineTests` / `StorageTests` 全部，尤其 test_stale_version_prevents_mutation、test_all_state_pairs、test_invalid_commit_rolls_back_all_writes。
- `tests/test_invariants.py`、`test_runtime_core.py`、`test_reliability.py`：版本、终态、使用量与输入边界全部保持。
- `tests/test_phase6_readmodel.py`、`test_phase6_client.py`、`test_phase6_plugins.py`、`test_phase6_adversarial.py` 全部。
- 完整发现的当前 271 例及未来新增套件均须在实施时实际通过；本轮仅指定三套 34 例通过。

### 14.2 单元用例

| 建议文件 | 建议用例名与验证内容 |
| --- | --- |
| test_phase7_schema.py | test_migration_each_ddl_rollback：布局与 user_version 一起回滚 |
| test_phase7_schema.py | test_unknown_version_no_writes；test_v2_migration_idempotent |
| test_phase7_schema.py | test_v1_rows_and_event_order_unchanged；test_managed_submit_atomic |
| test_phase7_profiles.py | test_route_uses_original_prompt_only；test_restart_uses_frozen_profile |
| test_phase7_profiles.py | test_policy_digest_mismatch_creates_nothing；test_profile_does_not_copy_permissions |
| test_phase7_fairness.py | test_old_root_precedes_new_child；test_zero_delay_retry_rejoins_tail |
| test_phase7_fairness.py | test_review_and_summary_each_take_one_quantum；test_ticket_survives_reopen |
| test_phase7_fairness.py | test_resource_rejection_preserves_ticket；test_stale_generation_not_dispatched |
| test_phase7_admission.py | test_expert_and_model_atomic_all_or_none；test_exact_budget_fit |
| test_phase7_admission.py | test_quote_counts_system_context_and_feedback；test_price_overflow_rejected |
| test_phase7_admission.py | test_duplicate_receipt_is_idempotent；test_unbounded_gateway_rejected |
| test_phase7_admission.py | test_conflicting_receipt_rejected；test_usage_upper_violation_freezes_scope |
| test_phase7_context.py | test_only_bound_direct_completed_parents；test_unbound_parent_text_absent |
| test_phase7_context.py | test_redact_before_utf8_truncate；test_denied_export_never_falls_back |
| test_phase7_context.py | test_worker_review_summary_share_bundle；test_prompt_identity_unchanged |
| test_phase7_context.py | test_injection_cannot_route_or_grant_tool；test_public_reads_hide_bundle_and_digest |

### 14.3 集成、并发与恢复用例

| 建议文件 | 建议用例名与验证内容 |
| --- | --- |
| test_phase7_scheduler.py | test_managed_diamond_context_and_independent_failure：三阶段与 join 完整联动 |
| test_phase7_scheduler.py | test_default_wave_order_unchanged；test_run_reports_budget_block_without_attempt |
| test_phase7_scheduler.py | test_capacity_wait_has_no_worker_future_wait；test_run_ready_does_not_sleep |
| test_phase7_admission.py | test_two_connections_share_model_cap_and_budget：不同图争最后许可/额度 |
| test_phase7_leases.py | test_two_processes_only_one_owner；test_stale_owner_cannot_send_or_commit |
| test_phase7_leases.py | test_heartbeat_continues_during_slow_wave；test_release_does_not_remove_new_epoch |
| test_phase7_leases.py | test_backward_clock_blocks_takeover；test_forward_jump_quarantines_sent_calls |
| test_phase7_call_recovery.py | test_crash_before_sent_returns_reservation；test_crash_after_sent_charges_upper |
| test_phase7_call_recovery.py | test_unknown_does_not_release_capacity_on_ttl；test_remote_close_allows_new_retry |
| test_phase7_call_recovery.py | test_cancel_vs_response_each_stage：取消胜时状态不改，费用仍结算 |
| test_phase7_call_recovery.py | test_retry_vs_new_epoch_atomic；test_receipt_and_transition_rollback_together |
| test_phase7_call_recovery.py | test_old_owner_can_only_deposit_receipt；test_assignment_updates_ticket_version |
| test_phase7_call_recovery.py | test_all_task_checkpoints_managed：九状态及已提交 record 不重复 |
| test_phase7_context.py | test_restart_keeps_context_bytes_with_changed_exporter；test_policy_missing_blocks |
| test_phase7_compat.py | test_v2_readservice_sdk_same_v1_contract；test_terminal_plugin_counts_unchanged |
| test_phase7_compat.py | test_schedule_events_do_not_change_task_version_or_cursor；test_default_recovery_on_v2 |

### 14.4 属性测试与规模验证

`test_phase7_properties.py::test_seeded_dags_match_reference`：固定种子生成 DAG，参考解释器验证父完成先于子发送、失败传播。
`test_seeded_interleavings_preserve_ledger`：随机 cancel/send/settle/expire/reopen，逐提交验证余额、许可、终态与 fence 不变量。
`test_fifo_no_overtake_for_serviceable_ticket`：随机新孩子、重试和容量变化，记录每个旧 ticket 的超越次数。
`test_random_utf8_context_is_bounded_and_stable`：多字节字符、伪标记、控制字符与恶意名称，验证界限与序列化。
使用标准库 random + 可复现种子，失败输出操作轨迹；Hypothesis 可在后续经单独依赖决策后采用。
`test_large_graph_rejected_before_private_load`：超过任一限额时不物化正文、不发模型调用。
`test_wide_and_deep_graph_memory_bound`：10k/50k 宽图、深链、混合 retry；记录 tracemalloc 峰值及进程峰值内存。
性能比较用 bounded mock 最小合法响应，不把模型延迟混入算法开销；固定 Python/SQLite 版本和机器信息。
故障注入点至少覆盖 lease/prepare/send/engine event/record/receipt/context 的提交前后；检查没有半写或静默通知。

## 15. 备选方案与否决理由

| 备选 | 本期决定 | 理由与重新考虑条件 |
| --- | --- | --- |
| 名称 + 时间 aging + 用户 priority | 否决；选择 FIFO ticket | aging 依赖时钟，priority 增加公平定义；未来有明确 SLA / 优先级需求再设计加权策略 |
| 每个专家一个线程 semaphore | 否决作为共享限流 | 只保护单进程，review/model 交叉键不统一；可作为未来本地优化，不能替代账本 |
| 直接换 asyncio / FIRST_COMPLETED | 推迟 | 当前 gateway 同步，波次与恢复测试已有明确契约；先测请求量子下 straggler 开销 |
| Redis / Celery / 分布式队列 | 否决本期引入 | 增加运维与双持久化一致性；本期同机同库与一个 owner 足够，跨主机需求出现再比较 |
| 只加 graph lease、不存调用票据 | 否决 | 无法处理检查后暂停或调用后崩溃，预算与外部活动仍会重复 |
| 全图一次预留最坏预算 | 否决 | 大图/有限预算长期锁死额度，失败分支也占用；按调用预留更贴近实际，但要处理 unknown |
| 自动复制全部父 draft / 祖先结果 | 否决 | prompt 膨胀、权限混淆和泄漏扩大；先交付直接父摘要显式绑定 |
| 动态节点与条件边一起交付 | 推迟 | join/skip/图版本迁移会乘大状态空间，依赖本期稳定的 fenced 调度基础 |

## 16. 负责人需拍板的开放问题

| 决策 | 推荐 | 影响与默认处理 |
| --- | --- | --- |
| 增强模式是否成为默认 | 本期显式开启 | 保持 Phase 2 既有顺序；后续主版本再讨论默认 FIFO |
| 父内容首版是否允许原 result | 只允许 summary | 允许完整 result 需补导出/字段策略、请求上界与泄漏测试，不混入本期 |
| 货币单位与价格来源 | 首版一个 scope 一种货币，推荐 USD 微单位，宿主提供不可变保守价格 | 不做汇率换算；无可信价格表则不能声称严格成本上限 |
| 未知调用能否按 TTL 自动释放许可 | 不允许 | 优先保证安全与预算；没有远端闭合证据时接受阻塞和可信对账 |
| 必须支持哪些 live provider 的自动恢复 | 先 bounded mock + 一种明确支持幂等/闭合的适配器单独验收 | 现有兼容 HTTP gateway 不因协议名字就被视为满足该保证 |
| 同库默认图能否与 managed 图共用严格 scope | 严格宿主禁止绕过受控入口 | 默认兼容保留；全局承诺以所有相关模型调用都接入账本为前提 |
| 跨图公平是否列为上线门槛 | 本期否 | 本期每图公平、同库容量；多图长期抢占指标出现后设计库级仲裁 |
| 图大小与文本默认上限 | 采用 10k / 50k / 64 MiB 试运行 | 测量后调整；提高上限需同步内存、context 与记录空间门槛 |
| 是否允许在线提高 scope 预算 | 本期否 | 新 scope / 新图最易审计；后续需预算变更版本和授权模型 |
| 是否公布调度详情 HTTP API | 本期仅 Python inspect 与内部 journal | Phase 6 保持只读字段；公开 schedule API 需单独投影、分页与兼容设计 |

核心 MVP 按 A→C 推进；D 父摘要与 B 严格共享分别选择，不因文档保留其设计而自动扩大交付门槛。
strict_shared 未验收或人工解堵出口缺失时拒绝开启；核心单进程模式不宣称共享许可或成本安全。

## 17. 设计自查记录

- 已区分现有实现与提议；所有当前行为引用具体文件/符号，新 API、表、事件、测试均标为草案。
- 已纠正测试数字：当前发现 271 例，不把已知的 261 当成本工作树验证通过结果。
- 已区分 TaskGraph.ready 的辅助方法和 Scheduler._drain 的实际堆/计数热路径。
- 已保留默认名称顺序；FIFO 仅增强模式，避免与现有新解锁节点竞争测试矛盾。
- 已把并发/预算改为三阶段每次调用预留，避免只统计 worker 或整节点限流遗漏 reviewer。
- 已将调度诊断放独立 journal，避免破坏 task_events 数量、Task.version 和 Phase 6 游标语义。
- 已说明旧只读程序不支持 v2，不能把旁表增量误写成旧程序可直接兼容。
- 已补租约不能阻止外部网络的边界，unknown 不随 TTL 自动释放；未声称任意远端 exactly-once。
- 已限定直接父摘要、安全导出与三阶段统一渲染；工具授权不因上下文或 review 扩大。
- 已将动态编辑、条件分支、跨图公平、无限图及公共写 API 留给后续，实施/测试门槛仅覆盖本期范围。
- 重读时修正了测试类名和 INSERT 所属符号；统一 FIFO deque / timer heap 与复杂度，不把 heap 快照当有序队列。
- 已补 assignment 后票据版本更新、单任务活跃调用唯一约束、失去 fence 的收据投递与保守费用退款条件。
- 最后一轮补计 TaskGraph 排序成本和上下文转义字节，拒绝把远端“未找到”作为可释放未知许可的证据。

## 18. 第 2 轮逐项审查结论

| 审查重点 | 结论及修正入口 |
| --- | --- |
| 1. MVP 范围 | 原五项同时上线过大；核心只保留 FIFO/量子/阻塞报告；父摘要可选，严格共享四项成组，见 1、3、13 |
| 2. schema / 迁移 | 原 SQL 可建表但缺 CHECK/成员外键；改用下列实测 DDL；显式迁移、v2 不降版、完整回滚有备份后数据损失 |
| 3. lease / fencing | CAS 不能拒绝同版本旧 epoch；所有严格执行写入口同事务 fence；任何回拨阻塞，独立心跳，unknown 须有人工闭合路径 |
| 4. 公平 / 波次 | 仅有限返回前提下有量子无插队；波次慢请求影响墙钟；到期 retry 入尾，deadline 先本地终止，空波返回不空 min |
| 5. 父摘要 | 规范 UTF-8 JSON 字节截断，复用现有 summary 调用；结构转义不保证抗注入，reviewer 同样是不可信输入消费者 |
| 6. API | execution=None 保留旧方法调用形状与行为；新参数 keyword-only；所有计数 type(x) is int；严格图禁止不带执行凭据写入 |
| 7. 测试 | unittest + 标准库足够；新增双时钟、按票据路由网关、DDL failpoint、Pipe/Events 才能确定性验证，现有全局 script 不足 |

审查发现及代码草案见 `docs/phase7-patch-notes.md`；草案验证不等于 src 已实现。
