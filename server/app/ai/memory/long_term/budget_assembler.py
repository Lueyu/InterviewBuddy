"""已确认记忆加载、Token 预算裁剪装配与只读 `get_user_memory` 工具处理（C5）。"""
from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.primitives.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.memory.long_term import conflict as _conflict_mod
from app.ai.memory.long_term.conflict import _default_rank_memories
from app.ai.memory.long_term.multihop import rank_memories_with_multihop
from app.ai.memory.long_term.taxonomy import (
    BANK_REVIEW_FEEDBACK_TYPE,
    CHAT_MEMORY_TYPES,
    CORE_DEFAULT_TYPES,
    CORE_MEMORY_TOKEN_BUDGET,
    MAX_MANUAL_MEMORY_CHARS,
    MEMORY_MAX_PER_SESSION,
    MEMORY_RECALL_MIN_SCORE,
    MEMORY_RECALL_SECONDARY_MIN_SCORE,
    PROJECT_TYPES,
    detect_legacy_noise_memory,
    eligible,
    load_review_feedback,
    memory_provenance,
)
from app.ai.memory.recall_gate import MEMORY_RERANK_POOL_LIMIT, select_recalled_memories
from app.models import MemoryItem, Skill
from app.platform.runtime.excerpts import excerpt


def _bounded_content(payload: dict[str, Any], limit: int) -> dict[str, Any]:
    text = payload["content"]
    if len(text) <= limit:
        return payload
    gap = "\n…（中段已省略）…\n"
    side = (limit - len(gap)) // 2
    return {**payload, "content": text[:side] + gap + text[-side:], "content_truncated": True}


def _fit_memory(
    payload: dict[str, Any], budget: int, *, label: str | None = None, first: bool,
    provider: str | None, model: str | None,
) -> tuple[dict[str, Any], int] | None:
    """Measure the serialized item and shrink only the first match to fit the token budget."""
    if budget <= 0:
        return None
    limit = min(len(payload["content"]), 900 if label is not None else 360)
    while True:
        item = _bounded_content(payload, limit)
        whole = True
        if label is not None:
            body = json.dumps(item, ensure_ascii=False)
            item = excerpt("user_memory", item["memory_id"], label, body, item["provenance"])
            whole = item["text"] == body  # Never forward a sliced JSON value.
        cost = DEFAULT_TOKEN_COUNTER.count_text(
            json.dumps(item, ensure_ascii=False), provider=provider, model=model
        ).tokens
        if whole and cost <= budget:
            return item, cost
        if not first or limit <= 32:
            return None
        limit = max(32, limit * 2 // 3)


def _format_memory_payload(
    row: MemoryItem,
    score: float,
    *,
    project_names: Mapping[int, str] | None = None,
) -> tuple[str, dict[str, Any], str]:
    provenance = memory_provenance(row)
    meta = row.meta or {}
    pid = meta.get("project_id")
    pname: str | None = None
    if isinstance(meta.get("project_name"), str) and meta["project_name"].strip():
        pname = meta["project_name"].strip()
    elif pid is not None and project_names:
        try:
            pname = project_names.get(int(pid))
        except (TypeError, ValueError):
            pname = None

    label = (
        f"已确认记忆 · {row.mtype} · {pname} ({provenance})"
        if pname and row.mtype in (*PROJECT_TYPES, "ProjectDecision")
        else f"已确认记忆 · {row.mtype} ({provenance})"
    )
    payload: dict[str, Any] = {
        "memory_id": row.id,
        "type": row.mtype,
        "tier": getattr(row, "tier", MemoryItem.TIER_LONG_TERM),
        "content": row.content,
        "provenance": provenance,
        "revision": row.revision,
        "relevance_score": round(score, 4),
    }
    if getattr(row, "slot_key", None):
        payload["slot_key"] = row.slot_key
    if getattr(row, "expires_at", None):
        payload["expires_at"] = row.expires_at.isoformat()
    if row.confirmed_at:
        payload["confirmed_at"] = row.confirmed_at.isoformat()
    if row.source_ref:
        payload["source_ref"] = row.source_ref
    if provenance == "learning_record":
        payload["boundary_note"] = "仅作教学背景参考，不等同于独立考试能力评分证据"
    if row.mtype in PROJECT_TYPES:
        payload["project_id"] = pid
        payload["source_revision"] = meta.get("source_revision")
        if pname:
            payload["project_name"] = pname
    elif row.mtype == "ProjectDecision":
        if pid is not None:
            payload["project_id"] = pid
        if pname:
            payload["project_name"] = pname
    return label, payload, provenance


async def _load_active_project_names(
    session: AsyncSession,
    workspace_id: int,
) -> tuple[dict[int, str], set[int]]:
    from app.ai.memory.long_term.ranking import _load_workspace_project_maps

    return await _load_workspace_project_maps(session, workspace_id)


async def load_eligible_active_memories(
    session: AsyncSession,
    workspace_id: int,
    *,
    mtypes: Sequence[str] | None = None,
    project_id: int | None = None,
    query: str = "",
    include_project_memories: bool | None = None,
    ambiguous_project_names: Sequence[str] = (),
) -> list[MemoryItem]:
    if not isinstance(session, AsyncSession):
        return []
    allowed_types = tuple(mtypes) if mtypes else CHAT_MEMORY_TYPES
    if (query or "").strip() and _conflict_mod._CUSTOM_MEMORY_RANKER is None:
        from app.ai.memory.long_term.ranking import query_workspace_memories_pgvector

        return await query_workspace_memories_pgvector(
            session,
            workspace_id=workspace_id,
            query=query,
            mtypes=allowed_types,
            project_id=project_id,
            limit=MEMORY_RERANK_POOL_LIMIT,
            include_project_memories=include_project_memories,
            ambiguous_project_names=ambiguous_project_names,
        )
    active_projects_map, archived_project_ids = await _load_active_project_names(session, workspace_id)
    has_ambiguous = bool(ambiguous_project_names)
    rows = (
        await session.scalars(
            select(MemoryItem)
            .where(
                MemoryItem.workspace_id == workspace_id,
                MemoryItem.status == MemoryItem.STATUS_ACTIVE,
                MemoryItem.freshness == "CURRENT",
                MemoryItem.mtype.in_(allowed_types),
            )
            .order_by(MemoryItem.confirmed_at.desc().nullslast(), MemoryItem.id.desc())
        )
    ).all()
    filtered: list[MemoryItem] = []
    for row in rows:
        if not eligible(row):
            continue
        row_pid = (row.meta or {}).get("project_id")
        row_pid_int: int | None = None
        if row_pid is not None:
            try:
                row_pid_int = int(row_pid)
            except (TypeError, ValueError):
                row_pid_int = None
        if row_pid_int is not None and row_pid_int in archived_project_ids:
            continue
        if include_project_memories is False and (row.mtype in PROJECT_TYPES or row.mtype == "ProjectDecision"):
            continue
        if row.mtype in PROJECT_TYPES:
            if project_id is not None:
                if row_pid_int is None or row_pid_int != int(project_id):
                    continue
            else:
                if has_ambiguous or include_project_memories is not True:
                    explicit_proj_only = mtypes is not None and set(allowed_types) <= set(PROJECT_TYPES)
                    if has_ambiguous or include_project_memories is False or not explicit_proj_only:
                        continue
                if row_pid_int is None or row_pid_int not in active_projects_map:
                    continue
        elif row.mtype == "ProjectDecision" and row_pid_int is not None and project_id is None:
            if has_ambiguous:
                continue
            if (active_projects_map or archived_project_ids) and row_pid_int not in active_projects_map:
                continue
        filtered.append(row)
    return filtered


async def _maybe_append_review_feedback(
    session: AsyncSession, workspace_id: int, skill_ids: Sequence[int], query: str,
    excerpts: list[dict[str, Any]], used_tokens: int, budget: int,
    *, provider: str | None = None, model: str | None = None,
) -> None:
    if not skill_ids or used_tokens >= budget or not re.search(
        r"(?:出题|草稿题|审题|题库生成|审核反馈|draft\s+question|question\s+generation)", query or "", re.I
    ):
        return
    skill_keys = list((await session.scalars(select(Skill.key).where(Skill.id.in_(list(skill_ids))))).all())
    if not skill_keys:
        return
    cases = await load_review_feedback(session, workspace_id, skill_keys, query=query)
    if not cases:
        return
    item = excerpt(
        "user_memory", 0, f"题库审核历史偏好 ({BANK_REVIEW_FEEDBACK_TYPE})",
        {"cases": cases[:3], "boundary_note": "仅用于出题风格参考"}, "user_statement",
    )
    cost = DEFAULT_TOKEN_COUNTER.count_text(json.dumps(item, ensure_ascii=False), provider=provider, model=model).tokens
    if used_tokens + cost <= budget:
        excerpts.append(item)


async def build_memory_context(
    session: AsyncSession,
    workspace_id: int,
    *,
    query: str = "",
    project_id: int | None = None,
    skill_ids: Sequence[int] = (),
    token_budget: int = 900,
    max_items: int = 8,
    provider: str | None = None,
    model: str | None = None,
    include_project_memories: bool | None = None,
    ambiguous_project_names: Sequence[str] = (),
) -> list[dict[str, Any]]:
    """Build bounded, provenance-tagged `user_memory` excerpts for `study_chat`."""
    if not isinstance(session, AsyncSession) or token_budget <= 0 or max_items <= 0:
        return []

    rows = await load_eligible_active_memories(
        session,
        workspace_id,
        project_id=project_id,
        query=query,
        include_project_memories=include_project_memories,
        ambiguous_project_names=ambiguous_project_names,
    )
    active_projects_map, _ = await _load_active_project_names(session, workspace_id) if rows else ({}, set())
    ranked = await asyncio.to_thread(_default_rank_memories, rows, query) if rows else []

    excerpts: list[dict[str, Any]] = []
    used_tokens = 0
    for row, score in ranked[: max_items * 2]:
        if len(excerpts) >= max_items:
            break
        label, payload, _ = _format_memory_payload(row, score, project_names=active_projects_map)
        # The legacy flat API reserves a 256-token floor for its first evidence envelope.
        fitted = _fit_memory(
            payload, token_budget - used_tokens if excerpts else max(token_budget, 256),
            label=label, first=not excerpts, provider=provider, model=model,
        )
        if fitted is None:
            continue
        item, cost = fitted
        used_tokens += cost
        excerpts.append(item)

    await _maybe_append_review_feedback(
        session, workspace_id, skill_ids, query, excerpts, used_tokens, token_budget, provider=provider, model=model
    )
    return excerpts


def estimate_core_memory_tokens(
    items: Sequence[MemoryItem],
    *,
    provider: str | None = None,
    model: str | None = None,
) -> int:
    core_payload = [
        {
            "id": m.id,
            "type": m.mtype,
            "slot": getattr(m, "slot_key", None) or (m.meta or {}).get("slot"),
            "content": (m.content or "")[:400],
        }
        for m in items
        if getattr(m, "tier", None) == MemoryItem.TIER_CORE and eligible(m)
    ]
    if not core_payload:
        return 0
    return DEFAULT_TOKEN_COUNTER.count_text(
        json.dumps(core_payload, ensure_ascii=False),
        provider=provider,
        model=model,
    ).tokens


async def build_layered_memory_context(
    session: AsyncSession,
    workspace_id: int,
    *,
    query: str = "",
    project_id: int | None = None,
    skill_ids: Sequence[int] = (),
    core_token_budget: int = CORE_MEMORY_TOKEN_BUDGET,
    recall_token_budget: int = 750,
    max_recall_items: int = 8,
    provider: str | None = None,
    model: str | None = None,
    include_project_memories: bool | None = None,
    ambiguous_project_names: Sequence[str] = (),
    enable_multihop_decompose: bool = False,
    billing_scope: Any = None,
    is_owner: bool | None = None,
) -> dict[str, Any]:
    """Build 3-Tier memory context:
    - `core_memories`: always-on Global Core items (<= 500 tokens) injected into `system` prompt `<session_memory>`.
    - `recalled_excerpts`: on-demand Long-Term + active Short-Term items (<= 750 tokens) for `<context_materials>`.
    """
    if not isinstance(session, AsyncSession):
        return {
            "core_memories": [],
            "core_tokens": 0,
            "core_ids": [],
            "recalled_excerpts": [],
            "recalled_ids": [],
            "all_memory_ids": [],
        }

    from app.ai.memory.long_term.short_reply_gate import should_skip_semantic_memory_recall

    sess_info = getattr(session, "info", None)
    before_backfilled = int(sess_info.get("memory_embeddings_backfilled") or 0) if isinstance(sess_info, dict) else 0
    skip_short_reply = bool(
        (query or "").strip()
        and _conflict_mod._CUSTOM_MEMORY_RANKER is None
        and should_skip_semantic_memory_recall(query)
    )
    rows = await load_eligible_active_memories(
        session,
        workspace_id,
        mtypes=CORE_DEFAULT_TYPES if skip_short_reply else None,
        project_id=project_id,
        query="" if skip_short_reply else query,
        include_project_memories=include_project_memories,
        ambiguous_project_names=ambiguous_project_names,
    )
    after_backfilled = int(sess_info.get("memory_embeddings_backfilled") or 0) if isinstance(sess_info, dict) else 0
    embeddings_backfilled = max(0, after_backfilled - before_backfilled)
    if not rows:
        return {"core_memories": [], "core_tokens": 0, "core_ids": [], "recalled_excerpts": [], "recalled_ids": [], "all_memory_ids": [], "embeddings_backfilled": embeddings_backfilled, "retrieval_meta": {"skipped_short_reply": skip_short_reply}}
    active_projects_map, _ = await _load_active_project_names(session, workspace_id)

    # Layer 1: Global Core (importance desc, id asc for stable KV-Cache prefix).
    core_rows = sorted(
        [
            r
            for r in rows
            if getattr(r, "tier", None) == MemoryItem.TIER_CORE
            and r.mtype in CORE_DEFAULT_TYPES
        ],
        key=lambda r: (-float(getattr(r, "importance", 0.8) or 0.8), int(r.id or 0)),
    )
    core_memories: list[dict[str, Any]] = []
    core_ids: list[int] = []
    core_tokens = 0
    for row in core_rows:
        entry = {
            "id": row.id,
            "memory_id": row.id,
            "type": row.mtype,
            "mtype": row.mtype,
            "tier": MemoryItem.TIER_CORE,
            "slot": getattr(row, "slot_key", None) or (row.meta or {}).get("slot"),
            "content": row.content or "",
            "provenance": memory_provenance(row),
        }
        fitted = _fit_memory(
            entry, core_token_budget - core_tokens, first=not core_memories, provider=provider, model=model,
        )
        if fitted is None:
            continue
        entry, cost = fitted
        core_tokens += cost
        core_memories.append(entry)
        if row.id is not None:
            core_ids.append(row.id)

    core_id_set = set(core_ids)

    # Layer 2 & 3: Long-Term Semantic + Active Short-Term Working (excluding items already pinned in Core)
    recall_candidates = [] if skip_short_reply else [r for r in rows if r.id not in core_id_set]
    multihop_meta: dict[str, Any] = {"triggered": False, "sub_queries": [], "promoted_count": 0}
    if recall_candidates:
        if enable_multihop_decompose and (query or "").strip() and _conflict_mod._CUSTOM_MEMORY_RANKER is None:
            async def _fetch_sub(sq: str) -> list[MemoryItem]:
                sub_rows = await load_eligible_active_memories(
                    session, workspace_id, project_id=project_id, query=sq,
                    include_project_memories=include_project_memories, ambiguous_project_names=ambiguous_project_names,
                )
                return [r for r in sub_rows if r.id not in core_id_set]

            ranked, multihop_meta = await rank_memories_with_multihop(
                recall_candidates, query, enable_decompose=True, workspace_id=workspace_id,
                is_owner=is_owner, billing_scope=billing_scope, session=session,
                ranker_fn=_default_rank_memories, fetch_subquery_rows_fn=_fetch_sub,
            )
        else:
            ranked = await asyncio.to_thread(_default_rank_memories, recall_candidates, query)
    else:
        ranked = []

    recalled_excerpts: list[dict[str, Any]] = []
    recalled_ids: list[int] = []
    filtered_samples: list[dict[str, Any]] = []
    filtered_out_count = 0
    has_query = bool((query or "").strip())
    clean_ranked: list[tuple[MemoryItem, float]] = []
    for row, score in ranked:
        is_noise, noise_reason = detect_legacy_noise_memory(
            row.mtype, row.content, source=row.source, meta=row.meta if isinstance(row.meta, dict) else None
        )
        if is_noise:
            filtered_out_count += 1
            if len(filtered_samples) < 12:
                filtered_samples.append({
                    "memory_id": row.id, "mtype": row.mtype, "score": round(float(score), 4),
                    "reason": noise_reason or "legacy_noise", "content": (row.content or "")[:140],
                })
            continue
        clean_ranked.append((row, float(score)))

    if has_query:
        gated, gated_out = select_recalled_memories(
            clean_ranked, primary_cutoff=MEMORY_RECALL_MIN_SCORE,
            secondary_cutoff=MEMORY_RECALL_SECONDARY_MIN_SCORE, max_items=max_recall_items,
            max_per_session=MEMORY_MAX_PER_SESSION, bypass_item_fn=lambda r: r.mtype in CORE_DEFAULT_TYPES,
        )
        filtered_out_count += len(gated_out)
        for row, score, reason in gated_out:
            if len(filtered_samples) < 12:
                filtered_samples.append({
                    "memory_id": row.id, "mtype": row.mtype, "score": round(float(score), 4),
                    "reason": reason, "content": (row.content or "")[:140],
                })
    else:
        gated = clean_ranked[:max_recall_items]

    used_tokens = 0
    for row, score in gated:
        label, payload, _ = _format_memory_payload(row, score, project_names=active_projects_map)
        fitted = _fit_memory(
            payload, recall_token_budget - used_tokens,
            label=label, first=not recalled_excerpts, provider=provider, model=model,
        )
        if fitted is None:
            continue
        item, cost = fitted
        used_tokens += cost
        recalled_excerpts.append(item)
        if row.id is not None:
            recalled_ids.append(row.id)

    await _maybe_append_review_feedback(
        session, workspace_id, skill_ids, query, recalled_excerpts, used_tokens, recall_token_budget,
        provider=provider, model=model,
    )

    return {
        "core_memories": core_memories,
        "core_tokens": core_tokens,
        "core_ids": core_ids,
        "recalled_excerpts": recalled_excerpts,
        "recalled_ids": recalled_ids,
        "all_memory_ids": [*core_ids, *recalled_ids],
        "embeddings_backfilled": embeddings_backfilled,
        "retrieval_meta": {
            "skipped_short_reply": skip_short_reply,
            "filtered_out_count": filtered_out_count,
            "threshold": MEMORY_RECALL_MIN_SCORE,
            "secondary_threshold": MEMORY_RECALL_SECONDARY_MIN_SCORE,
            "max_per_session": MEMORY_MAX_PER_SESSION,
            "multihop": multihop_meta,
            "filtered_samples": filtered_samples,
        },
    }


async def get_user_memory(
    session: AsyncSession,
    workspace_id: int,
    *,
    query: str = "",
    mtypes: Sequence[str] | None = None,
    project_id: int | None = None,
    skill_keys: Sequence[str] = (),
    limit: int = 8,
    include_project_memories: bool | None = None,
    ambiguous_project_names: Sequence[str] = (),
) -> dict[str, Any]:
    """Read-only Agent tool handler (`get_user_memory`) for Bounded ReAct Loop (B1)."""
    bounded_limit = max(1, min(int(limit), 20))
    rows = await load_eligible_active_memories(
        session,
        workspace_id,
        mtypes=mtypes,
        project_id=project_id,
        query=query,
        include_project_memories=include_project_memories,
        ambiguous_project_names=ambiguous_project_names,
    )
    active_projects_map, _ = await _load_active_project_names(session, workspace_id) if rows else ({}, set())
    ranked = await asyncio.to_thread(_default_rank_memories, rows, query) if rows else []
    selected = ranked[:bounded_limit]
    # Multi-match reads stay compact. A targeted, single match can return a full manual entry.
    content_limit = MAX_MANUAL_MEMORY_CHARS if len(selected) == 1 else 900
    items = []
    for row, score in selected:
        _, payload, _ = _format_memory_payload(row, score, project_names=active_projects_map)
        items.append(_bounded_content(payload, content_limit))

    review_cases: list[dict[str, Any]] = []
    if skill_keys:
        review_cases = (await load_review_feedback(session, workspace_id, skill_keys, query=query))[:4]

    return {
        "items": items,
        "review_feedback_cases": review_cases,
        "total_active": len(ranked),
        "returned": len(items),
        "truncated": len(ranked) > len(items) or any(item.get("content_truncated") for item in items),
    }
