"""One StudySession cursor and one durable chat receipt per accepted practice turn."""
from __future__ import annotations

import hashlib
import json
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.workflow.voice_interviewer import SYSTEM_TEXT_SHA256, interview_voice_turn
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.billing import BillingScope
from app.models import Exam, StudyMessage, StudySession
from app.platform.security.chat_secret_guard import scrub_chat_secrets


class VoiceConflict(ValueError):
    """A caller must reload the accepted cursor before continuing."""


def current_query(workspace_id: int):
    return select(StudySession).where(
        StudySession.workspace_id == workspace_id,
        StudySession.status == "active",
        StudySession.hidden_at.is_(None),
        StudySession.context["voice_mock"]["status"].astext.in_(("active", "paused", "finishing", Exam.STATUS_SUBMITTED)),
    ).order_by(StudySession.updated_at.desc(), StudySession.id.desc()).limit(1)


def elapsed(vm: dict, now: datetime) -> float:
    seconds = float(vm.get("elapsed_seconds") or 0)
    if vm["status"] == "active" and vm.get("running_since"):
        seconds += max(0, (now - datetime.fromisoformat(vm["running_since"])).total_seconds())
    return seconds


def tick(vm: dict, now: datetime) -> None:
    vm["elapsed_seconds"] = elapsed(vm, now)
    vm["running_since"] = now.isoformat() if vm["status"] == "active" else None


def snapshot(row: StudySession, vm: dict) -> dict:
    # Keep prompt material, previous answers and model internals out of the wire state.
    idx = int(vm.get("current_question_index", 0))
    agenda = vm["agenda_items"]
    item = agenda[idx] if 0 <= idx < len(agenda) else {}
    state = {k: vm.get(k) for k in (
        "status", "exam_id", "version", "duration_minutes", "base_duration_minutes",
        "current_question_index", "turns_count", "valid_qa_count", "should_finish",
        "last_turn_id", "generation_mode", "degraded_reason", "paused_at", "hint", "hint_requested",
    )}
    state.update(
        version=vm.get("version", 0), question_count=len(agenda),
        elapsed_seconds=elapsed(vm, datetime.now(timezone.utc)),
    )
    return {
        "ok": True, "session_id": row.id, "exam_id": vm["exam_id"], "state": state,
        "status": vm["status"], "duration_minutes": vm["duration_minutes"],
        "interviewer_text": vm.get("interviewer_text", item.get("title", "")),
        "exhibit": item.get("exhibit"), "prefix_sha256": vm.get("system_text_sha256"),
        "generation_mode": vm.get("generation_mode", "agenda"),
        "degraded_reason": vm.get("degraded_reason"),
        "grounding": vm.get("grounding_snapshot"),
    }


def _signature(action: str, args: Any) -> str:
    data = [action, args.expected_version, args.transcript, args.raw_transcript, args.corrections]
    return hashlib.sha256(json.dumps(data, sort_keys=True).encode()).hexdigest()


async def replay(session: AsyncSession, row: StudySession, vm: dict, action: str, args: Any) -> dict | None:
    if not args.turn_id or args.expected_version is None:
        raise ValueError("请携带本轮编号和题目版本。")
    previous = await session.scalar(select(StudyMessage).where(
        StudyMessage.session_id == row.id, StudyMessage.request_id == f"voice:{args.turn_id}",
        StudyMessage.role == "assistant",
    ))
    if previous:
        if (previous.coach or {}).get("voice_signature") != _signature(action, args):
            raise VoiceConflict("本轮编号已用于另一份回答。")
        return previous.coach["voice_receipt"]
    if action == "turn" and not args.transcript.strip():
        raise ValueError("回答不能为空。")
    if action == "stuck" and vm.get("hint_requested"):
        raise VoiceConflict("本题已请求过提示。")
    if args.expected_version != vm.get("version", 0):
        raise VoiceConflict("练习进度已更新，请核对当前题目。")
    if vm["status"] != "active" or vm.get("should_finish") or row.status != "active":
        raise VoiceConflict("本场练习已暂停或结束。")
    if elapsed(vm, datetime.now(timezone.utc)) >= vm["duration_minutes"] * 60:
        raise VoiceConflict("练习时间已到，请延长时间或结束练习。")
    return None


async def claim_model_call(session: AsyncSession, row: StudySession, vm: dict, action: str, args: Any) -> None:
    """Commit before leaving the database. A lost result can only resume as text practice."""
    vm["model_claim"] = {"turn_id": args.turn_id, "signature": _signature(action, args)}
    row.context = {**row.context, "voice_mock": vm}
    await session.commit()


async def accept_turn(
    session: AsyncSession, row: StudySession, exam: Exam, vm: dict,
    action: str, args: Any, *, llm_config: dict, blueprint: dict, habits: list, save_revision,
) -> dict:
    hint = action == "stuck"
    text = scrub_chat_secrets(args.transcript.strip()).scrubbed_text
    raw = scrub_chat_secrets(args.raw_transcript.strip()).scrubbed_text or text
    if not hint and not text:
        raise ValueError("回答不能为空。")
    idx = int(vm["current_question_index"])
    if not 0 <= idx < len(vm["agenda_items"]):
        raise VoiceConflict("题单已经答完。")
    item = vm["agenda_items"][idx]
    order = item.get("order_no")
    claim = vm.pop("model_claim", None)
    if claim and (claim["turn_id"] != args.turn_id or claim["signature"] != _signature(action, args)):
        raise VoiceConflict("先前的模型调用结果未知。请用原草稿重试，或结束本场练习。")
    tick(vm, datetime.now(timezone.utc))
    result = await interview_voice_turn(
        vm, text, elapsed_seconds=vm["elapsed_seconds"], blueprint=blueprint,
        habits=habits, adapter=AgentAdapter(), llm_config=llm_config, hint=hint,
        billing_scope=BillingScope(row.workspace_id, f"voice_mock:{exam.id}:{action}"),
        candidate_context=vm.get("candidate_context") if isinstance(vm.get("candidate_context"), dict) else None,
    )
    response = result.interviewer_text
    meta: dict[str, Any] = {}
    if hint:
        vm.update(hint=response, hint_requested=True)
        if response:
            vm["agenda_items"] = [dict(entry, assisted=True) if i == idx else entry
                                  for i, entry in enumerate(vm["agenda_items"])]
            if order is not None:
                vm["assisted_order_nos"] = sorted({*vm.get("assisted_order_nos", []), order})
        meta.update(hint=response, assisted=bool(response), order_no=order)
    else:
        if item.get("is_calibration") and order is not None:
            eq = next(e for e in exam.questions if e.order_no == order)
            # Multiple probes belong to the same question. Preserve the first answer too.
            prior = vm["cal_answers"].get(str(order), {})
            original = "\n".join(filter(None, [prior.get("raw_transcript"), raw]))
            revision = await save_revision(session, eq, original)
            vm["cal_answers"] = {**vm["cal_answers"], str(order): {
                "raw_transcript": original, "transcript": "\n".join(filter(None, [prior.get("transcript"), text])),
                "corrections": [*prior.get("corrections", []), *args.corrections],
                "answer_revision_id": revision.id,
            }}
        director = result.director
        assert director is not None
        log = {
            "turn_id": args.turn_id, "block_id": item["block_id"], "title": item["title"],
            "order_no": order, "assisted": bool(item.get("assisted")),
            "question": vm.get("interviewer_text", item["title"]), "transcript": text,
            "interviewer_text": response, "generation_mode": result.generation_mode,
            "answer_quote": result.answer_quote, "tokens_used": result.tokens_used,
        }
        vm = {**director.state, "cal_answers": vm["cal_answers"], "turn_logs": [*vm["turn_logs"], log],
              "interviewer_text": response, "should_finish": director.should_finish,
              "candidate_context": vm.get("candidate_context"), "grounding_snapshot": vm.get("grounding_snapshot"),
              "hint": None, "hint_requested": bool(vm.get("hint_requested")) and director.action == "probe_deeper"}
        meta.update(action=director.action, should_finish=director.should_finish,
                    turn_directives={"voice_mock_clock": director.tail_clock_directive})
    vm.update(version=args.expected_version + 1, last_turn_id=args.turn_id,
              generation_mode=result.generation_mode,
              system_text_sha256=SYSTEM_TEXT_SHA256 if result.generation_mode == "llm" else None,
              degraded_reason="unconfirmed" if llm_config.get("source") == "unconfirmed" else result.degraded_reason)
    receipt = {**snapshot(row, vm), **meta, "turn_id": args.turn_id, "tokens_used": result.tokens_used,
               "answer_quote": result.answer_quote}
    shared = dict(session_id=row.id, request_id=f"voice:{args.turn_id}", action="interview", status="completed")
    session.add(StudyMessage(**shared, role="user", content="请给我提示。" if hint else text))
    session.add(StudyMessage(
        **shared, role="assistant", content=response or ("提示暂不可用。" if hint else "本场题单已结束。"),
        coach={"voice_signature": _signature(action, args), "voice_receipt": receipt},
    ))
    row.context = {**row.context, "voice_mock": vm}
    await session.flush()
    return receipt
