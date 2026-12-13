"""Idempotent ProjectCard v1 upward import: schema guard, secret scrub, project/memory sync."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.project.card_schema import ProjectCardV1, parse_project_card_v1
from app.models import MemoryItem, Project, ProjectCard, Workspace
from app.platform.security.chat_secret_guard import scrub_chat_secrets


def _scrub_card_value(value: Any, detected_kinds: set[str]) -> Any:
    if isinstance(value, str):
        res = scrub_chat_secrets(value)
        if res.redacted:
            detected_kinds.update(res.detected_kinds)
        return res.scrubbed_text
    if isinstance(value, list):
        return [_scrub_card_value(item, detected_kinds) for item in value]
    if isinstance(value, dict):
        return {k: _scrub_card_value(v, detected_kinds) for k, v in value.items()}
    return value


async def _find_or_create_project(session: AsyncSession, workspace_id: int, card: ProjectCardV1) -> Project:
    repo_name = card.repo.name
    stmt = (
        select(Project)
        .where(Project.workspace_id == workspace_id, Project.repo == repo_name, Project.archived_at.is_(None))
        .order_by(Project.id.desc())
        .limit(1)
    )
    proj = await session.scalar(stmt)
    now = datetime.now(timezone.utc)
    meta_patch = {
        "kind": "local_card",
        "languages": card.repo.languages,
        "latest_card_id": card.card_id,
        "latest_card_phase": card.phase,
    }
    if proj is None:
        proj = Project(
            workspace_id=workspace_id,
            name=repo_name,
            repo_url="",
            owner="local",
            repo=repo_name,
            branch=card.repo.branch or "main",
            status="SUCCESS",
            last_commit_sha=card.repo.commit_sha,
            last_scanned_at=now,
            meta=meta_patch,
        )
        session.add(proj)
        await session.flush()
    else:
        proj.branch = card.repo.branch or proj.branch
        proj.status = "SUCCESS"
        proj.last_commit_sha = card.repo.commit_sha
        proj.last_scanned_at = now
        proj.meta = {**(proj.meta or {}), **meta_patch}
    return proj


async def _sync_card_memories(
    session: AsyncSession,
    workspace_id: int,
    project: Project,
    card_dict: dict[str, Any],
) -> tuple[int, list[MemoryItem]]:
    card_id = card_dict["card_id"]
    commit_sha = card_dict["repo"]["commit_sha"]
    now = datetime.now(timezone.utc)

    entries: list[tuple[str, str, str]] = [
        ("summary", "ProjectUnderstanding", f"[{card_dict['repo']['name']}] {card_dict['summary']}")
    ]
    for idx, dec in enumerate(card_dict.get("decisions") or ()):
        title = dec.get("title") or f"Decision {idx + 1}"
        rationale = dec.get("rationale") or ""
        entries.append((f"decision_{idx}", "ProjectDecision", f"[{card_dict['repo']['name']}] {title}: {rationale}".strip()))
    for idx, wp in enumerate(card_dict.get("weak_points") or ()):
        claim = wp.get("claim") or ""
        if claim:
            entries.append((f"weak_{idx}", "ProjectIssue", f"[{card_dict['repo']['name']}] {claim}".strip()))

    count = 0
    synced_rows: list[MemoryItem] = []
    for fact_key, mtype, content in entries[:25]:
        slot_suffix = hashlib.sha256(f"{card_id}:{fact_key}".encode("utf-8")).hexdigest()[:16]
        slot_key = f"card:{project.id}:{slot_suffix}"[:64]
        existing = await session.scalar(
            select(MemoryItem).where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.slot_key == slot_key,
            ).limit(1)
        )
        meta = {
            "project_id": project.id,
            "card_id": card_id,
            "commit_sha": commit_sha,
            "source_revision": commit_sha,
            "fact_key": fact_key,
            "provenance": "repository_observation",
        }
        if existing is None:
            row_mem = MemoryItem(
                workspace_id=workspace_id,
                mtype=mtype,
                content=content,
                tier=MemoryItem.TIER_LONG_TERM,
                slot_key=slot_key,
                source="card_import",
                source_ref=f"project_card:{card_id}@{commit_sha[:12]}",
                status=MemoryItem.STATUS_ACTIVE,
                meta=meta,
                confirmed_at=now,
                freshness="CURRENT",
            )
            session.add(row_mem)
            synced_rows.append(row_mem)
        else:
            existing.mtype = mtype
            existing.content = content
            existing.source = "card_import"
            existing.source_ref = f"project_card:{card_id}@{commit_sha[:12]}"
            existing.meta = {**(existing.meta or {}), **meta}
            existing.updated_at = now
            existing.revision = int(existing.revision or 1) + 1
            synced_rows.append(existing)
        count += 1
    await session.flush()
    return count, synced_rows


async def import_project_card(
    session: AsyncSession,
    workspace: Workspace,
    raw_card: dict[str, Any],
    *,
    device_id: int | None = None,
    project: Project | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Validate, secondary-scrub, and idempotently upsert a ProjectCard v1 payload."""
    if workspace.is_demo or workspace.slug == "demo":
        raise PermissionError("演示工作区仅支持只读浏览。")

    parsed = parse_project_card_v1(raw_card)
    card_dict = parsed.model_dump()
    from app.platform.runtime.profile import get_profile_defaults
    if not get_profile_defaults().can_transfer_source:
        for decision in card_dict.get("decisions") or []:
            if any(ref.get("excerpt") for ref in decision.get("citations") or []):
                raise ValueError("SOURCE_EXCERPTS_LOCAL_ONLY: upload a card without source excerpts")
        for point in card_dict.get("weak_points") or []:
            if any(ref.get("excerpt") for ref in point.get("evidence") or []):
                raise ValueError("SOURCE_EXCERPTS_LOCAL_ONLY: upload a card without source excerpts")

    detected_kinds: set[str] = set()
    scrubbed_card = _scrub_card_value(card_dict, detected_kinds)
    if detected_kinds:
        report = dict(scrubbed_card["redaction_report"])
        report["secrets_redacted_count"] = int(report.get("secrets_redacted_count") or 0) + len(detected_kinds)
        patterns = list(dict.fromkeys([*(report.get("patterns_matched") or ()), *sorted(detected_kinds)]))
        report["patterns_matched"] = patterns[:50]
        scrubbed_card["redaction_report"] = report

    await session.execute(text("SELECT pg_advisory_xact_lock(20261210, :ws)"), {"ws": workspace.id})
    if project is not None:
        now = datetime.now(timezone.utc)
        project.branch = parsed.repo.branch or project.branch
        project.last_commit_sha = parsed.repo.commit_sha or project.last_commit_sha
        project.last_scanned_at = now
        existing_meta = dict(project.meta or {})
        project.meta = {
            **existing_meta,
            "languages": list(parsed.repo.languages or existing_meta.get("languages") or []),
            "latest_card_id": parsed.card_id,
            "latest_card_phase": parsed.phase,
        }
        await session.flush()
    else:
        project = await _find_or_create_project(session, workspace.id, parsed)

    existing = await session.scalar(
        select(ProjectCard)
        .where(
            ProjectCard.workspace_id == workspace.id,
            ProjectCard.card_id == scrubbed_card["card_id"],
            ProjectCard.commit_sha == scrubbed_card["repo"]["commit_sha"],
        )
        .with_for_update()
    )
    created = existing is None
    if existing is None:
        row = ProjectCard(
            workspace_id=workspace.id,
            project_id=project.id,
            card_id=scrubbed_card["card_id"],
            schema_version=scrubbed_card["schema_version"],
            phase=scrubbed_card["phase"],
            commit_sha=scrubbed_card["repo"]["commit_sha"],
            repo_name=scrubbed_card["repo"]["name"],
            summary=scrubbed_card["summary"],
            card_json=scrubbed_card,
            coverage_json=scrubbed_card["coverage"],
            answerability_score=float(scrubbed_card["answerability"]["rate"]),
            authorship_json=scrubbed_card["authorship"],
            risks_json=scrubbed_card["risks"],
            redaction_report=scrubbed_card["redaction_report"],
            source="card_import",
            device_id=device_id,
        )
        session.add(row)
        await session.flush()
    else:
        row = existing
        row.project_id = project.id
        row.phase = scrubbed_card["phase"]
        row.repo_name = scrubbed_card["repo"]["name"]
        row.summary = scrubbed_card["summary"]
        row.card_json = scrubbed_card
        row.coverage_json = scrubbed_card["coverage"]
        row.answerability_score = float(scrubbed_card["answerability"]["rate"])
        row.authorship_json = scrubbed_card["authorship"]
        row.risks_json = scrubbed_card["risks"]
        row.redaction_report = scrubbed_card["redaction_report"]
        row.device_id = device_id or row.device_id
        row.updated_at = datetime.now(timezone.utc)

    await session.flush()
    imported_memories, synced_memories = await _sync_card_memories(session, workspace.id, project, scrubbed_card)

    from app.domains.learning.knowledge_links import link_entities

    prov = str(scrubbed_card.get("provenance") or "cli_scanner")
    await link_entities(
        session,
        workspace.id,
        "project_card",
        row.id,
        "project",
        project.id,
        "about_project",
        provenance=prov,
        meta={"card_id": row.card_id, "commit_sha": row.commit_sha},
    )
    for mem_row in synced_memories:
        await link_entities(
            session,
            workspace.id,
            "project_card",
            row.id,
            "memory",
            mem_row.id,
            "evidences",
            provenance=prov,
            meta={"card_id": row.card_id, "mtype": mem_row.mtype},
        )

    if commit:
        await session.commit()
        await session.refresh(row)
    else:
        await session.flush()

    return {
        "id": row.id,
        "card_id": row.card_id,
        "project_id": row.project_id,
        "commit_sha": row.commit_sha,
        "phase": row.phase,
        "schema_version": row.schema_version,
        "imported_memories_count": imported_memories,
        "scrubbed_secret_kinds": sorted(detected_kinds),
        "created": created,
    }


__all__ = ["import_project_card"]
