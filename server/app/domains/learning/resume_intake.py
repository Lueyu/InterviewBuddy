"""Structured Twin Resume Intake: RAM-only parse, TurnFuse LLM extraction, and dedupe preview."""
from __future__ import annotations

import asyncio
import logging
import re
from pathlib import PurePosixPath
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.loop.turn_fuse import TurnFuse
from app.ai.llm.adapter.types import prompt_messages
from app.ai.llm.workspace_resolver import extract_usage_total_tokens, resolve_workspace_llm_adapter
from app.config import get_settings
from app.domains.config_control.llm_runtime import MAX_RUNTIME_OUTPUT_TOKENS, get_llm_runtime_config
from app.domains.learning.resume_commit import (
    commit_resume_dossier,
    delete_resume_dossier,
    list_twin_projects_summary,
    load_resume_dossier,
    load_resume_focus_line,
)
from app.domains.learning.resume_intake_models import ResumeParsedEnvelope, redact_resume_contacts
from app.domains.project.ephemeral_scanner import (
    MAX_UPLOAD_BYTES,
    _detect_stack,
    _extract_sentences,
    extract_text_from_upload_bytes,
)
from app.models import Project, Workspace
from app.platform.documents.markdown import strip_internal_locators
from app.platform.documents.markdown.pdf_tables import _parse_pdf
from app.platform.documents.policy import KNOWLEDGE_POLICY, ErrorKind, ParseRejected, ParseResult

logger = logging.getLogger(__name__)

MAX_RESUME_TEXT_CHARS = 32_000
_RESUME_PARSE_FUSE_SECONDS = 240.0
_NAME_CLEAN_RE = re.compile(r"[\s·•|丨/\-_()（）\[\]【】:,，。]+")
_STATUS_SUFFIX_RE = re.compile(r"(?:独立项目|深度参与|核心负责|开源项目|个人项目|主导开发|进行中)$")


def _norm_project_key(name: str) -> str:
    return _NAME_CLEAN_RE.sub("", _STATUS_SUFFIX_RE.sub("", (name or "").strip())).casefold()


def _match_existing_project(candidate_name: str, existing: list[Project]) -> Project | None:
    target = _norm_project_key(candidate_name)
    if len(target) < 2:
        return None
    for proj in existing:
        if _norm_project_key(proj.name) == target:
            return proj
        alias = str((proj.meta or {}).get("repo_alias") or "").strip()
        if alias and _norm_project_key(alias) == target:
            return proj
    tokens = [tok for tok in re.split(r"[\s/·•()（）,，]+", candidate_name) if len(tok.strip()) >= 3]
    for proj in existing:
        p_norm = _norm_project_key(proj.name)
        if not p_norm:
            continue
        if len(target) >= 4 and (target in p_norm or p_norm in target):
            return proj
        for tok in tokens:
            t_norm = _norm_project_key(tok)
            if len(t_norm) >= 4 and t_norm == p_norm:
                return proj
    return None


async def _try_vlm_for_scanned_pdf(
    *,
    raw_pdf: bytes,
    safe_name: str,
    session: AsyncSession | None,
    workspace_id: int | None,
    allow_external_model: bool,
    meta: dict[str, Any],
) -> tuple[str, dict[str, Any]]:
    if not allow_external_model:
        raise ValueError(
            "该 PDF 为图片/扫描件（无可选中文字层），离线模式无法识别图片文字；请勾选「使用已配置模型深度拆解」，或导出文字版 PDF / 粘贴简历正文后重试。"
        )
    from app.ai.rag.knowledge_indexer.vlm_extract import maybe_extract_with_remote_vlm

    ocr_stub = ParseResult(kind=ErrorKind.OCR, error="PDF 为图片扫描件，需视觉模型识别。")
    vlm_res = await maybe_extract_with_remote_vlm(
        session,
        workspace_id=workspace_id,
        file_suffix=".pdf",
        raw_bytes=raw_pdf,
        file_name=safe_name,
        parse_res=ocr_stub,
    )
    if vlm_res.ok and vlm_res.text.strip():
        extracted = strip_internal_locators(vlm_res.text).strip()
        vlm_meta = vlm_res.meta or {}
        if vlm_meta.get("page_count"):
            meta["page_count"] = int(vlm_meta["page_count"])
        meta["parser"] = "remote_vlm"
        meta["warning"] = vlm_res.warning or ""
        return extracted[:MAX_RESUME_TEXT_CHARS], meta
    raise ValueError(
        "该 PDF 为图片/扫描件（无可选中文字层），当前工作区未检测到支持视觉识别的模型；请在「设置 → 模型」配置支持视觉的模型（如 Qwen-VL / GPT-4o / Gemini），或导出文字版 PDF / 改用「粘贴文本」导入。"
    )


_RANGE_CAP_RE = re.compile(r"\[\s*\d+\s*,\s*(\d+)\s*\]")
_UPPER_CAP_RE = re.compile(r"(?:<=|at\s+most|maximum(?:\s+is|\s+of)?|max(?:imum)?|上限|最大(?:值|为)?)\s*[:=]?\s*(\d+)", re.IGNORECASE)


def _resolve_resume_llm_cfg(cfg: dict[str, Any] | None, ws: Workspace) -> dict[str, Any] | None:
    """Honor per-model or workspace/server output_limit (e.g. 12000 for local_byok hybrid-reasoning models)."""
    if not isinstance(cfg, dict):
        return None
    out = dict(cfg)
    raw_limit = out.get("output_limit")
    if isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0:
        out["output_limit"] = min(raw_limit, MAX_RUNTIME_OUTPUT_TOKENS)
        return out
    settings = get_settings()
    rt = get_llm_runtime_config(ws, server_budget=getattr(settings, "study_output_budget", None))
    explicit = rt.get("max_output_tokens")
    raw_cap = int(rt.get("server_hard_cap") or getattr(settings, "private_llm_max_output_tokens", 12000) or 12000)
    hard_cap = min(max(1, raw_cap), MAX_RUNTIME_OUTPUT_TOKENS)
    if isinstance(explicit, int) and not isinstance(explicit, bool) and explicit > 0:
        out["output_limit"] = min(explicit, hard_cap)
    else:
        out["output_limit"] = hard_cap
    return out


def _parse_rejected_max_tokens_cap(lr: Any, current_limit: int) -> int | None:
    err = getattr(lr, "error", None)
    if not isinstance(err, dict) or not err.get("max_tokens_rejected"):
        return None
    parts = [
        str(src.get(k) or "")
        for src in (getattr(lr, "upstream_error", None), err)
        if isinstance(src, dict)
        for k in ("message", "upstream_message", "code")
    ]
    msg = " ".join(parts)
    for pat in (_RANGE_CAP_RE, _UPPER_CAP_RE):
        for m in pat.finditer(msg):
            val = int(m.group(1))
            if 1024 <= val < current_limit:
                return val
    return 8192 if current_limit > 8192 else (4096 if current_limit > 4096 else None)


def _extract_structured_failure_reason(res: Any) -> str:
    lr = getattr(res, "last_result", None)
    meta = getattr(lr, "meta", None) if isinstance(getattr(lr, "meta", None), dict) else {}
    finish_reason = str(getattr(lr, "finish_reason", None) or meta.get("finish_reason") or "").strip().lower()
    stream_err = str(meta.get("stream_error") or "").strip().lower()
    if finish_reason == "length" or stream_err == "output_truncated":
        return "OUTPUT_TRUNCATED"
    if stream_err:
        return f"LLM_STREAM_{stream_err.upper()}"
    err = getattr(lr, "error", None)
    if isinstance(err, dict):
        kind = str(err.get("kind") or "").strip().lower()
        if kind == "timeout":
            return "LLM_TIMEOUT"
        if kind == "http" and err.get("status"):
            return f"LLM_HTTP_{err['status']}"
        if kind:
            return f"LLM_{kind.upper()}"
    if getattr(res, "validation_errors", None):
        return "SCHEMA_VALIDATION_FAILED"
    return "LLM_UPSTREAM_UNAVAILABLE"


async def extract_resume_markdown_in_memory(
    *,
    filename: str,
    raw_bytes: bytes,
    session: AsyncSession | None = None,
    workspace_id: int | None = None,
    allow_external_model: bool = False,
) -> tuple[str, dict[str, Any]]:
    """Parse PDF/DOCX/MD/TXT strictly in memory (zero disk writes, bytearray zeroed in finally)."""
    if not raw_bytes:
        raise ValueError("上传文件为空，请重新选择有效简历文件。")
    if len(raw_bytes) > MAX_UPLOAD_BYTES:
        raise ValueError(f"上传文件体积超过上限（最大 {MAX_UPLOAD_BYTES // (1024 * 1024)} MB）。")

    safe_name = PurePosixPath(filename.replace("\\", "/")).name or "resume.txt"
    suffix = PurePosixPath(safe_name).suffix.lower()
    if suffix in (".zip", ".tar", ".gz", ".tgz", ".7z", ".rar"):
        raise ValueError("简历建档仅支持文档文件（.pdf / .docx / .md / .txt）；代码压缩包请切换至单项目文档或本机仓库联动。")

    buf = bytearray(raw_bytes)
    try:
        meta: dict[str, Any] = {"file_kind": suffix.lstrip(".") or "text", "page_count": 1, "parser": "text", "warning": ""}
        if suffix == ".pdf":
            raw_pdf = bytes(buf)
            extracted = ""
            try:
                md_text, pdf_meta = await asyncio.to_thread(_parse_pdf, raw_pdf, KNOWLEDGE_POLICY)
                extracted = strip_internal_locators(md_text).strip()
                meta["page_count"] = int(pdf_meta.get("page_count") or 1)
                meta["parser"] = str(pdf_meta.get("parser") or "pdfplumber")
                scanned = int(pdf_meta.get("scanned_pages") or 0)
                if len(extracted) < 60 and scanned > 0:
                    return await _try_vlm_for_scanned_pdf(
                        raw_pdf=raw_pdf, safe_name=safe_name, session=session,
                        workspace_id=workspace_id, allow_external_model=allow_external_model, meta=meta,
                    )
            except ParseRejected as exc:
                if exc.kind == ErrorKind.OCR:
                    return await _try_vlm_for_scanned_pdf(
                        raw_pdf=raw_pdf, safe_name=safe_name, session=session,
                        workspace_id=workspace_id, allow_external_model=allow_external_model, meta=meta,
                    )
                raise ValueError(str(exc)) from exc
            except ValueError:
                raise
            except Exception as exc:
                logger.warning("resume_pdfplumber_fallback_to_ephemeral err=%s", type(exc).__name__)
                extracted, _tree, _kind = extract_text_from_upload_bytes(safe_name, raw_pdf)
                meta["parser"] = "pypdf_fallback"
                if len(extracted.strip()) < 30 and raw_pdf.startswith(b"%PDF-"):
                    return await _try_vlm_for_scanned_pdf(
                        raw_pdf=raw_pdf, safe_name=safe_name, session=session,
                        workspace_id=workspace_id, allow_external_model=allow_external_model, meta=meta,
                    )
            return extracted[:MAX_RESUME_TEXT_CHARS], meta

        extracted, _tree, file_kind = extract_text_from_upload_bytes(safe_name, bytes(buf))
        meta["file_kind"] = file_kind
        meta["parser"] = f"ephemeral_{file_kind}"
        return extracted[:MAX_RESUME_TEXT_CHARS], meta
    finally:
        if len(buf):
            buf[:] = b"\x00" * len(buf)
        buf.clear()


def _build_degraded_resume_preview(
    *,
    clean_text: str,
    source_filename: str,
    file_meta: dict[str, Any],
    redacted_contacts: bool,
    redacted_count: int,
    degraded_reason: str,
    existing_projects: list[Project],
    llm_calls: int = 0,
    tokens_used: int = 0,
    model_id: str | None = None,
) -> dict[str, Any]:
    sents = _extract_sentences(clean_text, keep_short=True)
    stack = _detect_stack(clean_text, [])
    first_line = next((ln.strip("#*• \t") for ln in clean_text.splitlines() if ln.strip()), "")
    name_guess = first_line[:60] if 2 <= len(first_line) <= 60 else PurePosixPath(source_filename).stem
    return {
        "source_filename": source_filename,
        "source_kind": file_meta.get("file_kind") or "text",
        "page_count": int(file_meta.get("page_count") or 1),
        "extracted_chars": len(clean_text),
        "parser": file_meta.get("parser") or "text",
        "warning": file_meta.get("warning") or "",
        "redacted_contacts": redacted_contacts,
        "redacted_count": redacted_count,
        "generation_mode": "degraded_no_llm",
        "degraded": True,
        "degraded_reason": degraded_reason,
        "llm_calls": llm_calls,
        "tokens_used": tokens_used,
        "model_id": model_id,
        "raw_file_persisted": False,
        "raw_excerpt": clean_text[:8000],
        "candidate": {
            "name": name_guess,
            "headline": sents[0][:140] if sents else "",
            "current_role": "",
            "current_company": "",
            "location": "",
            "years_summary": "",
            "target_role_suggestion": "",
            "target_level_suggestion": "",
            "summary": " ".join(sents[:4])[:600],
            "skills": stack,
            "languages": [],
        },
        "education": [],
        "experiences": [],
        "projects": [],
        "honors": [],
        "weaknesses": [],
        "existing_projects": [{"id": p.id, "name": p.name} for p in existing_projects],
    }


async def parse_resume_preview(
    session: AsyncSession,
    ws: Workspace,
    *,
    raw_text: str,
    source_filename: str,
    file_meta: dict[str, Any],
    allow_external_model: bool = False,
    redact_contact: bool = True,
    role_hint: str | None = None,
    llm_adapter: Any = None,
    llm_config: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Run RAM-only structured resume decomposition (preview only, zero DB writes)."""
    text = (raw_text or "").replace("\r\n", "\n").strip()
    if len(text) < 20:
        raise ValueError("未能从简历中提取到足够文本（少于 20 字），请确认文件未损坏或改用粘贴文本。")

    redacted_count = 0
    if redact_contact:
        text, redacted_count = redact_resume_contacts(text)
    bounded_text = text[:MAX_RESUME_TEXT_CHARS]

    existing_projects = list(
        (await session.scalars(select(Project).where(Project.workspace_id == ws.id, Project.archived_at.is_(None)).order_by(Project.id.desc()))).all()
    )

    if not allow_external_model:
        return _build_degraded_resume_preview(
            clean_text=bounded_text, source_filename=source_filename, file_meta=file_meta,
            redacted_contacts=redact_contact, redacted_count=redacted_count,
            degraded_reason="EXTERNAL_MODEL_NOT_GRANTED", existing_projects=existing_projects,
        )

    resolved_llm = await resolve_workspace_llm_adapter(session, ws.id, llm_adapter=llm_adapter, llm_config=llm_config)
    if not resolved_llm.active or resolved_llm.adapter is None:
        return _build_degraded_resume_preview(
            clean_text=bounded_text, source_filename=source_filename, file_meta=file_meta,
            redacted_contacts=redact_contact, redacted_count=redacted_count,
            degraded_reason=resolved_llm.degraded_reason or "NO_ACTIVE_LLM_CREDENTIALS",
            existing_projects=existing_projects,
        )

    fuse = TurnFuse.from_timeout(_RESUME_PARSE_FUSE_SECONDS)
    sys_prompt = (
        "你是资深技术招聘架构师与简历结构化专家。请将用户上传的个人简历原文精准拆解为严格符合 JSON Schema 的精炼结构化档案。\n"
        "铁律：\n"
        "1. 100% 忠于简历原文事实：严禁编造原文中不存在的数字、QPS、延迟、百分比、公司名、学校名或职级。\n"
        "2. 精准边界拆分：Education 只放学历；Experiences 只放工作/实习/实验室研究经历（按时间倒序）；"
        "Projects 必须完整保留简历「Projects / 项目经历」章节中明确列出的每一项独立/开源/代表作项目（绝不漏项，也不把学校或奖项误拆进 Projects）；Honors 只放荣誉奖项。\n"
        "3. 若某核心项目同时出现在工作经历与项目经历中（例如某公司主力产品），请保留双方条目并用 related_project_names / related_experience_company 相互关联，便于用户去重。\n"
        "4. 信息高密度不冗余（防长简历输出截断）：每个项目 summary / responsibilities 各限 1–2 句精炼概括（<= 100 字），不与 key_highlights 重复；"
        "outcomes 必须完整保留原文全部量化数字与指标口径；stack 只列核心技术栈（<= 8 项）；key_highlights 限 2–3 条（每条 <= 50 字）；"
        "interview_probes 针对该项目独特机制生成 2 道精准追问（每道 <= 45 字，严禁空洞八股）；每段工作经历 highlights 限 2–3 条（每条 <= 60 字）。\n"
        "5. weaknesses 指出 2–3 条面试官首轮最可能深挖的真实证据缺口（每条 <= 60 字）：必须点名具体项目指出缺失的量化规模/SLA/故障复盘细节，严禁与简历已有项目或技能矛盾。\n"
        "6. 仅输出紧凑合法 JSON，不附加解释性前后缀。"
    )
    user_prompt = (
        f"当前工作区目标方向：{role_hint or ws.target_role or '未设置'} | 职级：{ws.target_level or '未设置'}\n"
        f"来源文件：{source_filename}\n\n"
        f"<resume_source_text>\n{bounded_text}\n</resume_source_text>"
    )

    eff_cfg = _resolve_resume_llm_cfg(resolved_llm.cfg, ws)
    call_kwargs: dict[str, Any] = {
        "repair_shots": 1,
        "inject_schema_hint": True,
        "stream": True,
        "max_tokens": None,
        "timeout": fuse.effective_stream_idle_timeout(),
        "total_timeout": fuse.remaining_wall_seconds(),
        "span_name": "twin:resume_parse",
        "session": None,
    }
    if eff_cfg is not None:
        call_kwargs["cfg"] = eff_cfg
    msgs = prompt_messages(sys_prompt, user_prompt)
    res = await resolved_llm.adapter.complete_structured(msgs, ResumeParsedEnvelope, **call_kwargs)
    if not res.ok and eff_cfg is not None and fuse.remaining_wall_seconds() > 5.0:
        lower_cap = _parse_rejected_max_tokens_cap(getattr(res, "last_result", None), int(eff_cfg.get("output_limit") or 12000))
        if lower_cap is not None:
            retry_cfg = {**eff_cfg, "output_limit": lower_cap}
            res = await resolved_llm.adapter.complete_structured(
                msgs,
                ResumeParsedEnvelope,
                **{
                    **call_kwargs,
                    "cfg": retry_cfg,
                    "timeout": fuse.effective_stream_idle_timeout(),
                    "total_timeout": fuse.remaining_wall_seconds(),
                },
            )
    tokens = extract_usage_total_tokens(res.usage)
    calls_made = max(1, int(getattr(res, "calls", 1) or 1))
    if not res.ok or res.parsed is None:
        reason = _extract_structured_failure_reason(res)
        logger.warning(
            "twin_resume_parse_degraded reason=%s model=%s calls=%s tokens=%s errs=%s",
            reason,
            resolved_llm.model_id,
            calls_made,
            tokens,
            list(getattr(res, "validation_errors", ()) or ())[:3],
        )
        return _build_degraded_resume_preview(
            clean_text=bounded_text, source_filename=source_filename, file_meta=file_meta,
            redacted_contacts=redact_contact, redacted_count=redacted_count,
            degraded_reason=reason,
            existing_projects=existing_projects, llm_calls=calls_made, tokens_used=tokens, model_id=resolved_llm.model_id,
        )

    parsed: ResumeParsedEnvelope = res.parsed
    projects_out: list[dict[str, Any]] = []
    for p in parsed.projects:
        matched = _match_existing_project(p.name, existing_projects)
        projects_out.append({
            **p.model_dump(),
            "selected": True,
            "action": "merge" if matched is not None else "create",
            "suggested_action": "merge" if matched is not None else "create",
            "target_project_id": matched.id if matched is not None else None,
            "matched_project_name": matched.name if matched is not None else None,
        })

    experiences_out = [{**e.model_dump(), "promote_to_project": False, "target_project_id": None} for e in parsed.experiences]
    return {
        "source_filename": source_filename,
        "source_kind": file_meta.get("file_kind") or "text",
        "page_count": int(file_meta.get("page_count") or 1),
        "extracted_chars": len(bounded_text),
        "parser": file_meta.get("parser") or "text",
        "warning": file_meta.get("warning") or "",
        "redacted_contacts": redact_contact,
        "redacted_count": redacted_count,
        "generation_mode": "llm",
        "degraded": False,
        "degraded_reason": None,
        "llm_calls": calls_made,
        "tokens_used": tokens,
        "model_id": resolved_llm.model_id,
        "raw_file_persisted": False,
        "raw_excerpt": bounded_text[:8000],
        "candidate": parsed.candidate.model_dump(),
        "education": [e.model_dump() for e in parsed.education],
        "experiences": experiences_out,
        "projects": projects_out,
        "honors": [h.model_dump() for h in parsed.honors],
        "weaknesses": [w.strip() for w in parsed.weaknesses if w.strip()],
        "existing_projects": [{"id": p.id, "name": p.name} for p in existing_projects],
    }


__all__ = [
    "commit_resume_dossier",
    "delete_resume_dossier",
    "extract_resume_markdown_in_memory",
    "list_twin_projects_summary",
    "load_resume_dossier",
    "load_resume_focus_line",
    "parse_resume_preview",
]
