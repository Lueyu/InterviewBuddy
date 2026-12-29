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


MIN_CONTEXT_MASK_WATERMARK_CHARS = 24_000
MAX_CONTEXT_MASK_WATERMARK_CHARS = 160_000


def derive_observation_mask_watermark_chars(
    context_window: int | None,
    tool_output_budget: ToolOutputBudget = BASE_REACT_TOOL_BUDGET,
) -> int:
    """Scale Epoch micro-compaction watermark with model context window (24k..160k chars).

    When `context_window` is known, keep ReAct turns 100% append-only until unmasked tool
    observations reach ~60% of `context_window` characters (~25% of context tokens), preserving
    intra-turn Prefix KV-Cache and preventing premature fact amnesia. Falls back to the legacy
    `max(8_000, tool_output_budget.max_chars)` floor when `context_window` is omitted.
    """
    base_floor = max(8_000, int(tool_output_budget.max_chars))
    if not isinstance(context_window, int) or isinstance(context_window, bool) or context_window <= 0:
        return base_floor
    scaled = int(context_window * 0.6)
    ctx_floor = max(MIN_CONTEXT_MASK_WATERMARK_CHARS, int(tool_output_budget.max_chars) * 2)
    return max(ctx_floor, min(MAX_CONTEXT_MASK_WATERMARK_CHARS, scaled))


def derive_observation_keep_recent_rounds(context_window: int | None) -> int:
    """Retain the last 2 tool rounds verbatim on >=64k models so Epoch compaction never causes amnesia."""
    if isinstance(context_window, int) and not isinstance(context_window, bool) and context_window >= 64_000:
        return 2
    return 1


def build_react_observation_masker(budget: Any) -> ObservationMasker:
    """Construct the ReAct `ObservationMasker` scaled to `budget`'s context window and tool budget."""
    explicit_wm = getattr(budget, "observation_mask_watermark_chars", None)
    ctx_win = getattr(budget, "context_window_tokens", None)
    tool_budget = getattr(budget, "tool_output_budget", BASE_REACT_TOOL_BUDGET)
    if isinstance(explicit_wm, int) and not isinstance(explicit_wm, bool) and explicit_wm > 0:
        watermark = explicit_wm
    else:
        watermark = derive_observation_mask_watermark_chars(ctx_win, tool_budget)
    return ObservationMasker(
        keep_recent_rounds=derive_observation_keep_recent_rounds(ctx_win),
        fold_threshold_chars=360,
        preview_chars=140,
        min_total_obs_chars=watermark,
        never_mask_tools=frozenset({"load_skill"}),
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
        if tool_name == "get_resource" and str(raw_out.get("kind") or "").strip() in ("note", "exam"):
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


def deep_copy_message(msg: Mapping[str, Any]) -> dict[str, Any]:
    out = dict(msg)
    for k, v in list(out.items()):
        if isinstance(v, (dict, list)):
            out[k] = copy.deepcopy(v)
        elif isinstance(v, tuple):
            out[k] = tuple(copy.deepcopy(x) for x in v)
    return out


_deep_copy_message = deep_copy_message


@dataclass(frozen=True)
class ObservationMasker:
    """Folds stale `role='tool'` observations before round `total_rounds - keep_recent_rounds`."""

    keep_recent_rounds: int = 2
    fold_threshold_chars: int = 400
    preview_chars: int = 140
    min_total_obs_chars: int = 0
    never_mask_tools: frozenset[str] = frozenset({"load_skill"})

    def mask_messages_with_report(
        self, messages: Sequence[Mapping[str, Any]], *, keep_indices: Collection[int] = (),
    ) -> tuple[list[dict[str, Any]], set[int], set[str]]:
        """Fold stale observations and return `(masked_copy, newly_masked_indices, newly_masked_call_ids)`."""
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
            return copied, set(), set()

        # Watermark-batched folding: stay 100% append-only (Prefix KV-Cache hot) until
        # active unmasked non-exempt tool observations exceed `min_total_obs_chars`.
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
                return copied, set(), set()

        cutoff_round = total_rounds - self.keep_recent_rounds
        masked_indices: set[int] = set()
        masked_call_ids: set[str] = set()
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
            masked_indices.add(idx)
            if tc_id and tc_id != "unknown":
                masked_call_ids.add(tc_id)
        return copied, masked_indices, masked_call_ids

    def mask_messages(
        self, messages: Sequence[Mapping[str, Any]], *, keep_indices: Collection[int] = (),
    ) -> list[dict[str, Any]]:
        """Fold stale observations except for explicitly retained positions or exempt skill tools."""
        masked, _, _ = self.mask_messages_with_report(messages, keep_indices=keep_indices)
        return masked


_GATE_SKIPPED_STATUSES = frozenset({"duplicate_skipped", "skipped", "cancelled"})
_GATE_SKIPPED_CODES = frozenset({"duplicate_skipped", "SOURCE_DISCLOSURE_NOT_AUTHORIZED", "tool_call_budget_exhausted", "web_search_turn_cap_reached", "SESSION_READONLY", "turn_cancelled", "wall_time_exhausted"})


def _is_gate_skipped_tool_msg(msg: Mapping[str, Any]) -> bool:
    raw = str(msg.get("content") or "").strip()
    if not raw.startswith("{"):
        return False
    try:
        parsed = json.loads(raw)
    except Exception:
        return False
    return isinstance(parsed, Mapping) and (
        str(parsed.get("status") or "") in _GATE_SKIPPED_STATUSES or parsed.get("dispatched") is False
        or parsed.get("executed") is False or str(parsed.get("error_code") or "") in _GATE_SKIPPED_CODES
    )


def record_executed_tool_signatures_by_index(
    working_messages: Sequence[Mapping[str, Any]], tool_calls: Sequence[Any], *,
    start_index: int, seen_tool_signatures: Collection[tuple[str, str]],
    canonical_sig_fn: Any, sig_by_msg_index: dict[int, tuple[str, str]],
) -> None:
    """Bind executed non-visual tool messages by exact `working_messages` index (immune to reused call IDs)."""
    tc_iter_idx = 0
    for msg_idx in range(max(0, start_index), len(working_messages)):
        msg = working_messages[msg_idx]
        if msg.get("role") != "tool":
            continue
        matched_tc = tool_calls[tc_iter_idx] if tc_iter_idx < len(tool_calls) else None
        if matched_tc is not None:
            tc_iter_idx += 1
        if matched_tc is None or str(getattr(matched_tc, "name", "")).startswith("render_") or _is_gate_skipped_tool_msg(msg):
            continue
        sig = canonical_sig_fn(getattr(matched_tc, "name", ""), getattr(matched_tc, "arguments", ""))
        if sig in seen_tool_signatures:
            sig_by_msg_index[msg_idx] = sig


def rebuild_tool_signatures_by_index(
    working_messages: Sequence[Mapping[str, Any]], *,
    seen_tool_signatures: Collection[tuple[str, str]], canonical_sig_fn: Any,
) -> dict[int, tuple[str, str]]:
    """Reconstruct `(msg_index -> sig)` from resumed `working_messages` so post-resume evictions allow re-read."""
    rebuilt: dict[int, tuple[str, str]] = {}
    pending_tcs: list[tuple[str, Any]] = []
    for idx, msg in enumerate(working_messages):
        role = msg.get("role")
        if role == "assistant":
            pending_tcs = []
            raw_tcs = msg.get("tool_calls")
            if isinstance(raw_tcs, Sequence) and not isinstance(raw_tcs, (str, bytes)):
                for raw_tc in raw_tcs:
                    if isinstance(raw_tc, Mapping):
                        fn = raw_tc.get("function")
                        pending_tcs.append(
                            (str(fn.get("name") or ""), fn.get("arguments") or "")
                            if isinstance(fn, Mapping)
                            else (str(raw_tc.get("name") or ""), raw_tc.get("arguments") or "")
                        )
        elif role == "tool" and pending_tcs:
            tname, targs = pending_tcs.pop(0)
            if tname and not tname.startswith("render_") and not _is_gate_skipped_tool_msg(msg):
                sig = canonical_sig_fn(tname, targs)
                if sig in seen_tool_signatures:
                    rebuilt[idx] = sig
    return rebuilt


def apply_epoch_observation_masking(
    working_messages: list[dict[str, Any]],
    *,
    masker: ObservationMasker,
    keep_indices: Collection[int],
    sig_by_msg_index: Mapping[int, tuple[str, str]],
    seen_tool_signatures: set[tuple[str, str]],
    reread_counts: dict[tuple[str, str], int],
    max_rereads_per_sig: int = 1,
) -> tuple[list[dict[str, Any]], int]:
    """Run Epoch-persisted micro-compaction and release fully-evicted signatures for bounded re-read.

    Persisting folded placeholders directly into `working_messages` drops active unmasked chars
    back below the watermark so subsequent rounds stay strictly append-only (preserving Prefix
    KV-Cache) instead of re-mutating the prefix on every single round.
    """
    masked_copy, masked_indices, _ = masker.mask_messages_with_report(
        working_messages, keep_indices=keep_indices,
    )
    if masked_indices:
        for idx in masked_indices:
            if 0 <= idx < len(working_messages):
                working_messages[idx]["content"] = masked_copy[idx]["content"]
        candidate_sigs: set[tuple[str, str]] = set()
        for idx in masked_indices:
            sig = sig_by_msg_index.get(idx)
            if sig is not None:
                candidate_sigs.add(sig)
        for sig in candidate_sigs:
            has_live_unmasked = any(
                other_sig == sig
                and 0 <= other_idx < len(working_messages)
                and not str(working_messages[other_idx].get("content") or "").startswith("[observation_masked ")
                for other_idx, other_sig in sig_by_msg_index.items()
            )
            if has_live_unmasked:
                continue
            used = reread_counts.get(sig, 0)
            if used < max_rereads_per_sig:
                seen_tool_signatures.discard(sig)
                reread_counts[sig] = used + 1
    return masked_copy, len(masked_indices)
