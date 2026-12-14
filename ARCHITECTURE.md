# InterviewBuddy 架构与模块说明

InterviewBuddy 服务于 AI 工程面试准备。用户独立作答，系统按评分项找出缺口，用户学习后再做独立新题。聊天、看过参考答案的练习和口述复述都能支持学习。要更新能力估计，还要检查独立性、题组、评分证据和样本覆盖。仓库能证明项目存在的实现，个人贡献另需当事人陈述。

[版本边界](docs/CURRENT_RELEASE.md) · [架构决策](docs/adr/README.md) · [已知问题](KNOWN_ISSUES.md) · [AI 工程单主线](docs/adr/0020-ai-engineering-product-boundary.md)

## 1. 从一次伴学请求读懂系统

### 单次核心请求端到端代码导览图

以在已有会话追问“这份资料里如何避免重复消费”为例。下图描述普通消息。导入文件、口述练习、正式交卷各有自己的准入条件。

```mermaid
sequenceDiagram
    participant UI as 浏览器
    participant API as FastAPI
    participant DB as PostgreSQL
    participant Chat as 伴学生成任务
    participant AI as 模型与工具
    UI->>API: POST /api/v1/study/sessions/{id}/messages + request_id
    API->>DB: 核对所有权、去重、建立回合
    API->>API: 事务外准备材料
    API->>DB: 复核回合版本并提交
    API-->>UI: 202 + 消息回执
    UI->>API: GET 消息流
    Chat->>DB: 读取当前尝试、历史、权限与证据
    Chat->>AI: 稳定前缀、历史、动态指令和可用工具
    opt 需要工具
        AI->>Chat: 结构化工具请求
        Chat->>Chat: 校验参数、权限、确认和剩余预算
        Chat->>AI: 返回真实观测或明确失败
    end
    Chat-->>API: 发布流式快照
    API-->>UI: SSE 事件
    Chat->>DB: 合并草稿，按消息和尝试次数有条件地写终态
    UI->>API: 重新进入会话并核对持久状态
```

| 阅读顺序 | 代码入口 | 调试时核对什么 |
|---|---|---|
| 1. 点击发送 | [ChatWorkspace](web/src/interview/chat/ChatWorkspace.tsx)、[请求与事件流](web/src/api/client.ts)、[会话隔离](web/src/App.tsx) | 请求标识、当前账号、工作区、会话和页面上的回复是否对应。切换账号要切换缓存和草稿作用域。 |
| 2. 接受请求 | [send、interrupt、retry、stream](server/app/api/v1/study_chat.py)、[分段事务](server/app/api/v1/study_chat_accept.py) | 按 `accept_turn_short_tx → prepare_turn_materials → finalize_turn_materials_tx` 读。耗时准备移出短事务，写回前检查版本。重复请求可能直接获得原回执。 |
| 3. 准备证据 | [_execute_reply](server/app/domains/study/chat/service.py)、[_load_turn 与 _gather_sources](server/app/domains/study/chat/turn_loader.py)、[记忆与路由](server/app/domains/study/chat/turn_memory.py) | 谁能访问资料，哪几路取证完成，哪几路超时。查看当前分支历史，避免串入另一个项目的回答。 |
| 4. 决定下一步 | [提示组装](server/app/domains/study/chat/prompt_composer.py)、[生成编排](server/app/domains/study/chat/orchestrator.py)、[有界工具循环](server/app/ai/harness/loop/react.py) | 模型建议调用工具，程序校验执行条件。对外动作需先通过策略。回合受时间、步数和上下文约束。 |
| 5. 观察与恢复 | [流式尝试](server/app/domains/study/chat/streaming.py)、[发布与租约](server/app/domains/study/chat/channels.py)、[适配器](server/app/ai/llm/adapter/client.py) | SSE 观察当前生成。首段保存，后续草稿合并写入。终态按消息、attempt、状态和租约写回，过期尝试不能覆盖重试。中断后核对用量是否有回执。 |

## 2. 边界和装配

[应用入口](server/app/main.py) 组装 API、认证、MCP、健康检查与后台生命周期。[网页分流](web/src/App.tsx) 负责公开主页和文档，登录后的页面由 [InterviewWorkspace](web/src/interview/InterviewWorkspace.tsx) 组织。`/twin` 是备战档案，旧地址 `/settings/twin` 只作跳转。公开页示例不能作为个人能力证据。

```mermaid
flowchart LR
    E["api 与 entrypoints"] --> D["domains"]
    D --> A["ai"]
    A --> P["platform"]
    E --> A
    E --> P
    D --> P
```

- **入口层**处理身份、传输、请求与后台调度。[运行时装配](server/app/entrypoints/runtime_assembly.py) 把跨层所需的回调注册进下层契约。[独立 Worker](server/app/entrypoints/workers/project_worker/loop.py) 按 [任务分派](server/app/entrypoints/workers/project_worker/dispatchers.py) 执行后台工作。API 内的聊天生成与独立任务队列有不同的重启语义。
- **业务层**拥有学习、题库、评分、设备和项目的状态转换与写入边界。题库和 RAG 复用[工作区可见性](server/app/platform/workspace/visibility.py)。[题库审核](server/app/domains/bank/review_memory.py) 验证来源并写入，读取由[记忆层](server/app/ai/memory/long_term/taxonomy.py)统一筛选。
- **AI 层**提供模型、工具循环、RAG、记忆和评测算法。**平台层**承载权限、出站连接、文档解析、存储及运行参数。部署差异由[运行时默认值](server/app/platform/runtime/profile.py)转成能力，业务代码不自行判断部署环境。
- [静态门禁](server/tests/test_architecture_boundaries.py) 检查逆向依赖、动态和相对导入、包说明及 `__all__`。550 行上限覆盖 `platform`、`ai`、`domains`、`entrypoints` 的受管模块。大型 API 与 React 组件仍需另做可维护性评审。

## 3. 工具、路由与上下文

[十个内置插件](server/app/entrypoints/capability_plugins.py) 显式装配到 [HarnessRegistry](server/app/ai/harness/registry/bootstrap.py)，登记设置、资源、工作流、技能和可视化契约。[行业包](server/app/ai/packs/schema.py) 用声明式内容限定可用能力。管理咨询包保留历史读取，新建只开放 AI 工程。Tier-C 动态执行、扩展新配对和自由写入完整行业包已冻结。个人技能、已有创作资产的读取与回滚有独立边界。

[路由规约](server/app/ai/harness/routing/intent_routing_v1.json) 与 [route_hybrid_intent](server/app/ai/harness/routing/router.py) 决定哪些信号足够确定，哪些需要嵌入或模型判别。实际调用层数受缓存、配置和证据影响。[紧凑技能索引](server/app/ai/harness/registry/skills.py) 让模型选择后再用 [load_skill](server/app/ai/harness/tools/generic/skill_tool.py) 取正文。

[工具顺序](server/app/ai/harness/contracts/specs.py) 和 [ToolsetComposer](server/app/ai/harness/tools/toolset.py) 分开处理工具定义和当前授权。代码包允许 `repo_scan` 时，四个代码工具与只读命令可在冷启动首轮出现。无需先绑定项目。沙箱另查设备能力和行业包条件。上限 19 包括预留空间，实际集合受过滤，冻结的本机插件工具不暴露。旧会话有版本升级逻辑。当前设备状态放在动态尾部，避免一次断线改变整个工具前缀。

[PolicyEngine](server/app/ai/harness/policy/engine.py) 评估角色、只读模式、资源和工具风险，返回允许、需要确认、需要确认短语或拒绝。[审批卡](web/src/interview/chat/PolicyDecisionCard.tsx) 展示提议。注册工具不授予设备权限，提议也不等于已写入。MCP 仅开放只读访问。标准账号不应挂载诊断视图或探测特权接口。

[Token 预算](server/app/ai/harness/context/token_counter.py)、[工具观测裁剪](server/app/ai/harness/context/masking.py) 和[短期记忆](server/app/ai/memory/short_term/__init__.py)共同限制成本。稳定前缀有利于复用，供应商实际命中需要看返回的用量明细。工具参数、检索材料和外部文档均须保持来源边界，见[不可信内容封装](server/app/ai/harness/context/untrusted_envelope.py)。

## 4. 从原件到证据

### 文档检索与长期记忆

1. [有界解析](server/app/platform/documents/runner.py) 限制子进程工作量。[图片解析](server/app/domains/study/import_extract.py) 校验输入并可请求视觉模型，是否可读图取决于模型和配置。提取结果仍需核对来源。
2. [父子切块](server/app/ai/rag/knowledge_indexer/chunk_builder.py) 分别处理标题、段落、表格和代码。以小块匹配，回到父块解释。检索前先按工作区与题库可见性过滤。聊天和检索工具共用 [retrieve_library_hybrid](server/app/ai/rag/pipeline.py)，空查询浏览与带问题检索是两个分支。
3. [检索主链](server/app/ai/rag/knowledge_v2.py) 结合查询改写、[词法和向量召回](server/app/ai/rag/bm25_and_hnsw.py)、倒数排名融合及[重排和证据门槛](server/app/ai/rag/rerank_gate.py)。仅有词法结果或缺少重排器时需单独解释结果。一次返回多个候选不能证明答案有依据。默认不加载[本地 ONNX](server/app/ai/rag/providers/local_onnx.py)，只有本机显式启用且模型可用时才走这一支。
4. [记忆排序](server/app/ai/memory/long_term/ranking.py) 综合相关性、重要性与时间衰减。[冲突判断](server/app/ai/memory/long_term/nli_resolver.py) 与[写入策略](server/app/ai/memory/long_term/consolidator.py) 分离。区分本人陈述、代码观察和推断，撤回后应从新的召回上下文排除。历史对话中的原文和新一轮记忆召回要分别检查。
5. [记忆整理](server/app/ai/memory/long_term/dreaming.py) 保留显式手动路径。自动运行已按 ADR 0020 冻结，旧偏好不再授权夜间扫描。模型提出的更改仍受审批控制。

### 口述、正式测评和复测

- [口述练习](docs/adr/0021-voice-practice-turns.md) 的题序、暂停和计时保存在服务端会话。聊天和测评两处入口恢复同一次练习。麦克风、转写、朗读分别检查，缺少服务时仍可核对文字。辅助练习与正式成绩分开。
- [试卷](server/app/domains/assessment/exams/paper_builder.py) 和[版本快照](server/app/domains/assessment/versions.py) 决定本次作答评什么。[评分执行器](server/app/domains/assessment/worker/executor.py) 管理步骤与写回，[结果回执](server/app/domains/assessment/worker/outbox.py) 降低重放风险。[评分契约](server/app/ai/eval/rubric_contract.py) 和[裁判](server/app/ai/eval/rubric_judge.py) 检查评分项与原答证据。有效零分、仍在评分、无法评分和历史证据不足分开显示，见[逐题状态](web/src/interview/exam/reviewScoring.ts)。
- [能力估计](server/app/domains/assessment/competency.py) 依赖合格作答。[学习闭环](server/app/domains/learning/loop.py) 记录失分项、学习与复测。确认独立新题后，还要检查题目是否覆盖原失分项。[复盘与分身](docs/adr/0022-accepted-grounded-debrief-generation.md) 缺少模型或引用时保留原材料和未知状态。

## 5. 两种部署，共用一套代码

[ADR 0013](docs/adr/0013-two-topologies-codekit-and-device-tasks.md) 规定部署边界，[ADR 0019](docs/adr/0019-device-execution-and-transport.md) 更新设备通信与执行语义。早期文档中的限额与功能开关需和当前代码对读。

| 问题 | T1 云端与本机设备 | T2 完全自托管 |
|---|---|---|
| 运行位置 | 云端负责账户、结构化学习数据和控制，重型依赖及仓库操作留在终端。 | 同一套应用和数据库运行在用户侧，无官方云同步。 |
| 源码 | 设备返回授权的脱敏证据卡。服务端核验范围、版本及卡片，拒收源码正文。 | 按本机授权可传源码与处理归档。账户与设备权限仍需校验。 |
| 密钥 | 用户自备凭据不得由云端长期保管。浏览器本地模型设置和设备是否具备模型运行能力分别判断。 | 自托管可用本机服务端的密钥存储。设备同步还需有效授权。 |
| 文件 | [工作区配额](server/app/platform/runtime/storage_quota.py) 默认 300 MiB，音频对象走 OSS。 | 默认没有同样的配额，音频走本地磁盘。[对象存储](server/app/platform/storage/object_store.py) 的过期判断与物理清理分开。 |

### 设备在线、失联和恢复

[配对](server/app/domains/devices/pairing.py) 后，由 [CLI 守护进程](packages/cli/interviewbuddy_cli/daemon_ws.py) 主动连接 [设备 API](server/app/api/v1/devices.py) 的 `/api/v1/devices/ws`。[连接中心](server/app/domains/devices/ws_hub.py) 在单个 API 进程内维护连接和代次。最近一次心跳不能替代当前连接。增加 API 副本前要解决跨进程路由和过期回包。

- [仓库导入](server/app/domains/project/repository_import.py) 经 `repo_resolve_or_fetch_v2` 走在线设备。无设备或已离线时返回明确原因，不创建成功项目。连接旧客户端时要求在本机维护。由用户在 `/settings?tab=devices` 配对，在终端使用 `interviewbuddy daemon start`。设备端的[只读命令](packages/codekit/codekit/exec_readonly.py) 与[沙箱](packages/codekit/codekit/sandbox.py) 还需各自授权。
- 即时请求丢失回执时，先核对执行结果。只有明确要求延后的操作才进入[任务邮箱](server/app/domains/devices/service.py)。提交与重连唤醒领取，租约隔离迟到回执。沙箱结果未知时不自动再跑。HTTP 202 只证明已受理。
- [设备密钥交接](server/app/domains/devices/byok_handoff.py) 要求未撤销、同意标志和 `byok:read`。授权同步和允许读取某一仓库是两个不同决定。

### 计量、出站与恢复

[账本](server/app/ai/llm/billing/ledger.py) 保留 `reserve → settle` 生命周期。当前写入 `token_only`，金额预留为零，供应商未返回有效用量时可进入 `UNKNOWN`。明确的执行前拒绝与执行结果不明要分开。当前[站点金额熔断](server/app/platform/runtime/spend_fuse.py)返回未触发且无金额上限。早期方案的每日金额和中转仓库数不能当作现行保护。实际费用以供应商账单为准，付费验收应独立控制总量。

[模型出站策略](server/app/platform/security/outbound.py) 约束目标与连接地址。[迁移器](server/migrate.py) 用 PostgreSQL 咨询锁、`schema_migrations` 及摘要登记脚本。恢复前须核对[恢复门禁](server/app/platform/runtime/recovery_control.py)。存活探针、数据库可用、数据恢复完整和供应商是否可用分别验收。

## 6. 核心架构设计取舍总表

| 决策 | 收益 | 代价与复核条件 |
|---|---|---|
| 自有工具循环与显式状态机 | 把审批、评分证据、租约和中断落在既有业务事务中，能从一次请求追到每次工具回执。 | 需要维护重放、取消、观测和供应商差异。跨进程长任务增加时再比较 LangGraph 等编排框架的检查点与迁移成本。没有框架速度对照实验。 |
| 两种部署共用能力契约 | 云端不负责拉取仓库，本机可使用本地资源，业务规则保持一致。 | 新增设备安装、离线和撤权路径。单 API 进程有可用性上限。 |
| 固定工具顺序与动态状态分离 | 设备中途上线后仍可尝试调用，减少前缀变化。 | 工具描述占用输入窗口，执行前每次都要重新授权。 |
| BM25、向量、RRF 与可选重排 | 专名和语义可以互补，融合不同分值尺度，保留原文定位。 | 索引更新和重排有开销。应分别报告召回、证据支持、拒答和延迟，按真实运行模式分组。 |
| 独立作答、冻结评分项、引用校验 | 能从分数回到当时的题目和原答。 | 无效引用可能导致拒判。可靠性需要独立盲评和反事实样本，端到端通过率不能直接换算成评分准确率。 |
| 实时事件加持久草稿 | 首屏显示不用等每一段写入，断开后可回查数据库。 | 最后一次合刷后的增量可能丢失。过期写入、未知费用、任务重试必须独立处理。 |

## 7. 怎样核查一个版本

在独立的 PostgreSQL 16 和已安装依赖的检出上，按 [CI 工作流](.github/workflows/ci.yml) 选择运行目录。后端测试由 [隔离脚本](server/run_isolated_tests.py) 建立新的测试库，必须先把数据库连接指向临时实例。外部模型和源码服务凭据应清空。

| 目录 | 关键检查 |
|---|---|
| 仓库根目录 | `python .github/workflows/tests/test_ci_gate.py`，两组阻断 Ruff 规则，以及 `pytest packages/codekit/tests packages/cli/tests -q --tb=short` |
| `server` | `pytest --noconftest tests/test_architecture_boundaries.py -q --tb=short`，`python run_isolated_tests.py tests -q --tb=short` |
| `web` | `npm ci`、`npm test`、`node --import ./tests/register.mjs --test ../packages/extension/tests/*.test.mjs`、`npm run typecheck`、`npm run build` |

[基准记录](docs/benchmarks/latest-summary.md) 是带有模型、数据集和运行条件的历史证据。[早期合成基准](docs/benchmarks/archive_v1_synthetic/README.md) 单独归档。发布时另核对真实用户路径、供应商回执、目标提交与 [发布要求](docs/agent/release.md)。
