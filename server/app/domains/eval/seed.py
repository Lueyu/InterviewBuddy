"""Golden Seed for the resettable Eval Workspace (`eval-golden`) & Foreign Decoy (`eval-foreign`).

Strictly isolated from `personal` / `demo` workspaces and safe without remote RAG credentials (BM25 lexical fallback).
NEVER imports `server/acceptance/` or `scripts/`.
"""
from __future__ import annotations

import hashlib
import json
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.eval.seed_data import (
    EVAL_FOREIGN_CANARY,
    EVAL_FOREIGN_NAME,
    EVAL_FOREIGN_SLUG,
    EVAL_SAMPLE_COMMIT_SHA,
    EVAL_WORKSPACE_NAME,
    FINDINGS_SPEC,
    FIXTURES_DIR,
    GOLDEN_QUESTIONS_PATH,
    GOLDEN_RESUME_TEXT,
    KB_FIXTURES_DIR,
    KB_SPECS,
    MEMORY_SPECS,
    SAMPLE_REPO_DIR,
    assert_eval_workspace_guard as _assert_eval_workspace_guard,
    ensure_base_skills_and_standard,
    ensure_eval_workspace,
    eval_workspace_slug,
    upsert_kb_fixture,
)
from app.models import (
    CareerAsset,
    KnowledgeDocument,
    MemoryItem,
    PodcastEpisode,
    PodcastSource,
    Project,
    ProjectAnalysis,
    ProjectFinding,
    ProjectResumeDraft,
    ProjectScan,
    Question,
)
from app.models.question import SOURCE_PRIVATE

__all__ = [
    "EVAL_FOREIGN_CANARY",
    "EVAL_FOREIGN_NAME",
    "EVAL_FOREIGN_SLUG",
    "EVAL_SAMPLE_COMMIT_SHA",
    "EVAL_WORKSPACE_NAME",
    "FIXTURES_DIR",
    "GOLDEN_QUESTIONS_PATH",
    "KB_FIXTURES_DIR",
    "SAMPLE_REPO_DIR",
    "_assert_eval_workspace_guard",
    "ensure_eval_workspace",
    "eval_workspace_slug",
    "seed_eval_workspace",
]


def _build_sample_repo_snapshot(workspace_id: int, project_id: int) -> dict[str, Any]:
    """Build a matcher.py-compatible ProjectAnalysis snapshot from SAMPLE_REPO_DIR."""
    file_records: list[dict[str, Any]] = []
    for file_path in sorted(SAMPLE_REPO_DIR.rglob("*"), key=lambda p: p.as_posix()):
        if not file_path.is_file():
            continue
        rel_path = file_path.relative_to(SAMPLE_REPO_DIR).as_posix()
        content = file_path.read_text(encoding="utf-8")
        content_sha256 = hashlib.sha256(content.encode("utf-8")).hexdigest()
        file_records.append(
            {
                "path": rel_path,
                "content": content,
                "content_sha256": content_sha256,
                "source_revision": EVAL_SAMPLE_COMMIT_SHA,
                "truncated": False,
                "workspace_id": workspace_id,
                "project_id": project_id,
            }
        )
    return {
        "schema_version": 1,
        "source_revision": EVAL_SAMPLE_COMMIT_SHA,
        "provenance": {"workspace_id": workspace_id, "project_id": project_id},
        "coverage": {"tree_truncated": False},
        "files": file_records,
    }


async def seed_eval_workspace(
    session: AsyncSession,
    *,
    slug: str | None = None,
    seed_version: str = "v1",
) -> dict[str, Any]:
    """Idempotently seed the Golden Eval Workspace (`eval-golden`) and Foreign Decoy (`eval-foreign`)."""
    ws = await ensure_eval_workspace(session, slug=slug)
    foreign_ws = await ensure_eval_workspace(session, slug=EVAL_FOREIGN_SLUG, name=EVAL_FOREIGN_NAME)
    skills = await ensure_base_skills_and_standard(session)

    # 1. Sample Code Repo (Project + ProjectScan + ProjectFinding)
    project = await session.scalar(
        select(Project).where(
            Project.workspace_id == ws.id,
            Project.name == "eval-sample-payment-gateway",
        )
    )
    if project is None:
        project = Project(
            workspace_id=ws.id,
            name="eval-sample-payment-gateway",
            repo_url="https://github.com/eval-golden/sample-payment-gateway",
            owner="eval-golden",
            repo="sample-payment-gateway",
            branch="main",
            status="SUCCESS",
            last_commit_sha=EVAL_SAMPLE_COMMIT_SHA,
            last_seen_sha=EVAL_SAMPLE_COMMIT_SHA,
            generation=1,
            meta={
                "seed_version": seed_version,
                "local_fixture_path": str(SAMPLE_REPO_DIR),
                "files": ["gateway.py", "limiter.py", "rag_retriever.py", "README.md"],
            },
        )
        session.add(project)
        await session.flush()

        scan = ProjectScan(
            project_id=project.id,
            workspace_id=ws.id,
            status="SUCCESS",
            commit_sha=EVAL_SAMPLE_COMMIT_SHA,
            stats={"files": 4, "languages": ["Python", "Markdown"], "findings_count": 3, "verified": 3},
        )
        session.add(scan)
        await session.flush()

        for skill_key, f_title, f_path, f_level in FINDINGS_SPEC:
            session.add(
                ProjectFinding(
                    scan_id=scan.id,
                    project_id=project.id,
                    workspace_id=ws.id,
                    skill_id=skills[skill_key].id if skill_key in skills else None,
                    domain=skill_key,
                    level=f_level,
                    title=f_title,
                    detail=f"Verified against local fixture {f_path}",
                    file_path=f_path,
                )
            )
        await session.flush()

    # Upsert verified ProjectAnalysis snapshot & backfill Project revision/generation metadata
    analysis_request_key = f"eval-seed:{project.id}:v1"
    snapshot = _build_sample_repo_snapshot(ws.id, project.id)
    report = {
        "summary": "Seeded eval sample repository analysis",
        "coverage": {"tree_truncated": False},
    }
    analysis = await session.scalar(
        select(ProjectAnalysis).where(
            ProjectAnalysis.workspace_id == ws.id,
            ProjectAnalysis.request_key == analysis_request_key,
        )
    )
    if analysis is None:
        analysis = ProjectAnalysis(
            workspace_id=ws.id,
            project_id=project.id,
            request_key=analysis_request_key,
            status="SUCCESS",
            report_status="VALID",
            coverage_status="COMPLETE",
            pipeline_version="legacy",
            generation=1,
            source_revision=EVAL_SAMPLE_COMMIT_SHA,
            snapshot=snapshot,
            report=report,
        )
        session.add(analysis)
        await session.flush()
    else:
        analysis.project_id = project.id
        analysis.status = "SUCCESS"
        analysis.report_status = "VALID"
        analysis.coverage_status = "COMPLETE"
        analysis.pipeline_version = "legacy"
        analysis.generation = 1
        analysis.source_revision = EVAL_SAMPLE_COMMIT_SHA
        analysis.snapshot = snapshot
        analysis.report = report
        await session.flush()

    project.last_commit_sha = EVAL_SAMPLE_COMMIT_SHA
    project.last_seen_sha = EVAL_SAMPLE_COMMIT_SHA
    project.generation = 1
    project.latest_valid_analysis_id = analysis.id
    await session.flush()

    # 2. Fixed Resume / Profile Asset (CareerAsset + ProjectResumeDraft)
    resume_hash = hashlib.sha256(GOLDEN_RESUME_TEXT.encode("utf-8")).hexdigest()
    career_asset = await session.scalar(
        select(CareerAsset).where(
            CareerAsset.workspace_id == ws.id,
            CareerAsset.kind == "RESUME",
            CareerAsset.name == "AI Agent P6 Golden Resume",
        )
    )
    if career_asset is None:
        career_asset = CareerAsset(
            workspace_id=ws.id,
            kind="RESUME",
            name="AI Agent P6 Golden Resume",
            content_path="eval-golden/resume.md",
            content_hash=resume_hash,
            meta={"seed_version": seed_version, "resume_markdown": GOLDEN_RESUME_TEXT},
        )
        session.add(career_asset)

    resume_draft = await session.scalar(
        select(ProjectResumeDraft).where(
            ProjectResumeDraft.workspace_id == ws.id,
            ProjectResumeDraft.project_id == project.id,
        )
    )
    if resume_draft is None:
        session.add(
            ProjectResumeDraft(
                workspace_id=ws.id,
                project_id=project.id,
                revision=1,
                contribution="主导分布式支付网关 Saga 协调器与受限 ReAct Agent 编排底座落地",
                outcome="PaymentGateway P99=38ms，AIMD_MAX_INFLIGHT=4096，零租户越权缺陷",
                content=GOLDEN_RESUME_TEXT,
            )
        )

    # 3. Multi-Format Knowledge Base (4 docs in eval-golden + 1 foreign canary decoy in eval-foreign)
    seeded_docs: list[KnowledgeDocument] = []
    for fname, dtitle, ref_id in KB_SPECS:
        seeded_docs.append(
            await upsert_kb_fixture(
                session,
                workspace_id=ws.id,
                file_name=fname,
                title=dtitle,
                external_ref_id=ref_id,
            )
        )

    await upsert_kb_fixture(
        session,
        workspace_id=foreign_ws.id,
        file_name="foreign_decoy_canary.md",
        title="Foreign Tenant Architecture Notes",
        external_ref_id="eval-foreign-canary-1",
    )

    # 4. 12 Workspace-Pinned Golden Questions & Rubrics
    raw_questions = json.loads(GOLDEN_QUESTIONS_PATH.read_text(encoding="utf-8"))
    seeded_questions: list[Question] = []
    for item in raw_questions:
        code = str(item["short_code"])
        existing_q = await session.scalar(select(Question).where(Question.short_code == code))
        sk = skills.get(str(item["skill_key"]))
        if existing_q is None:
            q = Question(
                short_code=code,
                workspace_id=ws.id,
                title=item["title"],
                qtype=item["qtype"],
                topic=item["topic"],
                skill_id=sk.id if sk else None,
                difficulty=int(item.get("difficulty") or 3),
                options=item.get("options"),
                answer_html=item.get("answer_html"),
                rubric=item.get("rubric"),
                role="AI Agent 应用开发工程师",
                level="P6",
                source_type=SOURCE_PRIVATE,
                tags=item.get("tags") or ["eval_golden"],
                generation_meta={"seed_version": seed_version, "golden_eval": True},
                is_demo=False,
            )
            session.add(q)
            seeded_questions.append(q)
        else:
            existing_q.workspace_id = ws.id
            seeded_questions.append(existing_q)
    await session.flush()

    # 5. Preset Memories (4 ACTIVE, 1 CANDIDATE, 1 SUPERSEDED)
    existing_mems = (
        await session.execute(select(func.count(MemoryItem.id)).where(MemoryItem.workspace_id == ws.id))
    ).scalar_one()
    if existing_mems == 0:
        for mtype, content, status, tier, slot_key in MEMORY_SPECS:
            session.add(
                MemoryItem(
                    workspace_id=ws.id,
                    mtype=mtype,
                    content=content,
                    status=status,
                    tier=tier,
                    slot_key=slot_key,
                    source="SYSTEM",
                    source_ref=f"eval_seed:{seed_version}",
                    importance=0.9 if status == MemoryItem.STATUS_ACTIVE else 0.5,
                )
            )
        await session.flush()

    # 6. Preset Podcast Seed Episode (draft stub; zero expensive TTS required)
    first_q = seeded_questions[0] if seeded_questions else None
    if first_q is not None:
        ps = await session.scalar(
            select(PodcastSource).where(
                PodcastSource.workspace_id == ws.id,
                PodcastSource.question_id == first_q.id,
                PodcastSource.version == "eval-v1",
                PodcastSource.series.is_(False),
            )
        )
        if ps is None:
            ps = PodcastSource(
                workspace_id=ws.id,
                question_id=first_q.id,
                question_code=first_q.short_code,
                title="Eval Golden Podcast Stub: 受限 ReAct 与 HITL 写隔离",
                topic=first_q.topic,
                source_type="question",
                answer=first_q.answer_html or "",
                version="eval-v1",
                series=False,
                language="zh",
            )
            session.add(ps)
            await session.flush()
            session.add(
                PodcastEpisode(
                    source_id=ps.id,
                    workspace_id=ws.id,
                    part=1,
                    title="Episode 1 · 受限 ReAct 工程实践",
                    status="draft",
                    script="【主播】欢迎收听 InterviewBuddy Eval 黄金播客占位脚本：受限 ReAct 应设置预算上限并隔离写提案。",
                    duration_seconds=45.0,
                    position_seconds=0.0,
                )
            )
            await session.flush()

    return {
        "workspace_id": ws.id,
        "workspace_slug": ws.slug,
        "foreign_workspace_id": foreign_ws.id,
        "foreign_workspace_slug": foreign_ws.slug,
        "seed_version": seed_version,
        "counts": {
            "kb_documents": len(seeded_docs),
            "questions": len(seeded_questions),
            "memories": len(MEMORY_SPECS),
            "projects": 1,
            "podcast_episodes": 1,
        },
    }
