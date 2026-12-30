"""Model URL policy, TCP pinning, and vetted connection pool reuse (H2 + B7).

Logical URLs never become IP URLs. Pooled keepalive connections remain bound to
`(event_loop, origin, local_origins)` and re-validate DNS on reuse so DNS rebinding
cannot ride an idle keepalive socket.
"""
from __future__ import annotations

import asyncio
import ipaddress
import re
import socket
import threading
import time
import weakref
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from functools import lru_cache
from urllib.parse import urlsplit

import httpcore
import httpx
from fastapi import HTTPException
from httpcore._backends.anyio import AnyIOBackend

from app.config import get_settings

SAFE_MESSAGE = "模型连接被出站安全策略拒绝，请检查接口地址及部署配置。"
_DNS_TIMEOUT = 3.0
_DNS_SLOTS = threading.BoundedSemaphore(8)
_DNS_POOL = ThreadPoolExecutor(max_workers=8, thread_name_prefix="model-dns")
_MAX_POOLED_ORIGINS_PER_LOOP = 32


class OutboundPolicyError(HTTPException):
    code = category = "MODEL_OUTBOUND_POLICY"
    safe_for_user = True

    def __init__(self, reason_code: str = "MODEL_OUTBOUND_POLICY"):
        self.reason_code = reason_code
        from app.platform.runtime.runtime_probes import record_security_event

        record_security_event("outbound_blocked")
        super().__init__(422, {"code": self.code, "message": SAFE_MESSAGE})

    def __str__(self):
        return SAFE_MESSAGE


@dataclass(frozen=True)
class ModelOrigin:
    scheme: str
    host: str
    port: int


@dataclass(frozen=True)
class ModelEndpoint:
    url: str
    origin: ModelOrigin


def parse_endpoint(value: str) -> ModelEndpoint:
    try:
        if (
            not isinstance(value, str)
            or not 0 < len(value) <= 2048
            or not value.isascii()
            or any(ord(c) <= 32 or ord(c) == 127 for c in value)
            or any(c in value for c in ("\\", "?", "#"))
        ):
            raise ValueError
        url = urlsplit(value)
        if (
            url.scheme not in ("http", "https")
            or not url.hostname
            or url.username is not None
            or url.password is not None
            or "%" in url.netloc
        ):
            raise ValueError
        host = url.hostname.lower()
        try:
            address = ipaddress.ip_address(host)
            host = str(address)
        except ValueError:
            if (
                len(host) > 253
                or not re.fullmatch(
                    r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?(?:\.[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?)*",
                    host,
                )
                or re.fullmatch(r"[0-9.]+", host)
                or any(label.startswith("0x") for label in host.split("."))
            ):
                raise ValueError
        port = url.port if url.port is not None else (443 if url.scheme == "https" else 80)
        authority = f"[{url.hostname}]" if ":" in url.hostname else url.hostname
        if url.netloc.lower() not in (authority.lower(), f"{authority}:{port}".lower()) or not 1 <= port <= 65535:
            raise ValueError
        return ModelEndpoint(value, ModelOrigin(url.scheme, host, port))
    except (ValueError, TypeError):
        raise OutboundPolicyError("OUTBOUND_INVALID_URL") from None


@dataclass(frozen=True)
class ModelOutboundPolicy:
    local_origins: frozenset[ModelOrigin]

    @classmethod
    def deployment(cls) -> ModelOutboundPolicy:
        origins = []
        for value in get_settings().model_local_origins:
            endpoint = parse_endpoint(value)
            if urlsplit(value).path:
                raise OutboundPolicyError("OUTBOUND_INVALID_URL")
            origins.append(endpoint.origin)
        return cls(frozenset(origins))

    def endpoint(self, value: str) -> ModelEndpoint:
        endpoint = parse_endpoint(value)
        if endpoint.origin.scheme == "http" and endpoint.origin not in self.local_origins:
            raise OutboundPolicyError("OUTBOUND_HTTP_NOT_ALLOWED")
        try:
            literal = ipaddress.ip_address(endpoint.origin.host)
        except ValueError:
            return endpoint
        self.check_address(endpoint.origin, literal)
        return endpoint

    def check_address(self, origin: ModelOrigin, address) -> None:
        # An exact local exception permits private/loopback, never metadata or
        # ambiguous special-purpose destinations (including mapped IPv6).
        if (
            address.is_link_local
            or address.is_multicast
            or (address.is_reserved and not (address.is_loopback and origin in self.local_origins))
            or address.is_unspecified
            or getattr(address, "ipv4_mapped", None)
            or (not address.is_global and origin not in self.local_origins)
        ):
            raise OutboundPolicyError("OUTBOUND_PRIVATE_IP_BLOCKED")


async def _resolve(host: str, port: int, timeout: float) -> tuple[str, ...]:
    # Timed-out OS DNS work retains its slot until the real thread completes.
    # Both running work and queued work remain bounded even during cancellation.
    slots = _DNS_SLOTS
    if not slots.acquire(blocking=False):
        raise OutboundPolicyError("OUTBOUND_DNS_TIMEOUT")
    try:
        future = _DNS_POOL.submit(
            socket.getaddrinfo, host, port, socket.AF_UNSPEC, socket.SOCK_STREAM, socket.IPPROTO_TCP
        )
    except BaseException:
        slots.release()
        raise
    future.add_done_callback(lambda _: slots.release())
    wrapped = asyncio.wrap_future(future)
    wrapped.add_done_callback(lambda done: None if done.cancelled() else done.exception())
    try:
        answers = await asyncio.wait_for(asyncio.shield(wrapped), timeout)
        if not answers or len(answers) > 64 or any(a[0] not in (socket.AF_INET, socket.AF_INET6) for a in answers):
            raise ValueError
        return tuple(dict.fromkeys(a[4][0] for a in answers))
    except TimeoutError:
        raise OutboundPolicyError("OUTBOUND_DNS_TIMEOUT") from None
    except (OSError, ValueError):
        raise OutboundPolicyError("OUTBOUND_DNS_FAILED") from None


@dataclass(frozen=True)
class VettedDialTarget:
    ip: str
    port: int
    allowed_ips: frozenset[str] = frozenset()


async def vetted_target(
    endpoint: ModelEndpoint, policy: ModelOutboundPolicy, timeout: float = _DNS_TIMEOUT
) -> VettedDialTarget:
    origin = endpoint.origin
    try:
        addresses = (ipaddress.ip_address(origin.host),)
    except ValueError:
        raw = await _resolve(origin.host, origin.port, min(timeout, _DNS_TIMEOUT))
        try:
            addresses = tuple(ipaddress.ip_address(ip) for ip in raw)
        except ValueError:
            raise OutboundPolicyError("OUTBOUND_DNS_FAILED") from None
    if not addresses:
        raise OutboundPolicyError("OUTBOUND_DNS_FAILED")
    for address in addresses:
        policy.check_address(origin, address)
    return VettedDialTarget(str(addresses[0]), origin.port, frozenset(str(a) for a in addresses))


async def validate_model_url(value: str) -> None:
    """Settings save checks DNS too. Actual connection always checks again."""
    policy = ModelOutboundPolicy.deployment()
    await vetted_target(policy.endpoint(value), policy)


class PinnedNetworkBackend(httpcore.AsyncNetworkBackend):
    def __init__(self, endpoint: ModelEndpoint, policy: ModelOutboundPolicy, on_dialed=None):
        self.endpoint, self.policy = endpoint, policy
        self._on_dialed = on_dialed
        self._backend = AnyIOBackend()

    async def connect_tcp(self, host, port, timeout=None, local_address=None, socket_options=None):
        origin = self.endpoint.origin
        try:
            host = str(ipaddress.ip_address(host))
        except ValueError:
            host = host.lower()
        if (host, port) != (origin.host, origin.port) or local_address is not None:
            raise OutboundPolicyError()
        started = time.monotonic()
        target = await vetted_target(self.endpoint, self.policy, _DNS_TIMEOUT if timeout is None else timeout)
        if self._on_dialed is not None:
            self._on_dialed(target.ip)
        remaining = None if timeout is None else max(0, timeout - (time.monotonic() - started))
        return await self._backend.connect_tcp(
            target.ip, target.port, timeout=remaining, socket_options=socket_options
        )

    async def connect_unix_socket(self, path, timeout=None, socket_options=None):
        raise OutboundPolicyError()

    async def sleep(self, seconds):
        await self._backend.sleep(seconds)


class PinnedModelTransport(httpx.AsyncHTTPTransport):
    """Reuse HTTPX's stream/error bridge; bind httpcore keepalive pool to vetted IPs."""

    def __init__(self, endpoint: ModelEndpoint, policy: ModelOutboundPolicy, *, allow_query: bool = False):
        self.endpoint = endpoint
        self.policy = policy
        self.allow_query = bool(allow_query)
        self._dialed_ips: set[str] = set()
        self._pool = httpcore.AsyncConnectionPool(
            ssl_context=_verified_tls(),
            max_connections=32,
            max_keepalive_connections=16,
            keepalive_expiry=30.0,
            network_backend=PinnedNetworkBackend(endpoint, policy, on_dialed=self._record_dialed_ip),
            retries=0,
        )

    def _record_dialed_ip(self, ip: str) -> None:
        self._dialed_ips.add(ip)

    def has_active_streams(self) -> bool:
        return any(not conn.is_idle() and not conn.is_closed() for conn in self._pool.connections)

    async def _evict_idle_connections(self) -> None:
        idle = [conn for conn in list(self._pool.connections) if conn.is_idle()]
        if idle:
            await asyncio.gather(*(conn.aclose() for conn in idle), return_exceptions=True)
        if not any(not conn.is_closed() for conn in self._pool.connections):
            self._dialed_ips.clear()

    async def handle_async_request(self, request):
        raw_req_url = str(request.url)
        if self.allow_query:
            if (
                request.method.upper() != "GET"
                or len(raw_req_url) > 4096
                or not raw_req_url.isascii()
                or any(ord(c) <= 32 or ord(c) == 127 for c in raw_req_url)
                or any(c in raw_req_url for c in ("\\", "#"))
            ):
                raise OutboundPolicyError("OUTBOUND_INVALID_URL")
            parts = urlsplit(raw_req_url)
            req_origin = parse_endpoint(f"{parts.scheme}://{parts.netloc}").origin
        else:
            req_origin = parse_endpoint(raw_req_url).origin
        if (
            req_origin != self.endpoint.origin
            or "sni_hostname" in request.extensions
            or request.headers.get("host") != httpx.URL(self.endpoint.url).netloc.decode("ascii")
        ):
            raise OutboundPolicyError()
        # Only revalidate when idle keepalive sockets exist that httpcore might reuse;
        # never close active in-flight streams on concurrent requests or round-robin DNS.
        if any(conn.is_idle() for conn in self._pool.connections):
            try:
                target = await vetted_target(self.endpoint, self.policy)
            except OutboundPolicyError:
                await self._evict_idle_connections()
                raise
            allowed = target.allowed_ips or frozenset({target.ip})
            if self._dialed_ips and not (self._dialed_ips <= allowed):
                await self._evict_idle_connections()
                self._dialed_ips &= allowed
        return await super().handle_async_request(request)


_REAL_PINNED_TRANSPORT = PinnedModelTransport
_CLEANUP_TASKS: set[asyncio.Task] = set()


class _BorrowedModelTransport(httpx.AsyncBaseTransport):
    """Non-closing view over a pooled PinnedModelTransport so `async with model_client` keeps sockets warm."""

    def __init__(self, inner: PinnedModelTransport) -> None:
        self._inner = inner

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        return await self._inner.handle_async_request(request)

    async def aclose(self) -> None:
        # Pool lifecycle is owned by the running event loop / app lifespan (`close_model_clients`),
        # not individual per-request AsyncClient context exits.
        return None


_LOOP_POOLS: weakref.WeakKeyDictionary[
    asyncio.AbstractEventLoop, dict[tuple[ModelOrigin, frozenset[ModelOrigin], bool], PinnedModelTransport]
] = weakref.WeakKeyDictionary()


def _acquire_transport(
    endpoint: ModelEndpoint, policy: ModelOutboundPolicy, *, allow_query: bool = False
) -> httpx.AsyncBaseTransport:
    # Preserve test monkeypatches (`install_model_transport`) without cross-test pooling.
    if PinnedModelTransport is not _REAL_PINNED_TRANSPORT:
        if allow_query:
            try:
                return PinnedModelTransport(endpoint, policy, allow_query=allow_query)
            except TypeError:
                return PinnedModelTransport(endpoint, policy)
        return PinnedModelTransport(endpoint, policy)
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return PinnedModelTransport(endpoint, policy, allow_query=allow_query)
    table = _LOOP_POOLS.get(loop)
    if table is None:
        table = {}
        _LOOP_POOLS[loop] = table
    key = (endpoint.origin, policy.local_origins, bool(allow_query))
    shared = table.get(key)
    if shared is None:
        if len(table) >= _MAX_POOLED_ORIGINS_PER_LOOP:
            evict_key = next((k for k, cand in table.items() if not cand.has_active_streams()), None)
            if evict_key is None:
                # All pooled origins have active streams; fall back to unpooled single-call transport.
                return PinnedModelTransport(endpoint, policy, allow_query=allow_query)
            oldest = table.pop(evict_key)
            task = loop.create_task(oldest.aclose())
            _CLEANUP_TASKS.add(task)
            task.add_done_callback(_CLEANUP_TASKS.discard)
        shared = PinnedModelTransport(endpoint, policy, allow_query=allow_query)
        table[key] = shared
    return _BorrowedModelTransport(shared)


async def close_model_clients() -> None:
    """Close and drain all pooled PinnedModelTransport instances for the current event loop."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return
    table = _LOOP_POOLS.pop(loop, None)
    pending_cleanups = [t for t in list(_CLEANUP_TASKS) if t.get_loop() is loop]
    transports = list(table.values()) if table else []
    if table:
        table.clear()
    if transports or pending_cleanups:
        await asyncio.gather(*(t.aclose() for t in transports), *pending_cleanups, return_exceptions=True)


def pooled_origin_count() -> int:
    """Introspection helper for tests and diagnostics."""
    try:
        loop = asyncio.get_running_loop()
    except RuntimeError:
        return 0
    table = _LOOP_POOLS.get(loop)
    return len(table) if table else 0


def model_client(value: str, *, allow_query: bool = False, **kwargs) -> httpx.AsyncClient:
    policy = ModelOutboundPolicy.deployment()
    endpoint = policy.endpoint(value)
    transport = _acquire_transport(endpoint, policy, allow_query=allow_query)
    return httpx.AsyncClient(transport=transport, trust_env=False, follow_redirects=False, **kwargs)


@lru_cache(maxsize=1)
def _verified_tls():
    return httpx.create_ssl_context(verify=True, trust_env=False)
