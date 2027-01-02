"""Lossless zero-LLM `ib-bank/v1` pack import (JSON/file/AI-paste) & redacted share export API."""
from __future__ import annotations

import json
from typing import Annotated, Any, Literal

from fastapi import APIRouter, Depends, File, Form, HTTPException, Query, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.api.v1.bank_browse import _skill_map
from app.api.deps import get_workspace
from app.db import get_session
from app.domains.bank.pack_bundle import (
    IB_BANK_SCHEMA_VERSION,
    MAX_BUNDLE_BYTES,
    MAX_BUNDLE_QUESTIONS,
    BankPackMeta,
    IbBankBundle,
    build_markdown_zip,
    build_taxonomy_buckets,
    compute_bundle_sha256,
    compute_question_hash,
    parse_ib_bank_payload,
    sanitize_question_record,
    scan_privacy_violations,
)
from app.domains.bank.practice import bank_list_question_clause
from app.models import Question, Workspace
from app.models.question import SOURCE_PRIVATE

router = APIRouter()


class PackImportRequest(BaseModel):
    model_config = ConfigDict(extra="ignore")

    raw_json: str | None = Field(default=None, max_length=MAX_BUNDLE_BYTES)
    bundle: dict[str, Any] | None = None
    selected_topics: list[str] | None = Field(default=None, max_length=64)
    dry_run: bool = False
    overwrite_existing: bool = False


def _ensure_writable_workspace(ws: Workspace) -> None:
    if ws.is_demo or ws.slug == "demo":
        raise HTTPException(
            status_code=403,
            detail={"code": "DEMO_READ_ONLY", "message": "演示工作空间为只读模式，请登录个人工作台后导入题库包。"},
        )


def _merge_rubric_for_db(item) -> Any:
    """Preserve structured objective grading fields (`answer_index`, `answer_indices`, `blanks`) in DB rubric JSONB."""
    rubric = item.rubric
    has_obj_keys = item.answer_index is not None or item.answer_indices is not None or item.blanks is not None
    if not has_obj_keys:
        return rubric
    if isinstance(rubric, dict):
        merged = dict(rubric)
    elif isinstance(rubric, list):
        merged = {"points": rubric}
    else:
        merged = {}
    if item.answer_index is not None and "answer_index" not in merged:
        merged["answer_index"] = item.answer_index
    if item.answer_indices is not None and "answer_indices" not in merged:
        merged["answer_indices"] = item.answer_indices
    if item.blanks is not None and "blanks" not in merged:
        merged["blanks"] = item.blanks
    return merged


async def _execute_pack_import(
    session: AsyncSession,
    ws: Workspace,
    bundle: IbBankBundle,
    *,
    selected_topics: list[str] | None,
    dry_run: bool,
    overwrite_existing: bool,
) -> dict[str, Any]:
    _ensure_writable_workspace(ws)
    topic_filter = {t.strip() for t in (selected_topics or []) if t and t.strip()}
    selected = [q for q in bundle.questions if not topic_filter or q.topic in topic_filter]

    # Collect existing visible questions in this workspace for idempotent content-hash deduplication
    existing_rows = (
        await session.execute(select(Question).where(bank_list_question_clause(ws.id, mine=False)))
    ).scalars().all()
    existing_by_hash: dict[str, Question] = {}
    for row in existing_rows:
        meta = row.generation_meta or {}
        if isinstance(meta, dict) and meta.get("content_hash"):
            existing_by_hash[str(meta["content_hash"])] = row
        existing_by_hash.setdefault(compute_question_hash(row.title, row.qtype), row)

    skill_map = await _skill_map(session)
    seen_in_batch: set[str] = set()
    to_insert = []
    to_update: list[tuple[Question, Any]] = []
    skipped = 0

    for item in selected:
        chash = item.content_hash or compute_question_hash(item.title, item.qtype)
        if chash in seen_in_batch:
            skipped += 1
            continue
        seen_in_batch.add(chash)
        existing = existing_by_hash.get(chash)
        if existing is not None:
            if overwrite_existing and existing.workspace_id == ws.id:
                to_update.append((existing, item))
            else:
                skipped += 1
        else:
            to_insert.append(item)

    if dry_run:
        return {
            "dry_run": True,
            "pack": bundle.pack.model_dump(),
            "total_in_bundle": len(bundle.questions),
            "selected_count": len(selected),
            "will_insert": len(to_insert),
            "will_skip": skipped,
            "will_update": len(to_update),
            "taxonomy": [b.model_dump() for b in build_taxonomy_buckets(selected, industry_key=bundle.pack.industry_key)],
            "sample_new_titles": [q.title[:120] for q in to_insert[:5]],
        }

    # Resolve tenant-unique short_codes safely against global unique constraint
    candidate_codes: dict[str, Any] = {}
    for item in to_insert:
        hex_part = (item.content_hash.split(":", 1)[-1])[:12]
        code = f"PK-{ws.id}-{hex_part}"[:32]
        candidate_codes[code] = item

    taken_codes: set[str] = set()
    if candidate_codes:
        taken_rows = (
            await session.execute(select(Question.short_code).where(Question.short_code.in_(list(candidate_codes.keys()))))
        ).scalars().all()
        taken_codes = set(taken_rows)

    inserted = 0
    for idx, (base_code, item) in enumerate(candidate_codes.items(), start=1):
        final_code = base_code
        suffix = 1
        while final_code in taken_codes:
            final_code = f"{base_code[:27]}-{suffix}"
            suffix += 1
        taken_codes.add(final_code)

        sk = skill_map.get(item.skill_key or "") if item.skill_key else None
        gen_meta: dict[str, Any] = {
            "origin": "imported_pack",
            "pack_slug": bundle.pack.slug,
            "pack_version": bundle.pack.version,
            "pack_title": bundle.pack.title_zh,
            "pack_industry": bundle.pack.industry_key,
            "pack_short_code": item.short_code,
            "content_hash": item.content_hash,
            "answer_format": "markdown",
        }
        if item.code_snippet:
            gen_meta["code_snippet"] = item.code_snippet
        if item.exhibit:
            gen_meta["exhibit"] = item.exhibit

        q_row = Question(
            short_code=final_code,
            workspace_id=ws.id,
            title=item.title,
            qtype=item.qtype[:24],
            topic=item.topic[:64],
            skill_id=sk.id if sk else None,
            difficulty=item.difficulty,
            options=item.options,
            answer_html=item.answer_markdown or None,
            rubric=_merge_rubric_for_db(item),
            company=(item.company[:160] if item.company else None),
            source_type=SOURCE_PRIVATE,
            tags=list(dict.fromkeys([*item.tags, f"pack:{bundle.pack.slug}"]))[:24],
            generation_meta=gen_meta,
        )
        session.add(q_row)
        inserted += 1
        if idx % 100 == 0:
            await session.flush()

    updated = 0
    for existing, item in to_update:
        existing.title = item.title
        existing.topic = item.topic[:64]
        existing.difficulty = item.difficulty
        existing.options = item.options
        existing.answer_html = item.answer_markdown or existing.answer_html
        existing.rubric = _merge_rubric_for_db(item) or existing.rubric
        existing.company = (item.company[:160] if item.company else existing.company)
        meta = dict(existing.generation_meta or {})
        meta.update({
            "pack_slug": bundle.pack.slug,
            "pack_version": bundle.pack.version,
            "content_hash": item.content_hash,
        })
        if item.code_snippet:
            meta["code_snippet"] = item.code_snippet
        if item.exhibit:
            meta["exhibit"] = item.exhibit
        existing.generation_meta = meta
        updated += 1

    await session.commit()
    return {
        "dry_run": False,
        "pack": bundle.pack.model_dump(),
        "total_in_bundle": len(bundle.questions),
        "selected_count": len(selected),
        "inserted": inserted,
        "skipped": skipped,
        "updated": updated,
    }


@router.post("/bank/packs/import")
async def import_bank_pack(
    req: PackImportRequest,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Import an `ib-bank/v1` structured pack (or AI-generated fenced JSON) with zero LLM calls."""
    if req.raw_json is None and req.bundle is None:
        raise HTTPException(status_code=422, detail={"code": "EMPTY_PAYLOAD", "message": "请提供 .ib-bank.json 内容或题库包对象。"})
    raw_text = req.raw_json if req.raw_json is not None else json.dumps(req.bundle, ensure_ascii=False)
    try:
        bundle = parse_ib_bank_payload(raw_text, for_public=False)
    except ValueError as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_IB_BANK", "message": str(exc)}) from exc

    return await _execute_pack_import(
        session,
        ws,
        bundle,
        selected_topics=req.selected_topics,
        dry_run=req.dry_run,
        overwrite_existing=req.overwrite_existing,
    )


@router.post("/bank/packs/import/upload")
async def import_bank_pack_upload(
    file: UploadFile = File(...),
    dry_run: bool = Form(default=False),
    overwrite_existing: bool = Form(default=False),
    selected_topics_json: str | None = Form(default=None),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Multipart upload endpoint for `.ib-bank.json` files."""
    data = await file.read(MAX_BUNDLE_BYTES + 1)
    if len(data) > MAX_BUNDLE_BYTES:
        raise HTTPException(status_code=413, detail={"code": "FILE_TOO_LARGE", "message": "文件超过 15 MB 上限。"})
    try:
        raw_text = data.decode("utf-8-sig")
        bundle = parse_ib_bank_payload(raw_text, for_public=False)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(status_code=422, detail={"code": "INVALID_IB_BANK", "message": str(exc)}) from exc

    selected_topics: list[str] | None = None
    if selected_topics_json:
        try:
            parsed = json.loads(selected_topics_json)
            if isinstance(parsed, list):
                selected_topics = [str(x) for x in parsed]
        except json.JSONDecodeError:
            selected_topics = None

    return await _execute_pack_import(
        session,
        ws,
        bundle,
        selected_topics=selected_topics,
        dry_run=dry_run,
        overwrite_existing=overwrite_existing,
    )


@router.get("/bank/export")
async def export_bank_pack(
    format: Literal["ib_bank_json", "markdown_zip"] = "ib_bank_json",
    scope: Literal["all", "mine", "selected"] = "mine",
    short_codes: Annotated[list[str] | None, Query()] = None,
    topic: str | None = None,
    title: str | None = None,
    industry_key: str | None = None,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    """Export workspace questions as a redacted, shareable `ib-bank/v1` JSON or Markdown ZIP."""
    stmt = select(Question).where(bank_list_question_clause(ws.id, mine=(scope == "mine")))
    if scope == "selected":
        if not short_codes:
            raise HTTPException(status_code=422, detail={"code": "NO_SELECTION", "message": "请至少勾选 1 道题目再导出。"})
        stmt = stmt.where(Question.short_code.in_(short_codes[:2000]))
    if topic:
        stmt = stmt.where(Question.topic == topic)

    rows = (await session.execute(stmt.order_by(Question.id).limit(MAX_BUNDLE_QUESTIONS))).scalars().all()
    if not rows:
        raise HTTPException(status_code=404, detail={"code": "EMPTY_EXPORT", "message": "当前范围内没有可导出的题目。"})

    eff_industry = (industry_key or getattr(ws, "industry_key", None) or "tech_ai").strip() or "tech_ai"
    ind_labels = {
        "tech_ai": ("AI 工程", "Tech & AI Engineering"),
        "management_consulting": ("管理咨询", "Management Consulting"),
    }
    ind_zh, ind_en = ind_labels.get(eff_industry, (eff_industry, eff_industry))

    items = []
    for idx, q in enumerate(rows, start=1):
        items.append(
            sanitize_question_record(
                {
                    "short_code": q.short_code,
                    "title": q.title,
                    "qtype": q.qtype,
                    "topic": q.topic,
                    "skill_key": q.skill.key if q.skill else None,
                    "difficulty": q.difficulty,
                    "company": q.company,
                    "tags": [t for t in (q.tags or []) if not str(t).startswith("pack:")],
                    "options": q.options,
                    "rubric": q.rubric,
                    "answer_html": q.answer_html or "",
                    "generation_meta": q.generation_meta or {},
                },
                industry_key=eff_industry,
                for_public=True,
                index=idx,
            )
        )

    clean_title = (title.strip()[:160] if title and title.strip() else f"InterviewBuddy 共享题库包（{len(items)} 题）")
    violations = scan_privacy_violations(items, extra_texts=(clean_title,))
    if violations:
        raise HTTPException(
            status_code=422,
            detail={
                "code": "PRIVACY_SCAN_FAILED",
                "message": "导出前隐私扫描拦截到疑似密钥或个人联系方式，请脱敏后重试。",
                "violations": violations[:10],
            },
        )

    pack_slug = f"shared-bank-{len(items)}"
    pack_meta = BankPackMeta(
        slug=pack_slug,
        version="1.0.0",
        industry_key=eff_industry,
        industry_name_zh=ind_zh,
        industry_name_en=ind_en,
        title_zh=clean_title,
        summary_zh=f"由 InterviewBuddy 脱敏导出的 {ind_zh} 结构化题库包，共 {len(items)} 题，可直接无损导入他人工作台。",
        author="InterviewBuddy User Export",
        question_count=len(items),
        content_sha256=compute_bundle_sha256(items),
        taxonomy=build_taxonomy_buckets(items, industry_key=eff_industry),
    )
    bundle = IbBankBundle(schema_version=IB_BANK_SCHEMA_VERSION, pack=pack_meta, questions=items)

    if format == "markdown_zip":
        zip_bytes = build_markdown_zip(bundle)
        return Response(
            content=zip_bytes,
            media_type="application/zip",
            headers={"Content-Disposition": f'attachment; filename="{pack_slug}-markdown.zip"'},
        )

    payload = bundle.model_dump_json(indent=2).encode("utf-8")
    return Response(
        content=payload,
        media_type="application/json; charset=utf-8",
        headers={"Content-Disposition": f'attachment; filename="{pack_slug}.ib-bank.json"'},
    )
