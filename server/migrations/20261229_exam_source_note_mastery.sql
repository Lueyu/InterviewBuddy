-- Slice 2: Link Exam records to StudyNote for native Pre/Post Mastery Loop & Hake gain tracking.
ALTER TABLE exams
    ADD COLUMN IF NOT EXISTS source_note_id INTEGER REFERENCES study_notes(id) ON DELETE SET NULL;

ALTER TABLE exams
    ADD COLUMN IF NOT EXISTS exam_phase VARCHAR(16);

DO $$
BEGIN
    IF NOT EXISTS (
        SELECT 1 FROM pg_constraint WHERE conname = 'ck_exams_exam_phase'
    ) THEN
        ALTER TABLE exams
            ADD CONSTRAINT ck_exams_exam_phase
            CHECK (exam_phase IS NULL OR exam_phase IN ('pre', 'post'));
    END IF;
END $$;

CREATE INDEX IF NOT EXISTS ix_exams_ws_source_note_phase
    ON exams (workspace_id, source_note_id, exam_phase, id)
    WHERE source_note_id IS NOT NULL;
