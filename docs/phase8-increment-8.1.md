# Phase 8 增量 8.1：契约与夹具

按 [Phase 8 设计 §10](phase8-design.md#10-proposed-increments-and-acceptance-criteria)，
8.1 契约层已实现：冻结 DTO、宿主身份与内容验证绑定、时钟和 ID 生成器、
检索过滤与排序配置、可复现数据集及已知 secret 模式检查。

本增量新增文件：

- `src/forgemind/memory_service.py`：契约实现。
- `tests/test_phase8_contracts.py`：35 个 unittest 方法，批量负例使用 subTest。
- `docs/phase8-increment-8.1.md`：本说明。

`MemoryServiceConfig` 默认 disabled，未接线到 legacy 或入口；启用配置仅通过
契约授权检查。未做 8.2–8.8，未实现存储、检索、迁移等后续服务能力。

语义抉择：空 `source_allowlist=()` 表示不允许任何来源，`None` 表示不增加来源
限制；`layers` 冻结为 tuple，去重并保留首次出现顺序；`build_dataset` 自动计算
manifest digest，摘要不包含 manifest 自身的 digest 字段；secret guard 仅拦截
部分已知模式，检查不完整，宿主仍负责敏感输入策略。`content_digest` 按精确
UTF-8 字节计算，不规范化内容，并与 legacy 一致拒绝空或纯空白内容。

测试命令：

```sh
PYTHONPATH=src python3 -m unittest discover -s tests -p 'test_phase8_contracts.py'
PYTHONPATH=src python3 -m unittest discover -s tests
```
