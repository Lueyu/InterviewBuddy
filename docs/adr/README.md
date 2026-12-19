# 架构决策记录（ADR）

本目录沉淀 InterviewBuddy 的「为什么这样设计」，与 [KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) 的「还差什么」互补。

- **事实源分工**：[KNOWN_ISSUES.md](../../KNOWN_ISSUES.md) 是短板清单与状态流转的唯一事实源；本目录只记录**已生效的架构取舍或明确接受代价的边界决定**，不替代短板状态更新。
- **来源**：第 0 波 `I2` 建立编号化 ADR 骨架，吸收第 1 波已落地安全/计费/协议决策（`0001`–`0012`），并随着架构重整（Wave 1–6）增补通用 Harness、两级插件、全量 MCP、作者层与记忆整理、双拓扑与存储配额决策（`0013`–`0018`）。设备执行、产品冻结、口述练习和复盘生成边界见 `0019`–`0022`。
- **演进约束**：一决策一页；历史决策被推翻或升级取代时，将旧 ADR 标为 `SUPERSEDED` 并在文件头注明取代项，不抹除历史演进脉络。

## 状态取值

| 状态 | 含义 |
|---|---|
| `PROPOSED` | 已提出，尚未落地 |
| `ACCEPTED` | 架构决定已生效，或明确接受当前取舍（含已知代价与复核条件） |
| `DEPRECATED` | 决定不再适用，保留历史记录 |
| `SUPERSEDED` | 启动期或历史方案已被后续 ADR / 新实现取代（文件头注明取代者） |

> 「记录既有决策」不等于「宣称没有缺口」——每篇 ADR 均须如实列出负面代价、已知短板与复核触发条件。

## ADR 索引（`0001`–`0024`）

| 编号与标题 | 状态 | 关联范围 | 一句话摘要 |
|---|---|---|---|
| [0001: 后台任务全局单并发](0001-global-single-worker-concurrency.md) | `ACCEPTED` | F2 / E1 | 用 PostgreSQL 事务级 advisory lock 串行化评分与项目分析 worker 认领决策，锁不跨网络执行窗口。 |
| [0002: 评分与证据链 fail-closed](0002-fail-closed-scoring-and-evidence.md) | `ACCEPTED` | B5 / D7 / C5 | LLM 故障走确定性规则降级，样本不足标 `INSUFFICIENT_EVIDENCE`，未执行验证禁止伪装成已验证。 |
| [0003: 不引入 LLM 与可观测性厂商 SDK](0003-no-vendor-sdk.md) | `ACCEPTED` | B7 / G2 / G1 | 用 `httpx` 直连兼容接口、PostgreSQL 自建指标与轻量日志链路，避免隐式重试和重依赖绑定。 |
| [0004: 用 UTF-8 字节估算 token 预算](0004-utf8-byte-token-budget.md) | `SUPERSEDED` | C1 / D6 | 启动期 UTF-8 字节启发式记录；已由 `C1` 模型感知 `TokenCounter`（区分窗口精确裁剪与账本安全上界）取代。 |
| [0005: evolution 策略激活默认熔断](0005-accepted-evolution-activation-fuse.md) | `ACCEPTED` | B5 | 离线投影样本不足以证明因果增益，在灰度、指标守护与自动回滚齐备前硬编码关闭策略激活。 |
| [0006: 追问建议与学习计划保持确定性规则](0006-accepted-rule-based-followup-and-planner.md) | `ACCEPTED` | B6 / D3 | 追问与学习计划由失分项确定性推导以保可复现归因，待 D3 难度标定后再评估模型排序。 |
| [0007: 代码题不执行用户代码，保持静态评审](0007-accepted-no-code-sandbox.md) | `ACCEPTED` | D7 | 个人实例/服务端不直接运行不可信代码，证据显式标注 `NOT_EXECUTED` 并拦截「测试已通过」虚假声明（本地设备可选 Docker 沙箱见 ADR 0013）。 |
| [0008: 私有模型预留先行与防取消结算账本](0008-private-model-reserve-settle-ledger.md) | `ACCEPTED` | E2 / G3 | 联网前独立事务冻结单价写入 `RESERVED`，返回后 `asyncio.shield` 保护结算，缺失用量保守留存 `UNKNOWN`。 |
| [0009: 模型出站白名单与字面 IP 直拨绑定](0009-vetted-ip-pinned-model-outbound.md) | `ACCEPTED` | H2 | 默认仅放行公网 HTTPS（本地 HTTP 须部署侧精确授权），建连重验 DNS 并绑定字面 IP 防御 DNS Rebinding。 |
| [0010: 外部导入资料降权合同与有界子进程解析](0010-untrusted-source-and-isolated-document-parser.md) | `ACCEPTED` | H3 / H4 | 文档经短期有界子进程（Windows Job / Linux rlimit + 压缩比/页数/像素闸）解析，全文携被动资料合同只告警不静默删文。 |
| [0011: 暂缓多模态直连与播客主观听感评测](0011-accepted-defer-multimodal-and-podcast-subjective-eval.md) | `ACCEPTED` | D8 / J4 | 战略延后 Vision/ASR 输入与播客听感评测，集中工程与算力预算攻克核心 Agent Runtime、RAG、Memory 与 Judge 校准。 |
| [0012: 原生多轮消息网关契约与收敛状态验证工作流](0012-native-multiturn-gateway-and-focused-workflow-scope.md) | `ACCEPTED` | B3 / C7 / B7 | 移除单条 `user` JSON 打包反模式与 `self.last_*`，升级为无状态原生多轮 `messages`（`AgentAdapter.complete`），并仅保留有后端状态验证的 `mock` 工作流。 |
| [0013: 两套部署拓扑（T1 云端+CLI / T2 完全自托管）、数据存储分工、配额与设备任务邮箱](0013-two-topologies-codekit-and-device-tasks.md) | `ACCEPTED` | Wave 3 / `DEPLOYMENT_PROFILE` | 禁止双模代码分叉，以 `DEPLOYMENT_PROFILE` 统一 T1/T2 代码底座；建立 PG 结构化边界、设备长轮询邮箱与服务端零代码执行铁律。 |
| [0014: 通用 Agent Harness、恒定工具面与唯一 fail-closed 策略引擎](0014-generic-harness-and-policy-engine.md) | `ACCEPTED` | Wave 2 / Harness | 删除正则门控与逐轮工具插拔，以 ≤18 个通用工具 + 会话内字节恒定 `ToolsetComposer` + `PolicyEngine` 将通用完成率由 `41.67%` 提至 `96.0%`、越权归零。 |
| [0015: 两级插件体系（Tier-A 一方插件 × Tier-B 纯声明式 Domain Pack × 创造模式）](0015-two-tier-plugins-declarative-packs-and-creation-mode.md) | `ACCEPTED` | Wave 4 / Packs & Authoring | 保留仓内能力插件和声明式行业包。新建行业包和 Tier-C 执行范围已由 ADR 0020 限制。 |
| [0016: 入口无关内核、全量 MCP 暴露与外部 Agent 角色隔离](0016-entry-agnostic-core-mcp-and-agent-roles.md) | `ACCEPTED` | Wave 5 / MCP | 保留注册表和传输协议。ADR 0020 已将对外权限收紧为只读。 |
| [0017: 作者层文件化（AuthoredStore）与夜间记忆整理（Memory Dreaming）](0017-authored-layer-files-and-memory-dreaming.md) | `ACCEPTED` | Wave 5 / `AuthoredStore` & Dreaming | 保留个人材料、密钥与证据分层。ADR 0020 关闭所有部署的自动记忆整理。 |
| [0018: 存储分层、300 MB 云端配额、半精度向量、全站熔断与 `ObjectStore`](0018-storage-split-quotas-and-object-store.md) | `ACCEPTED` | Wave 3 / Storage & Quotas | 延续 ADR 0013：PG 启用 `halfvec` 与 300 MB 云端配额、播客 MP3 迁出至 30 天 TTL `ObjectStore`（纯 httpx OSS / 本地磁盘）、`¥40/日` 熔断与 `codekit` 5 GB LRU 缓存。 |
| [0019 设备连接与执行回执](0019-device-execution-and-transport.md) | `ACCEPTED` | 设备与考试 | 在线单进程请求、显式离线队列、租约隔离和本机手动维护。 |
| [0020 AI 工程主线与冻结范围](0020-ai-engineering-product-boundary.md) | `ACCEPTED` | 产品入口、插件与后台 | AI 工程开放新建，保留历史材料；MCP 只读、自动记忆整理及自定义包/插件冻结（管理咨询双主线激活由 ADR 0024 修订）。 |
| [0021 口述练习的会话与题序](0021-voice-practice-turns.md) | `ACCEPTED` | Chat 与 Exam | 服务端保存题序和回答回执，练习不产生正式成绩。 |
| [0022 复盘与分身生成边界](0022-accepted-grounded-debrief-generation.md) | `ACCEPTED` | 复盘、引用与审批 | 模型输出需要原始材料支撑。缺少可用结果时保留原答，明确提示未完成。 |
| [0023: 四层每日自动化 RSI 自进化飞轮](0023-sota-rsi-daily-flywheel.md) | `ACCEPTED` | `scripts/rsi` / RSI Lab / Daily Workflow | 将单体脚本拆为严格无环四层包与双轨门禁（Track A 确定性修复 vs Track B 真模型盲测），通过每日定时 Autopilot 与后端 `flywheel_stages` 形成闭环，保留 ADR-0005 Tier 3 熔断。 |
| [0024: 双旗舰职业主线、一账号一方向绑定锁与声明式能力隔离](0024-dual-career-pack-isolation-and-binding.md) | `ACCEPTED` | `product_boundary` / `ai/packs/binding` / API & Harness | 修订 ADR 0020：激活 `management-consulting` 与 `ai-engineering` 双旗舰主线，以 `binding.py` 强制一账号一方向锁，并由 `PackContract` 统一驱动全链路 fail-closed 能力隔离。 |

## 附：第 1 波专项实施细则归档

以下非编号文档为第 1 波各交付项落地时留存的实现级协议与验收细则，与上方编号 ADR 互为详略参照：

- 检索理解：[a2-bounded-inventory-subjects.md](a2-bounded-inventory-subjects.md)（A2 有界题库清单句式）
- 成本账本：[e2-private-model-budget.md](e2-private-model-budget.md)（E2 私有模型货币预算细则，参见 [ADR 0008](0008-private-model-reserve-settle-ledger.md)）
- 可靠性与错误边界：[f7-safe-http-errors.md](f7-safe-http-errors.md)、[f7-first-send-feedback.md](f7-first-send-feedback.md)（F7 HTTP 错误脱敏与首条发送状态保留）、[f8-confirmed-lease-and-result-receipts.md](f8-confirmed-lease-and-result-receipts.md)（F8 已确认租约与结果回执）
- 运维探针与告警：[20261128-g4-readiness-liveness.md](20261128-g4-readiness-liveness.md)（G4 存活/就绪探针）、[2026-11-29-durable-alerts.md](2026-11-29-durable-alerts.md)（G3 持久化五路监控告警）
- 安全与输入边界：[h2-model-outbound-policy.md](h2-model-outbound-policy.md)（H2 出站细则，参见 [ADR 0009](0009-vetted-ip-pinned-model-outbound.md)）、[h3-untrusted-import-contract.md](h3-untrusted-import-contract.md)、[h4-bounded-document-parsing.md](h4-bounded-document-parsing.md)（H3/H4 导入与解析细则，参见 [ADR 0010](0010-untrusted-source-and-isolated-document-parser.md)）、[h8-bounded-json-inputs.md](h8-bounded-json-inputs.md)（H8 领域输入契约与 ASGI 字节上限）

## 新增 ADR 模板字段

编号递增，文件命名 `NNNN-kebab-case-title.md`，包含以下字段：

- 状态 / 日期 / 关联（`KNOWN_ISSUES` 条目编号 + 代码路径）/ 决策者
- 背景：当时的约束与风险，只写可查证的事实
- 决定：明确、可执行的结论
- 备选方案：至少列出被放弃的方案与放弃理由
- 后果：正面收益 + 负面代价 + 已知短板（不得因写了 ADR 就隐去缺口）
- 表述口径（`ACCEPTED` 取舍项必填）：面向复盘/面试的诚实边界表述
- 复核触发条件：什么条件下必须回来更新或新建 ADR 取代本文
