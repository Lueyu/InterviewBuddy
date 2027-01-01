"""Domain-layer Study Coach runner for MCP `ask_coach` (wired lazily via `register_mcp_coach_runner`)."""
from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from typing import Any
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PackContract
from app.ai.harness.mcp.tools_bridge import (
    MCP_COACH_TOOL_NAME,
    compose_mcp_tool_specs,
    effective_mcp_scopes,
    register_mcp_coach_runner,
    required_scope_for_tool,
    sanitize_mcp_payload,
)
from app.ai.harness.tools.generic.errors import (
    resolve_harness_registry,
    resolve_pack_contract,
    teaching_error,
)
from app.ai.harness.tools.generic.skill_tool import LoadSkillArgs, load_skill_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.harness.tools.validation import validate_tool_arguments
from app.ai.llm.adapter import AgentAdapter, _normalize_tool_call
from app.ai.llm.adapter.config_store import resolve_effective_llm_config
from app.models import StudyMessage, StudySession, Workspace
from app.platform.runtime.spend_fuse import get_spend_fuse_status
from app.platform.security.chat_secret_guard import redact_telemetry_text, scrub_chat_secrets
from app.platform.workspace.authored_store import get_authored_store

_log = logging.getLogger("interviewbuddy.domains.study.mcp_coach")
_MAX_COACH_TOOL_STEPS = 3

ProgressCallback = Callable[[float, float | None, str | None], Awaitable[None]]


async def _load_agent_profile_excerpt(session: AsyncSession, workspace_id: int) -> str | None:
    store = get_authored_store(session)
    try:
        doc = await store.get(workspace_id, "agent.md")
    except Exception:
        return None
    if doc is None or not doc.content.strip():
        return None
    scrubbed = scrub_chat_secrets(doc.content).scrubbed_text.strip()
    return scrubbed[:1200]


def _build_deterministic_reply(
    *,
    message: str,
    ws: Workspace,
    pack: PackContract | None,
    skill_data: dict[str, Any] | None,
    profile_excerpt: str | None,
) -> str:
    pack_label = pack.name_en or pack.name_zh or ws.pack_id if pack else ws.pack_id
    lines = [
        f"[InterviewBuddy Coach | pack={pack_label} | role={ws.target_role} ({ws.target_level})]",
    ]
    if skill_data is not None:
        lines.append(f"Active skill: /{skill_data.get('name')} — {skill_data.get('title')}")
    if profile_excerpt:
        first_line = profile_excerpt.splitlines()[0].strip()
        lines.append(f"Twin context: {first_line[:180]}")
    safe_msg = scrub_chat_secrets(message).scrubbed_text.strip()
    lines.append(
        f"Coaching note on `{safe_msg[:180]}`: Structure your reasoning with concrete trade-offs, "
        "failure modes, and measurable verification signals; run an independent exam (`run_workflow` -> `exam`) "
        "whenever you want calibrated scoring evidence."
    )
    return "\n".join(lines)


def _coach_tool_context(base: AgentToolContext, *, study_session_id: int) -> AgentToolContext:
    return AgentToolContext(
        workspace_id=base.workspace_id,
        session_id=study_session_id,
        project_id=base.project_id,
        is_owner=base.is_owner,
        account_id=base.account_id,
        account_tier=base.account_tier,
        auth_method=base.auth_method,
        channel="mcp",
        client_name=base.client_name,
        is_demo=base.is_demo,
        session_write_mode=base.session_write_mode,
        spend_fuse_tripped=base.spend_fuse_tripped,
        paired_devices=base.paired_devices,
        online_devices=base.online_devices,
        device_capabilities=base.device_capabilities,
        pack_id=base.pack_id,
        pack_contract=base.pack_contract,
        settings_values=base.settings_values,
        has_ephemeral_code_upload=base.has_ephemeral_code_upload,
        web_search_enabled=base.web_search_enabled,
        mcp_scopes=base.mcp_scopes,
    )


async def _run_llm_coach_loop(
    session: AsyncSession,
    tool_ctx: AgentToolContext,
    *,
    system_prompt: str,
    user_message: str,
    ws: Workspace,
    cfg: dict[str, Any],
) -> tuple[str | None, list[dict[str, Any]], list[dict[str, Any]]]:
    specs = [
        spec
        for spec in compose_mcp_tool_specs(tool_ctx)
        if spec.name != MCP_COACH_TOOL_NAME
        and required_scope_for_tool(spec.name) in effective_mcp_scopes(tool_ctx)
    ]
    spec_map = {spec.name: spec for spec in specs}
    openai_tools: Sequence[dict[str, Any]] | None = (
        [spec.to_openai_schema() for spec in specs] if specs else None
    )

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {"role": "user", "content": user_message},
    ]
    blocks: list[dict[str, Any]] = []
    tool_proposals: list[dict[str, Any]] = []

    adapter = AgentAdapter()
    for _ in range(_MAX_COACH_TOOL_STEPS):
        res = await adapter.complete(
            messages,
            cfg=cfg,
            tools=openai_tools,
            session=session,
            span_name="mcp.ask_coach",
            prompt_bundle="mcp.ask_coach",
        )
        if not res.ok:
            return None, blocks, tool_proposals
        if not res.tool_calls:
            text = (res.content or "").strip()
            return text or None, blocks, tool_proposals

        wire_calls = [_normalize_tool_call(tc) for tc in res.tool_calls[:4]]
        messages.append({"role": "assistant", "content": res.content or "", "tool_calls": wire_calls})
        for tc in wire_calls:
            fn = tc["function"]
            t_name = fn["name"]
            raw_args = fn["arguments"] or "{}"
            spec = spec_map.get(t_name)
            if spec is None:
                obs = teaching_error("TOOL_NOT_AVAILABLE", f"Tool `{t_name}` is not permitted in MCP coach.")
            else:
                parsed, err = validate_tool_arguments(spec, raw_args)
                if err is not None:
                    obs = err
                else:
                    obs = await spec.handler(session, tool_ctx, parsed)
                    if isinstance(obs, dict):
                        if obs.get("status") == "pending_approval":
                            tool_proposals.append(sanitize_mcp_payload(obs))
                        vis = obs.get("block") or obs.get("_ui_visual_block") or obs.get("_visual_block")
                        if isinstance(vis, dict):
                            blocks.append(sanitize_mcp_payload(vis))
            import json

            messages.append(
                {
                    "role": "tool",
                    "tool_call_id": tc["id"],
                    "content": json.dumps(sanitize_mcp_payload(obs), ensure_ascii=False, default=str),
                }
            )

    final_res = await adapter.complete(
        messages, cfg=cfg, session=session, span_name="mcp.ask_coach.final", prompt_bundle="mcp.ask_coach.final",
    )
    if final_res.ok and (final_res.content or "").strip():
        return final_res.content.strip(), blocks, tool_proposals
    return None, blocks, tool_proposals


async def run_mcp_coach(
    session: AsyncSession,
    ctx: AgentToolContext,
    *,
    message: str,
    skill: str | None = None,
    session_id: int | None = None,
    progress_callback: ProgressCallback | None = None,
) -> dict[str, Any]:
    """Execute one Study Coach turn via MCP `ask_coach` with session persistence & strict boundaries."""
    if ctx.is_demo:
        return teaching_error("DEMO_READ_ONLY", "演示工作区为只读状态，ask_coach 仅对个人工作区开放。")

    ws = await session.get(Workspace, ctx.workspace_id)
    if ws is None:
        return teaching_error("WORKSPACE_NOT_FOUND", f"Workspace {ctx.workspace_id} not found.")
    if ws.is_demo:
        return teaching_error("DEMO_READ_ONLY", "演示工作区为只读状态，ask_coach 仅对个人工作区开放。")

    if ctx.spend_fuse_tripped:
        return teaching_error("DAILY_BUDGET_EXHAUSTED", "今日平台消费熔断已触发，已暂停 ask_coach 调用。")
    fuse = await get_spend_fuse_status(session)
    if fuse.tripped:
        return teaching_error(
            "DAILY_BUDGET_EXHAUSTED",
            fuse.reason or "今日平台消费熔断已触发，已暂停 ask_coach 调用。",
        )

    clean_skill = skill.strip().lstrip("/").lower() if skill and skill.strip() else None
    audit_meta = {
        "channel": "mcp",
        "auth_method": ctx.auth_method,
        "client_name": ctx.client_name,
        "account_id": ctx.account_id,
    }

    if session_id is not None:
        study_sess = await session.scalar(
            select(StudySession).where(
                StudySession.id == int(session_id),
                StudySession.workspace_id == ws.id,
            )
        )
        if study_sess is None:
            return teaching_error(
                "SESSION_NOT_FOUND",
                f"StudySession {session_id} not found in workspace {ws.id}.",
            )
        ctx_map = dict(study_sess.context or {})
        ctx_map["channel"] = "mcp"
        ctx_map["auth_method"] = ctx.auth_method
        if ctx.client_name:
            ctx_map["mcp_client_name"] = ctx.client_name
        study_sess.context = ctx_map
    else:
        title_snippet = message.strip().splitlines()[0][:48] or "MCP Coach Session"
        study_sess = StudySession(
            workspace_id=ws.id,
            title=f"MCP: {title_snippet}",
            status="active",
            active_mode="free",
            context={**audit_meta, "pack_id": ctx.pack_id or ws.pack_id},
        )
        session.add(study_sess)
        await session.flush()

    if progress_callback is not None:
        await progress_callback(0.3, 1.0, "Loading workspace pack, twin profile & skills...")

    skill_data: dict[str, Any] | None = None
    skill_used: str | None = None
    if clean_skill is not None:
        loaded = await load_skill_tool(session, ctx, LoadSkillArgs(name=clean_skill))
        if not loaded.get("ok"):
            return loaded
        skill_data = loaded
        skill_used = str(loaded.get("name") or clean_skill)

    user_msg = StudyMessage(
        session_id=study_sess.id,
        request_id=f"mcp:{uuid4().hex}",
        role="user",
        content=scrub_chat_secrets(message).scrubbed_text,
        status="completed",
        action=skill_used or "chat",
        coach=dict(audit_meta),
    )
    session.add(user_msg)
    await session.flush()

    resolve_harness_registry()
    pack = resolve_pack_contract(ctx)
    profile_excerpt = await _load_agent_profile_excerpt(session, ws.id)

    reply_text: str | None = None
    blocks: list[dict[str, Any]] = []
    tool_proposals: list[dict[str, Any]] = []
    degraded_reason: str | None = None

    cfg = await resolve_effective_llm_config(ws.id, is_owner=ctx.is_owner, session=session)
    has_llm = bool((cfg or {}).get("source") != "denied" and (cfg or {}).get("api_key"))
    if has_llm:
        system_parts = [
            f"You are InterviewBuddy Coach (channel=mcp, target_role={ws.target_role}, level={ws.target_level}, pack={ws.pack_id}).",
            "Grading & SkillState writes are kernel-only and cannot be mutated via MCP.",
        ]
        if profile_excerpt:
            system_parts.append(f"Workspace Twin (`agent.md`):\n{profile_excerpt}")
        if skill_data is not None:
            system_parts.append(f"Active Skill `/{skill_used}`:\n{str(skill_data.get('content') or '')[:2000]}")
        try:
            reply_text, blocks, tool_proposals = await _run_llm_coach_loop(
                session,
                _coach_tool_context(ctx, study_session_id=study_sess.id),
                system_prompt="\n\n".join(system_parts),
                user_message=message,
                ws=ws,
                cfg=cfg,
            )
            if reply_text is None:
                degraded_reason = "LLM_UPSTREAM_UNAVAILABLE"
        except Exception as exc:  # pragma: no cover - defensive fallback
            safe_exc = redact_telemetry_text(f"{type(exc).__name__}: {exc}", max_len=160)
            degraded_reason = f"LLM_LOOP_ERROR:{safe_exc}"
            _log.warning("MCP coach LLM loop fell back to deterministic summary: %s", safe_exc)
    else:
        degraded_reason = (
            "EXTERNAL_MODEL_NOT_GRANTED"
            if (cfg or {}).get("source") == "denied"
            else "NO_ACTIVE_LLM_CREDENTIALS"
        )

    degraded = reply_text is None
    if degraded:
        reply_text = _build_deterministic_reply(
            message=message,
            ws=ws,
            pack=pack,
            skill_data=skill_data,
            profile_excerpt=profile_excerpt,
        )
        degraded_reason = degraded_reason or "LLM_UPSTREAM_UNAVAILABLE"
    else:
        degraded_reason = None

    provenance: dict[str, Any] = {
        "generation_mode": "degraded_no_llm" if degraded else "llm",
        "degraded": degraded,
        "degraded_reason": degraded_reason,
    }

    safe_reply = scrub_chat_secrets(reply_text).scrubbed_text
    if progress_callback is not None:
        await progress_callback(0.85, 1.0, "Recording coach message...")

    assistant_msg = StudyMessage(
        session_id=study_sess.id,
        request_id=f"mcp:{uuid4().hex}",
        role="assistant",
        content=safe_reply,
        status="completed",
        action=skill_used or "chat",
        coach={
            **audit_meta,
            "skill_used": skill_used,
            "blocks": blocks,
            "tool_proposals": tool_proposals,
            **provenance,
        },
        model="deterministic-fallback" if degraded else str((cfg or {}).get("model") or "unknown"),
    )
    session.add(assistant_msg)
    await session.flush()

    return {
        "ok": True,
        "status": "ok",
        "session_id": study_sess.id,
        "message_id": assistant_msg.id,
        "reply": safe_reply,
        "skill_used": skill_used,
        "blocks": blocks,
        "tool_proposals": tool_proposals,
        "audit": audit_meta,
        **provenance,
    }


def ensure_mcp_coach_registered() -> None:
    """Idempotently wire `run_mcp_coach` into the AI MCP tools bridge."""
    register_mcp_coach_runner(run_mcp_coach)


ensure_mcp_coach_registered()
