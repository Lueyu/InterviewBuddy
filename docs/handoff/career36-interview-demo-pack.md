# InterviewBuddy 社招面试演示包（W1–W4 全量整改真凭实据版）

> 本文档所有指标、文件路径与测试回执均对应工作树实测与仓库公开收据（[`docs/benchmarks/`](../benchmarks/)、[`docs/design/figma-baseline.md`](../design/figma-baseline.md)、[`docs/handoff/`](./)），不含个人隐私配置或未落地功能。

---

## 一、5 分钟现场演示脚本（带时间轴与防翻车口吻）

### `0:00–1:00` · 开场定调：双部署拓扑 × 四层无环架构 × 2C2G 容器事实
- **动作**：展示 `README.md` 与 `server/app/entrypoints/runtime_assembly.py`、容器压测收据 `docs/benchmarks/w4-risk-probes-20261214.json`。
- **口述要点**：
  - InterviewBuddy 坚持**单一代码库覆盖两套拓扑**：云端 `T1`（2vCPU/2GB ECS + 本地 Edge CLI，源码不出端）与开源自托管 `T2`（本机 60s 启停）。
  - 工程治理上通过四层单向无环边界（`platform -> ai -> domains -> api`，顶层 `runtime_assembly.py` 注入绑定）与阻断式 `test_architecture_boundaries.py`（`8 passed`）杜绝循环导入与隐式懒加载副作用。
  - **真机容器数据（`R02`）**：生产 `server/Dockerfile` 打出的镜像 `217.63 MB`，在 `--cpus=2 --memory=2g --memory-swap=2g` cgroup 限制下，冷启到 `/readyz` 为 `13,156.23 ms`，空载常驻 `144.5 MiB (7.06%)`，16 并发 32 请求 p95 `429.6 ms`、尾 RSS `148.8 MiB (7.27%)`，`0` 错误、`OOM=false`。同时在 `R08` 如实披露：已移除 `fastembed`/`rapidocr`/`sherpa-onnx`/`lameenc`，但传递依赖 `pypdfium2`/`onnxruntime` 仍在镜像内，靠 `RAG_DISABLE_LOCAL_ONNX=1` 硬禁用本地模型执行。

### `1:00–2:15` · 伴学 Agent：意图路由、Prefix KV Cache 与 Edge WSS 单通道
- **动作**：打开 `/chat` 发送口语跨主题提问（再展示 `/settings?tab=devices` 配对抽屉与 `docs/benchmarks/routing-b10-live-20261207.json`）。
- **口述要点**：
  - **三层意图路由（`IB-22`，108 条盲集）**：全量禁用启发式放水，`default_rule`（`RAG_DISABLE_LOCAL_ONNX=1` 生产默认）准确率 `0.4537`（`59/108` 误路由，`0` 外网、`¥0`）；本地 ONNX 原型 `0.7778`（`24/108` 误路由、`79` 次本地嵌入、`p50=14.88 ms`）；显式启用 `deepseek-v4-flash` 后升至 **`0.9444`**（误路由 `6/108 = 5.56%`、歧义澄清闸门召回 **`14/14 = 100%`**，首次真实 HTTP 外调 `73` 次 `¥0.0720`）。
  - **常量工具集 + 动态尾注稳 KV Cache**：会话周期内保持 Tool Schema 字节 `100%` 恒定（`messages[0]` 不变），将实时设备状态与策略动态注入每轮末条消息的 `turn_directives`。真实流式冷热对照（`R07`）：`deepseek-v4-flash` 首轮冷启动 TTFT `2,151 ms`（`0%` 命中），热轮缓存命中达 **`95.86%` (`2176/2270` tokens)**、TTFT p50 降至 `1,069 ms`；`qwen4-max` 在 Judge 多轮批跑下同样测得热轮 **`95.09%`** 命中。
  - **跨端 Edge WSS 代次围栏（`IB-09`）**：每次 WSS 重连分配单调 `connection_epoch`，权限审批强绑定 `(device_id, request_id, connection_epoch)` 并用 `ask_approval_ack` 确认回执；发送失败写 `delivery_failed`、断线悬空标 `outcome_unknown` 且 `replay_allowed=False`。本地安装通过内置只读 `/app/dist/cli-artifacts` 下发 SHA-256 校验包（`R08`）。

### `2:15–3:30` · 严肃测评 & 混合 RAG v2：反幻觉、反长度偏置与诚实降级
- **动作**：打开 `/exam` 展示 D9 原文核验与 Judge 评分，切 `/library` 对照 `docs/benchmarks/rag-a1-industrial-v2-20261203.json` 与 `docs/benchmarks/w4-judge-recheck-20261214.json`。
- **口述要点**：
  - **Judge-v2（`qwen4-max` + v4 rubric prompt）**：36 例黄金盲测 **`35/36` 有效**（主动如实暴露 1 例网关失败而非吞掉），二次加权 $\kappa_q = 0.9493$、`verdict_accuracy = 1.00`、`critical_error_f1 = 1.00`；8 对长短对照 **0 项准则膨胀**（vs 关键词+长度启发式基线 $\kappa_q = 0.5741$、平均正偏 `+29.06` 分）；4 个代表样本 3 次重跑方差 **spread `0.0`**；**4/4 反事实敏感性测试全过**（抽取/核心机制抽空 `-85.0`、概念反转 `-93.75`、纯灌水 `+0.0`、补全权衡与边界 `+32.5`）。
  - **混合 RAG v2（171 文档 / 2,113 子块 / 源聚类零重叠留出：16 dev vs 51 blind）**：PG16 `halfvec(512)` HNSW + Okapi BM25 + MaxP RRF (`k=20`) + Cross-Encoder，完整管线 Blind `Recall@5 = 0.8659 (71/82)`、`Recall@12 = 0.8780 (72/82)`、`MRR = 0.8515`、多轮指代 `Recall@12 = 1.00`、不可答空集精确率 **`1.00 (18/18)`**（正例误拒 `5/82 = 6.10%`），跨工作区隔离泄漏 `0`。
  - **绝不伪装全量能力（`IB-21` 改造重点）**：当重排服务不可用（无 Key 或熔断）时，旧代码曾硬写 `ce_eff_prob=1.0`；现在显式标 `rerank_unavailable=True`、`ce_eff_prob=None`，切入 dev 独立标定的降级门槛（`DEGRADED_RRF_MIN_DENSE_SIM=0.44`、`DEGRADED_BM25_ANSWERABLE_SCORE=2.8`），并如实呈现代价：`Recall@5` 降至 `0.7439 (61/82)`、`MRR` 降至 `0.6607`，不可答拒答率由 `18/18` 跌到 `1/18 (5.56%)`（但保住正例误拒 `0/82`），拒绝拿虚假绿灯蒙混生产。

### `3:30–4:30` · 长程记忆 NLI & 账本容灾闭环
- **动作**：打开 `/twin` 与记忆管理面板，展示 `docs/benchmarks/c8-memory-nli-20261207.json` 与 `R03/R04` 探针。
- **口述要点**：
  - **C8 记忆 NLI 与撤回失效（`IB-30`）**：`pgvector` HNSW `EXPLAIN` 验证走索引（`0` 回退，top1/top5=`9/9`），抽取准确率 `16/16`（负例拒抽精确率 **`4/4`**），冲突判决 `SUPERSEDE/NOOP/ADD` `12/12`（目标 ID 命中 `9/9`）；在 Session 1 撤回一条已召回事实后，DB 落盘 `DISMISSED/OUTDATED`，在 Session 2（含上下文提示、记忆接口、HNSW 向量近邻与关键词检索）**100% 不可再引用**。
  - **PG 计费账本 & 灾备隔离（`R03/R04`）**：LLM 全走 `PrivateModelCall` 两阶段 `reserve -> settle`（`token_only` fail-closed + UTC+8 日切 + 重复 settle 幂等）；实测 `pg_dump` (`473 KB`) -> `pg_restore` -> `validate_recovery.py` 全链路 **RTO `8.59s`**（`8,585.26 ms`），离线解密 G5 凭据 `1` 条且 `providers_called=0`，`RESTORE` 状态库对运行时请求 atomically `RECOVERY_QUARANTINED` 拒止防灾备库偷跑真 LLM 扣费。

### `4:30–5:00` · 主动自曝短板 & 邀请深挖
- **收口话术**：以 `IB-20` 举例收官——MCP 子代理压低了主上下文 `81.8%`（`24,700 -> 4,495`）、将 3 个真实代码理解任务失败率从 `3/3` 降至 `0/3`、事实丢失率从 `31.58%` 降至 `21.05%`，但因为子代理多轮读取探索，**总计费 Token 反增 `+53.37%`（`66,010 -> 101,239`，`¥0.0714 -> ¥0.1096`）**。它不是银弹，而是“用子代理边际算力换主上下文不爆炸和长任务不失败”的工程交易。请面试官挑选任意模块展开白板或代码细节。

---

## 二、15 分钟白板架构讲解稿（分段板书节奏）

### Segment 1（`0:00–3:00`）：边界先行——双拓扑、四层架构与零源码上云
- **白板左侧画运行拓扑**：`2C2G Cloud ECS`（`uvicorn` + `worker` + PG16 `pgvector`）⇄ `Edge WSS`（`EdgeWsHub` + `connection_epoch`）⇄ `Developer Local CLI`（本地 `codekit` + Docker 沙箱 + 离线 `device_tasks` 补偿排空）。
- **核心不变量**：
  1. 绝不在无在线 WSS 设备时从云端偷偷拉库（无设备则返回 fail-closed 恢复指引）。
  2. 2C2G 容器禁用重型 ONNX 执行，依赖隔离文件 `requirements-cloud.txt` vs `requirements-local-extras.txt`。
  3. 代码依赖严格单向 `platform -> ai -> domains -> api`，通过 `server/tests/test_architecture_boundaries.py` 静态/动态正则阻断反向导入与 `<= 550` 行阈值。

### Segment 2（`3:00–7:00`）：Agent Harness 与并发状态机
- **画三阶段短事务请求管线（`study_chat_accept.py`, `IB-15`）**：
  - Phase 1（短事务 <10ms）：行锁校验幂等键 / `accept_version` 立即 `COMMIT` 释放；
  - Phase 2（无锁区）：RAG 检索 + Tool Loop（`budget_guard.py` 每步前置查单调时钟 + DB 取消位，在途超时标 `outcome_unknown`）；
  - Phase 3（CAS 回写）：校验 `attempt / cancelled` 围栏后再写结果。
- **画读写安全闸门（`mode_guard.py`, `IB-08`）**：收敛 `normal -> readonly` 当轮即时生效；放宽 `readonly -> normal` 必须经 Web HITL 一次性令牌（绑定 `workspace_id + session_id + account_id + resource_version + nonce`）不可伪造升级。

### Segment 3（`7:00–11:00`）：知识检索、记忆 NLI 与评分可信三角
- **RAG（`knowledge_v2.py` + `rerank_gate.py`）**：Parent-Child 切分 → PG Okapi BM25 + `halfvec(512)` HNSW `iterative_scan` → MaxP Document-Rank RRF (`k=20`) → Cross-Encoder Sigmoid 双阈值（`0.20 / 0.018` 或代码默认 `0.045 / 0.0025`）与无重排独立降级通道（`rerank_unavailable` 显式披露）。
- **Memory NLI（`nli_resolver.py`）**：Session 消息抽取（带 4 类负例防噪音污染）→ HNSW 召回近似旧记忆 → NLI 三分类（`SUPERSEDE` 写 `supersedes_id` 链表、`NOOP` 幂等跳过、`ADD` 新增）→ `DISMISSED` 硬屏蔽跨会话持久化。
- **Rubric Judge-v4**：结构化 Rubric Anchor（0–4 分显式锚点）+ `required_evidence` + 关键错误封顶线（`cap_overall`），切断纯长度灌水奖励。

### Segment 4（`11:00–15:00`）：账本、灾备隔离与双角色权限面
- **Billing（`app/ai/llm/billing/`）**：`reserve`（行级检查日预算与 `recovery_control.access_state`，拒止 `RECOVERY_QUARANTINED`）→ 模型网关外调 → `settle`（幂等首次生效，流取消/缺 usage 诚实落 `UNKNOWN`，方言计费 `DEEPSEEK 0.1x` / `QWEN 0.4x` 缓存折扣）。如实标明 TTS 记入 `podcast_episodes.cost_cny`，ASR 与 Remote RAG 仅记时延与熔断、不进 CNY 账本。
- **DR（`validate_recovery.py`）**：`pg_dump -> pg_restore` 默认锁在 `RESTORE / QUARANTINED`，离线验外键、指纹哈希与 G5 密文解封，确认零外连后人工核放。

---

## 三、12 个高频社招架构追问与标准应答

1. **Q1（架构治理）：项目中“四层单向无环”怎么落地，如何防止半年后又退化成互相 `import` 的泥球？**
   - **答**：`platform -> ai -> domains -> api` 单向约束配 `server/app/entrypoints/runtime_assembly.py` 顶层依赖反转装配；不靠人工 code review 记忆，而是靠 `server/tests/test_architecture_boundaries.py`（`8 passed`）在 CI `--noconftest` 冷启双导入顺序扫描 AST 与动态导入，配合每个受管模块 `<= 550` 行的硬红线，违规直接阻断合并。
2. **Q2（Agent 经济学）：很多人宣传 MCP 子代理能省 90%+ Token，你真实压测结果怎么反而是总 Token 增加了？**
   - **答**：早期基于固定短夹具测得 `98.35%` 属指标失真。`IB-20` 在 `deepseek-v4-flash` 上用 3 个真实代码分析任务对照（`subagent-mcp-latest.json`）拆开了两个指标：主对话上下文确实压缩 **`81.8%`（`24,700 -> 4,495`）**，且工具预算耗尽失败从 **`3/3 -> 0/3`**、关键事实丢失从 **`31.58% -> 21.05%`**；但子代理自己检索 8–12 次读取花费了 `96,211` tokens，叠加父总结 `5,028`，**总计费 Token 净增 `+53.37%`（`¥0.0714 -> ¥0.1096`）**。结论：子代理买的是“主窗防溢出与任务完成率”，不是“绝对总费用便宜”；简单单跳查询应直查而不是派生子代理。
3. **Q3（RAG 鲁棒性）：2C2G 云端不跑本地 Cross-Encoder，万一远程 Rerank Key 没配或者超时熔断怎么办？**
   - **答**：首先拒绝旧版把 missing reranker 的 `ce_eff_prob` 硬写 `1.0` 假装高置信（反“壳通脑假”）。我们在 `knowledge_v2.py` 与 `rerank_gate.py` 拆出独立降级路径，显式标记 `rerank_unavailable=True`、`ce_eff_prob=None`，并用 `DEGRADED_RRF_MIN_DENSE_SIM=0.44`、`DEGRADED_BM25_ANSWERABLE_SCORE=2.8` 控制阈值。`rag-a1-industrial-v2-20261203.json` 诚实测出退化边界：100 条留出盲测中 `Recall@5` 从 `0.8659` 降至 `0.7439`、`MRR` 从 `0.8515` 降至 `0.6607`，尤其不可答陷阱拒答率从 **`18/18` 掉到 `1/18`**（仅靠双编码器难以分辨概念替换伪命题），但误拒正例控制在 `0/82`——线上可据此明确提醒用户降级状态，而不是默默返回误导分数。
4. **Q4（KV Cache 工程）：为什么你的 Prefix Cache 命中率能稳定到 95%，做了哪些违反直觉的约束？**
   - **答**：两点铁律：第一，**工具集必须在会话周期内常量化**（不能因为第 2 轮挂了个项目或上线了设备就增删 Tool Schema，否则触发提供商前缀哈希全量失效）；第二，**易变遥测（设备在线态、时间、当前预算）必须外推到每轮最新用户消息尾部的 `turn_directives`**，保证 `messages[0]` 及历史前缀跨轮字节 100% 一致（`R07` 在 `deepseek-v4-flash` 实测暖轮 `95.86%` 命中、`¥0.00556` 中省下 `¥0.00392`；`qwen4-max` 测得 `95.09%` 命中）。
5. **Q5（路由选型）：规则、本地嵌入与 LLM Flash 三层意图路由怎么权衡？**
   - **答**：统一从 `intent_routing_v1.json` 前后端共享意图规约驱动（修复了 `B13` 前后端漂移）。在 108 条盲测（含 58 条口语长尾和 14 条歧义输入）上：`default_rule` zero-cost 仅 `0.4537`（口语长尾几乎全丢）；本地 ONNX 原型可拉到 `0.7778`（`p50=14.88 ms`，`0` 外网），但受制于云端 2C2G 内存预算关闭 ONNX；最终默认清晰命中走 `0ms` 规则，口语模糊由显式 `deepseek-v4-flash` 兜底到 **`0.9444`**（误路由 `6/108`、澄清召回 **`14/14`**，`73` 次外调开销 `¥0.072` + 进程内 LRU 缓存 `71` 次命中）。
6. **Q6（记忆系统可靠性）：长程记忆为什么不怕“越用越脏”或“删了还被向量库捞出来”？**
   - **答**：两道防线：`c8_memory_nli_bench` 实测的 **抽取负面拒抽 + 冲突 NLI**（抽取 `16/16`、4 类噪声拒抽 `4/4`、冲突三分类 `12/12`、`SUPERSEDE` 目标 ID 准确 `9/9`），确保新观点覆盖旧状态而非并存打架；同时撤回操作将状态标 `DISMISSED / OUTDATED`，检索 SQL 与上下文拼装强制过滤 `status = 'ACTIVE'`，实测 Session 2 在提示构建、`/api/v1/memory`、PGVector 近邻和关键词全路经 **`0` 召回泄漏**。
7. **Q7（高并发数据库锁）：ReAct 生成动辄十几秒，为什么不会在 PostgreSQL 里拖出 `55P03` 锁超时？**
   - **答**：`study_chat_accept.py` 把单一大事务拆成三段：先用毫秒级短事务抢占幂等键并校验会话配额立即 `COMMIT` 释锁；中间慢 RAG 检索、模型流式与工具循环完全在事务外执行，不占用任何行锁与连接池槽；末段回写前验证 `attempt / accept_version / cancelled` CAS 围栏，避免并发取消或覆盖写。
8. **Q8（大模型评测可信度）：你怎么证明你的 Judge 不是“谁写得长给分高”或者“套模板自嗨”？**
   - **答**：四个实证指标钉死在 `w4-judge-recheck-20261214.json`：一用 `human_ground_truth` + `judge-golden-v1` 36 题测盲评 $\kappa_q = 0.9493$（对照词集长度启发式基线仅 `0.5741`）；二用 8 对语义等价简/繁回答审计长短偏置，`qwen4-max` 达到 **`0.0` 膨胀**（启发式基线 inflate `+29.06` 分）；三抽 4 题做 3 次重跑，方差 `0.0`；四做 4 个**反事实扰动**（抽空核心 `-85`、概念反转 `-93.75`、纯废话灌水 `0.0`、补全权衡与边界 `+32.5`），确保模型真读了技术因果逻辑。
9. **Q9（跨端状态一致性）：Web 下发 Edge 命令刚批准、CLI 就断网重启了，怎么不发生双执行或状态假成功？**
   - **答**：`ws_approval_state.py` 对每条 WSS 长连赋严格单调 `connection_epoch`，审批单与 `(device_id, request_id, connection_epoch)` 绑定，CLI 返回携带代次的 `ask_approval_ack` 才转 `acked`；发前断网进 `expired_on_disconnect`，发中掉线进 `delivery_failed`，已投递未回执掉线统一收敛到 **`outcome_unknown` 且 `replay_allowed=False`**，交由上层或人工核对后再重放。
10. **Q10（计费合规与诚实记账）：并发超预算和漏记费怎么防，哪些外部调用没计进 CNY？**
    - **答**：核心 LLM 调用在开启Outbound 传输前，在事务内完成 `reserve` 占位并校对每日限额与 `recovery_control` 隔离位，收尾幂等 `settle` 并按模型方言扣减缓存命中率（DeepSeek 读 `0.1x`、Qwen `0.4x`），无usage 或流断开实记 `UNKNOWN`；并明确盘点账外项：`podcast_episodes.cost_cny` 单独追踪播客 TTS，**ASR 与 Remote RAG 当前仅记时延与失败信号/熔断状态、未进入 CNY 账本**（`R03` 探针已固化回归检查）。
11. **Q11（容灾隔离）：为什么 `pg_restore` 完的数据库如果直接挂进生产会出大事？**
    - **答**：因为恢复库如果直接沿用 `access_state='NORMAL'`，后台异步任务、Watchdog 或重放逻辑可能拿着历史任务去真实调用付费 LLM 接口造成重复扣费与状态错乱。我们的做法是 `validate_recovery.py` 在隔离库确认外键无孤儿行、全表业务指纹 SHA-256 严格一致，并离线用本地 `INTERVIEWBUDDY_SECRETS_KEY` 验证 G5 加密凭据可解封（`providers_called=0`），全程库锁在 `RESTORE / QUARANTINED`，`require_normal()` 与 `billing.reserve()` 前置原子拦停。
12. **Q12（容器减肥与安全防线）：Prompt 注入与镜像体积在这次整改里还有什么遗留边界？**
    - **答**：安全面：`R01` 探针覆盖缺主体 `401`、错误 Token `401`、跨租户 Session/Memory `404`、标准账号访问 `/ops/*` `403`、吊销 Dev Token `403 DEV_TOKEN_REVOKED`，以及 `UNTRUSTED_SOURCE_V1` 转义 `<system>`/`</UNTRUSTED_SOURCE>` 标签与 4 类注入信号识别；容器面：云端镜像压到了 `217.63 MB`、`148.8 MiB` 跑满 16 并发，但如实披露 `requirements-cloud.txt` 的某些间接依赖仍会把 `pypdfium2`/`onnxruntime` 编进 site-packages，后续可继续用精简解析 wheel 进一步剃掉这些传递依赖。
