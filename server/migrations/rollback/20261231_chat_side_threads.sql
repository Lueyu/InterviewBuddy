-- Rollback: Chat Side Question Split Pane child session linkage.
DROP INDEX IF EXISTS ix_study_session_parent;

ALTER TABLE study_sessions
    DROP COLUMN IF EXISTS parent_session_id;
