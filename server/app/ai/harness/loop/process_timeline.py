"""User-facing sanitized process timeline collector for study-chat turns.

Captures interleaved thinking segments and tool execution lifecycle (`running` -> `done`/`error`)
with redacted argument summaries, 1-2 line hit summaries, and real wall-clock timings.
Strictly bounded to <= 24 KiB UTF-8 JSON for safe `StudyMessage.coach["process_timeline"]` storage.
"""
from __future__ import annotations

import json
import re
import time
from collections.abc import Callable, Iterator, Mapping
from contextlib import contextmanager
from contextvars import ContextVar
from typing import Any

from app.platform.security.chat_secret_guard import scrub_chat_secrets

MAX_TIMELINE_BYTES = 24_576
MAX_TIMELINE_ITEMS = 48
MAX_THOUGHT_ITEM_CHARS = 4_000
MAX_ARGS_SUMMARY_CHARS = 140
MAX_RESULT_SUMMARY_CHARS = 200

TOOL_DISPLAY_META: dict[str, tuple[str, str]] = {
    "describe_capabilities": ("检查可用能力", "Inspect capabilities"),
    "get_settings": ("读取配置状态", "Read settings"),
    "propose_settings_patch": ("准备配置调整", "Prepare settings change"),
    "query_resources": ("检索个人资料", "Search resources"),
    "get_resource": ("读取资料详情", "Read resource"),
    "propose_resource_change": ("准备资料变更", "Prepare resource change"),
    "search_knowledge": ("检索知识库", "Search library"),
    "web_search": ("搜索外部文档", "Search external docs"),
    "load_skill": ("加载专项指导", "Load coaching skill"),
    "code_list_tree": ("查看目录结构", "List repository files"),
    "code_read_skeletons": ("查看代码结构", "Read code structure"),
    "code_read_slices": ("读取代码片段", "Read code excerpts"),
    "code_search_text": ("搜索项目源码", "Search project code"),
    "run_readonly_command": ("执行只读检查", "Run read-only check"),
    "sandbox_run": ("隔离运行代码", "Run in sandbox"),
    "run_workflow": ("执行专项工作流", "Run workflow"),
    "render_visual": ("生成图解卡片", "Generate visual block"),
    "render_diagram": ("绘制架构图解", "Render diagram"),
    "ui_navigate": ("定位功能页面", "Navigate workspace"),
    "deep_dive_project_source": ("深挖项目源码", "Deep-dive source"),
    "search_bank": ("检索题库", "Search question bank"),
    "get_user_memory": ("读取长期记忆", "Read long-term memory"),
}

_RESOURCE_KIND_ZH: dict[str, str] = {
    "project": "项目档案",
    "projects": "项目档案",
    "exam": "测评记录",
    "exams": "测评记录",
    "question": "题库题目",
    "questions": "题库题目",
    "note": "学习笔记",
    "notes": "学习笔记",
    "memory": "长期记忆",
    "memories": "长期记忆",
    "plan": "备战计划",
    "jd": "目标 JD",
    "dossier": "项目底牌",
    "knowledge": "知识库文档",
}

_WORKFLOW_ZH: dict[str, str] = {
    "edge_code": "本机源码查证",
    "project_deep_dive": "项目深度拆解",
    "grill": "面试拷打",
    "mock": "模拟面试",
    "voice_mock": "语音模拟面",
    "exam": "测评组卷",
    "import": "面经整理",
    "ingest": "资料解析",
}

_INTERNAL_ID_RE = re.compile(r"\b(?:card|mem|doc|chunk|src)_[0-9a-f]{8,}\b", re.I)
_WHITESPACE_RE = re.compile(r"\s+")
_ACTIVE_TIMELINE_PROGRESS_HOOK: ContextVar[Callable[[Mapping[str, Any]], None] | None] = ContextVar("cp_active_timeline_progress_hook", default=None)


@contextmanager
def use_timeline_progress_hook(hook: Callable[[Mapping[str, Any]], None]) -> Iterator[None]:
    token = _ACTIVE_TIMELINE_PROGRESS_HOOK.set(hook)
    try:
        yield
    finally:
        _ACTIVE_TIMELINE_PROGRESS_HOOK.reset(token)


def get_active_timeline_progress_hook() -> Callable[[Mapping[str, Any]], None] | None:
    return _ACTIVE_TIMELINE_PROGRESS_HOOK.get()


def emit_timeline_progress(event: Mapping[str, Any]) -> None:
    hook = _ACTIVE_TIMELINE_PROGRESS_HOOK.get()
    if hook is not None:
        try:
            hook(event)
        except Exception:
            pass


def tool_display_titles(tool_name: str) -> tuple[str, str]:
    """Return `(zh_title, en_title)` for a tool name."""
    name = str(tool_name or "").strip()
    if name in TOOL_DISPLAY_META:
        return TOOL_DISPLAY_META[name]
    if name.startswith("render_"):
        return ("生成教学视觉卡", "Render teaching visual")
    return ("调用辅助工具", "Invoke tool")


def _clean_line(text: Any, max_chars: int) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    scrubbed = scrub_chat_secrets(raw).scrubbed_text
    scrubbed = _INTERNAL_ID_RE.sub("", scrubbed)
    compact = _WHITESPACE_RE.sub(" ", scrubbed).strip(" ·,;:-")
    if len(compact) <= max_chars:
        return compact
    return compact[: max(1, max_chars - 1)].rstrip() + "…"


def _parse_args_mapping(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, Mapping):
        return dict(raw_args)
    if isinstance(raw_args, str):
        text = raw_args.strip()
        if text.startswith("{"):
            try:
                parsed = json.loads(text)
                if isinstance(parsed, dict):
                    return parsed
            except Exception:
                return {}
    return {}


def _format_path_with_lines(path: Any, start_line: Any = None, end_line: Any = None) -> str:
    p = _clean_line(path, 96)
    if not p:
        return ""
    if isinstance(start_line, int) and start_line > 0:
        if isinstance(end_line, int) and end_line >= start_line:
            return f"{p}:{start_line}-{end_line}"
        return f"{p}:{start_line}"
    return p


def summarize_tool_args(tool_name: str, raw_args: Any) -> str:
    """Extract a concise, redacted, human-readable summary of key tool arguments."""
    args = _parse_args_mapping(raw_args)
    if not args:
        return ""

    if tool_name in ("search_knowledge", "web_search", "search_bank"):
        q = args.get("query") or args.get("q") or args.get("keywords")
        return _clean_line(f"query: {q}" if q else "", MAX_ARGS_SUMMARY_CHARS)

    if tool_name == "code_read_slices":
        slices = args.get("slices")
        if isinstance(slices, list) and slices:
            parts = []
            for s in slices[:2]:
                if isinstance(s, Mapping):
                    seg = _format_path_with_lines(s.get("path"), s.get("start_line"), s.get("end_line"))
                    if seg:
                        parts.append(seg)
            extra = f" 等 {len(slices)} 处" if len(slices) > 2 else ""
            if parts:
                return _clean_line(", ".join(parts) + extra, MAX_ARGS_SUMMARY_CHARS)
        seg = _format_path_with_lines(args.get("path"), args.get("start_line"), args.get("end_line"))
        return _clean_line(seg, MAX_ARGS_SUMMARY_CHARS)

    if tool_name in ("code_read_skeletons", "code_list_tree"):
        paths = args.get("paths")
        if isinstance(paths, list) and paths:
            head = ", ".join(_clean_line(p, 56) for p in paths[:2] if p)
            extra = f" 等 {len(paths)} 个文件" if len(paths) > 2 else ""
            return _clean_line(head + extra, MAX_ARGS_SUMMARY_CHARS)
        target = args.get("path") or args.get("subdir") or args.get("prefix") or args.get("repo") or "/"
        return _clean_line(target, MAX_ARGS_SUMMARY_CHARS)

    if tool_name == "code_search_text":
        pat = args.get("pattern") or args.get("query") or args.get("q")
        sub = args.get("path") or args.get("glob")
        if pat and sub:
            return _clean_line(f"{pat} ({sub})", MAX_ARGS_SUMMARY_CHARS)
        return _clean_line(f"pattern: {pat}" if pat else "", MAX_ARGS_SUMMARY_CHARS)

    if tool_name in ("query_resources", "get_resource"):
        kind = str(args.get("kind") or args.get("resource_type") or "").strip().lower()
        kind_label = _RESOURCE_KIND_ZH.get(kind, kind)
        q = args.get("query") or args.get("q") or args.get("title") or args.get("name")
        if kind_label and q:
            return _clean_line(f"{kind_label} · {q}", MAX_ARGS_SUMMARY_CHARS)
        return _clean_line(kind_label or q or "", MAX_ARGS_SUMMARY_CHARS)

    if tool_name == "run_workflow":
        wf = str(args.get("workflow") or "").strip()
        act = str(args.get("action") or "").strip()
        params = args.get("params") if isinstance(args.get("params"), Mapping) else {}
        q = params.get("question") or params.get("repo") or params.get("topic") or ""
        wf_lbl = _WORKFLOW_ZH.get(wf, wf)
        pieces = [p for p in (wf_lbl, act if act and act != wf else "", str(q)) if p]
        return _clean_line(" · ".join(pieces), MAX_ARGS_SUMMARY_CHARS)

    if tool_name == "load_skill":
        return _clean_line(args.get("name") or args.get("skill") or "", MAX_ARGS_SUMMARY_CHARS)

    if tool_name == "run_readonly_command":
        cmd = args.get("command") or args.get("cmd")
        return _clean_line(cmd, MAX_ARGS_SUMMARY_CHARS)

    if tool_name.startswith("render_"):
        title = args.get("title") or (args.get("spec") or {}).get("title") if isinstance(args.get("spec"), Mapping) else args.get("title")
        kind = args.get("kind") or args.get("type")
        pieces = [str(p) for p in (kind, title) if p]
        return _clean_line(" · ".join(pieces), MAX_ARGS_SUMMARY_CHARS)

    for key in ("query", "q", "path", "title", "name", "topic", "target", "url"):
        val = args.get(key)
        if val:
            return _clean_line(f"{key}: {val}", MAX_ARGS_SUMMARY_CHARS)
    return ""


def _summarize_error(tool_name: str, raw_out: Any, error_code: str | None) -> str:
    code = str(error_code or "").upper()
    if code == "TOOL_TIMEOUT" or code == "TIMEOUT":
        return "请求超时已跳过 · 已基于已有证据继续分析"
    if code in ("DEVICE_OFFLINE", "DEVICE_REQUIRED"):
        return "本机守护进程未连接 · 无法直接读取本地源码"
    if code == "SOURCE_DISCLOSURE_NOT_AUTHORIZED":
        return "目标目录尚未授权 · 请先授权后再查证源码"
    if code in ("INVALID_TOOL_ARGUMENTS", "INVALID_VISUAL_SCHEMA"):
        return "参数格式待修正 · 正在自动重试"
    if code in ("WEB_SEARCH_CAP_REACHED", "WEB_SEARCH_RATE_LIMITED", "TOOL_BUDGET_EXHAUSTED"):
        return "已达单轮调用上限 · 基于已获取证据继续作答"
    if isinstance(raw_out, Mapping):
        msg = raw_out.get("message") or raw_out.get("reason") or raw_out.get("error")
        if isinstance(msg, str) and msg.strip():
            return _clean_line(msg, MAX_RESULT_SUMMARY_CHARS)
    return _clean_line(f"{tool_display_titles(tool_name)[0]}未能返回结果，已跳过并继续分析", MAX_RESULT_SUMMARY_CHARS)


def summarize_tool_result(
    tool_name: str,
    raw_out: Any,
    *,
    status: str,
    error_code: str | None = None,
) -> str:
    """Produce a redacted 1-2 line user-facing summary of tool execution results."""
    st = str(status or "ok").lower()
    if st in ("error", "failed", "rejected") or error_code:
        return _summarize_error(tool_name, raw_out, error_code)
    if st == "pending_approval":
        return "已生成待确认变更卡片，等待你在页面中批准执行"
    if st == "rendered":
        return "已生成可视化教学卡片并嵌入正文"
    if st == "duplicate_skipped":
        return "复用本轮已有查证结果，避免重复调用"

    if not isinstance(raw_out, Mapping):
        return _clean_line(raw_out, MAX_RESULT_SUMMARY_CHARS)

    # Check common collection keys for hit counts & top snippets
    for list_key, unit in (
        ("hits", "段"),
        ("results", "条"),
        ("items", "条"),
        ("matches", "处匹配"),
        ("slices", "段代码"),
        ("skeletons", "个文件骨架"),
        ("files", "个文件"),
        ("entries", "项"),
        ("documents", "篇文档"),
    ):
        coll = raw_out.get(list_key)
        if isinstance(coll, list):
            total = raw_out.get("total") if isinstance(raw_out.get("total"), int) else len(coll)
            if total == 0:
                return "未命中相关记录，将改用已有上下文或其他工具继续查证"
            sample_parts: list[str] = []
            for item in coll[:2]:
                if isinstance(item, Mapping):
                    label = (
                        item.get("title")
                        or item.get("doc_title")
                        or item.get("source_title")
                        or item.get("path")
                        or item.get("name")
                        or item.get("label")
                    )
                    snip = item.get("snippet") or item.get("summary") or item.get("excerpt") or item.get("text")
                    if label and snip:
                        sample_parts.append(f"《{_clean_line(label, 34)}》{_clean_line(snip, 64)}")
                    elif label:
                        sample_parts.append(_clean_line(label, 52))
                    elif snip:
                        sample_parts.append(_clean_line(snip, 80))
                elif isinstance(item, str) and item.strip():
                    sample_parts.append(_clean_line(item, 48))
            detail = "；".join(p for p in sample_parts if p)
            prefix = f"命中 {total} {unit}"
            return _clean_line(f"{prefix} · {detail}" if detail else prefix, MAX_RESULT_SUMMARY_CHARS)

    for text_key in ("summary", "excerpt", "answer", "message", "content", "stdout"):
        val = raw_out.get(text_key)
        if isinstance(val, str) and val.strip():
            return _clean_line(val, MAX_RESULT_SUMMARY_CHARS)

    return "已完成查证并纳入本轮推导"


def _sanitize_thought_text(text: str) -> str:
    """Scrub secrets and internal opaque IDs from both live streaming and completed thoughts."""
    cleaned = scrub_chat_secrets(str(text or "")).scrubbed_text
    return _INTERNAL_ID_RE.sub("", cleaned)


class ProcessTimelineCollector:
    """Turn-scoped ordered collector for interleaved thoughts and tool steps."""

    def __init__(self) -> None:
        self._started_at = time.monotonic()
        self._items: list[dict[str, Any]] = []
        self._by_id: dict[str, dict[str, Any]] = {}
        self._thought_started: dict[str, float] = {}
        self._total_thinking_ms = 0.0

    def append_thought_delta(self, round_no: int, delta: str) -> None:
        if not delta:
            return
        item_id = f"thought:r{round_no}"
        entry = self._by_id.get(item_id)
        now = time.monotonic()
        if entry is None:
            if len(self._items) >= MAX_TIMELINE_ITEMS:
                return
            entry = {
                "id": item_id,
                "kind": "thought",
                "round": int(round_no),
                "status": "streaming",
                "text": "",
                "elapsed_ms": 0,
            }
            self._by_id[item_id] = entry
            self._items.append(entry)
            self._thought_started[item_id] = now
        cur = str(entry.get("text") or "")
        if len(cur) < MAX_THOUGHT_ITEM_CHARS:
            remaining = MAX_THOUGHT_ITEM_CHARS - len(cur)
            entry["text"] = cur + delta[:remaining]
        entry["elapsed_ms"] = max(0, int((now - self._thought_started.get(item_id, now)) * 1000))

    def finish_thought(self, round_no: int) -> None:
        item_id = f"thought:r{round_no}"
        entry = self._by_id.get(item_id)
        if entry is None:
            return
        now = time.monotonic()
        if entry.get("status") == "streaming":
            elapsed = max(0, int((now - self._thought_started.get(item_id, now)) * 1000))
            entry["elapsed_ms"] = elapsed
            self._total_thinking_ms += elapsed
            entry["status"] = "done"
        cleaned = _sanitize_thought_text(str(entry.get("text") or "")).strip()
        if not cleaned:
            self._items = [it for it in self._items if it.get("id") != item_id]
            self._by_id.pop(item_id, None)
        else:
            entry["text"] = cleaned

    def record_narration(self, round_no: int, text: str) -> None:
        """Preserve non-empty pre-tool narration so intermediate reasoning is not lost."""
        cleaned = _clean_line(text, 420)
        if not cleaned:
            return
        item_id = f"narration:r{round_no}"
        if item_id in self._by_id or len(self._items) >= MAX_TIMELINE_ITEMS:
            return
        entry = {
            "id": item_id,
            "kind": "thought",
            "round": int(round_no),
            "status": "done",
            "text": cleaned,
            "elapsed_ms": 0,
        }
        self._by_id[item_id] = entry
        self._items.append(entry)

    def record_progress_note(self, round_no: int, text: str, *, key: str | None = None) -> dict[str, Any] | None:
        """Append or update a scrubbed subagent/edge progress note without duplicating consecutive notes."""
        cleaned = _clean_line(text, 320)
        if not cleaned:
            return None
        item_id = f"subprog:{key}" if key else f"subprog:{round_no}:{len(self._items)}"
        if item_id in self._by_id:
            if self._by_id[item_id].get("text") == cleaned:
                return None
            self._by_id[item_id]["text"] = cleaned
            return self._by_id[item_id]
        if len(self._items) >= MAX_TIMELINE_ITEMS:
            return None
        if self._items and self._items[-1].get("kind") == "thought" and self._items[-1].get("text") == cleaned:
            return None
        entry = {"id": item_id, "kind": "thought", "round": int(round_no), "status": "done", "text": cleaned, "elapsed_ms": 0}
        self._by_id[item_id] = entry
        self._items.append(entry)
        return entry

    def start_tool(self, round_no: int, tc_id: str, tool_name: str, raw_args: Any) -> dict[str, Any]:
        item_id = f"tool:{tc_id or f'{round_no}:{len(self._items)}'}"
        zh_title, en_title = tool_display_titles(tool_name)
        entry = {
            "id": item_id,
            "kind": "tool",
            "round": int(round_no),
            "tool": str(tool_name),
            "title_zh": zh_title,
            "title_en": en_title,
            "args_summary": summarize_tool_args(tool_name, raw_args),
            "status": "running",
            "elapsed_ms": None,
            "result_summary": "",
            "error_code": None,
        }
        if item_id in self._by_id:
            self._by_id[item_id].update(entry)
            return self._by_id[item_id]
        if len(self._items) < MAX_TIMELINE_ITEMS:
            self._by_id[item_id] = entry
            self._items.append(entry)
        return entry

    def finish_tool(self, step_rec: Any, *, result_summary: str | None = None) -> dict[str, Any]:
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
            _clean_line(result_summary, MAX_RESULT_SUMMARY_CHARS)
            if result_summary
            else _clean_line(getattr(step_rec, "result_preview", ""), MAX_RESULT_SUMMARY_CHARS)
        )
        if not summary:
            summary = summarize_tool_result(tool_name, None, status=raw_status, error_code=error_code)

        item_id = f"tool:{tc_id}" if tc_id else ""
        entry = self._by_id.get(item_id) if item_id else None
        if entry is None:
            entry = self.start_tool(round_no, tc_id, tool_name, getattr(step_rec, "arguments_preview", ""))
        entry["status"] = norm_status
        entry["elapsed_ms"] = elapsed_ms
        entry["result_summary"] = summary
        entry["error_code"] = str(error_code) if error_code else None
        return entry

    def accumulated_reasoning(self) -> str | None:
        parts: list[str] = []
        for it in self._items:
            if it.get("kind") != "thought":
                continue
            cleaned = _sanitize_thought_text(str(it.get("text") or "")).strip()
            if cleaned:
                parts.append(cleaned)
        return "\n\n".join(parts) if parts else None

    def tool_steps_compat(self) -> list[dict[str, Any]]:
        """Legacy-compatible compact tool_steps list with both `elapsed_ms` and `duration_ms`."""
        out: list[dict[str, Any]] = []
        for it in self._items:
            if it.get("kind") != "tool":
                continue
            ms = it.get("elapsed_ms")
            out.append({
                "tool": it["tool"],
                "status": it["status"],
                "round": it["round"],
                "elapsed_ms": ms,
                "duration_ms": ms,
                "args_summary": it.get("args_summary") or "",
                "result_summary": it.get("result_summary") or "",
            })
        return out

    def snapshot(self, *, max_bytes: int = MAX_TIMELINE_BYTES) -> list[dict[str, Any]]:
        """Return a shallow-copied, secret-scrubbed, UTF-8 byte-bounded timeline list safe for SSE & DB."""
        items: list[dict[str, Any]] = []
        for it in self._items:
            copied = dict(it)
            if copied.get("kind") == "thought":
                cleaned = _sanitize_thought_text(str(copied.get("text") or "")).strip()
                if not cleaned:
                    continue
                copied["text"] = cleaned
            items.append(copied)
        if not items:
            return []
        encoded_size = len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))
        if encoded_size <= max_bytes:
            return items
        # First trim long thought texts proportionally while keeping all tool steps intact.
        for cap in (1200, 500, 220):
            for it in items:
                if it.get("kind") == "thought" and isinstance(it.get("text"), str) and len(it["text"]) > cap:
                    it["text"] = it["text"][:cap].rstrip() + "…"
            if len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) <= max_bytes:
                return items
        while len(items) > 4 and len(json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")) > max_bytes:
            items.pop(0)
        return items

    def summary_meta(self) -> dict[str, Any]:
        tool_items = [it for it in self._items if it.get("kind") == "tool"]
        thought_items = [it for it in self._items if it.get("kind") == "thought"]
        thinking_ms = int(sum(int(it.get("elapsed_ms") or 0) for it in thought_items))
        total_ms = max(thinking_ms, int((time.monotonic() - self._started_at) * 1000))
        return {
            "total_ms": total_ms,
            "thinking_ms": thinking_ms,
            "tool_count": len(tool_items),
            "error_count": sum(1 for it in tool_items if it.get("status") == "error"),
            "has_thought": bool(thought_items),
        }


__all__ = [
    "MAX_TIMELINE_BYTES", "ProcessTimelineCollector", "TOOL_DISPLAY_META",
    "emit_timeline_progress", "get_active_timeline_progress_hook",
    "summarize_tool_args", "summarize_tool_result", "tool_display_titles", "use_timeline_progress_hook",
]
