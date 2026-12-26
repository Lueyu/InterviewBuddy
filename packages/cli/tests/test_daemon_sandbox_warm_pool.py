"""Tests for Edge CLI DaemonSandboxPoolManager and DockerWarmPool integration."""
from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from codekit.sandbox_pool import DockerWarmPool
from codekit.sandbox_types import SandboxConfig, SandboxExecRequest, SandboxExecResult
from interviewbuddy_cli.daemon_sandbox_pool import DaemonSandboxPoolManager
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
from interviewbuddy_cli.device_agent import _build_sandbox_verify_request
from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy, save_device_policy


class _FakeWarmPool:
    def __init__(self) -> None:
        self.config = SandboxConfig(enabled=True, warm_pool_size=2)
        self.started = False
        self.shutdown_called = False
        self.ready_count = 2
        self.requests: list[SandboxExecRequest] = []
        self.loop_ids: list[int] = []

    async def start(self) -> dict:
        self.started = True
        return {"docker_available": True, "image_available": True}

    async def execute_warm(self, req: SandboxExecRequest, *, registered_repos=None) -> SandboxExecResult:
        self.requests.append(req)
        self.loop_ids.append(id(asyncio.get_running_loop()))
        mode = "cold" if (req.read_only_files or req.repo_dir or req.command) else "warm_pool"
        return SandboxExecResult(
            ok=True,
            status="passed",
            exit_code=0,
            stdout="1 passed",
            stderr="",
            duration_ms=9.4,
            acquire_ms=1.2 if mode == "warm_pool" else 0.0,
            exec_mode=mode,
            passed_count=max(1, len(req.test_cases)),
            total_count=max(1, len(req.test_cases)),
            cleaned_up=True,
            test_results=[{"name": "basic", "passed": True}],
        )

    async def shutdown(self) -> None:
        self.shutdown_called = True
        self.ready_count = 0


def test_build_sandbox_verify_request_coerces_nullable_stdin_and_input_code() -> None:
    req = _build_sandbox_verify_request(
        {
            "params": {
                "purpose": "snippet_verify",
                "code": "def add(a, b): return a + b",
                "test_cases": [
                    {"name": "c1", "stdin": None, "input_code": None, "assert_expr": "add(1, 2) == 3"}
                ],
            }
        }
    )
    assert len(req.test_cases) == 1
    assert req.test_cases[0].stdin == ""
    assert req.test_cases[0].input_code == ""


@pytest.mark.asyncio
async def test_daemon_sandbox_run_uses_warm_pool_on_daemon_loop_and_reaps_on_close(tmp_path: Path) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    pol = load_device_policy(ib_home)
    pol["policy_mode"] = "workspace"
    save_device_policy(ib_home, pol)

    fake_pool = _FakeWarmPool()
    client = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:8000",
        device_token="ib_dev_warm_pool_test_token",
        enable_offline_drain=False,
        docker_probe=lambda: True,
        sandbox_pool=fake_pool,
    )
    daemon_loop_id = id(asyncio.get_running_loop())

    res_warm = await client._rpc_sandbox_run(
        "req_warm_1",
        {
            "task_kind": "sandbox.verify_code",
            "purpose": "snippet_verify",
            "language": "python",
            "code": "def add(a, b): return a + b",
            "test_cases": [{"name": "basic", "stdin": None, "assert_expr": "add(2, 3) == 5"}],
        },
    )
    assert fake_pool.started is True
    assert res_warm["ok"] is True
    assert res_warm["exec_mode"] == "warm_pool"
    assert res_warm["acquire_ms"] == 1.2
    assert res_warm["passed_count"] == 1
    assert fake_pool.loop_ids == [daemon_loop_id]

    res_cold = await client._rpc_sandbox_run(
        "req_cold_2",
        {
            "task_kind": "sandbox.verify_code",
            "purpose": "readonly_unittest",
            "language": "python",
            "code": "import helper; assert helper.X == 1",
            "read_only_files": {"helper.py": "X = 1\n"},
        },
    )
    assert res_cold["ok"] is True
    assert res_cold["exec_mode"] == "cold"

    await client.close()
    assert fake_pool.shutdown_called is True


@pytest.mark.asyncio
async def test_run_forever_cancellation_always_shuts_down_warm_pool(tmp_path: Path, monkeypatch) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib")
    fake_pool = _FakeWarmPool()
    client = EdgeDaemonWsClient(
        ib_home=ib_home,
        server_url="http://127.0.0.1:8000",
        device_token="ib_dev_cancel_reap_token",
        enable_offline_drain=False,
        docker_probe=lambda: True,
        sandbox_pool=fake_pool,
    )
    entered = asyncio.Event()

    async def _hang_connect() -> None:
        entered.set()
        await asyncio.sleep(60.0)

    monkeypatch.setattr(client, "_connect_and_serve", _hang_connect)
    task = asyncio.create_task(client.run_forever())
    await entered.wait()
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert fake_pool.shutdown_called is True


@pytest.mark.asyncio
async def test_warm_pool_manager_missing_image_fails_closed_without_pull_and_recovers(monkeypatch) -> None:
    image_ready = False
    execute_warm_calls = 0

    class _StubSandbox:
        async def probe(self) -> dict:
            return {"docker_available": True, "image_available": image_ready}

    class _StubPool:
        def __init__(self, _cfg=None) -> None:
            self.config = SandboxConfig(enabled=True, warm_pool_size=2)
            self.sandbox = _StubSandbox()
            self.ready_count = 0
            self.start_calls = 0

        async def start(self) -> dict:
            self.start_calls += 1
            self.ready_count = 2
            return {"docker_available": True, "image_available": image_ready}

        async def execute_warm(self, req: SandboxExecRequest, *, registered_repos=None) -> SandboxExecResult:
            nonlocal execute_warm_calls
            execute_warm_calls += 1
            return SandboxExecResult(
                ok=True,
                status="passed",
                exit_code=0,
                stdout="ok",
                stderr="",
                duration_ms=4.0,
                acquire_ms=0.8,
                exec_mode="warm_pool",
                passed_count=1,
                total_count=1,
                cleaned_up=True,
            )

        async def shutdown(self) -> None:
            self.ready_count = 0

    from interviewbuddy_cli import daemon_sandbox_pool as dsp

    monkeypatch.setattr(dsp, "DockerWarmPool", _StubPool)
    mgr = DaemonSandboxPoolManager(enabled=True)
    req = SandboxExecRequest(purpose="snippet_verify", language="python", code="print(1)")

    # Image missing locally -> returns unavailable immediately without calling start() or execute_warm().
    res1 = await mgr.execute_verify_code(req)
    assert res1.ok is False
    assert res1.status == "unavailable"
    assert "docker pull" in res1.stderr
    assert execute_warm_calls == 0

    # Later user pulls image -> manager recovers cleanly without restarting daemon!
    image_ready = True
    res2 = await mgr.execute_verify_code(req)
    assert res2.ok is True
    assert res2.exec_mode == "warm_pool"
    assert execute_warm_calls == 1
    await mgr.shutdown()

    # Post-shutdown fails closed cleanly without recreating pool.
    res3 = await mgr.execute_verify_code(req)
    assert res3.ok is False
    assert res3.status == "unavailable"


@pytest.mark.asyncio
async def test_real_docker_warm_pool_falls_back_to_cold_for_read_only_files_without_docker() -> None:
    pool = DockerWarmPool(SandboxConfig(enabled=True, warm_pool_size=2))
    called_cold: list[SandboxExecRequest] = []

    async def _fake_cold(req: SandboxExecRequest, *, registered_repos=None) -> SandboxExecResult:
        called_cold.append(req)
        return SandboxExecResult(
            ok=True,
            status="passed",
            exit_code=0,
            stdout="ok",
            stderr="",
            duration_ms=5.0,
            exec_mode="cold",
            cleaned_up=True,
        )

    pool.sandbox.execute_cold = _fake_cold  # type: ignore[method-assign]
    req = SandboxExecRequest(
        purpose="readonly_unittest",
        language="python",
        code="print(1)",
        read_only_files={"helper.py": "X = 1\n"},
    )
    res = await pool.execute_warm(req)
    assert res.ok is True
    assert res.exec_mode == "cold"
    assert len(called_cold) == 1
    await pool.shutdown()
