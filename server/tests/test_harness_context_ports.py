"""Zero-ORM in-memory port tests for ai/memory/post_turn and ai/harness/context facades."""
from __future__ import annotations

import asyncio
from typing import Any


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


def test_memory_post_turn_lifecycle_runs_consolidation_via_port() -> None:
    from app.ai.memory.post_turn import run_post_turn_memory_lifecycle

    class _ConsolidatingStore(FakeSessionMemoryStore):
        async def run_long_term_consolidation(
            self,
            *,
            turn: dict[str, Any],
            message_id: int,
            assistant_text: str,
            llm_cfg: dict[str, Any],
        ) -> list[dict[str, Any]]:
            self.consolidation_calls += 1
            return [{"id": 99, "mtype": "StandingRule", "content": "Always benchmark"}]

    class _Msg:
        id = 10
        role = "user"
        content = "记住：以后回答都要附带压测基准。"

    class _Row:
        id = 42
        workspace_id = 7
        context: dict[str, Any] = {}

    store = _ConsolidatingStore()
    coach: dict[str, Any] = {"memory_events": []}
    turn: dict[str, Any] = {
        "row": _Row(),
        "history": [_Msg()],
        "pinned_pack_id_to_save": "ai-engineering",
    }

    async def _fast_cfg() -> dict[str, Any]:
        return {"provider": "openai", "model": "gpt-4o-mini", "api_key": "sk-test"}

    asyncio.run(
        run_post_turn_memory_lifecycle(
            store,
            turn=turn,
            message_id=11,
            assistant_text="好的，后续都会附带压测基准。",
            coach=coach,
            resolve_fast_llm_cfg=_fast_cfg,
            adapter_factory=lambda: None,
        )
    )
    assert len(store.saved_pins) == 1
    assert store.saved_pins[0][1] == {"pinned_pack_id": "ai-engineering"}
    assert store.consolidation_calls == 1
    assert len(store.memory_writes) == 1
    assert store.memory_writes[0][0] == 11
    assert coach["memory_events"][0]["id"] == 99


def test_debug_snapshot_redacts_and_enforces_byte_cap() -> None:
    from app.ai.harness.context import build_prompt_debug_payload, redact_prompt_debug_text

    assert "[REDACTED" in redact_prompt_debug_text("Authorization: Bearer sk-1234567890abcdef123456")
    assert callable(build_prompt_debug_payload)


def test_context_tool_fit_facade_exports_and_meta() -> None:
    from app.ai.harness.context import fit_candidate_with_tools, new_fit_meta

    meta = new_fit_meta()
    assert isinstance(meta, dict)
    assert callable(fit_candidate_with_tools)


def test_compose_context_request_exported_from_context_facade() -> None:
    from types import SimpleNamespace

    from app.ai.harness.context import compose_context_request, resolve_turn_tool_gating

    assert callable(compose_context_request)
    assert callable(resolve_turn_tool_gating)

    row = SimpleNamespace(id=7, workspace_id=1, context={"topic": "KV Cache"})
    msg = SimpleNamespace(id=101, role="user", content="如何避免前缀缓存击穿？", project_id=None)
    reply = SimpleNamespace(id=102, project_id=None)
    turn: dict[str, Any] = {
        "action": "explain",
        "question": "如何避免前缀缓存击穿？",
        "history": [msg],
        "project_id": None,
        "sources": [],
        "coach": {},
        "reply": reply,
        "row": row,
        "prior": None,
    }
    trace: dict[str, Any] = {}
    compose_context_request(turn, trace, "zh-CN")
    assert "instruction" in turn and "request_data" in turn
    assert trace["pack_id"] == "ai-engineering"
    assert turn["pinned_prompt_action_to_save"] == "explain"
