# Phase 9 增量 9.2：本地 catalog、wheel staging 与 journal（P9-B）

按 [Phase 9–10 设计](phase9-10-design.md) §2.10–2.12、§2.14 的 P9-B，
本地管理层已实现：操作员指定根目录的 catalog、wheel staging 校验、
原子发布、状态机、journal 检查点与崩溃恢复、单 writer 锁、
last-known-good 回滚记录。

本增量新增文件：

- `src/forgemind/plugin_catalog.py`：catalog 实现，纯标准库。
- `tests/test_phase9_catalog.py`：unittest 正反例。
- `docs/phase9-increment-9.2.md`：本说明。

**本层不导入、不加载、不执行任何插件代码，没有 runner、broker 或
隔离强制执行。** 因此启用入口命名为 `prepare_enable`（别名
`mark_enabled`）：它只做契约校验（制品 digest 复核、manifest 重解析、
observer API 协商、必需依赖已安装且已启用且在版本范围内、必需能力
拒绝）并把 catalog 状态切换为 `enabled`、记录 last-known-good，
供未来 P9-C runner 消费。`enabled` 只是 catalog 状态，
**不是执行许可证明、不是沙盒或隔离声明**；第三方插件在 P9-C 完成前
不得据此自动启用。现有 `PluginHost` 可信进程内路径不变，
本模块未接线到宿主启动流程。

## 布局与根目录

```text
<root>/catalog.json      元数据（权威），原子 rename 发布
<root>/journal.jsonl     append-only 操作检查点
<root>/.writer.lock      单 writer flock
<root>/artifacts/<plugin_id>/<version>-<sha256[:16]>/{artifact.whl,payload/…}
<root>/staging/<op-id>/  安装暂存，恢复时清除
<root>/state/<plugin_id>/ 插件状态，卸载默认保留
```

- 根目录由操作员指定；根目录本身或 `artifacts`/`staging`/`state`
  子目录、`catalog.json`、`journal.jsonl`、`.writer.lock` 为 symlink
  时拒绝（`symlink_rejected`）。根目录的父路径是操作员的选择，
  不在本层审查范围内。
- 构造时校验/创建布局并在 writer 锁内运行崩溃恢复；已有 writer
  持锁时构造与一切写操作报 `lock_conflict`（flock 为 advisory，
  只排除协作 writer；崩溃 writer 的锁由 OS 释放）。
  `get`/`list_plugins` 无锁读取原子替换的元数据快照。
- 元数据加载时全量校验（形状、状态、版本、digest 格式、制品路径与
  存储 manifest 的一致性）；损坏报 `catalog_corrupt` 并 fail-closed，
  不自动修复、不把残留当空 catalog。`catalog.json` 缺失但制品/
  状态/journal 存在同样是 `catalog_corrupt`。

## install：wheel staging

- 只接受本地 `.whl` 文件（`O_NOFOLLOW` 打开、拒绝 symlink 源）；
  sdist/VCS/editable 形式报 `unsupported_artifact`。源文件先流式复制
  到 staging 并在复制时计算 SHA-256，被校验的正是被记录 digest 的
  字节，不存在 hash 后重开的替换窗口。可选 `expected_sha256`
  操作员固定 digest，不符报 `digest_mismatch`。
- zip 条目校验（全部 fail-closed，固定错误码）：路径穿越/绝对路径/
  盘符/反斜杠/空与 `.`/`..` 组件（`path_traversal`/`unsafe_entry`）；
  重复条目及 NFC+casefold 归一碰撞（`duplicate_entry`）；任意位置
  `.pth`/`.egg-link`（`pth_rejected`）；symlink 与非普通文件 unix
  模式、加密条目、不支持的压缩方式（`unsafe_entry`；zip 没有
  hardlink 条目类型，提取只新建普通文件，不产生指向宿主的链接）；
  条目数上限（默认 4096，`too_many_entries`）；声明与实际流式解包
  字节双重上限（总计默认 128 MiB、单文件与 wheel 文件上限可经
  `CatalogLimits` 调小便于测试，`artifact_too_large`）。
- 结构要求：恰一个根目录 `forgemind-plugin.json`（嵌套同名拒绝），
  用 Phase 9-A `parse_manifest` 严格解析（`manifest_missing`/
  `manifest_invalid`）；恰一个 `.dist-info` 且含
  `WHEEL`/`METADATA`/`RECORD`（`invalid_wheel`）；entrypoint 模块
  文件必须在 payload 内（`entrypoint_missing`，只查存在，不导入）。
- 提取经 directory fd + `O_EXCL|O_NOFOLLOW` 手工流式进行，逐文件
  记录 SHA-256；文件权限收紧为 `0444`、目录 `0555`（只读-ish，
  不是不可变证明，属主仍可改，故启用前复核 digest）。
  staging 与制品同文件系统，原子 rename 发布并 fsync 父目录。
- 记录 wheel SHA-256/size、manifest 摘要（规范化 manifest 的
  SHA-256）与逐文件 digest。安装结束状态为 `disabled`。
  同 `plugin_id+version` 不同字节报 `source_conflict`（已发布版本
  不可变），相同字节重装幂等；`enabled`/`quarantined` 时装新版本
  报 `invalid_state`。

## 状态机

具体状态为 `disabled` / `enabled` / `quarantined`（设计中的
installed 是「已安装」统称，新装插件的具体状态即 `disabled`）。

| 转换 | 条件 |
| --- | --- |
| （无）→ `disabled` | `install_wheel` 校验发布完成 |
| `disabled` → `enabled` | `prepare_enable` 全部契约校验通过后才提交，并追加 last-known-good 记录 |
| `enabled` → `disabled` | `disable`；有已启用必需依赖者时 `dependency_in_use` |
| `disabled`/`enabled` → `quarantined` | `quarantine`（安全动作，恒允许）或 digest/制品校验失败自动隔离 |
| `disabled`/`quarantined` → `disabled`（换版本） | `rollback` 到最近 last-known-good 且非当前版本，digest 复核后切换，结束为 `disabled`，不自动启用 |
| `disabled`/`quarantined` → （无） | `uninstall`；自身 `enabled` 或有已启用必需依赖者拒绝；默认保留 `state/` |
| 状态删除 | `purge_state` 独立操作，`enabled` 时拒绝，幂等；非原子，崩溃后重跑完成 |

非法转换报 `invalid_state`，不存在报 `not_found`。必需依赖缺失/
未启用/版本不符分别报 `dependency_missing`/
`dependency_not_enabled`/`dependency_version_mismatch`；
已启用 optional 依赖版本不符同样拒绝。manifest 声明必需能力
（`capabilities.required` 非空）时 `prepare_enable` 报
`capability_unavailable`：没有 broker 就无法强制，拒绝而非假装授权。
API 协商失败报 `api_mismatch`。依赖环无法启用（启用要求依赖先
已启用），无需额外环检测。

## journal 与崩溃恢复

每个写操作在 journal 记录 `begin`，install 另有 `staged`/`verified`/
`published`，成功以 `committed` 结尾，失败 `aborted`，隔离另记
`quarantined`；记录含 seq、op_id、plugin/version/sha256 与
generation，不含路径与秘密。journal append 后 fsync；尾部撕裂行
（崩溃于 append 中途）截断，中间损坏报 `catalog_corrupt`。

恢复（构造时及每个写操作开始时，writer 锁内）以已提交的
`catalog.json` 为权威：清除全部残留 staging 与元数据临时文件；
删除未被已提交元数据引用的制品目录（已发布未提交、或已卸载未删完
的残留）；被引用但缺失的活动制品使该插件转 `quarantined`
（`artifact_missing`）；未终结的 journal 操作补记 `recovered`。
残留 staging/制品永远不构成启用许可：恢复结果只能是完整的旧
generation 或完整的新 generation。卸载先提交元数据删除、再删制品，
崩溃只留下待清理的未引用制品，不产生悬空引用。

## 未实现 / 明确边界

- 无 runner/broker/隔离：`enabled` 不执行代码、不授予能力、
  不证明任何隔离等级；`isolation`/`resources`/`capabilities` 仍是
  manifest 声明。P9-C 前不得开放第三方自动启用。
- 无签名/注册表/来源信任：SHA-256 只检出相对 catalog 记录的变化；
  能同时改写制品与 catalog 的本地写者不在本层威胁模型内
  （catalog/journal 权限收紧为属主，但不做记录签名）。
- 无远程下载、依赖求解接线与 Python 依赖安装：依赖只查 catalog 内
  已安装/已启用状态与版本范围；`python_dependencies` 不处理。
- `forgemind_requires`/`python_requires` 仍只做 Phase 9-A 的有界
  字符串校验，不求值 PEP 440；dist-info 只查结构，不核对
  METADATA 与 manifest 的名称/版本一致性（manifest 为权威）。
- 回滚目标是「最近一次通过 `prepare_enable` 且非当前版本」的记录；
  连续回滚会在已知良好版本间切换。非活动版本制品缺失在回滚复核
  时才暴露（活动版本缺失在恢复时隔离）。
- journal 只追加不轮换（64 MiB 上限，超限 fail-closed）；
  状态目录内容不解释、不备份，保留/删除策略由宿主决定。
- flock 为 advisory：不协作的外部写者、属主权限与 root 不在本层
  防御范围内；只读权限是纵深防御，不是不可变性。`get`/`list_plugins`
  是元数据快照、不复核 digest；启用后篡改由 `verify()` 检出并隔离，
  未来 runner 在执行前必须再次复核 digest，不能只信 `enabled` 状态。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase9_catalog
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：正常 install/`prepare_enable`/disable/uninstall/purge、
升级与回滚、依赖顺序与占用拒绝、穿越/symlink/`.pth`/重复/超量
拒绝且无代码执行（哨兵文件与 `sys.modules` 双查）、journal 残留
与撕裂尾恢复、锁冲突、状态机非法转换、digest 变化隔离。
