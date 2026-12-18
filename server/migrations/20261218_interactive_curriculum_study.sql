-- 2026-12-18: Interactive Curriculum Study Split Pane, Personal Notes Layer & Ebbinghaus SRS Columns
-- Extends study_notes and study_cards in place (zero parallel tables).

ALTER TABLE study_notes
    ALTER COLUMN origin_session_id DROP NOT NULL;

ALTER TABLE study_notes
    ADD COLUMN IF NOT EXISTS kind VARCHAR(24) NOT NULL DEFAULT 'session_note',
    ADD COLUMN IF NOT EXISTS external_key VARCHAR(120),
    ADD COLUMN IF NOT EXISTS domain_id VARCHAR(64),
    ADD COLUMN IF NOT EXISTS topic_id VARCHAR(80),
    ADD COLUMN IF NOT EXISTS order_no INTEGER,
    ADD COLUMN IF NOT EXISTS source_repo VARCHAR(200),
    ADD COLUMN IF NOT EXISTS mastery_status VARCHAR(20) NOT NULL DEFAULT 'UNSTARTED',
    ADD COLUMN IF NOT EXISTS last_study_session_id INTEGER REFERENCES study_sessions(id) ON DELETE SET NULL,
    ADD COLUMN IF NOT EXISTS personal_notes_md TEXT NOT NULL DEFAULT '',
    ADD COLUMN IF NOT EXISTS personal_notes_updated_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS uq_study_notes_workspace_external_key
    ON study_notes (workspace_id, external_key)
    WHERE external_key IS NOT NULL;

CREATE INDEX IF NOT EXISTS ix_study_notes_workspace_kind_order
    ON study_notes (workspace_id, kind, order_no, id);

ALTER TABLE study_cards
    ADD COLUMN IF NOT EXISTS external_card_key VARCHAR(120),
    ADD COLUMN IF NOT EXISTS topic_id VARCHAR(80),
    ADD COLUMN IF NOT EXISTS card_kind VARCHAR(32) NOT NULL DEFAULT 'concept',
    ADD COLUMN IF NOT EXISTS stage SMALLINT NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS interval_days INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS lapses INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS streak INTEGER NOT NULL DEFAULT 0,
    ADD COLUMN IF NOT EXISTS requires_dimensions JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS weak_tags JSONB NOT NULL DEFAULT '[]'::jsonb,
    ADD COLUMN IF NOT EXISTS last_reviewed_at TIMESTAMPTZ;

CREATE UNIQUE INDEX IF NOT EXISTS uq_study_cards_workspace_note_external_key
    ON study_cards (workspace_id, note_id, external_card_key)
    WHERE external_card_key IS NOT NULL;
