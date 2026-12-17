"""Thin compatibility wrapper for Study turn orchestration."""
from __future__ import annotations

import sys

from app.ai.harness.loop import run_turn
from app.domains.study.chat.generation_lifecycle import _keep_generation_lease as _keep_generation_lease
from app.domains.study.chat.generation_lifecycle import generate_reply as generate_reply
from app.domains.study.chat.ports import StudyTurnRuntimePorts, build_study_turn_hooks
from app.domains.study.chat.streaming import execute_study_react_turn, run_stream_attempt


def _pkg():
    return sys.modules[__package__]


async def _generate(turn, settings, deadline, trace, save, fail, language):
    """Delegate Study turn generation into `app.ai.harness.loop.run_turn`."""
    hooks = build_study_turn_hooks(
        run_stream_attempt_fn=run_stream_attempt,
        execute_react_turn_fn=execute_study_react_turn,
    )
    await run_turn(
        turn,
        settings,
        deadline,
        trace,
        save,
        fail,
        language,
        ports=StudyTurnRuntimePorts(_pkg()),
        hooks=hooks,
    )


__all__ = ["_generate", "_keep_generation_lease", "generate_reply"]
