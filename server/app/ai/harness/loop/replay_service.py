"""Trajectory replay, Step-K fork execution, and decision diff engine (R1)."""
from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import TYPE_CHECKING, Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.ai.harness.loop.replay_executor import FrozenToolExecutor
from app.ai.llm.adapter.replay_transport import (
    ReplayMode,
    ReplayTransport,
    ToolReplayPolicy,
    _extract_step_dict,
    canonical_json,
    current_replay_transport,
    use_replay_transport,
)
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem
from app.ai.llm.stream import strip_dsml_markup
from app.ai.telemetry.diagnostics import redact_sensitive_text
from app.models.trajectory import AgentTrajectory, AgentTrajectoryStep

if TYPE_CHECKING:
    from app.ai.harness.loop.trajectory import TrajectoryStepCapture


def _patch_system_prompt(
    messages: Sequence[Mapping[str, Any]],
    system_prompt_override: str | None,
) -> list[dict[str, Any]]:
    patched = [dict(m) for m in messages]
    if system_prompt_override is None:
        return patched
    for idx, msg in enumerate(patched):
        if msg.get("role") == "system":
            patched[idx] = {**msg, "content": system_prompt_override}
            return patched
    return [{"role": "system", "content": system_prompt_override}, *patched]


def _normalize_tool_calls_for_diff(raw_calls: Sequence[Any] | None) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    for tc in raw_calls or ():
        if isinstance(tc, ToolCallItem):
            out.append({"id": tc.id, "name": tc.name, "arguments": tc.arguments})
        elif isinstance(tc, Mapping):
            fn = tc.get("function") if isinstance(tc.get("function"), Mapping) else {}
            name = str(tc.get("name") or fn.get("name") or "")
            raw_args = tc.get("arguments") if "arguments" in tc else fn.get("arguments", "")
            args_str = raw_args if isinstance(raw_args, str) else canonical_json(raw_args)
            out.append({"id": str(tc.get("id") or ""), "name": name, "arguments": args_str})
    return out


def _step_total_tokens(step_dict: Mapping[str, Any]) -> int:
    usage = step_dict.get("usage")
    if not isinstance(usage, Mapping):
        return 0
    tot = int(usage.get("total_tokens") or 0)
    if tot > 0:
        return tot
    return max(0, int(usage.get("prompt_tokens") or 0) + int(usage.get("completion_tokens") or 0))


def compute_trajectory_diff(
    parent_steps: Sequence[Any],
    child_steps: Sequence[Any],
    fork_from_step: int = 0,
    *,
    stop_reason_parent: str | None = None,
    stop_reason_child: str | None = None,
    parent_total_tokens: int | None = None,
    child_total_tokens: int | None = None,
) -> dict[str, Any]:
    """Compute structured per-step decision diff between parent and replayed/forked trajectory."""
    p_map = {s["step_index"]: s for s in (_extract_step_dict(x) for x in parent_steps)}
    c_map = {s["step_index"]: s for s in (_extract_step_dict(x) for x in child_steps)}
    all_indices = sorted(set(p_map) | set(c_map))

    first_diverged_step: int | None = None
    step_diffs: list[dict[str, Any]] = []
    tool_steps_total = 0
    tool_steps_matched = 0
    all_steps_matched = 0

    for idx in all_indices:
        p = p_map.get(idx)
        c = c_map.get(idx)
        p_tcs = _normalize_tool_calls_for_diff(p.get("tool_calls") if p else None)
        c_tcs = _normalize_tool_calls_for_diff(c.get("tool_calls") if c else None)
        p_content = (p.get("assistant_content") if p else None) or ""
        c_content = (c.get("assistant_content") if c else None) or ""
        p_sigs = [(t["name"], canonical_json(t["arguments"])) for t in p_tcs]
        c_sigs = [(t["name"], canonical_json(t["arguments"])) for t in c_tcs]

        if p is None:
            status = "added"
            tool_name_changed, tool_args_changed = bool(c_tcs), bool(c_tcs)
            content_changed = bool(c_content.strip())
        elif c is None:
            status = "removed"
            tool_name_changed, tool_args_changed = bool(p_tcs), bool(p_tcs)
            content_changed = bool(p_content.strip())
        else:
            tool_name_changed = [t["name"] for t in p_tcs] != [t["name"] for t in c_tcs]
            tool_args_changed = p_sigs != c_sigs
            content_changed = p_content.strip() != c_content.strip()
            if not tool_name_changed and not tool_args_changed and not content_changed:
                status = "inherited" if idx < fork_from_step else "identical"
                all_steps_matched += 1
            else:
                status = "diverged"

        if p_sigs or c_sigs:
            tool_steps_total += 1
            if p is not None and c is not None and p_sigs == c_sigs:
                tool_steps_matched += 1
        if status in ("diverged", "added", "removed") and first_diverged_step is None:
            first_diverged_step = idx

        step_diffs.append(
            {
                "step_index": idx,
                "status": status,
                "parent_tool_calls": p_tcs,
                "child_tool_calls": c_tcs,
                "tool_name_changed": tool_name_changed,
                "tool_args_changed": tool_args_changed,
                "content_changed": content_changed,
                "parent_content_preview": redact_sensitive_text(p_content[:240]) if p_content else "",
                "child_content_preview": redact_sensitive_text(c_content[:240]) if c_content else "",
            }
        )

    if tool_steps_total > 0:
        match_rate = round(tool_steps_matched / tool_steps_total, 4)
    elif all_indices:
        match_rate = round(all_steps_matched / len(all_indices), 4)
    else:
        match_rate = 1.0

    p_ordered = [p_map[i] for i in sorted(p_map)]
    c_ordered = [c_map[i] for i in sorted(c_map)]
    p_final = ((p_ordered[-1].get("assistant_content") if p_ordered else None) or "").strip()
    c_final = ((c_ordered[-1].get("assistant_content") if c_ordered else None) or "").strip()
    p_tokens = int(parent_total_tokens) if parent_total_tokens is not None else sum(_step_total_tokens(s) for s in p_ordered)
    c_tokens = int(child_total_tokens) if child_total_tokens is not None else sum(_step_total_tokens(s) for s in c_ordered)

    return {
        "fork_from_step": int(fork_from_step),
        "first_diverged_step": first_diverged_step,
        "parent_total_steps": len(p_ordered),
        "child_total_steps": len(c_ordered),
        "tool_sequence_match_rate": match_rate,
        "final_answer_changed": p_final != c_final,
        "token_delta": c_tokens - p_tokens,
        "stop_reason_parent": stop_reason_parent,
        "stop_reason_child": stop_reason_child,
        "steps": step_diffs,
    }


async def _load_trajectory_with_steps(
    session: AsyncSession,
    trajectory_id: int,
) -> tuple[AgentTrajectory, list[AgentTrajectoryStep]]:
    parent = await session.get(AgentTrajectory, trajectory_id)
    if parent is None:
        raise LookupError(f"Trajectory {trajectory_id} not found")
    steps = list(
        (
            await session.execute(
                select(AgentTrajectoryStep)
                .where(AgentTrajectoryStep.trajectory_id == parent.id)
                .order_by(AgentTrajectoryStep.step_index.asc())
            )
        ).scalars().all()
    )
    return parent, steps


async def _resolve_effective_replay_cfg(
    *,
    workspace_id: int,
    parent: AgentTrajectory,
    model_override: str | None,
    provider_override: str | None,
    cfg_override: dict[str, Any] | None,
) -> dict[str, Any]:
    model_override = (model_override or "").strip()
    if cfg_override is not None:
        eff = dict(cfg_override)
    else:
        from app.ai.llm.adapter.config_store import get_workspace_llm_config
        from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm
        from app.platform.runtime.local_byok import resolve_local_byok_llm

        if model_override:
            if model_override.startswith("edge::"):
                selected = resolve_edge_daemon_llm(workspace_id, override_model_id=model_override)
            else:
                selected = resolve_local_byok_llm(override_model_id=model_override)
            # A qualified ID must never select a same-named model in another slot.
            if model_override.startswith(("local::", "edge::")) and (
                not selected or selected.get("model_id") != model_override
            ):
                raise ValueError("replay_model_unavailable")
            if selected:
                if provider_override and provider_override != selected.get("provider"):
                    raise ValueError("replay_model_provider_mismatch")
                return dict(selected)
        try:
            eff = dict(await get_workspace_llm_config(workspace_id, is_owner=True))
        except Exception:
            eff = {}
    if model_override and not model_override.startswith("edge::"):
        eff["model"] = model_override
    elif not eff.get("model") and parent.model:
        eff["model"] = parent.model
    if provider_override:
        eff["provider"] = provider_override
    elif not eff.get("provider") and parent.provider:
        eff["provider"] = parent.provider
    return eff


def _build_llm_caller(
    *,
    llm_caller: Callable[..., Awaitable[LLMCallResult]] | None,
    adapter_instance: Any,
    eff_cfg: dict[str, Any],
    parent_steps: Sequence[AgentTrajectoryStep],
    use_frozen_recorded: bool,
) -> Callable[..., Awaitable[LLMCallResult]]:
    if llm_caller is not None:
        return llm_caller
    from app.ai.llm.adapter.client import AgentAdapter

    eff_adapter = adapter_instance or AgentAdapter()
    active_transport = current_replay_transport()
    if use_frozen_recorded:
        transport = active_transport or ReplayTransport(parent_steps, mode="frozen_recorded")

        async def _replay_caller(msgs, req_tools, req_tool_choice, _round_no):
            with use_replay_transport(transport):
                return await eff_adapter.complete(msgs, cfg=eff_cfg, tools=req_tools, tool_choice=req_tool_choice)

        return _replay_caller

    if active_transport is None and not eff_cfg.get("_replay_transport") and not (
        eff_cfg.get("provider") and eff_cfg.get("api_key") and eff_cfg.get("base_url")
    ):
        raise ValueError("llm_not_configured")

    async def _live_caller(msgs, req_tools, req_tool_choice, _round_no):
        return await eff_adapter.complete(msgs, cfg=eff_cfg, tools=req_tools, tool_choice=req_tool_choice)

    return _live_caller


async def _execute_and_finalize(
    session: AsyncSession,
    *,
    parent: AgentTrajectory,
    parent_steps: Sequence[AgentTrajectoryStep],
    start_step: int,
    kind: str,
    replay_mode_label: str,
    fork_from_step_col: int | None,
    model_override: str | None,
    provider_override: str | None,
    system_prompt_override: str | None,
    freeze_tools: bool,
    tool_replay_policy: ToolReplayPolicy,
    effective_llm_caller: Callable[..., Awaitable[LLMCallResult]],
    eff_session_factory: async_sessionmaker[AsyncSession],
    persist: bool,
    inherit_prefix: bool,
    record_replayed_step0_id: bool,
) -> tuple[AgentTrajectory, list[TrajectoryStepCapture], dict[str, Any]]:
    from app.ai.harness.loop.react import run_bounded_react_loop
    from app.ai.harness.loop.trajectory import TrajectoryCapture, persist_trajectory_capture
    from app.ai.harness.tools import AgentToolContext
    from app.ai.llm.adapter.telemetry_sink import eval_context
    from app.ai.packs import resolve_pack_id_for_workspace
    from app.models.study_chat import StudyMessage, StudySession
    from app.models.workspace import Workspace

    capture = TrajectoryCapture(
        model=model_override or parent.model,
        provider=provider_override or parent.provider,
    )
    if inherit_prefix:
        for idx in range(start_step):
            capture.copy_inherited_step(parent_steps[idx])

    anchor_step = parent_steps[start_step]
    working_messages = _patch_system_prompt(anchor_step.messages or [], system_prompt_override)
    tools = list(anchor_step.tools) if anchor_step.tools else None
    tool_choice = anchor_step.tool_choice

    with eval_context(True):
        initial_result = await effective_llm_caller(working_messages, tools, tool_choice, start_step)
        capture.record_step(
            step_index=start_step, round_no=start_step + 1, messages=working_messages, tools=tools, tool_choice=tool_choice,
            result=initial_result, model=model_override or (initial_result.meta or {}).get("reported_model") or parent.model,
            provider=provider_override or parent.provider,
            replayed_from_step_id=(initial_result.meta or {}).get("replayed_from_step_id") if record_replayed_step0_id else None,
        )

        frozen_executor = FrozenToolExecutor(parent_steps, policy=tool_replay_policy, step_index_offset=start_step)
        if initial_result.ok and initial_result.tool_calls:
            sess_project_id: int | None = None
            sess_pack_id: str | None = None
            try:
                async with session.begin_nested():
                    if parent.message_id is not None:
                        msg_row = await session.get(StudyMessage, parent.message_id)
                        if msg_row is not None and isinstance(msg_row.project_id, int):
                            sess_project_id = msg_row.project_id
                    if parent.session_id is not None:
                        sess_row = await session.get(StudySession, parent.session_id)
                        if sess_row is not None and isinstance(sess_row.context, dict):
                            if sess_project_id is None and isinstance(sess_row.context.get("project_id"), int):
                                sess_project_id = sess_row.context["project_id"]
                            pinned = sess_row.context.get("pinned_pack_id")
                            if isinstance(pinned, str) and pinned.strip():
                                sess_pack_id = pinned.strip()
                    if sess_pack_id is None and parent.workspace_id is not None:
                        ws_row = await session.get(Workspace, parent.workspace_id)
                        if ws_row is not None:
                            sess_pack_id = resolve_pack_id_for_workspace(ws_row)
            except Exception:
                pass
            ctx = AgentToolContext(
                workspace_id=parent.workspace_id,
                session_id=parent.session_id,
                message_id=parent.message_id,
                project_id=sess_project_id,
                pack_id=sess_pack_id,
            )
            await run_bounded_react_loop(
                initial_result=initial_result, base_messages=working_messages, tools=tools, llm_caller=effective_llm_caller,
                session_factory=eff_session_factory, ctx=ctx, trajectory_capture=capture, step_index_offset=start_step,
                tool_executor=frozen_executor.execute_tool if freeze_tools else None,
            )
            capture.total_tokens = 0
            capture.total_tokens = capture.compute_total_tokens()
        else:
            clean_text, _ = strip_dsml_markup(initial_result.content or "")
            capture.final_text = clean_text.strip()
            capture.stop_reason = "completed" if initial_result.ok else "llm_error"
            capture.total_tokens = capture.compute_total_tokens()

    ordered_child = capture.ordered_steps()
    diff = compute_trajectory_diff(
        parent_steps,
        ordered_child,
        fork_from_step=start_step,
        stop_reason_parent=parent.stop_reason,
        stop_reason_child=capture.stop_reason,
        parent_total_tokens=parent.total_tokens,
        child_total_tokens=capture.total_tokens,
    )
    status_str = "COMPLETED" if capture.stop_reason != "llm_error" else "FAILED"
    if persist:
        child = await persist_trajectory_capture(
            session, capture, workspace_id=parent.workspace_id, trace_id=parent.trace_id,
            session_id=parent.session_id, message_id=parent.message_id, kind=kind, status=status_str,
            parent_trajectory_id=parent.id, fork_from_step=fork_from_step_col, replay_mode=replay_mode_label,
            stop_reason=capture.stop_reason, final_text=capture.final_text, total_tokens=capture.total_tokens,
            decision_diff=diff, is_eval=parent.is_eval,
        )
    else:
        child = AgentTrajectory(
            short_code="TRJ-DRYRUN", workspace_id=parent.workspace_id, kind=kind, status=status_str,
            model=capture.model, provider=capture.provider, parent_trajectory_id=parent.id,
            fork_from_step=fork_from_step_col, replay_mode=replay_mode_label, total_steps=len(ordered_child),
            total_tokens=capture.total_tokens, stop_reason=capture.stop_reason, final_text=capture.final_text,
            decision_diff=diff, is_eval=parent.is_eval,
        )
    return child, ordered_child, diff


async def replay_trajectory(
    session: AsyncSession,
    trajectory_id: int,
    *,
    model_override: str | None = None,
    provider_override: str | None = None,
    system_prompt_override: str | None = None,
    freeze_tools: bool = True,
    replay_mode: ReplayMode = "frozen_recorded",
    tool_replay_policy: ToolReplayPolicy = "frozen_only",
    llm_caller: Callable[..., Awaitable[LLMCallResult]] | None = None,
    adapter_instance: Any = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    cfg_override: dict[str, Any] | None = None,
    persist: bool = True,
) -> tuple[AgentTrajectory, list[TrajectoryStepCapture], dict[str, Any]]:
    """Replay an existing trajectory from Step 0 with optional frozen tools and/or model/prompt overrides."""
    from app.db import SessionLocal

    parent, parent_steps = await _load_trajectory_with_steps(session, trajectory_id)
    if not parent_steps:
        raise ValueError("Parent trajectory has no recorded steps")
    eff_cfg = dict(cfg_override or {}) if replay_mode == "frozen_recorded" else await _resolve_effective_replay_cfg(
        workspace_id=parent.workspace_id,
        parent=parent,
        model_override=model_override,
        provider_override=provider_override,
        cfg_override=cfg_override,
    )
    effective_caller = _build_llm_caller(
        llm_caller=llm_caller,
        adapter_instance=adapter_instance,
        eff_cfg=eff_cfg,
        parent_steps=parent_steps,
        use_frozen_recorded=(replay_mode == "frozen_recorded"),
    )
    return await _execute_and_finalize(
        session,
        parent=parent,
        parent_steps=parent_steps,
        start_step=0,
        kind="replay",
        replay_mode_label=replay_mode,
        fork_from_step_col=None,
        model_override=(eff_cfg.get("model") or model_override) if model_override else None,
        provider_override=eff_cfg.get("provider") or provider_override,
        system_prompt_override=system_prompt_override,
        freeze_tools=freeze_tools,
        tool_replay_policy=tool_replay_policy,
        effective_llm_caller=effective_caller,
        eff_session_factory=session_factory or SessionLocal,
        persist=persist,
        inherit_prefix=False,
        record_replayed_step0_id=(replay_mode == "frozen_recorded"),
    )


async def fork_trajectory_at_step(
    session: AsyncSession,
    trajectory_id: int,
    *,
    fork_from_step: int,
    model_override: str | None = None,
    provider_override: str | None = None,
    system_prompt_override: str | None = None,
    freeze_tools: bool = True,
    tool_replay_policy: ToolReplayPolicy = "frozen_only",
    llm_caller: Callable[..., Awaitable[LLMCallResult]] | None = None,
    adapter_instance: Any = None,
    session_factory: async_sessionmaker[AsyncSession] | None = None,
    cfg_override: dict[str, Any] | None = None,
    persist: bool = True,
) -> tuple[AgentTrajectory, list[TrajectoryStepCapture], dict[str, Any]]:
    """Fork a trajectory at step `K`: inherit 0..K-1 verbatim, call LLM at step K first, then continue."""
    from app.db import SessionLocal

    parent, parent_steps = await _load_trajectory_with_steps(session, trajectory_id)
    if not parent_steps:
        raise ValueError("Parent trajectory has no recorded steps")
    if fork_from_step < 0 or fork_from_step >= len(parent_steps):
        raise ValueError(f"fork_from_step must be in 0..{len(parent_steps) - 1}")
    eff_cfg = await _resolve_effective_replay_cfg(
        workspace_id=parent.workspace_id,
        parent=parent,
        model_override=model_override,
        provider_override=provider_override,
        cfg_override=cfg_override,
    )
    effective_caller = _build_llm_caller(
        llm_caller=llm_caller,
        adapter_instance=adapter_instance,
        eff_cfg=eff_cfg,
        parent_steps=parent_steps,
        use_frozen_recorded=False,
    )
    return await _execute_and_finalize(
        session,
        parent=parent,
        parent_steps=parent_steps,
        start_step=fork_from_step,
        kind="fork",
        replay_mode_label="step_k_fork",
        fork_from_step_col=fork_from_step,
        model_override=(eff_cfg.get("model") or model_override) if model_override else None,
        provider_override=eff_cfg.get("provider") or provider_override,
        system_prompt_override=system_prompt_override,
        freeze_tools=freeze_tools,
        tool_replay_policy=tool_replay_policy,
        effective_llm_caller=effective_caller,
        eff_session_factory=session_factory or SessionLocal,
        persist=persist,
        inherit_prefix=True,
        record_replayed_step0_id=False,
    )
