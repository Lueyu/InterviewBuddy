# InterviewBuddy 架构与模块说明

> [架构决策索引](docs/adr/README.md) 覆盖 0001–0022。[已知短板](KNOWN_ISSUES.md) 记录尚待验证的事项。

InterviewBuddy 帮助 AI 工程师用独立作答定位失分点，再通过新题检查学习效果。聊天和口述练习用于学习，正式评分需要独立的作答和评分证据。当前可新建 AI 工程练习，其他行业保留历史资料与契约。产品开放范围以 [ADR 0020](docs/adr/0020-ai-engineering-product-boundary.md) 为准。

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

## 3. 能力插件、行业包与个人技能

| 层级 | 形态与信任级别 | 能力范围 | 校验与装配 |
|---|---|---|---|
| **Tier A 一方能力插件** | 仓内 Python `CapabilityPlugin`（9 个） | 注册 Setting、Resource、Workflow、Visual、Builtin Skill 与 CodeSourceBridge | `entrypoints/capability_plugins.py` 显式列表启动装配 |
| **Tier B Domain Pack** | `packs/<id>/` 纯 JSON + Markdown，**零可执行代码** | 裁剪 `allowed_tools` / `workflows` / `ui_capabilities`、定义 `tracks` / `competencies` / `rubrics` / `grill_trees` / `starter_bank` / `skills/*.md` / `twin_coaching` | [`server/app/ai/packs/schema.py`](server/app/ai/packs/schema.py) Pydantic v2（`extra="forbid"`）+ [`loader.py`](server/app/ai/packs/loader.py) 扩展名/符号链接/密钥扫描，通过 `/api/v1/packs` 暴露 |
| **工作区创作** | 已有 `AuthoredStore` 资产 | 保留个人技能、历史读取与回滚。禁止自由创建或更新完整行业包 | [校验与审批](server/app/domains/authoring/validators.py) |

Tier-C 本地动态执行已冻结。已有插件清单可读，服务端和本地均应拒绝执行。
---

## 4. 数字分身、语音模拟面与考后复盘（M1 / M2 / M3）

- **M1 懂我**：
  - **15 分钟冷启动 & 全息底牌卡**：[`intake_workflow.py`](server/app/domains/project/intake_workflow.py)（`/api/v1/twin/cold-start`）与 [`profile_card.py`](server/app/domains/learning/profile_card.py) 生成 ≤ 1,200 Token 的四板块底牌卡（求职靶心 / 项目底牌 / 真实战力 / 盯防病灶），于会话创建时冻结进前缀。
  - **「分身眼中的你」与事实纠偏**：[`web/src/interview/settings/TwinProfile.tsx`](web/src/interview/settings/TwinProfile.tsx)（路由 `/settings/twin`）调用 `/api/v1/twin/profile` 与 `/api/v1/twin/facts/correct`，标注每条记忆 provenance（`repository_observation` / `user_statement` / `inferred`），支持 `T1` 撤销式纠正。
  - **双态教练与改口重练**：[`coach_contract.py`](server/app/domains/study/coach_contract.py) 区分「原理请教（附带项目局限与追问防线）」与「演练作答（渲染 `coach_retake_card` 与 90 秒嘴替稿）」。「遮住重说」（`/api/v1/twin/retake`）强制标记 `ASSISTED` 且永不写入 `SkillState`。
  - **表达病灶与双轨 `agent.md`**：[`delivery_habits.py`](server/app/domains/learning/delivery_habits.py) 按「有机会场次（`applies_to`）」驱动 `ObservedOnce → PinnedActive → MasteredRetired` 状态机；[`agent_md_sections.py`](server/app/domains/learning/agent_md_sections.py) 维护固定上限（每区 ≤ 8 条、总 ≤ 600 字）的「对内讲解风格」与「对外考场标尺」。
  - **知识关联**：`knowledge_links` 表存储跨实体证据边（`evidences`、`contradicts`、`asked_in` 等），并在 [`server/app/ai/rag/pipeline.py`](server/app/ai/rag/pipeline.py) 中进行一跳扩展。
- **M2 语音模拟面**：
  - 手机点击开始和结束录音，默认先核对转写。[通话界面](web/src/interview/voice/VoiceCallPod.tsx) 按工作区能力显示录音和朗读。没有转写或播放条件时，用户可以键入答案、阅读字幕。浏览器只维护一个播放器。
  - 聊天和考试共用 [口述会话](server/app/domains/study/voice_session.py)。服务器保存题序、时间、草稿修订和回执。追问由模型基于本轮文字生成。缺少可用模型时明确标记 `degraded_no_llm`，仍可按题单练习。
  - [ADR 0021](docs/adr/0021-voice-practice-turns.md) 将口述练习与正式成绩分开。确认转写只确认文字，不产生正式分数、掌握度、JD 覆盖率或自动复测。
- **M3 考后复盘**：
  - [复盘流程](server/app/domains/project/debrief_workflow.py) 保留原始问答。审计和分身话术需要有效模型结果与真实材料。无结果时不补写结论，进入正式题库仍需审批。详见 [ADR 0022](docs/adr/0022-accepted-grounded-debrief-generation.md)。

---

## 5. 作者层（AuthoredStore）与记忆整理（Memory Dreaming）

- **AuthoredStore 双后端适配器**（[`server/app/platform/workspace/authored_store.py`](server/app/platform/workspace/authored_store.py)）：
  - **T1 云端**：`DbDocumentStore`（PostgreSQL `authored_documents` 表），本地可通过 `interviewbuddy profile pull / push`（[`profile_sync.py`](packages/cli/interviewbuddy_cli/profile_sync.py)）经 `/api/v1/authored` 与 `/api/v1/authored/{doc_path:path}`（[`server/app/api/v1/devices.py`](server/app/api/v1/devices.py)）拉取到本地 `<IB_HOME>/profile/` 编辑并携带 `base_version` 乐观并发推回（其中 `profile_doc` 进入 `PolicyEngine` T2 审批，`skills/*` 与 `packs/*` 必须在 Web 聊天创作流审批）。
  - **T2 自托管**：`LocalFileStore` 直接以工作区 `profile/` 文件为事实源，按 `mtime` 零依赖热加载并在校验失败时保留上一份合法缓存；**所有通道严禁写入原始密钥**（`ensure_no_authored_secrets`）。
- **记忆整理**
  - 云端和自托管均关闭自动整理。历史偏好不能恢复定时扫描，后台不主动生成次日材料。
  - 仍可查看历史报告、手动纠错，以及显式调用 `/api/v1/memory/dream/run`。手动流程沿用模型权限、预算和审批约束。

---

## 6. MCP 只读访问

[MCP 入口](server/app/ai/harness/mcp/) 复用注册表，实际权限由只读策略限制。
- **双传输**：本地 `stdio`（[`server/app/entrypoints/mcp_stdio.py`](server/app/entrypoints/mcp_stdio.py)）与远程 Streamable HTTP `/mcp`（[`server/app/api/v1/mcp_http.py`](server/app/api/v1/mcp_http.py)）。
- 只开放 `mcp:read`。旧令牌的 `propose`、`coach` 授权不能继续触发写入或模型调用。
- 资源读取继续按工作区、字段和脱敏规则过滤。注册表中有实现，不代表 MCP 客户端可调用。
- 外部客户端不能代批高风险操作，也不能直接写入成绩或能力画像。

---

## 7. 部署、设备执行、源码与存储

### 7.1 `DEPLOYMENT_PROFILE` 与 `APP_SECURITY_PROFILE`
仅在 [`server/app/platform/runtime/`](server/app/platform/runtime/) 内读取拓扑配置（详见 [ADR 0013](docs/adr/0013-two-topologies-codekit-and-device-tasks.md)），业务与 API 层严格禁止环境双模分叉：
- `DEPLOYMENT_PROFILE` 提供默认配置。云端默认使用 OSS、300 MB 内容配额和每日 40 元平台消费上限。自托管默认使用本地磁盘，不设置这两个上限。部分配置仍保留早期字段，自动记忆整理按 ADR 0020 关闭。
- **`APP_SECURITY_PROFILE=oss_local | hardened`**：`cloud` 强制锁定 `hardened`；`self_hosted` 默认 `oss_local`（允许空 `recovery_control` 表在回环自托管首次启动时幂等自动建档，**但绝不覆盖已有的 `RESTORE` 隔离态或显式 `--hardened` 门禁**）。

### 7.2 单进程实时请求与可恢复任务

完整应用只运行一个 API 进程。用户本机通过 `interviewbuddy daemon start` 发起出站连接。内存连接按工作区和设备选择，最近心跳仅供展示。读码和即时运行代码须有实时连接，服务重启或断线后由设备重连。飞行中的请求没有完整回执时，结果未知，调用方不得自动改成离线任务。多进程部署需要先提供跨进程路由。

只有显式提交或批准的延迟任务才写入 PostgreSQL。事务提交后由 WSS 唤醒设备，重连时也会检查积压任务。设备以 `GET /api/v1/devices/tasks/next?wait=0` 非阻塞领取，正等待值已停用。任务有效期 24 小时，每次领取生成 10 分钟租约和递增版本。过期租约不能上报，沙箱任务在失联后不自动重跑。HTTP 202 表示排队，可通过返回的 `status_url` 查询。设备本地当前按次启动 Docker，不承诺预热。

- **9 类强类型任务**（[`server/app/domains/devices/task_kinds.py`](server/app/domains/devices/task_kinds.py)）：`project.scan`、`project.refresh_card`、`project.deep_dive`、`project.git_digest`、`sandbox.verify_code`、`sandbox.run_repo_tests`、`profile.pull`、`source.import_url`、`knowledge.search`。
- **本地存储 `<IB_HOME>`**（[`state_db.py`](packages/cli/interviewbuddy_cli/state_db.py)）：`config.toml`（严禁存密钥）、`device.yaml`（仓库别名、信任主机、任务审批策略、`allow_excerpts`、预登记测试命令）、`device.sqlite`（WAL 任务镜像与分析检查点）、系统钥匙串（或 `0600` `.credentials`）、`repos/`、`index/<repo>@<sha>.sqlite`、`library-index/`、`profile/`。
- **BYOK 三路模型路由**（[`byok_handoff.py`](server/app/domains/devices/byok_handoff.py) & [`byok_sync.py`](packages/cli/interviewbuddy_cli/byok_sync.py)）：默认方案 C（云端加密同步给设备，设备直连模型不经云端）、方案 A（CLI 本地钥匙串覆写优先级更高）、方案 B（云端中转兜底，限 1 仓库/日/人）。

### 7.3 `packages/codekit` 与 `packages/extension`
- **`packages/codekit/`**：唯一源码索引与沙箱实现。构建**三层代码知识**：① 源码浅克隆（`git_fetch.py` 禁 `file://`/`ext::` 与 LFS smudge）；② 结构索引 `RepoStructuralIndex`（SQLite FTS5 BM25 + 符号/调用图）；③ `ArtifactSemanticIndex`（**只对分析产物做向量化，不对全量源码切块嵌入**，5 GB LRU 淘汰）。只读执行严格限定 `{git, rg}` 白名单子命令（[`exec_readonly.py`](packages/codekit/codekit/exec_readonly.py)），动态运行走无网只读 `DockerSandbox` / `DockerWarmPool`（[`sandbox.py`](packages/codekit/codekit/sandbox.py)），最终输出遵循 [`docs/schemas/project-card.v1.json`](docs/schemas/project-card.v1.json)（≤ 256 KB，默认关闭代码摘录）的脱敏卡片。服务端仅通过 `EphemeralUploadProvider` 在内存中扫描无设备纯网页用户上传的小型归档，**永不持久化克隆仓库或运行 Docker**。
- **设备和浏览器边界**。MV3 扩展暂停新设备配对，保留历史资料。仓库读取与片段传输需要本机授权。云端仅接收获准的项目材料。浏览器在独立 Worker 内试跑可信 Python 代码，单次最多 5 秒，隔离能力有限。正式评分不运行代码。

### 7.4 存储分工、配额与对象存储（[ADR 0018](docs/adr/0018-storage-split-quotas-and-object-store.md)）
- [PostgreSQL 配额](server/app/platform/runtime/storage_quota.py) 估算工作区内容字节，排除音频对象、索引及数据库自身开销。云端默认上限 300 MB。向量检索依赖部署环境已启用相应扩展。
- [播客存储](server/app/platform/storage/object_store.py) 使用 OSS 或本地磁盘。缺少必需配置时拒绝合成。30 天后旧对象不可读，实际物理回收还需验证存储服务的生命周期策略。
- [平台消费](server/app/platform/runtime/spend_fuse.py) 按北京时间统计。平台付费调用须有价格、预留和结算，账本不可读时拒绝新消费。转写和朗读只使用工作区凭据，自备密钥费用单列。供应商费用未知时不显示为免费。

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
