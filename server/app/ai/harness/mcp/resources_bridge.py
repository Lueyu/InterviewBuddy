"""MCP Resources & Resource Templates exposing redacted capabilities, settings, resources, profile, and project cards."""
from __future__ import annotations

import json
from typing import Any

import mcp.types as mcp_types
from mcp.server.lowlevel.helper_types import ReadResourceContents
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.mcp.auth import ALL_MCP_SCOPES, MCP_SCOPE_READ
from app.ai.harness.mcp.tools_bridge import (
    compose_mcp_tool_specs,
    sanitize_mcp_payload,
)
from app.ai.harness.tools.generic.errors import (
    build_runtime_capabilities,
    resolve_harness_registry,
    resolve_pack_contract,
)
from app.ai.harness.tools.generic.resource_tools import _check_read_policy, _resolve_effective_pack
from app.ai.harness.tools.generic.settings_tools import GetSettingsArgs, get_settings_tool
from app.ai.harness.tools.registry import AgentToolContext
from app.models import ProjectCard
from app.platform.security.chat_secret_guard import scrub_chat_secrets
from app.platform.workspace.authored_store import get_authored_store

URI_CAPABILITIES = "interviewbuddy://capabilities"
URI_SETTINGS = "interviewbuddy://settings"
PREFIX_RESOURCE = "interviewbuddy://resources/"
PREFIX_PROFILE = "interviewbuddy://profile/"
PREFIX_PROJECT_CARDS = "interviewbuddy://project-cards/"

TEMPLATE_RESOURCE = "interviewbuddy://resources/{kind}/{id}"
TEMPLATE_PROFILE = "interviewbuddy://profile/{path}"
TEMPLATE_PROJECT_CARD = "interviewbuddy://project-cards/{id}"


def _require_read_scope(ctx: AgentToolContext) -> None:
    scopes = ALL_MCP_SCOPES if ctx.mcp_scopes is None else frozenset(ctx.mcp_scopes)
    if MCP_SCOPE_READ not in scopes:
        raise PermissionError("MCP token missing required `mcp:read` scope for resources.")


def list_resource_templates_for_context() -> list[mcp_types.ResourceTemplate]:
    """Return parameterized MCP ResourceTemplates."""
    return [
        mcp_types.ResourceTemplate(
            uriTemplate=TEMPLATE_RESOURCE,
            name="Workspace Resource Item",
            description="Read a registered workspace ResourceKind item by kind and id.",
            mimeType="application/json",
        ),
        mcp_types.ResourceTemplate(
            uriTemplate=TEMPLATE_PROFILE,
            name="Authored Workspace Profile Document",
            description="Read a workspace authored document (e.g. agent.md, profile docs).",
            mimeType="text/markdown",
        ),
        mcp_types.ResourceTemplate(
            uriTemplate=TEMPLATE_PROJECT_CARD,
            name="Privacy-Safe ProjectCard",
            description="Read a redacted ProjectCard summary and structured card JSON.",
            mimeType="application/json",
        ),
    ]


async def list_resources_for_context(
    session: AsyncSession,
    ctx: AgentToolContext,
) -> list[mcp_types.Resource]:
    """Return concrete MCP Resources visible to the caller's workspace & scopes."""
    _require_read_scope(ctx)
    resources: list[mcp_types.Resource] = [
        mcp_types.Resource(
            uri=URI_CAPABILITIES,
            name="Workspace Capabilities",
            description="Active pack, tool specs, settings paths, resource kinds, and workflows.",
            mimeType="application/json",
        ),
        mcp_types.Resource(
            uri=URI_SETTINGS,
            name="Workspace Settings (Redacted)",
            description="Current declared SettingSpec values with secret fields masked.",
            mimeType="application/json",
        ),
    ]

    store = get_authored_store(session)
    try:
        doc_paths = await store.list_paths(ctx.workspace_id)
    except Exception:
        doc_paths = []
    for rel_path in doc_paths[:50]:
        resources.append(
            mcp_types.Resource(
                uri=f"{PREFIX_PROFILE}{rel_path}",
                name=f"Profile: {rel_path}",
                description=f"Workspace authored document `{rel_path}`.",
                mimeType="text/markdown" if rel_path.endswith(".md") else "text/plain",
            )
        )

    cards = (
        await session.scalars(
            select(ProjectCard)
            .where(ProjectCard.workspace_id == ctx.workspace_id)
            .order_by(ProjectCard.id.desc())
            .limit(30)
        )
    ).all()
    for card in cards:
        resources.append(
            mcp_types.Resource(
                uri=f"{PREFIX_PROJECT_CARDS}{card.id}",
                name=f"ProjectCard: {card.repo_name} ({card.card_id})",
                description=f"Redacted ProjectCard `{card.card_id}` at commit {card.commit_sha[:8]}.",
                mimeType="application/json",
            )
        )

    return resources


def _serialize_json_resource(payload: Any) -> list[ReadResourceContents]:
    safe = sanitize_mcp_payload(payload)
    return [
        ReadResourceContents(
            content=json.dumps(safe, ensure_ascii=False, indent=2, default=str),
            mime_type="application/json",
        )
    ]


async def _read_capabilities(ctx: AgentToolContext) -> list[ReadResourceContents]:
    reg = resolve_harness_registry()
    pack = _resolve_effective_pack(ctx) or resolve_pack_contract(ctx)
    runtime = build_runtime_capabilities(ctx)
    tools = compose_mcp_tool_specs(ctx, registry=reg)
    payload = {
        "ok": True,
        "workspace_id": ctx.workspace_id,
        "pack": (
            {
                "id": pack.id,
                "name_en": pack.name_en,
                "name_zh": pack.name_zh,
                "ui_capabilities": dict(pack.ui_capabilities),
                "workflows": sorted(pack.allowed_workflows),
            }
            if pack is not None
            else None
        ),
        "runtime": {
            "paired_devices": list(runtime.paired_devices),
            "device_capabilities": sorted(runtime.device_capabilities),
            "web_search_enabled": runtime.web_search_enabled,
            "bound_project_id": runtime.bound_project_id,
        },
        "tool_names": [spec.name for spec in tools],
        "setting_paths": list(reg.settings.paths()),
        "resource_kinds": list(reg.resources.kinds()),
        "workflows": list(reg.workflows.names()),
    }
    return _serialize_json_resource(payload)


async def _read_settings(session: AsyncSession, ctx: AgentToolContext) -> list[ReadResourceContents]:
    res = await get_settings_tool(session, ctx, GetSettingsArgs())
    raw_items = list(res.get("settings") or ())
    cleaned_items: list[dict[str, Any]] = []
    for item in raw_items:
        is_secret = bool(item.get("secret"))
        sanitized = sanitize_mcp_payload(item)
        if isinstance(sanitized, dict):
            sanitized["secret"] = is_secret
            if is_secret:
                sanitized["value"] = "***REDACTED***"
            cleaned_items.append(sanitized)
    payload = {
        "ok": bool(res.get("ok", True)),
        "status": str(res.get("status") or "ok"),
        "settings": cleaned_items,
        "count": len(cleaned_items),
    }
    return [
        ReadResourceContents(
            content=json.dumps(payload, ensure_ascii=False, indent=2, default=str),
            mime_type="application/json",
        )
    ]


async def _read_kind_item(session: AsyncSession, ctx: AgentToolContext, tail: str) -> list[ReadResourceContents]:
    if "/" not in tail:
        raise ValueError(f"Expected resource URI `interviewbuddy://resources/{{kind}}/{{id}}`, got `{tail}`")
    kind, raw_id = tail.split("/", 1)
    reg = resolve_harness_registry()
    res_kind = reg.resources.get(kind.strip())
    if res_kind is None:
        raise ValueError(f"Unknown resource kind: {kind!r}")
    denied = await _check_read_policy(session, res_kind, ctx, "get")
    if denied is not None:
        raise PermissionError(str(denied.get("message") or "Resource read denied by policy"))
    item = await res_kind.get_handler(session, ctx, raw_id.strip())
    if item is None:
        raise ValueError(f"Resource `{kind}/{raw_id}` not found")
    return _serialize_json_resource({"ok": True, "kind": res_kind.kind, "item": item})


async def _read_profile_doc(session: AsyncSession, ctx: AgentToolContext, raw_path: str) -> list[ReadResourceContents]:
    store = get_authored_store(session)
    doc = await store.get(ctx.workspace_id, raw_path)
    if doc is None:
        raise ValueError(f"Authored profile document `{raw_path}` not found")
    scrubbed = scrub_chat_secrets(doc.content).scrubbed_text
    mime = "text/markdown" if doc.path.endswith(".md") else "text/plain"
    return [ReadResourceContents(content=scrubbed, mime_type=mime)]


async def _read_project_card(session: AsyncSession, ctx: AgentToolContext, key: str) -> list[ReadResourceContents]:
    clean_key = key.strip()
    card: ProjectCard | None = None
    if clean_key.isdigit():
        card = await session.scalar(
            select(ProjectCard).where(
                ProjectCard.workspace_id == ctx.workspace_id,
                ProjectCard.id == int(clean_key),
            )
        )
    if card is None:
        card = await session.scalar(
            select(ProjectCard).where(
                ProjectCard.workspace_id == ctx.workspace_id,
                ProjectCard.card_id == clean_key,
            )
        )
    if card is None:
        raise ValueError(f"ProjectCard `{clean_key}` not found in workspace")
    payload = {
        "id": card.id,
        "card_id": card.card_id,
        "schema_version": card.schema_version,
        "phase": card.phase,
        "commit_sha": card.commit_sha,
        "repo_name": card.repo_name,
        "summary": card.summary,
        "card_json": card.card_json,
        "coverage_json": card.coverage_json,
        "answerability_score": card.answerability_score,
        "authorship_json": card.authorship_json,
        "risks_json": card.risks_json,
        "redaction_report": card.redaction_report,
    }
    return _serialize_json_resource(payload)


async def read_resource_for_context(
    session: AsyncSession,
    ctx: AgentToolContext,
    uri: str,
) -> list[ReadResourceContents]:
    """Resolve and read a concrete or templated InterviewBuddy MCP resource with strict redaction."""
    _require_read_scope(ctx)
    raw_uri = str(uri).strip()
    if raw_uri == URI_CAPABILITIES:
        return await _read_capabilities(ctx)
    if raw_uri == URI_SETTINGS:
        return await _read_settings(session, ctx)
    if raw_uri.startswith(PREFIX_RESOURCE):
        return await _read_kind_item(session, ctx, raw_uri[len(PREFIX_RESOURCE):])
    if raw_uri.startswith(PREFIX_PROFILE):
        return await _read_profile_doc(session, ctx, raw_uri[len(PREFIX_PROFILE):])
    if raw_uri.startswith(PREFIX_PROJECT_CARDS):
        return await _read_project_card(session, ctx, raw_uri[len(PREFIX_PROJECT_CARDS):])
    raise ValueError(f"Unsupported MCP resource URI: {raw_uri}")
