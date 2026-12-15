"""Wave 1 Track A tests: Managed Repo auto-discovery, Edge WSS v2 RPCs, repo_resolve_or_fetch, and offline queue auto-drain."""
from __future__ import annotations

import asyncio
import json
import socket
import subprocess
from contextlib import asynccontextmanager, suppress
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
import websockets

from codekit import SandboxExecResult
from codekit.git_fetch import GitFetchResult
from interviewbuddy_cli import daemon_ws, device_agent
from interviewbuddy_cli.daemon_ws import (
    PROTOCOL_VERSION,
    SUPPORTED_RPC_METHODS,
    EdgeDaemonWsClient,
)
from interviewbuddy_cli.device_agent import _safe_clone_slug
from interviewbuddy_cli.local_policy import (
    MANAGED_REPOS_DIR_NAME,
    _normalize_git_repo_identity,
    _read_git_origin_url,
    _resolve_registered_repo,
    add_policy_root,
    evaluate_edge_path_access,
    evaluate_task_policy,
    list_managed_repos,
    match_local_repo_for_url,
)
from interviewbuddy_cli.privacy_guard import PRIVACY_BLOCKLIST_ERROR_CODE
from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy, repo_index_path, save_device_policy


def _find_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


def _init_git_repo(root: Path, *, origin_url: str | None = None, with_long_file: bool = False) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "service.py").write_text(
        '"""Core service module."""\n\n\n'
        "class SquabbleEngine:\n"
        "    def evaluate_turn(self, prompt: str) -> dict:\n"
        '        leaked = "sk-proj-UnitTestSecretLeak1234567890abcdef"\n'
        '        return {"prompt": prompt, "ok": True, "k": leaked}\n',
        encoding="utf-8",
    )
    (root / "README.md").write_text("# Squabble\nSample managed repo.\n", encoding="utf-8")
    (root / ".env").write_text("DATABASE_PASSWORD=super_secret_password_value\n", encoding="utf-8")
    (root / "private.key").write_text("PRIVATE KEY DATA\n", encoding="utf-8")
    if with_long_file:
        long_lines = [f"line_{i} = {i}" for i in range(1, 241)]
        (root / "src" / "big.py").write_text("\n".join(long_lines) + "\n", encoding="utf-8")

    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "dev@example.com"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Dev User"], cwd=str(root), check=True, capture_output=True)
    if origin_url:
        subprocess.run(["git", "remote", "add", "origin", origin_url], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "add", "src", "README.md"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "feat: initial squabble engine"], cwd=str(root), check=True, capture_output=True)
    return root


class _MockEdgeServer:
    """In-process loopback WebSocket server capturing frames and dispatching Edge RPCs."""

    def __init__(self) -> None:
        self.received_frames: list[dict[str, Any]] = []
        self.hello_frames: list[dict[str, Any]] = []
        self.roots_sync_frames: list[dict[str, Any]] = []
        self.progress_frames: list[dict[str, Any]] = []
        self.ask_requests: list[dict[str, Any]] = []
        self.auto_approve_ask: str | None = "allow_once"
        self._ws: Any = None
        self._connected = asyncio.Event()
        self._pending: dict[str, asyncio.Future[dict[str, Any]]] = {}

    async def handler(self, ws: Any) -> None:
        self._ws = ws
        self._connected.set()
        async for raw in ws:
            msg = json.loads(raw)
            self.received_frames.append(msg)
            mtype = msg.get("type")
            if mtype == "hello":
                self.hello_frames.append(msg)
                await ws.send(
                    json.dumps(
                        {
                            "type": "hello_ack",
                            "device_id": 101,
                            "policy_mode": msg.get("policy_mode", "workspace"),
                            "plugins_count": 0,
                            "plugin_policies": [],
                        }
                    )
                )
            elif mtype == "roots_sync":
                self.roots_sync_frames.append(msg)
            elif mtype == "rpc_progress":
                self.progress_frames.append(msg)
            elif mtype == "ask_approval_request":
                self.ask_requests.append(msg)
                if self.auto_approve_ask is not None:
                    await ws.send(
                        json.dumps(
                            {
                                "type": "ask_approval_decision",
                                "approval_id": msg["approval_id"],
                                "decision": self.auto_approve_ask,
                            }
                        )
                    )
            elif mtype in ("rpc_result", "rpc_error"):
                req_id = str(msg.get("request_id") or "")
                fut = self._pending.pop(req_id, None)
                if fut is not None and not fut.done():
                    fut.set_result(msg)

    async def call_rpc(self, method: str, params: dict[str, Any], *, timeout: float = 15.0) -> dict[str, Any]:
        await asyncio.wait_for(self._connected.wait(), timeout=5.0)
        req_id = f"req_{len(self.received_frames)}_{method}"
        fut: asyncio.Future[dict[str, Any]] = asyncio.get_running_loop().create_future()
        self._pending[req_id] = fut
        await self._ws.send(json.dumps({"type": "rpc_request", "request_id": req_id, "method": method, "params": params}))
        return await asyncio.wait_for(fut, timeout=timeout)

    async def send_frame(self, payload: dict[str, Any]) -> None:
        await asyncio.wait_for(self._connected.wait(), timeout=5.0)
        await self._ws.send(json.dumps(payload))


@asynccontextmanager
async def _running_mock_ws_server():
    server_state = _MockEdgeServer()
    port = _find_free_port()
    async with websockets.serve(server_state.handler, "127.0.0.1", port):
        yield f"http://127.0.0.1:{port}", server_state


def test_git_identity_normalization_and_managed_repo_discovery(tmp_path: Path) -> None:
    expected = ("github.com", "lueyu", "squabble")
    for raw in (
        "https://github.com/Lueyu/squabble",
        "https://github.com/Lueyu/squabble.git",
        "https://github.com/Lueyu/squabble/",
        "https://github.com/Lueyu/Squabble.git/",
        "git@github.com:Lueyu/squabble.git",
        "git@github.com:Lueyu/squabble",
        "ssh://git@github.com/Lueyu/squabble.git",
    ):
        assert _normalize_git_repo_identity(raw) == expected

    assert _normalize_git_repo_identity("file:///etc/passwd") is None
    assert _normalize_git_repo_identity("not-a-url") is None

    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    non_git = tmp_path / "plain_dir"
    non_git.mkdir()
    assert _read_git_origin_url(non_git) is None

    # Create managed repo with hash suffix + colliding pair
    m1 = _init_git_repo(ib_home / MANAGED_REPOS_DIR_NAME / "squabble-a1b2c3d4e5", origin_url="https://github.com/Lueyu/squabble.git")
    _init_git_repo(ib_home / MANAGED_REPOS_DIR_NAME / "dup-1111111111", origin_url="https://github.com/orgA/dup.git")
    _init_git_repo(ib_home / MANAGED_REPOS_DIR_NAME / "dup-2222222222", origin_url="https://github.com/orgB/dup.git")
    # Sensitive directory name inside repos must be ignored
    (ib_home / MANAGED_REPOS_DIR_NAME / ".ssh").mkdir(parents=True)

    managed = list_managed_repos(ib_home)
    by_slug = {m["slug"]: m for m in managed}
    assert ".ssh" not in by_slug
    assert by_slug["squabble-a1b2c3d4e5"]["alias"] == "squabble"
    assert by_slug["squabble-a1b2c3d4e5"]["managed"] is True
    assert by_slug["squabble-a1b2c3d4e5"]["path"] == str(m1.resolve())
    assert by_slug["squabble-a1b2c3d4e5"]["remote_url"] == "https://github.com/Lueyu/squabble.git"
    # Colliding clean aliases preserve full slug
    assert by_slug["dup-1111111111"]["alias"] == "dup-1111111111"
    assert by_slug["dup-2222222222"]["alias"] == "dup-2222222222"

    # Match local repo: managed_clone first when not in policy["repos"], then authorized_local wins once registered
    pol = load_device_policy(ib_home)
    hit_managed = match_local_repo_for_url(pol, "git@github.com:Lueyu/squabble.git", ib_home=ib_home)
    assert hit_managed is not None
    assert hit_managed[0] == "squabble"
    assert hit_managed[1] == m1.resolve()
    assert hit_managed[2] == "managed_clone"

    auth_repo = _init_git_repo(tmp_path / "local-squabble-checkout", origin_url="git@github.com:Lueyu/squabble.git")
    add_policy_root(ib_home, auth_repo, alias="my-squabble")
    pol = load_device_policy(ib_home)
    hit_auth = match_local_repo_for_url(pol, "https://github.com/Lueyu/squabble", ib_home=ib_home)
    assert hit_auth is not None
    assert hit_auth == ("my-squabble", auth_repo.resolve(), "authorized_local")

    # evaluate_edge_path_access resolves managed repo without policy add, and supports basename & owner/repo tail
    ib_home_only_managed = ensure_ib_layout(tmp_path / "ib_only_managed")
    m_only = _init_git_repo(
        ib_home_only_managed / MANAGED_REPOS_DIR_NAME / "squabble-abcdef0123",
        origin_url="https://github.com/Lueyu/squabble.git",
    )
    pol_empty = load_device_policy(ib_home_only_managed)
    for selector in ("squabble", "SQUABBLE", "squabble-abcdef0123", "Lueyu/squabble", None):
        dec = evaluate_edge_path_access(pol_empty, repo=selector, path="src/service.py", ib_home=ib_home_only_managed)
        assert dec.allowed is True, f"Failed selector {selector!r}: {dec}"
        assert dec.resolved_path == (m_only / "src" / "service.py").resolve()

    # Privacy blocklist still enforced on managed repos
    dec_env = evaluate_edge_path_access(pol_empty, repo="squabble", path=".env", ib_home=ib_home_only_managed)
    assert dec_env.allowed is False and dec_env.error_code == PRIVACY_BLOCKLIST_ERROR_CODE

    # _resolve_registered_repo optional ib_home fallback
    assert _resolve_registered_repo(pol_empty, "squabble") is None
    res_reg = _resolve_registered_repo(pol_empty, "squabble", ib_home=ib_home_only_managed)
    assert res_reg is not None and res_reg[1] == m_only.resolve()

    # sandbox.run_repo_tests still forbids unregistered commands on managed repos
    dec_test = evaluate_task_policy(
        {"id": "t_test", "kind": "sandbox.run_repo_tests", "params": {"repo": "squabble", "command_key": "unit"}},
        policy=pol_empty,
        ib_home=ib_home_only_managed,
    )
    assert dec_test.allowed is False and dec_test.reason_code == "UNREGISTERED_TEST_COMMAND"


@pytest.mark.asyncio
async def test_edge_wss_v2_rpcs_hello_and_sandbox_and_readonly_exec(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "fake_home"
    (fake_home / ".ssh").mkdir(parents=True)
    (fake_home / ".ssh" / "id_rsa").write_text("SECRET_SSH_KEY", encoding="utf-8")

    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    repo = _init_git_repo(tmp_path / "demo-project", origin_url="https://github.com/Lueyu/demo-project.git", with_long_file=True)
    add_policy_root(ib_home, repo, alias="demo")
    pol = load_device_policy(ib_home)
    pol["repos"]["demo"]["test_commands"] = {"unit": ["pytest", "-q"]}
    save_device_policy(ib_home, pol)

    # Pre-seed a managed repo to verify hello advertises managed_repos
    _init_git_repo(ib_home / MANAGED_REPOS_DIR_NAME / "preseeded-0123456789", origin_url="https://github.com/Lueyu/preseeded.git")

    # Mock DockerSandbox for sandbox_run verification
    captured_sandbox: list[tuple[Any, Any]] = []

    class _FakeSandbox:
        async def execute_cold(self, req: Any, *, registered_repos: Any = None) -> SandboxExecResult:
            captured_sandbox.append((req, registered_repos))
            return SandboxExecResult(
                ok=True,
                status="passed",
                exit_code=0,
                stdout="1 passed",
                stderr="",
                duration_ms=8.0,
                passed_count=1,
                total_count=1,
                cleaned_up=True,
            )

    monkeypatch.setattr(device_agent, "_create_local_sandbox", lambda: _FakeSandbox())

    async with _running_mock_ws_server() as (server_url, srv):
        monkeypatch.chdir(tmp_path)
        pol = load_device_policy(ib_home)
        pol['repository_import_grants'] = [{'url': 'https://github.com/Lueyu/demo-project.git', 'transfer_scope': 'source', 'purpose': 'source_analysis', 'server_url': server_url}]
        save_device_policy(ib_home, pol)
        client = EdgeDaemonWsClient(
            ib_home=ib_home,
            server_url=server_url,
            device_token="ib_dev_wave1_test_token_0001",
            home_dir=fake_home,
            enable_offline_drain=False,
            docker_probe=lambda: True,
        )
        run_task = asyncio.create_task(client.run_forever())
        try:
            await client.wait_until_ready(timeout=5.0)

            # 1. Verify hello frame v2 contract
            assert len(srv.hello_frames) == 1
            hello = srv.hello_frames[0]
            assert hello["protocol_version"] == PROTOCOL_VERSION == 2
            assert hello["rpc_methods"] == sorted(SUPPORTED_RPC_METHODS)
            assert "readonly_exec" in hello["capabilities"]
            assert "preseeded" in hello["managed_repos"]

            # 2. list_tree (excludes .env and .key)
            r_tree = await srv.call_rpc("list_tree", {"repo": "demo", "max_depth": 4, "limit": 50})
            assert r_tree["type"] == "rpc_result"
            paths = [e["path"] for e in r_tree["result"]["entries"]]
            assert "src/service.py" in paths
            assert "README.md" in paths
            assert ".env" not in paths
            assert "private.key" not in paths
            assert r_tree["result"]["total"] == len(paths)

            # 3. read_skeletons
            r_skel = await srv.call_rpc("read_skeletons", {"repo": "demo", "paths": ["src/service.py"]})
            assert r_skel["type"] == "rpc_result"
            skels = r_skel["result"]["skeletons"]
            assert len(skels) == 1
            assert skels[0]["path"] == "src/service.py"
            assert any(s["name"] == "SquabbleEngine" for s in skels[0]["symbols"])

            # 4. read_slices (bounded <= 150 lines + secret scrubbing + privacy blocklist)
            r_slices = await srv.call_rpc(
                "read_slices",
                {
                    "repo": "demo",
                    "slices": [
                        {"path": "src/service.py", "start_line": 1, "end_line": 20},
                        {"path": "src/big.py", "start_line": 1, "end_line": 230},
                    ],
                },
            )
            assert r_slices["type"] == "rpc_result"
            sl_list = r_slices["result"]["slices"]
            assert len(sl_list) == 2
            assert "SquabbleEngine" in sl_list[0]["content"]
            assert "sk-proj-UnitTestSecretLeak" not in sl_list[0]["content"]
            assert sl_list[1]["start_line"] == 1
            assert sl_list[1]["end_line"] == 150  # clamped to <= 150 lines
            assert len(sl_list[1]["content"].splitlines()) == 150

            r_env_slice = await srv.call_rpc("read_slices", {"repo": "demo", "slices": [{"path": ".env", "start_line": 1, "end_line": 5}]})
            assert r_env_slice["type"] == "rpc_error"
            assert r_env_slice["error_code"] == PRIVACY_BLOCKLIST_ERROR_CODE

            # 5. search_text
            r_search = await srv.call_rpc("search_text", {"repo": "demo", "query": "evaluate_turn", "limit": 10})
            assert r_search["type"] == "rpc_result"
            assert any(m["path"] == "src/service.py" for m in r_search["result"]["matches"])

            # 6. fast_search("*") and fast_search("") fix returns top safe files instead of []; normal symbol query still works
            r_star = await srv.call_rpc("fast_search", {"repo": "demo", "query": "*", "limit": 10})
            assert r_star["type"] == "rpc_result"
            assert len(r_star["result"]["matches"]) >= 2
            star_paths = [m["path"] for m in r_star["result"]["matches"]]
            assert "src/service.py" in star_paths
            assert ".env" not in star_paths

            r_empty = await srv.call_rpc("fast_search", {"repo": "demo", "query": "", "limit": 5})
            assert r_empty["type"] == "rpc_result"
            assert len(r_empty["result"]["matches"]) >= 2

            r_sym = await srv.call_rpc("fast_search", {"repo": "demo", "query": "SquabbleEngine", "limit": 5})
            assert r_sym["type"] == "rpc_result"
            assert any(m["symbol"] == "SquabbleEngine" for m in r_sym["result"]["matches"])
            r_text = await srv.call_rpc("fast_search", {"repo": "demo", "query": "prompt"})
            assert r_text["type"] == "rpc_result"
            assert r_text["result"]["matches"][0]["citation"] == "src/service.py:5"
            r_read = await srv.call_rpc("read_symbol_slice", {"repo": "demo", "symbol": "evaluate_turn"})
            assert r_read["type"] == "rpc_result"
            assert r_read["result"]["start_line"] == 5
            assert "def evaluate_turn" in r_read["result"]["content"]
            assert "UnitTestSecretLeak" not in r_read["result"]["content"]

            # 7. run_readonly_command (valid + blocked + privacy-guarded)
            r_git = await srv.call_rpc("run_readonly_command", {"repo": "demo", "argv": ["git", "log", "-n", "1", "--oneline"]})
            assert r_git["type"] == "rpc_result"
            assert r_git["result"]["ok"] is True
            assert r_git["result"]["exit_code"] == 0
            assert "initial squabble engine" in r_git["result"]["stdout"]

            r_bad_git = await srv.call_rpc("run_readonly_command", {"repo": "demo", "argv": ["git", "push", "origin", "main"]})
            assert r_bad_git["type"] == "rpc_error"
            assert r_bad_git["error_code"] == "DISALLOWED_READONLY_COMMAND"

            r_bad_bin = await srv.call_rpc("run_readonly_command", {"repo": "demo", "argv": ["bash", "-c", "whoami"]})
            assert r_bad_bin["type"] == "rpc_error"
            assert r_bad_bin["error_code"] == "DISALLOWED_READONLY_COMMAND"

            r_env_git = await srv.call_rpc("run_readonly_command", {"repo": "demo", "argv": ["git", "show", "HEAD:.env"]})
            assert r_env_git["type"] == "rpc_error"
            assert r_env_git["error_code"] == PRIVACY_BLOCKLIST_ERROR_CODE

            # 8. sandbox_run: verify_code (supports task_kind & files mapping) + run_repo_tests (arbitrary forbidden, pre-registered approved)
            r_sv = await srv.call_rpc(
                "sandbox_run",
                {
                    "task_kind": "sandbox.verify_code",
                    "language": "python",
                    "code": "print(1 + 1)",
                    "files": {"helper.py": "VAL = 2\n"},
                },
            )
            assert r_sv["type"] == "rpc_result"
            assert r_sv["result"]["ok"] is True
            assert captured_sandbox[-1][0].purpose == "snippet_verify"
            assert captured_sandbox[-1][0].read_only_files == {"helper.py": "VAL = 2\n"}

            r_rt_arb = await srv.call_rpc(
                "sandbox_run",
                {"task_kind": "sandbox.run_repo_tests", "repo": "demo", "command_key": "unit", "argv": ["rm", "-rf", "/"]},
            )
            assert r_rt_arb["type"] == "rpc_error"
            assert r_rt_arb["error_code"] == "ARBITRARY_COMMAND_FORBIDDEN"

            r_rt_ok = await srv.call_rpc(
                "sandbox_run",
                {
                    "task_kind": "sandbox.run_repo_tests",
                    "repo": "demo",
                    "command_key": "unit",
                    "command": None,
                },
            )
            assert r_rt_ok["type"] == "rpc_result"
            assert r_rt_ok["result"]["ok"] is True
            assert len(srv.ask_requests) == 1
            assert captured_sandbox[-1][0].command == ["pytest", "-q"]
        finally:
            await client.close()
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(run_task, timeout=3.0)


@pytest.mark.asyncio
async def test_repo_resolve_or_fetch_local_match_and_zero_config_auto_clone(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    fake_home = tmp_path / "fake_home"
    (fake_home / ".ssh").mkdir(parents=True)
    (fake_home / ".ssh" / "id_rsa").write_text("SECRET_SSH", encoding="utf-8")

    ib_home = ensure_ib_layout(tmp_path / "ib_home")

    # Local already-authorized repo with SSH origin
    local_existing = _init_git_repo(tmp_path / "already-here", origin_url="git@github.com:Lueyu/existing-repo.git")
    add_policy_root(ib_home, local_existing, alias="existing-local")

    # Monkeypatch host policy to avoid real DNS calls for github.com while still rejecting private IPs
    real_eval_host = daemon_ws.evaluate_host_policy

    def _offline_host_policy(url: str, **kwargs: Any) -> Any:
        def _fake_resolver(host: str, _port: int) -> tuple[str, ...]:
            if host == "github.com":
                return ("140.82.121.4",)
            return ("127.0.0.1",)

        return real_eval_host(url, resolver=_fake_resolver, **kwargs)

    monkeypatch.setattr(daemon_ws, "evaluate_host_policy", _offline_host_policy)

    clone_calls: list[tuple[str, Path]] = []

    def _fake_hardened_clone(url: str, dest_dir: Path | str, **_kwargs: Any) -> GitFetchResult:
        dest = Path(dest_dir)
        clone_calls.append((url, dest))
        _init_git_repo(dest, origin_url=url, with_long_file=True)
        sha_proc = subprocess.run(["git", "-C", str(dest), "rev-parse", "HEAD"], capture_output=True, text=True, check=True)
        return GitFetchResult(
            url=url,
            local_path=dest,
            commit_sha=sha_proc.stdout.strip(),
            branch="main",
            file_count=3,
            total_bytes=1024,
            resolved_ips=("140.82.121.4",),
        )

    monkeypatch.setattr(daemon_ws, "hardened_git_clone", _fake_hardened_clone)

    async with _running_mock_ws_server() as (server_url, srv):
        monkeypatch.chdir(tmp_path)
        pol = load_device_policy(ib_home)
        pol['repository_import_grants'] = [{'url': url, 'transfer_scope': 'source', 'purpose': 'source_analysis', 'server_url': server_url} for url in ('https://github.com/Lueyu/existing-repo', 'https://github.com/Lueyu/squabble', 'git@github.com:Lueyu/squabble.git', 'https://127.0.0.1/org/internal', 'https://github.com/Lueyu/private-agent')]
        save_device_policy(ib_home, pol)
        client = EdgeDaemonWsClient(
            ib_home=ib_home,
            server_url=server_url,
            device_token="ib_dev_wave1_fetch_token_0002",
            home_dir=fake_home,
            enable_offline_drain=False,
        )
        run_task = asyncio.create_task(client.run_forever())
        try:
            await client.wait_until_ready(timeout=5.0)

            # (a) Match existing authorized local repo by normalized git remote -> zero re-clone!
            r_match = await srv.call_rpc("repo_resolve_or_fetch", {"transfer_scope": "source", "url": "https://github.com/Lueyu/existing-repo"})
            assert r_match["type"] == "rpc_result", r_match
            res_a = r_match["result"]
            assert res_a["source_origin"] == "authorized_local"
            assert res_a["repo_alias"] == "existing-local"
            assert res_a["excerpts_allowed"] is True
            assert "src/service.py" in res_a["file_tree"]
            assert ".env" not in res_a["file_tree"]
            assert "python" in res_a["stack_hints"]
            assert res_a["project_card"]["schema_version"] == "project-card.v1"
            assert len(clone_calls) == 0

            # (b) Auto-clone new GitHub URL into ib_home/repos/<slug> with ZERO manual `policy add`!
            # Also assert single full-repo index build (no double indexing) & immediate cache reuse on fast_search.
            from codekit.indexer import RepoStructuralIndex

            build_full_calls: list[Path] = []
            orig_build_full = RepoStructuralIndex.build_full

            def _counting_build_full(self_idx: RepoStructuralIndex, root: Path | str, **kwargs: Any) -> dict[str, int]:
                build_full_calls.append(Path(self_idx.db_path))
                return orig_build_full(self_idx, root, **kwargs)

            monkeypatch.setattr(RepoStructuralIndex, "build_full", _counting_build_full)

            target_url = "https://github.com/Lueyu/squabble"
            r_clone = await srv.call_rpc("repo_resolve_or_fetch", {"transfer_scope": "source", "url": target_url})
            assert r_clone["type"] == "rpc_result", r_clone
            res_b = r_clone["result"]
            assert res_b["source_origin"] == "managed_clone"
            assert res_b["repo_alias"] == "squabble"
            assert len(clone_calls) == 1
            expected_dest = ib_home / MANAGED_REPOS_DIR_NAME / _safe_clone_slug(target_url)
            assert clone_calls[0][1] == expected_dest
            assert expected_dest.is_dir()

            # Single build_full into the checkout's WSS cache (no duplicate index DB).
            expected_wss_db = repo_index_path(ib_home, expected_dest, wss=True)
            assert build_full_calls == [expected_wss_db]
            assert not repo_index_path(ib_home, expected_dest).exists()
            assert not (ib_home / "index" / f"{expected_dest.name}.sqlite").exists()

            # Immediate fast_search symbol query reuses cached index with ZERO additional build_full calls!
            r_sym_after = await srv.call_rpc("fast_search", {"repo": "squabble", "query": "SquabbleEngine", "limit": 5})
            assert r_sym_after["type"] == "rpc_result"
            assert any(m["symbol"] == "SquabbleEngine" for m in r_sym_after["result"]["matches"])
            assert len(build_full_calls) == 1
            monkeypatch.setattr(RepoStructuralIndex, "build_full", orig_build_full)

            # Verify progress stages & roots_sync frame sent
            stages = [p["progress"].get("stage") for p in srv.progress_frames]
            assert "matching_local" in stages
            assert "cloning" in stages
            assert "indexing" in stages
            assert len(srv.roots_sync_frames) >= 1
            assert "squabble" in srv.roots_sync_frames[-1]["managed_repos"]

            # Confirm device.yaml was NOT manually edited with `policy add`
            assert "squabble" not in (load_device_policy(ib_home).get("repos") or {})

            # Managed repo is IMMEDIATELY readable via list_tree, read_slices, run_readonly_command
            r_lt = await srv.call_rpc("list_tree", {"repo": "squabble"})
            assert r_lt["type"] == "rpc_result"
            assert any(e["path"] == "src/service.py" for e in r_lt["result"]["entries"])
            assert all(e["path"] != ".env" for e in r_lt["result"]["entries"])

            r_rs = await srv.call_rpc(
                "read_slices",
                {"repo": "squabble", "slices": [{"path": "src/service.py", "start_line": 1, "end_line": 10}]},
            )
            assert r_rs["type"] == "rpc_result"
            assert "SquabbleEngine" in r_rs["result"]["slices"][0]["content"]
            assert "sk-proj-UnitTestSecretLeak" not in r_rs["result"]["slices"][0]["content"]

            r_ro = await srv.call_rpc("run_readonly_command", {"repo": "squabble", "argv": ["git", "log", "-n", "1", "--oneline"]})
            assert r_ro["type"] == "rpc_result"
            assert r_ro["result"]["ok"] is True
            assert "initial squabble engine" in r_ro["result"]["stdout"]

            # Second call to repo_resolve_or_fetch reuses managed_clone without re-cloning!
            r_reuse = await srv.call_rpc("repo_resolve_or_fetch", {"transfer_scope": "source", "url": "git@github.com:Lueyu/squabble.git"})
            assert r_reuse["type"] == "rpc_result"
            assert r_reuse["result"]["source_origin"] == "managed_clone"
            assert len(clone_calls) == 1

            # Privacy blocklist STILL blocks .env & ~/.ssh on managed repo!
            r_block_env = await srv.call_rpc(
                "read_slices",
                {"repo": "squabble", "slices": [{"path": ".env", "start_line": 1, "end_line": 5}]},
            )
            assert r_block_env["type"] == "rpc_error"
            assert r_block_env["error_code"] == PRIVACY_BLOCKLIST_ERROR_CODE

            r_block_ssh = await srv.call_rpc(
                "read_slices",
                {"repo": "squabble", "slices": [{"path": "~/.ssh/id_rsa", "start_line": 1, "end_line": 5}]},
            )
            assert r_block_ssh["type"] == "rpc_error"
            assert r_block_ssh["error_code"] == PRIVACY_BLOCKLIST_ERROR_CODE

            # (c) Private/forbidden URL blocked by host_policy
            r_priv = await srv.call_rpc("repo_resolve_or_fetch", {"transfer_scope": "source", "url": "https://127.0.0.1/org/internal"})
            assert r_priv["type"] == "rpc_error"
            assert r_priv["error_code"] == "PRIVATE_HOST_BLOCKED"

            # (d) Path traversal outside managed repo is rejected
            r_trav = await srv.call_rpc(
                "read_slices",
                {"repo": "squabble", "slices": [{"path": "../../outside.txt", "start_line": 1, "end_line": 5}]},
            )
            assert r_trav["type"] == "rpc_error"
            assert r_trav["error_code"] == "OUTSIDE_AUTHORIZED_WORKSPACE"

            # (e) Auth ladder fallback on GitFetchError never leaks token in progress frames
            from codekit.git_fetch import GitFetchError
            from interviewbuddy_cli.auth_ladder import AuthResolution

            auth_attempts: list[str | None] = []
            seen_cred_paths: list[Path | None] = []

            def _auth_needed_clone(url: str, dest_dir: Path | str, **kwargs: Any) -> GitFetchResult:
                tok = kwargs.get("auth_token")
                auth_attempts.append(tok)
                if tok is None:
                    raise GitFetchError("Authentication required")
                return _fake_hardened_clone(url, dest_dir, **kwargs)

            def _fake_resolve_auth(host: str, *, credentials_path: Path | None = None, status_callback: Any = None, **_kw: Any) -> AuthResolution:
                seen_cred_paths.append(credentials_path)
                if status_callback:
                    status_callback(
                        {
                            "stage": "awaiting_user_auth",
                            "verification_uri": "https://github.com/login/device",
                            "token": "gho_NEVER_LEAK_OVER_WSS_1234567890",
                        }
                    )
                return AuthResolution(
                    ok=True,
                    host=host,
                    method="device_flow",
                    status="authenticated",
                    token="gho_NEVER_LEAK_OVER_WSS_1234567890",
                )

            monkeypatch.setattr(daemon_ws, "hardened_git_clone", _auth_needed_clone)
            monkeypatch.setattr(daemon_ws, "resolve_git_auth", _fake_resolve_auth)

            r_priv_gh = await srv.call_rpc("repo_resolve_or_fetch", {"transfer_scope": "source", "url": "https://github.com/Lueyu/private-agent"})
            assert r_priv_gh["type"] == "rpc_result", r_priv_gh
            assert r_priv_gh["result"]["repo_alias"] == "private-agent"
            assert auth_attempts == [None, "gho_NEVER_LEAK_OVER_WSS_1234567890"]
            assert seen_cred_paths == [ib_home / "credentials"]
            assert "gho_NEVER_LEAK_OVER_WSS_1234567890" not in json.dumps(srv.received_frames)
        finally:
            await client.close()
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(run_task, timeout=3.0)


@pytest.mark.asyncio
async def test_offline_queue_auto_drain_on_hello_ack_and_drain_tasks_frame(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    ib_home = ensure_ib_layout(tmp_path / "ib_home")
    repo = _init_git_repo(tmp_path / "drain-repo")
    add_policy_root(ib_home, repo, alias="drain-repo")

    queued_batches: list[list[bool]] = [
        [True, True, False],  # batch 1 drained on hello_ack (2 tasks)
        [True, False],        # batch 2 drained on drain_tasks frame (1 task)
    ]
    poll_events: list[int] = []
    batch_done = asyncio.Event()
    batch_idx = {"value": 0}

    class _FakeWorker:
        def __init__(self, *, ib_home: Any, server_url: str, device_token: str) -> None:
            self.ib_home = ib_home
            self.server_url = server_url
            self.device_token = device_token
            idx = batch_idx["value"]
            batch_idx["value"] += 1
            self._queue = list(queued_batches[idx]) if idx < len(queued_batches) else [False]

        def poll_once(self, *, wait: int = 25) -> bool:
            assert wait == 0
            res = self._queue.pop(0) if self._queue else False
            poll_events.append(1 if res else 0)
            if not res:
                batch_done.set()
            return res

        def close(self) -> None:
            pass

    monkeypatch.setattr(daemon_ws, "DeviceAgentWorker", _FakeWorker)

    async with _running_mock_ws_server() as (server_url, srv):
        client = EdgeDaemonWsClient(
            ib_home=ib_home,
            server_url=server_url,
            device_token="ib_dev_wave1_drain_token_0003",
            enable_offline_drain=True,
        )
        run_task = asyncio.create_task(client.run_forever())
        try:
            await client.wait_until_ready(timeout=5.0)
            # Wait for hello_ack-triggered drain to complete (2 tasks + trailing False)
            await asyncio.wait_for(batch_done.wait(), timeout=5.0)
            assert poll_events == [1, 1, 0]

            # Trigger drain via incoming `drain_tasks` frame
            batch_done.clear()
            await srv.send_frame({"type": "drain_tasks"})
            await asyncio.wait_for(batch_done.wait(), timeout=5.0)
            assert poll_events == [1, 1, 0, 1, 0]

            # Verify drain errors never disturb WSS RPCs
            def _boom_worker(**_kwargs: Any) -> Any:
                raise ConnectionError("HTTP server unavailable")

            monkeypatch.setattr(daemon_ws, "DeviceAgentWorker", _boom_worker)
            await srv.send_frame({"type": "drain_tasks"})
            await asyncio.sleep(0.05)

            denied = await srv.call_rpc("list_tree", {"repo": "drain-repo"})
            assert denied["type"] == "rpc_error"
            policy = load_device_policy(ib_home)
            policy["repository_import_grants"] = [{
                "local_path": str(repo), "transfer_scope": "source",
                "purpose": "source_analysis", "server_url": server_url,
            }]
            save_device_policy(ib_home, policy)
            r_tree = await srv.call_rpc("list_tree", {"repo": "drain-repo"})
            assert r_tree["type"] == "rpc_result"
            assert any(e["path"] == "src/service.py" for e in r_tree["result"]["entries"])
        finally:
            await client.close()
            with suppress(asyncio.CancelledError, Exception):
                await asyncio.wait_for(run_task, timeout=3.0)
