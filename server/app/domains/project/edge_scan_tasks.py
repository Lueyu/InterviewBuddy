"""Task Center serialization & live SSE streaming helpers for Edge-local Deep Code Scan jobs."""
from __future__ import annotations

import asyncio
from collections.abc import AsyncIterator, Mapping
import json
import time
from typing import Any

EDGE_SCAN_TIMEOUT_SECONDS = 900
_MAX_LOG_ENTRIES = 120


def elapsed_ms(rec: Mapping[str, Any]) -> int:
    mono0 = rec.get("_started_mono")
    if isinstance(mono0, (int, float)):
        end_mono = rec.get("_finished_mono")
        end_t = end_mono if isinstance(end_mono, (int, float)) else time.monotonic()
        return max(0, int(round((end_t - mono0) * 1000)))
    return 0


def append_scan_log(rec: dict[str, Any], text: str, *, kind: str = "info") -> None:
    clean = str(text or "").strip()[:280]
    if not clean:
        return
    log: list[dict[str, Any]] = rec.setdefault("thinking_log", [])
    if log and log[-1].get("text") == clean:
        return
    log.append({"ts_ms": elapsed_ms(rec), "kind": kind, "text": clean})
    if len(log) > _MAX_LOG_ENTRIES:
        del log[:-_MAX_LOG_ENTRIES]


def serialize_edge_scan_task(rec: Mapping[str, Any], *, english: bool = False) -> dict[str, Any]:
    status = str(rec.get("status") or "running")
    stage = str(rec.get("stage") or "mapping")
    repo_alias = str(rec.get("repo_alias") or "local-repo")
    files_read = int(rec.get("files_read_count") or 0)
    subagents = int(rec.get("active_subagents") or 0)
    tokens = int(rec.get("tokens_used") or 0)
    detail = str(rec.get("detail") or "")
    pct = (
        100
        if status == "completed"
        else (0 if status == "failed" else (10 if stage in ("starting", "mapping") else (90 if stage == "grounding" else min(85, 20 + files_read * 3))))
    )
    order = ("mapping", "exploring", "grounding", "completed")
    stage_idx = order.index(stage) if stage in order else 1
    labels = (
        ("mapping", "Repo Map & Hotspots" if english else "目录测绘与热点定位"),
        ("exploring", "Autonomous Deep Dive" if english else "自主并发深挖源码"),
        ("grounding", "Citation & Redaction Check" if english else "行号核验与脱敏校验"),
        ("completed", "ProjectCard Ready" if english else "脱敏项目卡入库"),
    )
    stages = []
    for idx, (key, lbl) in enumerate(labels):
        if status == "completed":
            st = "done"
        elif status == "failed":
            st = "error" if idx == stage_idx else ("done" if idx < stage_idx else "pending")
        else:
            st = "done" if idx < stage_idx else ("running" if idx == stage_idx else "pending")
        stages.append({"key": key, "label": lbl, "status": st, "detail": detail if st in ("running", "error") else ""})
    err_msg = str(rec.get("message") or "") if status == "failed" else ""
    sess_id = rec.get("session_id")
    return {
        "id": str(rec.get("job_id") or ""),
        "source": "background_task",
        "kind": "edge_deep_scan",
        "status": status,
        "title": (f"Local deep scan · {repo_alias}" if english else f"本机深度代码扫描 · {repo_alias}")[:200],
        "stage": detail or stage,
        "progress_pct": pct,
        "target_count": 0,
        "completed_count": files_read,
        "retry_round": 0,
        "max_retry_rounds": 0,
        "timeout_seconds": int(rec.get("timeout_seconds") or EDGE_SCAN_TIMEOUT_SECONDS),
        "elapsed_ms": elapsed_ms(rec),
        "model_name": str(rec.get("model_name") or "") or None,
        "origin_session_id": int(sess_id) if isinstance(sess_id, int) else None,
        "result_exam_id": None,
        "result_url": f"/chat/{sess_id}" if isinstance(sess_id, int) else "/library",
        "stages": stages,
        "thinking_log": list(rec.get("thinking_log") or ()),
        "error_detail": {"code": str(rec.get("error_code") or "DEEP_SCAN_FAILED"), "message": err_msg} if err_msg else None,
        "can_cancel": False,
        "can_retry": False,
        "can_fallback_bank": False,
        "config": {
            "repo_alias": repo_alias,
            "files_read_count": files_read,
            "active_subagents": subagents,
            "tokens_used": tokens,
        },
        "created_at": rec.get("started_at"),
        "started_at": rec.get("started_at"),
        "updated_at": rec.get("updated_at"),
        "finished_at": rec.get("finished_at"),
    }


async def stream_edge_scan_events(
    jobs: Mapping[str, dict[str, Any]],
    subscribers: dict[str, set[tuple[asyncio.Queue[dict[str, Any] | None], bool]]],
    *,
    workspace_id: int,
    job_id: str,
    english: bool = False,
) -> AsyncIterator[str]:
    rec = jobs.get(job_id)
    if rec is None or rec.get("workspace_id") != workspace_id:
        yield "event: error\ndata: " + json.dumps({"code": "NOT_FOUND"}, ensure_ascii=False) + "\n\n"
        return
    queue: asyncio.Queue[dict[str, Any] | None] = asyncio.Queue(maxsize=64)
    entry = (queue, english)
    subscribers.setdefault(job_id, set()).add(entry)
    try:
        initial = serialize_edge_scan_task(rec, english=english)
        yield f"event: snapshot\ndata: {json.dumps(initial, ensure_ascii=False)}\n\n"
        if initial["status"] in ("completed", "failed", "cancelled"):
            return
        while True:
            try:
                msg = await asyncio.wait_for(queue.get(), timeout=15.0)
                if msg is None:
                    return
                yield f"event: {msg['event']}\ndata: {json.dumps(msg['data'], ensure_ascii=False)}\n\n"
                if msg["data"].get("status") in ("completed", "failed", "cancelled"):
                    return
            except asyncio.TimeoutError:
                yield ": keepalive\n\n"
                cur = jobs.get(job_id)
                if cur is None or cur.get("status") in ("completed", "failed", "cancelled"):
                    if cur is not None:
                        snap = serialize_edge_scan_task(cur, english=english)
                        yield f"event: snapshot\ndata: {json.dumps(snap, ensure_ascii=False)}\n\n"
                    return
    finally:
        subs = subscribers.get(job_id)
        if subs is not None:
            subs.discard(entry)
            if not subs:
                subscribers.pop(job_id, None)


__all__ = [
    "EDGE_SCAN_TIMEOUT_SECONDS",
    "append_scan_log",
    "elapsed_ms",
    "serialize_edge_scan_task",
    "stream_edge_scan_events",
]
