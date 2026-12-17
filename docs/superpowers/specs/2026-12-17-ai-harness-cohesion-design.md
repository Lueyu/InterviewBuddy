# AI Harness 高内聚、低耦合架构收口设计规约

- **日期**：2026-12-17
- **基准提交**：`origin/dev@e262c90`
- **工作分支**：`refactor/wave1-context-engine-cohesion`（Wave 1） / 后续独立分支 `refactor/wave2-turn-runtime-cohesion`（Wave 2）
- **决策来源**：基于真实代码库摸底与 Q1–Q7 架构决策树对齐结果

---

## 1. 问题诊断与重构目标

### 1.1 现状事实（`origin/dev@e262c90` 实测）
1. 项目已通过 `server/tests/test_architecture_boundaries.py` 强制落地四层单向 DAG（`platform ← ai ← domains ← entrypoints`）与单文件 `<= 550` 行红线，但 **Chat Agent 的核心运行时编排层** 仍滞留在业务域 `server/app/domains/study/chat/` 中（19 个文件、约 5,700 行、62 处跨层导入 `app.ai`）。
2. 其中 4 个核心编排文件已触及 550 行上限悬崖：`prompt_composer.py`（550L）、`otel_persistence.py`（548L）、`streaming.py`（547L）、`tool_fit.py`（546L），导致后续任何 Agent 能力演进都面临拆文件阻力与跨目录散弹式修改。
3. 静态依赖扫描确认：`prompt_composer.py`、`tool_fit.py`、`prompt_debug.py`（451L）、`otel_persistence.py`、`visual_dedup.py`（166L）、`orchestrator.py`（459L）均 **无直接数据库 ORM 查询**；`streaming.py` 与 `post_turn.py`（274L）也仅包含 1–3 个极薄的 JSONB / 租约读写点。超过 **3,200 行纯净的通用 Agent 内核逻辑** 仅因历史演进而停留在 `domains/study/chat/`。
4. 全仓扫描确认：`run_bounded_react_loop`、`ToolsetComposer`、`fit_c2_messages`、`compact_session_memory_epoch*` 在 `domains/` 中**仅由 `study/chat/` 调用**；其余业务域（`project` / `learning` / `bank` / `assessment` / `podcast`）仅作为普通业务消费者调用 `app.ai.llm` 或 `app.ai.rag`。
5. 在 `app/ai/` 内部，单会话上下文与 Epoch 压缩原语（`ai/memory/short_term/` 4 个文件）与会话上下文工具（`ai/harness/context/` 4 个文件）物理割裂，缺乏统一门面。

### 1.2 重构目标与非目标
- **核心目标**：
  1. **高内聚**：按生命周期将 Agent 内核清晰收敛进 `app/ai/` 三大板块——`ai/memory/`（跨会话长期记忆）、`ai/harness/context/`（单会话 4-Zone 上下文引擎与 Epoch 压缩）、`ai/harness/runtime/`（单回合流式执行、ReAct 调度与 OTel 轨迹记录）。
  2. **低耦合**：采用 Ports & Adapters（依赖倒置），`app/ai/harness/{context,runtime}` 严禁导入 `app.models.*` 或 `app.db`，只接受纯数据快照与极薄 `Protocol` 端口；`domains/study/chat/` 瘦身为纯粹的 Study 业务实体加载器、DB 端口适配器与 SSE 通道胶水。
  3. **零行为回归**：纯架构重构（不夹带功能变更、不改动压缩阈值或提示词文案），保留 `domains/study/chat/__init__.py` 既有导出契约作为薄转发壳，使存量 3,004+ 后端测试与 6/6 Slice-1 L1 契约测试原封不动充当回归护盾。
  4. **防退化固化**：将“零 ORM 依赖”与“禁止 `domains/` 绕过 `ai/harness` 门面”写入 `test_architecture_boundaries.py` AST 静态门禁，由 CI 永久兜底。
- **明确非目标（防过度工程）**：
  - 不迁移 `domains/project`、`assessment`、`podcast`、`authoring` 等普通业务域的专属 Prompt 与流程（它们不属于通用 Agent Runtime）。
  - 不顺手混改功能逻辑（如按模型档位动态切换压缩水位等留待独立小 PR）。
  - 不引入外部 DI 容器或重型 Agent 框架，全部使用 Python 原生 `Protocol` + `dataclass` 实现。
  - 不在本轮重构 `ai/harness/context/auto_recall.py` 的长期记忆表查询（显式纳入单文件 allowlist，留待 Slice 2 长期记忆专题统一治理）。

---

## 2. 目标架构与生命周期分层

### 2.1 `server/app/ai/` 目标目录结构

```text
server/app/ai/
├── llm/                          # 模型底座、协议适配、流式清洗、账单与 Prompt 注册表（不变）
├── rag/                          # 知识库混合检索与精排子系统（不变）
├── memory/                       # 跨会话长期记忆（3-Tier Long-Term + Conflict/NLI + Dreaming）
│   ├── long_term/                # （不变）
│   └── short_term/               # ★ 退化为薄 deprecated 兼容 re-export 壳（防存量测试破坏）
├── packs/ · eval/ · rsi/ · telemetry/  # （不变）
└── harness/                      # ★ Agent 通用运行时内核（零 Study ORM、零 _pkg() 魔法）
    ├── contracts/
    │   ├── specs.py              # 既有能力包、策略与工具规格（不变）
    │   └── ports.py              # ★ 新建：纯 Protocol 端口与数据契约（零 ORM 依赖）
    ├── context/                  # ★ Wave 1：单会话上下文引擎（唯一改上下文/缓存/压缩的入口）
    │   ├── __init__.py           # 显式 __all__ 统一门面
    │   ├── assembler.py          # 4-Zone 上下文装配主编排（≤ 380L，原 prompt_composer 纯逻辑）
    │   ├── tool_gating.py        # 工具门控、技能索引与回合画像（≤ 220L，原 prompt_composer/tool_fit 拆分）
    │   ├── tool_fit.py           # 常量工具集适配、Token 预算裁剪与装配快照（≤ 380L，原 tool_fit）
    │   ├── post_turn.py          # 回答后异步编排（信号量 + Epoch 压缩 + 记忆沉淀，通过 Port 写回）
    │   ├── debug_snapshot.py     # Prompt Debug 脱敏与字节裁剪快照（≤ 440L，原 prompt_debug）
    │   ├── compaction/           # ★ 物理归拢原 memory/short_term/ 4 个核心模块
    │   │   ├── __init__.py       # 显式 __all__
    │   │   ├── checkpoints.py    # EpochCompactionResult + 分支隔离 + 单调并发守卫（398L）
    │   │   ├── pinned_facts.py   # 结构化关键事实模型与提取（335L）
    │   │   ├── rolling_summary.py# 增量滚动摘要（260L）
    │   │   └── shrink_refit.py   # 4-Zone 冻结重排与溢窗重压缩（180L）
    │   ├── masking.py            # ReAct 8K 批量观察屏蔽 + load_skill 免折叠（保留）
    │   ├── token_counter.py      # Token 计数器（保留）
    │   ├── untrusted_envelope.py # 强制键序规范化 JSON 信封（保留）
    │   └── auto_recall.py        # 中途核心记忆直通（保留，单文件 ORM allowlist 留待 Slice 2）
    ├── runtime/                  # ★ Wave 2：单回合执行、流式与轨迹持久化引擎
    │   ├── __init__.py           # 显式 __all__ 统一门面
    │   ├── turn_runner.py        # 主回合编排与溢窗重试（≤ 420L，原 orchestrator）
    │   ├── stream_runner.py      # 流式单次调用、DSML 清洗与遥测记录（≤ 340L，原 streaming 拆分）
    │   ├── react_executor.py     # Bounded ReAct 执行桥接与取消租约检测（≤ 240L，原 streaming 拆分）
    │   ├── visual_blocks.py      # 视觉块去重、排序与兜底正文恢复（166L，原 visual_dedup）
    │   ├── trace_recorder.py     # OTel Trace 生命周期与轨迹落盘（≤ 350L，原 otel_persistence 拆分）
    │   └── trace_span_builders.py# RAG 4D Lineage 与 Battle Span 构建器（≤ 220L，原 otel_persistence 拆分）
    └── loop/ · routing/ · tools/ · policy/ · workflow/ · subagents/ · registry/ · mcp/
```

### 2.2 `server/app/domains/study/chat/` 瘦身后职责

重构完成后，`domains/study/chat/` 从 5,700 行“胖运行时”收敛为清晰的 **Study 业务适配层**：
- **保留的核心业务模块**：
  - `service.py`：对外服务入口、执行槽准入、SSE 快照/流接口、在线诊断与评估触发。
  - `channels.py`：`StudySession`/`StudyMessage` 单查询分支历史回溯（`branch_history`）与内存 SSE 通道（`_StreamChannel`）。
  - `generation_lifecycle.py` & `capacity.py`：Study 消息生成租约心跳与并发准入。
  - `turn_loader.py`、`turn_sources.py`、`turn_memory.py`、`turn_model_config.py`：加载 Study 业务实体（题库、笔记、项目、卡片、模拟面试、工作区模型注册表）。
  - `nl_context_resolver.py` & `grill_turn.py`：Study 自然语言项目匹配与追问技能状态。
- **新建极薄端口适配器**：
  - `ports.py`（~130L）：实现 `app.ai.harness.contracts.ports` 定义的 `Protocol`，把 `StudySession.context` JSONB 写回、`StudyMessage.coach` 写回、租约活性检查、`_publish_live` 推送与 `AgentAdapter` 工厂注入集中在一个小文件里。
- **既有文件名保留为 15–45 行薄兼容转发壳**（遵循 Q6-A）：
  - `prompt_composer.py`、`tool_fit.py`、`prompt_debug.py`、`post_turn.py`（Wave 1）
  - `orchestrator.py`、`streaming.py`、`visual_dedup.py`、`otel_persistence.py`（Wave 2）
  - `__init__.py` 保持既有 `__all__` 与导出名 100% 不变；薄转发壳把 `_pkg()` 上的测试 monkeypatch（如 `AgentAdapter`、`SessionLocal`）显式包装成端口对象传给 `app.ai.harness`，彻底杜绝 `app/ai/` 内部出现 `_pkg()` 耦合。

---

## 3. 核心端口契约设计（`app/ai/harness/contracts/ports.py`）

`ports.py` 仅依赖 Python 标准库（`typing.Protocol`, `dataclasses`, `collections.abc`）与 `app.ai` 内部类型，**严禁导入 `app.models`、`app.db` 或 `app.domains`**。

### 3.1 Wave 1 端口：`SessionContextStorePort`
封装 `post_turn.py` 的全部 4 个持久化交互，消除 `ai/harness/context/post_turn.py` 对 `StudySession` / `StudyMessage` ORM 的依赖：

```python
@runtime_checkable
class SessionContextStorePort(Protocol):
    async def persist_prefix_pins(
        self,
        *,
        session_id: int,
        pins: dict[str, Any],
    ) -> None:
        """原子合并首轮冻结前缀快照（pinned_core_memories / pinned_skill_index 等）到会话上下文。"""

    async def load_session_context(self, *, session_id: int) -> dict[str, Any]:
        """读取最新会话上下文字典（用于压缩前单调检查与分支合并）。"""

    async def save_epoch_checkpoint(
        self,
        *,
        session_id: int,
        merged_context: dict[str, Any],
    ) -> None:
        """在 150ms 锁超时保护下持久化合并后的 context_checkpoints 与兼容字段。"""

    async def persist_memory_writes(
        self,
        *,
        message_id: int,
        memory_writes: list[dict[str, Any]],
        session_id: int,
        workspace_id: str,
        user_id: int | None,
    ) -> None:
        """把长期记忆自动沉淀回执写回消息元数据，供前端气泡与复盘展示。"""

    async def run_long_term_consolidation(
        self,
        *,
        turn: dict[str, Any],
        message_id: int,
        assistant_text: str,
        llm_cfg: dict[str, Any],
    ) -> list[dict[str, Any]]:
        """在独立短生命周期 DB 会话中执行长期记忆冲突分类与三层沉淀。"""
```

### 3.2 Wave 2 端口：`TurnRuntimePorts` 与 `TraceSinkPort`
封装 `orchestrator.py`、`streaming.py` 与 `otel_persistence.py` 所需的全部外部依赖（零 `_pkg()`、零 `SessionLocal` 直连）：

```python
@runtime_checkable
class TurnRuntimePorts(Protocol):
    def create_llm_adapter(self) -> Any:
        """构造主 LLM 适配器实例（兼容单测 monkeypatch AgentAdapter）。"""

    async def resolve_llm_config(self, turn: dict[str, Any], deadline: float) -> dict[str, Any]:
        """解析当前工作区与回合的有效模型配置。"""

    async def resolve_runtime_prefs(self, settings: Any) -> dict[str, Any]:
        """解析当前回合的超时、流式与重试偏好。"""

    async def is_turn_lease_active(self, *, message_id: int, attempt: int) -> bool:
        """检查当前生成租约是否仍有效（用于流式与 ReAct 步间取消判定）。"""

    def publish_live_snapshot(self, message_id: int, snapshot: dict[str, Any]) -> None:
        """推送实时流式进度快照到外层 SSE 通道。"""

    def has_active_stream(self, message_id: int) -> bool:
        """判断当前是否存在活跃订阅者。"""

    def stream_poll_interval(self) -> float:
        """返回流式节流推送间隔秒数。"""

    def build_tool_session_factory(self) -> Any:
        """为 ReAct 工具执行提供按需异步 DB session 工厂（仅透传给 AgentToolContext）。"""

    def make_cancel_check(self, *, message_id: int, attempt: int) -> Callable[[], Awaitable[bool]]:
        """返回 ReAct 循环步间取消检查回调。"""


@runtime_checkable
class TraceSinkPort(Protocol):
    def open_session(self) -> AbstractAsyncContextManager[Any]:
        """打开用于持久化 OTel Trace / Trajectory 的短生命周期异步会话。"""
```

---

## 4. 两波独立垂直切片交付方案

### Wave 1：Context Engine & Post-Turn 统一收口（独立 PR 1）
- **分支**：`refactor/wave1-context-engine-cohesion`
- **新增 / 迁移文件**：
  1. 新建 `server/app/ai/harness/contracts/ports.py`（`SessionContextStorePort` 等纯协议）并导出至 `contracts/__init__.py`。
  2. 物理迁移 `ai/memory/short_term/{checkpoints,pinned_facts,rolling_summary,shrink_refit}.py` → `ai/harness/context/compaction/`，配齐 `compaction/__init__.py`（带 docstring 与显式 `__all__`）。
  3. 仅保留 `ai/memory/short_term/__init__.py`（薄 deprecated re-export 兼容壳，兼容存量测试包级导入），同步更新 `prompt_catalog.py` 与全仓唯一子模块引用 `prompt_catalog_wave6.py` 指向新路径 `app.ai.harness.context.compaction`，并删除旧的 4 个实现文件避免双份代码漂移。
  4. 将 `domains/study/chat/prompt_composer.py`（550L）拆分为 `ai/harness/context/assembler.py` + `ai/harness/context/tool_gating.py`；原文件收缩为 ≤ 45L 薄转发壳。
  5. 将 `domains/study/chat/tool_fit.py`（546L）迁入 `ai/harness/context/tool_fit.py`；原文件收缩为 ≤ 35L 薄转发壳。
  6. 将 `domains/study/chat/prompt_debug.py`（451L）迁入 `ai/harness/context/debug_snapshot.py`；原文件收缩为 ≤ 25L 薄转发壳。
  7. 将 `domains/study/chat/post_turn.py`（274L）的纯异步编排迁入 `ai/harness/context/post_turn.py`（依赖 `SessionContextStorePort`），新建 `domains/study/chat/ports.py` 实现 `StudySessionContextStore`，原 `post_turn.py` 收缩为 ≤ 45L 薄转发壳。
  8. 完善 `ai/harness/context/__init__.py` 统一门面（导出 `compose_context_request`、`resolve_turn_tool_gating`、`fit_candidate_with_tools`、`build_prompt_debug_payload`、`run_post_turn_lifecycle` 及 `compaction` 原语）；清理 `domains/study/chat/{service,channels}.py` 对 `app.ai.memory.short_term` 的直接导入，全部改走 `app.ai.harness.context` 门面。
  9. **Wave 1 静态门禁**（写入 `server/tests/test_architecture_boundaries.py`）：
     - `test_harness_context_has_no_orm_or_db_imports`：`app/ai/harness/context/**`（显式豁免 `auto_recall.py`）与 `app/ai/harness/contracts/ports.py` 严禁导入 `app.models.*` 或 `app.db`。
     - `test_domains_use_harness_context_facade`：`app/domains/**` 严禁直接导入 `app.ai.memory.short_term` 或 `app.ai.harness.tools.toolset`（统一经 `app.ai.harness.context` 门面）。
     - 新增纯内存契约单测 `server/tests/test_harness_context_ports.py`：不启任何 ORM / `StudySession` 表，使用内存 Fake `SessionContextStorePort` 端到端验证 `compose_context_request` 与 `run_post_turn_lifecycle` 的 4-Zone 装配与异步检查点写回。

### Wave 2：Turn / Stream Runtime & OTel 轨迹收口（独立 PR 2，Wave 1 合入 `dev` 且 CI 全绿后启动）
- **分支**：从合入 Wave 1 后的最新 `origin/dev` 切出 `refactor/wave2-turn-runtime-cohesion`
- **新增 / 迁移文件**：
  1. 在 `domains/study/chat/ports.py` 补齐 `StudyTurnRuntimePorts` 与 `StudyTraceSinkPort`。
  2. 新建 `server/app/ai/harness/runtime/` 子包（带 docstring 与显式 `__all__`）：
     - `turn_runner.py`（原 `orchestrator.py`，去除全部 `_pkg()`，改由 `TurnRuntimePorts` 注入）
     - `stream_runner.py` + `react_executor.py`（拆分原 `streaming.py` 547L，均 ≤ 340L）
     - `visual_blocks.py`（原 `visual_dedup.py`）
     - `trace_recorder.py` + `trace_span_builders.py`（拆分原 `otel_persistence.py` 548L，均 ≤ 350L）
  3. 原 `domains/study/chat/{orchestrator,streaming,visual_dedup,otel_persistence}.py` 全部收缩为 20–40L 薄兼容转发壳。
  4. **Wave 2 静态门禁升级**（更新 `server/tests/test_architecture_boundaries.py`）：
     - 将零 ORM 门禁扩展至 `app/ai/harness/runtime/**`（**0 豁免**）。
     - 将门面门禁扩展为禁止 `app/domains/**` 直接导入 `app.ai.harness.loop.react`（统一走 `app.ai.harness.runtime` 门面）。
     - 新增纯内存单测 `server/tests/test_harness_runtime_ports.py`：使用内存 Fake `TurnRuntimePorts` 验证 `run_turn` 的流式输出、溢窗重试与租约取消，无需数据库。

---

## 5. 风险控制与验收标准

| 风险点 | 缓解措施 | 客观验收标准 |
|---|---|---|
| 存量测试 `monkeypatch.setattr("app.domains.study.chat.AgentAdapter", ...)` 失效 | Q6-A 薄转发壳在调用入口处读取 `_pkg()` 属性并经 `Ports` 显式注入 `ai/harness` | GitHub Actions 全量隔离 pytest（3,004+ 用例）`0 failed` |
| 循环导入（`ai/harness/context` ↔ `ai/harness/tools` ↔ `ai/memory/long_term`） | 严格单向依赖：`contracts` ← `compaction` ← `context` ← `runtime`；`post_turn.py` 通过 Port 回调长期记忆 | `test_architecture_boundaries.py` 全绿 + 导入无循环异常 |
| 4-Zone Prefix Cache 字节指纹或异步压缩行为意外漂移 | 严格零行为变更重构，一字不改提示词、排序与压缩参数 | `test_slice1_context_cache_contracts.py` `6/6` + `test_c2_d6_context_memory.py` + `test_c3_prefix_and_grading_cache.py` + `test_prompt_registry.py` 全绿 |
| 拆分后个别文件仍超 550 行或漏 `__all__` / docstring | 每个新模块目标控制在 ≤ 440 行；所有新建子包配齐 `__init__.py` docstring 与 `__all__` | `test_managed_files_respect_line_ceiling` 与 `test_subpackage_init_has_docstring_and_all` 全绿 |

### 量化成功指标（Wave 1 + Wave 2 全部合入后）
- `domains/study/chat/` 生产实现体量减少 **> 3,000 行**，原有 4 个 546–550L 临爆文件全部降至 **≤ 440 行**；
- `domains/study/chat/` 对 `app.ai` 内部子实现的散乱导入从 62 处收敛为**仅依赖 `app.ai.harness.{context,runtime,contracts}` 及 `app.ai.llm/telemetry` 门面**；
- 新增 2 条永久 CI 静态门禁（零 ORM + 门面封装）与 2 套零 DB 内存端口单测，彻底杜绝后续代码腐化回流。
