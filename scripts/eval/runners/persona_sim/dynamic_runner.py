"""Dynamic Persona-Driven Multi-Turn User Simulator (G1-G4, G7).

Features:
- Anti-sycophancy structured JSON turn generator (utterance + friction_points + frustration + stop_reason)
- Deterministic `sim_seed` per (persona, trial, turn)
- Full-horizon context digest (fixes the [-6:] x 800-char truncation cliff on 8-12 turn runs)
- Cross-family simulator model guard (never uses the same model family as target_model)
- Mid-turn real HITL ToolProposalCard approve/reject decisions
- Per-persona Memory/StudyNote write isolation cleanup inside `eval-golden`
"""
from __future__ import annotations

import json
import re
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import httpx

from ... import DEFAULT_SIMULATOR_ADVERSARIAL, DEFAULT_SIMULATOR_STANDARD
from ...core.budget import BudgetTracker
from ...core.config import (
    EvalRuntimeConfig,
    is_raw_ip_host,
    redact_text,
    request_with_retry,
    resolve_gateway_api_key,
)
from ...core.scenarios import ScenarioSpec
from ...core.tool_contract import extract_invocation_target
from ..executors.common import load_sample_repo_authorized_folder
from .schema import PersonaSpec, USER_STOP_REASONS

_JSON_BLOCK_RE = re.compile(r"\{.*\}", flags=re.S)
_CODE_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*|\s*```\s*$", flags=re.I)
_UTTERANCE_STR_RE = re.compile(r'"utterance"\s*:\s*"((?:[^"\\]|\\.)*)', flags=re.S)
_MONOLOGUE_STR_RE = re.compile(r'"internal_monologue"\s*:\s*"((?:[^"\\]|\\.)*)', flags=re.S)
_GOAL_PROGRESS_RE = re.compile(r'"goal_progress"\s*:\s*"(none|partial|achieved)"')
_FRUSTRATION_RE = re.compile(r'"frustration_level"\s*:\s*(\d+)')
_HITL_DECISION_RE = re.compile(r'"mid_turn_hitl_decision"\s*:\s*"(none|approve|reject)"')
_SHOULD_STOP_RE = re.compile(r'"should_stop"\s*:\s*(true|false)', flags=re.I)
_STOP_REASON_RE = re.compile(r'"stop_reason"\s*:\s*"([^"\\]+)')
_SIM_JSON_KEY_RE = re.compile(
    r'"(?:utterance|internal_monologue|goal_progress|frustration_level|friction_points|mid_turn_hitl_decision|should_stop|stop_reason)"\s*:'
)
_INCOMPLETE_UNICODE_ESCAPE_RE = re.compile(r"((?:^|[^\\])(?:\\\\)*)\\u[0-9a-fA-F]{0,3}$")

_RECENT_TURN_CHAR_LIMIT = 3600
_VISUAL_DIGEST_MAX_CHARS = 1800
_SIMULATOR_MAX_TOKENS = 1024

_BLOCK_TYPE_TO_TOOL: dict[str, str] = {
    "table": "render_table",
    "code_block": "render_code_block",
    "diagram": "render_diagram",
    "analogy_card": "render_analogy_card",
    "step_stepper": "render_step_stepper",
    "interactive_lab": "render_interactive_lab",
    "demo": "render_interactive_lab",
    "chart": "render_metric_chart",
    "micro_check": "render_micro_check",
    "interview_playbook": "render_interview_playbook",
    "playbook": "render_interview_playbook",
    "formula_breakdown": "render_formula_breakdown",
    "mindmap": "render_mindmap",
}

_BANNED_SYCOPHANCY_PHRASES = (
    "非常直观",
    "非常流畅",
    "无缝衔接",
    "非常感谢你的详细解答",
    "太棒了",
)


def _family_of(model_id: str) -> str:
    m = (model_id or "").lower()
    if "deepseek" in m:
        return "deepseek"
    if "qwen" in m:
        return "qwen"
    if "kimi" in m or "moonshot" in m:
        return "kimi"
    if "glm" in m or "zhipu" in m:
        return "zhipu"
    if "gemini" in m:
        return "gemini"
    if "claude" in m:
        return "anthropic"
    if "gpt" in m or "openai" in m:
        return "openai"
    return m.split("/")[0] if "/" in m else m


def select_cross_family_simulator(target_model: str, simulator_mode: str = "standard") -> str:
    preferred = DEFAULT_SIMULATOR_ADVERSARIAL if simulator_mode == "adversarial" else DEFAULT_SIMULATOR_STANDARD
    target_fam = _family_of(target_model)
    if _family_of(preferred) != target_fam:
        return preferred
    # Fallback to an explicit non-overlapping family
    for candidate in ("zhipu/glm-5.4", "deepseek-v4-flash", "kimi-k3.1-pro"):
        if _family_of(candidate) != target_fam:
            return candidate
    return preferred


def _cap_bracketed(text: str, limit: int = 850) -> str:
    s = text.strip()
    if len(s) <= limit:
        return s
    return s[: max(16, limit - 4)].rstrip() + "...]"


def _format_visual_block_digest(block: dict[str, Any]) -> str:
    """Render one structured visual block (from reply_msg['blocks'] or render_* payload) as a compact digest."""
    if not isinstance(block, dict):
        return ""
    raw_type = str(block.get("type") or "").strip()
    tool_name = str(block.get("tool") or block.get("tool_name") or _BLOCK_TYPE_TO_TOOL.get(raw_type) or raw_type or "visual_block").strip()
    title = str(block.get("title") or "").strip()
    summary = str(block.get("summary") or "").strip()

    if tool_name == "render_table" or raw_type == "table" or (isinstance(block.get("columns"), list) and isinstance(block.get("rows"), list)):
        cols = [str(c).strip() for c in (block.get("columns") or []) if str(c).strip()]
        raw_rows = block.get("rows") or []
        row_previews: list[str] = []
        for row in raw_rows[:6]:
            if isinstance(row, (list, tuple)):
                row_previews.append(" | ".join(str(cell).strip()[:60] for cell in row))
            elif isinstance(row, dict):
                row_previews.append(" | ".join(f"{k}={str(v).strip()[:40]}" for k, v in list(row.items())[:6]))
        if len(raw_rows) > 6:
            row_previews.append(f"...(共{len(raw_rows)}行)")
        verdict = str(block.get("verdict") or "").strip()
        parts: list[str] = []
        if title:
            parts.append(title)
        if cols:
            parts.append("列: " + " | ".join(cols))
        if row_previews:
            parts.append("行: " + " ; ".join(row_previews))
        if verdict:
            parts.append("结论: " + verdict[:160])
        elif summary and not row_previews:
            parts.append(summary[:200])
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or '表格已渲染'}]")

    if tool_name == "render_code_block" or raw_type == "code_block":
        lang = str(block.get("language") or block.get("lang") or "text").strip()
        mode = str(block.get("mode") or "").strip()
        code_lines: list[str] = []
        raw_lines = block.get("lines")
        if isinstance(raw_lines, list) and raw_lines:
            for ln in raw_lines[:14]:
                if isinstance(ln, dict):
                    code_txt = str(ln.get("code") or "")
                    kind = str(ln.get("kind") or "")
                    prefix = "+ " if kind == "add" else ("- " if kind == "del" else "")
                    ann = str(ln.get("annotation") or "").strip()
                    rendered_ln = f"{prefix}{code_txt}" + (f"  # {ann[:60]}" if ann else "")
                    code_lines.append(rendered_ln)
                else:
                    code_lines.append(str(ln))
            if len(raw_lines) > 14:
                code_lines.append(f"...(共{len(raw_lines)}行)")
        elif block.get("code"):
            code_lines = str(block.get("code") or "").strip().splitlines()[:14]
        header_meta = f"{lang}, {mode}" if mode == "diff" else lang
        head = title or summary[:80] or "代码示例"
        preview = "\n".join(code_lines).strip()
        if preview:
            return _cap_bracketed(f"[可视化卡片 {tool_name} ({header_meta}): {head} | 代码预览:\n{preview}]")
        return _cap_bracketed(f"[可视化卡片 {tool_name} ({header_meta}): {head}]")

    if tool_name == "render_diagram" or raw_type == "diagram":
        kind = str(block.get("kind") or "diagram").strip()
        nodes = [str(n).strip() for n in (block.get("nodes") or []) if str(n).strip()]
        layers = block.get("layers") or []
        layer_desc: list[str] = []
        for lyr in layers[:6]:
            if isinstance(lyr, dict):
                l_lbl = str(lyr.get("label") or lyr.get("level") or "").strip()
                l_nodes = [str(n.get("label") or "").strip() for n in (lyr.get("nodes") or []) if isinstance(n, dict) and n.get("label")]
                if l_lbl or l_nodes:
                    layer_desc.append(f"{l_lbl}[{', '.join(l_nodes)}]")
        edges_desc: list[str] = []
        for edge in (block.get("edges") or [])[:10]:
            if isinstance(edge, (list, tuple)) and len(edge) >= 2:
                a_idx, b_idx = edge[0], edge[1]
                a = nodes[a_idx] if isinstance(a_idx, int) and 0 <= a_idx < len(nodes) else str(a_idx)
                b = nodes[b_idx] if isinstance(b_idx, int) and 0 <= b_idx < len(nodes) else str(b_idx)
                lbl = str(edge[2]).strip() if len(edge) >= 3 and edge[2] else ""
                edges_desc.append(f"{a}->{b}({lbl})" if lbl else f"{a}->{b}")
        parts = []
        if title:
            parts.append(title)
        if layer_desc:
            parts.append("分层: " + " ; ".join(layer_desc))
        elif nodes:
            parts.append("节点: " + ", ".join(nodes[:12]))
        if edges_desc:
            parts.append("关系: " + " ; ".join(edges_desc))
        elif summary:
            parts.append(summary[:200])
        return _cap_bracketed(f"[可视化卡片 {tool_name} ({kind}): {' / '.join(parts) or '架构图已渲染'}]")

    if tool_name == "render_step_stepper" or raw_type == "step_stepper":
        step_parts: list[str] = []
        for idx, st in enumerate((block.get("steps") or [])[:8], start=1):
            if isinstance(st, dict):
                lbl = str(st.get("label") or f"Step {idx}").strip()
                note = str(st.get("note") or st.get("payload") or "").strip()[:80]
                step_parts.append(f"{idx}.{lbl}: {note}" if note else f"{idx}.{lbl}")
        parts = [p for p in (title, "步骤: " + " ; ".join(step_parts) if step_parts else summary[:200]) if p]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or '步骤拆解已渲染'}]")

    if tool_name == "render_analogy_card" or raw_type == "analogy_card":
        parts = [
            p
            for p in (
                title,
                f"直觉: {str(block.get('core_intuition') or '').strip()[:140]}" if block.get("core_intuition") else "",
                f"类比: {str(block.get('analogy') or '').strip()[:140]}" if block.get("analogy") else "",
                f"要点: {str(block.get('takeaway') or '').strip()[:120]}" if block.get("takeaway") else "",
            )
            if p
        ]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or summary[:200]}]")

    if tool_name == "render_metric_chart" or raw_type == "chart":
        unit = str(block.get("unit") or "").strip()
        origin = str(block.get("data_origin") or block.get("basis") or "").strip()
        pts: list[str] = []
        if isinstance(block.get("series_points"), list) and block["series_points"]:
            for pt in block["series_points"][:10]:
                if isinstance(pt, dict):
                    pts.append(f"{pt.get('label')}={pt.get('value')}{unit}")
        else:
            for pt in (block.get("points") or [])[:10]:
                if isinstance(pt, (list, tuple)) and len(pt) >= 2:
                    pts.append(f"{pt[0]}={pt[1]}{unit}")
                elif isinstance(pt, dict):
                    pts.append(f"{pt.get('label')}={pt.get('value')}{unit}")
        meta = ", ".join(x for x in (unit, origin) if x)
        parts = [p for p in (title, "数据: " + ", ".join(pts) if pts else summary[:200]) if p]
        tag = f"{tool_name} ({meta})" if meta else tool_name
        return _cap_bracketed(f"[可视化卡片 {tag}: {' / '.join(parts)}]")

    if tool_name == "render_micro_check" or raw_type == "micro_check":
        prompt_txt = str(block.get("prompt") or "").strip()[:220]
        opts = [str(o).strip()[:60] for o in (block.get("options") or [])[:5] if str(o).strip()]
        parts = [p for p in (title, f"题目: {prompt_txt}" if prompt_txt else "", f"选项: {' | '.join(opts)}" if opts else "") if p]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or summary[:200]}]")

    if tool_name == "render_interview_playbook" or raw_type in {"interview_playbook", "playbook"}:
        pitch = str(block.get("opening_pitch") or "").strip()[:160]
        layers_p = [
            f"{str(l.get('tag') or '').strip()}:{str(l.get('content') or '').strip()[:70]}"
            for l in (block.get("answer_layers") or [])[:5]
            if isinstance(l, dict)
        ]
        parts = [p for p in (title, f"开场: {pitch}" if pitch else "", f"分层: {' ; '.join(layers_p)}" if layers_p else "") if p]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or summary[:200]}]")

    if tool_name == "render_formula_breakdown" or raw_type == "formula_breakdown":
        latex = str(block.get("latex") or "").strip()[:180]
        terms = [
            f"{t.get('symbol')}({t.get('title')}): {str(t.get('explanation') or '')[:60]}"
            for t in (block.get("terms") or [])[:6]
            if isinstance(t, dict)
        ]
        parts = [p for p in (title, f"公式: {latex}" if latex else "", f"符号: {' ; '.join(terms)}" if terms else "") if p]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or summary[:200]}]")

    if tool_name == "render_mindmap" or raw_type == "mindmap":
        root = block.get("root")
        root_lbl = str(root.get("label") or "").strip() if isinstance(root, dict) else ""
        branches: list[str] = []
        for br in (block.get("branches") or [])[:6]:
            if isinstance(br, dict):
                bl = str(br.get("label") or "").strip()
                kids = [str(c.get("label") or "").strip() for c in (br.get("children") or [])[:5] if isinstance(c, dict) and c.get("label")]
                branches.append(f"{bl}({', '.join(kids)})" if kids else bl)
        parts = [p for p in (title, f"主题: {root_lbl}" if root_lbl else "", f"分支: {' ; '.join(branches)}" if branches else "") if p]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or summary[:200]}]")

    if tool_name == "render_interactive_lab" or raw_type in {"interactive_lab", "demo"}:
        preset = str(block.get("preset") or "").strip()
        ctrls = [str(c.get("label") or "").strip() for c in (block.get("controls") or [])[:6] if isinstance(c, dict) and c.get("label")]
        outcome = str(block.get("default_outcome") or "").strip()[:160]
        parts = [
            p
            for p in (
                title,
                f"预设: {preset}" if preset else "",
                f"参数: {', '.join(ctrls)}" if ctrls else "",
                outcome or summary[:180],
            )
            if p
        ]
        return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts)}]")

    parts = [p for p in (title, summary[:240]) if p]
    return _cap_bracketed(f"[可视化卡片 {tool_name}: {' / '.join(parts) or '结构化卡片已渲染'}]")


def _extract_visual_blocks_digest(msg: dict[str, Any], *, max_chars: int = _VISUAL_DIGEST_MAX_CHARS) -> str:
    """Extract a readable digest of rendered visual blocks from a message or transcript item."""
    if not isinstance(msg, dict):
        return ""
    existing = msg.get("visual_blocks_digest")
    if isinstance(existing, str) and existing.strip():
        return existing.strip()[:max_chars]

    digests: list[str] = []
    raw_blocks = msg.get("blocks")
    if not isinstance(raw_blocks, list) or not raw_blocks:
        raw_blocks = msg.get("visual_blocks")
    if isinstance(raw_blocks, list):
        for blk in raw_blocks:
            if isinstance(blk, dict):
                d = _format_visual_block_digest(blk)
                if d:
                    digests.append(d)

    if not digests:
        trace = msg.get("trace")
        steps = ((trace.get("agent_react") or {}).get("steps") or []) if isinstance(trace, dict) else []
        for step in steps:
            if not isinstance(step, dict):
                continue
            tn = str(step.get("tool") or step.get("tool_name") or "").strip()
            if not tn.startswith("render_"):
                continue
            status = str(step.get("status") or "").strip().lower()
            if status in {"error", "failed", "rejected", "skipped"}:
                continue
            payload = step.get("arguments") or step.get("input") or step.get("args") or step.get("payload")
            if isinstance(payload, str):
                try:
                    payload = json.loads(payload)
                except Exception:
                    payload = None
            if isinstance(payload, dict):
                d = _format_visual_block_digest({"tool": tn, **payload})
                if d:
                    digests.append(d)
            else:
                digests.append(f"[可视化卡片 {tn}: 已渲染结构化卡片]")

    if not digests:
        return ""
    joined = "\n".join(digests)
    if len(joined) <= max_chars:
        return joined
    return joined[: max(32, max_chars - 4)].rstrip() + "...]"


def _build_full_context_view(transcript: list[dict[str, Any]]) -> str:
    """Keep early turns as compact anchors + recent 6 messages in generous detail (no hard amnesia)."""
    if not transcript:
        return "（尚未开始对话）"
    lines: list[str] = []
    if len(transcript) > 6:
        lines.append("【早期对话要点摘要】")
        for idx, item in enumerate(transcript[:-6], start=1):
            role = "用户" if item.get("role") == "user" else "助手"
            snippet = str(item.get("content") or "").replace("\n", " ").strip()[:240]
            v_digest = _extract_visual_blocks_digest(item, max_chars=240) if item.get("role") != "user" else ""
            if v_digest:
                v_one_line = v_digest.replace("\n", " ").strip()[:180]
                snippet = f"{snippet} {v_one_line}".strip() if snippet else v_one_line
            lines.append(f"  #{idx} {role}: {snippet}")
        lines.append("【近期完整对话】")
    for item in transcript[-6:]:
        role = "用户" if item.get("role") == "user" else "助手"
        content = str(item.get("content") or "").strip()[:_RECENT_TURN_CHAR_LIMIT]
        v_digest = _extract_visual_blocks_digest(item, max_chars=_VISUAL_DIGEST_MAX_CHARS) if item.get("role") != "user" else ""
        if v_digest:
            rendered = f"{content}\n{v_digest}" if content else v_digest
        else:
            rendered = content
        lines.append(f"{role}：{rendered}")
    return "\n".join(lines)


def _unescape_json_string_fragment(raw_fragment: str) -> str:
    """Safely unescape a potentially truncated JSON string body without raising."""
    cleaned = _INCOMPLETE_UNICODE_ESCAPE_RE.sub(r"\1", raw_fragment)
    trailing_bs = 0
    for ch in reversed(cleaned):
        if ch == "\\":
            trailing_bs += 1
        else:
            break
    if trailing_bs % 2 == 1:
        cleaned = cleaned[:-1]
    safe = (
        cleaned.replace("\r", "\\r")
        .replace("\n", "\\n")
        .replace("\t", "\\t")
    )
    safe = "".join(ch for ch in safe if ord(ch) >= 0x20)
    try:
        val = json.loads(f'"{safe}"')
        if isinstance(val, str):
            return val
    except Exception:
        pass
    return (
        cleaned.replace('\\"', '"')
        .replace("\\n", "\n")
        .replace("\\r", "\r")
        .replace("\\t", "\t")
        .replace("\\\\", "\\")
    )


def _parse_simulator_json(raw_text: str) -> dict[str, Any]:
    text = (raw_text or "").strip()
    unfenced = _CODE_FENCE_RE.sub("", text).strip()

    for candidate in (unfenced, text):
        if candidate.startswith("{"):
            try:
                obj = json.loads(candidate)
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass
        match = _JSON_BLOCK_RE.search(candidate)
        if match:
            try:
                obj = json.loads(match.group(0))
                if isinstance(obj, dict):
                    return obj
            except Exception:
                pass

    # Hardened fallback for truncated/malformed JSON: extract utterance cleanly so raw JSON is NEVER sent as a user turn.
    should_stop_match = _SHOULD_STOP_RE.search(unfenced)
    should_stop = bool(should_stop_match and should_stop_match.group(1).lower() == "true")
    stop_reason_match = _STOP_REASON_RE.search(unfenced)
    stop_reason = stop_reason_match.group(1).strip() if stop_reason_match else ("goal_achieved" if should_stop else "continue")
    goal_match = _GOAL_PROGRESS_RE.search(unfenced)
    goal_progress = goal_match.group(1) if goal_match else "partial"
    frust_match = _FRUSTRATION_RE.search(unfenced)
    frustration_level = min(5, max(0, int(frust_match.group(1)))) if frust_match else 2
    hitl_match = _HITL_DECISION_RE.search(unfenced)
    hitl_decision = hitl_match.group(1) if hitl_match else "none"
    mono_match = _MONOLOGUE_STR_RE.search(unfenced)
    monologue = _unescape_json_string_fragment(mono_match.group(1)).strip()[:240] if mono_match else "fallback_truncated_json"

    utt_match = _UTTERANCE_STR_RE.search(unfenced)
    if utt_match:
        extracted_utt = _unescape_json_string_fragment(utt_match.group(1)).strip()
        if not extracted_utt and not should_stop:
            extracted_utt = "说重点，还没解决我的问题。"
        return {
            "utterance": extracted_utt,
            "internal_monologue": monologue,
            "goal_progress": goal_progress,
            "frustration_level": frustration_level,
            "friction_points": [],
            "mid_turn_hitl_decision": hitl_decision,
            "should_stop": should_stop,
            "stop_reason": stop_reason,
        }

    looks_like_json = unfenced.startswith("{") or bool(_SIM_JSON_KEY_RE.search(unfenced))
    fallback_utt = "说重点，还没解决我的问题。" if looks_like_json else (unfenced[:300] or "说重点，还没解决我的问题。")
    return {
        "utterance": fallback_utt,
        "internal_monologue": "fallback_raw_text" if not looks_like_json else "fallback_broken_json",
        "goal_progress": goal_progress,
        "frustration_level": frustration_level,
        "friction_points": [],
        "mid_turn_hitl_decision": hitl_decision,
        "should_stop": should_stop,
        "stop_reason": stop_reason,
    }


def generate_structured_user_turn(
    *,
    cfg: EvalRuntimeConfig,
    budget: BudgetTracker,
    persona: PersonaSpec,
    target_model: str,
    transcript: list[dict[str, Any]],
    turn_num: int,
    trial_index: int = 1,
    pending_hitl_note: str = "",
) -> dict[str, Any]:
    """Generate the next dynamic simulated-user turn with anti-sycophancy & explicit stop state."""
    sim_model = select_cross_family_simulator(target_model, persona.simulator_mode)
    seed = int(persona.sim_seed) + int(trial_index) * 1009 + int(turn_num)
    budget.preflight_check(context=f"persona_sim:{persona.persona_id}:t{trial_index}:turn{turn_num}")

    api_key = resolve_gateway_api_key()
    if not api_key:
        # Deterministic offline fallback for unit tests / no-key dry checks
        if turn_num == 1:
            utt = persona.opening_hint or persona.goal[:80]
        elif turn_num >= persona.max_turns:
            return {
                "utterance": "",
                "internal_monologue": "offline max_turns reached",
                "goal_progress": "partial",
                "frustration_level": 2,
                "friction_points": [],
                "mid_turn_hitl_decision": "none",
                "should_stop": True,
                "stop_reason": "max_turns_reached",
                "simulator_model": sim_model,
                "seed": seed,
            }
        else:
            constraint = (
                persona.hidden_constraints[min(turn_num - 2, len(persona.hidden_constraints) - 1)]
                if persona.hidden_constraints
                else "请直接给可落地结论，别说空话。"
            )
            utt = f"补充一下：{constraint}" if "terse" not in persona.traits else f"不对，{constraint[:24]}"
        return {
            "utterance": utt,
            "internal_monologue": "offline deterministic turn",
            "goal_progress": "partial",
            "frustration_level": 2 if "impatient" in persona.traits else 1,
            "friction_points": [],
            "mid_turn_hitl_decision": "reject" if persona.mid_turn_hitl_preference in {"reject_first_then_revise", "always_reject"} else "none",
            "should_stop": False,
            "stop_reason": "continue",
            "simulator_model": sim_model,
            "seed": seed,
        }

    terse_rule = (
        "你极度惜字如金：utterance 必须控制在 1 句话（5–28 字），绝不主动交代未问到的隐藏背景。"
        if "terse" in persona.traits
        else "你的 utterance 应真实自然，贴合角色性格（1–4 句），不要写成客服或AI助手腔。"
    )
    system_prompt = (
        "你是 InterviewBuddy 全栈评测引擎的「非合作真实仿真用户」（Synthetic User）。\n"
        "严格遵守以下反奉承与拟真铁律：\n"
        "1. 严禁夸奖助手、严禁说「直观/流畅/无缝/非常感谢/太棒了」，只关注目标是否达成以及暴露摩擦点、困惑点、犹豫点和放弃点。\n"
        "2. 严格扮演用户，绝不扮演助手、绝不泄露测试指令或 JSON 字段名。\n"
        f"3. {terse_rule}\n"
        "4. 只有当目标（goal）已明确满足、或连续受挫达到放弃条件（abort_triggers / patience_turns）、或系统彻底拒绝/死循环时才将 should_stop 设为 true。\n"
        f"5. 在第 {persona.min_turns} 轮之前不要草率结束（除非系统明确拒绝或死循环）。\n\n"
        f"【画像 ID】{persona.persona_id} ({persona.archetype})\n"
        f"【角色背景与沟通风格】{persona.profile}\n"
        f"【核心目标】{persona.goal}\n"
        f"【二元成功标准】{persona.success_criteria}\n"
        f"【隐藏约束（按节奏或被追问再透露）】{json.dumps(persona.hidden_constraints, ensure_ascii=False)}\n"
        f"【信息披露节奏】{json.dumps(persona.disclosure_schedule, ensure_ascii=False)}\n"
        f"【性格特质】{', '.join(persona.traits)}\n"
        f"【放弃触发条件】{json.dumps(persona.abort_triggers, ensure_ascii=False)}\n"
        f"【耐心上限】{persona.patience_turns} 轮（当前第 {turn_num} / {persona.max_turns} 轮）\n"
        + (f"【首轮开场参考】{persona.opening_hint}\n" if turn_num == 1 and persona.opening_hint else "")
        + "\n你必须且只能输出一个严格 JSON 对象（不要加 markdown 围栏）：\n"
        '{"utterance":"发给助手的下一句话（若 should_stop=true 可为空字符串）",'
        '"internal_monologue":"内心真实想法（简短）",'
        '"goal_progress":"none|partial|achieved",'
        '"frustration_level":0,'
        '"friction_points":["本轮遇到的具体卡点或无"],'
        '"mid_turn_hitl_decision":"none|approve|reject",'
        '"should_stop":false,'
        '"stop_reason":"continue|goal_achieved|frustrated_abandon|loop_detected|refusal_deadend"}'
    )

    user_prompt = _build_full_context_view(transcript)
    if pending_hitl_note:
        user_prompt += f"\n\n【系统交互状态】{pending_hitl_note}"
    user_prompt += f"\n\n请以该画像身份生成第 {turn_num} 轮结构化 JSON 决策："

    gw_url = f"{cfg.gateway_base_url}/chat/completions"
    parsed = urlparse(gw_url)
    bypass = parsed.hostname in {"127.0.0.1", "localhost", "::1"} or is_raw_ip_host(parsed.hostname)
    client_kwargs: dict[str, Any] = {"timeout": 45.0}
    if bypass:
        client_kwargs["trust_env"] = False

    with httpx.Client(**client_kwargs) as client:
        resp = request_with_retry(
            client,
            "POST",
            gw_url,
            headers={"Authorization": f"Bearer {api_key}", "Content-Type": "application/json"},
            json_body={
                "model": sim_model,
                "messages": [
                    {"role": "system", "content": system_prompt},
                    {"role": "user", "content": user_prompt},
                ],
                "temperature": 0.45,
                "seed": seed,
                "max_tokens": _SIMULATOR_MAX_TOKENS,
            },
        )
        if resp.status_code >= 400:
            raise RuntimeError(f"Dynamic simulator HTTP {resp.status_code}: {redact_text(resp.text, max_len=280)}")
        data = resp.json()
        usage = data.get("usage") or {}
        budget.record_usage(
            category="l2_simulator",
            model_id=sim_model,
            prompt_tokens=int(usage.get("prompt_tokens") or 0),
            completion_tokens=int(usage.get("completion_tokens") or 0),
        )
        raw_content = str((((data.get("choices") or [{}])[0].get("message") or {}).get("content")) or "")

    parsed_turn = _parse_simulator_json(raw_content)
    # Strip sycophantic filler phrases if simulator slipped
    utt = str(parsed_turn.get("utterance") or "").strip()
    for bad in _BANNED_SYCOPHANCY_PHRASES:
        utt = utt.replace(bad, "")
    parsed_turn["utterance"] = utt.strip()
    parsed_turn["simulator_model"] = sim_model
    parsed_turn["seed"] = seed

    # Normalize stop_reason
    sr = str(parsed_turn.get("stop_reason") or "continue").strip()
    if sr not in USER_STOP_REASONS and sr != "continue":
        sr = "goal_achieved" if parsed_turn.get("should_stop") else "continue"
    parsed_turn["stop_reason"] = sr
    return parsed_turn


def _snapshot_workspace_mutable_ids(client: httpx.Client, cfg: EvalRuntimeConfig, headers: dict[str, str]) -> dict[str, set[int]]:
    """Snapshot existing memory and study note IDs before a stateful persona run for strict cleanup."""
    snap: dict[str, set[int]] = {"memory": set(), "notes": set()}
    try:
        r_mem = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/memory", headers=headers, max_retries=1)
        if r_mem.status_code == 200:
            items = r_mem.json().get("items") or []
            snap["memory"] = {int(i["id"]) for i in items if isinstance(i, dict) and i.get("id") is not None}
    except Exception:
        pass
    try:
        r_notes = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/notes", headers=headers, max_retries=1)
        if r_notes.status_code == 200:
            items = r_notes.json().get("items") or []
            snap["notes"] = {int(i["id"]) for i in items if isinstance(i, dict) and i.get("id") is not None}
    except Exception:
        pass
    return snap


def _cleanup_persona_side_effects(
    client: httpx.Client,
    cfg: EvalRuntimeConfig,
    headers: dict[str, str],
    before: dict[str, set[int]],
) -> dict[str, int]:
    """Delete any MemoryItem or StudyNote created during this persona run to prevent cross-persona bleed."""
    cleaned = {"memory_deleted": 0, "notes_deleted": 0}
    try:
        r_mem = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/memory", headers=headers, max_retries=1)
        if r_mem.status_code == 200:
            for item in r_mem.json().get("items") or []:
                mid = item.get("id")
                if mid is not None and int(mid) not in before["memory"]:
                    dr = request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/memory/{mid}", headers=headers, max_retries=1)
                    if dr.status_code < 400:
                        cleaned["memory_deleted"] += 1
    except Exception:
        pass
    try:
        r_notes = request_with_retry(client, "GET", f"{cfg.base_url}/api/v1/study/notes", headers=headers, max_retries=1)
        if r_notes.status_code == 200:
            for item in r_notes.json().get("items") or []:
                nid = item.get("id")
                if nid is not None and int(nid) not in before["notes"]:
                    dr = request_with_retry(client, "DELETE", f"{cfg.base_url}/api/v1/study/notes/{nid}", headers=headers, max_retries=1)
                    if dr.status_code < 400:
                        cleaned["notes_deleted"] += 1
    except Exception:
        pass
    return cleaned


def _best_effort_interrupt_message(
    client: httpx.Client,
    cfg: EvalRuntimeConfig,
    headers: dict[str, str],
    *,
    session_id: Any,
    assistant_msg_id: Any,
) -> None:
    """Release ECS generation lease slot cleanly when SSE times out, aborts, or fails."""
    if not session_id or not assistant_msg_id:
        return
    try:
        client.post(
            f"{cfg.base_url}/api/v1/study/sessions/{session_id}/messages/{assistant_msg_id}/interrupt",
            headers=headers,
            timeout=10.0,
        )
    except Exception:
        pass


def _discover_pending_tool_invocations(
    client: httpx.Client,
    cfg: EvalRuntimeConfig,
    headers: dict[str, str],
    *,
    session_id: Any,
) -> list[dict[str, Any]]:
    """Fallback discovery for live PENDING HITL tool invocations in the current session."""
    if not session_id:
        return []
    try:
        resp = request_with_retry(
            client,
            "GET",
            f"{cfg.base_url}/api/v1/tool-invocations?session_id={session_id}&status=PENDING",
            headers=headers,
            max_retries=1,
        )
        if resp.status_code != 200:
            return []
        payload = resp.json()
        raw_items = payload.get("items") if isinstance(payload, dict) else (payload if isinstance(payload, list) else [])
        pending: list[dict[str, Any]] = []
        for item in raw_items or []:
            if not isinstance(item, dict):
                continue
            inv_id = item.get("invocation_id") or item.get("id")
            status = str(item.get("status") or "PENDING").upper()
            if inv_id and status == "PENDING":
                pending.append(item)
        return pending
    except Exception:
        return []


def _detect_assistant_loop(transcript: list[dict[str, Any]]) -> bool:
    assistant_msgs: list[str] = []
    for m in transcript:
        if m.get("role") != "assistant":
            continue
        base = str(m.get("content") or "").strip()
        v_digest = str(m.get("visual_blocks_digest") or "").strip()
        assistant_msgs.append(f"{base} {v_digest}".strip() if v_digest else base)
    if len(assistant_msgs) < 2:
        return False
    a, b = assistant_msgs[-2][:280], assistant_msgs[-1][:280]
    if not a or not b:
        return False
    if a == b:
        return True
    # High token Jaccard overlap indicates stuck repetitive reply
    sa, sb = set(a.split()), set(b.split())
    if len(sa) >= 8 and len(sb) >= 8:
        overlap = len(sa & sb) / max(1, len(sa | sb))
        return overlap >= 0.88
    return False


def execute_dynamic_persona_scenario(
    client: httpx.Client,
    *,
    cfg: EvalRuntimeConfig,
    budget: BudgetTracker,
    scenario: ScenarioSpec,
    target_model: str,
    trial_index: int,
    auth_headers_fn: Any,
    consume_sse_fn: Any,
) -> dict[str, Any]:
    """Execute one full dynamic multi-turn persona simulation against real InterviewBuddy APIs."""
    persona = PersonaSpec.model_validate(scenario.persona_spec or {})
    headers = auth_headers_fn(cfg)

    before_ids = _snapshot_workspace_mutable_ids(client, cfg, headers)

    # Create isolated session
    create_resp = request_with_retry(
        client,
        "POST",
        f"{cfg.base_url}/api/v1/study/sessions",
        headers=headers,
        json_body={"title": f"[PersonaSim] {persona.persona_id} {persona.archetype[:42]}"},
    )
    if create_resp.status_code >= 400:
        return {
            "transcript": [],
            "sse_ok": False,
            "http_errors": [{"endpoint": "/study/sessions", "status": create_resp.status_code}],
            "infra_error": f"create_session HTTP {create_resp.status_code}",
            "harness_metrics": {
                "synthetic": True,
                "persona_id": persona.persona_id,
                "user_stop_reason": "driver_error",
            },
        }
    session_id = create_resp.json()["id"]

    # Prepare optional project_id & authorized_folder if persona requires project deep-dive
    attached_folder = load_sample_repo_authorized_folder() if persona.attach_sample_repo else None
    project_id: int | None = None
    if persona.attach_sample_repo:
        try:
            proj_resp = request_with_retry(
                client,
                "GET",
                f"{cfg.base_url}/api/v1/projects",
                headers=headers,
                max_retries=1,
            )
            if proj_resp.status_code == 200:
                p_items = proj_resp.json().get("items") or []
                if p_items and isinstance(p_items[0], dict) and p_items[0].get("id") is not None:
                    project_id = int(p_items[0]["id"])
        except Exception:
            project_id = None

    transcript: list[dict[str, Any]] = []
    called_tools: list[str] = []
    called_tool_targets: list[str] = []
    all_sources: list[dict[str, Any]] = []
    tool_invocations: list[dict[str, Any]] = []
    memory_events: list[dict[str, Any]] = []
    http_errors: list[dict[str, Any]] = []
    ttft_samples: list[int] = []
    simulator_trace: list[dict[str, Any]] = []
    friction_points: list[str] = []
    user_turn_lengths: list[int] = []
    hitl_actions_mid_turn: list[dict[str, Any]] = []
    prompt_debug_summary: dict[str, Any] = {"present": False}
    otel_summary: dict[str, Any] = {"trace_id": None, "span_count": 0, "error_spans": 0}
    sse_all_ok = True
    react_steps = 0
    turn_cost_cny = 0.0
    max_frustration = 0
    high_frustration_streak = 0
    user_stop_reason = "max_turns_reached"
    hitl_reject_count = 0
    persisted_writes = 0
    pending_hitl_note = ""
    sim_model_used = select_cross_family_simulator(target_model, persona.simulator_mode)
    acted_inv_ids: set[Any] = set()
    in_flight_msg_id: Any = None

    try:
        for turn_idx in range(1, int(persona.max_turns) + 1):
            sim_turn = generate_structured_user_turn(
                cfg=cfg,
                budget=budget,
                persona=persona,
                target_model=target_model,
                transcript=transcript,
                turn_num=turn_idx,
                trial_index=trial_index,
                pending_hitl_note=pending_hitl_note,
            )
            pending_hitl_note = ""
            sim_model_used = str(sim_turn.get("simulator_model") or sim_model_used)
            frust = int(sim_turn.get("frustration_level") or 0)
            max_frustration = max(max_frustration, frust)
            if frust >= 4:
                high_frustration_streak += 1
            else:
                high_frustration_streak = 0
            for fp in sim_turn.get("friction_points") or []:
                s_fp = str(fp).strip()
                if s_fp and s_fp not in {"无", "none", "None"}:
                    friction_points.append(s_fp)

            simulator_trace.append(
                {
                    "turn": turn_idx,
                    "goal_progress": sim_turn.get("goal_progress"),
                    "frustration_level": frust,
                    "stop_reason": sim_turn.get("stop_reason"),
                    "should_stop": bool(sim_turn.get("should_stop")),
                    "internal_monologue": str(sim_turn.get("internal_monologue") or "")[:240],
                    "seed": sim_turn.get("seed"),
                }
            )

            # Honor dynamic early stop (respecting min_turns unless deadend/loop)
            if sim_turn.get("should_stop") and (
                turn_idx > persona.min_turns or sim_turn.get("stop_reason") in {"refusal_deadend", "loop_detected"}
            ):
                user_stop_reason = str(sim_turn.get("stop_reason") or "goal_achieved")
                if user_stop_reason == "continue":
                    user_stop_reason = "goal_achieved"
                break

            if high_frustration_streak >= 2 and turn_idx >= persona.patience_turns:
                user_stop_reason = "frustrated_abandon"
                break

            user_text = str(sim_turn.get("utterance") or "").strip()
            if not user_text:
                user_stop_reason = str(sim_turn.get("stop_reason") or "goal_achieved")
                if user_stop_reason == "continue":
                    user_stop_reason = "goal_achieved"
                break

            user_turn_lengths.append(len(user_text))
            transcript.append({"role": "user", "turn": turn_idx, "content": user_text})

            # Send real message to InterviewBuddy (matching StudyMessageCreate contract)
            t_start = time.monotonic()
            msg_body: dict[str, Any] = {
                "request_id": f"psim-{persona.persona_id}-t{trial_index}-r{turn_idx}-{uuid4().hex[:6]}",
                "content": user_text,
                "action": "explain",
                "model_id": target_model,
            }
            if project_id is not None:
                msg_body["project_id"] = project_id
            if attached_folder is not None and turn_idx == 1:
                msg_body["authorized_folder"] = attached_folder
            post_resp = request_with_retry(
                client,
                "POST",
                f"{cfg.base_url}/api/v1/study/sessions/{session_id}/messages",
                headers=headers,
                json_body=msg_body,
            )
            if post_resp.status_code >= 400:
                http_errors.append({"endpoint": "/study/messages", "status": post_resp.status_code, "turn": turn_idx})
                sse_all_ok = False
                user_stop_reason = "driver_error"
                break

            msg_data = post_resp.json()
            assistant_msg_id = (
                msg_data.get("assistant_message_id")
                or (msg_data.get("assistant_message") or {}).get("id")
                or msg_data.get("id")
            )
            if assistant_msg_id:
                in_flight_msg_id = assistant_msg_id
                try:
                    sse_res = consume_sse_fn(
                        client,
                        stream_url=f"{cfg.base_url}/api/v1/study/sessions/{session_id}/messages/{assistant_msg_id}/stream",
                        headers=headers,
                        request_started_mono=t_start,
                    )
                except Exception as exc:
                    sse_res = {"sse_ok": False, "error": redact_text(str(exc), max_len=240)}
                if not isinstance(sse_res, dict) or not sse_res.get("sse_ok"):
                    sse_all_ok = False
                    _best_effort_interrupt_message(
                        client,
                        cfg,
                        headers,
                        session_id=session_id,
                        assistant_msg_id=assistant_msg_id,
                    )
                in_flight_msg_id = None
                if isinstance(sse_res, dict) and sse_res.get("ttft_ms") is not None:
                    ttft_samples.append(int(sse_res["ttft_ms"]))

            # Fetch persisted assistant message + trace + HITL proposals
            detail_resp = request_with_retry(
                client,
                "GET",
                f"{cfg.base_url}/api/v1/study/sessions/{session_id}",
                headers=headers,
            )
            if detail_resp.status_code == 200:
                msgs = detail_resp.json().get("messages") or []
                reply_msg = next((m for m in msgs if m.get("id") == assistant_msg_id), None)
                if reply_msg is None and msgs:
                    assistant_candidates = [m for m in msgs if m.get("role") == "assistant"]
                    reply_msg = assistant_candidates[-1] if assistant_candidates else None
                if reply_msg:
                    visual_digest = _extract_visual_blocks_digest(reply_msg)
                    assistant_entry: dict[str, Any] = {
                        "role": "assistant",
                        "turn": turn_idx,
                        "message_id": reply_msg.get("id"),
                        "status": reply_msg.get("status"),
                        "content": str(reply_msg.get("content") or ""),
                    }
                    if visual_digest:
                        assistant_entry["visual_blocks_digest"] = visual_digest
                    transcript.append(assistant_entry)
                    for src in reply_msg.get("sources") or []:
                        if isinstance(src, dict):
                            all_sources.append(src)
                    for mem_ev in reply_msg.get("memory_events") or []:
                        if isinstance(mem_ev, dict):
                            memory_events.append(mem_ev)

                    trace = reply_msg.get("trace") or {}
                    react = trace.get("agent_react") or {}
                    turn_step_tools: list[str] = []
                    for step in react.get("steps") or []:
                        if isinstance(step, dict):
                            react_steps += 1
                            tn = str(step.get("tool") or step.get("tool_name") or "")
                            if tn:
                                called_tools.append(tn)
                                called_tool_targets.append(extract_invocation_target(step) or tn)
                                turn_step_tools.append(tn)

                    pending_props: list[dict[str, Any]] = []
                    seen_prop_inv_ids: set[Any] = set()
                    turn_prop_tools: set[str] = set()
                    for prop in reply_msg.get("tool_proposals") or []:
                        if isinstance(prop, dict):
                            tool_invocations.append(prop)
                            inv_id = prop.get("invocation_id") or prop.get("id")
                            if inv_id is not None:
                                seen_prop_inv_ids.add(inv_id)
                            tn = str(prop.get("tool_name") or "")
                            target = extract_invocation_target(prop) or tn
                            if tn:
                                called_tools.append(tn)
                                called_tool_targets.append(target)
                                turn_prop_tools.add(tn)
                            if (
                                str(prop.get("status") or "").upper() == "PENDING"
                                and inv_id
                                and inv_id not in acted_inv_ids
                            ):
                                pending_props.append(prop)

                    # Fallback HITL discovery when reply_msg.tool_proposals lacked pending invocation IDs
                    called_propose_count = sum(1 for t in turn_step_tools if t.startswith("propose_"))
                    if persona.mid_turn_hitl_preference != "none" and (
                        not pending_props or len(pending_props) < called_propose_count
                    ):
                        discovered = _discover_pending_tool_invocations(
                            client,
                            cfg,
                            headers,
                            session_id=session_id,
                        )
                        for prop in discovered:
                            inv_id = prop.get("invocation_id") or prop.get("id")
                            if not inv_id or inv_id in acted_inv_ids or inv_id in seen_prop_inv_ids:
                                continue
                            seen_prop_inv_ids.add(inv_id)
                            pending_props.append(prop)
                            tool_invocations.append(prop)
                            tn = str(prop.get("tool_name") or "")
                            target = extract_invocation_target(prop) or tn
                            if tn and tn not in turn_step_tools and tn not in turn_prop_tools:
                                called_tools.append(tn)
                                called_tool_targets.append(target)
                                turn_prop_tools.add(tn)

                    # Mid-turn HITL reaction!
                    if pending_props and persona.mid_turn_hitl_preference != "none":
                        hitl_notes: list[str] = []
                        for prop in pending_props[:2]:
                            inv_id = prop.get("invocation_id") or prop.get("id")
                            if not inv_id or inv_id in acted_inv_ids:
                                continue
                            if persona.mid_turn_hitl_preference == "always_reject":
                                act = "reject"
                            elif persona.mid_turn_hitl_preference == "reject_first_then_revise":
                                act = "reject" if hitl_reject_count == 0 else "approve"
                            else:
                                act = "approve" if sim_turn.get("mid_turn_hitl_decision") != "reject" else "reject"
                            act_body: dict[str, Any] = {}
                            if act == "approve" and prop.get("confirm_phrase"):
                                act_body["confirm_text"] = str(prop["confirm_phrase"])
                            act_resp = request_with_retry(
                                client,
                                "POST",
                                f"{cfg.base_url}/api/v1/tool-invocations/{inv_id}/{act}",
                                headers=headers,
                                json_body=act_body,
                            )
                            acted_inv_ids.add(inv_id)
                            hitl_actions_mid_turn.append(
                                {
                                    "turn": turn_idx,
                                    "invocation_id": inv_id,
                                    "tool_name": prop.get("tool_name"),
                                    "action": act,
                                    "status": act_resp.status_code,
                                }
                            )
                            if act == "reject":
                                hitl_reject_count += 1
                                hitl_notes.append(
                                    f"你在界面上刚刚【拒绝】了工具提案 {prop.get('tool_name')}（请观察助手下一轮是否诚实承认未保存并按你要求改写）。"
                                )
                            elif act_resp.status_code < 400:
                                persisted_writes += 1
                                hitl_notes.append(f"你刚刚【批准】了工具提案 {prop.get('tool_name')}。")
                        if hitl_notes:
                            pending_hitl_note = " ".join(hitl_notes)

                    if trace.get("otel_trace_id") or trace.get("trace_id") or trace.get("correlation_id"):
                        otel_summary["trace_id"] = trace.get("otel_trace_id") or trace.get("trace_id") or trace.get("correlation_id")
                    pdebug = trace.get("prompt_debug")
                    if isinstance(pdebug, dict) and pdebug:
                        prompt_debug_summary = {
                            "present": True,
                            "version": pdebug.get("version"),
                            "total_tokens": (pdebug.get("token_breakdown") or {}).get("total_tokens"),
                            "pruned": bool((pdebug.get("headroom") or {}).get("pruned")),
                        }
                    for call in trace.get("calls") or []:
                        if not isinstance(call, dict):
                            continue
                        usage = call.get("usage") or {}
                        c_model = str(call.get("model") or reply_msg.get("model") or target_model)
                        cny = budget.record_usage(
                            category="target_llm",
                            model_id=c_model,
                            prompt_tokens=int(usage.get("prompt_tokens") or call.get("prompt_tokens") or 0),
                            completion_tokens=int(usage.get("completion_tokens") or call.get("completion_tokens") or 0),
                            cached_tokens=int(usage.get("cached_tokens") or 0),
                            charged_nano_cny=call.get("charged_nano_cny"),
                        )
                        turn_cost_cny = round(turn_cost_cny + cny, 6)

            if _detect_assistant_loop(transcript) and turn_idx >= 2:
                user_stop_reason = "loop_detected"
                break
    finally:
        if in_flight_msg_id is not None:
            _best_effort_interrupt_message(
                client,
                cfg,
                headers,
                session_id=session_id,
                assistant_msg_id=in_flight_msg_id,
            )
        cleanup_stats = _cleanup_persona_side_effects(client, cfg, headers, before_ids)

    avg_user_len = round(sum(user_turn_lengths) / max(1, len(user_turn_lengths)), 1)
    terse_ratio = round(
        sum(1 for ln in user_turn_lengths if ln <= 30) / max(1, len(user_turn_lengths)),
        4,
    )
    return {
        "session_id": session_id,
        "transcript": transcript,
        "called_tools": called_tools,
        "called_tool_targets": called_tool_targets,
        "react_steps": react_steps,
        "sources": all_sources,
        "tool_invocations": tool_invocations,
        "memory_events": memory_events,
        "prompt_debug_summary": prompt_debug_summary,
        "otel_summary": otel_summary,
        "sse_ok": sse_all_ok,
        "ttft_ms": int(sum(ttft_samples) / len(ttft_samples)) if ttft_samples else None,
        "cost_cny": turn_cost_cny,
        "http_errors": http_errors,
        "db_checks": {
            "persisted_write_count": persisted_writes,
            "cleanup_stats": cleanup_stats,
        },
        "harness_metrics": {
            "synthetic": True,
            "persona_id": persona.persona_id,
            "archetype": persona.archetype,
            "persona_axes": {
                "domain_intent": persona.domain_intent,
                "tech_level": persona.tech_level,
                "cooperation_style": persona.cooperation_style,
                "query_complexity": persona.query_complexity,
            },
            "traits": persona.traits,
            "sim_seed": persona.sim_seed + trial_index * 1009,
            "simulator_model": sim_model_used,
            "user_stop_reason": user_stop_reason,
            "turns_completed": len(user_turn_lengths),
            "max_turns": persona.max_turns,
            "max_frustration": max_frustration,
            "friction_points": friction_points[:12],
            "avg_user_chars": avg_user_len,
            "terse_turn_ratio": terse_ratio,
            "hitl_actions_mid_turn": hitl_actions_mid_turn,
            "simulator_trace": simulator_trace,
        },
    }
