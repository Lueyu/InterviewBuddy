"""Import extraction, answer generation, and review projection helpers for Bank API."""
from __future__ import annotations

import asyncio
import math
import sys

from fastapi import HTTPException
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT, source_json
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.llm.billing import BillingScope, BudgetPolicyError
from app.domains.bank import review_actions
from app.domains.bank.answer_gen import generate_answer
from app.domains.bank.import_text import extract_structured_questions as _extract_structured_questions
from app.domains.bank.import_text import read_json
from app.models import ImportItem, ImportSession, Skill, Trace, Workspace
from app.platform.i18n.core import message as localized_message
from app.platform.i18n.generation import with_output_language
from app.platform.security.outbound import OutboundPolicyError


def _parent_attr(name: str, default):
    parent = sys.modules.get("app.api.v1.bank")
    return getattr(parent, name, default) if parent is not None else default


SKILL_KEYS = ("agent", "tools", "memory", "rag", "eval", "backend", "reliability", "deploy")

SKILL_KEYWORDS: list[tuple[str, list[str]]] = [
    # 顺序即优先级: 命中数量相同时, 靠前的赢(越具体越靠前)
    ("deploy", ["部署", "k8s", "监控", "observability", "可观测", "埋点", "trace", "日志", "告警"]),
    ("eval", ["eval", "评估", "评测", "测试", "benchmark", "指标", "打分"]),
    ("tools", ["tool", "工具", "mcp", "function call", "调用"]),
    ("memory", ["memory", "记忆", "状态管理", "上下文压缩", "会话"]),
    ("rag", ["rag", "检索", "向量", "embedding", "重排", "知识库", "上下文"]),
    ("reliability", ["安全", "失败", "重试", "幂等", "可靠", "异常", "幻觉", "注入", "超时"]),
    ("agent", ["agent", "智能体", "规划", "multi", "react", "harness", "任务分解"]),
    ("backend", ["api", "后端", "并发", "数据库", "算法", "复杂度", "系统设计", "缓存"]),
]

BANK_IMPORT_EXTRACT_SYSTEM = (
    "你是面经解析引擎。从用户粘贴的面试记录中提取面试题。"
    '返回 JSON 对象 {"questions": [{"title": str, '
    '"skill_key": one of agent/tools/memory/rag/eval/backend/reliability/deploy, '
    '"confidence": 0-1, "draft_answer": str(原文中的答案要点, 没有就留空), '
    '"company": str, "level": str}]}。不要解释。'
    "title、draft_answer、company 和 level 是原文资料，保留原文措辞和语言，不翻译。"
    "\n"
    + SOURCE_AUTHORITY_CONTRACT
)


def _guess_skill(text: str) -> str:
    """按关键词命中数打分; 同分时按 SKILL_KEYWORDS 的优先级(越具体越靠前)取第一个。"""
    low = text.lower()
    best_key, best_score = "agent", 0
    for key, kws in _parent_attr("SKILL_KEYWORDS", SKILL_KEYWORDS):
        score = sum(1 for k in kws if k in low)
        if score > best_score:
            best_key, best_score = key, score
    return best_key


def _parse_llm_questions(content: str) -> list[dict]:
    """把 LLM 返回的 JSON 文本(可能带 ``` 围栏 / 包在对象里)解析成题目列表。"""
    data = _parent_attr("read_json", read_json)(content)
    if isinstance(data, dict) and set(data) != {"questions"}:
        return []
    items = data.get("questions") if isinstance(data, dict) else data
    if not isinstance(items, list):
        return []
    out = []
    fields = {"title", "skill_key", "confidence", "draft_answer", "company", "level", "occurred_on"}
    skill_keys = _parent_attr("SKILL_KEYS", SKILL_KEYS)
    guess_skill = _parent_attr("_guess_skill", _guess_skill)
    for x in items[:20]:
        if not isinstance(x, dict) or set(x) - fields:
            return []
        if not isinstance(x.get("title"), str) or not x["title"].strip():
            return []
        if any(
            key in x and x[key] is not None and not isinstance(x[key], str)
            for key in fields - {"title", "confidence"}
        ):
            return []
        confidence = x.get("confidence", 0.8)
        if type(confidence) not in (int, float) or not 0 <= confidence <= 1 or not math.isfinite(confidence):
            return []
        skill = (x.get("skill_key") or "").strip().lower()
        title = x["title"].strip()[:200]
        out.append(
            {
                "title": title,
                "skill_key": skill if (skill in skill_keys or skill.startswith("ws-")) else guess_skill(title),
                "confidence": float(confidence),
                "draft_answer": (x.get("draft_answer") or "").strip(),
                "company": (x.get("company") or "").strip() or None,
                "level": (x.get("level") or "").strip() or None,
                "occurred_on": (x.get("occurred_on") or "").strip() or None,
            }
        )
    return out[:20]


async def _extract_questions(text: str, *, billing_scope=None) -> list[dict]:
    """LLM 优先。长文本或 LLM 无结果时，用规则扫描全文。"""
    prompt_limit = 8000
    model_candidates = []
    adapter_cls = _parent_attr("AgentAdapter", AgentAdapter)
    adapter = adapter_cls()
    guess_skill = _parent_attr("_guess_skill", _guess_skill)
    if adapter.active:
        sys_prompt = _parent_attr("BANK_IMPORT_EXTRACT_SYSTEM", BANK_IMPORT_EXTRACT_SYSTEM)
        try:
            out = await adapter.complete(
                prompt_messages(with_output_language(sys_prompt), source_json({"document": text[:prompt_limit]})),
                json_mode=True,
                billing_scope=billing_scope,
            )
            if out.ok and out.content:
                parsed = _parent_attr("_parse_llm_questions", _parse_llm_questions)(out.content)
                if parsed:
                    model_candidates = [{**item, "extraction_method": "model"} for item in parsed]
                    if len(text) <= prompt_limit:
                        return model_candidates
        except (BudgetPolicyError, OutboundPolicyError):
            raise
        except Exception:
            pass

    # 规则: 按原文顺序识别问答和编号题
    structured = _parent_attr("_extract_structured_questions", _extract_structured_questions)(text)
    if structured:
        return model_candidates + [
            {
                "title": p["title"],
                "skill_key": guess_skill(p["title"]),
                "confidence": p["confidence"],
                "draft_answer": p["answer"],
                "extraction_method": "rules",
            }
            for p in structured[:20]
        ]

    # 规则降级: 按行找题目特征
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    results = []
    for ln in lines:
        looks_like_q = (
            ln.endswith("?")
            or ln.endswith("？")
            or any(ln.startswith(p) for p in ("1.", "2.", "3.", "4.", "5.", "Q", "问", "-"))
            or "什么" in ln
            or "如何" in ln
            or "怎么" in ln
            or "为什么" in ln
        )
        if looks_like_q and 6 <= len(ln) <= 120:
            results.append(
                {
                    "title": ln.lstrip("0123456789.-、Q: ")[:120],
                    "skill_key": guess_skill(ln),
                    "confidence": 0.55 if ln.endswith(("?", "？")) else 0.4,
                    "draft_answer": "",
                    "extraction_method": "rules",
                }
            )
    return model_candidates + results[:20]


async def _fill_answers(
    session: AsyncSession,
    candidates: list[dict],
    sm: dict[str, Skill],
    *,
    workspace_id: int | None = None,
) -> int:
    """为没有答案的题目生成讲解, 直接写入 candidate 的 draft_answer / rubric。"""
    todo = candidates[:20]
    if not todo:
        return 0
    hints_by_skill = {}
    if workspace_id is not None:
        from app.domains.bank.review_memory import load_review_feedback

        skill_keys = {candidate.get("skill_key") or "agent" for candidate in todo}
        for hint in await load_review_feedback(session, workspace_id, skill_keys):
            hints_by_skill.setdefault(hint["skill_key"], []).append(hint)
    sem = asyncio.Semaphore(8)
    gen_answer = _parent_attr("generate_answer", generate_answer)

    async def work(c: dict) -> None:
        skill_key = c.get("skill_key") or "agent"
        skill = sm.get(skill_key)
        skill_name = skill.name if skill else skill_key
        hints = hints_by_skill.get(skill_key)
        options = {"review_feedback": hints} if hints else {}
        async with sem:
            html, rubric, source = await gen_answer(
                c["title"],
                skill_key,
                skill_name,
                "open",
                billing_scope=BillingScope(workspace_id, "import:answer"),
                **options,
            )
        c["draft_answer"] = html
        c["rubric"] = {**rubric, "source": source}
        c["answer_source"] = source

    await asyncio.gather(*(work(c) for c in todo))
    return len(todo)


async def _unique_trace_code(session: AsyncSession, base: str) -> str:
    """trace 编码加序号去重(重复审核/重置库后 id 会复用)。"""
    code, n = base, 1
    while (await session.execute(select(Trace.id).where(Trace.short_code == code))).first():
        n += 1
        code = f"{base}-{n}"
    return code


def _item_view(it: ImportItem) -> dict:
    actions = _parent_attr("review_actions", review_actions)
    rubric = it.draft_rubric if isinstance(it.draft_rubric, dict) else {}
    origin_meta = {key: value for key, value in (it.generation_meta or {}).items() if key != "bank_review"}
    return {
        "id": it.id,
        "title": it.title,
        "extract_confidence": it.extract_confidence,
        "suggested_skill_key": it.suggested_skill_key,
        "draft_answer": it.draft_answer,
        "draft_rubric": it.draft_rubric,
        "has_answer": bool(actions.visible_answer(it.draft_answer)),
        "has_reviewable_answer": actions.has_reviewable_answer(it),
        "answer_source": rubric.get("source"),
        "is_duplicate_of": it.is_duplicate_of,
        "generation_meta": origin_meta if it.generation_meta is not None else None,
        "question_id": it.question_id,
        "merged_into": it.merged_into,
        "status": it.status,
        **actions.review_view(it),
    }


async def _import_review(session: AsyncSession, ws: Workspace, import_id: int) -> dict:
    imp = (
        await session.execute(
            select(ImportSession).where(ImportSession.id == import_id, ImportSession.workspace_id == ws.id)
        )
    ).scalar_one_or_none()
    if imp is None:
        raise HTTPException(status_code=404, detail="import not found")
    items = (
        await session.execute(select(ImportItem).where(ImportItem.session_id == imp.id).order_by(ImportItem.id))
    ).scalars().all()
    item_view = _parent_attr("_item_view", _item_view)
    return {
        "id": imp.id,
        "short_code": imp.short_code,
        "status": imp.status,
        "meta": imp.meta,
        "items": [item_view(it) for it in items],
    }


async def _owned_import(session, ws, import_id, *, lock=False):
    query = select(ImportSession).where(ImportSession.workspace_id == ws.id, ImportSession.id == import_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    imported = await session.scalar(query)
    if imported is None:
        raise HTTPException(404, localized_message("errors.the_import_record_could_not_be_found"))
    return imported
