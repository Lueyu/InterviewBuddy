"""Clean entrypoint-level runtime assembly for plugins, tools, exam hooks, and grading cache (IB-19).

All cross-layer callbacks are registered strictly top-down from Layer 4 (`entrypoints/`)
into Layer 2 (`ai/`) and Layer 3 (`domains/`), eliminating reverse dynamic imports and
import-order circularities.
"""
from __future__ import annotations

from typing import Any

from app.ai.eval.rubric_judge import has_grading_cache_hooks, register_grading_cache_hooks
from app.ai.harness.registry.bootstrap import (
    HarnessRegistry,
    ensure_plugins_bootstrapped,
    has_plugin_bootstrapper,
    register_plugin_bootstrapper,
)
from app.ai.harness.tools.registry import (
    ensure_default_tools_bootstrapped,
    has_tools_bootstrapper,
    register_tools_bootstrapper,
)
from app.domains.assessment.exam_hooks import (
    has_exam_lifecycle_adapter,
    register_exam_lifecycle_adapter,
)
from app.domains.assessment.grading.sandbox_runner import (
    has_claim_sandbox_executor_factory,
    register_claim_sandbox_executor_factory,
)


def _bootstrap_plugins_entrypoint(
    reset: bool = False,
    *,
    registry: HarnessRegistry | None = None,
) -> HarnessRegistry:
    from app.entrypoints.capability_plugins import bootstrap_all_plugins

    return bootstrap_all_plugins(reset=reset, registry=registry)


def _bootstrap_tools_entrypoint() -> None:
    from app.entrypoints.agent_tools_catalog import register_default_agent_tools

    register_default_agent_tools()


async def _lazy_lookup_cached_judgement(*args: Any, **kwargs: Any) -> Any:
    from app.domains.assessment.grading.cache import lookup_cached_judgement

    return await lookup_cached_judgement(*args, **kwargs)


async def _lazy_store_cached_judgement(*args: Any, **kwargs: Any) -> Any:
    from app.domains.assessment.grading.cache import store_cached_judgement

    return await store_cached_judgement(*args, **kwargs)


def _paired_device_sandbox_executor_factory(workspace_id: int) -> Any:
    async def _executor(req_payload: dict[str, Any]) -> dict[str, Any]:
        from app.domains.devices.sandbox_dispatch import dispatch_workspace_sandbox_verify

        return await dispatch_workspace_sandbox_verify(workspace_id, req_payload)

    return _executor


class _LazyExamLifecycleAdapter:
    """Defer importing `app.api.v1.exams` until an exam hook method is actually called."""

    def _resolve(self) -> Any:
        from app.entrypoints.exam_hooks_catalog import _ExamLifecycleAdapter

        return _ExamLifecycleAdapter()

    async def finalize_exam(self, session: Any, ws: Any, exam: Any, trace: Any, started_at: float) -> Any:
        return await self._resolve().finalize_exam(session, ws, exam, trace, started_at)

    async def render_exam_report(self, session: Any, ws: Any, exam_id: int) -> dict[str, Any]:
        return await self._resolve().render_exam_report(session, ws, exam_id)

    async def issue_live_exam(self, **kwargs: Any) -> dict[str, Any]:
        return await self._resolve().issue_live_exam(**kwargs)

    async def get_owned_exam(self, session: Any, ws: Any, exam_id: int, *, lock: bool = False) -> Any:
        return await self._resolve().get_owned_exam(session, ws, exam_id, lock=lock)

    def maybe_expire_exam(self, exam: Any) -> bool:
        return bool(self._resolve().maybe_expire_exam(exam))

    async def expire_or_auto_submit_exam(self, session: Any, ws: Any, exam: Any) -> Any:
        return await self._resolve().expire_or_auto_submit_exam(session, ws, exam)


def register_runtime_hooks(*, force: bool = False) -> None:
    """Register all cross-layer DI callbacks idempotently without triggering DB or eager plugin imports."""
    if force or not has_plugin_bootstrapper():
        register_plugin_bootstrapper(_bootstrap_plugins_entrypoint)
    if force or not has_tools_bootstrapper():
        register_tools_bootstrapper(_bootstrap_tools_entrypoint)
    if force or not has_grading_cache_hooks():
        register_grading_cache_hooks(_lazy_lookup_cached_judgement, _lazy_store_cached_judgement)
    if force or not has_exam_lifecycle_adapter():
        register_exam_lifecycle_adapter(_LazyExamLifecycleAdapter())
    if force or not has_claim_sandbox_executor_factory():
        register_claim_sandbox_executor_factory(_paired_device_sandbox_executor_factory)


def assemble_web_runtime() -> HarnessRegistry:
    """Idempotently assemble Web entrypoint hooks, plugins, tools, and device lookup."""
    from app.domains.devices.service import lookup_workspace_devices
    from app.entrypoints.exam_hooks_catalog import register_default_exam_hooks
    from app.platform.runtime.capabilities import set_device_lookup_hook

    register_runtime_hooks()
    register_default_exam_hooks()
    set_device_lookup_hook(lookup_workspace_devices)
    reg = ensure_plugins_bootstrapped()
    ensure_default_tools_bootstrapped()
    return reg


def assemble_worker_runtime() -> HarnessRegistry:
    """Idempotently assemble Worker entrypoint hooks, plugins, tools, and exam lifecycle adapter."""
    from app.entrypoints.exam_hooks_catalog import register_default_exam_hooks

    register_runtime_hooks()
    register_default_exam_hooks()
    reg = ensure_plugins_bootstrapped()
    ensure_default_tools_bootstrapped()
    return reg


def assemble_mcp_runtime() -> HarnessRegistry:
    """Idempotently assemble MCP stdio entrypoint hooks, plugins, tools, and coach handler."""
    from app.domains.study.mcp_coach import ensure_mcp_coach_registered

    register_runtime_hooks()
    reg = ensure_plugins_bootstrapped()
    ensure_default_tools_bootstrapped()
    ensure_mcp_coach_registered()
    return reg


__all__ = [
    "assemble_mcp_runtime",
    "assemble_web_runtime",
    "assemble_worker_runtime",
    "register_runtime_hooks",
]
