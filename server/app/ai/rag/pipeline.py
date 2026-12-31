"""Study Chat 混合资料库检索适配与题库分页检索接口。"""
from __future__ import annotations

import re
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import and_, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.chunking import _LIBRARY_WRAPPER_NOISE_RE, _clean_library_query_focus
from app.ai.rag.indexer import _ensure_unindexed_fixtures_mirrored_if_needed
from app.ai.rag.knowledge_indexer import extract_query_terms
from app.ai.rag.knowledge_v2 import retrieve_knowledge_v2
from app.models import (
    KnowledgeDocument,
    KnowledgeLink,
    MemoryItem,
    Project,
    ProjectCard,
    Question,
    Skill,
    StudyNote,
    StudyNoteVersion,
)
from app.platform.documents.markdown import strip_internal_locators
from app.platform.runtime.spend_fuse import is_spend_fuse_tripped


async def _expand_rag_knowledge_links(
    session: AsyncSession,
    workspace_id: int,
    hits: Sequence[Mapping[str, Any]],
    *,
    limit: int = 8,
) -> list[dict[str, Any]]:
    """Pure-ORM 1-hop KnowledgeLink expansion over RAG hits (zero domain imports)."""
    seeds: set[tuple[str, str]] = set()
    for hit in hits:
        kind = str(hit.get("source_kind") or "")
        sid = str(hit.get("source_id") or "").strip()
        did = str(hit.get("document_id") or "").strip()
        if kind == "library_question" and sid:
            seeds.add(("question", sid))
        elif kind == "library_note" and sid:
            seeds.add(("study_note", sid))
        elif kind == "knowledge_doc":
            if did:
                seeds.add(("knowledge_doc", did))
            if sid:
                seeds.add(("knowledge_doc", sid))
        elif kind == "library_interview_set" and sid:
            seeds.add(("import_session", sid))
        elif kind == "project_dossier" and sid:
            seeds.add(("project", sid))
    if not seeds:
        return []

    predicates = [
        or_(
            and_(KnowledgeLink.src_kind == k, KnowledgeLink.src_id == i),
            and_(KnowledgeLink.dst_kind == k, KnowledgeLink.dst_id == i),
        )
        for k, i in seeds
    ]
    links = (
        await session.scalars(
            select(KnowledgeLink)
            .where(KnowledgeLink.workspace_id == workspace_id, or_(*predicates))
            .order_by(KnowledgeLink.confidence.desc(), KnowledgeLink.id.desc())
            .limit(limit * 2)
        )
    ).all()
    if not links:
        return []

    expanded: list[dict[str, Any]] = []
    seen_targets: set[tuple[str, str, str]] = set()
    to_hydrate: dict[str, list[int]] = {}
    for link in links:
        src_pair = (link.src_kind, link.src_id)
        dst_pair = (link.dst_kind, link.dst_id)
        pairs: list[tuple[tuple[str, str], tuple[str, str], str]] = []
        if src_pair in seeds:
            pairs.append((src_pair, dst_pair, "out"))
        if dst_pair in seeds:
            pairs.append((dst_pair, src_pair, "in"))
        for (_, _), (t_kind, t_id), direction in pairs:
            key = (t_kind, t_id, link.relation)
            if key in seen_targets:
                continue
            seen_targets.add(key)
            if t_id.isdigit():
                to_hydrate.setdefault(t_kind, []).append(int(t_id))
            expanded.append(
                {
                    "entity_kind": t_kind,
                    "entity_id": t_id,
                    "relation": link.relation,
                    "direction": direction,
                    "provenance": link.provenance,
                    "confidence": float(link.confidence or 1.0),
                    "summary": str((link.meta or {}).get("summary") or ""),
                }
            )
            if len(expanded) >= limit:
                break
        if len(expanded) >= limit:
            break

    summaries: dict[tuple[str, str], str] = {}
    if ids := to_hydrate.get("memory"):
        for row in (
            await session.scalars(
                select(MemoryItem).where(
                    MemoryItem.workspace_id == workspace_id,
                    MemoryItem.id.in_(ids),
                    MemoryItem.status != MemoryItem.STATUS_DISMISSED,
                )
            )
        ).all():
            summaries[("memory", str(row.id))] = str(row.content or "")[:240]
    if ids := to_hydrate.get("project"):
        for pid, pname in (
            await session.execute(select(Project.id, Project.name).where(Project.workspace_id == workspace_id, Project.id.in_(ids)))
        ).all():
            summaries[("project", str(pid))] = str(pname or "")
    if ids := to_hydrate.get("project_card"):
        for cid, repo, psum in (
            await session.execute(
                select(ProjectCard.id, ProjectCard.repo_name, ProjectCard.summary).where(
                    ProjectCard.workspace_id == workspace_id, ProjectCard.id.in_(ids)
                )
            )
        ).all():
            summaries[("project_card", str(cid))] = f"{repo}: {str(psum or '')[:200]}"
    if ids := to_hydrate.get("question"):
        for qid, qtitle in (
            await session.execute(
                select(Question.id, Question.title).where(
                    or_(Question.workspace_id == workspace_id, Question.workspace_id.is_(None)), Question.id.in_(ids)
                )
            )
        ).all():
            summaries[("question", str(qid))] = str(qtitle or "")[:220]
    if ids := to_hydrate.get("study_note"):
        for nid, ntitle, body in (
            await session.execute(
                select(StudyNote.id, StudyNote.title, func.coalesce(StudyNoteVersion.plain_text, StudyNoteVersion.body))
                .outerjoin(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
                .where(StudyNote.workspace_id == workspace_id, StudyNote.id.in_(ids))
            )
        ).all():
            summaries[("study_note", str(nid))] = f"{ntitle}: {str(body or '')[:160]}".strip(": ")
    if ids := to_hydrate.get("knowledge_doc"):
        for did, dtitle in (
            await session.execute(
                select(KnowledgeDocument.id, KnowledgeDocument.title).where(
                    or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None)),
                    KnowledgeDocument.id.in_(ids),
                )
            )
        ).all():
            summaries[("knowledge_doc", str(did))] = str(dtitle or "")[:220]
    if ids := to_hydrate.get("skill"):
        for sid, sname in (await session.execute(select(Skill.id, Skill.name).where(Skill.id.in_(ids)))).all():
            summaries[("skill", str(sid))] = str(sname or "")

    for item in expanded:
        hydrated = summaries.get((item["entity_kind"], item["entity_id"]))
        if hydrated:
            item["summary"] = hydrated
    return expanded

async def retrieve_library_hybrid(
    session: AsyncSession,
    workspace_id: int,
    question: str,
    *,
    terms: Sequence[str] = (),
    skill_ids: set[int] | None = None,
    limit: int = 12,
    apply_per_kind_cap: bool = True,
    source_kinds: Sequence[str] | None = None,
    include_public: bool = True,
    include_debug: bool = False,
    prior_turns: Sequence[Mapping[str, Any]] | None = None,
    is_owner: bool | None = None,
    billing_scope: Any = None,
) -> dict[str, Any]:
    """Unified chat & ReAct tool adapter over `retrieve_knowledge_v2`."""
    from app.platform.runtime.excerpts import excerpt
    from app.platform.workspace.visibility import is_shared_public_bank_allowed

    effective_public = bool(include_public and await is_shared_public_bank_allowed(session, workspace_id))
    spend_fuse_tripped = await is_spend_fuse_tripped(session)
    await _ensure_unindexed_fixtures_mirrored_if_needed(
        session, workspace_id, include_public=effective_public
    )

    bare_subject = re.sub(r"[?？,，。；;!！\s]+", "", _LIBRARY_WRAPPER_NOISE_RE.sub(" ", question or ""))
    is_browse_only = not terms and not skill_ids and len(bare_subject) < 2
    if is_browse_only:
        ws_browse_pred = (
            or_(KnowledgeDocument.workspace_id == workspace_id, KnowledgeDocument.workspace_id.is_(None))
            if effective_public
            else (KnowledgeDocument.workspace_id == workspace_id)
        )
        b_stmt = select(KnowledgeDocument).where(
            ws_browse_pred, KnowledgeDocument.status == KnowledgeDocument.STATUS_READY
        )
        if source_kinds:
            b_stmt = b_stmt.where(KnowledgeDocument.source_kind.in_(list(source_kinds)))
        b_docs = (await session.scalars(b_stmt.order_by(KnowledgeDocument.id.desc()).limit(max(limit * 2, 24)))).all()
        hits = [
            {
                "document_id": int(d.id),
                "source_kind": d.source_kind if d.source_kind != "uploaded_file" else "knowledge_doc",
                "source_id": str(d.external_ref_id or d.id),
                "title": d.title,
                "file_name": d.file_name,
                "file_suffix": d.file_suffix,
                "locator_label": "",
                "section_path": d.title,
                "excerpt": strip_internal_locators(d.parsed_markdown or "")[:600],
            }
            for d in b_docs
        ]
    else:
        focused_q = _clean_library_query_focus(question, terms)
        rag_out = await retrieve_knowledge_v2(
            session,
            workspace_id=workspace_id,
            query=focused_q,
            prior_turns=prior_turns,
            include_public=effective_public,
            include_debug=True,
            source_kinds=source_kinds,
            mode="bm25_only" if spend_fuse_tripped else None,
            allow_llm_rewrite=not spend_fuse_tripped,
            top_k_docs=max(limit, 24),
            is_owner=is_owner,
            billing_scope=billing_scope,
        )
        hits = rag_out["results"]
        raw_diag = rag_out.get("diagnostics") if isinstance(rag_out, dict) else None
        if isinstance(raw_diag, dict):
            stage_counts = raw_diag.get("stage_counts") or {}
            timings = raw_diag.get("stage_timings_ms") or {}
            top_children = raw_diag.get("top_child_candidates") or []
            top_ce = None
            for ch in top_children:
                if isinstance(ch, dict):
                    raw_prob = ch.get("ce_eff_prob")
                    if raw_prob is None:
                        raw_prob = ch.get("rerank_score")
                    if raw_prob is not None:
                        top_ce = round(float(raw_prob), 5)
                        break
            corpus_chunks = int((raw_diag.get("corpus_stats") or {}).get("chunk_count") or 0)
            docs_returned = int(stage_counts.get("documents_returned") or len(hits))
            abstained = bool(focused_q.strip() and corpus_chunks > 0 and docs_returned == 0)
            retrieval_confidence = str(raw_diag.get("retrieval_confidence") or rag_out.get("retrieval_confidence") or "none")
            rag_diag_summary: dict[str, Any] | None = {
                "mode": raw_diag.get("mode"),
                "rewrite_triggered": bool(raw_diag.get("rewrite_triggered")),
                "bm25_candidates": int(stage_counts.get("bm25_candidates") or 0),
                "dense_candidates": int(stage_counts.get("dense_candidates") or 0),
                "rrf_fused": int(stage_counts.get("rrf_fused") or 0),
                "rerank_passed": int(stage_counts.get("rerank_passed") or 0),
                "documents_returned": docs_returned,
                "top_ce_score": top_ce,
                "abstained": abstained,
                "retrieval_confidence": retrieval_confidence,
                "degraded": bool(raw_diag.get("degraded")),
                "rerank_unavailable": bool(raw_diag.get("rerank_unavailable")),
                "embedding_model_mismatch": bool(raw_diag.get("embedding_model_mismatch")),
                "reindex_required": bool(rag_out.get("reindex_required")),
                "total_ms": timings.get("total_ms"),
                "rag_lineage": raw_diag.get("rag_lineage"),
                "context_packing": raw_diag.get("context_packing"),
                "cache": raw_diag.get("cache"),
            }
            if abstained:
                try:
                    from app.ai.telemetry.diagnostics import record_diagnostic
                    from app.models.system_diagnostic import SystemDiagnostic

                    await record_diagnostic(
                        category=SystemDiagnostic.CATEGORY_RAG_MISS,
                        outcome=SystemDiagnostic.OUTCOME_FAILED,
                        severity="warning",
                        workspace_id=workspace_id,
                        error_code="RAG_ABSTAINED_OR_EMPTY",
                        duration_ms=int(timings.get("total_ms") or 0) or None,
                        summary=rag_diag_summary,
                        repro_payload={
                            "input": {"query": focused_q[:400], "source_kinds": list(source_kinds or [])},
                            "validation": [{"passed": False, "reason": "zero_documents_returned", "top_ce_score": top_ce}],
                            "context": {"corpus_chunks": corpus_chunks, "stage_counts": stage_counts},
                        },
                    )
                except Exception:
                    pass
        else:
            rag_diag_summary = None
        # Guard SQL ILIKE `_` wildcard spoofing (`exact_token` vs glued `100XXexactXtoken`) without dropping valid paraphrases
        snake_ids = [m.casefold() for m in re.findall(r"[A-Za-z0-9]+_[A-Za-z0-9_]+", focused_q)]
        if snake_ids:
            def _not_glued_wildcard_spoof(h: Mapping[str, Any]) -> bool:
                hay = f"{h.get('title') or ''}\n{h.get('excerpt') or ''}".casefold()
                for sid in snake_ids:
                    if sid in hay:
                        return True
                    parts = [p for p in sid.split("_") if len(p) >= 2]
                    if parts and all(re.search(rf"(?<![a-z0-9]){re.escape(p)}(?![a-z0-9])", hay) for p in parts):
                        return True
                return bool(re.search(r"[\u4e00-\u9fff]{2,}", focused_q))

            if any(any(sid in f"{h.get('title') or ''}\n{h.get('excerpt') or ''}".casefold() for sid in snake_ids) for h in hits):
                hits = [h for h in hits if _not_glued_wildcard_spoof(h)]

    doc_ids = [int(h["document_id"]) for h in hits if h.get("document_id")]
    docs_map: dict[int, KnowledgeDocument] = {}
    if doc_ids:
        rows = (await session.scalars(select(KnowledgeDocument).where(KnowledgeDocument.id.in_(doc_ids)))).all()
        docs_map = {int(d.id): d for d in rows}

    sources: list[dict[str, Any]] = []
    per_kind_counts: dict[str, int] = {}
    caps = {
        "library_question": 12,
        "library_interview_set": 6,
        "library_note": 3,
        "knowledge_doc": 6,
        "project_dossier": 4,
        "jd_source": 4,
        "career_resume": 4,
    }

    for hit in hits:
        kind = str(hit["source_kind"])
        if apply_per_kind_cap and per_kind_counts.get(kind, 0) >= caps.get(kind, limit):
            continue
        per_kind_counts[kind] = per_kind_counts.get(kind, 0) + 1
        kdoc = docs_map.get(int(hit["document_id"])) if hit.get("document_id") else None
        pmeta = (kdoc.parser_meta if kdoc else None) or {}

        if kind == "library_question":
            qid = pmeta.get("id") or int(hit["source_id"])
            payload: dict[str, Any] = {
                "题目": pmeta.get("title") or hit["title"],
                "题型": pmeta.get("qtype"),
                "难度": pmeta.get("difficulty"),
                "公司": pmeta.get("company"),
                "主题": pmeta.get("topic"),
                "标签": (pmeta.get("tags") or [])[:6],
                "来源": pmeta.get("source_type"),
            }
            if pmeta.get("keywords"):
                payload["关键词"] = (pmeta.get("keywords") or [])[:8]
            sources.append(excerpt("library_question", qid, "资料库题目", payload, "question_material"))
        elif kind == "library_interview_set":
            titles = list(pmeta.get("questions") or [])
            sources.append(
                excerpt(
                    "library_interview_set",
                    pmeta.get("id") or hit["source_id"],
                    f"面经套题 · {hit['title']}",
                    {
                        "套题": hit["title"],
                        "项目": pmeta.get("project_name"),
                        "题目数": len(titles),
                        "命中题目": titles[:8],
                    },
                    "imported_interview_notes",
                )
            )
        elif kind == "library_note":
            nid = pmeta.get("id") or int(hit["source_id"])
            sources.append(
                excerpt(
                    "library_note",
                    nid,
                    f"学习资料 · {hit['title']}",
                    {
                        "笔记": hit["title"],
                        "章节": hit.get("section_path") or "",
                        "摘录": hit["excerpt"][:240],
                        "更新于": pmeta.get("updated_at") or "",
                    },
                    "learning_record",
                )
            )
        elif kind == "project_dossier":
            pid = pmeta.get("project_id") or pmeta.get("id") or hit["source_id"]
            sources.append(
                excerpt(
                    "project_dossier",
                    pid,
                    f"项目档案 · {hit['title']}",
                    {
                        "项目": pmeta.get("name") or hit["title"],
                        "技术栈": (pmeta.get("stack") or [])[:8],
                        "章节": hit.get("section_path") or "",
                        "摘录": hit["excerpt"][:1200],
                    },
                    "project_dossier",
                )
            )
        elif kind == "jd_source":
            jid = pmeta.get("jd_id") or pmeta.get("id") or hit["source_id"]
            sources.append(
                excerpt(
                    "jd_source",
                    jid,
                    f"收藏 JD · {hit['title']}",
                    {
                        "公司": pmeta.get("company") or "",
                        "岗位": pmeta.get("role") or "",
                        "职级": pmeta.get("level") or "",
                        "状态": pmeta.get("collection_state") or "SHORTLISTED",
                        "摘录": hit["excerpt"][:1200],
                    },
                    "jd_source",
                )
            )
        elif kind == "career_resume":
            rid = pmeta.get("career_asset_id") or pmeta.get("id") or hit["source_id"]
            sources.append(excerpt("career_resume", rid, f"个人简历 · {hit['title']}", {"候选人": pmeta.get("candidate_name") or "", "章节": hit.get("section_path") or "", "摘录": hit["excerpt"][:1200]}, "career_resume"))
        else:
            # Uploaded Multi-Format Knowledge Document (`knowledge_doc`)
            doc_payload: dict[str, Any] = {
                "文档": hit["title"],
                "文件名": hit.get("file_name") or "",
                "格式": hit.get("file_suffix") or "",
                "位置": hit.get("locator_label") or "",
                "章节": hit.get("section_path") or "",
                "摘录": hit["excerpt"][:1400],
            }
            if include_debug and "_debug" in hit:
                doc_payload["_debug"] = hit["_debug"]
            label_parts = [hit["title"]]
            if hit.get("locator_label"):
                label_parts.append(hit["locator_label"])
            sources.append(
                excerpt(
                    "knowledge_doc",
                    hit["document_id"] or hit["source_id"],
                    " · ".join(label_parts),
                    doc_payload,
                    "knowledge_document",
                )
            )
        if len(sources) >= limit:
            break

    linked_context = await _expand_rag_knowledge_links(session, workspace_id, hits)
    q_terms = list(terms) or extract_query_terms(question)[:6]
    summary: dict[str, Any] = {
        "检索词": q_terms,
        "题库命中": sum(1 for h in hits if h["source_kind"] == "library_question"),
        "面经套题命中": sum(1 for h in hits if h["source_kind"] == "library_interview_set"),
        "学习资料命中": sum(
            1 for h in hits if h["source_kind"] in {"library_note", "knowledge_doc"}
        ),
        "项目档案命中": sum(1 for h in hits if h["source_kind"] == "project_dossier"),
        "收藏JD命中": sum(1 for h in hits if h["source_kind"] == "jd_source"),
        "个人简历命中": sum(1 for h in hits if h["source_kind"] == "career_resume"),
    }
    if linked_context:
        summary["关联图谱"] = [
            f"{item['relation']} -> {item['entity_kind']}:{item['entity_id']} ({item['provenance']}): {item['summary'][:80]}"
            for item in linked_context[:4]
        ]
    if not sources:
        summary["提示"] = "资料库中未找到与检索词匹配的条目。可以上传资料文档、导入面经或在题库添加相关题目后再问。"
    elif "rag_diag_summary" in locals() and isinstance(rag_diag_summary, dict) and (
        rag_diag_summary.get("retrieval_confidence") == "lexical_only"
        or bool(rag_diag_summary.get("rerank_unavailable"))
    ):
        summary["证据核验提示"] = (
            "当前处于关键词检索模式（未启用语义精排），回答前请先核对上述摘录是否直接回答了用户问题；"
            "若仅关键词碰巧重合而缺乏直接依据，请明确说明资料库未覆盖，严禁强行编造。"
        )
    sources.insert(0, excerpt("library_summary", 0, "资料库检索结果", summary, "scope"))
    out: dict[str, Any] = {"sources": sources, "inventory": None, "linked_context": linked_context}
    if spend_fuse_tripped:
        out["spend_fuse_tripped"] = True
    if "rag_diag_summary" in locals() and rag_diag_summary is not None:
        if spend_fuse_tripped:
            rag_diag_summary["degraded_by_spend_fuse"] = True
        out["rag_diagnostics"] = rag_diag_summary
    return out


async def search_bank_paginated(
    session: AsyncSession,
    workspace_id: int,
    *,
    query: str,
    source_kinds: Sequence[str] | None = None,
    limit: int = 8,
    offset: int = 0,
    include_public: bool = True,
    is_owner: bool | None = None,
    billing_scope: Any = None,
) -> dict[str, Any]:
    """Read-only Agent tool (`search_bank`) exposing `limit`/`offset` & `truncated` over Hybrid RAG v2."""
    bounded_limit = max(1, min(int(limit), 20))
    bounded_offset = max(0, int(offset))
    raw = await retrieve_library_hybrid(
        session,
        workspace_id,
        query,
        terms=[],
        skill_ids=set(),
        limit=bounded_offset + bounded_limit + 20,
        apply_per_kind_cap=False,
        source_kinds=source_kinds,
        include_public=include_public,
        is_owner=is_owner,
        billing_scope=billing_scope,
    )
    items = [s for s in raw["sources"] if s["kind"] != "library_summary"]
    if source_kinds:
        allowed = set(source_kinds)
        items = [s for s in items if s["kind"] in allowed]
    sliced = items[bounded_offset : bounded_offset + bounded_limit]
    return {
        "query": query,
        "offset": bounded_offset,
        "limit": bounded_limit,
        "total_matched": len(items),
        "returned": len(sliced),
        "truncated": (bounded_offset + len(sliced)) < len(items),
        "items": sliced,
    }
