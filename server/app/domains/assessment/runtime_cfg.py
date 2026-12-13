"""Resolve the judge without acquiring repository access or assuming workspace ownership."""
from app.ai.llm.model_registry import resolve_effective_llm_config
from app.domains.study.chat.turn_model_config import resolve_workspace_is_owner
from app.platform.runtime.recovery_control import require_normal


async def runtime_config(session, workspace_id: int):
    await require_normal(session)
    is_owner = await resolve_workspace_is_owner(session, workspace_id)
    config = await resolve_effective_llm_config(workspace_id, is_owner=is_owner, session=session)
    # Keep the worker/provider seam stable. A judge never receives repo credentials or consent.
    return config, {}, {}
