"""自适应选题(规则引擎版)。

独立诊断选题策略(可解释):
1. 目标: 最大化信息增益 — 优先挑「状态未知/待验证/低置信」能力域的题;
2. 每域最多 1 题, 保证覆盖面; 数量不足时从 BELOW_TARGET 域补;
3. 同域内按难度与目标等级接近度排序;
4. 输出 selection_reason 说明为什么选这些题。
"""
from __future__ import annotations

import re
from typing import TYPE_CHECKING

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.packs import (
    pack_allows_capability,
    resolve_pack_default_practical_format,
    resolve_pack_id_for_workspace,
)
from app.domains.assessment.exams.schemas import CODE_IDE_ONLY_FORMATS, CODE_TAGS, answer_format
from app.domains.assessment.exams.validator import resolve_pack_skill_aliases
from app.domains.bank.tag_facets import PILLAR_SET, SUBTAG_TO_LESSON, SYSTEM_NOISE_TAGS
from app.models import Exam, Question, SkillState, Workspace
from app.domains.learning.evolution import get_active_candidate

if TYPE_CHECKING:
    from app.domains.assessment.retest_targets import RetestPlan

_TOPIC_STOPWORDS: frozenset[str] = frozenset({
    "the", "and", "for", "with", "via", "how", "what", "why", "from", "into",
    "over", "under", "lesson", "note", "chapter", "part", "sec", "doc", "html",
    "pdf", "md", "open", "mcq", "code", "case",
})
_CN_BOILERPLATE: frozenset[str] = frozenset({
    "零源码可交互精讲", "可交互精讲", "零源码", "精讲", "讲义", "课程",
    "复测", "后测", "学前测", "考试", "系统设计", "面试", "案例", "机制",
    "原理", "详解", "解释", "基础", "实战",
})
_CN_INDEX_RE = re.compile(r"^第?\s*\d+\s*[讲章节课]?$")
_TOPIC_SPLIT_RE = re.compile(r"[\s·•：:，,。；;、/\\|（）()\[\]【】—–-]+")
_ASCII_TOKEN_RE = re.compile(r"[a-z][a-z0-9+#._-]{2,}")
_ASCII_BIGRAM_RE = re.compile(r"\b[a-z]{2}\s+[a-z0-9]{2,}\b")
_KEYWORD_SPLIT_RE = re.compile(r"[\s,，;；/、|]+")


def _normalize_scope_tags(tags: list[str] | None) -> list[str]:
    if not tags:
        return []
    return list(dict.fromkeys(t.strip() for t in tags if isinstance(t, str) and t.strip()))


def _question_matches_tags(q: Question, clean_tags: list[str]) -> bool:
    q_norm_tags = {t.strip().casefold() for t in (q.tags or []) if isinstance(t, str) and t.strip()}
    q_topic = (q.topic or "").strip()
    for tag in clean_tags:
        if tag.casefold() in q_norm_tags:
            continue
        if tag in PILLAR_SET and q_topic == tag:
            continue
        return False
    return True


def _extract_topic_signals(topic: str, topic_text_fn) -> tuple[str, set[str], set[str]]:
    norm_topic = topic_text_fn(" ".join(topic.split())[:120])
    tokens = {tok for tok in _ASCII_TOKEN_RE.findall(norm_topic) if tok not in _TOPIC_STOPWORDS}
    tokens.update(bg for bg in _ASCII_BIGRAM_RE.findall(norm_topic) if bg not in _TOPIC_STOPWORDS)
    cn_segments: set[str] = set()
    for raw_seg in _TOPIC_SPLIT_RE.split(norm_topic):
        seg = raw_seg.strip()
        if len(seg) < 2 or seg in _CN_BOILERPLATE or seg in _TOPIC_STOPWORDS or _CN_INDEX_RE.match(seg):
            continue
        if not seg.isascii():
            cn_segments.add(seg)
    return norm_topic, tokens, cn_segments


def _score_scoped_topic_match(
    q: Question,
    norm_topic: str,
    topic_tokens: set[str],
    cn_segments: set[str],
    *,
    lesson_tags: set[str],
    lesson_code_cf: str | None,
    topic_text_fn,
    has_term_fn,
) -> int:
    score = 0
    if lesson_code_cf:
        q_lesson = str((q.generation_meta or {}).get("lesson_code") or "").strip().casefold()
        q_norm_tags = {t.strip().casefold() for t in (q.tags or []) if isinstance(t, str) and t.strip()}
        if q_lesson == lesson_code_cf or bool(q_norm_tags & lesson_tags):
            score += 120
    if not norm_topic:
        return score

    q_tag_strs = [str(tag).strip() for tag in (q.tags or []) if isinstance(tag, str) and str(tag).strip()]
    material = topic_text_fn(" ".join([q.title or "", q.topic or "", *q_tag_strs, str(q.keywords or "")]))
    if norm_topic in material:
        return score + 100 + len(norm_topic)

    generic_labels = {
        *(t.casefold() for t in SYSTEM_NOISE_TAGS),
        *_TOPIC_STOPWORDS,
        *_CN_BOILERPLATE,
    }
    if q.skill:
        if q.skill.key:
            generic_labels.add(q.skill.key.casefold())
        if q.skill.name:
            generic_labels.add(q.skill.name.casefold())

    for tok in topic_tokens:
        if tok in generic_labels:
            continue
        if has_term_fn(material, tok):
            score += len(tok)
    for seg in cn_segments:
        if seg in material:
            score += len(seg)

    # Reverse check: concrete tags/keywords stored on the question appearing in the requested topic.
    q_terms: set[str] = {topic_text_fn(t) for t in q_tag_strs if t.casefold() not in generic_labels}
    if q.keywords:
        q_terms.update(
            tok for tok in _KEYWORD_SPLIT_RE.split(topic_text_fn(str(q.keywords)))
            if len(tok) >= 2 and tok not in generic_labels
        )
    for term in q_terms:
        if len(term) >= 2 and term not in generic_labels and has_term_fn(norm_topic, term):
            score += len(term)

    # Literal skill-label topic request (e.g. topic="rag") matches that domain cleanly.
    if score == 0 and q.skill and norm_topic in {q.skill.key.casefold(), q.skill.name.casefold()}:
        score = len(norm_topic)
    return score

INFO_GAIN_ORDER = {
    SkillState.STATUS_UNKNOWN: 0,          # 完全未知, 信息增益最大
    SkillState.STATUS_NEEDS_VALIDATION: 1,  # 待验证
    SkillState.STATUS_BELOW_TARGET: 2,     # 低于目标
    SkillState.STATUS_MEETS_TARGET: 3,
    SkillState.STATUS_ABOVE_TARGET: 4,
}


async def select_questions_for_exam(
    session: AsyncSession, workspace_id: int, exam: Exam, count: int = 3,
    *, skill_key: str | None = None, exclude_question_ids: list[int] | None = None,
    retest_plan: RetestPlan | None = None,
    exclude_exposed: bool = False,
    study_topic: str | None = None,
    topic: str | None = None,
    tags: list[str] | None = None,
    lesson_code: str | None = None,
) -> tuple[list[Question], str]:
    """为独立诊断选 N 道题, 返回 (题目列表, 选择理由)。"""
    states = (
        await session.execute(
            select(SkillState).where(SkillState.workspace_id == workspace_id)
        )
    ).scalars().all()

    # 进化实验室: 若该工作空间有生效中的 exam_selection 候选, 应用其配置
    cand = await get_active_candidate(session, workspace_id, "exam_selection")
    cfg: dict = (cand.body or {}).get("candidate") or {} if cand else {}

    # 技能 -> (状态优先级, 置信度)
    priority: dict[int, tuple[int, float]] = {}
    for s in states:
        if s.estimated_level is None:
            prio = INFO_GAIN_ORDER[SkillState.STATUS_UNKNOWN]
        else:
            prio = INFO_GAIN_ORDER.get(s.status, 3)
        priority[s.skill_id] = (prio, s.confidence)

    from app.domains.bank.practice import visible_question_workspace_clause

    ws_row = await session.get(Workspace, workspace_id)
    allow_code_ide = True if ws_row is None else pack_allows_capability(ws_row, "code_ide")
    allowed_qtypes = (
        ("mcq", "open", "case_proposal")
        if ws_row is not None and resolve_pack_default_practical_format(ws_row) == "case_proposal"
        else ("mcq", "open")
    )
    pool = (
        await session.execute(
            select(Question)
            .where(visible_question_workspace_clause(workspace_id))
            .where(Question.qtype.in_(allowed_qtypes))
            .order_by(Question.id)
        )
    ).scalars().all()

    # Variants are the same independent question. Scope and exclusions apply
    # before picking, including when an excluded ID is itself a variant.
    by_id = {q.id: q for q in pool}
    def canonical_id(q):
        seen = set()
        while q.canonical_question_id and q.id not in seen:
            seen.add(q.id)
            parent = by_id.get(q.canonical_question_id)
            if parent is None:
                return q.canonical_question_id
            q = parent
        return q.id
    excluded = set(exclude_question_ids or [])
    study_families = {}
    if study_topic:
        from app.domains.learning.exposure import _families
        study_families = await _families(session, workspace_id, study_variants=True)
        excluded |= {study_families.get(qid, qid) for qid in excluded}
    if exclude_exposed:
        from app.domains.learning.exposure import exposed_families
        excluded |= await exposed_families(session, workspace_id, study_variants=bool(study_families))
    excluded |= {canonical_id(by_id[qid]) for qid in list(excluded) if qid in by_id}
    unique_pool = []
    seen_canonical = set()
    coverage = {q.id: retest_plan.covered_goals(q) for q in pool} if retest_plan else {}
    if retest_plan:
        primary = retest_plan.primary_goal_id
        pool.sort(key=lambda q: (-len(coverage[q.id]), primary not in coverage[q.id]))
    if study_topic:
        from app.domains.study.practice import matching_questions
        scores = matching_questions(pool, skill_key, study_topic)
        pool = sorted((q for q in pool if q.id in scores), key=lambda q: -scores[q.id])
    clean_tags = _normalize_scope_tags(tags)
    clean_topic = " ".join((topic or "").split())[:120] or None
    clean_lesson_code = (lesson_code or "").strip() or None
    has_slice_filter = bool(clean_tags or clean_topic or clean_lesson_code)
    if has_slice_filter:
        if clean_tags:
            pool = [q for q in pool if _question_matches_tags(q, clean_tags)]
        if clean_topic or clean_lesson_code:
            from app.domains.study.practice import _has_skill_term, _topic_text

            norm_topic, topic_tokens, cn_segments = (
                _extract_topic_signals(clean_topic, _topic_text) if clean_topic else ("", set(), set())
            )
            lesson_code_cf = clean_lesson_code.casefold() if clean_lesson_code else None
            lesson_tags = (
                {tag.casefold() for tag, code in SUBTAG_TO_LESSON.items() if code.casefold() == lesson_code_cf}
                if lesson_code_cf
                else set()
            )
            scored: list[tuple[int, int, Question]] = []
            for q in pool:
                s = _score_scoped_topic_match(
                    q,
                    norm_topic,
                    topic_tokens,
                    cn_segments,
                    lesson_tags=lesson_tags,
                    lesson_code_cf=lesson_code_cf,
                    topic_text_fn=_topic_text,
                    has_term_fn=_has_skill_term,
                )
                if s > 0:
                    scored.append((s, q.id, q))
            scored.sort(key=lambda item: (-item[0], item[1]))
            pool = [item[2] for item in scored]
    target_skill_keys: set[str] = set()
    target_skill_names: set[str] = set()
    if skill_key:
        target_skill_keys.add(skill_key.casefold())
        if has_slice_filter and ws_row is not None:
            from app.domains.authoring.plugin import _hydrate_workspace_overlays

            await _hydrate_workspace_overlays(session, ws_row.id)
            alias_keys, alias_names = resolve_pack_skill_aliases(resolve_pack_id_for_workspace(ws_row), skill_key, workspace_id=ws_row.id)
            target_skill_keys.update(k.casefold() for k in alias_keys)
            target_skill_names.update(n.casefold() for n in alias_names)
    for q in pool:
        if not allow_code_ide:
            norm_tags = {tag.strip().casefold() for tag in (q.tags or []) if isinstance(tag, str)}
            if q.qtype in CODE_IDE_ONLY_FORMATS or answer_format(q) in CODE_IDE_ONLY_FORMATS or (norm_tags & CODE_TAGS):
                continue
        if (q.generation_meta or {}).get('assessment_use') == 'PRACTICE_ONLY':
            continue
        if (q.rubric or {}).get('review_required'):
            continue
        canonical = study_families.get(q.id) or canonical_id(q)
        if skill_key and (
            not q.skill
            or (
                q.skill.key.casefold() not in target_skill_keys
                and q.skill.name.casefold() not in target_skill_names
            )
        ):
            continue
        if q.id in excluded or canonical in excluded or canonical in seen_canonical:
            continue
        seen_canonical.add(canonical)
        unique_pool.append(q)
    pool = unique_pool
    if has_slice_filter:
        if not pool:
            return [], "未找到匹配指定主题/标签/讲义切片的可用正式题目。"
        if clean_topic or clean_lesson_code:
            picked = pool[:count]
            return picked, f"按切片范围严格选题，共选 {len(picked)} 题（未用无关通用题填充）。"
    if retest_plan:
        selected = []
        assigned = set()
        while pool and len(selected) < count:
            def priority_for_retest(question):
                remaining = coverage[question.id] - assigned
                return len(remaining), primary in remaining

            question = max(pool, key=priority_for_retest)
            selected.append(question)
            assigned.update(coverage[question.id])
            pool.remove(question)
        return selected, "优先选择有审核映射的未曝光新题，其余使用同能力域新题。"

    # 按能力域分桶
    by_skill: dict[int | None, list[Question]] = {}
    for q in pool:
        by_skill.setdefault(q.skill_id, []).append(q)

    def pick_from(buckets: list[tuple[int, list[Question]]]) -> list[Question]:
        picked: list[Question] = []
        for _prio, questions in sorted(buckets, key=lambda x: x[0]):
            if len(picked) >= count:
                break
            q = questions[0]  # 桶内取第一道(种子顺序即难度近似)
            if q not in picked:
                picked.append(q)
        return picked

    # 第一轮: 按信息增益优先级取各域题
    buckets: list[tuple[int, list[Question]]] = []
    for skill_id, questions in by_skill.items():
        prio = priority.get(skill_id, (INFO_GAIN_ORDER[SkillState.STATUS_UNKNOWN], 0.0))[0]
        buckets.append((prio, questions))
    buckets.sort(key=lambda x: x[0])
    picked = pick_from(buckets)

    # 候选策略 difficulty_bias: >0 更基础(桶内索引后移), <0 更进阶(索引前移)
    bias = int(cfg.get("difficulty_bias") or 0)
    if bias != 0:
        shifted: list[Question] = []
        for q in picked:
            qs = by_skill.get(q.skill_id, [q])
            if len(qs) > 1:
                idx = qs.index(q)
                new_idx = min(max(idx + bias, 0), len(qs) - 1)
                shifted.append(qs[new_idx])
            else:
                shifted.append(q)
        picked = shifted

    # 不足则补齐(允许同域第二题)
    i = 0
    while len(picked) < count and i < len(pool):
        if pool[i] not in picked:
            picked.append(pool[i])
        i += 1

    strat = f"rule-v1+{cand.short_code}" if cand and cfg else "rule-v1"
    reason = (
        f"自适应选题({strat}): 优先覆盖状态未知/待验证/低于目标的能力域"
        + (f"; 已应用候选策略「{cand.title}」" if cand and cfg else "")
        + f", 共选 {len(picked)} 题, 覆盖 {len({q.skill_id for q in picked})} 个能力域。"
    )
    return picked[:count], reason
