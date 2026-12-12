"""Voice practice workflow; formal grading and evidence publication are frozen."""
from __future__ import annotations
from app.platform.runtime.product_boundary import require_new_pack

from collections.abc import Mapping
import hashlib
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.harness.workflow.mock_graph import advance_voice_mock_director, extract_voice_mock_signal
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.ai.packs import load_pack_dir, resolve_pack_id_for_workspace, resolve_packs_root
from app.domains.assessment.versions import question_snapshot, save_revision
from app.domains.bank.taxonomy import ensure_workspace_skills
from app.models import Exam, ExamQuestion, JdSource, ProjectCard, Question, StudySession, Workspace
from app.platform.runtime.profile import get_profile_defaults

LOCAL_TZ = timezone(timedelta(hours=8))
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
    sess_row = await session.scalar(select(StudySession).where(StudySession.id == int(sid)).with_for_update())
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
    practice_results = [{**item, "score": None, "max_points": None, "independent": False,
                         "assessment_mode": "PRACTICE"}
                        for item in (cal_results if cal_results is not None else vm.get("calibration_results") or [])]
    blocks = {}
    for turn in vm.get("turn_logs") or []:
        key = str(turn.get("block_id") or "general")
        blocks[key] = blocks.get(key, 0) + 1
    return {"exam_id": exam_row.id, "session_id": sess_row.id, "assessment_mode": "PRACTICE",
        "score": None, "independent_coverage": 0, "valid_answer_count": int(vm.get("valid_qa_count") or 0),
        "jd_match": {"score_pct": None, "summary": "本场为语音练习，未做独立测评或岗位匹配评估。"},
        "block_breakdown": [{"block_id": k, "title": k, "turns": v} for k, v in blocks.items()],
        "calibration_results": practice_results,
        "habit_hits": list(vm.get("habit_hits") or []), "scripts_90s": [], "retest_batch_proposal": None,
        "cost_summary": {"total_cost_cny": None, "llm_cost_cny": None, "asr_cost_cny": None,
            "tts_cost_cny": None, "asr_seconds": vm.get("asr_seconds"), "tts_chars": vm.get("tts_chars"),
            "status": "UNKNOWN", "reason": "缺少按本场调用关联的完整计费账本。"}}

async def build_retest_batch_proposal(session: AsyncSession, ctx: Any, sess_row: StudySession, exam_row: Exam, report: dict[str, Any]) -> dict[str, Any]:
    raise ValueError("语音练习未发布正式评分，不能生成正式复测计划。")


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
        kind=Exam.KIND_VOICE_MOCK, status=Exam.STATUS_ACTIVE, duration_minutes=dur_min, total_points=0.0,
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
        "status": "active", "assessment_mode": "PRACTICE", "exam_id": exam_row.id, "pack_id": pack_id, "pressure": args.pressure, "fast_8q": args.fast_8q,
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
    if vm.get("status") == Exam.STATUS_COMPLETED and action not in ("status", "confirm_transcript"):
        raise ValueError("本场练习已完成，请开启新练习。")
    if vm.get("status") == Exam.STATUS_SUBMITTED and action not in ("status", "confirm_transcript", "finish"):
        raise ValueError("本场练习已结束，请先确认转写。")
    loaded = _load_pack_spec(str(vm.get("pack_id") or resolve_pack_id_for_workspace(ws)))
    blueprint = _default_blueprint(loaded)

    if action == "status":
        if vm.get("battle_report") or vm.get("calibration_results"):
            report = await build_voice_mock_battle_report(session, ws, sess_row, exam_row)
            vm = {**vm, "battle_report": report, "calibration_results": report["calibration_results"]}
        return {"ok": True, "session_id": sess_row.id, "exam_id": exam_row.id, "status": vm.get("status"), "state": vm}
    if action == "pause":
        vm["status"], vm["paused_at"] = "paused", datetime.now(timezone.utc).isoformat()
        if args.elapsed_seconds > 0: vm["elapsed_seconds"] = float(args.elapsed_seconds)
        await _save_vm(session, sess_row, vm); return {"ok": True, "status": "paused", "session_id": sess_row.id}
    if action == "resume":
        if vm.get("paused_at") and (datetime.now(timezone.utc) - datetime.fromisoformat(str(vm["paused_at"]))) > timedelta(hours=24):
            vm["status"] = exam_row.status = Exam.STATUS_SUBMITTED
            exam_row.submitted_at = datetime.now(timezone.utc)
            await _save_vm(session, sess_row, vm)
            return {"ok": True, "auto_finished": False, "reason": "paused_over_24h", "confirmation_required": True,
                    "status": Exam.STATUS_SUBMITTED, "session_id": sess_row.id, "exam_id": exam_row.id}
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
            if eq is not None:
                rev = await _save_eq_revision(session, eq, raw_txt)
                vm["cal_answers"][ono]["answer_revision_id"] = rev.id
        vm["asr_seconds"] = float(vm.get("asr_seconds") or 0.0) + float(args.asr_seconds or 0.0)
        vm["tts_chars"] = int(vm.get("tts_chars") or 0) + int(args.tts_chars or 0)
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
        if vm.get("confirmation_receipt") is not None:
            return vm["confirmation_receipt"]
        if vm.get("status") != Exam.STATUS_SUBMITTED:
            raise ValueError("请先结束练习，再逐题确认转写。")
        cal_res, _ = await _score_calibration_exam(session, ws, exam_row, vm, args.confirmations)
        report = await build_voice_mock_battle_report(session, ws, sess_row, exam_row, cal_res)
        report["retest_batch_proposal"] = None
        vm.update({"status": Exam.STATUS_COMPLETED, "calibration_results": cal_res, "battle_report": report})
        receipt = {"ok": True, "status": Exam.STATUS_COMPLETED, "session_id": sess_row.id, "exam_id": exam_row.id, "battle_report": report}
        vm["confirmation_receipt"] = receipt
        await _save_vm(session, sess_row, vm, "free")
        return receipt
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
