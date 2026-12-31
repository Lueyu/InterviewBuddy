"""工作区题库/面经/学习笔记/脱敏项目档案/收藏 JD 增量指纹同步与测试夹具自动补齐镜像。"""
from __future__ import annotations

import hashlib
from typing import Any

from sqlalchemy import String, cast, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.asset_mirrors import (
    JD_STATE_ARCHIVED,
    LEGACY_STALE_SOURCE_KINDS,
    MIRRORED_SOURCE_KINDS,
    build_career_resume_mirror,
    build_jd_source_mirror,
    build_project_dossier_mirror,
    build_question_mirror,
    get_jd_collection_state,
)
from app.ai.rag.chunking import _MAX_SYNC_CACHE_ENTRIES, _SYNC_FINGERPRINT_CACHE
from app.ai.rag.knowledge_indexer import (
    delete_knowledge_document_index,
    upsert_mirrored_markdown_sources_batch,
)
from app.ai.rag.providers import get_embedding_provider
from app.models import (
    CareerAsset,
    ImportSession,
    JdSource,
    KnowledgeDocument,
    Project,
    ProjectCard,
    ProjectResumeDraft,
    Question,
    SearchChunk,
    StudyNote,
    StudyNoteVersion,
)


async def _workspace_sync_fingerprint(
    session: AsyncSession, workspace_id: int, *, effective_public: bool
) -> tuple[Any, ...]:
    from app.platform.workspace.visibility import bank_list_question_clause

    q_clause = bank_list_question_clause(workspace_id, mine=not effective_public)
    q_row = (
        await session.execute(
            select(
                func.count(Question.id),
                func.coalesce(
                    func.sum(
                        func.hashtext(
                            func.coalesce(Question.title, "")
                            + "|"
                            + func.coalesce(Question.topic, "")
                            + "|"
                            + func.coalesce(Question.company, "")
                            + "|"
                            + func.coalesce(cast(Question.tags, String), "")
                            + "|"
                            + func.coalesce(cast(Question.rubric, String), "")
                        )
                    ),
                    0,
                ),
            ).where(q_clause)
        )
    ).one()
    n_row = (
        await session.execute(
            select(
                func.count(StudyNote.id),
                func.coalesce(func.max(StudyNote.current_version_id), 0),
            ).where(StudyNote.workspace_id == workspace_id, StudyNote.current_version_id.is_not(None))
        )
    ).one()
    imp_row = (
        await session.execute(
            select(func.count(ImportSession.id), func.coalesce(func.max(ImportSession.id), 0)).where(
                ImportSession.workspace_id == workspace_id
            )
        )
    ).one()
    proj_row = (
        await session.execute(
            select(
                func.count(Project.id),
                func.coalesce(
                    func.sum(
                        func.hashtext(
                            func.coalesce(Project.name, "")
                            + "|"
                            + func.coalesce(cast(Project.meta, String), "")
                        )
                    ),
                    0,
                ),
            ).where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
        )
    ).one()
    card_row = (
        await session.execute(
            select(func.count(ProjectCard.id), func.coalesce(func.max(ProjectCard.updated_at), None)).where(
                ProjectCard.workspace_id == workspace_id
            )
        )
    ).one()
    draft_row = (
        await session.execute(
            select(
                func.count(ProjectResumeDraft.project_id),
                func.coalesce(func.sum(ProjectResumeDraft.revision), 0),
                func.coalesce(
                    func.sum(
                        func.hashtext(
                            func.coalesce(ProjectResumeDraft.contribution, "")
                            + "|"
                            + func.coalesce(ProjectResumeDraft.outcome, "")
                            + "|"
                            + func.coalesce(ProjectResumeDraft.content, "")
                        )
                    ),
                    0,
                ),
            ).where(ProjectResumeDraft.workspace_id == workspace_id)
        )
    ).one()
    jd_row = (
        await session.execute(
            select(
                func.count(JdSource.id),
                func.coalesce(
                    func.sum(
                        func.hashtext(
                            func.coalesce(JdSource.title, "")
                            + "|"
                            + func.coalesce(JdSource.raw_text, "")
                            + "|"
                            + func.coalesce(cast(JdSource.parsed, String), "")
                        )
                    ),
                    0,
                ),
            ).where(JdSource.workspace_id == workspace_id)
        )
    ).one()
    resume_row = (await session.execute(select(func.count(CareerAsset.id), func.coalesce(func.sum(func.hashtext(func.coalesce(CareerAsset.content_hash, "") + "|" + func.coalesce(CareerAsset.name, ""))), 0)).where(CareerAsset.workspace_id == workspace_id, CareerAsset.kind == "RESUME"))).one()
    stale_cnt = int(
        (
            await session.scalar(
                select(func.count(KnowledgeDocument.id)).where(
                    KnowledgeDocument.workspace_id == workspace_id,
                    KnowledgeDocument.source_kind.in_(list(LEGACY_STALE_SOURCE_KINDS)),
                )
            )
        )
        or 0
    )
    ws_chunk_pred = (
        or_(SearchChunk.workspace_id == workspace_id, SearchChunk.workspace_id.is_(None))
        if effective_public
        else (SearchChunk.workspace_id == workspace_id)
    )
    chunk_cnt = int((await session.scalar(select(func.count(SearchChunk.id)).where(ws_chunk_pred))) or 0)
    return (
        int(q_row[0] or 0),
        int(q_row[1] or 0),
        int(n_row[0] or 0),
        int(n_row[1] or 0),
        int(imp_row[0] or 0),
        int(imp_row[1] or 0),
        int(proj_row[0] or 0),
        int(proj_row[1] or 0),
        int(card_row[0] or 0),
        card_row[1].isoformat() if card_row[1] is not None else "",
        int(draft_row[0] or 0),
        int(draft_row[1] or 0),
        int(draft_row[2] or 0),
        int(jd_row[0] or 0),
        int(jd_row[1] or 0),
        int(resume_row[0] or 0),
        int(resume_row[1] or 0),
        stale_cnt,
        chunk_cnt,
    )


def _is_unchanged(
    prev: KnowledgeDocument | None,
    *,
    docs_with_chunks: set[int],
    sha: str,
    embed_model: str,
) -> bool:
    return bool(
        prev
        and prev.id in docs_with_chunks
        and prev.raw_sha256 == sha
        and prev.active_embedding_model == embed_model
        and prev.status == KnowledgeDocument.STATUS_READY
    )


async def sync_workspace_library_chunks(
    session: AsyncSession,
    workspace_id: int,
    *,
    include_public: bool = False,
) -> dict[str, Any]:
    """Out-of-band incremental sync of notes, questions, interview sets, project dossiers, and shortlisted JDs."""
    from app.platform.workspace.visibility import bank_list_question_clause, is_shared_public_bank_allowed

    effective_public = bool(include_public and await is_shared_public_bank_allowed(session, workspace_id))
    bind = session.get_bind()
    cache_key = (str(getattr(bind, "url", id(bind))), int(workspace_id), effective_public)
    fp_before = await _workspace_sync_fingerprint(session, workspace_id, effective_public=effective_public)
    cached = _SYNC_FINGERPRINT_CACHE.get(cache_key)
    if cached is not None and cached[0] == fp_before:
        _SYNC_FINGERPRINT_CACHE.move_to_end(cache_key)
        return {"synced": 0, "skipped": cached[1], "deleted": 0, "removed": 0, "fast_path": True}

    synced = 0
    skipped = 0
    removed = 0
    try:
        embed_model = get_embedding_provider().model_id
    except Exception:
        embed_model = "bm25-lexical-fallback"

    all_kinds = [*MIRRORED_SOURCE_KINDS, *LEGACY_STALE_SOURCE_KINDS]
    existing_docs = (
        await session.scalars(
            select(KnowledgeDocument).where(
                or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None))
                if effective_public
                else (KnowledgeDocument.workspace_id == workspace_id),
                KnowledgeDocument.source_kind.in_(all_kinds),
            )
        )
    ).all()
    existing_map: dict[tuple[int | None, str, str], KnowledgeDocument] = {
        (d.workspace_id, d.source_kind, str(d.external_ref_id or "")): d for d in existing_docs
    }
    doc_ids_present = [int(d.id) for d in existing_docs if d.id is not None]
    docs_with_chunks: set[int] = set()
    if doc_ids_present:
        docs_with_chunks = {
            int(did)
            for did in (
                await session.scalars(
                    select(SearchChunk.document_id).where(SearchChunk.document_id.in_(doc_ids_present)).distinct()
                )
            ).all()
            if did is not None
        }

    seen_keys: set[tuple[int | None, str, str]] = set()
    pending_batch: list[dict[str, Any]] = []

    def _enqueue_if_changed(
        *,
        ws_id: int | None,
        source_kind: str,
        external_ref_id: str,
        title: str,
        markdown_body: str,
        parser_meta: dict[str, Any],
    ) -> None:
        nonlocal skipped
        key = (ws_id, source_kind, external_ref_id)
        seen_keys.add(key)
        norm_title = title[:240]
        body = markdown_body.strip()
        if not body:
            return
        sha = hashlib.sha256(f"{norm_title}\n{body}".encode("utf-8")).hexdigest()
        if _is_unchanged(existing_map.get(key), docs_with_chunks=docs_with_chunks, sha=sha, embed_model=embed_model):
            skipped += 1
            return
        pending_batch.append(
            {
                "workspace_id": ws_id,
                "source_kind": source_kind,
                "external_ref_id": external_ref_id,
                "title": norm_title,
                "markdown_body": body,
                "parser_meta": parser_meta,
            }
        )

    # 1. StudyNotes (`library_note`)
    note_rows = (
        await session.execute(
            select(StudyNote, StudyNoteVersion)
            .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
            .where(StudyNote.workspace_id == workspace_id)
        )
    ).all()
    for note, ver in note_rows:
        title = note.title or f"学习笔记 #{note.id}"
        _enqueue_if_changed(
            ws_id=workspace_id,
            source_kind="library_note",
            external_ref_id=str(note.id),
            title=title,
            markdown_body=ver.semantic_body,
            parser_meta={
                "id": note.id,
                "title": title,
                "updated_at": note.updated_at.isoformat() if note.updated_at else "",
            },
        )

    # 2. Questions (`library_question`, enriched with `rubric` only — never `answer_html`)
    q_clause = bank_list_question_clause(workspace_id, mine=not effective_public)
    q_rows = (await session.scalars(select(Question).where(q_clause))).all()
    for q in q_rows:
        q_title, q_body, q_meta = build_question_mirror(q)
        _enqueue_if_changed(
            ws_id=q.workspace_id,
            source_kind="library_question",
            external_ref_id=str(q.id),
            title=q_title,
            markdown_body=q_body,
            parser_meta=q_meta,
        )

    # 3. Imported Interview Sets (`library_interview_set`)
    imp_rows = (
        await session.execute(
            select(ImportSession.id, ImportSession.meta).where(ImportSession.workspace_id == workspace_id)
        )
    ).all()
    for imp_id, imp_meta in imp_rows:
        sets = imp_meta.get("interview_sets") if isinstance(imp_meta, dict) else None
        if not isinstance(sets, list):
            continue
        for ord_idx, entry in enumerate(sets, start=1):
            if not isinstance(entry, dict):
                continue
            ext_id = str(entry.get("id") or f"{imp_id}:{ord_idx}")
            s_title = str(entry.get("title") or f"面经套题 #{ord_idx}")
            raw_qs = entry.get("questions") if isinstance(entry.get("questions"), list) else []
            q_list = [str(qi.get("title") or "") for qi in raw_qs if isinstance(qi, dict) and qi.get("title")]
            q_bodies = [
                f"### {qi.get('title')}\n{qi.get('answer') or qi.get('notes') or ''}"
                for qi in raw_qs
                if isinstance(qi, dict) and qi.get("title")
            ]
            md_body = (f"# {s_title}\n项目: {entry.get('project_name') or ''}\n\n" + "\n\n".join(q_bodies)).strip()
            _enqueue_if_changed(
                ws_id=workspace_id,
                source_kind="library_interview_set",
                external_ref_id=ext_id,
                title=s_title,
                markdown_body=md_body,
                parser_meta={
                    "id": ext_id,
                    "title": s_title,
                    "project_name": entry.get("project_name"),
                    "questions": q_list,
                },
            )

    # 4. Active Projects (`project_dossier`, redacted summary + ProjectCard + ProjectResumeDraft)
    active_projects = (
        await session.scalars(
            select(Project).where(Project.workspace_id == workspace_id, Project.archived_at.is_(None))
        )
    ).all()
    if active_projects:
        pids = [int(p.id) for p in active_projects]
        cards = (
            await session.scalars(
                select(ProjectCard)
                .where(ProjectCard.workspace_id == workspace_id, ProjectCard.project_id.in_(pids))
                .order_by(ProjectCard.updated_at.desc(), ProjectCard.id.desc())
            )
        ).all()
        card_by_pid: dict[int, ProjectCard] = {}
        for c in cards:
            if c.project_id is not None and int(c.project_id) not in card_by_pid:
                card_by_pid[int(c.project_id)] = c
        drafts = (
            await session.scalars(
                select(ProjectResumeDraft).where(
                    ProjectResumeDraft.workspace_id == workspace_id,
                    ProjectResumeDraft.project_id.in_(pids),
                )
            )
        ).all()
        draft_by_pid = {int(d.project_id): d for d in drafts}
        for proj in active_projects:
            built = build_project_dossier_mirror(
                proj,
                card=card_by_pid.get(int(proj.id)),
                resume_draft=draft_by_pid.get(int(proj.id)),
            )
            if built is None:
                continue
            p_title, p_body, p_meta = built
            _enqueue_if_changed(
                ws_id=workspace_id,
                source_kind="project_dossier",
                external_ref_id=str(proj.id),
                title=p_title,
                markdown_body=p_body,
                parser_meta=p_meta,
            )

    # 5. Shortlisted Target JDs (`jd_source`, excluding `ARCHIVED`)
    jd_rows = (
        await session.scalars(
            select(JdSource).where(JdSource.workspace_id == workspace_id).order_by(JdSource.id.desc())
        )
    ).all()
    for jd in jd_rows:
        built_jd = build_jd_source_mirror(jd)
        if built_jd is None:
            continue
        j_title, j_body, j_meta = built_jd
        _enqueue_if_changed(
            ws_id=workspace_id,
            source_kind="jd_source",
            external_ref_id=str(jd.id),
            title=j_title,
            markdown_body=j_body,
            parser_meta=j_meta,
        )

    # 6. Structured Career Resume (`career_resume`)
    latest_resume = await session.scalar(select(CareerAsset).where(CareerAsset.workspace_id == workspace_id, CareerAsset.kind == "RESUME").order_by(CareerAsset.id.desc()).limit(1))
    if latest_resume is not None and (built_res := build_career_resume_mirror(latest_resume)) is not None:
        r_title, r_body, r_meta = built_res
        _enqueue_if_changed(ws_id=workspace_id, source_kind="career_resume", external_ref_id=str(latest_resume.id), title=r_title, markdown_body=r_body, parser_meta=r_meta)

    if pending_batch:
        synced_docs = await upsert_mirrored_markdown_sources_batch(
            session,
            pending_batch,
            existing_map=existing_map,
        )
        synced += len(synced_docs)

    # Remove deleted, archived, or legacy `study_note` mirrored items cleanly
    for key, stale_doc in existing_map.items():
        if key not in seen_keys:
            await delete_knowledge_document_index(session, stale_doc)
            removed += 1

    await session.flush()
    fp_after = await _workspace_sync_fingerprint(session, workspace_id, effective_public=effective_public)
    _SYNC_FINGERPRINT_CACHE[cache_key] = (fp_after, len(seen_keys))
    _SYNC_FINGERPRINT_CACHE.move_to_end(cache_key)
    while len(_SYNC_FINGERPRINT_CACHE) > _MAX_SYNC_CACHE_ENTRIES:
        _SYNC_FINGERPRINT_CACHE.popitem(last=False)
    return {"synced": synced, "skipped": skipped, "deleted": removed, "removed": removed}


async def _ensure_unindexed_fixtures_mirrored_if_needed(
    session: AsyncSession, workspace_id: int, *, include_public: bool = False
) -> None:
    """Fast O(1) indexed-chunk check so empty unit-test DB fixtures mirror without touching prod hot paths."""
    from app.platform.workspace.visibility import bank_list_question_clause, is_shared_public_bank_allowed

    effective_public = bool(include_public and await is_shared_public_bank_allowed(session, workspace_id))
    has_private_chunks = (
        await session.scalar(select(SearchChunk.id).where(SearchChunk.workspace_id == workspace_id).limit(1))
    ) is not None
    has_public_chunks = (
        (await session.scalar(select(SearchChunk.id).where(SearchChunk.workspace_id.is_(None)).limit(1))) is not None
        if effective_public
        else True
    )
    # Never trigger synchronous full-workspace mirroring on a production read path once both scopes are indexed.
    if has_private_chunks and has_public_chunks:
        return

    need_private = not has_private_chunks
    need_public = effective_public and not has_public_chunks
    live_notes = (
        int(
            (
                await session.scalar(
                    select(func.count(StudyNote.id)).where(
                        StudyNote.workspace_id == workspace_id,
                        StudyNote.current_version_id.is_not(None),
                    )
                )
            )
            or 0
        )
        if need_private
        else 0
    )
    if need_private and need_public:
        q_clause = bank_list_question_clause(workspace_id, mine=False)
    elif need_private:
        q_clause = bank_list_question_clause(workspace_id, mine=True)
    else:
        q_clause = Question.workspace_id.is_(None)
    live_qs = int((await session.scalar(select(func.count(Question.id)).where(q_clause))) or 0)
    live_imps = (
        int(
            (
                await session.scalar(
                    select(func.count(ImportSession.id)).where(ImportSession.workspace_id == workspace_id)
                )
            )
            or 0
        )
        if need_private
        else 0
    )
    live_projs = (
        int(
            (
                await session.scalar(
                    select(func.count(Project.id)).where(
                        Project.workspace_id == workspace_id, Project.archived_at.is_(None)
                    )
                )
            )
            or 0
        )
        if need_private
        else 0
    )
    if need_private:
        jd_rows = (await session.scalars(select(JdSource).where(JdSource.workspace_id == workspace_id))).all()
        live_jds = sum(1 for j in jd_rows if get_jd_collection_state(j) != JD_STATE_ARCHIVED)
    else:
        live_jds = 0
    if (live_notes + live_qs + live_projs + live_jds + live_imps) > 0:
        await sync_workspace_library_chunks(session, workspace_id, include_public=effective_public)
