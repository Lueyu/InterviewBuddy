"""Regression tests for Edge WSS rpc_cancel emission and inner/outer RPC timeout budget alignment."""
from __future__ import annotations

import asyncio
import subprocess
import sys
from pathlib import Path
from typing import Any

import pytest

_REPO_ROOT = Path(__file__).resolve().parents[2]
for _pkg in (_REPO_ROOT / "packages" / "cli", _REPO_ROOT / "packages" / "codekit"):
    if str(_pkg) not in sys.path:
        sys.path.insert(0, str(_pkg))

from codekit import fast_repo  # noqa: E402
from interviewbuddy_cli import daemon_ws  # noqa: E402
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient  # noqa: E402

from app.domains.devices.ws_hub import EdgeWsHub  # noqa: E402


async def _register_hub_device(
    hub: EdgeWsHub,
    *,
    device_id: int = 901,
    workspace_id: int = 42,
    sent_frames: list[dict[str, Any]],
    fail_on_cancel: bool = False,
) -> Any:
    async def _send(payload: dict[str, Any]) -> None:
        sent_frames.append(dict(payload))
        if fail_on_cancel and payload.get("type") == "rpc_cancel":
            raise RuntimeError("socket closed during cancel")

    async def _close(_code: int, _reason: str) -> None:
        return None

    conn = await hub.register_connection(
        device_id=device_id,
        workspace_id=workspace_id,
        account_id=1,
        device_name="test-edge",
        capabilities=["source_disclosure_v1"],
        send_json=_send,
        close_ws=_close,
    )
    conn.rpc_methods = ["search_text", "fast_search", "read_symbol_slice", "read_slices"]
    return conn


@pytest.mark.asyncio
async def test_dispatch_rpc_timeout_sends_rpc_cancel_and_clears_pending() -> None:
    hub = EdgeWsHub()
    sent: list[dict[str, Any]] = []
    await _register_hub_device(hub, sent_frames=sent)

    res = await hub.dispatch_rpc(
        workspace_id=42,
        method="search_text",
        params={"repo": "demo", "query": "idle_timeout"},
        timeout_ms=50,
        allow_cloud_source_opt_in=True,
    )
    assert res["ok"] is False
    assert res["error_code"] == "EDGE_RPC_TIMEOUT"
    assert hub._pending_rpcs == {}
    req_frame = next(f for f in sent if f.get("type") == "rpc_request")
    cancel_frames = [f for f in sent if f.get("type") == "rpc_cancel"]
    assert cancel_frames == [{"type": "rpc_cancel", "request_id": req_frame["request_id"]}]


@pytest.mark.asyncio
async def test_dispatch_rpc_cancelled_sends_rpc_cancel_and_reraises() -> None:
    hub = EdgeWsHub()
    sent: list[dict[str, Any]] = []
    await _register_hub_device(hub, sent_frames=sent)

    task = asyncio.create_task(
        hub.dispatch_rpc(
            workspace_id=42,
            method="read_symbol_slice",
            params={"repo": "demo", "symbol": "foo"},
            timeout_ms=5_000,
            allow_cloud_source_opt_in=True,
        )
    )
    for _ in range(50):
        if any(f.get("type") == "rpc_request" for f in sent):
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task

    assert hub._pending_rpcs == {}
    req_frame = next(f for f in sent if f.get("type") == "rpc_request")
    cancel_frames = [f for f in sent if f.get("type") == "rpc_cancel"]
    assert cancel_frames == [{"type": "rpc_cancel", "request_id": req_frame["request_id"]}]


@pytest.mark.asyncio
async def test_dispatch_rpc_cancel_send_error_does_not_mask_timeout_or_cancellation() -> None:
    hub = EdgeWsHub()
    sent: list[dict[str, Any]] = []
    await _register_hub_device(hub, sent_frames=sent, fail_on_cancel=True)

    res = await hub.dispatch_rpc(
        workspace_id=42,
        method="search_text",
        params={"repo": "demo", "query": "x"},
        timeout_ms=40,
        allow_cloud_source_opt_in=True,
    )
    assert res["error_code"] == "EDGE_RPC_TIMEOUT"
    assert any(f.get("type") == "rpc_cancel" for f in sent)
    assert hub._pending_rpcs == {}

    sent.clear()
    task = asyncio.create_task(
        hub.dispatch_rpc(
            workspace_id=42,
            method="search_text",
            params={"repo": "demo", "query": "y"},
            timeout_ms=5_000,
            allow_cloud_source_opt_in=True,
        )
    )
    for _ in range(50):
        if any(f.get("type") == "rpc_request" for f in sent):
            break
        await asyncio.sleep(0.005)
    task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await task
    assert any(f.get("type") == "rpc_cancel" for f in sent)
    assert hub._pending_rpcs == {}


@pytest.mark.asyncio
async def test_hub_cancel_frame_cancels_daemon_inflight_rpc_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    daemon = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    daemon.ib_home = tmp_path / "ib"
    daemon.home_dir = tmp_path / "profile"
    daemon._ws = object()
    daemon._local_connect_seq = 1
    daemon._connection_epoch = 1
    daemon._active_tasks = set()
    daemon._rpc_tasks = {}
    daemon._pending_approvals = {}
    daemon.keychain = None

    started = asyncio.Event()
    cancelled = asyncio.Event()
    outbound: list[dict[str, Any]] = []

    async def _daemon_send(payload: dict[str, Any]) -> None:
        outbound.append(dict(payload))

    daemon._send_json = _daemon_send

    async def _slow_search(*_args: Any, **_kwargs: Any) -> dict[str, Any]:
        started.set()
        try:
            await asyncio.sleep(30.0)
            return {"matches": []}
        except asyncio.CancelledError:
            cancelled.set()
            raise

    monkeypatch.setattr(daemon, "_rpc_search_text", _slow_search)

    hub = EdgeWsHub()
    hub_sent: list[dict[str, Any]] = []

    async def _hub_send(payload: dict[str, Any]) -> None:
        hub_sent.append(dict(payload))
        await daemon._dispatch_incoming_frame(dict(payload))

    async def _close(_code: int, _reason: str) -> None:
        return None

    conn = await hub.register_connection(
        device_id=902,
        workspace_id=42,
        account_id=1,
        device_name="test-edge",
        capabilities=["source_disclosure_v1"],
        send_json=_hub_send,
        close_ws=_close,
    )
    conn.rpc_methods = ["search_text"]

    res = await hub.dispatch_rpc(
        workspace_id=42,
        method="search_text",
        params={"repo": "demo", "query": "slow"},
        timeout_ms=100,
        allow_cloud_source_opt_in=True,
    )
    assert res["error_code"] == "EDGE_RPC_TIMEOUT"
    await asyncio.wait_for(started.wait(), timeout=2.0)
    await asyncio.wait_for(cancelled.wait(), timeout=2.0)
    assert any(f.get("type") == "rpc_cancel" for f in hub_sent)
    assert not any(f.get("type") in {"rpc_result", "rpc_error"} for f in outbound)


def _make_stub_daemon(tmp_path: Path, repo: Path) -> EdgeDaemonWsClient:
    daemon = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    daemon.ib_home = tmp_path / "ib"
    daemon.home_dir = tmp_path / "profile"
    daemon._ws = object()
    daemon._local_connect_seq = 1
    daemon._connection_epoch = 1
    daemon._active_tasks = set()
    daemon._rpc_tasks = {}
    daemon._pending_approvals = {}
    daemon.keychain = None

    async def _granted(**_kw: Any) -> tuple[Path, Path | None, None]:
        return repo.resolve(), None, None

    daemon._check_repo_policy_and_ask = _granted
    return daemon


@pytest.mark.asyncio
async def test_read_symbol_slice_shares_inner_grep_budget_strictly_under_outer_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "symrepo"
    repo.mkdir()
    daemon = _make_stub_daemon(tmp_path, repo)
    outbound: list[dict[str, Any]] = []

    async def _send(payload: dict[str, Any]) -> None:
        outbound.append(dict(payload))

    daemon._send_json = _send

    clock = [100.0]
    seen_timeouts: list[float] = []

    def _fake_monotonic() -> float:
        return clock[0]

    def _fake_grep(_root: Path, _query: str, **kwargs: Any) -> dict[str, Any]:
        seen_timeouts.append(float(kwargs["timeout"]))
        clock[0] += 11.0
        return {"ok": True, "matches": [], "engine": "git_grep"}

    monkeypatch.setattr("interviewbuddy_cli.daemon_rpc_search.time.monotonic", _fake_monotonic)
    monkeypatch.setattr(daemon_ws, "fast_grep_repo", _fake_grep)

    await daemon._handle_rpc_request(
        {
            "type": "rpc_request",
            "request_id": "req_sym_15s",
            "method": "read_symbol_slice",
            "connection_epoch": 1,
            "timeout_ms": 15_000,
            "params": {"repo": repo.name, "symbol": "MissingSymbol"},
        }
    )
    assert len(seen_timeouts) == 2
    assert seen_timeouts[0] <= 13.0, f"first grep timeout {seen_timeouts[0]} leaves insufficient margin under 15s"
    assert seen_timeouts[1] <= 2.1, f"second grep timeout {seen_timeouts[1]} exceeded shared inner deadline"
    assert outbound[-1]["error_code"] == "SYMBOL_NOT_FOUND"

    # Case 2: tighter batch rem_ms=4000 -> first grep consumes full budget -> second grep must NOT run!
    seen_timeouts.clear()
    outbound.clear()
    clock[0] = 200.0

    def _slow_first_grep(_root: Path, _query: str, **kwargs: Any) -> dict[str, Any]:
        seen_timeouts.append(float(kwargs["timeout"]))
        clock[0] += 4.0
        return {"ok": True, "matches": [], "engine": "git_grep"}

    monkeypatch.setattr(daemon_ws, "fast_grep_repo", _slow_first_grep)
    await daemon._handle_rpc_request(
        {
            "type": "rpc_request",
            "request_id": "req_sym_4s",
            "method": "read_symbol_slice",
            "connection_epoch": 1,
            "timeout_ms": 4_000,
            "params": {"repo": repo.name, "symbol": "MissingSymbol"},
        }
    )
    assert len(seen_timeouts) == 1, f"expected 2nd grep skipped after budget exhausted, got {seen_timeouts}"
    assert seen_timeouts[0] < 4.0
    assert outbound[-1]["error_code"] == "GREP_TIMEOUT"


@pytest.mark.asyncio
async def test_read_symbol_slice_accounts_for_ask_policy_wait_before_grep(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "askrepo"
    repo.mkdir()
    daemon = _make_stub_daemon(tmp_path, repo)
    outbound: list[dict[str, Any]] = []

    async def _send(payload: dict[str, Any]) -> None:
        outbound.append(dict(payload))

    daemon._send_json = _send
    clock = [50.0]

    async def _slow_ask(**_kw: Any) -> tuple[Path, Path | None, None]:
        clock[0] += 60.0
        return repo.resolve(), None, None

    seen_timeouts: list[float] = []

    def _spy_grep(_root: Path, _query: str, **kwargs: Any) -> dict[str, Any]:
        seen_timeouts.append(float(kwargs["timeout"]))
        return {"ok": True, "matches": [], "engine": "git_grep"}

    daemon._check_repo_policy_and_ask = _slow_ask
    monkeypatch.setattr("interviewbuddy_cli.daemon_rpc_search.time.monotonic", lambda: clock[0])
    monkeypatch.setattr(daemon_ws, "fast_grep_repo", _spy_grep)

    await daemon._handle_rpc_request(
        {
            "type": "rpc_request",
            "request_id": "req_ask",
            "method": "read_symbol_slice",
            "connection_epoch": 1,
            "timeout_ms": 65_000,
            "params": {"repo": repo.name, "symbol": "Missing"},
        }
    )
    assert seen_timeouts and seen_timeouts[0] <= 3.1, f"grep ignored 60s policy wait: {seen_timeouts}"


@pytest.mark.asyncio
async def test_search_text_and_fast_search_clamp_inner_timeout_to_rpc_frame(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "srchrepo"
    repo.mkdir()
    (repo / "a.py").write_text("idle_timeout = 1\n", encoding="utf-8")
    daemon = _make_stub_daemon(tmp_path, repo)
    outbound: list[dict[str, Any]] = []

    async def _send(payload: dict[str, Any]) -> None:
        outbound.append(dict(payload))

    daemon._send_json = _send
    seen_timeouts: list[float] = []

    def _spy_grep(_root: Path, _query: str, **kwargs: Any) -> dict[str, Any]:
        seen_timeouts.append(float(kwargs["timeout"]))
        return {"ok": True, "matches": [], "engine": "git_grep"}

    import codekit.fast_repo as codekit_fast_repo

    monkeypatch.setattr(codekit_fast_repo, "fast_grep_repo", _spy_grep)
    monkeypatch.setattr(daemon_ws, "fast_grep_repo", _spy_grep)

    for method in ("search_text", "fast_search"):
        seen_timeouts.clear()
        await daemon._handle_rpc_request(
            {
                "type": "rpc_request",
                "request_id": f"req_{method}",
                "method": method,
                "connection_epoch": 1,
                "timeout_ms": 4_000,
                "params": {"repo": repo.name, "query": "idle_timeout"},
            }
        )
        assert len(seen_timeouts) == 1
        assert seen_timeouts[0] < 4.0, f"{method} ignored frame timeout_ms=4000, got {seen_timeouts[0]}"


def test_fast_grep_repo_honors_subsecond_timeout_without_inflating_to_one_second(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "subsec"
    repo.mkdir()
    subprocess.run(["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / "a.py").write_text("idle_timeout = 1\n", encoding="utf-8")

    seen_subproc_timeout: list[float] = []

    def _spy_run(*_args: Any, **kwargs: Any):
        seen_subproc_timeout.append(float(kwargs["timeout"]))
        raise subprocess.TimeoutExpired(cmd="git", timeout=kwargs["timeout"])

    monkeypatch.setattr(fast_repo.subprocess, "run", _spy_run)
    res = fast_repo.fast_grep_repo(repo, "idle_timeout", timeout=0.3)
    assert res["ok"] is False
    assert res["error_code"] == "GREP_TIMEOUT"
    assert seen_subproc_timeout and seen_subproc_timeout[0] <= 0.35
    assert ">0.3s" in res["message"]
