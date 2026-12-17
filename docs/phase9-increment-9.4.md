# Phase 9 增量 9.4：离线 conformance 套件与示例迁移（P9-D 本地部分）

按 [Phase 9–10 设计](phase9-10-design.md) §2.12–§2.14 的 P9-D，本增量
实现固定版本的离线 conformance 运行器与示例插件迁移。签名元数据
（旧/新根轮换、过期、撤销、回滚）**未实现**，因此 P9-D 里程碑
**未完整完成**，不得对外宣称可信注册表。

本增量新增文件：

- `src/forgemind/plugin_conformance.py`：离线 conformance 运行器。
- `examples/terminal_counter_plugin/`：迁移后的示例插件包
  （manifest + 独立插件模块 + README 迁移说明）。
- `tests/test_phase9_conformance.py`：套件与示例端到端测试。
- `docs/phase9-increment-9.4.md`：本说明。

**通过报告不是安全认证。** runner 用例只跑 `subprocess` 故障隔离
（同用户、共享文件系统/网络/内核），宿主侧探针是本地契约检查，
不是隔离证明。签名、TUF、注册表、container/microVM 均未实现，
报告以机器可读字段明示（`security_certification: false`、
`not_implemented` 列表与 `notice` 文本）。

## conformance 运行器

```python
from forgemind.plugin_conformance import run_conformance

report = run_conformance("terminal_counter-1.0.0.whl")
report.passed          # 全部用例通过才为 True
report.digest          # canonical JSON 报告体的 SHA-256
report.canonical_bytes()
report.case("runner.start").code
```

- 固定套件版本 `CONFORMANCE_SUITE_VERSION = "1.0.0"`，共 19 例，
  顺序固定：manifest 解析 / API 协商 / 离线 resolver（正反两次
  解析 lock digest 必须一致）/ 严格 JSON 负例；catalog install /
  `prepare_enable`；catalog staging 拒绝类（路径穿越、`.pth`、
  重复条目、缺 manifest、sdist、digest pin 不符，各用合成探针
  wheel 在独立 catalog 中验证拒绝码）；subprocess runner
  start / 投递一个已订阅事件 / health / drain+shutdown；事件
  四字段脱敏投影（含哨兵秘密不得出现在投影中）；权限负例
  （required 能力在 `prepare_enable` 被拒、宿主要求 container 时
  subprocess runner 拒绝降级）。
- **逐例记录、不漏后续例**（仿 m-3）：每例独立捕获异常，记录
  固定结果码（不记录异常文本）；manifest 坏、install 失败、
  插件 `initialize` 抛错只让依赖它的用例失败，独立的 staging /
  脱敏 / 权限探针仍照常运行并记录。插件失败不抛异常，只有
  API 误用抛 `ConformanceError`；制品缺失也是一份失败报告。
- 报告绑定 suite 版本、制品 SHA-256、manifest SHA-256、
  plugin ID/版本与环境摘要（Python 版本/实现、系统、release、
  machine）。报告不含路径、时间戳与耗时，同一制品在同一环境
  重复运行 canonical JSON 与 digest 逐字节一致（测试覆盖）。
- 全程离线：不联网、不在宿主进程 import 制品代码；插件代码只在
  runner 子进程中运行。`candidates` 参数可为 resolver 用例提供
  依赖 manifest；`config`/`limits` 透传 runner；`work_dir` 缺省
  用临时目录并清理，给定时在其中建唯一子目录并保留。
- 依赖插件未提供时 resolver 用例如实失败（`missing_dependency`
  等固定码），不假装通过。隔离等级高于 subprocess 的制品，
  runner 用例以 `isolation_unsupported` 失败，不降级冒充。

## 示例迁移：terminal-counter

`examples/terminal_counter_plugin/` 是现有可信进程内示例
（`examples/terminal_counter.py` + `plugins.TerminalCounter`，保持
不变）按设计 §2.13 的迁移结果：

- `forgemind-plugin.json`：observer API 1.0（当前宿主 API）、
  `terminal_counter.plugin:build` entrypoint、三个终态事件
  （`task.completed`/`task.failed`/`task.cancelled`）、无
  requested/required 能力、isolation `subprocess`、resources 声明。
- `terminal_counter/plugin.py`：只用标准库、不 import 宿主包；
  工厂返回实现 runner 协议的对象
  （`initialize`/`start`/`on_event`/`health`/`drain`/`stop`/
  `close`），内存计数。`health()` 返回计数供进程内检查，但
  runner 按设计丢弃插件 health 载荷，宿主只看到投递统计。
- `README.md`：迁移步骤、用标准库打包本地 wheel 的脚本，以及
  catalog install → `prepare_enable` → runner 投递/health 的
  完整示例。测试直接用该目录文件打包走通这条路径，并对打包
  产物跑 conformance 全套件。

## 未实现 / 明确边界

- 无签名/TUF/注册表：制品信任仍靠操作员本地路径与可选 digest
  pin；过期/撤销/回滚元数据一例未实现。
- 无 container/microVM conformance：套件的隔离等级只有
  `subprocess`；设计 §2.12 的真实 runner 隔离集（kernel、runner
  image、策略 digest 绑定）未实现。
- 套件未接 CLI、未接宿主启动流程；发布门槛的「真实收集到新
  用例」由本增量测试覆盖，空 discovery 不算通过。
- P9-C 的 broker 与 container 验收仍未完成（见 9.3），第三方
  自动启用仍不得开放。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase9_conformance
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：示例 manifest 与宿主契约、示例插件进程内计数、
示例 catalog install→`prepare_enable`→runner 投递三终态+
health 计数、conformance 全过与报告绑定字段、digest 确定性、
`initialize` 失败逐例不漏且异常文本不进报告、坏 manifest、
required 能力制品拒绝、container 隔离不降级、制品缺失报告、
API 误用、`work_dir` 保留。
