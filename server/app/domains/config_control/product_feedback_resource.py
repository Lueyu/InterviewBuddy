"""Chat-callable `product_feedback` ResourceKind routing user bug/UX reports into `eval_feedback_snapshots`."""
from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import OpSpec, ResourceKind
from app.ai.telemetry.diagnostics import redact_sensitive_payload, redact_sensitive_text
from app.models import Workspace
from app.models.eval import EvalFeedbackSnapshot

PRODUCT_FEEDBACK_CATEGORIES = ("bug", "ux", "voice_tts", "feature", "other")


class ProductFeedbackItemModel(BaseModel):
    model_config = ConfigDict(extra="forbid")

    id: int
    status: str
    category: str | None = None
    reason_tag: str | None = None
    route: str
    note: str | None = None
    created_at: str | None = None


class ProductFeedbackCreateArgs(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    category: Literal["bug", "ux", "voice_tts", "feature", "other"] = "ux"
    note: str = Field(min_length=4, max_length=1500)
    route: str | None = Field(default=None, max_length=200)
    reason_tag: str | None = Field(default=None, max_length=48)


def _ws_id(ctx: Any) -> int:
    return int(ctx.workspace_id)


async def list_product_feedback_res(
    session: AsyncSession,
    ctx: Any,
    filters: dict[str, Any] | None = None,
    **_kw: Any,
) -> list[dict[str, Any]]:
    f = filters or {}
    raw_limit = f.get("limit") if f.get("limit") is not None else _kw.get("limit", 10)
    try:
        limit = max(1, min(int(raw_limit), 20))
    except (TypeError, ValueError):
        limit = 10
    stmt = (
        select(EvalFeedbackSnapshot)
        .where(
            EvalFeedbackSnapshot.workspace_id == _ws_id(ctx),
            EvalFeedbackSnapshot.source_kind == "global_feedback",
        )
        .order_by(EvalFeedbackSnapshot.created_at.desc(), EvalFeedbackSnapshot.id.desc())
        .limit(limit)
    )
    if f.get("status"):
        stmt = stmt.where(EvalFeedbackSnapshot.status == str(f["status"]).upper())
    rows = (await session.scalars(stmt)).all()
    out: list[dict[str, Any]] = []
    for row in rows:
        ctx_sum = row.context_summary if isinstance(row.context_summary, dict) else {}
        out.append({
            "id": int(row.id),
            "status": str(row.status),
            "category": ctx_sum.get("category"),
            "reason_tag": row.reason_tag,
            "route": row.route,
            "note": row.note,
            "created_at": row.created_at.isoformat() if row.created_at else None,
        })
    return out


async def get_product_feedback_res(
    session: AsyncSession,
    ctx: Any,
    resource_id: Any,
) -> dict[str, Any] | None:
    try:
        snap_id = int(str(resource_id).strip())
    except (TypeError, ValueError):
        return None
    row = await session.scalar(
        select(EvalFeedbackSnapshot).where(
            EvalFeedbackSnapshot.id == snap_id,
            EvalFeedbackSnapshot.workspace_id == _ws_id(ctx),
            EvalFeedbackSnapshot.source_kind == "global_feedback",
        )
    )
    if row is None:
        return None
    ctx_sum = row.context_summary if isinstance(row.context_summary, dict) else {}
    return {
        "id": int(row.id),
        "status": str(row.status),
        "category": ctx_sum.get("category"),
        "reason_tag": row.reason_tag,
        "route": row.route,
        "note": row.note,
        "created_at": row.created_at.isoformat() if row.created_at else None,
    }


async def create_product_feedback_op(
    session: AsyncSession,
    ctx: Any,
    params: Any,
) -> dict[str, Any]:
    args = params if isinstance(params, ProductFeedbackCreateArgs) else ProductFeedbackCreateArgs.model_validate(params or {})
    ws = await session.get(Workspace, _ws_id(ctx))
    if ws is None:
        raise ValueError("工作区不存在。")

    safe_note = redact_sensitive_text(args.note, max_bytes=2000).strip()[:2000]
    if not safe_note:
        raise ValueError("产品反馈内容不能为空。")

    raw_sid = getattr(ctx, "session_id", None)
    session_id = int(raw_sid) if isinstance(raw_sid, int) and not isinstance(raw_sid, bool) and raw_sid > 0 else None
    default_route = f"/chat/{session_id}" if session_id is not None else "/chat"
    raw_route = (args.route or default_route).strip() or default_route
    route = redact_sensitive_text(raw_route, max_bytes=255).strip()[:255] or default_route
    raw_tag = (args.reason_tag or f"chat_{args.category}").strip()
    reason_tag = redact_sensitive_text(raw_tag, max_bytes=48).strip()[:48] or None

    raw_ctx: dict[str, Any] = {
        "channel": "chat_tool",
        "category": args.category,
        **({"session_id": session_id} if session_id is not None else {}),
    }
    safe_ctx = redact_sensitive_payload(raw_ctx, max_str_bytes=2048)
    if not isinstance(safe_ctx, dict):
        safe_ctx = {"channel": "chat_tool", "category": args.category}

    row = EvalFeedbackSnapshot(
        workspace_id=ws.id,
        is_eval=bool(getattr(ws, "is_eval", False)),
        source_kind="global_feedback",
        session_id=session_id,
        message_id=None,
        trace_id=None,
        route=route,
        viewport="chat_tool",
        reason_tag=reason_tag,
        note=safe_note,
        context_summary=safe_ctx,
        status="NEW",
    )
    session.add(row)
    await session.flush()
    await session.commit()
    await session.refresh(row)
    return {
        "ok": True,
        "id": int(row.id),
        "snapshot_id": int(row.id),
        "feedback_status": row.status,
        "category": args.category,
        "route": row.route,
        "summary": f"已登记产品反馈 #{row.id}（{args.category}），已进入统一缺陷与体验优化收件箱。",
    }


PRODUCT_FEEDBACK_RESOURCE = ResourceKind(
    kind="product_feedback",
    description=(
        "用户对 InterviewBuddy 产品本身的功能缺陷、交互体验、语音朗读/TTS、延迟或新功能建议的统一反馈收件箱"
        "（写入 eval_feedback_snapshots，勿将产品 Bug 误记入个人学习记忆 memory）。"
    ),
    item_model=ProductFeedbackItemModel,
    list_handler=list_product_feedback_res,
    get_handler=get_product_feedback_res,
    ops={
        "create": OpSpec(
            name="create",
            description="提交一条产品 Bug、体验问题（如语音音色/停顿/UI 卡顿）或功能建议到统一产品反馈收件箱。",
            args_model=ProductFeedbackCreateArgs,
            risk="T1",
            handler=create_product_feedback_op,
        ),
    },
)
