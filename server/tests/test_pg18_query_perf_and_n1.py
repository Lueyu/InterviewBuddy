"""PG18 composite/partial index parity, planner usage, and anti-N+1 CI regression tests."""
from __future__ import annotations

import hashlib
import json
from datetime import date, datetime, timedelta, timezone
from types import SimpleNamespace
from typing import Any
from urllib.parse import urlparse, urlunparse
from uuid import uuid4

import asyncpg
import pytest
from conftest import TEST_DATABASE_URL
from sqlalchemy import event, select
from sqlalchemy.ext.asyncio import create_async_engine
from sqlalchemy.pool import NullPool

import migrate as migrate_mod
from app.ai.telemetry.analytics.aggregations import build_diagnostics_analytics
from app.ai.telemetry.analytics.exporters import export_diagnostics_bundle
from app.ai.telemetry.analytics.queries import get_diagnostic_detail, list_diagnostics
from app.domains.authoring import plugin as authoring_plugin
from app.domains.learning.feedback.activity import assert_goal_sources
from app.domains.learning.memory import _propose_teaching_change
from app.domains.learning.planner import plan_tasks_for_exam
from app.domains.study.chat.turn_memory import _load_project_dossier_summary
from app.models import (
    AuthoredDocument,
    Base,
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    LearningActivity,
    LearningGoal,
    LearningSubmission,
    LearningTask,
    MemoryItem,
    Project,
    ProjectAnalysis,
    ProjectFinding,
    ProjectScan,
    Question,
    ScoringRun,
    ScoringStep,
    Skill,
    SystemDiagnostic,
)
from app.platform.workspace.authored_store import get_authored_store

EXPECTED_PG18_INDEXES: frozenset[str] = frozenset(
    {
        "ix_questions_ws_id",
        "ix_questions_ws_skill_id",
        "ix_questions_ws_topic_id",
        "ix_exams_ws_status_completed",
        "ix_exams_ws_retest_task",
        "ix_exam_questions_exam_order",
        "ix_exam_questions_question_id",
        "ix_exam_answers_exam_question_id",
        "ix_learning_tasks_ws_status_round_id",
        "ix_learning_tasks_ws_source_exam",
        "ix_learning_tasks_retest_of_due",
        "ix_evidence_ws_skill_created",
        "ix_events_ws_kind_created",
        "ix_memory_items_ws_status_updated",
        "ix_message_feedback_ws_session",
        "ix_assessment_scoring_runs_active",
        "ix_assessment_scoring_steps_queue",
        "ix_project_analyses_active",
        "ix_project_analyses_ws_project_id",
        "ix_project_analysis_steps_queue",
        "ix_project_analysis_steps_ws_active_lease",
        "ix_project_findings_ws_project_id",
        "ix_sys_diag_eval_cat_err_created",
    }
)


def _derive_db_dsns(temp_db: str) -> tuple[str, str, str]:
    parsed = urlparse(TEST_DATABASE_URL.replace("+asyncpg", ""))
    admin_dsn = urlunparse(parsed._replace(path="/postgres"))
    temp_dsn = urlunparse(parsed._replace(path=f"/{temp_db}"))
    temp_sa_url = temp_dsn.replace("postgresql://", "postgresql+asyncpg://", 1)
    return admin_dsn, temp_dsn, temp_sa_url


def _collect_plan_scans(plan_json: list[dict[str, Any]]) -> list[tuple[str, str | None, str | None]]:
    out: list[tuple[str, str | None, str | None]] = []

    def walk(node: dict[str, Any]) -> None:
        ntype = str(node.get("Node Type") or "")
        if "Scan" in ntype:
            out.append((ntype, node.get("Relation Name"), node.get("Index Name")))
        for child in node.get("Plans") or []:
            walk(child)

    walk(plan_json[0]["Plan"])
    return out


@pytest.mark.asyncio
async def test_pg18_composite_indexes_fresh_bootstrap_and_ecs_upgrade_idempotent():
    """Verify all 23 composite/partial indexes exist on fresh DB, live ECS upgrade, and idempotent re-run."""
    metadata_index_names = {idx.name for tbl in Base.metadata.tables.values() for idx in tbl.indexes}
    missing_from_models = EXPECTED_PG18_INDEXES - metadata_index_names
    assert not missing_from_models, f"Indexes missing from SQLAlchemy models: {sorted(missing_from_models)}"

    temp_db = f"ib_pg18_idx_{uuid4().hex[:10]}_test"
    admin_dsn, temp_dsn, temp_sa_url = _derive_db_dsns(temp_db)
    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_db}"')
    finally:
        await admin_conn.close()

    try:
        # 1. Fresh DB path: bootstrap create_all + migrate.py
        engine = create_async_engine(temp_sa_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        finally:
            await engine.dispose()

        s_fresh = await migrate_mod.apply_migrations(temp_dsn, lock_key=2026122001)
        assert "20261220_pg18_hot_query_composite_indexes.sql" in s_fresh.applied

        conn = await asyncpg.connect(temp_dsn)
        try:
            present = {
                r["indexname"]
                for r in await conn.fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            }
            assert EXPECTED_PG18_INDEXES.issubset(present), (
                f"Fresh DB missing indexes: {sorted(EXPECTED_PG18_INDEXES - present)}"
            )

            # 2. Live ECS upgrade simulation: drop the 23 new indexes and remove migration receipt
            drop_list = ", ".join(sorted(EXPECTED_PG18_INDEXES))
            await conn.execute(f"DROP INDEX IF EXISTS {drop_list}")
            await conn.execute(
                "DELETE FROM schema_migrations WHERE filename = '20261220_pg18_hot_query_composite_indexes.sql'"
            )
            after_drop = {
                r["indexname"]
                for r in await conn.fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            }
            assert not (EXPECTED_PG18_INDEXES & after_drop)
        finally:
            await conn.close()

        # Apply upgrade migration onto existing schema (zero destructive DDL)
        s_upgrade = await migrate_mod.apply_migrations(temp_dsn, lock_key=2026122001)
        assert s_upgrade.applied == ("20261220_pg18_hot_query_composite_indexes.sql",)

        # 3. Idempotent re-run: bootstrap + migrate again must be a clean no-op
        engine2 = create_async_engine(temp_sa_url, poolclass=NullPool)
        try:
            async with engine2.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        finally:
            await engine2.dispose()

        s_rerun = await migrate_mod.apply_migrations(temp_dsn, lock_key=2026122001)
        assert s_rerun.executed_count == 0
        assert "20261220_pg18_hot_query_composite_indexes.sql" in s_rerun.skipped

        conn = await asyncpg.connect(temp_dsn)
        try:
            final_present = {
                r["indexname"]
                for r in await conn.fetch("SELECT indexname FROM pg_indexes WHERE schemaname = 'public'")
            }
            assert EXPECTED_PG18_INDEXES.issubset(final_present)
        finally:
            await conn.close()
    finally:
        admin_conn = await asyncpg.connect(admin_dsn)
        try:
            await admin_conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                temp_db,
            )
            await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_db}"')
        finally:
            await admin_conn.close()


@pytest.mark.asyncio
async def test_pg18_planner_uses_composite_and_partial_indexes_on_seeded_hot_tables():
    """Real PG18 cost-based EXPLAIN (default planner settings) selects new indexes on multi-tenant data."""
    temp_db = f"ib_pg18_plan_{uuid4().hex[:10]}_test"
    admin_dsn, temp_dsn, temp_sa_url = _derive_db_dsns(temp_db)
    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_db}"')
    finally:
        await admin_conn.close()

    try:
        engine = create_async_engine(temp_sa_url, poolclass=NullPool)
        try:
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
        finally:
            await engine.dispose()
        await migrate_mod.apply_migrations(temp_dsn, lock_key=2026122002)

        conn = await asyncpg.connect(temp_dsn)
        try:
            now = datetime.now(timezone.utc)
            await conn.copy_records_to_table(
                "skills",
                records=[(i, f"sk-{i}", f"Skill {i}") for i in range(1, 9)],
                columns=["id", "key", "name"],
            )
            await conn.copy_records_to_table(
                "workspaces",
                records=[(i, f"ws-{i}", f"WS {i}", "AI Agent", "senior", False, False) for i in range(1, 21)],
                columns=["id", "slug", "name", "target_role", "target_level", "is_demo", "is_eval"],
            )
            topics = ["rag", "harness", "memory", "eval", "prompt", "tool_use"]
            await conn.copy_records_to_table(
                "questions",
                records=[
                    (i, f"Q-{i:05d}", ((i - 1) % 20) + 1, f"Question {i}", "open", topics[i % 6], (i % 8) + 1, 3, "USER_PRIVATE", False, now)
                    for i in range(1, 1501)
                ],
                columns=["id", "short_code", "workspace_id", "title", "qtype", "topic", "skill_id", "difficulty", "source_type", "is_demo", "created_at"],
            )
            await conn.copy_records_to_table(
                "exams",
                records=[
                    (i, ((i - 1) % 20) + 1, f"Exam {i}", "diagnosis", "COMPLETED" if i > 10 else "SCORING", 30, 80.0, 25.0, 20.0, 1, i, now - timedelta(days=i % 60), now - timedelta(days=i % 60))
                    for i in range(1, 401)
                ],
                columns=["id", "workspace_id", "title", "kind", "status", "duration_minutes", "score", "total_points", "gained_points", "scoring_generation", "active_scoring_run_id", "created_at", "completed_at"],
            )
            eq_rows, ea_rows, run_rows, step_rows, ev_rows = [], [], [], [], []
            seq = 0
            for eid in range(1, 401):
                ws_id = ((eid - 1) % 20) + 1
                run_rows.append((eid, eid, ws_id, 1, "OFFICIAL", "RUNNING" if eid <= 10 else "COMPLETED", "judge-v2", "fp", f"ih-{eid}", "{}", now, now))
                for order_no in range(1, 6):
                    seq += 1
                    eq_rows.append((seq, eid, ((seq - 1) % 1500) + 1, order_no))
                    ea_rows.append((seq, seq, "ans", 4.0, 5.0, "CORRECT", "judge-v2", 1, now))
                    st = "RUNNING" if (eid <= 5 and order_no == 1) else ("QUEUED" if eid <= 10 else "SUCCEEDED")
                    lo = "w1" if st == "RUNNING" else None
                    le = now + timedelta(seconds=60) if st == "RUNNING" else None
                    step_rows.append((seq, eid, seq, order_no, st, f"sh-{seq}", "{}", "[]", 1, 0, 0, lo, le, 1, now, now))
                    ev_rows.append((seq, f"EV-{seq:05d}", ws_id, (order_no % 8) + 1, "EXAM_ANSWER", f"Ev {seq}", "HIGH", 0.5, now, now))
            await conn.copy_records_to_table("exam_questions", records=eq_rows, columns=["id", "exam_id", "question_id", "order_no"])
            await conn.copy_records_to_table("exam_answers", records=ea_rows, columns=["id", "exam_question_id", "text_answer", "points", "max_points", "verdict", "judge_version", "revision", "updated_at"])
            await conn.copy_records_to_table("assessment_scoring_runs", records=run_rows, columns=["id", "exam_id", "workspace_id", "generation", "mode", "status", "judge_version", "model_fingerprint", "input_hash", "meta", "created_at", "updated_at"])
            await conn.copy_records_to_table("assessment_scoring_steps", records=step_rows, columns=["id", "run_id", "exam_question_id", "order_no", "status", "input_hash", "input_json", "attempts", "attempt_count", "retry_count", "repair_count", "lease_owner", "lease_expires_at", "fencing_token", "created_at", "updated_at"])
            await conn.copy_records_to_table("evidence", records=ev_rows, columns=["id", "short_code", "workspace_id", "skill_id", "kind", "title", "grade", "support", "occurred_at", "created_at"])

            await conn.copy_records_to_table(
                "learning_tasks",
                records=[
                    (i, ((i - 1) % 20) + 1, (i % 8) + 1, f"Task {i}", "RETEST" if i > 1000 else "UNDERSTAND", None if i > 1000 else ((i % 400) + 1), 1 if i > 1000 else 0, ((i - 1001) % 500) + 1 if i > 1000 else None, date.today(), "DONE" if i % 2 else "PENDING", 25, now)
                    for i in range(1, 1501)
                ],
                columns=["id", "workspace_id", "skill_id", "title", "kind", "source_exam_id", "retest_round", "retest_of", "due_date", "status", "est_minutes", "created_at"],
            )
            await conn.copy_records_to_table(
                "study_sessions",
                records=[(i, ((i - 1) % 20) + 1, f"S{i}", "active", "free", "{}", now, now) for i in range(1, 401)],
                columns=["id", "workspace_id", "title", "status", "active_mode", "context", "created_at", "updated_at"],
            )
            await conn.copy_records_to_table(
                "study_messages",
                records=[(i, ((i - 1) % 400) + 1, f"r-{i}", "assistant", "hi", "completed", "ask", "{}", "[]", 1, now) for i in range(1, 1201)],
                columns=["id", "session_id", "request_id", "role", "content", "status", "action", "coach", "sources", "attempt", "created_at"],
            )
            await conn.copy_records_to_table(
                "message_feedback",
                records=[(i, (((i - 1) % 400) % 20) + 1, ((i - 1) % 400) + 1, i, "up", False, now, now) for i in range(1, 1201)],
                columns=["id", "workspace_id", "session_id", "message_id", "rating", "is_eval", "created_at", "updated_at"],
            )
            await conn.copy_records_to_table(
                "projects",
                records=[(i, ((i - 1) % 20) + 1, f"P{i}", f"https://github.com/o/r{i}", "o", f"r{i}", "main", "SUCCESS", now, 1) for i in range(1, 201)],
                columns=["id", "workspace_id", "name", "repo_url", "owner", "repo", "branch", "status", "created_at", "generation"],
            )
            await conn.copy_records_to_table(
                "project_analyses",
                records=[(i, ((i - 1) % 200) + 1, (((i - 1) % 200) % 20) + 1, f"rk-{i}", "", "RUNNING" if i <= 5 else "SUCCESS", now, "full", 1, "v2", "v2", "fp", "{}", "{}", "COVERED", "PUBLISHED", now) for i in range(1, 601)],
                columns=["id", "project_id", "workspace_id", "request_key", "focus", "status", "created_at", "mode", "generation", "pipeline_version", "prompt_bundle_version", "model_config_fingerprint", "budget", "usage", "coverage_status", "report_status", "updated_at"],
            )
            await conn.copy_records_to_table(
                "project_analysis_steps",
                records=[
                    (
                        i,
                        ((i - 1) % 600) + 1,
                        ((((i - 1) % 600) % 200) % 20) + 1,
                        (((i - 1) % 600) % 200) + 1,
                        f"st:{i}",
                        "analyze_module",
                        "[]",
                        "{}",
                        f"ih-{i}",
                        "RUNNING" if i <= 5 else ("QUEUED" if i <= 20 else "SUCCEEDED"),
                        False,
                        1,
                        0,
                        "w1" if i <= 5 else None,
                        now + timedelta(seconds=60) if i <= 5 else None,
                        1,
                        now,
                        "{}",
                        "{}",
                        "[]",
                    )
                    for i in range(1, 2401)
                ],
                columns=[
                    "id", "run_id", "workspace_id", "project_id", "step_key", "stage", "requires",
                    "input_json", "input_hash", "status", "uses_model", "attempt_count", "retry_count",
                    "lease_owner", "lease_expires_at", "fencing_token", "updated_at", "usage", "request_meta", "attempts",
                ],
            )
            diag_cats = ["exam_generation", "exam_scoring", "study_chat", "project_analysis", "podcast", "api_error"]
            diag_errs = [
                "JSON_SCHEMA_MISMATCH", "TIMEOUT", "RATE_LIMIT", "INVALID_QUOTE",
                "OUTPUT_TRUNCATED", "PROVIDER_5XX", "AUTH_EXPIRED", "BUDGET_EXHAUSTED",
            ]
            await conn.copy_records_to_table(
                "system_diagnostics",
                records=[
                    (
                        i,
                        now - timedelta(days=i % 60),
                        diag_cats[i % len(diag_cats)],
                        "failed",
                        "warn",
                        False,
                        diag_errs[(i // len(diag_cats)) % len(diag_errs)],
                        "{}",
                        "{}",
                    )
                    for i in range(1, 2401)
                ],
                columns=["id", "created_at", "category", "outcome", "severity", "is_eval", "error_code", "summary", "repro_payload"],
            )
            await conn.execute("VACUUM ANALYZE")

            checks: list[tuple[str, str, list[Any], set[str]]] = [
                (
                    "exam_report_join",
                    "SELECT eq.id, ea.verdict FROM exam_questions eq JOIN exam_answers ea ON ea.exam_question_id = eq.id WHERE eq.exam_id = $1 ORDER BY eq.order_no",
                    [1],
                    {"ix_exam_questions_exam_order", "ix_exam_answers_exam_question_id"},
                ),
                (
                    "f2_scoring_active_count",
                    "SELECT count(*) FROM assessment_scoring_steps WHERE status = 'RUNNING' AND lease_expires_at IS NOT NULL AND lease_expires_at > $1",
                    [now],
                    {"ix_assessment_scoring_steps_queue"},
                ),
                (
                    "f2_project_claim",
                    "SELECT s.id, r.id FROM project_analysis_steps s JOIN project_analyses r ON s.run_id = r.id WHERE r.status IN ('QUEUED','RUNNING','RETRY_WAIT','BLOCKED') AND (s.status = 'QUEUED' OR (s.status = 'RETRY_WAIT' AND (s.next_retry_at IS NULL OR s.next_retry_at <= $1)) OR (s.status = 'RUNNING' AND (s.lease_expires_at IS NULL OR s.lease_expires_at <= $1))) ORDER BY s.id LIMIT 10",
                    [now],
                    {"ix_project_analysis_steps_queue"},
                ),
                (
                    "f2_project_active_runs",
                    "SELECT id FROM project_analyses WHERE status IN ('QUEUED','RUNNING','RETRY_WAIT','BLOCKED') ORDER BY id LIMIT 10",
                    [],
                    {"ix_project_analyses_active"},
                ),
                (
                    "f2_project_ws_active_lease",
                    "SELECT workspace_id, count(*) FROM project_analysis_steps WHERE status = 'RUNNING' AND lease_expires_at IS NOT NULL AND lease_expires_at > $1 GROUP BY workspace_id",
                    [now],
                    {"ix_project_analysis_steps_ws_active_lease"},
                ),
                (
                    "wrongbook_retest_chain",
                    "SELECT id, due_date FROM learning_tasks WHERE retest_of = $1 ORDER BY due_date, id",
                    [10],
                    {"ix_learning_tasks_retest_of_due"},
                ),
                (
                    "competency_evidence",
                    "SELECT id, skill_id FROM evidence WHERE workspace_id = $1 AND skill_id IS NOT NULL",
                    [1],
                    {"ix_evidence_ws_skill_created"},
                ),
                (
                    "questions_ws_topic",
                    "SELECT id, title FROM questions WHERE workspace_id = $1 AND topic = $2 ORDER BY id LIMIT 20",
                    [1, "rag"],
                    {"ix_questions_ws_topic_id"},
                ),
                (
                    "message_feedback_session",
                    "SELECT id, rating FROM message_feedback WHERE workspace_id = $1 AND session_id = $2",
                    [1, 1],
                    {"ix_message_feedback_ws_session"},
                ),
                (
                    "diagnostics_similar_count",
                    "SELECT count(id) FROM system_diagnostics WHERE created_at >= $1 AND is_eval IS FALSE AND category = $2 AND error_code = $3",
                    [now - timedelta(days=14), "exam_generation", "JSON_SCHEMA_MISMATCH"],
                    {"ix_sys_diag_eval_cat_err_created"},
                ),
            ]
            for name, sql, params, required_indexes in checks:
                raw = await conn.fetchval(f"EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) {sql}", *params)
                scans = _collect_plan_scans(json.loads(raw))
                used_indexes = {idx for _, _, idx in scans if idx}
                assert not any(nt == "Seq Scan" for nt, _, _ in scans), f"{name} regressed to Seq Scan: {scans}"
                assert required_indexes.issubset(used_indexes), (
                    f"{name} did not use expected indexes {required_indexes}; got scans={scans}"
                )
        finally:
            await conn.close()
    finally:
        admin_conn = await asyncpg.connect(admin_dsn)
        try:
            await admin_conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                temp_db,
            )
            await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_db}"')
        finally:
            await admin_conn.close()


@pytest.mark.asyncio
async def test_n1_regression_gates_domains_and_telemetry(db_session, test_workspace, monkeypatch):
    """Anti-N+1 SQL count assertions & TOAST defer guards on all hardened domain/AI read paths."""
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "cloud")
    ws = test_workspace
    ws_id = ws.id
    created_skill_id: int | None = None
    now = datetime.now(timezone.utc)

    statements: list[str] = []

    def _before_exec(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(db_session.bind.sync_engine, "before_cursor_execute", _before_exec)
    try:
        # --- 1. _load_project_dossier_summary (3 projects x 4 findings -> <= 3 SQL queries) ---
        for p_idx in range(3):
            proj = Project(
                workspace_id=ws.id,
                name=f"N1 Proj {p_idx}",
                repo_url=f"https://github.com/n1/repo-{p_idx}",
                owner="n1",
                repo=f"repo-{p_idx}",
                branch="main",
                status="SUCCESS",
            )
            db_session.add(proj)
            await db_session.flush()
            pa = ProjectAnalysis(
                project_id=proj.id,
                workspace_id=ws.id,
                request_key=f"n1-pa-{uuid4().hex[:8]}",
                status="SUCCESS",
                report={"summary": f"Summary {p_idx}"},
            )
            scan = ProjectScan(project_id=proj.id, workspace_id=ws.id, status="SUCCESS")
            db_session.add_all([pa, scan])
            await db_session.flush()
            proj.latest_valid_analysis_id = pa.id
            for f_idx in range(4):
                db_session.add(
                    ProjectFinding(
                        scan_id=scan.id,
                        project_id=proj.id,
                        workspace_id=ws.id,
                        domain="rag",
                        level="HIGH",
                        title=f"Finding {p_idx}-{f_idx}",
                    )
                )
        await db_session.commit()

        statements.clear()
        dossiers = await _load_project_dossier_summary(db_session, ws.id)
        assert dossiers is not None and len(dossiers) == 3
        assert all(len(d["findings"]) == 3 for d in dossiers)
        assert len(statements) <= 3, f"Expected <=3 SQL queries for 3 project dossiers, got {len(statements)}"

        # --- 2. plan_tasks_for_exam (6 questions -> <= 14 SQL queries) ---
        skill = Skill(key=f"n1-sk-{uuid4().hex[:6]}", name="N1 Skill")
        db_session.add(skill)
        await db_session.flush()
        created_skill_id = skill.id
        exam = Exam(
            workspace_id=ws.id,
            title="N1 Plan Exam",
            kind="diagnosis",
            status=Exam.STATUS_COMPLETED,
            total_points=30.0,
            gained_points=12.0,
            score=40.0,
            completed_at=now,
        )
        db_session.add(exam)
        await db_session.flush()
        first_eq_id = None
        first_q_id = None
        first_ev_id = None
        for idx in range(1, 7):
            q = Question(
                workspace_id=ws.id,
                short_code=f"N1Q-{uuid4().hex[:8]}",
                title=f"N1 Question {idx}",
                qtype="open",
                topic="rag",
                skill_id=skill.id,
                difficulty=3,
                rubric={"rubric_version": "r-v2", "points": [{"criterion_id": f"c{idx}", "title": f"Crit {idx}", "detail": "Detail"}]},
            )
            db_session.add(q)
            await db_session.flush()
            eq = ExamQuestion(
                exam_id=exam.id,
                question_id=q.id,
                order_no=idx,
                frozen_snapshot={
                    "title": q.title,
                    "qtype": "open",
                    "answer_revision_id": idx,
                    "rubric": q.rubric,
                },
            )
            db_session.add(eq)
            await db_session.flush()
            db_session.add(
                ExamAnswer(
                    exam_question_id=eq.id,
                    text_answer="partial answer",
                    points=2.0,
                    max_points=5.0,
                    verdict="PARTIAL",
                    judge_version="judge-v2",
                    feedback={"validation_status": "VALID", "missed_points": [{"title": f"Crit {idx}", "criterion_id": f"c{idx}", "reason": "gap"}]},
                )
            )
            ev = Evidence(
                workspace_id=ws.id,
                skill_id=skill.id,
                short_code=f"EV-X{exam.id}-{idx}",
                kind="EXAM_ANSWER",
                title=f"Ev {idx}",
                occurred_at=now,
                meta={
                    "assessed": True,
                    "independent": True,
                    "assessment_mode": "OFFICIAL",
                    "validation_status": "VALID",
                    "judge_version": "judge-v2",
                    "question_id": q.id,
                    "canonical_question_id": q.id,
                    "exam_id": exam.id,
                    "exam_question_id": eq.id,
                    "answer_revision_id": idx,
                    "rubric_version": "r-v2",
                    "score": 2.0,
                    "max_points": 5.0,
                },
            )
            db_session.add(ev)
            await db_session.flush()
            if idx == 1:
                first_eq_id, first_q_id, first_ev_id = eq.id, q.id, ev.id
        await db_session.commit()

        loaded_exam = await db_session.scalar(select(Exam).where(Exam.id == exam.id))
        statements.clear()
        planned = await plan_tasks_for_exam(db_session, ws.id, loaded_exam, limit=6)
        assert len(planned) == 6
        assert len(statements) <= 14, f"plan_tasks_for_exam regressed to N+1: {len(statements)} SQL queries"
        await db_session.commit()

        # --- 3. assert_goal_sources (8 source memories -> <= 8 SQL queries) ---
        mem_refs = []
        for m_idx in range(8):
            m = MemoryItem(
                workspace_id=ws.id,
                mtype="LearningObservation",
                content=f"Confirmed learning memory {m_idx}",
                source="USER",
                status=MemoryItem.STATUS_ACTIVE,
                freshness="CURRENT",
                revision=1,
                confirmed_at=now,
            )
            db_session.add(m)
            await db_session.flush()
            mem_refs.append({"id": m.id, "revision": 1})
        goal = LearningGoal(
            workspace_id=ws.id,
            origin_key=f"n1-goal-{uuid4().hex[:8]}",
            origin_refs={
                "exam_id": exam.id,
                "exam_question_id": first_eq_id,
                "question_id": first_q_id,
                "evidence_id": first_ev_id,
                "answer_revision_id": 1,
                "rubric_version": "r-v2",
                "judge_version": "judge-v2",
            },
            skill_ids=[skill.id],
            target_behavior="Explain mechanism",
            success_criteria={"title": "Crit 1"},
            success_criteria_version="v1",
            evidence_status="VALID",
            status="ACTIVE",
            meta={"source_memories": mem_refs},
        )
        db_session.add(goal)
        await db_session.commit()

        statements.clear()
        await assert_goal_sources(db_session, ws, goal)
        assert len(statements) <= 8, f"assert_goal_sources regressed to N+1: {len(statements)} SQL queries"

        # --- 4. authoring plugin batch loading (8 skills + 2 packs + 5 docs -> 1 SQL each!) ---
        for i in range(8):
            md = f"---\nname: n1_skill_{i}\ntitle: N1 Skill {i}\ndescription: Desc {i}\n---\n\n# Body {i}\n"
            db_session.add(
                AuthoredDocument(
                    workspace_id=ws.id,
                    path=f"skills/n1_skill_{i}.md",
                    content=md,
                    version=1,
                    content_sha256=hashlib.sha256(md.encode()).hexdigest(),
                )
            )
        for p_i in range(2):
            manifest = json.dumps({"id": f"n1_pack_{p_i}", "name_zh": f"包{p_i}", "name_en": f"Pack {p_i}"})
            db_session.add(
                AuthoredDocument(
                    workspace_id=ws.id,
                    path=f"packs/n1_pack_{p_i}/pack.json",
                    content=manifest,
                    version=1,
                    content_sha256=hashlib.sha256(manifest.encode()).hexdigest(),
                )
            )
            db_session.add(
                AuthoredDocument(
                    workspace_id=ws.id,
                    path=f"packs/n1_pack_{p_i}/notes.md",
                    content="# Notes\n",
                    version=1,
                    content_sha256=hashlib.sha256(b"# Notes\n").hexdigest(),
                )
            )
        # Distractor pack whose name matches `_` wildcard if LIKE escaping is missing
        db_session.add(
            AuthoredDocument(
                workspace_id=ws.id,
                path="packs/n1_packX0/notes.md",
                content="# Distractor\n",
                version=1,
                content_sha256=hashlib.sha256(b"# Distractor\n").hexdigest(),
            )
        )
        for d_i in range(5):
            txt = f"# Profile {d_i}\n"
            db_session.add(
                AuthoredDocument(
                    workspace_id=ws.id,
                    path=f"profile_{d_i}.md",
                    content=txt,
                    version=1,
                    content_sha256=hashlib.sha256(txt.encode()).hexdigest(),
                )
            )
        await db_session.commit()

        authoring_plugin.clear_authoring_overlays()
        statements.clear()
        await authoring_plugin._hydrate_workspace_overlays(db_session, ws.id)
        assert len(statements) == 1, f"_hydrate_workspace_overlays expected 1 SQL, got {len(statements)}"

        ctx = SimpleNamespace(workspace_id=ws.id)
        statements.clear()
        skills_out = await authoring_plugin.list_authored_skills_res(db_session, ctx, limit=50)
        assert len(skills_out) == 8
        assert len(statements) == 1, f"list_authored_skills_res expected 1 SQL, got {len(statements)}"

        statements.clear()
        await authoring_plugin.list_authored_packs_res(db_session, ctx, limit=50)
        assert len(statements) == 1, f"list_authored_packs_res expected 1 SQL, got {len(statements)}"

        statements.clear()
        docs_out = await authoring_plugin.list_profile_docs_res(db_session, ctx, limit=50)
        assert len(docs_out) == 5
        assert len(statements) == 1, f"list_profile_docs_res expected 1 SQL, got {len(statements)}"

        # SQL LIKE wildcard escape guards: `%` and `_` must never bypass prefix isolation
        wildcard_docs = await authoring_plugin.list_profile_docs_res(
            db_session, ctx, filters={"prefix": "%"}, limit=50
        )
        assert wildcard_docs == [], f"LIKE wildcard '%' leaked authored docs: {wildcard_docs}"
        pack0_files = await authoring_plugin._load_existing_pack_files(
            get_authored_store(db_session), ws.id, "n1_pack_0"
        )
        assert "packs/n1_packX0/notes.md" not in pack0_files
        assert "packs/n1_pack_0/notes.md" in pack0_files

        # --- 5. ops diagnostics: TOAST defer + same-session detail reload + batched export ---
        tag_model = f"n1-diag-model-{uuid4().hex[:8]}"
        diag_ids: list[int] = []
        for idx in range(6):
            row = SystemDiagnostic(
                category=SystemDiagnostic.CATEGORY_EXAM_GENERATION,
                outcome=SystemDiagnostic.OUTCOME_FAILED,
                severity="error",
                workspace_id=ws.id,
                is_eval=False,
                error_code="JSON_SCHEMA_MISMATCH" if idx % 2 == 0 else "TIMEOUT",
                model=tag_model,
                summary={"occurrence_count": 1},
                repro_payload={"error": f"err-{idx}"} if idx < 5 else {},
            )
            db_session.add(row)
            await db_session.flush()
            diag_ids.append(row.id)
        await db_session.commit()

        # Expire identity map so list_diagnostics populates deferred-repro_payload ORM rows
        db_session.expire_all()
        statements.clear()
        listed = await list_diagnostics(db_session, days=14, model=tag_model, limit=20)
        assert len(statements) == 2
        assert "system_diagnostics.repro_payload," not in statements[1], (
            f"list_diagnostics must defer repro_payload column: {statements[1]}"
        )
        by_id_has = {it["id"]: it["has_repro_payload"] for it in listed["items"]}
        assert by_id_has[diag_ids[0]] is True
        assert by_id_has[diag_ids[5]] is False

        # Same AsyncSession: calling get_diagnostic_detail after deferred list_diagnostics must NOT raise MissingGreenlet
        detail = await get_diagnostic_detail(db_session, diag_ids[0])
        assert detail is not None and detail["repro_payload"] == {"error": "err-0"}

        db_session.expire_all()
        statements.clear()
        await build_diagnostics_analytics(db_session, days=14, model=tag_model)
        assert len(statements) == 1
        assert "repro_payload" not in statements[0], (
            f"build_diagnostics_analytics must defer repro_payload: {statements[0]}"
        )

        # Same AsyncSession after deferred build_diagnostics_analytics: export must reload repro_payload cleanly
        statements.clear()
        body_json, _mime, _fname = await export_diagnostics_bundle(
            db_session,
            ops_summary_data={"agent": {}, "quality": {}, "engine": {}},
            fmt="json",
            days=14,
            model=tag_model,
        )
        assert len(statements) <= 6, f"export_diagnostics_bundle regressed to N+1: {len(statements)} SQL queries"
        exported = json.loads(body_json)
        assert len(exported.get("samples") or []) == 5

        # --- 6. _propose_teaching_change (3 prior completed submissions -> <= 4 SQL) ---
        await db_session.refresh(goal)
        goal_id = goal.id
        act = LearningActivity(
            workspace_id=ws_id,
            goal_id=goal_id,
            kind="CONCEPT",
            title="N1 Activity",
            content_version=f"cv-{uuid4().hex[:8]}",
        )
        db_session.add(act)
        await db_session.flush()
        subs: list[LearningSubmission] = []
        for s_idx in range(4):
            s_exam = Exam(workspace_id=ws_id, title=f"Sub Exam {s_idx}", kind="practice", status=Exam.STATUS_COMPLETED)
            db_session.add(s_exam)
            await db_session.flush()
            s_q = Question(
                workspace_id=ws_id,
                short_code=f"N1SQ-{uuid4().hex[:8]}",
                title=f"Sub Q {s_idx}",
                qtype="open",
                topic="rag",
            )
            db_session.add(s_q)
            await db_session.flush()
            s_eq = ExamQuestion(exam_id=s_exam.id, question_id=s_q.id, order_no=1)
            db_session.add(s_eq)
            await db_session.flush()
            s_run = ScoringRun(
                exam_id=s_exam.id,
                workspace_id=ws_id,
                generation=1,
                mode="PRACTICE",
                status="COMPLETED",
                judge_version="judge-v2",
                model_fingerprint="fp",
                input_hash=f"ih-{uuid4().hex[:8]}",
            )
            db_session.add(s_run)
            await db_session.flush()
            db_session.add(
                ScoringStep(
                    run_id=s_run.id,
                    exam_question_id=s_eq.id,
                    order_no=1,
                    status="SUCCEEDED",
                    input_hash=f"sh-{uuid4().hex[:8]}",
                    input_json={},
                    result_json={"criterion_scores": [{"score": 2}]},
                )
            )
            sub = LearningSubmission(
                workspace_id=ws_id,
                goal_id=goal_id,
                activity_id=act.id,
                revision=s_idx + 1,
                request_key=f"rk-{uuid4().hex[:8]}",
                input_hash=f"subh-{s_idx}",
                activity_version=1,
                scoring_run_id=s_run.id,
                status="COMPLETED",
            )
            db_session.add(sub)
            await db_session.flush()
            subs.append(sub)
        await db_session.commit()

        statements.clear()
        proposed = await _propose_teaching_change(db_session, goal, act, subs[-1])
        assert proposed is True
        assert len(statements) <= 4, f"_propose_teaching_change regressed to N+1: {len(statements)} SQL queries"
    finally:
        event.remove(db_session.bind.sync_engine, "before_cursor_execute", _before_exec)
        authoring_plugin.clear_authoring_overlays()
        await db_session.rollback()
        await db_session.execute(SystemDiagnostic.__table__.delete().where(SystemDiagnostic.workspace_id == ws_id))
        if created_skill_id is not None:
            await db_session.execute(LearningSubmission.__table__.delete().where(LearningSubmission.workspace_id == ws_id))
            await db_session.execute(LearningActivity.__table__.delete().where(LearningActivity.workspace_id == ws_id))
            await db_session.execute(LearningGoal.__table__.delete().where(LearningGoal.workspace_id == ws_id))
            await db_session.execute(LearningTask.__table__.delete().where(LearningTask.workspace_id == ws_id))
            await db_session.execute(Exam.__table__.delete().where(Exam.workspace_id == ws_id))
            await db_session.execute(Evidence.__table__.delete().where(Evidence.workspace_id == ws_id))
            await db_session.execute(Question.__table__.delete().where(Question.workspace_id == ws_id))
            await db_session.execute(Skill.__table__.delete().where(Skill.id == created_skill_id))
        await db_session.commit()
