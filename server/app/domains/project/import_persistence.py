"""Domain persistence for scanned/imported projects, ProjectUnderstanding memories, and autopilot enqueue."""
from __future__ import annotations

from datetime import datetime, timezone
from uuid import uuid4

from sqlalchemy import func, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.project import jobs as project_jobs
from app.domains.project.context import project_kind, project_profile
from app.domains.project.memory import lock_project_memories
from app.domains.project.runtime_cfg import CONSENT_VERSION, has_paired_device, model_fingerprint, runtime_config, settings_for
from app.domains.project.scheduler import versions
from app.models import AnalysisStep, MemoryItem, Project, ProjectAnalysis, Workspace


async def upsert_scanned_project_and_memories(
    session: AsyncSession,
    ws: Workspace,
    dossier: dict,
    *,
    project_id: int | None = None,
    repo_url: str = "",
    owner: str = "",
    repo: str = "",
    kind: str = "ephemeral_upload",
    name_override: str | None = None,
    commit: bool = True,
    created_ids: list[int] | None = None,
) -> tuple[Project, list[dict]]:
    if dossier.get("fetch_status") and dossier["fetch_status"] not in {"live", "live_edge"}:
        raise ValueError("FETCH_FAILED: unsuccessful imports cannot replace projects or create memories")
    now = datetime.now(timezone.utc)
    project_name = (name_override or "").strip() or dossier["name"]
    await lock_project_memories(session, ws.id)
    # Pasted descriptions can share a title. A repeated paste must not replace
    # another project, recreate dismissed memories or undo the user's edits.
    text_digest = dossier.get("text_sha256") if dossier.get("source_kind") in {"text_import", "ephemeral_upload"} else None
    p: Project | None = None
    if project_id is not None:
        p = await session.scalar(
            select(Project).where(
                Project.id == project_id,
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
            ).limit(1)
        )
        if p is None:
            raise LookupError("project_not_found")
    elif text_digest and not repo_url:
        p = await session.scalar(
            select(Project).where(
                Project.workspace_id == ws.id,
                Project.archived_at.is_(None),
                Project.meta["kind"].as_string() == kind,
                Project.meta["text_sha256"].as_string() == text_digest,
            ).limit(1)
        )
        if p is not None:
            if commit:
                await session.commit()
            return p, []
    elif repo_url:
        p = (
            await session.execute(
                select(Project).where(
                    Project.workspace_id == ws.id,
                    Project.repo_url == repo_url,
                    Project.archived_at.is_(None),
                ).limit(1)
            )
        ).scalar_one_or_none()
    else:
        p = (
            await session.execute(
                select(Project).where(
                    Project.workspace_id == ws.id,
                    Project.name == project_name,
                    Project.archived_at.is_(None),
                    func.coalesce(Project.meta["kind"].as_string(), "") == kind,
                ).limit(1)
            )
        ).scalar_one_or_none()

    existing_meta = dict(p.meta or {}) if p else {}
    merged_profile = {**(project_profile(p) if p else {}), **(dossier.get("profile") or {})}
    fetch_status = str(dossier.get("fetch_status") or existing_meta.get("fetch_status") or "live").strip().lower()
    source_kind = str(dossier.get("source_kind") or "").strip().lower()
    failed_fetch_statuses = {
        "fetch_failed",
        "not_found",
        "auth_required",
        "offline_skipped",
        "error",
        "anti_bot_blocked",
        "login_wall_requires_capture",
    }
    if fetch_status in ("live", "live_edge") or (
        source_kind in ("ephemeral_upload", "pasted_text", "text_import", "resume_text")
        and fetch_status not in failed_fetch_statuses
    ):
        derived_status = "SUCCESS"
    elif fetch_status in failed_fetch_statuses:
        derived_status = "FAILED"
    else:
        derived_status = "PARTIAL"

    next_meta = {
        **existing_meta,
        "kind": kind,
        "description": dossier.get("summary") or existing_meta.get("description") or "",
        "profile": merged_profile,
        "profile_version": int(existing_meta.get("profile_version") or 0) + 1,
        "profile_updated_at": now.isoformat(),
        "stack": list(dossier.get("stack") or []),
        "key_highlights": list(dossier.get("key_highlights") or []),
        "interview_probes": list(dossier.get("interview_probes") or []),
        "file_tree_sample": list(dossier.get("file_tree_sample") or []),
        "source_kind": dossier.get("source_kind"),
        "source_filename": dossier.get("source_filename"),
        "source_url": repo_url or existing_meta.get("source_url"),
        "file_kind": dossier.get("file_kind"),
        "platform_label": dossier.get("platform_label") or existing_meta.get("platform_label"),
        "fetch_mode": dossier.get("fetch_mode"),
        "fetch_status": fetch_status,
        "fetch_warning": dossier.get("fetch_warning") or "",
        "platform_guidance": dossier.get("platform_guidance") or "",
        "fallback_actions": list(dossier.get("fallback_actions") or []),
        "needs_manual_supplement": bool(dossier.get("needs_manual_supplement", False)),
        "raw_file_persisted": False,
    }
    if text_digest:
        next_meta["text_sha256"] = text_digest
    if dossier.get("repo_alias"):
        next_meta["repo_alias"] = str(dossier["repo_alias"]).strip()[:160]
    if dossier.get("source_origin"):
        next_meta["source_origin"] = str(dossier["source_origin"]).strip()[:120]
    if "source_ready" in dossier:
        next_meta["source_ready"] = bool(dossier["source_ready"])
    elif fetch_status == "live_edge":
        next_meta["source_ready"] = True
    commit_sha = str(dossier.get("commit_sha") or "").strip()[:64] or None
    if p is None:
        p = Project(
            workspace_id=ws.id,
            name=project_name[:255],
            repo_url=repo_url,
            owner=owner[:255],
            repo=repo[:255],
            branch=str(dossier.get("default_branch") or ("main" if repo_url else ""))[:128],
            status=derived_status,
            last_seen_sha=commit_sha,
            last_scanned_at=now,
            meta=next_meta,
        )
        session.add(p)
        await session.flush()
        if created_ids is not None:
            created_ids.append(p.id)
    else:
        p.name = project_name[:255]
        if repo_url:
            p.repo_url = repo_url
        if owner:
            p.owner = owner[:255]
        if repo:
            p.repo = repo[:255]
        if commit_sha:
            p.last_seen_sha = commit_sha
        p.status = derived_status
        p.last_scanned_at = now
        p.meta = next_meta
        await session.flush()

    memories_updated: list[dict] = []
    for entry in dossier.get("memories") or []:
        old_slot = str(entry.get("slot_key") or "")[:64]
        suffix = old_slot.rsplit(":", 1)[-1] if old_slot.startswith("project:") else old_slot
        slot_key = f"project:{p.id}:{suffix}"[:64] if suffix else None
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        existing_mem = None
        if slot_key:
            existing_mem = (
                await session.execute(
                    select(MemoryItem).where(
                        MemoryItem.workspace_id == ws.id,
                        MemoryItem.mtype == "ProjectUnderstanding",
                        MemoryItem.meta["project_id"].as_integer() == p.id,
                        MemoryItem.slot_key.in_((slot_key, old_slot)),
                        MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                    ).limit(1)
                )
            ).scalar_one_or_none()
        is_llm_synthesized = bool(dossier.get("deep_synthesized"))
        gen_mode = str(dossier.get("generation_mode") or ("llm" if is_llm_synthesized else "degraded_no_llm"))
        mem_meta = {
            "project_id": p.id,
            "project_name": p.name,
            "source_kind": dossier.get("source_kind"),
            "raw_file_persisted": False,
            "deep_synthesized": is_llm_synthesized,
            "generation_mode": gen_mode,
        }
        if existing_mem is not None:
            existing_mem.slot_key = slot_key
            existing_mem.content = content
            existing_mem.tier = MemoryItem.TIER_LONG_TERM
            existing_mem.importance = float(entry.get("importance") or 0.85)
            existing_mem.updated_at = now
            existing_mem.confirmed_at = existing_mem.confirmed_at or now
            existing_mem.freshness = "CURRENT"
            existing_mem.revision = int(existing_mem.revision or 1) + 1
            existing_mem.meta = {**(existing_mem.meta or {}), **mem_meta}
            mem_row = existing_mem
        else:
            mem_row = MemoryItem(
                workspace_id=ws.id,
                mtype="ProjectUnderstanding",
                content=content,
                tier=MemoryItem.TIER_LONG_TERM,
                slot_key=slot_key,
                importance=float(entry.get("importance") or 0.85),
                source="AI_AUTO" if is_llm_synthesized else "RULE_EXTRACT",
                source_ref=f"project-scan:{p.id}",
                status=MemoryItem.STATUS_ACTIVE,
                confirmed_at=now,
                freshness="CURRENT",
                meta=mem_meta,
            )
            session.add(mem_row)
            await session.flush()
        memories_updated.append({
            "id": mem_row.id,
            "mtype": mem_row.mtype,
            "tier": mem_row.tier,
            "slot_key": mem_row.slot_key,
            "content": mem_row.content,
            "status": mem_row.status,
        })
    if commit:
        await session.commit()
    return p, memories_updated


async def archive_project(session: AsyncSession, workspace_id: int, project_id: int) -> bool:
    """Use the same memory and lease fences for user archive and import undo."""
    await session.execute(text("SELECT pg_advisory_xact_lock(20261117, 0)"))
    await lock_project_memories(session, workspace_id)
    project = await session.scalar(select(Project).where(
        Project.id == project_id, Project.workspace_id == workspace_id, Project.archived_at.is_(None),
    ))
    if project is None:
        return False
    memories = await session.scalars(select(MemoryItem).where(
        MemoryItem.workspace_id == workspace_id, MemoryItem.meta["project_id"].as_integer() == project_id,
    ))
    for memory in memories:
        if memory.status in (MemoryItem.STATUS_ACTIVE, MemoryItem.STATUS_CANDIDATE, "PENDING_REVIEW"):
            memory.status = MemoryItem.STATUS_SUPERSEDED
        memory.revision += 1
        memory.meta = {**(memory.meta or {}), "project_deleted": True}
    project.archived_at = datetime.now(timezone.utc)
    project.pending_update = None
    runs = await session.scalars(select(ProjectAnalysis).where(
        ProjectAnalysis.project_id == project_id, ProjectAnalysis.status.in_(project_jobs.OPEN),
    ).with_for_update())
    for run in runs:
        run.status = "CANCELLED"
        steps = await session.scalars(select(AnalysisStep).where(
            AnalysisStep.run_id == run.id, AnalysisStep.status != "SUCCEEDED",
        ))
        for step in steps:
            step.status = "CANCELLED"
            step.fencing_token += 1
            step.lease_owner = step.lease_expires_at = None
    await session.flush()
    return True


async def enqueue_deep_repo_analysis_domain(
    session: AsyncSession,
    ws: Workspace,
    project: Project,
    *,
    force_new: bool = False,
    acknowledge_source_transfer: bool = False,
) -> tuple[int | None, bool]:
    """Server never clones repos or queues unpinned local autopilot scans without a paired device."""
    from app.platform.runtime.profile import get_profile_defaults

    if not get_profile_defaults().can_transfer_source:
        return None, False
    settings = await settings_for(session, ws.id)
    consent_required = not settings["enabled"] or settings.get("consent_version") != CONSENT_VERSION
    if not await has_paired_device(session, ws.id):
        return None, False
    if project_kind(project) not in ("github", "gitcode") or not (project.owner and project.repo):
        return None, consent_required
    try:
        config, _, rt_settings = await runtime_config(session, ws.id, require_consent=False)
        workspace_consented = bool(rt_settings["enabled"] and rt_settings.get("consent_version") == CONSENT_VERSION)
        if not acknowledge_source_transfer and not workspace_consented:
            return None, True
        await session.execute(text("SELECT pg_advisory_xact_lock(20261117, 0)"))
        pipeline, prompt = versions()
        run = await project_jobs.enqueue(
            session,
            project,
            uuid4().hex,
            mode="full",
            budget=rt_settings["budget"],
            reuse_open=not force_new,
            model_config_fingerprint=model_fingerprint(config),
            pipeline_version=pipeline,
            prompt_bundle_version=prompt,
        )
        if run.status in project_jobs.OPEN:
            await session.flush()
            await session.refresh(run, with_for_update=True)
            if acknowledge_source_transfer:
                run.result_meta = {**(run.result_meta or {}), "source_transfer_consent": CONSENT_VERSION}
                await session.flush()
            if run.status == "BLOCKED" and await session.scalar(
                select(AnalysisStep.id).where(
                    AnalysisStep.run_id == run.id,
                    AnalysisStep.status == "BLOCKED",
                    AnalysisStep.error_category == "CONSENT_REQUIRED",
                ).limit(1)
            ):
                await project_jobs.control_run(session, run.id, ws.id, "resume")
        await session.commit()
        return run.id, not workspace_consented
    except Exception:
        await session.rollback()
        return None, consent_required
