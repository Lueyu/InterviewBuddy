"""Post-Interview Debrief workflow: redaction guard, speaker swap, 3-color evidence audit & batch T2 HITL (M3)."""
from __future__ import annotations

import hashlib
import html
import json
import math
import re
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, WorkflowSpec
from app.ai.harness.policy import PolicyEngine, PolicyTarget
from app.ai.packs import resolve_pack_id_for_workspace
from app.domains.project.debrief_audit import collect_evidence_snippets, execute_debrief_audit
from app.models import (
    KnowledgeLink,
    LearningTask,
    MemoryItem,
    ProjectCard,
    Question,
    StudySession,
    TelemetryEvent,
    Workspace,
)
from app.models.question import DEBRIEF_LABELS, SOURCE_PRIVATE
from app.platform.security.chat_secret_guard import scrub_chat_secrets

LOCAL_TZ = timezone(timedelta(hours=8))
MAX_QUICK_NOTES = 3
MAX_QUICK_NOTE_SECONDS = 180
_SPEAKER_RE = re.compile(r"^\s*(面试官|interviewer|我|候选人|candidate|q|a)\s*[:：]\s*(.+)$", re.IGNORECASE)


class DebriefActionArgs(BaseModel):
    model_config = ConfigDict(extra="allow")
    debrief_id: int | None = None
    session_id: int | None = None
    entry_type: Literal["transcript", "quick_notes"] = "transcript"
    transcript: str = ""
    quick_notes: list[dict[str, Any]] = Field(default_factory=list)
    company: str = Field(default="", max_length=120)
    role: str = Field(default="", max_length=120)
    round_label: str = Field(default="", max_length=80)
    item_id: str = ""
    rating: Literal["accurate", "inaccurate"] = "accurate"
    selected_item_ids: list[str] = Field(default_factory=list)


def _ctx_ws_id(ctx: Any) -> int:
    return int(getattr(ctx, "workspace_id"))


def _parse_transcript_turns(transcript: str) -> list[dict[str, Any]]:
    turns: list[dict[str, Any]] = []
    for line in str(transcript or "").splitlines():
        stripped = line.strip()
        if not stripped:
            continue
        m = _SPEAKER_RE.match(stripped)
        if m:
            raw_role, body = m.group(1).strip().lower(), m.group(2).strip()
            speaker = "interviewer" if raw_role in ("面试官", "interviewer", "q") else "candidate"
            turns.append({"turn_index": len(turns), "speaker": speaker, "text": body})
        else:
            speaker = "interviewer" if not turns or turns[-1]["speaker"] == "candidate" else "candidate"
            turns.append({"turn_index": len(turns), "speaker": speaker, "text": stripped})
    return turns


def _extract_qa_items(turns: list[dict[str, Any]], *, entry_type: str = "transcript") -> list[dict[str, Any]]:
    if entry_type == "quick_notes":
        return [
            {
                "id": f"qa-{i + 1}",
                "question": t["text"][:180],
                "answer": t["text"],
                "followups": [],
                "duration_seconds": t.get("duration_seconds"),
            }
            for i, t in enumerate(turns)
        ]
    qa_items: list[dict[str, Any]] = []
    pending_q: str | None = None
    ans_buf: list[str] = []
    for t in turns:
        if t["speaker"] == "interviewer":
            if pending_q is not None:
                qa_items.append({"id": f"qa-{len(qa_items) + 1}", "question": pending_q, "answer": " ".join(ans_buf).strip(), "followups": []})
            pending_q = t["text"]
            ans_buf = []
        else:
            if pending_q is None:
                pending_q = t["text"]
            else:
                ans_buf.append(t["text"])
    if pending_q is not None:
        qa_items.append({"id": f"qa-{len(qa_items) + 1}", "question": pending_q, "answer": " ".join(ans_buf).strip(), "followups": []})
    return qa_items


async def _import_transcript(session: AsyncSession, ws: Workspace, ctx: Any, args: DebriefActionArgs) -> dict[str, Any]:
    raw_extra = args.model_extra or {}
    for bad_key in ("raw_audio_bytes", "audio_base64", "raw_audio", "audio_blob"):
        if raw_extra.get(bad_key):
            return {"ok": False, "error_code": "RAW_AUDIO_FORBIDDEN", "message": "零原始长音频留存规则：服务端拒绝接收或落盘原始面试录音。"}

    turns: list[dict[str, Any]] = []
    if args.entry_type == "quick_notes":
        notes = list(args.quick_notes or [])
        if not notes:
            return {"ok": False, "error_code": "EMPTY_QUICK_NOTES", "message": "请提供至少一条语音速记转写文本。"}
        if len(notes) > MAX_QUICK_NOTES:
            return {"ok": False, "error_code": "VOICE_QUICK_NOTE_TOO_MANY", "message": f"语音速记最多支持 {MAX_QUICK_NOTES} 条。"}
        combined_texts: list[str] = []
        for idx, note in enumerate(notes):
            try:
                dur = float(note.get("duration_seconds") or 0.0)
            except (TypeError, ValueError, OverflowError):
                dur = -1
            if not math.isfinite(dur) or dur < 0:
                return {"ok": False, "message": "语音时长无效，请重新录制。"}
            if dur > MAX_QUICK_NOTE_SECONDS:
                return {"ok": False, "error_code": "VOICE_QUICK_NOTE_TOO_LONG", "message": "单条语音速记时长不可超过 180 秒（3 分钟）。"}
            txt = str(note.get("text") or "").strip()
            if not txt:
                return {"ok": False, "message": "速记没有转写文字，请重新录制。"}
            combined_texts.append(txt)
            turns.append({"turn_index": idx, "speaker": "candidate", "text": txt, "duration_seconds": dur})
        full_text = "\n".join(combined_texts)
    else:
        full_text = str(args.transcript or "").strip()
        if not full_text:
            return {"ok": False, "error_code": "EMPTY_TRANSCRIPT", "message": "请先粘贴并脱敏面经文本。"}
        turns = _parse_transcript_turns(full_text)

    scrub = scrub_chat_secrets(full_text)
    if scrub.redacted:
        return {
            "ok": False,
            "error_code": "RAW_SECRET_REJECTED",
            "message": "检测到未脱敏凭据或敏感密钥（已拦截，未落盘）。请先完成本地脱敏后再上传。",
            "detected_kinds": list(scrub.detected_kinds),
        }

    qa_items = _extract_qa_items(turns, entry_type=args.entry_type)
    debrief_state: dict[str, Any] = {
        "entry_type": args.entry_type,
        "company": args.company.strip(),
        "role": args.role.strip(),
        "round_label": args.round_label.strip(),
        "turns": turns,
        "qa_items": qa_items,
        "audit_items": [],
        "raw_audio_persisted": False,
    }
    sess_row = await _read_session(session, ws.id, args.session_id, lock=True) if args.session_id else None
    if sess_row is None:
        sess_row = StudySession(
            workspace_id=ws.id,
            title=f"真题复盘 · {args.company or args.role or '面经'}",
            active_mode="project",
            context={"interview_debrief": debrief_state},
        )
        session.add(sess_row)
    else:
        sess_row.context = {**(sess_row.context or {}), "interview_debrief": debrief_state}
    await session.flush()
    return {
        "ok": True,
        "debrief_id": sess_row.id,
        "entry_type": args.entry_type,
        "turns": turns,
        "qa_items": qa_items,
    }


async def _read_session(session: AsyncSession, ws_id: int, row_id: int, *, lock: bool) -> StudySession | None:
    query = select(StudySession).where(StudySession.id == row_id, StudySession.workspace_id == ws_id)
    if lock:
        query = query.with_for_update(of=StudySession).execution_options(populate_existing=True)
    return await session.scalar(query)


async def _get_debrief_session(session: AsyncSession, ws_id: int, debrief_id: int | None, *, lock=False):
    if not debrief_id:
        raise ValueError("请先导入面试记录。")
    sess_row = await _read_session(session, ws_id, int(debrief_id), lock=lock)
    if sess_row is None or "interview_debrief" not in (sess_row.context or {}):
        raise ValueError("没有找到这条面试复盘记录。")
    return sess_row, dict(sess_row.context["interview_debrief"])


def _question_code(ws_id, debrief_id, company, role, round_label, question):
    # Keep the same identity when the user changes the order or subset of reviewed questions.
    identity = json.dumps([ws_id, debrief_id, company, role, round_label, question], ensure_ascii=False)
    return "Q-DB-" + hashlib.sha256(identity.encode()).hexdigest()[:24]


def _reviewed(item):
    # Voting neither changes what was reviewed nor authorizes a new batch.
    return {k: v for k, v in item.items() if k != "feedback"}


def _audited(state):
    provenance = state.get("audit_provenance") or {}
    return provenance.get("audit_contract") == "grounded_v2" and provenance.get("degraded") is False


async def _new_questions(session, ws_id, debrief_id, company, role, round_label, items):
    unique = {}
    for item in items:
        code = _question_code(ws_id, debrief_id, company, role, round_label, item["question"].strip())
        unique.setdefault(code, item)
    existing = set(await session.scalars(select(Question.short_code).where(
        Question.workspace_id == ws_id, Question.short_code.in_(unique.keys()),
    )))
    return {code: item for code, item in unique.items() if code not in existing}


async def _commit_debrief_batch(session: AsyncSession, invocation: Any, now: datetime) -> dict[str, Any]:
    args = dict(invocation.arguments_json or {})
    ws_id, debrief_id = invocation.workspace_id, args.get("debrief_id")
    if args.get("audit_contract") != "grounded_v2":
        raise ValueError("历史复盘审批仅供查看，请重新运行模型审计后提交")
    company, role, round_label = args["company"], args["role"], args["round_label"]
    items = list(args.get("selected_items") or [])
    try:
        _, state = await _get_debrief_session(session, ws_id, debrief_id, lock=True)
    except ValueError as exc:
        raise HTTPException(409, "这份复盘已删除，请重新导入。") from exc
    current = {it["id"]: _reviewed(it) for it in state.get("audit_items") or []}
    if (not items or not _audited(state)
            or any(current.get(it["id"]) != _reviewed(it) for it in items)):
        raise HTTPException(409, "复盘结果已更新，请核对最新结果后重新选题。")
    # Approval holds the workspace lock. Check again before writing anything.
    fresh = await _new_questions(session, ws_id, debrief_id, company, role, round_label, items)
    if len(fresh) != len(items):
        raise HTTPException(409, "部分题目已保存，请重新核对选题。")
    today = now.astimezone(LOCAL_TZ).date()

    created_q_ids: list[int] = []
    created_links = 0
    retest_root_ids: list[int] = []
    tags = [t for t in (role, round_label, "面经真题") if t]
    for code, item in fresh.items():
        question = str(item["question"]).strip()
        advice = str(item.get("script_90s") or item.get("reason") or "")
        q_row = Question(
            short_code=code, workspace_id=ws_id, source_type=SOURCE_PRIVATE,
            title=question[:500], qtype="open", topic="面试复盘",
            company=company, role=role or None, tags=tags + [DEBRIEF_LABELS[item["color"]]],
            rubric={"points": [{"title": "面试复盘建议", "detail": advice}]},
            answer_html=f"<p>{html.escape(advice)}</p>",
            generation_meta={"source": "interview_debrief", "debrief_id": debrief_id, "role": role,
                             "round_label": round_label, "audit_color": item["color"]},
        )
        session.add(q_row)
        await session.flush()
        created_q_ids.append(q_row.id)

        links = list(item.get("evidence_links") or [])
        dst_kind, dst_id = (str(links[0]["kind"]), str(links[0]["id"])) if links else ("debrief_session", str(debrief_id))
        stmt = (
            pg_insert(KnowledgeLink)
            .values(
                workspace_id=ws_id, src_kind="question", src_id=str(q_row.id),
                dst_kind=dst_kind, dst_id=dst_id, relation="asked_in",
                provenance="debrief_commit", confidence=1.0,
                meta={"company": company, "role": role, "round_label": round_label, "debrief_id": debrief_id},
            )
            .on_conflict_do_nothing(constraint="uq_knowledge_links_edge")
        )
        await session.execute(stmt)
        created_links += 1

        if item.get("color") in ("yellow", "red") or not retest_root_ids:
            root = LearningTask(
                workspace_id=ws_id, skill_id=q_row.skill_id, title=f"复盘强化：{q_row.title[:120]}",
                kind=LearningTask.KIND_PRACTICE, why=str(item.get("reason") or "真实面试复盘补漏"),
                source_criterion=DEBRIEF_LABELS[item["color"]], status=LearningTask.STATUS_PENDING,
                due_date=today, est_minutes=20, acceptance="独立脱稿口述 90 秒重构版本。",
            )
            session.add(root)
            await session.flush()
            retest_root_ids.append(root.id)
            for r_no, offset in enumerate((1, 3, 7), 1):
                session.add(
                    LearningTask(
                        workspace_id=ws_id, skill_id=q_row.skill_id,
                        title=f"{offset}天后复测：{q_row.title[:100]}", kind=LearningTask.KIND_RETEST,
                        why="面经薄弱项 1/3/7 天延迟复测", retest_of=root.id, retest_round=r_no,
                        status=LearningTask.STATUS_PENDING, due_date=today + timedelta(days=offset), est_minutes=15,
                    )
                )
    await session.flush()
    return {
        "ok": True,
        "question_ids": created_q_ids,
        "knowledge_links_created": created_links,
        "learning_task_ids": retest_root_ids,
        "client_effects": [{"type": "refresh_plan"}, {"type": "refresh_bank"}],
    }


def register_debrief_runtime_hooks() -> None:
    """Register M3 debrief HITL committer outside plugin import cycles."""
    from app.ai.harness.tools.hitl import register_hitl_committer

    register_hitl_committer("debrief_batch_commit", _commit_debrief_batch)


async def run_debrief_action(
    action: str,
    session: AsyncSession,
    ctx: Any,
    params: Any = None,
    *,
    llm_adapter: Any = None,
    llm_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Dispatch M3 Post-Interview Debrief actions."""
    register_debrief_runtime_hooks()
    args = params if isinstance(params, DebriefActionArgs) else DebriefActionArgs.model_validate(params or {})
    ws_id = _ctx_ws_id(ctx)
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        raise ValueError("Workspace not found")
    adp = llm_adapter or getattr(ctx, "llm_adapter", None)
    cfg = llm_config or getattr(ctx, "llm_config", None)

    if action in {"import_transcript", "commit"}:
        if scrub_chat_secrets("\n".join((args.company, args.role, args.round_label))).redacted:
            return {"ok": False, "error_code": "RAW_SECRET_REJECTED", "message": "请先移除面试信息中的敏感凭据。"}

    if action == "import_transcript":
        return await _import_transcript(session, ws, ctx, args)

    sess_row, state = await _get_debrief_session(
        session, ws_id, args.debrief_id or args.session_id, lock=action in ("swap_speakers", "feedback"),
    )
    if action == "status":
        return {"ok": True, "debrief_id": sess_row.id, **state}

    if action == "swap_speakers":
        turns = [
            {**t, "speaker": "candidate" if t["speaker"] == "interviewer" else "interviewer"}
            for t in (state.get("turns") or [])
        ]
        qa_items = _extract_qa_items(turns, entry_type=str(state.get("entry_type") or "transcript"))
        state["turns"], state["qa_items"], state["audit_items"] = turns, qa_items, []
        state.pop("audit_provenance", None)
        sess_row.context = {**(sess_row.context or {}), "interview_debrief": state}
        await session.flush()
        return {"ok": True, "debrief_id": sess_row.id, "turns": turns, "qa_items": qa_items}

    if action == "audit":
        cards = (await session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == ws_id))).all()
        memories = (await session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == ws_id, MemoryItem.status == MemoryItem.STATUS_ACTIVE))).all()
        snippets = collect_evidence_snippets(list(cards), list(memories))
        audit_items, prov = await execute_debrief_audit(
            session,
            ws_id,
            qa_items=list(state.get("qa_items") or []),
            snippets=snippets,
            company=str(state.get("company") or args.company or ""),
            role=str(state.get("role") or args.role or ""),
            llm_adapter=adp,
            llm_config=cfg,
        )
        # A different tab may have imported another transcript during inference.
        sess_row, current = await _get_debrief_session(session, ws_id, sess_row.id, lock=True)
        if current != state:
            return {"ok": False, "message": "面试记录已更新，请核对最新内容后重新复盘。"}
        # The model sees compact turn indices. UI selections must identify this specific
        # review, so a stale tab cannot vote for or submit a newer review's first item.
        review = uuid4().hex
        audit_items = [{**it, "id": f"{review}-{it['id']}"} for it in audit_items]
        state["audit_items"] = audit_items
        state["audit_provenance"] = prov
        sess_row.context = {**(sess_row.context or {}), "interview_debrief": state}
        await session.flush()
        return {"ok": True, "debrief_id": sess_row.id, "audit_items": audit_items, **prov}

    if action == "feedback":
        if not _audited(state):
            return {"ok": False, "message": "历史复盘记录仅供查看。"}
        items = [dict(it) for it in state.get("audit_items") or []]
        updated = False
        for it in items:
            if it["id"] == args.item_id:
                it["feedback"] = args.rating
                updated = True
        if not updated:
            return {"ok": False, "message": "复盘已更新，请核对最新结果后重新反馈。"}
        state["audit_items"] = items
        sess_row.context = {**(sess_row.context or {}), "interview_debrief": state}
        pack_id = resolve_pack_id_for_workspace(ws)
        cid = hashlib.sha256(f"debrief:{ws_id}".encode()).hexdigest()[:24]
        session.add(TelemetryEvent(
            client_id=cid, event="debrief.flex_feedback", page="/debrief",
            props={"debrief_id": sess_row.id, "item_id": args.item_id, "rating": args.rating, "pack_id": pack_id},
        ))
        await session.flush()
        return {"ok": True, "debrief_id": sess_row.id, "item_id": args.item_id, "rating": args.rating}

    if action == "commit":
        if not _audited(state):
            return {"ok": False, "message": "请先完成新的模型审计；历史及未审计记录仅供查看。"}
        all_items = list(state.get("audit_items") or [])
        sel_set = set(args.selected_item_ids)
        chosen = [_reviewed(it) for it in all_items if it["id"] in sel_set]
        if not chosen or len(chosen) != len(sel_set):
            return {"ok": False, "message": "选题已变化，请核对最新复盘结果后重试。"}
        pack_id = resolve_pack_id_for_workspace(ws)
        from app.ai.harness.tools.generic.errors import build_policy_principal, build_runtime_capabilities, persist_policy_proposal, resolve_pack_contract
        from app.ai.harness.tools.registry import AgentToolContext

        tool_ctx = AgentToolContext(
            workspace_id=ws_id, session_id=sess_row.id, is_owner=bool(getattr(ctx, "is_owner", False)),
            channel=getattr(ctx, "channel", "web") or "web", is_demo=bool(getattr(ctx, "is_demo", False)), pack_id=pack_id,
        )
        decision = PolicyEngine().decide(
            build_policy_principal(tool_ctx), build_runtime_capabilities(tool_ctx), resolve_pack_contract(tool_ctx),
            PolicyTarget(name="debrief_batch_commit", risk="T2", undo_supported=False),
        )
        company = args.company.strip() or state.get("company") or "面经来源"
        role = args.role.strip() or state.get("role") or ""
        round_label = args.round_label.strip() or state.get("round_label") or "复盘真题"
        fresh = await _new_questions(session, ws_id, sess_row.id, company, role, round_label, chosen)
        if not fresh:
            return {"ok": False, "message": "所选题目已经保存，可在个人题库查看。"}
        skipped = len(chosen) - len(fresh)
        chosen = list(fresh.values())
        notice = f"已跳过 {skipped} 道重复题。" if skipped else ""
        res = await persist_policy_proposal(
            session, ctx=tool_ctx, tool_name="debrief_batch_commit", decision=decision,
            title="保存面试题并安排复测",
            summary=f"{notice}将 {len(chosen)} 道题保存到个人题库（{company} · {round_label}），关联复盘证据，并在第 1、3、7 天安排复测。",
            arguments={"audit_contract": "grounded_v2", "debrief_id": sess_row.id,
                       "company": company, "role": role, "round_label": round_label, "selected_items": chosen},
            diff_fields=[{"label": "本次选题", "before": "未保存", "after": f"新增 {len(chosen)} 题"}],
        )
        block = dict(res.get("_ui_proposal_block") or {})
        if block.get("status") == "REJECTED":
            return {"ok": False, "message": "这次选题已驳回。重新复盘后可以再次提交。"}
        inv_id = res["invocation_id"]
        return {
            **block,
            "ok": True,
            "status": "pending_approval",
            "invocation_id": inv_id,
            "tool_proposal": {**block, "invocation_id": inv_id},
        }

    raise ValueError(f"Unsupported interview_debrief action: {action}")


def _make_debrief_handler(action_name: str):
    async def _handler(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
        return await run_debrief_action(action_name, session, ctx, params)

    return _handler


INTERVIEW_DEBRIEF_WORKFLOW_SPEC = WorkflowSpec(
    name="interview_debrief",
    description="真实面后 3 入口导入、说话人纠偏、三色证据审计与批量入库复测（M3）。",
    actions={
        act: OpSpec(name=act, args_model=DebriefActionArgs, risk="T2" if act == "commit" else ("T0" if act in ("audit", "status") else "T1"), handler=_make_debrief_handler(act))
        for act in ("import_transcript", "swap_speakers", "audit", "feedback", "commit")
    },
)
