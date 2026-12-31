"""Regression tests ensuring Edge code/search RPCs never block the daemon asyncio event loop."""
from __future__ import annotations

import asyncio
import subprocess
import threading
from pathlib import Path
from typing import Any

import pytest
from interviewbuddy_cli import daemon_ws
from interviewbuddy_cli.daemon_lifecycle import _MAX_FILE_READ_BYTES, _MAX_SLICE_LINES
from interviewbuddy_cli.daemon_ws import EdgeDaemonWsClient
from interviewbuddy_cli.privacy_guard import (
    PRIVACY_BLOCKLIST_ERROR_CODE,
    PrivacyCheckResult,
)
from interviewbuddy_cli.privacy_guard import check_privacy_blocklist as real_blocklist
from interviewbuddy_cli.privacy_guard import scrub_outbound_payload as real_scrub


def _make_stub_daemon(tmp_path: Path, repo: Path, *, approved_log: list[bool] | None = None) -> EdgeDaemonWsClient:
    daemon = EdgeDaemonWsClient.__new__(EdgeDaemonWsClient)
    daemon.ib_home = tmp_path / "ib"
    daemon.home_dir = tmp_path / "profile"

    async def _granted(
        *,
        request_id: str,
        action_kind: str,
        repo: str | None = None,
        rel_path: str | None = None,
        already_approved: bool = False,
    ) -> tuple[Path | None, Path | None, dict[str, Any] | None]:
        del request_id, action_kind, repo
        if approved_log is not None:
            approved_log.append(already_approved)
        resolved_repo = repo_path.resolve()
        target = (resolved_repo / rel_path).resolve(strict=False) if rel_path else None
        return resolved_repo, target, None

    repo_path = repo
    daemon._check_repo_policy_and_ask = _granted
    return daemon


async def _run_with_loop_progress_probe(
    coro: Any,
    entered: threading.Event,
    release: threading.Event,
) -> tuple[Any, bool]:
    """Verify the event loop stays responsive while `coro` waits on `release` inside blocking work."""
    saw_entered_on_loop = False

    async def _probe() -> None:
        nonlocal saw_entered_on_loop
        deadline = asyncio.get_running_loop().time() + 1.0
        while not entered.is_set() and asyncio.get_running_loop().time() < deadline:
            await asyncio.sleep(0.005)
        if entered.is_set() and not release.is_set():
            # Only reachable if the blocking call runs off the event loop thread.
            saw_entered_on_loop = True
        release.set()

    task = asyncio.create_task(coro)
    probe_task = asyncio.create_task(_probe())
    result = await task
    await probe_task
    return result, saw_entered_on_loop


@pytest.mark.asyncio
async def test_rpc_read_slices_slow_read_bytes_does_not_block_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "dialect.py"
    target.write_text("line_1 = 1\nline_2 = 2\nline_3 = 3\n", encoding="utf-8")
    daemon = _make_stub_daemon(tmp_path, repo)

    entered = threading.Event()
    release = threading.Event()
    released_cleanly = False
    real_read_bytes = Path.read_bytes

    def _slow_read_bytes(self: Path) -> bytes:
        nonlocal released_cleanly
        if self.resolve(strict=False) == target.resolve(strict=False):
            entered.set()
            released_cleanly = release.wait(timeout=0.5)
        return real_read_bytes(self)

    monkeypatch.setattr(Path, "read_bytes", _slow_read_bytes)

    res, saw_on_loop = await _run_with_loop_progress_probe(
        daemon._rpc_read_slices(
            "r1",
            {"repo": "repo", "slices": [{"path": "dialect.py", "start_line": 1, "end_line": 3}]},
        ),
        entered,
        release,
    )
    assert released_cleanly is True, "read_bytes blocked the event loop until timeout"
    assert saw_on_loop is True
    assert res["slices"][0]["found"] is True
    assert "line_2 = 2" in res["slices"][0]["content"]


@pytest.mark.asyncio
async def test_rpc_read_slices_slow_scrub_does_not_block_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "runtime.py"
    target.write_text("key = 'sk-proj-TestSecretValue1234567890'\n", encoding="utf-8")
    daemon = _make_stub_daemon(tmp_path, repo)

    entered = threading.Event()
    release = threading.Event()
    released_cleanly = False

    def _slow_scrub(val: Any) -> Any:
        nonlocal released_cleanly
        if isinstance(val, str) and "sk-proj-" in val:
            entered.set()
            released_cleanly = release.wait(timeout=0.5)
        return real_scrub(val)

    monkeypatch.setattr(daemon_ws, "scrub_outbound_payload", _slow_scrub)

    res, saw_on_loop = await _run_with_loop_progress_probe(
        daemon._rpc_read_slices(
            "r2",
            {"repo": "repo", "slices": [{"path": "runtime.py", "start_line": 1, "end_line": 1}]},
        ),
        entered,
        release,
    )
    assert released_cleanly is True, "scrub_outbound_payload blocked the event loop until timeout"
    assert saw_on_loop is True
    assert "sk-proj-" not in res["slices"][0]["content"]


@pytest.mark.asyncio
async def test_rpc_read_symbol_slice_slow_read_text_does_not_block_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    target = repo / "runtime.py"
    target.write_text("def handle_turn():\n    return 42\n", encoding="utf-8")
    daemon = _make_stub_daemon(tmp_path, repo)

    entered = threading.Event()
    release = threading.Event()
    released_cleanly = False
    real_read_text = Path.read_text

    def _slow_read_text(self: Path, *args: Any, **kwargs: Any) -> str:
        nonlocal released_cleanly
        if self.resolve(strict=False) == target.resolve(strict=False):
            entered.set()
            released_cleanly = release.wait(timeout=0.5)
        return real_read_text(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", _slow_read_text)

    res, saw_on_loop = await _run_with_loop_progress_probe(
        daemon._rpc_read_symbol_slice(
            "r3",
            {"repo": "repo", "path": "runtime.py", "symbol": "handle_turn", "start_line": 1, "end_line": 2},
        ),
        entered,
        release,
    )
    assert released_cleanly is True, "read_symbol_slice read_text blocked the event loop until timeout"
    assert saw_on_loop is True
    assert "return 42" in res["content"]


@pytest.mark.asyncio
async def test_rpc_search_text_slow_postfilter_scrub_does_not_block_loop(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    await asyncio.to_thread(subprocess.run, ["git", "-C", str(repo), "init", "-q"], check=True)
    (repo / "mod.py").write_text("needle_token_value = 123\n", encoding="utf-8")
    daemon = _make_stub_daemon(tmp_path, repo)

    entered = threading.Event()
    release = threading.Event()
    released_cleanly = False

    def _slow_scrub(val: Any) -> Any:
        nonlocal released_cleanly
        if isinstance(val, str) and "needle_token_value" in val:
            entered.set()
            released_cleanly = release.wait(timeout=0.5)
        return real_scrub(val)

    monkeypatch.setattr(daemon_ws, "scrub_outbound_payload", _slow_scrub)

    res, saw_on_loop = await _run_with_loop_progress_probe(
        daemon._rpc_search_text("r4", {"repo": "repo", "query": "needle_token_value"}),
        entered,
        release,
    )
    assert released_cleanly is True, "search_text post-filter scrub blocked the event loop until timeout"
    assert saw_on_loop is True
    assert [m["path"] for m in res["matches"]] == ["mod.py"]


@pytest.mark.asyncio
async def test_rpc_read_slices_preserves_privacy_errors_limits_and_approval_reuse(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    repo = tmp_path / "repo"
    repo.mkdir()
    (repo / "ok.py").write_text("\n".join(f"x_{i} = {i}" for i in range(1, 200)) + "\n", encoding="utf-8")
    (repo / "secret_body.py").write_text('API_KEY = "sk-proj-RealSecretValue1234567890"\n', encoding="utf-8")
    (repo / "bin.dat").write_bytes(b"abc\x00def")
    big_file = repo / "huge.py"
    big_file.write_text("a\n", encoding="utf-8")
    blocked_file = repo / "blocked_resolved.py"
    blocked_file.write_text("secret = 1\n", encoding="utf-8")
    outside_file = tmp_path / "outside.py"
    outside_file.write_text("escape = 1\n", encoding="utf-8")

    approved_log: list[bool] = []
    daemon = _make_stub_daemon(tmp_path, repo, approved_log=approved_log)

    real_stat = Path.stat

    def _fake_stat(self: Path, *args: Any, **kwargs: Any) -> Any:
        st = real_stat(self, *args, **kwargs)
        if self.name == "huge.py":
            class _BigStat:
                st_size = _MAX_FILE_READ_BYTES + 1
                st_mode = st.st_mode

            return _BigStat()
        return st

    def _custom_blocklist(path: Path | str, *, home_dir: Path | None = None) -> PrivacyCheckResult:
        if Path(path).name == "blocked_resolved.py" and Path(path).is_absolute():
            return PrivacyCheckResult(
                allowed=False,
                error_code=PRIVACY_BLOCKLIST_ERROR_CODE,
                reason="denied resolved path",
                matched_rule="test:resolved",
            )
        return real_blocklist(path, home_dir=home_dir)

    monkeypatch.setattr(Path, "stat", _fake_stat)
    monkeypatch.setattr(daemon_ws, "check_privacy_blocklist", _custom_blocklist)

    res = await daemon._rpc_read_slices(
        "s1",
        {
            "repo": "repo",
            "slices": [
                {"path": "ok.py", "start_line": 1, "end_line": 200},
                {"path": "secret_body.py", "start_line": 1, "end_line": 5},
                {"path": "bin.dat", "start_line": 1, "end_line": 5},
                {"path": "huge.py", "start_line": 1, "end_line": 5},
                {"path": "missing.py", "start_line": 1, "end_line": 5},
            ],
        },
    )
    assert approved_log == [False, True, True, True, True]
    by_path = {s["path"]: s for s in res["slices"]}
    assert by_path["ok.py"]["found"] is True
    assert by_path["ok.py"]["end_line"] == _MAX_SLICE_LINES
    assert "sk-proj-" not in by_path["secret_body.py"]["content"]
    assert by_path["bin.dat"]["found"] is False and by_path["bin.dat"]["reason"] == "binary_file"
    assert by_path["huge.py"]["found"] is False and by_path["huge.py"]["reason"] == "file_too_large"
    assert by_path["missing.py"]["found"] is False and "reason" not in by_path["missing.py"]

    env_err = await daemon._rpc_read_slices("s2", {"repo": "repo", "slices": [{"path": ".env"}]})
    assert env_err == {
        "_rpc_error": True,
        "error_code": PRIVACY_BLOCKLIST_ERROR_CODE,
        "message": env_err["message"],
    }

    resolved_err = await daemon._rpc_read_slices(
        "s3", {"repo": "repo", "slices": [{"path": "blocked_resolved.py"}]}
    )
    assert resolved_err["_rpc_error"] is True
    assert resolved_err["error_code"] == PRIVACY_BLOCKLIST_ERROR_CODE

    escape_err = await daemon._rpc_read_slices(
        "s4", {"repo": "repo", "slices": [{"path": "../outside.py"}]}
    )
    assert escape_err["_rpc_error"] is True
    assert escape_err["error_code"] == "OUTSIDE_AUTHORIZED_WORKSPACE"
