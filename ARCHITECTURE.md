# InterviewBuddy 架构与模块说明

> 架构决策索引见 [docs/adr/README.md](docs/adr/README.md)（`0001`–`0018`）；已知短板与波次追踪见 [KNOWN_ISSUES.md](KNOWN_ISSUES.md)。

InterviewBuddy 是一个**领域能力包（Domain Pack）驱动、入口无关的 AI 面试教练与通用 Agent Harness**。系统在严格保持评估证据链确定性与 fail-closed 安全边界的前提下，将通用 Agent 编排内核（`server/app/ai/harness/`）、纯声明式行业包（`packs/`）、数字分身与语音模拟面（M1/M2/M3）、以及宿主机原生设备工具包（`packages/codekit/` + `packages/cli/`）解耦并统一运行于同一套代码底座上。

---

## 1. 四层有向无环后端架构（4-Layer Acyclic DAG）

后端 `server/app/` 已彻底拆解旧版扁平服务层，严格划分四个单向依赖层级，并由静态架构门禁 [`server/tests/test_architecture_boundaries.py`](server/tests/test_architecture_boundaries.py) 在 CI 强制校验：

```mermaid
flowchart TB
    API["api/ & entrypoints/<br/>FastAPI 路由 · MCP 入口 · Workers · Tier-A 插件显式装配"]
    DOM["domains/<br/>study · learning · bank · assessment · project · devices · ingest · authoring · config_control · public"]
    AI["ai/<br/>harness（注册表/策略/Toolsets/Loop/MCP）· packs · llm · memory · rag · eval · rsi · telemetry"]
    PLAT["platform/<br/>runtime（profile/quotas/spend_fuse/capabilities）· auth · security · storage · workspace · documents · i18n · asr/tts"]

    API --> DOM
    API --> AI
    API --> PLAT
    DOM --> AI
    DOM --> PLAT
    AI --> PLAT
```

静态门禁不变量（`test_architecture_boundaries.py`）：
- **单向依赖禁止越层**：`platform` 禁止导入 `ai/domains/api/entrypoints`；`ai` 禁止导入 `domains/api/entrypoints`；`domains` 禁止导入 `api/entrypoints`。跨层逆向调用统一通过显式注册表或回调契约（如 `CodeSourceBridge`、`DreamingHooks`、`set_device_lookup_hook`）在 `entrypoints/` 装配。
- **单文件 ≤ 550 行上限**：`platform`、`ai`、`domains`、`entrypoints` 下所有 Python 文件强制 ≤ 550 行，禁止上帝模块回归。
- **包外观门面契约**：凡含子模块或子包的目录，`__init__.py` 必须包含模块 docstring 与显式 `__all__`。
- **零旧残骸与零环境分支**：静态测试封禁已淘汰的扁平服务导入与环境分叉变量；`DEPLOYMENT_PROFILE` 仅允许在 `server/app/platform/runtime/` 内读取（业务、AI、API 层禁止以部署拓扑做分支）。

### 双 ASGI 入口与后台进程
- **`server/app/main.py`**：主应用入口，挂载 `/api/v1/*`、`/mcp`（Streamable HTTP）、`/metrics`、`/healthz`（存活）与 `/readyz`（真实 DB 就绪探针），Lifespan 内启动插件装配、播客队列 `podcast_worker`、RSI 覆盖刷新及 RAG 预热。
- **`server/app/public_main.py`**：公开展示/体验版入口（禁用 Swagger/OpenAPI、`Cache-Control: no-store`、`is_eval` 列隔离）。
- **独立后台进程**：`python -m app.entrypoints.workers.project_worker`（项目分析/考试评分/学习笔记/Dreaming 调度）、`app.entrypoints.workers.alert_worker`（五路告警巡检）、`app.entrypoints.workers.dream_jobs`（夜间记忆整理），以及无密钥有界文档解析子进程 `platform/documents/runner.py -> worker.py`（Windows Job / Linux `RLIMIT_AS` + ZIP 膨胀比与页数闸）。

---

## 2. 通用 Agent Harness（`server/app/ai/harness/`）

### 2.1 中央注册表（`HarnessRegistry`）与模型/提示注册
由 [`server/app/ai/harness/registry/bootstrap.py`](server/app/ai/harness/registry/bootstrap.py) 统一管理，启动时由 [`server/app/entrypoints/capability_plugins.py`](server/app/entrypoints/capability_plugins.py) 显式装配 **9 个 Tier-A 插件**（无动态目录扫描）：
- `SettingsRegistry`（[`settings.py`](server/app/ai/harness/registry/settings.py)）：28 项可自省设置（标明 `scope`、`risk`、`readonly`、`secret`、`required_role`、`synonyms` 与 `undo`）。
- `ResourceRegistry`（[`resources.py`](server/app/ai/harness/registry/resources.py)）：14 类资源（`note`、`plan_task`、`competency`、`memory`、`question`、`exam`、`project`、`workspace`、`device_task`、`jd`、`profile_experience`、`skill`、`pack`、`profile_doc`）。
- `WorkflowRegistry`（[`workflows.py`](server/app/ai/harness/registry/workflows.py)）：10 个确定性状态机工作流（`mock`、`grill`、`import`、`case`、`voice_mock`、`exam`、`project_deep_dive`、`project_intake`、`interview_debrief`、`ingest`）。
- `SkillIndexRegistry`（[`skills.py`](server/app/ai/harness/registry/skills.py)）：5 个核心技能（`exam`、`grill`、`mianjing`、`plan`、`review`）+ Pack 技能 + 工作区自创技能；前置只注入紧凑索引，由 `load_skill` 按需展开正文。
- `VisualRegistry`：13 种结构化可视化块（含 `coach_retake_card`、`jd_battleground_card`、`mindmap`、`table`、`chart` 等）。
- `PackRegistry`（[`server/app/ai/packs/registry.py`](server/app/ai/packs/registry.py)）与 `CodeSourceBridge`。
- 模型与提示注册：[`server/app/ai/llm/model_registry.py`](server/app/ai/llm/model_registry.py)（加密多供应商 `llm_registry`）与 [`server/app/ai/llm/prompts/registry.py`](server/app/ai/llm/prompts/registry.py)（Prompt 指纹与覆盖解析）。

### 2.2 会话内字节恒定的 `ToolsetComposer`
[`server/app/ai/harness/tools/toolset.py`](server/app/ai/harness/tools/toolset.py) 彻底取代了按正则每轮增删工具的 `select_turn_tool_flags` 与三级技能分类器：
- **上限 ≤ 18 个通用工具**（`MAX_TOOLS_PER_SESSION = 18`）：
  - **11 个核心工具**（`CORE_TOOL_ORDER`）：`describe_capabilities`、`get_settings`、`propose_settings_patch`、`query_resources`、`get_resource`、`propose_resource_change`、`run_workflow`、`load_skill`、`render_visual`、`ui_navigate`、`search_knowledge`。
  - **按会话静态能力条件追加**：`web_search`（配置了搜索源）、`code_list_tree` / `code_read_skeletons` / `code_read_slices` / `code_search_text`（已配对设备 / 绑定项目 / 临时代码上传且 Pack 允许 `repo_scan`）、`run_readonly_command`（已配对设备）、`sandbox_run`（已配对且上报 `docker` 能力的设备）。
- **指纹钉选（`pin_session_toolset`）**：首轮将 `toolset_pinned_flags`（含 `pack_id` 与工具权限）及 OpenAI Tool Schema 的 SHA-256 写入 `StudySession.context["toolset_fingerprint"]`，会话期间字节绝对恒定；若运行途中设备离线或配额耗尽，不在 Schema 中删工具，而在执行层由 `PolicyEngine` 明确拒绝并给出 `ui_navigate` 恢复指引。

### 2.3 唯一 fail-closed `PolicyEngine`
[`server/app/ai/harness/policy/engine.py`](server/app/ai/harness/policy/engine.py) 对 Web、CLI、MCP、Device 四通道的所有配置、资源、工作流与执行动作做统一短路裁决（`Decision.kind ∈ {"allow", "hitl", "confirm_phrase", "deny"}`）：
1. **Demo 只读拦截**：`is_demo=True` 时任何 `T1+` 写操作或密钥字段一律 `deny(DEMO_READ_ONLY)`。
2. **只读证据不变量**：`readonly=True`（如 `SkillState.estimated_level`、冻结试卷与评分结果）一律 `deny(READONLY_FIELD)`。
3. **Pack 能力边界**：Pack 未授权工具、工作流或 `ui_capabilities` 一律 `deny(PACK_FORBIDDEN)`。
4. **设备在线与能力门禁**：需要本地能力的请求检查在线设备与能力标签，返回 `DEVICE_OFFLINE` 或 `DEVICE_CAPABILITY_REQUIRED`。
5. **Owner RBAC / 日熔断 / 会话只读模式**：校验 `required_role="owner"`、`spend_fuse_tripped`（`QUOTA_EXHAUSTED`）与 `session.write_mode == "readonly"`。
6. **风险分级与审批隔离**：`T0`/`T1` 直接放行（`T1` 写审计并附带可撤销回执）；`T2` 生成 Before/After Diff 审批卡（`ToolInvocation`）；`T3` 要求 `confirm_phrase`；**密钥字段永不经对话传值**，强制返回 `secret_form`（经 `chat_secret_guard.py` 脱敏）。**只有 Web UI 通道可批准 `T2`/`T3`**（`/api/v1/tool-invocations/{id}/approve|reject`）。

### 2.4 `AgentAdapter` 与 Prefix KV Cache 布局
- **无状态原生多轮网关**（[`server/app/ai/llm/adapter/client.py`](server/app/ai/llm/adapter/client.py)）：`AgentAdapter.complete(messages, tools, ...)` 直接传原生消息列表，联网前在独立事务按 `10^9 nano-CNY` 冻结 `RESERVED` 费用，返回后经 `asyncio.shield` 原子结算（[`server/app/ai/llm/billing/ledger.py`](server/app/ai/llm/billing/ledger.py)），出站严格走字面 IP 直拨绑定（[`server/app/platform/security/outbound.py`](server/app/platform/security/outbound.py)）。
- **字节恒定前缀缓存布局**（[`server/app/domains/study/chat/prompt_composer.py`](server/app/domains/study/chat/prompt_composer.py)）：
  - `messages[0]` 锁定会话内不变内容：核心教学协议 → `<domain_pack>` → `<workspace_agent_instructions>`（`agent.md`）→ 紧凑技能索引 → 钉选全息底牌卡（`pinned_profile_card`）。
  - 每轮动态指令、`action_directive`、路由提示、外部不可信资料信封（[`untrusted_envelope.py`](server/app/ai/harness/context/untrusted_envelope.py)）、`load_skill` 正文以及每轮自动召回（[`auto_recall.py`](server/app/ai/harness/context/auto_recall.py)）全部落入尾部 `request_data["turn_directives"]`，保护厂商 KV Cache 命中率。

---

## 3. 两级插件、Domain Pack 与创造模式

| 层级 | 形态与信任级别 | 能力范围 | 校验与装配 |
|---|---|---|---|
| **Tier A 一方能力插件** | 仓内 Python `CapabilityPlugin`（9 个） | 注册 Setting、Resource、Workflow、Visual、Builtin Skill 与 CodeSourceBridge | `entrypoints/capability_plugins.py` 显式列表启动装配 |
| **Tier B Domain Pack** | `packs/<id>/` 纯 JSON + Markdown，**零可执行代码** | 裁剪 `allowed_tools` / `workflows` / `ui_capabilities`、定义 `tracks` / `competencies` / `rubrics` / `grill_trees` / `starter_bank` / `skills/*.md` / `twin_coaching` | [`server/app/ai/packs/schema.py`](server/app/ai/packs/schema.py) Pydantic v2（`extra="forbid"`）+ [`loader.py`](server/app/ai/packs/loader.py) 扩展名/符号链接/密钥扫描，通过 `/api/v1/packs` 暴露 |
| **工作区创造模式** | 工作区 `AuthoredStore` 声明式资产（`skill` / `pack` / `profile_doc`） | 用户通过自然语言让 Agent 创建/更新自定义技能与草稿 Pack | [`server/app/domains/authoring/validators.py`](server/app/domains/authoring/validators.py) 校验 + 纠错提示 → Web UI `T2` Diff 审批 → [`authoring/plugin.py`](server/app/domains/authoring/plugin.py) 工作区热覆盖 |

---

## 4. 数字分身、语音模拟面与考后复盘（M1 / M2 / M3）

- **M1 懂我**：
  - **15 分钟冷启动 & 全息底牌卡**：[`intake_workflow.py`](server/app/domains/project/intake_workflow.py)（`/api/v1/twin/cold-start`）与 [`profile_card.py`](server/app/domains/learning/profile_card.py) 生成 ≤ 1,200 Token 的四板块底牌卡（求职靶心 / 项目底牌 / 真实战力 / 盯防病灶），于会话创建时冻结进前缀。
  - **「分身眼中的你」与事实纠偏**：[`web/src/interview/settings/TwinProfile.tsx`](web/src/interview/settings/TwinProfile.tsx)（路由 `/settings/twin`）调用 `/api/v1/twin/profile` 与 `/api/v1/twin/facts/correct`，标注每条记忆 provenance（`repository_observation` / `user_statement` / `inferred`），支持 `T1` 撤销式纠正。
  - **双态教练与改口重练**：[`coach_contract.py`](server/app/domains/study/coach_contract.py) 区分「原理请教（附带项目局限与追问防线）」与「演练作答（渲染 `coach_retake_card` 与 90 秒嘴替稿）」。「遮住重说」（`/api/v1/twin/retake`）强制标记 `ASSISTED` 且永不写入 `SkillState`。
  - **表达病灶与双轨 `agent.md`**：[`delivery_habits.py`](server/app/domains/learning/delivery_habits.py) 按「有机会场次（`applies_to`）」驱动 `ObservedOnce → PinnedActive → MasteredRetired` 状态机；[`agent_md_sections.py`](server/app/domains/learning/agent_md_sections.py) 维护固定上限（每区 ≤ 8 条、总 ≤ 600 字）的「对内讲解风格」与「对外考场标尺」。
  - **知识关联**：`knowledge_links` 表存储跨实体证据边（`evidences`、`contradicts`、`asked_in` 等），并在 [`server/app/ai/rag/pipeline.py`](server/app/ai/rag/pipeline.py) 中进行一跳扩展。
- **M2 语音模拟面**：
  - **ASR 与热词纠偏**：前端 Opus 录音上传（≤ `5 MB`）至 `/api/v1/audio/transcribe`，[`server/app/platform/asr.py`](server/app/platform/asr.py) 基于 `Pack 热词表 ∪ ProjectCard 标识符` 做确定性拼音/词典纠偏（不改 `rubric_judge`）。
  - **前端分句 TTS 与通话舱**：[`VoiceCallPod.tsx`](web/src/interview/voice/VoiceCallPod.tsx) 订阅实时响应快照按句切分，并发调用 `POST /api/v1/audio/speech`（[`server/app/platform/tts.py`](server/app/platform/tts.py)）；超时、未配置或触及 `spend_fuse` 时无缝降级至浏览器 `window.speechSynthesis`。
  - **弹性 30 分钟模拟面与 JD 攻防沙盘**：[`voice_mock_workflow.py`](server/app/domains/study/voice_mock_workflow.py)（`/api/v1/voice-mock/*`）以 `StudySession` 承载多轮追问（LLM 输出语义信号，Python 按时间预算与 `per_question_probe_safety_cap` 场控），并关联 `Exam(kind="voice_mock")` 仅对经 `TRANSCRIPT_CONFIRMED` 的未提示标尺母题更新 `SkillState`；JD 导入后可生成 `jd_battleground_card`。
- **M3 考后复盘**：
  - [`web/src/lib/privacyRedactor.ts`](web/src/lib/privacyRedactor.ts) 在浏览器端对真实姓名、客户代号、金额给出脱敏建议后上传；[`debrief_workflow.py`](server/app/domains/project/debrief_workflow.py)（`/api/v1/debrief/*`）完成说话人对齐、三色对账（答稳 / Missed Flex / 盲区）与批量回流 `RETEST` + `knowledge_links`。

---

## 5. 作者层（AuthoredStore）与记忆整理（Memory Dreaming）

- **AuthoredStore 双后端适配器**（[`server/app/platform/workspace/authored_store.py`](server/app/platform/workspace/authored_store.py)）：
  - **T1 云端**：`DbDocumentStore`（PostgreSQL `authored_documents` 表），本地可通过 `interviewbuddy profile pull / push`（[`profile_sync.py`](packages/cli/interviewbuddy_cli/profile_sync.py)）经 `/api/v1/authored` 与 `/api/v1/authored/{doc_path:path}`（[`server/app/api/v1/devices.py`](server/app/api/v1/devices.py)）拉取到本地 `<IB_HOME>/profile/` 编辑并携带 `base_version` 乐观并发推回（其中 `profile_doc` 进入 `PolicyEngine` T2 审批，`skills/*` 与 `packs/*` 必须在 Web 聊天创作流审批）。
  - **T2 自托管**：`LocalFileStore` 直接以工作区 `profile/` 文件为事实源，按 `mtime` 零依赖热加载并在校验失败时保留上一份合法缓存；**所有通道严禁写入原始密钥**（`ensure_no_authored_secrets`）。
- **夜间 Memory Dreaming**（[`server/app/ai/memory/long_term/dreaming.py`](server/app/ai/memory/long_term/dreaming.py) & [`server/app/domains/learning/dream_report.py`](server/app/domains/learning/dream_report.py)）：
  - 由 `project_worker` / `dream_jobs.py` 或 `/api/v1/memory/dream/run` 触发（`/api/v1/memory/dream-reports/latest` 查看报告），执行 5 阶段离线整理（去重/TTL/NLI 冲突归并 → 失分点提取 → 明日复测与播客预制 → `agent.md` 与习惯归纳 → 晨报生成）。
  - **硬约束**：空闲 ≥ 2 小时且每日幂等一次；单人每晚默认预算 `1,000,000` tokens；**`cloud` 默认关闭且强制要求用户自备 BYOK，`self_hosted` 默认开启**；**只读**证据表，全部写入经 `PolicyEngine` 审批（受 Web-only 的 `memory.edit_approval` T2 开关控制）。

---

## 6. 入口无关核心与全量 MCP

[`server/app/ai/harness/mcp/`](server/app/ai/harness/mcp/) 将同一 `HarnessRegistry` 映射到 MCP 原语：
- **双传输**：本地 `stdio`（[`server/app/entrypoints/mcp_stdio.py`](server/app/entrypoints/mcp_stdio.py)）与远程 Streamable HTTP `/mcp`（[`server/app/api/v1/mcp_http.py`](server/app/api/v1/mcp_http.py)）。
- **H1 作用域令牌**：`/api/v1/mcp/tokens` 签发 `ib_mcp_...`（SHA-256 存 `local_credentials`），细粒度校验 `mcp:read`、`mcp:propose`、`mcp:coach`。
- **完整原语**：自动生成与 `ToolsetComposer` 同源的工具集（带 `readOnlyHint` / `destructiveHint` / `idempotentHint` 注解）、专家子 Agent 入口 `ask_coach`（[`mcp_coach.py`](server/app/domains/study/mcp_coach.py)）、5 类 `interviewbuddy://*` 资源及模板、以及 Core + Pack + Authored 技能 Prompts。
- **角色与审批隔离**：外部 Agent 作为不可信通道（`channel="mcp"`）**永远不能批准 `T2`/`T3`**（支持客户端时通过 `elicitation.py` 预览，仍需返回 `ui_approval_url` 在 Web UI 批准）；评分与能力画像永远只在服务端内核通过 `run_workflow("exam")` + `rubric_judge` 产生。

---

## 7. 两套拓扑、设备任务邮箱、`codekit` 与存储配额边界

### 7.1 `DEPLOYMENT_PROFILE` 与 `APP_SECURITY_PROFILE`
仅在 [`server/app/platform/runtime/`](server/app/platform/runtime/) 内读取拓扑配置（详见 [ADR 0013](docs/adr/0013-two-topologies-codekit-and-device-tasks.md)），业务与 API 层严格禁止环境双模分叉：
- **`DEPLOYMENT_PROFILE=cloud | self_hosted`**：控制配置默认值（`cloud`：300 MB 配额、OSS 对象存储、¥40 日熔断、强账户体系、Dreaming 默认关且须 BYOK、Plan B 中转限 1 仓/日；`self_hosted`：配额与日熔断默认不限、本地磁盘对象存储、Dreaming 默认开）。
- **`APP_SECURITY_PROFILE=oss_local | hardened`**：`cloud` 强制锁定 `hardened`；`self_hosted` 默认 `oss_local`（允许空 `recovery_control` 表在回环自托管首次启动时幂等自动建档，**但绝不覆盖已有的 `RESTORE` 隔离态或显式 `--hardened` 门禁**）。

### 7.2 单进程实时请求与可恢复任务

完整应用只运行一个 API 进程。用户本机通过 `interviewbuddy daemon start` 发起出站连接。内存连接按工作区和设备选择，最近心跳仅供展示。读码和即时运行代码须有实时连接，服务重启或断线后由设备重连。飞行中的请求没有完整回执时，结果未知，调用方不得自动改成离线任务。多进程部署需要先提供跨进程路由。

只有显式提交或批准的延迟任务才写入 PostgreSQL。事务提交后由 WSS 唤醒设备，重连时也会检查积压任务。设备以 `GET /api/v1/devices/tasks/next?wait=0` 非阻塞领取，正等待值已停用。任务有效期 24 小时，每次领取生成 10 分钟租约和递增版本。过期租约不能上报，沙箱任务在失联后不自动重跑。HTTP 202 表示排队，可通过返回的 `status_url` 查询。设备本地当前按次启动 Docker，不承诺预热。

- **9 类强类型任务**（[`server/app/domains/devices/task_kinds.py`](server/app/domains/devices/task_kinds.py)）：`project.scan`、`project.refresh_card`、`project.deep_dive`、`project.git_digest`、`sandbox.verify_code`、`sandbox.run_repo_tests`、`profile.pull`、`source.import_url`、`knowledge.search`。
- **本地存储 `<IB_HOME>`**（[`state_db.py`](packages/cli/interviewbuddy_cli/state_db.py)）：`config.toml`（严禁存密钥）、`device.yaml`（仓库别名、信任主机、任务审批策略、`allow_excerpts`、预登记测试命令）、`device.sqlite`（WAL 任务镜像与分析检查点）、系统钥匙串（或 `0600` `.credentials`）、`repos/`、`index/<repo>@<sha>.sqlite`、`library-index/`、`profile/`。
- **BYOK 三路模型路由**（[`byok_handoff.py`](server/app/domains/devices/byok_handoff.py) & [`byok_sync.py`](packages/cli/interviewbuddy_cli/byok_sync.py)）：默认方案 C（云端加密同步给设备，设备直连模型不经云端）、方案 A（CLI 本地钥匙串覆写优先级更高）、方案 B（云端中转兜底，限 1 仓库/日/人）。

### 7.3 `packages/codekit` 与 `packages/extension`
- **`packages/codekit/`**：唯一源码索引与沙箱实现。构建**三层代码知识**：① 源码浅克隆（`git_fetch.py` 禁 `file://`/`ext::` 与 LFS smudge）；② 结构索引 `RepoStructuralIndex`（SQLite FTS5 BM25 + 符号/调用图）；③ `ArtifactSemanticIndex`（**只对分析产物做向量化，不对全量源码切块嵌入**，5 GB LRU 淘汰）。只读执行严格限定 `{git, rg}` 白名单子命令（[`exec_readonly.py`](packages/codekit/codekit/exec_readonly.py)），动态运行走无网只读 `DockerSandbox` / `DockerWarmPool`（[`sandbox.py`](packages/codekit/codekit/sandbox.py)），最终输出遵循 [`docs/schemas/project-card.v1.json`](docs/schemas/project-card.v1.json)（≤ 256 KB，默认关闭代码摘录）的脱敏卡片。服务端仅通过 `EphemeralUploadProvider` 在内存中扫描无设备纯网页用户上传的小型归档，**永不持久化克隆仓库或运行 Docker**。
- **`packages/extension/`**：Chrome/Edge MV3 扩展，仅在用户触发或指定 `capture_id` 下按需申请 `optional_host_permissions`，提取登录墙网页正文后经 `/api/v1/captures`（`capture:write` 令牌）入库。

### 7.4 存储分工、配额与对象存储（[ADR 0018](docs/adr/0018-storage-split-quotas-and-object-store.md)）
- **PostgreSQL 16（结构化事实源）**：启用 `halfvec(512)` / `halfvec(1024)`（[`20261210_halfvec_and_podcast_object_store.sql`](server/migrations/20261210_halfvec_and_podcast_object_store.sql)）；云端按 6 大类目核算 **300 MB/工作区配额**（[`storage_quota.py`](server/app/platform/runtime/storage_quota.py)），超限返回 `413 STORAGE_QUOTA_EXCEEDED` 并提供删大文件、转本地资料集合或归档旧会话（保留摘要与长期记忆）指引。
- **`ObjectStore`（[`object_store.py`](server/app/platform/storage/object_store.py)）**：播客音频迁出 PG `BYTEA`，T1 使用纯 `httpx` HMAC-SHA1 阿里云 `OssObjectStore`（遵循 ADR 0003 无官方 SDK），T2 使用带 `.meta.json` 边车的 `LocalDiskObjectStore`；统一 **30 天 TTL**，过期返回 `410 PODCAST_AUDIO_EXPIRED` 并支持分段并发首段即播的流式重生成。
- **全站日熔断（[`spend_fuse.py`](server/app/platform/runtime/spend_fuse.py)）**：云端默认 `¥40/日`（UTC+8 统计 `private_model_calls`），触发后自动将 RAG 降级为 `bm25_only` 并拦截 TTS、`web_search` 与 Plan B 中转。

---

## 8. 确定性评测核与验证门禁

- **考试与评分流水线**：[`server/app/ai/eval/rubric_contract.py`](server/app/ai/eval/rubric_contract.py) + [`rubric_judge.py`](server/app/ai/eval/rubric_judge.py)（`judge-v2`）+ [`server/app/domains/assessment/worker/executor.py`](server/app/domains/assessment/worker/executor.py)（`pg_advisory_xact_lock` + `AssessmentStepOutbox` + D9 原答 `[start, end)` 引用切片验真 + `Decimal` 精确加权）。关键错误触发预设封顶，任何引用或结构违规一律 fail-closed。
- **全量回归命令**：
  - 后端隔离测试：`cd server && python run_isolated_tests.py tests -q --tb=short`
  - 架构边界测试：`cd server && python run_isolated_tests.py tests/test_architecture_boundaries.py -q`
  - CLI & `codekit` 单测：`cd packages/codekit && python -m pytest -q`；`cd packages/cli && python -m pytest -q`
  - 前端门禁：`cd web && npm test && npm run typecheck && npm run build`
  - 浏览器插件测试：`cd packages/extension && npm test`
  - 公开基准聚合与确定性探针：`cd server && python scripts/run_public_benchmarks.py`
  - CI 门禁自检：`python .github/workflows/tests/test_ci_gate.py`
