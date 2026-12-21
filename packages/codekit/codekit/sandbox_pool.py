"""Single-use Docker warm container pool for codekit.sandbox."""
from __future__ import annotations

import asyncio
from collections import deque
from collections.abc import Iterable, Mapping
import json
from pathlib import Path
import subprocess
import sys
import time
from typing import Any
from uuid import uuid4

from codekit.sandbox import DockerSandbox
from codekit.sandbox_cli import RUNNER_SOURCE, _decode_output
from codekit.sandbox_types import SandboxConfig, SandboxExecRequest, SandboxExecResult

_STDIN_BOOTSTRAP = (
    "import json,sys;"
    "_p=json.loads(sys.stdin.read());"
    "_r=_p.pop('__runner__');"
    "exec(compile(_r,'<sandbox_runner>','exec'),{'__SANDBOX_PAYLOAD__':_p,'__name__':'__main__'})"
)


class DockerWarmPool:
    """Single-use Docker warm container pool."""

    def __init__(self, config: SandboxConfig | None = None, *, sandbox: DockerSandbox | None = None) -> None:
        self.sandbox = sandbox or DockerSandbox(config)
        self.config = self.sandbox.config
        self._ready: deque[str] = deque()
        self._container_flags: dict[str, list[str]] = {}
        self._owned_containers: set[str] = set()
        self._pool_lock = asyncio.Lock()
        self._replenish_tasks: set[asyncio.Task[Any]] = set()
        self._started = False
        self._closed = False

    @property
    def ready_count(self) -> int:
        return len(self._ready)

    async def start(self) -> dict[str, Any]:
        self._closed = False
        probe = await self.sandbox.probe()
        self._started = True
        if not probe["docker_available"] or self.config.warm_pool_size <= 0:
            return probe
        await self.replenish()
        return probe

    async def _spawn_one(self) -> str | None:
        if self._closed or not self.sandbox.is_available:
            return None
        cname = f"cp-sandbox-warm-{uuid4().hex[:12]}"
        sec_flags = self.sandbox.security_flags()
        docker_args = ["run", "-d", "--name", cname, *sec_flags, "--entrypoint", "sleep", self.config.image, "infinity"]
        self._owned_containers.add(cname)
        self._container_flags[cname] = docker_args
        try:
            rc, _out, _err = await self.sandbox._run_subproc(self.sandbox.docker_cmd(*docker_args), timeout=8.0)
            if rc == 0 and not self._closed:
                async with self._pool_lock:
                    if not self._closed and len(self._ready) < self.config.warm_pool_size:
                        self._ready.append(cname)
                        return cname
            await self.sandbox.force_remove_container(cname)
            self._owned_containers.discard(cname)
            self._container_flags.pop(cname, None)
            return None
        except BaseException as exc:
            try:
                await self.sandbox.force_remove_container(cname)
            except BaseException:
                pass
            self._owned_containers.discard(cname)
            self._container_flags.pop(cname, None)
            if isinstance(exc, asyncio.CancelledError):
                raise
            return None

    async def replenish(self) -> int:
        if self._closed or not self.sandbox.is_available or self.config.warm_pool_size <= 0:
            return 0
        async with self._pool_lock:
            deficit = max(0, self.config.warm_pool_size - len(self._ready))
        if deficit <= 0:
            return 0
        results = await asyncio.gather(*(self._spawn_one() for _ in range(deficit)), return_exceptions=True)
        return sum(1 for r in results if isinstance(r, str) and r)

    def _schedule_replenish(self) -> None:
        if self._closed or not self.sandbox.is_available or self.config.warm_pool_size <= 0:
            return
        try:
            loop = asyncio.get_running_loop()
        except RuntimeError:
            return
        if len(self._replenish_tasks) >= 2:
            return
        task = loop.create_task(self.replenish())
        self._replenish_tasks.add(task)
        task.add_done_callback(self._replenish_tasks.discard)

    async def acquire(self) -> tuple[str | None, float]:
        t0 = time.perf_counter()
        async with self._pool_lock:
            cname = self._ready.popleft() if self._ready else None
        return cname, (time.perf_counter() - t0) * 1000.0

    async def execute_warm(
        self,
        req: SandboxExecRequest,
        *,
        registered_repos: Mapping[str, str | Path] | Iterable[str | Path] | None = None,
    ) -> SandboxExecResult:
        """Execute via warm pool when no /repo or /work files are mounted; otherwise cold-start."""
        block_reason = self.sandbox.validate_request(req, registered_repos=registered_repos)
        sec_flags = self.sandbox.security_flags()
        if block_reason is not None:
            return SandboxExecResult(
                ok=False, status="security_blocked", stderr=block_reason, cleaned_up=True, docker_args_audit=sec_flags
            )

        if req.read_only_files or req.repo_dir or req.command:
            return await self.sandbox.execute_cold(req, registered_repos=registered_repos)

        if not self.sandbox.is_available:
            probe = await self.sandbox.probe()
            if not probe["docker_available"]:
                return SandboxExecResult(
                    ok=False,
                    status="unavailable",
                    stderr=str(probe.get("error") or "Docker daemon unavailable"),
                    exec_mode="warm_pool",
                    cleaned_up=True,
                    docker_args_audit=sec_flags,
                )

        cname, acquire_ms = await self.acquire()
        if cname is None:
            self._schedule_replenish()
            return await self.sandbox.execute_cold(req, registered_repos=registered_repos)

        effective_timeout = max(
            0.5, min(15.0, req.timeout_seconds if req.timeout_seconds is not None else self.config.timeout_seconds)
        )
        run_flags = self._container_flags.pop(cname, sec_flags)
        exec_args = ["exec", "-i", cname, "python", "-I", "-c", _STDIN_BOOTSTRAP]
        audit_args = [*run_flags, "|", *exec_args]
        payload_bytes = json.dumps(
            {
                "__runner__": RUNNER_SOURCE,
                "code": req.code,
                "test_cases": [tc.model_dump() for tc in req.test_cases],
                "stdin": req.stdin or "",
                "has_readonly_files": False,
                "max_output_bytes": self.config.max_output_bytes,
            },
            ensure_ascii=False,
        ).encode("utf-8")

        cleaned_up = False
        try:
            async with self.sandbox._semaphore:
                exec_t0 = time.perf_counter()
                win_extra = (
                    {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
                    if sys.platform == "win32"
                    else {}
                )
                proc = await asyncio.create_subprocess_exec(
                    *self.sandbox.docker_cmd(*exec_args),
                    stdin=asyncio.subprocess.PIPE,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **win_extra,
                )
                try:
                    async with asyncio.timeout(effective_timeout):
                        out_b, err_b = await proc.communicate(input=payload_bytes)
                    rc = int(proc.returncode or 0)
                    duration_ms = (time.perf_counter() - exec_t0) * 1000.0
                    cleaned_up = await self.sandbox.force_remove_container(cname)
                    return self.sandbox._parse_runner_output(
                        rc=rc,
                        stdout=_decode_output(out_b),
                        stderr=_decode_output(err_b),
                        duration_ms=duration_ms,
                        acquire_ms=acquire_ms,
                        exec_mode="warm_pool",
                        container_name=cname,
                        cleaned_up=cleaned_up,
                        docker_args_audit=audit_args,
                    )
                except (TimeoutError, asyncio.TimeoutError, asyncio.CancelledError) as exc:
                    try:
                        proc.kill()
                    except ProcessLookupError:
                        pass
                    try:
                        await asyncio.wait_for(proc.wait(), timeout=2.0)
                    except Exception:
                        pass
                    cleaned_up = await self.sandbox.force_kill_and_remove(cname)
                    duration_ms = (time.perf_counter() - exec_t0) * 1000.0
                    if isinstance(exc, asyncio.CancelledError):
                        raise
                    return SandboxExecResult(
                        ok=False,
                        status="timeout",
                        exit_code=None,
                        stdout="",
                        stderr=f"Execution timed out after {effective_timeout:.2f}s",
                        duration_ms=round(duration_ms, 2),
                        acquire_ms=round(acquire_ms, 2),
                        exec_mode="warm_pool",
                        container_name=cname,
                        cleaned_up=cleaned_up,
                        total_count=len(req.test_cases),
                        docker_args_audit=audit_args,
                    )
        finally:
            if not cleaned_up:
                await self.sandbox.force_remove_container(cname)
            self._owned_containers.discard(cname)
            self._schedule_replenish()

    async def reap_all(self) -> int:
        removed = 0
        async with self._pool_lock:
            queued = list(self._ready)
            self._ready.clear()
        for cname in set(queued) | set(self._owned_containers):
            if await self.sandbox.force_remove_container(cname):
                removed += 1
            self._owned_containers.discard(cname)
            self._container_flags.pop(cname, None)
        removed += await self.sandbox.reap_labeled_containers()
        return removed

    async def shutdown(self) -> None:
        self._closed = True
        tasks = list(self._replenish_tasks)
        self._replenish_tasks.clear()
        for task in tasks:
            task.cancel()
        if tasks:
            await asyncio.gather(*tasks, return_exceptions=True)
        await self.reap_all()


_WARM_POOL: DockerWarmPool | None = None
_WARM_POOL_LOOP: asyncio.AbstractEventLoop | None = None


def get_warm_pool(config: SandboxConfig | None = None) -> DockerWarmPool:
    global _WARM_POOL, _WARM_POOL_LOOP
    try:
        current_loop = asyncio.get_running_loop()
    except RuntimeError:
        current_loop = None
    if _WARM_POOL is None or _WARM_POOL._closed:
        _WARM_POOL = DockerWarmPool(config)
        _WARM_POOL_LOOP = current_loop
    elif current_loop is not None and _WARM_POOL_LOOP is not None and current_loop is not _WARM_POOL_LOOP:
        if _WARM_POOL_LOOP.is_closed():
            _WARM_POOL = DockerWarmPool(config)
            _WARM_POOL_LOOP = current_loop
    return _WARM_POOL


async def shutdown_warm_pool() -> None:
    global _WARM_POOL, _WARM_POOL_LOOP
    pool = _WARM_POOL
    _WARM_POOL = None
    _WARM_POOL_LOOP = None
    if pool is not None:
        await pool.shutdown()


__all__ = [
    "DockerWarmPool",
    "get_warm_pool",
    "shutdown_warm_pool",
]
