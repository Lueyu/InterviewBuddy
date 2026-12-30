-- SOTA Observability Slice 1: 4-Zone prefix cache attribution & reasoning token telemetry on agent_metrics.
DO $$
BEGIN
    IF EXISTS (
        SELECT 1 FROM information_schema.tables
        WHERE table_schema = 'public' AND table_name = 'agent_metrics'
    ) THEN
        ALTER TABLE agent_metrics ADD COLUMN IF NOT EXISTS reasoning_tokens INTEGER;
        ALTER TABLE agent_metrics ADD COLUMN IF NOT EXISTS first_reasoning_ms INTEGER;
        ALTER TABLE agent_metrics ADD COLUMN IF NOT EXISTS prefix_break_zone VARCHAR(32);
        ALTER TABLE agent_metrics ADD COLUMN IF NOT EXISTS expected_cacheable_tokens INTEGER;

        CREATE INDEX IF NOT EXISTS ix_agent_metrics_prefix_break_created
            ON agent_metrics (prefix_break_zone, created_at)
            WHERE prefix_break_zone IS NOT NULL;
    END IF;
END $$;
