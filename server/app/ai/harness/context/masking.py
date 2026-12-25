"""Tool output budget enforcement and multi-turn Observation Masking (B8).

Prevents Context Rot in multi-step ReAct loops (Wave 2 B1):
1. `bound_tool_output`: enforces deterministic line and character limits on raw tool
   outputs (strictly honoring `budget.max_chars` even at small budgets) while retaining
   head/tail context and exact `source_id` / `path#Lstart-end` provenance anchors.
2. `ObservationMasker`: folds stale `role="tool"` observations older than the most
   recent `keep_recent_rounds` into compact, prefix-cache-invariant placeholders
   (no `/{total_rounds}` mutation of earlier masked messages, deep immutability of caller
   messages/tool_calls, preserved `status=ok|error`, and intact `tool_call_id` pairing).
"""
from __future__ import annotations

from collections.abc import Collection, Mapping, Sequence
import copy
from dataclasses import dataclass
import hashlib
import json
import re
from typing import Any

_REF_HINT_RE = re.compile(
    r"(?:source_id|claim_id|question_id|path|ref)\s*[\"':=]\s*[\"'`]?([A-Za-z0-9_./:#-]+)",
    re.IGNORECASE,
)
_ERROR_HINT_RE = re.compile(
    r"(?:\btraceback\s*\(most recent call last\)|^\s*\[?error\]?\s*:|\"(?:is_error|ok)\"\s*:\s*(?:true|false))",
    re.IGNORECASE | re.MULTILINE,
)


@dataclass(frozen=True)
class ToolOutputBudget:
    max_chars: int = 6_000
    max_lines: int = 160
    head_lines: int = 100
    tail_lines: int = 40


DEFAULT_TOOL_BUDGET = ToolOutputBudget()
EVIDENCE_TOOL_OUTPUT_BUDGET = ToolOutputBudget(
    max_chars=24_000,
    max_lines=520,
    head_lines=380,
    tail_lines=100,
)


def resolve_tool_output_budget(
    tool_name: str,
    raw_out: Any = None,
    *,
    default_budget: ToolOutputBudget = DEFAULT_TOOL_BUDGET,
) -> ToolOutputBudget:
    """Select an appropriate tool output budget so grounded code excerpts and lesson sections are not prematurely severed."""
    if isinstance(raw_out, Mapping):
        if (
            tool_name == "run_workflow"
            and str(raw_out.get("workflow") or "").strip() == "edge_code"
            and str(raw_out.get("action") or "").strip() == "query_evidence"
        ):
            return EVIDENCE_TOOL_OUTPUT_BUDGET
        if tool_name == "get_resource" and str(raw_out.get("kind") or "").strip() == "note":
            return EVIDENCE_TOOL_OUTPUT_BUDGET
    return default_budget


@dataclass(frozen=True)
class BoundedObservation:
    content: str
    truncated: bool
    original_chars: int
    original_lines: int
    ref: str | None = None


def format_provenance_ref(
    *,
    source_id: str | None = None,
    path: str | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
) -> str | None:
    parts: list[str] = []
    if source_id:
        parts.append(f"source_id={source_id}")
    if path:
        if start_line is not None and end_line is not None:
            parts.append(f"{path}#L{start_line}-L{end_line}")
        elif start_line is not None:
            parts.append(f"{path}#L{start_line}")
        else:
            parts.append(path)
    return " ".join(parts) if parts else None


def bound_tool_output(
    raw_text: str,
    *,
    source_id: str | None = None,
    path: str | None = None,
    start_line: int | None = None,
    end_line: int | None = None,
    budget: ToolOutputBudget = DEFAULT_TOOL_BUDGET,
) -> BoundedObservation:
    """Bound a raw tool observation by line count and character count while preserving provenance."""
    text = raw_text if isinstance(raw_text, str) else str(raw_text)
    orig_chars = len(text)
    lines = text.splitlines()
    orig_lines = len(lines)
    ref = format_provenance_ref(source_id=source_id, path=path, start_line=start_line, end_line=end_line)
    max_chars = max(1, budget.max_chars)

    truncated = False
    working = text
    if orig_lines > budget.max_lines and (budget.head_lines + budget.tail_lines) < orig_lines:
        head = "\n".join(lines[: budget.head_lines])
        tail = "\n".join(lines[-budget.tail_lines :]) if budget.tail_lines > 0 else ""
        omitted_lines = orig_lines - budget.head_lines - max(0, budget.tail_lines)
        marker_ref = f"; ref={ref}" if ref else ""
        marker = (
            f"\n...[tool_output_truncated: omitted_lines={omitted_lines}{marker_ref}; "
            f"re-call tool with narrower range; do NOT attribute unseen details to this source or claim verbatim verification]...\n"
        )
        working = f"{head}{marker}{tail}" if tail else f"{head}{marker}"
        truncated = True

    if len(working) > max_chars:
        marker_ref = f"; ref={ref}" if ref else ""
        full_notice = (
            f"\n...[tool_output_truncated: original_chars={orig_chars}, original_lines={orig_lines}"
            f"{marker_ref}; narrow query or line range; do NOT attribute unseen details to this source or claim verbatim verification]...\n"
        )
        short_notice = f"...[truncated {orig_chars} chars]..."
        if max_chars <= len(short_notice) + 8:
            working = working[:max_chars]
        else:
            notice = full_notice if max_chars >= len(full_notice) + 40 else short_notice
            available = max_chars - len(notice)
            head_chars = int(available * 0.7)
            tail_chars = max(0, available - head_chars)
            working = working[:head_chars] + notice + (working[-tail_chars:] if tail_chars else "")
            working = working[:max_chars]
        truncated = True

    return BoundedObservation(
        content=working,
        truncated=truncated,
        original_chars=orig_chars,
        original_lines=orig_lines,
        ref=ref,
    )


def _extract_anchor_refs(content: str, *, limit: int = 4) -> list[str]:
    seen: list[str] = []
    for match in _REF_HINT_RE.finditer(content):
        token = match.group(1).strip(".,;:")
        if token and token not in seen:
            seen.append(token[:80])
            if len(seen) >= limit:
                break
    return seen


def _detect_tool_error_status(msg: Mapping[str, Any], content: str) -> bool:
    if msg.get("is_error") is True or str(msg.get("status") or "").lower() in {"error", "failed"}:
        return True
    stripped = content.lstrip()
    if stripped.startswith("{"):
        try:
            parsed = json.loads(stripped)
            if isinstance(parsed, dict):
                if parsed.get("is_error") is True or parsed.get("ok") is False:
                    return True
                if str(parsed.get("status") or "").lower() in {"error", "failed"}:
                    return True
                if isinstance(parsed.get("error"), (str, dict)) and parsed.get("error"):
                    return True
        except Exception:
            pass
    return bool(_ERROR_HINT_RE.search(content[:600]) and ("error" in content[:600].lower() or "traceback" in content[:600].lower()))


def _deep_copy_message(msg: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(msg)
    for k, v in list(out.items()):
        if isinstance(v, (dict, list)):
            out[k] = copy.deepcopy(v)
        elif isinstance(v, tuple):
            out[k] = tuple(copy.deepcopy(x) for x in v)
    return out


@dataclass(frozen=True)
class ObservationMasker:
    """Folds stale `role='tool'` observations before round `total_rounds - keep_recent_rounds`."""

    keep_recent_rounds: int = 2
    fold_threshold_chars: int = 400
    preview_chars: int = 140
    min_total_obs_chars: int = 0
    never_mask_tools: frozenset[str] = frozenset({"load_skill"})

    def mask_messages(
        self, messages: Sequence[Mapping[str, Any]], *, keep_indices: Collection[int] = (),
    ) -> list[dict[str, Any]]:
        """Fold stale observations except for explicitly retained positions or exempt skill tools."""
        copied = [_deep_copy_message(m) for m in messages]
        round_by_msg_index: dict[int, int] = {}
        tool_name_by_call_id: dict[str, str] = {}
        current_round = -1
        for idx, msg in enumerate(copied):
            role = msg.get("role")
            if role == "assistant" and msg.get("tool_calls"):
                current_round += 1
                for tc in msg.get("tool_calls") or ():
                    if isinstance(tc, Mapping):
                        tc_id = tc.get("id")
                        fn = tc.get("function")
                        fn_name = fn.get("name") if isinstance(fn, Mapping) else getattr(tc, "name", None)
                        if isinstance(tc_id, str) and isinstance(fn_name, str):
                            tool_name_by_call_id[tc_id] = fn_name
                    elif hasattr(tc, "id") and hasattr(tc, "name"):
                        tool_name_by_call_id[str(tc.id)] = str(tc.name)
            elif role == "tool":
                if current_round < 0:
                    current_round = 0
                round_by_msg_index[idx] = current_round

        total_rounds = current_round + 1
        if total_rounds <= self.keep_recent_rounds:
            return copied

        # Watermark-batched folding (Pillar 2 Tier 1): skip in-place mutation on short/moderate ReAct
        # turns so intra-turn Prefix KV-Cache stays 100% hot until total non-exempt obs exceed watermark.
        if self.min_total_obs_chars > 0:
            total_non_exempt_chars = 0
            for idx in round_by_msg_index:
                msg = copied[idx]
                content = msg.get("content")
                if not isinstance(content, str) or content.startswith("[observation_masked "):
                    continue
                tc_id = str(msg.get("tool_call_id") or "unknown")
                t_name = str(msg.get("name") or tool_name_by_call_id.get(tc_id) or "tool")
                if t_name in self.never_mask_tools:
                    continue
                total_non_exempt_chars += len(content)
            if total_non_exempt_chars < self.min_total_obs_chars:
                return copied

        cutoff_round = total_rounds - self.keep_recent_rounds
        for idx, round_no in round_by_msg_index.items():
            if round_no >= cutoff_round or idx in keep_indices:
                continue
            msg = copied[idx]
            content = msg.get("content")
            if not isinstance(content, str) or len(content) <= self.fold_threshold_chars:
                continue
            if content.startswith("[observation_masked "):
                continue
            tc_id = str(msg.get("tool_call_id") or "unknown")
            tool_name = str(msg.get("name") or tool_name_by_call_id.get(tc_id) or "tool")
            if tool_name in self.never_mask_tools:
                continue
            is_err = _detect_tool_error_status(msg, content)
            status = "error" if is_err else "ok"
            anchors = _extract_anchor_refs(content)
            anchor_str = ",".join(anchors) if anchors else "none"
            digest = hashlib.sha256(content.encode("utf-8")).hexdigest()[:12]
            head_preview = " ".join(content[: self.preview_chars].split())
            if is_err:
                tail_preview = " ".join(content[-min(120, len(content)) :].split())
                summary_snippet = f'head="{head_preview}..." tail="{tail_preview}"'
                guidance = "inspect error details or adjust arguments before retrying"
            else:
                summary_snippet = f'preview="{head_preview}..."'
                guidance = f"re-invoke {tool_name} with narrower arguments if exact lines are needed"
            # Prefix-cache invariant: use fixed `round={round_no + 1}` (NEVER `/{total_rounds}`)
            # so earlier masked turns stay byte-for-byte identical as new rounds are appended.
            msg["content"] = (
                f"[observation_masked round={round_no + 1} status={status} tool={tool_name} "
                f"tool_call_id={tc_id} refs={anchor_str} original_chars={len(content)} sha256={digest}: "
                f"{summary_snippet} — {guidance}]"
            )
        return copied
