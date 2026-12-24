-- Rollback for G2 agent_checkpoints durable checkpointer migration.
DROP INDEX IF EXISTS ix_agent_checkpoints_parent;
DROP INDEX IF EXISTS ix_agent_checkpoints_ws_session;
DROP INDEX IF EXISTS ix_agent_checkpoints_ws_msg_attempt;
DROP INDEX IF EXISTS ix_agent_checkpoints_ws_thread_step;
DROP INDEX IF EXISTS ix_agent_checkpoints_ws_id;
DROP TABLE IF EXISTS agent_checkpoints;
