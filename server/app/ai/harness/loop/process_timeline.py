"""User-facing sanitized Plan C parts & process timeline collector for study-chat turns.

Captures interleaved thoughts, tool calls (with structured inputs, observation previews, parallel
batch IDs, and parent-child subagent links), and text parts, emitting incremental SSE delta events.
"""
from __future__ import annotations

import json
import time
from collections.abc import Callable, Iterator, Mapping, Sequence
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.ai.harness.loop import part_stream as _ps
from app.ai.harness.loop.part_stream import (
    MAX_PARTS_STORAGE_BYTES, MAX_THOUGHT_ITEM_CHARS, MAX_TIMELINE_BYTES, MAX_TIMELINE_ITEMS, TOOL_DISPLAY_META,
    summarize_tool_args, summarize_tool_result, tool_display_titles,
)
from app.ai.harness.loop.stream_scrubber import IncrementalTextScrubber
from app.ai.harness.loop.visual_parts import build_visual_part_entry, reconcile_visual_part_items

_ACTIVE_TIMELINE_PROGRESS_HOOK: ContextVar[Callable[[Mapping[str, Any]], None] | None] = ContextVar(
    "cp_active_timeline_progress_hook", default=None,
)
_ACTIVE_TIMELINE_PARENT_TOOL: ContextVar[str | None] = ContextVar(
    "cp_active_timeline_parent_tool", default=None,
)
_ACTIVE_TIMELINE_BATCH_ID: ContextVar[str | None] = ContextVar(
    "cp_active_timeline_batch_id", default=None,
)


@contextmanager
def use_timeline_progress_hook(hook: Callable[[Mapping[str, Any]], None]) -> Iterator[None]:
    token = _ACTIVE_TIMELINE_PROGRESS_HOOK.set(hook)
    try:
        yield
    finally:
        _ACTIVE_TIMELINE_PROGRESS_HOOK.reset(token)


@contextmanager
def use_timeline_parent_tool(parent_tool_id: str | None) -> Iterator[None]:
    if parent_tool_id is not None and _ACTIVE_TIMELINE_PARENT_TOOL.get() is not None:
        yield
        return
    token = _ACTIVE_TIMELINE_PARENT_TOOL.set(parent_tool_id)
    try:
        yield
    finally:
        _ACTIVE_TIMELINE_PARENT_TOOL.reset(token)


@contextmanager
def use_timeline_batch_id(batch_id: str | None) -> Iterator[None]:
    token = _ACTIVE_TIMELINE_BATCH_ID.set(batch_id)
    try:
        yield
    finally:
        _ACTIVE_TIMELINE_BATCH_ID.reset(token)


def get_active_timeline_progress_hook() -> Callable[[Mapping[str, Any]], None] | None:
    return _ACTIVE_TIMELINE_PROGRESS_HOOK.get()


def get_active_timeline_parent_tool() -> str | None:
    return _ACTIVE_TIMELINE_PARENT_TOOL.get()


def get_active_timeline_batch_id() -> str | None:
    return _ACTIVE_TIMELINE_BATCH_ID.get()


def emit_timeline_progress(event: Mapping[str, Any]) -> None:
    hook = _ACTIVE_TIMELINE_PROGRESS_HOOK.get()
    if hook is None:
        return
    payload = dict(event)
    if not payload.get("parent_id"):
        parent_id = _ACTIVE_TIMELINE_PARENT_TOOL.get()
        if parent_id:
            payload["parent_id"] = parent_id
    try:
        hook(payload)
    except Exception:
        pass


class ProcessTimelineCollector:
    """Turn-scoped ordered collector for interleaved thoughts, tools, subagents, and text parts."""

    def __init__(self, *, on_event: Callable[[dict[str, Any]], None] | None = None) -> None:
        self._started_at = time.monotonic()
        self._items: list[dict[str, Any]] = []
        self._by_id: dict[str, dict[str, Any]] = {}
        self._thought_started: dict[str, float] = {}
        self._thought_capped: set[str] = set()
        self._thought_hb_at: dict[str, float] = {}
        self._thought_title_settled: set[str] = set()
        self._scrubbers: dict[str, IncrementalTextScrubber] = {}
        self._emitted_clean: dict[str, str] = {}
        self.live_stage: str = "generating"
        self._on_event = on_event

    def set_event_sink(self, on_event: Callable[[dict[str, Any]], None] | None) -> None:
        self._on_event = on_event

    def _emit(self, event: dict[str, Any]) -> None:
        if self._on_event is not None:
            try:
                self._on_event(event)
            except Exception:
                pass

    def _emit_incremental_delta(self, entry: dict[str, Any], delta: str, *, include_title: bool) -> None:
        item_id = str(entry["id"])
        scrubber = self._scrubbers.get(item_id)
        if scrubber is None:
            scrubber = IncrementalTextScrubber()
            self._scrubbers[item_id] = scrubber
        out_delta, full_replace = scrubber.feed(delta)
        if out_delta is None and full_replace is None:
            return
        title = ""
        if include_title and item_id not in self._thought_title_settled:
            lead = full_replace[:512] if full_replace is not None else scrubber.current_text()[:512]
            title = _ps.extract_thought_title(lead)
            if title:
                entry["title"] = title
                if "\n" in lead or len(lead) >= 120:
                    self._thought_title_settled.add(item_id)
        if out_delta is not None:
            ev: dict[str, Any] = {
                "type": "part_delta", "part_id": item_id, "delta": out_delta,
                "elapsed_ms": entry.get("elapsed_ms", 0),
            }
            if title:
                ev["title"] = title
            self._emit(ev)
        elif full_replace is not None:
            patch: dict[str, Any] = {"text": full_replace, "elapsed_ms": entry.get("elapsed_ms", 0)}
            if title:
                patch["title"] = title
            self._emit({"type": "part_update", "part_id": item_id, "patch": patch})

    def append_thought_delta(self, round_no: int, delta: str, *, parent_id: str | None = None) -> None:
        if not delta:
            return
        item_id = f"thought:{parent_id}:r{round_no}" if parent_id else f"thought:r{round_no}"
        entry = self._by_id.get(item_id)
        now = time.monotonic()
        created = False
        if entry is None:
            if len(self._items) >= _ps.MAX_TIMELINE_ITEMS:
                return
            entry = {
                "id": item_id,
                "kind": "thought",
                "round": int(round_no),
                "status": "streaming",
                "title": "",
                "text": "",
                "elapsed_ms": 0,
                **({"parent_id": parent_id} if parent_id else {}),
            }
            self._by_id[item_id] = entry
            self._items.append(entry)
            self._thought_started[item_id] = now
            self._scrubbers[item_id] = IncrementalTextScrubber()
            created = True
        cur = str(entry.get("text") or "")
        entry["elapsed_ms"] = max(0, int((now - self._thought_started.get(item_id, now)) * 1000))
        appended = ""
        if len(cur) < _ps.MAX_THOUGHT_ITEM_CHARS:
            rem = _ps.MAX_THOUGHT_ITEM_CHARS - len(cur)
            appended = delta[:rem]
            if len(delta) > rem and item_id not in self._thought_capped:
                self._thought_capped.add(item_id)
                appended += _ps.THOUGHT_OVERFLOW_SUFFIX
            entry["text"] = cur + appended
        elif item_id not in self._thought_capped:
            self._thought_capped.add(item_id)
            appended = _ps.THOUGHT_OVERFLOW_SUFFIX
            entry["text"] = cur + appended
        else:
            if now - self._thought_hb_at.get(item_id, 0.0) >= 1.0:
                self._thought_hb_at[item_id] = now
                self._emit({"type": "part_update", "part_id": item_id, "patch": {"elapsed_ms": entry["elapsed_ms"]}})
            return
        if created:
            scrubber = self._scrubbers[item_id]
            scrubber.feed(appended)
            init_clean = scrubber.current_text()
            title = _ps.extract_thought_title(init_clean)
            if title:
                entry["title"] = title
                if "\n" in init_clean or len(init_clean) >= 120:
                    self._thought_title_settled.add(item_id)
            self._emit({"type": "part_start", "part": {**entry, "text": init_clean}})
        else:
            self._emit_incremental_delta(entry, appended, include_title=True)

    def finish_thought(self, round_no: int, *, parent_id: str | None = None) -> None:
        item_id = f"thought:{parent_id}:r{round_no}" if parent_id else f"thought:r{round_no}"
        entry = self._by_id.get(item_id)
        if entry is None or entry.get("status") == "done":
            return
        now = time.monotonic()
        if entry.get("status") == "streaming":
            entry["elapsed_ms"] = max(0, int((now - self._thought_started.get(item_id, now)) * 1000))
            entry["status"] = "done"
        scrubber = self._scrubbers.pop(item_id, None)
        if scrubber is not None:
            raw_text = scrubber.finalize()
        else:
            raw_text = _ps.sanitize_user_text(str(entry.get("text") or ""))
        if item_id in self._thought_capped and raw_text.endswith(_ps.THOUGHT_OVERFLOW_SUFFIX):
            raw_text = raw_text[: -len(_ps.THOUGHT_OVERFLOW_SUFFIX)].rstrip() + "…"
        cleaned = raw_text.strip()
        if not cleaned:
            self._items = [it for it in self._items if it.get("id") != item_id]
            self._by_id.pop(item_id, None)
            self._emitted_clean.pop(item_id, None)
            self._emit({"type": "part_update", "part_id": item_id, "patch": {"status": "done", "text": ""}})
            return
        entry["text"] = cleaned
        entry["title"] = _ps.extract_thought_title(cleaned)
        self._emitted_clean[item_id] = cleaned
        self._emit({
            "type": "part_update", "part_id": item_id,
            "patch": {"status": "done", "elapsed_ms": entry["elapsed_ms"], "title": entry["title"], "text": cleaned},
        })

    def append_text_delta(self, round_no: int, delta: str) -> None:
        if not delta:
            return
        item_id = f"text:r{round_no}"
        entry = self._by_id.get(item_id)
        created = False
        if entry is None:
            entry = {"id": item_id, "kind": "text", "round": int(round_no), "status": "streaming", "text": ""}
            self._by_id[item_id] = entry
            self._items.append(entry)
            self._scrubbers[item_id] = IncrementalTextScrubber()
            created = True
        entry["text"] = str(entry.get("text") or "") + delta
        if created:
            scrubber = self._scrubbers[item_id]
            scrubber.feed(delta)
            init_clean = scrubber.current_text()
            self._emit({"type": "part_start", "part": {**entry, "text": init_clean}})
        else:
            self._emit_incremental_delta(entry, delta, include_title=False)

    def replace_text(self, round_no: int, full_text: str) -> None:
        item_id = f"text:r{round_no}"
        entry = self._by_id.get(item_id)
        if entry is None:
            if full_text:
                self.append_text_delta(round_no, full_text)
            return
        entry["text"] = full_text
        scrubber = self._scrubbers.setdefault(item_id, IncrementalTextScrubber())
        safe_clean = scrubber.reset(full_text)
        self._emit({"type": "part_update", "part_id": item_id, "patch": {"text": safe_clean, "elapsed_ms": 0}})

    def finish_text(self, round_no: int) -> None:
        item_id = f"text:r{round_no}"
        entry = self._by_id.get(item_id)
        if entry is None:
            return
        scrubber = self._scrubbers.pop(item_id, None)
        cleaned = scrubber.finalize() if scrubber is not None else _ps.sanitize_user_text(str(entry.get("text") or ""))
        entry["text"] = cleaned
        entry["status"] = "done"
        self._emitted_clean[item_id] = cleaned
        self._emit({"type": "part_update", "part_id": item_id, "patch": {"status": "done", "text": cleaned}})

    def record_narration(self, round_no: int, text: str) -> None:
        """Preserve non-empty pre-tool narration and clear duplicate same-round text part."""
        cleaned = _ps.clean_line(text, 420)
        if not cleaned:
            return
        dup_text_id = f"text:r{round_no}"
        if dup_text_id in self._by_id:
            self._items = [it for it in self._items if it.get("id") != dup_text_id]
            self._by_id.pop(dup_text_id, None)
            self._scrubbers.pop(dup_text_id, None)
            self._emitted_clean.pop(dup_text_id, None)
            self._emit({"type": "part_update", "part_id": dup_text_id, "patch": {"status": "done", "text": ""}})
        item_id = f"narration:r{round_no}"
        if item_id in self._by_id or len(self._items) >= _ps.MAX_TIMELINE_ITEMS:
            return
        entry = {
            "id": item_id, "kind": "thought", "round": int(round_no), "status": "done",
            "title": _ps.extract_thought_title(cleaned), "text": cleaned, "elapsed_ms": 0,
        }
        self._by_id[item_id] = entry
        self._items.append(entry)
        self._emit({"type": "part_start", "part": dict(entry)})

    def record_progress_note(
        self, round_no: int, text: str, *, key: str | None = None, parent_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Append or update a scrubbed subagent/edge progress note with optional parent_id."""
        cleaned = _ps.clean_line(text, 320)
        if not cleaned:
            return None
        item_id = f"subprog:{key}" if key else f"subprog:{round_no}:{len(self._items)}"
        if item_id in self._by_id:
            if self._by_id[item_id].get("text") == cleaned:
                return None
            self._by_id[item_id]["text"] = cleaned
            self._by_id[item_id]["title"] = _ps.extract_thought_title(cleaned)
            self._emit({"type": "part_update", "part_id": item_id, "patch": {"text": cleaned, "title": self._by_id[item_id]["title"]}})
            return self._by_id[item_id]
        if len(self._items) >= _ps.MAX_TIMELINE_ITEMS:
            return None
        if self._items and self._items[-1].get("kind") == "thought" and self._items[-1].get("text") == cleaned:
            return None
        entry: dict[str, Any] = {
            "id": item_id, "kind": "thought", "round": int(round_no), "status": "done",
            "title": _ps.extract_thought_title(cleaned), "text": cleaned, "elapsed_ms": 0,
        }
        if parent_id:
            entry["parent_id"] = parent_id
        self._by_id[item_id] = entry
        self._items.append(entry)
        self._emit({"type": "part_start", "part": dict(entry)})
        return entry

    def _upsert_part(self, entry: dict[str, Any], *, replace_all: bool = False) -> dict[str, Any]:
        item_id = entry["id"]
        if item_id in self._by_id:
            if replace_all:
                self._by_id[item_id].clear()
            self._by_id[item_id].update(entry)
            self._emit({"type": "part_update", "part_id": item_id, "patch": dict(entry)})
            return self._by_id[item_id]
        if len(self._items) < _ps.MAX_TIMELINE_ITEMS:
            self._by_id[item_id] = entry
            self._items.append(entry)
            self._emit({"type": "part_start", "part": dict(entry)})
        return entry

    def start_tool(
        self, round_no: int, tc_id: str, tool_name: str, raw_args: Any,
        *, parent_id: str | None = None, batch_id: str | None = None,
    ) -> dict[str, Any]:
        item_id = f"tool:{tc_id or f'{round_no}:{len(self._items)}'}"
        zh_title, en_title = tool_display_titles(tool_name)
        entry: dict[str, Any] = {
            "id": item_id, "kind": "tool", "round": int(round_no), "tool": str(tool_name),
            "tool_call_id": str(tc_id or ""), "title_zh": zh_title, "title_en": en_title,
            "args_summary": summarize_tool_args(tool_name, raw_args),
            "input_fields": _ps.extract_input_fields(tool_name, raw_args),
            "status": "running", "elapsed_ms": None, "result_summary": "", "error_code": None, "has_full_output": False,
        }
        if parent_id:
            entry["parent_id"] = parent_id
        eff_batch = batch_id or _ACTIVE_TIMELINE_BATCH_ID.get()
        if eff_batch and not parent_id:
            entry["batch_id"] = eff_batch
        return self._upsert_part(entry)

    def finish_tool(
        self,
        step_rec: Any,
        *,
        result_summary: str | None = None,
        parent_id: str | None = None,
        observation_preview: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        tc_id = getattr(step_rec, "tool_call_id", "") or ""
        round_no = int(getattr(step_rec, "round_no", 1) or 1)
        tool_name = str(getattr(step_rec, "tool_name", "tool") or "tool")
        raw_status = str(getattr(step_rec, "status", "ok") or "ok").lower()
        norm_status = "error" if raw_status in ("error", "failed", "rejected") else (
            "pending_approval" if raw_status == "pending_approval" else "done"
        )
        elapsed_raw = getattr(step_rec, "elapsed_ms", None)
        elapsed_ms = int(round(float(elapsed_raw))) if isinstance(elapsed_raw, (int, float)) else 0
        error_code = getattr(step_rec, "error_code", None)
        summary = (
            _ps.clean_line(result_summary, 200)
            if result_summary
            else _ps.clean_line(getattr(step_rec, "result_preview", ""), 200)
        )
        if not summary:
            summary = summarize_tool_result(tool_name, None, status=raw_status, error_code=error_code)

        obs = observation_preview if isinstance(observation_preview, dict) else getattr(step_rec, "observation_preview", None)
        if not isinstance(obs, dict):
            obs = _ps.build_observation_preview(tool_name, summary, status=raw_status, error_code=error_code)

        item_id = f"tool:{tc_id}" if tc_id else ""
        entry = self._by_id.get(item_id) if item_id else None
        if entry is None:
            entry = self.start_tool(round_no, tc_id, tool_name, getattr(step_rec, "arguments_preview", ""), parent_id=parent_id)
        rec_kind = _ps.recovery_kind_for_error(error_code)
        patch: dict[str, Any] = {
            "status": norm_status,
            "elapsed_ms": elapsed_ms,
            "result_summary": summary,
            "error_code": str(error_code) if error_code else None,
            **({"recovery_kind": rec_kind} if rec_kind else {}),
            "observation_preview": obs,
            "has_full_output": bool(obs.get("has_full_output")) and bool(tc_id) and not str(tc_id).startswith("sub:"),
        }
        entry.update(patch)
        self._emit({"type": "part_update", "part_id": entry["id"], "patch": patch})
        return entry

    def upsert_plan(self, round_no: int, plan: Mapping[str, Any]) -> dict[str, Any] | None:
        """Create or update the single live `plan:active` checklist part via `part_start`/`part_update`."""
        entry = _ps.build_plan_part(round_no, plan)
        return self._upsert_part(entry, replace_all=True) if entry["steps"] else None

    def record_visual_block(
        self, round_no: int, block: Mapping[str, Any], *, tool_call_id: str | None = None,
    ) -> dict[str, Any] | None:
        """Append an inline Plan C `visual` part and emit live `part_start` carrying the block."""
        entry = build_visual_part_entry(round_no, block, tool_call_id=tool_call_id)
        return self._upsert_part(entry) if entry is not None else None

    def reconcile_visual_blocks(self, final_blocks: Sequence[Mapping[str, Any]]) -> None:
        self._items = reconcile_visual_part_items(self._items, self._by_id, final_blocks)

    def accumulated_reasoning(self) -> str | None:
        parts = [
            cleaned for it in self._items
            if it.get("kind") == "thought" and (cleaned := _ps.sanitize_user_text(it.get("text") or "").strip())
        ]
        return "\n\n".join(parts) if parts else None

    def _safe_item_text(self, it: Mapping[str, Any]) -> str:
        item_id = str(it.get("id") or "")
        if it.get("status") == "streaming":
            scrubber = self._scrubbers.get(item_id)
            if scrubber is not None:
                return scrubber.current_text()
            if item_id in self._emitted_clean:
                return self._emitted_clean[item_id]
            return _ps.safe_stream_prefix(str(it.get("text") or ""))
        return self._emitted_clean.get(item_id) or _ps.sanitize_user_text(it.get("text") or "")

    def accumulated_text(self) -> str:
        chunks = [self._safe_item_text(it) for it in self._items if it.get("kind") == "text"]
        return "\n\n".join(c for c in chunks if c)

    def tool_steps_compat(self) -> list[dict[str, Any]]:
        """Legacy-compatible compact tool_steps list."""
        return [
            {
                "tool": it["tool"], "status": it["status"], "round": it["round"],
                "elapsed_ms": it.get("elapsed_ms"), "duration_ms": it.get("elapsed_ms"),
                "args_summary": it.get("args_summary") or "", "result_summary": it.get("result_summary") or "",
            }
            for it in self._items if it.get("kind") == "tool"
        ]

    def snapshot(self, *, max_bytes: int = MAX_TIMELINE_BYTES) -> list[dict[str, Any]]:
        """Return scrubbed, byte-bounded activity items (`thought` + `tool`) for legacy & live views."""
        items: list[dict[str, Any]] = []
        for it in self._items:
            if it.get("kind") in ("text", "plan", "visual"):
                continue
            copied = dict(it)
            if copied.get("kind") == "thought":
                cleaned = _ps.sanitize_user_text(str(copied.get("text") or "")).strip()
                if not cleaned:
                    continue
                copied["text"] = cleaned
                if not copied.get("title"):
                    copied["title"] = _ps.extract_thought_title(cleaned)
            items.append(copied)
        if not items:
            return []

        def encoded(arr: list[dict[str, Any]]) -> int:
            return len(json.dumps(arr, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

        if encoded(items) <= max_bytes:
            return items
        for cap in (1200, 500, 220):
            for it in items:
                if it.get("kind") == "thought" and isinstance(it.get("text"), str) and len(it["text"]) > cap:
                    it["text"] = it["text"][:cap].rstrip() + "…"
            if encoded(items) <= max_bytes:
                return items
        while len(items) > 4 and encoded(items) > max_bytes:
            items.pop(0)
        return items

    def parts_snapshot(self, *, max_bytes: int = _ps.MAX_LIVE_PARTS_SNAPSHOT_BYTES) -> list[dict[str, Any]]:
        """Return full live scrubbed parts list (`thought` + `tool` + `text`) without leaking partial secrets."""
        out: list[dict[str, Any]] = []
        est_chars = 0
        for it in self._items:
            copied = dict(it)
            kind = copied.get("kind")
            if kind == "thought":
                cleaned = self._safe_item_text(copied).strip()
                if not cleaned and copied.get("status") != "streaming":
                    continue
                copied["text"] = cleaned
                copied["title"] = copied.get("title") or _ps.extract_thought_title(cleaned)
                est_chars += len(cleaned)
            elif kind == "text":
                cleaned = self._safe_item_text(copied)
                copied["text"] = cleaned
                est_chars += len(cleaned)
            out.append(copied)
        if not out:
            return []
        if est_chars * 3 < max_bytes:
            return out
        if len(json.dumps(out, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= max_bytes:
            return out
        return _ps.build_storage_parts(out, max_bytes=max_bytes, thought_caps=(32_000, 16_000, 4_000, 1_400), dedup_visual_blocks=False)

    def parts_for_storage(self, *, final_content: str | None = None) -> list[dict[str, Any]]:
        """Return canonical v2 `coach['parts']` with single trailing text deduplicated to `ref: 'content'`."""
        return _ps.build_storage_parts(self._items, final_content=final_content, max_bytes=MAX_PARTS_STORAGE_BYTES)

    def summary_meta(self) -> dict[str, Any]:
        tool_items = [it for it in self._items if it.get("kind") == "tool"]
        thought_items = [it for it in self._items if it.get("kind") == "thought"]
        thinking_ms = int(sum(int(it.get("elapsed_ms") or 0) for it in thought_items))
        return {
            "version": 2, "total_ms": max(thinking_ms, int((time.monotonic() - self._started_at) * 1000)),
            "thinking_ms": thinking_ms, "tool_count": len(tool_items), "thought_count": len(thought_items),
            "step_count": len(tool_items) + len(thought_items),
            "error_count": sum(1 for it in tool_items if it.get("status") == "error"),
            "has_thought": bool(thought_items),
            "has_plan": any(it.get("kind") == "plan" for it in self._items),
        }


__all__ = [
    "MAX_PARTS_STORAGE_BYTES", "MAX_THOUGHT_ITEM_CHARS", "MAX_TIMELINE_BYTES", "MAX_TIMELINE_ITEMS",
    "ProcessTimelineCollector", "TOOL_DISPLAY_META",
    "emit_timeline_progress", "get_active_timeline_batch_id", "get_active_timeline_parent_tool", "get_active_timeline_progress_hook",
    "summarize_tool_args", "summarize_tool_result", "tool_display_titles",
    "use_timeline_batch_id", "use_timeline_parent_tool", "use_timeline_progress_hook",
]
