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

import copy
import hashlib
import json
import re
from collections.abc import Collection, Mapping, Sequence
from dataclasses import dataclass
from typing import Any

_REF_HINT_RE = re.compile(
    r"(?:source_id|claim_id|question_id|path|ref)\s*[\"':=]\s*[\"'`]?([A-Za-z0-9_./:#-]+)",
    re.IGNORECASE,
)
_ERROR_HINT_RE = re.compile(
    r"(?:\btraceback\s*\(most recent call last\)|^\s*\[?error\]?\s*:|\"(?:is_error|ok)\"\s*:\s*(?:true|false))",
    re.IGNORECASE | re.MULTILINE,
)
_JSON_NEWLINE_RE = re.compile(r"(?<!\\)(?:\\\\)*\\n")


def _valid_line_no(value: Any) -> int | None:
    return int(value) if isinstance(value, int) and not isinstance(value, bool) and value >= 1 else None


@dataclass(frozen=True)
class ToolOutputBudget:
    max_chars: int = 6_000
    max_lines: int = 160
    head_lines: int = 100
    tail_lines: int = 40


DEFAULT_TOOL_BUDGET = ToolOutputBudget()
BASE_REACT_TOOL_BUDGET = ToolOutputBudget(
    max_chars=8_000,
    max_lines=220,
    head_lines=160,
    tail_lines=45,
)
EVIDENCE_TOOL_OUTPUT_BUDGET = ToolOutputBudget(
    max_chars=24_000,
    max_lines=520,
    head_lines=380,
    tail_lines=100,
)


def derive_tool_output_budget(context_window: int | None) -> ToolOutputBudget:
    """Scale per-tool observation budget proportionally to model context window (8k..24k chars)."""
    if not isinstance(context_window, int) or isinstance(context_window, bool) or context_window <= 0:
        return BASE_REACT_TOOL_BUDGET
    lo, hi = BASE_REACT_TOOL_BUDGET, EVIDENCE_TOOL_OUTPUT_BUDGET
    max_chars = max(lo.max_chars, min(hi.max_chars, (int(context_window) // 8) + 4_000))
    if max_chars <= lo.max_chars:
        return lo
    if max_chars >= hi.max_chars:
        return hi
    ratio = (max_chars - lo.max_chars) / float(hi.max_chars - lo.max_chars)
    return ToolOutputBudget(
        max_chars=max_chars,
        max_lines=round(lo.max_lines + (hi.max_lines - lo.max_lines) * ratio),
        head_lines=round(lo.head_lines + (hi.head_lines - lo.head_lines) * ratio),
        tail_lines=round(lo.tail_lines + (hi.tail_lines - lo.tail_lines) * ratio),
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
            return EVIDENCE_TOOL_OUTPUT_BUDGET if EVIDENCE_TOOL_OUTPUT_BUDGET.max_chars >= default_budget.max_chars else default_budget
        if tool_name == "get_resource" and str(raw_out.get("kind") or "").strip() == "note":
            return EVIDENCE_TOOL_OUTPUT_BUDGET if EVIDENCE_TOOL_OUTPUT_BUDGET.max_chars >= default_budget.max_chars else default_budget
    return default_budget


def extract_provenance_from_output(raw_out: Any) -> dict[str, Any]:
    """Extract provenance anchors (`source_id`, `path`, `start_line`, `end_line`) from raw tool output dicts."""
    if not isinstance(raw_out, Mapping):
        return {"source_id": None, "path": None, "start_line": None, "end_line": None}
    source_id = str(raw_out["source_id"]) if raw_out.get("source_id") else None
    path = str(raw_out["path"]) if raw_out.get("path") else None
    start_line = _valid_line_no(raw_out.get("start_line"))
    end_line = _valid_line_no(raw_out.get("end_line"))
    if not path:
        slices = raw_out.get("slices")
        if isinstance(slices, list) and slices:
            slice_dicts = [s for s in slices if isinstance(s, Mapping) and s.get("path")]
            paths = {str(s["path"]) for s in slice_dicts}
            if len(paths) == 1:
                path = next(iter(paths))
                # Only attach line bounds when a single contiguous slice was returned;
                # multiple disjoint slices from one file must not fabricate a bridged range.
                if len(slice_dicts) == 1:
                    start_line = _valid_line_no(slice_dicts[0].get("start_line"))
                    end_line = _valid_line_no(slice_dicts[0].get("end_line"))
                else:
                    start_line, end_line = None, None
    return {"source_id": source_id, "path": path, "start_line": start_line, "end_line": end_line}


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
        s_line = _valid_line_no(start_line)
        e_line = _valid_line_no(end_line)
        if s_line is not None and e_line is not None:
            parts.append(f"{path}#L{s_line}-L{e_line}")
        elif s_line is not None:
            parts.append(f"{path}#L{s_line}")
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
    valid_start = _valid_line_no(start_line)
    valid_end = _valid_line_no(end_line)
    ref = format_provenance_ref(source_id=source_id, path=path, start_line=valid_start, end_line=valid_end)
    max_chars = max(1, budget.max_chars)
    head_n = max(0, budget.head_lines)
    tail_n = max(0, budget.tail_lines)

    truncated = False
    working = text
    has_valid_start = bool(path) and valid_start is not None
    if orig_lines > budget.max_lines and (head_n + tail_n) < orig_lines:
        head = "\n".join(lines[:head_n])
        tail = "\n".join(lines[-tail_n:]) if tail_n > 0 else ""
        omitted_lines = orig_lines - head_n - tail_n
        marker_ref = f"; ref={ref}" if ref else ""
        next_hint = ""
        if has_valid_start and valid_start is not None:
            raw_next_start = valid_start + head_n
            if valid_end is None or raw_next_start <= valid_end:
                next_end = valid_start + orig_lines - tail_n - 1
                if valid_end is not None and valid_end >= valid_start:
                    next_end = min(valid_end, next_end)
                span = f" (omitted L{raw_next_start}-L{next_end})" if next_end >= raw_next_start else ""
                next_hint = f"; next_start_line={raw_next_start}{span}"
        marker = (
            f"\n...[tool_output_truncated: omitted_lines={omitted_lines}{marker_ref}{next_hint}; "
            f"re-call tool with narrower range; do NOT attribute unseen details to this source or claim verbatim verification]...\n"
        )
        candidate = f"{head}{marker}{tail}" if tail else f"{head}{marker}"
        # Only adopt line-level output when it fits within max_chars; otherwise fall through to a
        # single clean char-level slice of original `text` (never emit duplicate/chopped markers).
        if len(candidate) <= max_chars:
            working = candidate
            truncated = True

    if len(working) > max_chars:
        marker_ref = f"; ref={ref}" if ref else ""
        base_prefix = f"\n...[tool_output_truncated: original_chars={orig_chars}, original_lines={orig_lines}{marker_ref}"
        base_suffix = "; narrow query or line range; do NOT attribute unseen details to this source or claim verbatim verification]...\n"
        short_notice = f"...[truncated {orig_chars} chars]..."
        if max_chars <= len(short_notice) + 8:
            working = text[:max_chars]
        else:
            char_next_hint = ""
            if has_valid_start and valid_start is not None:
                # Reserve upper-bound hint width so safe_head_chars <= actual head_chars (zero overshoot).
                max_hint_len = len(f"; next_start_line={valid_start + max(orig_lines, orig_chars)}")
                safe_avail = max_chars - (len(base_prefix) + max_hint_len + len(base_suffix))
                if safe_avail >= 40:
                    safe_head = int(safe_avail * 0.7)
                    head_slice = text[:safe_head]
                    kept_lines = head_slice.count("\n") if "\n" in text else len(_JSON_NEWLINE_RE.findall(head_slice))
                    if kept_lines > 0:
                        next_start = valid_start + kept_lines
                        if valid_end is not None and valid_end >= valid_start:
                            next_start = min(valid_end, next_start)
                        char_next_hint = f"; next_start_line={next_start}"
            full_notice = f"{base_prefix}{char_next_hint}{base_suffix}"
            notice = full_notice if max_chars >= len(full_notice) + 40 else short_notice
            available = max_chars - len(notice)
            head_chars = int(available * 0.7)
            tail_chars = max(0, available - head_chars)
            working = text[:head_chars] + notice + (text[-tail_chars:] if tail_chars else "")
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
