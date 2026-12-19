"""全局与多工作空间（BYOK / 共享池）LLM 供应商配置解析器。"""
from __future__ import annotations

from collections import OrderedDict
from collections.abc import Mapping
from datetime import datetime, timezone
import hashlib
import sys
import threading
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.llm.model_registry import (
    LLM_REGISTRY_SETTING_KEY,
    _extract_slot_tuple,
    _seal_context_key,
    get_llm_registry,
    mask_llm_registry_for_api,
    normalize_llm_registry_payload,
    resolve_effective_llm_config,
    save_llm_registry,
    workspace_llm_registry_key,
)
from app.ai.llm.presets import normalize_base_url
from app.platform.auth.secret_storage import SecretStorageError, open_setting
from app.platform.runtime.edge_llm_bridge import resolve_edge_daemon_llm
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.runtime.local_byok import resolve_local_byok_llm
from app.platform.runtime.profile import get_profile_defaults
from app.platform.security.outbound import ModelOutboundPolicy, OutboundPolicyError

def _pkg():
    return sys.modules[__package__]

async def _read_setting_row(session: AsyncSession | None, key: str):
    from app.models import AppSetting

    if session is not None:
        return (await session.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()
    from app.db import SessionLocal

    async with SessionLocal() as owned:
        return (await owned.execute(select(AppSetting).where(AppSetting.key == key))).scalar_one_or_none()


async def get_llm_config(*, session: AsyncSession | None = None, slot: Literal["primary", "fast"] = "primary") -> dict[str, Any]:
    """返回 {provider, api_key, base_url, model, source}; 优先请求级本机 BYOK，其次仅在 self_hosted 读库，否则读部署 .env。"""
    local_hit = resolve_local_byok_llm(slot=slot)
    if local_hit is not None:
        from app.ai.llm.model_registry import enrich_local_byok_capabilities

        return enrich_local_byok_capabilities(local_hit)
    cfg = _pkg().get_settings()
    merged = _pkg().resolve_llm_config(cfg)
    if not get_profile_defaults().allows_cloud_byok_persistence:
        from app.db import SessionLocal
        from app.platform.runtime.recovery_control import require_normal

        if session is not None:
            await require_normal(session)
        else:
            async with SessionLocal() as owned:
                await require_normal(owned)
        set_llm_config_cache(merged)
        return merged
    try:
        from app.db import SessionLocal
        from app.models import AppSetting
        from app.platform.runtime.recovery_control import require_normal

        if session is not None:
            await require_normal(session)
            row = await _read_setting_row(session, "llm")
            reg_row = await _read_setting_row(session, LLM_REGISTRY_SETTING_KEY) if row is None else None
        else:
            async with SessionLocal() as owned:
                await require_normal(owned)
                row = (await owned.execute(select(AppSetting).where(AppSetting.key == "llm"))).scalar_one_or_none()
                reg_row = (
                    (
                        await owned.execute(select(AppSetting).where(AppSetting.key == LLM_REGISTRY_SETTING_KEY))
                    ).scalar_one_or_none()
                    if row is None
                    else None
                )

        if row is not None:
            if isinstance(row.value, dict):
                merged = _pkg().resolve_llm_config(cfg, open_setting("llm", row.value))
            else:
                raise SecretStorageError()
        elif reg_row is not None and getattr(reg_row, "key", LLM_REGISTRY_SETTING_KEY) == LLM_REGISTRY_SETTING_KEY:
            if not isinstance(reg_row.value, dict):
                raise SecretStorageError()
            norm_reg = normalize_llm_registry_payload(
                open_setting(_seal_context_key(LLM_REGISTRY_SETTING_KEY), reg_row.value)
            )
            hit = _extract_slot_tuple(norm_reg, slot=slot, require_api_key=True)
            if hit is not None:
                prov, m_entry = hit
                merged = {
                    "provider": prov["provider"],
                    "base_url": prov["base_url"],
                    "model": m_entry["model"],
                    "model_id": m_entry["id"],
                    "api_key": prov["api_key"],
                    "source": "db",
                }
    except SecretStorageError:
        set_llm_config_cache({})
        record_failure(FailureCode.CONFIG_DENIED)
        raise
    except Exception:
        set_llm_config_cache({})
        record_failure(FailureCode.CONFIG_READ)
        raise SecretStorageError() from None
    set_llm_config_cache(merged)
    return merged


def set_llm_config_cache(value: dict[str, Any] | None) -> None:
    """Keep only boolean synchronous readiness hints, never a credential/config cache."""
    _pkg()._CACHE = None if value is None else {"provider": bool(value.get("provider")), "api_key": bool(value.get("api_key"))}


LLM_SHARING_SETTING_KEY = "llm_sharing"


def workspace_llm_setting_key(workspace_id: int) -> str:
    return f"ws:{workspace_id}:llm"


async def get_llm_sharing_config(*, session: AsyncSession | None = None) -> dict[str, Any]:
    """Return owner-controlled sharing policy for non-owner registered workspaces (no monetary caps)."""
    default = {"enabled": False}
    try:
        row = await _read_setting_row(session, LLM_SHARING_SETTING_KEY)
        if row and isinstance(row.value, dict):
            return {"enabled": bool(row.value.get("enabled", False))}
    except Exception:
        return default
    return default


async def get_workspace_llm_config(
    workspace_id: int | None,
    *,
    is_owner: bool = True,
    session: AsyncSession | None = None,
    slot: Literal["primary", "fast"] = "primary",
) -> dict[str, Any]:
    """Resolve effective LLM config: Browser-Local BYOK -> Edge Daemon Local Keychain -> (self_hosted DB) -> Owner/Shared .env -> none."""
    local_hit = resolve_local_byok_llm(slot=slot)
    if local_hit is not None:
        from app.ai.llm.model_registry import enrich_local_byok_capabilities

        return enrich_local_byok_capabilities(local_hit)
    edge_hit = resolve_edge_daemon_llm(workspace_id, slot=slot)
    if edge_hit is not None:
        return edge_hit
    allow_db_byok = get_profile_defaults().allows_cloud_byok_persistence
    if not allow_db_byok and workspace_id is not None:
        from app.ai.llm.model_registry import _is_eval_workspace

        if session is not None:
            allow_db_byok = await _is_eval_workspace(session, workspace_id)
        else:
            from app.db import SessionLocal

            async with SessionLocal() as owned:
                allow_db_byok = await _is_eval_workspace(owned, workspace_id)
    if workspace_id is not None and allow_db_byok:
        reg_key = workspace_llm_registry_key(workspace_id)
        try:
            reg_row = await _read_setting_row(session, reg_key)
            if reg_row is not None and not isinstance(reg_row.value, dict):
                raise SecretStorageError()
            if reg_row and isinstance(reg_row.value, dict):
                norm_reg = normalize_llm_registry_payload(
                    open_setting(_seal_context_key(reg_key), reg_row.value)
                )
                hit = _extract_slot_tuple(norm_reg, slot=slot, require_api_key=True)
                if hit is not None:
                    prov, m_entry = hit
                    return {
                        "provider": prov["provider"],
                        "base_url": prov["base_url"],
                        "model": m_entry["model"],
                        "model_id": m_entry["id"],
                        "api_key": prov["api_key"],
                        "source": "byok",
                    }
                if norm_reg.get("providers"):
                    raise SecretStorageError()
        except SecretStorageError:
            raise
        except Exception:
            raise SecretStorageError() from None

        key = workspace_llm_setting_key(workspace_id)
        try:
            row = await _read_setting_row(session, key)
            if row is not None and not isinstance(row.value, dict):
                raise SecretStorageError()
            if row and isinstance(row.value, dict):
                opened = open_setting(key, row.value)
                if opened.get("provider") and opened.get("api_key"):
                    return {
                        "provider": opened.get("provider", ""),
                        "base_url": opened.get("base_url", ""),
                        "model": opened.get("model", ""),
                        "api_key": opened.get("api_key", ""),
                        "source": "byok",
                    }
                raise SecretStorageError()
        except SecretStorageError:
            raise
        except Exception:
            raise SecretStorageError() from None

    try:
        global_cfg = await _pkg().get_llm_config(session=session, slot=slot)
    except TypeError:
        global_cfg = await _pkg().get_llm_config()
    has_global = bool(global_cfg.get("provider") and global_cfg.get("api_key"))
    if has_global:
        if is_owner:
            return {**global_cfg, "source": "owner_default"}
        sharing = await get_llm_sharing_config(session=session)
        if sharing["enabled"]:
            return {
                **global_cfg,
                "source": "shared",
            }

    return {"provider": "", "base_url": "", "model": "", "api_key": "", "source": "none"}


async def resolve_model_for_slot(
    slot: str = "primary",
    override_model_id: str | None = None,
    *,
    workspace_id: int | None = None,
    is_owner: bool = True,
) -> dict[str, Any]:
    """Convenience wrapper resolving a workspace/global model for `primary` or `fast` slot."""
    norm_slot = "fast" if slot == "fast" else "primary"
    return await resolve_effective_llm_config(
        workspace_id=workspace_id,
        slot=norm_slot,
        override_model_id=override_model_id,
        is_owner=is_owner,
    )


# --------------------------------------------------------------------------
# G8: Passive configuration integrity vs active connectivity verification
# --------------------------------------------------------------------------
LLM_CONNECTIVITY_SETTING_KEY = "llm_connectivity_probe"
DEFAULT_CONNECTIVITY_TTL_SECONDS = 86_400
_CONNECTIVITY_CACHE_MAX = 128
_CONNECTIVITY_DB_MAX = 32
_CONNECTIVITY_LOCK = threading.Lock()
_CONNECTIVITY_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()


def clear_llm_connectivity_cache() -> None:
    """Clear process-local LLM connectivity verification cache (never stores raw API keys)."""
    with _CONNECTIVITY_LOCK:
        _CONNECTIVITY_CACHE.clear()


def _normalize_probe_scope(scope: str | None) -> str:
    return (scope or "global").strip().lower() or "global"


def llm_config_fingerprint(cfg: Mapping[str, Any] | None, *, scope: str = "global") -> str:
    """Compute a non-secret SHA-256 fingerprint binding scope, provider, URL, model, and full API key digest."""
    if not isinstance(cfg, Mapping):
        return ""
    provider = str(cfg.get("provider") or "").strip().lower()
    base_url = normalize_base_url(str(cfg.get("base_url") or ""))
    model = str(cfg.get("model") or "").strip()
    api_key = str(cfg.get("api_key") or "").strip()
    if not (api_key and model and base_url):
        return ""
    norm_scope = _normalize_probe_scope(scope)
    key_hash = hashlib.sha256(api_key.encode("utf-8")).hexdigest()
    material = f"{norm_scope}|{provider}|{base_url}|{model}|{key_hash}"
    return hashlib.sha256(material.encode("utf-8")).hexdigest()


def validate_declared_llm_config(cfg: Mapping[str, Any] | None) -> tuple[bool, list[str]]:
    """Verify declared config completeness locally (key + non-empty model + valid URL). Zero network I/O."""
    if not isinstance(cfg, Mapping):
        return False, ["source", "api_key", "model", "base_url"]
    issues: list[str] = []
    source = str(cfg.get("source") or "none").strip() or "none"
    api_key = str(cfg.get("api_key") or "").strip()
    model = str(cfg.get("model") or "").strip()
    base_url = str(cfg.get("base_url") or "").strip()
    if source == "none":
        issues.append("source")
    if not api_key:
        issues.append("api_key")
    if not model:
        issues.append("model")
    if not base_url:
        issues.append("base_url")
    else:
        try:
            ModelOutboundPolicy.deployment().endpoint(base_url)
        except OutboundPolicyError:
            issues.append("invalid_base_url")
        except Exception:
            issues.append("invalid_base_url")
    return len(issues) == 0, issues


def _parse_iso_utc(raw: Any) -> datetime | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    try:
        dt = datetime.fromisoformat(raw.strip().replace("Z", "+00:00"))
    except ValueError:
        return None
    return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)


def _extract_probe_entries(raw_value: Any) -> dict[str, dict[str, Any]]:
    if not isinstance(raw_value, dict):
        return {}
    entries = raw_value.get("entries")
    if isinstance(entries, dict):
        return {str(k): dict(v) for k, v in entries.items() if isinstance(v, dict)}
    legacy_fp = raw_value.get("fingerprint")
    if isinstance(legacy_fp, str) and legacy_fp:
        return {legacy_fp: dict(raw_value)}
    return {}


async def record_llm_connectivity_result(
    cfg: Mapping[str, Any] | None,
    *,
    ok: bool,
    scope: str = "global",
    persist_db: bool = True,
    latency_ms: int | None = None,
    error_code: str | None = None,
    session: AsyncSession | None = None,
    now: datetime | None = None,
) -> dict[str, Any] | None:
    """Record an active `/test` connectivity probe result (never persists raw API keys)."""
    norm_scope = _normalize_probe_scope(scope)
    fp = llm_config_fingerprint(cfg, scope=norm_scope)
    if not fp:
        return None
    ts = now if now is not None else datetime.now(timezone.utc)
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=timezone.utc)
    record: dict[str, Any] = {
        "fingerprint": fp,
        "scope": norm_scope,
        "ok": bool(ok),
        "verified_at": ts.isoformat(),
        "latency_ms": int(latency_ms) if isinstance(latency_ms, (int, float)) else None,
        "error_code": str(error_code) if error_code else None,
    }
    with _CONNECTIVITY_LOCK:
        _CONNECTIVITY_CACHE[fp] = dict(record)
        _CONNECTIVITY_CACHE.move_to_end(fp)
        while len(_CONNECTIVITY_CACHE) > _CONNECTIVITY_CACHE_MAX:
            _CONNECTIVITY_CACHE.popitem(last=False)
    if session is not None and persist_db:
        from app.models import AppSetting

        try:
            async with session.begin_nested():
                await session.execute(
                    pg_insert(AppSetting)
                    .values(key=LLM_CONNECTIVITY_SETTING_KEY, value={"entries": {}})
                    .on_conflict_do_nothing(index_elements=[AppSetting.key])
                )
                row = (
                    await session.execute(
                        select(AppSetting).where(AppSetting.key == LLM_CONNECTIVITY_SETTING_KEY).with_for_update()
                    )
                ).scalar_one()
                entries = _extract_probe_entries(row.value)
                entries[fp] = dict(record)
                if len(entries) > _CONNECTIVITY_DB_MAX:
                    ordered = sorted(
                        entries.items(),
                        key=lambda kv: str(kv[1].get("verified_at") or ""),
                        reverse=True,
                    )
                    entries = dict(ordered[:_CONNECTIVITY_DB_MAX])
                row.value = {"entries": entries}
            await session.commit()
        except Exception:
            pass
    return record


async def inspect_llm_health(
    cfg: Mapping[str, Any] | None,
    *,
    scope: str = "global",
    session: AsyncSession | None = None,
    ttl_seconds: int = DEFAULT_CONNECTIVITY_TTL_SECONDS,
    now: datetime | None = None,
) -> dict[str, Any]:
    """Classify LLM health into `unconfigured` | `declared_only` | `connectivity_verified` with zero upstream calls."""
    declared_ok, issues = validate_declared_llm_config(cfg)
    source = str((cfg or {}).get("source") or "none").strip() or "none"
    model = str((cfg or {}).get("model") or "").strip() or None
    provider = str((cfg or {}).get("provider") or "").strip() or None

    if not declared_ok:
        return {
            "configured": False,
            "status": "unconfigured",
            "connectivity_verified": False,
            "verified_at": None,
            "last_test_ok": None,
            "last_test_latency_ms": None,
            "missing_fields": issues,
            "model": None,
            "provider": provider,
            "source": "none",
        }

    fp = llm_config_fingerprint(cfg, scope=scope)
    candidates: list[dict[str, Any]] = []
    with _CONNECTIVITY_LOCK:
        cached = _CONNECTIVITY_CACHE.get(fp)
        if isinstance(cached, dict) and cached.get("fingerprint") == fp:
            candidates.append(dict(cached))
    if session is not None:
        try:
            async with session.begin_nested():
                row = await _read_setting_row(session, LLM_CONNECTIVITY_SETTING_KEY)
            if row is not None:
                entry = _extract_probe_entries(row.value).get(fp)
                if isinstance(entry, dict) and entry.get("fingerprint") == fp:
                    candidates.append(dict(entry))
        except Exception:
            pass

    latest: dict[str, Any] | None = None
    latest_dt: datetime | None = None
    for cand in candidates:
        cand_dt = _parse_iso_utc(cand.get("verified_at"))
        if cand_dt is None:
            continue
        if latest_dt is None or cand_dt >= latest_dt:
            latest_dt = cand_dt
            latest = cand

    ref_now = now if now is not None else datetime.now(timezone.utc)
    if ref_now.tzinfo is None:
        ref_now = ref_now.replace(tzinfo=timezone.utc)

    verified = False
    verified_at_iso: str | None = None
    last_test_ok: bool | None = None
    last_test_latency_ms: int | None = None
    if latest is not None and latest_dt is not None:
        age = (ref_now - latest_dt).total_seconds()
        last_test_ok = bool(latest.get("ok"))
        last_test_latency_ms = latest.get("latency_ms") if isinstance(latest.get("latency_ms"), int) else None
        verified_at_iso = latest_dt.isoformat()
        if last_test_ok and 0 <= age <= max(1, int(ttl_seconds)):
            verified = True

    return {
        "configured": True,
        "status": "connectivity_verified" if verified else "declared_only",
        "connectivity_verified": verified,
        "verified_at": verified_at_iso if verified else None,
        "last_test_ok": last_test_ok,
        "last_test_latency_ms": last_test_latency_ms,
        "missing_fields": [],
        "model": model,
        "provider": provider,
        "source": source,
    }


