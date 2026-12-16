"""项目深挖子代理确定性条件路由状态图（B3/B9）。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from app.ai.harness.workflow.session_mode import ProjectTransition, _CALL_CHAIN_QUERY_RE

_EVIDENCE_GUIDANCE = (
    " Distinguish code evidence, user claims and inference. In prose use labels in the user's language "
    "(e.g. 代码事实、用户自述、推测). Keep provenance keys in structured data only."
)


@dataclass(frozen=True)
class ProjectConditionalEval:
    transition: ProjectTransition
    badge_code: str
    title_zh: str
    title_en: str
    reason_zh: str
    reason_en: str
    coach_title_zh: str
    coach_title_en: str
    coach_reason_zh: str
    coach_reason_en: str
    signals: dict[str, Any]
    prompt_directive: str


def evaluate_project_subagent_signals(
    *,
    project_id: int | None,
    sources: list[dict[str, Any]],
    question: str,
    action: str,
    prior_revision: int = 0,
) -> tuple[ProjectConditionalEval, dict[str, Any]]:
    """Deterministic conditional state graph for `project` read-only subagent code deep-dives."""
    code_sources = [s for s in sources if str(s.get("kind", "")).startswith("project_code")]
    doc_sources = [s for s in sources if str(s.get("kind", "")).startswith("project_") and s not in code_sources]
    gap_sources = [s for s in sources if s.get("kind") == "scope_gap"]
    wants_chain = bool(_CALL_CHAIN_QUERY_RE.search(question or ""))

    signals = {
        "project_bound": project_id is not None,
        "code_span_count": len(code_sources),
        "project_doc_count": len(doc_sources),
        "scope_gap_count": len(gap_sources),
        "call_chain_requested": wants_chain,
    }

    if project_id is None:
        title_zh = "项目深挖 · 待关联项目仓库"
        title_en = "Project Deep-Dive · Link a Repository"
        reason_zh = "当前未关联项目仓库，将基于你的口述内容协助梳理，不臆造代码实现细节。"
        reason_en = "No repository linked yet — structuring your narrative strictly from what you share."
        ev = ProjectConditionalEval(
            transition="REQUIRE_PROJECT_BINDING",
            badge_code="NO_REPO -> BIND",
            title_zh=title_zh,
            title_en=title_en,
            reason_zh=reason_zh,
            reason_en=reason_en,
            coach_title_zh=title_zh,
            coach_title_en=title_en,
            coach_reason_zh=reason_zh,
            coach_reason_en=reason_en,
            signals=signals,
            prompt_directive=(
                "[Project Subagent State: REQUIRE_PROJECT_BINDING]\n"
                "No project repository is currently bound. Help structure the user's "
                "experience based strictly on their statements, and explicitly note which code-level evidence "
                "requires binding a project repository first."
            ),
        )
    elif len(code_sources) == 0:
        title_zh = "项目深挖 · 源码证据待补充"
        title_en = "Project Deep-Dive · Code evidence needed"
        reason_zh = "已关联项目材料，当前没有可引用的源码片段，无法核实实现。"
        reason_en = "Project materials are linked. No source excerpts are available to check the implementation."
        ev = ProjectConditionalEval(
            transition="LOCATE_ENTRY_SYMBOLS",
            badge_code="INIT -> LOCATE_SYMBOLS",
            title_zh=title_zh,
            title_en=title_en,
            reason_zh=reason_zh,
            reason_en=reason_en,
            coach_title_zh=title_zh,
            coach_title_en=title_en,
            coach_reason_zh=reason_zh,
            coach_reason_en=reason_en,
            signals=signals,
            prompt_directive=(
                "[Project Subagent State: LOCATE_ENTRY_SYMBOLS]\n"
                "No code spans are available yet. Before making implementation claims, use "
                "`code_search_text` to locate entry points and `code_read_slices` to verify the lines. "
                "If access is unavailable, explain what remains unverified." + _EVIDENCE_GUIDANCE
            ),
        )
    elif action == "improve" or len(gap_sources) > 0:
        title_zh = f"项目深挖 · 架构短板与优化建议（含 {len(code_sources)} 条代码引用）"
        title_en = f"Project Deep-Dive · Improvement Plan ({len(code_sources)} code spans)"
        reason_zh = "先看现有片段能说明什么，再列出还需验证的优化建议。"
        reason_en = "Separate what the excerpts show from proposed improvements that still need testing."
        ev = ProjectConditionalEval(
            transition="PROPOSE_GAP_REMEDIATION",
            badge_code="GAPS -> REMEDIATE",
            title_zh=title_zh,
            title_en=title_en,
            reason_zh=reason_zh,
            reason_en=reason_en,
            coach_title_zh=title_zh,
            coach_title_en=title_en,
            coach_reason_zh=reason_zh,
            coach_reason_en=reason_en,
            signals=signals,
            prompt_directive=(
                "[Project Subagent State: PROPOSE_GAP_REMEDIATION]\n"
                "Ground every architectural bottleneck and remediation step in verified repository file spans "
                "(use `code_read_slices` to inspect adjacent lines). Never claim unimplemented work was done."
                + _EVIDENCE_GUIDANCE
            ),
        )
    elif wants_chain or len(code_sources) < 2:
        title_zh = f"项目深挖 · 执行链路梳理（含 {len(code_sources)} 条代码引用）"
        title_en = f"Project Deep-Dive · Execution Path Walkthrough ({len(code_sources)} spans)"
        reason_zh = "可从入口函数开始，逐步核对上下游调用关系。"
        reason_en = "Start at the entry point and check each call against the available source."
        ev = ProjectConditionalEval(
            transition="TRACE_CALL_CHAIN",
            badge_code="SPAN -> TRACE_CHAIN",
            title_zh=title_zh,
            title_en=title_en,
            reason_zh=reason_zh,
            reason_en=reason_en,
            coach_title_zh=title_zh,
            coach_title_en=title_en,
            coach_reason_zh=reason_zh,
            coach_reason_en=reason_en,
            signals=signals,
            prompt_directive=(
                "[Project Subagent State: TRACE_CALL_CHAIN]\n"
                "Trace the concrete execution path from entry point to downstream effect boundaries. "
                "For missing callees, use `code_search_text` and `code_read_slices` to verify them before citing."
                + _EVIDENCE_GUIDANCE
            ),
        )
    else:
        title_zh = f"项目深挖 · STAR 面试表达打磨（含 {len(code_sources)} 条代码引用）"
        title_en = f"Project Deep-Dive · STAR Interview Narrative ({len(code_sources)} spans)"
        reason_zh = "代码片段可以说明具体实现，个人贡献还需要你补充说明。"
        reason_en = "Code excerpts can show how a feature works. Explain which parts you contributed."
        ev = ProjectConditionalEval(
            transition="SYNTHESIZE_STAR_DEFENSE",
            badge_code="VERIFIED -> STAR_DEFENSE",
            title_zh=title_zh,
            title_en=title_en,
            reason_zh=reason_zh,
            reason_en=reason_en,
            coach_title_zh=title_zh,
            coach_title_en=title_en,
            coach_reason_zh=reason_zh,
            coach_reason_en=reason_en,
            signals=signals,
            prompt_directive=(
                "[Project Subagent State: SYNTHESIZE_STAR_DEFENSE]\n"
                "Multiple repository code spans are verified. Synthesize an interview-ready STAR narrative and "
                "anticipate 2 deep interviewer follow-ups." + _EVIDENCE_GUIDANCE
            ),
        )

    next_rev = prior_revision + 1
    persisted = {
        "mode": "project_subagent",
        "revision": next_rev,
        "project_id": project_id,
        "transition": ev.transition,
        "badge_code": ev.badge_code,
        "signal_source": "deterministic_repo_evidence",
        "title_zh": ev.title_zh,
        "title_en": ev.title_en,
        "reason_zh": ev.reason_zh,
        "reason_en": ev.reason_en,
        "coach_title_zh": ev.coach_title_zh,
        "coach_title_en": ev.coach_title_en,
        "coach_reason_zh": ev.coach_reason_zh,
        "coach_reason_en": ev.coach_reason_en,
        "signals": ev.signals,
    }
    return ev, persisted
