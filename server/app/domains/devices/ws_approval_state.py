"""Epoch-fenced cross-device Ask approval state machine (`IB-09`)."""
from __future__ import annotations

import asyncio
from collections.abc import Callable, Mapping
from datetime import datetime, timedelta
from typing import Any
from uuid import uuid4

from fastapi import HTTPException

from app.domains.devices.task_kinds import scrub_payload_secrets
from app.domains.devices.ws_protocol import (
    ASK_APPROVAL_TTL_SECONDS,
    VALID_APPROVAL_DECISIONS,
    ApprovalDecision,
    EdgeWsConnection,
    PendingAskApproval,
    PendingRpc,
    offline_error,
    utcnow,
)


def _parse_optional_epoch(raw: Any) -> int | None:
    if raw is None:
        return None
    if isinstance(raw, bool) or not isinstance(raw, int):
        return -1
    return raw if raw >= 1 else -1


_TERMINAL_RETENTION = timedelta(minutes=10)
_MAX_TERMINAL_RECORDS = 500


class ApprovalStateStore:
    """Tracks cross-device Ask approvals fenced by `(device_id, request_id, connection_epoch)`."""

    def __init__(self) -> None:
        self.records: dict[str, PendingAskApproval] = {}

    def clear(self) -> None:
        self.records.clear()

    def register(
        self,
        conn: EdgeWsConnection,
        payload: Mapping[str, Any],
        *,
        pending_rpcs: Mapping[str, PendingRpc],
    ) -> PendingAskApproval | None:
        raw_epoch = _parse_optional_epoch(payload.get("connection_epoch"))
        if raw_epoch is not None and raw_epoch != conn.connection_epoch:
            return None

        request_id = str(payload.get("request_id") or "").strip()[:80] or None
        if request_id is not None:
            rpc = pending_rpcs.get(request_id)
            if rpc is not None and (
                rpc.device_id != conn.device_id
                or rpc.conn_token != conn.conn_token
                or rpc.connection_epoch != conn.connection_epoch
            ):
                return None

        approval_id = str(payload.get("approval_id") or f"appr_{uuid4().hex[:16]}").strip()[:80]
        if not approval_id or approval_id in self.records:
            return None

        now = utcnow()
        self.sweep_expired(now=now)
        try:
            ttl_raw = int(payload.get("expires_in_s") or ASK_APPROVAL_TTL_SECONDS)
        except (TypeError, ValueError):
            ttl_raw = ASK_APPROVAL_TTL_SECONDS
        ttl_s = max(5, min(ttl_raw, 300))

        record = PendingAskApproval(
            approval_id=approval_id,
            workspace_id=conn.workspace_id,
            device_id=conn.device_id,
            device_name=conn.device_name,
            action_kind=str(payload.get("action_kind") or "local_read")[:80],
            target_summary=str(scrub_payload_secrets(str(payload.get("target_summary") or "")[:400])),
            scope_key=str(scrub_payload_secrets(str(payload.get("scope_key") or "")[:240])),
            request_id=request_id,
            created_at=now,
            expires_at=now + timedelta(seconds=ttl_s),
            connection_epoch=conn.connection_epoch,
            conn_token=conn.conn_token,
            status="pending",
            replay_allowed=False,
        )
        self.records[approval_id] = record
        return record

    def sweep_expired(
        self,
        *,
        now: datetime | None = None,
        active_connections: Mapping[int, EdgeWsConnection] | None = None,
    ) -> None:
        ref = now or utcnow()
        prune_cutoff = ref - _TERMINAL_RETENTION
        terminal_records: list[tuple[datetime, str]] = []
        to_delete: list[str] = []
        for aid, appr in list(self.records.items()):
            if appr.status == "pending":
                if appr.expires_at <= ref:
                    appr.status = "expired"
                elif active_connections is not None:
                    curr = active_connections.get(appr.device_id)
                    if (
                        curr is None
                        or curr.connection_epoch != appr.connection_epoch
                        or (appr.conn_token and curr.conn_token != appr.conn_token)
                    ):
                        appr.status = "expired_on_disconnect"
            if appr.status != "pending":
                ts = appr.executed_at or appr.acked_at or appr.delivered_at or appr.user_decided_at or appr.expires_at or appr.created_at
                if ts <= prune_cutoff:
                    to_delete.append(aid)
                else:
                    terminal_records.append((ts, aid))
        for aid in to_delete:
            self.records.pop(aid, None)
        if len(terminal_records) > _MAX_TERMINAL_RECORDS:
            terminal_records.sort(key=lambda item: item[0])
            for _, aid in terminal_records[: len(terminal_records) - _MAX_TERMINAL_RECORDS]:
                self.records.pop(aid, None)

    def invalidate_for_disconnect(
        self,
        *,
        device_id: int,
        connection_epoch: int | None = None,
        conn_token: str | None = None,
    ) -> int:
        changed = 0
        for appr in self.records.values():
            if appr.device_id != device_id:
                continue
            epoch_match = connection_epoch is not None and appr.connection_epoch == connection_epoch
            token_match = bool(conn_token) and appr.conn_token == conn_token
            if (connection_epoch is not None or conn_token) and not (epoch_match or token_match):
                continue
            if appr.status == "pending":
                appr.status = "expired_on_disconnect"
                changed += 1
            elif appr.status in ("approved_by_user", "delivered", "acked") and appr.decision == "allow_once":
                appr.status = "outcome_unknown"
                appr.delivery_error = appr.delivery_error or "Connection disconnected before execution completed."
                changed += 1
        return changed

    def list_pending(
        self,
        workspace_id: int,
        *,
        active_connections: Mapping[int, EdgeWsConnection],
    ) -> list[dict[str, Any]]:
        self.sweep_expired(active_connections=active_connections)
        items = [
            a.serialize()
            for a in self.records.values()
            if a.workspace_id == workspace_id and a.status == "pending"
        ]
        items.sort(key=lambda x: x["created_at"], reverse=True)
        return items

    def get_record(self, *, workspace_id: int, approval_id: str) -> PendingAskApproval | None:
        self.sweep_expired()
        rec = self.records.get(approval_id)
        if rec is None or rec.workspace_id != workspace_id:
            return None
        return rec

    async def decide(
        self,
        *,
        workspace_id: int,
        approval_id: str,
        decision: ApprovalDecision,
        active_connections: Mapping[int, EdgeWsConnection],
        on_send_failure: Callable[[EdgeWsConnection], None],
    ) -> dict[str, Any]:
        if decision not in VALID_APPROVAL_DECISIONS:
            raise HTTPException(status_code=422, detail={"code": "INVALID_APPROVAL_DECISION"})
        self.sweep_expired()
        record = self.records.get(approval_id)
        if record is None or record.workspace_id != workspace_id:
            raise HTTPException(
                status_code=404,
                detail={"code": "APPROVAL_NOT_FOUND", "message": "未找到对应的跨端审批请求。"},
            )
        if record.status != "pending":
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "APPROVAL_ALREADY_RESOLVED",
                    "status": record.status,
                    "approval_id": record.approval_id,
                    "connection_epoch": record.connection_epoch,
                    "replay_allowed": False,
                    "message": f"该审批请求已处于 {record.status} 状态，一次性审批不可重放。",
                },
            )
        conn = active_connections.get(record.device_id)
        if conn is None:
            record.status = "expired_on_disconnect"
            raise HTTPException(
                status_code=409,
                detail={
                    **offline_error(),
                    "code": "APPROVAL_EXPIRED_ON_DISCONNECT",
                    "status": record.status,
                    "approval_id": record.approval_id,
                    "connection_epoch": record.connection_epoch,
                },
            )
        if conn.connection_epoch != record.connection_epoch or (record.conn_token and conn.conn_token != record.conn_token):
            record.status = "expired_on_disconnect"
            raise HTTPException(
                status_code=409,
                detail={
                    "code": "APPROVAL_EPOCH_MISMATCH",
                    "status": record.status,
                    "approval_id": record.approval_id,
                    "expected_epoch": record.connection_epoch,
                    "current_epoch": conn.connection_epoch,
                    "replay_allowed": False,
                    "message": "设备已换线重连，旧连接代次的审批已失效，不会投递给新连接。请重新发起操作。",
                },
            )

        record.decision = decision
        record.user_decided_at = utcnow()
        record.status = "approved_by_user" if decision == "allow_once" else "denied"

        frame = {
            "type": "ask_approval_decision",
            "approval_id": record.approval_id,
            "device_id": record.device_id,
            "request_id": record.request_id,
            "connection_epoch": record.connection_epoch,
            "decision": decision,
        }
        try:
            await conn.send_json(frame)
        except asyncio.CancelledError:
            record.status = "outcome_unknown"
            record.delivery_error = "Cancelled during approval delivery; execution outcome unknown."
            raise
        except Exception as exc:
            record.status = "delivery_failed"
            record.delivery_error = f"{type(exc).__name__}: {str(exc)[:240]}"
            on_send_failure(conn)
            raise HTTPException(
                status_code=502,
                detail={
                    "code": "APPROVAL_DELIVERY_FAILED",
                    "status": record.status,
                    "approval_id": record.approval_id,
                    "decision": record.decision,
                    "connection_epoch": record.connection_epoch,
                    "replay_allowed": False,
                    "delivery_error": record.delivery_error,
                    "message": "审批结果投递到本机失败，状态已记为 delivery_failed，一次性同意不会自动重放。",
                },
            ) from exc

        record.delivered_at = utcnow()
        if decision == "allow_once" and record.status == "approved_by_user":
            record.status = "delivered"
        return {"ok": True, **record.serialize()}

    def handle_ack(self, conn: EdgeWsConnection, payload: Mapping[str, Any]) -> PendingAskApproval | None:
        approval_id = str(payload.get("approval_id") or "").strip()
        record = self.records.get(approval_id)
        if record is None or record.device_id != conn.device_id:
            return None
        if record.connection_epoch != conn.connection_epoch or (record.conn_token and record.conn_token != conn.conn_token):
            return None
        raw_epoch = _parse_optional_epoch(payload.get("connection_epoch"))
        if raw_epoch is not None and raw_epoch != record.connection_epoch:
            return None
        frame_req_id = str(payload.get("request_id") or "").strip() or None
        if frame_req_id and record.request_id and frame_req_id != record.request_id:
            return None

        accepted = bool(payload.get("accepted", True))
        if accepted:
            if record.decision == "allow_once" and record.status in ("approved_by_user", "delivered"):
                record.status = "acked"
                record.acked_at = utcnow()
            elif record.decision == "deny" and record.status == "denied":
                record.acked_at = utcnow()
        else:
            reason = str(payload.get("reason") or "CLIENT_REJECTED_APPROVAL")[:200]
            if record.status in ("approved_by_user", "delivered"):
                record.delivery_error = reason
                upper = reason.upper()
                record.status = (
                    "expired_on_disconnect" if ("EPOCH" in upper or "DISCONNECT" in upper) else "delivery_failed"
                )
        return record

    def handle_executed(self, conn: EdgeWsConnection, payload: Mapping[str, Any]) -> list[PendingAskApproval]:
        raw_epoch = _parse_optional_epoch(payload.get("connection_epoch"))
        if raw_epoch is not None and raw_epoch != conn.connection_epoch:
            return []
        return self.mark_executed(
            conn,
            approval_id=str(payload.get("approval_id") or "").strip() or None,
            request_id=str(payload.get("request_id") or "").strip() or None,
            connection_epoch=raw_epoch,
        )

    def mark_executed(
        self,
        conn: EdgeWsConnection,
        *,
        approval_id: str | None = None,
        request_id: str | None = None,
        connection_epoch: int | None = None,
    ) -> list[PendingAskApproval]:
        if connection_epoch is not None and connection_epoch != conn.connection_epoch:
            return []
        updated: list[PendingAskApproval] = []
        now = utcnow()
        for record in self.records.values():
            if record.device_id != conn.device_id:
                continue
            if record.connection_epoch != conn.connection_epoch:
                continue
            if record.conn_token and record.conn_token != conn.conn_token:
                continue
            if approval_id is not None and record.approval_id != approval_id:
                continue
            if request_id is not None and record.request_id != request_id:
                continue
            if approval_id is None and request_id is None:
                continue
            if record.decision == "allow_once" and record.status in ("approved_by_user", "delivered", "acked"):
                record.status = "executed"
                record.executed_at = now
                updated.append(record)
        return updated


__all__ = ["ApprovalStateStore"]
