"""Resettable Eval Workspace domain operations & workspace-scoped LLM model switching.

Hard safety invariants:
- NEVER touches `LocalWorkspaceBoundary` or workspaces failing
  `ws.is_eval is True and ws.is_demo is False and ws.slug not in ("personal", "demo")`.
- Keeps `Workspace.owner_account_id = None`.
- NEVER clears `eval_runs`, `eval_defect_tickets`, `eval_cases`, `eval_judge_verdicts`,
  or `eval_feedback_snapshots` during workspace reset.
- NEVER imports `server/acceptance/` or `scripts/`.
"""
from __future__ import annotations

from typing import Any

from sqlalchemy import delete, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.endpoint_config import resolve_llm_config
from app.ai.llm.model_registry import (
    get_llm_registry,
    make_model_entry_id,
    normalize_llm_registry_payload,
    save_llm_registry,
)
from app.ai.rag.knowledge_indexer.tokenizer import scope_key_for_workspace
from app.config import get_settings
from app.domains.eval.seed import (
    EVAL_FOREIGN_SLUG,
    _assert_eval_workspace_guard,
    ensure_eval_workspace,
    eval_workspace_slug,
    seed_eval_workspace,
)
from app.models import (
    AnalysisStep,
    AnswerRevision,
    AssessmentJudgeCache,
    AssessmentStepOutbox,
    BackgroundTask,
    CareerAsset,
    CompetencySnapshot,
    CurationDecisionTrace,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    ImportItem,
    ImportSession,
    JdSource,
    KnowledgeDocument,
    KnowledgeParentChunk,
    LearningActivity,
    LearningGoal,
    LearningProjectSnapshot,
    LearningSubmission,
    LearningTask,
    MemoryItem,
    PodcastEpisode,
    PodcastPlaylist,
    PodcastPlaylistEpisode,
    PodcastSource,
    Project,
    ProjectAnalysis,
    ProjectFinding,
    ProjectResumeDraft,
    ProjectScan,
    Question,
    QuestionGeneration,
    RetestCriterionMapping,
    ScoringRun,
    ScoringStep,
    SearchChunk,
    SearchTermDf,
    SearchWorkspaceStats,
    SkillState,
    StudyCard,
    StudyCardEvent,
    StudyInterviewQuestion,
    StudyMessage,
    StudyNote,
    StudyNoteJob,
    StudyNoteVersion,
    StudyPractice,
    StudySession,
    ToolInvocation,
    Workspace,
)


async def _clear_eval_workspace_ephemeral_data(session: AsyncSession, ws: Workspace) -> dict[str, int]:
    """Delete ephemeral business data inside `ws` ONLY, honoring FK order and eval safety guard."""
    _assert_eval_workspace_guard(ws)
    wid = ws.id
    deleted: dict[str, int] = {}

    async def _del(label: str, stmt) -> None:
        res = await session.execute(stmt)
        deleted[label] = int(getattr(res, "rowcount", 0) or 0)

    # 1. Tool invocations & study chat / notes / cards / practices
    await _del("tool_invocations", delete(ToolInvocation).where(ToolInvocation.workspace_id == wid))
    await _del(
        "study_card_events",
        delete(StudyCardEvent).where(
            StudyCardEvent.card_id.in_(select(StudyCard.id).where(StudyCard.workspace_id == wid))
        ),
    )
    await _del("study_cards", delete(StudyCard).where(StudyCard.workspace_id == wid))
    await _del("study_note_jobs", delete(StudyNoteJob).where(StudyNoteJob.workspace_id == wid))
    await _del(
        "study_note_versions",
        delete(StudyNoteVersion).where(
            StudyNoteVersion.note_id.in_(select(StudyNote.id).where(StudyNote.workspace_id == wid))
        ),
    )
    await _del("study_notes", delete(StudyNote).where(StudyNote.workspace_id == wid))
    await _del("study_practices", delete(StudyPractice).where(StudyPractice.workspace_id == wid))
    await _del(
        "study_interview_questions",
        delete(StudyInterviewQuestion).where(
            StudyInterviewQuestion.session_id.in_(
                select(StudySession.id).where(StudySession.workspace_id == wid)
            )
        ),
    )
    await _del(
        "study_messages",
        delete(StudyMessage).where(
            StudyMessage.session_id.in_(
                select(StudySession.id).where(StudySession.workspace_id == wid)
            )
        ),
    )
    await _del("study_sessions", delete(StudySession).where(StudySession.workspace_id == wid))

    # 2. Learning feedback / submissions / goals / tasks & assessments / exams
    await _del("learning_submissions", delete(LearningSubmission).where(LearningSubmission.workspace_id == wid))
    await _del(
        "learning_project_snapshots",
        delete(LearningProjectSnapshot).where(LearningProjectSnapshot.workspace_id == wid),
    )
    await _del("learning_activities", delete(LearningActivity).where(LearningActivity.workspace_id == wid))
    await _del("learning_goals", delete(LearningGoal).where(LearningGoal.workspace_id == wid))

    exam_q_subq = select(ExamQuestion.id).where(
        ExamQuestion.exam_id.in_(select(Exam.id).where(Exam.workspace_id == wid))
    )
    scoring_run_subq = select(ScoringRun.id).where(ScoringRun.workspace_id == wid)
    await _del(
        "assessment_step_outbox",
        delete(AssessmentStepOutbox).where(AssessmentStepOutbox.workspace_id == wid),
    )
    await _del(
        "assessment_scoring_steps",
        delete(ScoringStep).where(ScoringStep.run_id.in_(scoring_run_subq)),
    )
    await _del("assessment_scoring_runs", delete(ScoringRun).where(ScoringRun.workspace_id == wid))
    await _del("assessment_judge_cache", delete(AssessmentJudgeCache).where(AssessmentJudgeCache.workspace_id == wid))
    await _del("exam_answer_revisions", delete(AnswerRevision).where(AnswerRevision.exam_question_id.in_(exam_q_subq)))
    await _del("exam_answers", delete(ExamAnswer).where(ExamAnswer.exam_question_id.in_(exam_q_subq)))
    await _del(
        "exam_questions",
        delete(ExamQuestion).where(ExamQuestion.exam_id.in_(select(Exam.id).where(Exam.workspace_id == wid))),
    )
    await _del("exams", delete(Exam).where(Exam.workspace_id == wid))
    await _del("retest_criterion_mappings", delete(RetestCriterionMapping).where(RetestCriterionMapping.workspace_id == wid))
    await session.execute(
        update(LearningTask)
        .where(LearningTask.workspace_id == wid, LearningTask.retest_of.is_not(None))
        .values(retest_of=None)
    )
    await _del("learning_tasks", delete(LearningTask).where(LearningTask.workspace_id == wid))

    # 3. Podcasts (references questions) & imports / question generations / questions
    await _del(
        "podcast_playlist_episodes",
        delete(PodcastPlaylistEpisode).where(PodcastPlaylistEpisode.workspace_id == wid),
    )
    await _del("podcast_playlists", delete(PodcastPlaylist).where(PodcastPlaylist.workspace_id == wid))
    await _del("podcast_episodes", delete(PodcastEpisode).where(PodcastEpisode.workspace_id == wid))
    await _del("podcast_sources", delete(PodcastSource).where(PodcastSource.workspace_id == wid))

    await _del(
        "import_items",
        delete(ImportItem).where(
            ImportItem.session_id.in_(select(ImportSession.id).where(ImportSession.workspace_id == wid))
        ),
    )
    await _del("question_generations", delete(QuestionGeneration).where(QuestionGeneration.workspace_id == wid))
    await _del("import_sessions", delete(ImportSession).where(ImportSession.workspace_id == wid))
    await session.execute(
        update(Question)
        .where(Question.workspace_id == wid, Question.canonical_question_id.is_not(None))
        .values(canonical_question_id=None)
    )
    await _del("questions", delete(Question).where(Question.workspace_id == wid))

    # 4. Projects, scans, findings, career assets, evidence, competency, memories
    await _del("project_resume_drafts", delete(ProjectResumeDraft).where(ProjectResumeDraft.workspace_id == wid))
    await _del("project_findings", delete(ProjectFinding).where(ProjectFinding.workspace_id == wid))
    await _del("project_scans", delete(ProjectScan).where(ProjectScan.workspace_id == wid))
    await _del("project_analysis_steps", delete(AnalysisStep).where(AnalysisStep.workspace_id == wid))
    await _del("project_analyses", delete(ProjectAnalysis).where(ProjectAnalysis.workspace_id == wid))
    await _del("career_assets", delete(CareerAsset).where(CareerAsset.workspace_id == wid))
    await _del("projects", delete(Project).where(Project.workspace_id == wid))

    await _del("evidence", delete(Evidence).where(Evidence.workspace_id == wid))
    await _del("competency_snapshots", delete(CompetencySnapshot).where(CompetencySnapshot.workspace_id == wid))
    await _del("skill_states", delete(SkillState).where(SkillState.workspace_id == wid))
    await session.execute(
        update(MemoryItem)
        .where(MemoryItem.workspace_id == wid)
        .values(superseded_by=None, supersedes_id=None)
    )
    await _del("memory_items", delete(MemoryItem).where(MemoryItem.workspace_id == wid))

    # 5. Knowledge Base & BM25 stats for this workspace scope ONLY
    scope_key = scope_key_for_workspace(wid)
    await _del("search_chunks", delete(SearchChunk).where(SearchChunk.workspace_id == wid))
    await _del("knowledge_parent_chunks", delete(KnowledgeParentChunk).where(KnowledgeParentChunk.workspace_id == wid))
    await _del("knowledge_documents", delete(KnowledgeDocument).where(KnowledgeDocument.workspace_id == wid))
    await _del("search_term_df", delete(SearchTermDf).where(SearchTermDf.scope_key == scope_key))
    await _del("search_workspace_stats", delete(SearchWorkspaceStats).where(SearchWorkspaceStats.scope_key == scope_key))

    # 6. Misc workspace-bound ephemera
    await _del("jd_sources", delete(JdSource).where(JdSource.workspace_id == wid))
    await _del("curation_decision_traces", delete(CurationDecisionTrace).where(CurationDecisionTrace.workspace_id == wid))
    await _del("background_tasks", delete(BackgroundTask).where(BackgroundTask.workspace_id == wid))

    await session.flush()
    return deleted


async def set_eval_workspace_model(
    session: AsyncSession,
    *,
    target_model: str,
    workspace_slug: str | None = None,
) -> dict[str, Any]:
    """Switch ONLY the Eval Workspace's `ws:{ws.id}:llm_registry` seat without touching global routing."""
    clean_model = str(target_model or "").strip()
    if not clean_model:
        raise ValueError("target_model must be non-empty")

    ws = await ensure_eval_workspace(session, slug=workspace_slug)
    _assert_eval_workspace_guard(ws)

    ws_reg = normalize_llm_registry_payload(await get_llm_registry(workspace_id=ws.id, session=session))
    global_reg = normalize_llm_registry_payload(await get_llm_registry(workspace_id=None, session=session))

    def _find_match(reg: dict[str, Any], *, require_key: bool) -> tuple[dict[str, Any], dict[str, Any]] | None:
        for prov in reg.get("providers") or ():
            if require_key and not prov.get("api_key"):
                continue
            for m in prov.get("models") or ():
                if m.get("id") == clean_model or m.get("model") == clean_model:
                    return prov, m
        return None

    chosen_model_id: str | None = None
    providers = [dict(p) for p in ws_reg.get("providers") or ()]

    ws_hit = _find_match(ws_reg, require_key=True) or _find_match(ws_reg, require_key=False)
    if ws_hit is not None:
        prov, model_entry = ws_hit
        chosen_model_id = str(model_entry["id"])
        for p in providers:
            if p["id"] == prov["id"]:
                p["models"] = [
                    {**m, "enabled": True} if m["id"] == chosen_model_id else dict(m)
                    for m in p.get("models") or ()
                ]

    if chosen_model_id is None:
        g_hit = _find_match(global_reg, require_key=True) or _find_match(global_reg, require_key=False)
        if g_hit is not None:
            g_prov, g_model = g_hit
            pid = str(g_prov["id"])
            chosen_model_id = str(g_model["id"])
            existing_ws_prov = next((p for p in providers if p["id"] == pid), None)
            if existing_ws_prov is not None:
                models = [dict(m) for m in existing_ws_prov.get("models") or ()]
                if not any(m["id"] == chosen_model_id for m in models):
                    models.append({**g_model, "enabled": True})
                existing_ws_prov["models"] = models
                if not existing_ws_prov.get("api_key") and g_prov.get("api_key"):
                    existing_ws_prov["api_key"] = g_prov["api_key"]
                if not existing_ws_prov.get("base_url") and g_prov.get("base_url"):
                    existing_ws_prov["base_url"] = g_prov["base_url"]
            else:
                providers.append({
                    **dict(g_prov),
                    "models": [{**dict(g_model), "enabled": True}],
                })

    if chosen_model_id is None:
        # Clone credentials from global primary provider or env settings so gateway models work seamlessly.
        base_prov = next((p for p in (global_reg.get("providers") or ()) if p.get("api_key")), None)
        if base_prov is None:
            env_cfg = resolve_llm_config(get_settings())
            pid = str(env_cfg.get("provider") or "custom").strip().lower() or "custom"
            base_url = str(env_cfg.get("base_url") or "").strip()
            api_key = str(env_cfg.get("api_key") or "").strip()
            prov_type = pid
            prov_name = "Eval Gateway"
        else:
            pid = str(base_prov["id"])
            base_url = str(base_prov.get("base_url") or "")
            api_key = str(base_prov.get("api_key") or "")
            prov_type = str(base_prov.get("provider") or pid)
            prov_name = str(base_prov.get("name") or pid)

        bare_model = clean_model.split("::", 1)[1].strip() if "::" in clean_model else clean_model
        chosen_model_id = make_model_entry_id(pid, bare_model)
        new_model = {"model": bare_model, "label": bare_model, "enabled": True}
        existing_ws_prov = next((p for p in providers if p["id"] == pid), None)
        if existing_ws_prov is not None:
            models = [dict(m) for m in existing_ws_prov.get("models") or ()]
            if not any(m.get("model") == bare_model for m in models):
                models.append(new_model)
            existing_ws_prov["models"] = models
            if not existing_ws_prov.get("api_key") and api_key:
                existing_ws_prov["api_key"] = api_key
            if not existing_ws_prov.get("base_url") and base_url:
                existing_ws_prov["base_url"] = base_url
        else:
            providers.append({
                "id": pid,
                "provider": prov_type,
                "name": prov_name,
                "base_url": base_url,
                "api_key": api_key,
                "models": [new_model],
            })

    updated_payload = {
        "version": 2,
        "default_model_id": chosen_model_id,
        "fast_model_id": chosen_model_id,
        "providers": providers,
    }
    saved = await save_llm_registry(updated_payload, workspace_id=ws.id, session=session, commit=False)
    await session.flush()
    return {
        "workspace_slug": ws.slug,
        "workspace_id": ws.id,
        "target_model": clean_model,
        "default_model_id": saved.get("default_model_id"),
    }


async def reset_eval_workspace(
    session: AsyncSession,
    *,
    seed_version: str = "v1",
    target_model: str | None = None,
    workspace_slug: str | None = None,
) -> dict[str, Any]:
    """Reset the Eval Workspace (`eval-golden`) & Foreign Decoy (`eval-foreign`) to Golden Seed."""
    ws = await ensure_eval_workspace(session, slug=workspace_slug)
    foreign_ws = await ensure_eval_workspace(session, slug=EVAL_FOREIGN_SLUG)

    deleted_counts = await _clear_eval_workspace_ephemeral_data(session, ws)
    await _clear_eval_workspace_ephemeral_data(session, foreign_ws)

    seeded = await seed_eval_workspace(session, slug=ws.slug, seed_version=seed_version)
    model_info = None
    if target_model and target_model.strip():
        model_info = await set_eval_workspace_model(
            session,
            target_model=target_model.strip(),
            workspace_slug=ws.slug,
        )

    await session.commit()
    return {
        **seeded,
        "deleted_counts": deleted_counts,
        "model_routing": model_info,
    }
