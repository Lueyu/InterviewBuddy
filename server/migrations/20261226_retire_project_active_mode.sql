-- Retire legacy sticky `active_mode = 'project'` sessions and stale `project_subagent_state` metadata.
-- Expand-Contract: keep `ck_study_session_active_mode` tolerant of `'project'` so rollback stays crash-free.
UPDATE study_sessions
SET active_mode = 'free'
WHERE active_mode = 'project';

UPDATE study_sessions
SET context = context - 'project_subagent_state'
WHERE context ? 'project_subagent_state';
