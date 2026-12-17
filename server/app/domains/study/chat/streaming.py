"""Thin compatibility wrapper for Study streaming and bounded ReAct turn execution."""
from __future__ import annotations

import sys

from app.ai.harness.loop import (
    execute_react_turn,
    record_call_telemetry,
)
from app.ai.harness.loop import (
    run_stream_attempt as _core_run_stream_attempt,
)
from app.ai.harness.loop.stream_runner import _visible_stream_text
from app.domains.study.chat.channels import STREAM_LIVE_PUSH_SECONDS, _messages_tokens
from app.domains.study.chat.ports import StudyTurnRuntimePorts


def _pkg():
    return sys.modules[__package__]


async def run_stream_attempt(
    adapter, cfg, model, messages, allowance, call, remaining, first_content_timeout, **kwargs,
):
    """Forward Study stream attempt via `StudyTurnRuntimePorts(_pkg())`."""
    kwargs.setdefault("ports", StudyTurnRuntimePorts(_pkg()))
    kwargs.setdefault("live_push_interval_seconds", STREAM_LIVE_PUSH_SECONDS)
    return await _core_run_stream_attempt(
        adapter, cfg, model, messages, allowance, call, remaining, first_content_timeout, **kwargs,
    )


async def execute_study_react_turn(**kwargs):
    """Forward Study ReAct execution via `StudyTurnRuntimePorts(_pkg())`."""
    kwargs.setdefault("ports", StudyTurnRuntimePorts(_pkg()))
    kwargs.setdefault("messages_tokens_fn", _messages_tokens)
    kwargs.setdefault("live_push_interval_seconds", STREAM_LIVE_PUSH_SECONDS)
    return await execute_react_turn(**kwargs)


__all__ = ["_visible_stream_text", "execute_study_react_turn", "record_call_telemetry", "run_stream_attempt"]
