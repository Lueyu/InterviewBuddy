"""Setting receipts must restore the reviewed fields and preserve newer changes."""

from __future__ import annotations

import pytest
from fastapi import HTTPException

from app.ai.harness.registry import ensure_plugins_bootstrapped
from app.ai.harness.tools.generic.settings_tools import ProposeSettingsPatchArgs, propose_settings_patch_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.domains.config_control.audit import undo_config_audit
from app.domains.config_control.llm_runtime import get_llm_runtime_config, update_llm_runtime_config

pytestmark = pytest.mark.asyncio


async def apply(db, ws, field, value):
    ensure_plugins_bootstrapped()
    ctx = AgentToolContext(workspace_id=ws.id, channel="web", is_owner=False)
    changed = await propose_settings_patch_tool(db, ctx, ProposeSettingsPatchArgs(
        path=f"llm_runtime.{field}", value=value,
    ))
    assert changed["status"] == "applied"
    await db.commit()
    return changed


@pytest.mark.parametrize("initial,field,value", [
    ({"output_budget_preset": "concise"}, "max_output_tokens", 3072),
    ({"output_budget_preset": "detailed"}, "max_output_tokens", 2048),
    ({"max_output_tokens": 3072}, "output_budget_preset", "standard"),
    ({"max_output_tokens": 3584}, "max_output_tokens", None),
])
async def test_undo_paired_limit_and_preset_keeps_later_thinking_change(db_session, test_workspace, initial, field, value):
    ws, db = test_workspace, db_session
    _, before = await update_llm_runtime_config(db, ws, **initial)
    change = await apply(db, ws, field, value)
    assert change["before"] == before[field]
    await apply(db, ws, "thinking_mode", "off")
    current = get_llm_runtime_config(ws)
    assert current[field] == value and current["thinking_mode"] == "disabled"
    result = await undo_config_audit(db, ws, change["audit_id"])
    assert result["ok"] and result["client_effects"] == [{"type": "refresh_context"}]
    after = get_llm_runtime_config(ws)
    assert after["thinking_mode"] == "disabled"
    for key in ("output_budget_preset", "max_output_tokens", "effective_max_output_tokens"):
        assert after[key] == before[key]
    assert (await undo_config_audit(db, ws, change["audit_id"]))["already_undone"]


@pytest.mark.parametrize("first,second", [
    (("thinking_mode", "off"), ("thinking_mode", "on")),
    (("output_budget_preset", "concise"), ("max_output_tokens", 3072)),
    (("max_output_tokens", 3072), ("max_output_tokens", 3584)),
])
async def test_an_old_config_receipt_must_not_erase_newer_edits(db_session, test_workspace, first, second):
    ws, db = test_workspace, db_session
    old = await apply(db, ws, *first)
    recent = await apply(db, ws, *second)
    before = get_llm_runtime_config(ws)
    with pytest.raises(HTTPException) as exc:
        await undo_config_audit(db, ws, old["audit_id"])
    assert exc.value.status_code == 409
    assert get_llm_runtime_config(ws) == before
    assert (await undo_config_audit(db, ws, recent["audit_id"]))["ok"]
    assert (await undo_config_audit(db, ws, old["audit_id"]))["ok"]
    assert get_llm_runtime_config(ws)["output_budget_preset"] == "standard"
    assert get_llm_runtime_config(ws)["thinking_mode"] == "auto"


async def test_legacy_partial_budget_is_not_silently_reset(db_session, test_workspace):
    from app.domains.config_control.audit import record_config_audit

    db, ws = db_session, test_workspace
    path = "llm_runtime.output_budget_preset"
    record = await record_config_audit(
        db, workspace_id=ws.id, domain="llm_runtime", action="propose_settings_patch", summary="历史篇幅",
        before={"_undo_kind": "setting", "path": path, "value": "custom"},
        after={"path": path, "value": "standard"}, undo_supported=True,
    )
    with pytest.raises(HTTPException) as exc:
        await undo_config_audit(db, ws, record.id)
    assert exc.value.status_code == 409
    assert not record.undone_at


async def test_workspace_runtime_undo_preserves_subsequent_changes_to_other_fields(db_session, test_workspace):
    from app.api.v1.config_actions import LlmRuntimeUpdateBody, put_workspace_llm_runtime

    db, ws = db_session, test_workspace
    req = LlmRuntimeUpdateBody(output_budget_preset="concise")
    old = await put_workspace_llm_runtime(req, db, ws, principal=None)
    await apply(db, ws, "thinking_mode", "on")
    assert (await undo_config_audit(db, ws, old["audit_id"]))["ok"]
    assert get_llm_runtime_config(ws)["thinking_mode"] == "enabled"
    other = await put_workspace_llm_runtime(req, db, ws, principal=None)
    await apply(db, ws, "max_output_tokens", 3072)
    with pytest.raises(HTTPException) as exc:
        await undo_config_audit(db, ws, other["audit_id"])
    assert exc.value.status_code == 409
    assert get_llm_runtime_config(ws)["max_output_tokens"] == 3072
