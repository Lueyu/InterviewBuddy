"""Trusted confirmation binding & strict mode-transition guards for `session.write_mode` (IB-08)."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from datetime import datetime, timedelta, timezone
from typing import Any, Literal
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import RuntimeCapabilities, WriteMode
from app.models import StudySession, ToolInvocation

MODE_RELAX_TTL_SECONDS = 600
MODE_RELAX_BINDING_KEY = "mode_relax_binding"
MODE_RELAX_MARKER = "#mrb:"
SESSION_WRITE_MODE_VERSION_KEY = "write_mode_version"
CONSUMED_RELAX_NONCES_KEY = "consumed_relax_nonces"
_MAX_CONSUMED_NONCES = 32


def normalize_write_mode(value: Any) -> WriteMode:
    raw = str(value or "normal").strip().lower()
    return "readonly" if raw == "readonly" else "normal"


def is_write_mode_relaxation(current_mode: Any, requested_value: Any) -> bool:
    """Return True iff the transition loosens a readonly lock back to writable mode."""
    return normalize_write_mode(current_mode) == "readonly" and normalize_write_mode(requested_value) != "readonly"


def is_write_mode_tightening(current_mode: Any, requested_value: Any) -> bool:
    """Return True iff the transition tightens mode into readonly."""
    return normalize_write_mode(current_mode) != "readonly" and normalize_write_mode(requested_value) == "readonly"


def strictest_write_mode(*modes: Any) -> WriteMode:
    """Return 'readonly' if any supplied mode is 'readonly', otherwise 'normal'."""
    for mode in modes:
        if normalize_write_mode(mode) == "readonly":
            return "readonly"
    return "normal"


def session_write_mode_risk(
    runtime: RuntimeCapabilities,
    payload: Mapping[str, Any] | None = None,
) -> Literal["T1", "T2"]:
    """Tightening to readonly is T1 (immediate); relaxing readonly -> normal requires T2 HITL."""
    target_val = (payload or {}).get("value")
    if is_write_mode_relaxation(runtime.session_write_mode, target_val):
        return "T2"
    return "T1"


def make_bound_tool_call_id(base_tool_call_id: str | None, nonce: str) -> str:
    clean_base = str(base_tool_call_id or "mode_relax").split(MODE_RELAX_MARKER, 1)[0].strip() or "mode_relax"
    max_prefix = 64 - len(MODE_RELAX_MARKER) - len(nonce)
    return f"{clean_base[:max(1, max_prefix)]}{MODE_RELAX_MARKER}{nonce}"


def extract_binding_nonce(tool_call_id: str | None) -> str | None:
    raw = str(tool_call_id or "")
    if MODE_RELAX_MARKER not in raw:
        return None
    nonce = raw.split(MODE_RELAX_MARKER, 1)[1].strip()
    return nonce or None


def build_mode_relax_binding(
    *,
    workspace_id: int,
    session_id: int | None,
    actor_account_id: int | None,
    actor_is_owner: bool,
    prior_mode: str,
    target_mode: str,
    resource_version: int,
    ttl_seconds: int = MODE_RELAX_TTL_SECONDS,
    now: datetime | None = None,
    nonce: str | None = None,
) -> dict[str, Any]:
    """Create a single-use, session/actor/version/TTL-bound confirmation contract for relaxing readonly mode."""
    issued = now if now is not None else datetime.now(timezone.utc)
    if issued.tzinfo is None:
        issued = issued.replace(tzinfo=timezone.utc)
    expires = issued + timedelta(seconds=max(1, int(ttl_seconds)))
    token = (nonce or uuid4().hex[:16]).strip()
    return {
        "workspace_id": int(workspace_id),
        "session_id": int(session_id) if session_id is not None else None,
        "actor_account_id": int(actor_account_id) if actor_account_id is not None else None,
        "actor_is_owner": bool(actor_is_owner),
        "prior_mode": normalize_write_mode(prior_mode),
        "target_mode": normalize_write_mode(target_mode),
        "resource_version": int(resource_version),
        "issued_at": issued.isoformat(),
        "expires_at": expires.isoformat(),
        "single_use_nonce": token,
    }


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip())
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def validate_mode_relax_binding(
    binding: Mapping[str, Any] | None,
    *,
    workspace_id: int,
    session_id: int | None,
    actor_account_id: int | None,
    channel: str,
    current_mode: str,
    target_mode: str,
    current_version: int,
    consumed_nonces: Sequence[str] = (),
    now: datetime | None = None,
) -> tuple[bool, str | None, str | None]:
    """Validate every confirmation binding invariant fail-closed."""
    if str(channel or "").strip().lower() != "web":
        return False, "APPROVAL_CHANNEL_FORBIDDEN", "解除只读模式仅允许在已鉴权的 Web 交互界面确认。"
    if not isinstance(binding, Mapping):
        return False, "READONLY_RELAX_CONFIRMATION_REQUIRED", "解除只读模式缺少可信交互确认提案，已拒绝直接放宽。"

    if binding.get("workspace_id") != int(workspace_id) or binding.get("session_id") != (
        int(session_id) if session_id is not None else None
    ):
        return False, "CONFIRMATION_SCOPE_MISMATCH", "确认提案绑定的工作区或会话与当前目标不一致。"

    bound_actor = binding.get("actor_account_id")
    cur_actor = int(actor_account_id) if actor_account_id is not None else None
    if bound_actor is not None and cur_actor != bound_actor:
        return False, "CONFIRMATION_ACTOR_MISMATCH", "确认提案仅限原发起主体批准，不能跨主体放宽只读模式。"
    if bound_actor is None and cur_actor is not None:
        return False, "CONFIRMATION_ACTOR_MISMATCH", "确认提案主体与当前操作主体不一致。"

    if normalize_write_mode(binding.get("prior_mode")) != normalize_write_mode(current_mode):
        return False, "MODE_STATE_CHANGED", "会话当前模式已变化，原放宽确认提案已失效。"
    if normalize_write_mode(binding.get("target_mode")) != normalize_write_mode(target_mode):
        return False, "MODE_STATE_CHANGED", "目标模式与原确认提案不一致。"

    try:
        bound_version = int(binding.get("resource_version"))  # type: ignore[arg-type]
    except (TypeError, ValueError):
        return False, "STALE_MODE_VERSION", "确认提案缺少有效的会话模式版本号。"
    if bound_version != int(current_version):
        return False, "STALE_MODE_VERSION", "会话只读状态版本已更新，旧确认提案已失效，请重新发起确认。"

    expires_at = _parse_iso_utc(binding.get("expires_at"))
    if expires_at is None:
        return False, "CONFIRMATION_EXPIRED", "确认提案缺少有效过期时间，已按安全策略拒绝。"
    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)
    if ref_now > expires_at:
        return False, "CONFIRMATION_EXPIRED", "解除只读确认提案已过期，请重新发起确认。"

    nonce = str(binding.get("single_use_nonce") or "").strip()
    if not nonce or nonce in set(consumed_nonces):
        return False, "CONFIRMATION_ALREADY_USED", "该确认提案已使用过或无效，不能重复重放。"

    return True, None, None


async def read_live_session_write_state(
    session: AsyncSession,
    workspace_id: int,
    session_id: int | None,
) -> tuple[WriteMode, int]:
    """Read authoritative `(write_mode, write_mode_version)` from PostgreSQL StudySession."""
    if session_id is None:
        return "normal", 0
    row = await session.scalar(
        select(StudySession).where(
            StudySession.id == int(session_id),
            StudySession.workspace_id == int(workspace_id),
        )
    )
    if row is None or not isinstance(row.context, Mapping):
        return "normal", 0
    raw_mode = row.context.get("write_mode") or row.context.get("session_write_mode") or "normal"
    raw_ver = row.context.get(SESSION_WRITE_MODE_VERSION_KEY)
    version = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) and raw_ver >= 0 else 0
    return normalize_write_mode(raw_mode), version


async def verify_and_consume_write_mode_relaxation(
    session: AsyncSession,
    ctx: Any,
    *,
    session_row: StudySession,
    prev_mode: str,
    target_mode: str,
    now: datetime | None = None,
) -> tuple[int, str, list[str]]:
    """Verify a pending, bound, unexpired, unused HITL ToolInvocation before relaxing readonly mode."""
    ws_id = int(getattr(ctx, "workspace_id"))
    sid = getattr(ctx, "session_id", None)
    sid_int = int(sid) if sid is not None else None
    channel = str(getattr(ctx, "channel", "") or "")
    actor_id = getattr(ctx, "account_id", None)
    tool_call_id = str(getattr(ctx, "tool_call_id", "") or "")
    nonce = extract_binding_nonce(tool_call_id)
    if not nonce:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "READONLY_RELAX_CONFIRMATION_REQUIRED",
                "message": "解除只读模式必须经过可信交互确认提案，严禁直接提交放宽。",
            },
        )

    inv = await session.scalar(
        select(ToolInvocation).where(
            ToolInvocation.workspace_id == ws_id,
            ToolInvocation.session_id == sid_int,
            ToolInvocation.tool_name == "propose_settings_patch",
            ToolInvocation.tool_call_id == tool_call_id,
        )
    )
    if inv is None:
        raise HTTPException(
            status_code=403,
            detail={
                "code": "READONLY_RELAX_CONFIRMATION_REQUIRED",
                "message": "未找到匹配的待确认放宽提案，拒绝解除只读模式。",
            },
        )
    if inv.status == ToolInvocation.STATUS_REJECTED:
        raise HTTPException(
            status_code=409,
            detail={"code": "CONFIRMATION_REJECTED", "message": "该放宽提案已被拒绝，不能再次放宽只读模式。"},
        )
    if inv.status != ToolInvocation.STATUS_PENDING:
        raise HTTPException(
            status_code=409,
            detail={"code": "CONFIRMATION_ALREADY_USED", "message": "该放宽确认提案已执行，不能重复重放。"},
        )

    sess_ctx = dict(session_row.context or {}) if isinstance(session_row.context, Mapping) else {}
    raw_ver = sess_ctx.get(SESSION_WRITE_MODE_VERSION_KEY)
    current_version = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) and raw_ver >= 0 else 0
    consumed = [str(x) for x in (sess_ctx.get(CONSUMED_RELAX_NONCES_KEY) or ()) if str(x)]
    binding = (inv.summary_json or {}).get(MODE_RELAX_BINDING_KEY) if isinstance(inv.summary_json, Mapping) else None
    if isinstance(binding, Mapping) and str(binding.get("single_use_nonce") or "") != nonce:
        raise HTTPException(
            status_code=403,
            detail={"code": "CONFIRMATION_SCOPE_MISMATCH", "message": "确认令牌与提案绑定不一致。"},
        )

    ok, err_code, err_msg = validate_mode_relax_binding(
        binding,
        workspace_id=ws_id,
        session_id=sid_int,
        actor_account_id=actor_id,
        channel=channel,
        current_mode=prev_mode,
        target_mode=target_mode,
        current_version=current_version,
        consumed_nonces=consumed,
        now=now,
    )
    if not ok:
        status_code = 403 if err_code in (
            "APPROVAL_CHANNEL_FORBIDDEN",
            "READONLY_RELAX_CONFIRMATION_REQUIRED",
            "CONFIRMATION_SCOPE_MISMATCH",
            "CONFIRMATION_ACTOR_MISMATCH",
        ) else 409
        raise HTTPException(status_code=status_code, detail={"code": err_code, "message": err_msg})

    next_consumed = [*consumed, nonce][-_MAX_CONSUMED_NONCES:]
    return current_version, nonce, next_consumed


async def apply_guarded_session_write_mode(
    session: AsyncSession,
    ctx: Any,
    value: Any,
    *,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Commit immediate tightening to readonly or verified single-use HITL relaxation to normal."""
    ws_id = int(getattr(ctx, "workspace_id"))
    sid = getattr(ctx, "session_id", None)
    if sid is None:
        raise ValueError("当前操作需要绑定会话（session_id）。")
    srow = await session.scalar(
        select(StudySession)
        .where(StudySession.id == int(sid), StudySession.workspace_id == ws_id)
        .with_for_update()
    )
    if srow is None:
        raise ValueError(f"会话 #{sid} 不存在或不属于当前工作区。")
    sess_ctx = dict(srow.context or {}) if isinstance(srow.context, Mapping) else {}
    prev = normalize_write_mode(sess_ctx.get("write_mode") or sess_ctx.get("session_write_mode") or "normal")
    norm = "normal" if value is None else str(value).strip().lower()
    if norm not in ("normal", "readonly"):
        raise ValueError("session.write_mode 仅支持 'normal' 或 'readonly'。")
    raw_ver = sess_ctx.get(SESSION_WRITE_MODE_VERSION_KEY)
    cur_ver = int(raw_ver) if isinstance(raw_ver, int) and not isinstance(raw_ver, bool) and raw_ver >= 0 else 0
    if prev == "readonly" and norm == "normal":
        cur_ver, _nonce, next_consumed = await verify_and_consume_write_mode_relaxation(
            session, ctx, session_row=srow, prev_mode=prev, target_mode=norm, now=now
        )
        next_ver = cur_ver + 1
        srow.context = {
            **sess_ctx,
            "write_mode": norm,
            SESSION_WRITE_MODE_VERSION_KEY: next_ver,
            CONSUMED_RELAX_NONCES_KEY: next_consumed,
        }
    else:
        next_ver = cur_ver + 1 if norm != prev else cur_ver
        srow.context = {**sess_ctx, "write_mode": norm, SESSION_WRITE_MODE_VERSION_KEY: next_ver}
    await session.flush()
    return {
        "ok": True,
        "before": prev,
        "after": norm,
        "value": norm,
        "resource_version": next_ver,
        "summary": f"已将当前会话写入模式设为 {norm}",
        "client_effects": [{"type": "refresh_session"}],
    }


__all__ = [
    "CONSUMED_RELAX_NONCES_KEY",
    "MODE_RELAX_BINDING_KEY",
    "MODE_RELAX_MARKER",
    "MODE_RELAX_TTL_SECONDS",
    "SESSION_WRITE_MODE_VERSION_KEY",
    "apply_guarded_session_write_mode",
    "build_mode_relax_binding",
    "extract_binding_nonce",
    "is_write_mode_relaxation",
    "is_write_mode_tightening",
    "make_bound_tool_call_id",
    "normalize_write_mode",
    "read_live_session_write_state",
    "session_write_mode_risk",
    "strictest_write_mode",
    "validate_mode_relax_binding",
    "verify_and_consume_write_mode_relaxation",
]
