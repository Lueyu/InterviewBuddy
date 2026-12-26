"""Per-turn tail Auto-Recall retrieving memories, 1-hop KnowledgeLinks, and mid-session deltas (Zero-ORM)."""
from __future__ import annotations

import math
import re
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Any

from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
from app.ai.harness.contracts.ports import AutoRecallStorePort
from app.ai.memory.recall_gate import (
    MEMORY_MAX_PER_SESSION,
    MEMORY_RECALL_MIN_SCORE,
    MEMORY_RECALL_SECONDARY_MIN_SCORE,
    memory_session_group_key,
)

_LATIN_RE = re.compile(r"[A-Za-z][A-Za-z0-9_.-]{1,32}")
_CJK_RE = re.compile(r"[\u4e00-\u9fff]{2,8}")
_TIER_CORE = "core"
_SEMANTIC_RECALL_CUTOFF = MEMORY_RECALL_MIN_SCORE
_SEMANTIC_SECONDARY_CUTOFF = MEMORY_RECALL_SECONDARY_MIN_SCORE


def _as_utc(value: datetime) -> datetime:
    """Normalize naive datetimes to UTC so aware/naive comparisons never raise TypeError."""
    return value.replace(tzinfo=timezone.utc) if value.tzinfo is None else value.astimezone(timezone.utc)


def _query_tokens(query: str) -> list[str]:
    text = str(query or "").strip()
    if not text:
        return []
    tokens: list[str] = []
    seen: set[str] = set()
    for m in _LATIN_RE.findall(text):
        low = m.lower()
        if low not in seen:
            seen.add(low)
            tokens.append(low)
    for seg in _CJK_RE.findall(text):
        for n in (2, 3):
            if len(seg) >= n:
                for i in range(0, len(seg) - n + 1):
                    g = seg[i : i + n]
                    if g not in seen:
                        seen.add(g)
                        tokens.append(g)
                    if len(tokens) >= 24:
                        return tokens
    return tokens[:24]


def _score_text(text: str, tokens: list[str]) -> float:
    if not tokens:
        return 0.5
    low = str(text or "").lower()
    hits = sum(1 for tok in tokens if tok in low)
    return hits / max(1, len(tokens))


@dataclass
class AutoRecallResult:
    memories: list[dict[str, Any]] = field(default_factory=list)
    linked_items: list[dict[str, Any]] = field(default_factory=list)
    mid_session_updates: list[dict[str, Any]] = field(default_factory=list)
    token_count: int = 0
    rendered_text: str = ""

    def to_directive_text(self) -> str:
        return self.rendered_text


_RECALL_COPY: dict[str, tuple[str, str, str, str]] = {
    "zh-CN": ("[按题召回事实与决策]", "[1-hop 关联证据/题目]", "[本会话内最新纠偏与新增暴露点]", "新暴露独立失分"),
    "en": ("[Turn-Matched Facts & Decisions]", "[1-Hop Linked Evidence / Questions]", "[In-Session Updates & Exposure]", "New independent miss"),
}


def _render_recall_directive(
    memories: list[dict[str, Any]],
    linked_items: list[dict[str, Any]],
    mid_session_updates: list[dict[str, Any]],
    *,
    max_tokens: int,
    language: str = "zh-CN",
) -> tuple[str, int]:
    hdr_m, hdr_l, hdr_d, _ = _RECALL_COPY["en" if language == "en" else "zh-CN"]

    def _build(mems: list[dict[str, Any]], links: list[dict[str, Any]], deltas: list[dict[str, Any]]) -> str:
        if not mems and not links and not deltas:
            return ""
        lines = ["<turn_auto_recall>"]
        if mems:
            lines.append(hdr_m)
            for m in mems:
                lines.append(f"- [{m['provenance']}] ({m['mtype']}) {m['content']}")
        if links:
            lines.append(hdr_l)
            for lnk in links:
                lines.append(
                    f"- [{lnk['relation']} | {lnk['provenance']}] {lnk['entity_kind']}:{lnk['entity_id']} {lnk['summary']}"
                )
        if deltas:
            lines.append(hdr_d)
            for d in deltas:
                lines.append(f"- [{d.get('provenance') or 'session_delta'}] {d['content']}")
        lines.append("</turn_auto_recall>")
        return "\n".join(lines)

    cur_m = [dict(x) for x in memories]
    cur_l = [dict(x) for x in linked_items]
    cur_d = [dict(x) for x in mid_session_updates]
    text = _build(cur_m, cur_l, cur_d)
    tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens if text else 0
    while text and tokens > max_tokens:
        if len(cur_l) > 1:
            cur_l.pop()
        elif len(cur_m) > 2:
            cur_m.pop()
        elif len(cur_d) > 1:
            cur_d.pop()
        else:
            for coll in (cur_m, cur_l, cur_d):
                for item in coll:
                    for field_key in ("content", "summary"):
                        if field_key in item and len(str(item[field_key])) > 40:
                            item[field_key] = str(item[field_key])[: max(32, len(str(item[field_key])) // 2)]
            text = _build(cur_m, cur_l, cur_d)
            tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
            if tokens > max_tokens:
                cur_l.clear()
                text = _build(cur_m, cur_l, cur_d)
                tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens if text else 0
                if tokens > max_tokens:
                    text = text[: max(120, len(text) // 2)]
                    tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens
                break
        text = _build(cur_m, cur_l, cur_d)
        tokens = DEFAULT_TOKEN_COUNTER.count_text(text).tokens if text else 0
    return text, tokens


def _collect_mid_session_updates(
    rows: Sequence[dict[str, Any]],
    since_utc: datetime | None,
) -> list[dict[str, Any]]:
    if since_utc is None:
        return []
    updates: list[dict[str, Any]] = []
    for mem in rows:
        meta = mem.get("meta") if isinstance(mem.get("meta"), dict) else {}
        source = str(mem.get("source") or "")
        prov = str(meta.get("provenance") or source or "memory")
        mem_ts = mem.get("updated_at") or mem.get("created_at")
        if isinstance(mem_ts, datetime) and _as_utc(mem_ts) >= since_utc:
            if (
                meta.get("corrected")
                or source in ("user_statement", "voice_mock_report")
                or mem.get("supersedes_id") is not None
                or (str(mem.get("tier") or "") == _TIER_CORE and source in ("AI_AUTO", "USER", "CHAT_AUTO"))
            ):
                updates.append(
                    {
                        "id": mem.get("id"),
                        "kind": "voice_mock_sync" if source == "voice_mock_report" else "memory_update",
                        "provenance": prov,
                        "content": str(mem.get("content") or "")[:200],
                    }
                )
    return updates


_PROJECT_AUTO_RECALL_TYPES = frozenset({"ProjectUnderstanding", "ProjectIssue", "ProjectDecision"})
_PROJECT_LINK_KINDS = frozenset({"project", "project_card"})


def _is_project_memory_row(mem: dict[str, Any]) -> bool:
    if str(mem.get("mtype") or "") in _PROJECT_AUTO_RECALL_TYPES:
        return True
    meta = mem.get("meta") if isinstance(mem.get("meta"), dict) else {}
    return meta.get("project_id") is not None


async def build_turn_auto_recall(
    store: AutoRecallStorePort,
    workspace_id: int,
    query: str,
    *,
    session_created_at: datetime | None = None,
    limit_memories: int = 5,
    max_tokens: int = 600,
    language: str = "zh-CN",
    preloaded_memory_ids: Sequence[int] | None = None,
    exclude_project_context: bool = False,
) -> AutoRecallResult:
    """Retrieve 3-5 relevant memories, 1-hop KnowledgeLinks, and mid-session deltas via `AutoRecallStorePort`.

    When `preloaded_memory_ids` is supplied (from the primary layered memory retriever), skip duplicate
    active-memory scanning and rendering so study chat injects each memory once while preserving 1-hop
    links and in-session deltas.
    """
    since_utc = _as_utc(session_created_at) if session_created_at is not None else None
    memories_out: list[dict[str, Any]] = []
    mid_session_updates: list[dict[str, Any]] = []

    if preloaded_memory_ids is not None:
        selected_ids = [
            int(mid)
            for mid in preloaded_memory_ids
            if isinstance(mid, int) and not isinstance(mid, bool) and mid > 0
        ]
        if since_utc is not None:
            loader = getattr(store, "load_mid_session_memory_updates", None)
            if callable(loader):
                recent_rows = await loader(workspace_id, since=since_utc, limit=32)
                if exclude_project_context:
                    recent_rows = [r for r in recent_rows if not _is_project_memory_row(r)]
                mid_session_updates.extend(_collect_mid_session_updates(recent_rows, since_utc))
        seen_ids = set(selected_ids)
        for upd in mid_session_updates:
            uid = upd.get("id")
            if isinstance(uid, int) and not isinstance(uid, bool) and uid > 0 and uid not in seen_ids:
                seen_ids.add(uid)
                selected_ids.append(uid)
    else:
        tokens = _query_tokens(query)
        active_mems = await store.load_active_memories(workspace_id, query=query, limit=80)
        if exclude_project_context:
            active_mems = [m for m in active_mems if not _is_project_memory_row(m)]

        sem_values: list[float] = []
        for mem in active_mems:
            if str(mem.get("mtype") or "") in ("Identity", "StandingRule"):
                continue
            raw_s = mem.get("semantic_score")
            if isinstance(raw_s, (int, float)) and not isinstance(raw_s, bool) and math.isfinite(raw_s):
                sem_values.append(float(raw_s))
        top_sem_passed = bool(sem_values) and max(sem_values) >= _SEMANTIC_RECALL_CUTOFF

        mid_session_updates.extend(_collect_mid_session_updates(active_mems, since_utc))
        scored: list[tuple[bool, float, dict[str, Any]]] = []
        for mem in active_mems:
            meta = mem.get("meta") if isinstance(mem.get("meta"), dict) else {}
            source = str(mem.get("source") or "")
            prov = str(meta.get("provenance") or source or "memory")
            lex = _score_text(str(mem.get("content") or ""), tokens)
            imp = float(mem.get("importance") or 0.7)
            bonus = 0.15 if prov == "user_statement" else (0.12 if prov == "voice_mock_report" else 0.0)
            raw_sem = mem.get("semantic_score")
            sem = (
                float(raw_sem)
                if isinstance(raw_sem, (int, float)) and not isinstance(raw_sem, bool) and math.isfinite(raw_sem)
                else None
            )
            if sem is not None:
                combined = max(sem, lex * 1.6 + imp * 0.25) + bonus
                eff_sem_cut = _SEMANTIC_SECONDARY_CUTOFF if top_sem_passed else _SEMANTIC_RECALL_CUTOFF
                matched = (lex > 0.0) or (sem >= eff_sem_cut)
            else:
                combined = lex * 2.0 + imp * 0.4 + bonus
                matched = (lex > 0.0) and (combined > _SEMANTIC_RECALL_CUTOFF)
            scored.append((matched, combined, mem))

        scored.sort(key=lambda pair: (pair[1], int(pair[2].get("id") or 0)), reverse=True)
        top_n = max(1, min(int(limit_memories), 5))
        candidates = [m for matched, _, m in scored if matched] if tokens else [m for _, _, m in scored[: min(top_n, 3)]]
        selected_mems: list[dict[str, Any]] = []
        overflow_mems: list[dict[str, Any]] = []
        sess_counts: dict[str, int] = {}
        for m in candidates:
            skey = memory_session_group_key(m)
            if skey and sess_counts.get(skey, 0) >= MEMORY_MAX_PER_SESSION:
                overflow_mems.append(m)
                continue
            selected_mems.append(m)
            if skey:
                sess_counts[skey] = sess_counts.get(skey, 0) + 1
            if len(selected_mems) >= top_n:
                break
        for m in overflow_mems:
            if len(selected_mems) >= top_n:
                break
            selected_mems.append(m)

        memories_out = [
            {
                "id": m.get("id"),
                "mtype": m.get("mtype"),
                "content": str(m.get("content") or "")[:220],
                "provenance": str(((m.get("meta") if isinstance(m.get("meta"), dict) else {}) or {}).get("provenance") or m.get("source") or "memory"),
                "source": m.get("source"),
            }
            for m in selected_mems
        ]
        selected_ids = [int(m["id"]) for m in selected_mems if m.get("id") is not None]

    linked_items = await store.expand_one_hop_links(workspace_id, selected_ids, limit=4)
    if exclude_project_context:
        linked_items = [
            it for it in linked_items if str(it.get("entity_kind") or "") not in _PROJECT_LINK_KINDS
        ]

    if since_utc is not None:
        miss_rows = await store.load_recent_exam_misses(workspace_id, since=since_utc, limit=3)
        miss_prefix = _RECALL_COPY["en" if language == "en" else "zh-CN"][3]
        for miss in miss_rows:
            title = str(miss.get("title") or "")[:120]
            verdict = str(miss.get("verdict") or "")
            mid_session_updates.append(
                {
                    "kind": "exam_miss",
                    "provenance": "independent_exam",
                    "content": f"{miss_prefix}({verdict})：{title}" if language != "en" else f"{miss_prefix} ({verdict}): {title}",
                }
            )

    rendered, tok_count = _render_recall_directive(
        memories_out,
        linked_items,
        mid_session_updates[:4],
        max_tokens=max_tokens,
        language=language,
    )
    return AutoRecallResult(
        memories=memories_out,
        linked_items=linked_items,
        mid_session_updates=mid_session_updates[:4],
        token_count=tok_count,
        rendered_text=rendered,
    )


__all__ = [
    "AutoRecallResult",
    "build_turn_auto_recall",
]
