"""Transaction-aware workspace LLM adapter resolution and anti-fake-AI provenance helpers."""
from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass
from typing import Any, Literal

from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.billing import BillingScope


@dataclass(frozen=True)
class ResolvedWorkspaceLLM:
    """Immutable workspace LLM resolution result with explicit degraded reason when keyless."""

    adapter: Any | None
    cfg: dict[str, Any] | None
    active: bool
    model_id: str | None
    source: str
    degraded_reason: str | None = None


class WorkspaceBoundAdapter:
    """Thin stateless proxy binding an `AgentAdapter` to a resolved workspace config and `BillingScope`."""

    def __init__(
        self,
        inner: Any,
        *,
        cfg: Mapping[str, Any],
        workspace_id: int | None,
        session: AsyncSession | None = None,
    ) -> None:
        self._inner = inner
        self.cfg = dict(cfg)
        self.workspace_id = workspace_id
        self._session = session
        self.active = bool(self.cfg.get("provider") and self.cfg.get("api_key") and self.cfg.get("base_url"))
        self.model_id = str(self.cfg.get("model") or self.cfg.get("model_id") or "").strip() or None

    async def _effective(self) -> dict[str, Any]:
        return dict(self.cfg)

    async def _effective_for_workspace(self, _workspace_id: int, *, session: Any = None) -> dict[str, Any]:
        del session
        return dict(self.cfg)

    def _default_scope(self, operation: str) -> BillingScope | None:
        if self.workspace_id is None or self.workspace_id <= 0:
            return None
        acct = self.cfg.get("account_id")
        return BillingScope(
            int(self.workspace_id),
            operation[:160],
            account_id=acct if type(acct) is int else None,
        )

    async def complete(self, messages: Sequence[Mapping[str, Any]], **kwargs: Any) -> Any:
        eff_cfg = kwargs.pop("cfg", None) or dict(self.cfg)
        op = str(kwargs.get("span_name") or "workspace:llm")
        scope = kwargs.pop("billing_scope", None) or self._default_scope(op)
        return await self._inner.complete(messages, cfg=eff_cfg, billing_scope=scope, **kwargs)

    async def complete_structured(
        self,
        messages: Sequence[Mapping[str, Any]],
        schema: type[Any],
        **kwargs: Any,
    ) -> Any:
        eff_cfg = dict(kwargs.pop("cfg", None) or self.cfg)
        caller_max = kwargs.pop("max_tokens", None)
        raw_limit = (
            caller_max
            if (isinstance(caller_max, int) and not isinstance(caller_max, bool) and caller_max > 0)
            else eff_cfg.get("output_limit")
        )
        base_limit = raw_limit if (isinstance(raw_limit, int) and not isinstance(raw_limit, bool) and raw_limit > 0) else 4096
        eff_cfg["output_limit"] = min(32000, max(2048, base_limit))
        if (
            "thinking" not in eff_cfg
            and "thinking_mode" not in eff_cfg
            and "reasoning_effort" not in kwargs
            and "flash" in str(eff_cfg.get("model") or "").lower()
        ):
            eff_cfg["thinking"] = "disabled"
        kwargs.setdefault("timeout", 90.0)
        kwargs.setdefault("inject_schema_hint", True)
        op = str(kwargs.get("span_name") or f"structured:{getattr(schema, '__name__', 'schema')}")
        scope = kwargs.pop("billing_scope", None) or self._default_scope(op)
        return await self._inner.complete_structured(messages, schema, cfg=eff_cfg, billing_scope=scope, **kwargs)


async def resolve_workspace_owner_context(
    session: AsyncSession | None,
    workspace_id: int | None,
    *,
    default_slug: str = "personal",
) -> tuple[bool, int | None]:
    """Resolve `(is_owner, account_id)` inside caller's `AsyncSession` when available."""
    if workspace_id is None:
        return True, None

    async def _inspect(db: AsyncSession) -> tuple[bool, int | None]:
        from app.models.auth import AuthAccount
        from app.models.workspace import Workspace
        from app.platform.auth.local_credentials import tenant_workspace_ids

        ws = await db.get(Workspace, workspace_id)
        acct: AuthAccount | None = None
        if ws is not None and ws.owner_account_id is not None:
            acct = await db.get(AuthAccount, ws.owner_account_id)
        if acct is None:
            acct = (
                await db.execute(select(AuthAccount).where(AuthAccount.workspace_id == workspace_id))
            ).scalar_one_or_none()
        if acct is not None:
            return bool(acct.is_owner), int(acct.id)
        if ws is not None:
            isolated = await db.scalar(
                select(Workspace.id).where(
                    Workspace.id == workspace_id,
                    or_(
                        Workspace.id.in_(tenant_workspace_ids()),
                        Workspace.slug.like("u-%"),
                    ),
                )
            )
            if isolated is None and ws.owner_account_id is None and (
                ws.slug == default_slug or ws.slug.startswith("test-")
            ):
                return True, None
        return False, None

    try:
        if session is not None:
            return await _inspect(session)
        from app.db import SessionLocal

        async with SessionLocal() as owned:
            return await _inspect(owned)
    except Exception:
        return False, None


async def resolve_workspace_llm_adapter(
    session: AsyncSession | None,
    workspace_id: int | None,
    *,
    llm_adapter: Any = None,
    llm_config: Mapping[str, Any] | None = None,
    slot: Literal["primary", "fast"] = "primary",
) -> ResolvedWorkspaceLLM:
    """Resolve an active workspace LLM adapter transaction-safely without swallowing `llm_adapter`."""
    from app.ai.llm.adapter import AgentAdapter, get_settings, get_workspace_llm_config

    if llm_adapter is not None:
        if isinstance(llm_config, Mapping) and llm_config.get("api_key"):
            cfg = dict(llm_config)
        elif isinstance(getattr(llm_adapter, "cfg", None), Mapping) and llm_adapter.cfg.get("api_key"):
            cfg = dict(llm_adapter.cfg)
        elif hasattr(llm_adapter, "_effective"):
            try:
                eff = await llm_adapter._effective()
                cfg = dict(eff) if isinstance(eff, Mapping) else {}
            except Exception:
                cfg = dict(llm_config or {})
        else:
            cfg = dict(llm_config or {})

        explicit_active = getattr(llm_adapter, "active", None)
        has_creds = bool(cfg.get("provider") and cfg.get("api_key") and cfg.get("base_url"))
        is_active = has_creds or (explicit_active is True and hasattr(llm_adapter, "complete_structured"))
        if not is_active:
            return ResolvedWorkspaceLLM(
                adapter=None,
                cfg=None,
                active=False,
                model_id=None,
                source="explicit_inactive",
                degraded_reason="NO_ACTIVE_LLM_CREDENTIALS",
            )
        mid = (
            str(cfg.get("model") or cfg.get("model_id") or getattr(llm_adapter, "model_id", "") or "").strip()
            or "custom-adapter"
        )
        if has_creds and isinstance(llm_adapter, AgentAdapter):
            bound = WorkspaceBoundAdapter(llm_adapter, cfg=cfg, workspace_id=workspace_id, session=session)
            return ResolvedWorkspaceLLM(
                adapter=bound,
                cfg=cfg,
                active=True,
                model_id=mid,
                source=str(cfg.get("source") or "explicit"),
                degraded_reason=None,
            )
        return ResolvedWorkspaceLLM(
            adapter=llm_adapter,
            cfg=cfg or {"provider": "custom", "model": mid, "api_key": "provided", "base_url": "https://custom.local"},
            active=True,
            model_id=mid,
            source="explicit",
            degraded_reason=None,
        )

    if isinstance(llm_config, Mapping) and llm_config.get("provider") and llm_config.get("api_key") and llm_config.get("base_url"):
        cfg = dict(llm_config)
        mid = str(cfg.get("model") or cfg.get("model_id") or "").strip() or None
        bound = WorkspaceBoundAdapter(AgentAdapter(), cfg=cfg, workspace_id=workspace_id, session=session)
        return ResolvedWorkspaceLLM(
            adapter=bound,
            cfg=cfg,
            active=True,
            model_id=mid,
            source=str(cfg.get("source") or "explicit_config"),
            degraded_reason=None,
        )

    default_slug = getattr(get_settings(), "default_workspace_slug", "personal")
    is_owner, account_id = await resolve_workspace_owner_context(
        session, workspace_id, default_slug=default_slug
    )
    resolved = await get_workspace_llm_config(
        workspace_id,
        is_owner=is_owner,
        session=session,
        slot=slot,
    )
    if account_id is not None and "account_id" not in resolved:
        resolved = {**resolved, "account_id": account_id}
    if not (resolved.get("provider") and resolved.get("api_key") and resolved.get("base_url")):
        return ResolvedWorkspaceLLM(
            adapter=None,
            cfg=None,
            active=False,
            model_id=None,
            source=str(resolved.get("source") or "none"),
            degraded_reason="NO_ACTIVE_LLM_CREDENTIALS",
        )
    mid = str(resolved.get("model") or resolved.get("model_id") or "").strip() or None
    bound = WorkspaceBoundAdapter(AgentAdapter(), cfg=resolved, workspace_id=workspace_id, session=session)
    return ResolvedWorkspaceLLM(
        adapter=bound,
        cfg=resolved,
        active=True,
        model_id=mid,
        source=str(resolved.get("source") or "resolved"),
        degraded_reason=None,
    )


def extract_usage_total_tokens(usage: Mapping[str, Any] | None) -> int:
    """Count reported whole tokens only. Success alone says nothing about usage."""
    if not isinstance(usage, Mapping):
        return 0

    def count(key: str) -> int:
        value = usage.get(key)
        if isinstance(value, float) and value.is_integer():
            value = int(value)
        return value if type(value) is int and value > 0 else 0

    return count("total_tokens") or (count("prompt_tokens") + count("completion_tokens"))


def build_generation_provenance(
    *,
    active: bool,
    tokens_used: int = 0,
    model_id: str | None = None,
    degraded_reason: str | None = None,
) -> dict[str, Any]:
    """Return canonical Wave 3 anti-fake-AI provenance metadata fields."""
    if active and int(tokens_used) > 0:
        return {
            "generation_mode": "llm",
            "degraded": False,
            "degraded_reason": None,
            "tokens_used": int(tokens_used),
            "model_id": model_id,
        }
    return {
        "generation_mode": "degraded_no_llm",
        "degraded": True,
        "degraded_reason": degraded_reason or "NO_ACTIVE_LLM_CREDENTIALS",
        "tokens_used": 0,
        "model_id": model_id if degraded_reason and degraded_reason != "NO_ACTIVE_LLM_CREDENTIALS" else None,
    }


__all__ = [
    "ResolvedWorkspaceLLM",
    "WorkspaceBoundAdapter",
    "build_generation_provenance",
    "extract_usage_total_tokens",
    "resolve_workspace_llm_adapter",
    "resolve_workspace_owner_context",
]
