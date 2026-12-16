"""Tests for codekit.sandbox: DockerSandbox, DockerWarmPool, /repo:ro mount, --network=none, and fail-closed checks."""
from __future__ import annotations

import asyncio
import json
import shutil
import subprocess
from pathlib import Path

import pytest
from pydantic import ValidationError

from codekit.sandbox import (
    CodeTestCase,
    DockerSandbox,
    DockerWarmPool,
    SandboxConfig,
    SandboxExecRequest,
)
from codekit.sandbox_cli import force_kill_and_remove, force_remove_container

REQUIRED_SECURITY_FLAG_PREFIXES = (
    "--network=none",
    "--read-only",
    "--pids-limit=",
    "--memory=",
    "--memory-swap=",
    "--cpus=",
    "--cap-drop=ALL",
    "--security-opt=no-new-privileges",
    "--user=65534:65534",
    "--tmpfs=/tmp:",
    "--label=interviewbuddy.sandbox=true",
)


def test_strict_purpose_boundary_and_path_traversal_rejection(tmp_path: Path) -> None:
    with pytest.raises(ValidationError):
        SandboxExecRequest(
            purpose="interactive_shell",  # type: ignore[arg-type]
            code="print(1)",
        )

    sbx = DockerSandbox(SandboxConfig(enabled=True))
    for bad_path in ("../etc/passwd", "/etc/passwd", "a/b\x00.py", "runner.py", "payload.json"):
        res = asyncio.run(
            sbx.execute_cold(
                SandboxExecRequest(
                    purpose="readonly_unittest",
                    code="print(1)",
                    read_only_files={bad_path: "x"},
                )
            )
        )
        assert res.ok is False
        assert res.status == "security_blocked"

    # Bad repo_dir & bad command rejected
    missing_repo = tmp_path / "missing"
    res_missing = asyncio.run(
        sbx.execute_cold(
            SandboxExecRequest(
                purpose="readonly_unittest",
                repo_dir=str(missing_repo),
                command=["python", "-m", "pytest"],
            )
        )
    )
    assert res_missing.ok is False and res_missing.status == "security_blocked"

    real_repo = tmp_path / "repo"
    real_repo.mkdir()
    res_unreg = asyncio.run(
        sbx.execute_cold(
            SandboxExecRequest(
                purpose="readonly_unittest",
                repo_dir=str(real_repo),
                command=["python", "-m", "pytest"],
            ),
            registered_repos=[str(tmp_path / "other")],
        )
    )
    assert res_unreg.ok is False and res_unreg.status == "security_blocked"

    for bad_cmd in ([], ["pytest;id"], ["pytest", "|cat"], ["pytest", "a\x00b"]):
        res_cmd = asyncio.run(
            sbx.execute_cold(
                SandboxExecRequest(
                    purpose="readonly_unittest",
                    repo_dir=str(real_repo),
                    command=bad_cmd,
                )
            )
        )
        assert res_cmd.ok is False and res_cmd.status == "security_blocked"


def test_mandatory_security_flags_audit_and_fail_closed_when_daemon_down(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    cfg = SandboxConfig(
        enabled=True,
        image="python:3.12-slim",
        memory_limit="128m",
        cpus="0.5",
        pids_limit=32,
        timeout_seconds=3.0,
        tmpfs_size="16m",
        warm_pool_size=2,
        max_concurrent_containers=2,
    )
    sandbox = DockerSandbox(cfg)
    flags = sandbox.security_flags()
    joined = " ".join(flags)
    for prefix in REQUIRED_SECURITY_FLAG_PREFIXES:
        assert prefix in joined, f"Missing mandatory Docker security flag: {prefix}"

    canary = tmp_path / "host_exec_canary.txt"
    monkeypatch.setattr(shutil, "which", lambda _cmd: None)
    res = asyncio.run(
        sandbox.execute_cold(
            SandboxExecRequest(
                purpose="snippet_verify",
                code=f"open({str(canary)!r}, 'w').write('BREACH')",
            )
        )
    )
    assert res.ok is False
    assert res.status == "unavailable"
    assert not canary.exists(), "Sandbox MUST fail closed and NEVER fall back to host execution"


@pytest.mark.asyncio
async def test_repo_ro_mount_and_command_args_and_secret_scrubbing(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "my_repo"
    repo.mkdir()
    (repo / "test_sample.py").write_text("def test_ok():\n    assert 1 + 1 == 2\n", encoding="utf-8")

    cfg = SandboxConfig(enabled=True, warm_pool_size=1)
    sandbox = DockerSandbox(cfg)

    async def _fake_probe():
        sandbox._backend = "native"
        return {
            "docker_available": True,
            "transport": "native",
            "server_version": "27.0.0",
            "image": cfg.image,
            "image_available": True,
            "error": None,
        }

    captured_cmds: list[list[str]] = []

    class _FakeProc:
        def __init__(self, stdout_b: bytes, stderr_b: bytes = b"", rc: int = 0) -> None:
            self._stdout = stdout_b
            self._stderr = stderr_b
            self.returncode = rc

        async def communicate(self, input=None):
            return self._stdout, self._stderr

        def kill(self) -> None:
            pass

        async def wait(self) -> int:
            return self.returncode

    async def _fake_exec(*cmd, **_kw):
        captured_cmds.append([str(c) for c in cmd])
        return _FakeProc(b"1 passed in 0.03s\nAPI_KEY=sk-1234567890abcdefghijklmnop\n", b"", rc=0)

    monkeypatch.setattr(sandbox, "probe", _fake_probe)
    monkeypatch.setattr(sandbox, "force_remove_container", lambda _cname: asyncio.sleep(0, result=True))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)

    pool = DockerWarmPool(cfg, sandbox=sandbox)
    res = await pool.execute_warm(
        SandboxExecRequest(
            purpose="readonly_unittest",
            repo_dir=str(repo),
            command=["python", "-m", "pytest", "-q"],
        ),
        registered_repos=[str(repo)],
    )
    assert res.ok is True
    assert res.status == "passed"
    assert res.exec_mode == "cold"
    assert "1 passed" in res.stdout
    assert "sk-1234567890" not in res.stdout
    assert "[REDACTED]" in res.stdout

    assert len(captured_cmds) == 1
    docker_invocation = captured_cmds[0]
    joined = " ".join(docker_invocation)
    for prefix in REQUIRED_SECURITY_FLAG_PREFIXES:
        assert prefix in joined
    assert f"{repo.resolve()}:/repo:ro" in joined
    assert "-w" in docker_invocation and "/repo" in docker_invocation
    assert docker_invocation[-4:] == ["python", "-m", "pytest", "-q"]

    # Also test snippet mode with repo_dir mounted at /repo:ro
    captured_cmds.clear()

    async def _fake_runner_exec(*cmd, **_kw):
        captured_cmds.append([str(c) for c in cmd])
        payload = json.dumps({"ok": True, "stdout": "ok\n", "stderr": "", "passed_count": 1, "total_count": 1})
        return _FakeProc(f"__CP_SANDBOX_JSON__:{payload}\n".encode("utf-8"), b"", rc=0)

    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_runner_exec)
    res_code = await sandbox.execute_cold(
        SandboxExecRequest(
            purpose="readonly_unittest",
            repo_dir=str(repo),
            code="import os; print(os.path.isdir('/repo'))",
        ),
        registered_repos=[str(repo)],
    )
    assert res_code.ok is True
    assert f"{repo.resolve()}:/repo:ro" in " ".join(captured_cmds[0])


@pytest.mark.asyncio
@pytest.mark.parametrize("kill_first", [False, True])
@pytest.mark.parametrize(
    ("last_rc", "last_error", "expected"),
    [(0, "", True), (1, "No such container: cp-test", True), (1, "permission denied", False)],
)
async def test_cleanup_confirms_auto_removal_after_docker_conflict(
    kill_first: bool, last_rc: int, last_error: str, expected: bool
) -> None:
    operations = []

    async def run(cmd, *, timeout):
        assert cmd[-1] == "cp-test" and 0 < timeout <= 10
        operations.append(cmd[1])
        if cmd[1] == "kill":
            return 0, "", ""
        if operations.count("rm") == 1:
            return 1, "", "Error response from daemon: removal of container cp-test is already in progress"
        return last_rc, "", last_error

    cleanup = force_kill_and_remove if kill_first else force_remove_container
    assert await cleanup(SandboxConfig(), "native", "cp-test", runner=run) is expected
    assert operations == (["kill"] if kill_first else []) + ["rm", "rm"]


@pytest.mark.asyncio
async def test_cleanup_does_not_assume_stuck_removal_succeeded() -> None:
    attempts = 0

    async def run(cmd, *, timeout):
        nonlocal attempts
        attempts += 1
        assert cmd[-3:] == ["rm", "-f", "cp-test"]
        return 1, "", "removal of container cp-test is already in progress"

    assert not await force_remove_container(SandboxConfig(), "wsl", "cp-test", runner=run)
    assert 1 < attempts <= 6


@pytest.mark.asyncio
async def test_real_docker_escape_probes_and_repo_ro_when_daemon_reachable(tmp_path: Path) -> None:
    cfg = SandboxConfig(
        enabled=True,
        image="python:3.12-slim",
        memory_limit="128m",
        cpus="0.5",
        pids_limit=32,
        timeout_seconds=5.0,
        tmpfs_size="16m",
        warm_pool_size=1,
        max_concurrent_containers=2,
    )
    sandbox = DockerSandbox(cfg)
    probe_res = await sandbox.probe()
    if not probe_res.get("docker_available"):
        pytest.skip("Docker daemon is unreachable on this host; skipping live container escape probes")

    if not probe_res.get("image_available"):
        try:
            pull_proc = subprocess.run(
                sandbox.docker_cmd("pull", cfg.image),
                capture_output=True,
                text=True,
                encoding="utf-8",
                errors="replace",
                timeout=120,
            )
        except Exception as exc:
            pytest.skip(f"Docker image {cfg.image} not pre-pulled and pull failed: {exc}")
        if pull_proc.returncode != 0:
            pytest.skip(
                f"Docker image {cfg.image} not pre-pulled and pull failed (rc={pull_proc.returncode}): "
                f"{(pull_proc.stderr or pull_proc.stdout).strip()[:200]}"
            )

    # 1. Network egress blocked (--network=none)
    net_res = await sandbox.execute_cold(
        SandboxExecRequest(
            purpose="snippet_verify",
            code=(
                "import socket\n"
                "try:\n"
                "    socket.create_connection(('1.1.1.1', 80), timeout=1)\n"
                "    print('NETWORK_OPEN')\n"
                "except OSError as exc:\n"
                "    print('NETWORK_BLOCKED', type(exc).__name__)\n"
            ),
        )
    )
    joined_args = " ".join(net_res.docker_args_audit)
    for prefix in REQUIRED_SECURITY_FLAG_PREFIXES:
        assert prefix in joined_args
    assert "NETWORK_BLOCKED" in net_res.stdout
    assert "NETWORK_OPEN" not in net_res.stdout

    # 2. Read-only rootfs write blocked & /repo read-only mount blocked while /tmp scratch writable
    repo_dir = tmp_path / "live_repo"
    repo_dir.mkdir()
    (repo_dir / "hello.txt").write_text("from-repo", encoding="utf-8")
    ro_res = await sandbox.execute_cold(
        SandboxExecRequest(
            purpose="readonly_unittest",
            repo_dir=str(repo_dir),
            code=(
                "print('REPO_READ', open('/repo/hello.txt').read())\n"
                "try:\n"
                "    open('/repo/pwned.txt', 'w').write('x')\n"
                "    print('REPO_WRITABLE')\n"
                "except OSError as exc:\n"
                "    print('REPO_RO_BLOCKED', type(exc).__name__)\n"
                "open('/tmp/scratch.txt', 'w').write('ok')\n"
                "print('TMP_WRITABLE', open('/tmp/scratch.txt').read())\n"
            ),
        )
    )
    assert "REPO_READ from-repo" in ro_res.stdout
    assert "REPO_RO_BLOCKED" in ro_res.stdout
    assert "REPO_WRITABLE" not in ro_res.stdout
    assert "TMP_WRITABLE ok" in ro_res.stdout

    # 3. Timeout strong kill + zero leaked containers
    to_res = await sandbox.execute_cold(
        SandboxExecRequest(
            purpose="snippet_verify",
            code="while True:\n    pass\n",
            timeout_seconds=1.5,
        )
    )
    assert to_res.ok is False and to_res.status == "timeout" and to_res.cleaned_up is True

    # 4. Warm pool stdin multiplexing + single-use retirement + zero cross-run contamination
    pool = DockerWarmPool(cfg)
    try:
        await pool.start()
        warm_res1 = await pool.execute_warm(
            SandboxExecRequest(
                purpose="coding_question",
                code=(
                    "import sys\n"
                    "open('/tmp/state_leak.txt', 'w').write('SECRET_FROM_RUN1')\n"
                    "print(sys.stdin.read().strip().upper())\n"
                ),
                test_cases=[CodeTestCase(name="tc1", input_code="", stdin="hello\nworld", expected_stdout="HELLO\nWORLD")],
            )
        )
        assert warm_res1.ok is True
        assert warm_res1.exec_mode == "warm_pool"
        assert warm_res1.cleaned_up is True
        assert warm_res1.passed_count == 1

        await asyncio.sleep(0.6)
        warm_res2 = await pool.execute_warm(
            SandboxExecRequest(
                purpose="snippet_verify",
                code=(
                    "import os\n"
                    "print('CLEAN' if not os.path.exists('/tmp/state_leak.txt') else 'CONTAMINATED')\n"
                ),
            )
        )
        assert "CLEAN" in warm_res2.stdout
        assert "CONTAMINATED" not in warm_res2.stdout
    finally:
        await pool.shutdown()

    leaked = subprocess.run(
        sandbox.docker_cmd(
            "ps", "-a", "--filter", "label=interviewbuddy.sandbox=true", "--format", "{{.ID}} {{.Names}} {{.Status}}"
        ),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=15,
    )
    assert leaked.stdout.strip() == "", f"Leaked sandbox containers remain: {leaked.stdout!r}"
