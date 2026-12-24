"""Declarative Tier-A CapabilityPlugin registration for the Question Bank domain (`BANK_PLUGIN`)."""
from __future__ import annotations

from typing import Any, Literal
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import CapabilityPlugin, OpSpec, ResourceKind
from app.domains.bank.practice import visible_question_workspace_clause
from app.models import ExamQuestion, Question, Skill
from app.models.question import SOURCE_PRIVATE


class QuestionItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: int
    short_code: str
    title: str
    topic: str
    qtype: str
    difficulty: int
    canonical_question_id: int | None = None


class QuestionProposeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    title: str = Field(min_length=6, max_length=500)
    topic: str = Field(min_length=1, max_length=64)
    qtype: Literal["open", "code", "mcq"] = "open"
    difficulty: int = Field(default=3, ge=1, le=5)
    key_points: list[str] = Field(min_length=1, max_length=6)

    @field_validator("key_points")
    @classmethod
    def _clean_points(cls, value: list[str]) -> list[str]:
        cleaned = [pt.strip()[:240] for pt in value if pt.strip()]
        if not cleaned:
            raise ValueError("key_points 至少需要一条评分要点。")
        return cleaned[:6]


class QuestionMergeArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    source_id: int | None = Field(default=None, gt=0)
    target_id: int | None = Field(default=None, gt=0)
    source_short_code: str | None = Field(default=None, min_length=1, max_length=32)
    target_short_code: str | None = Field(default=None, min_length=1, max_length=32)


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


def _serialize_question(q: Question) -> dict[str, Any]:
    return {
        "id": q.id,
        "short_code": q.short_code,
        "workspace_id": q.workspace_id,
        "title": q.title,
        "qtype": q.qtype,
        "topic": q.topic,
        "skill_key": q.skill.key if q.skill else None,
        "difficulty": q.difficulty,
        "company": q.company,
        "source_type": q.source_type,
        "tags": q.tags or [],
        "canonical_question_id": q.canonical_question_id,
    }


async def list_questions_res(session: AsyncSession, ctx: Any, filters: dict[str, Any] | None = None, **_kw: Any) -> list[dict[str, Any]]:
    f = filters or {}
    ws_id = _ws_id(ctx)
    stmt = select(Question).where(visible_question_workspace_clause(ws_id))
    if f.get("topic"):
        stmt = stmt.where(Question.topic == str(f["topic"]).strip().lower())
    if f.get("query") or f.get("q"):
        term = str(f.get("query") or f.get("q")).strip()
        stmt = stmt.where(Question.title.icontains(term, autoescape=True))
    limit = max(1, min(int(f.get("limit") or 30), 100))
    rows = (await session.scalars(stmt.order_by(Question.id.desc()).limit(limit))).all()
    return [_serialize_question(q) for q in rows]


async def get_question_res(session: AsyncSession, ctx: Any, resource_id: Any) -> dict[str, Any] | None:
    ws_id = _ws_id(ctx)
    stmt = select(Question).where(visible_question_workspace_clause(ws_id))
    if isinstance(resource_id, int) or (isinstance(resource_id, str) and resource_id.isdigit()):
        stmt = stmt.where(Question.id == int(resource_id))
    else:
        stmt = stmt.where(Question.short_code == str(resource_id).strip())
    q = await session.scalar(stmt)
    return _serialize_question(q) if q is not None else None


async def propose_question_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, QuestionProposeArgs) else QuestionProposeArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    short_code = f"HITL-{uuid4().hex[:10].upper()}"
    matched_skill_id = await session.scalar(
        select(Skill.id).where(func.lower(Skill.key) == args.topic.lower()).limit(1)
    )
    q_row = Question(
        short_code=short_code,
        workspace_id=ws_id,
        title=args.title,
        qtype=args.qtype,
        topic=args.topic.lower()[:64],
        skill_id=matched_skill_id,
        difficulty=args.difficulty,
        source_type=SOURCE_PRIVATE,
        rubric={
            "points": [{"title": pt, "detail": ""} for pt in args.key_points],
            "key_points": list(args.key_points),
            "max_points": 5.0,
            "calibration_status": "UNCALIBRATED",
        },
        tags=["hitl-practice", args.topic.lower()[:32]],
        generation_meta={
            "assessment_use": "PRACTICE_ONLY",
            "origin": "plugin_propose",
            "rubric_calibration_status": "UNCALIBRATED",
        },
    )
    session.add(q_row)
    await session.flush()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync_after_commit

    schedule_workspace_asset_sync_after_commit(session, ws_id)
    return {
        "ok": True,
        "summary": f"已添加练习草稿题 {q_row.short_code}（PRACTICE_ONLY）",
        "target_ref": f"question:{q_row.id}",
        "before": {"question_id": q_row.id},
        "after": _serialize_question(q_row),
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_propose_question(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    qid = before.get("question_id")
    if qid:
        row = await session.scalar(
            select(Question).where(Question.id == int(qid), Question.workspace_id == _ws_id(ctx))
        )
        if row is not None:
            used = await session.scalar(select(ExamQuestion.id).where(ExamQuestion.question_id == row.id).limit(1))
            if used is None:
                await session.delete(row)
                await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


async def _find_own_question(
    session: AsyncSession,
    ws_id: int,
    *,
    qid: int | None,
    short_code: str | None,
) -> Question | None:
    stmt = select(Question).where(Question.workspace_id == ws_id)
    if qid is not None:
        return await session.scalar(stmt.where(Question.id == qid).with_for_update(of=Question))
    if short_code:
        return await session.scalar(stmt.where(Question.short_code == short_code.strip()).with_for_update(of=Question))
    return None


async def merge_question_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, QuestionMergeArgs) else QuestionMergeArgs.model_validate(params)
    ws_id = _ws_id(ctx)
    src = await _find_own_question(session, ws_id, qid=args.source_id, short_code=args.source_short_code)
    if src is None:
        raise ValueError("待合并的源题目不存在或不属于当前工作区。")
    if src.canonical_question_id is not None:
        raise ValueError(f"题目 {src.short_code} 已经是其他题目的变体。")
    tgt_stmt = select(Question).where(visible_question_workspace_clause(ws_id))
    if args.target_id is not None:
        tgt = await session.scalar(tgt_stmt.where(Question.id == args.target_id))
    elif args.target_short_code:
        tgt = await session.scalar(tgt_stmt.where(Question.short_code == args.target_short_code.strip()))
    else:
        tgt = None
    if tgt is None:
        raise ValueError("目标主题目不存在或不可访问。")
    if tgt.id == src.id:
        raise ValueError("题目不能合并到自身。")
    if tgt.canonical_question_id == src.id:
        raise ValueError("目标题目已指向当前题目，不能循环合并。")
    before = {"question_id": src.id, "prev_canonical_question_id": src.canonical_question_id}
    src.canonical_question_id = tgt.id
    await session.flush()
    from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync_after_commit

    schedule_workspace_asset_sync_after_commit(session, ws_id)
    return {
        "ok": True,
        "summary": f"已将重复题 {src.short_code} 合并为 {tgt.short_code} 的变体",
        "target_ref": f"question:{src.id}",
        "before": before,
        "after": {"question_id": src.id, "short_code": src.short_code, "canonical_question_id": tgt.id, "target_short_code": tgt.short_code},
        "client_effects": [{"type": "refresh_context"}],
    }


async def undo_merge_question(session: AsyncSession, ctx: Any, before: dict[str, Any]) -> dict[str, Any]:
    qid = before.get("question_id")
    if qid:
        row = await session.scalar(
            select(Question).where(Question.id == int(qid), Question.workspace_id == _ws_id(ctx)).with_for_update(of=Question)
        )
        if row is not None:
            row.canonical_question_id = before.get("prev_canonical_question_id")
            await session.flush()
    return {"ok": True, "client_effects": [{"type": "refresh_context"}]}


BANK_PLUGIN = CapabilityPlugin(
    id="bank",
    description="Question bank discovery, HITL practice question creation, and duplicate question merge.",
    resources=(
        ResourceKind(
            kind="question",
            description="工作区与公共题库题目（支持检索、T2 提案出题与重复题合并）。",
            item_model=QuestionItemModel,
            list_handler=list_questions_res,
            get_handler=get_question_res,
            ops={
                "propose": OpSpec(
                    name="propose",
                    args_model=QuestionProposeArgs,
                    risk="T2",
                    handler=propose_question_op,
                    undo=undo_propose_question,
                    description="提案新增一道工作区私有练习题（T2 审批生效）。",
                ),
                "merge": OpSpec(
                    name="merge",
                    args_model=QuestionMergeArgs,
                    risk="T2",
                    handler=merge_question_op,
                    undo=undo_merge_question,
                    description="将重复题合并为指定主题目变体（T2 审批并支持撤销）。",
                ),
            },
        ),
    ),
)
