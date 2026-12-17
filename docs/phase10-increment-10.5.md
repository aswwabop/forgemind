# Phase 10 增量 10.5：对抗清单与 conformance 门禁契约（收尾契约系列）

按 [Phase 10 设计](phase9-10-design.md) §3.9 对抗测试用例清单、
§3.10 的 P10-E（可选 L3/remote）与 §4 发布验收，本增量实现
conformance 的**契约层**：对抗清单注册表、用例结果与证据模型、
backend 能力声明与探针绑定、suite 评估门禁、与 10.4 发布报告的
适配。至此 Phase 10 契约系列（10.1 策略、10.2 egress、10.3 审计、
10.4 generation、10.5 conformance）收尾；但设计 §3.9 的用例仍
于真实隔离环境，本增量没有 runner、不运行任何对抗
用例、不观测任何 sentinel，**P10-B/C/D/E 的真机验收均未完成**，
不得据此宣称 container/microvm 隔离已成立或某能力已实测发布。

本增量新增文件：

- `src/forgemind/conformance.py`：契约实现，纯标准库、无 I/O。
- `tests/test_phase10_conformance.py`：unittest 正反例、证据降级
拒绝、digest 变化、能力剔除、门禁各原因、适配计数守恒。
- `docs/phase10-increment-10.5.md`：本说明。

**本层不执行代码、不证明证据为真。** digest、sentinel 计数、
探针结果、退出码都是宿主/runner 断言，本层只按给定值判定完整性
与自洽性；伪造但形状完整的证据不在本层防护内，证据来源的
可信性（谁观测 sentinel、runner digest 覆盖什么）由整合层负责。

## 对抗清单注册表

- 设计 §3.9 实际枚举 **14 例**：FS-01/02/03、NET-01/02、ENV-01、
RES-01/02、ESC-01、RPC-01、LIFE-01、AUD-01、PLG-01、SUP-01
（类别 FS/NET/ENV/RES/ESC/RPC/LIFE/AUD/PLG/SUP）。任务口径曾
写「13 例」，与设计枚举不一致；本增量按设计全量注册 14 例，
不悄悄删例凑数，门禁要求 14 例全过。
- `AdversarialCase(case_id, category, expected_denial, capability,
required_level="container", sentinel_required=False)` 冻结定义：
id 形如 `FS-01` 且前缀必须等于类别，类别只能取十类之一，
`expected_denial` 是真实运行必须观测到的固定拒绝码，
`capability` 是该例唯一归因的发布能力（下划线命名，兼容 10.4
`CapabilityResult`）。FS/NET/ENV 六例 `sentinel_required=True`
（需外部 sentinel 观测宿主文件/网络/密钥未被触及），其余为例
资源/权限/协议/生命周期类观测。
- `CaseRegistry(cases)` 构造时按 `case_id` 规范化为冻结 tuple，
拒绝重复 id（`duplicate_case_id`）、空注册表（`empty_registry`，
空清单不得真空通过）、超过 256 例。无运行时增删接口：改清单
只能构造新注册表值。
- 注册表 `digest` 为版本化（`v=1`）排序键紧凑 JSON 规范序列化
（含每例全部字段）的 SHA-256；输入顺序不影响 digest，增删
用例或改任一字段都改变 digest，旧 suite 的结果不能静默满足
新清单。`DEFAULT_REGISTRY` 为设计清单，`default_registry()`
返回同一冻结值。

## 用例结果与证据

- `CaseResult(case_id, status, level, evidence=None, reason_code)`
四态 `passed/failed/skipped/unverified`；`level` 记录实际测试
的隔离等级。`skipped`/`unverified` 明确不是通过
（`is_pass` 仅 `passed` 为真，设计 §3.9：skip 不能替代验收）。
- `ObservationEvidence`：runner digest、suite digest、sentinel
请求/读/写计数、`sentinel_observed`、正例（允许路径）
`positive_control_passed`、退出码、观测到的 `denial_code`，
以及仅供诊断的 `exception_name`。计数非负整数（bool 不算
int），digest 须 64 位小写 hex，无自由文本字段。
- `passed` 在构造时强制证据齐全：两 digest 齐、sentinel 三计数
已记录且全为 0、正例通过、退出码与 denial code 齐；缺任一
以固定错误码 `evidence_insufficient` 拒绝构造（降级拒绝，
不存在「先记 passed 再补证据」）。仅异常名称永远不算通过：
只带 `exception_name` 的证据构造 passed 必被拒绝。
- `validate_case_result(case, result)` 补用例专属校验：观测
denial 必须等于该例 `expected_denial`，sentinel 必需例必须
`sentinel_observed=True`（计数为 0 但没观测 sentinel 是真空
证据）。非 passed 结果在此无缺口，其状态本身即拒绝原因。

## 能力声明与探针绑定（P10-E）

- `CapabilityProbe(capability, positive_status, negative_status,
runner_digest=None)`：每项声明能力（如 `namespace`/`cgroup`/
`seccomp`/`egress_broker`）须有独立真实探针正反例。两者皆
`passed` 且带 runner digest 才算 verified。
- `effective_capabilities(declared, probes)` 只保留 verified 的
声明能力；缺探针、任一侧 skipped/unverified/failed、缺 runner
digest、重复探针报告（证据含糊，fail-closed）一律剔除，
`capability_exclusions` 给出逐项固定原因
（`missing_probe`/`probe_skipped`/`probe_unverified`/
`probe_failed`/`missing_probe_evidence`/`duplicate_probe`）。
未声明能力的探针不能新增能力；缺报告或 skip 的能力不发布
（设计 §3.10 P10-E）。
- `can_select_backend(declared, probes, required)` 纯判定：
要求的能力必须既声明又 verified，否则拒绝并给
`capability_not_declared:<name>` /
`capability_not_verified:<name>:<原因>`，不静默降级。
`effective_backend(backend, probes)` 把 10.1
`BackendCapability` 的能力集替换为 effective 集后交给
`select_backend`：探针缺失的要求能力在选择时以
`capability_unavailable` 被拒，等级/可用性仍由 10.1 判定。
本层不改 `sandbox_policy.py`。

## Suite 评估门禁

- `evaluate_suite(results, target_level, registry=DEFAULT,
expected_runner_digest=None)`，目标等级只接受
`container`/`microvm`（更低等级不能发布隔离声明，非法目标
抛 `invalid_level`）。fail-closed 收集全部适用原因、固定
顺序：`duplicate_result:<id>`、`unknown_case:<id>`、
`missing_case:<id>`、`case_failed/skipped/unverified:<id>`、
`insufficient_evidence:<id>`（denial 不符/sentinel 未观测）、
`insufficient_level:<id>`（结果等级低于目标等级与用例
`required_level` 的较高者，container 结果不能放行 microvm
声明）、`suite_digest_mismatch:<id>`（证据 suite digest 与
注册表 digest 不符）、`runner_digest_mismatch`（passed 结果
出现多个 runner，或与期望 runner 不符，含无 passed 结果却
给了期望 runner）。
- 全部 14 例在目标等级 passed 且证据齐、digest 一致、单一
runner，才 `allowed=True`；任一原因即不可发布该等级。
判定携带 `passed_case_ids`、`suite_digest`、`runner_digests`
供报告引用（设计 §4：报告列 suite digest）。
- `releasable_capabilities(results, target_level, registry)`
计算能力子集：某能力的全部用例恰好各一份、sound passed、
suite digest 匹配、且该能力内单一 runner，才放行该能力；
其他能力失败不阻断子集，但子集放行不等于等级放行，两者是
独立判定（同 10.4 整体门禁与能力级发布的分层）。其余能力
列入 `not_released_capabilities`。

## 与 ReleaseReport 衔接

- `suite_to_release_inputs(results, target_level, registry)`
返回 `SuiteReleaseInputs(counts, capabilities,
not_released_capabilities, suite_digest, unverified, missing)`，
不改 `generation.py`、不构造 `ReleaseReport`、不替 10.4 门禁
做决定；宿主把 `counts`/`capabilities`/`suite_digest` 喂给
10.4 `ReleaseReport`，其门禁再判。
- 计数口径固定：`total` = 注册表例数 + 重复多余份数 + 未知
结果数（不隐藏）；sound passed（证据/denial/sentinel/等级/
suite digest 全过）计 passed；failed 与 passed 但不 sound
计 failed；skipped、unverified、missing 折入按能力归因的
skipped，使 10.4 门禁排除对应能力而非放行，同时
`unverified`/`missing` 计数单独暴露，折叠不静默。重复用例
本身计 failed 且多余每份再计一 failed；计数恒守恒
`passed+failed+skipped=total`，归因 skipped 与总 skipped
相等（满足 10.4 归因要求）。

## 未实现 / 明确边界

- 无真实 runner、无 sentinel server、无 namespace/cgroup/
seccomp/egress broker 探针执行；§3.9 全部用例未在一次性
无凭证节点运行，本增量测试是契约正反例，不是隔离证据。
- 证据与探针的来源可信性、runner digest 的覆盖范围（配置/
策略/镜像）、报告签名与防重放不在本层；形状完整的伪造证据
本层无法检出，整合层须绑定可信采集通道。
- 能力子集放行只看该能力用例与单一 runner，不要求全 suite
单一 runner；等级声明仍须 `evaluate_suite` 整体通过。
- §4 发布验收其余项（构建/安装/Python 矩阵/真机报告/性能
实测）不在本层；Phase 10 契约系列收尾不等于 P10-B–E 验收
完成，L2/L3 安全声明仍须真实 conformance 报告。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_conformance
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：默认注册表 14 例与十类别/sentinel 必需集、digest
顺序无关与增删改敏感、重复 id/空注册表/非法类别与 id 拒绝、
注册表冻结；passed 证据齐全通过、无证据与仅异常名拒绝、
每项证据缺口逐一拒绝、skipped/unverified 非通过、denial
不符与 sentinel 未观测、形状校验；探针正反例 verified、
缺失/skip/unverified/failed/缺 runner/重复探针剔除原因、
未声明探针不新增、`can_select_backend` fail-closed、
`effective_backend` 衔接 10.1 `select_backend` 拒绝未验证
能力；门禁全过放行 container、container 结果不放行
microvm、microvm 结果放行两级、缺例/failed/skipped/
unverified/证据不足/suite digest 不符/runner 混合与期望
不符/重复/未知各原因、空结果全缺例、非法目标等级、能力
子集部分放行；适配全过计数、skipped/unverified/missing
归因与单独计数、failed 与不 sound passed 计 failed、重复
未知不隐藏、计数守恒组合、适配结果喂 10.4 门禁排除
skipped 能力而其余可发布。
