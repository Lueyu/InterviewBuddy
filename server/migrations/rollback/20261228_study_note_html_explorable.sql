-- Rollback 20261228_study_note_html_explorable.sql

ALTER TABLE study_note_versions
    DROP COLUMN IF EXISTS toc_json,
    DROP COLUMN IF EXISTS plain_text,
    DROP COLUMN IF EXISTS content_format;
