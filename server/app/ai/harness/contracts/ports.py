"""Zero-ORM runtime port protocols for AI Harness loop execution and telemetry sinks."""
from __future__ import annotations

from collections.abc import Awaitable, Callable
from contextlib import AbstractAsyncContextManager
from datetime import datetime
from typing import Any, Protocol, runtime_checkable


@runtime_checkable
class TurnRuntimePorts(Protocol):
    """Domain-provided runtime capabilities required by `ai/harness/loop`."""

    def create_llm_adapter(self) -> Any:
        """Instantiate the LLM adapter bound to current runtime/package overrides."""

    async def resolve_llm_config(self, turn: dict[str, Any], deadline: float) -> dict[str, Any]:
        """Resolve effective provider/model credentials for this turn."""

    async def resolve_runtime_prefs(self, settings: Any, turn: dict[str, Any] | None = None) -> dict[str, Any]:
        """Resolve thinking-mode and output-budget preferences for this turn."""

    async def is_turn_lease_active(self, *, message_id: int, attempt: int) -> bool:
        """Return True while the current attempt still owns an active generation lease."""

    def publish_live_snapshot(self, message_id: int, snapshot: dict[str, Any]) -> None:
        """Broadcast an ephemeral live SSE/progress snapshot for `message_id`."""

    def has_active_stream(self, message_id: int) -> bool:
        """Return True if an active live stream channel exists for `message_id`."""

    def stream_poll_interval(self) -> float:
        """Return the minimum interval in seconds between persisted streaming draft flushes."""

    def build_tool_session_factory(self) -> Any:
        """Return an async session factory passed to tool execution when DB access is required."""

    def make_cancel_check(self, *, message_id: int, attempt: int) -> Callable[[], Awaitable[bool]]:
        """Build an async predicate returning True when this turn attempt was cancelled."""

    def get_checkpoint_store(self) -> CheckpointStorePort | None:
        """Return optional durable `CheckpointStorePort` for mid-turn persistence."""


@runtime_checkable
class TraceSinkPort(Protocol):
    """Database/sink session port for ORM-free OpenTelemetry span and trace persistence."""

    def open_session(self) -> AbstractAsyncContextManager[Any]:
        """Open an async transactional session for trace and span writes."""


@runtime_checkable
class AutoRecallStorePort(Protocol):
    """Zero-ORM storage port for per-turn tail Auto-Recall retrieval."""

    async def load_active_memories(
        self,
        workspace_id: int,
        *,
        query: str = "",
        limit: int = 80,
    ) -> list[dict[str, Any]]:
        """Return normalized active workspace memories, optionally with unified `semantic_score`."""

    async def load_mid_session_memory_updates(
        self,
        workspace_id: int,
        *,
        since: datetime,
        limit: int = 32,
    ) -> list[dict[str, Any]]:
        """Return active, non-expired in-session memory deltas since `since` for deduped tail auto-recall."""

    async def expand_one_hop_links(
        self,
        workspace_id: int,
        memory_ids: list[int],
        *,
        limit: int = 4,
    ) -> list[dict[str, Any]]:
        """Return hydrated 1-hop knowledge links connected to `memory_ids`."""

    async def load_recent_exam_misses(
        self,
        workspace_id: int,
        *,
        since: datetime,
        limit: int = 3,
    ) -> list[dict[str, Any]]:
        """Return recent non-assisted exam misses (`{title, verdict}`) since `since`."""


@runtime_checkable
class CheckpointStorePort(Protocol):
    """Zero-ORM persistence port for durable mid-turn/workflow AgentCheckpoints (G2)."""

    async def save_checkpoint(
        self,
        *,
        workspace_id: int,
        thread_key: str,
        step_no: int,
        node_kind: str,
        status: str,
        state_json: dict[str, Any],
        parent_checkpoint_id: str | None = None,
        session_id: int | None = None,
        message_id: int | None = None,
        attempt: int = 1,
        pending_approval_ids: list[int] | None = None,
        metadata_json: dict[str, Any] | None = None,
    ) -> str:
        """Persist an immutable SHA-256-verified checkpoint and return its `checkpoint_id`."""

    async def get_checkpoint(self, workspace_id: int, checkpoint_id: str) -> dict[str, Any] | None:
        """Fetch a tenant-scoped checkpoint and verify its `state_sha256` fail-closed."""

    async def get_latest_resumable(
        self,
        workspace_id: int,
        *,
        thread_key: str | None = None,
        message_id: int | None = None,
        session_id: int | None = None,
    ) -> dict[str, Any] | None:
        """Fetch the latest verifiable resumable checkpoint (`ACTIVE` / `WAITING_APPROVAL` / `FORKED`)."""


__all__ = [
    "AutoRecallStorePort",
    "CheckpointStorePort",
    "TraceSinkPort",
    "TurnRuntimePorts",
]
