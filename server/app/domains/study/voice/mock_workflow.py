"""Voice practice workflow; formal grading and evidence publication are frozen."""
from __future__ import annotations
from app.platform.runtime.product_boundary import require_new_pack

from datetime import datetime, timedelta, timezone
import re
from types import SimpleNamespace
from typing import Annotated, Any, Literal

from pydantic import BaseModel, BeforeValidator, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.harness.tools.generic.search_links import parse_positive_int
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.ai.packs import load_pack_dir, resolve_pack_id_for_workspace, resolve_packs_root
from app.domains.assessment.versions import ensure_revision, question_snapshot, save_revision
from app.domains.bank.taxonomy import ensure_workspace_skills
from app.domains.study.voice import session as practice
from app.domains.study.voice.mock_grounding import (
    VoiceGroundingBundle,
    load_voice_grounding_bundle,
    personalize_agenda_prompt,
)
from app.domains.study.voice.mock_report import generate_voice_mock_battle_report
from app.domains.study.voice.mock_sync import sync_voice_mock_to_agent
from app.models import Exam, ExamQuestion, Question, StudyMessage, StudySession, Workspace
from app.platform.runtime.profile import get_profile_defaults

LOCAL_TZ = timezone(timedelta(hours=8))
DEFAULT_VOICE_DAILY_MOCK_LIMIT = 2


def _validate_session_id(val: Any) -> int | None:
    if val is None:
        return None
    parsed = parse_positive_int(val)
    if parsed is None:
        raise ValueError("session_id must be a positive integer")
    return parsed


class VoiceMockActionArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    session_id: Annotated[int | None, BeforeValidator(_validate_session_id)] = None
    duration_minutes: int | None = Field(default=None, ge=10, le=60)
    turn_id: str | None = Field(default=None, min_length=1, max_length=96)
    expected_version: int | None = Field(default=None, ge=0)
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


def _ctx_ws_id(ctx: Any) -> int: return int(ctx.workspace_id)

async def _resolve_llm_cfg_for_ws(session: AsyncSession, ws_id: int, model: str | None) -> dict[str, Any]:
    try:
        from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner
        return await resolve_effective_llm_config(ws_id, override_model_id=model, is_owner=await resolve_workspace_is_owner(session, ws_id), session=session)
    except Exception:
        return {"source": "unavailable"}

async def _workspace_has_byok(session: AsyncSession, ws: Workspace) -> bool:
    try:
        cfg = await resolve_effective_llm_config(ws.id, is_owner=False, session=session)
        src = str((cfg or {}).get("source") or "")
        return src in ("byok", "local_byok", "edge_daemon") and (src == "edge_daemon" or bool(str((cfg or {}).get("api_key") or "").strip()))
    except Exception: return False

def _load_pack_spec(pack_id: str, workspace_id: int | None = None):
    try:
        from app.ai.packs.overlay import resolve_effective_loaded_pack
        if (loaded := resolve_effective_loaded_pack(pack_id, workspace_id=workspace_id)) is not None: return loaded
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
    weak_skill_keys: list[str] | None = None,
) -> list[Question]:
    if count <= 0:
        return []
    ws_skills = await ensure_workspace_skills(session, ws)
    skill_by_key = {row.skill.key: row.skill for row in ws_skills if row.skill}
    weak_skill_ids = [skill_by_key[k].id for k in (weak_skill_keys or []) if k in skill_by_key]
    default_skill = ws_skills[0].skill if ws_skills else None
    require_exhibit = pack_id == "management-consulting"

    existing = (await session.scalars(
        select(Question).where((Question.workspace_id == ws.id) | (Question.workspace_id.is_(None)))
        .order_by(Question.workspace_id.desc().nullslast(), Question.id.asc())
    )).all()
    if weak_skill_ids:
        rank_map = {sid: idx for idx, sid in enumerate(weak_skill_ids)}
        existing = sorted(existing, key=lambda q: (rank_map.get(q.skill_id, 999), 0 if q.workspace_id == ws.id else 1, q.id))
    selected: list[Question] = []
    seen_ids: set[int] = set()
    _non_verbal = frozenset({"single_choice", "multi_choice", "fill_blank", "spot_bug"})
    for q in existing:
        meta = q.generation_meta or {}
        if q.qtype != "open" or re.search(r"\{\{\s*blank_", q.title or "") or str(meta.get("format") or "").lower() in _non_verbal or ({str(t).lower() for t in (q.tags or ())} & _non_verbal):
            continue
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
        if sq.qtype != "open" or (sq.format or "").lower() in _non_verbal or re.search(r"\{\{\s*blank_", sq.title or "") or (require_exhibit and not (sq.exhibit and sq.answer_key)):
            continue
        sq_id = sq.short_code or sq.id or f"Q{sq_idx}"
        code = f"{sq_id}-W{ws.id}"
        dup = await session.scalar(select(Question).where(Question.short_code == code))
        if dup is not None:
            if dup.id not in seen_ids:
                selected.append(dup); seen_ids.add(dup.id)
            continue
        sk = skill_by_key.get(sq.skill_key or "") or default_skill
        gen_meta: dict[str, Any] = {"starter_id": sq_id, "pack_id": pack_id, **({"format": sq.format} if sq.format else {})}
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
        "title": (eq.creation_snapshot or {}).get("title") or f"练习题 {eq.order_no}",
        "is_calibration": True, "exam_question_id": eq.id, "order_no": eq.order_no,
        "assisted": False, "exhibit": (eq.creation_snapshot or {}).get("exhibit"),
    }

# Published as agenda questions, never as model-generated follow-ups.
_PROMPTS = {
    "project_deep_dive": "选一个你参与过的项目。你亲自解决了什么问题，怎样验证结果？",
    "jd_calibration": "目标岗位最看重的能力是什么？请用一次真实的技术决策来说明。",
    "tradeoff_failure": "讲一次方案失效的经历。怎样发现问题，又做了哪些取舍？",
    "pei_deep_dive": "讲一次你推动团队改变决定的经历。你做了什么，结果如何？",
    "case_with_exhibit": "如果一家门店营收上升而利润下滑，你会从哪些数据入手？",
}


def _build_agenda_items(
    blueprint: dict, cal_eqs: list[ExamQuestion], fast: bool,
    grounding: VoiceGroundingBundle | None = None,
) -> list[dict]:
    items = []
    remaining = list(cal_eqs)
    for block in blueprint.get("agenda_blocks") or []:
        bid = block["id"]
        if remaining and bid in ("jd_calibration", "case_with_exhibit"):
            items.extend(_cal_item(eq, bid) for eq in remaining)
            remaining.clear()
        else:
            raw_title = _PROMPTS.get(bid) or block["title_zh"]
            items.append({"block_id": bid, "title": personalize_agenda_prompt(bid, raw_title, grounding)})
    items.extend(_cal_item(eq, "jd_calibration") for eq in remaining)
    if fast:
        prompts = [
            "这个方案当时还考虑了哪些替代选项？", "你会如何定义成功指标？",
            "哪条假设最脆弱，怎样验证？", "可用资源减半时，你会先保留什么？",
            "你如何向非技术同事解释风险？", "如果今天重做，你会先改变哪一步？",
        ]
        items.extend({"block_id": "tradeoff_failure", "title": q} for q in prompts[:max(0, 8 - len(items))])
    return items


async def _save_eq_revision(session: AsyncSession, eq: ExamQuestion, text: str):
    expected_rev = eq.answer.revision if eq.answer is not None and eq.answer.revision else None
    await save_revision(
        session, eq, SimpleNamespace(choice_index=None, text_answer=text, transcript=text, structured_answer=None, expected_revision=expected_rev)
    )
    return await ensure_revision(session, eq)


async def _resolve_session_and_exam(session: AsyncSession, ws_id: int, sid: int | None) -> tuple[StudySession, Exam]:
    if not sid: raise ValueError("session_id is required")
    sess_row = await session.scalar(select(StudySession).where(StudySession.id == int(sid), StudySession.workspace_id == ws_id).with_for_update().execution_options(populate_existing=True))
    if sess_row is None or sess_row.workspace_id != ws_id: raise ValueError("Voice mock session not found")
    exam_row = await session.get(Exam, int(((sess_row.context or {}).get("voice_mock") or {}).get("exam_id") or 0))
    if exam_row is None or exam_row.workspace_id != ws_id: raise ValueError("Linked voice mock exam not found")
    return sess_row, exam_row


async def _score_calibration_exam(
    session: AsyncSession, ws: Workspace, exam_row: Exam, vm_state: dict[str, Any],
    confirmations: list[dict[str, Any]],
) -> tuple[list[dict[str, Any]], int]:
    """Keep practice confirmation separate from the formal assessment kernel."""
    eqs = list(exam_row.questions or [])
    numbers = [c.get("order_no") for c in confirmations]
    if any(type(n) is not int for n in numbers) or len(numbers) != len(set(numbers)) or set(numbers) != {e.order_no for e in eqs}:
        raise ValueError("请逐题确认转写；题号不能缺失、重复或超出本场范围。")
    by_no = {c["order_no"]: c for c in confirmations}
    results = []
    for eq in eqs:
        saved = (vm_state.get("cal_answers") or {}).get(str(eq.order_no)) or {}
        conf = by_no[eq.order_no]
        if not isinstance(conf.get("transcript"), str):
            raise ValueError("请明确确认每题转写文本，空答也需确认。")
        original = str(saved.get("raw_transcript") or (eq.answer.transcript if eq.answer else "") or "")
        text = conf["transcript"].strip()
        edited = text != str(saved.get("transcript") or original).strip()
        assisted = eq.order_no in (vm_state.get("assisted_order_nos") or []) or bool(conf.get("is_major_edit")) or edited
        results.append({"order_no": eq.order_no, "exam_question_id": eq.id, "question_id": eq.question_id,
            "answer_revision_id": saved.get("answer_revision_id"),
            "title": (eq.creation_snapshot or {}).get("title") or f"Q{eq.order_no}",
            "raw_transcript": original, "transcript": text, "assisted": assisted, "edited": edited,
            "empty": not bool(text), "score": None, "max_points": None,
            "assessment_mode": "PRACTICE", "independent": False})
    exam_row.total_points = 0.0  # Non-null storage field; no scoring scale is published.
    exam_row.gained_points = exam_row.score = None
    exam_row.status, exam_row.completed_at = Exam.STATUS_COMPLETED, datetime.now(timezone.utc)
    await session.flush()
    return results, 0


async def build_voice_mock_battle_report(
    session: AsyncSession, ws: Workspace, sess_row: StudySession, exam_row: Exam,
    cal_results: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    vm = (sess_row.context or {}).get("voice_mock") or {}
    saved_report = vm.get("battle_report")
    if isinstance(saved_report, dict) and saved_report.get("generation_mode") in ("llm", "degraded_no_llm"):
        return dict(saved_report)
    exam_summary = getattr(exam_row, "summary", None)
    if isinstance(exam_summary, dict) and isinstance(exam_summary.get("voice_battle_report"), dict):
        if exam_summary["voice_battle_report"].get("generation_mode") == "llm":
            return dict(exam_summary["voice_battle_report"])
    practice_results = [{**item, "score": None, "max_points": None, "independent": False,
                         "assessment_mode": "PRACTICE"}
                        for item in (cal_results if cal_results is not None else vm.get("calibration_results") or [])]
    blocks = {}
    for turn in vm.get("turn_logs") or []:
        key = str(turn.get("block_id") or "general")
        blocks[key] = blocks.get(key, 0) + 1
    return {"exam_id": exam_row.id, "session_id": sess_row.id, "assessment_mode": "PRACTICE",
        "generation_mode": "degraded_no_llm", "degraded": True,
        "degraded_reason": (saved_report or {}).get("degraded_reason") if isinstance(saved_report, dict) else "unscored_practice",
        "score": None, "overall_score": None, "independent_coverage": 0,
        "valid_answer_count": int(vm.get("valid_qa_count") or 0),
        "dimension_scores": [], "skill_assessments": [], "question_reviews": [],
        "jd_match": {"score_pct": None, "summary": "本场为语音练习，未做独立测评或岗位匹配评估。"},
        "block_breakdown": [{"block_id": k, "title": k, "turns": v} for k, v in blocks.items()],
        "calibration_results": practice_results,
        "habit_hits": list(vm.get("habit_hits") or []), "delivery_feedback": [], "scripts_90s": [],
        "rag_references": list((saved_report or {}).get("rag_references") or []) if isinstance(saved_report, dict) else [],
        "project_alignment": list((saved_report or {}).get("project_alignment") or []) if isinstance(saved_report, dict) else [],
        "coaching_plan": [], "agent_sync": None, "retest_batch_proposal": None,
        "cost_summary": {"total_cost_cny": None, "llm_cost_cny": None, "asr_cost_cny": None,
            "tts_cost_cny": None, "asr_seconds": vm.get("asr_seconds"), "tts_chars": vm.get("tts_chars"),
            "status": "UNKNOWN", "reason": "缺少按本场调用关联的完整计费账本。"}}

async def _commit_voice_mock_retest_batch(session: AsyncSession, invocation: Any, now: datetime) -> dict[str, Any]:
    raise ValueError("语音练习复测发布已冻结，旧提案不能执行。")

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
    ws = await session.scalar(select(Workspace).where(Workspace.id == ws_id).with_for_update(key_share=True))
    if ws is None:
        raise ValueError("Workspace not found")
    existing = await session.scalar(practice.current_query(ws_id).with_for_update())
    if existing:
        return await run_voice_mock_action("status", session, ctx, {"session_id": existing.id})
    sess_row = None
    if args.session_id:
        sess_row = await session.scalar(select(StudySession).where(
            StudySession.workspace_id == ws_id, StudySession.id == args.session_id,
            StudySession.status == "active", StudySession.hidden_at.is_(None),
        ).with_for_update().execution_options(populate_existing=True))
        if not sess_row:
            raise ValueError("Study session not found")
        if await session.scalar(select(StudyMessage.id).where(
            StudyMessage.session_id == sess_row.id, StudyMessage.status == "generating",
        ).limit(1)):
            raise practice.VoiceConflict("请等待当前回复完成。")
        # Keep completed practice receipts and other interviews in their own history.
        if sess_row.context.get("voice_mock") or sess_row.context.get("interview_workflow"):
            sess_row = None
    pack_id = getattr(ctx, "pack_id", None) or resolve_pack_id_for_workspace(ws)
    require_new_pack(pack_id)
    from app.domains.authoring.plugin import _hydrate_workspace_overlays; await _hydrate_workspace_overlays(session, ws.id)
    loaded = _load_pack_spec(pack_id, workspace_id=ws.id)
    blueprint = _default_blueprint(loaded)
    daily_limit = int((getattr(ctx, "settings_values", None) or {}).get("voice.daily_mock_limit") or DEFAULT_VOICE_DAILY_MOCK_LIMIT)
    used_today = await _count_today_voice_mocks(session, ws_id)
    if get_profile_defaults().daily_spend_fuse_cny is not None and not await _workspace_has_byok(session, ws) and used_today >= daily_limit:
        return {
            "ok": False, "error_code": "DAILY_MOCK_LIMIT_REACHED", "ui_navigate": "/settings?tab=models",
            "message": f"今日平台额度语音模考已达上限（{daily_limit} 次/天）。可明天再试，或检查个人模型配置。",
            "daily_limit": daily_limit, "used_today": used_today,
        }
    grounding = await load_voice_grounding_bundle(session, ws)
    cal_count = 0 if args.fast_8q else int(args.calibration_question_count if args.calibration_question_count is not None else blueprint.get("calibration_question_count", 2))
    dur_min = int(args.duration_minutes or (15 if args.fast_8q else blueprint.get("default_duration_minutes", 30)))
    cal_qs = await _select_calibration_questions(session, ws, loaded, cal_count, pack_id, weak_skill_keys=grounding.weak_skill_keys)
    exam_row = Exam(
        workspace_id=ws_id, title=f"{'8题极速' if args.fast_8q else '语音'}模拟面试 ({dur_min}m)",
        kind=Exam.KIND_VOICE_MOCK, status=Exam.STATUS_ACTIVE, duration_minutes=dur_min, total_points=0.0,
        started_at=datetime.now(timezone.utc),
        interview_config={"duration_minutes": dur_min, "pressure": args.pressure, "pack_id": pack_id, "fast_8q": args.fast_8q,
                          "origin_session_id": sess_row.id if sess_row is not None else None},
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
    agenda = _build_agenda_items(blueprint, eq_rows, args.fast_8q, grounding=grounding)
    if not agenda:
        raise ValueError("当前没有可用的练习题。")
    vm_state: dict[str, Any] = {
        "status": "active", "assessment_mode": "VOICE_MOCK", "exam_id": exam_row.id, "pack_id": pack_id, "pressure": args.pressure, "fast_8q": args.fast_8q,
        "duration_minutes": dur_min, "base_duration_minutes": dur_min, "turns_count": 0, "valid_qa_count": 0,
        "current_block_index": 0, "current_question_index": 0, "current_question_probe_count": 0,
        "completed_blocks": [], "completed_calibration_count": 0, "total_calibration_count": len(eq_rows),
        "agenda_items": agenda, "assisted_order_nos": [], "cal_answers": {}, "turn_logs": [], "habit_hits": [],
        "candidate_context": grounding.to_interviewer_context(), "grounding_snapshot": grounding.to_snapshot(),
        "generation_mode": "agenda", "interviewer_text": agenda[0]["title"],
        "version": 0, "elapsed_seconds": 0, "running_since": datetime.now(timezone.utc).isoformat(),
    }
    if sess_row is None or sess_row.workspace_id != ws_id:
        sess_row = StudySession(workspace_id=ws_id, title=exam_row.title, active_mode="voice_mock", context={"voice_mock": vm_state}); session.add(sess_row); await session.flush()
    else:
        await _save_vm(session, sess_row, vm_state, "voice_mock")
    exam_row.interview_config = {**(exam_row.interview_config or {}), "voice_session_id": sess_row.id,
                                 "origin_session_id": (exam_row.interview_config or {}).get("origin_session_id") or sess_row.id}
    session.add(StudyMessage(session_id=sess_row.id, request_id=f"voice:start:{exam_row.id}",
                             role="assistant", action="interview", status="completed", content=agenda[0]["title"]))
    await session.flush()
    return practice.snapshot(sess_row, vm_state)


def _confirmation_items(exam: Exam, vm: dict) -> list[dict]:
    answers = vm.get("cal_answers") or {}
    return [{
        "order_no": eq.order_no, "exam_question_id": eq.id,
        "title": (eq.creation_snapshot or {}).get("title") or f"练习题 {eq.order_no}",
        "assisted": eq.order_no in vm.get("assisted_order_nos", []),
        **{"transcript": "", "raw_transcript": "", **answers.get(str(eq.order_no), {})},
    } for eq in exam.questions]


async def run_voice_mock_action(action: str, session: AsyncSession, ctx: Any, params: Any = None) -> dict[str, Any]:
    """Dispatch M2 Voice Mock workflow actions cleanly in Domain layer."""
    register_voice_mock_runtime_hooks()
    args = params if isinstance(params, VoiceMockActionArgs) else VoiceMockActionArgs.model_validate(params or {})
    if action != "status" and getattr(ctx, "is_demo", False):
        raise ValueError("演示工作区仅支持只读浏览。")
    if action == "start":
        return await _start_voice_mock(session, ctx, args)
    ws_id = _ctx_ws_id(ctx)
    ws = await session.get(Workspace, ws_id); assert ws is not None
    sess_row, exam_row = await _resolve_session_and_exam(session, ws_id, args.session_id)
    vm = dict((sess_row.context or {}).get("voice_mock") or {})
    status = vm["status"]
    if action == "status":
        payload = practice.snapshot(sess_row, vm)
        if status == Exam.STATUS_SUBMITTED:
            payload["calibration_questions"] = _confirmation_items(exam_row, vm)
        if status == Exam.STATUS_COMPLETED:
            payload["battle_report"] = await build_voice_mock_battle_report(session, ws, sess_row, exam_row)
        return payload

    if action in ("turn", "stuck"):
        previous = await practice.replay(session, sess_row, vm, action, args)
        if previous:
            return previous
        from app.domains.authoring.plugin import _hydrate_workspace_overlays; await _hydrate_workspace_overlays(session, ws.id)
        loaded = _load_pack_spec(str(vm.get("pack_id") or resolve_pack_id_for_workspace(ws)), workspace_id=ws.id)
        if vm.get("model_claim"):
            # A previous worker crossed the charging boundary but lost its transaction.
            # Advance the same answer without another provider request.
            cfg = {"source": "unconfirmed"}
        else:
            cfg = await _resolve_llm_cfg_for_ws(session, ws.id, sess_row.context.get("active_model_id"))
            if cfg.get("api_key") and cfg.get("source") != "denied":
                await practice.claim_model_call(session, sess_row, vm, action, args)
                sess_row, exam_row = await _resolve_session_and_exam(session, ws_id, args.session_id)
                vm = dict(sess_row.context["voice_mock"])
                previous = await practice.replay(session, sess_row, vm, action, args)
                if previous:
                    return previous
        return await practice.accept_turn(
            session, sess_row, exam_row, vm, action, args,
            llm_config=cfg,
            blueprint=_default_blueprint(loaded), habits=_pack_habits(loaded), save_revision=_save_eq_revision,
        )

    if status == Exam.STATUS_COMPLETED and action not in ("confirm_transcript", "regenerate_report"):
        raise practice.VoiceConflict("本场练习已完成。")
    if status in (Exam.STATUS_SUBMITTED, "finishing") and action not in ("finish", "confirm_transcript"):
        raise practice.VoiceConflict("本场练习已结束，请先确认转写。")
    now = datetime.now(timezone.utc)
    extra = {}
    if action == "pause":
        if status == "active":
            practice.tick(vm, now)
            vm.update(status="paused", paused_at=now.isoformat(), running_since=None)
    elif action == "resume":
        if status == "paused" and vm.get("paused_at") and now - datetime.fromisoformat(vm["paused_at"]) > timedelta(hours=24):
            action = "finish"
            extra.update(auto_finished=False, reason="paused_over_24h", confirmation_required=True)
        elif status == "paused":
            vm.update(status="active", paused_at=None, running_since=now.isoformat())
    elif action == "extend":
        new_dur = vm["base_duration_minutes"] + 10
        vm["duration_minutes"], exam_row.duration_minutes = new_dur, new_dur
    if action == "finish":
        if status != Exam.STATUS_SUBMITTED:
            practice.tick(vm, now)
            vm.update(status=Exam.STATUS_SUBMITTED, running_since=None)
            exam_row.status, exam_row.submitted_at = Exam.STATUS_SUBMITTED, now
        extra["calibration_questions"] = _confirmation_items(exam_row, vm)
    if action in ("pause", "resume", "extend", "finish"):
        await _save_vm(session, sess_row, vm)
        return {**practice.snapshot(sess_row, vm), **extra}

    if action == "confirm_transcript":
        if vm.get("confirmation_receipt") is not None:
            return vm["confirmation_receipt"]
        if vm.get("status") != Exam.STATUS_SUBMITTED:
            raise ValueError("请先结束练习，再逐题确认转写。")
        cal_res, _ = await _score_calibration_exam(session, ws, exam_row, vm, args.confirmations)
    elif action == "regenerate_report":
        if status != Exam.STATUS_COMPLETED:
            raise ValueError("仅支持对已完成的语音面试重新生成报告。")
        cal_res = list(vm.get("calibration_results") or [])
    else:
        raise ValueError(f"Unsupported voice_mock action: {action}")

    cfg = await _resolve_llm_cfg_for_ws(session, ws.id, sess_row.context.get("active_model_id"))
    report, grounding, rag_matches = await generate_voice_mock_battle_report(
        session, ws, sess_row, exam_row, cal_results=cal_res, llm_config=cfg,
    )
    if report.get("generation_mode") == "llm":
        report["agent_sync"] = await sync_voice_mock_to_agent(
            session, ws, sess_row, exam_row, report, grounding=grounding, rag_matches=rag_matches,
        )
        exam_row.score = float(report["overall_score"])
    elif action == "regenerate_report":
        previous = await build_voice_mock_battle_report(session, ws, sess_row, exam_row)
        if previous.get("generation_mode") == "llm":
            return {**practice.snapshot(sess_row, vm), "ok": False, "battle_report": previous,
                    "message": "重新评估未完成，已保留上一份报告和评分。",
                    "degraded_reason": report.get("degraded_reason"), "tokens_used": report.get("tokens_used")}

    report["retest_batch_proposal"] = None
    exam_row.summary = {"voice_battle_report": report, "agent_sync": report.get("agent_sync"), "session_id": sess_row.id}
    vm.update(status=Exam.STATUS_COMPLETED, calibration_results=cal_res, battle_report=report)
    receipt = {**practice.snapshot(sess_row, vm), "battle_report": report}
    vm["confirmation_receipt"] = receipt
    await _save_vm(session, sess_row, vm, "free" if action == "confirm_transcript" else None)
    return receipt


def _make_action_handler(action_name: str):
    async def _handler(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
        return await run_voice_mock_action(action_name, session, ctx, params)

    return _handler


VOICE_MOCK_WORKFLOW_SPEC = WorkflowSpec(
    name="voice_mock", description="按题单口述练习，允许模型追问、提示和暂停。转写确认后保留练习记录。",
    actions={
        act: OpSpec(name=act, args_model=VoiceMockActionArgs, risk="T1" if act != "status" else "T0", handler=_make_action_handler(act))
        for act in ("start", "extend", "pause", "resume", "finish", "status")
    },
)
