# ForgeMind

[中文](#中文) · [Install / 安装](docs/install.md) · [Quickstart](docs/quickstart.md) · [Configuration](docs/configuration.md) · [Security](docs/security.md)

**Install from GitHub** with Git and an active Python 3.10+ virtual environment.

**一条命令安装** 请先安装 Git 并激活 Python 3.10 或更高版本的虚拟环境。

```bash
pip install git+https://github.com/aswwabop/forgemind.git
```

Run an offline task / 离线运行一项任务

```bash
forgemind --db :memory: "design a cache layer"
```

One Muse controller routes text tasks to specialist agents, asks a separate
reviewer to approve, request changes or reject each draft, and summarizes
approved work. Python checks the workflow rules and budgets. SQLite records
transitions so you can trace a decision or resume a graph after a restart.

The CLI runs one task. Python hosts can schedule many tasks and choose which
additional capabilities to enable. Experts are prompt and model configurations.
The default workflow returns text and leaves project files alone.

| In this checkout | What you can do | Boundary |
| --- | --- | --- |
| 1 · [Muse](docs/architecture.md) | Route by keyword to one of five workers and review drafts | Approval alone cannot establish correctness |
| 2 · [Graphs and events](docs/phase2-plan.md) | Run ready nodes in parallel waves and subscribe to committed transitions | Edges impose order without passing draft text |
| 3 · [Memory](docs/memory.md) | Stage results, record independent evidence and search promoted knowledge | The host chooses what to reuse |
| 4 · [Tool policy](docs/policy-tools.md) | Grant per-agent permissions and audit calls | Execution requires an adapter and approval by default |
| [Python sandbox](docs/sandbox.md) | Configure E2B or explicitly select local Linux execution | Router budget starts at zero. Local code has host access. Daytona is a stub |
| 5 · [Evaluation](docs/evaluation.md) | Compare six offline cases with a saved baseline | Scripted replies measure workflow behavior only |
| 6 · [Console](docs/releases/v0.2.0.md) and [Python SDK](docs/sdk.md) | Inspect tasks, dependency graphs and paginated events by ID | Read-only, single operator on loopback |
| 6.4 · [Observer plugins](docs/plugins.md) | Count terminal transitions from redacted events | Trusted Python factories only. Bounded queues can drop events |

Read the [engineering lessons](docs/research/lessons.md) and the
[Phase 6 console, SDK and plugin plan](docs/research/next-steps.md).

## Try it offline

Use Python 3.10+ with SQLite support. Run these commands in a POSIX shell
from the repository root. The source checkout needs no third-party runtime
packages or API key for this demo.

```bash
PYTHONPATH=src python3 -m forgemind --db :memory: "design a cache layer"
```

Look for `architect` and `completed` in the JSON. The mock gateway echoes the
prompt, approves the draft and returns a fixed summary. The token count is
an estimate. [Try a scripted revision](docs/quickstart.md) to see what
changes between drafts.

## Choose how to run

| Entry point | What to expect |
| --- | --- |
| CLI | One new task per prompt. Omit `--db` to keep history in `forgemind.db` in the current directory. Use `forgemind serve --help` for the local console. |
| Python | `build_controller()` uses an in-memory database by default. Supply a gateway, database path or limits in code. |
| Live model calls | `--live` sends data to a Responses-compatible endpoint. All default roles request model `mock`. See [model selection](docs/configuration.md) before using a provider. |

Use a dedicated SQLite database with `user_version` 0 or 1.
A completed run means the review and summary steps succeeded within the
controller's limits. Check the actual output before using it. Keep sensitive
data out of prompts, saved history and captured terminal output.

## Development

```bash
python3 examples/demo.py
python3 examples/read_client.py
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m forgemind.evaluation
```

Read the [architecture](docs/architecture.md) for the state machine and
[interfaces](docs/interfaces.md) for adapter contracts. See also
[contributing](CONTRIBUTING.md), [changes](CHANGELOG.md), the
[roadmap](docs/roadmap.md) and the [Apache-2.0 license](LICENSE).

## 中文

ForgeMind 由一个 Muse 控制器根据关键词从五名专家中选择一名起草文本。审查专家可以通过、要求修改或拒绝草稿。通过后，Muse 调用模型生成摘要。Python 代码检查流程和预算，SQLite 保存状态变化。默认流程只生成文本，不会修改项目文件。审查通过后仍需独立核实结果。

| 当前功能 | 用法与限制 |
| --- | --- |
| 第一阶段 · [Muse](docs/architecture.md) | 命令行每次处理一项任务，支持有限次数的重试和修改。 |
| 第二阶段 · [任务图与事件](docs/phase2-plan.md) | Python 宿主可分批并行调度、订阅已提交的事件并恢复任务图。依赖关系只控制顺序，不会传递草稿。 |
| 第三阶段 · [记忆](docs/memory.md) | 宿主可暂存结果、记录独立验证证据、检索长期记忆并决定是否复用。 |
| 第四阶段 · [工具策略](docs/policy-tools.md) | 宿主按专家授权并审计调用。执行需要适配器，默认还需人工批准。 |
| [Python 沙箱](docs/sandbox.md) | 可配置 E2B 或显式选择本地 Linux 执行。默认时间预算为零。本地代码能访问宿主文件和网络。Daytona 尚未实现。 |
| 第五阶段 · [评测](docs/evaluation.md) | 将六个离线用例与已保存的基线比较。脚本回复只能检验流程。 |
| 第六阶段 · [控制台](docs/releases/v0.2.0.md)与 [Python SDK](docs/sdk.md) | 单个操作者可通过回环地址按 ID 只读查询任务、任务图和分页事件。 |
| 6.4 · [观察者插件](docs/plugins.md) | 宿主显式注册可信的 Python 工厂，通过脱敏事件统计任务终态。队列满时会丢弃新通知。 |

另见[工程经验](docs/research/lessons.md)和[第六阶段控制台、SDK 与插件规划](docs/research/next-steps.md)。

### 离线体验

请使用支持 SQLite 的 Python 3.10 或更高版本，在仓库根目录的 POSIX shell 中运行。离线演示无需安装第三方运行时依赖，也无需 API 密钥。

```bash
PYTHONPATH=src python3 -m forgemind --db :memory: "design a cache layer"
```

默认关键词是英文。这里的 `design` 会匹配架构专家，输出 JSON 中的 `expert` 为 `architect`，`status` 为 `completed`。模拟网关会回显提示词、给出通过意见并返回固定摘要，令牌数为估算值。完成状态仅说明流程成功结束，使用前仍需核实内容。

### 运行与配置

- 请使用 `user_version` 为 0 或 1 的专用 SQLite 数据库。
- 命令行每次创建一个新任务。省略 `--db` 时，历史记录保存在当前目录的 `forgemind.db` 中。Python 的 `build_controller()` 默认使用内存数据库。
- `--live` 会向兼容 Responses 接口的服务发送数据。默认模型名仍为 `mock`。请先阅读[配置指南](docs/configuration.md)，了解如何用 Python 指定模型。
- 提示词和模型回复可能出现在数据库或终端输出中。请勿输入敏感信息，详见[安全说明](docs/security.md)。

### 测试与文档

```bash
python3 examples/demo.py
python3 examples/read_client.py
PYTHONPATH=src python3 -m unittest discover -s tests -v
PYTHONPATH=src python3 -m forgemind.evaluation
```

[快速入门](docs/quickstart.md)演示如何模拟修改请求、读取历史记录和排查失败原因。更多信息见[架构](docs/architecture.md)、[接口](docs/interfaces.md)、[贡献指南](CONTRIBUTING.md)、[变更记录](CHANGELOG.md)、[路线图](docs/roadmap.md)和 [Apache-2.0 许可证](LICENSE)。

## Agent skill / 技能上架

ForgeMind also ships as an agent skill bundle in `skill/forgemind/`
(`SKILL.md`, `scripts/run_forgemind.py`, `references/`, `assets/`).
An agent host that loads skills can route a text task through specialist
agents with a separate reviewer, trace transitions in SQLite, and resume
dependency graphs after a restart. Runtime dependencies are the Python
3.10+ standard library only; offline scripted runs need no API key.
This bundle is listed free as a first marketplace listing to gather
real usage feedback; it does not claim correctness of model output —
the reviewer gate checks workflow rules, not facts.

ForgeMind 同时以 agent 技能包形式提供，位于 `skill/forgemind/`
（`SKILL.md`、`scripts/run_forgemind.py`、`references/`、`assets/`）。
支持技能的 agent 宿主可把文本任务路由给专家 agent、由独立审查者
把关、在 SQLite 里追踪每次状态变化，重启后还能恢复任务图。
运行时只依赖 Python 3.10+ 标准库，离线脚本运行无需 API 密钥。
本技能包免费上架，作为第一次上架体验收集真实反馈；
审查门检查的是流程规则，不保证模型输出内容正确。

## Desktop app / 桌面软件

```bash
forgemind desktop            # local login token printed once; opens the panel
forgemind agents list        # provider status, no secrets
forgemind agents ask ollama "draft a plan"   # Muse assigns + supervises
```

The console installs as a PWA where the browser supports it (standalone
window, offline shell; task/agent data is never cached). Providers
(OpenAI, Anthropic, Google, Ollama, an operator-configured relay) are
reached only through official APIs with your own keys from the
environment — consumer subscriptions and web sessions are never reused,
and Muse (Meta) has no public third-party API, so it stays an external
official product while ForgeMind's Muse controller assigns and supervises
the other agents. Design and compliance boundary:
[docs/app-design.md](docs/app-design.md).

桌面端用 `forgemind desktop` 启动（或双击 `scripts/launch-forgemind.sh` /
`.cmd`），本地登录令牌只在启动终端显示一次，粘贴到面板即可；浏览器支持时
可安装为独立窗口 PWA，离线只显示外壳、绝不缓存任务数据。各 agent 只通过
官方 API 用主人自己的 key 接入，不盗用订阅会话；Muse 暂无公开第三方 API，
由 ForgeMind 内部 Muse 控制器分配任务、统计进度、监督执行。详见
[docs/app-design.md](docs/app-design.md)。
