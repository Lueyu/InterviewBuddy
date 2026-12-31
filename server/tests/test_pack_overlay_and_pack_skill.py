"""Slice B regressions: /pack permanent skill, sparse Pack Overlay L0/L1/L2, KV-Cache reload, consumer consolidation, and REST API."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from httpx import ASGITransport, AsyncClient

from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.packs.overlay import (
    PackOverlayValidationError,
    apply_pack_overlay,
    resolve_effective_loaded_pack,
    resolve_effective_pack_contract,
    validate_pack_overlay,
)
from app.api.v1.audio import _collect_workspace_hotwords
from app.api.v1.settings_workspaces import _workspace_view
from app.domains.assessment.exams.validator import resolve_pack_skill_aliases
from app.domains.authoring.pack_overlay_ops import (
    apply_workspace_pack_overlay_patch,
    clear_pack_overlay_cache,
    get_pack_overlay_res,
    patch_pack_overlay_op,
    prepare_pack_overlay_proposal,
    reset_pack_overlay_op,
    serialize_workspace_pack_overlay,
    sync_and_diff_live_pack_overlay,
    undo_pack_overlay_op,
)
from app.domains.authoring.plugin import clear_authoring_overlays
from app.domains.authoring.validators import AuthoringValidationError
from app.domains.learning.twin_dashboard import build_competency_domains_and_pack_meta
from app.domains.study.builtin_skills import (
    build_skill_directive,
    get_skill_spec,
    parse_inline_slash_skills,
)
from app.domains.study.coach_contract import validate_coach_retake_card
from app.domains.study.curriculum.mastery_rubric import resolve_pack_mastery_rubric
from app.domains.study.grill_engine import select_grill_rubric_pack
from app.domains.study.voice.mock_workflow import _default_blueprint, _load_pack_spec, _pack_habits
from app.db import SessionLocal
from app.main import app
from app.models import Workspace


async def _make_ws(session, *, slug: str, pack_id: str, industry_key: str, is_demo: bool = False) -> Workspace:
    ws = Workspace(
        name=f"WS-{slug}",
        slug=slug,
        pack_id=pack_id,
        industry_key=industry_key,
        is_demo=is_demo,
    )
    session.add(ws)
    await session.flush()
    return ws


def test_l0_capability_escalation_and_forbidden_fields_rejected_fail_closed():
    ensure_plugins_bootstrapped()
    base = get_harness_registry().packs.get_loaded("management-consulting")
    assert base is not None
    assert base.manifest.ui_capabilities.code_ide is False
    assert base.manifest.ui_capabilities.repo_scan is False

    # Cannot escalate restricted False->True capabilities on consulting pack
    for cap in ("code_ide", "repo_scan", "sandbox", "docker_sandbox"):
        with pytest.raises(PackOverlayValidationError) as exc:
            validate_pack_overlay(base, {"ui_capabilities_patch": {cap: True}})
        assert exc.value.error_code == "PACK_OVERLAY_CAPABILITY_ESCALATION_DENIED"

    # Cannot inject forbidden L0 fields
    for field in ("allowed_tools_add", "enable_tools", "allowed_tools", "privacy_guard", "id"):
        with pytest.raises(PackOverlayValidationError) as exc:
            validate_pack_overlay(base, {field: ["code_read_slices"]})
        assert exc.value.error_code == "PACK_OVERLAY_L0_FORBIDDEN_FIELD"

    # Cannot reference non-Tier-A tool in tools_disable
    with pytest.raises(PackOverlayValidationError) as exc:
        validate_pack_overlay(base, {"tools_disable": ["evil_shell_exec"]})
    assert exc.value.error_code == "PACK_OVERLAY_INVALID_TOOL"

    # Invalid mastery rubric cap >= pass_score rejected fail-closed
    with pytest.raises(PackOverlayValidationError) as exc:
        validate_pack_overlay(base, {"mastery_rubric_patch": {"pass_score": 55, "missing_dimension_score_cap": 60}})
    assert exc.value.error_code == "PACK_OVERLAY_INVALID_MASTERY_RUBRIC"


def test_l1_decision_2a_custom_relaxed_rubric_and_monotonic_subset():
    ensure_plugins_bootstrapped()
    base = get_harness_registry().packs.get_loaded("management-consulting")
    assert base is not None
    assert "web_search" in base.manifest.allowed_tools

    # Monotonic subset disable + relaxed mastery pass_score < 60
    ov = validate_pack_overlay(
        base,
        {
            "tools_disable": ["web_search"],
            "mastery_rubric_patch": {"pass_score": 50, "missing_dimension_score_cap": 40},
            "competencies_patch": {
                "weights": {"mc-financial-valuation": 25},
                "archive": ["mc-competitive-moat"],
            },
        },
    )
    eff = apply_pack_overlay(base, ov, overlay_version=1)
    assert "web_search" not in eff.manifest.allowed_tools
    assert "web_search" not in eff.contract.allowed_tools
    # Immutable base pack untouched
    assert "web_search" in base.manifest.allowed_tools
    # Decision 2A honest relaxed labeling
    assert eff.custom_relaxed_rubric is True
    assert any("50" in r for r in eff.relaxed_rubric_reasons)
    # Archived competency is NOT hard-deleted from competencies.domains
    comp_map = {(d.key or d.id): d for d in eff.competencies.domains}
    assert "mc-competitive-moat" in comp_map
    assert getattr(comp_map["mc-competitive-moat"], "archived", False) is True
    assert comp_map["mc-financial-valuation"].weight_pct == 25


@pytest.mark.asyncio
async def test_sparse_overlay_consolidates_all_consumers_and_isolates_workspaces(db_session):
    ensure_plugins_bootstrapped()
    clear_authoring_overlays()
    clear_pack_overlay_cache()

    session = db_session
    if True:
        ws_a = await _make_ws(session, slug="pack-ov-mc-a", pack_id="management-consulting", industry_key="management_consulting")
        ws_b = await _make_ws(session, slug="pack-ov-mc-b", pack_id="management-consulting", industry_key="management_consulting")
        await session.commit()

        # Cross-pack write blocked by ADR 0024 binding lock
        with pytest.raises(AuthoringValidationError) as lock_exc:
            await apply_workspace_pack_overlay_patch(
                session, ws_a.id, pack_id="ai-engineering", patch={"system_prompt_append_zh": "nope"},
            )
        assert lock_exc.value.error_code == "PACK_BINDING_LOCKED"

        # Raw secret rejected fail-closed
        with pytest.raises(AuthoringValidationError) as sec_exc:
            await apply_workspace_pack_overlay_patch(
                session, ws_a.id, patch={"system_prompt_append_zh": "Use key sk-proj-1234567890abcdefghijklmnop"},
            )
        assert sec_exc.value.error_code == "RAW_SECRET_REJECTED"

        # Apply rich L1 + L2 overlay on ws_a only
        tree_id = get_harness_registry().packs.get_loaded("management-consulting").grill_trees[0].id
        stage_id = get_harness_registry().packs.get_loaded("management-consulting").grill_trees[0].stages[0].id
        res = await apply_workspace_pack_overlay_patch(
            session,
            ws_a.id,
            patch={
                "system_prompt_append_zh": "默认采用麦肯锡 Interviewer-led 节奏，并在 brainstorm 追问两次。",
                "ui_capabilities_patch": {"online_podcast": False},
                "asr_hotwords_patch": {"add": ["SSSG同店增长", "单店UE模型"], "remove": []},
                "competencies_patch": {
                    "weights": {"mc-financial-valuation": 28},
                    "upsert": [{"key": "mc-consumer-retail", "name_zh": "消费零售专题", "name_en": "Consumer Retail", "weight_pct": 15}],
                },
                "mastery_rubric_patch": {
                    "pass_score": 55,
                    "missing_dimension_score_cap": 45,
                    "add_dimensions": [{"key": "store_unit_economics", "label_zh": "单店 UE 拆解", "label_en": "Store UE"}],
                },
                "grill_trees_patch": {
                    "append_probes": {tree_id: {stage_id: ["如果单店坪效下滑 15%，你的止血优先级是什么？"]}},
                },
                "voice_mock_blueprint_patch": {
                    "default_duration_minutes": 15,
                    "interviewer_reply_max_chars": 180,
                },
                "delivery_habits_patch": {
                    "upsert": [{
                        "id": "weak_brainstorm_breadth",
                        "title_zh": "Brainstorming 维度单一",
                        "detect_rule_zh": "开放式创意列举少于 2 个结构桶。",
                        "applies_to": ["case_answer"],
                        "fix_hint_zh": "先报 2-3 个大桶再举例。",
                    }],
                },
                "curriculum_templates": [{
                    "id": "tea-beverage-ue",
                    "title_zh": "茶饮单店 UE 指标卡",
                    "kind": "metric_card",
                    "metrics": ["SSSG", "杯单价", "翻台率"],
                }],
            },
        )
        await session.commit()
        assert res["ok"] is True
        assert res["custom_relaxed_rubric"] is True

        # 1. Unified effective resolver overrides base for ws_a, untouched for ws_b
        eff_a = resolve_effective_loaded_pack("management-consulting", workspace_id=ws_a.id)
        eff_b = resolve_effective_loaded_pack("management-consulting", workspace_id=ws_b.id)
        assert eff_a is not None and eff_b is not None
        assert "Interviewer-led" in eff_a.contract.system_prompt_zh
        assert "Interviewer-led" not in eff_b.contract.system_prompt_zh
        assert resolve_effective_pack_contract("management-consulting", workspace_id=ws_a.id).ui_capabilities["online_podcast"] is False
        assert resolve_effective_pack_contract("management-consulting", workspace_id=ws_b.id).ui_capabilities["online_podcast"] is True

        # 2. audio.py hotwords
        hw_a = await _collect_workspace_hotwords(session, ws_a)
        hw_b = await _collect_workspace_hotwords(session, ws_b)
        assert "SSSG同店增长" in hw_a
        assert "SSSG同店增长" not in hw_b

        # 3. voice/mock_workflow.py blueprint & habits
        vm_loaded_a = _load_pack_spec("management-consulting", workspace_id=ws_a.id)
        assert _default_blueprint(vm_loaded_a)["default_duration_minutes"] == 15
        assert vm_loaded_a.manifest.twin_coaching.interviewer_reply_max_chars == 180
        assert any(h["id"] == "weak_brainstorm_breadth" for h in _pack_habits(vm_loaded_a))

        # 4. grill_engine.py
        grill_a = select_grill_rubric_pack(target="case", pack_id="management-consulting", workspace_id=ws_a.id)
        assert any("单店坪效" in p for st in grill_a.stages for p in st.probes)

        # 5. exams/validator.py
        keys_a, names_a = resolve_pack_skill_aliases("management-consulting", "mc-consumer-retail", workspace_id=ws_a.id)
        assert "mc-consumer-retail" in keys_a and "消费零售专题" in names_a

        # 6. mastery_rubric.py
        mr_a = resolve_pack_mastery_rubric(ws_a)
        assert mr_a["pass_score"] == 55
        assert mr_a["custom_relaxed_rubric"] is True
        assert any(d["key"] == "store_unit_economics" for d in mr_a["required_dimensions"])

        # 7. twin_dashboard.py
        pack_meta_a, _doms_a = await build_competency_domains_and_pack_meta(session, ws_a)
        assert pack_meta_a["custom_relaxed_rubric"] is True
        assert pack_meta_a["overlay_version"] >= 1

        # 8. settings_workspaces.py
        assert _workspace_view(ws_a)["ui_capabilities"]["online_podcast"] is False
        assert _workspace_view(ws_b)["ui_capabilities"]["online_podcast"] is True

        # 9. coach_contract.py recognizes custom delivery habit
        card, err = validate_coach_retake_card(
            {
                "content_points": ["先按人货场拆三桶"],
                "delivery_issue": {
                    "habit_id": "weak_brainstorm_breadth",
                    "user_quote": "我觉得可以降价促销",
                    "coach_tip": "先报结构桶",
                },
            },
            user_answer="我觉得可以降价促销",
            pack_id="management-consulting",
            workspace_id=ws_a.id,
        )
        assert err is None and card is not None
        assert card["delivery_issue"] is not None
        assert card["delivery_issue"]["habit_id"] == "weak_brainstorm_breadth"

        # P1-B: render_visual COACH_RETAKE_VISUAL_SPEC validator also forwards workspace_id
        from app.domains.study.coach_contract import validate_coach_retake_visual_call

        vc, verr = validate_coach_retake_visual_call(
            {
                "content_points": ["先按人货场拆三桶"],
                "delivery_issue": {"habit_id": "weak_brainstorm_breadth", "user_quote": "我觉得可以降价促销", "coach_tip": "先报结构桶"},
            },
            sources=[{"kind": "coach_context", "user_answer": "我觉得可以降价促销", "pack_id": "management-consulting", "workspace_id": ws_a.id, "coach_feedback": "on", "auto_retake_count": 0}],
        )
        assert verr is None and vc is not None and vc["delivery_issue"]["habit_id"] == "weak_brainstorm_breadth"


@pytest.mark.asyncio
async def test_t2_hitl_patch_undo_reset_and_kv_cache_safe_mid_session_reload(db_session):
    ensure_plugins_bootstrapped()
    clear_authoring_overlays()
    clear_pack_overlay_cache()

    session = db_session
    if True:
        ws = await _make_ws(session, slug="pack-ov-hitl", pack_id="management-consulting", industry_key="management_consulting")
        await session.commit()
        ctx = SimpleNamespace(workspace_id=ws.id, pack_id="management-consulting")

        # Turn 1 pins empty overlay sha -> no mid-session delta
        sess_ctx: dict = {}
        sha_pin, notice_1 = await sync_and_diff_live_pack_overlay(session, ws.id, "management-consulting", sess_ctx)
        assert sha_pin == "" and notice_1 is None
        sess_ctx["pinned_pack_overlay_sha"] = sha_pin

        # Prepare T2 proposal produces human-readable diff_fields + extra_meta.file_diff with zero raw snake_case labels
        prep = await prepare_pack_overlay_proposal(
            session, ctx, "patch",
            {"patch": {"asr_hotwords_patch": {"add": ["EBITDA", "WACC"]}, "system_prompt_append_zh": "优先英文术语"}, "expected_version": 0},
        )
        assert prep["file_path"] == "packs/management-consulting/overlay.json"
        assert prep["extra_meta"]["file_diff"]["file_path"] == "packs/management-consulting/overlay.json"
        assert any("热词" in d["after"] for d in prep["diff_fields"])
        assert all("asr_hotwords" not in d["label"] and "system_prompt" not in d["label"] for d in prep["diff_fields"])

        # P1-4: ToolsetComposer preserves Turn-1 overlaid tools_disable across Turn 2+ (KV-Cache stable)
        from app.ai.harness.contracts.specs import RuntimeCapabilities
        from app.ai.harness.tools.toolset import ToolsetComposer

        ov_dis = validate_pack_overlay(
            get_harness_registry().packs.get_loaded("management-consulting"),
            {"tools_disable": ["web_search"]},
        )
        eff_dis = apply_pack_overlay(get_harness_registry().packs.get_loaded("management-consulting"), ov_dis, overlay_version=1)
        ts_ctx: dict = {}
        rt_web = RuntimeCapabilities(web_search_enabled=True)
        tools_t1, fp_t1 = ToolsetComposer().pin_session_toolset(ts_ctx, rt_web, pack=eff_dis.contract)
        tools_t2, fp_t2 = ToolsetComposer().pin_session_toolset(ts_ctx, rt_web, pack=eff_dis.contract)
        assert fp_t1 == fp_t2
        assert all(t["function"]["name"] != "web_search" for t in tools_t1)
        assert all(t["function"]["name"] != "web_search" for t in tools_t2)

        # P1-1: Multi-worker eviction clears stale cache when DB row is deleted externally
        from app.domains.authoring.plugin import _hydrate_workspace_overlays
        from app.platform.workspace.authored_store import get_authored_store

        await apply_workspace_pack_overlay_patch(session, ws.id, patch={"asr_hotwords_patch": {"add": ["STALE_TERM"]}})
        await session.commit()
        assert "STALE_TERM" in resolve_effective_loaded_pack("management-consulting", workspace_id=ws.id).asr_hotwords
        await get_authored_store(session).delete(ws.id, "packs/management-consulting/overlay.json")
        await session.commit()
        await _hydrate_workspace_overlays(session, ws.id)
        assert "STALE_TERM" not in resolve_effective_loaded_pack("management-consulting", workspace_id=ws.id).asr_hotwords

        # Apply patch op
        patched = await patch_pack_overlay_op(
            session, ctx,
            {"patch": {"asr_hotwords_patch": {"add": ["EBITDA", "WACC"]}, "system_prompt_append_zh": "优先英文术语"}, "expected_version": 0},
        )
        await session.commit()
        assert patched["ok"] is True and patched["version"] == 1

        # Turn 2 detects mid-session overlay change and emits dynamic tail notice without mutating Turn 1 pin
        sha_pin_2, notice_2 = await sync_and_diff_live_pack_overlay(session, ws.id, "management-consulting", sess_ctx)
        assert sha_pin_2 is None
        assert notice_2 is not None and "优先英文术语" in notice_2

        # Prove byte-identical messages[0] Prefix KV-Cache stability via real _compose_request
        from app.domains.study.chat.ports import _compose_request
        from app.models.study_chat import StudyMessage, StudySession

        srow = StudySession(workspace_id=ws.id, title="KV Cache Pack Test", context={})
        session.add(srow)
        await session.flush()
        msg1 = StudyMessage(
            session_id=srow.id, request_id="req-pack-kv-1", role="user",
            content="请拆解盈利能力下降", action="explain", status="completed",
        )
        session.add(msg1)
        await session.flush()
        turn_base = {
            "row": srow, "session_id": srow.id, "reply": msg1, "history": [msg1], "question": msg1.content,
            "action": "explain", "sources": [], "coach": {}, "workspace_id": ws.id,
            "pack_id": "management-consulting", "pack_contract": resolve_effective_pack_contract("management-consulting", workspace_id=ws.id),
            "core_memories": [], "authored_agent_md": "",
        }
        _compose_request(turn_base, {}, "zh-CN")
        sys_t1 = turn_base["instruction"]
        assert "优先英文术语" in sys_t1
        srow.context = {
            "pinned_pack_id": "management-consulting",
            "pinned_pack_system_prompt": turn_base["pinned_pack_system_prompt_to_save"],
            "pinned_skill_index": turn_base.get("pinned_skill_index_to_save") or {},
        }
        # Mid-session second patch: prefix MUST stay 100% byte-identical, tail carries live update
        await patch_pack_overlay_op(
            session, ctx, {"patch": {"system_prompt_append_zh": "改成 BCG Candidate-led 风格"}, "expected_version": 1},
        )
        await session.commit()
        turn_t2 = {
            "row": srow, "session_id": srow.id, "reply": msg1, "history": [msg1], "question": msg1.content,
            "action": "explain", "sources": [], "coach": {}, "workspace_id": ws.id,
            "pack_id": "management-consulting",
            "pack_contract": resolve_effective_pack_contract("management-consulting", workspace_id=ws.id),
            "core_memories": [], "authored_agent_md": "",
            "recent_authored_updates": {"pack_overlay_updated": True, "pack_overlay_notice": "Updated: BCG Candidate-led"},
        }
        _compose_request(turn_t2, {}, "zh-CN")
        assert turn_t2["instruction"] == sys_t1, "Mid-session /pack update must NOT mutate frozen system prefix"
        assert "BCG Candidate-led" in str((turn_t2.get("request_data") or {}).get("turn_directives", {}).get("recent_authored_updates") or "")
        # Fresh session Turn 1 embeds the new overlay directly into <domain_pack> prefix
        fresh_row = StudySession(workspace_id=ws.id, title="Fresh Pack Session", context={})
        session.add(fresh_row)
        await session.flush()
        turn_fresh = {
            "row": fresh_row, "session_id": fresh_row.id, "reply": msg1, "history": [msg1], "question": msg1.content,
            "action": "explain", "sources": [], "coach": {}, "workspace_id": ws.id,
            "pack_id": "management-consulting",
            "pack_contract": resolve_effective_pack_contract("management-consulting", workspace_id=ws.id),
            "core_memories": [], "authored_agent_md": "",
        }
        _compose_request(turn_fresh, {}, "zh-CN")
        assert "BCG Candidate-led" in turn_fresh["instruction"]

        # Partial reset removes hotwords while keeping system prompt
        partial = await reset_pack_overlay_op(session, ctx, {"sections": ["asr_hotwords_patch"]})
        await session.commit()
        assert partial["has_overlay"] is True
        snap = await get_pack_overlay_res(session, ctx, "active")
        assert snap is not None
        assert "system_prompt_append_zh" in snap["overlay"]
        assert "asr_hotwords_patch" not in snap["overlay"]

        # Undo partial reset restores hotwords
        await undo_pack_overlay_op(session, ctx, partial["before"])
        await session.commit()
        snap_undone = await serialize_workspace_pack_overlay(session, ws.id)
        assert "EBITDA" in snap_undone["overlay"].get("asr_hotwords_patch", {}).get("add", [])

        # Full reset clears overlay cleanly
        full_reset = await reset_pack_overlay_op(session, ctx, {"sections": None})
        await session.commit()
        assert full_reset["has_overlay"] is False
        assert (await serialize_workspace_pack_overlay(session, ws.id))["has_overlay"] is False


def test_permanent_pack_skill_registration_and_directive_loading():
    ensure_plugins_bootstrapped()
    spec = get_skill_spec("pack", pack_id="management-consulting")
    assert spec is not None
    assert spec.command == "/pack"
    assert spec.category == "authoring"

    for pack_id in ("ai-engineering", "management-consulting"):
        matched, rest = parse_inline_slash_skills("/pack 把估值权重调到25%", pack_id=pack_id)
        assert matched == ["pack"]
        assert "估值权重" in rest
        directive = build_skill_directive("pack", {"action": "edit"}, locale="zh-CN", pack_id=pack_id)
        assert "pack_overlay" in directive
        assert "L0" in directive


@pytest.mark.asyncio
async def test_packs_overlay_rest_endpoints_and_demo_readonly_guard(db_session, enrolled_default_owner):
    ensure_plugins_bootstrapped()
    clear_authoring_overlays()
    clear_pack_overlay_cache()

    session = db_session
    ws_norm = await _make_ws(session, slug="pack-ov-http", pack_id="management-consulting", industry_key="management_consulting")
    ws_demo = await _make_ws(session, slug="pack-ov-demo-ro", pack_id="management-consulting", industry_key="management_consulting", is_demo=True)
    await session.commit()

    from app.api import deps

    headers = {"Authorization": f"Bearer {enrolled_default_owner}"}

    async def _override_session():
        yield db_session

    app.dependency_overrides[deps.get_session] = _override_session
    try:
        # Normal workspace: GET -> PUT import -> GET -> POST reset
        app.dependency_overrides[deps.get_workspace] = lambda: ws_norm
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test", headers={**headers, "X-Workspace": ws_norm.slug}) as client:
            r_get = await client.get("/api/v1/packs/overlay/active")
            assert r_get.status_code == 200, r_get.text
            d0 = r_get.json()
            assert d0["pack_id"] == "management-consulting"
            assert d0["has_overlay"] is False

            # L0 escalation over HTTP fails closed with 422
            r_bad = await client.put("/api/v1/packs/overlay/active", json={"patch": {"ui_capabilities_patch": {"code_ide": True}}, "replace": True})
            assert r_bad.status_code == 422

            # Valid import succeeds
            r_put = await client.put(
                "/api/v1/packs/overlay/active",
                json={"patch": {"asr_hotwords_patch": {"add": ["CAGR", "ROIC"]}}, "replace": True, "expected_version": 0},
            )
            assert r_put.status_code == 200
            d1 = r_put.json()
            assert d1["has_overlay"] is True
            assert d1["version"] == 1
            assert any(m["key"] == "asr_hotwords" for m in d1["modules"])

            # P1-A: stale expected_version on reset returns clean HTTP 409 (never TypeError 500)
            r_stale_rst = await client.post("/api/v1/packs/overlay/reset", json={"sections": None, "expected_version": 99})
            assert r_stale_rst.status_code == 409

            # Reset restores default
            r_rst = await client.post("/api/v1/packs/overlay/reset", json={"sections": None, "expected_version": 1})
            assert r_rst.status_code == 200
            assert r_rst.json()["has_overlay"] is False

            # P1-5: Undo via real ConfigAuditLog restores the reset overlay cleanly
            from sqlalchemy import select as _sa_select
            from app.domains.config_control.audit import undo_config_audit
            from app.models import ConfigAuditLog

            last_audit = await db_session.scalar(
                _sa_select(ConfigAuditLog)
                .where(ConfigAuditLog.workspace_id == ws_norm.id, ConfigAuditLog.action == "pack_overlay.reset")
                .order_by(ConfigAuditLog.id.desc())
                .limit(1)
            )
            assert last_audit is not None
            await undo_config_audit(db_session, ws_norm, last_audit.id, is_owner=True)
            await db_session.commit()
            r_after_undo = await client.get("/api/v1/packs/overlay/active")
            assert r_after_undo.status_code == 200
            assert r_after_undo.json()["has_overlay"] is True

            # Reset again cleanly for demo block below
            r_rst2 = await client.post("/api/v1/packs/overlay/reset", json={"sections": None})
            assert r_rst2.status_code == 200
            assert r_rst2.json()["has_overlay"] is False

            # P1-2: malformed VoiceMockBlueprintPatch returns structured 422 (never HTTP 500)
            r_bad_vm = await client.put(
                "/api/v1/packs/overlay/active",
                json={"patch": {"voice_mock_blueprint_patch": {"duration_options_minutes": [0, 999]}}, "replace": True},
            )
            assert r_bad_vm.status_code == 422

        # Demo workspace: GET allowed (readonly=True), PUT & POST reset return 403 DEMO_READONLY
        from fastapi import FastAPI
        from app.api.v1.packs import router as packs_router

        demo_app = FastAPI()
        demo_app.include_router(packs_router, prefix="/api/v1")
        demo_app.dependency_overrides[deps.get_session] = _override_session
        demo_app.dependency_overrides[deps.get_workspace] = lambda: ws_demo
        demo_app.dependency_overrides[deps.get_workspace_principal] = lambda: SimpleNamespace(
            is_owner=False, account_id=None, account_tier="standard", auth_method="demo",
        )
        async with AsyncClient(transport=ASGITransport(app=demo_app), base_url="http://test") as client:
            r_demo_get = await client.get("/api/v1/packs/overlay/active")
            assert r_demo_get.status_code == 200, r_demo_get.text
            assert r_demo_get.json()["readonly"] is True

            r_demo_put = await client.put("/api/v1/packs/overlay/active", json={"patch": {"system_prompt_append_zh": "hack"}})
            assert r_demo_put.status_code == 403
            r_demo_rst = await client.post("/api/v1/packs/overlay/reset", json={})
            assert r_demo_rst.status_code == 403
    finally:
        app.dependency_overrides.pop(deps.get_workspace, None)
        app.dependency_overrides.pop(deps.get_session, None)
