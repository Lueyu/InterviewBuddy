-- 2026-12-28: Native Explorable HTML Curriculum Lesson Support (Slice 1)
-- Single source of truth on study_note_versions (backward-compatible defaults).

ALTER TABLE study_note_versions
    ADD COLUMN IF NOT EXISTS content_format VARCHAR(24) NOT NULL DEFAULT 'markdown',
    ADD COLUMN IF NOT EXISTS plain_text TEXT NULL,
    ADD COLUMN IF NOT EXISTS toc_json JSONB NULL;
