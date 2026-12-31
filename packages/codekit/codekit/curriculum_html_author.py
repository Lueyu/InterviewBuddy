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
from codekit.curriculum_consulting_prompts import (
    CONSULTING_ANCHOR_SUMMARY,
    CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT,
    build_consulting_html_task_pack_markdown,
    is_consulting_personalization,
)
from codekit.curriculum_fuse import OuterFuseGuard
from codekit.curriculum_fuse import extract_json_object as _extract_json_obj
from codekit.curriculum_fuse import stitch_truncated_continuation as _stitch_continuation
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

_TOKEN_KEYWORDS_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{2,}|[\u4e00-\u9fff]{2,}")
_VALID_CARD_KINDS = frozenset({"concept", "tradeoff", "code_mechanism", "failure_mode", "metric"})

HTML_EXPLORABLE_SYSTEM_PROMPT = """你是一位世界顶级的 AI 架构精讲作者（tech-tutor v3），负责撰写「单机制原子切片 + 零源码主视图 + 真实可操作交互实验」的原生 HTML 讲义（Explorable Explanation，参考 Distill.pub / Bret Victor 风格）。

系统已经锁定了全局暖骨纸（#F8F6F1）/ 深松墨（#141318）Editorial Design System CSS 外壳与沙盒安全门禁。你只需输出**单个合法 JSON 对象**（不要输出整份 HTML，也不要写 `<style>`），字段规范如下：
{
  "title": "单机制讲义标题（<= 120 字）",
  "brand_mark": "顶栏短标识（如 05A · KV-CACHE）",
  "kicker": "分类眉标（如 CONTEXT ENGINEERING · 零源码可探索精讲）",
  "lead": "2 行大白话问题承诺：本讲只攻克哪一个独立机制、学完能扛住哪类社招追问",
  "hero_metrics": [
    {"value": "核心数字/机制结论", "label": "指标说明（标清 [项目实证] 或 [行业对照]，严禁编造未验证压测数字）", "tone": "good|warn|bad|accent"}
  ],
  "sections": [
    {
      "id": "act-1",
      "nav_label": "01 底层直觉",
      "kicker": "ACT 01",
      "title": "章节主标题",
      "body_html": "仅含语义 HTML 片段（<p><h3><ul><table class='kv-table'><div class='stage'>...），单段不超过 3 行；禁止 <style><script><link><iframe><form>、on*= 内联事件、border-left/border-inline-start 左色条与任何 Emoji"
    }
  ],
  "source_anchors": ["机制模块说明：相对路径/文件名（仅列路径与职责，系统自动收进页底默认折叠 <details>，绝不在正文粘贴多行源码或私有变量名）"],
  "interactive_script": "单段自执行 ES5/ES6 脚本 `(function(){ ... })();`，使用 document.getElementById / addEventListener 驱动至少 2 个真实交互实验（链式分叉块条、带踩坑开关的多轮沙盒、量化临界滑块、可点选分层排障漏斗）",
  "cards": [
    {
      "external_card_key": "稳定卡片键（英文下划线；update 补洞模式下必须保留原有 key 不变）",
      "question": "高含金量社招追问（不考文件名或变量名）",
      "answer": "按 4 块骨架组织的参考答案（结论/先止血 -> 机制/分层 -> 边界与量化公式 -> 可观测与防复发）",
      "knowledge_point": "知识点名称",
      "card_kind": "concept|tradeoff|code_mechanism|failure_mode|metric",
      "requires_dimensions": ["mechanism", "tradeoffs_or_cost", "verified_metrics_or_bounds"]
    }
  ]
}

推荐五幕页面结构（sections，按机制灵活取舍但不少于 3 幕）：
- ACT 01 底层物理直觉 + 交互实验 1（生活类比 + 底层约束 + 链式分叉块条/点击演示）
- ACT 02 核心机制 + 交互实验 2（请求/状态数据结构快照取代代码 + 多轮状态沙盒与踩坑开关）
- ACT 03 选型权衡与量化公式 + 交互实验 3（开放对比表 .kv-table + 量化临界滑块 + 1 行可复用公式）
- ACT 04 分层排障漏斗 + 交互实验 4（可点选 .funnel-layout，每层给查什么信号/典型凶手/1 分钟先止血/CI 防复发护栏）
- ACT 05 面试武器库（30 秒四块口述骨架：结论先止血 / 核心机制 / 边界权限与公式 / 观测与防复发，严禁 400 字背诵稿；附 3 列诚实代价与推翻条件表：刻意接受的代价 | 当前边界内为何划算 | 精确量化推翻条件）

可用锁定 CSS 类名：
- `.stage` / `.stage-head` / `.stage-title` / `.stage-sub`：交互实验舞台
- `.controls` / `.ctrl-btn` / `.ctrl-btn.primary` / `.ctrl-btn.active`：按钮与踩坑开关
- `.kpi-row` / `.kpi` / `.k-label` / `.k-val`（`.good`/`.warn`/`.bad`）：实时指标卡
- `.range-row`：量化滑块行（`<input type="range">`）
- `.token-strip` / `.token-blk`（`.hit`/`.miss`）：链式分叉块条
- `.funnel-layout` / `.funnel-steps` / `.funnel-btn` / `.funnel-detail` / `.detail-kv`：分层排障漏斗
- `.callout`（`.is-warn`/`.is-hit`/`.is-miss`）、`.grid-2` / `.card`、`.kv-table`
- `<button type="button" class="ask-chip" data-ask-prompt="向伴学教练追问的具体问题">问伴学教练</button>`

硬门禁红线（违反任意一条将被静态门禁拒收）：
1. 绝不允许任何外链 URL（http://、https://、//）、<script src>、<link>、<iframe>、<form>、<img> 外链。
2. 绝不允许任何 HTML 内联事件属性（onclick=、oninput=、onchange= 等），全部在 `interactive_script` 中用 `addEventListener` 绑定。
3. `interactive_script` 绝不允许调用 `fetch`、`XMLHttpRequest`、`WebSocket`、`document.cookie`、`window.top`、`window.parent`、`postMessage`、`eval`、`new Function`、`location.`、`sessionStorage`、`indexedDB`。
4. 绝不允许装饰性左色条（`border-left`、`border-inline-start`、`box-shadow: inset`）与任何 Emoji 图标或列表符。
5. 主正文与口述骨架中禁止大段原始源码倾倒、私有变量名与文件行号；至少 3 个 `sections`、至少 2 个真实交互实验、至少 3 张 `cards`。
6. 若为 `update` 增量补洞模式：务必保留已有未漂移章节和既有 `cards` 的 `external_card_key`，集中补强 `user_instructions` 与 `personalization.weakness_signals.note_exam_gaps` 指出的失分洞与 0 分漏块。
7. 控制输出紧凑度：HTML 片段与交互脚本省略冗余缩进、长注释与重复样板代码，保持高信息密度，确保单份 JSON 完整闭合。"""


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
    if is_consulting_personalization(task.get("personalization_packet")):
        return build_consulting_html_task_pack_markdown(task)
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
        "请生成严格满足 tech-tutor v3 规范与以下门禁的单文件可交互 HTML 讲义，并以 JSON 回贴：",
        "- **安全门禁**：零外链 URL、零 `<script src>`、零 `on*=` 内联事件、零 `fetch`/`XMLHttpRequest`/`document.cookie`/`window.top`/`postMessage`、体积 ≤ 256 KB，且所有 `<script>`/`<style>` 标签必须正确闭合。",
        "- **v3 视觉与结构门禁**：严禁装饰性 `border-left` / `border-inline-start` / `box-shadow: inset` 左色条、严禁 Emoji 图标/列表符、主视图零多行源码倾倒与私有变量名（源码路径收进页底折叠 `<details>`）；至少 ≥2 个带稳定 `id` 的 `<section>` / `<h2>` 章节、剥离样式脚本后纯语义正文 ≥200 字、至少 1 个真实可操作交互实验脚本，且 `cards` 至少 ≥2 张 SRS 卡片。",
        "- **五幕与 Editorial 契约**：沿用暖纸 `#F8F6F1` / 深墨 `#141318`（`:root[data-theme=\"dark\"]`）设计语言，覆盖物理直觉、机制沙盒、选型量化、分层排障与 30 秒四块口述骨架；可用 `data-ask-prompt=\"...\"` 标记实验一键提问按钮（如 `.ask-chip`），切勿直接调用 `postMessage`。",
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
    fuse: Any | None = None,
    wall_fuse_seconds: float = 600.0,
    max_repair_rounds: int | None = None,
) -> dict[str, Any]:
    """Generate a validated `html_explorable` lesson governed by a single outer TurnFuse."""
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
    existing_card_keys: list[str] = []
    if mode == "update" and isinstance(existing_lesson, dict):
        existing_summary = str(existing_lesson.get("body_markdown") or "")[:4500]
        existing_card_keys = [
            str(c.get("external_card_key")).strip()
            for c in (existing_lesson.get("cards") or [])
            if isinstance(c, dict) and str(c.get("external_card_key") or "").strip()
        ][:20]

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
        **({"existing_card_keys": existing_card_keys} if existing_card_keys else {}),
    }

    system_prompt = (
        CONSULTING_HTML_EXPLORABLE_SYSTEM_PROMPT
        if is_consulting_personalization(personalization_packet)
        else HTML_EXPLORABLE_SYSTEM_PROMPT
    )
    messages: list[dict[str, Any]] = [
        {"role": "system", "content": system_prompt},
        {
            "role": "user",
            "content": (
                "请基于以下真实上下文与个人学习画像，输出单个符合规范的 JSON 对象（不要用正文包裹额外解释）：\n"
                f"{json.dumps(context_payload, ensure_ascii=False)}"
            ),
        },
    ]

    guard = OuterFuseGuard(fuse=fuse, started_at=t0, fallback_wall_seconds=wall_fuse_seconds)

    async def _check_outer_fuse() -> str | None:
        if reason := await guard.check(telemetry.tokens_used):
            telemetry.fuse_stopped = reason
            return reason
        return None

    async def _invoke(msgs: list[dict[str, Any]]) -> AuthorLlmReply:
        if reason := await _check_outer_fuse():
            return AuthorLlmReply(ok=False, error=f"Outer fuse triggered: {reason}", error_code=reason)
        rem = guard.remaining_wall_seconds()
        if rem <= 0.5:
            telemetry.fuse_stopped = "wall_timeout"
            return AuthorLlmReply(ok=False, error="Outer wall fuse exhausted", error_code="wall_timeout")
        try:
            rep = await asyncio.wait_for(llm_caller(msgs, None), timeout=rem)
        except TimeoutError:
            telemetry.fuse_stopped = "wall_timeout"
            return AuthorLlmReply(ok=False, error=f"LLM timeout after {rem:.1f}s", error_code="wall_timeout")
        telemetry.llm_calls += 1
        telemetry.tokens_used += max(0, int(rep.tokens_used or 0))
        if rep.model:
            telemetry.model = rep.model
        return rep

    def _has_complete_lesson_spec(raw_text: str) -> bool:
        spec = _extract_json_obj(raw_text)
        return isinstance(spec, dict) and isinstance(spec.get("sections"), list) and bool(spec["sections"])

    async def _invoke_complete_json(msgs: list[dict[str, Any]]) -> AuthorLlmReply:
        """Invoke LLM and seamlessly continue truncated `finish_reason='length'` JSON under the same outer TurnFuse."""
        rep = await _invoke(msgs)
        if not rep.ok:
            return rep
        accumulated = str(rep.content or "")
        total_tokens = max(0, int(rep.tokens_used or 0))
        last_finish = str(rep.finish_reason or "").strip().lower()
        model_name = rep.model
        cont_round = 0
        prev_delta: str | None = None
        while last_finish == "length" and not _has_complete_lesson_spec(accumulated):
            if await _check_outer_fuse() is not None:
                break
            if guard.remaining_wall_seconds() < 10.0:
                telemetry.fuse_stopped = "wall_timeout"
                break
            cont_round += 1
            await _emit(
                progress_cb,
                "draft",
                f"单次输出触及长度上限，正在无缝续写剩余讲义（第 {cont_round} 段，已累积 {len(accumulated)} 字）",
                min(75, 68 + cont_round * 2),
            )
            cont_msgs = [
                *msgs,
                {"role": "assistant", "content": accumulated},
                {
                    "role": "user",
                    "content": (
                        "上一段 JSON 输出因单次长度上限在末尾被截断。请严格紧接着上一条助手回复的最后一个字符无缝续写剩余 JSON"
                        "（不要重复已输出的片段、不要加代码块围栏或任何解释文字），直到完整闭合最外层 JSON 对象 `}`。"
                    ),
                },
            ]
            next_rep = await _invoke(cont_msgs)
            total_tokens += max(0, int(next_rep.tokens_used or 0))
            if next_rep.model:
                model_name = next_rep.model
            if not next_rep.ok:
                return AuthorLlmReply(
                    ok=False,
                    content=accumulated,
                    error=next_rep.error or "模型续写截断 JSON 时失败",
                    error_code=next_rep.error_code or "LLM_OUTPUT_TRUNCATED",
                    finish_reason=next_rep.finish_reason or "length",
                    tokens_used=total_tokens,
                    model=model_name,
                )
            stitched = _stitch_continuation(accumulated, str(next_rep.content or ""))
            delta = stitched[len(accumulated):]
            if not delta.strip() or (prev_delta is not None and delta == prev_delta):
                telemetry.fuse_stopped = "zero_progress"
                break
            prev_delta = delta
            accumulated = stitched
            last_finish = str(next_rep.finish_reason or "").strip().lower()
        if last_finish == "length" and not _has_complete_lesson_spec(accumulated):
            return AuthorLlmReply(
                ok=False,
                content=accumulated,
                error="模型输出触及单次上限，自动续写后仍未闭合完整 JSON（受外层熔断或零进展保护中止），请拆小原子切片后重试。",
                error_code="LLM_OUTPUT_TRUNCATED",
                finish_reason="length",
                tokens_used=total_tokens,
                model=model_name,
            )
        return AuthorLlmReply(
            ok=True,
            content=accumulated,
            tokens_used=total_tokens,
            model=model_name,
            finish_reason=last_finish or None,
        )

    await _emit(progress_cb, "draft", "调用大模型生成结构化章节与轻量交互实验脚本", 42)
    reply = await _invoke_complete_json(messages)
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
        body_html = assemble_explorable_html_from_spec(
            spec,
            anchor_summary=CONSULTING_ANCHOR_SUMMARY if is_consulting_personalization(personalization_packet) else None,
        )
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

    # Outer-fuse + zero-progress self-repair loop (reuses Prefix KV-Cache; no magic repair cap unless caller bounds it)
    seen_err_sigs: set[tuple[str, ...]] = set()
    last_raw = reply.content
    repair_idx = 0
    while not val["ok"]:
        if max_repair_rounds is not None and repair_idx >= max(0, int(max_repair_rounds)):
            break
        if await _check_outer_fuse() is not None:
            break
        cur_err_sig = tuple(sorted(str(e) for e in (val.get("errors") or [])))
        if cur_err_sig in seen_err_sigs:
            telemetry.fuse_stopped = "zero_progress"
            break
        seen_err_sigs.add(cur_err_sig)
        telemetry.repair_rounds += 1
        repair_idx += 1
        await _emit(progress_cb, "repair", f"发现 {len(val['errors'])} 项门禁/语法问题，执行第 {repair_idx} 轮自动修复", min(94, 82 + repair_idx * 4))
        repair_msgs = [
            *messages,
            {"role": "assistant", "content": last_raw},
            {
                "role": "user",
                "content": (
                    "上一次输出未通过静态安全门禁或 JS 语法校验，请仅修复下列错误并重新输出完整合法 JSON：\n"
                    + "\n".join(f"- {e}" for e in val["errors"][:10])
                ),
            },
        ]
        repair_reply = await _invoke_complete_json(repair_msgs)
        if repair_reply.ok:
            last_raw = repair_reply.content
            lesson_out, val = await _build_and_validate(repair_reply.content)
        else:
            val = {"ok": False, "errors": [*val["errors"], f"Repair LLM error: {repair_reply.error}"], "warnings": val.get("warnings") or [], "stats": val.get("stats") or {}}
            break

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
