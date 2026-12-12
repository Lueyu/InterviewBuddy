"""Elastic 30-Min Voice Mock workflow, calibration grading, Battle Report & RETEST batch HITL (M2)."""
from __future__ import annotations
from app.platform.runtime.product_boundary import require_new_pack

from collections.abc import Mapping
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.eval.rubric_judge import judge_frozen_answer
from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.harness.workflow.mock_graph import advance_voice_mock_director, extract_voice_mock_signal
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.ai.packs import load_pack_dir, resolve_pack_id_for_workspace, resolve_packs_root
from app.domains.assessment.competency import recompute_skill_states
from app.domains.assessment.jobs import apply_result
from app.domains.assessment.versions import digest, question_snapshot, save_revision
from app.domains.assessment.worker.evaluator import rule_result
from app.domains.bank.taxonomy import ensure_workspace_skills
from app.models import Evidence, Exam, ExamAnswer, ExamQuestion, JdSource, LearningTask, PrivateModelCall, ProjectCard, Question, StudySession, Workspace
from app.platform.runtime.profile import get_profile_defaults

LOCAL_TZ = timezone(timedelta(hours=8))
ASR_COST_PER_MIN_CNY, TTS_COST_PER_1K_CHARS_CNY, NANO_CNY = 0.015, 0.02, 1_000_000_000
DEFAULT_VOICE_DAILY_MOCK_LIMIT = 2


class VoiceMockActionArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    session_id: int | None = None
    duration_minutes: int | None = None
    pressure: Literal["gentle", "normal", "realistic"] = "normal"
    fast_8q: bool = False
    calibration_question_count: int | None = None
    transcript: str = ""
    raw_transcript: str = ""
    corrections: list[dict[str, Any]] = Field(default_factory=list)
    elapsed_seconds: float = 0.0
    asr_seconds: float = 0.0
    tts_chars: int = 0
    confirmations: list[dict[str, Any]] = Field(default_factory=list)


def _ctx_ws_id(ctx: Any) -> int: return int(getattr(ctx, "workspace_id"))

def _tool_ctx(ctx: Any, ws_id: int, sid: int | None = None, pack_id: str | None = None):
    from app.ai.harness.tools.registry import AgentToolContext
    return AgentToolContext(
        workspace_id=ws_id, session_id=sid, is_owner=bool(getattr(ctx, "is_owner", False)),
        channel=getattr(ctx, "channel", "web") or "web", is_demo=bool(getattr(ctx, "is_demo", False)),
        pack_id=pack_id or getattr(ctx, "pack_id", None), account_tier=getattr(ctx, "account_tier", "standard"),
    )

async def _resolve_llm_cfg_for_ws(session: AsyncSession, ws_id: int) -> dict[str, Any]:
    try:
        from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner
        return await resolve_effective_llm_config(ws_id, is_owner=await resolve_workspace_is_owner(session, ws_id), session=session)
    except Exception:
        return {}

async def _workspace_has_byok(session: AsyncSession, ws: Workspace) -> bool:
    try:
        cfg = await resolve_effective_llm_config(ws.id, is_owner=True, session=session)
        return str((cfg or {}).get("source") or "") == "byok" and bool(str((cfg or {}).get("api_key") or "").strip())
    except Exception: return False

def _load_pack_spec(pack_id: str):
    try:
        from app.ai.harness.registry import get_harness_registry
        loaded = get_harness_registry().packs.get_loaded(pack_id)
        if loaded is not None: return loaded
    except Exception: pass
    pdir = resolve_packs_root() / pack_id
    return load_pack_dir(pdir if pdir.is_dir() else resolve_packs_root() / "ai-engineering")


def _default_blueprint(loaded_pack: Any) -> dict[str, Any]:
    manifest = getattr(loaded_pack, "manifest", None)
    bp = getattr(getattr(manifest, "twin_coaching", None), "voice_mock_blueprint", None) or getattr(manifest, "voice_mock_blueprint", None)
    if bp is not None:
        return bp.model_dump(mode="json")
    return {
        "duration_options_minutes": [15, 30, 45], "default_duration_minutes": 30,
        "min_questions": 8, "per_question_probe_safety_cap": 6, "safety_max_turns": 30,
        "calibration_question_count": 2, "supports_inline_exhibit": False,
        "agenda_blocks": [
            {"id": "project_deep_dive", "title_zh": "核心项目深挖", "target_minutes": 12},
            {"id": "jd_calibration", "title_zh": "JD 能力标尺题", "target_minutes": 11},
            {"id": "tradeoff_failure", "title_zh": "权衡与故障边界", "target_minutes": 7},
        ],
    }


def _pack_habits(loaded_pack: Any) -> list[dict[str, Any]]:
    return [h.model_dump(mode="json") for h in (getattr(getattr(loaded_pack, "delivery_habits", None), "habits", None) or [])]
def _as_json_obj(val: Any) -> dict[str, Any]: return val.model_dump(mode="json") if hasattr(val, "model_dump") else dict(val)

async def _count_today_voice_mocks(session: AsyncSession, ws_id: int) -> int:
    today_cn = datetime.now(LOCAL_TZ).date()
    start_utc = datetime(today_cn.year, today_cn.month, today_cn.day, tzinfo=LOCAL_TZ).astimezone(timezone.utc)
    return len((await session.scalars(select(Exam).where(
        Exam.workspace_id == ws_id, Exam.kind == Exam.KIND_VOICE_MOCK,
        Exam.created_at >= start_utc, Exam.created_at < start_utc + timedelta(days=1),
    ))).all())


async def _select_calibration_questions(
    session: AsyncSession, ws: Workspace, loaded_pack: Any, count: int, pack_id: str,
) -> list[Question]:
    if count <= 0:
        return []
    ws_skills = await ensure_workspace_skills(session, ws)
    skill_by_key = {row.skill.key: row.skill for row in ws_skills if row.skill}
    default_skill = ws_skills[0].skill if ws_skills else None
    require_exhibit = pack_id == "management-consulting"

    existing = (await session.scalars(
        select(Question).where((Question.workspace_id == ws.id) | (Question.workspace_id.is_(None)))
        .order_by(Question.workspace_id.desc().nullslast(), Question.id.asc())
    )).all()
    selected: list[Question] = []
    seen_ids: set[int] = set()
    for q in existing:
        if q.qtype != "open":
            continue
        meta = q.generation_meta or {}
        if require_exhibit and not (meta.get("exhibit") and meta.get("answer_key")):
            continue
        if q.skill_id and (not skill_by_key or q.skill_id in {s.id for s in skill_by_key.values()}):
            selected.append(q)
            seen_ids.add(q.id)
            if len(selected) >= count:
                return selected

    for sq_idx, sq in enumerate(getattr(getattr(loaded_pack, "starter_bank", None), "questions", None) or [], 1):
        if len(selected) >= count:
            break
        if sq.qtype != "open" or (require_exhibit and not (sq.exhibit and sq.answer_key)):
            continue
        sq_id = sq.short_code or sq.id or f"Q{sq_idx}"
        code = f"{sq_id}-W{ws.id}"
        dup = await session.scalar(select(Question).where(Question.short_code == code))
        if dup is not None:
            if dup.id not in seen_ids:
                selected.append(dup); seen_ids.add(dup.id)
            continue
        sk = skill_by_key.get(sq.skill_key or "") or default_skill
        gen_meta: dict[str, Any] = {"starter_id": sq_id, "pack_id": pack_id}
        if sq.exhibit is not None:
            gen_meta["exhibit"] = _as_json_obj(sq.exhibit)
        if sq.answer_key is not None:
            gen_meta["answer_key"] = _as_json_obj(sq.answer_key)
        raw_pts = getattr(sq, "rubric_points", None) or []
        rubric = sq.rubric if isinstance(sq.rubric, dict) else {
            "points": [_as_json_obj(pt) if isinstance(pt, dict) or hasattr(pt, "model_dump") else {"title": str(pt), "detail": str(pt)} for pt in raw_pts]
            or [{"title": kp, "detail": kp} for kp in (sq.key_points or ["核心拆解与量化验证"])]
        }
        q_row = Question(
            short_code=code, workspace_id=ws.id, title=sq.title, qtype="open",
            topic=str(getattr(sq, "topic", None) or sq.skill_key or "case"),
            skill_id=sk.id if sk else None, difficulty=sq.difficulty,
            rubric=rubric, answer_html=str(getattr(sq, "answer_html", None) or getattr(sq, "reference_answer", None) or ""),
            generation_meta=gen_meta, tags=list(sq.tags or []),
        )
        session.add(q_row); await session.flush()
        selected.append(q_row); seen_ids.add(q_row.id)
    return selected[:count]

def _cal_item(eq: ExamQuestion, block_id: str) -> dict[str, Any]:
    return {
        "id": f"cal-{eq.order_no}", "block_id": block_id,
        "title": eq.question.title if eq.question else f"标尺题 {eq.order_no}",
        "is_calibration": True, "exam_question_id": eq.id, "order_no": eq.order_no,
        "assisted": False, "exhibit": (eq.creation_snapshot or {}).get("exhibit"),
    }

def _current_exhibit(vm_state: Mapping[str, Any], eqs: list[ExamQuestion] | None = None) -> dict[str, Any] | None:
    agenda, idx = vm_state.get("agenda_items") or [], int(vm_state.get("current_question_index") or 0)
    if 0 <= idx < len(agenda) and isinstance(agenda[idx], dict) and agenda[idx].get("exhibit"):
        return agenda[idx]["exhibit"]
    for item in agenda:
        if isinstance(item, dict) and item.get("exhibit"):
            return item["exhibit"]
    return next(((eq.creation_snapshot or {}).get("exhibit") for eq in (eqs or []) if (eq.creation_snapshot or {}).get("exhibit")), None)

def _build_agenda_items(blueprint: dict[str, Any], cal_eqs: list[ExamQuestion], cards: list[ProjectCard], fast_8q: bool) -> list[dict[str, Any]]:
    blocks, items, cal_idx = list(blueprint.get("agenda_blocks") or []), [], 0
    for b in blocks:
        bid = str(b.get("id") or "general")
        if ("calibration" in bid or "exhibit" in bid or "case" in bid) and cal_idx < len(cal_eqs):
            while cal_idx < len(cal_eqs):
                items.append(_cal_item(cal_eqs[cal_idx], bid)); cal_idx += 1
        else:
            p_hint = cards[0].repo_name if cards and bid == "project_deep_dive" else b.get("title_zh", bid)
            items.append({"id": f"open-{bid}", "block_id": bid, "title": f"{b.get('title_zh', bid)}（{p_hint}）", "is_calibration": False, "assisted": False})
    while cal_idx < len(cal_eqs):
        items.append(_cal_item(cal_eqs[cal_idx], str(blocks[0]["id"]) if blocks else "jd_calibration")); cal_idx += 1
    if fast_8q and len(items) < 4:
        items.append({"id": "open-fast-tradeoff", "block_id": "tradeoff_failure", "title": "系统权衡与边界快速验证", "is_calibration": False, "assisted": False})
    return items


async def _save_eq_revision(session: AsyncSession, eq: ExamQuestion, text: str):
    expected_rev = eq.answer.revision if eq.answer is not None and eq.answer.revision else None
    return await save_revision(
        session, eq, SimpleNamespace(choice_index=None, text_answer=text, transcript=text, structured_answer=None, expected_revision=expected_rev)
    )


async def _resolve_session_and_exam(session: AsyncSession, ws_id: int, sid: int | None) -> tuple[StudySession, Exam]:
    if not sid: raise ValueError("session_id is required")
    sess_row = await session.get(StudySession, int(sid))
    if sess_row is None or sess_row.workspace_id != ws_id: raise ValueError("Voice mock session not found")
    exam_row = await session.get(Exam, int(((sess_row.context or {}).get("voice_mock") or {}).get("exam_id") or 0))
    if exam_row is None or exam_row.workspace_id != ws_id: raise ValueError("Linked voice mock exam not found")
    return sess_row, exam_row


async def _score_calibration_exam(
    session: AsyncSession, ws: Workspace, exam_row: Exam, vm_state: dict[str, Any], confirmations: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    now = datetime.now(timezone.utc)
    conf_by_no = {int(c.get("order_no")): c for c in confirmations if c.get("order_no") is not None}
    assisted_nos = {int(x) for x in (vm_state.get("assisted_order_nos") or [])}
    cal_answers = vm_state.get("cal_answers") or {}
    llm_cfg = await _resolve_llm_cfg_for_ws(session, ws.id)

    adapter, eqs = AgentAdapter(), list(exam_row.questions or [])
    total_pts, gained_pts, unassisted_count, cal_results = 0.0, 0.0, 0, []
    exam_row.status = Exam.STATUS_TRANSCRIPT_CONFIRMED
    await session.flush()

    for eq in eqs:
        q = eq.question
        saved, conf = cal_answers.get(str(eq.order_no)) or {}, conf_by_no.get(eq.order_no, {})
        raw_txt = str(saved.get("raw_transcript") or (eq.answer.transcript if eq.answer else "") or "")
        final_txt = str(conf.get("transcript") if conf.get("transcript") is not None else (saved.get("transcript") or raw_txt)).strip()
        is_major = bool(conf.get("is_major_edit")) or (bool(conf.get("edit_reason")) and bool(raw_txt.strip()) and final_txt != raw_txt.strip())
        was_stuck = eq.order_no in assisted_nos
        assisted = was_stuck or is_major
        assistance = ({"used": True, "hint_used": was_stuck, "ai_declared": is_major, "kind": "stuck_button" if was_stuck else "major_edit", "edit_reason": str(conf.get("edit_reason") or "")} if assisted else {})
        if not assisted:
            unassisted_count += 1
        rev = await _save_eq_revision(session, eq, final_txt)
        snap = dict(eq.creation_snapshot or {})
        if not isinstance(snap.get("rubric"), dict) or not snap.get("question_version"):
            assert q is not None
            await session.refresh(q, ["skill"])
            snap = {**question_snapshot(q, private_library_practice=True), **snap}
        qtype = str(snap.get("qtype") or (q.qtype if q else "open"))
        q_title = str(snap.get("title") or (q.title if q else f"Q{eq.order_no}"))
        q_skill_id = snap.get("skill_id") if snap.get("skill_id") is not None else (q.skill_id if q else None)
        q_skill = str(snap.get("skill_name") or (q.topic if q else ""))
        canon_qid = snap.get("canonical_question_id") or (q.canonical_question_id if q else None) or eq.question_id
        eq.frozen_snapshot = {
            **snap, "submitted_answer": {"text_answer": final_txt, "transcript": final_txt},
            "answer_revision_id": rev.id, "answer_revision": rev.revision, "answer_hash": digest(final_txt),
            "assessment_mode": "OFFICIAL", "assistance": assistance,
            "independence": {"eligible_for_independent_verification": not assisted, "canonical_question_id": canon_qid},
        }
        if not final_txt:
            res = {"points": 0.0, "max_points": float(snap["rubric"].get("max_points", 5.0)), "verdict": "WRONG", "judge_version": "rule-v2", "validation_status": "VALID", "calibration_status": "CALIBRATED", "hit": [], "missing": [c["title"] for c in snap["rubric"].get("criteria", [])], "reasoning": "本题未录得有效作答文本。"}
        elif qtype in ("mcq", "single_choice", "multi_choice", "fill_blank", "spot_bug"):
            res = rule_result({**snap, "submitted_answer": {"text_answer": final_txt}})
        else:
            res = await judge_frozen_answer(
                adapter, question_id=eq.question_id or (q.id if q else 0), answer_revision_id=rev.id, title=q_title,
                skill_name=q_skill, rubric=snap["rubric"], text=final_txt, llm_config=llm_cfg,
                session=session, billing_scope=BillingScope(ws.id, f"voice_mock:{exam_row.id}:q{eq.order_no}"),
                question_version=snap.get("question_version"),
            )
        if eq.answer is None:
            eq.answer = ExamAnswer(exam_question_id=eq.id, text_answer=final_txt, transcript=final_txt); session.add(eq.answer); await session.flush()
        apply_result(eq.answer, res)
        pts, mx, verdict = float(res.get("points") or 0.0), float(res.get("max_points") or 5.0), str(res.get("verdict") or "PARTIAL")
        total_pts += mx; gained_pts += pts
        support = {"CORRECT": 0.6, "PARTIAL": 0.15, "WRONG": -0.4}.get(verdict, 0.0)
        grade = "VERIFIED" if verdict == "CORRECT" else ("MEDIUM" if verdict == "PARTIAL" else "LOW")
        if res.get("judge_version") in ("judge-v2", "rule-v2") and (eq.answer.feedback or {}).get("calibration_status") not in ("CALIBRATED", "HUMAN_CALIBRATED"):
            grade, support = "OBSERVED_UNCALIBRATED", 0.0
        session.add(Evidence(
            short_code=f"EV-X{exam_row.id}-{eq.order_no}", workspace_id=ws.id, skill_id=q_skill_id, kind="EXAM_ANSWER",
            title=f"{exam_row.title} Q{eq.order_no}: {q_title[:50]}", detail=f"判定 {verdict}, 得分 {pts}/{mx}",
            grade=grade, support=support, source_ref=f"exam:{exam_row.id}#q{eq.order_no}", occurred_at=now,
            meta={
                "assessed": True, "exam_id": exam_row.id, "exam_question_id": eq.id, "question_id": eq.question_id,
                "canonical_question_id": canon_qid, "score": pts, "max_points": mx,
                "judge_version": res.get("judge_version", "judge-v2"), "qtype": qtype, "missed_criteria": res.get("missing") or [],
                "answer_excerpt": final_txt[:500], "reasoning": res.get("reasoning", ""), "answer_revision_id": rev.id,
                "question_version": snap.get("question_version"), "rubric_version": snap["rubric"].get("rubric_version", "v2"),
                "calibration_status": res.get("calibration_status", "CALIBRATED"), "validation_status": res.get("validation_status", "VALID"),
                "assessment_mode": "OFFICIAL", "independent": not assisted, "assistance": assistance,
            },
        ))
        cal_results.append({"order_no": eq.order_no, "question_id": eq.question_id, "skill_id": q_skill_id, "title": q_title, "assisted": assisted, "score": pts, "max_points": mx, "verdict": verdict, "missed": list(res.get("missing") or []), "reasoning": res.get("reasoning", "")})
    exam_row.total_points, exam_row.gained_points, exam_row.score, exam_row.status, exam_row.completed_at = total_pts, gained_pts, (round((gained_pts / total_pts) * 100.0, 1) if total_pts > 0 else None), Exam.STATUS_COMPLETED, now
    await session.flush()
    if unassisted_count > 0: await recompute_skill_states(session, ws.id)
    return cal_results, unassisted_count

async def build_voice_mock_battle_report(session: AsyncSession, ws: Workspace, sess_row: StudySession, exam_row: Exam, cal_results: list[dict[str, Any]] | None = None) -> dict[str, Any]:
    vm = (sess_row.context or {}).get("voice_mock") or {}
    cal_list = cal_results if cal_results is not None else vm.get("calibration_results") or []
    started_at = exam_row.created_at or (datetime.now(timezone.utc) - timedelta(hours=1))
    nano_sum = await session.scalar(select(func.coalesce(func.sum(PrivateModelCall.charged_nano_cny), 0)).where(PrivateModelCall.workspace_id == ws.id, PrivateModelCall.created_at >= started_at))
    llm_cny, asr_sec, tts_chars = round(float(nano_sum or 0) / NANO_CNY, 4), float(vm.get("asr_seconds") or 0.0), int(vm.get("tts_chars") or 0)
    asr_cny, tts_cny = round((asr_sec / 60.0) * ASR_COST_PER_MIN_CNY, 4), round((tts_chars / 1000.0) * TTS_COST_PER_1K_CHARS_CNY, 4)
    cards = (await session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == ws.id).limit(2))).all()
    anchor = cards[0].summary if cards else "结合具体延迟/成本量化指标先给结论，再展开方案取舍。"
    scripts_90s = [
        {"title": f"90秒重构话术 · {it.get('title', '标尺题')}", "script": f"结论先行：{anchor}（重点补齐：{', '.join(it.get('missed') or ['量化指标与取舍边界'])}）", "evidence_ref": f"project_card:{cards[0].card_id}" if cards else None}
        for it in cal_list if it.get("assisted") or it.get("missed") or it.get("verdict") != "CORRECT"
    ] or [{"title": "90秒高分总结范式", "script": f"结论先行：{anchor}", "evidence_ref": None}]
    blocks: dict[str, int] = {}
    for t in vm.get("turn_logs") or []: blocks[str(t.get("block_id") or "general")] = blocks.get(str(t.get("block_id") or "general"), 0) + 1
    score_pct = exam_row.score if exam_row.score is not None else round(min(92.0, 55.0 + 4.0 * int(vm.get("valid_qa_count") or 0)), 1)
    return {
        "exam_id": exam_row.id, "session_id": sess_row.id, "score": score_pct, "jd_match": {"score_pct": score_pct, "summary": "已完成结构化语音实战评估，请查看薄弱项与90秒嘴替话术。"},
        "block_breakdown": [{"block_id": k, "title": k, "turns": v} for k, v in blocks.items()], "calibration_results": cal_list, "habit_hits": list(vm.get("habit_hits") or []), "scripts_90s": scripts_90s,
        "cost_summary": {"total_cost_cny": round(llm_cny + asr_cny + tts_cny, 4), "llm_cost_cny": llm_cny, "asr_cost_cny": asr_cny, "tts_cost_cny": tts_cny, "asr_seconds": round(asr_sec, 1), "tts_chars": tts_chars},
    }

async def build_retest_batch_proposal(session: AsyncSession, ctx: Any, sess_row: StudySession, exam_row: Exam, report: dict[str, Any]) -> dict[str, Any]:
    from app.ai.harness.tools.generic.errors import build_policy_principal, build_runtime_capabilities, persist_policy_proposal, resolve_pack_contract

    register_voice_mock_runtime_hooks()
    ws_id = _ctx_ws_id(ctx); ws = await session.get(Workspace, ws_id); assert ws is not None
    pack_id = resolve_pack_id_for_workspace(ws); tool_ctx = _tool_ctx(ctx, ws_id, sess_row.id, pack_id)
    decision = PolicyEngine().decide(build_policy_principal(tool_ctx), build_runtime_capabilities(tool_ctx), resolve_pack_contract(tool_ctx), PolicyTarget(name="voice_mock_retest_batch", risk="T2", undo_supported=False))
    weak_items = [{"title": r["title"], "skill_id": r.get("skill_id"), "criterion": (r.get("missed") or ["结构化与量化深度"])[0]} for r in (report.get("calibration_results") or []) if r.get("assisted") or r.get("missed") or r.get("verdict") != "CORRECT"] or [{"title": f"语音模拟复测：{exam_row.title}", "skill_id": None, "criterion": "独立复测保持状态"}]
    res = await persist_policy_proposal(
        session, ctx=tool_ctx, tool_name="voice_mock_retest_batch", decision=decision, title="批量生成 1/3/7 天遗忘曲线 RETEST 计划",
        summary=f"根据语音模考战报，生成 {len(weak_items)} 个练习任务并自动排入 1/3/7 天延迟复测。",
        arguments={"exam_id": exam_row.id, "session_id": sess_row.id, "items": weak_items}, diff_fields=[{"label": "RETEST 排期", "before": "0 条", "after": f"{len(weak_items)} 专项 + 1/3/7 天复测链"}],
    )
    block = dict(res.get("_ui_proposal_block") or {}); block["invocation_id"] = res["invocation_id"]; return block

async def _commit_voice_mock_retest_batch(session: AsyncSession, invocation: Any, now: datetime) -> dict[str, Any]:
    args, ws_id, today, practice_ids, retest_ids = dict(invocation.arguments_json or {}), invocation.workspace_id, now.astimezone(LOCAL_TZ).date(), [], []
    for item in args.get("items") or []:
        root = LearningTask(
            workspace_id=ws_id, skill_id=item.get("skill_id"), source_exam_id=args.get("exam_id"),
            title=str(item.get("title") or "语音模考薄弱项精练")[:180], kind=LearningTask.KIND_PRACTICE,
            why=f"来自语音全真模考失分/辅助项：{item.get('criterion', '')}", source_criterion=str(item.get("criterion") or "")[:200],
            status=LearningTask.STATUS_PENDING, due_date=today, est_minutes=20, acceptance="独立口述90秒重构版本并完成对应专项复测。",
        )
        session.add(root); await session.flush(); practice_ids.append(root.id)
        for r_no, offset in enumerate((1, 3, 7), 1):
            rt = LearningTask(
                workspace_id=ws_id, skill_id=root.skill_id, source_exam_id=args.get("exam_id"), title=f"{offset}天后复测：{root.source_criterion or root.title}",
                kind=LearningTask.KIND_RETEST, why="延迟间隔复测（1/3/7天），验证长期记忆与独立迁移能力。", source_criterion=root.source_criterion,
                retest_of=root.id, retest_round=r_no, status=LearningTask.STATUS_PENDING, due_date=today + timedelta(days=offset),
                est_minutes=15, acceptance="不看提示独立作答并提交评分。", content={"verification_mode": "delayed", "scheduled_delay_days": offset},
            )
            session.add(rt); await session.flush(); retest_ids.append(rt.id)
    return {"ok": True, "practice_task_ids": practice_ids, "retest_task_ids": retest_ids, "client_effects": [{"type": "refresh_plan"}]}


def register_voice_mock_runtime_hooks() -> None:
    """Register M2 voice_mock HITL committer outside plugin import cycles."""
    from app.ai.harness.tools.hitl import register_hitl_committer

    register_hitl_committer("voice_mock_retest_batch", _commit_voice_mock_retest_batch)


async def _save_vm(session: AsyncSession, sess_row: StudySession, vm: dict[str, Any], active_mode: str | None = None) -> None:
    if active_mode is not None:
        sess_row.active_mode = active_mode
    sess_row.context = {**(sess_row.context or {}), "voice_mock": vm}
    await session.flush()


async def _start_voice_mock(session: AsyncSession, ctx: Any, args: VoiceMockActionArgs) -> dict[str, Any]:
    ws_id = _ctx_ws_id(ctx)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        raise ValueError("Workspace not found")
    pack_id = getattr(ctx, "pack_id", None) or resolve_pack_id_for_workspace(ws)
    require_new_pack(pack_id)
    loaded = _load_pack_spec(pack_id)
    blueprint = _default_blueprint(loaded)
    daily_limit = int((getattr(ctx, "settings_values", None) or {}).get("voice.daily_mock_limit") or DEFAULT_VOICE_DAILY_MOCK_LIMIT)
    used_today = await _count_today_voice_mocks(session, ws_id)
    if get_profile_defaults().daily_spend_fuse_cny is not None and not await _workspace_has_byok(session, ws) and used_today >= daily_limit:
        return {
            "ok": False, "error_code": "DAILY_MOCK_LIMIT_REACHED", "ui_navigate": "/settings?tab=models",
            "message": f"今日平台额度语音模考已达上限（{daily_limit} 次/天）。请配置 BYOK 个人模型密钥解锁无限次数。",
            "daily_limit": daily_limit, "used_today": used_today,
        }
    cal_count = 0 if args.fast_8q else int(args.calibration_question_count if args.calibration_question_count is not None else blueprint.get("calibration_question_count", 2))
    dur_min = int(args.duration_minutes or (15 if args.fast_8q else blueprint.get("default_duration_minutes", 30)))
    cal_qs = await _select_calibration_questions(session, ws, loaded, cal_count, pack_id)
    exam_row = Exam(
        workspace_id=ws_id, title=f"{'8题极速' if args.fast_8q else '全真语音'}模拟面试 ({dur_min}m)",
        kind=Exam.KIND_VOICE_MOCK, status=Exam.STATUS_ACTIVE, duration_minutes=dur_min, total_points=float(5 * len(cal_qs)),
        started_at=datetime.now(timezone.utc), interview_config={"duration_minutes": dur_min, "pressure": args.pressure, "pack_id": pack_id, "fast_8q": args.fast_8q},
    )
    session.add(exam_row); await session.flush()
    eq_rows = []
    for idx, q in enumerate(cal_qs, 1):
        await session.refresh(q, ["skill"])
        meta = q.generation_meta or {}
        cs = {**question_snapshot(q, private_library_practice=True), "exhibit": meta.get("exhibit"), "answer_key": meta.get("answer_key")}
        eq = ExamQuestion(exam_id=exam_row.id, question_id=q.id, order_no=idx, creation_snapshot=cs)
        session.add(eq); eq_rows.append(eq)
    await session.flush()
    jds = (await session.scalars(select(JdSource).where(JdSource.workspace_id == ws_id).order_by(JdSource.id.desc()).limit(1))).all()
    cards = (await session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == ws_id).order_by(ProjectCard.id.desc()).limit(3))).all()
    pinned_prefix = f"[VOICE_MOCK_PREFIX]\npack={pack_id}\nrole={ws.target_role}\njds={((jds[0].raw_text or '')[:240] if jds else '')}\ncards={len(cards)}"
    prefix_sha = hashlib.sha256(pinned_prefix.encode("utf-8")).hexdigest()
    agenda = _build_agenda_items(blueprint, eq_rows, list(cards), args.fast_8q)
    vm_state: dict[str, Any] = {
        "status": "active", "exam_id": exam_row.id, "pack_id": pack_id, "pressure": args.pressure, "fast_8q": args.fast_8q,
        "duration_minutes": dur_min, "base_duration_minutes": dur_min, "turns_count": 0, "valid_qa_count": 0,
        "current_block_index": 0, "current_question_index": 0, "current_question_probe_count": 0,
        "completed_blocks": [], "completed_calibration_count": 0, "total_calibration_count": len(eq_rows),
        "agenda_items": agenda, "assisted_order_nos": [], "cal_answers": {}, "turn_logs": [], "habit_hits": [],
        "pinned_prefix": pinned_prefix, "prefix_sha256": prefix_sha, "asr_seconds": 0.0, "tts_chars": 0,
    }
    sess_row = await session.get(StudySession, args.session_id) if args.session_id else None
    if sess_row is None or sess_row.workspace_id != ws_id:
        sess_row = StudySession(workspace_id=ws_id, title=exam_row.title, active_mode="voice_mock", context={"voice_mock": vm_state}); session.add(sess_row); await session.flush()
    else:
        await _save_vm(session, sess_row, vm_state, "voice_mock")
    first_title = agenda[0]["title"] if agenda else "请先结合简历核心项目介绍你的技术方案与关键成果。"
    return {
        "ok": True, "session_id": sess_row.id, "exam_id": exam_row.id, "duration_minutes": dur_min,
        "prefix_sha256": prefix_sha, "interviewer_text": f"你好，欢迎参加本场语音模拟面试。我们先从「{first_title}」开始，请直接切入重点。",
        "exhibit": _current_exhibit(vm_state, eq_rows), "blueprint": blueprint, "state": {k: v for k, v in vm_state.items() if k != "pinned_prefix"},
    }


async def run_voice_mock_action(action: str, session: AsyncSession, ctx: Any, params: Any = None) -> dict[str, Any]:
    """Dispatch M2 Voice Mock workflow actions cleanly in Domain layer."""
    register_voice_mock_runtime_hooks()
    args = params if isinstance(params, VoiceMockActionArgs) else VoiceMockActionArgs.model_validate(params or {})
    if action == "start": return await _start_voice_mock(session, ctx, args)
    ws_id = _ctx_ws_id(ctx)
    ws = await session.get(Workspace, ws_id); assert ws is not None
    sess_row, exam_row = await _resolve_session_and_exam(session, ws_id, args.session_id)
    vm = dict((sess_row.context or {}).get("voice_mock") or {})
    loaded = _load_pack_spec(str(vm.get("pack_id") or resolve_pack_id_for_workspace(ws)))
    blueprint = _default_blueprint(loaded)

    if action == "status":
        return {"ok": True, "session_id": sess_row.id, "exam_id": exam_row.id, "status": vm.get("status"), "state": vm}
    if action == "pause":
        vm["status"], vm["paused_at"] = "paused", datetime.now(timezone.utc).isoformat()
        if args.elapsed_seconds > 0: vm["elapsed_seconds"] = float(args.elapsed_seconds)
        await _save_vm(session, sess_row, vm); return {"ok": True, "status": "paused", "session_id": sess_row.id}
    if action == "resume":
        if vm.get("paused_at") and (datetime.now(timezone.utc) - datetime.fromisoformat(str(vm["paused_at"]))) > timedelta(hours=24):
            cal_res, _ = await _score_calibration_exam(session, ws, exam_row, vm, [])
            report = await build_voice_mock_battle_report(session, ws, sess_row, exam_row, cal_res)
            report["retest_batch_proposal"] = await build_retest_batch_proposal(session, ctx, sess_row, exam_row, report)
            vm.update({"status": "completed", "battle_report": report, "calibration_results": cal_res})
            await _save_vm(session, sess_row, vm, "free")
            return {"ok": True, "auto_finished": True, "reason": "paused_over_24h", "status": Exam.STATUS_COMPLETED, "battle_report": report}
        vm["status"], vm["paused_at"] = "active", None
        await _save_vm(session, sess_row, vm); return {"ok": True, "auto_finished": False, "status": "active", "state": vm}
    if action == "extend":
        cap = int(vm.get("base_duration_minutes") or 30) + 10
        new_dur = min(cap, int(vm.get("duration_minutes") or 30) + 10)
        vm["duration_minutes"], exam_row.duration_minutes = new_dur, new_dur
        await _save_vm(session, sess_row, vm); return {"ok": True, "duration_minutes": new_dur, "base_duration_minutes": vm.get("base_duration_minutes")}
    if action == "stuck":
        agenda, idx = list(vm.get("agenda_items") or []), int(vm.get("current_question_index") or 0)
        cur = dict(agenda[idx]) if 0 <= idx < len(agenda) else {}
        cur["assisted"] = True
        if 0 <= idx < len(agenda): agenda[idx] = cur; vm["agenda_items"] = agenda
        order_no = cur.get("order_no")
        if order_no is not None: vm["assisted_order_nos"] = sorted({*(int(x) for x in (vm.get("assisted_order_nos") or [])), int(order_no)})
        await _save_vm(session, sess_row, vm)
        return {"ok": True, "assisted": True, "hint": "可按「背景指标校验 → 核心拆分公式/机制 → 代价与边界风险」三步梳理思路，直接给出你的假设即可。", "order_no": order_no}
    if action == "turn":
        agenda, idx = list(vm.get("agenda_items") or []), int(vm.get("current_question_index") or 0)
        cur = dict(agenda[idx]) if 0 <= idx < len(agenda) else {"block_id": "general", "title": "当前议题"}
        raw_txt, norm_txt = args.raw_transcript or args.transcript, args.transcript or args.raw_transcript
        if cur.get("is_calibration") and cur.get("order_no") is not None:
            ono = str(cur["order_no"])
            vm["cal_answers"] = {**(vm.get("cal_answers") or {}), ono: {"raw_transcript": raw_txt, "transcript": norm_txt, "corrections": list(args.corrections or [])}}
            eq = next((e for e in exam_row.questions if e.order_no == int(ono)), None)
            if eq is not None: await _save_eq_revision(session, eq, norm_txt)
        vm["asr_seconds"] = float(vm.get("asr_seconds") or 0.0) + float(args.asr_seconds or 0.0)
        vm["tts_chars"] = int(vm.get("tts_chars") or 0) + int(args.tts_chars or len(norm_txt))
        vm["turn_logs"] = [*list(vm.get("turn_logs") or []), {"block_id": cur.get("block_id"), "title": cur.get("title"), "transcript": norm_txt}]
        turn_cfg = await _resolve_llm_cfg_for_ws(session, ws.id)
        sig, sig_src = await extract_voice_mock_signal(
            norm_txt, current_question=str(cur.get("title") or ""), habits=_pack_habits(loaded), adapter=AgentAdapter(),
            llm_config=turn_cfg if (turn_cfg or {}).get("source") != "denied" else None, billing_scope=BillingScope(ws.id, f"voice_mock:{exam_row.id}:signal"),
        )
        blocks, b_idx = blueprint.get("agenda_blocks") or [], int(vm.get("current_block_index") or 0)
        b_target = float((blocks[b_idx].get("target_minutes", 10) if b_idx < len(blocks) else 10) * 60)
        rem_sec = max(0.0, float(int(vm.get("duration_minutes") or 30) * 60) - float(args.elapsed_seconds))
        dir_res = advance_voice_mock_director(vm, sig, elapsed_seconds=args.elapsed_seconds, blueprint=blueprint, current_block_remaining_seconds=min(b_target, rem_sec))
        prefix_sha = hashlib.sha256(str(vm.get("pinned_prefix") or "").encode("utf-8")).hexdigest()
        assert prefix_sha == vm.get("prefix_sha256")
        await _save_vm(session, sess_row, dir_res.state)
        nxt_idx = int(dir_res.state.get("current_question_index") or 0)
        nxt_item = agenda[nxt_idx] if 0 <= nxt_idx < len(agenda) else {}
        return {
            "ok": True, "session_id": sess_row.id, "exam_id": exam_row.id, "action": dir_res.action, "should_finish": dir_res.should_finish,
            "signal_source": sig_src, "prefix_sha256": prefix_sha, "turn_directives": {"voice_mock_clock": dir_res.tail_clock_directive},
            "interviewer_text": sig.reason if dir_res.action == "probe_deeper" else f"收到。接下来我们看「{nxt_item.get('title', '系统权衡与收口总结')}」。",
            "exhibit": _current_exhibit(dir_res.state, exam_row.questions), "state": {k: v for k, v in dir_res.state.items() if k != "pinned_prefix"},
        }
    if action == "finish":
        exam_row.status, exam_row.submitted_at, vm["status"] = Exam.STATUS_SUBMITTED, datetime.now(timezone.utc), Exam.STATUS_SUBMITTED
        await _save_vm(session, sess_row, vm)
        assisted_nos, cal_answers = {int(x) for x in (vm.get("assisted_order_nos") or [])}, vm.get("cal_answers") or {}
        cal_list = [{
            "order_no": eq.order_no, "exam_question_id": eq.id, "title": eq.question.title if eq.question else f"Q{eq.order_no}",
            "raw_transcript": str((cal_answers.get(str(eq.order_no)) or {}).get("raw_transcript") or (eq.answer.transcript if eq.answer else "") or ""),
            "transcript": str((cal_answers.get(str(eq.order_no)) or {}).get("transcript") or (eq.answer.transcript if eq.answer else "") or ""),
            "corrections": list((cal_answers.get(str(eq.order_no)) or {}).get("corrections") or []),
            "assisted": eq.order_no in assisted_nos, "exhibit": (eq.creation_snapshot or {}).get("exhibit"),
        } for eq in exam_row.questions]
        return {"ok": True, "status": Exam.STATUS_SUBMITTED, "session_id": sess_row.id, "exam_id": exam_row.id, "calibration_questions": cal_list}
    if action == "confirm_transcript":
        cal_res, _ = await _score_calibration_exam(session, ws, exam_row, vm, args.confirmations)
        report = await build_voice_mock_battle_report(session, ws, sess_row, exam_row, cal_res)
        report["retest_batch_proposal"] = await build_retest_batch_proposal(session, ctx, sess_row, exam_row, report)
        vm.update({"status": Exam.STATUS_COMPLETED, "calibration_results": cal_res, "battle_report": report})
        await _save_vm(session, sess_row, vm, "free")
        return {"ok": True, "status": Exam.STATUS_COMPLETED, "session_id": sess_row.id, "exam_id": exam_row.id, "battle_report": report}
    raise ValueError(f"Unsupported voice_mock action: {action}")


def _make_action_handler(action_name: str):
    async def _handler(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
        return await run_voice_mock_action(action_name, session, ctx, params)

    return _handler


VOICE_MOCK_WORKFLOW_SPEC = WorkflowSpec(
    name="voice_mock", description="30m 弹性语音模拟面试编排、卡住提示、延长加面、标尺确认与复测战报。",
    actions={
        act: OpSpec(name=act, args_model=VoiceMockActionArgs, risk="T1" if act != "status" else "T0", handler=_make_action_handler(act))
        for act in ("start", "turn", "stuck", "extend", "pause", "resume", "finish", "confirm_transcript", "status")
    },
)
