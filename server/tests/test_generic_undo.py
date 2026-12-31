"""Tests for Task A4: Registry-driven generic ConfigAuditLog undo & legacy fallback."""
from __future__ import annotations

from typing import Any

import pytest
from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict

from app.ai.harness.contracts import OpSpec, ResourceKind, SettingSpec
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.domains.config_control.audit import record_config_audit, undo_config_audit


class _MemUndoArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    text: str


class _MemItem(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int


async def _list_empty(_s: Any, _c: Any, **_k: Any) -> list[dict[str, Any]]:
    return []


async def _get_none(_s: Any, _c: Any, _i: Any) -> dict[str, Any] | None:
    return None


async def _noop_handler(_s: Any, _c: Any, _a: Any) -> dict[str, Any]:
    return {"ok": True}


@pytest.mark.asyncio
async def test_generic_undo_setting_and_resource_op_and_idempotency(db_session, test_workspace) -> None:
    reg = get_harness_registry()
    reg.clear()
    try:
        async def get_theme(_session: Any, _ctx: Any) -> str:
            return str((test_workspace.preferences or {}).get("theme", "system"))

        async def set_theme(session: Any, ctx: Any, value: Any) -> dict[str, Any]:
            assert ctx.workspace_id == test_workspace.id
            test_workspace.preferences = {**(test_workspace.preferences or {}), "theme": value}
            await session.flush()
            return {"client_effects": [{"type": "set_theme", "value": value}]}

        reg.settings.register(
            SettingSpec(
                path="ui.theme",
                scope="workspace",
                value_model=str,
                description="UI Theme",
                risk="T1",
                getter=get_theme,
                setter=set_theme,
                client_effect="set_theme",
            )
        )

        # 1. Generic setting undo restores previous value & merges client_effects + idempotent second call
        test_workspace.preferences = {**(test_workspace.preferences or {}), "theme": "dark"}
        audit_setting = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="ui",
            action="set_setting",
            risk_tier="T1",
            target_ref="ui.theme",
            summary="Switch theme to dark",
            before={"_undo_kind": "setting", "path": "ui.theme", "value": "light"},
            after={"path": "ui.theme", "value": "dark"},
            undo_supported=True,
        )
        await db_session.commit()

        res1 = await undo_config_audit(db_session, test_workspace, audit_setting.id, is_owner=False)
        assert res1["ok"] is True
        assert res1["already_undone"] is False
        assert (test_workspace.preferences or {}).get("theme") == "light"
        assert {"type": "refresh_context"} in res1["client_effects"]
        assert {"type": "set_theme", "value": "light"} in res1["client_effects"]

        res2 = await undo_config_audit(db_session, test_workspace, audit_setting.id, is_owner=False)
        assert res2["ok"] is True
        assert res2["already_undone"] is True
        assert res2["client_effects"] == []

        # 2. Generic resource_op undo calls OpSpec.undo & merges returned client_effects
        undo_calls: list[dict[str, Any]] = []

        async def undo_mem(_session: Any, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
            undo_calls.append({"ws_id": ctx.workspace_id, "is_owner": ctx.is_owner, "before": before})
            return {"client_effects": [{"type": "refresh_session"}]}

        reg.resources.register(
            ResourceKind(
                kind="memory",
                description="Memory item",
                item_model=_MemItem,
                list_handler=_list_empty,
                get_handler=_get_none,
                ops={
                    "update": OpSpec(
                        name="update",
                        args_model=_MemUndoArgs,
                        risk="T1",
                        handler=_noop_handler,
                        undo=undo_mem,
                    ),
                    "delete_no_undo": OpSpec(
                        name="delete_no_undo",
                        args_model=_MemUndoArgs,
                        risk="T1",
                        handler=_noop_handler,
                        undo=None,
                    ),
                },
            )
        )

        audit_res = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="memory",
            action="memory.update",
            risk_tier="T1",
            target_ref="memory:99",
            summary="Update memory",
            before={
                "_undo_kind": "resource_op",
                "_resource_kind": "memory",
                "_undo_op": "update",
                "before": {"memory_id": 99, "content": "old memory"},
            },
            after={"memory_id": 99, "content": "new memory"},
            undo_supported=True,
        )
        await db_session.commit()

        res_op = await undo_config_audit(db_session, test_workspace, audit_res.id, is_owner=True)
        assert res_op["ok"] is True
        assert res_op["already_undone"] is False
        assert len(undo_calls) == 1
        assert undo_calls[0]["ws_id"] == test_workspace.id
        assert undo_calls[0]["is_owner"] is True
        assert undo_calls[0]["before"]["content"] == "old memory"
        assert {"type": "refresh_session"} in res_op["client_effects"]

        # 3. Unknown action & non-undoable audit raise HTTP 409
        audit_unknown = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="misc",
            action="totally_unknown_action",
            risk_tier="T1",
            summary="Unknown",
            before={},
            after={},
            undo_supported=True,
        )
        audit_no_undo = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="memory",
            action="memory.delete_no_undo",
            risk_tier="T1",
            summary="No undo",
            before={"_undo_kind": "resource_op", "_resource_kind": "memory", "_undo_op": "delete_no_undo"},
            after={},
            undo_supported=True,
        )
        audit_flagged_false = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="ui",
            action="set_setting",
            risk_tier="T1",
            summary="Disabled undo",
            before={},
            after={},
            undo_supported=False,
        )
        await db_session.commit()

        for bad_audit in (audit_unknown, audit_no_undo, audit_flagged_false):
            with pytest.raises(HTTPException) as exc_info:
                await undo_config_audit(db_session, test_workspace, bad_audit.id, is_owner=True)
            assert exc_info.value.status_code == 409

        # 4. Owner-only setting undo enforces is_owner
        async def set_owner_only(_s: Any, _c: Any, _v: Any) -> None:
            return None

        reg.settings.register(
            SettingSpec(
                path="system.flag",
                scope="global",
                value_model=bool,
                description="Owner flag",
                risk="T1",
                getter=get_theme,
                setter=set_owner_only,
                required_role="owner",
            )
        )
        audit_owner = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="system",
            action="set_setting",
            risk_tier="T1",
            target_ref="system.flag",
            summary="Owner flag",
            before={"_undo_kind": "setting", "path": "system.flag", "value": False},
            after={"path": "system.flag", "value": True},
            undo_supported=True,
        )
        await db_session.commit()
        with pytest.raises(HTTPException) as exc_owner:
            await undo_config_audit(db_session, test_workspace, audit_owner.id, is_owner=False)
        assert exc_owner.value.status_code == 403
    finally:
        reg.clear()
        ensure_plugins_bootstrapped(reset=True)
