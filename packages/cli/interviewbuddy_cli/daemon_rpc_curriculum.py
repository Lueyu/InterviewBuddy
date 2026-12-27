"""Edge Daemon RPC mixin for asynchronous Curriculum Authoring (`curriculum_author_start/status`)."""
from __future__ import annotations

import asyncio
from collections.abc import Mapping
from contextlib import suppress
from pathlib import Path
from typing import Any

import httpx

from interviewbuddy_cli.curriculum_author import run_local_curriculum_author
from interviewbuddy_cli.privacy_guard import scrub_outbound_payload


class DaemonCurriculumRpcMixin:
    """Async Edge WSS RPC handlers for local curriculum generation & incremental updates."""

    def _ensure_curriculum_jobs(self) -> dict[int, dict[str, Any]]:
        jobs = getattr(self, "_curriculum_jobs", None)
        if jobs is None:
            jobs = {}
            self._curriculum_jobs = jobs
        return jobs

    async def _deliver_author_completion(self, task_id: int, res: dict[str, Any]) -> None:
        """Deliver completion frame over WSS with retry, falling back to authenticated HTTP submit."""
        frame = {"type": "curriculum_author_completed", **res}
        for attempt in range(4):
            if self._ws is not None:
                try:
                    await self._send_json(frame)
                    return
                except Exception:
                    pass
            await asyncio.sleep(min(2.0 * (attempt + 1), 6.0))

        # Fallback: direct device-bearer HTTP submit if WSS dropped during a long generation
        server_url = str(getattr(self, "server_url", "") or "").rstrip("/")
        tok = ""
        kc = getattr(self, "keychain", None)
        if kc is not None:
            with suppress(Exception):
                tok = str(kc.get_secret("device_token") or "")
        if not server_url or not tok or not res.get("ok") or not isinstance(res.get("lesson"), dict):
            return
        try:
            async with httpx.AsyncClient(base_url=server_url, timeout=30.0) as client:
                await client.post(
                    f"/api/v1/study/curriculum/author-tasks/{task_id}/submit",
                    headers={"Authorization": f"Bearer {tok}"},
                    json={
                        "lesson": res["lesson"],
                        "stale_memory_proposals": list(res.get("stale_memory_proposals") or []),
                        "telemetry": res.get("telemetry") if isinstance(res.get("telemetry"), dict) else {},
                        "submitted_by": str(res.get("runner_id") or "edge_builtin"),
                    },
                )
        except Exception:
            pass

    async def _rpc_curriculum_author_start(
        self,
        request_id: str,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        jobs = self._ensure_curriculum_jobs()
        task_id = int(params.get("task_id") or 0)
        if task_id <= 0:
            return {"_rpc_error": True, "error_code": "INVALID_TASK_ID", "message": "Missing valid task_id."}
        existing = jobs.get(task_id)
        if existing and existing.get("status") == "running":
            return {"ok": True, "task_id": task_id, "status": "running", "already_running": True}

        # Enforce Edge authorized_roots & policy_mode == "ask" approval before touching local disk
        mode = str(params.get("mode") or "create")
        source_repo = str(params.get("source_repo") or "") or None
        resolved_repo: Path | None = None
        if mode in {"create", "update"}:
            repo_root, _, err = await self._check_repo_policy_and_ask(
                request_id=request_id,
                action_kind="curriculum_author_start",
                repo=source_repo,
            )
            if err is not None or repo_root is None:
                return err or {
                    "_rpc_error": True,
                    "error_code": "LOCAL_REPO_NOT_FOUND",
                    "message": "No authorized local repository matched for curriculum authoring.",
                }
            resolved_repo = repo_root

        jobs[task_id] = {
            "task_id": task_id,
            "status": "running",
            "stage": "starting",
            "progress_pct": 10,
            "runner_id": str(params.get("runner_id") or "builtin"),
        }
        job_params = dict(params)
        job_params.pop("repo_path", None)  # Remote RPC may never pass arbitrary repo_path

        async def _emit_progress(stage: str, message: str, pct: int, extra: dict[str, Any]) -> None:
            rec = jobs.get(task_id)
            if rec is not None:
                rec.update({"stage": stage, "message": message, "progress_pct": pct})
            if self._ws is not None:
                with suppress(Exception):
                    await self._send_json(
                        scrub_outbound_payload({
                            "type": "curriculum_author_progress",
                            "task_id": task_id,
                            "stage": stage,
                            "message": message,
                            "progress_pct": pct,
                            "extra": extra,
                        })
                    )

        async def _run_job() -> None:
            try:
                res = await run_local_curriculum_author(
                    self.ib_home,
                    job_params,
                    progress_cb=_emit_progress,
                    llm_caller_override=self._local_agent_llm_caller,
                    home_dir=self.home_dir,
                    server_url=getattr(self, "server_url", None),
                    allow_unlisted_repo_path=False,
                    local_only=False,
                    resolved_repo_root=resolved_repo,
                )
            except Exception as exc:
                res = {
                    "ok": False,
                    "task_id": task_id,
                    "runner_id": str(job_params.get("runner_id") or "builtin"),
                    "error_code": "EDGE_AUTHOR_EXCEPTION",
                    "error": f"{type(exc).__name__}: {str(exc)[:260]}",
                }
            jobs[task_id] = {
                "task_id": task_id,
                "status": "completed" if res.get("ok") else "failed",
                "stage": "completed" if res.get("ok") else "failed",
                "progress_pct": 100 if res.get("ok") else 0,
                "runner_id": res.get("runner_id"),
                "error": res.get("error"),
            }
            await self._deliver_author_completion(task_id, res)

        bg = asyncio.create_task(_run_job(), name=f"edge-curriculum-{task_id}")
        self._active_tasks.add(bg)
        bg.add_done_callback(self._active_tasks.discard)
        return {
            "ok": True,
            "task_id": task_id,
            "status": "running",
            "runner_id": str(params.get("runner_id") or "builtin"),
        }

    async def _rpc_curriculum_author_status(
        self,
        request_id: str,
        params: Mapping[str, Any],
    ) -> dict[str, Any]:
        jobs = self._ensure_curriculum_jobs()
        task_id = int(params.get("task_id") or 0)
        rec = jobs.get(task_id)
        if rec is None:
            return {"ok": True, "found": False, "task_id": task_id}
        return {"ok": True, "found": True, **rec}


__all__ = ["DaemonCurriculumRpcMixin"]
