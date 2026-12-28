-- Rollback Slice 2 Exam <-> StudyNote Mastery Loop linkage.
DROP INDEX IF EXISTS ix_exams_ws_source_note_phase;
ALTER TABLE exams DROP CONSTRAINT IF EXISTS ck_exams_exam_phase;
ALTER TABLE exams DROP COLUMN IF EXISTS exam_phase;
ALTER TABLE exams DROP COLUMN IF EXISTS source_note_id;
