"""Encrypted local RAG provider settings and live connectivity probe.

Topology contract:
- Cloud multi-tenant (`allows_cloud_byok_persistence=False`): strictly platform env-managed, read-only status.
- Local self-hosted (`allows_cloud_byok_persistence=True`): encrypted in local `AppSetting("rag:providers")`,
  shared across request queries and background ingest/reindex jobs.
"""
from __future__ import annotations

import logging
import os
import time
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.rag.providers.registry import (
    get_local_rag_override,
    get_optional_embedding_provider,
    get_optional_rerank_provider,
    set_local_rag_override,
)
from app.ai.rag.providers.remote_http import (
    HttpRerankProvider,
    OpenAICompatibleEmbeddingProvider,
    RemoteRagUnavailableError,
    _SILICONFLOW_DEFAULT_BASE_URL,
)
from app.ai.rag.reindex_jobs import (
    cancel_workspace_reindex,
    get_reindex_status,
    idle_reindex_status,
    spawn_workspace_reindex,
    workspace_doc_counts,
)
from app.models import AppSetting
from app.platform.auth.secret_storage import open_setting, seal_setting
from app.platform.runtime.profile import get_profile_defaults
from app.platform.security.outbound import OutboundPolicyError, validate_model_url

log = logging.getLogger(__name__)

RAG_SETTING_KEY = "rag:providers"
DEFAULT_SILICONFLOW_BASE_URL = _SILICONFLOW_DEFAULT_BASE_URL
DEFAULT_EMBED_MODEL = "Qwen/Qwen3-Embedding-4B"
DEFAULT_EMBED_DIM = 512
DEFAULT_RERANK_MODEL = "Qwen/Qwen3-Reranker-4B"


class RagSettingsError(Exception):
    def __init__(self, status_code: int, code: str, message: str):
        super().__init__(message)
        self.status_code = status_code
        self.code = code
        self.message = message


def mask_api_key(key: str | None) -> str | None:
    raw = (key or "").strip()
    if not raw:
        return None
    if len(raw) <= 8:
        return "•" * len(raw)
    prefix = raw[:6] if raw.startswith("sk-") else raw[:4]
    return f"{prefix}••••••••••••{raw[-4:]}"


def _is_siliconflow_url(url: str) -> bool:
    parsed = urlparse((url or "").strip())
    return (parsed.hostname or "").lower() == "api.siliconflow.cn"


def _url_origin(url: str) -> tuple[str, str, int | None]:
    parsed = urlparse((url or "").strip())
    scheme = (parsed.scheme or "").lower()
    host = (parsed.hostname or "").lower()
    try:
        port = parsed.port
    except ValueError as exc:
        raise RagSettingsError(422, "INVALID_BASE_URL", "接口地址端口格式无效，请检查后重试。") from exc
    if port is None:
        port = 443 if scheme == "https" else (80 if scheme == "http" else None)
    return scheme, host, port


def _detect_provider_id(base_url: str) -> str:
    val = (base_url or "").strip()
    if not val or _is_siliconflow_url(val):
        return "siliconflow"
    return "custom"


def _env_rag_snapshot() -> dict[str, Any]:
    sf_key = os.environ.get("SILICONFLOW_API_KEY", "").strip()
    embed_key = os.environ.get("RAG_EMBEDDING_API_KEY", "").strip()
    api_key = embed_key or sf_key
    raw_base_url = os.environ.get("RAG_EMBEDDING_BASE_URL", "").strip()
    effective_url = raw_base_url or DEFAULT_SILICONFLOW_BASE_URL
    default_embed = DEFAULT_EMBED_MODEL if _is_siliconflow_url(effective_url) else "BAAI/bge-m3"
    embed_model = os.environ.get("RAG_EMBEDDING_MODEL", default_embed).strip() or default_embed
    rerank_model = os.environ.get("RAG_RERANK_MODEL", DEFAULT_RERANK_MODEL).strip()
    dim = int(os.environ.get("RAG_EMBEDDING_DIM", str(DEFAULT_EMBED_DIM)))
    configured = bool(api_key or raw_base_url)
    return {
        "mode": "remote" if configured else "lexical_only",
        "api_key": api_key,
        "base_url": effective_url,
        "embedding_model": embed_model,
        "embedding_dim": dim,
        "rerank_model": rerank_model,
        "configured": configured,
    }


async def _read_stored_rag_setting(session: AsyncSession) -> dict[str, Any] | None:
    row = await session.get(AppSetting, RAG_SETTING_KEY)
    if row is None:
        return None
    try:
        opened = open_setting(RAG_SETTING_KEY, row.value)
        return dict(opened) if isinstance(opened, dict) else None
    except Exception as exc:
        log.warning("rag_setting_decrypt_failed err=%s", type(exc).__name__)
        return None


async def load_local_rag_settings_into_runtime(session: AsyncSession) -> None:
    """Restore local self-hosted RAG config from encrypted AppSetting into runtime registry."""
    if not get_profile_defaults().allows_rag_provider_override:
        set_local_rag_override(None)
        return
    stored = await _read_stored_rag_setting(session)
    if stored is not None:
        set_local_rag_override(stored)


async def serialize_rag_settings(
    session: AsyncSession, workspace_id: int, *, is_owner: bool = True
) -> dict[str, Any]:
    profile_editable = bool(get_profile_defaults().allows_rag_provider_override)
    if not profile_editable or not is_owner:
        stored = await _read_stored_rag_setting(session) if profile_editable else None
        if stored is not None:
            mode = str(stored.get("mode") or "remote").strip().lower()
            configured = mode != "lexical_only"
            active_mode = "remote" if configured else "lexical_only"
        else:
            env = _env_rag_snapshot()
            configured = bool(env["configured"])
            active_mode = "remote" if configured else "lexical_only"
        doc_count, _ = await workspace_doc_counts(session, workspace_id, None)
        return {
            "editable": False,
            "deployment_mode": "local_self_hosted" if profile_editable else "cloud_managed",
            "active_mode": active_mode,
            "configured": configured,
            "doc_count": doc_count,
            "stale_doc_count": 0,
            "reindex": idle_reindex_status(),
        }

    stored = await _read_stored_rag_setting(session)
    if stored is not None and get_local_rag_override() is None:
        set_local_rag_override(stored)

    if stored is not None:
        mode = str(stored.get("mode") or "remote").strip().lower()
        if mode == "lexical_only":
            active_mode = "lexical_only"
            configured = False
            base_url = DEFAULT_SILICONFLOW_BASE_URL
            embed_model = DEFAULT_EMBED_MODEL
            embed_dim = DEFAULT_EMBED_DIM
            rerank_model = DEFAULT_RERANK_MODEL
            api_key = ""
            source = "local_setting"
        else:
            active_mode = "remote"
            configured = True
            base_url = str(stored.get("base_url") or DEFAULT_SILICONFLOW_BASE_URL).strip()
            embed_model = str(stored.get("embedding_model") or DEFAULT_EMBED_MODEL).strip()
            embed_dim = int(stored.get("embedding_dim") or DEFAULT_EMBED_DIM)
            rerank_model = str(stored.get("rerank_model") or "").strip()
            api_key = str(stored.get("api_key") or "").strip()
            source = "local_setting"
    else:
        env = _env_rag_snapshot()
        active_mode = env["mode"]
        configured = bool(env["configured"])
        base_url = env["base_url"]
        embed_model = env["embedding_model"]
        embed_dim = env["embedding_dim"]
        rerank_model = env["rerank_model"]
        api_key = env["api_key"]
        source = "env" if configured else "none"

    active_embed = get_optional_embedding_provider()
    active_rerank = get_optional_rerank_provider()
    doc_count, stale_ids = await workspace_doc_counts(
        session,
        workspace_id,
        active_embed.model_id if active_embed is not None else None,
    )
    return {
        "editable": True,
        "deployment_mode": "local_self_hosted",
        "active_mode": active_mode,
        "configured": configured,
        "provider": _detect_provider_id(base_url),
        "base_url": base_url,
        "embedding_model": embed_model,
        "embedding_dim": embed_dim,
        "rerank_model": rerank_model,
        "rerank_active": active_rerank is not None,
        "api_key_masked": mask_api_key(api_key),
        "has_saved_key": bool(api_key),
        "source": source,
        "doc_count": doc_count,
        "stale_doc_count": len(stale_ids),
        "reindex": get_reindex_status(workspace_id),
        "defaults": {
            "base_url": DEFAULT_SILICONFLOW_BASE_URL,
            "embedding_model": DEFAULT_EMBED_MODEL,
            "embedding_dim": DEFAULT_EMBED_DIM,
            "rerank_model": DEFAULT_RERANK_MODEL,
        },
    }


def _ensure_local_editable() -> None:
    if not get_profile_defaults().allows_rag_provider_override:
        raise RagSettingsError(
            400,
            "CLOUD_BYOK_STORAGE_DISABLED",
            "云端环境由平台统一配置资料搜索增强，无需也不支持保存个人密钥。",
        )


def _normalize_base_url(raw: str | None) -> str:
    val = (raw or "").strip().rstrip("/")
    return val or DEFAULT_SILICONFLOW_BASE_URL


async def _validate_base_url_or_raise(base_url: str) -> None:
    try:
        await validate_model_url(f"{base_url}/embeddings")
    except OutboundPolicyError as exc:
        raise RagSettingsError(
            422,
            "INVALID_BASE_URL",
            "接口地址格式无效或被安全策略拦截，请检查后重试。",
        ) from exc


def _resolve_input_params(
    stored: dict[str, Any] | None,
    *,
    api_key: str | None,
    base_url: str | None,
    embedding_model: str | None,
    rerank_model: str | None,
    embedding_dim: int | None,
) -> tuple[str, str, str, str, int]:
    prev_remote = stored if (stored is not None and stored.get("mode") != "lexical_only") else None
    prev_url = _normalize_base_url((prev_remote or {}).get("base_url")) if prev_remote is not None else None
    prev_key = str((prev_remote or {}).get("api_key") or "").strip()
    env_key = _env_rag_snapshot()["api_key"]

    clean_url = _normalize_base_url(base_url or (prev_remote or {}).get("base_url"))
    is_sf = _is_siliconflow_url(clean_url)
    same_prev_origin = bool(prev_url is not None and _url_origin(clean_url) == _url_origin(prev_url))
    allow_env_fallback = bool(
        stored is None and is_sf and _url_origin(clean_url) == _url_origin(DEFAULT_SILICONFLOW_BASE_URL)
    )
    resolved_key = (
        (api_key or "").strip()
        or (prev_key if same_prev_origin else "")
        or (env_key if allow_env_fallback else "")
    )
    if is_sf and not resolved_key:
        raise RagSettingsError(422, "API_KEY_REQUIRED", "请先粘贴你的硅基流动密钥。")

    default_embed = DEFAULT_EMBED_MODEL if is_sf else "BAAI/bge-m3"
    clean_embed = (
        (embedding_model or (prev_remote or {}).get("embedding_model") or default_embed).strip()
        or default_embed
    )
    if rerank_model is not None:
        clean_rerank = rerank_model.strip()
    elif prev_remote is not None and "rerank_model" in prev_remote:
        clean_rerank = str(prev_remote.get("rerank_model") or "").strip()
    else:
        clean_rerank = DEFAULT_RERANK_MODEL
    clean_dim = int(embedding_dim or (prev_remote or {}).get("embedding_dim") or DEFAULT_EMBED_DIM)
    if clean_dim not in (512, 1024):
        clean_dim = DEFAULT_EMBED_DIM
    return clean_url, resolved_key, clean_embed, clean_rerank, clean_dim


async def save_local_rag_settings(
    session: AsyncSession,
    workspace_id: int,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    embedding_model: str | None = None,
    rerank_model: str | None = None,
    embedding_dim: int | None = None,
) -> dict[str, Any]:
    _ensure_local_editable()
    stored = await _read_stored_rag_setting(session)
    clean_url, resolved_key, clean_embed, clean_rerank, clean_dim = _resolve_input_params(
        stored,
        api_key=api_key,
        base_url=base_url,
        embedding_model=embedding_model,
        rerank_model=rerank_model,
        embedding_dim=embedding_dim,
    )
    await _validate_base_url_or_raise(clean_url)

    payload = {
        "mode": "remote",
        "base_url": clean_url,
        "api_key": resolved_key,
        "embedding_model": clean_embed,
        "embedding_dim": clean_dim,
        "rerank_model": clean_rerank,
    }
    sealed = seal_setting(RAG_SETTING_KEY, payload)
    row = await session.get(AppSetting, RAG_SETTING_KEY)
    if row is None:
        session.add(AppSetting(key=RAG_SETTING_KEY, value=sealed))
    else:
        row.value = sealed
    await session.commit()

    set_local_rag_override(payload)

    _, stale_ids = await workspace_doc_counts(session, workspace_id, clean_embed)
    if stale_ids:
        spawn_workspace_reindex(workspace_id, clean_embed, stale_ids)

    return await serialize_rag_settings(session, workspace_id)


async def reset_local_rag_settings(session: AsyncSession, workspace_id: int) -> dict[str, Any]:
    _ensure_local_editable()
    cancel_workspace_reindex(workspace_id, clear_status=True)
    payload = {"mode": "lexical_only"}
    sealed = seal_setting(RAG_SETTING_KEY, payload)
    row = await session.get(AppSetting, RAG_SETTING_KEY)
    if row is None:
        session.add(AppSetting(key=RAG_SETTING_KEY, value=sealed))
    else:
        row.value = sealed
    await session.commit()
    set_local_rag_override(payload)
    return await serialize_rag_settings(session, workspace_id)


def _friendly_probe_error(exc: Exception) -> str:
    if isinstance(exc, httpx.HTTPStatusError):
        code = exc.response.status_code
        if code in (401, 403):
            return "密钥无效或已失效，请检查后重新粘贴。"
        if code == 404:
            return "接口地址或模型名称不存在，请检查更多设置。"
        if code == 429:
            return "请求过于频繁或账户额度不足，请稍后重试。"
        return f"远端服务返回异常（HTTP {code}），请稍后重试。"
    if isinstance(exc, (httpx.TimeoutException, TimeoutError)):
        return "连接超时，请检查网络或接口地址。"
    if isinstance(exc, RemoteRagUnavailableError):
        return "远端服务暂不可用，请检查密钥与接口地址。"
    return f"连接测试失败：{type(exc).__name__}"


async def test_rag_connection(
    session: AsyncSession,
    workspace_id: int,
    *,
    api_key: str | None = None,
    base_url: str | None = None,
    embedding_model: str | None = None,
    rerank_model: str | None = None,
    embedding_dim: int | None = None,
) -> dict[str, Any]:
    _ensure_local_editable()
    stored = await _read_stored_rag_setting(session)
    clean_url, resolved_key, clean_embed, clean_rerank, clean_dim = _resolve_input_params(
        stored,
        api_key=api_key,
        base_url=base_url,
        embedding_model=embedding_model,
        rerank_model=rerank_model,
        embedding_dim=embedding_dim,
    )
    await _validate_base_url_or_raise(clean_url)

    embedder = OpenAICompatibleEmbeddingProvider(
        base_url=clean_url,
        api_key=resolved_key,
        model_id=clean_embed,
        dim=clean_dim,
        query_timeout=8.0,
    )
    t0 = time.perf_counter()
    try:
        vec = await embedder.embed_query("面试资料搜索连通性检测")
        if not vec or all(v == 0.0 for v in vec):
            raise RagSettingsError(502, "EMPTY_EMBEDDING", "服务返回了空结果，请检查模型名称。")
        rerank_ok = False
        if clean_rerank:
            reranker = HttpRerankProvider(
                base_url=clean_url,
                api_key=resolved_key,
                model_id=clean_rerank,
                timeout=6.0,
                wall_budget=8.0,
                max_retries=0,
            )
            scores = await reranker.rerank("面试资料搜索", ["面试资料搜索连通性检测", "无关天气预报"])
            rerank_ok = bool(scores)
    except RagSettingsError:
        raise
    except Exception as exc:
        raise RagSettingsError(502, "RAG_PROBE_FAILED", _friendly_probe_error(exc)) from exc

    latency_ms = max(1, int((time.perf_counter() - t0) * 1000))
    return {
        "ok": True,
        "latency_ms": latency_ms,
        "embed_dim": len(vec),
        "embedding_model": clean_embed,
        "rerank_model": clean_rerank or None,
        "rerank_ok": rerank_ok,
    }
