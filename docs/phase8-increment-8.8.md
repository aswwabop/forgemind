# Phase 8 增量 8.8：integration and release

## 范围

实现设计 §10 的 8.8 项与 §7.4 边界：optional worker-stage hook、task snapshot
trace、performance 测量、opt-in live experiment runner、release gate。
默认全部关闭/惰性：不改变 disabled 路径、不联网、不自动 promotion、
不改 production settings。不 commit/push；仅 Python 标准库。

新增模块 `src/forgemind/memory_integration.py`，测试
`tests/test_phase8_integration.py`（25 项）；`bootstrap.build_controller` 与
`MuseController` 各加一个最小可选参数 `memory_hook=None`。

## Worker-stage hook（默认关闭）

- `MemoryWorkerHook(provider, enabled=False)`：disabled 时 `prepare()` 直接
  返回 `None` 且**不调用 provider**；controller 也只在 `hook.enabled` 时才
  调用，disabled 路径与 8.7 前逐字一致（六例 baseline 见下）。
- enabled 时 provider 返回 ContextPack 形态对象（或 `None` 表示空快照）；
  渲染文本只注入 detached worker snapshot 的 prompt 副本，review/summary
  阶段不收到注入，持久化 task prompt 不变。
- hook 异常 fail-closed：task 以 `memory_hook_denied` 失败，异常文本不进
  事件/回执。
- `retrieval_pack_provider(retriever, packer, ...)` 把既有
  `MemoryRetriever.retrieve_fused` + `MemoryContextPacker.pack` 适配为
  provider；eligibility/packing policy 仍由宿主构造的 retriever/packer 决定，
  model 不能选 scope。

## Task snapshot trace（只存 counts / citation ids / digest）

`TaskSnapshotTrace` 是 allowlist DTO：`task_id`、`stage`、`citation_ids`、
`digests`、`group_count`、`omission_count`、`token_count`、`budget`、
`generation`、`snapshot_digest`（上述字段 canonical JSON 的 SHA-256，
构造时校验，篡改即拒）。结构上无法携带 prompt/excerpt/body；
`trace_from_pack` 只读 `pack.trace` 的 ids/digests 与计数，永不触碰
`pack.text`。`trace_from_citations` 供 citation 形态输入去重建 trace。
controller 把每次 enabled 注入的 trace 追加到 `controller.memory_traces`。

## Performance（p95 / RSS）

- `percentile(values, q)`：nearest-rank，确定性口径，gate 与报告共用。
- `rss_bytes()`：Linux 优先 `/proc/self/status` 当前 VmRSS（before/after
  delta 是 run-local）；否则 `ru_maxrss` 进程峰值（Linux KiB / macOS bytes）；
  都不可用返回 `None`，不伪造。
- `measure_perf(fn, iterations<=10000)` 返回 `PerfReport`
  （samples、p50、p95、max、RSS before/after/delta），异常透传。
- 本机实测（仅记录，非 gate 承诺）：hook prepare 200 次 p95 ≈ 0.044 ms；
  六例 `run_suite` 20 次 p50 ≈ 7.1 ms、p95 ≈ 12.7 ms，RSS ≈ 25–26 MiB。

## Opt-in live experiment runner（mocked transport 验证 caps）

- 无默认 transport、模块内无网络代码；构造要求显式 `opt_in=True` +
  宿主注入 transport，否则拒绝。测试只用 `ScriptedTransport`。
- Caps 天花板即 §7.4 默认值：20 cases × 2 arms × 4 calls = 160 calls、
  100,000 tokens、US$2；宿主只能调低，调高即拒。美元预算必须有宿主
  `ModelPrices`，缺价禁止 dollar-budgeted run。
- 每 case/arm 只 dispatch 一次，无自动重试；paired arm 顺序按
  `Random(seed:case_id)` 确定性随机。
- Dispatch 前 reserve：已花 + 保守 reservation 必须同时 fits call/token/
  cost caps，否则停发（`call_cap`/`token_cap`/`cost_cap`）。
- 失败调用按 reservation 计费（缺失 charge 不是零成本）并停止后续
  dispatch（`failed_call_unresolved_spend`，报告含
  `unresolved_reserved_tokens`）。实际 usage 超 reservation 且破 cap 时
  如实计费并停止（`*_cap_exceeded`）——reservation 是宿主设定的保守界，
  transport 违反它只能事后检出，这一点不掩饰。
- 报告 body-free：outcome 只存 answer SHA-256、token/cost 计数与宿主
  `check(case, arm, text)` 的确定性判定结果；live 结果与 offline gate
  分开报告，单 provider run 不宣称通用质量。

## Release gate

`evaluate_release(measurements, gates)` / `release_profiles(...)`：
fail-closed——缺 measurement、缺任一被 gate 的指标、success rate /
citation integrity 不达标、p95/RSS 超限、safety failures 超限，任一即
不 release，并给出 failure codes。只有全部 gate 通过的 profile 被放行；
offline suite 永不 promotion 或改 production settings。

## 验证

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase8_integration
PYTHONPATH=src python3 -m unittest discover -s tests
```

全套 945 tests OK（8.7 的 920 + 新增 25）。

新增测试覆盖：disabled 六例 baseline 全过且 provider 零调用/prompt 无注入；
enabled citation 注入只到 worker 阶段 + trace counts；hook 失败 fail-closed
无泄漏；trace allowlist/sentinel 不出现/篡改拒绝；citation task case 通过
且「review approved wrong answer」仍被 exact check 拒绝；percentile 口径、
perf p95/RSS、边界；live opt-in/transport/缺价拒绝、caps 天花板、paired
arms 与确定性顺序、token/call/cost reserve-before-dispatch 停发、失败调用
计费停发、usage 破 cap 停发、报告 body-free；release 只放行全 gate 通过者、
缺指标/safety 失败阻断。

## 未完成

- 真实 live run 未执行（按设计须宿主显式调用 + synthetic/approved redacted
  数据 + 宿主价格）；本增量只以 mocked transport 验证 caps。
- HTTP/CLI 未暴露 hook/live 入口；宿主经 Python API 构造
  `MemoryWorkerHook` / `LiveExperimentRunner`。
- 1k/10k/100k corpus 规模 perf profile（test-plan PERF 行）未在本增量跑；
  `measure_perf` 是其测量工具，规模结论待宿主在目标机器上测。
- Phase 8 至此 8.1–8.8 增量齐备；整体 release/commit 仍待主人决定。
