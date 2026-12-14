"""Read-only Edge WSS fleet telemetry snapshot & non-blocking diagnostic reporter."""
from __future__ import annotations

import asyncio
from typing import Any

_BG_TASKS: set[asyncio.Task[Any]] = set()


def _iso_or_none(val: Any) -> str | None:
    if val is None:
        return None
    iso = getattr(val, "isoformat", None)
    return iso() if callable(iso) else str(val)


def build_edge_fleet_summary(hub: Any) -> dict[str, Any]:
    """Summarize live connected Edge Daemon devices for /api/v1/ops/health & Dev Console."""
    conns = list(getattr(hub, "_connections", {}).values())
    rtts = [int(c.rtt_ms) for c in conns if getattr(c, "rtt_ms", None) is not None]
    total_local_models = sum(len(getattr(c, "local_models", ()) or ()) for c in conns)
    devices_summary = [
        {
            "device_id": int(c.device_id),
            "workspace_id": int(getattr(c, "workspace_id", 0) or 0),
            "name": str(getattr(c, "device_name", "") or f"device-{c.device_id}"),
            "policy_mode": str(getattr(c, "policy_mode", "") or "workspace"),
            "rtt_ms": getattr(c, "rtt_ms", None),
            "local_model_count": len(getattr(c, "local_models", ()) or ()),
            "rpc_methods_count": len(getattr(c, "rpc_methods", ()) or ()),
            "connected_at": _iso_or_none(getattr(c, "connected_at", None)),
            "last_seen_at": _iso_or_none(getattr(c, "last_seen_at", None)),
        }
        for c in conns[:20]
    ]
    return {
        "online_devices": len(conns),
        "total_local_models": total_local_models,
        "avg_rtt_ms": round(sum(rtts) / len(rtts), 1) if rtts else None,
        "pending_rpcs": len(getattr(hub, "_pending_rpcs", {}) or {}),
        "devices": devices_summary,
    }


def schedule_edge_diagnostic(
    *,
    workspace_id: int | None,
    device_id: int | None,
    method: str,
    error_code: str,
    message: str,
    elapsed_ms: int | None = None,
) -> None:
    """Fire-and-forget SystemDiagnostic emission for Edge WSS RPC / LLM proxy failures."""
    async def _write() -> None:
        try:
            from app.ai.telemetry.diagnostics import record_diagnostic
            from app.models.system_diagnostic import SystemDiagnostic

            await record_diagnostic(
                category="edge_daemon",
                severity="warning" if error_code == "EDGE_RPC_TIMEOUT" else "error",
                outcome=SystemDiagnostic.OUTCOME_FAILED,
                error_code=error_code[:64],
                workspace_id=workspace_id,
                duration_ms=elapsed_ms,
                summary={
                    "headline": f"Edge WSS {method} 失败：{message[:180]}",
                    "device_id": device_id,
                    "method": method,
                    "error_code": error_code[:64],
                    "message": message[:300],
                },
            )
        except Exception:
            pass

    try:
        loop = asyncio.get_running_loop()
        task = loop.create_task(_write())
        _BG_TASKS.add(task)
        task.add_done_callback(_BG_TASKS.discard)
    except RuntimeError:
        pass


__all__ = ["build_edge_fleet_summary", "schedule_edge_diagnostic"]
