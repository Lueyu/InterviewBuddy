-- Idempotent migration: LLM transport column on agent_metrics + expanded RSI domains/statuses
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'agent_metrics'
    ) THEN
        ALTER TABLE agent_metrics ADD COLUMN IF NOT EXISTS transport VARCHAR(32);
        CREATE INDEX IF NOT EXISTS ix_agent_metrics_transport_created
            ON agent_metrics (transport, created_at);
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'rsi_eval_jobs'
    ) THEN
        ALTER TABLE rsi_eval_jobs DROP CONSTRAINT IF EXISTS ck_rsi_eval_job_target_kind;
        ALTER TABLE rsi_eval_jobs ADD CONSTRAINT ck_rsi_eval_job_target_kind
            CHECK (target_kind IN ('study_chat', 'exam_generation', 'exam_scoring', 'voice_report'));
        ALTER TABLE rsi_eval_jobs DROP CONSTRAINT IF EXISTS ck_rsi_eval_job_status;
        ALTER TABLE rsi_eval_jobs ADD CONSTRAINT ck_rsi_eval_job_status
            CHECK (status IN ('QUEUED', 'RUNNING', 'COMPLETED', 'FAILED', 'SKIPPED_FUSE', 'SKIPPED_NO_KEY'));
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'rsi_online_evals'
    ) THEN
        ALTER TABLE rsi_online_evals DROP CONSTRAINT IF EXISTS ck_rsi_online_eval_target_kind;
        ALTER TABLE rsi_online_evals ADD CONSTRAINT ck_rsi_online_eval_target_kind
            CHECK (target_kind IN ('study_chat', 'exam_generation', 'exam_scoring', 'voice_report'));
    END IF;

    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'rsi_experiments'
    ) THEN
        ALTER TABLE rsi_experiments DROP CONSTRAINT IF EXISTS ck_rsi_exp_domain;
        ALTER TABLE rsi_experiments ADD CONSTRAINT ck_rsi_exp_domain
            CHECK (target_domain IN ('prompt', 'react', 'rag', 'routing', 'workflow', 'scoring', 'voice', 'edge', 'bugfix', 'feedback'));
    END IF;
END $$;
