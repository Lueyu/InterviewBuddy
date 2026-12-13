"""伴学回合模型配置解析与尝试子时限计算（从 prompt_composer 拆出）。"""
from __future__ import annotations

import asyncio
import time


def attempt_deadline(remaining: float, max_calls: int, settings) -> float:
    """Bound one attempt so a stalled first call cannot consume the retry budget.

    With two chances, the first attempt is also capped at half of what is left,
    leaving at least a minimal window for the alternate tier when the overall
    deadline itself is short.
    """
    cap = float(settings.study_attempt_timeout_seconds)
    if max_calls > 1:
        cap = min(cap, max(5.0, remaining / 2))
    return min(remaining, cap)


async def resolve_workspace_is_owner(session, workspace_id: int | None, settings=None) -> bool:
    """Return True when `workspace_id` belongs to an owner account or local default/test workspace."""
    if workspace_id is None:
        return True
    try:
        from sqlalchemy import or_, select

        from app.config import get_settings
        from app.models.auth import AuthAccount
        from app.models.workspace import Workspace
        from app.platform.auth.local_credentials import tenant_workspace_ids

        cfg = settings if settings is not None else get_settings()
        ws = await session.get(Workspace, workspace_id)
        if ws is None:
            return False
        acct = None
        if ws.owner_account_id is not None:
            acct = await session.get(AuthAccount, ws.owner_account_id)
        if acct is None:
            acct = (
                await session.execute(select(AuthAccount).where(AuthAccount.workspace_id == workspace_id))
            ).scalar_one_or_none()
        if acct is not None:
            return bool(acct.is_owner)
        if ws.is_demo or (ws.slug or "") == "demo":
            return False
        isolated = await session.scalar(
            select(Workspace.id).where(
                Workspace.id == workspace_id,
                or_(
                    Workspace.id.in_(tenant_workspace_ids()),
                    Workspace.slug.like("u-%"),
                ),
            )
        )
        if isolated is None and ws.owner_account_id is None:
            return True
        return False
    except Exception:
        return False


async def _has_explicit_v2_registry(session, ws_id: int | None, *, is_owner: bool) -> bool:
    from sqlalchemy import select

    from app.ai.llm.model_registry import LLM_REGISTRY_SETTING_KEY, workspace_llm_registry_key
    from app.models import AppSetting

    keys: list[str] = []
    if ws_id is not None:
        keys.append(workspace_llm_registry_key(ws_id))
    if ws_id is None or is_owner:
        keys.append(LLM_REGISTRY_SETTING_KEY)
    else:
        from app.ai.llm.adapter.config_store import get_llm_sharing_config

        if (await get_llm_sharing_config()).get("enabled"):
            keys.append(LLM_REGISTRY_SETTING_KEY)
    if not keys:
        return False
    hit = await session.scalar(select(AppSetting.key).where(AppSetting.key.in_(keys)).limit(1))
    return hit is not None


async def resolve_turn_runtime_prefs(pkg, turn, settings) -> dict:
    """Resolve workspace/session LLM runtime overrides (thinking_mode & bounded output_budget)."""
    from app.domains.config_control.llm_runtime import resolve_effective_turn_runtime
    from app.models.workspace import Workspace

    row = turn.get("row")
    ws_id = getattr(row, "workspace_id", None)
    sess_ctx = getattr(row, "context", None) if row is not None else None
    ws_prefs: dict | None = None
    if ws_id is not None:
        session_factory = getattr(pkg, "SessionLocal", None)
        if session_factory is None:
            from app.db import SessionLocal as session_factory
        try:
            async with session_factory() as rt_sess:
                ws = await rt_sess.get(Workspace, ws_id)
                if ws is not None and isinstance(ws.preferences, dict):
                    ws_prefs = ws.preferences
        except Exception:
            ws_prefs = None
    return resolve_effective_turn_runtime(ws_prefs, sess_ctx, server_budget=settings.study_output_budget)


async def resolve_turn_llm_config(pkg, turn, deadline: float):
    """Resolve active LLM config honoring per-turn `model_id` and explicit v2 `llm_registry` config."""
    coach = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
    row = turn.get("row")
    row_ctx = getattr(row, "context", None) if row is not None else None
    raw_override = coach.get("model_id") or (row_ctx.get("active_model_id") if isinstance(row_ctx, dict) else None)
    override_id = raw_override.strip() if isinstance(raw_override, str) and raw_override.strip() else None
    trace = coach.get("trace") if isinstance(coach.get("trace"), dict) else None
    ws_id = getattr(row, "workspace_id", None)
    session_factory = getattr(pkg, "SessionLocal", None)
    if session_factory is None:
        from app.db import SessionLocal as session_factory

    if "is_owner_ws" in turn:
        is_owner = bool(turn.get("is_owner_ws"))
    elif ws_id is None:
        is_owner = True
    else:
        try:
            async with session_factory() as owner_sess:
                is_owner = await resolve_workspace_is_owner(owner_sess, ws_id)
        except Exception:
            is_owner = False

    if override_id:
        override_short = override_id.split("::", 1)[1] if "::" in override_id else override_id
        try:
            from app.ai.llm.model_registry import resolve_effective_llm_config

            async def _resolve_override():
                async with session_factory() as reg_session:
                    return await resolve_effective_llm_config(
                        ws_id,
                        slot="primary",
                        override_model_id=override_id,
                        is_owner=is_owner,
                        session=reg_session,
                    )

            resolved = await asyncio.wait_for(_resolve_override(), max(0, deadline - time.monotonic()))
            has_creds = isinstance(resolved, dict) and bool(resolved.get("api_key")) and bool(resolved.get("model"))
            if has_creds:
                res_mid = resolved.get("model_id")
                if res_mid is not None:
                    matched_override = res_mid == override_id or resolved.get("model") == override_short
                else:
                    matched_override = resolved.get("model") in (override_id, override_short)
            else:
                matched_override = False

            if matched_override:
                out = {**resolved, "override_applied": True}
                if trace is not None:
                    trace["model_override_applied"] = resolved.get("model_id") or resolved.get("model")
                return out

            if trace is not None:
                trace["model_override_fallback"] = {
                    "requested": override_id,
                    "resolved_model": resolved.get("model") if isinstance(resolved, dict) else None,
                    "reason": "unresolvable_or_missing_key",
                }
            if has_creds:
                return {**resolved, "override_applied": False}
        except Exception as exc:
            if trace is not None:
                trace["model_override_fallback"] = {
                    "requested": override_id,
                    "resolved_model": None,
                    "reason": f"error:{type(exc).__name__}",
                }
    else:
        try:
            from app.ai.llm.model_registry import resolve_effective_llm_config
            from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm
            from app.platform.runtime.local_byok import resolve_local_byok_llm

            local_direct = resolve_local_byok_llm(slot="primary") or resolve_edge_daemon_llm(ws_id, slot="primary")
            if isinstance(local_direct, dict) and local_direct.get("api_key") and local_direct.get("model"):
                return {**local_direct, "override_applied": True}

            async def _resolve_explicit_registry():
                async with session_factory() as reg_session:
                    if not await _has_explicit_v2_registry(reg_session, ws_id, is_owner=is_owner):
                        return None
                    return await resolve_effective_llm_config(
                        ws_id,
                        slot="primary",
                        override_model_id=None,
                        is_owner=is_owner,
                        session=reg_session,
                    )

            resolved = await asyncio.wait_for(_resolve_explicit_registry(), max(0, deadline - time.monotonic()))
            if isinstance(resolved, dict) and resolved.get("api_key") and resolved.get("model"):
                return {**resolved, "override_applied": True}
        except Exception:
            pass

    if ws_id is None or is_owner:
        return await asyncio.wait_for(pkg.get_llm_config(), max(0, deadline - time.monotonic()))

    adapter_cls = getattr(pkg, "AgentAdapter", None)
    if adapter_cls is None:
        from app.ai.llm.adapter import AgentAdapter as adapter_cls
    ws_eff = await asyncio.wait_for(
        adapter_cls()._effective_for_workspace(ws_id),
        max(0, deadline - time.monotonic()),
    )
    return dict(ws_eff or {"source": "none", "api_key": ""})
