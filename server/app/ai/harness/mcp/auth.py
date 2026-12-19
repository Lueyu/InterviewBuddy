"""H1 Scoped MCP Tokens & Bearer authentication built on LocalCredential (generation='mcp')."""
from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
import hashlib
import secrets
from uuid import uuid4

from fastapi import HTTPException
from sqlalchemy import func, select
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import AuthAccount, LocalCredential, Workspace
from app.platform.auth.local_credentials import _failed_attempt, tenant_workspace_ids
from app.platform.runtime.recovery_control import require_normal

MCP_SCOPE_READ = "mcp:read"
MCP_SCOPE_PROPOSE = "mcp:propose"
MCP_SCOPE_COACH = "mcp:coach"
ALL_MCP_SCOPES: frozenset[str] = frozenset({MCP_SCOPE_READ, MCP_SCOPE_PROPOSE, MCP_SCOPE_COACH})
MCP_SCOPE_ORDER: tuple[str, ...] = (MCP_SCOPE_READ, MCP_SCOPE_PROPOSE, MCP_SCOPE_COACH)

MCP_GENERATION = "mcp"
MCP_TOKEN_PREFIX = "ib_mcp_"


@dataclass(frozen=True)
class McpAuthenticatedPrincipal:
    """Verified caller identity & workspace/scope binding for MCP transports."""

    credential_id: str
    account_id: int | None
    workspace_id: int
    is_owner: bool
    is_demo: bool
    scopes: frozenset[str]
    auth_method: str
    generation: str
    label: str | None = None
    pack_id: str | None = None
    client_name: str | None = None


def hash_mcp_token(raw: str) -> str:
    """Return canonical SHA-256 hex digest matching LocalCredential.token_hash."""
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def validate_mcp_scopes(scopes: Sequence[str] | None) -> list[str]:
    """Validate and canonicalize requested MCP scopes (fail-closed subset check)."""
    if not scopes:
        raise ValueError("MCP token requires at least one scope (mcp:read, mcp:propose, mcp:coach).")
    normalized: set[str] = set()
    invalid: list[str] = []
    for raw in scopes:
        item = str(raw or "").strip().lower()
        if not item:
            continue
        if item not in ALL_MCP_SCOPES:
            invalid.append(item)
        else:
            normalized.add(item)
    if invalid:
        raise ValueError(f"Unsupported MCP scope(s): {', '.join(sorted(invalid))}")
    if not normalized:
        raise ValueError("MCP token requires at least one valid scope.")
    return [scope for scope in MCP_SCOPE_ORDER if scope in normalized]


async def issue_mcp_token(
    session: AsyncSession,
    *,
    workspace_id: int,
    account_id: int | None,
    scopes: Sequence[str] | None,
    label: str | None = None,
    ttl_days: int = 90,
) -> tuple[str, LocalCredential]:
    """Mint an `ib_mcp_<random>` credential stored hashed with generation='mcp'."""
    canonical_scopes = validate_mcp_scopes(scopes)
    if ttl_days < 1 or ttl_days > 3650:
        raise ValueError("ttl_days must be between 1 and 3650")

    ws = await session.get(Workspace, int(workspace_id))
    if ws is None:
        raise ValueError(f"Workspace {workspace_id} not found")
    if ws.is_demo:
        raise HTTPException(403, {"code": "DEMO_READ_ONLY", "message": "Demo workspace cannot mint MCP tokens."})

    raw = f"{MCP_TOKEN_PREFIX}{secrets.token_urlsafe(32)}"
    digest = hash_mcp_token(raw)
    now = await session.scalar(select(func.clock_timestamp()))
    if not isinstance(now, datetime):
        now = datetime.now(timezone.utc)
    expires_at = now + timedelta(days=int(ttl_days))

    clean_label = str(label).strip()[:120] if label is not None and str(label).strip() else None
    row = LocalCredential(
        id=uuid4().hex[:32],
        token_hash=digest,
        kind="WORKSPACE",
        workspace_id=int(workspace_id),
        generation=MCP_GENERATION,
        created_at=now,
        expires_at=expires_at,
        scopes_json=canonical_scopes,
        label=clean_label,
        account_id=account_id,
    )
    session.add(row)
    await session.flush()
    return raw, row


async def list_mcp_tokens(session: AsyncSession, *, workspace_id: int) -> list[LocalCredential]:
    """List workspace MCP tokens (never exposing token hashes or plaintext)."""
    stmt = (
        select(LocalCredential)
        .where(
            LocalCredential.generation == MCP_GENERATION,
            LocalCredential.workspace_id == int(workspace_id),
        )
        .order_by(LocalCredential.created_at.desc(), LocalCredential.id.asc())
    )
    return list((await session.scalars(stmt)).all())


async def revoke_mcp_token(
    session: AsyncSession,
    *,
    token_id: str,
    workspace_id: int,
    account_id: int | None = None,
    is_owner: bool = False,
) -> LocalCredential | None:
    """Revoke an existing MCP token within the workspace (or return None if missing)."""
    row = await session.scalar(
        select(LocalCredential).where(
            LocalCredential.id == str(token_id),
            LocalCredential.generation == MCP_GENERATION,
            LocalCredential.workspace_id == int(workspace_id),
        )
    )
    if row is None:
        return None
    if not is_owner and row.account_id is not None and account_id is not None and row.account_id != account_id:
        raise HTTPException(403, {"code": "FORBIDDEN", "message": "Cannot revoke another user's MCP token."})
    if row.revoked_at is None:
        now = await session.scalar(select(func.clock_timestamp()))
        row.revoked_at = now if isinstance(now, datetime) else datetime.now(timezone.utc)
        await session.flush()
    return row


async def _resolve_is_owner(session: AsyncSession, row: LocalCredential) -> bool:
    if row.kind == "OWNER":
        return True
    if row.account_id is not None:
        acct = await session.get(AuthAccount, row.account_id)
        if acct is not None:
            return bool(acct.is_owner)
    return False


def _non_owner_account_workspace_ids():
    return select(AuthAccount.workspace_id).where(AuthAccount.is_owner.is_(False))


def _non_owner_owned_workspace_ids():
    return select(Workspace.id).where(
        Workspace.owner_account_id.is_not(None),
        Workspace.owner_account_id.not_in(select(AuthAccount.id).where(AuthAccount.is_owner.is_(True))),
    )


async def _resolve_workspace_for_credential(
    session: AsyncSession,
    row: LocalCredential,
    *,
    is_mcp_gen: bool,
    workspace_id_override: int | None,
) -> Workspace | None:
    if is_mcp_gen:
        if row.workspace_id is None:
            return None
        if workspace_id_override is not None and int(workspace_id_override) != int(row.workspace_id):
            raise HTTPException(403, {"code": "WORKSPACE_SCOPE_FORBIDDEN", "message": "Token not valid for workspace."})
        return await session.get(Workspace, int(row.workspace_id))

    if row.workspace_id is not None:
        if workspace_id_override is not None and int(workspace_id_override) != int(row.workspace_id):
            raise HTTPException(403, {"code": "WORKSPACE_SCOPE_FORBIDDEN", "message": "PAT not valid for workspace."})
        return await session.scalar(
            select(Workspace).where(Workspace.id == int(row.workspace_id), Workspace.id.in_(tenant_workspace_ids()))
        )

    stmt = select(Workspace).where(
        Workspace.is_demo.is_(False),
        Workspace.slug != "demo",
        Workspace.id.not_in(tenant_workspace_ids()),
        Workspace.id.not_in(_non_owner_account_workspace_ids()),
        Workspace.id.not_in(_non_owner_owned_workspace_ids()),
    )
    if workspace_id_override is not None:
        stmt = stmt.where(Workspace.id == int(workspace_id_override))
    else:
        stmt = stmt.where(Workspace.is_eval.is_(False)).order_by(Workspace.id.asc()).limit(1)
    return await session.scalar(stmt)


async def _authenticate_in_session(
    session: AsyncSession,
    raw: str | None,
    *,
    workspace_id_override: int | None,
    client_name: str | None,
    use_for_update: bool = True,
) -> tuple[McpAuthenticatedPrincipal | None, int]:
    normal_gen = await require_normal(session)
    valid_shape = bool(raw and len(raw) <= 512 and raw.isascii())
    digest = hash_mcp_token(raw) if valid_shape and raw is not None else None
    row = None
    if digest:
        stmt = select(LocalCredential).where(LocalCredential.token_hash == digest)
        if use_for_update:
            stmt = stmt.with_for_update()
        row = await session.scalar(stmt)
    now = await session.scalar(select(func.clock_timestamp()))
    active = row is not None and row.revoked_at is None and row.expires_at > now
    is_mcp_gen = bool(row is not None and row.generation == MCP_GENERATION)
    is_pat_gen = bool(row is not None and row.generation == normal_gen)
    if not active or not (is_mcp_gen or is_pat_gen):
        retry = await _failed_attempt(session)
        await session.flush()
        return None, retry

    assert row is not None
    ws = await _resolve_workspace_for_credential(
        session,
        row,
        is_mcp_gen=is_mcp_gen,
        workspace_id_override=workspace_id_override,
    )
    if ws is None:
        retry = await _failed_attempt(session)
        await session.flush()
        return None, retry

    if is_mcp_gen:
        parsed_scopes = frozenset(str(s) for s in (row.scopes_json or ()) if str(s) in ALL_MCP_SCOPES)
        if not parsed_scopes:
            retry = await _failed_attempt(session)
            await session.flush()
            return None, retry
        auth_method = "mcp"
    else:
        parsed_scopes = ALL_MCP_SCOPES
        auth_method = "pat"

    is_owner = await _resolve_is_owner(session, row)
    row.last_used_at = now
    await session.flush()

    principal = McpAuthenticatedPrincipal(
        credential_id=row.id,
        account_id=row.account_id,
        workspace_id=ws.id,
        is_owner=is_owner,
        is_demo=bool(ws.is_demo),
        scopes=parsed_scopes,
        auth_method=auth_method,
        generation=row.generation,
        label=row.label,
        pack_id=ws.pack_id,
        client_name=client_name,
    )
    return principal, 0


async def authenticate_mcp_bearer(
    raw: str | None,
    *,
    session: AsyncSession | None = None,
    workspace_id_override: int | None = None,
    client_name: str | None = None,
) -> McpAuthenticatedPrincipal:
    """Authenticate an MCP Bearer token (`ib_mcp_...` or standard LocalCredential PAT)."""
    from app import db

    principal: McpAuthenticatedPrincipal | None = None
    retry = 0
    try:
        if session is not None:
            principal, retry = await _authenticate_in_session(
                session,
                raw,
                workspace_id_override=workspace_id_override,
                client_name=client_name,
                use_for_update=False,
            )
        else:
            async with db.SessionLocal() as own_session, own_session.begin():
                principal, retry = await _authenticate_in_session(
                    own_session,
                    raw,
                    workspace_id_override=workspace_id_override,
                    client_name=client_name,
                    use_for_update=True,
                )
    except HTTPException:
        raise
    except SQLAlchemyError:
        raise HTTPException(503, {"code": "AUTH_REGISTRY_UNAVAILABLE"}) from None

    if principal is not None:
        return principal
    if retry:
        raise HTTPException(429, {"code": "AUTH_RATE_LIMITED"}, headers={"Retry-After": str(retry)})
    raise HTTPException(401, "invalid token")
