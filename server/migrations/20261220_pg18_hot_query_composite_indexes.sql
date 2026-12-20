-- PG18 hot-query composite & partial indexes (Deliverable 2 / 2C2G EXPLAIN ANALYZE audit).
-- Strictly additive & idempotent (CREATE INDEX IF NOT EXISTS only; zero destructive DDL).
-- Every index below is validated against 87k-row PG18 EXPLAIN (ANALYZE, BUFFERS) on 128MB shared_buffers,
-- using partial indexes on sparse/queue predicates to keep 2C2G RAM & write amplification minimal.

-- 1. questions: eliminate workspace scan & GIN trigram abuse on workspace/skill/topic browse
CREATE INDEX IF NOT EXISTS ix_questions_ws_id
    ON questions (workspace_id, id);
CREATE INDEX IF NOT EXISTS ix_questions_ws_skill_id
    ON questions (workspace_id, skill_id, id);
CREATE INDEX IF NOT EXISTS ix_questions_ws_topic_id
    ON questions (workspace_id, topic, id);

-- 2. exams / exam_questions / exam_answers: eliminate Seq Scans on exam reports & workspace exam history
CREATE INDEX IF NOT EXISTS ix_exams_ws_status_completed
    ON exams (workspace_id, status, completed_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_exams_ws_retest_task
    ON exams (workspace_id, retest_task_id, id)
    WHERE retest_task_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_exam_questions_exam_order
    ON exam_questions (exam_id, order_no, id);
CREATE INDEX IF NOT EXISTS ix_exam_questions_question_id
    ON exam_questions (question_id, exam_id);
CREATE INDEX IF NOT EXISTS ix_exam_answers_exam_question_id
    ON exam_answers (exam_question_id);

-- 3. learning_tasks: eliminate Seq Scans on wrongbook active tasks, exam gap links & retest chains
CREATE INDEX IF NOT EXISTS ix_learning_tasks_ws_status_round_id
    ON learning_tasks (workspace_id, status, retest_round, id);
CREATE INDEX IF NOT EXISTS ix_learning_tasks_ws_source_exam
    ON learning_tasks (workspace_id, source_exam_id, id)
    WHERE source_exam_id IS NOT NULL;
CREATE INDEX IF NOT EXISTS ix_learning_tasks_retest_of_due
    ON learning_tasks (retest_of, due_date, id)
    WHERE retest_of IS NOT NULL;

-- 4. evidence / events: eliminate Seq Scans on competency recomputation, event timelines & dispute checks
CREATE INDEX IF NOT EXISTS ix_evidence_ws_skill_created
    ON evidence (workspace_id, skill_id, created_at, id);
CREATE INDEX IF NOT EXISTS ix_events_ws_kind_created
    ON events (workspace_id, kind, created_at DESC);

-- 5. memory_items / message_feedback: eliminate sorts & workspace-wide scans on chat session loads
CREATE INDEX IF NOT EXISTS ix_memory_items_ws_status_updated
    ON memory_items (workspace_id, status, updated_at DESC, id DESC);
CREATE INDEX IF NOT EXISTS ix_message_feedback_ws_session
    ON message_feedback (workspace_id, session_id);

-- 6. F2 SKIP LOCKED worker queues & project runs/findings: partial O(active) indexes eliminate worker poll Seq Scans
CREATE INDEX IF NOT EXISTS ix_assessment_scoring_runs_active
    ON assessment_scoring_runs (status, id)
    WHERE status IN ('QUEUED', 'RUNNING', 'RETRY_WAIT');
CREATE INDEX IF NOT EXISTS ix_assessment_scoring_steps_queue
    ON assessment_scoring_steps (status, lease_expires_at, next_retry_at, id)
    WHERE status IN ('QUEUED', 'RETRY_WAIT', 'RUNNING');
CREATE INDEX IF NOT EXISTS ix_project_analyses_active
    ON project_analyses (status, id)
    WHERE status IN ('QUEUED', 'RUNNING', 'RETRY_WAIT', 'BLOCKED');
CREATE INDEX IF NOT EXISTS ix_project_analyses_ws_project_id
    ON project_analyses (workspace_id, project_id, id DESC);
CREATE INDEX IF NOT EXISTS ix_project_analysis_steps_queue
    ON project_analysis_steps (status, lease_expires_at, next_retry_at, id)
    WHERE status IN ('QUEUED', 'RETRY_WAIT', 'RUNNING');
CREATE INDEX IF NOT EXISTS ix_project_analysis_steps_ws_active_lease
    ON project_analysis_steps (workspace_id, status, lease_expires_at)
    WHERE status = 'RUNNING';
CREATE INDEX IF NOT EXISTS ix_project_findings_ws_project_id
    ON project_findings (workspace_id, project_id, id DESC);

-- 7. system_diagnostics: eliminate dual-index BitmapAnd on 14d similar counts
CREATE INDEX IF NOT EXISTS ix_sys_diag_eval_cat_err_created
    ON system_diagnostics (is_eval, category, error_code, created_at);
