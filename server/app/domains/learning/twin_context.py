"""Single-source-of-truth Digital Twin context loader (`ProfileCard` + `agent.md`) across all modules."""
from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

from app.domains.learning.agent_md_sections import parse_agent_md_sections
from app.domains.learning.profile_card import ProfileCard, build_profile_card
from app.platform.workspace.authored_store import get_authored_store

_log = logging.getLogger(__name__)

DEFAULT_MAX_AGENT_MD_CHARS = 1200
_BREAKOUT_TAG_RE = re.compile(
    r"</?\s*(?:digital_twin_profile_card|workspace_agent_instructions|INTERVIEWBUDDY_INPUT_DATA|source_data)\b[^>]*>",
    re.I,
)
_MARKDOWN_DECOR_RE = re.compile(r"[`*_#<>\{\}\[\]]+")


def _neutralize_tags(text: str) -> str:
    return _BREAKOUT_TAG_RE.sub("", str(text or "")).strip()


def _strip_markdown_for_speech(text: str) -> str:
    cleaned = _MARKDOWN_DECOR_RE.sub(" ", _neutralize_tags(text))
    return re.sub(r"\s+", " ", cleaned).strip()


@dataclass(frozen=True)
class UnifiedTwinContext:
    """Compact, provenance-bounded snapshot of the learner's Digital Twin (`ProfileCard` + `agent.md`)."""

    workspace_id: int
    pack_id: str
    profile_card_text: str = ""
    agent_md_excerpt: str = ""
    blocks: dict[str, list[str]] = field(default_factory=dict)
    token_count: int = 0

    @property
    def is_empty(self) -> bool:
        has_block_content = any(bool(items) for items in self.blocks.values())
        return not has_block_content and not self.agent_md_excerpt

    def to_prompt_block(self, *, max_card_chars: int = 2400, max_agent_md_chars: int = 1200) -> str:
        """Render an XML-framed prompt block with neutralized inner tags and guaranteed closing delimiters."""
        if self.is_empty:
            return ""
        parts: list[str] = []
        if any(bool(items) for items in self.blocks.values()) and self.profile_card_text:
            inner_card = _neutralize_tags(self.profile_card_text)[:max_card_chars].strip()
            if inner_card:
                parts.append(f"<digital_twin_profile_card>\n{inner_card}\n</digital_twin_profile_card>")
        agent_txt = _neutralize_tags(self.agent_md_excerpt)[:max_agent_md_chars].strip()
        if agent_txt:
            parts.append(f"<workspace_agent_instructions>\n{agent_txt}\n</workspace_agent_instructions>")
        return "\n".join(parts)

    def to_brief_dict(self, *, max_item_chars: int = 200, max_agent_md_chars: int = 1200) -> dict[str, Any]:
        """Return a compact, non-duplicated structured dict suitable for JSON LLM payloads."""
        if self.is_empty:
            return {}
        out: dict[str, Any] = {}
        for key in ("target_focus", "project_chips", "combat_power", "pinned_habits"):
            vals = self.blocks.get(key) or []
            cleaned = [_neutralize_tags(str(v))[:max_item_chars] for v in vals[:4] if str(v).strip()]
            if cleaned:
                out[key] = cleaned
        agent_txt = _neutralize_tags(self.agent_md_excerpt)[:max_agent_md_chars].strip()
        if agent_txt:
            out["agent_instructions"] = agent_txt
        return out

    def exam_rubric_hint(self, *, max_chars: int = 300) -> str:
        """Extract only the external interview-rubric standards from agent.md (safe for voice mock interviewer)."""
        if not self.agent_md_excerpt:
            return ""
        sections = parse_agent_md_sections(self.agent_md_excerpt)
        rubric_items = [
            _strip_markdown_for_speech(item)
            for item in (sections.get("exam_rubric") or [])
            if _strip_markdown_for_speech(item)
        ]
        if rubric_items:
            return "；".join(rubric_items)[:max_chars]
        return ""


async def load_unified_twin_context(
    session: AsyncSession,
    workspace_id: int,
    *,
    pack_id: str | None = None,
    language: str = "zh-CN",
    max_agent_md_chars: int = DEFAULT_MAX_AGENT_MD_CHARS,
) -> UnifiedTwinContext:
    """Load canonical `ProfileCard` and `agent.md` inside nested savepoints so caller writes stay safe."""
    card: ProfileCard | None = None
    try:
        async with session.begin_nested():
            card = await build_profile_card(session, workspace_id, pack_id=pack_id, language=language)
    except Exception as exc:
        _log.warning("UnifiedTwinContext failed to build ProfileCard for ws=%s (%s)", workspace_id, type(exc).__name__)

    agent_md = ""
    try:
        async with session.begin_nested():
            doc = await get_authored_store(session).get(workspace_id, "agent.md")
            if doc is not None and doc.content:
                agent_md = str(doc.content).strip()[:max_agent_md_chars]
    except Exception as exc:
        _log.warning("UnifiedTwinContext failed to load agent.md for ws=%s (%s)", workspace_id, type(exc).__name__)

    if card is None:
        return UnifiedTwinContext(
            workspace_id=workspace_id,
            pack_id=str(pack_id or "ai-engineering"),
            profile_card_text="",
            agent_md_excerpt=agent_md,
            blocks={},
            token_count=0,
        )

    return UnifiedTwinContext(
        workspace_id=workspace_id,
        pack_id=card.pack_id,
        profile_card_text=card.to_prompt_text(),
        agent_md_excerpt=agent_md,
        blocks={k: list(v) for k, v in card.blocks.items()},
        token_count=card.token_count,
    )


__all__ = ["UnifiedTwinContext", "load_unified_twin_context"]
