"""Idempotent ProjectCard v1 upward import: schema guard, secret scrub, project/memory sync."""
from __future__ import annotations

from datetime import datetime, timezone
import hashlib
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.project.card_schema import ProjectCardV1, parse_project_card_v1
from app.domains.project.memory import lock_project_memories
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


async def _bind_project(
    session: AsyncSession, workspace_id: int, card: ProjectCardV1, project: Project | None, existing: ProjectCard | None
) -> Project:
    """A CLI card has no remote owner. A matching directory name alone proves no attribution."""
    bound_id = existing.project_id if existing else None
    if project is not None:
        if project.workspace_id != workspace_id or project.archived_at or (bound_id and project.id != bound_id):
            raise ValueError("项目卡与当前项目不匹配，原有证据已保留。")
    elif bound_id:
        project = await session.scalar(select(Project).where(
            Project.workspace_id == workspace_id, Project.id == bound_id, Project.archived_at.is_(None),
        ))
        if project is None or (project.repo_url and project.last_seen_sha and project.last_seen_sha != card.repo.commit_sha):
            raise ValueError("项目已归档或版本已变化，请先同步当前的仓库链接。")
    else:
        project = await session.scalar(select(Project).where(
            Project.workspace_id == workspace_id, Project.archived_at.is_(None),
            Project.repo == card.repo.name, Project.meta["kind"].as_string() == "local_card",
            Project.meta["latest_card_id"].as_string() == card.card_id,
        ))
        if project is None:
            project = Project(workspace_id=workspace_id, name=card.repo.name, repo_url="", owner="local",
                              repo=card.repo.name, branch=card.repo.branch or "main", meta={"kind": "local_card"})
            session.add(project)

    meta = project.meta or {}
    project.branch = card.repo.branch or project.branch
    project.status = "SUCCESS"
    project.last_commit_sha = card.repo.commit_sha
    project.last_scanned_at = datetime.now(timezone.utc)
    project.meta = {
        **meta,
        "languages": list(card.repo.languages or meta.get("languages") or []),
        "latest_card_id": card.card_id,
        "latest_card_phase": card.phase,
    }
    await session.flush()
    return project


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
    # Fast cards contain file and symbol prompts, not independently established issues.
    issues = card_dict.get("weak_points") if card_dict.get("phase") == "deep" else ()
    for idx, wp in enumerate(issues or ()):
        claim = wp.get("claim") or ""
        if claim:
            entries.append((f"weak_{idx}", "ProjectIssue", f"[{card_dict['repo']['name']}] {claim}".strip()))

    prior = (await session.scalars(select(MemoryItem).where(
        MemoryItem.workspace_id == workspace_id,
        MemoryItem.slot_key.startswith(f"card:{project.id}:"),
        MemoryItem.meta["project_id"].as_integer() == project.id,
    ).order_by(MemoryItem.id))).all()
    latest = {item.slot_key: item for item in prior}
    synced_rows: list[MemoryItem] = []
    for fact_key, mtype, content in entries[:25]:
        slot_suffix = hashlib.sha256(f"{card_id}:{fact_key}".encode("utf-8")).hexdigest()[:16]
        slot_key = f"card:{project.id}:{slot_suffix}"[:64]
        existing = latest.get(slot_key)
        if existing and (
            existing.source != "card_import" or
            (existing.status != MemoryItem.STATUS_ACTIVE and not (
                existing.status == MemoryItem.STATUS_SUPERSEDED and (existing.meta or {}).get("replaced_by_card")
            ))
        ):
            continue  # Never revive a dismissal or replace a user's correction.
        meta = {
            "project_id": project.id,
            "card_id": card_id,
            "commit_sha": commit_sha,
            "source_revision": commit_sha,
            "fact_key": fact_key,
            "provenance": "repository_observation",
        }
        if (existing and existing.status == MemoryItem.STATUS_ACTIVE and existing.content == content
                and existing.mtype == mtype and (existing.meta or {}).get("commit_sha") == commit_sha):
            synced_rows.append(existing)
            continue
        row = MemoryItem(
            workspace_id=workspace_id, mtype=mtype, content=content,
            tier=MemoryItem.TIER_LONG_TERM, slot_key=slot_key, source="card_import",
            source_ref=f"project_card:{card_id}@{commit_sha[:12]}",
            status=MemoryItem.STATUS_ACTIVE, meta=meta, confirmed_at=now, freshness="CURRENT",
        )
        session.add(row)
        synced_rows.append(row)
    # Removed observations and their embeddings stay in history only.
    for item in prior:
        if item.source == "card_import" and item.status == MemoryItem.STATUS_ACTIVE and item not in synced_rows:
            item.status = MemoryItem.STATUS_SUPERSEDED
            item.revision += 1
            item.updated_at = now
            item.meta = {**item.meta, "replaced_by_card": card_id}
    await session.flush()
    return len(synced_rows), synced_rows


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

    await lock_project_memories(session, workspace.id)
    existing = await session.scalar(
        select(ProjectCard)
        .where(
            ProjectCard.workspace_id == workspace.id,
            ProjectCard.card_id == scrubbed_card["card_id"],
            ProjectCard.commit_sha == scrubbed_card["repo"]["commit_sha"],
        )
        .with_for_update()
    )
    if existing and existing.repo_name != parsed.repo.name:
        raise ValueError("项目卡所属仓库不匹配，原有证据已保留。")
    keep_deep = existing is not None and existing.phase == "deep" and parsed.phase == "fast"
    if keep_deep:
        # A routine WSS refresh of the same revision cannot downgrade a reviewed card.
        parsed = parse_project_card_v1(existing.card_json)
        scrubbed_card = existing.card_json
    project = await _bind_project(session, workspace.id, parsed, project, existing)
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
    elif keep_deep:
        row = existing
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
