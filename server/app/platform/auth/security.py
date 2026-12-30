"""Security primitives for InterviewBuddy unified auth (NIST SP 800-63B, scrypt, CSRF, cookies, throttles)."""
from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from ipaddress import IPv6Address, ip_address, ip_network
from math import ceil
from urllib.parse import urlsplit

from anyio import CapacityLimiter, to_thread
from fastapi import HTTPException, Request, Response
from sqlalchemy import case
from sqlalchemy.dialects.postgresql import insert
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.models.auth import AuthThrottle

SESSION_COOKIE_SECURE = "__Host-cp_session"
SESSION_COOKIE_PLAIN = "cp_session"
SESSION_DAYS_DEFAULT = 7
SESSION_DAYS_REMEMBER = 30
PAT_SESSION_HOURS = 12
UNSAFE_METHODS = frozenset({"POST", "PUT", "PATCH", "DELETE"})
_LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_HASH_WORKERS = CapacityLimiter(2)
_DUMMY_PASSWORD_HASH = f"{'0' * 32}:{'0' * 64}"
_RECOVERY_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789"

USERNAME_RE = re.compile(r"^[A-Za-z0-9_-]{3,32}$")

# Common breached/trivial passwords blocked per NIST SP 800-63B while avoiding character-class torture.
_COMMON_WEAK_PASSWORDS = frozenset({
    "12345678", "123456789", "1234567890", "01234567", "0123456789",
    "87654321", "987654321", "00000000", "11111111", "22222222",
    "66666666", "88888888", "99999999", "aaaaaaaa", "password",
    "password1", "password123", "passw0rd", "qwertyui", "qwerty123",
    "qwertyuiop", "asdfghjk", "asdfghjkl", "zxcvbnmm", "abc12345",
    "abcd1234", "abcdefgh", "admin123", "admin1234", "root1234",
    "welcome1", "welcome123", "letmein1", "iloveyou", "monkey123",
    "dragon12", "football", "baseball", "sunshine", "princess",
    "interviewbuddy", "careerpilot", "changeme", "default1", "test1234", "1q2w3e4r",
})


def auth_secret_bytes() -> bytes:
    cfg = get_settings()
    explicit = (cfg.auth_session_secret or "").strip()
    if len(explicit) >= 32:
        return explicit.encode("utf-8")
    # Keep legacy HMAC domain separator so existing production session cookies remain valid across rebrand.
    fallback = (cfg.api_token or "").strip() or "careerpilot-ephemeral-local-dev-secret-key"
    return hmac.digest(fallback.encode("utf-8"), b"careerpilot-unified-auth-v1", "sha256")


def auth_digest(purpose: str, value: str) -> str:
    return hmac.digest(auth_secret_bytes(), f"{purpose}:{value}".encode("utf-8"), "sha256").hex()


def normalize_username(raw: str) -> str:
    cleaned = (raw or "").strip().lower()
    if not USERNAME_RE.fullmatch(cleaned):
        raise HTTPException(
            status_code=422,
            detail="用户名需为 3–32 位字母、数字、下划线或连字符。",
        )
    return cleaned


def validate_password(password: str, *, username: str | None = None) -> None:
    if not isinstance(password, str) or len(password) < 8 or len(password) > 128:
        raise HTTPException(
            status_code=422,
            detail="密码长度需在 8 到 128 位之间（无需强凑大小写或特殊符号）。",
        )
    if not password.strip():
        raise HTTPException(status_code=422, detail="密码不能全部为空格。")
    lowered = password.strip().lower()
    if lowered in _COMMON_WEAK_PASSWORDS or len(set(lowered)) <= 1:
        raise HTTPException(status_code=422, detail="该密码过于常见，请换一个更容易记住的短语或组合。")
    if username and lowered == username.strip().lower():
        raise HTTPException(status_code=422, detail="密码不能与用户名完全相同。")


def _scrypt_hex(password: str, salt: bytes) -> str:
    return hashlib.scrypt(
        password.encode("utf-8"),
        salt=salt,
        n=2**16,
        r=8,
        p=2,
        maxmem=96 * 1024 * 1024,
        dklen=32,
    ).hex()


async def hash_password(password: str) -> str:
    salt = secrets.token_bytes(16)
    digest = await to_thread.run_sync(_scrypt_hex, password, salt, limiter=_HASH_WORKERS)
    return f"{salt.hex()}:{digest}"


async def verify_password(password: str, stored_hash: str | None = None) -> bool:
    target = stored_hash or _DUMMY_PASSWORD_HASH
    try:
        salt_hex, expected = target.split(":", 1)
        salt = bytes.fromhex(salt_hex)
    except ValueError:
        salt = bytes.fromhex(_DUMMY_PASSWORD_HASH.split(":", 1)[0])
        expected = ""
    digest = await to_thread.run_sync(_scrypt_hex, password, salt, limiter=_HASH_WORKERS)
    return bool(stored_hash) and hmac.compare_digest(digest, expected)


def generate_recovery_code() -> str:
    raw = "".join(secrets.choice(_RECOVERY_ALPHABET) for _ in range(32))
    return "-".join(raw[i : i + 4] for i in range(0, 32, 4))


def normalize_recovery_code(raw: str) -> str:
    cleaned = re.sub(r"[^A-Za-z0-9]", "", (raw or "").strip().upper())
    if len(cleaned) != 32:
        raise HTTPException(status_code=422, detail="请输入完整的 32 位安全恢复码。")
    return cleaned


def recovery_code_digest(code: str) -> str:
    return auth_digest("recovery", normalize_recovery_code(code))


def is_secure_request(request: Request) -> bool:
    cfg = get_settings()
    if (cfg.auth_public_origin or "").strip().lower().startswith("https://"):
        return True
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip().lower()
    return proto == "https"


def read_session_cookie(request: Request) -> str | None:
    return request.cookies.get(SESSION_COOKIE_SECURE) or request.cookies.get(SESSION_COOKIE_PLAIN)


def set_session_cookie(request: Request, response: Response, raw_token: str, *, max_age: int) -> None:
    secure = is_secure_request(request)
    name = SESSION_COOKIE_SECURE if secure else SESSION_COOKIE_PLAIN
    response.set_cookie(
        key=name,
        value=raw_token,
        max_age=max_age,
        httponly=True,
        secure=secure,
        samesite="lax",
        path="/",
    )
    other = SESSION_COOKIE_PLAIN if secure else SESSION_COOKIE_SECURE
    if other in request.cookies:
        response.delete_cookie(key=other, path="/", httponly=True, secure=not secure, samesite="lax")


def clear_session_cookie(request: Request, response: Response) -> None:
    secure = is_secure_request(request)
    for name, sec in ((SESSION_COOKIE_SECURE, True), (SESSION_COOKIE_PLAIN, False)):
        if name in request.cookies or sec == secure:
            response.delete_cookie(key=name, path="/", httponly=True, secure=sec, samesite="lax")


def _extract_origin(url_value: str) -> str | None:
    parsed = urlsplit(url_value.strip())
    if parsed.scheme not in {"http", "https"} or not parsed.hostname:
        return None
    host = parsed.hostname.lower()
    if ":" in host:
        host = f"[{host}]"
    port = parsed.port
    default_port = 443 if parsed.scheme == "https" else 80
    if port is not None and port != default_port:
        return f"{parsed.scheme}://{host}:{port}"
    return f"{parsed.scheme}://{host}"


def resolve_public_origin(request: Request) -> str:
    cfg = get_settings()
    configured = (cfg.auth_public_origin or "").strip().rstrip("/")
    if configured:
        return configured
    origin_hdr = request.headers.get("origin")
    if origin_hdr:
        extracted = _extract_origin(origin_hdr)
        if extracted:
            return extracted
    proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip().lower()
    host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    return f"{proto}://{host}"


def verify_csrf_origin(request: Request) -> None:
    """Protect Cookie-authenticated unsafe requests against cross-site request forgery."""
    if request.method.upper() not in UNSAFE_METHODS:
        return
    fetch_site = (request.headers.get("sec-fetch-site") or "").strip().lower()
    if fetch_site == "cross-site":
        raise HTTPException(status_code=403, detail="检测到跨站请求，已拦截以保护会话安全。")

    origin_hdr = request.headers.get("origin")
    referer_hdr = request.headers.get("referer")
    candidate = None
    if origin_hdr is not None:
        if origin_hdr.strip().lower() == "null":
            raise HTTPException(status_code=403, detail="不允许匿名来源发起修改请求。")
        candidate = _extract_origin(origin_hdr)
        if candidate is None:
            raise HTTPException(status_code=403, detail="请求来源格式非法。")
    elif referer_hdr:
        candidate = _extract_origin(referer_hdr)
        if candidate is None:
            raise HTTPException(status_code=403, detail="请求来源格式非法。")
    else:
        return

    allowed = set()
    cfg = get_settings()
    if (cfg.auth_public_origin or "").strip():
        ext = _extract_origin(cfg.auth_public_origin)
        if ext:
            allowed.add(ext)
    req_proto = (request.headers.get("x-forwarded-proto") or request.url.scheme or "http").split(",")[0].strip().lower()
    req_host = (request.headers.get("x-forwarded-host") or request.headers.get("host") or request.url.netloc).split(",")[0].strip()
    if req_host:
        ext_req = _extract_origin(f"{req_proto}://{req_host}")
        if ext_req:
            allowed.add(ext_req)

    if candidate in allowed:
        return

    parsed = urlsplit(candidate)
    if parsed.scheme == "http" and (parsed.hostname or "").lower() in _LOOPBACK_HOSTS:
        if not (cfg.auth_public_origin or "").strip() or (urlsplit(cfg.auth_public_origin).hostname or "").lower() in _LOOPBACK_HOSTS:
            return

    raise HTTPException(status_code=403, detail="跨站来源未获授权，已拒绝本次操作。")


def client_ip(request: Request) -> str:
    if request.client is None:
        return "unknown"
    try:
        address = ip_address(request.client.host)
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address):
        return str(address.ipv4_mapped or ip_network((address, 64), strict=False))
    return str(address)


@dataclass(frozen=True)
class AuthRateLimit:
    scope: str
    subject: str
    count: int
    window: timedelta


async def record_auth_attempt(session: AsyncSession, *limits: AuthRateLimit) -> None:
    """Durable per-IP / per-subject attempt counter committed independently so 401 rollbacks never erase counts."""
    from app import db

    now = datetime.now(timezone.utc)
    retry_after: int | None = None
    async with db.SessionLocal() as throttle_session, throttle_session.begin():
        for limit in limits:
            key = auth_digest(f"throttle:{limit.scope}", limit.subject)
            expired = AuthThrottle.expires_at <= now
            stmt = (
                insert(AuthThrottle)
                .values(key=key, attempts=1, expires_at=now + limit.window)
                .on_conflict_do_update(
                    index_elements=[AuthThrottle.key],
                    set_={
                        "attempts": case((expired, 1), else_=AuthThrottle.attempts + 1),
                        "expires_at": case((expired, now + limit.window), else_=AuthThrottle.expires_at),
                    },
                )
                .returning(AuthThrottle.attempts, AuthThrottle.expires_at)
            )
            attempts, expires_at = (await throttle_session.execute(stmt)).one()
            if attempts > limit.count:
                retry_after = max(retry_after or 0, max(1, ceil((expires_at - now).total_seconds())))
    if retry_after is not None:
        raise HTTPException(
            status_code=429,
            detail={
                "code": "AUTH_RATE_LIMITED",
                "message": f"尝试次数过多，请等待 {retry_after} 秒后再试。",
                "retry_after_seconds": retry_after,
            },
            headers={"Retry-After": str(retry_after)},
        )
