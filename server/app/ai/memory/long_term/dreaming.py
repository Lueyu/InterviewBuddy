"""Pure `ai` layer Nightly Memory Dreaming engine (5-phase sleep-time consolidation & PolicyEngine gates).

Obeys 4-layer DAG (`platform -> ai -> domains -> api/entrypoints`) with ZERO `app.domains`/`app.api`/`app.entrypoints`
imports and zero environment-profile branching. Never mutates evidence tables.
"""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import sys
from typing import Any, Literal
from uuid import uuid4

from sqlalchemy import func, select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.llm.billing import BillingScope
from app.ai.llm.workspace_resolver import build_generation_provenance, resolve_workspace_llm_adapter
from app.ai.memory.long_term.conflict import detect_conflicting_active_memory
from app.ai.memory.long_term.consolidator import apply_autonomous_memory_write
from app.ai.memory.long_term.dream_induction import (
    AGENT_MD_EXTERNAL_HEADER, AGENT_MD_INTERNAL_HEADER, AGENT_MD_MAX_CHARS, AGENT_MD_MAX_ENTRIES_PER_SECTION,
    AGENT_MD_PATH, build_degraded_dream_drafts, induce_agent_md_default, synthesize_dream_drafts_default,
)
from app.ai.memory.long_term.nli_resolver import find_similar_active_memories_pgvector, normalize_memory_text, resolve_memory_conflict_nli
from app.ai.memory.long_term.taxonomy import SYSTEM_PROTECTED_TYPES, is_expired
from app.ai.telemetry.tracing import emit_event
from app.models import AppSetting, Evidence, Exam, ExamAnswer, ExamQuestion, KnowledgeLink, LearningTask, MemoryItem, StudyMessage, StudySession, Workspace
from app.platform.auth.secret_storage import SecretStorageError, open_setting
from app.platform.runtime.profile import get_profile_defaults
from app.platform.runtime.spend_fuse import is_spend_fuse_tripped

SHANGHAI_TZ = timezone(timedelta(hours=8))
DEFAULT_NIGHTLY_TOKEN_BUDGET, MIN_NIGHTLY_TOKEN_BUDGET, MAX_NIGHTLY_TOKEN_BUDGET = 1_000_000, 10_000, 5_000_000
DEFAULT_IDLE_HOURS = 2.0
DREAM_REPORT_EVENT_KIND, DREAM_BATCH_TOOL_NAME = "memory.dream_report", "dreaming_batch_apply"
EVIDENCE_TABLES_READONLY: tuple[str, ...] = ("exams", "exam_questions", "exam_answers", "evidence", "skill_states", "competency_snapshots")


class _DreamBudgetExceeded(RuntimeError):
    """Raised when nightly token expenditure hits `budget`."""


@dataclass
class DreamBudgetTracker:
    """Tracks nightly LLM token expenditure and triggers immediate cutoff at `budget`."""

    budget: int = DEFAULT_NIGHTLY_TOKEN_BUDGET
    used: int = 0
    exhausted: bool = False

    def can_spend(self) -> bool:
        if self.used >= self.budget:
            self.exhausted = True
            return False
        return True

    def record(self, tokens: int) -> None:
        if tokens > 0:
            self.used += int(tokens)
        if self.used >= self.budget:
            self.exhausted = True


class _BudgetCountingAdapter:
    """Proxy wrapping an LLM adapter to meter token usage into `DreamBudgetTracker`."""

    def __init__(self, inner: Any, tracker: DreamBudgetTracker) -> None:
        self._inner, self._tracker = inner, tracker
        self.active = bool(getattr(inner, "active", False))

    async def _metered(self, method: str, *args: Any, **kwargs: Any) -> Any:
        if not self._tracker.can_spend():
            raise _DreamBudgetExceeded()
        res = await getattr(self._inner, method)(*args, **kwargs)
        usage = getattr(res, "usage", None)
        toks = 1 if getattr(res, "ok", False) else 0
        if isinstance(usage, Mapping):
            tot = usage.get("total_tokens")
            if isinstance(tot, (int, float)) and tot > 0:
                toks = int(tot)
            elif (pt := int(usage.get("prompt_tokens") or 0)) + (ct := int(usage.get("completion_tokens") or 0)) > 0:
                toks = pt + ct
        self._tracker.record(toks)
        return res

    async def complete(self, messages: Sequence[Mapping[str, Any]], **kwargs: Any) -> Any:
        return await self._metered("complete", messages, **kwargs)
    async def complete_structured(self, messages: Sequence[Mapping[str, Any]], schema: type[Any], **kwargs: Any) -> Any:
        return await self._metered("complete_structured", messages, schema, **kwargs)


@dataclass(frozen=True)
class DreamingHooks:
    """Optional domain callbacks injected by `domains/learning` without violating the 4-layer DAG."""

    induce_agent_md: Callable[..., Awaitable[dict[str, Any]]] | None = None
    maintain_delivery_habits: Callable[..., Awaitable[dict[str, Any]]] | None = None
    generate_retest_and_podcast_drafts: Callable[..., Awaitable[dict[str, Any]]] | None = None
    submit_policy_proposal: Callable[..., Awaitable[dict[str, Any]]] | None = None


def shanghai_today_str(now: datetime | None = None) -> str:
    ref = now or datetime.now(timezone.utc)
    return (ref if ref.tzinfo else ref.replace(tzinfo=timezone.utc)).astimezone(SHANGHAI_TZ).date().isoformat()


def _clamp_budget(raw: Any) -> int:
    try: return max(MIN_NIGHTLY_TOKEN_BUDGET, min(MAX_NIGHTLY_TOKEN_BUDGET, int(raw)))
    except (TypeError, ValueError): return DEFAULT_NIGHTLY_TOKEN_BUDGET


def workspace_dreaming_config(workspace: Workspace) -> dict[str, Any]:
    """Resolve `dreaming.enabled`, `nightly_token_budget`, `last_run_date`, and `approval_mode`."""
    defaults = get_profile_defaults()
    prefs = workspace.preferences if isinstance(workspace.preferences, Mapping) else {}
    dream_pref = prefs.get("dreaming") if isinstance(prefs.get("dreaming"), Mapping) else {}
    mem_pref = prefs.get("memory") if isinstance(prefs.get("memory"), Mapping) else {}
    enabled = False  # D1A: automatic Dreaming frozen, including historical opt-ins.
    approval = "auto" if str(mem_pref.get("edit_approval") or "required").strip().lower() == "auto" else "required"
    return {
        "enabled": enabled, "nightly_token_budget": _clamp_budget(dream_pref.get("nightly_token_budget", DEFAULT_NIGHTLY_TOKEN_BUDGET)),
        "last_run_date": str(dream_pref.get("last_run_date") or "").strip() or None,
        "requires_byok": bool(defaults.dreaming_requires_byok), "approval_mode": approval,
    }


async def workspace_has_byok(session: AsyncSession, workspace: Workspace) -> bool:
    """Return True when workspace has configured a private BYOK model key."""
    prefs = workspace.preferences if isinstance(workspace.preferences, Mapping) else {}
    if any(isinstance(prefs.get(b), Mapping) and str(prefs[b].get("api_key") or "").strip() for b in ("byok", "llm")):
        return True
    if isinstance(prefs.get("dreaming"), Mapping) and prefs["dreaming"].get("byok_configured") is True:
        return True
    for key, ctx_key in ((f"ws:{workspace.id}:llm_registry", f"llm:registry:ws:{workspace.id}"), (f"ws:{workspace.id}:llm", f"ws:{workspace.id}:llm")):
        row = await session.scalar(select(AppSetting).where(AppSetting.key == key))
        if row is None or not isinstance(row.value, Mapping):
            continue
        try: opened = open_setting(ctx_key, dict(row.value))
        except SecretStorageError: opened = dict(row.value)
        if (isinstance(opened.get("api_key"), str) and opened["api_key"].strip()) or (
            isinstance(opened.get("providers"), list)
            and any(isinstance(p, Mapping) and isinstance(p.get("api_key"), str) and p["api_key"].strip() for p in opened["providers"])
        ):
            return True
    return False


async def latest_workspace_activity_at(session: AsyncSession, workspace_id: int) -> datetime | None:
    """Return the most recent user/study/exam/memory timestamp for idle detection."""
    q_msg = select(func.max(StudyMessage.created_at)).join(StudySession, StudyMessage.session_id == StudySession.id).where(StudySession.workspace_id == workspace_id)
    stmts = (select(func.max(StudySession.updated_at)).where(StudySession.workspace_id == workspace_id), q_msg, select(func.max(Exam.created_at)).where(Exam.workspace_id == workspace_id), select(func.max(MemoryItem.updated_at)).where(MemoryItem.workspace_id == workspace_id))
    dates = [d if d.tzinfo else d.replace(tzinfo=timezone.utc) for st in stmts if (d := await session.scalar(st)) is not None]
    return max(dates) if dates else None


async def check_dream_eligibility(
    session: AsyncSession, workspace: Workspace, *, force: bool = False, now: datetime | None = None, min_idle_hours: float = DEFAULT_IDLE_HOURS,
) -> tuple[bool, str | None, dict[str, Any]]:
    """Evaluate Demo, enabled, BYOK, spend_fuse, daily idempotency, and `>= 2h` idle gates."""
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    today_sh, cfg = shanghai_today_str(ref_now), workspace_dreaming_config(workspace)
    meta = {"date_shanghai": today_sh, **cfg}
    if bool(getattr(workspace, "is_demo", False)) or workspace.slug == "demo":
        return False, "DEMO_READ_ONLY", meta
    if not cfg["enabled"] and not force:
        return False, "DREAMING_DISABLED", meta
    if cfg["requires_byok"] and not await workspace_has_byok(session, workspace):
        return False, "BYOK_REQUIRED", meta
    if await is_spend_fuse_tripped(session):
        return False, "SPEND_FUSE_TRIPPED", meta
    if not force and cfg["last_run_date"] == today_sh:
        return False, "ALREADY_RAN_TODAY", meta
    if not force:
        last_act = await latest_workspace_activity_at(session, workspace.id)
        if last_act is None or (ref_now - last_act) < timedelta(hours=min_idle_hours):
            return False, "NOT_IDLE_ENOUGH", meta
    return True, None, meta


async def _phase1_consolidate_and_link(
    session: AsyncSession, workspace: Workspace, *, now: datetime, adapter: _BudgetCountingAdapter | None,
    llm_config: Mapping[str, Any] | None, tracker: DreamBudgetTracker,
) -> tuple[list[dict[str, Any]], int, int]:
    """Phase 1: Detect expired short-term items, duplicate pairs, and NLI contradictions."""
    rows = list((await session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == workspace.id, MemoryItem.status == MemoryItem.STATUS_ACTIVE, MemoryItem.freshness == "CURRENT").order_by(MemoryItem.id.desc()))).all())
    proposals, seen_norms, unique_rows, contradictions_linked, consolidated_count = [], {}, [], 0, 0
    for row in rows:
        if row.tier == MemoryItem.TIER_SHORT_TERM and is_expired(row, now=now):
            if row.mtype not in SYSTEM_PROTECTED_TYPES:
                proposals.append({"kind": "memory_maintenance", "action": "expire_memory", "memory_id": row.id, "mtype": row.mtype, "content": row.content[:160], "reason": "short_term_ttl_expired"})
                consolidated_count += 1
            continue
        norm = normalize_memory_text(row.content)
        if norm and (row.mtype, norm) in seen_norms:
            keeper = seen_norms[(row.mtype, norm)]
            if row.mtype not in SYSTEM_PROTECTED_TYPES:
                proposals.append({"kind": "memory_maintenance", "action": "merge_memory", "keep_id": keeper.id, "remove_id": row.id, "mtype": row.mtype, "content": keeper.content[:160], "reason": "duplicate_memory_merge"})
                consolidated_count += 1
        else:
            if norm:
                seen_norms[(row.mtype, norm)] = row
            unique_rows.append(row)

    superseded_old: set[int] = set()
    for idx, newer in enumerate(unique_rows):
        if newer.id in superseded_old or newer.mtype in SYSTEM_PROTECTED_TYPES or not (older_pool := [r for r in unique_rows[idx + 1 :] if r.id not in superseded_old]):
            continue
        hit, is_exact = detect_conflicting_active_memory(older_pool, mtype=newer.mtype, content=newer.content, slot=newer.slot_key)
        target_old: MemoryItem | None = hit if (hit is not None and not is_exact) else None
        if target_old is None and newer.slot_key:
            target_old = next((r for r in older_pool if r.mtype == newer.mtype and r.slot_key == newer.slot_key), None)
        rationale, confidence = "same_slot_or_topic_conflict", 0.85
        nli_used = False
        if adapter is not None and llm_config is not None and tracker.can_spend():
            nli_scope = BillingScope(workspace.id, "dreaming:nli_resolve")
            try:
                if target_old is not None:
                    v = await resolve_memory_conflict_nli({"mtype": newer.mtype, "content": newer.content, "semantic_topic": newer.slot_key or "", "is_correction": True}, [(target_old, 0.8)], adapter=adapter, llm_config=llm_config, billing_scope=nli_scope)  # type: ignore[arg-type]
                    nli_used = str(v.get("mode") or "").startswith("llm_")
                    rationale, confidence = str(v.get("rationale") or rationale), float(v.get("confidence") or 0.85)
                    if v.get("decision") == "NOOP":
                        target_old = None
                elif (older_nb := [(it, s) for it, s in await find_similar_active_memories_pgvector(session, workspace_id=workspace.id, content=newer.content, mtype=newer.mtype, limit=3) if it.id < newer.id and it.id not in superseded_old]):
                    v = await resolve_memory_conflict_nli({"mtype": newer.mtype, "content": newer.content, "semantic_topic": newer.slot_key or ""}, older_nb, adapter=adapter, llm_config=llm_config, billing_scope=nli_scope)  # type: ignore[arg-type]
                    nli_used = str(v.get("mode") or "").startswith("llm_")
                    if v.get("decision") == "SUPERSEDE" and isinstance(v.get("target_memory_id"), int):
                        target_old = next((it for it, _ in older_nb if it.id == v["target_memory_id"]), None)
                        rationale, confidence = str(v.get("rationale") or rationale), float(v.get("confidence") or 0.85)
            except _DreamBudgetExceeded:
                pass
        if target_old is not None and target_old.mtype not in SYSTEM_PROTECTED_TYPES:
            needs_disambig = bool(
                (isinstance(newer.meta, Mapping) and newer.meta.get("requires_disambiguation"))
                or (nli_used and confidence < 0.72)
            )
            superseded_old.add(target_old.id)
            await session.execute(pg_insert(KnowledgeLink).values(
                workspace_id=workspace.id, src_kind="memory", src_id=str(newer.id), dst_kind="memory", dst_id=str(target_old.id),
                relation="contradicts", provenance="dreaming", confidence=float(max(0.0, min(1.0, confidence))), meta={"rationale": rationale[:200], "major_conflict": needs_disambig},
            ).on_conflict_do_nothing(constraint="uq_knowledge_links_edge"))
            contradictions_linked += 1
            proposals.append({"kind": "memory_maintenance", "action": "supersede_memory", "new_id": newer.id, "old_id": target_old.id, "mtype": target_old.mtype, "content": newer.content[:160], "reason": rationale, "major_conflict": needs_disambig})
            consolidated_count += 1
        if tracker.exhausted:
            break
    return proposals, consolidated_count, contradictions_linked


async def _phase2_extract_weak_spots(session: AsyncSession, workspace: Workspace, *, date_shanghai: str) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Phase 2: Read completed exams & negative evidence to build memory + RETEST proposals."""
    weak_spots: list[dict[str, Any]] = [
        {"title": ev.title[:160], "detail": (ev.detail or ev.title)[:240], "skill_id": ev.skill_id, "evidence_id": ev.id, "evidence_ref": ev.short_code, "source_exam_id": None}
        for ev in (await session.scalars(select(Evidence).where(Evidence.workspace_id == workspace.id, Evidence.support < 0).order_by(Evidence.id.desc()).limit(4))).all()
    ]
    if len(weak_spots) < 4:
        for ex in (await session.scalars(select(Exam).where(Exam.workspace_id == workspace.id, Exam.status == Exam.STATUS_COMPLETED).order_by(Exam.id.desc()).limit(3))).all():
            for eq in (await session.scalars(select(ExamQuestion).where(ExamQuestion.exam_id == ex.id).limit(6))).all():
                ans = await session.scalar(select(ExamAnswer).where(ExamAnswer.exam_question_id == eq.id))
                if ans is not None and ans.verdict in ("WRONG", "PARTIAL"):
                    fb = ans.feedback if isinstance(ans.feedback, Mapping) else {}
                    label = str((fb.get("missed_points") or [f"第 {eq.order_no} 题薄弱项"])[0])
                    weak_spots.append({
                        "title": label[:160], "detail": str(fb.get("advice") or label)[:240],
                        "skill_id": getattr(eq.question, "skill_id", None) if getattr(eq, "question", None) else None,
                        "evidence_id": None, "evidence_ref": f"exam:{ex.id}:q{eq.order_no}", "source_exam_id": ex.id,
                    })
                    if len(weak_spots) >= 4:
                        break
            if len(weak_spots) >= 4:
                break

    existing_norms = {normalize_memory_text(c) for c in (await session.scalars(select(MemoryItem.content).where(MemoryItem.workspace_id == workspace.id, MemoryItem.status == MemoryItem.STATUS_ACTIVE))).all()}
    due_dt = (datetime.fromisoformat(date_shanghai).date() + timedelta(days=1)).isoformat()
    proposals, seen_titles = [], set()
    for spot in weak_spots[:3]:
        if (title := spot["title"]) in seen_titles:
            continue
        seen_titles.add(title)
        mem_content = f"薄弱信号：{title} — {spot['detail']}"[:240]
        if normalize_memory_text(mem_content) not in existing_norms:
            proposals.append({"kind": "memory_candidate", "action": "create_memory", "mtype": "KnowledgeGapSignal", "tier": MemoryItem.TIER_LONG_TERM, "content": mem_content, "source": "AI_AUTO", "source_ref": f"dream:{date_shanghai}", "reason": "Dreaming 夜间从评测与证据中提炼的薄弱点"})
        proposals.append({
            "kind": "plan_task", "action": "create_retest_task", "task_kind": LearningTask.KIND_RETEST, "title": f"复测：{title}"[:160],
            "skill_id": spot.get("skill_id"), "why": f"基于 {spot['evidence_ref']} 发现的薄弱点安排明日复测",
            "why_ref": str(spot["evidence_ref"])[:64], "source_exam_id": spot.get("source_exam_id"), "source_evidence_id": spot.get("evidence_id"),
            "due_date": due_dt, "est_minutes": 15,
        })
    return weak_spots, proposals


def _default_retest_and_podcast_drafts(weak_spots: Sequence[Mapping[str, Any]], date_shanghai: str) -> dict[str, Any]:
    return build_degraded_dream_drafts(weak_spots, date_shanghai)


async def _apply_single_proposal(session: AsyncSession, workspace_id: int, prop: Mapping[str, Any]) -> dict[str, Any] | None:
    action, now = str(prop.get("action") or ""), datetime.now(timezone.utc)
    if action in ("expire_memory", "merge_memory", "supersede_memory"):
        old_id = int(prop.get("memory_id") or prop.get("remove_id") or prop.get("old_id"))
        row = await session.scalar(select(MemoryItem).where(MemoryItem.id == old_id, MemoryItem.workspace_id == workspace_id))
        if row is not None and row.mtype not in SYSTEM_PROTECTED_TYPES:
            prev_status = row.status
            row.status = MemoryItem.STATUS_EXPIRED if action == "expire_memory" else MemoryItem.STATUS_SUPERSEDED
            row.freshness = "OUTDATED"
            if action != "expire_memory":
                row.superseded_by = int(prop.get("keep_id") or prop.get("new_id"))
            row.revision += 1
            row.updated_at = now
            await session.flush()
            return {"kind": "delete", "before": {"memory_id": row.id, "prev_status": prev_status, "prev_freshness": "CURRENT"}}
    elif action == "create_memory":
        res = await apply_autonomous_memory_write(
            session, workspace_id, mtype=str(prop.get("mtype") or "KnowledgeGapSignal"), content=str(prop.get("content") or ""),
            tier=str(prop.get("tier") or MemoryItem.TIER_LONG_TERM), source=str(prop.get("source") or "AI_AUTO"),
            source_ref=str(prop.get("source_ref") or "dreaming"), reason=str(prop.get("reason") or "Dreaming proposal"), embed=False,
        )
        if (item := res.get("item")) is not None:
            return {"kind": "create", "before": {"created_id": item.id}}
    elif action == "create_retest_task":
        due_raw = prop.get("due_date")
        due_dt = datetime.fromisoformat(str(due_raw)).date() if due_raw else (datetime.now(SHANGHAI_TZ).date() + timedelta(days=1))
        task = LearningTask(
            workspace_id=workspace_id, skill_id=prop.get("skill_id"), title=str(prop.get("title") or "复测任务")[:160],
            kind=LearningTask.KIND_RETEST, why=str(prop.get("why") or ""), why_ref=str(prop.get("why_ref") or "")[:64] or None,
            source_exam_id=prop.get("source_exam_id"), source_evidence_id=prop.get("source_evidence_id"),
            due_date=due_dt, est_minutes=int(prop.get("est_minutes") or 15), status=LearningTask.STATUS_PENDING,
        )
        session.add(task)
        await session.flush()
        return {"kind": "retest_task", "task_id": task.id}
    return None


async def _apply_batch_and_audit(
    session: AsyncSession, ctx: Any, proposals: Sequence[Mapping[str, Any]], *, risk_tier: str, summary: str, target_ref: str, run_id: Any,
) -> tuple[int, int]:
    from app.ai.harness.tools.generic.errors import write_config_audit_log

    steps = [s for p in proposals if isinstance(p, Mapping) and (s := await _apply_single_proposal(session, ctx.workspace_id, p)) is not None]
    mem_steps = [s for s in steps if s["kind"] in ("create", "delete")]
    audit = await write_config_audit_log(
        session, ctx=ctx, domain="learning", action="memory.import_diff", summary=summary, risk_tier=risk_tier, target_ref=target_ref,
        before={"_undo_kind": "resource_op", "_resource_kind": "memory", "_undo_op": "import_diff", "before": {"steps": mem_steps}},
        after={"applied_count": len(steps), "run_id": run_id}, undo_supported=bool(mem_steps) or risk_tier == "T1",
    )
    return audit.id, len(steps)


async def _commit_dreaming_batch_proposal(session: AsyncSession, inv: Any, _committed_at: Any) -> dict[str, Any]:
    from app.ai.harness.tools.registry import AgentToolContext

    args = dict(getattr(inv, "arguments_json", None) or {})
    ws_id, proposals = int(inv.workspace_id), list(args.get("proposals") or [])
    ctx = AgentToolContext(workspace_id=ws_id, session_id=inv.session_id, message_id=inv.message_id)
    audit_id, count = await _apply_batch_and_audit(
        session, ctx, proposals, risk_tier="T2", summary=f"批准 Dreaming 批量提案（应用 {len(proposals)} 项）", target_ref=f"dreaming:batch:{ws_id}", run_id=args.get("run_id"),
    )
    return {"ok": True, "audit_id": audit_id, "applied_count": count, "client_effects": [{"type": "refresh_context"}]}


_DREAM_HITL_REGISTERED = False


def ensure_dreaming_hitl_committer(*, allow_import: bool = True) -> None:
    """Register `dreaming_batch_apply` HITL committer cleanly inside the `ai` layer."""
    global _DREAM_HITL_REGISTERED
    if _DREAM_HITL_REGISTERED:
        return
    hitl_mod = sys.modules.get("app.ai.harness.tools.hitl")
    if hitl_mod is None and not allow_import:
        return
    if hitl_mod is not None and not hasattr(hitl_mod, "register_hitl_committer"):
        return
    from app.ai.harness.tools.hitl import register_hitl_committer

    register_hitl_committer(DREAM_BATCH_TOOL_NAME, _commit_dreaming_batch_proposal)
    _DREAM_HITL_REGISTERED = True


ensure_dreaming_hitl_committer(allow_import=False)


def _dream_dynamic_risk(runtime: RuntimeCapabilities, _payload: Any = None) -> Literal["T1", "T2"]:
    return "T2" if str((runtime.settings_values or {}).get("memory.edit_approval") or "required").strip().lower() == "required" else "T1"


async def _enforce_dream_policy(
    session: AsyncSession, workspace: Workspace, *, proposals: list[dict[str, Any]], approval_mode: str,
    date_shanghai: str, run_id: str, is_owner: bool, account_id: int | None,
) -> dict[str, Any]:
    if not proposals:
        return {"approval_mode": approval_mode, "tool_invocation_id": None, "tool_proposal": None, "audit_ids": []}
    from app.ai.harness.tools.generic.errors import persist_policy_proposal
    from app.ai.harness.tools.registry import AgentToolContext

    major_conflicts = [p for p in proposals if p.get("major_conflict")]
    routine_proposals = [p for p in proposals if not p.get("major_conflict")]
    ctx = AgentToolContext(workspace_id=workspace.id, is_owner=is_owner, account_id=account_id, channel="web")

    if approval_mode == "auto" and major_conflicts:
        audit_ids: list[int] = []
        if routine_proposals:
            aid, _ = await _apply_batch_and_audit(
                session, ctx, routine_proposals, risk_tier="T1",
                summary=f"Dreaming 静默应用 {len(routine_proposals)} 项常规记忆与复测任务",
                target_ref=f"dreaming:auto:{workspace.id}", run_id=run_id,
            )
            audit_ids.append(aid)
        principal = PolicyPrincipal(is_owner=is_owner, is_demo=bool(getattr(workspace, "is_demo", False) or workspace.slug == "demo"), channel="web", account_id=account_id, workspace_id=workspace.id)
        runtime = RuntimeCapabilities(spend_fuse_tripped=await is_spend_fuse_tripped(session), settings_values={"memory.edit_approval": "required"})
        decision = PolicyEngine().decide(principal, runtime, None, PolicyTarget(name="dreaming.batch_commit", risk=_dream_dynamic_risk, undo_supported=True, ui_navigate="/library/memory"), payload={"count": len(major_conflicts)})
        diffs = [{"label": str(p.get("mtype") or "fact_conflict"), "before": "现行事实冲突", "after": str(p.get("content") or p.get("reason") or "")[:120]} for p in major_conflicts[:8]]
        res = await persist_policy_proposal(
            session, ctx=ctx, tool_name=DREAM_BATCH_TOOL_NAME, decision=decision,
            title=f"需人工确认的重大事实冲突（{len(major_conflicts)} 项）",
            summary="常规去重与衰减已静默完成；以下核心事实存在语义冲突，请确认保留哪一版本。",
            arguments={"workspace_id": workspace.id, "date_shanghai": date_shanghai, "run_id": run_id, "proposals": major_conflicts}, diff_fields=diffs,
        )
        return {"approval_mode": "auto", "tool_invocation_id": res.get("invocation_id"), "tool_proposal": res.get("_ui_proposal_block"), "audit_ids": audit_ids}

    principal = PolicyPrincipal(is_owner=is_owner, is_demo=bool(getattr(workspace, "is_demo", False) or workspace.slug == "demo"), channel="web", account_id=account_id, workspace_id=workspace.id)
    runtime = RuntimeCapabilities(spend_fuse_tripped=await is_spend_fuse_tripped(session), settings_values={"memory.edit_approval": approval_mode})
    decision = PolicyEngine().decide(principal, runtime, None, PolicyTarget(name="dreaming.batch_commit", risk=_dream_dynamic_risk, undo_supported=True, ui_navigate="/library/memory"), payload={"count": len(proposals)})
    if decision.kind == "deny":
        return {"approval_mode": approval_mode, "tool_invocation_id": None, "tool_proposal": None, "audit_ids": [], "denied_reason": decision.reason_code}
    if decision.kind in ("hitl", "confirm_phrase"):
        diffs = [{"label": str(p.get("mtype") or p.get("task_kind") or p.get("action") or "item"), "before": "—", "after": str(p.get("content") or p.get("title") or p.get("reason") or "")[:120]} for p in proposals[:8]]
        res = await persist_policy_proposal(
            session, ctx=ctx, tool_name=DREAM_BATCH_TOOL_NAME, decision=decision, title=f"确认昨夜 Dreaming 批量提案（{len(proposals)} 项）",
            summary=f"包含 {sum(1 for p in proposals if p.get('kind') != 'plan_task')} 项记忆整理与 {sum(1 for p in proposals if p.get('kind') == 'plan_task')} 项 RETEST 复测安排",
            arguments={"workspace_id": workspace.id, "date_shanghai": date_shanghai, "run_id": run_id, "proposals": proposals}, diff_fields=diffs,
        )
        return {"approval_mode": "required", "tool_invocation_id": res.get("invocation_id"), "tool_proposal": res.get("_ui_proposal_block"), "audit_ids": []}
    audit_id, _ = await _apply_batch_and_audit(
        session, ctx, proposals, risk_tier="T1", summary=f"Dreaming T1 自动应用 {len(proposals)} 项记忆与复测任务", target_ref=f"dreaming:auto:{workspace.id}", run_id=run_id,
    )
    return {"approval_mode": "auto", "tool_invocation_id": None, "tool_proposal": None, "audit_ids": [audit_id]}


async def _run_budgeted(coro: Awaitable[dict[str, Any]], tracker: DreamBudgetTracker, fallback: dict[str, Any]) -> dict[str, Any]:
    try:
        return await coro
    except _DreamBudgetExceeded:
        tracker.exhausted = True
        return fallback


async def run_workspace_dream(
    session: AsyncSession, workspace: Workspace, *, force: bool = False, now: datetime | None = None,
    hooks: DreamingHooks | None = None, llm_adapter: Any = None, llm_config: Mapping[str, Any] | None = None,
    is_owner: bool = True, account_id: int | None = None,
) -> dict[str, Any]:
    """Execute the 5-phase nightly Memory Dreaming pipeline for a workspace."""
    ensure_dreaming_hitl_committer()
    ref_now = now or datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    eligible_flag, skip_reason, meta = await check_dream_eligibility(session, workspace, force=force, now=ref_now)
    date_shanghai, budget, approval_mode = meta["date_shanghai"], int(meta["nightly_token_budget"]), str(meta["approval_mode"])
    resolved_llm = await resolve_workspace_llm_adapter(
        session, workspace.id, llm_adapter=llm_adapter, llm_config=llm_config
    )
    eff_adapter = resolved_llm.adapter if resolved_llm.active else None
    eff_cfg = resolved_llm.cfg if resolved_llm.active else llm_config
    degraded_prov = build_generation_provenance(
        active=False, degraded_reason=resolved_llm.degraded_reason or "NO_ACTIVE_LLM_CREDENTIALS"
    )
    base = {
        "workspace_id": workspace.id, "date_shanghai": date_shanghai, "tokens_used": 0, "nightly_token_budget": budget,
        "budget_exhausted": False, "consolidated_count": 0, "contradictions_linked": 0, "agent_md_updated": False,
        "agent_md_audit_id": None, "agent_md_summary": "", "delivery_habits_updated": 0, "proposed_items": [],
        "pregenerated_retest_drafts": [], "pregenerated_podcast_script": None, "dream_summary": "",
        "approval_mode": approval_mode, "requires_user_confirmation": False, "confirmation_reasons": [],
        "tool_invocation_id": None, "tool_proposal": None, "audit_ids": [], **degraded_prov,
    }
    if not eligible_flag:
        return {**base, "run_id": f"dream-skip-{workspace.id}-{date_shanghai}", "status": "skipped", "reason_code": skip_reason}

    run_id, tracker, active_hooks = f"dream-{workspace.id}-{date_shanghai}-{uuid4().hex[:8]}", DreamBudgetTracker(budget=budget), hooks or DreamingHooks()
    counted_adapter = _BudgetCountingAdapter(eff_adapter, tracker) if eff_adapter is not None else None
    p1_props, consolidated_count, contradictions_linked = await _phase1_consolidate_and_link(session, workspace, now=ref_now, adapter=counted_adapter, llm_config=eff_cfg, tracker=tracker)
    weak_spots, p2_props = await _phase2_extract_weak_spots(session, workspace, date_shanghai=date_shanghai)

    kw = {"comprehension_signals": (), "llm_adapter": counted_adapter, "llm_config": eff_cfg, "budget_tracker": tracker}
    agent_md_res = await _run_budgeted((active_hooks.induce_agent_md or induce_agent_md_default)(session, workspace, **kw), tracker, {"updated": False, "audit_id": None, "summary": ""}) if tracker.can_spend() else {"updated": False, "audit_id": None, "summary": ""}
    habits_res = await _run_budgeted(active_hooks.maintain_delivery_habits(session, workspace, observations=(), llm_adapter=counted_adapter, llm_config=eff_cfg, budget_tracker=tracker), tracker, {"updated_count": 0}) if (tracker.can_spend() and active_hooks.maintain_delivery_habits) else {"updated_count": 0}
    drafts_fb = _default_retest_and_podcast_drafts(weak_spots, date_shanghai)
    draft_fn = active_hooks.generate_retest_and_podcast_drafts or synthesize_dream_drafts_default
    drafts_res = await _run_budgeted(draft_fn(session, workspace, weak_spots=weak_spots, date_shanghai=date_shanghai, llm_adapter=counted_adapter, llm_config=eff_cfg, budget_tracker=tracker), tracker, drafts_fb) if tracker.can_spend() else drafts_fb
    proposed_items = [*p1_props, *p2_props]
    policy_res = await active_hooks.submit_policy_proposal(session, workspace, proposals=proposed_items, approval_mode=approval_mode, date_shanghai=date_shanghai, run_id=run_id) if active_hooks.submit_policy_proposal else await _enforce_dream_policy(session, workspace, proposals=proposed_items, approval_mode=approval_mode, date_shanghai=date_shanghai, run_id=run_id, is_owner=is_owner, account_id=account_id)

    confirm_reasons: list[str] = []
    if bool(agent_md_res.get("updated")) and bool(agent_md_res.get("core_style_shift", True)):
        confirm_reasons.append("agent_md_core_style_changed")
    if any(p.get("major_conflict") for p in proposed_items):
        confirm_reasons.append("major_factual_conflict")
    if policy_res.get("tool_invocation_id") is not None and not confirm_reasons:
        confirm_reasons.append("policy_approval_required")

    draft_status = drafts_res.get("draft_status")
    no_generation = "NO_DRAFT_EVIDENCE" if draft_status == "no_evidence" else "LLM_UPSTREAM_UNAVAILABLE"
    final_prov = build_generation_provenance(
        active=bool(resolved_llm.active and tracker.used > 0),
        tokens_used=tracker.used,
        model_id=resolved_llm.model_id,
        degraded_reason=no_generation if (resolved_llm.active and tracker.used == 0) else resolved_llm.degraded_reason,
    )
    report = {
        **base, **final_prov, "run_id": run_id, "status": "completed", "tokens_used": tracker.used if final_prov["generation_mode"] == "llm" else 0,
        "budget_exhausted": tracker.exhausted,
        "consolidated_count": consolidated_count, "contradictions_linked": contradictions_linked,
        "agent_md_updated": bool(agent_md_res.get("updated")), "agent_md_audit_id": agent_md_res.get("audit_id"),
        "agent_md_summary": str(agent_md_res.get("summary") or ""), "delivery_habits_updated": int(habits_res.get("updated_count") or 0),
        "proposed_items": proposed_items, "pregenerated_retest_drafts": list(drafts_res.get("retest_drafts") or []),
        "draft_status": draft_status, "pregenerated_podcast_script": drafts_res.get("podcast_script"),
        "dream_summary": str(drafts_res.get("dream_summary") or ""),
        "approval_mode": policy_res.get("approval_mode", approval_mode),
        "requires_user_confirmation": bool(confirm_reasons or policy_res.get("tool_invocation_id") is not None),
        "confirmation_reasons": confirm_reasons,
        "tool_invocation_id": policy_res.get("tool_invocation_id"), "tool_proposal": policy_res.get("tool_proposal"),
        "audit_ids": list(policy_res.get("audit_ids") or []), "created_at": ref_now.isoformat(),
    }
    await emit_event(session, workspace.id, DREAM_REPORT_EVENT_KIND, report, "workspace", workspace.id)
    prefs = dict(workspace.preferences or {})
    prefs["dreaming"] = {**dict(prefs.get("dreaming") or {}), "last_run_date": date_shanghai, "last_run_id": run_id, "last_run_at": ref_now.isoformat(), "latest_report": report}
    workspace.preferences = prefs
    await session.flush()
    return report


__all__ = [
    "AGENT_MD_EXTERNAL_HEADER", "AGENT_MD_INTERNAL_HEADER", "AGENT_MD_MAX_CHARS", "AGENT_MD_MAX_ENTRIES_PER_SECTION",
    "AGENT_MD_PATH", "DEFAULT_IDLE_HOURS", "DEFAULT_NIGHTLY_TOKEN_BUDGET", "DREAM_BATCH_TOOL_NAME",
    "DREAM_REPORT_EVENT_KIND", "DreamBudgetTracker", "DreamingHooks", "EVIDENCE_TABLES_READONLY",
    "MAX_NIGHTLY_TOKEN_BUDGET", "MIN_NIGHTLY_TOKEN_BUDGET", "SHANGHAI_TZ", "check_dream_eligibility",
    "ensure_dreaming_hitl_committer", "induce_agent_md_default", "latest_workspace_activity_at",
    "run_workspace_dream", "shanghai_today_str", "workspace_dreaming_config", "workspace_has_byok",
]
