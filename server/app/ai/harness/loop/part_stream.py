"""Redacted Plan C message-part helpers: thought titles, input fields, observation previews & drill-down."""
from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from app.ai.harness.loop.plan_state import build_plan_part
from app.ai.harness.loop.stream_scrubber import safe_stream_prefix, sanitize_user_text
from app.ai.harness.loop.visual_parts import map_text_part_spans

MAX_PARTS_STORAGE_BYTES = 32_768
MAX_LIVE_PARTS_SNAPSHOT_BYTES = 262_144
MAX_TIMELINE_BYTES = 24_576
MAX_TIMELINE_ITEMS = 48
MAX_THOUGHT_ITEM_CHARS = 65_536
THOUGHT_OVERFLOW_SUFFIX = "\n\n…（思考较长，继续推理中）"
MAX_ARGS_SUMMARY_CHARS = 140
MAX_RESULT_SUMMARY_CHARS = 200
MAX_THOUGHT_TITLE_CHARS = 72
MAX_OBS_ITEMS = 5
MAX_OBS_ITEM_CHARS = 180
MAX_OBS_CODE_LINES = 12
MAX_OBS_CODE_CHARS = 640

TOOL_DISPLAY_META: dict[str, tuple[str, str]] = {
    "describe_capabilities": ("检查可用能力", "Inspect capabilities"),
    "get_settings": ("读取配置状态", "Read settings"),
    "propose_settings_patch": ("准备配置调整", "Prepare settings change"),
    "query_resources": ("检索个人资料", "Search resources"),
    "get_resource": ("读取资料详情", "Read resource"),
    "propose_resource_change": ("准备资料变更", "Prepare resource change"),
    "search_knowledge": ("检索知识库", "Search library"),
    "update_plan": ("更新执行计划", "Update execution plan"),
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
    "project": "项目档案", "projects": "项目档案", "exam": "测评记录", "exams": "测评记录",
    "question": "题库题目", "questions": "题库题目", "note": "学习笔记", "notes": "学习笔记",
    "memory": "长期记忆", "memories": "长期记忆", "plan": "备战计划", "jd": "目标 JD",
    "dossier": "项目底牌", "knowledge": "知识库文档",
}
_WORKFLOW_ZH: dict[str, str] = {
    "edge_code": "本机源码查证", "project_deep_dive": "项目深度拆解", "grill": "面试拷打",
    "mock": "模拟面试", "voice_mock": "语音模拟面", "exam": "测评组卷", "import": "面经整理", "ingest": "资料解析",
}
_WHITESPACE_RE = re.compile(r"\s+")
_MD_PREFIX_RE = re.compile(r"^[#>*\-\d.\s`]+")


def tool_display_titles(tool_name: str) -> tuple[str, str]:
    name = str(tool_name or "").strip()
    if name in TOOL_DISPLAY_META:
        return TOOL_DISPLAY_META[name]
    return ("生成教学视觉卡", "Render teaching visual") if name.startswith("render_") else ("调用辅助工具", "Invoke tool")


def clean_line(text: Any, max_chars: int) -> str:
    raw = str(text or "").strip()
    if not raw:
        return ""
    compact = _WHITESPACE_RE.sub(" ", sanitize_user_text(raw)).strip(" ·,;:-")
    return compact if len(compact) <= max_chars else compact[: max(1, max_chars - 1)].rstrip() + "…"


_INTERNAL_EN_THOUGHT_RE = (
    (re.compile(r"\b(?:fix|repair|adjust|correct)\b.*\b(?:diagram|visual|schema|spec|nodes?|edges?|chart)\b", re.I), "修正图解参数"),
    (re.compile(r"\b(?:render_visual|invalid_visual_spec|validation error|schema error|extra_forbidden)\b", re.I), "校验并调整图解结构"),
    (re.compile(r"\b(?:the tool|tool returned|tool call|previous call|retry|let me (?:fix|retry|re-call|check the schema))\b", re.I), "调整工具调用策略"),
)


def extract_thought_title(text: str, *, max_chars: int = MAX_THOUGHT_TITLE_CHARS) -> str:
    # Slice leading prefix so streaming thoughts never re-scan 64KB on every delta.
    cleaned = sanitize_user_text(str(text or "")[:512]).strip()
    if not cleaned:
        return ""
    first_line = next(
        (cand for line in cleaned.splitlines() if (cand := _MD_PREFIX_RE.sub("", line.strip()).replace("**", "").strip())),
        "",
    )
    if not first_line:
        return ""
    if not any("\u4e00" <= ch <= "\u9fff" for ch in first_line):
        for pat, zh_label in _INTERNAL_EN_THOUGHT_RE:
            if pat.search(first_line):
                return zh_label
    for sep in ("。", "；", "！", "？", ". ", "; ", "\n"):
        idx = first_line.find(sep)
        if 8 <= idx <= max_chars:
            first_line = first_line[:idx].strip()
            break
    return clean_line(first_line, max_chars)


def parse_args_mapping(raw_args: Any) -> dict[str, Any]:
    if isinstance(raw_args, Mapping):
        return dict(raw_args)
    if isinstance(raw_args, str) and raw_args.strip().startswith("{"):
        try:
            parsed = json.loads(raw_args.strip())
            if isinstance(parsed, dict):
                return parsed
        except Exception:
            return {}
    return {}


def _format_path_with_lines(path: Any, start_line: Any = None, end_line: Any = None) -> str:
    p = clean_line(path, 96)
    if not p:
        return ""
    if isinstance(start_line, int) and start_line > 0:
        return f"{p}:{start_line}-{end_line}" if (isinstance(end_line, int) and end_line >= start_line) else f"{p}:{start_line}"
    return p


def summarize_tool_args(tool_name: str, raw_args: Any) -> str:
    args = parse_args_mapping(raw_args)
    if not args:
        return ""
    if tool_name in ("search_knowledge", "web_search", "search_bank"):
        q = args.get("query") or args.get("q") or args.get("keywords")
        return clean_line(f"query: {q}" if q else "", MAX_ARGS_SUMMARY_CHARS)
    if tool_name == "code_read_slices":
        slices = args.get("slices")
        if isinstance(slices, list) and slices:
            parts = [seg for s in slices[:2] if isinstance(s, Mapping) and (seg := _format_path_with_lines(s.get("path"), s.get("start_line"), s.get("end_line")))]
            if parts:
                return clean_line(", ".join(parts) + (f" 等 {len(slices)} 处" if len(slices) > 2 else ""), MAX_ARGS_SUMMARY_CHARS)
        return clean_line(_format_path_with_lines(args.get("path"), args.get("start_line"), args.get("end_line")), MAX_ARGS_SUMMARY_CHARS)
    if tool_name in ("code_read_skeletons", "code_list_tree"):
        paths = args.get("paths")
        if isinstance(paths, list) and paths:
            head = ", ".join(clean_line(p, 56) for p in paths[:2] if p)
            return clean_line(head + (f" 等 {len(paths)} 个文件" if len(paths) > 2 else ""), MAX_ARGS_SUMMARY_CHARS)
        return clean_line(args.get("path") or args.get("subdir") or args.get("prefix") or args.get("repo") or "/", MAX_ARGS_SUMMARY_CHARS)
    if tool_name == "code_search_text":
        pat, sub = args.get("pattern") or args.get("query") or args.get("q"), args.get("path") or args.get("glob")
        return clean_line(f"{pat} ({sub})" if (pat and sub) else (f"pattern: {pat}" if pat else ""), MAX_ARGS_SUMMARY_CHARS)
    if tool_name in ("query_resources", "get_resource"):
        kind = str(args.get("kind") or args.get("resource_type") or "").strip().lower()
        kind_lbl = _RESOURCE_KIND_ZH.get(kind, kind)
        q = args.get("query") or args.get("q") or args.get("title") or args.get("name")
        return clean_line(f"{kind_lbl} · {q}" if (kind_lbl and q) else (kind_lbl or q or ""), MAX_ARGS_SUMMARY_CHARS)
    if tool_name == "run_workflow":
        wf, act = str(args.get("workflow") or "").strip(), str(args.get("action") or "").strip()
        params = args.get("params") if isinstance(args.get("params"), Mapping) else {}
        q = params.get("question") or params.get("repo") or params.get("topic") or ""
        return clean_line(" · ".join(p for p in (_WORKFLOW_ZH.get(wf, wf), act if act and act != wf else "", str(q)) if p), MAX_ARGS_SUMMARY_CHARS)
    if tool_name == "load_skill":
        return clean_line(args.get("name") or args.get("skill") or "", MAX_ARGS_SUMMARY_CHARS)
    if tool_name == "run_readonly_command":
        return clean_line(args.get("command") or args.get("cmd"), MAX_ARGS_SUMMARY_CHARS)
    if tool_name.startswith("render_"):
        spec = args.get("spec") if isinstance(args.get("spec"), Mapping) else {}
        return clean_line(" · ".join(str(p) for p in (args.get("kind") or args.get("type"), args.get("title") or spec.get("title")) if p), MAX_ARGS_SUMMARY_CHARS)
    for key in ("query", "q", "path", "title", "name", "topic", "target", "url"):
        if args.get(key):
            return clean_line(f"{key}: {args[key]}", MAX_ARGS_SUMMARY_CHARS)
    return ""


def extract_input_fields(tool_name: str, raw_args: Any) -> list[dict[str, str]]:
    args = parse_args_mapping(raw_args)
    if not args:
        return []
    fields: list[dict[str, str]] = []

    def _add(k: str, v: Any, max_len: int = 96) -> None:
        if len(fields) < 4 and v not in (None, "", [], {}) and (txt := clean_line(v, max_len)):
            fields.append({"k": k, "v": txt})

    if tool_name == "code_read_slices" and isinstance(args.get("slices"), list):
        segs = [_format_path_with_lines(s.get("path"), s.get("start_line"), s.get("end_line")) for s in args["slices"][:3] if isinstance(s, Mapping)]
        _add("slices", ", ".join(s for s in segs if s), 120)
        _add("repo", args.get("repo"))
        return fields
    if tool_name in ("query_resources", "get_resource"):
        kind = str(args.get("kind") or args.get("resource_type") or "").strip().lower()
        if kind:
            _add("kind", _RESOURCE_KIND_ZH.get(kind, kind))
        for k in ("query", "q", "title", "name"):
            if args.get(k):
                _add("query", args[k])
                break
        return fields
    for key in ("workflow", "action", "question", "query", "q", "pattern", "command", "cmd", "path", "repo", "glob", "name", "skill", "title", "topic", "url"):
        val = args.get(key)
        if val is not None and not isinstance(val, (list, dict)):
            _add(key, _WORKFLOW_ZH.get(val, val) if (key == "workflow" and isinstance(val, str)) else val)
    if not fields and (summary := summarize_tool_args(tool_name, args)):
        _add("args", summary, 120)
    return fields


def _error_summary_and_hint(tool_name: str, raw_out: Any, error_code: str | None) -> tuple[str, str | None]:
    code = str(error_code or "").upper()
    presets: dict[str, tuple[str, str | None]] = {
        "TOOL_TIMEOUT": ("请求超时已跳过 · 已基于已有证据继续分析", "可缩小检索范围或行区间后重试。"),
        "TIMEOUT": ("请求超时已跳过 · 已基于已有证据继续分析", "可缩小检索范围或行区间后重试。"),
        "DEVICE_OFFLINE": ("本机守护进程未连接 · 无法直接读取本地源码", "请在本机运行 interviewbuddy daemon start，或前往设置页配对设备。"),
        "DEVICE_REQUIRED": ("本机守护进程未连接 · 无法直接读取本地源码", "请在本机运行 interviewbuddy daemon start，或前往设置页配对设备。"),
        "SOURCE_DISCLOSURE_NOT_AUTHORIZED": ("目标目录尚未授权 · 请先授权后再查证源码", "在设备授权策略中添加该目录后即可读取。"),
        "INVALID_TOOL_ARGUMENTS": ("参数格式待修正 · 正在自动重试", None),
        "INVALID_VISUAL_SCHEMA": ("参数格式待修正 · 正在自动重试", None),
        "WEB_SEARCH_CAP_REACHED": ("已达单轮调用上限 · 基于已获取证据继续作答", None),
        "WEB_SEARCH_RATE_LIMITED": ("已达单轮调用上限 · 基于已获取证据继续作答", None),
        "WEB_SEARCH_DISABLED_BY_USER": ("已按设置关闭联网搜索 · 基于本地资料作答", "可在「设置 → 指令与技能」随时重新开启。"),
        "TOOL_BUDGET_EXHAUSTED": ("已达单轮调用上限 · 基于已获取证据继续作答", None),
    }
    if code in presets:
        return presets[code]
    hint = clean_line(raw_out.get("recovery_hint"), 180) if isinstance(raw_out, Mapping) and isinstance(raw_out.get("recovery_hint"), str) else None
    if isinstance(raw_out, Mapping):
        for k in ("message", "reason", "error"):
            if isinstance(raw_out.get(k), str) and raw_out[k].strip():
                return (clean_line(raw_out[k], MAX_RESULT_SUMMARY_CHARS), hint)
    return (clean_line(f"{tool_display_titles(tool_name)[0]}未能返回结果，已跳过并继续分析", MAX_RESULT_SUMMARY_CHARS), hint)


def _format_collection_items(coll: Sequence[Any], *, max_title: int = 44, max_snip: int = 110) -> list[str]:
    out: list[str] = []
    for item in coll:
        if isinstance(item, Mapping):
            label = (
                item.get("title") or item.get("doc_title") or item.get("source_title")
                or _format_path_with_lines(item.get("path"), item.get("start_line") or item.get("line"), item.get("end_line"))
                or item.get("name") or item.get("label")
            )
            snip = item.get("snippet") or item.get("summary") or item.get("excerpt") or item.get("text") or item.get("line_text")
            if label and snip:
                out.append(f"《{clean_line(label, max_title)}》{clean_line(snip, max_snip)}")
            elif label:
                out.append(clean_line(label, max_title + 20))
            elif snip:
                out.append(clean_line(snip, max_snip + 20))
        elif isinstance(item, str) and item.strip():
            out.append(clean_line(item, max_snip))
    return [x for x in out if x]


def summarize_tool_result(tool_name: str, raw_out: Any, *, status: str, error_code: str | None = None) -> str:
    st = str(status or "ok").lower()
    if st in ("error", "failed", "rejected") or error_code:
        return _error_summary_and_hint(tool_name, raw_out, error_code)[0]
    static = {
        "pending_approval": "已生成待确认变更卡片，等待你在页面中批准执行",
        "rendered": "已生成可视化教学卡片并嵌入正文",
        "duplicate_skipped": "复用本轮已有查证结果，避免重复调用",
    }
    if st in static:
        return static[st]
    if not isinstance(raw_out, Mapping):
        return clean_line(raw_out, MAX_RESULT_SUMMARY_CHARS)
    for list_key, unit in (("hits", "段"), ("results", "条"), ("items", "条"), ("matches", "处匹配"), ("slices", "段代码"), ("skeletons", "个文件骨架"), ("files", "个文件"), ("entries", "项"), ("documents", "篇文档")):
        coll = raw_out.get(list_key)
        if isinstance(coll, list):
            total = raw_out.get("total") if isinstance(raw_out.get("total"), int) else len(coll)
            if total == 0:
                return "未命中相关记录，将改用已有上下文或其他工具继续查证"
            detail = "；".join(_format_collection_items(coll[:2], max_title=34, max_snip=64))
            return clean_line(f"命中 {total} {unit} · {detail}" if detail else f"命中 {total} {unit}", MAX_RESULT_SUMMARY_CHARS)
    for text_key in ("summary", "excerpt", "answer", "message", "content", "stdout"):
        if isinstance(raw_out.get(text_key), str) and raw_out[text_key].strip():
            return clean_line(raw_out[text_key], MAX_RESULT_SUMMARY_CHARS)
    return "已完成查证并纳入本轮推导"


def _extract_code_excerpt(raw_out: Mapping[str, Any], *, max_lines: int = MAX_OBS_CODE_LINES, max_chars: int = MAX_OBS_CODE_CHARS) -> str | None:
    chunks: list[str] = []
    if isinstance(raw_out.get("slices"), list):
        for s in raw_out["slices"][:2]:
            if isinstance(s, Mapping) and isinstance(s.get("content") or s.get("code") or s.get("text"), str):
                hdr = _format_path_with_lines(s.get("path"), s.get("start_line"), s.get("end_line"))
                body = sanitize_user_text(s.get("content") or s.get("code") or s.get("text"))
                chunks.append(f"// {hdr}\n{body}" if hdr else body)
    if not chunks:
        for k in ("stdout", "code", "excerpt", "content"):
            val = raw_out.get(k)
            if isinstance(val, str) and "\n" in val.strip():
                chunks.append(sanitize_user_text(val))
                break
    if not chunks:
        return None
    lines = "\n".join(chunks).strip().splitlines()
    clipped = "\n".join(lines[:max_lines])
    if len(clipped) > max_chars:
        return clipped[: max_chars - 1].rstrip() + "…"
    return (clipped.rstrip() + "\n…") if len(lines) > max_lines else (clipped or None)


def build_observation_preview(
    tool_name: str,
    raw_out: Any,
    *,
    status: str,
    error_code: str | None = None,
    total_bytes: int | None = None,
) -> dict[str, Any]:
    st = str(status or "ok").lower()
    is_err = st in ("error", "failed", "rejected") or bool(error_code)
    items: list[str] = []
    code_excerpt, recovery_hint = None, None
    if is_err:
        msg, recovery_hint = _error_summary_and_hint(tool_name, raw_out, error_code)
        if msg:
            items.append(msg)
    elif isinstance(raw_out, Mapping):
        for list_key in ("hits", "results", "items", "matches", "slices", "skeletons", "files", "entries", "documents"):
            if isinstance(raw_out.get(list_key), list) and raw_out[list_key]:
                items = _format_collection_items(raw_out[list_key][:MAX_OBS_ITEMS], max_title=44, max_snip=120)
                break
        code_excerpt = _extract_code_excerpt(raw_out)
        if not items and not code_excerpt:
            for k in ("summary", "answer", "message", "excerpt", "content", "stdout"):
                if isinstance(raw_out.get(k), str) and raw_out[k].strip():
                    items.append(clean_line(raw_out[k], MAX_OBS_ITEM_CHARS))
                    break
    elif isinstance(raw_out, str) and raw_out.strip():
        items.append(clean_line(raw_out, MAX_OBS_ITEM_CHARS))
    est_bytes = int(total_bytes) if isinstance(total_bytes, int) and total_bytes >= 0 else 0
    if est_bytes == 0 and raw_out is not None:
        try:
            est_bytes = len(json.dumps(raw_out, ensure_ascii=False).encode("utf-8"))
        except Exception:
            est_bytes = len(str(raw_out).encode("utf-8"))
    preview: dict[str, Any] = {"items": items[:MAX_OBS_ITEMS], "total_bytes": est_bytes, "has_full_output": est_bytes > 240}
    if code_excerpt:
        preview["code_excerpt"] = code_excerpt
    if recovery_hint:
        preview["recovery_hint"] = recovery_hint
    return preview


def build_tool_output_detail(observation: Mapping[str, Any], *, is_developer: bool) -> dict[str, Any]:
    tool_name = str(observation.get("tool_name") or "tool")
    status = str(observation.get("status") or "ok")
    error_code = str(observation["error_code"]) if observation.get("error_code") else None
    raw_content = observation.get("content")
    parsed: Any = raw_content
    if isinstance(raw_content, str) and raw_content.strip()[:1] in ("{", "["):
        try:
            parsed = json.loads(raw_content.strip())
        except Exception:
            parsed = raw_content
    raw_bytes = len((raw_content if isinstance(raw_content, str) else json.dumps(raw_content, ensure_ascii=False)).encode("utf-8")) if raw_content is not None else 0
    preview = build_observation_preview(tool_name, parsed, status=status, error_code=error_code, total_bytes=raw_bytes)
    text_excerpt = ""
    if isinstance(parsed, Mapping):
        text_excerpt = _extract_code_excerpt(parsed, max_lines=80, max_chars=4_800) or ""
        if not text_excerpt:
            for k in ("summary", "answer", "message", "stdout", "content", "excerpt"):
                if isinstance(parsed.get(k), str) and parsed[k].strip():
                    text_excerpt = sanitize_user_text(parsed[k])[:4_800]
                    break
    elif isinstance(parsed, str):
        text_excerpt = sanitize_user_text(parsed)[:4_800]
    zh_title, en_title = tool_display_titles(tool_name)
    out: dict[str, Any] = {
        "tool_call_id": str(observation.get("tool_call_id") or ""), "tool": tool_name,
        "title_zh": zh_title, "title_en": en_title,
        "status": "error" if status in ("error", "failed", "rejected") else status,
        "elapsed_ms": observation.get("elapsed_ms"), "truncated": bool(observation.get("truncated")),
        "summary": summarize_tool_result(tool_name, parsed, status=status, error_code=error_code),
        "items": preview.get("items") or [], "code_excerpt": preview.get("code_excerpt"),
        "text_excerpt": text_excerpt or None, "recovery_hint": preview.get("recovery_hint"), "total_bytes": raw_bytes,
    }
    if is_developer:
        out["error_code"] = error_code
        raw_str = raw_content if isinstance(raw_content, str) else json.dumps(parsed, ensure_ascii=False, indent=2)
        out["raw_json"] = sanitize_user_text(raw_str)[:16_000]
    return out


def build_storage_parts(
    items: Sequence[Mapping[str, Any]],
    *,
    final_content: str | None = None,
    max_bytes: int = MAX_PARTS_STORAGE_BYTES,
    thought_caps: tuple[int, ...] = (1400, 600, 260),
    dedup_visual_blocks: bool = True,
) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    text_indices: list[int] = []
    visual_ids: list[str] = []
    for raw in items:
        copied = dict(raw)
        kind = copied.get("kind")
        if kind == "thought":
            cleaned = sanitize_user_text(copied.get("text") or "").strip()
            if not cleaned:
                continue
            copied["text"] = cleaned
            copied["title"] = copied.get("title") or extract_thought_title(cleaned)
        elif kind == "text":
            cleaned = sanitize_user_text(copied.get("text") or "").strip()
            if not cleaned:
                continue
            copied["text"] = cleaned
            text_indices.append(len(out))
        elif kind == "visual":
            bid = str(copied.get("block_id") or "").strip()
            if not bid:
                continue
            if dedup_visual_blocks:
                copied.pop("block", None)
            visual_ids.append(bid)
        out.append(copied)
    if len(text_indices) == 1 and final_content:
        t_idx = text_indices[0]
        orig = out[t_idx]
        out[t_idx] = {"id": orig.get("id") or "text:final", "kind": "text", "round": orig.get("round", 0), "status": "done", "ref": "content"}
    elif text_indices and final_content:
        spans = map_text_part_spans(out, text_indices, final_content, valid_visual_ids=visual_ids)
        if spans is not None:
            for out_idx, start, end in spans:
                orig = out[out_idx]
                out[out_idx] = {"id": orig.get("id") or f"text:r{orig.get('round', 0)}", "kind": "text", "round": orig.get("round", 0), "status": "done", "ref": "content", "start": start, "end": end}
        else:
            out = [it for it in out if it.get("kind") != "text"]
            last_round = max((int(it.get("round") or 0) for it in out), default=0)
            out.append({"id": "text:final", "kind": "text", "round": last_round, "status": "done", "ref": "content"})
    elif not text_indices and final_content and final_content.strip():
        last_round = max((int(it.get("round") or 0) for it in out), default=0)
        out.append({"id": "text:final", "kind": "text", "round": last_round, "status": "done", "ref": "content"})
    if not out:
        return []

    def encoded(arr: list[dict[str, Any]]) -> int:
        return len(json.dumps(arr, ensure_ascii=False, separators=(",", ":")).encode("utf-8"))

    if encoded(out) <= max_bytes:
        return out
    for cap in thought_caps:
        for it in out:
            if it.get("kind") == "thought" and isinstance(it.get("text"), str) and len(it["text"]) > cap:
                it["text"] = it["text"][:cap].rstrip() + "…"
            if cap <= 600 and it.get("kind") == "tool" and isinstance(it.get("observation_preview"), dict):
                it["observation_preview"] = {k: v for k, v in it["observation_preview"].items() if k != "code_excerpt"}
        if encoded(out) <= max_bytes:
            return out
    while len(out) > 6 and encoded(out) > max_bytes:
        evict_idx = next((i for i, x in enumerate(out) if x.get("kind") not in ("text", "visual", "plan")), None)
        if evict_idx is None:
            break
        out.pop(evict_idx)
    return out


def attach_delta_sink(timeline: Any, *, ports: Any, message_id: int, attempt: int, model: str | None = None) -> bool:
    publish_delta = getattr(ports, "publish_live_delta", None)
    if not callable(publish_delta):
        return False

    def _build_latest_state() -> dict[str, Any]:
        return {
            "id": message_id, "status": "generating", "content": timeline.accumulated_text(),
            "model": model, "attempt": attempt, "error": None, "stage": getattr(timeline, "live_stage", "generating"),
            "parts": timeline.parts_snapshot(), "parts_meta": timeline.summary_meta(),
        }

    def _sink(event: dict[str, Any]) -> None:
        publish_delta(message_id, attempt, event, latest_state=_build_latest_state)

    timeline.set_event_sink(_sink)
    return True


def recovery_kind_for_error(error_code: Any) -> str | None:
    code = str(error_code or "").upper()
    if code in ("DEVICE_OFFLINE", "DEVICE_REQUIRED"):
        return "device_offline"
    if code == "SOURCE_DISCLOSURE_NOT_AUTHORIZED":
        return "authorize_folder"
    return None


def _sanitize_tool_mapping(raw: Mapping[str, Any], *, is_developer: bool) -> dict[str, Any]:
    item = dict(raw)
    rec = recovery_kind_for_error(item.get("error_code"))
    if rec:
        item["recovery_kind"] = rec
    if not is_developer:
        item.pop("error_code", None)
    return item


def sanitize_parts_for_audience(parts: Sequence[Mapping[str, Any]], *, is_developer: bool) -> list[dict[str, Any]]:
    return [
        _sanitize_tool_mapping(raw, is_developer=is_developer) if raw.get("kind") == "tool" else dict(raw)
        for raw in parts if isinstance(raw, Mapping)
    ]


def sanitize_stream_event_for_audience(event: Mapping[str, Any], *, is_developer: bool) -> dict[str, Any]:
    out = dict(event)
    if isinstance(out.get("parts"), list):
        out["parts"] = sanitize_parts_for_audience(out["parts"], is_developer=is_developer)
    if isinstance(out.get("process_timeline"), list):
        out["process_timeline"] = sanitize_parts_for_audience(out["process_timeline"], is_developer=is_developer)
    if isinstance(out.get("part"), Mapping) and out["part"].get("kind") == "tool":
        out["part"] = _sanitize_tool_mapping(out["part"], is_developer=is_developer)
    if isinstance(out.get("patch"), Mapping) and ("error_code" in out["patch"] or "recovery_kind" in out["patch"]):
        out["patch"] = _sanitize_tool_mapping(out["patch"], is_developer=is_developer)
    return out


def format_sse_frame(payload: Mapping[str, Any], *, is_developer: bool = False) -> str:
    safe = sanitize_stream_event_for_audience(payload, is_developer=is_developer)
    seq = safe.get("seq")
    prefix = f"id: {int(seq)}\n" if isinstance(seq, int) and seq > 0 else ""
    return f"{prefix}data: {json.dumps(safe, ensure_ascii=False)}\n\n"


__all__ = [
    "MAX_ARGS_SUMMARY_CHARS", "MAX_LIVE_PARTS_SNAPSHOT_BYTES", "MAX_PARTS_STORAGE_BYTES",
    "MAX_RESULT_SUMMARY_CHARS", "MAX_THOUGHT_ITEM_CHARS", "MAX_TIMELINE_BYTES", "MAX_TIMELINE_ITEMS",
    "THOUGHT_OVERFLOW_SUFFIX", "TOOL_DISPLAY_META",
    "attach_delta_sink", "build_observation_preview", "build_plan_part", "build_storage_parts", "build_tool_output_detail",
    "clean_line", "extract_input_fields", "extract_thought_title", "format_sse_frame", "parse_args_mapping",
    "recovery_kind_for_error", "safe_stream_prefix", "sanitize_parts_for_audience",
    "sanitize_stream_event_for_audience", "sanitize_user_text",
    "summarize_tool_args", "summarize_tool_result", "tool_display_titles",
]
