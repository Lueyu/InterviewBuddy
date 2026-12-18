"""Cloud state, BYOK resolution & persistence for Edge-local Deep Code Scan."""
from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Mapping
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.model_registry import get_llm_registry, normalize_llm_registry_payload
from app.domains.devices.task_kinds import scrub_payload_secrets
from app.domains.project.card_import import import_project_card
from app.domains.project.card_schema import parse_project_card_v1
from app.domains.project.edge_scan_tasks import (
    EDGE_SCAN_TIMEOUT_SECONDS,
    append_scan_log,
    serialize_edge_scan_task,
    stream_edge_scan_events,
)
from app.domains.project.import_persistence import upsert_scanned_project_and_memories
from app.models import AppSetting, Project, ProjectCard, StudySession, Workspace
from app.platform.auth.secret_storage import open_setting
from app.platform.runtime.local_byok import resolve_local_byok_llm

logger = logging.getLogger(__name__)


def _utc_iso() -> str:
    return datetime.now(timezone.utc).isoformat()


def _extract_provider_byok(reg: Mapping[str, Any], override_model_id: str | None = None) -> dict[str, str] | None:
    providers = reg.get("providers") if isinstance(reg.get("providers"), list) else []
    routing = reg.get("routing") if isinstance(reg.get("routing"), Mapping) else {}
    target_id = str(override_model_id or routing.get("primary") or reg.get("default_model_id") or "").strip()
    candidates: list[dict[str, str]] = []
    for prov in providers:
        if not isinstance(prov, Mapping):
            continue
        api_key = str(prov.get("api_key") or "").strip()
        base_url = str(prov.get("base_url") or "").strip()
        p_name = str(prov.get("provider") or prov.get("id") or "custom").strip()
        if not (api_key and base_url):
            continue
        for m in prov.get("models") or ():
            if not isinstance(m, Mapping) or m.get("enabled") is False:
                continue
            m_name = str(m.get("model") or "").strip()
            m_id = str(m.get("id") or f"{prov.get('id') or p_name}::{m_name}").strip()
            if not m_name:
                continue
            item = {"provider": p_name, "base_url": base_url, "model": m_name, "api_key": api_key, "model_id": m_id}
            if target_id and (m_id == target_id or m_name == target_id):
                return {"provider": p_name, "base_url": base_url, "model": m_name, "api_key": api_key}
            candidates.append(item)
    if candidates:
        c = candidates[0]
        return {"provider": c["provider"], "base_url": c["base_url"], "model": c["model"], "api_key": c["api_key"]}
    return None


async def resolve_edge_forwardable_byok(
    session: AsyncSession,
    *,
    workspace_id: int,
    is_owner: bool = False,
    override_model_id: str | None = None,
) -> dict[str, str] | None:
    """Resolve ONLY the user's own BYOK (browser header or Fernet-encrypted DB row); NEVER platform `.env`."""
    local_hit = resolve_local_byok_llm(slot="primary", override_model_id=override_model_id)
    if local_hit and local_hit.get("api_key") and local_hit.get("base_url") and local_hit.get("model"):
        return {
            "provider": str(local_hit.get("provider") or "custom"),
            "base_url": str(local_hit["base_url"]),
            "model": str(local_hit["model"]),
            "api_key": str(local_hit["api_key"]),
        }

    # 1. Workspace-scoped Fernet DB registry (strictly DB-only; never falls back to platform .env)
    try:
        ws_reg = await get_llm_registry(workspace_id, session=session)
        picked = _extract_provider_byok(ws_reg, override_model_id=override_model_id)
        if picked is not None:
            return picked
    except Exception:
        logger.debug("resolve_edge_forwardable_byok workspace registry read failed ws=%s", workspace_id, exc_info=True)

    # 2. Owner-only global Fernet DB rows (`llm_registry` / `llm`), still strictly DB-only (never `.env`)
    if not is_owner:
        return None
    for db_key, seal_ctx, is_reg in (("llm_registry", "llm:registry", True), ("llm", "llm", False)):
        row = await session.get(AppSetting, db_key)
        if row is None or not isinstance(row.value, dict):
            continue
        try:
            opened = open_setting(seal_ctx, row.value)
        except Exception:
            continue
        if is_reg:
            picked = _extract_provider_byok(normalize_llm_registry_payload(opened), override_model_id=override_model_id)
            if picked is not None:
                return picked
        else:
            api_key = str(opened.get("api_key") or "").strip()
            base_url = str(opened.get("base_url") or "").strip()
            model = str(opened.get("model") or "").strip()
            if api_key and base_url and model:
                return {
                    "provider": str(opened.get("provider") or "custom"),
                    "base_url": base_url,
                    "model": model,
                    "api_key": api_key,
                }
    return None


async def find_previous_project_and_card(
    session: AsyncSession,
    workspace_id: int,
    repo_hint: str | None,
) -> tuple[Project | None, dict[str, Any] | None]:
    rows = (
        await session.scalars(
            select(Project)
            .where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
            .order_by(Project.id.desc())
            .limit(30)
        )
    ).all()
    if not rows:
        return None, None
    needle = str(repo_hint or "").replace("\\", "/").rstrip("/").split("/")[-1].strip().lower()
    matched: Project | None = None
    if needle:
        for p in rows:
            alias = str((p.meta or {}).get("repo_alias") or "").strip().lower()
            if needle in {alias, (p.name or "").strip().lower(), (p.repo or "").strip().lower()}:
                matched = p
                break
    elif len(rows) == 1:
        matched = rows[0]
    if matched is None:
        return None, None
    card_row = await session.scalar(
        select(ProjectCard)
        .where(
            ProjectCard.workspace_id == workspace_id,
            ProjectCard.project_id == matched.id,
            ProjectCard.phase == "deep",
        )
        .order_by(ProjectCard.id.desc())
        .limit(1)
    )
    prev_card = dict(card_row.card_json) if (card_row is not None and isinstance(card_row.card_json, dict)) else None
    return matched, prev_card


async def persist_deep_scan_card(
    session: AsyncSession,
    *,
    workspace_id: int,
    session_id: int | None,
    device_id: int | None,
    repo_alias: str,
    outcome: Mapping[str, Any],
) -> dict[str, Any]:
    """Validate L1+L2 ProjectCard from edge daemon, upsert Project + ProjectCard, and bind StudySession."""
    raw_card = outcome.get("card")
    if not isinstance(raw_card, dict):
        return {"ok": False, "error_code": "INVALID_DEEP_CARD", "message": "本机未返回有效的深度项目证据卡。"}
    parsed = parse_project_card_v1(raw_card)
    ws = await session.get(Workspace, workspace_id)
    if ws is None:
        return {"ok": False, "error_code": "WORKSPACE_NOT_FOUND", "message": "工作区不存在。"}

    repo_name = parsed.repo.name or repo_alias or "local-repo"
    commit_sha = parsed.repo.commit_sha
    file_paths = [p for m in parsed.modules for p in (m.paths or ())][:200]
    dossier = {
        "name": repo_name,
        "provider": "local_edge",
        "platform_label": "local_edge",
        "repo_url": "",
        "owner": "",
        "repo": repo_name,
        "default_branch": parsed.repo.branch or "main",
        "summary": parsed.summary,
        "stack": list(parsed.repo.languages or ()),
        "file_tree_sample": file_paths,
        "source_kind": "edge_wss_deep_card",
        "file_kind": "local_edge",
        "fetch_mode": "edge_wss_deep",
        "fetch_status": "live_edge",
        "source_ready": True,
        "repo_alias": repo_alias or repo_name,
        "source_origin": "edge_local_authorized",
        "commit_sha": commit_sha,
        "profile": {"summary": parsed.summary, "stack": ", ".join(parsed.repo.languages or ())},
        "key_highlights": [d.title for d in parsed.decisions[:8]],
        "interview_probes": [q for wp in parsed.weak_points[:6] for q in wp.followups[:2]],
        "memories": [],
    }
    existing_proj, _ = await find_previous_project_and_card(session, workspace_id, repo_alias or repo_name)
    created_ids: list[int] = []
    project, _mems = await upsert_scanned_project_and_memories(
        session,
        ws,
        dossier,
        repo_url="",
        owner="",
        repo=repo_name,
        kind="local_edge",
        project_id=existing_proj.id if existing_proj is not None else None,
        commit=False,
        created_ids=created_ids,
    )
    project.last_commit_sha = commit_sha
    project.last_seen_sha = commit_sha
    imported = await import_project_card(
        session,
        ws,
        raw_card,
        device_id=device_id,
        project=project,
        commit=False,
    )
    if session_id is not None:
        study_sess = await session.get(StudySession, int(session_id))
        if study_sess is not None and study_sess.workspace_id == workspace_id:
            study_sess.context = {
                **(study_sess.context or {}),
                "project_id": int(project.id),
                "last_imported_project_id": int(project.id),
            }
    await session.flush()
    return {
        "ok": True,
        "project_id": int(project.id),
        "project_name": project.name,
        "card_id": imported["card_id"],
        "commit_sha": commit_sha,
        "decisions_count": len(parsed.decisions),
        "weak_points_count": len(parsed.weak_points),
        "summary": parsed.summary,
        "mode_used": str(outcome.get("mode_used") or "full"),
        "unchanged": bool(outcome.get("unchanged", False)),
        "impacted_files": list(outcome.get("impacted_files") or ()),
        "llm_calls": int(outcome.get("llm_calls") or 0),
    }


def _safe_nonneg_int(value: Any, default: int = 0) -> int:
    try:
        return max(0, int(value))
    except (TypeError, ValueError):
        return default


class EdgeDeepScanJobStore:
    """In-process tracker for async Edge deep scan jobs with real-time SSE streaming & DB persistence."""

    def __init__(self) -> None:
        self._jobs: dict[str, dict[str, Any]] = {}
        self._events: dict[str, asyncio.Event] = {}
        self._subscribers: dict[str, set[tuple[asyncio.Queue[dict[str, Any] | None], bool]]] = {}

    def _close_subscribers(self, job_id: str) -> None:
        subs = self._subscribers.pop(job_id, None)
        if not subs:
            return
        for q, _eng in list(subs):
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait(None)
            except Exception:
                pass

    def clear(self) -> None:
        for ev in self._events.values():
            ev.set()
        for jid in list(self._subscribers.keys()):
            self._close_subscribers(jid)
        self._jobs.clear()
        self._events.clear()
        self._subscribers.clear()

    def _notify_subscribers(self, job_id: str, event_name: str, rec: Mapping[str, Any]) -> None:
        subs = self._subscribers.get(job_id)
        if not subs:
            return
        cache: dict[bool, dict[str, Any]] = {}
        for q, eng in list(subs):
            snap = cache.get(eng)
            if snap is None:
                snap = serialize_edge_scan_task(rec, english=eng)
                cache[eng] = snap
            try:
                if q.full():
                    q.get_nowait()
                q.put_nowait({"event": event_name, "data": snap})
            except Exception:
                pass

    def serialize_task(self, rec: Mapping[str, Any], *, english: bool = False) -> dict[str, Any]:
        return serialize_edge_scan_task(rec, english=english)

    def list_tasks_for_workspace(self, workspace_id: int, *, english: bool = False) -> list[dict[str, Any]]:
        matched = [r for r in self._jobs.values() if r.get("workspace_id") == workspace_id]
        matched.sort(key=lambda r: str(r.get("updated_at") or r.get("started_at") or ""), reverse=True)
        return [serialize_edge_scan_task(r, english=english) for r in matched[:12]]

    def stream_job_events(self, workspace_id: int, job_id: str, *, english: bool = False) -> AsyncIterator[str]:
        return stream_edge_scan_events(
            self._jobs, self._subscribers, workspace_id=workspace_id, job_id=job_id, english=english
        )

    def register_job(
        self,
        job_id: str,
        *,
        workspace_id: int,
        session_id: int | None,
        device_id: int | None,
        repo_alias: str,
        mode: str,
    ) -> dict[str, Any]:
        now = _utc_iso()
        rec: dict[str, Any] = {
            "job_id": job_id,
            "workspace_id": workspace_id,
            "session_id": session_id,
            "device_id": device_id,
            "repo_alias": repo_alias,
            "mode": mode,
            "status": "running",
            "stage": "mapping",
            "detail": f"正在本机启动 {repo_alias} 深度分析",
            "files_read_count": 0,
            "active_subagents": 0,
            "tokens_used": 0,
            "llm_calls": 0,
            "model_name": "",
            "timeout_seconds": EDGE_SCAN_TIMEOUT_SECONDS,
            "thinking_log": [],
            "_started_mono": time.monotonic(),
            "started_at": now,
            "updated_at": now,
            "finished_at": None,
            "persisted": False,
        }
        append_scan_log(rec, rec["detail"], kind="stage")
        self._jobs[job_id] = rec
        self._events[job_id] = asyncio.Event()
        if len(self._jobs) > 200:
            oldest = next(iter(self._jobs))
            self._jobs.pop(oldest, None)
            self._events.pop(oldest, None)
            self._close_subscribers(oldest)
        return self.get_job(job_id) or {}

    def bind_device(
        self,
        job_id: str,
        *,
        device_id: int,
        repo_alias: str | None = None,
        mode: str | None = None,
    ) -> None:
        rec = self._jobs.get(job_id)
        if rec is None:
            return
        rec["device_id"] = device_id
        if repo_alias:
            rec["repo_alias"] = repo_alias
        if mode:
            rec["mode"] = mode

    def discard_job(self, job_id: str) -> None:
        ev = self._events.pop(job_id, None)
        if ev is not None:
            ev.set()
        self._jobs.pop(job_id, None)
        self._close_subscribers(job_id)

    def get_job(self, job_id: str, *, workspace_id: int | None = None) -> dict[str, Any] | None:
        rec = self._jobs.get(job_id)
        if rec is None:
            return None
        if workspace_id is not None and rec.get("workspace_id") != workspace_id:
            return None
        return {k: v for k, v in rec.items() if not k.startswith("_")}

    def find_latest_job_for_context(
        self,
        workspace_id: int,
        *,
        session_id: int | None = None,
        repo: str | None = None,
    ) -> dict[str, Any] | None:
        """Locate the most relevant scan job in `workspace_id` when the caller omits `job_id`."""
        raw_repo = str(repo or "").strip()
        needle = raw_repo.replace("\\", "/").rstrip("/").split("/")[-1].strip().lower()
        if raw_repo and not needle:
            return None
        candidates: list[tuple[int, int, str, dict[str, Any]]] = []
        for rec in self._jobs.values():
            if rec.get("workspace_id") != workspace_id:
                continue
            alias = str(rec.get("repo_alias") or "").replace("\\", "/").rstrip("/").split("/")[-1].strip().lower()
            if needle and alias != needle:
                continue
            is_running = 1 if rec.get("status") == "running" else 0
            same_sess = 1 if (session_id is not None and rec.get("session_id") == session_id) else 0
            ts = str(rec.get("updated_at") or rec.get("started_at") or "")
            candidates.append((is_running, same_sess, ts, rec))
        if not candidates:
            return None
        candidates.sort(key=lambda item: (item[0], item[1], item[2]), reverse=True)
        best = candidates[0][3]
        return {k: v for k, v in best.items() if not k.startswith("_")}

    def record_progress(
        self, job_id: str, device_id: int, progress: Mapping[str, Any], *, workspace_id: int | None = None
    ) -> None:
        rec = self._jobs.get(job_id)
        if rec is None or rec.get("device_id") not in (None, device_id):
            return
        if workspace_id is not None and int(rec.get("workspace_id") or 0) != int(workspace_id):
            return
        if rec.get("device_id") is None:
            rec["device_id"] = device_id
        safe = scrub_payload_secrets(dict(progress))
        stage = str(safe.get("stage") or rec.get("stage") or "exploring")
        detail = str(safe.get("detail") or rec.get("detail") or "")[:300]
        rec["stage"] = stage
        rec["detail"] = detail
        for k in ("files_read_count", "active_subagents", "tokens_used", "llm_calls"):
            if k in safe and safe[k] is not None:
                rec[k] = _safe_nonneg_int(safe[k], int(rec.get(k) or 0))
        if safe.get("model"):
            rec["model_name"] = str(safe["model"])[:120]
        rec["updated_at"] = _utc_iso()
        append_scan_log(rec, detail, kind="stage" if stage in ("mapping", "grounding", "completed") else "info")
        self._notify_subscribers(job_id, "progress", rec)

    async def record_completion(
        self,
        session: AsyncSession,
        *,
        job_id: str,
        device_id: int,
        workspace_id: int | None = None,
        status: str,
        result: Mapping[str, Any],
    ) -> dict[str, Any] | None:
        rec = self._jobs.get(job_id)
        if rec is None or rec.get("device_id") not in (None, device_id):
            return None
        if workspace_id is not None and int(rec.get("workspace_id") or 0) != int(workspace_id):
            return None
        if rec.get("device_id") is None:
            rec["device_id"] = device_id
        if rec.get("persisted"):
            return self.get_job(job_id)
        safe_result = scrub_payload_secrets(dict(result))
        rec["_finished_mono"] = time.monotonic()
        now = _utc_iso()
        rec["finished_at"] = now
        for k in ("tokens_used", "llm_calls", "files_read_count"):
            if safe_result.get(k) is not None:
                rec[k] = _safe_nonneg_int(safe_result[k], int(rec.get(k) or 0))
        if safe_result.get("model"):
            rec["model_name"] = str(safe_result["model"])[:120]
        rec["active_subagents"] = 0
        if status == "completed" and safe_result.get("ok"):
            try:
                async with session.begin_nested():
                    saved = await persist_deep_scan_card(
                        session,
                        workspace_id=int(rec["workspace_id"]),
                        session_id=rec.get("session_id"),
                        device_id=device_id,
                        repo_alias=str(rec.get("repo_alias") or ""),
                        outcome=safe_result,
                    )
                if saved.get("ok"):
                    done_msg = f"深度扫描完成：{saved.get('decisions_count', 0)} 项架构决策 · {saved.get('weak_points_count', 0)} 项薄弱点"
                    rec.update({"status": "completed", "stage": "completed", "detail": done_msg, "persisted": True, "updated_at": now, **saved})
                    append_scan_log(rec, done_msg, kind="success")
                else:
                    rec.update({"status": "failed", "stage": "failed", "persisted": True, "updated_at": now, **saved})
                    append_scan_log(rec, str(saved.get("message") or "项目卡校验失败"), kind="error")
            except Exception as exc:
                from app.platform.security.chat_secret_guard import scrub_chat_secrets

                logger.warning("edge_deep_scan persist failed job=%s: %s", job_id, exc)
                clean_err = scrub_chat_secrets(str(exc)).scrubbed_text[:240]
                rec.update({
                    "status": "failed", "stage": "failed", "persisted": True, "updated_at": now,
                    "ok": False, "error_code": "CARD_PERSIST_FAILED", "message": f"项目卡入库失败：{type(exc).__name__}: {clean_err}",
                })
                append_scan_log(rec, rec["message"], kind="error")
        else:
            rec.update({
                "status": "failed", "stage": "failed", "persisted": True, "updated_at": now,
                "ok": False, "error_code": str(safe_result.get("error_code") or "DEEP_SCAN_FAILED"),
                "message": str(safe_result.get("message") or "本机深度扫描失败。"),
            })
            append_scan_log(rec, rec["message"], kind="error")
        self._notify_subscribers(job_id, rec["status"], rec)
        ev = self._events.get(job_id)
        if ev is not None:
            ev.set()
        return self.get_job(job_id)

    async def wait_for_job(self, job_id: str, timeout_s: float) -> dict[str, Any] | None:
        ev = self._events.get(job_id)
        if ev is not None and timeout_s > 0:
            try:
                await asyncio.wait_for(ev.wait(), timeout=timeout_s)
            except asyncio.TimeoutError:
                pass
        return self.get_job(job_id)


_SCAN_JOB_STORE = EdgeDeepScanJobStore()


def get_edge_scan_job_store() -> EdgeDeepScanJobStore:
    return _SCAN_JOB_STORE


__all__ = [
    "EdgeDeepScanJobStore",
    "find_previous_project_and_card",
    "get_edge_scan_job_store",
    "persist_deep_scan_card",
    "resolve_edge_forwardable_byok",
]
