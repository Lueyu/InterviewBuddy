-- Chat Side Question Split Pane: persisted child StudySession rows linked to a parent chat session.
ALTER TABLE study_sessions
    ADD COLUMN IF NOT EXISTS parent_session_id INTEGER REFERENCES study_sessions(id) ON DELETE CASCADE;

CREATE INDEX IF NOT EXISTS ix_study_session_parent
    ON study_sessions (workspace_id, parent_session_id, updated_at DESC, id DESC)
    WHERE parent_session_id IS NOT NULL;
