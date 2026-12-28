-- 2026-12-28: CurriculumAuthorTask content_format support for Slice 2 HTML explorable authoring

ALTER TABLE curriculum_author_tasks
    ADD COLUMN IF NOT EXISTS content_format VARCHAR(24) NOT NULL DEFAULT 'markdown';
