"""Lifecycle manager for codekit DockerWarmPool on the Edge WSS daemon event loop."""
from __future__ import annotations

import asyncio
from collections.abc import Callable
from contextlib import suppress
import logging
import os
from typing import Any

from codekit.sandbox_pool import DockerWarmPool
from codekit.sandbox_types import SandboxConfig, SandboxExecRequest, SandboxExecResult

logger = logging.getLogger(__name__)


class DaemonSandboxPoolManager:
    """Own an async DockerWarmPool on the daemon loop with lazy warmup and guaranteed reap."""

    def __init__(
        self,
        *,
        pool: DockerWarmPool | None = None,
        enabled: bool = True,
        docker_probe: Callable[[], bool] | None = None,
    ) -> None:
        self._explicit_pool = pool
        self._pool: DockerWarmPool | None = pool
        self.enabled = bool(enabled)
        self._docker_probe = docker_probe
        self._start_lock = asyncio.Lock()
        self._started = False
        self._closed = False
        self._warmup_task: asyncio.Task[Any] | None = None

    def _get_or_create_pool(self) -> DockerWarmPool | None:
        if self._closed:
            return None
        if self._pool is not None:
            return self._pool
        if not self.enabled:
            return None
        cfg = SandboxConfig.from_settings()
        if cfg.warm_pool_size <= 0:
            return None
        self._pool = DockerWarmPool(cfg)
        return self._pool

    def should_use_warm_pool(self, *, dev_agent_mod: Any) -> bool:
        """Use the warm pool on the daemon loop unless closed, disabled, or test-monkeypatched.

        Avoids calling synchronous subprocess docker probes on the hot RPC event-loop path;
        actual Docker & local image availability (including WSL2) is checked asynchronously.
        """
        if self._closed:
            return False
        if self._explicit_pool is not None:
            return True
        if not self.enabled:
            return False
        default_create = getattr(dev_agent_mod, "_default_create_local_sandbox", None)
        default_verify = getattr(dev_agent_mod, "_default_handle_sandbox_verify_code", None)
        if default_create is not None and getattr(dev_agent_mod, "_create_local_sandbox", None) is not default_create:
            return False
        if default_verify is not None and getattr(dev_agent_mod, "_handle_sandbox_verify_code", None) is not default_verify:
            return False
        return SandboxConfig.from_settings().warm_pool_size > 0

    def schedule_warmup(
        self,
        *,
        active_tasks: set[asyncio.Task[Any]] | None = None,
        dev_agent_mod: Any = None,
    ) -> asyncio.Task[Any] | None:
        """Start background warm-container pre-warming when explicitly opted in or injected.

        By default, repo-only daemon sessions warm lazily on the first `sandbox.verify_code`
        RPC so connecting a daemon never spawns idle containers or blocks on Docker Hub pulls.
        """
        if self._closed:
            return None
        if dev_agent_mod is not None and not self.should_use_warm_pool(dev_agent_mod=dev_agent_mod):
            return None
        if self._explicit_pool is None:
            prewarm_env = str(os.environ.get("INTERVIEWBUDDY_SANDBOX_PREWARM") or "").strip().lower()
            if prewarm_env not in ("1", "true", "yes"):
                return None
            if not self.enabled:
                return None
            if self._docker_probe is not None and not bool(self._docker_probe()):
                return None
        if self._started or (self._warmup_task is not None and not self._warmup_task.done()):
            return self._warmup_task
        task = asyncio.create_task(self.warmup())
        self._warmup_task = task
        if active_tasks is not None:
            active_tasks.add(task)
            task.add_done_callback(active_tasks.discard)
        return task

    async def warmup(self) -> dict[str, Any] | None:
        async with self._start_lock:
            if self._closed:
                return None
            if self._started:
                return {"docker_available": True, "image_available": True}
            pool = self._get_or_create_pool()
            if pool is None:
                return None
            try:
                if self._explicit_pool is None and hasattr(pool, "sandbox"):
                    probe = await pool.sandbox.probe()
                    if not probe.get("docker_available") or not probe.get("image_available"):
                        # Keep _started=False so the user can pull the image or start Docker later without restarting.
                        return probe
                probe = await pool.start()
                if self._closed:
                    with suppress(Exception):
                        await pool.shutdown()
                    return None
                if self._explicit_pool is not None or (
                    probe.get("docker_available") and probe.get("image_available", True)
                ):
                    self._started = True
                return probe
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.debug("DockerWarmPool warmup skipped: %s", exc)
                return None

    async def execute_verify_code(self, req: SandboxExecRequest) -> SandboxExecResult:
        if self._closed:
            return SandboxExecResult(
                ok=False,
                status="unavailable",
                stderr="Sandbox warm pool is shutting down",
                exec_mode="warm_pool",
                cleaned_up=True,
                total_count=len(req.test_cases),
            )
        pool = self._get_or_create_pool()
        if pool is None:
            return SandboxExecResult(
                ok=False,
                status="unavailable",
                stderr="DockerWarmPool is disabled or unavailable",
                exec_mode="warm_pool",
                cleaned_up=True,
                total_count=len(req.test_cases),
            )
        if not self._started:
            probe = await self.warmup()
            if self._closed:
                return SandboxExecResult(
                    ok=False,
                    status="unavailable",
                    stderr="Sandbox warm pool is shutting down",
                    exec_mode="warm_pool",
                    cleaned_up=True,
                    total_count=len(req.test_cases),
                )
            if not self._started:
                if isinstance(probe, dict) and probe.get("docker_available") and not probe.get("image_available"):
                    image = getattr(getattr(pool, "config", None), "image", "python:3.12-slim")
                    reason = f"Local sandbox image {image!r} is not pulled; run `docker pull {image}` first."
                else:
                    reason = str((probe or {}).get("error") or "Docker daemon unavailable")
                return SandboxExecResult(
                    ok=False,
                    status="unavailable",
                    stderr=reason,
                    exec_mode="warm_pool",
                    cleaned_up=True,
                    total_count=len(req.test_cases),
                )
        return await pool.execute_warm(req)

    def telemetry(self) -> dict[str, int]:
        pool = self._pool
        if pool is None:
            return {"warm_pool_size": 0, "pool_ready": 0}
        return {
            "warm_pool_size": int(getattr(getattr(pool, "config", None), "warm_pool_size", 0) or 0),
            "pool_ready": int(getattr(pool, "ready_count", 0) or 0),
        }

    async def shutdown(self) -> None:
        self._closed = True
        task = self._warmup_task
        self._warmup_task = None
        if task is not None and not task.done():
            task.cancel()
            with suppress(asyncio.CancelledError, Exception):
                await task
        async with self._start_lock:
            pool = self._pool
            self._started = False
            if pool is not None:
                with suppress(Exception):
                    await pool.shutdown()
                if self._explicit_pool is None:
                    self._pool = None


__all__ = ["DaemonSandboxPoolManager"]
