"""Markdown export (profile/memory/*.md + Zip) and diff-proposal import for 3-tier memory (Task C2)."""
from __future__ import annotations

import datetime as dt
import io
import re
import zipfile
from typing import Any
from uuid import uuid4

from fastapi import HTTPException
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts import PackContract, PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy import PolicyEngine
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.memory.long_term import (
    AUTONOMOUS_WRITABLE_TYPES,
    SYSTEM_PROTECTED_TYPES,
    VALID_MEMORY_TIERS,
    normalize_tier,
)
from app.ai.memory.long_term.taxonomy import MAX_MANUAL_MEMORY_CHARS
from app.domains.config_control.audit import record_config_audit
from app.domains.learning.memory_changes import apply_memory_import_diff
from app.models import MemoryItem, ToolInvocation, Workspace
from app.platform.security.chat_secret_guard import scrub_chat_secrets
from app.platform.workspace.authored_store import LocalFileStore

MEMORY_TIERS: tuple[str, ...] = ("core", "long_term", "short_term")
_PEM_HEADER_RE = re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----")
_HEADING_RE = re.compile(r"^##\s+(?:\[id:(\d+)\]\s*)?([A-Za-z0-9_.-]+)\s*$")
_META_RE = re.compile(r"^-\s*([a-z_]+)\s*:\s*(.*?)\s*$")


class MemoryImportDiffArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    tier: str = Field(default="long_term")
    markdown: str | None = Field(default=None)
    files: dict[str, str] | None = Field(default=None)
    diff: dict[str, Any] | None = Field(default=None)


def _assert_no_secrets(text: str) -> None:
    scrub = scrub_chat_secrets(text)
    if scrub.redacted or scrub.detected_kinds or _PEM_HEADER_RE.search(text):
        raise HTTPException(status_code=400, detail="导入的记忆文本包含敏感密钥（API Key / Token / 私钥），已拒绝导入。")


def _scrub_for_export(text: str) -> str:
    scrub = scrub_chat_secrets(text or "")
    out = scrub.scrubbed_text if scrub.redacted else (text or "")
    if _PEM_HEADER_RE.search(out):
        out = "[REDACTED_SECRET:pem_private_key]"
    return out


def build_memory_export_files(items: list[MemoryItem]) -> dict[str, str]:
    grouped: dict[str, list[MemoryItem]] = {tier: [] for tier in MEMORY_TIERS}
    for row in sorted(items, key=lambda r: (str(r.tier or "long_term"), int(r.id or 0))):
        t = str(row.tier or "long_term")
        if t not in grouped:
            t = "long_term"
        grouped[t].append(row)

    out: dict[str, str] = {}
    for tier in MEMORY_TIERS:
        lines: list[str] = [f"# Memory Export ({tier})", ""]
        for row in grouped[tier]:
            created = row.created_at.isoformat() if row.created_at else dt.datetime.now(dt.timezone.utc).isoformat()
            src = _scrub_for_export(str(row.source or "USER"))
            body = _scrub_for_export(str(row.content or "").strip())
            lines.extend([
                f"## [id:{row.id}] {row.mtype}",
                f"- memory_id: {row.id}",
                f"- memory_type: {row.mtype}",
                f"- tier: {tier}",
                f"- source: {src}",
                f"- created_at: {created}",
                "",
                body,
                "",
            ])
        out[f"profile/memory/{tier}.md"] = "\n".join(lines).rstrip() + "\n"
    return out


def build_memory_export_zip(files: dict[str, str]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        for path in sorted(files):
            zi = zipfile.ZipInfo(filename=path, date_time=(2026, 1, 1, 0, 0, 0))
            zi.compress_type = zipfile.ZIP_DEFLATED
            zf.writestr(zi, files[path].encode("utf-8"))
    return buf.getvalue()


async def export_memory_bundle(
    session: AsyncSession,
    ws: Workspace,
    *,
    authored_store: Any = None,
) -> tuple[bytes, dict[str, str]]:
    rows = (
        await session.scalars(
            select(MemoryItem)
            .where(MemoryItem.workspace_id == ws.id, MemoryItem.status == MemoryItem.STATUS_ACTIVE)
            .order_by(MemoryItem.id.asc())
        )
    ).all()
    files = build_memory_export_files(list(rows))
    if isinstance(authored_store, LocalFileStore):
        for tier in MEMORY_TIERS:
            await authored_store.put(ws.id, f"memory/{tier}.md", files[f"profile/memory/{tier}.md"])
    return build_memory_export_zip(files), files


def parse_memory_markdown(markdown_text: str, *, default_tier: str = "long_term") -> list[dict[str, Any]]:
    tier_fallback = default_tier if default_tier in VALID_MEMORY_TIERS else "long_term"
    entries: list[dict[str, Any]] = []
    cur: dict[str, Any] | None = None
    body_lines: list[str] = []

    def _flush() -> None:
        nonlocal cur, body_lines
        if cur is None:
            return
        body = "\n".join(body_lines).strip()
        if body or cur.get("memory_id") is not None:
            cur["content"] = body
            entries.append(cur)
        cur = None
        body_lines = []

    for line in (markdown_text or "").splitlines():
        m = _HEADING_RE.match(line.strip())
        if m:
            _flush()
            hid = int(m.group(1)) if m.group(1) else None
            cur = {"memory_id": hid, "mtype": m.group(2).strip(), "tier": tier_fallback, "in_meta": True}
            body_lines = []
            continue
        if cur is None:
            continue
        if cur.get("in_meta"):
            mm = _META_RE.match(line.strip())
            if mm:
                key, val = mm.group(1), mm.group(2).strip()
                if key == "memory_id" and val.isdigit():
                    if cur["memory_id"] is not None and cur["memory_id"] != int(val):
                        raise HTTPException(400, "标题与属性中的记忆编号不一致。")
                    cur["memory_id"] = int(val)
                elif key == "memory_type" and val:
                    cur["mtype"] = val
                elif key == "tier" and val in VALID_MEMORY_TIERS:
                    cur["tier"] = val
                continue
            if line.strip() == "":
                continue
            cur["in_meta"] = False
        body_lines.append(line)
    _flush()
    return [{"memory_id": e["memory_id"], "mtype": e["mtype"], "tier": e["tier"], "content": e["content"]} for e in entries]


async def compute_memory_import_diff(
    session: AsyncSession,
    ws: Workspace,
    *,
    docs_by_tier: dict[str, str],
) -> dict[str, Any]:
    for text in docs_by_tier.values():
        _assert_no_secrets(text)

    parsed_entries: list[dict[str, Any]] = []
    submitted_tiers: set[str] = set()
    for tier, md_text in docs_by_tier.items():
        norm_tier = tier if tier in VALID_MEMORY_TIERS else "long_term"
        entries = parse_memory_markdown(md_text, default_tier=norm_tier)
        if not entries:
            if md_text.strip() != f"# Memory Export ({norm_tier})":
                raise HTTPException(400, "未找到可识别的记忆条目，请使用导出的 Markdown 格式。")
            continue
        submitted_tiers.add(norm_tier)
        parsed_entries.extend(entries)

    active_rows = (
        await session.scalars(
            select(MemoryItem)
            .where(MemoryItem.workspace_id == ws.id, MemoryItem.status == MemoryItem.STATUS_ACTIVE)
            .order_by(MemoryItem.id.asc())
        )
    ).all()
    by_id: dict[int, MemoryItem] = {int(r.id): r for r in active_rows}

    added: list[dict[str, Any]] = []
    modified: list[dict[str, Any]] = []
    seen_ids: set[int] = set()

    for entry in parsed_entries:
        mid = entry["memory_id"]
        mtype = str(entry["mtype"] or "").strip()
        content = re.sub(r"\s+", " ", str(entry["content"] or "").strip())
        if not content or (mtype in AUTONOMOUS_WRITABLE_TYPES and len(content) > MAX_MANUAL_MEMORY_CHARS):
            raise HTTPException(400, f"每条记忆需填写内容，最多 {MAX_MANUAL_MEMORY_CHARS} 个字符。")
        if mid is not None and (mid in seen_ids or mid not in by_id):
            raise HTTPException(409, "记忆编号重复或已失效，请重新导出后核对差异。")
        target_tier = normalize_tier(entry["tier"], mtype if mtype in AUTONOMOUS_WRITABLE_TYPES else None)

        if mid is not None and mid in by_id:
            existing = by_id[mid]
            seen_ids.add(mid)
            if existing.mtype in SYSTEM_PROTECTED_TYPES or mtype in SYSTEM_PROTECTED_TYPES:
                if content != re.sub(r"\s+", " ", existing.content.strip()) or mtype != existing.mtype:
                    raise HTTPException(status_code=403, detail=f"系统实证记忆（{existing.mtype}）受保护，禁止通过 Markdown 修改。")
                continue
            if mtype not in AUTONOMOUS_WRITABLE_TYPES:
                raise HTTPException(status_code=400, detail=f"不支持的记忆类型：{mtype}")
            if mtype != existing.mtype:
                raise HTTPException(400, "请保留原记忆类别。")
            if content != re.sub(r"\s+", " ", existing.content.strip()) or target_tier != existing.tier:
                modified.append({
                    "memory_id": existing.id,
                    "mtype": mtype,
                    "tier": target_tier,
                    "expected_revision": existing.revision,
                    "before_content": existing.content,
                    "before_tier": existing.tier,
                    "after_content": content,
                })
            continue

        if mtype in SYSTEM_PROTECTED_TYPES:
            raise HTTPException(status_code=403, detail=f"系统实证记忆类型（{mtype}）受保护，禁止新增或篡改。")
        if mtype not in AUTONOMOUS_WRITABLE_TYPES:
            raise HTTPException(status_code=400, detail=f"不支持的记忆类型：{mtype}")
        if content:
            added.append({"mtype": mtype, "tier": target_tier, "content": content})

    removed: list[dict[str, Any]] = []
    for row in active_rows:
        if row.mtype in SYSTEM_PROTECTED_TYPES or row.mtype not in AUTONOMOUS_WRITABLE_TYPES:
            continue
        if row.tier in submitted_tiers and int(row.id) not in seen_ids:
            removed.append({"memory_id": row.id, "expected_revision": row.revision, "mtype": row.mtype, "tier": row.tier, "content": row.content})

    diff_fields: list[dict[str, Any]] = []
    for item in added:
        diff_fields.append({"field": f"add:{item['mtype']}", "label": f"新增 {item['mtype']}", "before": "无", "after": item["content"][:160]})
    for item in modified:
        diff_fields.append({"field": f"memory:{item['memory_id']}", "label": f"修改 {item['mtype']} #{item['memory_id']}", "before": item["before_content"][:160], "after": item["after_content"][:160]})
    for item in removed:
        diff_fields.append({"field": f"memory:{item['memory_id']}", "label": f"移除 {item['mtype']} #{item['memory_id']}", "before": item["content"][:160], "after": "归档移除"})

    return {"added": added, "modified": modified, "removed": removed, "diff_fields": diff_fields}


def _validate_precomputed_diff(raw_diff: dict[str, Any]) -> dict[str, list[dict[str, Any]]]:
    added = list(raw_diff.get("added") or [])
    modified = list(raw_diff.get("modified") or [])
    removed = list(raw_diff.get("removed") or [])
    for item in added:
        if str(item.get("mtype") or "") in SYSTEM_PROTECTED_TYPES:
            raise ValueError(f"系统受保护记忆类型 {item.get('mtype')} 不允许直接导入。")
        _assert_no_secrets(str(item.get("content") or ""))
    for item in modified:
        if str(item.get("mtype") or "") in SYSTEM_PROTECTED_TYPES:
            raise ValueError(f"系统受保护记忆类型 {item.get('mtype')} 不允许直接导入修改。")
        _assert_no_secrets(str(item.get("after_content") or ""))
    for item in removed:
        if str(item.get("mtype") or "") in SYSTEM_PROTECTED_TYPES:
            raise ValueError(f"系统受保护记忆类型 {item.get('mtype')} 不允许通过导入移除。")
    return {"added": added, "modified": modified, "removed": removed}


async def import_diff_memory_op(session: AsyncSession, ctx: Any, params: Any) -> dict[str, Any]:
    args = params if isinstance(params, MemoryImportDiffArgs) else MemoryImportDiffArgs.model_validate(params)
    ws_id = int(getattr(ctx, "workspace_id"))
    ws = await session.get(Workspace, ws_id)
    if ws is None:
        raise ValueError(f"Workspace #{ws_id} not found")
    if args.diff is not None:
        diff = _validate_precomputed_diff(args.diff)
    else:
        docs: dict[str, str] = {}
        if args.files:
            for path, text in args.files.items():
                tier_name = "long_term"
                for candidate in MEMORY_TIERS:
                    if path.endswith(f"{candidate}.md"):
                        tier_name = candidate
                        break
                docs[tier_name] = text
        elif args.markdown is not None:
            t = args.tier if args.tier in VALID_MEMORY_TIERS else "long_term"
            docs[t] = args.markdown
        diff = await compute_memory_import_diff(session, ws, docs_by_tier=docs)
        diff.pop("diff_fields", None)
    applied = await apply_memory_import_diff(session, ws_id, diff)
    return {
        "ok": True,
        "summary": applied["summary"],
        "target_ref": f"memory:batch:{ws_id}",
        "before": {"steps": applied["steps"]},
        "after": applied["counts"],
        "undo_supported": bool(applied["steps"]),
        "client_effects": [{"type": "refresh_context"}],
    }


async def execute_memory_import_diff(
    session: AsyncSession,
    ws: Workspace,
    *,
    docs_by_tier: dict[str, str],
    principal: PolicyPrincipal | None = None,
    runtime: RuntimeCapabilities | None = None,
    pack: PackContract | None = None,
) -> dict[str, Any]:
    diff = await compute_memory_import_diff(session, ws, docs_by_tier=docs_by_tier)
    diff_fields = diff.pop("diff_fields", [])

    ws_prefs = ws.preferences if isinstance(ws.preferences, dict) else {}
    approval_mode = str(((ws_prefs.get("memory") or {}) if isinstance(ws_prefs.get("memory"), dict) else {}).get("edit_approval") or "required").strip().lower()
    auth_p = getattr(ws, "_auth_principal", None)
    is_demo = bool(getattr(ws, "is_demo", False) or ws.slug == "demo" or (principal.is_demo if principal else False))
    eff_principal = (
        PolicyPrincipal(
            is_owner=principal.is_owner,
            is_demo=is_demo,
            channel=principal.channel,
            account_id=principal.account_id,
            workspace_id=principal.workspace_id or ws.id,
            auth_method=principal.auth_method,
            account_tier=principal.account_tier,
        )
        if principal is not None
        else PolicyPrincipal(
            is_owner=bool(getattr(auth_p, "is_owner", ws.owner_account_id is None)),
            is_demo=is_demo,
            channel="web",
            account_id=getattr(auth_p, "account_id", ws.owner_account_id),
            workspace_id=ws.id,
            auth_method=str(getattr(auth_p, "auth_method", "pat") or "pat"),
            account_tier=str(getattr(auth_p, "account_tier", "standard") or "standard"),
        )
    )
    eff_runtime = (
        RuntimeCapabilities(
            paired_devices=runtime.paired_devices,
            online_devices=runtime.online_devices,
            device_capabilities=runtime.device_capabilities,
            spend_fuse_tripped=runtime.spend_fuse_tripped,
            session_write_mode=runtime.session_write_mode,
            web_search_enabled=runtime.web_search_enabled,
            has_ephemeral_code_upload=runtime.has_ephemeral_code_upload,
            bound_project_id=runtime.bound_project_id,
            settings_values={"memory.edit_approval": approval_mode, **dict(runtime.settings_values)},
        )
        if runtime is not None
        else RuntimeCapabilities(
            spend_fuse_tripped=bool(ws_prefs.get("spend_fuse_tripped")),
            settings_values={"memory.edit_approval": approval_mode},
        )
    )

    reg = get_harness_registry()
    res_kind = reg.resources.get("memory")
    if res_kind is None or "import_diff" not in res_kind.ops:
        ensure_plugins_bootstrapped()
        res_kind = reg.resources.get("memory")
    if res_kind is None or "import_diff" not in res_kind.ops:
        raise HTTPException(status_code=500, detail="memory.import_diff resource op is not registered.")
    op_spec = res_kind.ops["import_diff"]
    decision = PolicyEngine().decide(eff_principal, eff_runtime, pack, (res_kind, op_spec), payload={"diff": diff})

    if decision.outcome in ("deny", "secret_form"):
        raise HTTPException(
            status_code=403,
            detail={
                "code": decision.reason_code or "POLICY_DENIED",
                "message": decision.message,
                "ui_navigate": decision.ui_navigate,
            },
        )

    if not (diff["added"] or diff["modified"] or diff["removed"]):
        return {"status": "noop", "applied": False, "diff": diff, "diff_fields": []}

    if decision.outcome in ("hitl", "confirm_phrase"):
        inv = ToolInvocation(
            workspace_id=ws.id,
            tool_call_id=f"memory_import_diff:{uuid4().hex[:12]}",
            tool_name="propose_resource_change",
            side_effect_level="PROPOSAL_WRITE",
            idempotency_key=f"memory_import_diff:{ws.id}:{uuid4().hex}",
            status=ToolInvocation.STATUS_PENDING,
            arguments_json={"kind": "memory", "op": "import_diff", "params": {"diff": diff}},
            summary_json={
                "title": "确认 Markdown 记忆变更",
                "summary": f"待审批变更：新增 {len(diff['added'])}、修改 {len(diff['modified'])}、移除 {len(diff['removed'])}",
                "resource_kind": "memory",
                "resource_op": "import_diff",
                "diff_fields": diff_fields,
                "diff": diff,
                **decision.to_card_payload(),
            },
        )
        session.add(inv)
        await session.commit()
        await session.refresh(inv)
        return {
            "status": "pending_approval",
            "applied": False,
            "invocation_id": inv.id,
            "diff": diff,
            "diff_fields": diff_fields,
        }

    applied = await apply_memory_import_diff(session, ws.id, diff)
    if not applied["steps"]:
        return {"status": "noop", "applied": False, "diff": diff, "diff_fields": []}
    audit = await record_config_audit(
        session,
        workspace_id=ws.id,
        actor_account_id=eff_principal.account_id,
        domain="learning",
        action="memory.import_diff",
        risk_tier=decision.risk_tier,
        target_ref=f"memory:batch:{ws.id}",
        summary=applied["summary"],
        before={"_undo_kind": "resource_op", "_resource_kind": "memory", "_undo_op": "import_diff", "before": {"steps": applied["steps"]}},
        after=applied["counts"],
        undo_supported=True,
    )
    await session.commit()
    return {
        "status": "applied",
        "applied": True,
        "audit_id": audit.id,
        "audit_ids": [audit.id],
        "diff": diff,
        "diff_fields": diff_fields,
    }
