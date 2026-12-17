# ForgeMind 合并验收静态审查

审查日期：2026-12-16。
工作目录：仓库根目录。
状态：第 4 轮六项修复同步已完成；M-1、m-1 至 m-5 均已核验修复，本报告六项问题门禁转 Go，原结论已被后续修复取代。以下第 1–3 轮范围、问题证据、计数与 No-Go 为历史记录；本轮实测 27 个 test_*.py 文件、379 个 def test_ 定义，unittest discover Ran 379 tests，OK；未验证真实 provider 或真实浏览器。
版本基线：当前工作树 `0.2.0`，CHANGELOG 为 unreleased；不等同于已发布标签。

## 1. 审查范围与方法

### 1.1 范围

按指定顺序审查以下代码：

1. `src/forgemind/plugins.py`
2. `src/forgemind/sandbox.py`
3. `src/forgemind/tools.py`
4. `src/forgemind/service.py`
5. `src/forgemind/client.py`
6. `src/forgemind/scheduler.py`
7. `src/forgemind/memory.py`
8. `src/forgemind/events.py`
9. `src/forgemind/evaluation.py`
10. `src/forgemind/storage/sqlite.py`
11. `src/forgemind/tasks/engine.py`
12. `src/forgemind/gateway/openai_compat.py`
13. `src/forgemind/muse/controller.py`
14. `src/forgemind/runtime/agent.py`

第 2 轮追加完整阅读以下 11 个模块：
`bootstrap.py`、`readmodel.py`、`cli.py`、`_console.py`、`core/errors.py`、
`core/interfaces.py`、`core/models.py`、`runtime/registry.py`、`gateway/mock.py`、
`storage/__init__.py`、`tasks/__init__.py`，均位于 `src/forgemind/`。
逐模块结论见 3.6；发布命令核对另读 pyproject、安装脚本、Dockerfile、
两个实际 workflow、Compose、三个 examples 和性能脚本，不执行它们。
随后对照 `docs/plugins.md`、`docs/sandbox.md`、`docs/security.md`。
最后阅读 `docs/phase9-10-design.md`，检查修复与规划的归属关系。
`tests/` 仅检查文件名、`def test_` 数量及其名称表达的覆盖主题。

### 1.2 方法与限制

采用静态控制流、状态转换与异常路径分析。
第 1 轮完整阅读前述 14 个文件，第 2 轮扩大到上述 11 个模块并重读四项问题的调用链。
第 2 轮使用只读文本搜索、`sed` 和不导入项目的 `python3` 小脚本核对；第 3 轮先补迭代记录，再机器核对两文件引用、结构、计数与发布分组并修正文档。
不运行 `pytest`，不执行被审查代码，不安装依赖。
不修改其他文件，不 commit，不 push。
新增覆盖与命令依据均显式记录；外部实现未知时明确标注证据边界。
测试名称仅能证明主题被命名，不能证明具体断言与覆盖率。

严重度采用以下标准：

- Blocker：存在已确认的直接越权、严重破坏数据或无法安全发布的问题。
- Major：影响现有核心契约、状态或观测一致性，需要合并前修复。
- Minor：影响特定输入、异常路径或辅助工具，可独立安排修复。
- Nit：不影响行为的文字、样式或可读性问题。

不因某类风险被用户列出，就强行产生对应问题。
可信宿主代码拥有进程权限，不据此推导出未承诺的隔离保证。
“未发现确认问题”只说明本次静态证据不足，不代表已经证明安全。

### 1.3 未覆盖项

- 未系统审查其余未列出的源码模块、依赖锁及外部构建/runner 实现。
- CLI、控制台静态资源、bootstrap、readmodel、core、registry、mock 和两个导出模块已覆盖。
- 打包与两个 CI/release workflow 已核对静态命令和发布依赖，未验证实际产物或流水线运行结果。
- 未检查真实数据库数据、生产配置、文件权限或部署身份。
- 未执行网络请求、真实 E2B 作业、Linux 子进程或资源压力测试。
- 未测量线程调度、延迟、吞吐、内存峰值或文件描述符数量。
- 测试只核对名称及被引用处的短片段，未系统阅读函数体、fixture 或断言，未计算覆盖率。
- 未执行 unittest、pytest、构建、安装、commit 或 push。
- 未验证 Phase9/10 的新 runner、manifest、broker 或隔离机制。

### 1.4 结论摘要

结论：**No-Go**。必须先修复 M-1，恢复实时通知与已提交历史的一致性。
共确认 6 项问题；没有确认 Blocker，没有为凑数添加 Nit。
第 2 轮新增 m-4、m-5，原四项均保留原严重度；五个 Minor 的条件见第 3 节。

| 严重度 | 已确认数量 | 当前状态 |
| --- | ---: | --- |
| Blocker | 0 | 无确认条目 |
| Major | 1 | M-1 已修复并通过回归；原结论已被后续修复取代 |
| Minor | 5 | m-1、m-2、m-3、m-4、m-5 均已修复并通过回归 |
| Nit | 0 | 无确认条目 |
| 合计 | 6 | 六项历史问题均已修复；第 2 节证据正文保留，当前核验见 3.2 |

### 1.5 测试名称盘点

`find` 找到 22 个 `test_*.py` 文件。
`grep` 统计到 271 个 `def test_` 定义。
这些数字是文本定义数，不是测试运行数；参数化、skip 和收集结果未知。

| 测试文件 | 定义数 | 名称表达的主要主题 |
| --- | ---: | --- |
| `test_forgemind.py` | 8 | 完整循环、修订、状态机、乐观并发 |
| `test_engine_storage.py` | 7 | 状态组合、版本、事务回滚、数据库权限 |
| `test_runtime_core.py` | 8 | 模型边界、runtime、registry、默认对象隔离 |
| `test_cli_gateway.py` | 10 | 请求解析、端点、跳转、CLI、畸形回复重试 |
| `test_optimization.py` | 3 | 快照复用、runtime 持有输入、自定义 engine |
| `test_invariants.py` | 8 | engine 字段、回复契约、取消、usage |
| `test_phase2_graph.py` | 13 | DAG、原子提交、并行波次、阻塞传播 |
| `test_phase2_events.py` | 8 | 订阅快照、递归通知、持久化隔离、回滚 |
| `test_phase2_recovery.py` | 9 | 阶段恢复、延迟重试、期限、计数与回滚 |
| `test_phase2_review.py` | 15 | 取消竞态、嵌套事件、checkpoint、协调器 |
| `test_memory.py` | 15 | 独立验证、谱系、TTL、检索、跨连接去重 |
| `test_phase3_review.py` | 11 | 身份归一化、SQL 守卫、归属、验证竞争 |
| `test_tools.py` | 19 | 授权、批准、参数冻结、预算、并发预留 |
| `test_evaluation.py` | 19 | 固定评测、报告、失败、成本与延迟比较 |
| `test_sandbox.py` | 17 | provider 生命周期、超时、清理、并发预算 |
| `test_reliability.py` | 15 | usage、失败、取消、响应与期限 |
| `test_controller_edges.py` | 8 | 修订重试、拒绝持久化、预算与期限 |
| `test_phase6_readmodel.py` | 12 | 脱敏读取、分页、版本、期限与重开 |
| `test_phase6_client.py` | 25 | SDK 契约、分页、错误、传输与关闭 |
| `test_packaging.py` | 4 | metadata、入口、副作用与临时数据库 |
| `test_phase6_plugins.py` | 28 | 注册、投影、队列、异常、关闭与对账 |
| `test_phase6_adversarial.py` | 9 | HTTP 预算、认证、标签、期限与脱敏 |

已有名称显示对核心状态、插件线程和工具预算进行了较广泛布局。
名称不能证明已覆盖“调用方仍持有原始 payload”这样的特定别名路径。
第 3 节的测试是建议补充或核对的场景，不能直接断言现有测试缺失。

## 2. 问题清单

仅收录有具体代码证据、触发条件和实际影响的问题。
编号采用 `B-1`、`M-1`、`m-1`、`N-1`。
本节计数六项确认问题；其余观察放在证据边界说明中。

### 2.1 Blocker

无确认条目。
没有把可信进程内插件、显式 Local 执行或提议中的隔离功能当作已实现安全边界。

### 2.2 M-1：通知闭包持有可变原始事件，实时内容可偏离已提交历史

- 严重度：Major。
- 主定位：`src/forgemind/events.py:68`、`src/forgemind/events.py:77`。
- 关联定位：`src/forgemind/tasks/engine.py:118`、`src/forgemind/storage/sqlite.py:354`。
- 文档定位：`docs/plugins.md:95`，失败通知使用 journal 的精确 failure mapping。

证据：

`prepare_delivery()` 只复制 listener 集合，返回的闭包仍引用传入的 `event`。
`listener(deepcopy(event))` 发生在每个 listener 实际执行时，未在发布点冻结事件内容。
`TaskEngine` 创建事件时使用 `payload=payload or {}`，非空字典与调用方共享引用。
SQLite 在提交时通过 `json.dumps(payload)` 固定历史内容。
因此“复制每个 listener 的参数”只能防止 listener 修改自己的参数影响下一个 listener。
它不能阻止仍持有原始 payload 的调用方或宿主回调改变后续投递内容。
独立 `EventBus.publish()` 也先准备闭包，再持久化另一份 deepcopy，具有同类风险。

触发条件：

1. 调用方保留非空字典 `payload={"reason": "review rejected"}`。
2. 使用该字典提交一个合法的 `task.failed` transition。
3. 排在插件订阅前的普通宿主 listener，通过闭包修改原字典的 `reason`。
4. 插件 listener 随后执行，收到重新 deepcopy 后的已修改内容。

第三步可设为 `payload["reason"] = "token budget exhausted"`。
该场景不依赖概率竞态，也不要求修改 listener 收到的副本。
另外，持有原对象的线程在提交后、通知前修改内容，也会产生相同结果。

影响：

同一 event ID 的 journal reason 为 `review rejected`。
实时 observer 的 reason_code 却可为 `token_budget_exhausted`。
按 event ID 去重的统计会保留错误分类，无法靠“补读漏掉的 ID”自动纠正。
这破坏当前 live/history 契约，并非文档允许的 queue overflow 丢弃。
更一般地，独立 EventBus 的嵌套 payload 同样不能视为发布时快照。
本项没有声称 observer 能通过此路径修改数据库或取得额外权限。

第 2 轮补强调用链：`src/forgemind/tasks/engine.py:123` 准备闭包，
`src/forgemind/tasks/engine.py:125` 提交，`src/forgemind/storage/sqlite.py:309` 插入事件，
序列化后退出事务，再于 `src/forgemind/tasks/engine.py:138` 投递。
后订阅插件的 `src/forgemind/plugins.py:120` 才投影，
`src/forgemind/plugins.py:87` 调用 failure_code；历史读取则由
`src/forgemind/storage/sqlite.py:453` 映射已存 payload。
两者使用 `src/forgemind/events.py:26`、`src/forgemind/events.py:17` 的同一映射表，
错误来自输入内容漂移，而非两套映射不一致。
独立 publish 的先准备、后持久化、再投递顺序见 `src/forgemind/events.py:59`。

修复建议：

在 engine 接收边界复制 payload，使提交事件不再借用调用方的可变对象。
EventBus 在准备投递时冻结完整事件，所有 listener 从同一冻结快照复制。
独立 publish 的 persist 和 deliver 必须以同一冻结内容为依据。
保留现有“订阅集合先快照、事务成功后通知”的顺序。
不要把冻结推迟到某个 observer 入队时；那时 journal 已经固定。

置信度：高。共享字典、提交序列化和延迟 deepcopy 均在指定代码中直接可见。
验证方式：建议用两个顺序 listener 建立确定性用例，见第 3 节。
本次没有执行该用例。
第 2 轮结论：保留 Major；合法 FAILED 转换可从 CREATED 开始，不需要真实模型或并发线程。

### 2.3 m-1：HTTPError 路径缺少显式响应关闭

- 严重度：Minor。
- 主定位：`src/forgemind/gateway/openai_compat.py:107`。
- 关联定位：`src/forgemind/gateway/openai_compat.py:110`、`src/forgemind/gateway/openai_compat.py:119`。
- 对照定位：`src/forgemind/client.py:113`、`src/forgemind/sandbox.py:141`。

证据：

成功响应由 `with opener.open(...) as resp` 管理。
urllib 对 HTTP 4xx/5xx 以及被拒绝的跳转可在 open 阶段抛出 `HTTPError`。
此时上下文管理器尚未进入；不能依靠该 `with` 关闭错误响应。
`HTTPError` 属于 `OSError` 路径，并持有可关闭的响应流。
当前统一异常分支没有 close，直接抛出固定消息的 `GatewayError`。
`raise ... from None` 隐藏异常链展示，但不会清除 `__context__` 引用。

触发条件：

模型端点连续返回 HTTP 错误或跳转拒绝。
上层调用方保留捕获的 `GatewayError`，例如保存失败对象用于后续诊断。
原 `HTTPError` 与其响应流可通过异常上下文继续存活。
即使调用方不保存异常，也只能依赖对象回收时机，缺少确定的关闭点。

影响：

错误响应资源的生命周期随异常对象延长，可能积累打开的响应流和描述符。
该问题位于 provider 故障路径，成功请求的 `with` 不能覆盖它。
不宣称每次错误必然造成永久泄漏，也没有测量耗尽阈值。
Minor 的依据是资源滞留需要特定错误及对象生命周期条件。

修复建议：

单独捕获 `urllib.error.HTTPError`，在转为安全错误前显式关闭响应。
清理使用 finally 或等价的结构，保持原有固定错误消息。
关闭失败不应覆盖原来的 model request failure。
其余无响应对象的 transport 异常仍走统一错误分类。
不要为关闭响应而重发请求。

置信度：高，资源所有权路径明确；实际容量影响未测量。
建议用带 close 计数的真实 HTTPError 对象进行离线验证。
第 2 轮结论：保留 Minor。只确认未进入 with 的错误响应缺少确定关闭；
不把普通无响应 OSError 或所有拒绝跳转都断言为有打开描述符。
`src/forgemind/gateway/openai_compat.py:106` 创建 opener 后，open 抛错直接进入
`src/forgemind/gateway/openai_compat.py:110`；已进入 with 的读取/解码错误不能作为此触发的证据。

### 2.4 m-2：Scheduler 接受 NUL graph ID，已持久化 graph 无法通过 SDK 读取

- 严重度：Minor。
- 主定位：`src/forgemind/scheduler.py:19`、`src/forgemind/scheduler.py:106`。
- 持久化定位：`src/forgemind/storage/sqlite.py:183`。
- 读取定位：`src/forgemind/client.py:117`、`src/forgemind/service.py:54`。

证据：

`_name()` 只检查 string 类型和 `value.strip()` 非空。
例如 `"graph\x00A"` 符合这两个条件，因此可进入 `submit()`。
`create_graph()` 直接以参数绑定插入 graph ID，没有相应字符校验。
SQLite TEXT 可保存含 NUL 的字符串；参数绑定本身不会把它当成 SQL 代码。
Client 的 `_text()` 明确拒绝 NUL，graph 查询也经过此校验。
HTTP `_parameters()` 对解码后的 query value 同样拒绝 NUL。

触发条件：

宿主提交 `graph_id="graph\x00A"`，并提供普通合法的单节点 prompts。
提交和后续本地调度可以使用这个 ID。
同一 ID 交给 `Client.get_graph()` 时，在 transport 前即被拒绝。
手工发送 `%00` 也会被 HTTP query 校验拒绝。

影响：

创建端与读取端对 graph identity 的可接受集合不同。
成功持久化的 graph 无法经正常操作员 SDK 检索。
这不是 SQL 注入或路径穿越；影响是特定输入的接口一致性。
单个这样的 ID 不阻断其他 graph，因此定为 Minor。

修复建议：

在任何 graph/task 写入前统一 graph ID 校验，拒绝 NUL 并验证 UTF-8。
根据现有接口约束明确 ID 大小上限，避免创建不可编码或不可传输的身份。
保留普通 Unicode 名称，不把标识符统一降为 ASCII。
如需支持既有异常 ID，提供宿主侧迁移说明，避免悄悄改变其值。

置信度：高。创建与读取两端的直接条件可以静态比较。
本次没有创建数据库或调用 SDK。
第 2 轮结论：保留 Minor。补核 `src/forgemind/muse/controller.py:75` 的 new_task
只校验 prompt，`src/forgemind/muse/controller.py:81` 原样保留 graph_id；
`src/forgemind/scheduler.py:115` 创建任务后于 `src/forgemind/scheduler.py:117` 原子入库。
读取链为 `src/forgemind/client.py:294` → `src/forgemind/client.py:127` → _text，
HTTP 链为 `src/forgemind/service.py:81` → _parameters；不存在中间写入校验撤销此触发。
超长或不可编码身份是修复时应核对的邻接输入，不另计为已确认问题。

### 2.5 m-3：gateway_factory 初始化异常会中断整个评测 suite

- 严重度：Minor。
- 主定位：`src/forgemind/evaluation.py:287`。
- 关联定位：`src/forgemind/evaluation.py:296`、`src/forgemind/evaluation.py:328`。

证据：

`_run()` 首先执行 `factory(case)`，然后构造 controller。
用于记录 `error=True` 的异常处理只包围后面的 `controller.run(task_id)`。
factory 抛出的普通异常会直接离开 `_run()`。
`run_suite()` 在一个 tuple generator 中依次运行所有 case，没有逐 case 外层隔离。
因此某个初始化失败不会成为对应 Outcome，而会阻止后续 case 和完整 Report。

触发条件：

调用公开的 `run_suite(gateway_factory=...)`。
自定义 factory 在任一 case 初始化时抛出 `GatewayError`、`OSError` 或 `RuntimeError`。
该异常发生在 `generate()` 之前，因此无法被当前运行期 handler 收录。

影响：

单个 adapter 初始化错误使整套评测不可比较，后续案例没有结果。
这与运行阶段“坏 adapter 不隐藏后续 case”的设计意图不一致。
默认 ReplayGateway 路径不受影响，因此属于辅助工具的 Minor。
没有声称当前默认 suite 已经失败，也没有推断 bootstrap 的内部清理行为。

修复建议：

把 factory 创建纳入逐 case 的异常隔离范围。
初始化失败产生 `error=True` 的合法失败 Outcome，保留 case 名称及零调用数。
仍继续后续 case，并确保失败不能被计为预期 review rejection 的成功。
repository 只有在成功取得所有权后才由 finally 关闭。
不捕获 KeyboardInterrupt/SystemExit 等主动中断，不自动重试初始化。

置信度：高。异常处理范围和 suite 求值顺序均直接可见。
建议对首个及中间 case 分别注入 factory 失败。
第 2 轮结论：保留 Minor。默认 factory 正常路径没有此问题；失败发生在
`src/forgemind/evaluation.py:294` 的 try 之前，Report 还要求完整有序 suite
（`src/forgemind/evaluation.py:190`）。`src/forgemind/bootstrap.py:39` 已对成功打开后的
controller 初始化失败关闭 repo，本项不再把 bootstrap 清理列为未知，也不推断数据库泄漏。

### 2.6 m-4：控制台旧请求可覆盖新查询，Lock 后仍可重新显示快照

- 严重度：Minor；第 2 轮新增。
- 主定位：`src/forgemind/_console.py:186`、`src/forgemind/_console.py:196`。
- 关联定位：`src/forgemind/_console.py:169`、`src/forgemind/_console.py:210`、`src/forgemind/_console.py:223`。
- 证据：lookup 在 await 后直接更新共享 result/message，没有请求 generation 或取消校验。
  readEvents 在执行时从全局 current/cursor 构造 URL，返回后又直接追加到当前 DOM。
  submit、Refresh 均可启动新的 lookup；Lock 只清变量与 DOM，没有让已有 continuation 失效。
- 触发：先查询 graph A，在响应返回前点 Lock；原请求返回后，187–194 行仍追加 graph 表格，
  把 Locked 消息改为 Loaded。另一确定性顺序是先挂起 task A，再查询 B并显示 B，
  随后放行 A：旧 task 回写，readEvents 却使用 current.id=B，可把 B 的事件显示在 A 的快照下。
- 影响：切换查询会显示过期或混合身份的数据；Lock 的清屏承诺可被在途响应破坏。
  已发送请求的 Authorization 不能靠清空 token 撤回；没有证据显示数据发往其他 origin 或绕过服务认证。
- 修复建议：每次查询/Refresh/Lock 增加 generation；捕获本次 kind/id/cursor，
  每个 await 后、catch/finally 及 DOM/cursor 更新前检查 generation。使用 AbortController 取消旧请求，
  并仍保留 generation 检查；Load more 与同次查询绑定，防止旧 finally 改动新按钮状态。
- 置信度：高；异步读写点直接可见。浏览器表现未运行验证，严重度依据是辅助只读 UI 的特定交互错误。

### 2.7 m-5：旧性能脚本 mock 入口失效，HTTP fixture 会进入真实请求路径

- 严重度：Minor；第 2 轮核对发布命令时新增。
- 主定位：`docs/reviews/round5_bench.py:57`、`docs/reviews/round5_bench.py:58`。
- 关联定位：`docs/reviews/round5_bench.py:50`、`src/forgemind/gateway/openai_compat.py:106`、`src/forgemind/gateway/openai_compat.py:107`。
- 证据：脚本只 patch urllib.request.urlopen；generate 自行 build_opener 再调用 opener.open，
  不经过该 patch。fixture.invalid 是脚本的真实 endpoint，"fixture" 为合成 key，不是真实凭证。
- 触发：按第一轮 design 4.5 的命令直接运行脚本，到达最后的 HTTP fixture 测量段。
- 影响：不能得到可信离线 HTTP fixture 性能数据，会进入 DNS/网络路径并可能抛 GatewayError 中断，
  或度量真实请求而非固定 BytesIO；之前打印的热路径数字不能证明脚本整体成功。
  不断言特定 DNS/代理环境一定如何响应，也不声称正常产品调用受到影响。
- 修复建议：将离线替身接到 build_opener 返回对象的 open，或显式 stub opener.open，
  保持有界响应与 with 关闭语义；核对调用次数并让任何真实网络尝试立即失败。
  脚本修好前撤去可用性能门禁命令，标为【提议未实现】，不得用部分 stdout 判通过。
- 置信度：高；patch 目标与实际调用点不一致可静态确认，本轮未执行脚本或网络请求。

### 2.8 Nit

无确认条目。文字风格和排版不是本次合并阻断依据。

## 3. 合并门禁

### 3.1 决策与理由

第 4 轮当前结论：**Go（限本报告六项历史问题的修复验收）**。已复核六项代码与回归断言，完整 unittest discover 实测 Ran 379 tests，OK；Phase7 三文件连续两遍各 Ran 70 tests，OK。测试文件数 27、def test_ 定义数 379 为当前文本/AST 盘点，discover 数 379 为实际执行口径。控制台为 Node.js DOM/fetch harness，benchmark 为离线 fixture；没有真实浏览器、provider 或发布流水线验收结论。Phase7 增量 A 的尚未实现能力及 WAL/SHM 边界见 phase7-design 文首实施状态，不由本次六项 Go 推定完成。

以下保留第 1–3 轮历史门禁，**原结论已被后续修复取代**：

**No-Go：当前代码合并验收应暂缓。**
原因是 M-1 影响现有事件契约：同一已提交 event ID 可以对应不同的实时 failure code。
该问题能够用单线程、顺序 listener 触发，不能用“调度概率低”解释。
插件文档建议按 ID 对账和去重；内容已经错误但 ID 已出现时，补漏策略不足以修正。
修复属于现有 EventBus/TaskEngine 的对象所有权问题，不依赖新增插件生态。
没有确认 Blocker；No-Go 的唯一源码阻断项是 M-1。
本次没有测试运行结果，不能把本报告当成运行回归验收通过证据。

### 3.2 必须先修清单

第 4 轮核验：原必须先修项 M-1 及五个 Minor 均已修复，六项范围内无剩余先修项。对应代码与已运行测试如下；第 2 节问题证据正文保持历史原文。

| 编号 | 当前修复证据 | 已通过的回归测试 |
| --- | --- | --- |
| M-1 | events.py:56、72 使用同一冻结事件；tasks/engine.py:96 在 mutate 前复制 payload | test_phase2_events.py::test_event_payload_is_frozen_before_first_listener、test_standalone_publish_freezes_before_persistence_hook；test_phase6_plugins.py::test_plugin_failure_code_matches_journal_after_source_mutation |
| m-1 | gateway/openai_compat.py:111 显式 close HTTPError，关闭失败保持固定错误 | test_cli_gateway.py::test_http_error_response_closed_when_gateway_error_is_retained、test_rejected_redirect_error_response_is_closed |
| m-2 | scheduler.py:20 的 _name 拒绝 NUL/无效 UTF-8，建任务前调用 | test_phase2_graph.py::test_nul_graph_id_rejected_before_any_persistence、test_unicode_graph_and_node_names_round_trip_through_client |
| m-3 | evaluation.py:284 的 _run 将 factory/controller 初始化纳入逐 case 隔离 | test_evaluation.py::test_factory_failure_produces_outcome_and_runs_later_cases、test_factory_failure_is_not_expected_review_rejection |
| m-4 | _console.py:100、143、193 的 generation/AbortController 及 await 后失效检查 | test_console_generation.py::test_refresh_during_task_and_graph_lookup_ignores_all_old_outcomes、test_lock_during_task_and_events_aborts_and_ignores_all_old_outcomes；Node harness，非真实浏览器 |
| m-5 | docs/reviews/round5_bench.py:29 的 fixture patch 实际 build_opener，守卫真实网络入口 | test_round5_bench.py::test_full_script_exits_zero_with_all_fixture_calls_offline、test_fixture_uses_bounded_reads_and_closes_every_response；open/read/close 各 1050，network=0 |

以下保留原必须先修清单及当轮权限语境，**原结论已被后续修复取代**：

1. M-1：在发布边界拥有冻结事件，取消对原始可变 payload 的借用。
2. 确保 standalone publish 的 persist 与 deliver 使用同一份冻结内容。
3. 保持 transaction 失败不通知、订阅快照时点和嵌套通知顺序。
4. 核对或补充下列 M-1 场景，并在后续授权的代码修复验收中执行。

前三条是同一问题的修复验收条件，不另增加问题数量。
本轮只写审查文档，未实施源码或测试修复。
合并转 Go 的条件是 M-1 修复被代码复核，相关场景及既有事件/插件回归取得通过证据。
该条件不要求在本轮执行测试，也不授权修改范围外文件。

### 3.3 可延后清单

| 编号 | 可延后的理由 | 安排与限制 |
| --- | --- | --- |
| m-1 | 成功响应已有 with，问题集中于 HTTP 错误响应的所有权 | 独立修复；持续运行或保存异常的应用优先处理 |
| m-2 | 普通合法 graph ID 不受影响，创建及本地调度并非整体失效 | 独立收紧创建校验，并明确既有异常 ID 的处置 |
| m-3 | 默认 ReplayGateway 正常路径不受影响 | 在将 custom factory 用作 release gate 前修复 |
| m-4 | 影响延迟响应与切换/锁屏交互，未确认服务越权 | 操作员控制台使用前修复并验证旧响应不会回写 |
| m-5 | 旧性能脚本的 fixture 段失效，产品正常调用不受影响 | 性能发布门禁采用该脚本前修复；目前将该门禁标为未完成 |

可延后不表示已解决；这五项仍计入 Minor。
若发布流程依赖 custom factory 的完整报告，m-3 应升级为该流程的先修条件。
若应用长期保留失败异常对象，m-1 的处理优先级应相应提高。
这里的条件性优先级不改变本次统一严重度计数。

### 3.4 建议补充或核对的测试

以下为测试设计建议；未新增测试文件，未执行测试。
名称是建议名称，不是假称仓库中已经存在的测试。
只看过现有函数名，场景是否已经由现有函数体覆盖仍未确认。

**T-1：`test_event_payload_is_frozen_before_first_listener`**

- 建议位置：`tests/test_phase2_events.py`；对应 M-1。
- 场景：普通 listener 持有调用方 payload，在首个回调中修改嵌套字段。
- 断言：所有 listener 收到同一发布内容，journal 中 payload 与通知一致。
- 要点：直接修改原字典，不只修改 listener 参数的 deepcopy。

**T-2：`test_standalone_publish_freezes_before_persistence_hook`**

- 建议位置：`tests/test_phase2_events.py`；对应 M-1。
- 场景：persist hook 通过外部引用改变原 TaskEvent 的 payload。
- 断言：已记录快照与随后通知内容一致，原对象变化不影响该次发布。
- 要点：保留“persist 失败时不通知”的既有约束。

**T-3：`test_plugin_failure_code_matches_journal_after_source_mutation`**

- 建议位置：`tests/test_phase6_plugins.py`；对应 M-1。
- 场景：插件前的普通 listener 将原 reason 改为另一个 allowlisted reason。
- 断言：同一 event ID 的 live reason_code 与读取 journal 的 reason_code 相同。
- 要点：两种 reason 都合法，避免仅测 unknown mapping 而漏掉内容漂移。

**T-4：`test_http_error_response_closed_when_gateway_error_is_retained`**

- 建议位置：`tests/test_cli_gateway.py`；对应 m-1。
- 场景：mock opener.open 抛出带响应流的 HTTPError，保留转换后的 GatewayError。
- 断言：在 generate 返回异常前，响应流已关闭；对外仍是固定错误消息。
- 要点：检查显式 close，不借助 garbage collection 证明清理。

**T-5：`test_rejected_redirect_error_response_is_closed`**

- 建议位置：`tests/test_cli_gateway.py`；对应 m-1。
- 场景：禁止跳转产生带响应对象的 HTTPError。
- 断言：响应已关闭，没有第二次 HTTP 请求，没有把 bearer 发给新目标。
- 要点：保留已有 `test_bearer_requests_do_not_follow_redirects` 所表达的主题。

**T-6：`test_nul_graph_id_rejected_before_any_persistence`**

- 建议位置：`tests/test_phase2_graph.py`；对应 m-2。
- 场景：graph ID 含 NUL，其他 prompts 和 dependencies 完全合法。
- 断言：submit 抛出 ValueError，create_graph 未调用，没有 graph/task 部分写入。
- 要点：另加普通 Unicode graph ID 的正例，保证 Scheduler 与 Client 一致接受。

**T-7：`test_factory_failure_produces_outcome_and_runs_later_cases`**

- 建议位置：`tests/test_evaluation.py`；对应 m-3。
- 场景：factory 只在首个或中间 case 抛出普通初始化异常。
- 断言：完整有序 suite 仍有 Outcome，失败 case error=True、calls=0、success=False。
- 要点：后续 factory 与 generate 确实被调用，报告可序列化并比较。

**T-8：`test_factory_failure_is_not_expected_review_rejection`**

- 建议位置：`tests/test_evaluation.py`；对应 m-3。
- 场景：factory 在 reject case 初始化失败。
- 断言：不能因为 status=failed 就认定评测成功，不能产生虚假的 rejection_seen。
- 要点：区分初始化失败与实际审查拒绝。

**T-9：控制台响应顺序与锁屏验收（提议新增浏览器/JS harness；对应 m-4）**

- 以可手动放行的 fetch 替身依次模拟 A/B 逆序返回、Load more 与 Refresh 重叠、graph 查询中 Lock。
- 断言：只保留最新查询的 task/events/cursor；Lock 后旧响应、错误和 finally 都不改变 DOM 或按钮状态。
- 不假称 Python discovery 已覆盖这些 DOM 行为；需要记录浏览器版本和实际场景结果。

**T-10：性能脚本离线 fixture 验收（提议；对应 m-5）**

- 替身安装在实际 opener 调用点，计数 open/read/close，另让所有真实网络入口失败。
- 断言：完整脚本 exit 0、HTTP fixture 只读取固定 bytes、真实请求次数为 0。
- 只打印早期 benchmark 数字不算通过；本轮没有运行或修改脚本。

### 3.5 已核查但未列为缺陷的边界

| 观察 | 本次处理依据 |
| --- | --- |
| 模型请求可能超过 task deadline | `docs/security.md:53` 已说明预算在调用间检查；没有硬墙钟承诺 |
| E2B 总耗时大于单操作 timeout | `docs/sandbox.md:84` 明确说明 HTTP timeout 按操作生效 |
| Local 能读写宿主文件并联网 | `docs/sandbox.md:90` 明示，只允许可信代码；没有隔离承诺 |
| PluginHost shutdown 默认可无限等待 | `docs/plugins.md:114` 要求回调限 I/O，并提供 timeout 及 False 返回 |
| plugin queue overflow 丢通知 | `docs/plugins.md:103` 描述丢新事件，并给历史对账方法 |
| review 与工具批准不同 | `docs/security.md:10` 明确分离；没有将 review verdict 当 tool 授权 |
| budget/audit 不跨实例持久化 | `docs/security.md:11` 已说明，Phase10 新 ledger 是提议 |
| 原始 listener 抛 BaseException 可中断通知队列 | `src/forgemind/tasks/engine.py:144` 可见；主动中断下交付策略未明确，不据此增加问题 |

E2B 请求中的网络安全字段只能证明发出了请求，不能证明 provider 实际执行。
真实远程隔离和删除效果保持未确认，未将缺少外部验证记成当前实现 bug。
未发现指定范围内可确认的路径穿越或 SQL 注入链，不用未列出模块补推攻击链。

### 3.6 第 2 轮新增模块逐项结论

以下 11 个模块均完整阅读。无确认问题的模块也列明证据与边界，不以此宣称测试通过。

| 模块与两处核查点 | 结论 |
| --- | --- |
| `src/forgemind/bootstrap.py:23`、`src/forgemind/bootstrap.py:39` | 创建后 controller 初始化失败关闭 repo；默认 Mock 构造无确认异常路径缺陷。成功后的关闭由调用方承担。 |
| `src/forgemind/readmodel.py:82`、`src/forgemind/readmodel.py:120` | 读取异常在 handler 外重抛固定错误；游标格式、canonical 编码和页大小有校验。投影不含任务正文，未发现独立确认问题。 |
| `src/forgemind/cli.py:27`、`src/forgemind/cli.py:61` | serve 打开既有只读库并关闭 server/repo；单任务路径 finally 关闭 repo，失败终态返回 1。未发现独立确认问题。 |
| `src/forgemind/_console.py:99`、`src/forgemind/_console.py:223` | 数据通过 textContent 渲染，未发现确认 DOM 注入；异步查询失效与 Lock 问题确认 m-4，见 2.6。 |
| `src/forgemind/core/errors.py:5`、`src/forgemind/core/errors.py:17` | 异常类型均继承统一基类，无 I/O、状态变更或独立确认问题；错误正文由调用处负责。 |
| `src/forgemind/core/interfaces.py:26`、`src/forgemind/core/interfaces.py:37` | gateway 为同步协议；commit 明确 expected_version 与可选 record。Protocol 是类型契约，未声称运行时校验，无独立确认问题。 |
| `src/forgemind/core/models.py:95`、`src/forgemind/core/models.py:155` | 默认 usage/payload 用独立工厂；回复校验 text/UTF-8/count，拒绝 bool count。TaskEvent 可变性是 M-1 的关联证据，模型可变本身不另计缺陷。 |
| `src/forgemind/runtime/registry.py:49`、`src/forgemind/runtime/registry.py:82` | 默认 profile 和 capabilities 按实例复制；正分平手保留首项，无匹配优先 developer。自定义 profile 允许可变，roadmap 明示此限制，无独立确认问题。 |
| `src/forgemind/gateway/mock.py:17`、`src/forgemind/gateway/mock.py:30` | 锁内取脚本/记录调用，输出经过 ModelResponse 校验；脚本用完会回退 demo 回复，不是严格 replay，评测另用 ReplayGateway。无独立确认问题。 |
| `src/forgemind/storage/__init__.py:1` | 全文件仅一行：核对相对导入指向 sqlite；再次核对同一行显式同名重导出。没有第二个独立行号，无模块自身 I/O 或确认问题。 |
| `src/forgemind/tasks/__init__.py:1` | 全文件仅一行：核对相对导入指向 engine；再次核对同一行显式同名重导出。没有第二个独立行号，M-1 归属 engine，不重复计数。 |

新增命令依据中的性能脚本确认 m-5；其余打包/示例/workflow 仅完成静态命令核对。

## 4. 与 Phase9/10 的衔接

### 4.1 规划状态与当前修复的关系

`docs/phase9-10-design.md` 开头的状态声明将新接口和机制标为“提议未实现”。
本报告按当前工作树验收，不把设计稿中的目标当成现有功能。
现有 API 1 observer、ToolGateway 和 SandboxRouter 的修复应可以独立交付。
缺 manifest、签名注册表、独立 runner 或持久 ledger 不另计为本次 bug。

| 当前问题 | 独立修复 | Phase9 衔接 | Phase10 衔接 |
| --- | --- | --- | --- |
| M-1 | 必须在现有 EventBus/TaskEngine 修复 | P9-A 契约及 P9-C runner 都需要冻结投影 | 新审计或 broker 若消费事件，也应读取同一已提交快照 |
| m-1 | 在 OpenAICompatGateway 关闭错误响应 | 管理端未来网络请求应复用明确所有权规则 | provider 资源清理与 HTTP 响应关闭应分别验收 |
| m-2 | Scheduler 创建前统一 graph ID 校验 | 新 broker 引用任务/graph 身份时复用一致约束 | principal/job ID 应在入口规范校验，不让协议拒绝已接受身份 |
| m-3 | 评测逐 case 隔离 factory 失败 | conformance 报告不能因单例初始化失败失去剩余结果 | runner/provider 初始化失败也应产生明确失败记录 |
| m-4 | 查询/Refresh/Lock 后让旧 continuation 失效 | 管理 UI 若复用查询，按 generation 验证异步结果 | 属于 UI 一致性，不当作 runner/服务越权证据 |
| m-5 | 适配 benchmark 的实际 opener 入口并证明离线 | conformance/性能报告必须完整且使用真实 fixture | 新 runner 指标需要专用测量，不能由旧 HTTP fixture 代证 |

上表的后两列是后续设计建议，不表示那些组件当前已经存在。
不能等 P9-C 进程隔离后才处理 M-1；错误投影在进入 runner 前已经产生。
不能把 HTTPError.close 等同于删除远程 sandbox；二者管理的资源不同。
不能把 m-3 的离线评测完整性替代真实 runner 隔离测试。

### 4.2 Phase9 应承接的验收点

design 2.2「提议架构与安全不变量」提议不可变 delivery_id 与版本化事件协议。
ID 不可变还不够，必须保证对应投影内容也来自同一冻结提交快照。
P9-A 可将 T-1/T-2 的对象所有权场景纳入 API 1 契约底座。
P9-C 应增加投影在排队、RPC 编码和 runner 收到后保持一致的 golden case。
design 2.7「生命周期钩子与交付语义」允许 best effort 与 overflow，并要求 drop 计数。
这种允许不应涵盖“event ID 相同但成功投递了错误内容”。
design 2.12 的 event contract 已加入 T-3 对应的 live/history 内容一致性要求。
升级与回滚后按 event ID 对账，也应校验失败分类的一致性。

### 4.3 Phase10 应承接的验收点

design 3.4「执行流与资源限制」提议单一 monotonic deadline 和额外终止窗口。
这是新 runner 的硬期限目标，不能反向当作当前 controller 已经承诺的行为。
design 3.4 要求发送后 unknown 保留资源预留，禁止自动重试。
m-1 修复只增加错误响应清理，不应新增重放或退还外部费用的行为。
design 3.7「审计日志与逃逸面」提议结构化审计，事件内容冻结是其输入一致性的前提。
design 3.8「fail-closed 失败模式」要求 provider timeout/删除失败保留 ID 与预留。
当前 router 的内存日志不能承担该持久对账目标，需要独立实施及真实验证。
Local 全后代清理、network/FS 隔离和 cgroup 约束仍属于 P10-B。
本次只确认文档对现状的说明，没有验证这些提议的可执行性。

### 4.4 发布验收如何引用本报告

design 4.2 的回归门槛可引用第 3 节场景；本轮未执行这些命令。
design 4.5 的评测 baseline/candidate 比较需区分完整报告与中途异常，已撤去失效 benchmark 的可用门禁声明。
M-1 修复后可重新开展当前基线的合并验收，五个 Minor 按适用发布流程排序。
design 1.1 已逐项承接六个问题，2.14/3.10 给出可测里程碑；m-4/m-5 的适用验收见 T-9/T-10。
版本均为当前工作树 0.2.0/unreleased，observer API 1、HTTP v1 与提议的 API 2 各自独立。
新 Phase9/10 的隔离、签名和真实 provider 门槛仍须另出实施与验收证据。

## 5. 自查记录

### 5.1 行数与文件范围

第 1 轮为 504 行，第 2 轮为 634 行；扩展覆盖后不沿用初稿 350–550 行目标。
第 3 轮最终本文件 647 行、design 717 行，以本轮落盘后 `wc -l` 为准；两份文档均由不导入项目的 Python 文本脚本复核，三轮记录见文末「迭代记录」。
本轮写入目标只有 `docs/merge-acceptance-review.md` 与 `docs/phase9-10-design.md`。
未修改源码、其他文档、测试或配置，未 commit/push。
未执行 pytest、unittest、被审查代码、provider 请求或安装构建。
最终行数与引用边界通过只读文本脚本核对；未使用测试收集命令。

### 5.2 全量引用边界与逐文件语义抽查

脚本提取两文件所有字面 `path:line`，逐一读取目标文件并检查 1 ≤ line ≤ 总行数。
第 1 轮原记录为两文件共 166 处引用；本轮全量提取为 design 123 处、review 138 处，共 261 处，失效均为 0，按出现次数计。
文件存在与行号合法不等同于语义正确；下表为第 2 轮逐文件语义抽查记录，与新增模块表共同保留，当前机器结果另见文末「迭代记录」。
只含一行的两个导出模块无法抽查第二行，分别核对导入目标和同名重导出两点，明确此物理限制。
design 的十处文内行号改用明确节号，避免本轮扩写后漂移；该文件的状态与 2.2/3.4/4.5 内容均重核。

| 两处抽查定位 | 对应语义与结果 |
| --- | --- |
| `pyproject.toml:7`、`pyproject.toml:36` | 0.2.0 与唯一 forgemind CLI 入口，一致；构建依赖在第 2 行。 |
| `src/forgemind/__init__.py:1`、`src/forgemind/__init__.py:3` | 模块说明与 __version__=0.2.0，一致。 |
| `CHANGELOG.md:3`、`CHANGELOG.md:5` | 0.2.0 unreleased、working tree 变更范围，一致。 |
| `README.md:34`、`README.md:36` | 前者是 sandbox，后者才是 Phase 6 console/SDK；design 已纠正。 |
| `docs/roadmap.md:3`、`docs/roadmap.md:33` | 当前树 0.2.0、自动发现/持久投递未纳入，一致。 |
| `docs/phase7-design.md:3`、`docs/phase7-design.md:4` | 设计未实现、当前工作树而非标签，一致。 |
| `docs/phase8-design.md:3`、`docs/phase8-design.md:4` | proposed、以 Phase 6 后 checkout 为目标，一致。 |
| `src/forgemind/plugins.py:16`、`src/forgemind/plugins.py:203` | API major 1、批量校验后调用 factory，一致；完整读到投影/关闭。 |
| `docs/plugins.md:95`、`docs/plugins.md:103` | failure mapping 契约、overflow 丢新通知，一致；M-1 不属于允许丢失。 |
| `src/forgemind/tools.py:138`、`src/forgemind/tools.py:285` | allow 且非 deny、锁内预留，一致。 |
| `tests/test_phase6_plugins.py:100`、`tests/test_phase6_plugins.py:229` | 名称是无名称发现和 bounded FIFO 主题，一致；不当作运行证明。 |
| `src/forgemind/client.py:117`、`src/forgemind/client.py:222` | _text 的类型/NUL 检查、HTTP major 检查，一致。 |
| `src/forgemind/sandbox.py:201`、`src/forgemind/sandbox.py:234` | secure=True、finally DELETE；原第 199 行是 templateID，design 已纠正。 |
| `tests/test_sandbox.py:106`、`tests/test_sandbox.py:210` | no replay/refund、cleanup failure 主题，一致；未执行。 |
| `docs/sandbox.md:47`、`docs/sandbox.md:90` | provider 直调绕过 gateway、Local 留有 host FS/network，一致。 |
| `docs/security.md:10`、`docs/security.md:53` | review/工具批准独立、预算检查发生在调用间，一致。 |
| `Dockerfile:9`、`Dockerfile:17` | 无索引安装、health 只期待未认证 GET=401，一致。 |
| `.github/workflows/ci.yml:18`、`.github/workflows/ci.yml:26` | Python 3.10–3.15 矩阵、unittest discovery 命令，一致。 |
| `.github/workflows/release.yml:26`、`.github/workflows/release.yml:49` | build 命令、publish 依赖 ci/build，一致；未运行流水线。 |
| `scripts/check_install.py:20`、`scripts/check_install.py:54` | 唯一可选 --tag、读取自建 demo DB，一致；不校验指定恢复副本。 |
| `MANIFEST.in:3`、`MANIFEST.in:4` | 声明收录 docs 和 examples/scripts/tests，一致；实际制品未知。 |
| `src/forgemind/evaluation.py:287`、`src/forgemind/evaluation.py:328` | factory 在异常隔离外、按序生成完整 suite，一致。 |
| `src/forgemind/events.py:68`、`src/forgemind/events.py:77` | 只快照订阅集合、逐 listener 时才 deepcopy，一致。 |
| `src/forgemind/tasks/engine.py:118`、`src/forgemind/tasks/engine.py:138` | payload 别名、提交后延迟投递，一致。 |
| `src/forgemind/storage/sqlite.py:183`、`src/forgemind/storage/sqlite.py:354` | graph 参数绑定、事件 payload JSON 固定，一致。 |
| `src/forgemind/gateway/openai_compat.py:107`、`src/forgemind/gateway/openai_compat.py:119` | opener.open 的 with、异常转换缺 close，一致。 |
| `src/forgemind/scheduler.py:19`、`src/forgemind/scheduler.py:117` | graph 名仅非空检查、随后入库，一致。 |
| `src/forgemind/service.py:54`、`src/forgemind/service.py:81` | query 拒绝 NUL、graph route 调参数解析，一致；原第 56 行仅赋值，已纠正。 |
| `src/forgemind/muse/controller.py:75`、`src/forgemind/muse/controller.py:81` | new_task 校验 prompt 后保留 graph_id，一致。 |
| `docs/reviews/round5_bench.py:50`、`docs/reviews/round5_bench.py:57` | 合成 endpoint/key、仅 patch urlopen，一致，确认 m-5。 |

bootstrap/readmodel/cli/_console/core/registry/mock 及两个单行导出模块的两点语义见 3.6。
新引入的调用链行号逐条与代码文本核对；没有通过执行项目代码来推断结果。

### 5.3 计数与结论一致性

- 正式问题编号：M-1、m-1 至 m-5，六个且互不重复。
- 严重度：Blocker 0、Major 1、Minor 5、Nit 0，总数 6。
- 第 3 轮脚本实际提取 6 个问题编号标题，与摘要表的四类数量及合计 6 一致。
- 围栏：design 10 条/5 对，review 0 条/0 对，均无未闭合项；忽略代码块后标题跳级均为 0；design 发布分组 9/9 类齐全。
- 摘要表、问题标题、门禁和 Phase9/10 衔接的编号一致。
- 必须先修仅 M-1；五个 Minor 在可延后表中逐项对应，适用发布 gate 的条件单独说明。
- 测试名称盘点由本轮文本脚本重核：22 个文件、271 个定义，与上表逐文件及合计均一致，不解释为运行通过数。
- 十个建议验收场景均标为建议，未将其计入现有测试定义数；T-9 需要浏览器/JS harness。
- 确认问题与已说明限制分开记录，未将未验证能力计入严重度。
- 最终结论为 No-Go；本报告没有声称测试、线上或隔离验收通过。

本轮文档修正共 9 项（含补录），按独立文档问题计：两文件缺迭代记录（2）；design 开头轮次、1.1 结论轮次、5 节旧自查（3）；review 开头/方法轮次、5.1 旧行数与不存在的第 6 节、5.2 旧引用统计与不存在的第 6 节、5.3 缺机器结构/计数记录（4）。
本轮没有失效引用需要修改，没有新增源码问题；版本仍为当前工作树 0.2.0/unreleased，新 Phase9/10 能力仍为【提议未实现】。

所有行号针对当前源码；后续修复或重排后需重新核对，不沿用过期定位。

## 迭代记录

| 轮次 | 工作内容与审查结果 | 通道记录 | 落盘与核对记录 |
| --- | --- | --- | --- |
| 第 1 轮初稿 | 插件生态、沙盒、发布清单设计 + 14 模块合并审查；No-Go，Blocker 0 / Major 1 / Minor 3 / Nit 0 | 星驰多次 503；OpenMinds 超时；freegg 产出两文件：design 一次超时但已落盘，review 一次成功。 | design 669 行、review 504 行。 |
| 第 2 轮复核 | 扩大覆盖 11 模块、复核原 4 项、新增 m-4/m-5、修正引用；No-Go，Blocker 0 / Major 1 / Minor 5 / Nit 0 | 星驰 503；freegg 超时但已落盘。 | design 698 行、review 634 行。 |
| 第 3 轮最终验收 | 本轮：先补迭代记录，再机器核对引用、计数与结构，最后修正发现的问题；仍为 No-Go，Blocker 0 / Major 1 / Minor 5 / Nit 0 | 第 3 轮通道结果以外部汇报为准，文中不预断。 | 最终 design 717 行、review 647 行；引用分别 123/138 处、合计 261 处，失效均为 0；围栏分别 10 条/5 对、0 条/0 对，标题跳级均为 0；问题标题/摘要均为 6，发布分组 9/9；文档修正共 9 项（含补录）。 |
| 第 4 轮修复同步 | 六项修复同步 + Phase7 增量 A 对抗自查与补强；M-1、m-1 至 m-5 均已核验，六项门禁 Go；原结论已被后续修复取代，历史证据保留。 | 本地离线代码复核与实际 unittest，无外部通道调用。 | Phase7 增量 A 后 27 个 test_*.py 文件、374 个 def test_ 定义（AST 口径）；unittest discover Ran 374 tests，OK；Phase7 三文件两遍各 Ran 65 tests，OK。真实 provider/浏览器未验收。 |
| 第 4 轮补充复验 | 六项修复同步 + Phase7 增量 A 后全套复验；六项代码/回归证据再次核验属实，六项门禁 Go；原结论已被后续修复取代，第 2 节历史证据未改。 | 本地离线复核；本轮补强 inspect 损坏检测，新增 5 个 Phase7 回归方法。 | 27 个 test_*.py 文件、379 个 def test_ 定义（AST 口径）；unittest discover Ran 379 tests，OK，含原有非 Phase7 基线 309 例；Phase7 三文件连续两遍各 Ran 70 tests，OK（schema 19 / profiles 26 / scheduler 25）。Node.js v24.22.1 harness 实跑，真实 provider/浏览器未验收。 |
