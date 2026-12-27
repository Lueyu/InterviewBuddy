"""Fail-closed regression tests ensuring explicit workspace opt-out
(`edge.allow_cloud_source_transfer = False`) is strictly enforced across all 4 server paths."""
from __future__ import annotations

from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.harness.tools.generic.exec_tools import (
    RunReadonlyCommandArgs,
    run_readonly_command_tool,
)
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.config_control.cloud_source_policy import apply_cloud_source_transfer_setting
from app.domains.devices.ws_hub import EdgeWsHub
from app.domains.project import repository_import
from app.domains.study.coach_contract import apply_device_status_context
from app.platform.runtime.source_policy import SOURCE_RPC_METHODS, can_dispatch_source_rpc


def test_source_policy_blocks_source_rpcs_when_explicitly_opted_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    # Default (None) remains allowed under Option B; explicit False MUST deny every source RPC
    for method in SOURCE_RPC_METHODS:
        assert can_dispatch_source_rpc(method, {}, allow_cloud_opt_in=None) is True
        assert can_dispatch_source_rpc(method, {}, allow_cloud_opt_in=True) is True
        assert can_dispatch_source_rpc(method, {}, allow_cloud_opt_in=False) is False

    # Explicit opt-out denies repo-mounting sandbox_run while still permitting snippet-only verification
    assert can_dispatch_source_rpc("sandbox_run", {"task_kind": "sandbox.run_repo_tests", "repo": "demo"}, allow_cloud_opt_in=False) is False
    assert (
        can_dispatch_source_rpc(
            "sandbox_run",
            {"task_kind": "sandbox.verify_code", "language": "python", "purpose": "snippet_verify", "code": "print(1)"},
            allow_cloud_opt_in=False,
        )
        is True
    )


@pytest.mark.asyncio
async def test_ws_hub_dispatch_rpc_rejects_source_method_on_explicit_opt_out(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    hub = EdgeWsHub()
    for method in ("list_tree", "read_slices", "read_skeletons", "search_text", "run_readonly_command", "git_forensics"):
        res = await hub.dispatch_rpc(
            workspace_id=99,
            method=method,  # type: ignore[arg-type]
            params={"repo": "demo"},
            allow_cloud_source_opt_in=False,
        )
        assert res["ok"] is False
        assert res["error_code"] == "SOURCE_ANALYSIS_LOCAL_ONLY"


@pytest.mark.asyncio
async def test_run_readonly_command_fails_closed_when_workspace_opted_out(
    db_session, test_workspace, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    apply_cloud_source_transfer_setting(test_workspace, False)
    await db_session.flush()

    ctx = AgentToolContext(
        workspace_id=test_workspace.id,
        paired_devices=("42",),
        online_devices=("42",),
        device_capabilities=frozenset({"readonly_exec"}),
    )
    res = await run_readonly_command_tool(
        db_session,
        ctx,
        RunReadonlyCommandArgs(repo="agent-interview", argv=["git", "log", "-n", "3"]),
    )
    assert res["ok"] is False
    assert res["error_code"] == "SOURCE_ANALYSIS_LOCAL_ONLY"
    assert res["server_exec"] is False


@pytest.mark.asyncio
async def test_repository_import_degrades_to_evidence_card_when_workspace_opted_out(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    ws = SimpleNamespace(
        id=71,
        is_demo=False,
        slug="personal",
        preferences={"edge": {"allow_cloud_source_transfer": False}},
    )
    session = SimpleNamespace(get=AsyncMock(return_value=ws))
    hub = SimpleNamespace(
        has_live_connection=lambda _: True,
        get_workspace_live_telemetry=lambda _: {"online_device_ids": [1]},
        get_device_telemetry=lambda _: {"rpc_methods": ["repo_resolve_or_fetch_v2"]},
        dispatch_rpc=AsyncMock(
            return_value={"ok": False, "error_code": "LOCAL_REPOSITORY_CONSENT_REQUIRED", "message": "consent"}
        ),
    )
    monkeypatch.setattr(repository_import, "get_edge_ws_hub", lambda: hub)
    res = await repository_import.import_repository(
        session,
        SimpleNamespace(account_id=None),
        ws,
        SimpleNamespace(name=None),
        {"category": "code_repo", "provider": "github", "repo": "demo"},
        "https://github.com/example/demo",
        lambda p: p,
    )
    assert res["ok"] is False
    assert hub.dispatch_rpc.call_args.kwargs["params"]["transfer_scope"] == "evidence_card"


def test_coach_contract_respects_turn_cloud_source_transfer_disabled(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    req_disabled: dict = {}
    dir_disabled: dict = {}
    apply_device_status_context(
        {
            "online_wss": True,
            "paired_devices": ("1",),
            "online_devices": ("1",),
            "cloud_source_transfer_enabled": False,
        },
        req_disabled,
        dir_disabled,
    )
    assert req_disabled["device_status"]["source_transfer_allowed"] is False
    assert "PREFER direct fast parallel" not in dir_disabled["device_status_notice"]
    assert "Never try code_* tools directly" in dir_disabled["device_status_notice"]

    req_enabled: dict = {}
    dir_enabled: dict = {}
    apply_device_status_context(
        {
            "online_wss": True,
            "paired_devices": ("1",),
            "online_devices": ("1",),
            "cloud_source_transfer_enabled": True,
        },
        req_enabled,
        dir_enabled,
    )
    assert req_enabled["device_status"]["source_transfer_allowed"] is True
    assert "PREFER direct fast parallel" in dir_enabled["device_status_notice"]
