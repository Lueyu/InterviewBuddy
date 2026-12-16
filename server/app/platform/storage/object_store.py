"""Ephemeral media ObjectStore abstraction (`LocalDiskObjectStore` + pure `httpx` HMAC-SHA1 `OssObjectStore`)."""
from __future__ import annotations

import base64
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from email.utils import formatdate
import hashlib
import hmac
import json
import os
from uuid import UUID
from pathlib import Path, PurePosixPath
import tempfile
from typing import Any, Protocol, runtime_checkable
from urllib.parse import quote, urlsplit

import httpx

from app.platform.runtime.profile import get_profile_defaults

DEFAULT_PODCAST_TTL_DAYS = 30
_TEST_STORE: ObjectStore | None = None


@dataclass(frozen=True)
class StoredObjectMeta:
    key: str
    size_bytes: int
    content_type: str
    created_at: datetime
    expires_at: datetime | None = None
    etag: str | None = None


@runtime_checkable
class ObjectStore(Protocol):
    async def put(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        ttl_days: int | None = None,
    ) -> StoredObjectMeta: ...

    async def get(self, key: str) -> bytes | None: ...

    async def head(self, key: str) -> StoredObjectMeta | None: ...

    async def delete(self, key: str) -> bool: ...

    async def sweep_expired(self, now: datetime | None = None) -> int: ...


def normalize_object_key(key: str) -> str:
    """Validate and normalize relative POSIX object key, rejecting traversal or absolute paths."""
    raw = (key or "").strip()
    if not raw or "\x00" in raw or "\\" in raw or raw.startswith("/"):
        raise ValueError(f"Invalid object key: {key!r}")
    parts = PurePosixPath(raw).parts
    if not parts or any(p in ("", ".", "..") or ":" in p for p in parts):
        raise ValueError(f"Unsafe object key: {key!r}")
    return "/".join(parts)


def podcast_audio_object_key(workspace_id: int, episode_id: int, *, revision: UUID | None = None) -> str:
    suffix = f"-{revision.hex}" if revision is not None else ""
    return f"podcasts/ws-{int(workspace_id)}/ep-{int(episode_id)}{suffix}.mp3"


def _parse_iso_dt(raw: str | None) -> datetime | None:
    if not raw:
        return None
    try:
        dt = datetime.fromisoformat(raw)
        return dt if dt.tzinfo is not None else dt.replace(tzinfo=timezone.utc)
    except ValueError:
        return None


def _is_expired(expires_at: datetime | None, now: datetime | None = None) -> bool:
    if expires_at is None:
        return False
    ref = now or datetime.now(timezone.utc)
    return expires_at <= ref


class LocalDiskObjectStore:
    """Self-hosted / local object store backed by workspace directory + `.meta.json` TTL sidecars."""

    def __init__(self, root: str | Path) -> None:
        self.root = Path(root).resolve()
        self.root.mkdir(parents=True, exist_ok=True)

    def _resolve_paths(self, key: str) -> tuple[str, Path, Path]:
        norm = normalize_object_key(key)
        payload_path = (self.root / norm).resolve()
        if not payload_path.is_relative_to(self.root) or payload_path == self.root:
            raise ValueError(f"Object key escapes store root: {key!r}")
        meta_path = Path(f"{payload_path}.meta.json")
        return norm, payload_path, meta_path

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        ttl_days: int | None = None,
    ) -> StoredObjectMeta:
        norm, payload_path, meta_path = self._resolve_paths(key)
        payload_path.parent.mkdir(parents=True, exist_ok=True)
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=int(ttl_days))) if ttl_days is not None else None
        etag = hashlib.sha256(data).hexdigest()[:32]

        fd_data, tmp_data = tempfile.mkstemp(prefix=".obj-", dir=payload_path.parent)
        try:
            with os.fdopen(fd_data, "wb") as f:
                f.write(data)
            os.replace(tmp_data, payload_path)
        except Exception:
            if os.path.exists(tmp_data):
                os.unlink(tmp_data)
            raise

        meta_obj = {
            "key": norm,
            "size_bytes": len(data),
            "content_type": content_type,
            "created_at": now.isoformat(),
            "expires_at": expires_at.isoformat() if expires_at is not None else None,
            "etag": etag,
        }
        fd_meta, tmp_meta = tempfile.mkstemp(prefix=".meta-", dir=meta_path.parent)
        try:
            with os.fdopen(fd_meta, "w", encoding="utf-8") as f:
                json.dump(meta_obj, f, ensure_ascii=False)
            os.replace(tmp_meta, meta_path)
        except Exception:
            if os.path.exists(tmp_meta):
                os.unlink(tmp_meta)
            raise

        return StoredObjectMeta(
            key=norm,
            size_bytes=len(data),
            content_type=content_type,
            created_at=now,
            expires_at=expires_at,
            etag=etag,
        )

    def _read_meta(self, key: str, meta_path: Path, payload_path: Path) -> StoredObjectMeta | None:
        if not payload_path.is_file():
            return None
        if not meta_path.is_file():
            st = payload_path.stat()
            return StoredObjectMeta(
                key=key,
                size_bytes=st.st_size,
                content_type="application/octet-stream",
                created_at=datetime.fromtimestamp(st.st_mtime, tz=timezone.utc),
                expires_at=None,
            )
        try:
            raw = json.loads(meta_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        expires_at = _parse_iso_dt(raw.get("expires_at"))
        if _is_expired(expires_at):
            return None
        return StoredObjectMeta(
            key=str(raw.get("key") or key),
            size_bytes=int(raw.get("size_bytes") or payload_path.stat().st_size),
            content_type=str(raw.get("content_type") or "application/octet-stream"),
            created_at=_parse_iso_dt(raw.get("created_at")) or datetime.now(timezone.utc),
            expires_at=expires_at,
            etag=raw.get("etag"),
        )

    async def head(self, key: str) -> StoredObjectMeta | None:
        norm, payload_path, meta_path = self._resolve_paths(key)
        return self._read_meta(norm, meta_path, payload_path)

    async def get(self, key: str) -> bytes | None:
        norm, payload_path, meta_path = self._resolve_paths(key)
        meta = self._read_meta(norm, meta_path, payload_path)
        if meta is None:
            return None
        try:
            return payload_path.read_bytes()
        except OSError:
            return None

    async def delete(self, key: str) -> bool:
        _norm, payload_path, meta_path = self._resolve_paths(key)
        existed = payload_path.exists() or meta_path.exists()
        for p in (payload_path, meta_path):
            try:
                p.unlink()
            except FileNotFoundError:
                pass
        return existed

    async def sweep_expired(self, now: datetime | None = None) -> int:
        ref = now or datetime.now(timezone.utc)
        removed = 0
        for meta_file in sorted(self.root.rglob("*.meta.json")):
            try:
                raw = json.loads(meta_file.read_text(encoding="utf-8"))
            except (OSError, ValueError):
                continue
            expires_at = _parse_iso_dt(raw.get("expires_at"))
            if not _is_expired(expires_at, now=ref):
                continue
            payload_file = Path(str(meta_file)[: -len(".meta.json")])
            for target in (payload_file, meta_file):
                try:
                    target.unlink()
                except FileNotFoundError:
                    pass
            removed += 1
        return removed


def sign_oss_headers(
    *,
    method: str,
    bucket: str,
    object_key: str,
    access_key_id: str,
    access_key_secret: str,
    content_type: str = "",
    content_md5: str = "",
    oss_headers: dict[str, str] | None = None,
    date_gmt: str | None = None,
) -> dict[str, str]:
    """Build Alibaba Cloud OSS REST API HMAC-SHA1 headers (ADR 0003 pure httpx, zero vendor SDK)."""
    date_val = date_gmt or formatdate(usegmt=True)
    clean_oss = {k.strip().lower(): str(v).strip() for k, v in (oss_headers or {}).items() if k.lower().startswith("x-oss-")}
    canonical_oss = "".join(f"{k}:{clean_oss[k]}\n" for k in sorted(clean_oss))
    canonical_res = f"/{bucket}/{object_key.lstrip('/')}"
    string_to_sign = f"{method.upper()}\n{content_md5}\n{content_type}\n{date_val}\n{canonical_oss}{canonical_res}"
    sig = base64.b64encode(
        hmac.new(access_key_secret.encode("utf-8"), string_to_sign.encode("utf-8"), hashlib.sha1).digest()
    ).decode("ascii")
    headers: dict[str, str] = {
        "Date": date_val,
        "Authorization": f"OSS {access_key_id}:{sig}",
    }
    if content_type:
        headers["Content-Type"] = content_type
    if content_md5:
        headers["Content-MD5"] = content_md5
    headers.update(clean_oss)
    return headers


class OssObjectStore:
    """Alibaba Cloud OSS ObjectStore implemented with pure `httpx` + OSS HMAC-SHA1 signing."""

    def __init__(
        self,
        *,
        endpoint: str,
        bucket: str,
        access_key_id: str,
        access_key_secret: str,
        prefix: str = "",
        timeout: float = 30.0,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        clean_ep = endpoint.strip().rstrip("/")
        parts = urlsplit(clean_ep)
        if parts.scheme not in {"https", "http"} or not parts.netloc:
            raise ValueError(f"Invalid OSS endpoint: {endpoint!r}")
        if parts.scheme != "https" and transport is None:
            raise ValueError("OSS endpoint must use HTTPS in production")
        if not bucket.strip() or not access_key_id.strip() or not access_key_secret.strip():
            raise ValueError("OSS bucket and credentials must be non-empty")

        self.scheme = parts.scheme
        self.host = parts.netloc
        self.bucket = bucket.strip()
        self.access_key_id = access_key_id.strip()
        self.access_key_secret = access_key_secret.strip()
        self.prefix = prefix.strip("/")
        self.timeout = float(timeout)
        self.transport = transport

    def _full_key(self, key: str) -> str:
        norm = normalize_object_key(key)
        return f"{self.prefix}/{norm}" if self.prefix else norm

    def _object_url(self, full_key: str) -> str:
        encoded = "/".join(quote(part, safe="") for part in full_key.split("/"))
        host = self.host if self.host.startswith(f"{self.bucket}.") else f"{self.bucket}.{self.host}"
        return f"{self.scheme}://{host}/{encoded}"

    def _client(self) -> httpx.AsyncClient:
        kwargs: dict[str, Any] = {"timeout": self.timeout, "follow_redirects": False}
        if self.transport is not None:
            kwargs["transport"] = self.transport
        return httpx.AsyncClient(**kwargs)

    async def put(
        self,
        key: str,
        data: bytes,
        *,
        content_type: str = "application/octet-stream",
        ttl_days: int | None = None,
    ) -> StoredObjectMeta:
        full_key = self._full_key(key)
        now = datetime.now(timezone.utc)
        expires_at = (now + timedelta(days=int(ttl_days))) if ttl_days is not None else None
        oss_headers = {"x-oss-meta-expires-at": expires_at.isoformat()} if expires_at is not None else {}
        headers = sign_oss_headers(
            method="PUT",
            bucket=self.bucket,
            object_key=full_key,
            access_key_id=self.access_key_id,
            access_key_secret=self.access_key_secret,
            content_type=content_type,
            oss_headers=oss_headers,
        )
        async with self._client() as client:
            resp = await client.put(self._object_url(full_key), content=data, headers=headers)
        if resp.status_code >= 400:
            raise RuntimeError(f"OSS PUT failed with HTTP {resp.status_code}")
        etag = (resp.headers.get("etag") or "").strip('"') or None
        return StoredObjectMeta(
            key=normalize_object_key(key),
            size_bytes=len(data),
            content_type=content_type,
            created_at=now,
            expires_at=expires_at,
            etag=etag,
        )

    async def head(self, key: str) -> StoredObjectMeta | None:
        full_key = self._full_key(key)
        headers = sign_oss_headers(
            method="HEAD",
            bucket=self.bucket,
            object_key=full_key,
            access_key_id=self.access_key_id,
            access_key_secret=self.access_key_secret,
        )
        async with self._client() as client:
            resp = await client.head(self._object_url(full_key), headers=headers)
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise RuntimeError(f"OSS HEAD failed with HTTP {resp.status_code}")
        expires_at = _parse_iso_dt(resp.headers.get("x-oss-meta-expires-at"))
        if _is_expired(expires_at):
            return None
        return StoredObjectMeta(
            key=normalize_object_key(key),
            size_bytes=int(resp.headers.get("content-length") or 0),
            content_type=resp.headers.get("content-type") or "application/octet-stream",
            created_at=datetime.now(timezone.utc),
            expires_at=expires_at,
            etag=(resp.headers.get("etag") or "").strip('"') or None,
        )

    async def get(self, key: str) -> bytes | None:
        full_key = self._full_key(key)
        headers = sign_oss_headers(
            method="GET",
            bucket=self.bucket,
            object_key=full_key,
            access_key_id=self.access_key_id,
            access_key_secret=self.access_key_secret,
        )
        async with self._client() as client:
            resp = await client.get(self._object_url(full_key), headers=headers)
        if resp.status_code == 404:
            return None
        if resp.status_code >= 400:
            raise RuntimeError(f"OSS GET failed with HTTP {resp.status_code}")
        expires_at = _parse_iso_dt(resp.headers.get("x-oss-meta-expires-at"))
        if _is_expired(expires_at):
            return None
        return resp.content

    async def delete(self, key: str) -> bool:
        full_key = self._full_key(key)
        headers = sign_oss_headers(
            method="DELETE",
            bucket=self.bucket,
            object_key=full_key,
            access_key_id=self.access_key_id,
            access_key_secret=self.access_key_secret,
        )
        async with self._client() as client:
            resp = await client.delete(self._object_url(full_key), headers=headers)
        if resp.status_code == 404:
            return False
        if resp.status_code >= 400:
            raise RuntimeError(f"OSS DELETE failed with HTTP {resp.status_code}")
        return True

    async def sweep_expired(self, now: datetime | None = None) -> int:
        # OSS bucket lifecycle rules expire objects automatically on server side.
        del now
        return 0


def set_object_store_for_test(store: ObjectStore | None) -> None:
    """Inject an isolated ObjectStore in tests."""
    global _TEST_STORE
    _TEST_STORE = store


def get_object_store() -> ObjectStore:
    """Resolve active ObjectStore from deployment profile & env configuration."""
    if _TEST_STORE is not None:
        return _TEST_STORE

    explicit_backend = (os.environ.get("OBJECT_STORE_BACKEND") or "").strip().lower()
    backend = explicit_backend or get_profile_defaults().object_store_backend

    endpoint = (os.environ.get("OSS_ENDPOINT") or "").strip()
    bucket = (os.environ.get("OSS_BUCKET") or "").strip()
    ak_id = (os.environ.get("OSS_ACCESS_KEY_ID") or "").strip()
    ak_secret = (os.environ.get("OSS_ACCESS_KEY_SECRET") or "").strip()
    if backend == "oss" and endpoint and bucket and ak_id and ak_secret:
        return OssObjectStore(
            endpoint=endpoint,
            bucket=bucket,
            access_key_id=ak_id,
            access_key_secret=ak_secret,
            prefix=os.environ.get("OSS_PREFIX") or "interviewbuddy",
        )
    if backend == "oss":
        raise RuntimeError("OSS_ENDPOINT, OSS_BUCKET, OSS_ACCESS_KEY_ID, OSS_ACCESS_KEY_SECRET are required")

    if backend not in {"local", "local_disk"}:
        raise RuntimeError("Unsupported object store backend")

    local_dir = (os.environ.get("LOCAL_OBJECT_STORE_DIR") or "").strip()
    if not local_dir:
        if os.environ.get("PYTEST_CURRENT_TEST"):
            local_dir = str(Path(tempfile.gettempdir()) / "interviewbuddy_test_object_store")
        else:
            local_dir = str(Path(__file__).resolve().parents[3] / ".data" / "object_store")
    return LocalDiskObjectStore(local_dir)


__all__ = [
    "DEFAULT_PODCAST_TTL_DAYS",
    "LocalDiskObjectStore",
    "ObjectStore",
    "OssObjectStore",
    "StoredObjectMeta",
    "get_object_store",
    "normalize_object_key",
    "podcast_audio_object_key",
    "set_object_store_for_test",
    "sign_oss_headers",
]
