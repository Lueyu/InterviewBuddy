"""工作区结构化资产（脱敏项目档案、收藏 JD、题库采分点）规范化 RAG 镜像与防抖后台同步。"""
from __future__ import annotations

import asyncio
import logging
import re
from collections.abc import Mapping
from typing import Any
from urllib.parse import quote

from sqlalchemy import event
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import CareerAsset, JdSource, Project, ProjectCard, ProjectResumeDraft, Question
from app.platform.security.chat_secret_guard import scrub_chat_secrets

logger = logging.getLogger(__name__)

JD_STATE_SHORTLISTED = "SHORTLISTED"
JD_STATE_ARCHIVED = "ARCHIVED"
VALID_JD_COLLECTION_STATES = frozenset({JD_STATE_SHORTLISTED, JD_STATE_ARCHIVED})

MIRRORED_SOURCE_KINDS: tuple[str, ...] = (
    "library_note",
    "library_question",
    "library_interview_set",
    "project_dossier",
    "jd_source",
    "career_resume",
)
LEGACY_STALE_SOURCE_KINDS: tuple[str, ...] = ("study_note",)

_SECRET_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"-----BEGIN [A-Z0-9 ]+PRIVATE KEY-----[\s\S]*?-----END [A-Z0-9 ]+PRIVATE KEY-----"),
    re.compile(r"\b(?:sk-[A-Za-z0-9_-]{16,}|ghp_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,}|AKIA[0-9A-Z]{16})\b"),
    re.compile(r"(?i)\b(?:api[_-]?key|access[_-]?token|secret[_-]?key|password)\s*[:=]\s*['\"]?[^\s'\",;]{8,}"),
)
_LOCAL_ABS_PATH_RE = re.compile(
    r"(?:[A-Za-z]:[/\\][^\s\"'`<>|]+|/(?:Users|home|root|var|etc|opt)/[^\s\"'`<>|]+)"
)
_STACK_SPLIT_RE = re.compile(r"[,，、;/|]+")
_DISALLOWED_CARD_KEYS = frozenset(
    {
        "raw_code",
        "code_snippet",
        "source_code",
        "file_content",
        "local_path",
        "abs_path",
        "credentials",
        "secrets",
        "env",
    }
)

_ACTIVE_WS_SYNC_TASKS: set[asyncio.Task[Any]] = set()
_RUNNING_WS_IDS: set[int] = set()
_DIRTY_WS_IDS: set[int] = set()


def sanitize_dossier_text(text: str, *, max_chars: int = 3000) -> str:
    """Strip credentials and local host filesystem paths before mirroring into RAG."""
    cleaned = str(text or "").strip()
    if not cleaned:
        return ""
    cleaned = scrub_chat_secrets(cleaned).scrubbed_text
    for pat in _SECRET_PATTERNS:
        cleaned = pat.sub("[REDACTED]", cleaned)
    cleaned = _LOCAL_ABS_PATH_RE.sub("[LOCAL_PATH]", cleaned)
    return cleaned[:max_chars].strip()


def get_jd_collection_state(jd: JdSource) -> str:
    """Return JD collection state (`SHORTLISTED` | `ARCHIVED`), defaulting existing records to `SHORTLISTED`."""
    parsed = jd.parsed if isinstance(jd.parsed, Mapping) else {}
    raw = str(parsed.get("collection_state") or "").strip().upper()
    if raw == JD_STATE_ARCHIVED:
        return JD_STATE_ARCHIVED
    return JD_STATE_SHORTLISTED


def set_jd_collection_state(jd: JdSource, state: str) -> str:
    """Update `JdSource.parsed['collection_state']` in-place with a new dict so JSONB dirty tracking fires."""
    norm = str(state or "").strip().upper()
    if norm not in VALID_JD_COLLECTION_STATES:
        raise ValueError(f"Unsupported JD collection_state: {state!r}")
    updated = dict(jd.parsed) if isinstance(jd.parsed, Mapping) else {}
    updated["collection_state"] = norm
    jd.parsed = updated
    return norm


def _stringify_list(items: Any, *, max_items: int = 12, max_item_chars: int = 240) -> list[str]:
    if not isinstance(items, list):
        return []
    out: list[str] = []
    for raw in items:
        if len(out) >= max_items:
            break
        if isinstance(raw, str):
            val = sanitize_dossier_text(raw, max_chars=max_item_chars)
        elif isinstance(raw, Mapping):
            parts = []
            for key in (
                "title",
                "name",
                "point",
                "criterion",
                "claim",
                "purpose",
                "rationale",
                "tradeoff",
                "summary",
                "detail",
                "description",
                "question",
                "reason",
            ):
                v = raw.get(key)
                if isinstance(v, str) and v.strip():
                    parts.append(sanitize_dossier_text(v, max_chars=max_item_chars))
            val = "：".join(parts[:2]) if parts else ""
        else:
            val = ""
        if val and val not in out:
            out.append(val)
    return out


def _extract_redacted_card_sections(card: ProjectCard) -> list[str]:
    lines: list[str] = []
    summary = sanitize_dossier_text(card.summary or "", max_chars=1200)
    if summary:
        lines.append(summary)
    cjson = card.card_json if isinstance(card.card_json, Mapping) else {}
    for key, heading in (
        ("architecture_summary", "架构概述"),
        ("architecture", "架构设计"),
        ("highlights", "核心亮点"),
        ("decisions", "关键技术取舍"),
        ("key_decisions", "关键技术取舍"),
        ("tradeoffs", "工程权衡"),
        ("weak_points", "薄弱环节与待深挖"),
        ("metrics", "量化指标"),
        ("modules", "核心模块"),
    ):
        if key in _DISALLOWED_CARD_KEYS or key not in cjson:
            continue
        val = cjson.get(key)
        if isinstance(val, str) and val.strip():
            lines.append(f"- **{heading}**：{sanitize_dossier_text(val, max_chars=600)}")
        elif isinstance(val, list):
            bullets = _stringify_list(val, max_items=8, max_item_chars=220)
            if bullets:
                lines.append(f"- **{heading}**：" + "；".join(bullets))
    risks = _stringify_list(card.risks_json, max_items=8, max_item_chars=220)
    if risks:
        lines.append("## 关键风险与短板\n" + "\n".join(f"- {r}" for r in risks))
    return lines


def build_project_dossier_mirror(
    project: Project,
    *,
    card: ProjectCard | None = None,
    resume_draft: ProjectResumeDraft | None = None,
) -> tuple[str, str, dict[str, Any]] | None:
    """Compose one canonical redacted `project_dossier` Markdown document per unarchived project."""
    if project.archived_at is not None:
        return None
    name = sanitize_dossier_text(project.name or "", max_chars=200)
    if not name:
        return None
    meta = project.meta if isinstance(project.meta, Mapping) else {}
    profile = meta.get("profile") if isinstance(meta.get("profile"), Mapping) else {}

    raw_stack = meta.get("stack") or profile.get("stack") or meta.get("languages") or []
    if isinstance(raw_stack, str):
        stack_items = [tok.strip() for tok in _STACK_SPLIT_RE.split(raw_stack) if tok.strip()]
    elif isinstance(raw_stack, list):
        stack_items = [str(s).strip() for s in raw_stack if str(s).strip()]
    else:
        stack_items = []
    stack = [sanitize_dossier_text(s, max_chars=48) for s in stack_items][:12]
    desc = sanitize_dossier_text(
        str(meta.get("description") or profile.get("description") or meta.get("summary") or ""),
        max_chars=1000,
    )
    highlights = _stringify_list(meta.get("key_highlights") or profile.get("key_highlights"), max_items=10)
    probes = _stringify_list(meta.get("interview_probes") or profile.get("interview_probes"), max_items=10)

    sections: list[str] = [f"# {name}"]
    if stack:
        sections.append(f"技术栈：{' / '.join(stack)}")
    if desc:
        sections.append(f"## 项目概述\n{desc}")

    arch_parts: list[str] = []
    if highlights:
        arch_parts.extend(f"- {h}" for h in highlights)
    if card is not None:
        arch_parts.extend(_extract_redacted_card_sections(card))
    if arch_parts:
        sections.append("## 脱敏架构亮点与分析\n" + "\n".join(arch_parts))

    if resume_draft is not None:
        contrib = sanitize_dossier_text(resume_draft.contribution or "", max_chars=1200)
        outcome = sanitize_dossier_text(resume_draft.outcome or "", max_chars=800)
        draft_body = sanitize_dossier_text(resume_draft.content or "", max_chars=2000)
        draft_lines: list[str] = []
        if contrib:
            draft_lines.append(f"- **核心贡献**：{contrib}")
        if outcome:
            draft_lines.append(f"- **量化成果**：{outcome}")
        if draft_body and draft_body not in (contrib, outcome):
            draft_lines.append(draft_body)
        if draft_lines:
            sections.append("## 个人贡献与简历陈述\n" + "\n".join(draft_lines))

    if probes:
        sections.append("## 高频面试追问\n" + "\n".join(f"- {p}" for p in probes))

    md_body = "\n\n".join(s for s in sections if s.strip()).strip()
    updated_candidates = [
        ts
        for ts in (
            project.last_scanned_at,
            card.updated_at if card is not None else None,
            resume_draft.updated_at if resume_draft is not None else None,
            project.created_at,
        )
        if ts is not None
    ]
    latest_ts = max(updated_candidates).isoformat() if updated_candidates else ""
    parser_meta: dict[str, Any] = {
        "id": int(project.id),
        "project_id": int(project.id),
        "name": name,
        "stack": stack,
        "has_card": card is not None,
        "has_resume_draft": resume_draft is not None,
        "updated_at": latest_ts,
    }
    return f"项目档案：{name}", md_body, parser_meta


def build_jd_source_mirror(jd: JdSource) -> tuple[str, str, dict[str, Any]] | None:
    """Compose a structured `jd_source` Markdown mirror for non-archived JDs."""
    if get_jd_collection_state(jd) == JD_STATE_ARCHIVED:
        return None
    company = sanitize_dossier_text(jd.company or "", max_chars=120)
    role = sanitize_dossier_text(jd.role or "", max_chars=120)
    level = sanitize_dossier_text(jd.level or "", max_chars=32)
    raw_title = sanitize_dossier_text(jd.title or "", max_chars=200)
    header_parts = [p for p in (company, role) if p]
    display_title = " · ".join(header_parts) if header_parts else (raw_title or f"目标岗位 JD #{jd.id}")
    if level and level not in display_title:
        display_title = f"{display_title} ({level})"

    created_date = jd.created_at.strftime("%Y-%m-%d") if jd.created_at else ""
    meta_chips = [
        f"公司：{company}" if company else "",
        f"岗位：{role}" if role else "",
        f"职级：{level}" if level else "",
        "状态：心仪收藏（SHORTLISTED）",
        f"录入日期：{created_date}" if created_date else "",
    ]
    meta_line = " | ".join(c for c in meta_chips if c)

    parsed = jd.parsed if isinstance(jd.parsed, Mapping) else {}
    hard_reqs = _stringify_list(parsed.get("hard_requirements"), max_items=12, max_item_chars=240)
    reqs = _stringify_list(parsed.get("requirements"), max_items=16, max_item_chars=240)
    kw_list = _stringify_list(parsed.get("keywords"), max_items=24, max_item_chars=64)
    raw_text = sanitize_dossier_text(jd.raw_text or "", max_chars=6000)

    sections = [f"# {display_title}", meta_line]
    if hard_reqs:
        sections.append("## 硬性要求\n" + "\n".join(f"- {r}" for r in hard_reqs))
    if reqs:
        sections.append("## 核心岗位要求\n" + "\n".join(f"- {r}" for r in reqs))
    if kw_list:
        sections.append(f"## 岗位关键词\n{' · '.join(kw_list)}")
    if raw_text:
        sections.append(f"## 岗位描述原文\n{raw_text}")

    md_body = "\n\n".join(s for s in sections if s.strip()).strip()
    parser_meta: dict[str, Any] = {
        "id": int(jd.id),
        "jd_id": int(jd.id),
        "title": display_title,
        "company": company,
        "role": role,
        "level": level,
        "collection_state": JD_STATE_SHORTLISTED,
        "created_at": jd.created_at.isoformat() if jd.created_at else "",
    }
    return f"收藏 JD：{display_title}", md_body, parser_meta


def build_career_resume_mirror(asset: CareerAsset) -> tuple[str, str, dict[str, Any]] | None:
    """Compose one redacted `career_resume` Markdown document from `CareerAsset(kind='RESUME')`."""
    if str(asset.kind or "").upper() != "RESUME":
        return None
    meta = asset.meta if isinstance(asset.meta, Mapping) else {}
    raw_md = str(meta.get("markdown") or "").strip()
    if not raw_md:
        return None
    clean_md = sanitize_dossier_text(raw_md, max_chars=16000)
    if not clean_md:
        return None
    title = sanitize_dossier_text(asset.name or "个人简历档案", max_chars=200)
    cand = meta.get("candidate") if isinstance(meta.get("candidate"), Mapping) else {}
    parser_meta: dict[str, Any] = {
        "id": int(asset.id),
        "career_asset_id": int(asset.id),
        "title": title,
        "revision": int(meta.get("revision") or 1),
        "candidate_name": str(cand.get("name") or "")[:120],
        "url": "/twin?tab=projects",
    }
    return f"个人简历：{title}", clean_md, parser_meta


def _extract_rubric_points(rubric: Any) -> list[str]:
    """Extract scoring criteria from both list-based and v2 dict-based rubrics without leaking MCQ answer keys."""
    if isinstance(rubric, list):
        return _stringify_list(rubric, max_items=12, max_item_chars=260)
    if not isinstance(rubric, Mapping):
        return []
    points: list[str] = []
    for key in ("criteria", "points", "key_points", "must_mention"):
        for pt in _stringify_list(rubric.get(key), max_items=12, max_item_chars=260):
            if pt not in points:
                points.append(pt)
    for err in _stringify_list(rubric.get("critical_errors"), max_items=6, max_item_chars=200):
        labeled = f"红线失分点：{err}"
        if labeled not in points:
            points.append(labeled)
    return points[:14]


def build_question_mirror(q: Question) -> tuple[str, str, dict[str, Any]]:
    """Compose `library_question` Markdown with metadata + `rubric` criteria only (never `answer_html`)."""
    skill_obj = q.__dict__.get("skill") if hasattr(q, "__dict__") else getattr(q, "skill", None)
    skill_name = getattr(skill_obj, "name", "") if skill_obj is not None else ""
    kw_list = q.keywords if isinstance(q.keywords, list) else ([q.keywords] if isinstance(q.keywords, str) else [])
    meta_tokens = [*(q.tags or []), *kw_list, q.topic or "", q.company or "", q.role or "", q.level or "", skill_name]
    kw_txt = " ".join(str(t).strip() for t in meta_tokens if str(t or "").strip())

    rubric_points = _extract_rubric_points(q.rubric)
    # Keep question metadata + rubric under one heading so short questions stay a single intact parent/child chunk.
    body_lines: list[str] = [f"# {q.title}"]
    if kw_txt:
        body_lines.append(f"标签与主题：{kw_txt}")
    if rubric_points:
        body_lines.append("采分要点：\n" + "\n".join(f"- {pt}" for pt in rubric_points))

    md_body = "\n\n".join(p for p in body_lines if p.strip()).strip()
    parser_meta: dict[str, Any] = {
        "id": int(q.id),
        "short_code": q.short_code,
        "url": f"/library/questions?code={quote(q.short_code.strip(), safe='-_.')}" if q.short_code and q.short_code.strip() else None,
        "title": q.title,
        "qtype": q.qtype,
        "difficulty": q.difficulty,
        "company": q.company,
        "topic": q.topic,
        "tags": list(q.tags or []),
        "keywords": list(kw_list),
        "source_type": q.source_type,
        "rubric_count": len(rubric_points),
    }
    return q.title or q.short_code, md_body, parser_meta


def extract_rag_asset_meta(source_kind: str, pmeta: Mapping[str, Any]) -> dict[str, Any] | None:
    """Project compact structured metadata for RAG search hits without leaking private blobs."""
    if source_kind == "jd_source":
        return {
            "company": pmeta.get("company") or "",
            "role": pmeta.get("role") or "",
            "level": pmeta.get("level") or "",
            "collection_state": pmeta.get("collection_state") or "SHORTLISTED",
        }
    if source_kind == "project_dossier":
        return {
            "project_id": pmeta.get("project_id"),
            "stack": list(pmeta.get("stack") or [])[:8],
        }
    if source_kind == "career_resume":
        return {
            "career_asset_id": pmeta.get("career_asset_id"),
            "revision": pmeta.get("revision") or 1,
            "url": pmeta.get("url") or "/twin?tab=projects",
        }
    if source_kind == "library_question":
        code = str(pmeta.get("short_code") or "").strip() or None
        url = pmeta.get("url") or (f"/library/questions?code={code}" if code else None)
        out: dict[str, Any] = {}
        if pmeta.get("id") is not None:
            out["id"] = pmeta.get("id")
        if code:
            out["short_code"] = code
        if url:
            out["url"] = url
        if pmeta.get("topic"):
            out["topic"] = pmeta.get("topic")
        if pmeta.get("difficulty") is not None:
            out["difficulty"] = pmeta.get("difficulty")
        return out or None
    return None


def mark_workspace_asset_sync_dirty(workspace_id: int) -> None:
    """Mark an in-flight sync dirty so it re-converges after synchronous archive/delete commits."""
    wid = int(workspace_id)
    if wid in _RUNNING_WS_IDS:
        _DIRTY_WS_IDS.add(wid)


def schedule_workspace_asset_sync(workspace_id: int) -> None:
    """Debounced fire-and-forget async incremental sync when workspace assets mutate."""
    wid = int(workspace_id)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return

    if wid in _RUNNING_WS_IDS:
        _DIRTY_WS_IDS.add(wid)
        return
    _RUNNING_WS_IDS.add(wid)

    async def _runner() -> None:
        from app import db
        from app.ai.rag.indexer import sync_workspace_library_chunks

        try:
            while True:
                _DIRTY_WS_IDS.discard(wid)
                async with db.SessionLocal() as session:
                    await sync_workspace_library_chunks(session, wid, include_public=False)
                    await session.commit()
                if wid not in _DIRTY_WS_IDS:
                    break
        except asyncio.CancelledError:
            raise
        except Exception:
            logger.warning("workspace_asset_bg_sync_failed workspace_id=%s", wid, exc_info=True)
        finally:
            _RUNNING_WS_IDS.discard(wid)
            _DIRTY_WS_IDS.discard(wid)

    from app.ai.rag.knowledge_indexer.tokenizer import _ACTIVE_BG_TASKS

    def _on_done(done_task: asyncio.Task[Any]) -> None:
        _ACTIVE_WS_SYNC_TASKS.discard(done_task)
        _ACTIVE_BG_TASKS.discard(done_task)
        _RUNNING_WS_IDS.discard(wid)
        _DIRTY_WS_IDS.discard(wid)

    task = loop.create_task(_runner())
    _ACTIVE_WS_SYNC_TASKS.add(task)
    _ACTIVE_BG_TASKS.add(task)
    task.add_done_callback(_on_done)


def schedule_workspace_asset_sync_after_commit(session: AsyncSession, workspace_id: int) -> None:
    """Queue workspace asset RAG sync to fire strictly after the enclosing session commits."""
    pending = session.info.setdefault("_pending_ws_asset_syncs", set())
    pending.add(int(workspace_id))
    if session.info.get("_ws_asset_sync_hooks_attached"):
        return
    session.info["_ws_asset_sync_hooks_attached"] = True
    sync_sess = session.sync_session

    def _on_after_commit(s: Any) -> None:
        targets = list(s.info.pop("_pending_ws_asset_syncs", ()) or ())
        for wid in targets:
            schedule_workspace_asset_sync(wid)

    def _on_after_rollback(s: Any) -> None:
        s.info.pop("_pending_ws_asset_syncs", None)

    event.listen(sync_sess, "after_commit", _on_after_commit)
    event.listen(sync_sess, "after_rollback", _on_after_rollback)
