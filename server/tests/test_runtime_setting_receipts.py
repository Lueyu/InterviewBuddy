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


@pytest.mark.parametrize("path,value,canonical,caption", [
    ("llm_runtime.thinking_mode", "off", "disabled", "关闭"),
    ("llm_runtime.thinking_mode", "on", "enabled", "开启"),
    ("llm_runtime.thinking_mode", "auto", "auto", "自动"),
    ("llm_runtime.output_budget_preset", "concise", "concise", "精简"),
    ("llm_runtime.max_output_tokens", 3072, 3072, "3072"),
    ("llm_runtime.max_output_tokens", None, None, "清除"),
    ("ui.theme", "system", "system", "跟随系统"),
    ("ui.locale", "en-US", "en", "英文"),
])
async def test_human_readable_receipt_retains_typed_value(db_session, test_workspace, path, value, canonical, caption):
    ensure_plugins_bootstrapped()
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    receipt = await propose_settings_patch_tool(db_session, ctx, ProposeSettingsPatchArgs(path=path, value=value))
    assert receipt["status"] == "applied"
    assert receipt["after"] == canonical
    assert receipt["_ui_config_card"]["message"] == receipt["summary"]
    assert caption in receipt["summary"] and path.split(".")[-1] not in receipt["summary"]
    if isinstance(canonical, str):
        assert canonical not in receipt["summary"]
    if path == "llm_runtime.thinking_mode":
        assert "偏好" in receipt["summary"] and "支持" in receipt["summary"]


async def test_old_receipt_translation_never_modifies_model_or_user_text(db_session, test_workspace):
    from app.domains.config_control.audit import hydrate_undo_state
    from app.models import StudySession
    from app.platform.i18n.core import using_language

    db, ws = db_session, test_workspace
    conversation = StudySession(workspace_id=ws.id, title="设置", context={})
    db.add(conversation)
    await db.flush()
    ctx = AgentToolContext(workspace_id=ws.id, session_id=conversation.id, channel="web")
    path = "llm_runtime.thinking_mode"
    with using_language("en"):
        changed = await propose_settings_patch_tool(db, ctx, ProposeSettingsPatchArgs(path=path, value="off"))
    assert "preference" in changed["summary"] and "off" in changed["summary"]
    old = {**changed["_ui_config_card"], "message": "已切换深度思考模式为 disabled"}
    plain = {"message": "disabled 是测试变量", "card_kind": "status_card"}
    messages = [{"content": "enabled disabled", "config_cards": [old, plain]}]
    await hydrate_undo_state(db, ws.id, conversation.id, messages)
    assert "关闭" in messages[0]["config_cards"][0]["message"]
    assert old["message"].endswith("disabled")
    assert messages[0]["content"] == "enabled disabled" and messages[0]["config_cards"][1] == plain


@pytest.mark.parametrize("field,value", [
    ("thinking_mode", "off"),
    ("output_budget_preset", "standard"),
    ("output_budget_preset", "concise"),
    ("max_output_tokens", 3072),
])
async def test_runtime_receipt_restores_inherited_server_budget(db_session, test_workspace, field, value):
    from app.domains.config_control.llm_runtime import resolve_effective_turn_runtime

    ws = test_workspace

    def runtime():
        return resolve_effective_turn_runtime(ws.preferences, None, server_budget=48000)

    assert runtime()["effective_max_output_tokens"] == 32000
    changed = await apply(db_session, ws, field, value)
    expected = {"off": 32000, "standard": 24576, "concise": 4096, 3072: 3072}
    assert runtime()["effective_max_output_tokens"] == expected[value]
    if field != "thinking_mode":
        await apply(db_session, ws, "thinking_mode", "off")
    await undo_config_audit(db_session, ws, changed["audit_id"])
    await db_session.refresh(ws)
    assert runtime()["thinking_mode"] == ("auto" if field == "thinking_mode" else "disabled")
    assert runtime()["effective_max_output_tokens"] == 32000
    assert resolve_effective_turn_runtime(ws.preferences, None, server_budget=7500)["effective_max_output_tokens"] == 7500
    assert get_llm_runtime_config(ws, server_budget=7500)["effective_max_output_tokens"] == 7500


async def test_runtime_form_explicit_standard_is_not_an_inherited_budget(db_session, test_workspace):
    from app.api.v1.config_actions import LlmRuntimeUpdateBody, put_workspace_llm_runtime

    ws = test_workspace
    assert get_llm_runtime_config(ws, server_budget=32000)["effective_max_output_tokens"] == 32000
    req = LlmRuntimeUpdateBody(output_budget_preset="standard")
    change = await put_workspace_llm_runtime(req, db_session, ws, principal=None)
    assert change["effective_max_output_tokens"] == 24576
    await apply(db_session, ws, "thinking_mode", "on")
    await undo_config_audit(db_session, ws, change["audit_id"])
    restored = get_llm_runtime_config(ws, server_budget=32000)
    assert restored["thinking_mode"] == "enabled"
    assert restored["effective_max_output_tokens"] == 32000


async def test_thinking_only_at_session_level_keeps_workspace_limit(db_session, test_workspace):
    from app.domains.config_control.llm_runtime import resolve_effective_turn_runtime

    await apply(db_session, test_workspace, "max_output_tokens", 3072)
    session_context = {"llm_runtime": {"thinking_mode": "enabled"}}
    resolved = resolve_effective_turn_runtime(test_workspace.preferences, session_context, server_budget=8192)
    assert resolved["effective_max_output_tokens"] == 3072
    assert resolved["thinking_mode"] == "enabled"
    session_context["llm_runtime"]["output_budget_preset"] = "concise"
    resolved = resolve_effective_turn_runtime(test_workspace.preferences, session_context, server_budget=8192)
    assert resolved["effective_max_output_tokens"] == 4096


@pytest.mark.parametrize("cap", [0, 256, 4096, 12000, 48000])
async def test_turn_and_form_never_raise_a_low_server_limit(test_workspace, cap):
    from app.domains.config_control.llm_runtime import resolve_effective_turn_runtime

    ws = test_workspace
    for raw, target in [({}, 32000), ({"output_budget_preset": "detailed"}, 32000), ({"max_output_tokens": 4096}, 4096)]:
        ws.preferences = {"llm_runtime": raw}
        for context in (None, {"llm_runtime": {"thinking_mode": "disabled"}}):
            turn = resolve_effective_turn_runtime(ws.preferences, context, server_budget=cap)
            assert turn["effective_max_output_tokens"] == min(cap, target)
        assert get_llm_runtime_config(ws, server_budget=cap)["effective_max_output_tokens"] == min(cap, target)


async def test_budget_read_explains_precise_limit_without_another_registry_scan(db_session, test_workspace):
    from app.ai.harness.tools.generic.describe import DescribeCapabilitiesArgs, describe_capabilities_tool
    from app.ai.harness.tools.generic.settings_tools import GetSettingsArgs, get_settings_tool

    ensure_plugins_bootstrapped()
    ctx = AgentToolContext(workspace_id=test_workspace.id, channel="web")
    path = "llm_runtime.output_budget_preset"
    limit = "llm_runtime.max_output_tokens"
    query = GetSettingsArgs(paths=[path])
    item, = (await get_settings_tool(db_session, ctx, query))["settings"]
    assert item["value"] is None
    assert limit in item["description"]
    assert "null" in item["description"]
    await apply(db_session, test_workspace, "max_output_tokens", 3072)
    custom, = (await get_settings_tool(db_session, ctx, query))["settings"]
    assert custom["value"] == "custom" and "custom" in custom["description"]
    for q in ("输出上限", "max_tokens"):
        desc = await describe_capabilities_tool(db_session, ctx, DescribeCapabilitiesArgs(scope="settings", query=q))
        assert any(entry["path"] == limit for entry in desc["settings"])
    current, = (await get_settings_tool(db_session, ctx, GetSettingsArgs(paths=[limit])))["settings"]
    assert current["value"] == 3072 and path in current["description"]
