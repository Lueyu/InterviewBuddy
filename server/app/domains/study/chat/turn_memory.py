"""伴学回合混合意图升级、隔离只读会话、项目档案摘要与记忆召回持久化（从 turn_loader 拆出）。"""
from __future__ import annotations

import sys
import time
from contextlib import asynccontextmanager

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession, async_sessionmaker

from app.ai.llm.billing import BillingScope
from app.domains.study.chat.channels import teaching_action


def _pkg():
    return sys.modules[__package__]


async def _resolve_turn_hybrid_routing(turn, trace, settings):
    """Run live Tier-2a Flash intent classification (when gray-zone) and persist DecisionRecord in an isolated session."""
    from app.ai.harness.routing import (
        align_decision_with_effective_turn,
        record_routing_decision_isolated,
        route_hybrid_intent,
    )

    router_started = time.perf_counter()
    reply = turn["reply"]
    row = turn["row"]
    coach = turn["coach"]
    question = turn["question"]
    message_id = turn["message_id"]
    attempt = turn["attempt"]
    initial = turn["hybrid_decision"]

    has_library_lookup = any(
        isinstance(s, dict) and s.get("kind") == "library_summary"
        for s in (reply.sources or [])
    )
    if (
        not coach.get("workflow")
        and reply.action == "explain"
        and not has_library_lookup
        and initial.tier_used not in ("deterministic_rule", "explicit_skill", "regex_rule", "vector_prototype")
    ):
        async def _load_flash_cfg():
            is_owner_ws = bool(turn.get("is_owner_ws", row.workspace_id is None))
            if is_owner_ws:
                cfg = dict(await _pkg().get_llm_config() or {})
                if not (cfg.get("provider") and cfg.get("api_key") and cfg.get("base_url")):
                    cfg = dict(await _pkg().AgentAdapter()._effective_for_workspace(row.workspace_id) or {})
            else:
                cfg = dict(await _pkg().AgentAdapter()._effective_for_workspace(row.workspace_id) or {})
            if settings.study_flash_model:
                cfg["model"] = settings.study_flash_model
            cfg["thinking"] = "disabled"
            return cfg

        upgraded = await route_hybrid_intent(
            question,
            explicit_action=reply.action,
            selected_role=coach.get("agent_role"),
            workflow_active=False,
            workspace_id=row.workspace_id,
            billing_scope=BillingScope(row.workspace_id, f"intent_router:{message_id}:attempt:{attempt}"),
            flash_config_loader=_load_flash_cfg,
        )
        action = teaching_action(reply.action, question)
        if action == "explain" and upgraded.action != "explain":
            action = upgraded.action
        from app.ai.harness.workflow import is_explicit_mode_exit, normalize_active_mode

        session_mode = normalize_active_mode(getattr(row, "active_mode", None))
        if reply.action == "explain" and action == "explain" and not is_explicit_mode_exit(question):
            if session_mode == "interview" and upgraded.panel_intent is None:
                action = "interview"
        pinned_role = coach.get("agent_role")
        if pinned_role not in (None, "coach"):
            effective_role = pinned_role
        elif action == "interview":
            effective_role = "interviewer"
        elif not upgraded.needs_clarification and upgraded.confidence >= 0.60:
            effective_role = upgraded.role
        else:
            effective_role = pinned_role or "coach"
        initial = align_decision_with_effective_turn(
            upgraded,
            effective_role=effective_role,
            effective_action=action,
        )
        turn["action"] = action
        turn["hybrid_decision"] = initial
        turn["effective_agent_role"] = effective_role

    decision_id = await record_routing_decision_isolated(
        workspace_id=row.workspace_id,
        message_id=message_id,
        attempt=attempt,
        question=question,
        decision=initial,
        session_factory=_pkg().SessionLocal,
    )
    trace["hybrid_router"] = {
        "tier_used": initial.tier_used,
        "route_mode": getattr(initial, "route_mode", None),
        "cache_hit": bool(getattr(initial, "cache_hit", False)),
        "confidence": initial.confidence,
        "role": initial.role,
        "action": initial.action,
        "panel_intent": initial.panel_intent,
        "needs_clarification": initial.needs_clarification,
        "clarification_options": list(initial.clarification_options),
        "matched_rule_id": initial.matched_rule_id,
        "decision_record_id": decision_id,
    }
    trace.setdefault("latency", {})["hybrid_router_ms"] = round((time.perf_counter() - router_started) * 1000, 2)


@asynccontextmanager
async def _readonly_gather_session(primary_session, *, force_independent: bool):
    """Allocate a separate short-lived read-only AsyncSession per concurrent task."""
    if not force_independent:
        yield primary_session
        return
    bind = getattr(primary_session, "bind", None)
    engine_bind = bind if isinstance(bind, AsyncEngine) else getattr(bind, "engine", None)
    if isinstance(primary_session, AsyncSession) and isinstance(engine_bind, AsyncEngine):
        sub_factory = async_sessionmaker(engine_bind, expire_on_commit=False, autoflush=False)
        async with sub_factory() as sub:
            yield sub
        return
    async with _pkg().SessionLocal() as sub:
        yield sub


async def _load_project_dossier_summary(
    session: AsyncSession,
    workspace_id: int,
    *,
    project_id: int | None = None,
) -> list[dict] | None:
    """Load concise unarchived project dossier summaries for project-relevant turns."""
    from app.models import Project, ProjectAnalysis, ProjectFinding

    try:
        stmt = select(Project).where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
        if project_id is not None:
            stmt = stmt.where(Project.id == project_id)
        projects = (await session.scalars(stmt.order_by(Project.id.desc()).limit(3))).all()
        if not projects:
            return None
        analysis_ids = [
            proj.latest_valid_analysis_id
            for proj in projects
            if getattr(proj, "latest_valid_analysis_id", None)
        ]
        analyses_by_id: dict[int, ProjectAnalysis] = {}
        if analysis_ids:
            analyses_by_id = {
                row.id: row
                for row in (
                    await session.scalars(
                        select(ProjectAnalysis).where(
                            ProjectAnalysis.id.in_(analysis_ids),
                            ProjectAnalysis.workspace_id == workspace_id,
                        )
                    )
                ).all()
            }

        project_ids = [proj.id for proj in projects]
        ranked_findings = (
            select(
                ProjectFinding.id.label("finding_id"),
                func.row_number()
                .over(partition_by=ProjectFinding.project_id, order_by=ProjectFinding.id.desc())
                .label("rn"),
            )
            .where(
                ProjectFinding.project_id.in_(project_ids),
                ProjectFinding.workspace_id == workspace_id,
            )
            .subquery()
        )
        finding_rows = (
            await session.scalars(
                select(ProjectFinding)
                .join(ranked_findings, ProjectFinding.id == ranked_findings.c.finding_id)
                .where(ranked_findings.c.rn <= 3)
                .order_by(ProjectFinding.project_id, ProjectFinding.id.desc())
            )
        ).all()
        findings_by_project: dict[int, list[ProjectFinding]] = {}
        for f in finding_rows:
            findings_by_project.setdefault(f.project_id, []).append(f)

        dossiers: list[dict] = []
        for proj in projects:
            analysis = (
                analyses_by_id.get(proj.latest_valid_analysis_id)
                if getattr(proj, "latest_valid_analysis_id", None)
                else None
            )
            findings = findings_by_project.get(proj.id, [])
            report = analysis.report if (analysis and isinstance(analysis.report, dict)) else {}
            dossiers.append(
                {
                    "project_id": proj.id,
                    "name": proj.name,
                    "repo_url": proj.repo_url,
                    "description": (proj.meta or {}).get("description") if isinstance(proj.meta, dict) else None,
                    "summary": str(report.get("summary") or report.get("overview") or "")[:360],
                    "findings": [
                        {"title": f.title, "domain": f.domain, "level": f.level}
                        for f in findings
                    ],
                }
            )
        return dossiers or None
    except Exception:
        return None


_GENERIC_SESSION_TITLES = frozenset({"新对话", "new chat", "new session", "untitled"})


def _build_memory_recall_query(turn: dict) -> str:
    """Enrich terse follow-up/attachment queries (e.g. '看下这个', '重试') with session & attachment context."""
    from app.ai.memory.long_term.short_reply_gate import should_skip_semantic_memory_recall

    raw_q = str(turn.get("question") or "").strip()
    coach = turn.get("coach") if isinstance(turn.get("coach"), dict) else {}
    row = turn.get("row")
    ctx = row.context if (row is not None and isinstance(row.context, dict)) else {}
    ctx_atts = coach.get("context_attachments") if isinstance(coach.get("context_attachments"), list) else []
    has_media = bool(turn.get("ephemeral_image_parts") or ctx_atts or ctx.get("interview_import"))
    if not has_media and (len(raw_q) > 18 or should_skip_semantic_memory_recall(raw_q)):
        return raw_q

    parts: list[str] = [raw_q] if raw_q else []
    title = str(getattr(row, "title", "") or "").strip()
    if title and title.lower() not in _GENERIC_SESSION_TITLES and title not in raw_q:
        parts.append(title[:80])
    topic = str(ctx.get("topic") or "").strip()
    if topic and topic.lower() not in _GENERIC_SESSION_TITLES and topic not in raw_q and topic != title:
        parts.append(topic[:80])
    for att in ctx_atts[:3]:
        if not isinstance(att, dict):
            continue
        lbl = str(att.get("label") or "").strip()
        prev = str(att.get("content_preview") or "").strip()
        if lbl and lbl not in parts:
            parts.append(lbl[:60])
        if prev and not prev.startswith("本轮用户直接附带了"):
            parts.append(prev[:180])
    if len(raw_q) <= 18:
        history = turn.get("history") or []
        for msg in history[1:5]:
            if getattr(msg, "role", None) == "user":
                prev_u = str(getattr(msg, "content", "") or "").strip()
                if prev_u and prev_u != raw_q:
                    parts.append(prev_u[:180])
                    break
    return " ".join(p for p in parts if p)[:500] or raw_q


async def _fetch_turn_memory(session, turn, *, use_parallel: bool) -> dict:
    """Recall layered workspace memories and commit any embedding backfills safely."""
    from app.ai.memory import long_term as memory_context
    from app.ai.memory.long_term import budget_assembler as _ba
    from app.ai.memory.long_term import build_layered_memory_context

    row = turn["row"]
    question = _build_memory_recall_query(turn)
    isolate_import = bool(turn.get("isolate_new_project_import"))
    project_id = None if isolate_import else turn["project_id"]
    skill_ids = row.context.get("skill_ids", [])

    async with _readonly_gather_session(session, force_independent=use_parallel) as sub:
        if memory_context.build_memory_context is not _ba.build_memory_context:
            recalled = await memory_context.build_memory_context(
                sub,
                row.workspace_id,
                query=question,
                project_id=project_id,
                skill_ids=skill_ids,
            )
            recalled_list = list(recalled or [])
            ids = [int(r["id"]) for r in recalled_list if isinstance(r, dict) and r.get("id")]
            return {
                "core_memories": [],
                "core_tokens": 0,
                "core_ids": [],
                "recalled_excerpts": recalled_list,
                "recalled_ids": ids,
                "all_memory_ids": ids,
            }
        layered = await build_layered_memory_context(
            sub,
            row.workspace_id,
            query=question,
            project_id=project_id,
            skill_ids=skill_ids,
            include_project_memories=bool(
                not isolate_import
                and (turn.get("project_relevant") or turn.get("has_bound_project"))
            ),
            ambiguous_project_names=turn.get("nl_ambiguous_projects") or (),
            enable_multihop_decompose=True,
            is_owner=turn.get("is_owner_ws"),
            billing_scope=BillingScope(
                row.workspace_id,
                f"memory_multihop:{turn.get('message_id')}:attempt:{turn.get('attempt')}",
            ),
        )
        # ensure_memory_embeddings() flushes before returning (clearing sub.dirty),
        # so track explicit backfill count in session.info / layered metadata as well.
        sub_info = getattr(sub, "info", None)
        backfilled_count = int(sub_info.pop("memory_embeddings_backfilled", 0)) if isinstance(sub_info, dict) else 0
        if (
            getattr(sub, "new", None)
            or getattr(sub, "dirty", None)
            or backfilled_count > 0
            or bool(layered.get("embeddings_backfilled"))
        ):
            try:
                await sub.commit()
                if sub is session and getattr(getattr(sub, "sync_session", None), "expire_on_commit", False):
                    for obj in (row, turn.get("reply")):
                        if obj is not None:
                            await sub.refresh(obj)
            except Exception:
                await sub.rollback()
        return layered


async def resolve_mock_signal_llm(ws_id: int, *, is_owner: bool = True) -> tuple[object | None, dict | None]:
    """Fetch fast LLM config for mock semantic signal extraction, returning (None, None) when unconfigured."""
    try:
        from app.ai.llm.adapter import AgentAdapter, get_workspace_llm_config

        cfg = await get_workspace_llm_config(ws_id, is_owner=is_owner)
        if not (isinstance(cfg, dict) and cfg.get("api_key") and cfg.get("base_url") and cfg.get("model")):
            return None, None
        return AgentAdapter(), dict(cfg)
    except Exception:
        return None, None


async def _enrich_pending_mock_answer(turn: dict) -> None:
    """Enrich mock_answer semantic signals inside the background worker (under lease heartbeat + TurnFuse)."""
    coach = turn.get("coach")
    if not isinstance(coach, dict):
        return
    prep = coach.get("_pending_mock_prep")
    wf_binding = coach.get("workflow")
    if not isinstance(prep, dict) or not isinstance(wf_binding, dict):
        return
    if wf_binding.get("purpose") != "mock_answer":
        return

    from app.ai.harness.workflow import evaluate_mock_turn_signals, extract_mock_semantic_signals
    from app.models.study_chat import StudyMessage

    row = turn["row"]
    step_idx = int(prep.get("step_idx", 0))
    step_label = str(prep.get("step_label") or "")
    resolver = getattr(_pkg(), "resolve_mock_signal_llm", resolve_mock_signal_llm)
    sig_adapter, sig_cfg = await resolver(row.workspace_id, is_owner=bool(prep.get("is_owner_caller", True)))
    sem_signals, sig_source = await extract_mock_semantic_signals(
        turn["question"],
        step_index=step_idx,
        step_name=step_label,
        question_context=str(prep.get("stage_question") or ""),
        prior_stage_answers=list(prep.get("prior_texts") or ()),
        adapter=sig_adapter,  # type: ignore[arg-type]
        llm_config=sig_cfg,
        billing_scope=BillingScope(row.workspace_id, f"study_chat:{row.id}:mock_signals"),
    )
    prior_cs = prep.get("prior_cs") if isinstance(prep.get("prior_cs"), dict) else {}
    ev = evaluate_mock_turn_signals(
        turn["question"],
        step_index=step_idx,
        step_name=step_label,
        completed_steps_count=int(prep.get("completed_steps_count", 0)),
        followup_count=int(prior_cs.get("followup_count", 0)) if prior_cs.get("step") == step_idx else 0,
        hints_given=int(prior_cs.get("hints_given", 0)) if prior_cs.get("step") == step_idx else 0,
        clarify_count=int(prior_cs.get("clarify_count", 0)) if prior_cs.get("step") == step_idx else 0,
        prior_stage_answers=list(prep.get("prior_texts") or ()),
        semantic_signals=sem_signals,
        signal_source=sig_source,
    )
    next_cs = {
        "mode": "mock_adaptive",
        "step": step_idx,
        "transition": ev.transition,
        "badge_code": ev.badge_code,
        "signal_source": ev.signal_source,
        "title_zh": ev.title_zh,
        "title_en": ev.title_en,
        "reason_zh": ev.reason_zh,
        "reason_en": ev.reason_en,
        "coach_title_zh": ev.coach_title_zh,
        "coach_title_en": ev.coach_title_en,
        "coach_reason_zh": ev.coach_reason_zh,
        "coach_reason_en": ev.coach_reason_en,
        "followup_count": ev.followup_count,
        "hints_given": ev.hints_given,
        "clarify_count": ev.clarify_count,
        "allow_same_stage_reanswer": ev.allow_same_stage_reanswer,
        "can_converge": ev.transition == "CONVERGE_TO_REPORT",
        "signals": ev.signals,
        "prompt_directive": ev.prompt_directive,
    }
    enriched_wf = {**wf_binding, "conditional_state": next_cs}
    # Only pop _pending_mock_prep after extraction succeeds so retries after failure/cancel preserve it.
    parent_uid = coach.get("parent_message_id")
    reply_id = turn.get("message_id")
    attempt = turn.get("attempt")
    if isinstance(parent_uid, int) and isinstance(reply_id, int):
        async with _pkg().SessionLocal() as wf_sess:
            reply_row = await wf_sess.scalar(
                select(StudyMessage)
                .where(
                    StudyMessage.id == reply_id,
                    StudyMessage.session_id == row.id,
                    StudyMessage.role == "assistant",
                )
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if (
                reply_row is None
                or reply_row.attempt != attempt
                or reply_row.status != "generating"
                or bool((reply_row.coach or {}).get("cancelled"))
            ):
                await wf_sess.rollback()
                raise InterruptedError
            user_row = await wf_sess.scalar(
                select(StudyMessage)
                .where(StudyMessage.id == parent_uid, StudyMessage.session_id == row.id)
                .with_for_update()
                .execution_options(populate_existing=True)
            )
            if user_row is not None:
                user_row.coach = {**(user_row.coach or {}), "workflow": enriched_wf}
            await wf_sess.commit()
    coach.pop("_pending_mock_prep", None)
    coach["workflow"] = enriched_wf
