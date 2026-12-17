# AI Harness 高内聚、低耦合架构收口 Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:executing-plans (or superpowers:subagent-driven-development) to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** 将 `server/app/domains/study/chat/` 中超过 3,200 行通用 Agent 上下文装配、异步记忆生命周期、回合/流式执行闭环、视觉块后处理与 OTel 轨迹落盘逻辑，按业界 8+2 标准同构无环分层收口至 `server/app/ai/`，保持 100% 零行为回归并由 CI AST 门禁永久防退化。

**Architecture:** 分两波独立垂直 PR 交付（Wave 1 先合 `dev` 且全量 CI 绿，再从最新 `origin/dev` 切出 Wave 2）。内部严格单向无环：`ai/telemetry` · `ai/llm` · `ai/packs` ← `ai/memory`（含 `ports.py` 与 `post_turn.py`）← `ai/harness/contracts`（`ports.py`）← `ai/harness/context` ← `ai/harness/tools` ← `ai/harness/loop`（含显式 `TurnStopReason` 契约）。`domains/study/chat/` 保留薄转发壳兼容 3,004+ 存量单测的 `_pkg()` monkeypatch，并通过 `domains/study/chat/ports.py` 注入具体 ORM 读写实现。

**Tech Stack:** Python 3.12 · FastAPI · SQLAlchemy Async · Pydantic v2 · `typing.Protocol` · pytest · ruff · GitHub Actions CI。

**Design Spec:** `docs/superpowers/specs/2026-12-17-ai-harness-cohesion-design.md`

---

## 环境与安全约束（开工前必读）

1. **绝不修改脏父工作区 `D:\agent-interview`**；Wave 1 全部操作在 `D:\agent-interview\.tmp\wt-ai-harness-cohesion`（分支 `refactor/wave1-context-engine-cohesion`）执行；Wave 2 必须先 `git fetch origin dev` 后从合入 Wave 1 的最新 `origin/dev` 切出新 worktree `D:\agent-interview\.tmp\wt-ai-harness-wave2`（分支 `refactor/wave2-loop-runtime-cohesion`）。
2. **沙箱临时目录**：所有测试/脚本命令均需设置：
   ```powershell
   $env:TEMP = 'D:\agent-interview\.tmp\pytest-tmp'; $env:TMP = $env:TEMP
   New-Item -ItemType Directory -Force -Path $env:TEMP | Out-Null
   ```
3. **单文件 `<= 550` 行与 `__init__.py` 门面契约**：每个新建或修改的受管 `.py` 文件必须 `<= 550` 行（目标 `<= 440` 行）；所有子包 `__init__.py` 必须含模块 docstring 与显式 `__all__`。
4. **严格零行为变更**：不改任何提示词文案、不改压缩水位或保留窗口参数、不改 `docs/benchmarks/prompt-registry-manifest-*.json`、不改任何 API 响应字段。
5. **本地快速验收命令基线**（每完成 1 个 Task 必跑相关切片，每个 Wave 提 PR 前必跑全组）：
   ```powershell
   cd D:\agent-interview\.tmp\wt-ai-harness-cohesion\server
   $env:TEMP = 'D:\agent-interview\.tmp\pytest-tmp'; $env:TMP = $env:TEMP
   python -m pytest tests/test_architecture_boundaries.py tests/test_harness_context_ports.py tests/test_c2_d6_context_memory.py tests/test_c3_prefix_and_grading_cache.py tests/test_prompt_registry.py tests/test_study_chat.py tests/test_w1_core_loop_and_evidence.py tests/test_w4_teaching_tools.py -q
   ruff check app/ai/memory app/ai/harness app/domains/study/chat tests/test_architecture_boundaries.py
   ```
   （注：若 `test_slice1_context_cache_contracts.py` 需 PostgreSQL 16，可优先在本地可用 PG 实例或直接依赖 GitHub Actions `Backend · isolated pytest (full suite, zero exemptions)` 3,004+ 全量真 PG 套件验证。）

---

# WAVE 1：上下文装配层（`ai/harness/context/`）+ 异步记忆生命周期（`ai/memory/`）

**Wave 1 文件地图**：
- Create: `server/app/ai/memory/ports.py` (~60L)
- Create: `server/app/ai/memory/post_turn.py` (~220L)
- Create: `server/app/ai/harness/context/tool_gating.py` (~200L)
- Create: `server/app/ai/harness/context/assembler.py` (~370L)
- Create: `server/app/ai/harness/context/tool_fit.py` (~370L)
- Create: `server/app/ai/harness/context/debug_snapshot.py` (~440L)
- Create: `server/app/domains/study/chat/ports.py` (~140L)
- Create: `server/tests/test_harness_context_ports.py` (~160L)
- Modify: `server/app/ai/memory/__init__.py`
- Modify: `server/app/ai/harness/context/__init__.py`
- Modify: `server/app/domains/study/chat/post_turn.py` (→ ≤ 55L thin wrapper)
- Modify: `server/app/domains/study/chat/prompt_composer.py` (→ ≤ 55L thin wrapper)
- Modify: `server/app/domains/study/chat/tool_fit.py` (→ ≤ 50L thin wrapper)
- Modify: `server/app/domains/study/chat/prompt_debug.py` (→ ≤ 40L thin wrapper)
- Modify: `server/app/domains/study/chat/channels.py` (route `short_term` imports through `app.ai.memory` / `app.ai.harness.context`)
- Modify: `server/app/domains/study/chat/service.py` (route `short_term` imports cleanly)
- Modify: `server/tests/test_architecture_boundaries.py` (add Wave 1 zero-ORM & facade AST gates)

---

### Task 1: 创建 `ai/memory/ports.py` 与 `ai/memory/post_turn.py`（零 ORM 异步记忆生命周期）

**Files:**
- Create: `server/app/ai/memory/ports.py`
- Create: `server/app/ai/memory/post_turn.py`
- Create: `server/app/domains/study/chat/ports.py`
- Modify: `server/app/ai/memory/__init__.py`
- Modify: `server/app/domains/study/chat/post_turn.py`
- Test: `server/tests/test_harness_context_ports.py`

- [ ] **Step 1: 先写失败的纯内存端口单测 `server/tests/test_harness_context_ports.py`**

```python
"""Zero-ORM in-memory port tests for ai/memory/post_turn and ai/harness/context facades."""
from __future__ import annotations

import asyncio
from typing import Any

import pytest


class FakeSessionMemoryStore:
    def __init__(self, initial_context: dict[str, Any] | None = None) -> None:
        self.context: dict[str, Any] = dict(initial_context or {})
        self.saved_pins: list[tuple[int, dict[str, Any]]] = []
        self.saved_checkpoints: list[tuple[int, dict[str, Any]]] = []
        self.memory_writes: list[tuple[int, list[dict[str, Any]]]] = []
        self.consolidation_calls: int = 0

    async def persist_prefix_pins(self, *, session_id: int, pins: dict[str, Any]) -> None:
        self.saved_pins.append((session_id, dict(pins)))
        self.context.update(pins)

    async def load_session_context(self, *, session_id: int) -> dict[str, Any]:
        return dict(self.context)

    async def save_epoch_checkpoint(self, *, session_id: int, merged_context: dict[str, Any]) -> None:
        self.saved_checkpoints.append((session_id, dict(merged_context)))
        self.context = dict(merged_context)

    async def persist_memory_writes(
        self,
        *,
        message_id: int,
        memory_writes: list[dict[str, Any]],
        session_id: int,
        workspace_id: str,
        user_id: int | None,
    ) -> None:
        self.memory_writes.append((message_id, list(memory_writes)))

    async def run_long_term_consolidation(
        self,
        *,
        turn: dict[str, Any],
        message_id: int,
        assistant_text: str,
        llm_cfg: dict[str, Any],
    ) -> list[dict[str, Any]]:
        self.consolidation_calls += 1
        return []


def test_memory_post_turn_persists_prefix_pins_via_port() -> None:
    from app.ai.memory.ports import SessionMemoryStorePort
    from app.ai.memory.post_turn import persist_session_prefix_pins_via_port

    store = FakeSessionMemoryStore()
    assert isinstance(store, SessionMemoryStorePort)

    class _Row:
        id = 42

    turn: dict[str, Any] = {
        "row": _Row(),
        "session_context": {
            "_prefix_pins_dirty": True,
            "pinned_core_memories": [{"id": 1, "content": "no online videos"}],
            "pinned_skill_index": "skills_v1",
        },
    }
    asyncio.run(persist_session_prefix_pins_via_port(store, turn))
    assert len(store.saved_pins) == 1
    assert store.saved_pins[0][0] == 42
    assert store.saved_pins[0][1]["pinned_skill_index"] == "skills_v1"
    assert not turn["session_context"].get("_prefix_pins_dirty")
```

- [ ] **Step 2: 运行测试确认红灯（模块尚未创建）**

Run: `python -m pytest tests/test_harness_context_ports.py -q`
Expected: FAIL (`ModuleNotFoundError: No module named 'app.ai.memory.ports'`)

- [ ] **Step 3: 创建 `server/app/ai/memory/ports.py`**

定义 `SessionMemoryStorePort` 协议（含完整中文 docstring 与显式 `__all__`），仅依赖 `typing`：
- `persist_prefix_pins(*, session_id: int, pins: dict[str, Any]) -> None`
- `load_session_context(*, session_id: int) -> dict[str, Any]`
- `save_epoch_checkpoint(*, session_id: int, merged_context: dict[str, Any]) -> None`
- `persist_memory_writes(*, message_id: int, memory_writes: list[dict[str, Any]], session_id: int, workspace_id: str, user_id: int | None) -> None`
- `run_long_term_consolidation(*, turn: dict[str, Any], message_id: int, assistant_text: str, llm_cfg: dict[str, Any]) -> list[dict[str, Any]]`

- [ ] **Step 4: 创建 `server/app/ai/memory/post_turn.py`（纯异步逻辑，零 ORM）**

从 `server/app/domains/study/chat/post_turn.py` 完整迁出：
- `_COMPACTION_SEMAPHORE = asyncio.Semaphore(2)`
- `_has_dirty_prefix_pins(turn)`、`_extract_prefix_pin_patch(turn)`
- `persist_session_prefix_pins_via_port(store: SessionMemoryStorePort, turn: dict[str, Any]) -> None`
- `_build_completed_branch_turns(turn, message_id, assistant_text)`
- `run_async_epoch_compaction_via_port(store: SessionMemoryStorePort, *, turn, message_id, assistant_text, llm_cfg, adapter)`（调用 `compact_session_memory_epoch_v2` + `merge_session_checkpoint`，通过 `store.load_session_context` 与 `store.save_epoch_checkpoint` 落盘，零 ORM 导入！）
- `run_post_turn_memory_lifecycle(store: SessionMemoryStorePort, *, turn, message_id, assistant_text, coach, resolve_fast_llm_cfg, adapter_factory)`

- [ ] **Step 5: 创建 `server/app/domains/study/chat/ports.py` 并收缩 `domains/study/chat/post_turn.py`**

- 在 `domains/study/chat/ports.py` 实现 `StudySessionMemoryStore(pkg)`：把原 `post_turn.py` 中的 `StudySession` / `StudyMessage` SQLAlchemy JSONB `update`（含 `SET LOCAL lock_timeout = '150ms'` 与 `consolidate_turn_memories` + `classify_memory_turn_intent`）完整迁入，保留 100% 一致语义。
- 在 `domains/study/chat/post_turn.py` 保留既有公共函数签名（`persist_session_prefix_pins(pkg, turn)`、`run_post_turn_memory_consolidation(...)`），内部构造 `StudySessionMemoryStore(pkg)` 转发至 `app.ai.memory.post_turn`（文件压至 ≤ 55 行）。
- 更新 `server/app/ai/memory/__init__.py` 导出 `ports`、`post_turn`、`SessionMemoryStorePort`、`persist_session_prefix_pins_via_port`、`run_post_turn_memory_lifecycle`。

- [ ] **Step 6: 运行单测与边界检查确认绿灯并提交**

Run:
```powershell
python -m pytest tests/test_harness_context_ports.py tests/test_architecture_boundaries.py tests/test_c2_d6_context_memory.py tests/test_study_chat.py -q
ruff check app/ai/memory app/domains/study/chat/ports.py app/domains/study/chat/post_turn.py
```
Expected: ALL PASS, 0 ruff errors.

```bash
git add server/app/ai/memory/ports.py server/app/ai/memory/post_turn.py server/app/ai/memory/__init__.py server/app/domains/study/chat/ports.py server/app/domains/study/chat/post_turn.py server/tests/test_harness_context_ports.py
git commit -m "refactor(memory): extract ORM-free post-turn lifecycle into ai/memory with SessionMemoryStorePort"
```

---

### Task 2: 迁出 `prompt_debug.py` → `ai/harness/context/debug_snapshot.py`

**Files:**
- Create: `server/app/ai/harness/context/debug_snapshot.py`
- Modify: `server/app/domains/study/chat/prompt_debug.py` (thin re-export wrapper ≤ 35L)
- Modify: `server/app/ai/harness/context/__init__.py`
- Test: `server/tests/test_harness_context_ports.py`

- [ ] **Step 1: 在 `tests/test_harness_context_ports.py` 增加对 `app.ai.harness.context.debug_snapshot` 的导入与脱敏测试**

```python
def test_debug_snapshot_redacts_and_enforces_byte_cap() -> None:
    from app.ai.harness.context import build_prompt_debug_payload, redact_prompt_debug_text

    assert "[REDACTED]" in redact_prompt_debug_text("Authorization: Bearer sk-1234567890abcdef123456")
    assert callable(build_prompt_debug_payload)
```

- [ ] **Step 2: 跑测试确认红灯**

Run: `python -m pytest tests/test_harness_context_ports.py::test_debug_snapshot_redacts_and_enforces_byte_cap -q`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: 迁移实现至 `server/app/ai/harness/context/debug_snapshot.py`**

完整迁移 `domains/study/chat/prompt_debug.py` 的全部纯逻辑（451L，已核实零 ORM）；注意去除任何对 `app.domains.*` 的反向引用（若原文件引用了 `domains/study/chat/tool_fit` 或常量，随 Task 3/4 同步指向 `app.ai.harness.context`）。将 `domains/study/chat/prompt_debug.py` 收缩为薄转发重导出（保留全部符号名，≤ 35L）。更新 `ai/harness/context/__init__.py` 导出 `build_prompt_debug_payload`、`redact_prompt_debug_text`。

- [ ] **Step 4: 运行单测并提交**

Run: `python -m pytest tests/test_harness_context_ports.py tests/test_architecture_boundaries.py tests/test_study_chat.py -q`
Expected: ALL PASS.

```bash
git add server/app/ai/harness/context/debug_snapshot.py server/app/ai/harness/context/__init__.py server/app/domains/study/chat/prompt_debug.py server/tests/test_harness_context_ports.py
git commit -m "refactor(context): move prompt debug snapshot builder into ai/harness/context"
```

---

### Task 3: 迁出并拆分 `tool_fit.py`（546L）→ `ai/harness/context/tool_fit.py` + `ai/harness/context/tool_gating.py`

**Files:**
- Create: `server/app/ai/harness/context/tool_gating.py` (≤ 220L)
- Create: `server/app/ai/harness/context/tool_fit.py` (≤ 380L)
- Modify: `server/app/domains/study/chat/tool_fit.py` (thin wrapper ≤ 45L)
- Modify: `server/app/ai/harness/context/__init__.py`
- Test: `server/tests/test_harness_context_ports.py`

- [ ] **Step 1: 在 `tests/test_harness_context_ports.py` 增加对 `ai/harness/context` `fit_candidate_with_tools` 与 `new_fit_meta` 的纯内存单测**

```python
def test_context_tool_fit_facade_exports_and_meta() -> None:
    from app.ai.harness.context import fit_candidate_with_tools, new_fit_meta

    meta = new_fit_meta()
    assert isinstance(meta, dict)
    assert callable(fit_candidate_with_tools)
```

- [ ] **Step 2: 跑测试确认红灯**

Run: `python -m pytest tests/test_harness_context_ports.py::test_context_tool_fit_facade_exports_and_meta -q`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: 拆分迁移实现（保证每个文件 ≤ 380 行、零 ORM、零 `_pkg()`）**

- 将回合画像分类（`_classify_turn_profile`）、工具门控辅助逻辑放入 `server/app/ai/harness/context/tool_gating.py`。
- 将 `fit_candidate_with_tools`、`new_fit_meta`、`refresh_prompt_assembly_snapshot`、`attach_prompt_debug` 及历史/语义记忆提取辅助放入 `server/app/ai/harness/context/tool_fit.py`（内部直接调用 `app.ai.harness.context.debug_snapshot` 与 `app.ai.harness.tools.toolset.ToolsetComposer`）。
- 若原 `tool_fit.py` 调用了 `domains/study/chat/channels.fit_messages` 或 `channels._messages_tokens`，改为直接调用 `app.ai.memory.short_term.fit_c2_messages` / `DEFAULT_TOKEN_COUNTER`（或显式注入 `fit_messages_fn` 参数，默认走 `fit_c2_messages`），严禁 `ai/` 反向导入 `domains/`！
- 将 `domains/study/chat/tool_fit.py` 收缩为 ≤ 45L 薄转发壳（保留全部既有符号与签名）。

- [ ] **Step 4: 运行全组上下文与工具单测并提交**

Run: `python -m pytest tests/test_harness_context_ports.py tests/test_architecture_boundaries.py tests/test_c3_prefix_and_grading_cache.py tests/test_w1_core_loop_and_evidence.py tests/test_w4_teaching_tools.py -q`
Expected: ALL PASS.

```bash
git add server/app/ai/harness/context/tool_gating.py server/app/ai/harness/context/tool_fit.py server/app/ai/harness/context/__init__.py server/app/domains/study/chat/tool_fit.py server/tests/test_harness_context_ports.py
git commit -m "refactor(context): move tool_fit and turn profile gating into ai/harness/context"
```

---

### Task 4: 迁出并拆分 `prompt_composer.py`（550L）→ `ai/harness/context/assembler.py` + `tool_gating.py`

**Files:**
- Create: `server/app/ai/harness/context/assembler.py` (≤ 380L)
- Modify: `server/app/ai/harness/context/tool_gating.py` (移入 `resolve_turn_tool_gating`、`_compact_skill_index_prompt`)
- Modify: `server/app/ai/harness/context/__init__.py`
- Modify: `server/app/domains/study/chat/prompt_composer.py` (thin wrapper ≤ 55L)
- Test: `server/tests/test_harness_context_ports.py`

- [ ] **Step 1: 在 `tests/test_harness_context_ports.py` 增加对 `compose_context_request` 的零 ORM 门面测试**

```python
def test_compose_context_request_exported_from_context_facade() -> None:
    from app.ai.harness.context import compose_context_request, resolve_turn_tool_gating

    assert callable(compose_context_request)
    assert callable(resolve_turn_tool_gating)
```

- [ ] **Step 2: 跑测试确认红灯**

Run: `python -m pytest tests/test_harness_context_ports.py::test_compose_context_request_exported_from_context_facade -q`
Expected: FAIL (`ImportError`)

- [ ] **Step 3: 迁移 4-Zone 上下文装配主编排至 `ai/harness/context/assembler.py`（零 `_pkg()`、零 ORM）**

- 将 `resolve_turn_tool_gating` 与 `_compact_skill_index_prompt` 迁入 `ai/harness/context/tool_gating.py`。
- 将 `_compose_request` 纯逻辑迁入 `ai/harness/context/assembler.py` 并命名为 `compose_context_request(turn, trace, language=..., *, fit_messages_fn=None, teaching_action_fn=None)`（所有原本走 `_pkg()` 取的 `fit_messages`、`teaching_action` 等全部改为显式可选参数，默认值直连 `app.ai.memory.short_term.fit_c2_messages` 与 `app.ai.harness.routing.teaching_action_shared`）。
- 在 `domains/study/chat/prompt_composer.py` 保留 `_compose_request(turn, trace, language="zh")` 薄包装（读取 `_pkg().fit_messages` / `_pkg().teaching_action` 显式传入 `compose_context_request`，并保留 `attempt_deadline`、`resolve_turn_llm_config`、`resolve_turn_tool_gating` 重导出，总行数 ≤ 55L）。
- 同步核对 `assembler.py`、`tool_gating.py`、`tool_fit.py`、`debug_snapshot.py` 全部 `<= 440` 行且无任何 `app.domains` / `app.models` / `app.db` 导入。

- [ ] **Step 4: 运行单测并提交**

Run: `python -m pytest tests/test_harness_context_ports.py tests/test_architecture_boundaries.py tests/test_c2_d6_context_memory.py tests/test_c3_prefix_and_grading_cache.py tests/test_prompt_registry.py tests/test_study_chat.py tests/test_w1_core_loop_and_evidence.py tests/test_w4_teaching_tools.py -q`
Expected: ALL PASS.

```bash
git add server/app/ai/harness/context/assembler.py server/app/ai/harness/context/tool_gating.py server/app/ai/harness/context/__init__.py server/app/domains/study/chat/prompt_composer.py server/tests/test_harness_context_ports.py
git commit -m "refactor(context): extract 4-zone prompt assembler into ai/harness/context facade"
```

---

### Task 5: 清理 `domains/study/chat/` 绕过门面的直导 + 落盘 Wave 1 AST 静态门禁

**Files:**
- Modify: `server/app/domains/study/chat/channels.py`
- Modify: `server/app/domains/study/chat/service.py`
- Modify: `server/tests/test_architecture_boundaries.py`

- [ ] **Step 1: 清理 `domains/study/chat/` 中对 `app.ai.harness.tools.toolset` 等内部模块的直导**

检查全仓 `domains/` 对 `app.ai.harness.tools.toolset` 的直接导入（核实是否仅剩 `prompt_debug.py` 与 `tool_fit.py` 已在 Task 2–3 清除）；保证 `channels.py` / `service.py` 仅使用 `app.ai.memory` 与 `app.ai.harness.context` 公共门面。

- [ ] **Step 2: 在 `server/tests/test_architecture_boundaries.py` 新增 Wave 1 两条永久 AST 门禁**

```python
_HARNESS_CONTEXT_ORM_ALLOWLIST = frozenset({
    Path("ai/harness/context/auto_recall.py"),  # Tracked for Slice 2 long-term memory decoupling
})


def test_harness_context_and_memory_post_turn_have_no_orm_imports() -> None:
    """ai/harness/context/** (except explicit allowlist) and ai/memory/{ports,post_turn}.py stay ORM-free."""
    targets = [
        *sorted((APP_ROOT / "ai" / "harness" / "context").rglob("*.py")),
        APP_ROOT / "ai" / "memory" / "ports.py",
        APP_ROOT / "ai" / "memory" / "post_turn.py",
    ]
    banned = ("app.models", "app.db")
    violations: list[str] = []
    for py_file in targets:
        if not py_file.exists() or "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(APP_ROOT)
        if rel in _HARNESS_CONTEXT_ORM_ALLOWLIST:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and _is_forbidden_module(node.module, banned):
                violations.append(f"{rel}:{node.lineno} imports forbidden ORM/DB module {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_module(alias.name, banned):
                        violations.append(f"{rel}:{node.lineno} imports forbidden ORM/DB module {alias.name}")
    assert not violations, "Harness context / memory post-turn ORM boundary violations:\n" + "\n".join(violations)


def test_domains_use_harness_context_facade() -> None:
    """domains/** must not bypass app.ai.harness.context to import internal toolset directly."""
    banned = ("app.ai.harness.tools.toolset",)
    violations: list[str] = []
    for py_file in sorted((APP_ROOT / "domains").rglob("*.py")):
        if "__pycache__" in py_file.parts:
            continue
        rel = py_file.relative_to(APP_ROOT)
        tree = ast.parse(py_file.read_text(encoding="utf-8-sig"))
        for node in ast.walk(tree):
            if isinstance(node, ast.ImportFrom) and node.module and _is_forbidden_module(node.module, banned):
                violations.append(f"{rel}:{node.lineno} bypasses harness facade to import {node.module}")
            elif isinstance(node, ast.Import):
                for alias in node.names:
                    if _is_forbidden_module(alias.name, banned):
                        violations.append(f"{rel}:{node.lineno} bypasses harness facade to import {alias.name}")
    assert not violations, "Domain facade bypass violations:\n" + "\n".join(violations)
```

- [ ] **Step 3: 跑全组本地测试 + ruff 门禁 + 提交**

Run:
```powershell
python -m pytest tests/test_architecture_boundaries.py tests/test_harness_context_ports.py tests/test_c2_d6_context_memory.py tests/test_c3_prefix_and_grading_cache.py tests/test_prompt_registry.py tests/test_study_chat.py tests/test_w1_core_loop_and_evidence.py tests/test_w4_teaching_tools.py -q
ruff check app/ai/memory app/ai/harness/context app/domains/study/chat tests/test_architecture_boundaries.py tests/test_harness_context_ports.py
```
Expected: ALL PASS, 0 warnings/errors.

```bash
git add server/app/domains/study/chat/channels.py server/app/domains/study/chat/service.py server/tests/test_architecture_boundaries.py
git commit -m "test(arch): enforce zero-ORM and context-facade AST gates for Wave 1"
```

---

### Task 6: Wave 1 开 PR 至 `dev`、等待全量 5/5 CI 全绿并合入 `dev`

- [ ] **Step 1: 推送分支并创建 PR → `dev`**

```powershell
cd D:\agent-interview\.tmp\wt-ai-harness-cohesion
git push -u origin refactor/wave1-context-engine-cohesion
gh pr create --repo Lueyu/InterviewBuddy --base dev --head refactor/wave1-context-engine-cohesion --title "refactor(ai): Wave 1 — coalesce Context Engine & async memory lifecycle into ai/ with zero-ORM ports" --body "..."
```

- [ ] **Step 2: 监听 PR CI 直至 5/5 全绿（含 3,004+ 后端隔离 pytest 与静态门禁）**

Run: `gh pr checks <wave1_pr> --repo Lueyu/InterviewBuddy --watch --interval 20`
Expected: 5/5 PASS (exit 0). 若出现任何单测或 ruff 告警，定位根因修复后重推重测。

- [ ] **Step 3: 合入 `dev` 并删除远端分支**

Run: `gh pr merge <wave1_pr> --repo Lueyu/InterviewBuddy --merge --delete-branch`
Expected: Merged cleanly into `origin/dev`.

---

# WAVE 2：执行闭环（`ai/harness/loop/`）+ 视觉块（`ai/harness/tools/`）+ OTel 落盘（`ai/telemetry/`）

**前置条件**：Wave 1 PR 已合入 `origin/dev`！从最新 `origin/dev` 切出新 worktree：
```powershell
cd D:\agent-interview
git fetch origin dev
git worktree add -b refactor/wave2-loop-runtime-cohesion "D:\agent-interview\.tmp\wt-ai-harness-wave2" origin/dev
```

**Wave 2 文件地图**：
- Create: `server/app/ai/harness/contracts/ports.py` (~110L)
- Create: `server/app/ai/harness/loop/termination.py` (~140L)
- Create: `server/app/ai/harness/loop/stream_runner.py` (~330L)
- Create: `server/app/ai/harness/loop/react_executor.py` (~240L)
- Create: `server/app/ai/harness/loop/turn_runner.py` (~410L)
- Create: `server/app/ai/harness/tools/visual_blocks.py` (~166L)
- Create: `server/app/ai/telemetry/chat_span_builders.py` (~220L)
- Create: `server/app/ai/telemetry/chat_trace.py` (~330L)
- Create: `server/tests/test_harness_loop_termination_and_ports.py` (~180L)
- Modify: `server/app/ai/harness/contracts/__init__.py`
- Modify: `server/app/ai/harness/loop/__init__.py`
- Modify: `server/app/ai/harness/tools/__init__.py`
- Modify: `server/app/ai/telemetry/__init__.py`
- Modify: `server/app/domains/study/chat/ports.py` (add `StudyTurnRuntimePorts` + `StudyTraceSinkPort`)
- Modify: `server/app/domains/study/chat/orchestrator.py` (→ ≤ 45L thin wrapper)
- Modify: `server/app/domains/study/chat/streaming.py` (→ ≤ 50L thin wrapper)
- Modify: `server/app/domains/study/chat/visual_dedup.py` (→ ≤ 30L thin re-export)
- Modify: `server/app/domains/study/chat/otel_persistence.py` (→ ≤ 40L thin wrapper)
- Modify: `server/tests/test_architecture_boundaries.py` (expand zero-ORM & facade AST gates to Wave 2)

---

### Task 7: 创建 `ai/harness/contracts/ports.py` 与 `ai/harness/loop/termination.py`（显式终止与回退契约）

- [ ] **Step 1: 先写失败单测 `server/tests/test_harness_loop_termination_and_ports.py`**

覆盖 `TurnStopReason` 全部 8 个枚举值、`classify_attempt_outcome`（正常完成 / HITL 暂停 / 租约取消 / 溢窗重试 / HTTP 400 无工具降级 / 流式中断挽救 / 预算耗尽 / 上游报错）及 `TurnRuntimePorts` / `TraceSinkPort` 运行时协议检查。

- [ ] **Step 2: 跑测试确认红灯**

Run: `python -m pytest tests/test_harness_loop_termination_and_ports.py -q`
Expected: FAIL (`ModuleNotFoundError`)

- [ ] **Step 3: 实现 `contracts/ports.py` 与 `loop/termination.py`（零 ORM、纯逻辑）**

- `server/app/ai/harness/contracts/ports.py` 定义 `TurnRuntimePorts`、`TraceSinkPort`（按规约 3.2 节）并导出至 `contracts/__init__.py`。
- `server/app/ai/harness/loop/termination.py` 定义 `TurnStopReason`、`classify_attempt_outcome(...)`、`should_retry_with_compaction(...)`。

- [ ] **Step 4: 跑测试确认绿灯并提交**

Run: `python -m pytest tests/test_harness_loop_termination_and_ports.py tests/test_architecture_boundaries.py -q`
Expected: ALL PASS.

```bash
git add server/app/ai/harness/contracts/ports.py server/app/ai/harness/contracts/__init__.py server/app/ai/harness/loop/termination.py server/tests/test_harness_loop_termination_and_ports.py
git commit -m "refactor(harness): add TurnRuntimePorts, TraceSinkPort, and explicit TurnStopReason contract"
```

---

### Task 8: 迁出 `visual_dedup.py` → `ai/harness/tools/visual_blocks.py` 与 `otel_persistence.py` → `ai/telemetry/chat_trace.py` + `chat_span_builders.py`

- [ ] **Step 1: 迁移 `visual_dedup.py` → `ai/harness/tools/visual_blocks.py`**

保持 166L 完整逻辑零变更，导出至 `ai/harness/tools/__init__.py`；原 `domains/study/chat/visual_dedup.py` 收缩为 ≤ 30L 薄重导出。

- [ ] **Step 2: 拆分迁移 `otel_persistence.py`（548L）→ `ai/telemetry/chat_span_builders.py` + `ai/telemetry/chat_trace.py`**

- **防环铁律**：`ai/telemetry/chat_trace.py` 严禁 import `app.ai.rag`、`app.ai.harness`、`app.models` 或 `app.db`！通过显式参数接收 `trace_sink: TraceSinkPort`、`enrich_rag_lineage_fn`（默认 `None`）与 `persist_trajectory_fn`（默认 `None`）。
- 在 `domains/study/chat/ports.py` 实现 `StudyTraceSinkPort(pkg)`；在 `domains/study/chat/otel_persistence.py`（≤ 40L）中注入 `StudyTraceSinkPort(_pkg())`、`enrich_rag_lineage_for_trace` 与 `persist_study_chat_trajectory_safe` 并转发调用。
- 更新 `ai/telemetry/__init__.py` 导出 `chat_trace`、`chat_span_builders`。

- [ ] **Step 3: 跑单测与边界检查并提交**

Run: `python -m pytest tests/test_architecture_boundaries.py tests/test_study_chat.py tests/test_w4_teaching_tools.py -q`
Expected: ALL PASS.

```bash
git add server/app/ai/harness/tools/visual_blocks.py server/app/ai/harness/tools/__init__.py server/app/ai/telemetry/chat_span_builders.py server/app/ai/telemetry/chat_trace.py server/app/ai/telemetry/__init__.py server/app/domains/study/chat/ports.py server/app/domains/study/chat/visual_dedup.py server/app/domains/study/chat/otel_persistence.py
git commit -m "refactor(ai): move visual block post-processing to harness/tools and OTel persistence to telemetry"
```

---

### Task 9: 拆分迁出 `streaming.py`（547L）+ `orchestrator.py`（459L）→ `ai/harness/loop/{stream_runner,react_executor,turn_runner}.py`

- [ ] **Step 1: 在 `domains/study/chat/ports.py` 实现 `StudyTurnRuntimePorts(pkg)`**

完整实现 `TurnRuntimePorts` 全部方法（`create_llm_adapter`、`resolve_llm_config`、`resolve_runtime_prefs`、`is_turn_lease_active`、`publish_live_snapshot`、`has_active_stream`、`stream_poll_interval`、`build_tool_session_factory`、`make_cancel_check`），把原 `streaming.py` 第 221–224 行的 `StudyMessage` 租约查询集中封装进 `StudyTurnRuntimePorts.is_turn_lease_active`。

- [ ] **Step 2: 拆分迁出 `streaming.py` → `ai/harness/loop/stream_runner.py`（≤ 340L）+ `ai/harness/loop/react_executor.py`（≤ 240L）**

- 彻底去除 `_pkg()` 与 `StudyMessage` 导入，统一通过 `ports: TurnRuntimePorts` 访问租约检查、流式推送、取消回调与工具会话工厂。
- `domains/study/chat/streaming.py` 收缩为 ≤ 50L 薄转发壳。

- [ ] **Step 3: 迁出 `orchestrator.py` → `ai/harness/loop/turn_runner.py`（≤ 420L）并接入 `TurnStopReason`**

- 去除全部 `_pkg()`，经 `ports: TurnRuntimePorts` 注入 `AgentAdapter` / 配置解析 / 租约检查 / 轨迹落盘，使用 `termination.classify_attempt_outcome` 与 `should_retry_with_compaction` 显式标记终止与回退原因（100% 保持原行为与返回结构）。
- `domains/study/chat/orchestrator.py` 收缩为 ≤ 45L 薄转发壳（保留 `_generate`、`generate_reply`、`_keep_generation_lease` 导出）。
- 更新 `ai/harness/loop/__init__.py` 门面导出 `TurnStopReason`、`run_turn`、`run_stream_attempt`、`execute_react_turn`。

- [ ] **Step 4: 在 `tests/test_harness_loop_termination_and_ports.py` 补齐 Fake `TurnRuntimePorts` 端到端内存测试并跑通**

验证零 DB 情况下 `run_turn` 正常流式返回、租约取消提前退出与上下文溢窗触发重压重试。

Run: `python -m pytest tests/test_harness_loop_termination_and_ports.py tests/test_architecture_boundaries.py tests/test_study_chat.py tests/test_w1_core_loop_and_evidence.py tests/test_w4_teaching_tools.py -q`
Expected: ALL PASS.

```bash
git add server/app/ai/harness/loop/stream_runner.py server/app/ai/harness/loop/react_executor.py server/app/ai/harness/loop/turn_runner.py server/app/ai/harness/loop/__init__.py server/app/domains/study/chat/ports.py server/app/domains/study/chat/streaming.py server/app/domains/study/chat/orchestrator.py server/tests/test_harness_loop_termination_and_ports.py
git commit -m "refactor(loop): coalesce turn orchestrator and ReAct stream runner into ai/harness/loop"
```

---

### Task 10: 升级 Wave 2 AST 永久门禁 + 开 PR 合入 `dev` + 正式发布 `dev → master`

- [ ] **Step 1: 升级 `server/tests/test_architecture_boundaries.py`**

1. 将零 ORM 门禁扩展覆盖至：
   - `ai/harness/contracts/ports.py`
   - `ai/harness/loop/{termination,turn_runner,stream_runner,react_executor}.py`
   - `ai/harness/tools/visual_blocks.py`
   - `ai/telemetry/{chat_trace,chat_span_builders}.py`（同时断言 `chat_trace.py` / `chat_span_builders.py` 零向上导入 `app.ai.rag` / `app.ai.harness`！）
2. 将门面封装门禁扩展禁止 `app/domains/**` 直接导入 `app.ai.harness.loop.react`（只能经 `app.ai.harness.loop` 门面调用）。

- [ ] **Step 2: 本地全量回归 + ruff 检查并提交**

Run:
```powershell
python -m pytest tests/test_architecture_boundaries.py tests/test_harness_context_ports.py tests/test_harness_loop_termination_and_ports.py tests/test_c2_d6_context_memory.py tests/test_c3_prefix_and_grading_cache.py tests/test_prompt_registry.py tests/test_study_chat.py tests/test_w1_core_loop_and_evidence.py tests/test_w4_teaching_tools.py -q
ruff check app/ai app/domains/study/chat tests/test_architecture_boundaries.py tests/test_harness_context_ports.py tests/test_harness_loop_termination_and_ports.py
```
Expected: ALL PASS, 0 errors.

```bash
git add server/tests/test_architecture_boundaries.py
git commit -m "test(arch): extend zero-ORM, zero-upward-telemetry, and loop-facade AST gates for Wave 2"
```

- [ ] **Step 3: Wave 2 推送、开 PR 至 `dev`、等 5/5 CI 全绿后合入 `dev`**

```powershell
git push -u origin refactor/wave2-loop-runtime-cohesion
gh pr create --repo Lueyu/InterviewBuddy --base dev --head refactor/wave2-loop-runtime-cohesion --title "refactor(ai): Wave 2 — coalesce turn/stream loop, visual blocks & OTel trace with TurnStopReason" --body "..."
gh pr checks <wave2_pr> --repo Lueyu/InterviewBuddy --watch --interval 20
gh pr merge <wave2_pr> --repo Lueyu/InterviewBuddy --merge --delete-branch
```

- [ ] **Step 4: 按 `docs/agent/release.md` 正式发布 `dev → master`（用户已明确授权合入 `dev` 和 `master`）**

1. 在干净工作树 `git fetch origin dev master; git checkout --detach origin/dev`，记下完整 `$devSha`。
2. 开 `dev → master` 发布 PR，挂 `gh pr checks <release_pr> --repo Lueyu/InterviewBuddy --watch --interval 20` 等全部 CI 全绿。
3. 执行验收登记脚本：
   ```powershell
   powershell -NoProfile -ExecutionPolicy Bypass -File ./scripts/agent/record-release-acceptance.ps1 -PullRequest <release_pr> -TestedSha $devSha -Repo Lueyu/InterviewBuddy -RequireCleanTree
   ```
4. 合并 `master`（若 `gh pr merge` 因管理员 `update` ruleset `27975965` 客户端提示 `BLOCKED`，确认 4 项必选检查含 `release/owner-tested-dev` 全 `pass` 后，直接调用标准 GitHub PR Merge API：`gh api -X PUT repos/Lueyu/InterviewBuddy/pulls/<release_pr>/merge -f merge_method=merge -f sha=$devSha`），拉取 `origin/master` 核验最终合并 SHA 并输出简洁交付回执。
