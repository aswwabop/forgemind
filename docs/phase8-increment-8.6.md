# Phase 8 增量 8.6：评测门禁

## 范围

实现设计 §7 / §10 的 8.6 项，以及测试计划 P8-EVAL-001..011 的离线部分。live run 本身属于 8.8；本增量仅实现 cap planner 与 mock accounting。

Phase 5 的 `evaluation.py`、SUITE/schema1/CLI 保持不变。本增量不接入 bootstrap/controller/HTTP/gateway（8.8），不 commit/push；仅使用 Python 标准库，不访问网络。

## 模块

- `memory_eval.py`：指标与门禁。
- `memory_eval_dataset.py`：数据集与合成数据生成器。
- `memory_eval_report.py`：运行器、报告字典重算与比较、bootstrap、dashboard。
- `memory_eval_task.py`：任务、引用、校准、调用 accounting 与 live caps。

## 指标与门禁

支持 Recall@1/5/10、RR/MRR、nDCG。nDCG 中 grade≥2 按二元相关性计入，grade 1 只计入 DCG；IDCG 为 0 的样本排除并计数。另行统计 no-answer FPR；别名按 canonical 去重，并支持 packed recall。手算校验：nDCG@3 = `0.5188972012643011`。

`MemoryGates` 默认值：

| 门禁 | 阈值 |
|---|---:|
| Recall@5 / MRR / nDCG@10 | ≥0.85 / ≥0.75 / ≥0.80 |
| 总体下降 / 类别下降 | ≤0.01 / ≤0.03 |
| FPR | ≤0.10 |
| promotion precision / valid recall | 1 / ≥0.90 |
| stale | ≤0.01 |
| conflict / citation | 1 / 1 |
| isolation、expiry、deletion 违规 | 0 |
| ≤1024 token fixtures 的 packed drop | ≤0.05 |
| hybrid paraphrase gain / nDCG loss | ≥0.05 / ≤0.01 |
| replacement improvement | ≥0.03 |

阈值采用包含边界、未舍入值比较，容差为 `1e-12`。分母为零时结果为 N/A，不记为 100%；安全用例不可相互抵消。

## 数据集与报告

数据集 schema1；类别为 `lexical`、`paraphrase`、`temporal_conflict`、`dedup`、`no_answer`。切分为 `development` 与 `held_out`，按 family 隔离。默认合成 240 条查询，每个 split 的类别比例均为 60/20/15/15/10。生成 manifest 与 SHA-256 digest；hash 用于标识，不用于认证。

`run_memory_eval` 接受 mapping 或 callable observations，并支持 split filter。`report_to_dict` / `report_from_dict` 会重算指标，并拒绝派生指标或 digest 被篡改的报告。`compare_memory` 要求 digest、split、query set 一致。`paired_bootstrap` 默认 1000 次重采样、seed 808。`render_dashboard` / `write_dashboard` 输出不含原始内容的本地 Markdown artifact。

## 任务、accounting 与 live caps

任务检查精确 artifact；答案错误即失败，即使 reviewer 批准也不例外。检查 citation digest/offset 完整性；abstention 指标为 N/A；检查 conflict 完整性。

校准提供 Brier score 与分箱；calibrator 仅在每 profile 至少 200 条且使用 held-out 时启用。`CallAccounting` 分开记录 retrieval、packing、provider 毫秒数，pack tokens 不重复计费；成本示例为 `$0.000068`。

`LiveCapPlanner` 默认限制为 20 tasks × 2 arms × 4 calls、100k tokens、$2。缺少价格时禁止 dollar run；调用前 reserve；失败调用产生的 spend 无上界时停止。

## 验证

```sh
python -m unittest tests.test_memory_eval
python -m unittest tests.test_memory_eval_dataset
python -m unittest tests.test_memory_eval_report
python -m unittest tests.test_memory_eval_task
python -m unittest tests.test_memory_eval_live_caps
python -m unittest discover
```

新增评测测试：64 项。全套 897 tests OK（8.5 的 833 + 新增 64）。

## 未完成

- 真实 held-out 标签与 owner review。
- 真实 encoder 质量门禁。
- live-model run（8.8）。
- 超出合成数量及宿主提供安全用例的 promotion/privacy case corpora。