"""End-to-end handler tests for Wave 3 CLI DeviceAgent (W3-D exec/sandbox + W3-F source.import_url)."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess
from types import SimpleNamespace

import httpx


def _init_git_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "app.py").write_text("def add(a: int, b: int) -> int:\n    return a + b\n", encoding="utf-8")
    (root / "README.md").write_text("# Demo\nSample repo.\n", encoding="utf-8")
    subprocess.run(["git", "init"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "config", "user.name", "Test User"], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "add", "."], cwd=str(root), check=True, capture_output=True)
    subprocess.run(["git", "commit", "-m", "initial commit"], cwd=str(root), check=True, capture_output=True)
    return root


def test_device_agent_readonly_argv_policy_and_execution(tmp_path: Path) -> None:
    from interviewbuddy_cli.device_agent import _handle_project_git_digest
    from interviewbuddy_cli.local_policy import evaluate_task_policy
    from interviewbuddy_cli.state_db import DeviceStateDB, ensure_ib_layout, load_device_policy

    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo = _init_git_repo(tmp_path / "sample-repo")
    policy = load_device_policy(ib_home)
    policy["repos"]["sample"] = {"path": str(repo), "allow_excerpts": False, "test_commands": {}}
    db = DeviceStateDB(ib_home / "device.sqlite")

    bad_dec = evaluate_task_policy(
        {"id": "t_bad", "kind": "project.git_digest", "params": {"repo": "sample", "argv": ["git", "push", "origin", "main"]}},
        policy=policy,
        state_db=db,
    )
    assert bad_dec.allowed is False
    assert bad_dec.reason_code == "DISALLOWED_READONLY_COMMAND"

    good_task = {
        "id": "t_ok",
        "kind": "project.git_digest",
        "params": {"repo": "sample", "argv": ["git", "log", "-n", "1", "--oneline"]},
    }
    good_dec = evaluate_task_policy(good_task, policy=policy, state_db=db)
    assert good_dec.allowed is True
    assert good_dec.action == "execute"
    res = _handle_project_git_digest(good_task, good_dec, SimpleNamespace(ib_home=ib_home))  # type: ignore[arg-type]
    assert res["ok"] is True
    assert res["exit_code"] == 0
    assert "initial commit" in res["stdout"]


def test_device_agent_sandbox_handlers_delegate_to_codekit_docker_sandbox(monkeypatch, tmp_path: Path) -> None:
    from codekit import SandboxExecResult
    from interviewbuddy_cli import device_agent
    from interviewbuddy_cli.local_policy import LocalPolicyDecision

    captured_reqs: list[tuple[object, object]] = []

    class _FakeSandbox:
        async def execute_cold(self, req, *, registered_repos=None):
            captured_reqs.append((req, registered_repos))
            return SandboxExecResult(
                ok=True,
                status="passed",
                exit_code=0,
                stdout="2 passed",
                stderr="",
                duration_ms=12.5,
                passed_count=2,
                total_count=2,
                cleaned_up=True,
            )

    monkeypatch.setattr(device_agent, "_create_local_sandbox", lambda: _FakeSandbox())
    handler_verify = device_agent.get_task_handler("sandbox.verify_code")
    handler_repo = device_agent.get_task_handler("sandbox.run_repo_tests")
    assert handler_verify is device_agent._handle_sandbox_verify_code
    assert handler_repo is device_agent._handle_sandbox_run_repo_tests

    dummy_ctx = SimpleNamespace(ib_home=tmp_path)
    dec_verify = LocalPolicyDecision(allowed=True, action="execute", reason_code="OK", message="ok", scope_key="sandbox:verify_code")
    res_verify = handler_verify(
        {
            "id": "dt_v1",
            "kind": "sandbox.verify_code",
            "params": {"language": "python", "code": "print(1)", "read_only_files": {"helper.py": "X = 1\n"}},
        },
        dec_verify,
        dummy_ctx,  # type: ignore[arg-type]
    )
    assert res_verify["ok"] is True
    assert res_verify["passed_count"] == 2
    assert captured_reqs[0][0].purpose == "snippet_verify"
    assert captured_reqs[0][0].read_only_files == {"helper.py": "X = 1\n"}

    repo_dir = tmp_path / "repo"
    repo_dir.mkdir()
    dec_repo = LocalPolicyDecision(
        allowed=True,
        action="execute",
        reason_code="OK",
        message="ok",
        scope_key="repo_test:demo:unit",
        resolved_repo_path=repo_dir,
        test_command=["pytest", "-q"],
    )
    res_repo = handler_repo(
        {"id": "dt_r1", "kind": "sandbox.run_repo_tests", "params": {"repo": "demo", "command_key": "unit"}},
        dec_repo,
        dummy_ctx,  # type: ignore[arg-type]
    )
    assert res_repo["ok"] is True
    assert captured_reqs[1][0].purpose == "readonly_unittest"
    assert captured_reqs[1][0].command == ["pytest", "-q"]
    assert captured_reqs[1][1] == [repo_dir]


def test_device_agent_source_import_url_auth_ladder_and_card_upload(monkeypatch, tmp_path: Path) -> None:
    from codekit.git_fetch import GitFetchError, GitFetchResult
    from interviewbuddy_cli import device_agent
    from interviewbuddy_cli.auth_ladder import AuthResolution
    from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy

    ib_home = ensure_ib_layout(tmp_path / "ib")
    cloned_repo = _init_git_repo(tmp_path / "cloned-src")
    pol = load_device_policy(ib_home)
    pol["repos"] = {}
    pol['repository_import_grants'] = [{'url': 'https://github.com/org/cloned-src.git', 'transfer_scope': 'source', 'purpose': 'source_analysis', 'server_url': 'https://api.example.com'}]
    from interviewbuddy_cli.state_db import save_device_policy
    save_device_policy(ib_home, pol)

    attempts: list[str | None] = []
    progress_calls: list[dict] = []
    uploaded_cards: list[dict] = []

    def _fake_clone(url, dest_dir, **kwargs):
        tok = kwargs.get("auth_token")
        attempts.append(tok)
        if tok is None:
            raise GitFetchError("Authentication required")
        return GitFetchResult(
            url=url,
            local_path=cloned_repo,
            commit_sha="deadbeef" * 5,
            branch="main",
            file_count=2,
            total_bytes=256,
            resolved_ips=("93.184.216.34",),
        )

    def _fake_auth(host, *, credentials_path=None, status_callback=None, **_kw):
        if status_callback:
            status_callback({
                "status": "awaiting_user_auth",
                "verification_uri": "https://github.com/login/device",
                "user_code": "ABCD-1234",
                "token": "gho_SECRET_NEVER_SEND_TO_PROGRESS",
            })
        return AuthResolution(
            ok=True,
            host=host,
            method="device_flow",
            status="authenticated",
            token="gho_SECRET_NEVER_SEND_TO_PROGRESS",
        )

    def _fake_build_card(repo_path, **kwargs):
        return {
            "schema_version": "project-card.v1",
            "card_id": "card_test_1",
            "provenance": "repository_observation",
            "repo": {"name": "cloned-src", "commit_sha": "deadbeef" * 5},
            "summary": "Demo project summary",
        }

    def _transport_handler(request: httpx.Request) -> httpx.Response:
        body = json.loads(request.content.decode("utf-8")) if request.content else {}
        if request.url.path.endswith("/progress"):
            progress_calls.append(body)
        elif request.url.path == "/api/v1/project-cards/import":
            uploaded_cards.append(body)
        return httpx.Response(200, json={"ok": True, "id": 1})

    monkeypatch.setattr(device_agent, "evaluate_host_policy", lambda url, **_kw: SimpleNamespace(allowed=True, host="github.com", reason_code="OK", message="ok"))
    monkeypatch.setattr(device_agent, "hardened_git_clone", _fake_clone)
    monkeypatch.setattr(device_agent, "resolve_git_auth", _fake_auth)
    monkeypatch.setattr(device_agent, "build_deep_card", _fake_build_card)

    client = httpx.Client(transport=httpx.MockTransport(_transport_handler), base_url="https://api.example.com")
    ctx = device_agent.DeviceTaskContext(
        ib_home=ib_home,
        state_db=SimpleNamespace(),  # type: ignore[arg-type]
        keychain=SimpleNamespace(),  # type: ignore[arg-type]
        policy=pol,
        server_url="https://api.example.com",
        device_token="ib_dev_tok",
        client=client,
        task={"id": "dt_imp_1", "kind": "source.import_url", "params": {"url": "https://github.com/org/cloned-src.git"}, "lease_token": "lt_1", "fencing_token": 1},
    )
    decision = SimpleNamespace(allowed=True, allow_excerpts=False, scope_key="host:github.com")
    handler = device_agent.get_task_handler("source.import_url")
    assert handler is device_agent._handle_source_import_url

    res = handler(
        {"id": "dt_imp_1", "kind": "source.import_url", "params": {"url": "https://github.com/org/cloned-src.git"}},
        decision,  # type: ignore[arg-type]
        ctx,
    )
    assert res["card_id"] == "card_test_1"
    assert attempts == [None, "gho_SECRET_NEVER_SEND_TO_PROGRESS"]
    assert len(progress_calls) == 1
    assert progress_calls[0]["status"] == "awaiting_user_auth"
    assert "token" not in (progress_calls[0].get("progress") or {})
    assert "gho_SECRET_NEVER_SEND_TO_PROGRESS" not in json.dumps(progress_calls)
    assert len(uploaded_cards) == 1
    assert uploaded_cards[0]["card_id"] == "card_test_1"
