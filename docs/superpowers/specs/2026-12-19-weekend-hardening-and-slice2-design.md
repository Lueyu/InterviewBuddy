# 周末三连战：商业 Ready 全仓加固、Slice 2 长期记忆消融与全站基准刷新设计规约

- **日期**：2026-12-19
- **基线提交**：`origin/dev@129a935e`（含 PR #359–#362 交互式课程 Slice 1/2、PR #347–#351 零索引 Edge Agent 与 RSI Tool Watchdog、PR #327–#328 AI Harness 8+2 同构解耦）
- **战略目标**：在 2026-12-31 前达到**工业级 / 商业 Ready 标准**，并为 2027-02 上海 AI Agent 社招补齐 **RAG v3 + Slice 1 短程上下文 + Slice 2 长期记忆 + 零索引跨语言 Edge Agent** 的最新同 SHA 实证闭环。
- **执行优先级**：今天先启动 **Campaign 1（对应本周末第一阶段 Slice：切片 1A → 1B → 1C-1 → 1C-2）**；完成后依序接力 Campaign 2 与 Campaign 3。

---

## 1. 全局执行总控与安全红线

### 1.1 分支接力与交付终点（已用户授权）
- **单切片独立 Worktree**：每个代码修改切片均从最新 `origin/dev` 切出独立 worktree 与独立功能/重构分支，绝不直接修改主工作区 `D:/agent-interview`。
- **统一合入流水线**：
  `git fetch origin dev` → 建独立 worktree → 实现与补测 → 隔离 PostgreSQL 16 全量相关测试 + `test_architecture_boundaries.py` 架构门禁 → **独立只读 Review Agent 审查** → CI/本地验证与审查全绿后自动合入 `origin/dev` → `git fetch origin dev` 供下一切片接力。
- **独立审查 P0 一票否决项**：
  1. 模板/关键词/静态规则冒充 LLM 推理（壳通脑假 / Reward Hacking）；
  2. 工具层未完成返回 `ok=True`、异步冒充同步、异常 `except` 吞错、空列表短路降级；
  3. 双角色越权（向 `standard` 账号暴露 `/ops`、`/dev` 或开发者诊断）；
  4. 破坏既有 HTTP 路由契约、CLI 公开接口或 4 层单向无环 DAG。
- **严禁触碰的终点边界**：绝不合并 `master` 分支、绝不触碰阿里云 ECS 生产部署、绝不改主题色/路由/页面大布局、绝不硬拆前端 `ChatWorkspace.tsx`（158KB）。

### 1.2 BYOK 全局预算账本与断点续跑契约
- **预算上限**：全周末所有 live LLM / Embedding / Rerank 调用实时记账至 `.agent-runs/weekend-20261219/budget_ledger.jsonl`（字段：`ts, campaign, script, model, prompt_tokens, completion_tokens, cost_cny, cumulative_cost_cny`）。
  - 累计触及 **¥1,200**：降档告警，停止非核心重复试跑；
  - 累计触及 **¥1,500**：**硬熔断**，立刻中止新增 live 调用，保留已完成结果并继续推进纯确定性工程任务。
- **高并发 + 零浪费断点续跑**：Campaign 2 与 Campaign 3 所有新增大样本 live 评测脚本强制具备：
  1. 受控异步并发信号量（8–12 路并发 + 429/5xx 指数退避 + 进程内实时累加预算校验）；
  2. 逐题 JSONL 增量落盘（`--resume`），已跑完样本通过 `(case_id, arm, model)` 幂等跳过，中断 0 浪费。

### 1.3 小 UI / 易用性微调边界（已用户授权）
- 允许在不改大面积布局、主题色板与路由结构的前提下，直接修复全流程无头走查中发现的**小体验毛刺**（晦涩文案、空状态缺失、报错缺少恢复指引、加载态缺反馈、局部文本溢出/对齐错位）。
- 每一项 UI 微调必须保留修改前后对照记录（文件、位置、修改前/后描述与无头截图路径），统一汇总进周一总报告。

### 1.4 周一统一交付物
- `.agent-runs/weekend-20261219/MONDAY_BRIEF.md`：按顺序汇总所有合入 `origin/dev` 的 PR 与 SHA、全仓审计排雷清单、UI 微调明细与截图索引、Slice 2 & Campaign 3 帕累托战报摘要、BYOK 实花账单、诚实代价清单以及 `dev → master` 发布前 5 分钟人工核验步骤。

---

## 2. Campaign 1（第一阶段 · 今日先行）：全仓对抗审计 + 排雷微调 + 巨石瘦身与棘轮门禁

### 2.1 切片 1A · 五路只读全仓对抗审计（零代码修改，纯消费 Ultra 额度）
基于 `origin/dev@129a935e` 并行派发 5 个独立只读子代理，聚焦最新全仓（含刚合入的 PR #359–#362 交互式课程、零索引 Edge Agent、RSI Watchdog 与 AI Harness 8+2）：

| 审计轨道 | 核心检查范围 | 必须产出的实锤格式 |
|---|---|---|
| **轨 1：安全与双角色越权** | `server/app/api/v1/`、`web/src/interview/`、鉴权/租户隔离、`standard` vs `developer`/`owner`、密钥脱敏与不可信导入注入 | `文件:行号` + 触发路径 + 权限/泄露后果 + P0/P1/P2 |
| **轨 2：工具诚实度与协议残骸** | `server/app/ai/harness/tools/`、`packages/cli/`、`packages/codekit/`；查未完成返 `ok=True`、吞错、空集合短路、旧 `device_tasks` 僵尸生产者与遗留提示词 | `文件:行号` + 假成功/吞错调用链 + 修复建议 |
| **轨 3：并发、锁与状态机竞态** | `server/app/domains/study/chat/`、`server/app/domains/assessment/`、Worker 租约续期、计费/配额幂等、SSE 断流与取消竞态 | `文件:行号` + 并发时序复现条件 + 数据损坏/卡死风险 |
| **轨 4：结构债务与契约漂移** | Wave 1–2 薄兼容壳残留、后端响应字段 vs 前端 TS 类型漂移、内部枚举值/哈希主键直出上墙、未用死代码 | `文件:行号` + 双端不匹配证据 + 最小收敛方式 |
| **轨 5：真人路径无头浏览器体检** | 在隔离 PG16 + 本地回环栈上，实走「注册/登录 → 配模型 → 导项目/资料 → 聊天问代码 → 组卷测评 → 复盘」全流程 | 页面路由 + 体验毛刺描述 + 控制台/网络错误 + 截图路径 |

- **汇总产物**：`.agent-runs/weekend-20261219/audit_findings.md`（经去重与交叉复核，剔除误报，仅保留可验证实锤）。

### 2.2 切片 1B · P0/P1 实锤排雷 + 定点小 UI/易用性微调（独立 PR → 自动合 `dev`）
- **排雷范围**：清剿 `audit_findings.md` 中所有实锤 **P0** 与高确定性 **P1** 缺陷（P2 仅登记账本，不抢占工时）。
- **测试纪律**：每项后端/CLI Bug 必须严格遵循 Red→Green，新增确定性回归测试防止复发。
- **体验微调范围**：落地轨 5 确认的小易用性/UI 缺陷修复（严守 1.3 节红线），并重新运行无头浏览器验证截图留证。

### 2.3 切片 1C-1 · 端侧 CLI 巨石零回归拆解 + 棘轮门禁（独立 PR → 自动合 `dev`）
- **实测现状（`origin/dev@129a935e`）**：`packages/cli/interviewbuddy_cli/` 有 6 个超 550 行文件，其中 `daemon_ws.py` 达 **2,240 行**（超标 4 倍），其余 5 个为 `local_agent_tools.py`（1,153L）、`local_agent.py`（1,086L）、`local_policy.py`（932L）、`edge_evidence_agent.py`（699L）、`main.py`（698L）。
- **拆分架构**：
  - 将 `daemon_ws.py`（2,240L）按单一职责拆为 4 个 `<= 550` 行模块，**保留 `EdgeDaemonWsClient` 公开类名、构造参数、所有公开/测试引用方法名与模块顶层工具函数 100% 兼容**：
    1. `packages/cli/interviewbuddy_cli/daemon_lifecycle.py`（`<= 500L`）：进程启停、PID 检测、`state.json` 读写、开机自启、Docker/Git 探测、WS URL/连接尝试构建；
    2. `packages/cli/interviewbuddy_cli/daemon_rpc_code.py`（`<= 550L`）：代码仓库探测 RPC（`list_tree`、`read_skeletons`、`read_slices`、`search_text`、`fast_search`、`read_symbol_slice`、`git_forensics`、`repo_resolve_or_fetch`）；
    3. `packages/cli/interviewbuddy_cli/daemon_rpc_exec.py`（`<= 550L`）：执行与深度研究 RPC（`run_readonly_command`、`sandbox_run`、`deep_research`、`deep_scan_start`、`deep_scan_status`、`query_local_code_evidence`、跨设备审批等待）；
    4. `packages/cli/interviewbuddy_cli/daemon_ws.py`（`<= 550L`）：`EdgeDaemonWsClient` 核心连接循环、帧分发、重连退避、离线邮箱排空、策略监听，通过组合/混入委托上述模块并重导出兼容符号。
  - **棘轮 CI 门禁**：在 `server/tests/test_architecture_boundaries.py` 新增 `packages/cli/interviewbuddy_cli/` 的 `<= 550L` 行数门禁，对尚未拆解的其余 5 个历史存量文件设**向下棘轮上限表**（锁定当前精确行数，只准减不准增，任何新增文件严格 `<= 550L`）。
- **验收标准**：`packages/cli/tests/`、`packages/codekit/tests/` 与 `server/tests/test_architecture_boundaries.py` 100% 全绿，独立 Review 零行为变更确认。

### 2.4 切片 1C-2 · 后端超标 API 路由瘦身 + 棘轮门禁（独立 PR → 自动合 `dev`）
- **实测现状（`origin/dev@129a935e`）**：`server/app/api/v1/` 共有 10 个超 550 行文件，其中 Top 5 超过千行：
  `study_chat.py`（1,570L）、`settings.py`（1,522L）、`exams.py`（1,294L）、`bank.py`（1,173L）、`ops.py`（1,070L）；次级 5 个：`memory.py`（919L）、`devices.py`（849L）、`study_chat_accept.py`（760L）、`twin.py`（656L）、`projects.py`（643L）。
- **拆分架构**：
  - 将 Top 5 巨型路由（`study_chat.py`、`settings.py`、`exams.py`、`bank.py`、`ops.py`）分别按业务子域拆分为**同目录下子路由/Schema 辅助模块**（如 `study_chat_stream.py`、`exams_grading.py` 等），原文件保留为薄聚合入口通过 `include_router` 挂载并重导出单测依赖符号，全部压至 **`<= 550` 行**；
  - 严守 **API 零漂移契约**：OpenAPI 路径集合、HTTP 方法、状态码、请求/响应 Schema 与既有模块导出符号（兼容单测 `monkeypatch`）100% 不变；
  - **棘轮 CI 门禁**：将 `server/app/api/v1/` 正式纳入 `server/tests/test_architecture_boundaries.py` 的 `<= 550L` 静态门禁，仅对剩余 5 个次级存量文件（`memory.py` / `devices.py` / `study_chat_accept.py` / `twin.py` / `projects.py`）施加**严格向下棘轮上限表**（只准减不准增，新文件一律 `<= 550L`）。
- **验收标准**：隔离 PG16 上全量后端 pytest、OpenAPI 路由快照对比测试与 `test_architecture_boundaries.py` 100% 全绿。

---

## 3. Campaign 2：Slice 2 长期记忆系统解耦与旗舰科学消融

### 3.1 现状诊断（`origin/dev@129a935e` 实证）
1. `server/app/ai/harness/context/auto_recall.py` 是 `test_architecture_boundaries.py` 中**唯一残余的 ORM 豁免文件**（直连 11 张 ORM 表），且按题召回仅使用纯 2/3-gram 词面命中率 `_score_text`，未接入统一神经语义召回。
2. `server/app/ai/memory/long_term/ranking.py` 仍硬编码旧版 BGE 余弦底噪 `_BGE_ISOTROPIC_FLOOR = 0.36` 及 30+ 个未经消融校准的经验常量（`_TYPE_IMPORTANCE`、`_DECAY_PROFILE`、`tier_boost`、`user_boost`、`conf_factor`）。
3. 需显式核查并兜牢 `MemoryItem` 向量空间按 `embedding_model` 指纹隔离（防止历史 BGE 向量与新 `Qwen3-Embedding-4B` 向量跨空间混算）。

### 3.2 切片 2A · 架构摘刺 + 向量空间隔离 + 双拓扑对齐（独立 PR → 自动合 `dev`）
- **摘除最后 ORM 豁免**：在 `server/app/ai/harness/contracts/ports.py` 定义 `AutoRecallStorePort(Protocol)`，把 11 表数据库读取下沉至 `server/app/domains/study/chat/ports.py` 适配器，彻底删除 `_HARNESS_CONTEXT_ORM_ALLOWLIST`，实现 `ai/harness/` **100% 零 ORM 污染**。
- **双拓扑与模型隔离**：
  - 校验并补齐 `MemoryItem` 向量检索的模型指纹隔离（不匹配当前 `embedding_model` 的向量不参与余弦计算，走异步重建或词法兜底）；
  - 严守双拓扑分治：**2C2G 云端零 ONNX**（统一走远程 `Qwen/Qwen3-Embedding-4B` + `Qwen/Qwen3-Reranker-4B`）；**本地无 Key 底线**保留词法 + 覆盖率双门控与诚实拒答；
  - 将 `auto_recall.py` 的记忆召回接入统一长期记忆检索服务（支持注入 Port），替代纯 2/3-gram 词面数数。

### 3.3 切片 2B · 旗舰多模型科学消融 + 复杂度减法 + 公开集盲测（独立 PR → 自动合 `dev`）
严格遵循 `evaluating-arch-tradeoffs` 五阶段协议（预估 BYOK ¥350–600）：
1. **尺子卫生与物理隔离**：
   - **国际公开外部锚点（150–200 题，SHA-256 锁定）**：**LongMemEval**（跨会话信息更新、时间推演、偏好演化、拒答）+ **LoCoMo**（长跨度事件回忆与旧账纠偏）精选代表切片，脚本可复现拉取并校验哈希；
   - **自建面试长程集**：按源用户/场景簇严格零重叠拆分 `DEV`（40 题，仅用于超参扫描）与 `BLIND_TEST`（60 题，锁 SHA-256 一次性盲测），全量过 4-gram Jaccard 重复门禁。
2. **DEV 网格消融与复杂度减法**：
   - 同台对比 5 臂：
     - `Arm 0`：纯词法保底（验证本地无 Key 基线）；
     - `Arm 1`：极简神经版（远程 Dense + Rerank，零人工衰减/类型 boost）；
     - `Arm 2`：现行线上公式（含 BGE `0.36` 底噪与 30+ 魔法数）；
     - `Arm 3`：DEV 网格校准版（移除 BGE 残骸，显式优化目标函数扫描衰减曲线/权重/Top-K/拒答阈值）；
     - `Arm 4`：最优检索 + NLI 冲突演化闭环。
   - **剪枝铁律**：凡跑不赢 `Arm 1` 极简版的复杂启发式系数当场从生产代码删除。
3. **双档模型帕累托 + 异构强裁判自动分桶**：
   - 主系统双档对照：**经济档**（`deepseek-v4.1-flash` / `DeepSeek-V3.2`）vs **旗舰档**（`qwen4-max`），输出准确率 × 延迟 × 单次成本帕累托前沿；
   - **异构强裁判**（强制与主生成模型不同家族）做原子级核验并自动归因分桶：`retrieval_miss`（未召回）/ `stale_memory`（召回过期旧账）/ `conflict_unresolved`（冲突未覆盖）/ `generation_hallucination`（生成编造）；
   - 锁定胜出参数后一次性跑完 `BLIND_TEST` 与公开集，落盘 `docs/benchmarks/slice2-memory-dev-20261219.json`、`docs/benchmarks/slice2-memory-blind-20261219.json`、`docs/benchmarks/slice2-memory-public-20261219.json` 与可读报告 `.md`（含三列诚实代价清单）。

---

## 4. Campaign 3：跨语言 Edge 评测（`A5`）+ 混沌压测 + 全站基准大刷新

### 4.1 切片 3A · 跨语言零索引 Edge Agent 实测与边界修复（闭环 `A5`，独立 PR → 自动合 `dev`）
- **测试矩阵（预估 BYOK ¥100–180）**：构建/固定 SHA 的 **Python / TypeScript / Go / Rust** 四语言真实开源或代表性工程仓，每语言 6–8 个真实面试代码深挖任务（共 24–32 任务），覆盖调用链追踪、并发原语定位、错误处理契约与跨文件符号引用，同步对比经济档与旗舰档模型。
- **核心量化指标**：真实符号定位率、证据路径与行号零编造率（反事实引用校验）、平均 ReAct 轮数、端到端墙钟耗时、单任务 Token 成本。
- **以测促修**：实测暴露的非 Python 语言骨架解析、符号切片或路径过滤缺陷在同 PR 修复并补单测，将 `KNOWN_ISSUES.md` 中 `A5` 更新为 `DONE` 并落盘 `docs/benchmarks/edge-crosslang-a5-20261219.json`。

### 4.2 切片 3B · 商业级混沌故障注入 + 全站战报大刷新 + RSI Watchdog 验收（独立 PR → 自动合 `dev`）
- **5 项商业上线混沌故障注入自动化测试**（纳入常规 pytest 套件）：
  1. **Edge WSS 中断重连排空**：RPC 执行中途断连，恢复后离线邮箱 `drain_tasks` 自动排空，无丢失、无假成功；
  2. **评分 Worker 强杀接管**：执行中途终止 Worker，另一 Worker 租约到期安全接管且外部计费调用计数 `== 1`；
  3. **多会话并发冲击 2C2G 准入与限流**：触发 E1 并发闸与 E3 分级限流时返回结构化限流提示，零 500、RSS 受控；
  4. **上游 LLM 异常流退避与诚实透错**：模拟 429 / 读超时 / 空内容流，验证退避与精确错误码透出（严禁静默吞错或伪报 `INVALID_JSON`）；
  5. **生产配置漂移只读核查脚本**：一键校验环境变量与 RAG v3 / Slice 2 新模型、新阈值基线的一致性，防老生产变量静默覆盖。
- **全站基准刷新 + RSI 验收（预估 BYOK ¥150–250）**：
  - 在完成上述全部修复的最新 `origin/dev` SHA 上，刷新滞后的核心基准（对齐经济档 + 旗舰档双模型横评），并实跑一轮基于 PR #351 的 RSI Tool Reliability & Watchdog 闭环验收；
  - 重新运行 `server/scripts/run_public_benchmarks.py` 刷新 `docs/benchmarks/latest-summary.md` 至最新 SHA，并生成周一总报告 `.agent-runs/weekend-20261219/MONDAY_BRIEF.md`。

---

## 5. 诚实代价清单（Scope & Trade-off Ledger）

| 刻意放弃 / 暂缓项 | 当前边界够用的事实依据 | 什么量化条件下推翻重做 |
|---|---|---|
| 前端 `ChatWorkspace.tsx`（158KB）整文件拆解 | 周末无人值守硬拆强交互 SSE 状态闭包回归风险高；本轮以无头体检 + 定点小微调保体验 | 下周单独开前端垂直切片，配合 Figma/Playwright 逐态验证拆分 |
| 其余 5 个 CLI 与 5 个 API 次级超标文件（643–1,153L）一次性全拆 | 已通过 CI 向下棘轮门禁永久锁死行数上限防再膨胀；优先清剿 2,240L 与 >1,050L 头部巨石 ROI 最高 | 触碰对应模块新增功能时按“碰即拆”原则顺带压至 `<= 550L` |
| 引入独立图数据库（Neo4j / Graphiti）承载长期记忆 | 2C2G 阿里云 ECS 内存红线不支持额外 JVM/图库常驻，PG16 + HNSW + 1-hop `KnowledgeLink` 维护成本极低 | 当 Slice 2 错因分桶证实“2-hop+ 实体关系缺失”导致错题占比 **> 15%** 且客户体量升级至 4C8G+ 时推翻引入 |
| `KNOWN_ISSUES` 第 9 波冻结池（FSRS / 播客主观评测等） | 对月底商业 Ready 与 2027-02 社招面试边际收益低 | 3 月社招收尾或正式商业化获客后按真实用户留存数据再排期 |
