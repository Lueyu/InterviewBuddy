-- G2: Durable PostgreSQL agent_checkpoints table for mid-turn crash/HITL resume & Time-Travel Forking.
-- Idempotent migration safe across empty databases, re-runs, and concurrent startups.

CREATE TABLE IF NOT EXISTS agent_checkpoints (
    id SERIAL PRIMARY KEY,
    checkpoint_id VARCHAR(48) NOT NULL UNIQUE,
    parent_checkpoint_id VARCHAR(48) NULL,
    workspace_id INTEGER NOT NULL REFERENCES workspaces(id) ON DELETE CASCADE,
    session_id INTEGER NULL,
    message_id INTEGER NULL,
    thread_key VARCHAR(96) NOT NULL,
    attempt INTEGER NOT NULL DEFAULT 1,
    step_no INTEGER NOT NULL DEFAULT 0,
    node_kind VARCHAR(32) NOT NULL DEFAULT 'react_round',
    status VARCHAR(24) NOT NULL DEFAULT 'ACTIVE',
    state_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    state_sha256 VARCHAR(64) NOT NULL,
    pending_approval_ids JSONB NOT NULL DEFAULT '[]'::jsonb,
    metadata_json JSONB NOT NULL DEFAULT '{}'::jsonb,
    created_at TIMESTAMPTZ NOT NULL DEFAULT NOW()
);

CREATE INDEX IF NOT EXISTS ix_agent_checkpoints_ws_id
    ON agent_checkpoints (workspace_id, id DESC);

CREATE INDEX IF NOT EXISTS ix_agent_checkpoints_ws_thread_step
    ON agent_checkpoints (workspace_id, thread_key, step_no DESC, id DESC);

CREATE INDEX IF NOT EXISTS ix_agent_checkpoints_ws_msg_attempt
    ON agent_checkpoints (workspace_id, message_id, attempt, step_no DESC, id DESC)
    WHERE message_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_agent_checkpoints_ws_session
    ON agent_checkpoints (workspace_id, session_id, id DESC)
    WHERE session_id IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_agent_checkpoints_parent
    ON agent_checkpoints (parent_checkpoint_id)
    WHERE parent_checkpoint_id IS NOT NULL;
