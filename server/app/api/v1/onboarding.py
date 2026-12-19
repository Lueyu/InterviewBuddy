"""Onboarding wizard, 5-step Spotlight Tour, and 4-item status-driven Checklist API."""
from __future__ import annotations

from app.platform.runtime.product_boundary import require_new_pack
from app.platform.runtime.profile import get_profile_defaults

from datetime import datetime, timezone
from typing import Literal

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.deps import get_workspace, require_auth
from app.config import get_settings
from app.db import get_session
from app.domains.devices.pairing import start_pairing
from app.models import (
    CompetencySnapshot,
    Exam,
    ImportSession,
    Project,
    Question,
    StudyPractice,
    StudySession,
    Workspace,
)
from app.ai.harness.registry import get_harness_registry
from app.ai.packs import (
    build_pack_binding_state,
    industry_key_for_pack,
    pack_id_for_industry,
    require_pack_switch_allowed,
    resolve_pack_default_practical_format,
    resolve_pack_id_for_workspace,
    resolve_workspace_ui_capabilities,
)
from app.api.v1.packs import serialize_pack_summary
from app.domains.bank.taxonomy import (
    SENIORITY_LEVELS,
    ensure_workspace_skills,
    get_industries,
    get_industry_meta,
    normalize_industry_key,
    serialize_workspace_skills,
    sync_workspace_skills_from_profile,
)
from app.ai.llm.adapter import get_workspace_llm_config
from app.ai.llm.presets import detect_preset_id, serialize_presets
from app.platform.auth.local_credentials import AuthenticatedPrincipal
from app.platform.runtime.capabilities import resolve_runtime_capabilities
from app.domains.bank.starter_pack import _serialize_starter_question, generate_tailored_starter_pack, list_starter_pack_items

router = APIRouter(prefix="/onboarding", tags=["onboarding"])

_DEFAULT_PREFS = {
    "version": 3,
    "wizard_completed_at": None,
    "wizard_skipped_at": None,
    "pack_locked_at": None,
    "tour_completed_at": None,
    "tour_skipped_at": None,
    "checklist_dismissed": False,
    "focus_domains": [],
    "custom_level_label": None,
    "jd_excerpt": None,
    "starter_pack_status": "idle",
    "starter_pack_count": 0,
    "experience_imported_at": None,
    "experience_summary": None,
    "device_step_skipped_at": None,
    "pairing_code": None,
    "force_wizard": False,
}


def _iso_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _read_onboarding_prefs(ws: Workspace) -> dict:
    raw = (ws.preferences or {}).get("onboarding") if isinstance(ws.preferences, dict) else None
    if isinstance(raw, dict):
        return {**_DEFAULT_PREFS, **raw}
    return dict(_DEFAULT_PREFS)


def _write_onboarding_prefs(ws: Workspace, updated: dict) -> None:
    prefs = dict(ws.preferences or {}) if isinstance(ws.preferences, dict) else {}
    prefs["onboarding"] = updated
    ws.preferences = prefs


async def _build_state_payload(
    session: AsyncSession,
    ws: Workspace,
    scope: AuthenticatedPrincipal,
) -> dict:
    ob = _read_onboarding_prefs(ws)

    session_count = int(
        await session.scalar(select(func.count(StudySession.id)).where(StudySession.workspace_id == ws.id)) or 0
    )
    exam_count = int(
        await session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == ws.id)) or 0
    )
    practice_count = int(
        await session.scalar(select(func.count(StudyPractice.id)).where(StudyPractice.workspace_id == ws.id)) or 0
    )
    material_count = int(
        (await session.scalar(select(func.count(ImportSession.id)).where(ImportSession.workspace_id == ws.id)) or 0)
        + (await session.scalar(select(func.count(Project.id)).where(Project.workspace_id == ws.id)) or 0)
        + (
            await session.scalar(
                select(func.count(Question.id)).where(Question.workspace_id == ws.id)
            )
            or 0
        )
    )
    competency_count = int(
        await session.scalar(
            select(func.count(CompetencySnapshot.id)).where(CompetencySnapshot.workspace_id == ws.id)
        )
        or 0
    )

    llm_cfg = await get_workspace_llm_config(ws.id, is_owner=scope.is_owner)
    llm_ready = bool(llm_cfg.get("provider") and llm_cfg.get("api_key"))
    runtime_caps = await resolve_runtime_capabilities(
        session,
        workspace_id=ws.id,
        account_id=scope.account_id,
        is_demo=False,
    )

    wizard_done = bool(ob.get("wizard_completed_at") or ob.get("wizard_skipped_at"))
    tour_done = bool(ob.get("tour_completed_at") or ob.get("tour_skipped_at"))

    # Newly registered account (force_wizard=True) ALWAYS sees the wizard once even on claimed personal data (Q13=B).
    # Legacy PAT-only sessions on populated workspaces stay non-intrusive unless manually replayed.
    if ob.get("force_wizard"):
        should_show_wizard = not wizard_done
    else:
        should_show_wizard = (not wizard_done) and session_count == 0 and exam_count == 0

    should_show_tour = wizard_done and (not tour_done)

    role_configured = bool((ws.target_role or "").strip() and (ws.target_level or "").strip())
    first_practice_done = (session_count + exam_count + practice_count) > 0
    material_or_competency = (material_count + competency_count) > 0 or bool(ob.get("competency_visited_at"))
    experience_imported = material_count > 0 or bool(ob.get("experience_imported_at"))
    device_paired = bool(runtime_caps.paired_devices)

    checklist = {
        "role_configured": role_configured,
        "model_ready": llm_ready,
        "first_practice_done": first_practice_done,
        "material_or_competency_checked": material_or_competency,
    }
    completed_items = sum(1 for v in checklist.values() if v)
    all_checklist_done = completed_items == len(checklist)

    ws_skills = await ensure_workspace_skills(session, ws)
    starter_items = await list_starter_pack_items(session, ws.id)
    packs_reg = get_harness_registry().packs
    if not packs_reg.all():
        packs_reg.load_default_packs()
    active_pack_id = resolve_pack_id_for_workspace(ws, registry=packs_reg)
    industry_meta = get_industry_meta(industry_key_for_pack(active_pack_id, registry=packs_reg))
    industries_list = list(get_industries())
    ui_capabilities = resolve_workspace_ui_capabilities(ws, registry=packs_reg)
    pack_binding = build_pack_binding_state(
        ws,
        session_count=session_count,
        exam_count=exam_count,
        registry=packs_reg,
    )
    serialized_packs = [serialize_pack_summary(p) for p in packs_reg.all()]
    available_packs = [p for p in serialized_packs if p.get("creation_enabled")]
    starter_status = str(ob.get("starter_pack_status") or ("ready" if starter_items else "idle"))
    if starter_items:
        starter_status = "ready"

    return {
        "onboarding": {
            "version": int(ob.get("version") or 3),
            "total_steps": 5,
            "wizard_completed_at": ob.get("wizard_completed_at"),
            "wizard_skipped_at": ob.get("wizard_skipped_at"),
            "tour_completed_at": ob.get("tour_completed_at"),
            "tour_skipped_at": ob.get("tour_skipped_at"),
            "checklist_dismissed": bool(ob.get("checklist_dismissed", False)),
            "focus_domains": list(ob.get("focus_domains") or [r.name for r in ws_skills]),
            "custom_level_label": ob.get("custom_level_label"),
            "jd_excerpt": ob.get("jd_excerpt"),
            "starter_pack_status": starter_status,
            "starter_pack_count": len(starter_items),
            "account_registered": bool(scope.account_id is not None),
            "experience_imported": experience_imported,
            "experience_summary": ob.get("experience_summary"),
            "device_paired": device_paired,
            "device_online": bool(runtime_caps.online_devices),
            "paired_devices": list(runtime_caps.paired_devices),
            "pairing_code": None,
            "device_step_skipped_at": ob.get("device_step_skipped_at"),
            "first_diagnosis_ready": bool(first_practice_done or starter_items),
            "steps_status": {
                "account": bool(scope.account_id is not None),
                "track": role_configured,
                "model": llm_ready,
                "experience": experience_imported,
                "device": device_paired,
            },
            "should_show_wizard": should_show_wizard,
            "should_show_tour": should_show_tour,
            "show_checklist": (not bool(ob.get("checklist_dismissed", False))) and (not all_checklist_done),
        },
        "runtime": {
            "topology": runtime_caps.topology,
            "require_account": runtime_caps.require_account,
            "demo_readonly": False,
        },
        "workspace": {
            "id": ws.id,
            "slug": ws.slug,
            "name": ws.name,
            "pack_id": active_pack_id,
            "industry_key": industry_meta["key"],
            "default_practical_format": resolve_pack_default_practical_format(ws, registry=packs_reg),
            "show_repo_connector": bool(ui_capabilities.get("repo_scan", False)),
            "ui_capabilities": ui_capabilities,
            "pack_binding": pack_binding,
            "target_role": ws.target_role,
            "target_level": ws.target_level,
            "custom_level_label": ob.get("custom_level_label"),
            "is_demo": False,
            "has_existing_profile": bool(session_count > 0 or exam_count > 0 or (ws.target_role or "").strip()),
        },
        "pack_binding": pack_binding,
        "ui_capabilities": ui_capabilities,
        "available_packs": available_packs,
        "workspace_skills": serialize_workspace_skills(ws_skills),
        "industries": industries_list,
        "packs": serialized_packs,
        "seniority_levels": list(SENIORITY_LEVELS),
        "llm": {
            "configured": llm_ready,
            "source": str(llm_cfg.get("source", "none")),
            "storage": str(llm_cfg.get("storage") or llm_cfg.get("source", "none")),
            "provider": llm_cfg.get("provider") or None,
            "base_url": llm_cfg.get("base_url") or None,
            "model": llm_cfg.get("model") or None,
            "local_byok_only": not get_profile_defaults().allows_cloud_byok_persistence,
            "preset_id": detect_preset_id(llm_cfg.get("provider"), llm_cfg.get("base_url")),
            "presets": serialize_presets(),
        },
        "checklist": {
            **checklist,
            "completed_count": completed_items,
            "total_count": len(checklist),
        },
    }


class OnboardingPatchBody(BaseModel):
    action: Literal[
        "save_profile",
        "complete_wizard",
        "skip_wizard",
        "complete_tour",
        "skip_tour",
        "dismiss_checklist",
        "mark_competency_visited",
        "mark_experience_imported",
        "init_device_pair",
        "skip_device_pair",
        "replay_wizard",
        "replay_tour",
        "reset_all",
    ]
    pack_id: str | None = Field(default=None, max_length=64)
    industry_key: str | None = Field(default=None, max_length=48)
    target_role: str | None = Field(default=None, max_length=160)
    target_level: str | None = Field(default=None, max_length=32)
    custom_level_label: str | None = Field(default=None, max_length=48)
    jd_excerpt: str | None = Field(default=None, max_length=4000)
    focus_domains: list[str] | None = None
    experience_summary: str | None = Field(default=None, max_length=500)


class StarterPackGenerateBody(BaseModel):
    count: int = Field(default=6, ge=4, le=10)
    force: bool = False


@router.get("/state")
async def get_onboarding_state(
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    return await _build_state_payload(session, ws, scope)


@router.patch("/state")
async def patch_onboarding_state(
    body: OnboardingPatchBody,
    request: Request,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    ob = _read_onboarding_prefs(ws)
    now = _iso_now()

    if body.action == "save_profile":
        packs_reg = get_harness_registry().packs
        if not packs_reg.all():
            packs_reg.load_default_packs()
        if (body.pack_id is not None and body.pack_id.strip()) or (
            body.industry_key is not None and body.industry_key.strip()
        ):
            session_count = int(
                await session.scalar(select(func.count(StudySession.id)).where(StudySession.workspace_id == ws.id)) or 0
            )
            exam_count = int(
                await session.scalar(select(func.count(Exam.id)).where(Exam.workspace_id == ws.id)) or 0
            )
            if body.pack_id is not None and body.pack_id.strip():
                clean_pack_id = body.pack_id.strip()
                require_new_pack(clean_pack_id)
                if body.industry_key and body.industry_key.strip():
                    norm_industry = normalize_industry_key(body.industry_key.strip())
                    ind_pack_id = pack_id_for_industry(norm_industry, registry=packs_reg)
                    if ind_pack_id != clean_pack_id:
                        raise HTTPException(
                            status_code=422,
                            detail={
                                "code": "PACK_INDUSTRY_MISMATCH",
                                "pack_id": clean_pack_id,
                                "industry_key": norm_industry,
                                "resolved_industry_pack_id": ind_pack_id,
                                "message": f"pack_id ({clean_pack_id}) 与 industry_key ({norm_industry}) 所属职业方向不一致。",
                            },
                        )
                else:
                    norm_industry = industry_key_for_pack(clean_pack_id, registry=packs_reg)
                require_pack_switch_allowed(
                    ws,
                    clean_pack_id,
                    session_count=session_count,
                    exam_count=exam_count,
                    registry=packs_reg,
                )
                ws.pack_id = clean_pack_id
                ws.industry_key = norm_industry
            else:
                norm_industry = normalize_industry_key(str(body.industry_key or ""))
                target_pack_id = pack_id_for_industry(norm_industry, registry=packs_reg)
                require_new_pack(target_pack_id)
                require_pack_switch_allowed(
                    ws,
                    target_pack_id,
                    session_count=session_count,
                    exam_count=exam_count,
                    registry=packs_reg,
                )
                ws.industry_key = norm_industry
                ws.pack_id = target_pack_id
        if body.target_role is not None and body.target_role.strip():
            ws.target_role = body.target_role.strip()[:160]
        if body.target_level is not None and body.target_level.strip():
            ws.target_level = body.target_level.strip()[:16]
        if body.custom_level_label is not None:
            ob["custom_level_label"] = body.custom_level_label.strip()[:48] or None
        if body.jd_excerpt is not None:
            ob["jd_excerpt"] = body.jd_excerpt.strip()[:4000] or None
        if body.focus_domains is not None:
            cleaned_fd = [str(d).strip()[:80] for d in body.focus_domains if str(d).strip()][:8]
            ob["focus_domains"] = cleaned_fd
        await sync_workspace_skills_from_profile(
            session,
            ws,
            focus_domains=ob.get("focus_domains") or None,
        )
    elif body.action == "complete_wizard":
        ob["wizard_completed_at"] = now
        ob["pack_locked_at"] = ob.get("pack_locked_at") or now
        ob["force_wizard"] = False
    elif body.action == "skip_wizard":
        ob["wizard_skipped_at"] = now
        ob["force_wizard"] = False
    elif body.action == "complete_tour":
        ob["tour_completed_at"] = now
    elif body.action == "skip_tour":
        ob["tour_skipped_at"] = now
    elif body.action == "dismiss_checklist":
        ob["checklist_dismissed"] = True
    elif body.action == "mark_competency_visited":
        ob["competency_visited_at"] = now
    elif body.action == "mark_experience_imported":
        ob["experience_imported_at"] = now
        if body.experience_summary is not None:
            ob["experience_summary"] = body.experience_summary.strip()[:500] or None
    elif body.action == "init_device_pair":
        if ws.is_demo:
            raise HTTPException(status_code=403, detail="演示空间不能配对设备。")
        # A code is a short-lived credential. Only return it to the issuing request.
        pairing = await start_pairing(
            session, workspace_id=ws.id, account_id=scope.account_id, byok_sync_consented=False,
            server_origin=get_settings().auth_public_origin or str(request.base_url),
        )
        ob.pop("pairing_code", None)
        _write_onboarding_prefs(ws, ob)
        await session.commit()
        await session.refresh(ws)
        payload = await _build_state_payload(session, ws, scope)
        payload["onboarding"].update(pairing_code=pairing["pairing_code"], pairing=pairing)
        return payload
    elif body.action == "skip_device_pair":
        ob["device_step_skipped_at"] = now
    elif body.action == "replay_wizard":
        ob["pack_locked_at"] = ob.get("pack_locked_at") or ob.get("wizard_completed_at")
        ob["wizard_completed_at"] = None
        ob["wizard_skipped_at"] = None
        ob["tour_completed_at"] = None
        ob["tour_skipped_at"] = None
        ob["force_wizard"] = True
    elif body.action == "replay_tour":
        ob["tour_completed_at"] = None
        ob["tour_skipped_at"] = None
    elif body.action == "reset_all":
        preserved_lock = ob.get("pack_locked_at") or ob.get("wizard_completed_at")
        ob = {**_DEFAULT_PREFS, "force_wizard": True, "pack_locked_at": preserved_lock}

    _write_onboarding_prefs(ws, ob)
    session.add(ws)
    await session.commit()
    await session.refresh(ws)
    return await _build_state_payload(session, ws, scope)


@router.get("/starter-pack")
async def get_starter_pack(
    ws: Workspace = Depends(get_workspace),
    _scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    items = await list_starter_pack_items(session, ws.id)
    return {
        "status": "ready" if items else "idle",
        "generated_count": len(items),
        "items": [_serialize_starter_question(q) for q in items],
    }


@router.post("/starter-pack/generate")
async def post_generate_starter_pack(
    body: StarterPackGenerateBody | None = None,
    ws: Workspace = Depends(get_workspace),
    scope: AuthenticatedPrincipal = Depends(require_auth),
    session: AsyncSession = Depends(get_session),
) -> dict:
    require_new_pack(resolve_pack_id_for_workspace(ws))
    req = body or StarterPackGenerateBody()
    return await generate_tailored_starter_pack(
        session,
        ws,
        account_id=scope.account_id,
        count=req.count,
        force=req.force,
    )
