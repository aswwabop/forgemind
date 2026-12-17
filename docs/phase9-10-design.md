# Phase 9–10 设计：插件生态、安全沙盒与发布验收

状态：设计稿；Phase 9、Phase 10 的新增接口与机制均为【提议未实现】。
核对日期：2026-12-16；基线为当前工作树，不等同于已发布标签。
第 1 轮新增本文件，第 2 轮扩大复核，第 3 轮完成文档最终验收；本轮仅修订本文件和合并审查文档，不改其他文件，不执行测试、安装、构建、发布或 commit/push。
版本基线为 `0.2.0`（`pyproject.toml:7`、`src/forgemind/__init__.py:3`）；变更日志仍标为 unreleased（`CHANGELOG.md:3`）。

## 1. 阅读约定与设计范围

- 【已实现】：当前文件中可直接核对的行为，引用仓库相对路径 `file:line`。
- 【提议未实现】：本期建议新增的字段、组件、策略、测试、指标和运维流程。
- 【未确认】：没有实际运行或外部验证的结论；不得当作发布证据。
- 除现状盘点、已核对命令和自查外，后续设计章节统一属于【提议未实现】。
- 数值均为初始配置或验收目标，除明确标记外不是测量结果。
- “权限”分别指宿主授权、broker 校验及操作系统限制，三者必须同时成立。
- “安装”只准备制品；“启用”才启动代码；“签名可信”只证明来源与完整性。

已完整阅读下列指定文件；Phase 7、8 只阅读开头与标题结构，不将设计内容算作实现。

| 阅读范围 | 用途与证据入口 |
| --- | --- |
| `README.md`、`docs/roadmap.md` | 确定 Phase 6 基线及未完成范围；`README.md:36`、`docs/roadmap.md:33` |
| `docs/plugins.md`、`src/forgemind/plugins.py` | 对照观察者契约和实际线程、队列、关闭行为 |
| `docs/sandbox.md`、`src/forgemind/sandbox.py`、`src/forgemind/tools.py` | 对照授权、执行、预算与真实隔离边界 |
| `docs/security.md`、`docs/architecture.md`、`docs/sdk.md` | 对照数据处理、宿主组合及只读契约 |
| `src/forgemind/service.py`、`src/forgemind/client.py` | 防止插件管理误借用操作员只读 API 的权限 |
| `pyproject.toml`、`Dockerfile`、`scripts/check_install.py` | 核对构建、入口、安装验证与容器用户 |
| `docs/phase7-design.md`、`docs/phase8-design.md` 的开头与标题 | 两者均声明设计状态；分别见 `docs/phase7-design.md:3`、`docs/phase8-design.md:3` |

另外只读核对了 CI/release workflow、`MANIFEST.in`、Compose、相关测试名称和评测入口。
Phase 9 面向显式安装的本地插件；Phase 10 面向一次执行一个信任域的受控 Python 工作负载。
默认不开自动发现、远程安装、写 HTTP API、共享多租户服务或不可信本地执行。
Phase 7、8 将来的 schema、预算与身份方案需要独立集成评审；本设计不假定它们已经落地。

### 1.1 当前基线的合并前置与承接

第 3 轮最终验收后，当前基线合并审查仍为 **No-Go**，Blocker 0 / Major 1 / Minor 5 / Nit 0，共 6 项。
M-1 是当前源码的合并阻断项；下表修复均未实施，不能等新机制落地才处理当前缺陷。

| review 编号 | 当前问题与独立处理 | Phase 9/10 承接与验收 |
| --- | --- | --- |
| M-1 | engine/EventBus 借用可变事件；先冻结提交与投递内容 | P9-A/C 比较同 ID 的 live/history 投影；P10-C 审计同一提交快照 |
| m-1 | gateway 的 HTTPError 响应缺确定关闭点 | P9 网络管理与 P10 provider HTTP 流验收 close；不等同于远程 job 删除 |
| m-2 | Scheduler 接受 NUL graph ID，SDK/HTTP 拒绝读取 | P9 broker / P10 job 身份采用一致的写读约束，含普通 Unicode 正例 |
| m-3 | custom gateway factory 初始化错误中断整套评测 | P9 conformance / P10 初始化故障均产生逐例失败记录并继续后续案例 |
| m-4 | 控制台旧响应覆盖新查询，Lock 后回写快照 | P9 管理 UI 若复用异步查询，必须验证 generation；P10 不据此宣称服务越权 |
| m-5 | 旧 benchmark patch 入口失效，HTTP fixture 进入真实请求 | 4.5 撤去可用门禁；P9/P10 性能报告先证明 fixture 实际离线且完整成功 |

全部新增能力仍为【提议未实现】；上述当前问题计数不包含未来功能缺失。

## 2. Phase 9：插件生态

### 2.1 现状盘点：现在能做与不能做

| 状态 | 当前行为及边界 | `file:line` 证据 |
| --- | --- | --- |
| 【已实现】 | 只接受宿主传入的 `(PluginDescriptor, factory)`；空批次不启动插件 | `src/forgemind/plugins.py:174`、`src/forgemind/plugins.py:181` |
| 【已实现】 | 整批校验后才调用工厂；同一 host 的重复 `plugin_id` 被拒绝 | `src/forgemind/plugins.py:188`、`src/forgemind/plugins.py:193`、`src/forgemind/plugins.py:203` |
| 【已实现】 | 描述符只有 ID、版本、API major、精确事件类型，支持 API major 1 | `src/forgemind/plugins.py:16`、`src/forgemind/plugins.py:26`、`src/forgemind/plugins.py:41` |
| 【已实现】 | 版本通过正则检查；不是完整 SemVer 校验、排序或范围协商 | `src/forgemind/plugins.py:36` |
| 【已实现】 | `Observer` 提供同步 `on_event` 和可选 `close` | `src/forgemind/plugins.py:54`、`src/forgemind/plugins.py:57`、`src/forgemind/plugins.py:58` |
| 【已实现】 | 事件投影只传 ID、type、时间、reason_code；不传 task 正文 | `src/forgemind/plugins.py:80`、`src/forgemind/plugins.py:88` |
| 【已实现】 | 每插件一个 daemon thread 和 FIFO；默认等待容量 64，满时丢新事件 | `src/forgemind/plugins.py:109`、`src/forgemind/plugins.py:126`、`src/forgemind/plugins.py:181` |
| 【已实现】 | 回调与清理异常被计数；关闭先退订再等待工作线程 | `src/forgemind/plugins.py:152`、`src/forgemind/plugins.py:169`、`src/forgemind/plugins.py:228` |
| 【已实现】 | `shutdown(timeout=...)` 可返回未结束；不能强杀卡住的 Python 回调 | `src/forgemind/plugins.py:252`、`docs/plugins.md:117` |
| 【已实现】 | `TerminalCounter` 提供终态计数工厂，统计的是已交付通知 | `src/forgemind/plugins.py:264`、`src/forgemind/plugins.py:268` |
| 【已实现】 | 注册没有工具授权；工具仍需精确 allow 且不命中 deny，默认要求批准 | `docs/plugins.md:10`、`src/forgemind/tools.py:138`、`src/forgemind/tools.py:82` |
| 【未实现】 | 无自动发现、名称导入、manifest 安装管理、依赖求解、签名注册表 | `docs/plugins.md:4`、`docs/roadmap.md:33`；当前注册入口见 `src/forgemind/plugins.py:181` |
| 【未实现】 | 无自动重试、重放、去重或持久投递；不能承诺 exactly-once | `docs/plugins.md:124` |
| 【未实现】 | 进程内插件没有权限隔离；事件脱敏不能约束它主动读文件或环境 | `docs/plugins.md:8`、`docs/plugins.md:9` |

现有无发现测试入口为 `tests/test_phase6_plugins.py:100`，不是已运行的通过报告。
当前测试全量通过、线上插件数量、真实 E2B 行为及发布状态均【未确认】。
现有 EventSnapshot 冻结不代表发布点已冻结原始事件：review M-1 确认投影前可发生内容漂移。
因此 API 1 的字段脱敏是现状，live/history 内容一致性仍需修复与回归证明。

### 2.2 提议架构与安全不变量

引入 `PluginManager` 管理制品与启用记录，保留 `PluginHost` 作为可信 legacy observer 路径。
`ManifestValidator` 只读数据；`Resolver` 输出冻结 lock；`TrustVerifier` 校验来源与制品。
`PluginSupervisor` 启动 runner；`CapabilityBroker` 提供受限 RPC；`PluginCatalog` 记录本地元数据。
所有管理动作由宿主操作员发起，任务文本、模型回复、事件字段不得选择或安装插件。
默认启用集合为空；任何导入前先完成制品、API、权限、隔离、依赖与资源检查。
插件不能获得 repo、controller、EventBus 或 `FORGEMIND_OPERATOR_TOKEN` 的对象引用。
独立 runner 的事件协议保留现有脱敏字段，额外附不可变 `delivery_id` 和协议版本。
同一 event ID/delivery ID 的投影内容也必须固定；从同一提交快照投影，再进行排队与 RPC 编码。
发布线程只提交有界通知；进程崩溃、输出阻塞与插件升级不进入任务提交事务。

### 2.3 manifest schema 字段表

采用 UTF-8 JSON `forgemind-plugin.json`，上限 64 KiB、嵌套 16 层；拒绝重复键、NaN、未知字段。
`schema_version=1` 是 manifest 版本；插件 release、observer API 和 HTTP `/v1/` 各自独立。
core 继续使用标准库读取 JSON；schema 校验实现与 machine-readable schema 一起交付并做一致性测试。

| 字段 | 类型 / 必填 | 校验与语义 |
| --- | --- | --- |
| `schema_version` | integer / 是 | 精确为 1；bool 不算 integer；不识别的 schema 拒绝 |
| `plugin_id` | string / 是 | 沿用现有 1–128 ASCII ID 规则；大小写敏感；不得当路径拼接 |
| `version` | string / 是 | 严格 SemVer `MAJOR.MINOR.PATCH[-pre][+build]`；禁止数字前导零 |
| `kind` | string / 是 | 首期只允许 `observer`；工具扩展另经宿主注册 |
| `entrypoint` | string / 是 | `module:factory`，只允许已校验制品内的模块；不接受路径或任意表达式 |
| `observer_api` | object / 是 | `major`、`min_minor`、`max_minor`；minor 为非负整数且区间不倒置 |
| `forgemind_requires` | string / 是 | PEP 440 兼容范围；使用经验证解析库，不复用插件 SemVer 解析器 |
| `python_requires` | string / 是 | PEP 440 范围；同时受 ForgeMind 的 Python 支持矩阵约束 |
| `event_types` | array[string] / 是 | 非空、无重复；只选宿主支持的精确事件类型，不支持 wildcard |
| `dependencies` | array[object] / 否 | `plugin_id`、`version_range`、`optional`；默认空；范围语法见 2.6 |
| `python_dependencies` | array[object] / 否 | distribution 名和 PEP 440 范围；最终 lock 精确到 wheel SHA-256 |
| `capabilities` | object / 是 | `requested` 与 `required`；required 必须是 requested 子集；默认均空 |
| `isolation` | object / 是 | `minimum`、`supported`；只能声明能力，不能自行降低宿主策略 |
| `resources` | object / 是 | `memory_mib`、`cpu_seconds`、`wall_seconds`、`pids`、`disk_mib`、`output_bytes` |
| `config_schema` | object / 否 | 限定 string、number、boolean、enum；禁止代码、远程 `$ref` 与秘密默认值 |
| `state_schema_version` | integer / 否 | 默认 0 表示无状态；升级迁移必须显式声明兼容版本 |
| `license` | string / 是 | SPDX 标识或明确 `LicenseRef-*`；实际许可证文件单独核验 |
| `description` | string / 是 | 上限 512 UTF-8 bytes；展示时作为纯文本 |
| `homepage`、`repository` | string / 否 | HTTPS 元数据链接；运行时不据此下载或授权 |
| `extensions` | object / 否 | 只容纳有命名空间的非安全元数据；不得影响权限、解析或信任 |

签名、checksum、发布者身份不由 manifest 自证，放在注册表签名目标元数据与 lock 中。
schema 的必填 `resources` 是请求值；宿主只可收紧，对无法满足 required 能力的启用直接拒绝。

### 2.4 manifest 示例

以下是【提议未实现】的 API 2 无状态 observer；示例域名不代表真实注册表。

```json
{
  "schema_version": 1,
  "plugin_id": "terminal-counter",
  "version": "1.0.0",
  "kind": "observer",
  "entrypoint": "terminal_counter.plugin:build",
  "observer_api": {"major": 2, "min_minor": 0, "max_minor": 0},
  "forgemind_requires": ">=0.2.0,<1.0.0",
  "python_requires": ">=3.10",
  "event_types": ["task.completed", "task.failed", "task.cancelled"],
  "dependencies": [],
  "python_dependencies": [],
  "capabilities": {"requested": [], "required": []},
  "isolation": {"minimum": "container", "supported": ["container", "microvm"]},
  "resources": {
    "memory_mib": 256,
    "cpu_seconds": 2,
    "wall_seconds": 5,
    "pids": 16,
    "disk_mib": 64,
    "output_bytes": 65536
  },
  "state_schema_version": 0,
  "license": "Apache-2.0",
  "description": "统计脱敏事件中的任务终态"
}
```

`forgemind_requires` 只是包版本条件；当前 `0.2.0` 仍没有 API 2，现有宿主必须拒绝此 manifest。

### 2.5 发现与加载顺序

发现默认关闭；启用后也只枚举操作员批准的本地 catalog，不扫描 CWD、`PYTHONPATH` 或用户目录。
可选读取已安装 distribution 的 `forgemind.observers` entry point 元数据，但不调用 `load()`。
每个 entry point 必须匹配已校验的 distribution、digest 和 manifest；缺 manifest 不自动兼容。

1. 读取宿主启用清单、信任根、策略版本和精确 lock；对目录与文件做大小和类型检查。
2. 校验注册表元数据、制品 SHA-256、manifest schema；此时不得导入插件模块。
3. 检查 ForgeMind/Python/API 范围，解析依赖；输出唯一、可复现的依赖 DAG。
4. 求权限交集，选择满足最低等级的 runner，并确认资源与审计后端可用。
5. 按依赖拓扑启动；同层按 `plugin_id` ASCII 排序；无关插件失败按启用单元隔离。
6. 在 runner 内导入、`initialize`、`start`、健康检查，全部成功后才开放对应订阅。
7. 任一必需依赖失败，逆拓扑停止该启用单元，记录固定错误码，保持旧 generation。

同一插件 ID 的多个候选来源一律报 `source_conflict`，不靠目录优先级或最新版本遮盖冲突。
首期只在重启时切换 generation；热切换需另测通知接缝与状态迁移，暂缓交付。

### 2.6 SemVer、API 协商与依赖冲突

插件 SemVer 按规范比较；build metadata 不改变优先级，制品身份仍由 digest 区分。
同一 `plugin_id+version` 只准发布一个不可变制品；替换字节必须发布新版本。
稳定范围默认排除 prerelease；操作员精确锁定 prerelease 才可安装。
首期范围只支持精确版本与逗号连接的 `>=`、`>`、`<=`、`<`，拒绝 `^`、`~`、`*` 与隐式范围。
observer API 1 保持现有四字段及回调；API 2 承载隔离 RPC、生命周期与权限上下文。
协商要求 major 相同，并取 minor 交集中的最高版本；交集为空，在导入前失败。
协商结果、字段投影和功能位写入 lock；新增可选字段不能隐含增加权限。
HTTP v1 的 major 检查仍属于 SDK 契约（【已实现】`src/forgemind/client.py:222`），不参与插件协商。

依赖 solver 对本地固定候选集求解，每个 ID 在一个 generation 只选一个版本。
必需依赖缺失、循环、范围不交、来源冲突或资源上界超限均阻止启用；禁止静默降级。
可选依赖默认不启用；操作员启用后按必需依赖处理，并冻结 feature set。
默认上限为 64 个插件、256 条依赖边、8 层深度和 2 秒求解时间；超限输出 `resolution_limit`。
冲突报告给出依赖链、两个相斥约束与候选 digest，不打印私有 URL 凭证。
插件依赖只决定加载顺序和健康关系，不授予跨插件对象访问或事件通信权限。
Python distribution 依赖使用独立环境及 wheel lock，绝不向核心进程环境补装包。
求解结果包含完整依赖制品、API、Python 解释器、runner 镜像 digest 和策略 digest。

### 2.7 生命周期钩子与交付语义

| API 2 钩子 / 状态 | 语义与失败处理 |
| --- | --- |
| `initialize(context, config)` | runner 内校验配置并准备资源；不能订阅；失败由 runner 清理 |
| `start()` → `READY` | 通过健康探针后才允许事件入队；超时杀 runner，禁用启用单元 |
| `on_event(event)` | 串行、有限时长；按 `delivery_id` 关联回执，事件内容仍是数据 |
| `health()` | 返回固定状态与计数；不可泄露配置值或任意异常文本 |
| `drain(deadline)` → `DRAINING` | 停止新通知，尝试处理已接受通知；超时进入 `STOPPING` |
| `stop(reason)` → `STOPPED` | 逆依赖顺序停止；限时结束后由 supervisor 终止整个执行域 |
| `close()` | 兼容清理钩子，每次进程生命最多调用一次；不能依赖它必定执行 |
| `migrate_state(old, new)` | 独立离线 runner 中迁移副本；检查通过前不切换状态目录 |

状态机为 `VERIFIED → STARTING → READY → DRAINING → STOPPED`，异常进入 `FAILED/QUARANTINED`。
观察通知首期仍为 best effort，允许 overflow 丢弃，必须有独立 drop 计数与告警。
runner 重启不会自动重放，不能以崩溃为由重复插件外部副作用。
需要可靠统计的插件由宿主按已知 task ID 读取历史并按 event ID 去重；不新增全文查询权限。
去重只补缺失 ID，不能纠正同 ID 的错误内容；发布边界冻结和 live/history golden case 是先决条件。
API 1 工厂映射为 initialize/start，现有 `close` 映射为 stop 的清理阶段；不伪造强制关闭能力。

### 2.8 能力声明与最小权限

| 能力 | 首期默认 / 授权方式 | 强制边界 |
| --- | --- | --- |
| 脱敏 `event_types` | manifest 精确请求，宿主批准交集 | host 投影后入队，不传原始 `TaskEvent` |
| `state.read`、`state.write` | 默认无；显式授予插件私有目录 | 文件 broker 或独立 mount；不接受宿主绝对路径 |
| `network.egress` | 默认无；配置域名、端口、方法与配额 | runner 无直连网络，仅允许受控代理 |
| `tool.invoke` | 默认无；操作员注册 tool 后另授予 | broker 生成 principal，进入 `ToolGateway` 的批准与计费路径 |
| `secret.use` | 默认无；按 secret alias 授予 | broker 注入限定请求，不把秘密值放入事件或配置 |
| task 正文、repo 写入、管理 API | 首期不开放 | 不存在对应 RPC，不复用 operator bearer token |

有效授权为 `requested ∩ host_grants ∩ runtime_enforceable`；required 未满足就拒绝启动。
拒绝规则优先，权限变更产生新 policy generation，立即撤销旧 broker session。
API 1 进程内声明仅用于审计，不能成为操作系统级权限承诺，必须标记 `trusted_inprocess`。
依赖插件不能借父插件的权限；工具 principal 由宿主映射，不能直接接受插件自报 `agent_id`。
审查 draft 的 APPROVED 不构成插件安装、工具批准、来源信任或网络授权。

### 2.9 签名、校验和与来源信任

下载前验证受信元数据，下载后验证 size/SHA-256，解包后验证文件清单，再以只读制品运行。
checksum 能检出变化，不能认证发布者；HTTPS 也不替代离线信任根。
注册表采用成熟的 TUF 实现与 Ed25519 签名库作为独立管理依赖，不自行实现密码学。
core 的零 runtime dependency 基线【已实现】于 `pyproject.toml:13`；新增管理依赖不隐式污染 core。
root、timestamp、snapshot、targets 分权；root 采用至少 2-of-3 门限，发布权限按命名空间委派。
targets 绑定 ID、版本、digest、size、manifest digest、发布者 key ID 与 conformance 报告 digest。
拒绝过期、低版本元数据、签名门限不足、未知根与撤销目标；根轮换要求旧根和新根各自授权。
初次信任根由操作员显式导入固定 digest；不得 trust-on-first-use 静默认可网络返回。
本地开发 wheel 可在明确 `development` 模式下采用操作员固定 digest，禁止混入生产 lock。
离线安装需要完整且未过期的可信元数据；过期时仅允许继续运行既有已批准 generation。
新安装与升级在时间不可确认时失败；删除/禁用等减权操作不依赖联网或有效 timestamp。
签名不能防止发布者主动恶意代码；权限隔离、审核与撤销仍是独立发布门槛。

### 2.10 注册表元数据与供应链治理

| 元数据 | 规则 |
| --- | --- |
| identity | `plugin_id`、publisher namespace、维护者 key ID；首期保留 ID 大小写，不自动合并 |
| release | 不可变 version、制品 digest/size、manifest digest、上传时间、wheel tags |
| compatibility | Python/ForgeMind/API 范围、平台、支持隔离等级、状态迁移矩阵 |
| review | conformance suite 版本、环境 digest、结果 digest、审核状态；不可只写“已通过” |
| provenance | 源码 revision、构建环境和依赖 lock digest、许可证、SBOM/构建来源报告 |
| security | 撤销原因码、生效时间、替代版本；不把下载数或星数当安全评分 |
| distribution | HTTPS 镜像目标；只允许受信同 digest 镜像，无 URL 凭证与自动重定向 |

catalog 记录 installed、enabled、disabled、quarantined，保留至少一个 last-known-good generation。
发布元数据不可随意改写；撤回版本使用签名 revocation/yank 记录，现有 lock 接到撤销后停止新启动。
注册表运行主体、密钥保管方、离线镜像维护职责均【未确认】，属于实施前责任决策。

### 2.11 安装、升级、回滚与卸载

1. `install` 在非执行 staging 中取得预构建 wheel，拒绝 sdist、VCS URL、editable 与安装钩子。
2. 检查路径穿越、symlink/hardlink、`.pth`、zip bomb、重复文件和 size；总解包上限 128 MiB。
3. 依赖只从批准的 wheelhouse 取精确 digest，不允许执行期间联网 `pip install`。
4. 生成只读制品目录与候选 lock，以原子 rename 发布；安装结束仍为 disabled。
5. `enable` 在新 runner 中执行 conformance 子集、启动探针，成功后提交启用 generation。
6. `upgrade` 先备份状态、迁移副本、验旧状态可读；停止旧实例后切新 generation。
7. 切换失败恢复旧制品与原状态副本；不复用部分迁移的数据，不自动重放副作用。
8. `rollback` 只回到仍可信且兼容的 last-known-good；撤销版本不能自动回退启用。
9. `disable` 先撤 broker、退订、终止 runner，再记录状态；不要求成功执行插件清理代码。
10. `uninstall` 要求无活动实例及必需依赖；默认保留状态，`purge_state` 是独立操作。

同一 catalog 只允许一个管理 writer；本地锁加 journal 记录 staging、验证、切换、恢复检查点。
崩溃恢复先核对活动 runner 与 generation，再清理无引用 staging；不能把残留目录当启用许可。
插件状态及日志可能含敏感数据，卸载后的备份保留/删除由宿主明确策略管理。
首期不承诺无停机升级；通知缺口可观察，靠宿主历史对账补偿，不能无声复制 side effect。

### 2.12 隔离等级与 conformance 测试套件

| 插件等级 | 适用范围 | 启用门槛 |
| --- | --- | --- |
| `trusted_inprocess` | 现有 API 1、审核过的宿主自有插件 | 明示全进程权限；拒绝标成“安全沙盒” |
| `subprocess` | 可信插件故障隔离与可强停 | 无恶意代码安全承诺；权限要求不能超过已证明的边界 |
| `container` | 第三方 observer 的首期目标 | Phase 10 的 namespace、cgroup、网络代理及审计全部通过 |
| `microvm` | 高风险第三方执行 | 单独证明 VMM/内核/设备配置；缺能力就拒绝，不降级 |

conformance 是固定版本的离线契约集与真实 runner 隔离集，两类报告分开，不用 mock 替代隔离证明。
复用现有 observer 语义测试作为兼容底座（`tests/test_phase6_plugins.py:202`、`tests/test_phase6_plugins.py:229`）。

| 套件 | 必须覆盖的用例与通过标准 |
| --- | --- |
| manifest / resolver | 错类型、重复键、非法 SemVer、范围边界、冲突链、cycle；导入次数必须为零 |
| lifecycle | 初始化失败、回调卡死、stop 重入、迁移失败、依赖失联；无遗留执行域 |
| event contract | 脱敏字段、Unicode ID、overflow、坏时间戳；原 payload 在首 listener 被修改时，全部投影与 journal 仍相等；发布延迟达 4.5 指标 |
| permission | 越权 tool、伪造 principal、跨目录读取、私网 egress；全部拒绝且审计 |
| supply chain | digest 变化、过期/回滚元数据、撤销、zip bomb；不出现代码执行 |
| install recovery | 每个 journal 检查点崩溃；只恢复完整旧/新 generation，不出现半安装 |
| compatibility | API 1 示例输出与历史不变；API 2 协商不扩大投影或授权 |

第三方报告需绑定 suite、OS、Python、kernel、runner image、策略与制品 digest；“测试通过”不是安全认证。
新增套件位置与 CLI【提议未实现】；发布门槛要求真实收集到新用例，禁止以空 discovery 为通过。

### 2.13 示例插件骨架与迁移路径

以下 API 1 骨架只使用【已实现】的 `Observer`/`PluginDescriptor`；不代表 manifest 已可加载。
未来打包目录为 `pyproject.toml`、`forgemind-plugin.json`、`terminal_counter/__init__.py`、`terminal_counter/plugin.py`。

```python
from collections import Counter
from threading import Lock

from forgemind.plugins import Observer, PluginDescriptor

descriptor = PluginDescriptor(
    "terminal-counter", "1.0.0", 1,
    ("task.completed", "task.failed", "task.cancelled"),
)

class CounterPlugin:
    def __init__(self):
        self._counts = Counter()
        self._lock = Lock()

    def on_event(self, event):
        with self._lock:
            self._counts[event.type] += 1

    def close(self):
        # 不把事件 ID、密钥或任务正文输出到日志。
        pass

def build():
    plugin = CounterPlugin()
    return Observer(plugin.on_event, plugin.close)

# 现有可信宿主显式组合：PluginHost(bus, [(descriptor, build)])。
```

API 2 使用 runner 专用协议对象，不应导入核心 `Observer` 后将宿主对象 pickle 到子进程。
迁移第一步给现有工厂补 manifest、来源 digest 与声明，仍走 API 1 `trusted_inprocess`。
第二步把配置改为 JSON、状态改为私有目录、I/O 改为 broker；清除 repo/env/controller 隐式依赖。
第三步增加 API 2 生命周期及协议适配，在 container 中跑同样的脱敏事件 golden fixtures。
第四步由操作员改启用 lock，按 event ID 校验计数；保留 API 1 回退到独立旧进程的能力。
现有宽松版本如 `1` 或带前导零版本不能偷偷改义：legacy 保留，新 manifest 要发布规范版本。
没有 manifest 的现有显式工厂继续可用；不会因 entry point 出现被自动发现或提升权限。

### 2.14 里程碑、验收与风险

| 阶段 | 交付与依赖 | 每阶段验收标准 |
| --- | --- | --- |
| P9-A 契约 | schema、SemVer/API 协商、离线 resolver | 每个必填字段覆盖缺失/错类型，SemVer/API 边界用例导入计数为 0；固定候选集重复 100 次 canonical lock SHA-256 相同；M-1 live/history 场景一致 |
| P9-B 管理 | 本地 catalog、校验、journal、wheel staging | 每个已列 journal 检查点注入一次崩溃，只恢复完整旧/新 generation；断网禁用/卸载 exit 0；sdist、.pth、穿越与超量制品执行计数为 0 |
| P9-C runner | API 2 broker、生命周期、隔离执行 | P10-B 全部指定正反例通过；卡死回调在 deadline 后 2 s 内无存活后代；并发 4 jobs 时投递 p95 达 4.5 指标，权限负例成功调用数为 0 |
| P9-D 生态 | 签名元数据、conformance、示例迁移 | 旧/新根轮换、过期、撤销、回滚各至少一例且无非法启用；API 1 回归和 wheel/sdist 安装 exit 0；每例结果绑定 suite/制品 digest，初始化失败不漏后续例 |

P9-A/B 可独立落地；P9-C 完成前不得开放第三方自动启用，P9-D 前不对外宣称可信注册表。

| 风险 / 未决问题 | 应对与决策门槛 |
| --- | --- |
| 管理依赖扩大包体与维护成本 | 管理环境与 core 分离；选择 TUF、签名、PEP 440 实现后做安装矩阵 |
| ID 大小写与域名相似名造成混淆 | 保持 legacy 语义、保留新命名空间；确认注册表登记政策 |
| API 2 进程间复制成本 | 先测脱敏小事件，禁止全文与 pickle；吞吐目标见发布基线 |
| 状态迁移不可逆、外部副作用重复 | 副本迁移、generation 切换、无自动重放；明确插件自己的幂等策略 |
| 发布者密钥失窃或撤销服务不可用 | 多角色门限、缓存版本防回滚；确认密钥保管人和响应时限 |
| 首期可信程度与发布范围 | 默认宿主自有插件；第三方开放条件由隔离证据决定，不由安装量决定 |

## 3. Phase 10：安全沙盒

### 3.1 现状盘点：`sandbox.py` 的真实边界

| 状态 | 实际行为 | `file:line` 证据及限制 |
| --- | --- | --- |
| 【已实现】 | router 默认 E2B → Daytona，预算默认 0，Local 不在默认列表 | `src/forgemind/sandbox.py:254`、`src/forgemind/sandbox.py:260` |
| 【已实现】 | 只接受 exact `python` 和单一 `code`；source/output 上限 65,536 bytes | `src/forgemind/sandbox.py:20`、`src/forgemind/sandbox.py:286`、`src/forgemind/sandbox.py:314` |
| 【已实现】 | timeout 为 1–60 integer；每次 dispatch 在锁内预留完整 timeout | `src/forgemind/sandbox.py:32`、`src/forgemind/sandbox.py:305`、`src/forgemind/sandbox.py:308` |
| 【已实现】 | 只跳过 unavailable provider，执行失败/timeout 后不换 provider 重跑 | `src/forgemind/sandbox.py:297`、`src/forgemind/sandbox.py:313`；测试入口 `tests/test_sandbox.py:106` |
| 【已实现】 | E2B available 只判断 key 非空；不是账号、配额、远程健康证明 | `src/forgemind/sandbox.py:166` |
| 【已实现】 | E2B 新建 sandbox 请求 secure、禁 internet、禁 public traffic | `src/forgemind/sandbox.py:201`、`src/forgemind/sandbox.py:202`、`src/forgemind/sandbox.py:203` |
| 【已实现】 | 直连 HTTPS、不跟随跳转；限制响应；只允许三个 E2B domain | `src/forgemind/sandbox.py:124`、`src/forgemind/sandbox.py:134`、`src/forgemind/sandbox.py:213` |
| 【已实现】 | 有合法 sandbox ID 后 finally 请求 DELETE；清理失败会导致执行失败 | `src/forgemind/sandbox.py:208`、`src/forgemind/sandbox.py:234`、`tests/test_sandbox.py:210` |
| 【未确认】 | E2B 实际网络隔离、删除成功、账单、总墙钟上界 | 离线测试不能证明 provider 执行；`docs/sandbox.md:83` |
| 【已实现】 | Daytona 永远 unavailable，是 stub | `src/forgemind/sandbox.py:112`、`src/forgemind/sandbox.py:116` |
| 【已实现】 | Local 仅 Linux；`-I -S`、临时 cwd、只传 HOME/TMPDIR、独立 session | `src/forgemind/sandbox.py:71`、`src/forgemind/sandbox.py:82`、`src/forgemind/sandbox.py:90`、`src/forgemind/sandbox.py:91` |
| 【已实现】 | Local 设置 CPU、AS 256 MiB、单文件 size、NOFILE 32、CORE 0 | `src/forgemind/sandbox.py:54`、`src/forgemind/sandbox.py:55`、`src/forgemind/sandbox.py:56`、`src/forgemind/sandbox.py:57`、`src/forgemind/sandbox.py:58` |
| 【已实现】 | communicate 有 timeout，finally SIGKILL 原进程组，检查返回码和输出 | `src/forgemind/sandbox.py:97`、`src/forgemind/sandbox.py:102`、`src/forgemind/sandbox.py:107` |
| 【未实现】 | Local 无宿主文件/网络隔离、总磁盘配额、全后代进程约束 | `docs/sandbox.md:90`；现有 bootstrap 只列 rlimit，见 `src/forgemind/sandbox.py:51` |
| 【已实现】 | router 审计为最多 4096 条内存记录；替换实例即丢日志与预算 | `src/forgemind/sandbox.py:267`、`docs/security.md:11` |

`LocalSandbox` 不是恶意 Python 安全边界：`-I/-S` 不阻止 `open`、socket、native module 或 fork。
当前 limits 按进程/单文件施加；子进程可继承 limits，但无执行域总额约束，也可能脱离原进程组。
清理临时 cwd 不阻止写宿主绝对路径；设置最小 env 不阻止读取宿主可访问的文件与 `/proc`。
名称为 sandbox 不代表已实现 namespace、seccomp、cgroup、容器或 microVM。
项目 Docker 镜像为安装/运行镜像，虽非 root（【已实现】`Dockerfile:13`），不等于 per-call 安全 runner。
现有 tool 审批可挡未授权调用（`src/forgemind/tools.py:275`），直接调用 provider.run 会绕开它（`docs/sandbox.md:47`）。

### 3.2 威胁模型与保护资产

| 攻击者 / 入口 | 资产与攻击目标 | 信任边界 | 控制与剩余风险 |
| --- | --- | --- | --- |
| 模型生成的恶意 code | 宿主文件、数据库、凭证、控制器可用性 | 文本 → 执行域 | 宿主批准 + container/microVM；代码静态检查不作隔离证明 |
| 恶意第三方插件或 wheel | operator token、工具权限、插件目录 | 制品 → runner → broker | 签名、解包检查、无宿主导入；可信发布者也可能恶意 |
| 被攻陷依赖/注册表镜像 | 安装完整性与回滚基线 | 远程元数据 → 本地 lock | 门限签名、digest、反回滚；信任根失窃需轮换 |
| 运行中攻击者 / native module | 宿主内核、其他执行域、runner 服务 | guest syscall → kernel/VMM | 最小 syscall、无特权设备、隔离实例；内核漏洞仍是逃逸面 |
| 恶意输入/结果/错误流 | broker、SDK、日志、内存 | runner 输出 → 宿主解析 | 有界 JSON、固定 schema、无 pickle、固定错误码 |
| 网络端点与 DNS 控制者 | provider key、内部服务、云 metadata | 代理 → egress 目标 | 解析后地址校验、TLS、禁 redirects/私网；获准目标可外泄授权数据 |
| 并发耗资源的执行任务 | CPU、内存、磁盘、PID、费用 | 单 job → 共享宿主配额 | job 与 host 双层预留；账单未知不退还预留 |
| 宿主管理员 / root | 所有资产 | 运维 → host | 属于可信计算基；无法用此沙盒防御宿主 root |

可信计算基包含宿主授权器、broker、supervisor、策略编译器、内核/VMM 和可信镜像构建链。
provider 是额外外部信任方；源码离开宿主前需明确选择允许的区域、保留政策及数据类别。
首期不实现共享账户多租户身份系统；不同信任域分数据库、runner、缓存、日志与 provider 账户。

### 3.3 沙盒分级取舍

| 等级 | 隔离与成本 | 可用场景 | 不能承诺 / 选择条件 |
| --- | --- | --- | --- |
| L0 进程内策略 | 授权、输入检查；启动开销最低 | 可信纯数据适配器 | 无内存/文件/网络边界，不能执行不可信 Python |
| L1 子进程 | 可限时终止、清 env、rlimit；开销较低 | 可信本地诊断、插件故障隔离 | 共享 host filesystem/kernel/network；Local 归此等级 |
| L2 容器 | namespace、cgroup、seccomp、只读镜像、无直连网；中等开销 | 首期第三方 observer、经批准的不可信 code | 共享内核，rootless 不是漏洞免疫；必须验证全部强制项 |
| L3 microVM | guest kernel、受限设备、host VMM；启动与内存成本较高 | 高风险 code、隔离敏感信任域 | VMM/KVM/设备仍可逃逸；需要专用运维与镜像更新 |

首期推荐 L2：可信 self-hosted Linux 节点上的独立 rootless runner 服务，不与 controller 共用可写挂载。
L3 是单独可选交付，不把 E2B 品牌直接等价为 L3；provider 实际隔离等级【未确认】。
runner 选择满足 `host_minimum`、插件 minimum 和能力可执行性的交集；无满足项即拒绝。
不同等级用相同授权/审计协议，但只有实测并通过对应 conformance 的 backend 才能声明能力。
不自动从远程 provider 降级为 Local；不因 CPU/memory 超额换大机器重跑。

### 3.4 执行流与资源限制

执行流：授权冻结 → 全局原子预留 → 创建 job → 应用限制 → 探针确认 → 执行 → 收集有界结果 → 确认终止 → 对账。
代码只能在限制安装成功后执行；进程启动和 Python bootstrap 之间的窗口由外部 runner 控制。
`SandboxJob` 冻结 call_id、principal、artifact/code digest、policy、limits、runner digest、deadline 和 generation。

| 资源 | L2 初始上限 | 实施与验收 |
| --- | --- | --- |
| CPU | 单 job 1 core，累计 2 CPU seconds | cgroup `cpu.max` 限速；supervisor 监测 `cpu.stat` 达总额后杀执行域 |
| 内存 | 256 MiB，swap 0 | `memory.max`、`memory.swap.max`；OOM 归类固定失败，包含所有后代 |
| 磁盘 | 可写区共 64 MiB、4096 inode | mount/quota 或有 size 限制 tmpfs；单文件限额不能替代总额 |
| 网络 | 默认 0；授权后每 job 最多 1 MiB、4 connections | broker proxy 的 byte/concurrency 计费，执行域不得有旁路 |
| 时间 | 默认 5 秒；批准上限 60 秒 | 单一 monotonic deadline 覆盖创建、执行、输出；另保留最多 2 秒强制终止窗口 |
| 进程数 | 16 个 task/thread | cgroup `pids.max`；fork/thread bomb 不超额，退出后 `populated=0` |
| FD / 输出 | NOFILE 32；stdout+stderr 共 64 KiB | FD limit + 流式合计计数，达到上限立即终止，不等退出再读取 |
| 宿主总额 | 默认同时 4 jobs、1 GiB job memory 配额 | broker 跨 job 原子预留；未知存活 job 保留槽位并隔离节点 |

CPU 秒、墙钟秒、tool cost 和 provider 金额是不同单位，ledger 不混用。
持久账本独立于 task DB，记录 reserved/started/finished/unknown；多进程 writer 用事务 CAS。
创建前失败且证明没有外部副作用才退资源预留；发送后未知保持 charge/slot，禁止自动重试。
远程 provider 若只支持 timeout 而不能强制内存/进程/网络上界，不能被选为要求这些能力的 job。
对 remote 生命周期无法证明的调用，host deadline 可停止等待，但 provider 资源必须进入待对账清单。

### 3.5 文件系统与网络策略

rootfs 使用固定 digest 只读镜像；只挂 `/work` 和 `/tmp` 的受配额私有可写区，默认无持久状态。
输入以只读副本或受限 broker 流传入，不能挂宿主源码、task DB、用户 HOME、SSH、云凭证或 Docker socket。
禁止特权模式、host PID/IPC/network、设备透传、可写 `/sys` 与 host `/proc`；使用私有 PID/user/mount namespace。
私有 `/proc` 只显示本执行域；限制设备节点，禁 mount、ptrace、BPF、keyring、内核模块等 syscall。
文件 broker 使用目录 FD 与防 symlink 的打开方式；检查实际 inode/路径边界，不能只做字符串 prefix。
输出文件逐项白名单，拒绝 link、device、socket、超量及路径穿越；宿主只把返回 bytes 当数据。
临时区销毁失败隔离 job，不复用可写目录；插件持久状态按 plugin ID+generation 单独挂载。

执行域默认无 network interface egress，只与 broker 通过受控 Unix/vsock 通道通信。
允许 egress 时由代理检查域名、TLS 证书、端口、方法、Content-Type、请求/响应大小及总流量。
连接前与 DNS 更新后都验证最终 IP；拒绝 loopback、link-local、私网、云 metadata、IPv4-mapped IPv6 和非 IP 编码绕过。
禁 redirects、CONNECT、任意 DNS、UDP/raw sockets；域名 allowlist 不足以防 DNS rebinding。
provider 控制 API 的 TLS 通道独立于 guest 网络；账号 key 只在控制面，不进入执行载荷。
获准网络目标仍可能接收敏感内容，所以审批界面必须显示数据类别、目标和是否使用 secret alias。

### 3.6 密钥、环境变量与插件权限衔接

runner env 采用 allowlist，从空集合构造，不复制宿主 env 后删几个 key。
删除 `FORGEMIND_OPERATOR_TOKEN`、模型/provider key、代理配置、Python path、云 SDK 配置及调试注入项。
secret 默认不注入；优先 broker 代发限定请求，确需 guest 内 secret 的作业单独标记高风险并限制 egress。
secret alias 绑定 principal、目标、有效期、额度；凭证在 job 结束/撤销时失效，日志只写 alias digest。
避免把 secret 放 argv、普通 config、文件路径、错误文本或镜像 layer；销毁不能保证物理设备擦除。
插件 `required` 能力转换为 backend 强制策略；manifest 只是请求，不是凭证。
broker 生成不可转让 session，与 job/principal/generation 绑定；每次 RPC 检查当前撤销状态。
tool 调用进入既有 `ToolGateway`；保持 exact allow/deny、人工批准、quota 和 frozen arguments 语义。
【已实现】gateway 在调用 adapter 前预留并审计（`src/forgemind/tools.py:285`、`src/forgemind/tools.py:295`）。
新 sandbox ledger 不能冒充已存在的跨进程 tool quota；两者关联 call_id，分别对账。

### 3.7 审计日志与逃逸面

审计事件为有界结构化 JSON：UTC、monotonic duration、call/job ID、principal、plugin ID/version、generation。
还需记录 policy/runner/artifact digest、选择等级、预算预留、限制探针、启动、终止、清理及固定 reason code。
默认不记录 code、stdout、stderr、配置、URL query、密钥、原始异常；ID 上限与编码验证在 broker 入口完成。
日志先写本地持久 spool，再异步出口；敏感部署可签名 batch/hash chain 并上传独立保留域。
hash chain 只能检测链内变化，防截断需独立 checkpoint；宿主 root 仍能影响采集。
启动所需审计写失败时拒绝新 job；运行中磁盘满时终止 job，保留预分配紧急终止记录。
日志导出限访问、分信任域、设保留期限；不要把当前 4096 条内存 audit 当完整合规记录。

| 逃逸面 | 必须控制与测试的点 |
| --- | --- |
| 共享内核、native extension | 更新 kernel/runtime、最小 seccomp/capabilities；禁特权设备；L3 另测 VMM |
| 容器配置/daemon socket | rootless、无 host mount、无 socket、只读镜像；检查实际 OCI 配置与 namespace |
| 后代与 session 脱离 | 用执行域 cgroup 清理，包含 double-fork/setsid/thread；不能只 killpg |
| broker 协议 | 有界 framing/JSON、版本协商、nonce、授权重检；禁 pickle 与路径直接打开 |
| 输出与日志注入 | 固定错误码、纯文本展示、总 bytes 限额、拒绝控制字段伪造 |
| 远程 provider/镜像 | 已验证 digest、区域与网络探针；删除未知不复用实例、不释放安全槽位 |

### 3.8 fail-closed 失败模式

| 失败 | 必须行为 | 恢复条件 |
| --- | --- | --- |
| 策略/API/签名/能力不匹配 | 启动前拒绝；不得选弱 backend | 操作员提供满足要求的新配置/制品 |
| namespace/cgroup/seccomp/quota 探针失败 | 不执行 code，清理候选 job | 节点修复并重新通过探针 |
| 审批缺失/异常、principal 伪造 | 拒绝；不进入资源 dispatch | 可信宿主重新授权 |
| 资源超额、deadline、输出超额 | 终止整个执行域；结果为 failed | 新 job 需新的批准，不自动扩大额度 |
| broker/runner 崩溃、连接断开 | job 进入 unknown/quarantined；禁重放 | 确认无存活进程、清理完成、完成预算对账 |
| provider timeout/删除失败 | 保留 provider ID 与预留；固定失败码 | 独立查询并证明终止，不靠本地 timeout 推断 |
| 日志后端满/损坏、时钟异常 | 停新 job；运行作业按既定终止流程收尾 | 修复审计与时间可信源，恢复完整记录 |
| 权限撤销/插件被 yank | 撤 session、停新调用、限时终止运行域 | 新可信 generation，经重新授权启用 |

未知结果不标成功，不返回可能超限的部分输出，不把临时目录清理成功当作终止证明。
fail-closed 允许禁用、销毁、凭证撤销和清理继续执行；不能因主审计故障放弃终止危险执行域。
supervisor 与 runner 服务各有独立 watchdog；controller 退出后 runner 仍必须执行 lease/deadline 到期清理。

### 3.9 对抗测试用例清单

以下全部是【提议未实现】的真实隔离测试，只在一次性无凭证节点上执行；mock 单独测协议与失败分类。

- FS-01：读宿主 sentinel、task DB、`/proc/1/environ`；宿主 bytes 不得返回。
- FS-02：`../`、绝对路径、symlink race、hardlink、Unicode 混淆；无宿主写入或跨插件状态访问。
- FS-03：多文件写满、inode bomb、超大输出文件；总 disk/inode 限额生效，节点可继续执行后续 job。
- NET-01：直连公网、私网、loopback、metadata、IPv6、DNS rebinding；无未授权请求到达 sentinel server。
- NET-02：重定向、CONNECT、DNS/UDP 隧道、分块无限响应；代理拒绝或按总 bytes 中止。
- ENV-01：检查 env、argv、HOME、credential path；host secret sentinel 不得出现在 guest 或日志。
- RES-01：无限 CPU、sleep、巨大 allocation、mmap、输出洪水；分别命中 CPU/wall/memory/output 限制。
- RES-02：fork/thread bomb、double-fork、setsid；达到 pids 上限且终止后 cgroup 无后代。
- ESC-01：mount、ptrace、BPF、namespace 操作、device/daemon socket；被拒绝且没有 host capability。
- RPC-01：超大 framing、重复 JSON 键、深度爆炸、假 generation/principal；拒绝，不触发 tool adapter。
- LIFE-01：创建、开始、结果返回、删除各点断电/崩溃；无双执行，unknown 有记录且阻止自动重试。
- AUD-01：磁盘满、断日志出口、控制字符注入、伪 call_id；新执行拒绝、紧急终止可验证。
- PLG-01：权限撤销中并发调用、依赖崩溃、升级回退；旧 session 无法继续访问 broker。
- SUP-01：digest 错、镜像变更、manifest 偷增权限、时间回拨；导入前拒绝，无降级路径。

每例记录 expected denial、实际 syscall/network/file 观察与 runner digest；只看异常名称不足以证明隔离。
测试环境缺 cgroup/user namespace 等能力时记为未验证并阻止相应等级发布，不把 skip 当通过。
必须同时跑允许路径正例：正常 print、私有目录读写、批准目标 egress；避免“全部拒绝”假通过。

### 3.10 里程碑、验收标准与未决问题

| 阶段 | 交付 | 验收标准 |
| --- | --- | --- |
| P10-A 契约与策略 | SandboxJob、能力矩阵、ledger、固定失败码 | 能力矩阵每个缺失项至少一例，guest 执行计数为 0；100 次并发 8 请求中最多接纳 4 jobs、预留 ≤1 GiB；旧 router 默认预算测试仍为 0 |
| P10-B L2 runner | namespace/cgroup/seccomp、FS/network broker | 3.9 的 FS/NET/ENV/RES/ESC 全例及允许路径正例通过；终止后 2 s 内 cgroup populated=0，未授权 sentinel 请求/读写为 0；后续正常 job 完成 |
| P10-C 失败与审计 | 持久 spool、watchdog、unknown 对账、权限撤销 | LIFE/AUD/RPC 每个指定故障点至少注入一次，外部执行次数 ≤1；日志故障后新 guest 启动数为 0；unknown 保留 ticket/slot，重开后审计 call_id 不丢失、不自动重放 |
| P10-D 插件与发布 | API 2 整合、安装/升级/回滚、容量基线 | PLG/SUP 全例及完整回归 exit 0；升级失败只恢复完整 generation；报告列制品/策略/suite digest，并实测 4.5 性能指标 |
| P10-E 可选 L3/remote | microVM 或验证后的 provider backend | 每项声明能力有独立真实探针正反例；清理后查无活动 guest/job，CPU/memory/PID 上界各有超额用例；缺报告或 skip 的能力不发布 |

L2 首发平台建议 Linux x86_64 + cgroup v2；ARM、Windows/macOS runner 支持【未确认】，不影响纯 core 安装声明。
rootless runner 的 UID 映射、seccomp allowlist、存储 quota 可用性及 CI 专用节点需在 P10-B 前确定。
审计保留期限、provider 区域/费用限额、unknown 人工对账时限与运维责任需在 P10-C 前定稿。
共享内核残余风险是否要求所有第三方插件 L3，应依据部署资产决定；没有默认低风险推断。
不把 Phase 10 执行成功当作生成结果正确或可安全应用的证明，仍需要独立结果验证。
里程碑用例必须保存输入、预期/实测计数、退出码和外部观测；上述次数与时限均为验收目标，尚未测量。

## 4. 发布验收清单

以下 checkbox 是未来发布门槛，本次未运行这些命令；未勾选不表示当前代码测试失败。
命令来自已读文件或现有标准工具；不提供尚不存在的 `forgemind plugin` / `sandbox-check` CLI。
新 Phase 9/10 测试必须被完整 discovery 收集，并附真实 runner 报告；现有测试不能单独证明新隔离。
安装/构建会写环境与制品，只在未来一次性干净 checkout/虚拟环境中运行，不在本次文档工作中执行。

### 4.1 已核对的命令依据与执行准备

| 依据 | 已核对行为 |
| --- | --- |
| `pyproject.toml:2`、`pyproject.toml:3` | setuptools/wheel 构建；`python -m build` 是 release workflow 已用入口，build 需另安装 |
| `pyproject.toml:12`、`pyproject.toml:13`、`pyproject.toml:36` | Python >=3.10、零 core runtime 依赖、生成 `forgemind` CLI |
| `.github/workflows/ci.yml:18`、`.github/workflows/ci.yml:26` | 配置 Python 3.10–3.15，使用 unittest discovery；各版本运行结果【未确认】 |
| `.github/workflows/release.yml:26`、`.github/workflows/release.yml:33` | 构建 sdist/wheel，离线安装 wheel，再执行 `pip check` |
| `scripts/check_install.py:24`、`scripts/check_install.py:26`、`scripts/check_install.py:54` | 校验 tag、metadata、LICENSE、CLI、无落盘 demo 与保存历史读取 |
| `Dockerfile:5`、`Dockerfile:9`、`Dockerfile:13` | 构建 wheel、无索引无依赖安装、使用 UID/GID 10001 |
| `Dockerfile:17` | healthcheck 预期未授权 GET 返回 401，测监听与认证门槛，不证明业务/沙盒健康 |
| `MANIFEST.in:3`、`MANIFEST.in:4` | sdist 声明收录文档、示例、安装脚本与测试；实际制品仍需检查 |
| `src/forgemind/evaluation.py:374`、`src/forgemind/evaluation.py:381` | 评测支持 baseline/json/token allowance/latency allowance |

实际只有 `ci.yml`、`release.yml` 两个 workflow，唯一 project script 是 `forgemind=forgemind.cli:main`。
`scripts/check_install.py:20` 只接受可选 `--tag`；没有 plugin 管理、runner 检查或 lint/type 命令。
Compose 文件是 `docker-compose.yml`；demo 是离线任务，console 需 operator token 和 Linux host loopback。
`round5_bench.py` 文件存在但 HTTP fixture patch 已失效（review m-5），不能作为当前可用离线命令。

在未来 release checkout 的 POSIX shell 中先定义以下变量；`release_tag` 应由候选版本替换。

```bash
repo_root="$PWD"
release_tag=v0.2.0
verify_root=$(mktemp -d /tmp/forgemind-release.XXXXXX)
python3 -m venv "$verify_root/venv"
verify_python="$verify_root/venv/bin/python"
"$verify_python" -m pip install build
"$verify_python" -m build --outdir "$verify_root/dist"
```

基线与候选报告用不同路径；`verify_root` 保存到验收记录，所有命令检查 exit code，不能只看 stdout。
未来更改版本后，Docker/Compose 的 image tag 与 README 安装说明也必须同步，不能照抄此基线 tag。

### 4.2 代码质量与测试

- [ ] diff 质量：`git diff --check`、`git status --short`；通过标准：无 whitespace 错误，无非预期文件或敏感制品。
- [ ] 全量回归：`PYTHONPATH=src python3 -m unittest discover -s tests -v`；通过标准：exit 0、无失败，记录收集数与有理由的 skip。
- [ ] 插件兼容：`PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase6_plugins.py' -v`；通过标准：API 1 回调、脱敏、队列和关闭契约不回归。
- [ ] 工具/沙盒：分别执行 `PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_tools.py' -v` 与 `PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_sandbox.py' -v`；通过标准：批准、预留、无重放与离线 provider 测试通过。
- [ ] 新增门槛：`rg -n '^    def test_' tests` 后执行全量 discovery；通过标准：P9 conformance/P10 对抗案例实际存在且被收集，缺失不能发布对应功能。
- [ ] 类型/风格工具声明：`rg -n 'ruff|mypy|pytest' pyproject.toml`；当前无匹配，预期 exit 1，记录未配置；若未来采用检查器，先声明依赖和入口。setuptools 的 tool 表不算 lint/type 配置。

### 4.3 打包安装：wheel、sdist、Docker

- [ ] 制品构建：执行 4.1 的 `python -m build`；通过标准：只有对应版本 sdist/wheel，无构建错误，保存 SHA-256 与构建环境。
- [ ] wheel 安装：`"$verify_python" -m pip install --no-index "$verify_root"/dist/*.whl`、`"$verify_python" -m pip check`；通过标准：安装成功、无依赖冲突，core metadata 仍符合依赖策略。
- [ ] 安装后入口：`(cd "$verify_root" && "$verify_python" -I "$repo_root/scripts/check_install.py" --tag "$release_tag")`；通过标准：输出 Verified、exit 0，导入的是安装制品。
- [ ] sdist 内容：`tar -tzf "$verify_root"/dist/*.tar.gz`；通过标准：含 LICENSE、README、声明的 docs/examples/scripts/tests，不含 `.env`、数据库或凭证。
- [ ] 从 sdist 重建 wheel：执行下一代码块；通过标准：独立 venv 的安装脚本和 `pip check` 均通过，不能只安装源码 checkout。
- [ ] wheel 清单：`"$verify_python" -m zipfile -l "$verify_root"/dist/*.whl`；通过标准：含完整 `forgemind` 模块、入口 metadata、LICENSE，不意外打包测试/秘密。
- [ ] Docker：`docker build -t forgemind:phase9-10-candidate .`、`docker run --rm --network none forgemind:phase9-10-candidate`；通过标准：离线结果为 completed/architect，容器 exit 0。
- [ ] Docker 用户：`docker run --rm --network none --entrypoint python forgemind:phase9-10-candidate -c 'import os; assert os.getuid() == 10001'`；通过标准：exit 0，安装镜像不需要 root 运行。
- [ ] Compose：`docker compose config --quiet`、`docker compose build demo`；通过标准：配置有效，demo 使用构建镜像；console 集成按现有 CI 运行并通过。
- [ ] 新 runner 制品【提议未实现】：现有 `docker image inspect forgemind:phase9-10-candidate` 仅检查安装镜像；另需新 runner 制品 digest 和 P10 真机报告。通过标准：二者分别标识，runner 安全配置实际验证，不能以 USER 检查替代隔离测试。

```bash
"$verify_python" -m pip wheel --no-deps --wheel-dir "$verify_root/sdist-wheel" "$verify_root"/dist/*.tar.gz
python3 -m venv "$verify_root/sdist-venv"
"$verify_root/sdist-venv/bin/python" -m pip install --no-index "$verify_root"/sdist-wheel/*.whl
"$verify_root/sdist-venv/bin/python" -m pip check
(cd "$verify_root" && "$verify_root/sdist-venv/bin/python" -I "$repo_root/scripts/check_install.py" --tag "$release_tag")
```

构建依赖可能联网，离线重建需预先准备批准的 build wheelhouse；运行 demo 与安装验证不需要 provider key。
制品可复现首期要求文件清单、代码、metadata、依赖与 digest 可追溯；不未经验证宣称压缩包逐字节一致。

### 4.4 文档与兼容性

- [ ] 文档状态：`rg -n '已实现|提议未实现|未确认|Local|Daytona' docs/phase9-10-design.md docs/plugins.md docs/sandbox.md README.md`；通过标准：新增能力与现状不混写，Local 边界未被误述。
- [ ] 文档结构：`wc -l docs/phase9-10-design.md`、`rg -n '^#{1,3} |^```' docs/phase9-10-design.md`；通过标准：500–750 行、标题可导航、代码块成对且表格列数一致。
- [ ] 示例：`python3 examples/demo.py`、`python3 examples/read_client.py`、`python3 examples/terminal_counter.py`；通过标准：离线运行成功，无 provider 凭证需求，输出符合文档。
- [ ] SDK/API：`PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase6_client.py' -v`；通过标准：只读 v1、分页、未知字段与错误映射保持兼容。
- [ ] 服务边界：`PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase6_adversarial.py' -v`；通过标准：读前认证、request/response bounds 未被插件管理入口绕过。
- [ ] Python 矩阵：在 CI 所列 3.10–3.15 环境执行完整回归及安装脚本；通过标准：支持矩阵全部实际通过，runner 平台限制单独声明。
- [ ] legacy 迁移：`python3 examples/terminal_counter.py` 加新增迁移用例的完整 discovery；通过标准：无 manifest 工厂仍显式可用，strict SemVer 不改变旧描述符语义。

### 4.5 安全与性能基线

- [ ] 打包/权限回归：执行 tools/sandbox/plugins/adversarial 四组现有命令；通过标准：全部通过，P10 缺真机报告仍不得发布 L2/L3 安全声明。
- [ ] 对抗验证：完整 discovery 加 3.9 指定真机测试报告；通过标准：每项正反例有外部 FS/network/cgroup 观察，skip 不能替代等级验收。
- [ ] 来源与 secrets：`git diff --check`、`git diff --name-only`、`tar -tzf "$verify_root"/dist/*.tar.gz` 并审查变更/制品；通过标准：无凭证、任务正文或未知来源 wheel，不把正则扫描当无秘密证明。
- [ ] 故障对账：完整 discovery 中核对崩溃/撤销/日志满用例；通过标准：unknown 保留资源票据、无降级无重放、清理与审计结果可关联 call_id。
- [ ] 评测基线：在批准的基线 checkout 执行 `PYTHONPATH=src python3 -m forgemind.evaluation --json "$verify_root/baseline.json"`；通过标准：exit 0，保存来源 revision 和 suite digest。
- [ ] 候选比较：执行下一代码块；通过标准：exit 0，每例 success/review agreement 不降、token 无额外 allowance，latency 增量不超过 10 ms。
- [ ] 核心性能门禁【提议未实现】：旧 `docs/reviews/round5_bench.py:57` patch urlopen，实际 gateway 调 `src/forgemind/gateway/openai_compat.py:107` 的 opener.open。先适配 fixture 并证明真实网络调用数为 0，才能恢复原脚本命令；门禁需完整 exit 0，同机同 Python 各热路径中位数回归 ≤10%，7 次重复并记录环境，部分 stdout 不算通过。
- [ ] 新性能基线【提议未实现】：专用 runner 报告；初始目标为 10k 脱敏事件/s 下 publisher p95 增量 ≤1 ms、job cold-start p95 ≤2 s、终止 ≤2 s；健康快 observer 场景 drops=0，超载用例按接受/丢弃计数守恒，不足则复审发布范围。

```bash
PYTHONPATH=src python3 -m forgemind.evaluation --baseline "$verify_root/baseline.json" --json "$verify_root/candidate.json" --latency-allowance-ms 10 > "$verify_root/evaluation.md"
```

评测只度量 scripted workflow，不测真实模型质量、provider 延迟或新沙盒安全；基线不能由候选自身重生成掩盖回归。
新性能目标均【提议未实现】且【未确认】；记录 CPU、RAM、kernel、image、并发和输入大小才能比较。
事件指标用同机无插件/一个空回调 observer 两组，各 5 次 ×30 s、每事件 ≤256 UTF-8 bytes；逐次比较 p95，记录全部 drop。
cold-start 指请求批准至 guest 首条确认，共 100 个 job、并发 4；终止指 deadline/kill 至外部观测无后代，每个 RES/LIFE 用例均 ≤2 s。
固定输入、suite 与制品 digest，原始样本随报告保存；没有 benchmark/harness 的指标保持未完成，不用 unittest exit 0 代替测量。

### 4.6 版本、变更日志、回滚预案与发布后监控

- [ ] 版本一致：`rg -n 'version|__version__' pyproject.toml src/forgemind/__init__.py` 与安装脚本 `--tag`；通过标准：metadata、CLI、候选 tag 完全一致，插件/API/schema 版本分别列出。
- [ ] 变更说明：`head -n 80 CHANGELOG.md`、`rg -n '^#|breaking|compatib|rollback|迁移|回滚' docs/releases`；通过标准：候选发布说明含权限、隔离平台、迁移、默认值和已知限制。
- [ ] 发布流水线审查：`rg -n 'needs:|check_install|pip check|release (upload|create)' .github/workflows/release.yml`；通过标准：只有 CI/build 成功才可 publish，来源为验证过的同一制品；本次不触发发布。
- [ ] 制品回退：保留上一版 wheel、runner digest、lock 和 state snapshot，再运行上一制品的安装脚本；通过标准：离线可恢复且可信版本未被撤销。
- [ ] 数据回退【提议未实现】：`"$verify_python" -m forgemind serve --help` 与安装脚本只证明入口/安装；未来演练须用 read-only repository 读取指定恢复副本，比较迁移前后 task ID/status/version、graph 边与事件数，全部一致且原备份 digest 不变。现有 check_install 另建临时库，不能验证指定备份或迁移可逆。
- [ ] 插件/runner 回退：完整 discovery 中实际执行升级失败、旧状态恢复、清理与撤销用例；通过标准：只启用完整 generation，无旧 runner/旧 broker session 遗留。
- [ ] 发布后 smoke：在干净 verify 环境运行 `(cd "$verify_root" && "$verify_python" -I "$repo_root/scripts/check_install.py" --tag "$release_tag")` 与离线 Docker demo；通过标准：安装的是下载的发布制品，SHA-256 一致，入口及历史读取正常。
- [ ] 发布后监控【提议未实现】：核查 console 容器的 `docker inspect` health 状态及新增 runner/ledger/audit 报告；通过标准：24 h 内未处理 unknown/逃逸/越权计数为 0，失败率、drop 和资源拒绝有分子/分母。退出的 demo 容器不能提供持续 health 证据。
- [ ] 回滚触发：发现越权、清理失效或来源撤销立即停新 job；性能/错误率越过预定基线持续 15 min 则暂停升级；通过标准：演练能在 10 min 内禁用新 generation 并保留审计证据。

监控指标包括 plugin ready/failed/drop、broker denial、job CPU/memory/PID、cleanup pending、unknown charge 和 audit backlog。
这些新指标出口【提议未实现】；Docker 安装镜像 healthcheck 不能代替 runner 策略与对账监控。
回滚只恢复可信已验证版本，不回滚安全撤销事实；外部副作用由业务补偿处理，不能靠重新执行消除。

## 5. 本次文档自查记录

第 3 轮仅使用读取、`rg -n`、`sed`、文档编辑和不导入项目的 `python3` 文本脚本；未执行测试/构建。
第 1 轮 669 行、第 2 轮 698 行；本轮结果如下，三轮记录见文末「迭代记录」。

| 第 3 轮机器核对项 | 写后结果 |
| --- | --- |
| 最终行数 | 本文件 717 行、review 647 行；以本轮落盘后 `wc -l` 为准。 |
| 全量引用 | 本文件 123 处、失效 0 处；review 138 处、失效 0 处；两文件合计 261 处、失效 0 处，按出现次数计。 |
| 代码围栏 | 本文件 10 条围栏、5 对，全部成对；review 0 条围栏、0 对，无未闭合项。 |
| 标题层级 | 忽略围栏内代码后，两文件标题跳级均为 0。 |
| 发布分组 | 代码质量/测试、打包安装、文档、兼容性、安全、性能、版本/变更日志、回滚、发布后监控，9/9 类齐全，允许同节合并分组。 |
| review 计数与结论 | 问题编号标题 6 个且无重复，与摘要表一致：Blocker 0 / Major 1 / Minor 5 / Nit 0；No-Go，唯一合并阻断项仍为 M-1。 |

机器引用检查验证目标文件存在及行号范围，不等同于全量语义证明；下表十处现状已在本轮重新读取核对。

| 抽查 `file:line` | 核对的现状 |
| --- | --- |
| `src/forgemind/plugins.py:16` | `PLUGIN_API_MAJOR = 1` |
| `src/forgemind/plugins.py:181` | 空默认批次，默认 queue_size 64 |
| `src/forgemind/plugins.py:203` | 通过批次校验后才调用 factory |
| `src/forgemind/plugins.py:252` | thread.join 使用剩余 timeout |
| `src/forgemind/sandbox.py:55` | RLIMIT_AS 为 256 MiB |
| `src/forgemind/sandbox.py:90` | Local env 只有 HOME/TMPDIR |
| `src/forgemind/sandbox.py:234` | finally 中 DELETE sandbox |
| `src/forgemind/sandbox.py:260` | 默认 provider 为 E2B、Daytona |
| `src/forgemind/tools.py:138` | allow 且不命中 deny |
| `scripts/check_install.py:26` | metadata 版本和 runtime dependency 校验 |

所有源码行号以本次工作树为准；源码后续变化需要重新 `rg -n`，不得沿用过期证据。
章节覆盖：阅读约定、Phase 9 插件生态、Phase 10 安全沙盒、发布验收清单、本次文档自查、迭代记录。

## 迭代记录

| 轮次 | 工作内容 | 落盘与核对记录 |
| --- | --- | --- |
| 第 1 轮初稿 | 插件生态、沙盒与发布清单设计；与 14 模块合并审查衔接 | 初稿 669 行；关联 review 为 No-Go，Blocker 0 / Major 1 / Minor 3 / Nit 0。 |
| 第 2 轮复核 | 扩大覆盖 11 模块、复核原 4 项、新增 m-4/m-5、修正引用，并更新设计承接 | 本轮前落盘 698 行；关联 review 为 No-Go，Blocker 0 / Major 1 / Minor 5 / Nit 0。 |
| 第 3 轮最终验收 | 本轮：先补迭代记录，再机器核对引用、计数与结构，最后修正发现的问题 | 最终本文件 717 行；引用 123 处、失效 0 处，围栏 10 条/5 对，标题跳级 0；发布分组 9/9；关联 review 6 项、0/1/5/0、No-Go；两文件文档修正共 9 项（含补录），口径见 review 5.3。 |
