"""Hardened local Docker sandbox and warm container pool with read-only /repo mounts."""
from __future__ import annotations

import asyncio
from collections.abc import Iterable, Mapping
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile
import time
from typing import Any
from uuid import uuid4

from codekit.exec_readonly import _has_traversal_segment, _resolve_registered_roots
from codekit.sandbox_cli import (
    RUNNER_SOURCE,
    _decode_output,
    _truncate_str,
    build_runner_script,
    build_security_flags,
    check_image,
    docker_cmd,
    force_kill_and_remove,
    force_remove_container,
    probe_docker_daemon,
    reap_labeled_containers,
    run_subproc,
    to_mount_path,
)
from codekit.sandbox_types import (
    CodeTestCase,
    SandboxConfig,
    SandboxExecRequest,
    SandboxExecResult,
    SandboxPurpose,
    SandboxStatus,
)
from codekit.sources import is_safe_source_path, redact_source

_DAEMON_UNAVAILABLE_RE = re.compile(
    r"(cannot connect to the docker daemon|is the docker daemon running|npipe://|connection refused|"
    r"no such file or directory|the system cannot find the file specified|error during connect)",
    re.I,
)
_RESOURCE_EXCEEDED_RE = re.compile(
    r"(memoryerror|blockingioerror|resource temporarily unavailable|can't start new thread|"
    r"cannot allocate memory|killed)",
    re.I,
)
_RESERVED_WORK_FILES = frozenset({"runner.py", "payload.json"})
_CMD_META_TOKENS: tuple[str, ...] = ("\x00", "\n", "\r", ";", "|", "&", ">", "<", "`", "$(")


def _chmod_tree_readable(root: str) -> None:
    try:
        os.chmod(root, 0o755)
        for dir_path, dirs, files in os.walk(root):
            for d in dirs:
                os.chmod(os.path.join(dir_path, d), 0o755)
            for fn in files:
                os.chmod(os.path.join(dir_path, fn), 0o644)
    except OSError:
        pass


class DockerSandbox:
    """Ephemeral Docker container sandbox (networkless, read-only rootfs, bounded resources, zero leak)."""

    def __init__(self, config: SandboxConfig | None = None) -> None:
        self.config = config or SandboxConfig.from_settings()
        self._semaphore = asyncio.Semaphore(max(1, min(4, self.config.max_concurrent_containers)))
        self._backend: str | None = None
        self._last_probe: dict[str, Any] | None = None

    @property
    def is_available(self) -> bool:
        return self._backend in ("native", "wsl")

    @property
    def backend_mode(self) -> str | None:
        return self._backend

    def security_flags(self) -> list[str]:
        return build_security_flags(self.config)

    def docker_cmd(self, *args: str, backend: str | None = None) -> list[str]:
        return docker_cmd(self.config, backend or self._backend, *args)

    async def _run_subproc(
        self,
        cmd: list[str],
        *,
        stdin_bytes: bytes | None = None,
        timeout: float = 5.0,
    ) -> tuple[int, str, str]:
        return await run_subproc(cmd, stdin_bytes=stdin_bytes, timeout=timeout)

    async def probe(self) -> dict[str, Any]:
        backend, res = await probe_docker_daemon(self.config, runner=self._run_subproc)
        self._backend = backend
        self._last_probe = res
        return res

    async def _check_image(self, backend: str) -> bool:
        return await check_image(self.config, backend, runner=self._run_subproc)

    def validate_request(
        self,
        req: SandboxExecRequest,
        *,
        registered_repos: Mapping[str, str | Path] | Iterable[str | Path] | None = None,
    ) -> str | None:
        """Validate language, purpose, code bounds, read-only files, repo_dir, and command."""
        if req.language != "python":
            return f"Unsupported language: {req.language}"
        if req.purpose not in ("coding_question", "snippet_verify", "readonly_unittest"):
            return f"Disallowed sandbox purpose: {req.purpose}"
        if len(req.code) > self.config.max_code_chars:
            return f"Code length {len(req.code)} exceeds limit {self.config.max_code_chars}"
        if len(req.test_cases) > 20:
            return f"Test case count {len(req.test_cases)} exceeds limit 20"

        if req.read_only_files is not None:
            if len(req.read_only_files) > self.config.max_readonly_files:
                return f"read_only_files count {len(req.read_only_files)} exceeds limit {self.config.max_readonly_files}"
            total_bytes = 0
            for rel_path, content in req.read_only_files.items():
                if not isinstance(rel_path, str) or not isinstance(content, str):
                    return "Invalid read_only_files entry type"
                if rel_path in _RESERVED_WORK_FILES or not is_safe_source_path(rel_path):
                    return f"Unsafe read_only_files path blocked: {rel_path!r}"
                total_bytes += len(content.encode("utf-8", errors="replace"))
                if total_bytes > self.config.max_readonly_total_bytes:
                    return f"read_only_files total bytes exceeds limit {self.config.max_readonly_total_bytes}"

        repo_dir = getattr(req, "repo_dir", None)
        if repo_dir is not None:
            if not isinstance(repo_dir, str) or not repo_dir or "\x00" in repo_dir:
                return "Invalid repo_dir"
            try:
                repo_resolved = Path(repo_dir).resolve()
            except OSError as exc:
                return f"Invalid repo_dir: {exc}"
            if not repo_resolved.exists() or not repo_resolved.is_dir():
                return f"repo_dir does not exist: {repo_resolved}"
            if registered_repos is not None:
                allowed = _resolve_registered_roots(registered_repos)
                if repo_resolved not in allowed:
                    return f"Unregistered repo_dir blocked: {repo_resolved}"

        command = getattr(req, "command", None)
        if command is not None:
            if not isinstance(command, list) or not command or len(command) > 20:
                return "Sandbox command must be a non-empty list of 1..20 tokens"
            for idx, tok in enumerate(command):
                if not isinstance(tok, str) or not tok or len(tok) > 512:
                    return f"Invalid command token at index {idx}"
                if any(m in tok for m in _CMD_META_TOKENS):
                    return f"Disallowed shell/control token in command[{idx}]: {tok!r}"
                if _has_traversal_segment(tok):
                    return f"Path traversal blocked in command[{idx}]: {tok!r}"
        return None

    async def _to_mount_path(self, host_dir: str) -> str:
        return await to_mount_path(self.config, self._backend, host_dir, runner=self._run_subproc)

    async def force_kill_and_remove(self, container_name: str) -> bool:
        return await force_kill_and_remove(self.config, self._backend, container_name, runner=self._run_subproc)

    async def force_remove_container(self, container_name: str) -> bool:
        return await force_remove_container(self.config, self._backend, container_name, runner=self._run_subproc)

    async def reap_labeled_containers(self, *, name_prefix: str | None = None) -> int:
        if not self.is_available:
            probe = await self.probe()
            if not probe["docker_available"]:
                return 0
        return await reap_labeled_containers(
            self.config, self._backend, name_prefix=name_prefix, runner=self._run_subproc
        )

    def _parse_runner_output(
        self,
        *,
        rc: int,
        stdout: str,
        stderr: str,
        duration_ms: float,
        acquire_ms: float,
        exec_mode: str,
        container_name: str,
        cleaned_up: bool,
        docker_args_audit: list[str],
        command_mode: bool = False,
    ) -> SandboxExecResult:
        marker = "__CP_SANDBOX_JSON__:"
        envelope: dict[str, Any] | None = None
        kept_lines: list[str] = []
        if not command_mode:
            for line in stdout.splitlines():
                if line.startswith(marker):
                    try:
                        envelope = json.loads(line[len(marker):])
                        continue
                    except Exception:
                        pass
                kept_lines.append(line)
        else:
            kept_lines = stdout.splitlines()
        clean_stdout = redact_source("\n".join(kept_lines).strip())
        scrubbed_stderr = redact_source(stderr)

        if envelope is not None:
            env_out = redact_source(str(envelope.get("stdout") or ""))
            env_err = redact_source(str(envelope.get("stderr") or ""))
            combined_out = _truncate_str(env_out or clean_stdout, self.config.max_output_bytes)
            combined_err = _truncate_str(env_err or scrubbed_stderr, self.config.max_output_bytes)
            resource_exceeded = bool(envelope.get("resource_exceeded")) or rc == 137 or bool(
                _RESOURCE_EXCEEDED_RE.search(combined_err + "\n" + scrubbed_stderr)
            )
            if resource_exceeded:
                status, ok = "resource_exceeded", False
            elif envelope.get("ok"):
                status, ok = "passed", True
            else:
                status, ok = "failed", False
            return SandboxExecResult(
                ok=ok,
                status=status,
                exit_code=envelope.get("exit_code", rc),
                stdout=combined_out,
                stderr=combined_err,
                duration_ms=round(duration_ms, 2),
                acquire_ms=round(acquire_ms, 2),
                exec_mode=exec_mode,  # type: ignore[arg-type]
                container_name=container_name,
                cleaned_up=cleaned_up,
                passed_count=int(envelope.get("passed_count") or 0),
                total_count=int(envelope.get("total_count") or 0),
                test_results=list(envelope.get("test_results") or []),
                docker_args_audit=docker_args_audit,
            )

        combined_err = _truncate_str(scrubbed_stderr or ("" if command_mode and rc == 0 else clean_stdout), self.config.max_output_bytes)
        if _DAEMON_UNAVAILABLE_RE.search(combined_err):
            self._backend = "unavailable"
            status, ok = "unavailable", False
        elif rc == 137 or _RESOURCE_EXCEEDED_RE.search(combined_err):
            status, ok = "resource_exceeded", False
        elif command_mode and rc == 0:
            status, ok = "passed", True
        elif command_mode:
            status, ok = "failed", False
        else:
            status, ok = ("error" if rc != 0 else "failed"), False
        return SandboxExecResult(
            ok=ok,
            status=status,  # type: ignore[arg-type]
            exit_code=rc,
            stdout=_truncate_str(clean_stdout, self.config.max_output_bytes),
            stderr=combined_err,
            duration_ms=round(duration_ms, 2),
            acquire_ms=round(acquire_ms, 2),
            exec_mode=exec_mode,  # type: ignore[arg-type]
            container_name=container_name,
            cleaned_up=cleaned_up,
            passed_count=1 if (command_mode and ok) else 0,
            total_count=1 if command_mode else 0,
            docker_args_audit=docker_args_audit,
        )

    async def execute_cold(
        self,
        req: SandboxExecRequest,
        *,
        registered_repos: Mapping[str, str | Path] | Iterable[str | Path] | None = None,
    ) -> SandboxExecResult:
        """Cold-start isolated Docker execution with optional /repo:ro mount and zero leak."""
        block_reason = self.validate_request(req, registered_repos=registered_repos)
        sec_flags = self.security_flags()
        if block_reason is not None:
            return SandboxExecResult(
                ok=False,
                status="security_blocked",
                stderr=block_reason,
                cleaned_up=True,
                docker_args_audit=sec_flags,
            )

        probe_info = await self.probe()
        if not probe_info["docker_available"]:
            return SandboxExecResult(
                ok=False,
                status="unavailable",
                stderr=str(probe_info.get("error") or "Docker daemon unavailable"),
                cleaned_up=True,
                docker_args_audit=sec_flags,
            )

        effective_timeout = max(
            0.5,
            min(15.0, req.timeout_seconds if req.timeout_seconds is not None else self.config.timeout_seconds),
        )
        cname = f"cp-sandbox-cold-{uuid4().hex[:12]}"
        tmp_dir = tempfile.mkdtemp(prefix="cp_sbx_")
        t0 = time.perf_counter()
        command_mode = req.command is not None

        try:
            work_root = Path(tmp_dir)
            if not command_mode:
                (work_root / "runner.py").write_text(build_runner_script(), encoding="utf-8")
                payload_obj = {
                    "code": req.code,
                    "test_cases": [tc.model_dump() for tc in req.test_cases],
                    "stdin": req.stdin or "",
                    "has_readonly_files": bool(req.read_only_files),
                    "has_repo_dir": bool(req.repo_dir),
                    "max_output_bytes": self.config.max_output_bytes,
                }
                (work_root / "payload.json").write_text(json.dumps(payload_obj, ensure_ascii=False), encoding="utf-8")
            if req.read_only_files:
                files_root = work_root / "files"
                files_root.mkdir(parents=True, exist_ok=True)
                for rel_path, content in req.read_only_files.items():
                    target = files_root / rel_path
                    target.parent.mkdir(parents=True, exist_ok=True)
                    target.write_text(content, encoding="utf-8")
            _chmod_tree_readable(tmp_dir)

            docker_args = ["run", "--rm", "--name", cname, *sec_flags]
            if not command_mode or req.read_only_files:
                mount_src = await self._to_mount_path(tmp_dir)
                docker_args.extend(["-v", f"{mount_src}:/work:ro"])
            if req.repo_dir:
                repo_mount = await self._to_mount_path(str(Path(req.repo_dir).resolve()))
                docker_args.extend(["-v", f"{repo_mount}:/repo:ro"])
            if command_mode:
                workdir = "/repo" if req.repo_dir else ("/work/files" if req.read_only_files else "/tmp")
                docker_args.extend(["-w", workdir, self.config.image, *(req.command or [])])
            else:
                docker_args.extend([self.config.image, "python", "-I", "/work/runner.py"])
            cmd = self.docker_cmd(*docker_args)

            async with self._semaphore:
                exec_t0 = time.perf_counter()
                acquire_ms = (exec_t0 - t0) * 1000.0
                win_extra = (
                    {"creationflags": getattr(subprocess, "CREATE_NO_WINDOW", 0)}
                    if sys.platform == "win32"
                    else {}
                )
                proc = await asyncio.create_subprocess_exec(
                    *cmd,
                    stdin=asyncio.subprocess.DEVNULL,
                    stdout=asyncio.subprocess.PIPE,
                    stderr=asyncio.subprocess.PIPE,
                    **win_extra,
                )
                try:
                    async with asyncio.timeout(effective_timeout):
                        out_b, err_b = await proc.communicate()
                    rc = int(proc.returncode or 0)
                    duration_ms = (time.perf_counter() - exec_t0) * 1000.0
                    cleaned_up = await self.force_remove_container(cname)
                    return self._parse_runner_output(
                        rc=rc,
                        stdout=_decode_output(out_b),
                        stderr=_decode_output(err_b),
                        duration_ms=duration_ms,
                        acquire_ms=acquire_ms,
                        exec_mode="cold",
                        container_name=cname,
                        cleaned_up=cleaned_up,
                        docker_args_audit=docker_args,
                        command_mode=command_mode,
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
                    cleaned_up = await self.force_kill_and_remove(cname)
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
                        exec_mode="cold",
                        container_name=cname,
                        cleaned_up=cleaned_up,
                        total_count=len(req.test_cases),
                        docker_args_audit=docker_args,
                    )
        finally:
            await self.force_remove_container(cname)
            shutil.rmtree(tmp_dir, ignore_errors=True)


from codekit.sandbox_pool import (  # noqa: E402
    DockerWarmPool,
    get_warm_pool,
    shutdown_warm_pool,
)


__all__ = [
    "CodeTestCase",
    "DockerSandbox",
    "DockerWarmPool",
    "RUNNER_SOURCE",
    "SandboxConfig",
    "SandboxExecRequest",
    "SandboxExecResult",
    "SandboxPurpose",
    "SandboxStatus",
    "build_runner_script",
    "build_security_flags",
    "check_image",
    "docker_cmd",
    "force_kill_and_remove",
    "force_remove_container",
    "get_warm_pool",
    "is_safe_source_path",
    "probe_docker_daemon",
    "reap_labeled_containers",
    "run_subproc",
    "shutdown_warm_pool",
    "to_mount_path",
]
