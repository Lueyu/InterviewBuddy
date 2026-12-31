import type { DocGuide } from '../types';

export const OBSERVABILITY_AND_TRIAGE_GUIDES: ReadonlyArray<DocGuide> = [
  {
    slug: 'observability-and-triage',
    groupId: 'security-faq',
    order: '09',
    tab: { zh: '排障', en: 'Triage' },
    shortTitle: {
      zh: '观测与排障台指南',
      en: 'Observability & Triage',
    },
    title: {
      zh: '观测与排障台实战手册：从大盘告警到 Step-K 分叉定位根因',
      en: 'Observability & Triage Playbook: From Dashboard Signals to Step-K Root Cause',
    },
    lead: {
      zh: '面向站点 Owner 与自托管维护者，完整讲解如何用 /dev/telemetry 的 5 大视图、右侧 Trace 抽屉、4-Zone 缓存指纹与 Step-K 轨迹分叉重放，在 5 分钟内定位并验证 AI Agent 与基础设施问题。',
      en: 'For site owners and self-host operators: learn how to use the 5 tabs of /dev/telemetry, the Trace Drawer, 4-Zone cache fingerprints, and Step-K trajectory forking to isolate and verify AI Agent and infrastructure issues in 5 minutes.',
    },
    sections: [
      {
        id: 'console-overview',
        heading: {
          zh: '入口、权限与 5 大视图分工',
          en: 'Access, permissions, and the 5 console tabs',
        },
        paragraphs: [
          {
            zh: '观测与排障台位于 /dev/telemetry，严格限定 Owner 账号访问（普通用户与非 Owner 账号的界面入口与 /api/v1/ops/* 接口均强制返回 403，所有诊断摘要与轨迹入参均已脱敏）。顶部工具栏提供统一时间窗口（24h / 7d / 14d / 30d）、按模型筛选与日/夜间切换，并自动同步到 URL 查询参数（如 ?tab=traces&trace=TR-xxxx&sub=fork），刷新或转发链接可直接回到同一现场。',
            en: 'The Observability & Triage Console lives at /dev/telemetry and is strictly Owner-only (non-owners receive 403 on all /api/v1/ops/* endpoints; all diagnostic summaries and trajectory snapshots are redacted). The top bar provides global time windows (24h / 7d / 14d / 30d), model filtering, and theme toggling synced to URL parameters (such as ?tab=traces&trace=TR-xxxx&sub=fork) for shareable deep links.',
          },
        ],
        table: {
          headers: [
            { zh: '主视图', en: 'Tab' },
            { zh: '核心回答的问题', en: 'Primary question answered' },
            { zh: '顶部筛选生效范围', en: 'Global filter scope' },
          ],
          rows: [
            [
              { zh: 'Harness 排障', en: 'Harness Triage' },
              { zh: 'AI 回合成功率、4-Zone 缓存命中、工具报错簇、路由降级、TurnFuse 熔断与子代理背压是否健康。', en: 'Are turn SLOs, 4-Zone cache hit rates, tool error clusters, routing fallbacks, TurnFuse stops, and subagent backpressure healthy?' },
              { zh: '支持时间窗 + 模型筛选（顶部健康条为实时状态快照）', en: 'Time window + model filter (top health bar is a live snapshot)' },
            ],
            [
              { zh: '记忆与检索', en: 'Memory & RAG' },
              { zh: '3-Tier 记忆活跃召回、Embedding 模型是否漂移、NLI 消解/Epoch 压缩是否报错，以及 RAG 检索延迟、重排降级与空召回。', en: 'Are 3-Tier memory recall, embedding alignment, NLI/Epoch pipelines, RAG latency, rerank gates, and empty recalls healthy?' },
              { zh: '支持时间窗（缓存/重排/NLI 降级为「本次进程启动以来」计数器，页面已标明）', en: 'Time window (cache/rerank/NLI fallback counters are process-lifetime, explicitly labeled)' },
            ],
            [
              { zh: 'Trace 现场', en: 'Trace Inspector' },
              { zh: '按 TR-xxxx / 工具名 / 模型或 7 类故障标签检索具体请求，查看 OTel 瀑布树、逐轮 4-Zone 指纹与 Step-K 轨迹分叉重放。', en: 'Search traces by TR-xxxx, tool, model, or 7 fault tags; inspect OTel span trees, per-round 4-Zone fingerprints, and Step-K fork replay.' },
              { zh: '支持时间窗 + 模型筛选 + 故障标签 + 关键词搜索', en: 'Time window + model filter + fault chips + keyword search' },
            ],
            [
              { zh: '系统与并发', en: 'System & Concurrency' },
              { zh: 'HTTP 可用率与最慢路由、伴学 SSE 并发槽位与 429 限流、PG 连接池与锁等待、2C2G 内存、后台队列、Worker/Edge WSS 与通道韧性。', en: 'HTTP availability & slowest routes, SSE concurrency & 429s, PG pool & locks, 2C2G RSS, queues, Worker/Edge WSS, and provider resilience.' },
              { zh: '模型通道韧性与无模型降级按时间窗；HTTP/429/安全拦截为本次进程启动以来', en: 'Provider resilience & no-LLM audit use time window; HTTP/429/security counters are since boot' },
            ],
            [
              { zh: 'RSI 进化', en: 'RSI Evolution' },
              { zh: 'Online Judge 元监控与盲区、用户显/隐式负反馈、低分样本队列、Tier 1/2 灰度实验与看门狗，以及离线基准与 P0 红线评测。', en: 'Online Judge meta-eval & blindspots, explicit/implicit user feedback, low-score queue, Tier 1/2 experiments, and offline benchmark redlines.' },
              { zh: '支持时间窗（含在线飞轮与离线红线两个子视图）', en: 'Time window (includes Online Flywheel and Offline Redline sub-views)' },
            ],
          ],
        },
        callout: {
          tone: 'note',
          title: { zh: '区分「窗口化数据库指标」与「本次启动以来实时计数器」', en: 'Distinguish windowed DB metrics from since-boot process counters' },
          body: {
            zh: '模型调用、Trace、工具簇、记忆管线和低分样本来自 PostgreSQL，会随 24h / 7d / 14d / 30d 切换即时重算；而 HTTP 延迟、429 限流、RAG L1/L2 内存缓存、重排降级和 NLI 降级来自进程内探针（服务重启归零，切换时间窗不变），卡片标题已明确标注「本次启动」以便区分。',
            en: 'LLM calls, Traces, tool clusters, memory pipelines, and low-score evals query PostgreSQL and update with 24h/7d/14d/30d. HTTP latency, 429s, RAG L1/L2 in-memory caches, rerank fallbacks, and NLI fallbacks come from in-process probes (reset on restart, unaffected by window switches) and are labeled accordingly.',
          },
        },
        keywords: ['dev/telemetry', 'observability', 'owner', '观测与排障台', '5 tabs', 'deep link', 'url'],
      },
      {
        id: 'five-step-sop',
        heading: {
          zh: '5 分钟标准排障 SOP（从告警到根因验证）',
          en: '5-minute troubleshooting SOP (alert to verified root cause)',
        },
        paragraphs: [
          {
            zh: '遇到用户反馈回答变差、响应变慢、报错或账单异常时，按以下 5 步由粗到细收敛，不要盲猜改 Prompt。',
            en: 'When users report bad answers, slow latency, errors, or cost spikes, follow these five top-down steps before touching prompts or code.',
          },
        ],
        steps: [
          {
            step: '01',
            title: { zh: '先扫 Harness 排障顶部健康条与 4 张北极星卡', en: 'Check the Harness health bar and 4 North Star KPIs' },
            routeTag: { zh: '/dev/telemetry（Harness 排障）', en: '/dev/telemetry (Harness Triage)' },
            description: {
              zh: '先看 DB、Worker、Edge WSS、Online Judge 与「活跃告警」（红标可直接点击跳转「系统与并发」）。再看 4 张北极星卡：有效回合成功率、4-Zone 缓存命中率、工具可修复错误/重试浪费、流式首字 P95/推理占比，30 秒内判定问题落在基建、模型通道、工具契约还是缓存层。',
              en: 'Verify DB, Worker, Edge WSS, Online Judge, and Active Alerts (click red alert pill to jump to System & Concurrency). Then inspect the 4 North Star cards (Effective Turn SLO, 4-Zone Cache Hit, Actionable Tool Errors / Retry Waste, Streaming TTFT P95 / Reasoning Share) to localize the failing layer in 30 seconds.',
            },
          },
          {
            step: '02',
            title: { zh: '按异常维度下钻专题表，找到具体 TR-xxxx 样本', en: 'Drill into the matching domain panel and pick a TR-xxxx sample' },
            routeTag: { zh: 'Harness / 记忆与检索 / 系统与并发 / RSI', en: 'Harness / Cognitive / Stability / RSI' },
            description: {
              zh: '工具报错/循环看 Harness 的「工具错误簇」「4-Zone 断链样本」「TurnFuse 熔断样本」；搜不到/忘事看「记忆与检索」的管线异常与空召回样本；通道超时看「系统与并发」的模型通道韧性；用户点踩或高分盲区看「RSI 进化」的盲区样本、反馈队列与低分样本。每条样本右侧均提供可点击的 TR-xxxx → 入口。',
              en: 'Inspect tool clusters, 4-Zone break samples, or TurnFuse samples in Harness; pipeline errors or empty recalls in Memory & RAG; provider failures in System & Concurrency; or blindspots, feedback rows, and low-score evals in RSI Evolution. Click any TR-xxxx → pill to inspect the live trace.',
            },
          },
          {
            step: '03',
            title: { zh: '用右侧 Trace 抽屉做 30 秒初筛', en: 'Triage in 30 seconds with the Trace Slide-Over Drawer' },
            routeTag: { zh: '全局 Trace 抽屉', en: 'Global Trace Drawer' },
            description: {
              zh: '抽屉顶部汇总耗时、轮次、费用与链路失败原因，直接高亮 Judge 盲区与最严重的 4-Zone 断链（优先提示 Z1 静态前缀断链），下方列出 Prompt L0/L1/L2 装配与紧凑 Span 树。确认需要深挖时，点右上角「完整瀑布 →」或「进入轨迹分叉 →」无缝跳入 Trace 现场。',
              en: 'The drawer summarizes duration, rounds, cost, fail reason, Judge blindspots, the highest-severity 4-Zone break (prioritizing Z1 static prefix breaks), Prompt L0/L1/L2 assembly, and a compact span tree. Click Full Waterfall → or Enter Trajectory Fork → to continue in Trace Inspector.',
            },
          },
          {
            step: '04',
            title: { zh: '在 Trace 现场精确定位报错 Span 与上下文断链', en: 'Pinpoint failing leaf spans and context breaks in Trace Inspector' },
            routeTag: { zh: 'Trace 现场（瀑布树 / 4-Zone 指纹）', en: 'Trace Inspector (Waterfall / 4-Zone)' },
            description: {
              zh: '在「OTel 瀑布树与子代理」点击任意标红/自愈 Span，右侧 Span 属性面板直接展示工具调用参数、脱敏返回预览、校验失败字段、LLM 输出/推理 Token、TTFT、断链分区与子代理排队耗时；切到「上下文装配与 4-Zone 指纹」核对每一轮 Z1/Z2/Z3 哈希变化及是否触发上下文收缩/观察遮蔽。',
              en: 'In OTel Waterfall & Subagents, click any red or self-healed span to view tool argument/result previews, validation fields, LLM output/reasoning tokens, TTFT, prefix break zone, and subagent queue wait. Switch to Context Assembly & 4-Zone to audit per-round Z1/Z2/Z3 hashes and context self-heal flags.',
            },
          },
          {
            step: '05',
            title: { zh: '用 Step-K 轨迹分叉重放验证修复假设，再决定改代码或灰度', en: 'Verify your fix hypothesis with Step-K Fork before shipping' },
            routeTag: { zh: 'Trace 现场 → Step-K 轨迹分叉重放', en: 'Trace Inspector → Step-K Fork Replay' },
            description: {
              zh: '切到「Step-K 轨迹分叉重放」逐 Step 查看输入消息、Tool Calls 与 Frozen Observations，定位模型开始走偏的 Step K；一键载入 Step K 原系统提示词修改约束或切换对比模型，发起分叉后直接对比 Decision Diff（首个分歧步、终止原因、Token 变化与终答差异），确认有效再落 PR 或创建 RSI 灰度实验。',
              en: 'In Step-K Trajectory Fork Replay, inspect each step’s input messages, Tool Calls, and Frozen Observations to find the exact Step K where reasoning diverged. Load Step K’s system prompt to test a prompt fix or compare models, inspect the Decision Diff (first diverged step, stop reason, token delta, final answer diff), then ship a PR or RSI canary.',
            },
          },
        ],
        keywords: ['sop', 'triage', 'workflow', '排障步骤', '五步法', 'drawer', 'waterfall'],
      },
      {
        id: 'symptom-matrix',
        heading: {
          zh: '8 类高频系统故障速查表',
          en: 'Quick-reference matrix for 8 common system failures',
        },
        paragraphs: [
          {
            zh: '对照现象快速锁定应该先看的视图、核心判据与标准排查动作：',
            en: 'Match the observed symptom to the exact tab, signal, root cause, and remediation step:',
          },
        ],
        table: {
          headers: [
            { zh: '故障现象', en: 'Symptom' },
            { zh: '先看视图与关键指标', en: 'Tab & key metric' },
            { zh: '常见根因与排查动作', en: 'Likely root cause & next action' },
          ],
          rows: [
            [
              { zh: '工具报错多、回答半途收口或触发「熔断循环」', en: 'Tool errors, abrupt answers, or fuse loop stops' },
              { zh: 'Harness 排障 → 工具错误簇 / TurnFuse 样本；Trace 现场筛选「熔断循环」', en: 'Harness → Tool Clusters / TurnFuse samples; Trace filter "Fuse Loop"' },
              { zh: '查看错误簇的「校验失败字段」与自愈率；在 Step-K 逐步看哪一步重复调用同一工具签名导致「重复或无效轮次拦截」，从该步分叉修正工具说明或 Prompt。', en: 'Check validation_fields and self-heal rate; in Step-K inspect which step repeated a tool signature (triggering duplicate_or_rejected_round), then fork from that step to test a prompt/schema fix.' },
            ],
            [
              { zh: '缓存命中率骤降、单轮 Token 费用飙升', en: 'Cache hit rate drops or token cost spikes' },
              { zh: 'Harness 排障 → 4-Zone 断链样本与底部分布卡；Trace 现场筛选「缓存断链」', en: 'Harness → 4-Zone break samples & breakdown card; Trace filter "Cache Break"' },
              { zh: 'Z1 断链 = 系统提示或工具 Schema 轮间抖动（最高优先级修）；Z2 = Epoch 压缩重排（正常周期性变动）；Z3 = 收缩/遮蔽；「上游缓存 TTL 失效」说明前缀字节一致但上游过期。', en: 'Z1 break = dynamic system prompt or tool schema mutation (fix immediately); Z2 = epoch compaction; Z3 = shrink/masking; Provider TTL miss = byte-identical prefix evicted upstream.' },
            ],
            [
              { zh: '知识库搜不到、回答拒答或退化为纯关键词检索', en: 'Missing knowledge results, abstentions, or BM25 fallback' },
              { zh: '记忆与检索 → RAG 缓存/P95、向量覆盖率、重排降级与空召回样本', en: 'Memory & RAG → RAG cache/P95, vector coverage, rerank fallback & empty recall samples' },
              { zh: '先看「索引待建 / 失败文档数」和向量覆盖率是否偏低；若重排模式显示「BM25 降级 / RRF 降级」，检查远程 Rerank/Embedding Key 与超时；若为「阈值拒答」，点样本 TR-xxxx 检查查询改写与召回分数。', en: 'Check pending/failed index docs and vector coverage; if rerank shows BM25/RRF degraded, check remote Rerank/Embedding credentials and timeouts; if refused, open TR-xxxx to inspect query rewrite and CE scores.' },
            ],
            [
              { zh: 'AI 记不住历史偏好、记忆重复或相互矛盾', en: 'Forgets user preferences or contradictory memories' },
              { zh: '记忆与检索 → 3-Tier 记忆库、Embedding 对齐校验、记忆管线列表', en: 'Memory & RAG → 3-Tier inventory, Embedding alignment, Memory pipelines' },
              { zh: '若「向量错配 > 0」，说明更换过 Embedding 模型需重建向量；若管线列表顶部出现「NLI 冲突消解」报错或降级回退，点右侧 TR-xxxx 查 NLI 模型配置与超时。', en: 'If Embedding mismatch > 0, re-embed after changing embedding models; if NLI resolution appears at the top of the abnormal-first pipeline list, click its TR-xxxx to inspect NLI model errors.' },
            ],
            [
              { zh: '流式首字慢 (TTFT 高) 或思考耗尽无正文', en: 'High TTFT or reasoning-exhausted empty replies' },
              { zh: 'Harness 排障 → 流式首字 P95 / 推理占比；系统与并发 → 模型通道韧性', en: 'Harness → Streaming TTFT P95 / Reasoning Share; Stability → Provider Resilience' },
              { zh: '推理占比过高（如 > 80%）或通道出现「思考耗尽 / 流静默超时」，说明推理模型把输出额度耗在思考链上；核对模型 output_limit 配置并在 Step-K 对比不同模型或精简指令。', en: 'Very high reasoning token share (>80%) or reasoning_exhausted/stream_idle_timeout indicates thinking-chain exhaustion; verify model output_limit and A/B test models in Step-K.' },
            ],
            [
              { zh: '接口 5xx / 429 拥堵、后台队列卡死或 2C2G 内存告急', en: '5xx/429 bursts, stalled queues, or high 2C2G RSS' },
              { zh: '系统与并发 → 4 张 KPI、最慢 HTTP 路由、PG 锁等待、后台队列与巡检状态', en: 'System & Concurrency → 4 KPIs, slowest routes, PG lock waits, queues & alerts' },
              { zh: '伴学并发打满（默认 12 槽）或令牌桶 429 检查高频调用源；PG 锁等待 > 0 查长事务；RSS 逼近 1,400 MB 红线检查并发与观测表体积；告警胶囊显示「部分巡检过期 / 待巡检」需检查后台 Worker 心跳。', en: 'Check active SSE slots (default 12) and rate-limit buckets on 429s; investigate long transactions on PG lock waits > 0; watch the 1,400 MB RSS redline on 2C2G; check Worker heartbeat if alert monitors show stale/unknown.' },
            ],
            [
              { zh: '用户频繁点踩，但线上 Judge 平均分却虚高', en: 'Users thumbs-down while Online Judge scores stay high' },
              { zh: 'RSI 进化（在线飞轮）→ Online Judge 元监控与盲区样本；Trace 筛选「Judge 盲区」', en: 'RSI Evolution (Online) → Judge Meta-Eval & blindspot samples; Trace filter "Judge Blindspot"' },
              { zh: '「Judge 盲区」专门抓出用户点踩但裁判打 >= 4.0 的样本，直接点击盲区行进入 Trace 现场；若同家族裁判占比过高，更换异构 Judge 模型并完善 Rubric 失分标签。', en: 'Blindspots isolate turns where users thumbs-downed yet Judge scored >= 4.0. Click any blindspot row to inspect the Trace; if same-family ratio is high, switch to a heterogeneous Judge model and tighten rubrics.' },
            ],
            [
              { zh: '版本发布前/后出现红线回归或不确定是否达标', en: 'Pre/post-release redline regressions or quality doubts' },
              { zh: 'RSI 进化 → 切换「离线基准与红线评测」子视图', en: 'RSI Evolution → switch to Offline Benchmark & Redline sub-view' },
              { zh: '核对 pass@1、pass^3、P0 红线数与 Cohen’s κ 校准值；按 9 大故障域筛选 EV-xx 缺陷单，点开用例详情（可一键跳转对应 Trace），勾选同模块工单导出结构化修复任务包。', en: 'Verify pass@1, pass^3, P0 redlines, and Cohen’s κ; filter EV-xx tickets across the 9 taxonomies, inspect case details (with direct Trace drill-down), and export grouped module fix bundles.' },
            ],
          ],
        },
        keywords: ['symptom', 'matrix', 'troubleshooting', 'z1', 'rag', '429', 'blindspot', '故障速查', '排障矩阵'],
      },
      {
        id: 'step-k-replay',
        heading: {
          zh: 'Step-K 轨迹分叉重放实战手册',
          en: 'Step-K trajectory fork & replay field guide',
        },
        paragraphs: [
          {
            zh: '每条伴学工具对话在 OTel 中记为一条 Trace（TR-xxxx），其底层多步 ReAct 录制快照（每一步的完整脱敏入参消息、模型 Tool Calls、冻结工具返回 Observations 与正文）记为关联的 Trajectory（TRJ-xxxx）。切到「Step-K 轨迹分叉重放」后，默认自动锁定当前选中 Trace 关联的原始轨迹及其所有回放/分叉子轨迹；如需跨 Trace 检索历史轨迹，可点击「全部轨迹」并使用 TRJ- / TR- / 模型搜索框与分页加载。',
            en: 'Each tool-using study turn is recorded as an OTel Trace (TR-xxxx) linked to one root Trajectory (TRJ-xxxx) capturing every step’s redacted messages, Tool Calls, Frozen Tool Observations, and assistant output. Opening Step-K Fork Replay automatically scopes to the selected Trace’s original trajectory and its replay/fork descendants; switch to All Trajectories to search across all recordings by TRJ-, TR-, or model with pagination.',
          },
        ],
        table: {
          headers: [
            { zh: '运行模式 / 策略', en: 'Mode / policy' },
            { zh: '调用行为与费用', en: 'Execution & cost' },
            { zh: '最佳使用时机', en: 'When to use' },
          ],
          rows: [
            [
              { zh: '离线确定性回放（仅回看已有记录）', en: 'Offline Deterministic Replay (frozen_recorded)' },
              { zh: '0 模型调用、0 工具调用、0 费用；按消息摘要严格命中录制快照。', en: '0 LLM calls, 0 tool calls, zero cost; matches recorded responses by message digest.' },
              { zh: '验证 ReAct 循环引擎代码改动本身是否仍能确定性复现原路径。', en: 'Verify ReAct loop code changes deterministically reproduce a recorded turn.' },
            ],
            [
              { zh: '从 Step 0 实时重跑（重新推理 + 冻结工具）', en: 'Live Step-0 Replay (frozen_tools)' },
              { zh: '从 Step 0 调实时模型（不污染生产 KPI），工具调用优先命中已录制结果。', en: 'Calls live LLM from Step 0 (isolated in eval context); reuses recorded tool results.' },
              { zh: '整轮从头对比新模型或新版 System Prompt 的完整行为差异。', en: 'End-to-end A/B comparison of a new model or full system prompt from Step 0.' },
            ],
            [
              { zh: 'Step-K 分叉对比 (Fork)', en: 'Step-K Fork Comparison' },
              { zh: '原样继承 Step 0..K-1，仅从 Step K 起调用实时模型继续推理并生成 Decision Diff。', en: 'Inherits Steps 0..K-1 verbatim, runs live LLM from Step K onward, and computes Decision Diff.' },
              { zh: '最常用排障方式：精准定位到出错步 Step K 后做单变量消融（改 Prompt 或换模型）。', en: 'Primary debugging tool: isolate the exact diverging Step K and test one prompt or model change.' },
            ],
            [
              { zh: '工具策略：仅使用已有结果 (frozen_only)', en: 'Policy: Recorded results only (frozen_only)' },
              { zh: '命中录制 `(工具名+参数)` 返回冻结结果；新工具或新参数直接返回 miss 报错。', en: 'Returns frozen output on exact (tool, args) match; returns tool-miss on novel calls.' },
              { zh: '只验证「模型第一步是否改掉错误调用 / 是否能基于现有证据直接收口」。', en: 'Check whether the model stops making a bad call or synthesizes from existing evidence.' },
            ],
            [
              { zh: '工具策略：缺少结果时允许只读工具 (frozen_or_readonly)', en: 'Policy: Allow read-only on miss (frozen_or_readonly)' },
              { zh: '已录过的走冻结缓存，未录过的只读工具真实执行，写操作仍强制拦截保护数据。', en: 'Uses frozen cache on hits, executes novel READ_ONLY tools live, and hard-blocks write tools.' },
              { zh: '推荐用于修复验证：当你预期改完 Prompt/模型后会调用新工具或新参数查真实数据。', en: 'Recommended for verifying fixes where the model should issue a corrected read-only query.' },
            ],
          ],
        },
        bullets: [
          {
            zh: '快捷改词：选好「Step-K 分叉起始步」后，点输入框右上角的「载入 Step K 原系统提示词」，即可直接基于当时的 system prompt 做最小修改，无需手动去折叠消息里复制。',
            en: 'Fast prompt editing: select your Step-K anchor and click Load Step K System Prompt to prefill the exact recorded system prompt for minimal A/B edits.',
          },
          {
            zh: '看懂 Decision Diff：重点看 4 个指标——①「首个分歧步」确认改动是否精准生效在目标步；②「终止原因」是否从熔断/报错变为「正常完成」；③「工具序列匹配率」与双栏 Parent/Child 工具参数对照；④「Token Δ」与「终答变化」确认是否既降本又提质。',
            en: 'Reading Decision Diff: focus on (1) First Diverged Step to confirm your edit took effect at Step K, (2) Stop Reason moving from fuse/error to Completed, (3) Tool Sequence Match Rate and side-by-side Parent vs Child calls, and (4) Token Δ plus final answer diff.',
          },
          {
            zh: '安全隔离保证：所有实时回放与分叉调用均运行在 eval 隔离上下文内，不会污染生产北极星指标；回放/分叉子轨迹与原轨迹共享同一 TR-xxxx 链接，原 Trace 始终优先指向最初的真实执行记录。',
            en: 'Production safety: live replays and forks execute inside eval isolation so they never pollute production KPIs, and the parent Trace always stays linked to the original live root trajectory.',
          },
        ],
        keywords: ['step-k', 'fork', 'replay', 'freeze tools', 'decision diff', 'trj', 'frozen_only', 'frozen_or_readonly', '轨迹分叉'],
      },
      {
        id: 'rsi-and-faq',
        heading: {
          zh: 'RSI 闭环联动与高频排障 FAQ',
          en: 'RSI evolution loop and troubleshooting FAQ',
        },
        paragraphs: [
          {
            zh: '当你在监控台定位到共性缺陷（例如某类工具契约摩擦、RAG 误拒答或某领域持续低分）并已在 Step-K 验证有效后，可通过本地 RSI 命令行拉取脱敏 bad cases 形成离线门禁验证，再在「RSI 进化」创建 Tier 1 参数灰度或 Tier 2 24h Soak 发布实验，由看门狗守卫自动回滚。',
            en: 'Once you isolate a recurring defect and validate a fix via Step-K fork, pull redacted bad cases locally with the RSI CLI for offline holdout verification, then launch a Tier 1 config canary or Tier 2 24h soak experiment under automated watchdog rollback protection.',
          },
        ],
        command: {
          id: 'rsi-pull-cmd',
          title: { zh: '拉取近 14 天脱敏生产信号与 bad cases（本地开发机执行）', en: 'Pull redacted 14-day production signals & bad cases (local dev machine)' },
          powershell: 'python scripts/rsi/rsi_cli.py pull --days 14',
          posix: 'python scripts/rsi/rsi_cli.py pull --days 14',
        },
        faqs: [
          {
            id: 'obs-faq-no-trj',
            question: {
              zh: '为什么某条 Trace 切到「Step-K 轨迹分叉重放」提示没有关联轨迹？',
              en: 'Why does Step-K Fork Replay say a Trace has no linked trajectory?',
            },
            answer: {
              zh: '只有伴学多步 ReAct 对话且不含临时源码披露授权的回合才会落盘完整的 AgentTrajectory 快照。出卷（exam_creation）、评分（assessment_scoring）、播客、项目分析或含临时敏感目录授权的回合不会录制轨迹，可在「OTel 瀑布树」和「4-Zone 指纹」视图排查，或点「浏览全部录制轨迹」查看其他伴学轨迹。',
              en: 'Full AgentTrajectory snapshots are recorded only for multi-step study-chat ReAct turns without ephemeral source-disclosure grants. Exam generation, scoring, podcast, project analysis, or ephemeral-grant turns inspect via OTel Waterfall and 4-Zone views; click Browse All Trajectories to inspect other study turns.',
            },
          },
          {
            id: 'obs-faq-window-unchanged',
            question: {
              zh: '为什么切换顶部 24h / 7d / 14d / 30d 后，部分指标数值没变化？',
              en: 'Why do some counters stay the same when switching 24h / 7d / 14d / 30d?',
            },
            answer: {
              zh: '顶部健康条、3-Tier 记忆库总量、RAG 向量总覆盖率展示的是当前库内实时存量；HTTP 可用率与 P95、429 限流、RAG L1/L2 内存缓存、重排降级与 NLI 降级来自进程内计数器（标题标注「本次启动」），反映当前服务进程启动以来的累计状态。其余调用量、错误簇、断链样本与低分队列均严格按时间窗过滤。',
              en: 'The health bar, 3-Tier memory totals, and RAG index coverage show current DB inventory; HTTP metrics, 429s, RAG L1/L2 caches, rerank fallbacks, and NLI fallbacks are in-process counters since service boot (explicitly labeled). All other DB metrics strictly follow the selected time window.',
            },
          },
          {
            id: 'obs-faq-model-disabled',
            question: {
              zh: '为什么顶部「全部模型」下拉框在某些页签下是置灰状态？',
              en: 'Why is the topbar model filter disabled on some tabs?',
            },
            answer: {
              zh: '模型筛选仅对具备按模型聚合能力的「Harness 排障」与「Trace 现场」生效；在「记忆与检索」「系统与并发」「RSI 进化」视图下自动置灰并提示生效范围，避免产生“选了模型但数据其实没过滤”的误导。',
              en: 'Model filtering applies to Harness Triage and Trace Inspector where per-model slicing is supported. It is intentionally disabled with a tooltip on Memory & RAG, System & Concurrency, and RSI Evolution to prevent silent no-op filters.',
            },
          },
          {
            id: 'obs-faq-write-blocked',
            question: {
              zh: 'Step-K 分叉时看到 frozen_replay_write_blocked 或 frozen_replay_tool_miss 怎么办？',
              en: 'What do frozen_replay_write_blocked and frozen_replay_tool_miss mean during Step-K fork?',
            },
            answer: {
              zh: 'frozen_replay_tool_miss 表示模型在分叉后改调了原轨迹未录制过的新工具或新参数，在「仅使用已有结果」策略下不会真正执行；将其切为「缺少结果时允许只读工具」即可放行只读查询。frozen_replay_write_blocked 表示模型尝试调用写工具（如写笔记/改记忆），重放引擎为防止污染生产数据会始终拦截写操作，这是正常安全护栏。',
              en: 'frozen_replay_tool_miss means the forked model chose a tool or arguments absent from the recording under frozen_only—switch to Allow Read-Only on Miss to run novel read-only tools live. frozen_replay_write_blocked is an intentional safety guardrail blocking write tools from mutating live data during replay.',
            },
          },
          {
            id: 'obs-faq-export-bundle',
            question: {
              zh: '怎么把监控台的问题现场打包交给 AI Coding Agent 辅助修 Bug？',
              en: 'How do I hand off a redacted incident bundle to an AI Coding Agent?',
            },
            answer: {
              zh: '1）在「Harness 排障」顶部健康条点击「导出脱敏排障包」，下载近 N 天脱敏汇总 JSON；2）针对具体异常 Trace，在「OTel 瀑布树」点击「导出 OTLP JSON」获取标准 Span 树；3）对于离线评测失败，在「RSI 进化 → 离线基准」勾选同模块 EV-xx 工单并导出分模块修复任务包（内置精确 recheck 验收命令）。',
              en: '1) Click Export Redacted Triage Bundle in the Harness health bar for a window summary JSON; 2) Click Export OTLP JSON inside any Trace’s OTel Waterfall for its span tree; 3) For offline eval failures, select EV-xx tickets in RSI Evolution → Offline Benchmarks to export a grouped Markdown fix prompt with exact recheck commands.',
            },
          },
        ],
        keywords: ['rsi', 'faq', 'frozen_replay_tool_miss', 'frozen_replay_write_blocked', '导出脱敏排障包', 'otlp'],
      },
    ],
  },
];
