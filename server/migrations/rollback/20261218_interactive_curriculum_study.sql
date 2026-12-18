-- Rollback 20261218_interactive_curriculum_study.sql

DROP INDEX IF EXISTS uq_study_cards_workspace_note_external_key;
ALTER TABLE study_cards
    DROP COLUMN IF EXISTS last_reviewed_at,
    DROP COLUMN IF EXISTS weak_tags,
    DROP COLUMN IF EXISTS requires_dimensions,
    DROP COLUMN IF EXISTS streak,
    DROP COLUMN IF EXISTS lapses,
    DROP COLUMN IF EXISTS interval_days,
    DROP COLUMN IF EXISTS stage,
    DROP COLUMN IF EXISTS card_kind,
    DROP COLUMN IF EXISTS topic_id,
    DROP COLUMN IF EXISTS external_card_key;

DROP INDEX IF EXISTS ix_study_notes_workspace_kind_order;
DROP INDEX IF EXISTS uq_study_notes_workspace_external_key;
ALTER TABLE study_notes
    DROP COLUMN IF EXISTS personal_notes_updated_at,
    DROP COLUMN IF EXISTS personal_notes_md,
    DROP COLUMN IF EXISTS last_study_session_id,
    DROP COLUMN IF EXISTS mastery_status,
    DROP COLUMN IF EXISTS source_repo,
    DROP COLUMN IF EXISTS order_no,
    DROP COLUMN IF EXISTS topic_id,
    DROP COLUMN IF EXISTS domain_id,
    DROP COLUMN IF EXISTS external_key,
    DROP COLUMN IF EXISTS kind;
