"""Real-LLM HTML Explorable Curriculum Author Engine (Slice 2) with fixed CSS shell & single self-repair gate."""
from __future__ import annotations

import asyncio
import json
import re
import time
from collections.abc import Awaitable, Callable
from pathlib import Path
from typing import Any, Literal

from codekit.curriculum_author_engine import (
    AuthorEngineTelemetry,
    AuthorLlmCallable,
    AuthorLlmReply,
)
from codekit.curriculum_html_shell import (
    assemble_explorable_html_from_spec,
    validate_explorable_lesson,
)
from codekit.curriculum_tools import (
    collect_repo_benchmarks,
    read_numbered_slice,
    sanitize_lesson_for_cloud_policy,
)
from codekit.fast_repo import build_zero_index_repo_map, fast_grep_repo

AuthorProgressCallback = Callable[[str, str, int, dict[str, Any]], Awaitable[None]]

_JSON_FENCE_RE = re.compile(r"```(?:json)?\s*([\s\S]*?)```", re.IGNORECASE)
_TOKEN_KEYWORDS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")
_VALID_CARD_KINDS = frozenset({"concept", "tradeoff", "code_mechanism", "failure_mode", "metric"})

HTML_EXPLORABLE_SYSTEM_PROMPT = """你是一位世界顶级的 AI 架构精讲作者，负责撰写「零源码主视图 + 真实可操作交互实验」的原生 HTML 讲义（Explorable Explanation，参考 Distill.pub / Bret Victor 风格）。

系统已经锁定了全局暖纸/深墨 Editorial Design System CSS 外壳与沙盒安全门禁。你只需输出**单个合法 JSON 对象**（不要输出整份 HTML，也不要写 `<style>`），字段规范如下：
{
  "title": "讲义标题（<= 120 字）",
  "brand_mark": "顶栏短标识（如 05A · KV-CACHE）",
  "kicker": "分类眉标（如 CONTEXT ENGINEERING · 零源码可探索精讲）",
  "lead": "2-3 句话讲清本讲解决什么工程难题、学完能答什么面试追问",
  "hero_metrics": [
    {"value": "核心数字/指标", "label": "指标说明（严禁编造未验证数据，无实测数据时标明机制结论）", "tone": "good|warn|bad|accent"}
  ],
  "sections": [
    {
      "id": "act-1",
      "nav_label": "01 底层直觉",
      "kicker": "ACT 01",
      "title": "章节主标题",
      "body_html": "仅含语义 HTML 片段（<p><h3><ul><table class='kv-table'><div class='stage'>...），禁止 <style><script><link><iframe><form> 与任何 on*= 内联事件属性"
    }
  ],
  "source_anchors": ["机制模块说明：相对路径/文件名（仅列路径与职责，绝不粘贴私有源码正文）"],
  "interactive_script": "单段自执行 ES5/ES6 脚本 `(function(){ ... })();`，使用 document.getElementById / addEventListener 驱动至少 2 个真实交互实验（点击切换、滑块实时计算、多步排障/状态推演）",
  "cards": [
    {
      "external_card_key": "稳定卡片键（英文下划线）",
      "question": "高含金量社招追问",
      "answer": "含机制、权衡与量化边界的参考答案",
      "knowledge_point": "知识点名称",
      "card_kind": "concept|tradeoff|code_mechanism|failure_mode|metric",
      "requires_dimensions": ["mechanism", "tradeoffs_or_cost"]
    }
  ]
}

可用锁定 CSS 类名：
- `.stage` / `.stage-head` / `.stage-title` / `.stage-sub`：交互实验卡片容器
- `.controls` / `.ctrl-btn` / `.ctrl-btn.primary` / `.ctrl-btn.active`：按钮组
- `.kpi-row` / `.kpi` / `.k-label` / `.k-val`（`.good`/`.warn`/`.bad`）：实时指标卡
- `.range-row`：滑块控制行（`<input type="range">`）
- `.token-strip` / `.token-blk`（`.hit`/`.miss`）：可点击块链
- `.funnel-layout` / `.funnel-steps` / `.funnel-btn` / `.funnel-detail` / `.detail-kv`：交互排障/对比切换板
- `.callout`（`.is-warn`/`.is-hit`/`.is-miss`）、`.grid-2` / `.card`、`.kv-table`
- `<button type="button" class="ask-chip" data-ask-prompt="向伴学教练追问的具体问题">问伴学教练</button>`

安全红线（违反任意一条将被静态门禁拒收）：
1. 绝不允许任何外链 URL（http://、https://、//）、<script src>、<link>、<iframe>、<form>、<img> 外链。
2. 绝不允许任何 HTML 内联事件属性（onclick=、oninput=、onchange= 等），全部在 `interactive_script` 中用 `addEventListener` 绑定。
3. `interactive_script` 绝不允许调用 `fetch`、`XMLHttpRequest`、`WebSocket`、`document.cookie`、`window.top`、`window.parent`、`postMessage`、`eval`、`new Function`、`location.`、`sessionStorage`、`indexedDB`。
4. 至少 3 个 `sections`（id 如 `act-1`、`act-2`、`act-3`）、至少 2 个真实可操作交互实验、至少 3 张 `cards`。
5. 若无源码或无实测压测数据，严禁虚构文件行号或假压测数字。"""


def _extract_json_obj(raw: str) -> dict[str, Any] | None:
    text = (raw or "").strip()
    if not text:
        return None
    candidates = [text]
    for match in _JSON_FENCE_RE.finditer(text):
        inner = match.group(1).strip()
        if inner:
            candidates.insert(0, inner)
    for cand in candidates:
        try:
            obj = json.loads(cand)
            if isinstance(obj, dict):
                return obj
        except ValueError:
            pass
        lo, hi = cand.find("{"), cand.rfind("}")
        if lo != -1 and hi > lo:
            try:
                obj = json.loads(cand[lo : hi + 1])
                if isinstance(obj, dict):
                    return obj
            except ValueError:
                pass
    return None


def _normalize_cards(raw_cards: Any, external_key: str) -> list[dict[str, Any]]:
    out: list[dict[str, Any]] = []
    if not isinstance(raw_cards, list):
        return out
    slug = re.sub(r"[^a-z0-9_]+", "_", (external_key or "lesson").lower()).strip("_")[:48] or "lesson"
    seen_keys: set[str] = set()
    for idx, item in enumerate(raw_cards[:20], start=1):
        if not isinstance(item, dict):
            continue
        q = str(item.get("question") or "").strip()[:3000]
        a = str(item.get("answer") or "").strip()[:8000]
        kp = str(item.get("knowledge_point") or "").strip()[:180]
        if not (q and a and kp):
            continue
        ck = str(item.get("card_kind") or "concept").strip().lower()
        if ck not in _VALID_CARD_KINDS:
            ck = "concept"
        raw_key = str(item.get("external_card_key") or f"{slug}_c{idx}").strip()[:120]
        if raw_key in seen_keys:
            raw_key = f"{slug}_c{idx}"
        seen_keys.add(raw_key)
        dims = [str(d).strip()[:40] for d in (item.get("requires_dimensions") or []) if isinstance(d, str) and d.strip()][:8]
        out.append({
            "external_card_key": raw_key,
            "question": q,
            "answer": a,
            "knowledge_point": kp,
            "card_kind": ck,
            "requires_dimensions": dims,
        })
    return out


async def _emit(cb: AuthorProgressCallback | None, stage: str, msg: str, pct: int, extra: dict[str, Any] | None = None) -> None:
    if cb is not None:
        await cb(stage, msg, pct, extra or {})


def _collect_evidence(
    *,
    topic: str,
    external_key: str,
    source_repo: str | None,
    repo_root: Path | None,
    focus_paths: list[str] | None,
    library_chunks: list[dict[str, Any]] | None,
) -> dict[str, Any]:
    if repo_root is None:
        return {
            "repo_root_name": source_repo or "",
            "code_slices": [],
            "benchmarks": [],
            "library_chunks": (library_chunks or [])[:16],
        }
    repo_map = build_zero_index_repo_map(repo_root, max_depth=3, limit=120)
    selected = [p.strip().replace("\\", "/") for p in (focus_paths or []) if p and p.strip()]
    terms = [w for w in _TOKEN_KEYWORDS_RE.findall(f"{topic} {external_key}") if len(w) >= 3][:4]
    for term in terms:
        if len(selected) >= 8:
            break
        res = fast_grep_repo(repo_root, term, limit=10)
        for m in res.get("matches") or []:
            p = str(m.get("path") or "").strip().replace("\\", "/")
            if p and p not in selected:
                selected.append(p)
            if len(selected) >= 8:
                break
    slices: list[dict[str, Any]] = []
    for rel in selected[:8]:
        sl = read_numbered_slice(repo_root, rel, start_line=1, max_lines=140)
        if sl is not None:
            slices.append(sl)
    benchmarks = collect_repo_benchmarks(repo_root, [], topic)
    return {
        "repo_root_name": source_repo or repo_root.name,
        "repo_map_excerpt": repo_map[:4000] if isinstance(repo_map, str) else repo_map,
        "code_slices": slices,
        "benchmarks": benchmarks,
        "library_chunks": (library_chunks or [])[:10],
    }


def build_html_task_pack_markdown(task: dict[str, Any]) -> str:
    """Export a copyable Task Pack for external agents / chats authoring an `html_explorable` lesson."""
    mode = str(task.get("mode") or "create")
    payload = {
        "task_id": task.get("task_id"),
        "mode": mode,
        "content_format": "html_explorable",
        "topic": task.get("topic"),
        "external_key": task.get("external_key"),
        "source_repo": task.get("source_repo"),
        "focus_paths": task.get("focus_paths") or [],
        "user_instructions": task.get("user_instructions") or "",
        "personalization_packet": task.get("personalization_packet") or {},
    }
    lines = [
        f"# InterviewBuddy 可交互 HTML 讲义任务包 (Task #{task.get('task_id')})",
        "",
        "请生成严格满足以下门禁的单文件可交互 HTML 讲义，并以 JSON 回贴：",
        "- **安全门禁**：零外链 URL、零 `<script src>`、零 `on*=` 内联事件、零 `fetch`/`XMLHttpRequest`/`document.cookie`/`window.top`/`postMessage`、体积 ≤ 256 KB，且所有 `<script>`/`<style>` 标签必须正确闭合。",
        "- **结构与验收门槛**：至少 ≥2 个带稳定 `id` 的 `<section>` / `<h2>` 章节、剥离样式脚本后纯语义正文 ≥200 字、至少 1 个真实可操作交互实验脚本，且 `cards` 至少 ≥2 张 SRS 卡片。",
        "- **Editorial 样式与提问契约**：沿用暖纸 `#F8F6F1` / 深墨 `#141318`（`:root[data-theme=\"dark\"]`）设计语言；可用 `data-ask-prompt=\"...\"` 标记实验一键提问按钮（如 `.ask-chip`），切勿直接调用 `postMessage`。",
        "",
        "```json",
        "{",
        f'  "external_key": "{task.get("external_key") or "lesson_html"}",',
        f'  "title": "{task.get("topic") or "可探索精讲"}",',
        '  "content_format": "html_explorable",',
        '  "body_html": "<!doctype html>...",',
        '  "cards": [{"external_card_key": "c1", "question": "...", "answer": "...", "knowledge_point": "...", "card_kind": "concept", "requires_dimensions": ["mechanism"]}]',
        "}",
        "```",
        "",
        "## 任务上下文与个人画像",
        "",
        f"```json\n{json.dumps(payload, ensure_ascii=False, indent=2)}\n```",
    ]
    existing = task.get("existing_lesson")
    if isinstance(existing, dict) and mode == "update":
        ex_outline = str(existing.get("body_markdown") or "")[:3200].strip()
        ex_card_keys = [
            str(c.get("external_card_key"))
            for c in (existing.get("cards") or [])
            if isinstance(c, dict) and c.get("external_card_key")
        ]
        lines.extend([
            "",
            "## 既有讲义增量更新约束（必须保留原卡片 key 与未漂移章节）",
            f"- **原标题**：{existing.get('title') or task.get('topic') or ''}",
            "- **必须保留的卡片 key**：" + (", ".join(f"`{k}`" for k in ex_card_keys) or "无"),
            f"- **原语义大纲摘要**：\n\n```markdown\n{ex_outline}\n```" if ex_outline else "- **原语义大纲摘要**：无",
        ])
    return "\n".join(lines) + "\n"


async def author_html_explorable_lesson(
    *,
    llm_caller: AuthorLlmCallable | None,
    mode: Literal["create", "update", "concept_cloud"],
    topic: str,
    external_key: str,
    domain_id: str | None = None,
    topic_id: str | None = None,
    order_no: int | None = None,
    source_repo: str | None = None,
    repo_root: Path | str | None = None,
    library_chunks: list[dict[str, Any]] | None = None,
    personalization_packet: dict[str, Any] | None = None,
    existing_lesson: dict[str, Any] | None = None,
    focus_paths: list[str] | None = None,
    user_instructions: str = "",
    source_disclosure_allowed: bool = True,
    progress_cb: AuthorProgressCallback | None = None,
    wall_fuse_seconds: float = 360.0,
    max_repair_rounds: int = 1,
) -> dict[str, Any]:
    """Generate a validated `html_explorable` lesson using fixed Editorial CSS shell + single self-repair gate."""
    t0 = time.monotonic()
    telemetry = AuthorEngineTelemetry()
    if llm_caller is None:
        telemetry.generation_mode = "degraded_no_llm"
        telemetry.elapsed_s = round(time.monotonic() - t0, 2)
        return {
            "ok": False,
            "generation_mode": "degraded_no_llm",
            "error": "No available LLM credentials/caller configured for HTML explorable authoring (degraded_no_llm).",
            "lesson": None,
            "validation": {"ok": False, "errors": ["degraded_no_llm"]},
            "stale_memory_proposals": [],
            "telemetry": telemetry.__dict__,
        }

    resolved_root = Path(repo_root).resolve() if repo_root is not None else None
    await _emit(progress_cb, "recon", "采集知识库/源码证据并组装个人学习画像", 15)
    evidence = _collect_evidence(
        topic=topic,
        external_key=external_key,
        source_repo=source_repo,
        repo_root=resolved_root,
        focus_paths=focus_paths,
        library_chunks=library_chunks,
    )
    existing_summary = ""
    if mode == "update" and isinstance(existing_lesson, dict):
        existing_summary = str(existing_lesson.get("body_markdown") or "")[:4500]

    context_payload = {
        "mode": mode,
        "topic": topic,
        "external_key": external_key,
        "source_repo": source_repo,
        "source_disclosure_allowed": bool(source_disclosure_allowed),
        "user_instructions": (user_instructions or "").strip()[:2000],
        "personalization": personalization_packet or {},
        "evidence": evidence,
        **({"existing_semantic_outline": existing_summary} if existing_summary else {}),
    }

    messages: list[dict[str, Any]] = [
        {"role": "system", "content": HTML_EXPLORABLE_SYSTEM_PROMPT},
        {
            "role": "user",
            "content": (
                "请基于以下真实上下文与个人学习画像，输出单个符合规范的 JSON 对象（不要用正文包裹额外解释）：\n"
                f"{json.dumps(context_payload, ensure_ascii=False)}"
            ),
        },
    ]

    async def _invoke(msgs: list[dict[str, Any]], max_tok: int) -> AuthorLlmReply:
        rem = max(10.0, wall_fuse_seconds - (time.monotonic() - t0))
        try:
            rep = await asyncio.wait_for(llm_caller(msgs, max_tok), timeout=rem)
        except TimeoutError:
            telemetry.fuse_stopped = "wall_timeout"
            return AuthorLlmReply(ok=False, error=f"LLM timeout after {rem:.1f}s")
        telemetry.llm_calls += 1
        telemetry.tokens_used += max(0, int(rep.tokens_used or 0))
        if rep.model:
            telemetry.model = rep.model
        return rep

    await _emit(progress_cb, "draft", "调用大模型生成结构化章节与轻量交互实验脚本", 42)
    reply = await _invoke(messages, 12000)
    if not reply.ok:
        telemetry.elapsed_s = round(time.monotonic() - t0, 2)
        return {
            "ok": False,
            "generation_mode": "real_llm",
            "error": reply.error or "LLM call failed",
            "lesson": None,
            "validation": {"ok": False, "errors": [reply.error or "LLM call failed"]},
            "stale_memory_proposals": [],
            "telemetry": telemetry.__dict__,
        }

    async def _build_and_validate(raw_reply: str) -> tuple[dict[str, Any] | None, dict[str, Any]]:
        spec = _extract_json_obj(raw_reply)
        if spec is None:
            return None, {"ok": False, "errors": ["[INVALID_JSON] 模型输出未包含合法 JSON 对象。"], "warnings": [], "stats": {}}
        if not isinstance(spec.get("sections"), list) or not spec["sections"]:
            return None, {"ok": False, "errors": ["[MISSING_SECTIONS] JSON 缺少非空 sections 数组。"], "warnings": [], "stats": {}}
        if not source_disclosure_allowed:
            spec = {**spec, "source_anchors": []}
        body_html = assemble_explorable_html_from_spec(spec)
        cards = _normalize_cards(spec.get("cards"), external_key)
        lesson_dict: dict[str, Any] = {
            "external_key": external_key,
            "title": str(spec.get("title") or topic or external_key).strip()[:160],
            "domain_id": domain_id,
            "topic_id": (topic_id or external_key)[:80],
            "order_no": order_no,
            "source_repo": source_repo,
            "content_format": "html_explorable",
            "body_html": body_html,
            "cards": cards,
        }
        sanitized_lesson = sanitize_lesson_for_cloud_policy(
            lesson_dict,
            source_disclosure_allowed=source_disclosure_allowed,
        )
        val = await asyncio.to_thread(validate_explorable_lesson, sanitized_lesson)
        return sanitized_lesson, val

    await _emit(progress_cb, "validate", "执行安全静态门禁、外链与 JS 语法校验", 76)
    lesson_out, val = await _build_and_validate(reply.content)

    # Single self-repair gate when validation fails (reuses Prefix KV-Cache)
    repair_limit = max(0, min(int(max_repair_rounds), 1))
    if not val["ok"] and repair_limit >= 1:
        telemetry.repair_rounds += 1
        await _emit(progress_cb, "repair", f"发现 {len(val['errors'])} 项门禁/语法问题，执行单次自动修复", 84)
        repair_msgs = [
            *messages,
            {"role": "assistant", "content": reply.content[:14000]},
            {
                "role": "user",
                "content": (
                    "上一次输出未通过静态安全门禁或 JS 语法校验，请仅修复下列错误并重新输出完整合法 JSON：\n"
                    + "\n".join(f"- {e}" for e in val["errors"][:10])
                ),
            },
        ]
        repair_reply = await _invoke(repair_msgs, 12000)
        if repair_reply.ok:
            lesson_out, val = await _build_and_validate(repair_reply.content)
        else:
            val = {"ok": False, "errors": [*val["errors"], f"Repair LLM error: {repair_reply.error}"], "warnings": val.get("warnings") or [], "stats": val.get("stats") or {}}

    telemetry.elapsed_s = round(time.monotonic() - t0, 2)
    return {
        "ok": bool(val["ok"] and lesson_out is not None),
        "generation_mode": "real_llm",
        "error": None if val["ok"] else "; ".join(val["errors"][:4])[:800],
        "lesson": lesson_out if val["ok"] else None,
        "validation": val,
        "stale_memory_proposals": [],
        "telemetry": telemetry.__dict__,
    }


__all__ = [
    "HTML_EXPLORABLE_SYSTEM_PROMPT",
    "author_html_explorable_lesson",
    "build_html_task_pack_markdown",
]
