# Phase 10 增量 10.2：egress 与文件 broker 策略契约（P10-B 契约部分）

按 [Phase 10 设计](phase9-10-design.md) §3.5、§3.8、§3.9 的
NET/FS 负例方向，本增量实现 egress 与文件 broker 的**纯逻辑策略
校验**。设计 §3.10 的 P10-B 是 L2 runner（namespace/cgroup/
seccomp、真实 FS/network broker 与对抗清单全例）；本增量只是其
契约部分，**P10-B 验收未完成**，不得据此宣称隔离成立。

本增量新增文件：

- `src/forgemind/egress_policy.py`：策略校验，纯标准库、纯逻辑。
- `tests/test_phase10_egress.py`：正反例与真实临时目录 symlink 用例。
- `docs/phase10-increment-10.2.md`：本说明。

**本层不做真实网络、不查 DNS、不创建文件。** 唯一的文件系统接触
是 `validate_broker_path_in_root` 的逐级 `lstat`。未来 broker/代理
仍必须：连接 `validate_resolved_ips` 返回的已校验地址本身（连接时
重新解析会重开 DNS rebinding），同时用主机名做 TLS SNI/证书校验、
忽略代理环境变量、永不跟随 redirect；按实际流式字节（头部+
解码后正文）计数并超额中止，不信任声明的 Content-Length；用目录
FD + `O_NOFOLLOW`/`O_EXCL` 打开 broker 文件——本层的 `lstat`
检查是策略校验，不是防竞态的打开方式。

## Egress 策略

- `EgressPolicy`：域名 allowlist（精确主机或 `*.` 单级子域通配，
  不匹配 apex 与多级子域；空列表 = 无 egress）、端口/方法/
  Content-Type allowlist、请求/响应/总字节配额。策略构造即校验：
  域名必须规范（小写 ASCII、IDNA 以 `xn--` 形式给出、无尾点/
  下划线/百分号编码、非数字末段）；`CONNECT`/`TRACE` 不可被
  允许。redirect 与 IP 字面量没有开启开关，构造上拒绝。
- `validate_egress_target(policy, url, method=..., ...)`：只批准
  HTTPS；拒绝 userinfo、fragment、反斜杠、超长/控制字符 URL；
  主机按 netloc 原文校验（不信任 `urlsplit` 的小写化），端口
  必须规范写法且在 allowlist；方法大小写敏感精确匹配；
  Content-Type 在策略声明时必填且按 `type/subtype` 匹配
  （参数如 charset 忽略）。批准结果 `EgressDecision` 只含
  scheme/host/port/method，不含路径/query，可安全记日志。
- 非规范主机编码一律拒绝而非规范化，避免校验器与连接器解释
  不一致：整数/十六进制/八进制 IP（`2130706433`、`0x7f000001`、
  `0177.0.0.1`、`127.1`）、IPv4/IPv6 字面量（含 bracketed 与
  IPv4-mapped）、大写、尾点、百分号、Unicode 点号、下划线，
  以及 `localhost`/`.local`/`.internal` 等特殊后缀（allowlist
  里写了也不行，策略构造期即拒）。
- `validate_resolved_ips(policy, host, addresses)`：解析后校验。
  主机须在 allowlist；DNS 答案 1–64 条、逐一校验，**任一非公网
  地址拒绝整个答案**（rebinding 答案常混公网+私网记录）。
  非公网范围显式列表，不依赖各 Python 版本行为变化的
  `is_global`：私网、loopback、link-local（含云 metadata
  `169.254.169.254`）、ULA（含 `fd00:ec2::254`）、CGNAT、
  benchmarking、文档网段、多播、保留段，以及 IPv4-mapped、
  NAT64、6to4、Teredo 等过渡前缀（内嵌 IPv4 可能被下游栈
  提取）。地址须规范写法（无前导零、展开/大写 IPv6、zone ID）。
- `decide_redirect` / `validate_no_redirect`：redirect 一律拒绝，
  同主机也不例外——它是第二次由插件影响的目标选择，broker 应
  把它作为请求失败暴露，而不是跟随。
- 配额：`check_transfer_sizes` 校验请求/响应/累计总字节并返回
  剩余总额；bool 不算 int，负数拒绝。计数口径由 broker 负责
  （实际流式字节），本层只做算术与上限。

## 文件 broker 路径

- `FileBrokerPolicy`：输出扩展名白名单（小写 `.ext`）、单文件/
  总大小、最大深度与单组件字节数。
- `validate_broker_path(policy, path, component_kinds=...)`：路径
  必须是已解码的原始相对路径。拒绝绝对路径、盘符/UNC/反斜杠、
  `..`/`.`/空组件、百分号编码与 `:`（盘符/ADS，防止后续层
  重新解释）、控制字符、尾随点/空格、Windows 保留名。
  扩展名只看最终组件的最终后缀（`out.json.exe` 拒、
  `REPORT.JSON` 按小写匹配）；内容不检查，扩展名不是类型证明。
- symlink 组件两种校验方式：调用方提供逐组件 `lstat` 结果
  （kind 字符串、stat mode 或 `os.stat_result`），任一 symlink/
  特殊文件拒绝，中间组件须为目录或缺失、最终组件须为普通
  文件或缺失；或 `validate_broker_path_in_root(policy, root,
  path)` 对真实目录逐级 `lstat`（root 本身须为非 symlink
  目录，首个缺失组件后停止）。两者都有检查-打开竞态，broker
  仍须目录 FD + `O_NOFOLLOW` 打开（见上）。
- `validate_output_file` / `check_output_quota`：单文件与批量
  总大小校验，返回剩余额度。硬链接/稀疏文件计量是 broker 的
  职责，本层只汇总调用方给出的实际字节数。

## 未实现 / 明确边界

- 无 L2/L3 backend：namespace/cgroup/seccomp、真实文件/网络
  broker、DNS 解析与连接绑定、TLS 校验、审计 spool 均未实现。
  设计 §3.9 对抗清单（FS/NET/ENV/RES/ESC/RPC/LIFE/AUD/PLG/SUP）
  仍未在真实隔离环境运行；本增量测试是纯逻辑正反例，不是
  sentinel 观测证据。
- 未与 plugin runner（9.3）、sandbox 账本（10.1）或
  `sandbox.py` 接线；策略对象不被任何执行路径强制。
- Content-Type 只校验声明值；实际响应类型、压缩炸弹、慢速
  响应与重复头处理属未来代理实现。

## 测试

```sh
PYTHONPATH=src python3 -m unittest tests.test_phase10_egress
PYTHONPATH=src python3 -m unittest discover -s tests
```

测试覆盖：策略构造负例、精确/通配主机正例、IP 字面量与非规范
编码拒绝、URL/method/端口/Content-Type 负例、配额、公网解析
正例、非公网网段逐一拒绝、混合答案 rebinding 整拒、畸形答案、
redirect 全拒、broker 路径穿越/编码/扩展名负例、组件 kind 与
真实临时目录 symlink（中间/最终/root）拒绝、输出大小与总配额。
