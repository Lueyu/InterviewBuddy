"""Tests for Task A4: PolicyEngine strict short-circuit order, dynamic risk, channels, and card payloads."""
from __future__ import annotations

import json
from typing import Any

import pytest
from pydantic import BaseModel, ConfigDict

from app.ai.harness.contracts import (
    OpSpec,
    PackContract,
    PolicyPrincipal,
    ResourceKind,
    RuntimeCapabilities,
    SettingSpec,
    WorkflowSpec,
)
from app.ai.harness.policy import PolicyDecision, PolicyEngine, PolicyTarget


class _Args(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = 1


class _Item(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int = 1


async def _getter(_s: Any, _c: Any) -> str:
    return "x"


async def _setter(_s: Any, _c: Any, _v: Any) -> None:
    return None


async def _handler(_s: Any, _c: Any, _a: Any) -> dict[str, Any]:
    return {"ok": True}


async def _undo(_s: Any, _c: Any, _b: dict[str, Any]) -> None:
    return None


async def _list_h(_s: Any, _c: Any, **_k: Any) -> list[dict[str, Any]]:
    return []


async def _get_h(_s: Any, _c: Any, _i: Any) -> dict[str, Any] | None:
    return None


def test_policy_engine_strict_short_circuit_order() -> None:
    engine = PolicyEngine()

    # 1. Demo session denies ANY mutation or secret, even T1, readonly, or session.write_mode
    demo_principal = PolicyPrincipal(is_owner=True, is_demo=True, channel="web")
    runtime = RuntimeCapabilities(
        paired_devices=("mbp",),
        device_capabilities=frozenset({"repo_scan"}),
        spend_fuse_tripped=True,
        session_write_mode="readonly",
    )
    pack = PackContract(id="ai-engineering", capabilities=frozenset())

    t1_setting = SettingSpec(
        path="ui.theme",
        scope="workspace",
        value_model=str,
        description="Theme",
        risk="T1",
        getter=_getter,
        setter=_setter,
    )
    d_demo_t1 = engine.decide(demo_principal, runtime, pack, t1_setting, {"value": "light"})
    assert d_demo_t1.kind == "deny" and d_demo_t1.reason_code == "DEMO_READ_ONLY"

    secret_setting = SettingSpec(
        path="github.pat_secret",
        scope="workspace",
        value_model=str,
        description="PAT",
        risk="T1",
        getter=_getter,
        setter=None,
        secret=True,
        secret_field="github_pat",
    )
    d_demo_secret = engine.decide(demo_principal, runtime, pack, secret_setting)
    assert d_demo_secret.kind == "deny" and d_demo_secret.reason_code == "DEMO_READ_ONLY"

    write_mode_setting = SettingSpec(
        path="session.write_mode",
        scope="session",
        value_model=str,
        description="Session write mode",
        risk="T1",
        getter=_getter,
        setter=_setter,
    )
    d_demo_wm = engine.decide(demo_principal, runtime, pack, write_mode_setting, {"value": "readonly"})
    assert d_demo_wm.kind == "deny" and d_demo_wm.reason_code == "DEMO_READ_ONLY"

    # Demo allows pure non-secret T0 read
    t0_read = PolicyTarget(name="resources.query", risk="T0")
    d_demo_read = engine.decide(demo_principal, runtime, pack, t0_read)
    assert d_demo_read.kind == "allow"

    # 2. Readonly check precedes pack/device/owner/spend_fuse/session_readonly
    non_owner = PolicyPrincipal(is_owner=False, is_demo=False, channel="web")
    ro_setting = SettingSpec(
        path="competency.estimated_level",
        scope="workspace",
        value_model=float,
        description="Readonly evidence score",
        risk="T1",
        getter=_getter,
        setter=None,
        readonly=True,
        required_pack_capability="missing_cap",
        required_device_capability="missing_dev",
        required_role="owner",
        quota_gated=True,
        ui_navigate="/twin",
    )
    d_ro = engine.decide(non_owner, runtime, pack, ro_setting)
    assert d_ro.kind == "deny" and d_ro.reason_code == "READONLY_FIELD"
    assert d_ro.ui_navigate == "/twin"
    assert d_ro.to_card_payload()["card_kind"] == "deny_with_link"

    # 3. Pack capability check precedes device/owner/spend_fuse
    pack_gated = PolicyTarget(
        name="project.scan",
        risk="T1",
        required_pack_capability="repo_scan",
        required_device_capability="missing_dev",
        required_role="owner",
        quota_gated=True,
        ui_navigate="/plugins",
    )
    d_pack = engine.decide(non_owner, runtime, pack, pack_gated)
    assert d_pack.kind == "deny" and d_pack.reason_code == "PACK_FORBIDDEN"
    assert d_pack.ui_navigate == "/plugins"

    # Also pack allowed_workflows / allowed_settings / allowed_resources restriction
    restrictive_pack = PackContract(
        id="consulting",
        capabilities=frozenset({"repo_scan"}),
        allowed_workflows=frozenset({"case_study"}),
    )
    wf = WorkflowSpec(name="exam", description="Exam")
    wf_op = OpSpec(name="start", args_model=_Args, risk="T1", handler=_handler)
    d_wf_pack = engine.decide(non_owner, runtime, restrictive_pack, (wf, wf_op))
    assert d_wf_pack.kind == "deny" and d_wf_pack.reason_code == "PACK_FORBIDDEN"

    # 4. Device capability required vs device offline
    full_pack = PackContract(id="ai", capabilities=frozenset({"repo_scan", "sandbox"}))
    dev_target = PolicyTarget(
        name="sandbox_run",
        risk="T2",
        required_pack_capability="sandbox",
        required_device_capability="docker",
        required_role="owner",
        quota_gated=True,
    )
    # Paired device lacks capability -> DEVICE_CAPABILITY_REQUIRED
    d_dev_cap = engine.decide(non_owner, runtime, full_pack, dev_target)
    assert d_dev_cap.kind == "deny" and d_dev_cap.reason_code == "DEVICE_CAPABILITY_REQUIRED"

    # No paired devices at all -> DEVICE_CAPABILITY_REQUIRED
    unpaired_rt = RuntimeCapabilities(paired_devices=(), device_capabilities=frozenset())
    d_unpaired = engine.decide(non_owner, unpaired_rt, full_pack, dev_target)
    assert d_unpaired.kind == "deny" and d_unpaired.reason_code == "DEVICE_CAPABILITY_REQUIRED"

    # Paired device with online_devices=() -> DEVICE_OFFLINE
    offline_rt = RuntimeCapabilities(
        paired_devices=("mbp",),
        online_devices=(),
        device_capabilities=frozenset({"docker"}),
        spend_fuse_tripped=True,
    )
    d_offline = engine.decide(non_owner, offline_rt, full_pack, dev_target)
    assert d_offline.kind == "deny" and d_offline.reason_code == "DEVICE_OFFLINE"

    # 5. Owner check precedes spend_fuse & session_readonly
    online_rt = RuntimeCapabilities(
        paired_devices=("mbp",),
        online_devices=("mbp",),
        device_capabilities=frozenset({"docker"}),
        spend_fuse_tripped=True,
        session_write_mode="readonly",
    )
    d_owner = engine.decide(non_owner, online_rt, full_pack, dev_target)
    assert d_owner.kind == "deny" and d_owner.reason_code == "OWNER_ONLY"

    # 6. Spend fuse check (when quota-gated) precedes session_readonly
    owner_principal = PolicyPrincipal(is_owner=True, is_demo=False, channel="web")
    d_quota = engine.decide(owner_principal, online_rt, full_pack, dev_target)
    assert d_quota.kind == "deny" and d_quota.reason_code == "QUOTA_EXHAUSTED"

    # Non-quota-gated target is NOT blocked by spend_fuse, hits session_readonly next
    non_quota_t1 = SettingSpec(
        path="ui.locale",
        scope="workspace",
        value_model=str,
        description="Locale",
        risk="T1",
        getter=_getter,
        setter=_setter,
        quota_gated=False,
    )
    d_ro_sess = engine.decide(owner_principal, online_rt, full_pack, non_quota_t1)
    assert d_ro_sess.kind == "deny" and d_ro_sess.reason_code == "SESSION_READONLY"

    # 7. Exception: target == "session.write_mode" tightening is immediate T1,
    #    while relaxing readonly -> normal requires T2 HITL confirmation (IB-08)!
    normal_fuse_off_rt = RuntimeCapabilities(session_write_mode="readonly", spend_fuse_tripped=False)
    d_wm_tight = engine.decide(owner_principal, RuntimeCapabilities(session_write_mode="normal"), full_pack, write_mode_setting, {"value": "readonly"})
    assert d_wm_tight.kind == "allow" and d_wm_tight.risk_tier == "T1"
    d_wm_relax = engine.decide(owner_principal, normal_fuse_off_rt, full_pack, write_mode_setting, {"value": "normal"})
    assert d_wm_relax.kind == "hitl" and d_wm_relax.risk_tier == "T2"
    assert d_wm_relax.reason_code == "READONLY_RELAX_CONFIRMATION_REQUIRED"
    assert d_wm_relax.can_approve is True
    assert d_wm_relax.undo_supported is True


def test_policy_engine_secret_dynamic_risk_hitl_and_confirm_phrase_channels() -> None:
    engine = PolicyEngine()
    rt = RuntimeCapabilities(
        session_write_mode="normal",
        settings_values={"memory.edit_approval": "required"},
    )
    pack = PackContract(id="ai")
    web_p = PolicyPrincipal(is_owner=False, channel="web")
    mcp_p = PolicyPrincipal(is_owner=False, channel="mcp")
    cli_p = PolicyPrincipal(is_owner=False, channel="cli")
    device_p = PolicyPrincipal(is_owner=False, channel="device")

    # 8. secret=True -> secret_form without leaking payload
    secret_spec = SettingSpec(
        path="llm.provider_secret",
        scope="workspace",
        value_model=str,
        description="LLM API Key",
        risk="T2",
        getter=_getter,
        setter=None,
        secret=True,
        secret_field="llm_provider",
    )
    d_secret = engine.decide(web_p, rt, pack, secret_spec, {"value": "sk-secret-do-not-echo"})
    assert isinstance(d_secret, PolicyDecision)
    assert d_secret.kind == "secret_form"
    assert d_secret.secret_field == "llm_provider"
    assert "sk-secret-do-not-echo" not in json.dumps(d_secret.to_card_payload())

    # 9. Dynamic risk callable: memory.create is T2 when memory.edit_approval == "required", T1 when "auto"
    mem_res = ResourceKind(
        kind="memory",
        description="记忆",
        item_model=_Item,
        list_handler=_list_h,
        get_handler=_get_h,
    )
    mem_create = OpSpec(
        name="create",
        args_model=_Args,
        risk=lambda runtime, _payload: (
            "T1" if runtime.settings_values.get("memory.edit_approval") == "auto" else "T2"
        ),
        handler=_handler,
        undo=_undo,
    )

    d_mem_req = engine.decide(web_p, rt, pack, (mem_res, mem_create), {"id": 1})
    assert d_mem_req.kind == "hitl"
    assert d_mem_req.risk_tier == "T2"
    assert d_mem_req.can_approve is True
    assert d_mem_req.approval_channel == "web"
    assert d_mem_req.undo_supported is True
    assert d_mem_req.to_card_payload()["card_kind"] == "diff_approve"

    rt_auto = RuntimeCapabilities(settings_values={"memory.edit_approval": "auto"})
    d_mem_auto = engine.decide(web_p, rt_auto, pack, (mem_res, mem_create), {"id": 1})
    assert d_mem_auto.kind == "allow"
    assert d_mem_auto.risk_tier == "T1"
    assert d_mem_auto.undo_supported is True
    assert d_mem_auto.to_card_payload()["card_kind"] == "receipt"

    # 10. Non-web channels cannot approve T2 HITL
    for non_web in (mcp_p, cli_p, device_p):
        d_non_web = engine.decide(non_web, rt, pack, (mem_res, mem_create), {"id": 1})
        assert d_non_web.kind == "hitl"
        assert d_non_web.can_approve is False
        assert d_non_web.approval_channel == "web"

    # 11. T3 confirm_phrase with computed string & web-only approval
    ws_delete = OpSpec(
        name="delete",
        args_model=_Args,
        risk="T3",
        handler=_handler,
        confirm_phrase=lambda payload: f"DELETE WORKSPACE {payload.get('slug', 'unknown')}",
    )
    d_t3_web = engine.decide(web_p, rt, pack, ws_delete, {"slug": "demo-ws"})
    assert d_t3_web.kind == "confirm_phrase"
    assert d_t3_web.risk_tier == "T3"
    assert d_t3_web.confirm_phrase == "DELETE WORKSPACE demo-ws"
    assert d_t3_web.can_approve is True
    assert d_t3_web.approval_channel == "web"
    assert d_t3_web.to_card_payload()["card_kind"] == "confirm_phrase"

    d_t3_mcp = engine.decide(mcp_p, rt, pack, ws_delete, {"slug": "demo-ws"})
    assert d_t3_mcp.kind == "confirm_phrase"
    assert d_t3_mcp.confirm_phrase == "DELETE WORKSPACE demo-ws"
    assert d_t3_mcp.can_approve is False
    assert d_t3_mcp.approval_channel == "web"
