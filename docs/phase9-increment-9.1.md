# Phase 9 增量 9.1：插件契约层（P9-A）

按 [Phase 9–10 设计](phase9-10-design.md) §2.3–2.6、§2.14 的 P9-A，
契约层已实现：严格 JSON 解析、manifest schema 校验、严格 SemVer 与
版本范围、observer API 协商、离线依赖 resolver 与 canonical lock。

本增量新增文件：

- `src/forgemind/plugin_manifest.py`：契约实现，纯标准库。
- `tests/test_phase9_manifest.py`：unittest 正反例（批量负例用 subTest）。
- `docs/phase9-increment-9.1.md`：本说明。

**本层不导入、不加载、不执行任何插件代码。** `entrypoint` 只作为
`module:factory` 字符串校验。没有发现、安装、启用、runner、broker、
签名验证、注册表、catalog、journal 或能力强制执行；这些仍是
P9-B/C/D 的未实现范围。现有 `PluginHost` 的可信进程内 observer
路径不变，本模块未接线到宿主启动流程。

## 已实现

- 严格 JSON：64 KiB 上限（解码前检查）、UTF-8 严格解码、拒绝 BOM
  与孤代理、拒绝重复键（任意深度）、拒绝 `NaN`/`Infinity`、嵌套
  ≤16 层（根容器为第 1 层，字符串内括号不计数）、节点 ≤4096、
  整数 ≤19 位且拒绝 `-0`、浮点拒绝非有限与下溢为零、`-0.0` 归一。
- manifest schema（`schema_version=1`）：未知/缺失字段拒绝，bool 不算
  integer；`plugin_id` 沿用现有宿主规则；`kind` 只允许 `observer`；
  `entrypoint` 拒路径、关键字与 `forgemind` 顶层模块；`observer_api`
  区间不倒置；`event_types` 非空、无重复、只选宿主事件集合；
  `capabilities` 只接受已知能力且 `required ⊆ requested`；
  `isolation.minimum` 必须在 `supported` 内；`resources` 六字段为
  正整数且有上限（memory 8192 MiB、cpu/wall 3600 s、pids 1024、
  disk 16384 MiB、output 16 MiB）；`description` ≤512 UTF-8 字节；
  `license` 为 SPDX 表达式语法或 `LicenseRef-*`；
  `homepage`/`repository` 只允许小写 `https://` 且无凭据；
  `dependencies` 无重复、范围语法校验；`config_schema` 只支持
  string/number/boolean/enum 子集，秘密类字段名禁止默认值；
  `extensions` 只接受命名空间键。
- SemVer：严格语法，数字标识符前导零拒绝；prerelease 按规范比较；
  build metadata 不影响优先级/相等/哈希，但 exact pin 若写了 build
  则必须精确匹配该 build，pin 未写 build 时匹配任意 build。
- 版本范围：裸精确版本（只能单独出现）或逗号连接的
  `==`/`>=`/`>`/`<=`/`<`；拒绝 `^`、`~`、`*`、`!=`、`||` 与重复
  比较符。prerelease 默认排除，只有某个约束 exact pin 该
  prerelease 时才可选，此时同一插件的其他范围只查比较符。
- API 协商：major 必须相同，取 minor 交集最高值；交集为空在导入前
  失败。默认宿主 API 为 1.0，与现有 `PluginHost` 一致；声明 API 2
  的 manifest 对默认宿主协商失败，符合设计示例的预期。
- 离线 resolver：固定候选集（每个候选先经规范化 dict 重新校验，
  手工构造的 manifest 不能绕过契约）；同一 `plugin_id+version`
  重复出现报 `source_conflict`；每 ID 只选一个版本，选最高可行
  版本并在依赖不可满足时回溯；必需依赖缺失、循环、范围冲突、
  API 不匹配均报错并带依赖链；optional 依赖默认不启用，
  以 `(plugin_id, dependency_id)` 对显式启用后按必需依赖处理
  （同一对在该插件任一被选版本中声明都生效）；默认上限
  64 插件 / 256 边 / 8 层深度（根为第 1 层）/ 2 秒 / 10000
  搜索节点，超限报 `resolution_limit` 与无解区分。
- canonical lock：JSON 键排序、无空格、UTF-8 原样输出
  （`ensure_ascii=False`），含 lock 版本、宿主 API、roots、
  启用的 optional、每个插件的规范化 manifest 全文及其
  SHA-256、协商 API、已解析依赖与拓扑序（依赖在前、同层
  ASCII 序）。同一候选集/roots/宿主 API/optional 集合下，
  lock 字节与 SHA-256 与输入顺序无关、重复求解确定。

## 未实现 / 明确边界

- `forgemind_requires`、`python_requires` 与
  `python_dependencies[].version_range` 只做有界字符串校验，
  **不求值 PEP 440**；调用方不得把通过校验当作兼容性已满足。
  Python 依赖不解析、不生成 wheel lock。
- `license` 只校验 SPDX 表达式语法，不对照 SPDX 标识符清单，
  也不核验许可证文件。
- lock 中的 `manifest_sha256` 是规范化 manifest 的摘要，
  不是制品 digest；没有签名、来源信任或制品完整性证明，
  不能据此宣称可信注册表或安全安装。
- `capabilities`、`isolation`、`resources` 只是声明校验，
  没有 broker 授权、runner 选择或资源强制执行。
- 失败归因是确定性的（最深依赖链优先，其次
  cycle > missing > conflict > api > limit），但只报告一个
  失败，不枚举全部冲突。
- build metadata 并列时以版本字符串降序破平局以保证确定性；
  这不是 SemVer 优先级语义。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase9_manifest
PYTHONPATH=src python3 -m unittest discover -s tests
```
