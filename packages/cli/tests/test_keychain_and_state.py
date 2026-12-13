"""TDD tests for packages/cli: <IB_HOME>, config.toml, device.sqlite WAL, keychain fallback, BYOK Plan C/A/B & profile_sync."""
from __future__ import annotations

import json
import os
from pathlib import Path
import sqlite3
import stat
import sys

import httpx
import pytest


def test_ib_home_resolution_across_platforms(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    from interviewbuddy_cli.state_db import resolve_ib_home

    custom = tmp_path / "custom-ib"
    monkeypatch.setenv("IB_HOME", str(custom))
    assert resolve_ib_home() == custom.resolve()

    monkeypatch.delenv("IB_HOME", raising=False)
    monkeypatch.setattr(sys, "platform", "win32")
    monkeypatch.setenv("LOCALAPPDATA", str(tmp_path / "WinLocal"))
    assert resolve_ib_home() == (tmp_path / "WinLocal" / "InterviewBuddy").resolve()

    monkeypatch.setattr(sys, "platform", "darwin")
    monkeypatch.setenv("HOME", str(tmp_path / "MacHome"))
    monkeypatch.setattr(Path, "home", classmethod(lambda cls: tmp_path / "MacHome"))
    assert resolve_ib_home() == (tmp_path / "MacHome" / "Library" / "Application Support" / "InterviewBuddy").resolve()

    monkeypatch.setattr(sys, "platform", "linux")
    monkeypatch.delenv("XDG_DATA_HOME", raising=False)
    assert resolve_ib_home() == (tmp_path / "MacHome" / ".local" / "share" / "interviewbuddy").resolve()


def test_config_toml_device_yaml_and_sqlite_wal(tmp_path: Path) -> None:
    from interviewbuddy_cli.state_db import (
        DeviceStateDB,
        ensure_ib_layout,
        load_config,
        load_device_policy,
        save_config,
        save_device_policy,
    )

    ib_home = ensure_ib_layout(tmp_path / "ib")
    for sub in ("repos", "index", "library-index", "profile", "logs"):
        assert (ib_home / sub).is_dir()

    # config.toml never persists secrets
    save_config(ib_home, {"server_url": "https://api.example.com", "device_id": 7, "device_name": "Workstation"})
    cfg = load_config(ib_home)
    assert cfg["server_url"] == "https://api.example.com"
    assert cfg["device_id"] == 7
    with pytest.raises(ValueError, match="secret"):
        save_config(ib_home, {"server_url": "https://api.example.com", "api_key": "sk-proj-forbidden1234567890"})

    # device.yaml round-trip
    pol = load_device_policy(ib_home)
    pol["repos"]["rag"] = {
        "path": str(tmp_path / "rag"),
        "allow_excerpts": True,
        "test_commands": {"unit": ["pytest", "-q"]},
    }
    pol["trusted_private_hosts"] = ["git.corp.local"]
    save_device_policy(ib_home, pol)
    reloaded = load_device_policy(ib_home)
    assert reloaded["repos"]["rag"]["allow_excerpts"] is True
    assert reloaded["repos"]["rag"]["test_commands"]["unit"] == ["pytest", "-q"]
    assert "git.corp.local" in reloaded["trusted_private_hosts"]

    # device.sqlite WAL mode + task mirror + approvals + logs
    db = DeviceStateDB(ib_home / "device.sqlite")
    with sqlite3.connect(str(ib_home / "device.sqlite")) as raw:
        mode = raw.execute("PRAGMA journal_mode").fetchone()[0]
        assert str(mode).lower() == "wal"

    db.upsert_task_mirror({"id": "dt_1", "kind": "project.scan", "status": "leased", "fencing_token": 1, "params": {"repo": "rag"}})
    assert db.get_task_mirror("dt_1")["status"] == "leased"

    db.register_repo("rag", str(tmp_path / "rag"), repo_url="https://github.com/acme/rag", allow_excerpts=True, last_commit_sha="a" * 40)
    assert db.get_repo("rag")["allow_excerpts"] is True

    assert db.has_approval("project.scan", "repo:rag") is False
    db.record_approval("dt_1", "project.scan", "repo:rag", decision="approved")
    assert db.has_approval("project.scan", "repo:rag") is True

    db.append_job_log("dt_1", "info", "Started scan")
    assert len(db.list_job_logs("dt_1")) == 1


def test_keychain_file_fallback_and_os_backend(tmp_path: Path) -> None:
    from interviewbuddy_cli.keychain import CredentialsFileBackend, KeychainStore

    cred_file = tmp_path / ".interviewbuddy" / "credentials"
    store = KeychainStore(backend=CredentialsFileBackend(cred_file))
    store.set_secret("device_token", "ib_dev_secret_token_abc")
    assert cred_file.is_file()
    assert store.get_secret("device_token") == "ib_dev_secret_token_abc"
    if os.name != "nt":
        mode = stat.S_IMODE(cred_file.stat().st_mode)
        assert mode == 0o600
    store.delete_secret("device_token")
    assert store.get_secret("device_token") is None


def test_byok_plan_c_a_b_precedence_and_revocation_cleanup(tmp_path: Path) -> None:
    from interviewbuddy_cli.byok_sync import (
        NoModelKeyError,
        clear_local_key,
        resolve_model_execution_plan,
        set_local_key,
        sync_cloud_byok,
    )
    from interviewbuddy_cli.keychain import CredentialsFileBackend, KeychainStore
    from interviewbuddy_cli.state_db import ensure_ib_layout, save_config

    ib_home = ensure_ib_layout(tmp_path / "ib")
    keychain = KeychainStore(backend=CredentialsFileBackend(tmp_path / "creds"))

    def _handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(410, json={"detail": {"code": "CLOUD_BYOK_STORAGE_DISABLED"}})

    client = httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://api.example.com")

    # 1. No keys & Plan B disabled -> raises NoModelKeyError
    with pytest.raises(NoModelKeyError):
        resolve_model_execution_plan(ib_home, keychain)

    # 2. Legacy Plan C cloud BYOK sync is disabled/deprecated & clears any stale cached cloud keys
    sync_res = sync_cloud_byok(client, device_token="ib_dev_123", keychain=keychain)
    assert sync_res["synced"] is False
    assert sync_res["deprecated"] is True
    assert sync_res["cleared"] is True

    # 3. Local-only Keychain key (Plan A) resolves directly without cloud round-trip
    set_local_key(keychain, provider="deepseek", api_key="sk-local-plan-a-override-999", base_url="https://api.deepseek.com/v1", model="deepseek-chat")
    plan_a = resolve_model_execution_plan(ib_home, keychain)
    assert plan_a.plan == "A" and plan_a.direct_vendor_call is True
    assert plan_a.api_key == "sk-local-plan-a-override-999"

    # Clear Plan A -> no keys left -> raises NoModelKeyError
    clear_local_key(keychain, provider="deepseek")
    with pytest.raises(NoModelKeyError):
        resolve_model_execution_plan(ib_home, keychain)

    # 4. Plan B explicit cloud relay flag emits explicit warning
    save_config(ib_home, {"server_url": "https://api.example.com", "plan_b_cloud_relay": True})
    plan_b = resolve_model_execution_plan(ib_home, keychain)
    assert plan_b.plan == "B" and plan_b.direct_vendor_call is False
    assert "云端" in (plan_b.warning or "")


def test_profile_sync_optimistic_concurrency_and_secret_check(tmp_path: Path) -> None:
    from interviewbuddy_cli.profile_sync import ProfileConflictError, ProfileSecretError, pull_profile, push_profile
    from interviewbuddy_cli.state_db import ensure_ib_layout

    ib_home = ensure_ib_layout(tmp_path / "ib")
    server_docs = {"agent.md": {"content": "# Agent v1\nStrict facts.", "version": 1}}

    def _handler(request: httpx.Request) -> httpx.Response:
        if request.method == "GET" and request.url.path == "/api/v1/authored":
            return httpx.Response(200, json={"items": [{"path": k, "version": v["version"]} for k, v in server_docs.items()]})
        if request.method == "GET" and request.url.path.startswith("/api/v1/authored/"):
            doc_path = request.url.path.removeprefix("/api/v1/authored/")
            doc = server_docs.get(doc_path)
            if not doc:
                return httpx.Response(404)
            return httpx.Response(200, json={"path": doc_path, **doc})
        if request.method == "PUT" and request.url.path.startswith("/api/v1/authored/"):
            doc_path = request.url.path.removeprefix("/api/v1/authored/")
            body = json.loads(request.content.decode("utf-8"))
            cur = server_docs.get(doc_path)
            actual_ver = cur["version"] if cur else 0
            if body.get("base_version") is not None and body["base_version"] != actual_ver:
                return httpx.Response(409, json={"detail": {"code": "VERSION_CONFLICT", "actual_version": actual_ver}})
            new_ver = actual_ver + 1
            server_docs[doc_path] = {"content": body["content"], "version": new_ver}
            return httpx.Response(200, json={"path": doc_path, "version": new_ver})
        return httpx.Response(404)

    client = httpx.Client(transport=httpx.MockTransport(_handler), base_url="https://api.example.com")
    pulled = pull_profile(client, ib_home=ib_home, device_token="ib_dev_1")
    assert pulled["pulled"] == ["agent.md"]
    assert (ib_home / "profile" / "agent.md").read_text(encoding="utf-8") == "# Agent v1\nStrict facts."

    # Secret check blocks push locally before sending HTTP
    (ib_home / "profile" / "agent.md").write_text("key=sk-proj-leakedkey1234567890abcd", encoding="utf-8")
    with pytest.raises(ProfileSecretError):
        push_profile(client, ib_home=ib_home, device_token="ib_dev_1")

    # Simulate remote concurrent edit -> 409 conflict surfaced with diff
    (ib_home / "profile" / "agent.md").write_text("# Agent local edit", encoding="utf-8")
    server_docs["agent.md"]["version"] = 2
    with pytest.raises(ProfileConflictError) as exc_info:
        push_profile(client, ib_home=ib_home, device_token="ib_dev_1")
    assert exc_info.value.actual_version == 2
