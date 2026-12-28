-- Rollback 20261228_curriculum_author_content_format.sql

ALTER TABLE curriculum_author_tasks
    DROP COLUMN IF EXISTS content_format;
