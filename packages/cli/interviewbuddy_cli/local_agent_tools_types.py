"""Shared context and specification types for the unified local agent toolset."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Literal

import httpx

ToolTier = Literal["T0", "T1", "T2"]
ApprovalCallback = Callable[[str, str, str], Awaitable[tuple[bool, str | None]]]
ProgressCallback = Callable[[dict[str, Any]], Awaitable[None]]


@dataclass
class LocalAgentContext:
    ib_home: Path
    home_dir: Path | None = None
    server_url: str = ""
    device_token: str = ""
    mode: Literal["local_cli", "remote_wss"] = "local_cli"
    allow_repair: bool = True
    allow_shell: bool = True
    auto_approve_local_shell: bool = False
    approval_callback: ApprovalCallback | None = None
    progress_callback: ProgressCallback | None = None
    roots_sync_callback: Callable[[], Awaitable[None]] | None = None
    respawn_callback: Callable[[], Awaitable[dict[str, Any]]] | None = None
    http_client: httpx.Client | None = None
    pip_installer: Callable[[Path, Path], dict[str, Any]] | None = None
    repo_root_override: Path | None = None
    inspect_slice: Callable[[str, str, int, int], None] | None = None
    subagent_runner: Callable[[str, list[str]], Awaitable[dict[str, Any]]] | None = None


@dataclass(frozen=True)
class LocalToolSpec:
    name: str
    tier: ToolTier
    group: Literal["diagnose", "repair", "shell", "code"]
    description: str
    parameters: dict[str, Any]
    handler: Callable[[LocalAgentContext, Mapping[str, Any]], Awaitable[dict[str, Any]]]

    def to_openai_tool(self) -> dict[str, Any]:
        return {
            "type": "function",
            "function": {
                "name": self.name,
                "description": self.description,
                "parameters": self.parameters,
            },
        }


__all__ = [
    "ApprovalCallback",
    "LocalAgentContext",
    "LocalToolSpec",
    "ProgressCallback",
    "ToolTier",
]
