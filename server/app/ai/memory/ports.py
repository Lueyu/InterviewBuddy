"""纯抽象记忆存储端口契约（Zero-ORM），避免 `ai/memory` 反向依赖 `domains/` 或 `models/`。"""
from __future__ import annotations

from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class SessionMemoryStorePort(Protocol):
    """会话级前缀钉选、Epoch 检查点与长期记忆沉淀的持久化端口。"""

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


__all__ = ["SessionMemoryStorePort"]
