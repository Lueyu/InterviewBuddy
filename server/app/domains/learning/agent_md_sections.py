"""Dual-track agent.md management (对内讲解风格 / 对外考场标尺) with PolicyEngine + ConfigAuditLog."""
from __future__ import annotations

import re
from collections.abc import Sequence
from datetime import datetime, timezone
from difflib import SequenceMatcher
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.contracts.specs import PolicyPrincipal, RuntimeCapabilities
from app.ai.harness.policy.engine import PolicyEngine, PolicyTarget
from app.domains.config_control.audit import record_config_audit
from app.models import JdSource, MemoryItem, Workspace
from app.platform.workspace.authored_store import (
    AuthoredSecretRejectedError,
    ensure_no_authored_secrets,
    get_authored_store,
)

EXPLAIN_STYLE_HEADER = "## 对内讲解风格"
EXAM_RUBRIC_HEADER = "## 对外考场标尺"
MAX_ITEMS_PER_SECTION = 8
MAX_AGENT_MD_COMBINED_CHARS = 1200
MAX_AGENT_MD_ITEM_CHARS = 220

_LAYMAN_DOWNGRADE_MARKERS = (
    "降低要求",
    "降低难度",
    "降低标尺",
    "降级",
    "放水",
    "不追问源码",
    "不问原理",
    "不用量化",
    "通俗比喻即可通过",
    "比喻即可",
    "downgrade",
    "lower bar",
    "skip deep",
    "go easy",
)


def _clean_item(text: str) -> str:
    cleaned = re.sub(r"^[-*•\d.)\s]+", "", str(text or "").strip())
    return re.sub(r"\s+", " ", cleaned).strip()[:MAX_AGENT_MD_ITEM_CHARS]


def _item_prefix_key(text: str) -> str:
    for sep in ("：", ":"):
        if sep in text:
            head = text.split(sep, 1)[0].strip().lower()
            if 2 <= len(head) <= 24:
                return head
    return ""


def _items_similar(a: str, b: str) -> bool:
    na, nb = a.strip().lower(), b.strip().lower()
    if not na or not nb:
        return False
    if na == nb:
        return True
    ka, kb = _item_prefix_key(na), _item_prefix_key(nb)
    if ka and ka == kb:
        return True
    if SequenceMatcher(None, na, nb).ratio() >= 0.58:
        return True
    return False


def _merge_items(existing: Sequence[str], incoming: Sequence[str], *, mode: str) -> list[str]:
    base = [] if mode == "replace" else [_clean_item(x) for x in existing if _clean_item(x)]
    result = list(base)
    for raw in incoming:
        item = _clean_item(raw)
        if not item:
            continue
        replaced = False
        for idx, prev in enumerate(result):
            if _items_similar(prev, item):
                result[idx] = item
                replaced = True
                break
        if not replaced:
            result.append(item)
    if len(result) > MAX_ITEMS_PER_SECTION:
        result = result[-MAX_ITEMS_PER_SECTION:]
    return result


def _assert_no_layman_downgrade(exam_items: Sequence[str]) -> None:
    for raw in exam_items:
        lowered = str(raw or "").lower()
        if any(marker in lowered for marker in _LAYMAN_DOWNGRADE_MARKERS):
            raise ValueError("对外考场标尺受目标岗位胜任力标准锁定，禁止放水或通俗降级。")


_EXAM_RUBRIC_HEADING_RE = re.compile(r"^#{1,6}\s*对外考场标尺\b")


def validate_raw_agent_md_content(content: str) -> dict[str, Any]:
    """Single-source validator for raw `agent.md` Markdown (Settings GUI + `propose_resource_change`)."""
    if not isinstance(content, str):
        raise ValueError("agent.md 内容必须为字符串。")
    normalized = content.replace("\r\n", "\n").strip()
    if not normalized:
        raise ValueError("agent.md 内容不能为空。")
    ensure_no_authored_secrets(normalized)
    if len(normalized) > MAX_AGENT_MD_COMBINED_CHARS:
        raise ValueError(
            f"agent.md 内容超出 {MAX_AGENT_MD_COMBINED_CHARS} 字上限（当前 {len(normalized)} 字），请精简或将多步骤流程移入 skills/*.md。"
        )
    parsed = parse_agent_md_sections(normalized)
    # Enforce anti-downgrade across parsed rubric items, any heading level (`#`..`######`), and whole-doc lines
    # so deleting or renaming `## 对外考场标尺` can never bypass the exam-rigor guardrail.
    all_lines = [line.strip() for line in normalized.splitlines() if line.strip()]
    exam_raw_lines: list[str] = [*parsed["exam_rubric"], *all_lines]
    _assert_no_layman_downgrade(exam_raw_lines)
    return {
        "content": normalized,
        "sections": parsed,
        "char_count": len(normalized),
        "max_chars": MAX_AGENT_MD_COMBINED_CHARS,
    }


async def build_default_agent_md(session: AsyncSession, workspace_id: int) -> str:
    """Render default dual-track `agent.md` starter template grounded in workspace target role/level."""
    rubric_line = await _default_benchmark_rubric_line(session, workspace_id)
    return _render_dual_track_markdown([], [rubric_line])


def parse_agent_md_sections(markdown_text: str) -> dict[str, list[str]]:
    """Parse structured dual-track sections out of agent.md text."""
    sections: dict[str, list[str]] = {"explain_style": [], "exam_rubric": []}
    current: str | None = None
    for raw_line in str(markdown_text or "").splitlines():
        line = raw_line.strip()
        if line.startswith(EXPLAIN_STYLE_HEADER):
            current = "explain_style"
            continue
        if line.startswith(EXAM_RUBRIC_HEADER):
            current = "exam_rubric"
            continue
        if line.startswith("## "):
            current = None
            continue
        if current and line.startswith(("-", "*")):
            item = _clean_item(line)
            if item:
                sections[current].append(item)
    return sections


def _render_dual_track_markdown(explain_items: list[str], exam_items: list[str]) -> str:
    ex_list = list(explain_items[:MAX_ITEMS_PER_SECTION])
    rb_list = list(exam_items[:MAX_ITEMS_PER_SECTION])

    def _build(ex: list[str], rb: list[str]) -> str:
        lines = [EXPLAIN_STYLE_HEADER]
        if ex:
            lines.extend(f"- {item}" for item in ex)
        else:
            lines.append("- （未设置，可通过反馈自然习惯或手动补充）")
        lines.append("")
        lines.append(EXAM_RUBRIC_HEADER)
        if rb:
            lines.extend(f"- {item}" for item in rb)
        else:
            lines.append("- 严守目标岗位真实生产量化与源码深度标准")
        return "\n".join(lines).strip()

    rendered = _build(ex_list, rb_list)
    while len(rendered) > MAX_AGENT_MD_COMBINED_CHARS and len(ex_list) > 1:
        ex_list.pop(0)
        rendered = _build(ex_list, rb_list)
    if len(rendered) > MAX_AGENT_MD_COMBINED_CHARS and ex_list:
        rb_only = _build([], rb_list)
        if len(rb_only) < MAX_AGENT_MD_COMBINED_CHARS - 20:
            avail = max(16, MAX_AGENT_MD_COMBINED_CHARS - len(rb_only) + len("- （未设置，可通过反馈自然习惯或手动补充）") - 4)
            ex_list[-1] = ex_list[-1][:avail].rstrip()
            rendered = _build(ex_list, rb_list)
    if len(rendered) > MAX_AGENT_MD_COMBINED_CHARS:
        budget_per_item = max(24, (MAX_AGENT_MD_COMBINED_CHARS - 120) // max(1, len(ex_list) + len(rb_list)))
        ex_list = [item[:budget_per_item].rstrip() for item in ex_list]
        rb_list = [item[:budget_per_item].rstrip() for item in rb_list]
        rendered = _build(ex_list, rb_list)
    if len(rendered) > MAX_AGENT_MD_COMBINED_CHARS:
        rendered = rendered[:MAX_AGENT_MD_COMBINED_CHARS].rstrip()
    return rendered


async def _default_benchmark_rubric_line(session: AsyncSession, workspace_id: int) -> str:
    ws = await session.get(Workspace, workspace_id)
    role = str(getattr(ws, "target_role", "") or "").strip() if ws is not None else ""
    level = str(getattr(ws, "target_level", "") or "").strip() if ws is not None else ""
    if not role or not level:
        jd = await session.scalar(
            select(JdSource)
            .where(JdSource.workspace_id == workspace_id, JdSource.status == "active")
            .order_by(JdSource.id.desc())
            .limit(1)
        )
        if jd is not None:
            role = role or str(jd.role or "").strip()
            level = level or str(jd.level or "").strip()
    role_disp = role or "ai_agent_engineer"
    level_disp = level or "P6+"
    return f"目标岗位 {role_disp} ({level_disp}) 标尺：严守架构权衡、真实量化指标与源码边界追问，不降标准。"


async def update_agent_md_dual_track(
    session: AsyncSession,
    workspace_id: int,
    *,
    explain_items: Sequence[str] | None = None,
    exam_items: Sequence[str] | None = None,
    mode: str = "merge",
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    summary: str = "更新双轨记忆文件 agent.md",
) -> dict[str, Any]:
    """Safely update dual-track agent.md through PolicyEngine (T1), secret scrub, and ConfigAuditLog."""
    if exam_items is not None:
        _assert_no_layman_downgrade(exam_items)

    decision = PolicyEngine().decide(
        principal,
        runtime,
        None,
        PolicyTarget(name="twin.agent_md.update", risk="T1", undo_supported=True, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise PermissionError(f"Policy denied agent.md update: {decision.message}")

    store = get_authored_store(session)
    existing_doc = await store.get(workspace_id, "agent.md")
    existed = existing_doc is not None
    prev_content = existing_doc.content if existing_doc is not None else ""
    parsed = parse_agent_md_sections(prev_content)

    next_explain = parsed["explain_style"] if explain_items is None else _merge_items(parsed["explain_style"], explain_items, mode=mode)
    if exam_items is not None:
        next_exam = _merge_items(parsed["exam_rubric"], exam_items, mode=mode)
    elif parsed["exam_rubric"]:
        next_exam = parsed["exam_rubric"]
    else:
        next_exam = [await _default_benchmark_rubric_line(session, workspace_id)]

    rendered = _render_dual_track_markdown(next_explain, next_exam)
    try:
        ensure_no_authored_secrets(rendered)
    except AuthoredSecretRejectedError as exc:
        raise ValueError(f"agent.md contains disallowed secret material: {exc}") from exc

    saved = await store.put(
        workspace_id,
        "agent.md",
        rendered,
        expected_version=existing_doc.version if existing_doc is not None else None,
    )
    before_payload: dict[str, Any] = {
        "_undo_kind": "resource_op",
        "_resource_kind": "profile_doc",
        "_undo_op": "update" if existed else "create",
        "op": "update_profile_doc" if existed else "create_profile_doc",
        "file_path": "agent.md",
        "existed": existed,
    }
    if existed:
        before_payload["content"] = prev_content

    audit = await record_config_audit(
        session,
        workspace_id=workspace_id,
        domain="twin",
        action="twin.agent_md.update",
        summary=summary,
        risk_tier="T1",
        target_ref="authored:agent.md",
        before=before_payload,
        after={"file_path": "agent.md", "content": rendered, "version": saved.version},
        undo_supported=True,
        actor_account_id=principal.account_id,
    )
    parsed_final = parse_agent_md_sections(rendered)
    return {
        "path": "agent.md",
        "version": saved.version,
        "content": rendered,
        "sections": parsed_final,
        "audit_id": audit.id,
        "char_count": len(rendered),
    }


async def update_agent_md_raw(
    session: AsyncSession,
    workspace_id: int,
    *,
    content: str,
    expected_version: int | None = None,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
    summary: str = "通过设置页编辑 agent.md",
) -> dict[str, Any]:
    """Validate and save raw `agent.md` Markdown through PolicyEngine (T1), guardrails, and ConfigAuditLog."""
    decision = PolicyEngine().decide(
        principal,
        runtime,
        None,
        PolicyTarget(name="twin.agent_md.update", risk="T1", undo_supported=True, target_kind="resource_op"),
    )
    if decision.kind != "allow":
        raise PermissionError(f"Policy denied agent.md update: {decision.message}")

    checked = validate_raw_agent_md_content(content)
    normalized = checked["content"]

    store = get_authored_store(session)
    existing_doc = await store.get(workspace_id, "agent.md")
    existed = existing_doc is not None
    prev_content = existing_doc.content if existing_doc is not None else ""
    saved = await store.put(
        workspace_id,
        "agent.md",
        normalized,
        expected_version=expected_version if expected_version is not None else (existing_doc.version if existing_doc is not None else None),
    )
    before_payload: dict[str, Any] = {
        "_undo_kind": "resource_op",
        "_resource_kind": "profile_doc",
        "_undo_op": "update" if existed else "create",
        "op": "update_profile_doc" if existed else "create_profile_doc",
        "file_path": "agent.md",
        "existed": existed,
    }
    if existed:
        before_payload["content"] = prev_content
    audit = await record_config_audit(
        session,
        workspace_id=workspace_id,
        domain="twin",
        action="twin.agent_md.update",
        summary=summary,
        risk_tier="T1",
        target_ref="authored:agent.md",
        before=before_payload,
        after={"file_path": "agent.md", "content": normalized, "version": saved.version},
        undo_supported=True,
        actor_account_id=principal.account_id,
    )
    return {
        "path": "agent.md",
        "version": saved.version,
        "content": normalized,
        "sections": checked["sections"],
        "explain_style": checked["sections"]["explain_style"],
        "exam_rubric": checked["sections"]["exam_rubric"],
        "audit_id": audit.id,
        "char_count": checked["char_count"],
        "max_chars": MAX_AGENT_MD_COMBINED_CHARS,
        "updated_at": saved.updated_at.isoformat() if saved.updated_at else None,
    }


async def sync_benchmark_exam_rubric(
    session: AsyncSession,
    workspace_id: int,
    *,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
) -> dict[str, Any]:
    """Sync ## 对外考场标尺 directly from workspace target_role / target_level."""
    rubric_line = await _default_benchmark_rubric_line(session, workspace_id)
    return await update_agent_md_dual_track(
        session,
        workspace_id,
        exam_items=[rubric_line],
        mode="merge",
        principal=principal,
        runtime=runtime,
        summary="同步目标岗位考场标尺到 agent.md",
    )


async def record_comprehension_friction_signal(
    session: AsyncSession,
    workspace_id: int,
    *,
    topic: str,
    signal_text: str,
    principal: PolicyPrincipal,
    runtime: RuntimeCapabilities,
) -> dict[str, Any]:
    """Track '太抽象/没看懂' friction signals and induce explain style after >=2 cross-topic signals."""
    topic_norm = str(topic or "general").strip().lower() or "general"
    slot_key = "twin:friction_signals"
    existing = await session.scalar(
        select(MemoryItem).where(
            MemoryItem.workspace_id == workspace_id,
            MemoryItem.slot_key == slot_key,
            MemoryItem.status == MemoryItem.STATUS_ACTIVE,
        )
    )
    now = datetime.now(timezone.utc)
    if existing is None:
        signals = [{"topic": topic_norm, "text": str(signal_text or "")[:120], "at": now.isoformat()}]
        existing = MemoryItem(
            workspace_id=workspace_id,
            mtype="LearningPreference",
            content="隐式理解摩擦信号追踪（跨话题自动归纳对内讲解风格）",
            tier=MemoryItem.TIER_SHORT_TERM,
            slot_key=slot_key,
            source="coach_observation",
            status=MemoryItem.STATUS_ACTIVE,
            meta={"signals": signals, "induced": False},
            confirmed_at=now,
        )
        session.add(existing)
        await session.flush()
        return {"induced": False, "distinct_topics": 1}

    meta = dict(existing.meta or {})
    signals = list(meta.get("signals") or [])
    signals.append({"topic": topic_norm, "text": str(signal_text or "")[:120], "at": now.isoformat()})
    signals = signals[-12:]
    distinct_topics = {str(s.get("topic") or "").lower() for s in signals if s.get("topic")}
    induced = False
    update_result: dict[str, Any] | None = None
    if len(distinct_topics) >= 2 and not meta.get("induced"):
        induced_rule = "理解偏好：遇抽象概念先给直觉生活比喻与具体示例，再展开源码与工程权衡"
        update_result = await update_agent_md_dual_track(
            session,
            workspace_id,
            explain_items=[induced_rule],
            mode="merge",
            principal=principal,
            runtime=runtime,
            summary="跨话题理解摩擦自动归纳对内讲解风格",
        )
        meta["induced"] = True
        induced = True
    meta["signals"] = signals
    existing.meta = meta
    existing.updated_at = now
    await session.flush()
    return {
        "induced": induced,
        "distinct_topics": len(distinct_topics),
        "agent_md": update_result,
    }


__all__ = [
    "EXAM_RUBRIC_HEADER",
    "EXPLAIN_STYLE_HEADER",
    "MAX_AGENT_MD_COMBINED_CHARS",
    "MAX_ITEMS_PER_SECTION",
    "build_default_agent_md",
    "parse_agent_md_sections",
    "record_comprehension_friction_signal",
    "sync_benchmark_exam_rubric",
    "update_agent_md_dual_track",
    "update_agent_md_raw",
    "validate_raw_agent_md_content",
]
