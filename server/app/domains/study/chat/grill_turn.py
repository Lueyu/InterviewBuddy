"""Turn-loading helpers for Grill 2.0 session persistence and rubric resolution."""
from __future__ import annotations

from typing import Any

from app.domains.study.grill_engine import advance_grill_session_state, is_grill_exit_request


def apply_persisted_grill_skill(
    active_skill_ids: list[str],
    coach: dict[str, Any],
    existing_grill: dict[str, Any] | None,
    question: str,
) -> tuple[list[str], bool]:
    """Keep Grill active across multi-turn sessions unless exited or overridden."""
    explicit_grill_invoked = "grill" in active_skill_ids
    if (
        not explicit_grill_invoked
        and isinstance(existing_grill, dict)
        and existing_grill.get("active")
        and not any(s in ("mock", "exam") for s in active_skill_ids)
        and not coach.get("workflow")
        and not is_grill_exit_request(question)
    ):
        active_skill_ids = ["grill", *active_skill_ids]
        coach["active_skill"] = "grill"
        if not coach.get("active_skills"):
            coach["active_skills"] = list(active_skill_ids)
    return active_skill_ids, explicit_grill_invoked


async def resolve_turn_grill_state(
    session: Any,
    *,
    row: Any,
    coach: dict[str, Any],
    question: str,
    existing_grill: dict[str, Any] | None,
    explicit_grill_invoked: bool,
    resolved_project_id: int | None,
    nl_bound_project_name: str | None,
    pack_id: str | None = None,
) -> dict[str, Any] | None:
    """Resolve project/workspace metadata and advance persisted Grill session state."""
    if not (explicit_grill_invoked or (isinstance(existing_grill, dict) and existing_grill.get("active"))):
        return None
    proj_name = nl_bound_project_name
    proj_stack = ""
    if resolved_project_id is not None:
        try:
            from app.models.project import Project as _ProjModel

            prow = await session.get(_ProjModel, resolved_project_id)
            if prow is not None:
                proj_name = prow.name
                proj_stack = " ".join(
                    str(x)
                    for x in (
                        [prow.name, getattr(prow, "summary", "") or ""]
                        + list((getattr(prow, "meta", None) or {}).get("stack") or [])
                    )
                    if x
                )
        except Exception:
            pass
    target_role_str = str((row.context or {}).get("target_role") or "")
    industry_str = str((row.context or {}).get("industry") or "")
    resolved_pack_id = pack_id
    if not target_role_str or not industry_str or not resolved_pack_id:
        try:
            from app.ai.packs import resolve_pack_id_for_workspace
            from app.models.workspace import Workspace as _WsModel

            ws_row = await session.get(_WsModel, row.workspace_id)
            if ws_row is not None:
                target_role_str = target_role_str or str(getattr(ws_row, "target_role", "") or "")
                industry_str = industry_str or str(getattr(ws_row, "industry_key", "") or "")
                resolved_pack_id = resolved_pack_id or resolve_pack_id_for_workspace(ws_row)
            ws_prof = getattr(ws_row, "profile", None) or {}
            if isinstance(ws_prof, dict):
                target_role_str = target_role_str or str(ws_prof.get("target_role") or ws_prof.get("role") or "")
                industry_str = industry_str or str(ws_prof.get("industry") or ws_prof.get("domain_key") or "")
        except Exception:
            pass
    grill_params = coach.get("skill_params")
    if isinstance(coach.get("skill_params_map"), dict) and isinstance(coach["skill_params_map"].get("grill"), dict):
        grill_params = coach["skill_params_map"]["grill"]
    return advance_grill_session_state(
        existing_grill,
        explicit_grill_invoked=explicit_grill_invoked,
        skill_params=grill_params,
        user_text=question,
        session_context=row.context if isinstance(row.context, dict) else {},
        project_id=resolved_project_id,
        project_name=proj_name,
        project_stack=proj_stack,
        target_role=target_role_str,
        industry=industry_str,
        pack_id=resolved_pack_id,
        workspace_id=row.workspace_id,
    )
