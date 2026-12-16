"""Request-scoped ephemeral Local BYOK context (browser-local vault -> RAM ContextVar, zero cloud DB writes)."""
from __future__ import annotations

import base64
from collections.abc import Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
import json
from typing import Any, Literal

from starlette.types import ASGIApp, Receive, Scope, Send

LOCAL_BYOK_HEADER = b"x-ib-local-model-config"
MAX_LOCAL_BYOK_HEADER_BYTES = 32 * 1024


@dataclass(frozen=True)
class LocalByokBundle:
    """In-memory ephemeral credentials supplied by the caller's local browser for a single request."""

    llm: dict[str, Any] | None = None
    fast_llm: dict[str, Any] | None = None
    models: tuple[dict[str, Any], ...] = ()
    tts: dict[str, Any] | None = None
    asr: dict[str, Any] | None = None


_LOCAL_BYOK_CTX: ContextVar[LocalByokBundle | None] = ContextVar("ib_local_byok_bundle", default=None)


def _clean_str(value: Any, *, max_len: int = 2048) -> str:
    if not isinstance(value, str):
        return ""
    return value.strip()[:max_len]


def _normalize_caps(raw: Any) -> dict[str, bool]:
    if not isinstance(raw, Mapping):
        return {"vision": False, "native_pdf": False, "reasoning": False}
    return {
        "vision": bool(raw.get("vision", False)),
        "native_pdf": bool(raw.get("native_pdf", False)),
        "reasoning": bool(raw.get("reasoning", False)),
    }


def _normalize_llm_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    provider = _clean_str(raw.get("provider"), max_len=64).lower()
    base_url = _clean_str(raw.get("base_url"), max_len=512).rstrip("/")
    model = _clean_str(raw.get("model"), max_len=160)
    api_key = _clean_str(raw.get("api_key"), max_len=4096)
    if not (provider and base_url and model and api_key):
        return None
    provider_id = _clean_str(raw.get("provider_id") or provider, max_len=64).lower() or provider
    model_id = _clean_str(raw.get("model_id") or f"local::{provider_id}::{model}", max_len=240)
    label = _clean_str(raw.get("label") or model, max_len=160) or model
    caps = _normalize_caps(raw.get("capabilities"))
    return {
        "provider": provider,
        "provider_id": provider_id,
        "base_url": base_url,
        "model": model,
        "model_id": model_id,
        "label": label,
        "api_key": api_key,
        "capabilities": caps,
        "vision": caps["vision"],
        "native_pdf": caps["native_pdf"],
        "reasoning": caps["reasoning"],
        "source": "local_byok",
        "storage": "browser_local",
    }


def _normalize_tts_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    provider = _clean_str(raw.get("provider"), max_len=64).lower()
    base_url = _clean_str(raw.get("base_url"), max_len=512).rstrip("/")
    model = _clean_str(raw.get("model"), max_len=160)
    api_key = _clean_str(raw.get("api_key"), max_len=4096)
    if not (provider and api_key):
        return None
    return {
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "voice": _clean_str(raw.get("voice"), max_len=128),
        "voice_secondary": _clean_str(raw.get("voice_secondary"), max_len=128),
        "instructions": _clean_str(raw.get("instructions"), max_len=1024),
        "api_key": api_key,
        "source": "local_byok",
        "storage": "browser_local",
    }


def _normalize_asr_entry(raw: Any) -> dict[str, Any] | None:
    if not isinstance(raw, Mapping):
        return None
    provider = _clean_str(raw.get("provider"), max_len=64).lower()
    base_url = _clean_str(raw.get("base_url"), max_len=512).rstrip("/")
    model = _clean_str(raw.get("model"), max_len=160)
    api_key = _clean_str(raw.get("api_key"), max_len=4096)
    if not (provider and api_key):
        return None
    return {
        "provider": provider,
        "base_url": base_url,
        "model": model,
        "api_key": api_key,
        "source": "local_byok",
        "storage": "browser_local",
    }


def parse_local_byok_header(raw_header: str | bytes | None) -> LocalByokBundle | None:
    """Decode Base64-UTF8 JSON header into an ephemeral in-memory `LocalByokBundle`."""
    if not raw_header:
        return None
    raw_bytes = raw_header.encode("ascii", errors="ignore") if isinstance(raw_header, str) else raw_header
    raw_bytes = raw_bytes.strip()
    if not raw_bytes or len(raw_bytes) > MAX_LOCAL_BYOK_HEADER_BYTES:
        return None
    try:
        decoded = base64.b64decode(raw_bytes, validate=False).decode("utf-8")
        payload = json.loads(decoded)
    except Exception:
        return None
    if not isinstance(payload, Mapping):
        return None

    llm = _normalize_llm_entry(payload.get("llm"))
    fast_llm = _normalize_llm_entry(payload.get("fast_llm"))
    models_raw = payload.get("models")
    # Named slots take precedence over any repeated catalogue entries. The first
    # model shown by the browser picker is also its default.
    if llm and fast_llm and llm["model_id"] == fast_llm["model_id"]:
        fast_llm = llm
    models_by_id = {m["model_id"]: m for m in (llm, fast_llm) if m is not None}
    if isinstance(models_raw, list):
        for item in models_raw[:24]:
            norm = _normalize_llm_entry(item)
            if norm:
                models_by_id.setdefault(norm["model_id"], norm)
    models_list = list(models_by_id.values())
    if llm is None and models_list:
        llm = models_list[0]

    tts = _normalize_tts_entry(payload.get("tts"))
    asr = _normalize_asr_entry(payload.get("asr"))
    if not (llm or fast_llm or models_list or tts or asr):
        return None
    return LocalByokBundle(
        llm=llm,
        fast_llm=fast_llm,
        models=tuple(models_list),
        tts=tts,
        asr=asr,
    )


def get_request_local_byok() -> LocalByokBundle | None:
    return _LOCAL_BYOK_CTX.get()


@contextmanager
def bind_local_byok(bundle: LocalByokBundle | None) -> Iterator[None]:
    token = _LOCAL_BYOK_CTX.set(bundle)
    try:
        yield
    finally:
        _LOCAL_BYOK_CTX.reset(token)


def resolve_local_byok_llm(
    *,
    slot: Literal["primary", "fast"] = "primary",
    override_model_id: str | None = None,
) -> dict[str, Any] | None:
    bundle = _LOCAL_BYOK_CTX.get()
    if bundle is None:
        return None
    clean_override = (override_model_id or "").strip()
    if clean_override:
        bare = clean_override.split("::")[-1].strip()
        for entry in bundle.models:
            if entry["model_id"] == clean_override or entry["model"] == clean_override or f"{entry['provider_id']}::{entry['model']}" == clean_override:
                return {**entry, "slot": slot}
        if "::" not in clean_override or clean_override.startswith("local::"):
            for entry in bundle.models:
                if bare and entry["model"] == bare:
                    return {**entry, "slot": slot}
        # Explicit override targets a non-matching model (e.g. edge::, server::, or another provider::model):
        # do not silently hijack it with the default browser-local model.
        return None
    if slot == "fast" and bundle.fast_llm is not None:
        return {**bundle.fast_llm, "slot": "fast"}
    if bundle.llm is not None:
        return {**bundle.llm, "slot": slot}
    if bundle.models:
        return {**bundle.models[0], "slot": slot}
    return None


def resolve_local_byok_tts() -> dict[str, Any] | None:
    bundle = _LOCAL_BYOK_CTX.get()
    return dict(bundle.tts) if bundle and bundle.tts else None


def resolve_local_byok_asr() -> dict[str, Any] | None:
    bundle = _LOCAL_BYOK_CTX.get()
    return dict(bundle.asr) if bundle and bundle.asr else None


def list_local_byok_models_masked() -> list[dict[str, Any]]:
    """Return non-secret descriptors for browser-local BYOK models (never exposes api_key)."""
    bundle = _LOCAL_BYOK_CTX.get()
    if bundle is None:
        return []
    out: list[dict[str, Any]] = []
    for entry in bundle.models:
        out.append(
            {
                "id": entry["model_id"],
                "model": entry["model"],
                "label": entry["label"],
                "enabled": True,
                "capabilities": dict(entry["capabilities"]),
                "provider_id": entry["provider_id"],
                "provider": entry["provider"],
                "provider_name": entry["provider"],
                "has_key": True,
                "storage": "browser_local",
                "transport": "browser_local",
            }
        )
    return out


class LocalByokMiddleware:
    """ASGI middleware binding ephemeral browser-local BYOK credentials strictly to request RAM."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return
        raw_val: bytes | None = None
        for name, value in scope.get("headers") or ():
            if name.lower() == LOCAL_BYOK_HEADER:
                raw_val = value
                break
        bundle = parse_local_byok_header(raw_val)
        token = _LOCAL_BYOK_CTX.set(bundle)
        try:
            await self.app(scope, receive, send)
        finally:
            _LOCAL_BYOK_CTX.reset(token)


__all__ = [
    "LOCAL_BYOK_HEADER",
    "LocalByokBundle",
    "LocalByokMiddleware",
    "bind_local_byok",
    "get_request_local_byok",
    "list_local_byok_models_masked",
    "parse_local_byok_header",
    "resolve_local_byok_asr",
    "resolve_local_byok_llm",
    "resolve_local_byok_tts",
]
