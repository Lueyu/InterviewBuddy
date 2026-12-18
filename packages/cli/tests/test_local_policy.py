"""TDD tests for local_policy.py (9 task kinds, allow_excerpts, approvals), device_agent.py & grill.py."""
from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest


def _make_sample_repo(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "app.py").write_text(
        '"""Sample service."""\n\n\ndef handle_request(user_id: int) -> dict:\n    return {"user_id": user_id}\n',
        encoding="utf-8",
    )
    (root / "README.md").write_text("# Demo Repo\nMinimal sample project.\n", encoding="utf-8")
    return root


def test_local_policy_9_kinds_excerpts_approvals_and_rejections(tmp_path: Path) -> None:
    from interviewbuddy_cli.local_policy import evaluate_task_policy
    from interviewbuddy_cli.state_db import DeviceStateDB, ensure_ib_layout, load_device_policy, save_device_policy

    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo_a = _make_sample_repo(tmp_path / "repo-a")
    repo_b = _make_sample_repo(tmp_path / "repo-b")

    pol = load_device_policy(ib_home)
    pol["repos"] = {
        "repo-a": {"path": str(repo_a), "allow_excerpts": False, "test_commands": {"unit": ["pytest", "-q"]}},
        "repo-b": {"path": str(repo_b), "allow_excerpts": True, "test_commands": {}},
    }
    pol["trusted_private_hosts"] = ["git.internal.corp"]
    save_device_policy(ib_home, pol)
    db = DeviceStateDB(ib_home / "device.sqlite")

    # 1. project.scan -> first_confirm on repo-a, allow_excerpts=False
    d_scan_1 = evaluate_task_policy(
        {"id": "t1", "kind": "project.scan", "params": {"repo": "repo-a"}},
        policy=pol,
        state_db=db,
    )
    assert d_scan_1.allowed is True and d_scan_1.action == "prompt_confirm" and d_scan_1.allow_excerpts is False

    # After recording repo approval, subsequent project.scan auto-executes
    db.record_approval("t1", "project.scan", d_scan_1.scope_key, decision="approved")
    d_scan_2 = evaluate_task_policy(
        {"id": "t2", "kind": "project.scan", "params": {"repo": "repo-a"}},
        policy=pol,
        state_db=db,
    )
    assert d_scan_2.allowed is True and d_scan_2.action == "execute" and d_scan_2.resolved_repo_path == repo_a.resolve()

    # 2. allow_excerpts=True on repo-b
    d_dd = evaluate_task_policy(
        {"id": "t3", "kind": "project.deep_dive", "params": {"repo": "repo-b", "question": "how does handle_request work?"}},
        policy=pol,
        state_db=db,
    )
    assert d_dd.allowed is True and d_dd.allow_excerpts is True

    # 3. project.git_digest & sandbox.verify_code & knowledge.search default to auto
    assert evaluate_task_policy({"id": "t4", "kind": "project.git_digest", "params": {"repo": "repo-a"}}, policy=pol, state_db=db).action == "execute"
    assert evaluate_task_policy({"id": "t5", "kind": "sandbox.verify_code", "params": {"language": "python", "code": "print(1)"}}, policy=pol, state_db=db).action == "execute"
    assert evaluate_task_policy({"id": "t6", "kind": "knowledge.search", "params": {"repo": "repo-a", "query": "handle_request"}}, policy=pol, state_db=db).action == "execute"

    # 4. sandbox.run_repo_tests -> always_confirm + pre-registered command_key only!
    d_rt = evaluate_task_policy(
        {"id": "t7", "kind": "sandbox.run_repo_tests", "params": {"repo": "repo-a", "command_key": "unit"}},
        policy=pol,
        state_db=db,
    )
    assert d_rt.allowed is True and d_rt.action == "prompt_confirm" and d_rt.test_command == ["pytest", "-q"]
    # Unregistered command_key or arbitrary argv rejected
    d_rt_bad = evaluate_task_policy(
        {"id": "t8", "kind": "sandbox.run_repo_tests", "params": {"repo": "repo-a", "command_key": "rm_rf"}},
        policy=pol,
        state_db=db,
    )
    assert d_rt_bad.allowed is False and d_rt_bad.action == "reject"
    d_rt_argv = evaluate_task_policy(
        {"id": "t8b", "kind": "sandbox.run_repo_tests", "params": {"repo": "repo-a", "command_key": "unit", "argv": ["bash"]}},
        policy=pol,
        state_db=db,
    )
    assert d_rt_argv.allowed is False and d_rt_argv.action == "reject"

    # 5. profile.pull -> always_confirm
    d_prof = evaluate_task_policy({"id": "t9", "kind": "profile.pull", "params": {}}, policy=pol, state_db=db)
    assert d_prof.allowed is True and d_prof.action == "prompt_confirm"

    # 6. source.import_url -> 8 built-in hosts auto, unknown public confirm, private blocked unless trusted_private_hosts
    assert evaluate_task_policy({"id": "t10", "kind": "source.import_url", "params": {"url": "https://github.com/org/repo"}}, policy=pol, state_db=db).action == "execute"
    assert evaluate_task_policy({"id": "t11", "kind": "source.import_url", "params": {"url": "https://git.example.org/org/repo"}}, policy=pol, state_db=db).action == "prompt_confirm"
    assert evaluate_task_policy({"id": "t12", "kind": "source.import_url", "params": {"url": "https://192.168.1.50/org/repo"}}, policy=pol, state_db=db).action == "reject"
    assert evaluate_task_policy({"id": "t13", "kind": "source.import_url", "params": {"url": "https://git.internal.corp/org/repo"}}, policy=pol, state_db=db).action == "prompt_confirm"
    assert evaluate_task_policy({"id": "t14", "kind": "source.import_url", "params": {"url": "file:///etc/passwd"}}, policy=pol, state_db=db).action == "reject"

    # 7. Reject unregistered repos, path traversal, unknown task kind, git write
    assert evaluate_task_policy({"id": "t15", "kind": "project.scan", "params": {"repo": "unregistered"}}, policy=pol, state_db=db).action == "reject"
    assert evaluate_task_policy({"id": "t16", "kind": "project.scan", "params": {"repo": "../../etc"}}, policy=pol, state_db=db).action == "reject"
    assert evaluate_task_policy({"id": "t17", "kind": "knowledge.search", "params": {"repo": "repo-a", "op": "read_slices", "slices": [{"path": "../secret.env", "start_line": 1, "end_line": 5}]}}, policy=pol, state_db=db).action == "reject"
    assert evaluate_task_policy({"id": "t18", "kind": "git.push", "params": {"repo": "repo-a"}}, policy=pol, state_db=db).action == "reject"


def test_device_agent_worker_handler_registry_and_poll_once(tmp_path: Path) -> None:
    from interviewbuddy_cli.device_agent import DeviceAgentWorker, register_task_handler
    from interviewbuddy_cli.state_db import ensure_ib_layout, load_device_policy, save_device_policy

    ib_home = ensure_ib_layout(tmp_path / "ib")
    repo_dir = _make_sample_repo(tmp_path / "my-repo")
    pol = load_device_policy(ib_home)
    pol["repos"]["my-repo"] = {"path": str(repo_dir), "allow_excerpts": False, "test_commands": {}}
    save_device_policy(ib_home, pol)

    called_custom: list[dict] = []

    def _custom_sandbox(task: dict, _policy_decision, _ctx) -> dict:
        called_custom.append(task)
        return {"ok": True, "status": "passed", "stdout": "42", "stderr": "", "passed_count": 1, "total_count": 1}

    register_task_handler("sandbox.verify_code", _custom_sandbox)

    events: list[tuple[str, str, dict | None]] = []
    tasks_queue = [
        {"id": "dt_sandbox", "kind": "sandbox.verify_code", "params": {"language": "python", "code": "print(42)"}, "lease_token": "lt_1", "fencing_token": 1},
        {"id": "dt_bad", "kind": "project.scan", "params": {"repo": "unknown-repo"}, "lease_token": "lt_2", "fencing_token": 1},
    ]

    def _handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode("utf-8")) if request.content else None
        events.append((request.method, path, body))
        if path == "/api/v1/devices/tasks/next":
            return httpx.Response(200, json={"task": tasks_queue.pop(0) if tasks_queue else None})
        return httpx.Response(200, json={"ok": True, "status": "done"})

    client = httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://api.example.com")
    worker = DeviceAgentWorker(ib_home=ib_home, server_url="https://api.example.com", device_token="ib_dev_1", client=client)

    assert worker.poll_once(wait=0) is True
    assert len(called_custom) == 1
    assert any(p == "/api/v1/devices/tasks/dt_sandbox/complete" for _, p, _ in events)

    assert worker.poll_once(wait=0) is True
    assert any(p == "/api/v1/devices/tasks/dt_bad/reject" for _, p, _ in events)


def test_grill_exports_card_and_push_requires_explicit_confirmation(tmp_path: Path) -> None:
    from interviewbuddy_cli.grill import push_project_card, run_research

    repo_dir = _make_sample_repo(tmp_path / "grill-repo")
    out_card = tmp_path / "project-card.v1.json"
    result = run_research(repo_dir, ib_home=tmp_path / "ib_home", export_card_path=out_card)
    assert out_card.is_file()
    card = result["card"]
    assert card["schema_version"] == "project-card.v1"
    assert card["provenance"] == "repository_observation"

    calls: list[str] = []

    def _handler(request: httpx.Request) -> httpx.Response:
        calls.append(request.url.path)
        return httpx.Response(200, json={"id": 99, "card_id": card["card_id"], "commit_sha": card["repo"]["commit_sha"]})

    client = httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://api.example.com")

    # Declined confirmation -> zero network requests
    aborted = push_project_card(card, server_url="https://api.example.com", device_token="ib_dev_1", confirm_fn=lambda _preview: False, client=client)
    assert aborted["pushed"] is False and len(calls) == 0

    # Explicit confirmation -> posts /api/v1/project-cards/import
    pushed = push_project_card(card, server_url="https://api.example.com", device_token="ib_dev_1", confirm_fn=lambda _preview: True, client=client)
    assert pushed["pushed"] is True and calls == ["/api/v1/project-cards/import"]
