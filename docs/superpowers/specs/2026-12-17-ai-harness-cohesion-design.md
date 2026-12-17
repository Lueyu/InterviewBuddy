# AI Harness 高内聚、低耦合架构收口设计规约（v2 · 8+2 标准同构版）

- **日期**：2026-12-17
- **基准提交**：`origin/dev@e262c90`
- **工作分支**：`refactor/wave1-context-engine-cohesion`（Wave 1） / 后续独立分支 `refactor/wave2-loop-runtime-cohesion`（Wave 2）
- **决策来源**：真实代码库摸底 + Q1–Q9 架构决策树收敛（对齐业界 8 核心子系统 + 2 横切模块模型）

---

## 1. 问题诊断与重构目标

### 1.1 现状事实（`origin/dev@e262c90` 实测）
1. 现有四层单向 DAG（`platform ← ai ← domains ← entrypoints`）与单文件 `<= 550` 行门禁已由 `server/tests/test_architecture_boundaries.py` 强制守护，但 **Chat Agent 的核心执行闭环与上下文装配** 仍滞留在业务域 `server/app/domains/study/chat/`（19 个文件、约 5,700 行、62 处跨层导入 `app.ai`）。
2. 其中 4 个核心编排文件已顶到 550 行红线：`prompt_composer.py`（550L）、`otel_persistence.py`（548L）、`streaming.py`（547L）、`tool_fit.py`（546L）。
3. 静态扫描证实：`prompt_composer.py`、`tool_fit.py`、`prompt_debug.py`（451L）、`otel_persistence.py`、`visual_dedup.py`（166L）、`orchestrator.py`（459L）均 **无直接 ORM 查询**；`streaming.py` 与 `post_turn.py`（274L）仅含 1–3 个极薄的租约/JSONB 读写点。超过 **3,200 行通用 Agent 内核代码** 仅因历史演进堆在业务域。
4. 全仓扫描证实：`run_bounded_react_loop`、`ToolsetComposer`、`fit_c2_messages`、`compact_session_memory_epoch*` 在 `domains/` 中**仅由 `study/chat/` 调用**；其余业务域（`project`/`learning`/`bank`/`assessment`/`podcast`）仅作为普通消费者调用 `app.ai.llm` 或 `app.ai.rag`。
5. 终止、HITL 暂停、上下文溢窗重压重试与租约取消逻辑隐式散落在 `orchestrator.py`、`streaming.py`、`budget_guard.py`、`capacity.py` 四个文件中，缺乏单一显式终止契约。

### 1.2 重构目标与非目标
- **核心目标**：
  1. **与业界 8+2 Agent 架构 1:1 同构、零多余分层**：不新造与 `loop/` 重叠的 `runtime/`，不腰斩 `memory/short_term/` 制造兼容壳债务；按单一职责归位至 `ai/harness/context/`（上下文装配）、`ai/memory/`（完整记忆系统 + post_turn 生命周期）、`ai/harness/loop/`（核心执行闭环 + 显式终止/回退契约）、`ai/harness/tools/`（含视觉块后处理）与 `ai/telemetry/`（OTel Span 与 Trace 落盘）。
  2. **严格低耦合（Ports & Adapters + 零循环依赖）**：`ai/harness/{context,loop,contracts,tools}`、`ai/memory/post_turn.py` 与 `ai/telemetry/chat_trace.py` 严禁直接导入 Study ORM 表（`app.models.*` / `app.db`），统一通过纯 `Protocol` 端口注入；`server/app/ai/` 内部保持严格单向无环 DAG。
  3. **严格零行为回归**：纯架构重构（不混入功能/阈值变更），保留 `domains/study/chat/` 既有模块名作为 15–45 行薄兼容转发壳，使 3,004+ 存量后端测试（含 `_pkg()` monkeypatch）与 6/6 Slice-1 L1 契约测试零修改充当回归护盾。
  4. **CI 永久防退化**：在 `test_architecture_boundaries.py` 写入 AST 静态门禁（零 ORM + 门面封装），防止 Agent 逻辑再次回流业务层。
- **明确非目标**：
  - 不迁移 `domains/project`、`assessment`、`podcast`、`authoring` 等业务专属 Prompt 与流程。
  - 不顺手改压缩阈值、Prompt 模板或新增模型分档功能（留待独立小 PR）。
  - 不引入外部 DI 框架，全部使用 Python 标准 `Protocol` + `dataclass`。
  - 不在本轮改动 `ai/harness/context/auto_recall.py` 的长期记忆表查询（单文件 allowlist 留待 Slice 2 长期记忆专题统一治理）。

---

## 2. 业界 8+2 同构架构与内部无环 DAG

### 2.1 `server/app/ai/` 目标目录映射（零重复目录、零兼容壳债务）

```text
server/app/ai/
├── llm/                          # [底座] 模型协议、流式清洗、结构化输出、计费预算、Prompt 注册表
├── rag/                          # [横切 · 知识库] 混合检索 + 精排 + 4D 血缘
├── packs/                        # [横切 · 角色与技能配置] 行业能力包契约与加载器
├── eval/ · rsi/                  # [6. 反馈与评估] 异构 Rubric 裁判 + 在线自进化飞轮
├── telemetry/                    # [8. 可观测与运维]
│   ├── tracing.py · diagnostics.py · metrics.py · alerts/ · analytics/（既有）
│   ├── chat_trace.py             # ★ Wave 2：纯 OTel Trace 落盘编排（≤ 340L，原 otel_persistence 拆分）
│   └── chat_span_builders.py     # ★ Wave 2：RAG / Battle Span 构建器（≤ 220L，原 otel_persistence 拆分）
├── memory/                       # [3. 记忆系统 · 完整高内聚]
│   ├── short_term/               # 短期工作记忆与 Epoch 检查点（checkpoints/pinned_facts/rolling_summary/shrink_refit 原位保留！）
│   ├── long_term/                # 跨会话三层长期记忆、冲突消解与 Dreaming 归纳（既有）
│   ├── ports.py                  # ★ Wave 1：SessionMemoryStorePort（零 ORM，避免 ai/memory 反向依赖 ai/harness）
│   └── post_turn.py              # ★ Wave 1：回答后异步记忆生命周期（信号量 + Epoch 压缩 + 长期记忆沉淀，≤ 230L）
└── harness/                      # [Agent 执行闭环内核 · 零 Study ORM、零 _pkg() 魔法]
    ├── contracts/
    │   ├── specs.py              # 既有能力包、策略与工具规格
    │   └── ports.py              # ★ Wave 2：TurnRuntimePorts / TraceSinkPort（零 ORM）
    ├── context/                  # [1. 上下文装配 · Wave 1] 只管 4-Zone 装配、缓存冻结、预算裁剪与诊断快照
    │   ├── __init__.py           # 显式 __all__ 统一门面
    │   ├── assembler.py          # 4-Zone 上下文装配主编排（≤ 380L，原 prompt_composer 纯逻辑）
    │   ├── tool_gating.py        # 工具门控、技能索引与回合画像（≤ 220L，原 prompt_composer/tool_fit 拆分）
    │   ├── tool_fit.py           # 常量工具集适配、Token 预算裁剪与装配快照（≤ 380L，原 tool_fit）
    │   ├── debug_snapshot.py     # Prompt Debug 脱敏与字节上限快照（≤ 440L，原 prompt_debug）
    │   └── masking.py · token_counter.py · untrusted_envelope.py · auto_recall.py（既有积木）
    ├── loop/                     # [2+5. 推理编排与终止闭环 · Wave 2] 统合内外循环，不另造 runtime/
    │   ├── __init__.py           # 显式 __all__ 统一门面
    │   ├── termination.py        # ★ 显式 TurnStopReason 枚举与溢窗/取消/HITL 回退决策契约（≤ 160L）
    │   ├── turn_runner.py        # 外层回合编排与溢窗重试（≤ 420L，原 orchestrator 纯逻辑）
    │   ├── stream_runner.py      # 流式单次调用、DSML 清洗与遥测记录（≤ 340L，原 streaming 拆分）
    │   ├── react_executor.py     # Bounded ReAct 执行桥接与取消租约回调（≤ 240L，原 streaming 拆分）
    │   └── react.py · react_helpers.py · budget_guard.py · trajectory.py（既有内层循环）
    ├── tools/                    # [4. 工具与执行层]
    │   ├── visual_blocks.py      # ★ Wave 2：视觉块去重、排序与兜底正文恢复（166L，原 visual_dedup）
    │   └── registry.py · toolset.py · hitl.py · prompts.py · validation.py · generic/（既有）
    ├── routing/ · workflow/ · subagents/ · mcp/ · registry/ · policy/  # [5. 编排路由 + 4. MCP + 7. 安全治理]
```

### 2.2 `server/app/ai/` 内部严格无环依赖方向
```text
ai/llm · ai/packs · ai/telemetry (底层基石，telemetry 不向上导入 harness 或 rag)
          ↑
ai/memory (short_term + long_term + post_turn + ports，不导入 ai/harness)
          ↑
ai/harness/contracts (specs + TurnRuntimePorts + TraceSinkPort)
          ↑
ai/harness/context (assembler + tool_gating + tool_fit + debug_snapshot + masking)
          ↑
ai/harness/tools (registry + toolset + hitl + visual_blocks)
          ↑
ai/harness/loop (termination + turn_runner + stream_runner + react_executor + react + budget_guard + trajectory)
```

### 2.3 `server/app/domains/study/chat/` 瘦身后职责
- **Study 领域业务模块（保留）**：`service.py`、`channels.py`、`generation_lifecycle.py`、`capacity.py`、`turn_loader.py`、`turn_sources.py`、`turn_memory.py`、`turn_model_config.py`、`nl_context_resolver.py`、`grill_turn.py`。
- **Study 端口适配层（新建 `ports.py`，~140L）**：实现 `SessionMemoryStorePort`（Wave 1）与 `TurnRuntimePorts` / `TraceSinkPort`（Wave 2），集中承载 `StudySession.context` JSONB 写回、`StudyMessage.coach` 写回、租约活性检测与 SSE 通道推送。
- **薄兼容转发壳（15–45L，保留既有文件名与 `__init__.py` 导出契约）**：
  - Wave 1：`prompt_composer.py`、`tool_fit.py`、`prompt_debug.py`、`post_turn.py`
  - Wave 2：`orchestrator.py`、`streaming.py`、`visual_dedup.py`、`otel_persistence.py`
  - 薄壳在边界层读取 `_pkg()`（兼容 3,004+ 存量单测的 `monkeypatch`），显式注入到 `app.ai.*`；`app.ai` 内部彻底零 `_pkg()`。

---

## 3. 核心端口与显式终止契约

### 3.1 `app/ai/memory/ports.py`（Wave 1 · 零 ORM）

```python
@runtime_checkable
class SessionMemoryStorePort(Protocol):
    async def persist_prefix_pins(self, *, session_id: int, pins: dict[str, Any]) -> None: ...
    async def load_session_context(self, *, session_id: int) -> dict[str, Any]: ...
    async def save_epoch_checkpoint(self, *, session_id: int, merged_context: dict[str, Any]) -> None: ...
    async def persist_memory_writes(
        self,
        *,
        message_id: int,
        memory_writes: list[dict[str, Any]],
        session_id: int,
        workspace_id: str,
        user_id: int | None,
    ) -> None: ...
    async def run_long_term_consolidation(
        self,
        *,
        turn: dict[str, Any],
        message_id: int,
        assistant_text: str,
        llm_cfg: dict[str, Any],
    ) -> list[dict[str, Any]]: ...
```

### 3.2 `app/ai/harness/contracts/ports.py`（Wave 2 · 零 ORM）

```python
@runtime_checkable
class TurnRuntimePorts(Protocol):
    def create_llm_adapter(self) -> Any: ...
    async def resolve_llm_config(self, turn: dict[str, Any], deadline: float) -> dict[str, Any]: ...
    async def resolve_runtime_prefs(self, settings: Any) -> dict[str, Any]: ...
    async def is_turn_lease_active(self, *, message_id: int, attempt: int) -> bool: ...
    def publish_live_snapshot(self, message_id: int, snapshot: dict[str, Any]) -> None: ...
    def has_active_stream(self, message_id: int) -> bool: ...
    def stream_poll_interval(self) -> float: ...
    def build_tool_session_factory(self) -> Any: ...
    def make_cancel_check(self, *, message_id: int, attempt: int) -> Callable[[], Awaitable[bool]]: ...


@runtime_checkable
class TraceSinkPort(Protocol):
    def open_session(self) -> AbstractAsyncContextManager[Any]: ...
```

### 3.3 显式终止与回退契约：`app/ai/harness/loop/termination.py`（Wave 2 · 零行为变更）

将原先分散在 `orchestrator.py`、`streaming.py`、`budget_guard.py`、`capacity.py` 中的退出与回退分支收敛为显式枚举与纯判定函数（输出状态与现有线上行为 100% 等价）：

```python
class TurnStopReason(str, Enum):
    COMPLETED = "completed"                    # 正常完成交付
    HITL_PAUSED = "hitl_paused"                # 命中敏感操作，暂停等待人工确认
    CANCELLED_BY_LEASE = "cancelled_by_lease"  # 用户取消或租约过期
    CONTEXT_OVERFLOW_RETRY = "context_overflow_retry"  # 触发上下文溢窗重压重试
    TOOL_SCHEMA_FALLBACK = "tool_schema_fallback"      # 上游 HTTP 400 不支持工具，降级无工具流式
    STREAM_SALVAGED = "stream_salvaged"        # 流式中断但已挽救部分有效正文
    BUDGET_EXHAUSTED = "budget_exhausted"      # 步数/时间/费用配额触顶
    UPSTREAM_ERROR = "upstream_error"          # 上游模型不可恢复失败
```

`termination.py` 提供纯函数 `classify_attempt_outcome(...) -> TurnStopReason` 与 `should_retry_with_compaction(...) -> bool`，让整个 Agent 闭环的退出与回退规则在一页代码内完全透明，并支持零依赖单元测试。

---

## 4. 两波独立垂直切片交付计划

### Wave 1：上下文装配层（`ai/harness/context/`）+ 异步记忆生命周期（`ai/memory/`）（独立 PR 1）
1. 新建 `ai/memory/ports.py`（`SessionMemoryStorePort`）与 `ai/memory/post_turn.py`（纯异步信号量编排，经 Port 读写，零 ORM），完善 `ai/memory/__init__.py` 门面导出。
2. 将 `domains/study/chat/prompt_composer.py`（550L）拆分为 `ai/harness/context/assembler.py`（≤ 380L）+ `ai/harness/context/tool_gating.py`（≤ 220L）。
3. 将 `domains/study/chat/tool_fit.py`（546L）迁入 `ai/harness/context/tool_fit.py`（≤ 380L），将 `domains/study/chat/prompt_debug.py`（451L）迁入 `ai/harness/context/debug_snapshot.py`（≤ 440L）。
4. 完善 `ai/harness/context/__init__.py` 统一门面；新建 `domains/study/chat/ports.py` 实现 `StudySessionContextStore`；将 `domains/study/chat/{prompt_composer,tool_fit,prompt_debug,post_turn}.py` 收缩为 15–45L 薄转发壳；更新 `domains/study/chat/{channels,service}.py` 改经 `app.ai.harness.context` 与 `app.ai.memory` 门面调用。
5. **Wave 1 静态门禁与单测**：
   - `test_architecture_boundaries.py` 新增：
     - `test_harness_context_and_memory_post_turn_have_no_orm_imports`：`ai/harness/context/**`（仅显式豁免 `auto_recall.py`）与 `ai/memory/{ports,post_turn}.py` 严禁导入 `app.models.*` 或 `app.db`。
     - `test_domains_use_context_facade`：`app/domains/**` 严禁直接导入 `app.ai.harness.tools.toolset` 或绕过 `app.ai.harness.context` 门面直接拼装底层上下文原语。
   - 新增纯内存零 DB 单测 `server/tests/test_harness_context_ports.py`（用内存 Fake `SessionMemoryStorePort` 验证 4-Zone 装配与异步检查点写回）。

### Wave 2：执行闭环（`ai/harness/loop/`）+ 视觉块（`ai/harness/tools/`）+ OTel 落盘（`ai/telemetry/`）（独立 PR 2，Wave 1 合入 `dev` 且 CI 全绿后启动）
1. 新建 `ai/harness/contracts/ports.py`（`TurnRuntimePorts`、`TraceSinkPort`）并导出至 `contracts/__init__.py`；在 `domains/study/chat/ports.py` 实现 `StudyTurnRuntimePorts` 与 `StudyTraceSinkPort`。
2. 新建 `ai/harness/loop/termination.py`（`TurnStopReason` 显式终止/回退契约）。
3. 将 `domains/study/chat/orchestrator.py`（459L）迁入 `ai/harness/loop/turn_runner.py`（≤ 420L）；将 `streaming.py`（547L）拆分为 `ai/harness/loop/stream_runner.py`（≤ 340L）+ `ai/harness/loop/react_executor.py`（≤ 240L）；完善 `ai/harness/loop/__init__.py` 门面。
4. 将 `domains/study/chat/visual_dedup.py`（166L）迁入 `ai/harness/tools/visual_blocks.py`。
5. 将 `domains/study/chat/otel_persistence.py`（548L）拆分为 `ai/telemetry/chat_trace.py`（≤ 340L）+ `ai/telemetry/chat_span_builders.py`（≤ 220L），通过回调接收 RAG 血缘与轨迹落盘钩子，确保 `ai/telemetry` 零向上依赖 `ai/rag` 或 `ai/harness`。
6. 原 `domains/study/chat/{orchestrator,streaming,visual_dedup,otel_persistence}.py` 收缩为 20–40L 薄转发壳。
7. **Wave 2 静态门禁与单测**：
   - 零 ORM 门禁扩展覆盖 `ai/harness/loop/{termination,turn_runner,stream_runner,react_executor}.py`、`ai/harness/contracts/ports.py`、`ai/harness/tools/visual_blocks.py`、`ai/telemetry/{chat_trace,chat_span_builders}.py`（0 豁免）。
   - 门面封装门禁扩展禁止 `app/domains/**` 直接导入 `app.ai.harness.loop.react`（统一走 `app.ai.harness.loop` 门面）。
   - 新增纯内存零 DB 单测 `server/tests/test_harness_loop_termination_and_ports.py`（覆盖 `TurnStopReason` 全部分支与 Fake `TurnRuntimePorts` 溢窗重试/租约取消）。

---

## 5. 风险控制与量化验收标准

| 风险点 | 缓解措施 | 客观验收标准 |
|---|---|---|
| 存量测试 `monkeypatch` 失效 | `domains/study/chat/` 保留薄转发壳，在边界层把 `_pkg()` 属性包装为显式 Port 注入 `app.ai.*` | 全量隔离后端 pytest（3,004+ 用例）`0 failed` |
| `ai/` 内部出现循环导入 | `memory/ports.py` 独立于 `harness/contracts/ports.py`；`telemetry/chat_trace.py` 通过钩子回调不向上依赖 `rag/harness` | `test_architecture_boundaries.py` + 全量模块导入零环 |
| Prefix Cache 字节指纹或压缩行为漂移 | 严格零行为变更，一字不改 4-Zone 排序、提示词与阈值 | `test_slice1_context_cache_contracts.py` `6/6` + `test_c2_d6_context_memory.py` + `test_c3_prefix_and_grading_cache.py` + `test_prompt_registry.py` 全绿 |
| 单文件超 550 行或漏 `__all__` | 所有新建/拆分模块目标 ≤ 440 行，所有子包 `__init__.py` 配齐 docstring 与显式 `__all__` | `test_managed_files_respect_line_ceiling` 与 `test_subpackage_init_has_docstring_and_all` 全绿 |

### 量化成功指标（Wave 1 + Wave 2 全部完成后）
- `domains/study/chat/` 业务代码体量净减 **> 3,000 行**，4 个 546–550L 临爆文件全部降至 **≤ 440 行**；
- `server/app/ai/` 与业界 **8+2 AI Agent 架构图 1:1 严格同构**，零重复目录、零 deprecated 兼容壳；
- 永久焊死 CI AST 静态门禁（零 ORM + 门面封装）与两套零 DB 内存端口单测。
