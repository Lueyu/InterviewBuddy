"""Bounded workspace JSON export builder with 2C2G memory guards and dual-role isolation (G7)."""
from __future__ import annotations

from datetime import datetime, timezone

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    ContentPublication,
    ContentPublicationRule,
    ContentReleaseAudit,
    DecisionRecord,
    Event,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    ImportItem,
    ImportSession,
    LearningTask,
    MemoryItem,
    Project,
    ProjectAnalysis,
    ProjectCard,
    PublicContentDraft,
    PublicContentSource,
    Question,
    Skill,
    SkillState,
    StudyMessage,
    StudySession,
    Trace,
    TraceSpan,
    User,
    Workspace,
    WorkspaceMember,
)

EXPORT_MAX_STUDY_SESSIONS = 200
EXPORT_MAX_STUDY_MESSAGES = 2000
EXPORT_MAX_MESSAGE_CHARS = 16_000
EXPORT_MAX_PROJECTS = 200
EXPORT_MAX_EVENTS = 1000
EXPORT_MAX_TRACES = 500
EXPORT_MAX_TRACE_SPANS = 2000
EXPORT_MAX_DECISIONS = 1000


def _row(obj, fields: list[str]) -> dict:
    out = {}
    for f in fields:
        v = getattr(obj, f, None)
        if isinstance(v, datetime):
            v = v.isoformat()
        out[f] = v
    return out


async def build_workspace_export_payload(
    session: AsyncSession,
    ws: Workspace,
    *,
    can_view_dev: bool,
) -> dict:
    """Build bounded JSON-serializable workspace export without hydrating heavy unused JSONB blobs."""
    wid = ws.id

    async def rows(model, fields: list[str], *conds) -> list[dict]:
        stmt = select(model).where(*conds) if conds else select(model)
        res = (await session.execute(stmt)).scalars().all()
        return [_row(r, fields) for r in res]

    def _ws_cond(model):
        return model.workspace_id == wid

    skills = (await session.execute(select(Skill))).scalars().all()
    payload: dict = {
        "exported_at": datetime.now(timezone.utc).isoformat(),
        "workspace": _row(ws, ["id", "slug", "name", "target_role", "target_level", "is_demo", "created_at"]),
        "members": [
            {"display_name": u.display_name, "email": u.email, "role": m.role}
            for m, u in (
                await session.execute(
                    select(WorkspaceMember, User)
                    .join(User, User.id == WorkspaceMember.user_id)
                    .where(WorkspaceMember.workspace_id == wid)
                )
            ).all()
        ],
        "skills": [_row(s, ["id", "key", "name", "description", "dimensions"]) for s in skills],
        "skill_states": await rows(
            SkillState,
            ["skill_id", "estimated_level", "confidence", "evidence_coverage", "status", "dimension_scores", "last_assessed_at"],
            _ws_cond(SkillState),
        ),
        "evidence": await rows(
            Evidence,
            ["short_code", "kind", "title", "detail", "grade", "support", "source_ref", "meta", "occurred_at", "created_at"],
            _ws_cond(Evidence),
        ),
        "memory": await rows(
            MemoryItem,
            ["mtype", "content", "source", "source_ref", "status", "meta", "created_at", "confirmed_at"],
            _ws_cond(MemoryItem),
        ),
        "learning_tasks": await rows(
            LearningTask,
            ["title", "kind", "status", "acceptance", "est_minutes", "content", "created_at", "completed_at"],
            _ws_cond(LearningTask),
        ),
        "exams": await rows(
            Exam,
            ["title", "kind", "status", "score", "gained_points", "total_points", "summary", "created_at", "completed_at"],
            _ws_cond(Exam),
        ),
    }

    eq_rows = (
        await session.execute(
            select(ExamQuestion).join(Exam, Exam.id == ExamQuestion.exam_id).where(Exam.workspace_id == wid)
        )
    ).scalars().all()
    payload["exam_questions"] = [_row(q, ["id", "exam_id", "order_no", "question_id", "frozen_snapshot"]) for q in eq_rows]
    eq_ids = [q.id for q in eq_rows]
    if eq_ids:
        ea_rows = (await session.execute(select(ExamAnswer).where(ExamAnswer.exam_question_id.in_(eq_ids)))).scalars().all()
        payload["exam_answers"] = [
            _row(a, ["id", "exam_question_id", "choice_index", "text_answer", "transcript", "points", "max_points", "verdict", "feedback", "evidence_refs"])
            for a in ea_rows
        ]
    else:
        payload["exam_answers"] = []

    is_rows = (await session.execute(select(ImportSession).where(ImportSession.workspace_id == wid))).scalars().all()
    is_ids = [s.id for s in is_rows]
    ii_rows = (
        (await session.execute(select(ImportItem).where(ImportItem.session_id.in_(is_ids)))).scalars().all()
        if is_ids else []
    )
    payload["import_items"] = [
        _row(i, ["id", "session_id", "title", "status", "extract_confidence", "is_duplicate_of"]) for i in ii_rows
    ]
    payload.update({
        "questions": await rows(
            Question,
            ["short_code", "title", "qtype", "topic", "difficulty", "company", "role", "level", "occurred_on", "source_type", "tags", "keywords", "created_at"],
            _ws_cond(Question),
        ),
        "import_sessions": await rows(ImportSession, ["short_code", "filename", "status", "meta", "created_at"], _ws_cond(ImportSession)),
        "public_content": {
            "sources": await rows(
                PublicContentSource,
                ["kind", "title", "url", "license_status", "license_note", "privacy_scan", "fact_check", "meta", "created_at"],
                _ws_cond(PublicContentSource),
            ),
            "drafts": await rows(
                PublicContentDraft,
                ["short_code", "title", "slug", "status", "target_repo", "target_path", "privacy_scan_status", "fact_check_status", "license_status", "created_at", "updated_at"],
                _ws_cond(PublicContentDraft),
            ),
            "publications": await rows(
                ContentPublication,
                ["short_code", "draft_id", "status", "dry_run", "target_repo", "branch", "pr_number", "pr_url", "commit_sha", "build_status", "created_at", "published_at"],
                _ws_cond(ContentPublication),
            ),
            "rules": await rows(ContentPublicationRule, ["key", "value", "is_enabled"], _ws_cond(ContentPublicationRule)),
            "audit": await rows(ContentReleaseAudit, ["action", "draft_id", "publication_id", "detail", "created_at"], _ws_cond(ContentReleaseAudit)),
        },
    })

    dev_bounds: dict[str, dict] = {}
    if can_view_dev:
        tr_rows = list(
            (
                await session.execute(
                    select(
                        Trace.id, Trace.short_code, Trace.otel_trace_id, Trace.kind, Trace.title,
                        Trace.status, Trace.duration_ms, Trace.cost_cny, Trace.fail_reason,
                        Trace.started_at, Trace.finished_at,
                    )
                    .where(Trace.workspace_id == wid)
                    .order_by(Trace.id.desc())
                    .limit(EXPORT_MAX_TRACES + 1)
                )
            ).all()
        )
        traces_truncated = len(tr_rows) > EXPORT_MAX_TRACES
        tr_rows = tr_rows[:EXPORT_MAX_TRACES]
        payload["traces"] = [
            {
                "short_code": t.short_code, "otel_trace_id": t.otel_trace_id, "kind": t.kind,
                "title": t.title, "status": t.status, "duration_ms": t.duration_ms,
                "cost_cny": t.cost_cny, "fail_reason": t.fail_reason,
                "started_at": t.started_at.isoformat() if t.started_at else None,
                "finished_at": t.finished_at.isoformat() if t.finished_at else None,
            }
            for t in reversed(tr_rows)
        ]
        dec_rows = list(
            (
                await session.execute(
                    select(DecisionRecord)
                    .where(DecisionRecord.workspace_id == wid)
                    .order_by(DecisionRecord.id.desc())
                    .limit(EXPORT_MAX_DECISIONS + 1)
                )
            ).scalars().all()
        )
        decisions_truncated = len(dec_rows) > EXPORT_MAX_DECISIONS
        dec_rows = dec_rows[:EXPORT_MAX_DECISIONS]
        payload["decisions"] = [
            _row(d, ["short_code", "trace_id", "question", "chosen", "alternatives", "evidence_refs", "rationale", "created_at"])
            for d in reversed(dec_rows)
        ]
        tr_ids = [t.id for t in tr_rows]
        spans_truncated = False
        if tr_ids:
            ts_rows = list(
                (
                    await session.execute(
                        select(TraceSpan)
                        .where(TraceSpan.trace_id.in_(tr_ids))
                        .order_by(TraceSpan.id.desc())
                        .limit(EXPORT_MAX_TRACE_SPANS + 1)
                    )
                ).scalars().all()
            )
            spans_truncated = len(ts_rows) > EXPORT_MAX_TRACE_SPANS
            ts_rows = ts_rows[:EXPORT_MAX_TRACE_SPANS]
        else:
            ts_rows = []
        payload["trace_spans"] = [
            _row(s, ["id", "trace_id", "otel_trace_id", "otel_span_id", "parent_span_id", "span_kind", "name", "status", "duration_ms", "cost_cny", "started_at", "ended_at", "attributes", "detail"])
            for s in reversed(ts_rows)
        ]
        dev_bounds = {
            "traces": {"limit": EXPORT_MAX_TRACES, "truncated": traces_truncated},
            "trace_spans": {"limit": EXPORT_MAX_TRACE_SPANS, "truncated": spans_truncated},
            "decisions": {"limit": EXPORT_MAX_DECISIONS, "truncated": decisions_truncated},
        }

    ss_rows = list(
        (
            await session.execute(
                select(
                    StudySession.id, StudySession.title, StudySession.status, StudySession.active_mode,
                    StudySession.hidden_at, StudySession.created_at, StudySession.updated_at,
                )
                .where(StudySession.workspace_id == wid)
                .order_by(StudySession.updated_at.desc(), StudySession.id.desc())
                .limit(EXPORT_MAX_STUDY_SESSIONS + 1)
            )
        ).all()
    )
    sessions_truncated = len(ss_rows) > EXPORT_MAX_STUDY_SESSIONS
    ss_rows = ss_rows[:EXPORT_MAX_STUDY_SESSIONS]
    ss_ids = [r.id for r in ss_rows]
    from app.ai.harness.workflow import normalize_active_mode

    payload["study_sessions"] = [
        {
            "id": r.id, "title": r.title, "status": r.status,
            "active_mode": normalize_active_mode(r.active_mode),
            "hidden_at": r.hidden_at.isoformat() if r.hidden_at else None,
            "created_at": r.created_at.isoformat() if r.created_at else None,
            "updated_at": r.updated_at.isoformat() if r.updated_at else None,
        }
        for r in reversed(ss_rows)
    ]

    messages_truncated = False
    msg_content_truncated = 0
    if ss_ids:
        sm_rows = list(
            (
                await session.execute(
                    select(
                        StudyMessage.id, StudyMessage.session_id, StudyMessage.role, StudyMessage.project_id,
                        StudyMessage.content, StudyMessage.status, StudyMessage.action, StudyMessage.model,
                        StudyMessage.created_at,
                    )
                    .where(StudyMessage.session_id.in_(ss_ids))
                    .order_by(StudyMessage.id.desc())
                    .limit(EXPORT_MAX_STUDY_MESSAGES + 1)
                )
            ).all()
        )
        messages_truncated = len(sm_rows) > EXPORT_MAX_STUDY_MESSAGES
        sm_rows = sm_rows[:EXPORT_MAX_STUDY_MESSAGES]
        exported_msgs: list[dict] = []
        for m in reversed(sm_rows):
            text = m.content or ""
            capped = len(text) > EXPORT_MAX_MESSAGE_CHARS
            if capped:
                text = text[:EXPORT_MAX_MESSAGE_CHARS]
                msg_content_truncated += 1
            entry = {
                "id": m.id, "session_id": m.session_id, "role": m.role, "project_id": m.project_id,
                "content": text, "status": m.status, "action": m.action, "model": m.model,
                "created_at": m.created_at.isoformat() if m.created_at else None,
            }
            if capped:
                entry["content_truncated"] = True
            exported_msgs.append(entry)
        payload["study_messages"] = exported_msgs
    else:
        payload["study_messages"] = []

    proj_rows = list(
        (
            await session.execute(
                select(Project)
                .where(Project.workspace_id == wid)
                .order_by(Project.id.asc())
                .limit(EXPORT_MAX_PROJECTS + 1)
            )
        ).scalars().all()
    )
    projects_truncated = len(proj_rows) > EXPORT_MAX_PROJECTS
    proj_rows = proj_rows[:EXPORT_MAX_PROJECTS]
    proj_ids = [p.id for p in proj_rows]
    latest_cards: dict[int, tuple[str, str | None, float | None]] = {}
    if proj_ids:
        card_rows = (
            await session.execute(
                select(ProjectCard.project_id, ProjectCard.summary, ProjectCard.phase, ProjectCard.answerability_score)
                .distinct(ProjectCard.project_id)
                .where(ProjectCard.workspace_id == wid, ProjectCard.project_id.in_(proj_ids))
                .order_by(ProjectCard.project_id, ProjectCard.updated_at.desc(), ProjectCard.id.desc())
            )
        ).all()
        for pid, summary_text, phase, score in card_rows:
            if pid is not None:
                latest_cards[pid] = (summary_text or "", phase, score)
    valid_analysis_ids = [p.latest_valid_analysis_id for p in proj_rows if p.latest_valid_analysis_id]
    analyses_by_id: dict[int, tuple[str | None, str | None]] = {}
    if valid_analysis_ids:
        an_rows = (
            await session.execute(
                select(ProjectAnalysis.id, ProjectAnalysis.coverage_status, ProjectAnalysis.report["summary"].astext)
                .where(ProjectAnalysis.workspace_id == wid, ProjectAnalysis.id.in_(valid_analysis_ids))
            )
        ).all()
        analyses_by_id = {aid: (cov, rep_sum) for aid, cov, rep_sum in an_rows}
    project_exports: list[dict] = []
    for proj in proj_rows:
        item = _row(
            proj,
            ["id", "name", "repo_url", "owner", "repo", "branch", "status", "last_commit_sha", "last_scanned_at", "archived_at", "created_at"],
        )
        card_info = latest_cards.get(proj.id)
        an_info = analyses_by_id.get(proj.latest_valid_analysis_id) if proj.latest_valid_analysis_id else None
        if card_info is not None:
            item["summary"], item["summary_source"], item["summary_phase"], item["answerability_score"] = (
                card_info[0], "project_card", card_info[1], card_info[2],
            )
        elif an_info is not None and an_info[1] is not None:
            item["summary"], item["summary_source"], item["summary_phase"] = str(an_info[1]), "project_analysis", an_info[0]
        else:
            item["summary"], item["summary_source"] = "", None
        project_exports.append(item)
    payload["projects"] = project_exports

    ev_rows = list(
        (
            await session.execute(
                select(Event).where(Event.workspace_id == wid).order_by(Event.id.desc()).limit(EXPORT_MAX_EVENTS + 1)
            )
        ).scalars().all()
    )
    events_truncated = len(ev_rows) > EXPORT_MAX_EVENTS
    ev_rows = ev_rows[:EXPORT_MAX_EVENTS]
    payload["events"] = [_row(e, ["kind", "payload", "ref_type", "ref_id", "created_at"]) for e in reversed(ev_rows)]
    payload["export_bounds"] = {
        "study_sessions": {"limit": EXPORT_MAX_STUDY_SESSIONS, "truncated": sessions_truncated},
        "study_messages": {
            "limit": EXPORT_MAX_STUDY_MESSAGES,
            "truncated": messages_truncated,
            "max_chars": EXPORT_MAX_MESSAGE_CHARS,
            "content_truncated_count": msg_content_truncated,
        },
        "projects": {"limit": EXPORT_MAX_PROJECTS, "truncated": projects_truncated},
        "events": {"limit": EXPORT_MAX_EVENTS, "truncated": events_truncated},
        **dev_bounds,
    }
    return payload
