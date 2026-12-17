# Phase 8 增量 8.7：retention / privacy hardening

## 范围

实现设计 §6 / §10 的 8.7 项：source policies、exports/import staging、backup inventory、compaction、safe operational receipts。只补缺口不重写：8.2 删除核心（tombstone/erase/restore/sweep、级联清理、request_id 幂等回放）保持不变，本增量不改 schema、不接入 bootstrap/controller/HTTP/gateway（8.8），不 commit/push；仅 Python 标准库，不访问网络。宿主负责授权与调度，无后台定时器。

新增模块 `memory_retention.py`，测试 `tests/test_phase8_retention.py`（23 项）。

## Source policies

`RetentionPolicy` 默认值即设计 §6 表：working TTL 1 小时、episodic 90 天、semantic 365 天（review due 180 天）、procedural 180 天（review due 90 天）、feedback 30 天、deletion receipts 30 天、ForgeMind-managed backups 7 天（opt-in 声明）。

- source-class cap 只能缩短层 TTL，不能延长；review due 随 cap 一并收紧。
- host exemption（indefinite）只对长期层生效，working 永远保留正 TTL。
- `deadline()` 从 insertion/promotion 时间（`created_at`）起算；读取永不续期。
- `stamp_retention(memory_id, source_class)` 把 policy 写到 `memory_meta`（source_class/policy_version/purge_after/review_due_at）与 `memories.expires_at`；已有更早 expiry 永不延长；tombstoned 行拒绝 re-stamp。
- legacy `promote(ttl=None)` 的 indefinite 语义不变，`overdue_report().indefinite` 向宿主报告数量。

## Overdue catch-up 与 receipt pruning

- `overdue_report()` 只报计数不带文本：expired 未 purge、tombstone purge due、review due、indefinite、超期 receipts 与最老 receipt 时间。离线/停机期间不承诺 24 小时 purge，重启后如实暴露逾期量。
- `catch_up(max_batches, max_rows=100, max_ms=50)` 有界分批调用既有 `sweep`，每批释放锁；未清完返回 `pending` 回执与 remaining_due。
- `prune_receipts()` 删除超 retention 且目标行已不存在的 receipts；若已声明备份早于 cutoff 则拒绝——receipts 必须比可恢复的最老备份活得久，否则 restore-replay 无从得知备份之后的删除。

## Export / import staging

- `export_memories()` 只导出 authorized active 且未过期行，永不导出 tombstone/expired/quarantined/superseded。evidence 默认只给 assessment 的 digest reference，raw evidence 需宿主显式 `include_raw_evidence=True`。命中已知 secret 模式的行跳过并计数，永不回显。manifest 含 policy_version、generation、排除计数、indefinite 数、按 mode 的 deletion receipt 计数、已声明备份类别、`external_copies_possible=True`、`forensic_erasure_claimed=False`。
- `stage_import()` 一律 stage 为 working proposal：声称的 layer/verified/verifier/confidence 全部忽略，永不把导入的 "verified=true" 当本地信任；provenance 标为 `import:<label>`，TTL 用 working policy（可被 source cap 缩短）。逐条 outcome 为 staged/existing/conflict/rejected，secret 模式在 staging 前拒绝且不回显；模式扫描不完整，不构成可存 secret 的许可。

## Backup inventory

`BackupInventory` 是宿主声明清单（未声明副本无法被发现）：label、category（managed_backup / exported_report / task_history / shell_history / model_call_log / third_party_backup / filesystem_snapshot / other_declared）、created_at、retain_until（默认 created + 7 天）、managed 标记。`report(now)` 给总数、逾期项（label/category/逾期秒数）、最老创建时间与类别集合，恒带 `external_copies_possible=True`。memory erase 无法抹除 task rows、shell history、model calls、导出报告与第三方备份中的相同文本，清单就是宿主盘点这些类别的地方。

## Compaction

`compact()` 是 best-effort 文件卫生，与逻辑删除回执分离：

1. 要求 writable、schema v3、无活跃事务，全程持 repository 锁。
2. `secure_delete=ON` 并回读确认（连接级，启用后保持开启并在回执中报告）。
3. 若 FTS 衍生表存在，先 `INSERT INTO memory_fts(memory_fts) VALUES('optimize')`：FTS5 'delete' 只给索引段打 tombstone，已删词条仍留在 shadow 表中，merge 后才真正消失（sentinel 测试实测）。
4. `wal_checkpoint(TRUNCATE)` 检查返回的 busy 位：reader 阻塞时返回 `pending_reader_blocked` 回执，不做 VACUUM、不宣称完成，永不手动 unlink WAL/SHM。
5. `VACUUM`（事务外执行）、再次 checkpoint、`integrity_check` + `foreign_key_check`；回执含 page/freelist 前后计数与安全 error_code。

回执恒带 `external_copies_possible=True`、`forensic_erasure_claimed=False`：旧 WAL 帧、备份、文件系统快照、SSD wear leveling 都不在其能力内，本设计不加加密、不宣称 forensic erasure。

## Safe operational receipts 与 restore-replay

- `OperationalReceipt` 是 allowlist 类型：operation/status/时间/generation/计数键白名单，结构上无法携带 payload、digest、source、author、evidence 或 memory id；`forensic_erasure_claimed` 恒为 False，status 枚举里没有 "forensically_erased"。`deletion_operational_receipt()` 把删除回执转成 counts-only 日志形态。
- `export_deletion_receipts()` 导出安全 receipt stream（request_id、memory_ids、mode、时间、generation；无 payload/digest/source/author/evidence），须存放在它可能要修复的备份之外。
- `replay_deletion_receipts()` 在恢复旧备份后重放：erase 回执（及 purge 时间已过的 tombstone）级联抹除复活行，未到期的 tombstone 重新隐藏并同步 FTS；receipt 行本身恢复，tombstone→erase 只升级不降级。幂等：第二次重放零变更。

## Sentinel 验证

`sentinel_scan(sentinels)` 扫描全部 live 表（canonical、sidecar、FTS docs/shadow、vector docs/chunks/jobs、relations）中含 sentinel 的行数，按表计数、永不回显 sentinel 文本。验收实测：erase 后 FTS MATCH 立即为空、各衍生表行级联消失，仅 `memory_fts_data` 影子段残留 tombstoned 词条；`compact()`（含 FTS optimize）后 scan 为空。Free page/WAL 残留是 compaction 的 best-effort 范围，不是 live 行。

## 验证

```sh
PYTHONPATH=src python -m unittest tests.test_phase8_retention
PYTHONPATH=src python -m unittest discover -s tests
```

全套 920 tests OK（8.6 的 897 + 新增 23）。

新增 retention 测试：23 项，覆盖 policy 默认/cap/exemption/stamp、overdue 计数与分批 catch-up、export 范围与 secret 跳过、import 不信任、backup 逾期与 prune 守卫、sentinel 全衍生表、reader-blocked WAL pending、compaction 完整路径、restore-replay 幂等与 tombstone 两种到期形态、operational receipt allowlist。

## 未完成

- feedback/traces 表尚不存在（设计中的可选层），`feedback_ttl` 目前只是 policy 常量，无 enforcement 对象。
- 加密与 forensic erasure 不在本设计内（§6 明示）；需要时另行立项。
- 入口集成（bootstrap/controller/HTTP/CLI 暴露 retention 操作）属 8.8。
- 跨 task history 的 subject 级综合删除是独立工作（§6 明示），本增量只提供 inventory 类别与计数。
