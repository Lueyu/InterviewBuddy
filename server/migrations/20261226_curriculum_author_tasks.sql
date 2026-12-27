-- A2A Curriculum Authoring Task Ledger (`curriculum_author_tasks`)
CREATE TABLE IF NOT EXISTS curriculum_author_tasks (
    id SERIAL PRIMARY KEY,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    note_id INTEGER NULL REFERENCES study_notes(id) ON DELETE SET NULL,
    session_id INTEGER NULL REFERENCES study_sessions(id) ON DELETE SET NULL,
    project_id INTEGER NULL REFERENCES projects(id) ON DELETE SET NULL,
    mode VARCHAR(24) NOT NULL DEFAULT 'create',
    runner_type VARCHAR(24) NOT NULL DEFAULT 'builtin',
    runner_id VARCHAR(64) NOT NULL DEFAULT 'builtin',
    status VARCHAR(24) NOT NULL DEFAULT 'QUEUED',
    external_key VARCHAR(120) NOT NULL,
    topic VARCHAR(240) NOT NULL,
    domain_id VARCHAR(64) NULL,
    topic_id VARCHAR(80) NULL,
    order_no INTEGER NULL,
    source_repo VARCHAR(200) NULL,
    focus_paths_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    user_instructions TEXT NOT NULL DEFAULT '',
    personalization_snapshot_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    progress_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    validation_json JSONB NULL,
    stale_memory_proposals_json JSONB NOT NULL DEFAULT '[]'::jsonb,
    result_json JSONB NULL,
    claimed_by VARCHAR(120) NULL,
    lease_until TIMESTAMPTZ NULL,
    error_code VARCHAR(64) NULL,
    error_message TEXT NULL,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    started_at TIMESTAMPTZ NULL,
    updated_at TIMESTAMPTZ NOT NULL DEFAULT NOW(),
    finished_at TIMESTAMPTZ NULL
);

CREATE INDEX IF NOT EXISTS ix_curriculum_author_tasks_workspace_id
    ON curriculum_author_tasks (workspace_id);
CREATE INDEX IF NOT EXISTS ix_curriculum_author_tasks_status
    ON curriculum_author_tasks (status);
CREATE INDEX IF NOT EXISTS ix_curriculum_author_tasks_ws_status_created
    ON curriculum_author_tasks (workspace_id, status, created_at);
CREATE INDEX IF NOT EXISTS ix_curriculum_author_tasks_ws_key
    ON curriculum_author_tasks (workspace_id, external_key);
