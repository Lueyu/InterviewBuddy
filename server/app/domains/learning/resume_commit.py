"""Persistence, project merge/promotion, read/delete, and project listing for Twin Resume Intake."""
from __future__ import annotations

import hashlib
import re
from datetime import datetime, timezone
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.asset_mirrors import schedule_workspace_asset_sync_after_commit
from app.domains.learning.resume_intake_models import ResumeCommitRequest, render_resume_markdown
from app.domains.project.import_persistence import upsert_scanned_project_and_memories
from app.models import AppSetting, CareerAsset, MemoryItem, Project, Workspace
from app.platform.workspace.authored_store import ensure_no_authored_secrets


def _build_project_dossier_from_draft(
    *,
    name: str,
    summary: str,
    role: str,
    responsibilities: str,
    outcomes: str,
    stack: list[str],
    key_highlights: list[str],
    interview_probes: list[str],
    source_filename: str,
    file_kind: str,
    generation_mode: str,
) -> dict[str, Any]:
    clean_stack = list(dict.fromkeys(s.strip() for s in stack if s.strip()))[:16]
    clean_highlights = list(dict.fromkeys(h.strip() for h in key_highlights if h.strip()))[:8]
    clean_probes = list(dict.fromkeys(q.strip() for q in interview_probes if q.strip()))[:8]
    slug = hashlib.sha1(name.encode("utf-8")).hexdigest()[:10]
    overview_bits = [summary.strip()] if summary.strip() else []
    if outcomes.strip():
        overview_bits.append(f"量化成果：{outcomes.strip()}")
    if clean_stack:
        overview_bits.append(f"技术栈：{', '.join(clean_stack[:10])}")
    memories: list[dict[str, Any]] = []
    if overview_bits:
        memories.append({
            "mtype": "ProjectUnderstanding",
            "slot_key": f"project:{slug}:overview",
            "importance": 0.9,
            "content": f"项目「{name}」：" + "；".join(overview_bits)[:900],
        })
    if clean_highlights:
        memories.append({
            "mtype": "ProjectUnderstanding",
            "slot_key": f"project:{slug}:highlights",
            "importance": 0.86,
            "content": f"项目「{name}」关键亮点：" + "；".join(clean_highlights[:4])[:900],
        })
    return {
        "name": name[:160],
        "source_kind": "ephemeral_upload",
        "source_origin": "resume",
        "source_filename": source_filename,
        "file_kind": file_kind,
        "provider": "resume",
        "platform_label": "个人简历",
        "fetch_status": "live",
        "fetch_mode": "resume_commit",
        "summary": summary.strip()[:1200],
        "stack": clean_stack,
        "key_highlights": clean_highlights,
        "interview_probes": clean_probes,
        "file_tree_sample": [],
        "profile": {
            "background": summary.strip()[:1200],
            "role": role.strip()[:120],
            "responsibilities": responsibilities.strip()[:1200],
            "outcomes": outcomes.strip()[:1000],
            "stack": ", ".join(clean_stack),
            "decisions": "；".join(clean_highlights[:4])[:1200],
        },
        "memories": memories,
        "raw_file_persisted": False,
        "deep_synthesized": generation_mode == "llm",
        "generation_mode": generation_mode,
        "text_sha256": hashlib.sha256(f"{name}|{summary}|{outcomes}".encode("utf-8")).hexdigest(),
    }


async def _merge_resume_into_existing_project(
    session: AsyncSession,
    ws: Workspace,
    target_project_id: int,
    dossier: dict[str, Any],
) -> Project | None:
    proj = await session.scalar(
        select(Project).where(
            Project.id == target_project_id,
            Project.workspace_id == ws.id,
            Project.archived_at.is_(None),
        )
    )
    if proj is None:
        return None
    now = datetime.now(timezone.utc)
    meta = dict(proj.meta or {})
    existing_profile = dict(meta.get("profile") or {}) if isinstance(meta.get("profile"), dict) else {}
    incoming_profile = dict(dossier.get("profile") or {})
    for key in ("role", "responsibilities", "outcomes", "decisions"):
        if incoming_profile.get(key):
            existing_profile[key] = incoming_profile[key]
    if incoming_profile.get("background") and not existing_profile.get("background"):
        existing_profile["background"] = incoming_profile["background"]

    merged_stack = list(dict.fromkeys([*(meta.get("stack") or []), *(dossier.get("stack") or [])]))[:16]
    merged_highlights = list(dict.fromkeys([*(dossier.get("key_highlights") or []), *(meta.get("key_highlights") or [])]))[:10]
    merged_probes = list(dict.fromkeys([*(dossier.get("interview_probes") or []), *(meta.get("interview_probes") or [])]))[:10]
    if merged_stack:
        existing_profile["stack"] = ", ".join(merged_stack)

    proj.meta = {
        **meta,
        "description": str(meta.get("description") or "").strip() or dossier.get("summary") or "",
        "resume_summary": dossier.get("summary") or "",
        "profile": existing_profile,
        "profile_version": int(meta.get("profile_version") or 0) + 1,
        "profile_updated_at": now.isoformat(),
        "stack": merged_stack,
        "key_highlights": merged_highlights,
        "interview_probes": merged_probes,
        "resume_linked": True,
        "resume_synced_at": now.isoformat(),
    }
    await session.flush()

    for entry in dossier.get("memories") or []:
        content = str(entry.get("content") or "").strip()
        if not content:
            continue
        slot_suffix = str(entry.get("slot_key") or "").rsplit(":", 1)[-1] or "resume"
        slot_key = f"project:{proj.id}:resume_{slot_suffix}"[:64]
        existing_mem = await session.scalar(
            select(MemoryItem).where(
                MemoryItem.workspace_id == ws.id,
                MemoryItem.slot_key == slot_key,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
            ).limit(1)
        )
        mem_meta = {
            "project_id": proj.id,
            "project_name": proj.name,
            "source_kind": "resume_commit",
            "provenance": "user_statement",
            "user_confirmed": True,
            "generation_mode": dossier.get("generation_mode") or "llm",
        }
        if existing_mem is not None:
            existing_mem.content = content
            existing_mem.updated_at = now
            existing_mem.revision = int(existing_mem.revision or 1) + 1
            existing_mem.meta = {**(existing_mem.meta or {}), **mem_meta}
        else:
            session.add(MemoryItem(
                workspace_id=ws.id,
                mtype="ProjectUnderstanding",
                content=content,
                tier=MemoryItem.TIER_LONG_TERM,
                slot_key=slot_key,
                importance=0.9,
                source="USER",
                source_ref=f"resume-merge:{proj.id}",
                status=MemoryItem.STATUS_ACTIVE,
                confirmed_at=now,
                freshness="CURRENT",
                meta=mem_meta,
            ))
    await session.flush()
    return proj


def _serialize_resume_asset(asset: CareerAsset | None) -> dict[str, Any] | None:
    if asset is None or not isinstance(asset.meta, dict):
        return None
    meta = asset.meta
    return {
        "id": asset.id,
        "name": asset.name,
        "revision": int(meta.get("revision") or 1),
        "source_filename": meta.get("source_filename") or "",
        "source_kind": meta.get("source_kind") or "pdf",
        "generation_mode": meta.get("generation_mode") or "llm",
        "model_id": meta.get("model_id"),
        "redacted_contacts": bool(meta.get("redacted_contacts", True)),
        "redacted_count": int(meta.get("redacted_count") or 0),
        "page_count": int(meta.get("page_count") or 1),
        "updated_at": meta.get("updated_at") or (asset.synced_at.isoformat() if asset.synced_at else None),
        "candidate": meta.get("candidate") or {},
        "education": list(meta.get("education") or []),
        "experiences": list(meta.get("experiences") or []),
        "projects": list(meta.get("projects") or []),
        "honors": list(meta.get("honors") or []),
        "weaknesses": list(meta.get("weaknesses") or []),
    }


async def commit_resume_dossier(
    session: AsyncSession,
    ws: Workspace,
    body: ResumeCommitRequest,
) -> dict[str, Any]:
    """Atomically persist user-reviewed Resume into CareerAsset(RESUME), create/merge Projects, and sync RAG."""
    markdown = render_resume_markdown(body.model_dump())
    ensure_no_authored_secrets(markdown)

    now = datetime.now(timezone.utc)
    content_hash = hashlib.sha256(markdown.encode("utf-8")).hexdigest()
    asset = await session.scalar(
        select(CareerAsset)
        .where(CareerAsset.workspace_id == ws.id, CareerAsset.kind == "RESUME")
        .order_by(CareerAsset.id.desc())
        .limit(1)
    )
    prev_rev = int((asset.meta or {}).get("revision") or 0) if asset and isinstance(asset.meta, dict) else 0
    cand_name = (body.candidate.name or "").strip()
    asset_name = f"{cand_name} 个人简历" if cand_name else (body.source_filename or "个人简历档案")[:180]

    stored_meta: dict[str, Any] = {
        "revision": prev_rev + 1,
        "source_filename": body.source_filename,
        "source_kind": body.source_kind,
        "generation_mode": body.generation_mode,
        "model_id": body.model_id,
        "redacted_contacts": body.redacted_contacts,
        "redacted_count": body.redacted_count,
        "page_count": body.page_count,
        "raw_file_persisted": False,
        "updated_at": now.isoformat(),
        "candidate": body.candidate.model_dump(),
        "education": [e.model_dump() for e in body.education],
        "experiences": [e.model_dump(exclude={"promote_to_project", "target_project_id"}) for e in body.experiences],
        "projects": [p.model_dump(exclude={"selected", "action", "target_project_id"}) for p in body.projects],
        "honors": [h.model_dump() for h in body.honors],
        "weaknesses": [w.strip() for w in body.weaknesses if w.strip()],
        "markdown": markdown,
    }
    if asset is None:
        asset = CareerAsset(
            workspace_id=ws.id, kind="RESUME", name=asset_name[:255],
            content_hash=content_hash, synced_at=now, meta=stored_meta,
        )
        session.add(asset)
    else:
        asset.name = asset_name[:255]
        asset.content_hash = content_hash
        asset.synced_at = now
        asset.meta = stored_meta
    await session.flush()

    if body.apply_target_focus:
        if body.candidate.target_role_suggestion.strip():
            ws.target_role = body.candidate.target_role_suggestion.strip()[:160]
        if body.candidate.target_level_suggestion.strip():
            ws.target_level = body.candidate.target_level_suggestion.strip()[:80]
        await session.flush()

    created_projects: list[dict[str, Any]] = []
    merged_projects: list[dict[str, Any]] = []
    for item in body.projects:
        if not item.selected or item.action == "skip":
            continue
        dossier = _build_project_dossier_from_draft(
            name=item.name, summary=item.summary, role=item.role, responsibilities=item.responsibilities,
            outcomes=item.outcomes, stack=item.stack, key_highlights=item.key_highlights,
            interview_probes=item.interview_probes, source_filename=body.source_filename,
            file_kind=body.source_kind, generation_mode=body.generation_mode,
        )
        if item.action == "merge" and item.target_project_id:
            merged = await _merge_resume_into_existing_project(session, ws, item.target_project_id, dossier)
            if merged is not None:
                merged_projects.append({"id": merged.id, "name": merged.name})
                continue
        proj, _mems = await upsert_scanned_project_and_memories(session, ws, dossier, kind="resume", commit=False)
        created_projects.append({"id": proj.id, "name": proj.name})

    for exp in body.experiences:
        if not exp.promote_to_project:
            continue
        exp_name = " · ".join(x for x in (exp.company.strip(), exp.role.strip()) if x) or "工作项目经历"
        dossier = _build_project_dossier_from_draft(
            name=exp_name, summary=exp.summary.strip() or ("；".join(exp.highlights[:3])),
            role=exp.role, responsibilities="；".join(exp.highlights[:4]), outcomes="",
            stack=exp.stack, key_highlights=exp.highlights[:6], interview_probes=[],
            source_filename=body.source_filename, file_kind=body.source_kind, generation_mode=body.generation_mode,
        )
        if exp.target_project_id:
            merged = await _merge_resume_into_existing_project(session, ws, exp.target_project_id, dossier)
            if merged is not None:
                merged_projects.append({"id": merged.id, "name": merged.name})
                continue
        proj, _mems = await upsert_scanned_project_and_memories(session, ws, dossier, kind="resume", commit=False)
        created_projects.append({"id": proj.id, "name": proj.name})

    schedule_workspace_asset_sync_after_commit(session, ws.id)
    await session.commit()
    return {
        "committed": True,
        "resume": _serialize_resume_asset(asset),
        "created_projects": created_projects,
        "merged_projects": merged_projects,
        "total_projects_affected": len(created_projects) + len(merged_projects),
        "rag_sync_scheduled": True,
    }


async def load_resume_dossier(session: AsyncSession, workspace_id: int) -> dict[str, Any] | None:
    asset = await session.scalar(
        select(CareerAsset)
        .where(CareerAsset.workspace_id == workspace_id, CareerAsset.kind == "RESUME")
        .order_by(CareerAsset.id.desc())
        .limit(1)
    )
    return _serialize_resume_asset(asset)


async def load_resume_focus_line(session: AsyncSession, workspace_id: int, language: str = "zh-CN") -> str | None:
    dossier = await load_resume_dossier(session, workspace_id)
    if not dossier:
        return None
    cand = dossier.get("candidate") or {}
    head = " · ".join(str(cand.get(k) or "").strip() for k in ("name", "current_role", "current_company") if str(cand.get(k) or "").strip())
    edus = [e for e in (dossier.get("education") or []) if isinstance(e, dict)]
    edu = " / ".join(" ".join(x for x in (str(e.get("school") or "").strip(), str(e.get("degree") or "").strip()) if x) for e in edus[:2]).strip()
    bits = [x for x in (head, edu) if x]
    if not bits:
        return None
    return ("Resume: " if language == "en" else "简历背景: ") + " | ".join(bits)[:96]


async def delete_resume_dossier(session: AsyncSession, workspace_id: int) -> bool:
    rows = (
        await session.scalars(select(CareerAsset).where(CareerAsset.workspace_id == workspace_id, CareerAsset.kind == "RESUME"))
    ).all()
    if not rows:
        return False
    for row in rows:
        await session.delete(row)
    schedule_workspace_asset_sync_after_commit(session, workspace_id)
    await session.commit()
    return True


async def list_twin_projects_summary(session: AsyncSession, workspace_id: int) -> list[dict[str, Any]]:
    projects = (
        await session.scalars(
            select(Project).where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
            .order_by(Project.id.desc()).limit(24)
        )
    ).all()
    narr_row = await session.get(AppSetting, f"ws:{workspace_id}:twin_latest_narratives")
    cached_pid = narr_row.value.get("project_id") if narr_row and isinstance(narr_row.value, dict) else None
    out: list[dict[str, Any]] = []
    for p in projects:
        meta = p.meta if isinstance(p.meta, dict) else {}
        profile = meta.get("profile") if isinstance(meta.get("profile"), dict) else {}
        summary = str(meta.get("description") or meta.get("resume_summary") or profile.get("background") or "").strip()
        outcomes = str(profile.get("outcomes") or "").strip()
        stack = [str(s).strip() for s in (meta.get("stack") or []) if str(s).strip()][:8]
        source_ready = bool(meta.get("source_ready")) or str(meta.get("fetch_status") or "") == "live_edge"
        source_origin = str(meta.get("source_origin") or meta.get("kind") or "").strip()
        has_metrics = bool(outcomes) or bool(re.search(r"\d+(?:\.\d+)?\s*(?:%|ms|s|秒|倍|QPS|Pod|项)", summary, re.I))
        out.append({
            "id": p.id, "name": p.name, "summary": summary[:220], "outcomes": outcomes[:180],
            "stack": stack, "repo_url": p.repo_url or "", "source_origin": source_origin,
            "source_ready": source_ready, "resume_linked": bool(meta.get("resume_linked") or source_origin == "resume"),
            "has_narratives": cached_pid == p.id, "missing_metrics": not has_metrics,
        })
    return out
