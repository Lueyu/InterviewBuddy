"""Workspace-scoped excerpts frozen when a study session or project turn is created."""
import json
import re
from typing import TypedDict

from fastapi import HTTPException
from sqlalchemy import Text, cast, func, or_, select, text
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import lazyload

from app.platform.i18n.core import Locale
from app.platform.i18n.core import message as localized_message
from app.models import (
    Exam,
    ExamQuestion,
    LearningGoal,
    LearningTask,
    Question,
    Skill,
    SkillState,
    StudyNote,
    StudyNoteVersion,
)
from app.models.project import Project
from app.domains.bank.practice import bank_list_question_clause
from app.domains.learning.exposure import record_reference_exposure
from app.domains.project.context import PROFILE_LABELS, project_profile
from app.domains.project.memory import active_project_memories, memory_fact


def excerpt(kind, identifier, label, value, provenance):
    text = value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)
    return {"kind": kind, "id": identifier, "label": label, "text": text[:4000], "provenance": provenance}


async def visible_question(session, workspace_id, question_id):
    from app.domains.bank.practice import visible_question_workspace_clause

    return await session.scalar(select(Question).options(lazyload("*")).where(
        Question.id == question_id, visible_question_workspace_clause(workspace_id)))


async def topic_skills(session, topic):
    skills = (await session.execute(select(Skill.id, Skill.key, Skill.name))).all()
    return [row.id for row in skills if row.name in topic or re.search(
            r"(?<![a-z0-9])" + re.escape(row.key) + r"(?![a-z0-9])", topic, re.I)]


# 用户明确指向资料库（题库/面经/学习资料）时，聊天才能读取库内材料；避免普通讲解回合被无关条目污染。
LIBRARY_REFERENCE = re.compile(
    r"知识库|资料库|题库|面经|素材库|材料库|学习资料|复习资料|错题本|上传的?(?:文档|资料|文件|PDF|PPT)|interview sets?|question bank|knowledge base|my library|the library",
    re.I)
_LATIN_STOP = frozenset({
    "the", "an", "and", "or", "of", "for", "in", "on", "with", "what", "which", "who", "how", "why",
    "when", "where", "is", "are", "any", "all", "my", "me", "to", "have", "has", "related", "about",
    "interview", "question", "questions", "bank", "library", "set", "sets", "notes", "show", "list",
    "see", "look", "check", "please", "want", "need", "find", "there", "from", "do", "does", "can", "could",
})
_CJK_STOP = (
    "面试题", "面经", "题库", "知识库", "资料库", "素材库", "材料库", "学习资料", "复习资料", "错题本", "题目",
    "面试", "相关", "哪些", "什么", "有没有", "所有", "看看", "看下", "我的", "里面", "库里",
    "知识点", "问题", "帮我", "请教", "一下", "都有", "里的", "相关的",
    "里有什么", "里有哪些", "中有什么", "中有哪些", "都是什么", "有哪些",
    "列出", "列一下", "列一列", "想看", "里都", "中都", "关于", "围绕",
)

_EXPLICIT_SUBJECT = re.compile(r"(?:与|和|跟)\s*([^，。；！？,;!?\n]{1,100}?)\s*相关")
_INVENTORY_SUBJECT = re.compile(
    r"(?:关于|围绕)\s*(?P<zh>[^，。；！？,;!?\n]{1,100}?)\s*的(?:面试题|题目|问题|题)(?=$|[\s，。；！？,;!?])"
    r"|\b(?:what|which)\s+(?!(?:can|could|do|does|should|would|is|are)\b)"
    r"(?P<en>[^，。；！？,;!?\n]{1,100}?)\s+(?:interview\s+)?questions?\s+are\s+in\s+"
    r"(?:my|the)\s+(?:question bank|library)\b",
    re.I,
)
_INVENTORY_PREFIX = re.compile(
    r"\s*(?:(?:请|帮我|我的|题库|资料库|素材库|材料库|里|中|都|有哪些|有什么|列出|列一下|列一列|看看|看下|想看)\s*"
    r"|(?:please|list|show|me)\b\s*)*",
    re.I,
)


def _single_inventory_subject(question: str) -> re.Match[str] | None:
    matches = list(_INVENTORY_SUBJECT.finditer(question))
    if len(matches) != 1:
        return None
    match = matches[0]
    if not _INVENTORY_PREFIX.fullmatch(question[:match.start()]):
        return None
    return None if question[match.end():].strip(" \t\r\n，。；！？,;!?.") else match


def library_terms(question: str, skill_rows, skill_ids) -> list[str]:
    """检索词：命中的技能 key，拉丁词元，以及剔除指引词后的中文残片。"""
    terms = [row.key for row in skill_rows if row.id in skill_ids]
    bounded = _single_inventory_subject(question)
    subject = _EXPLICIT_SUBJECT.search(question) if bounded is None else None
    cleaned = bounded[bounded.lastgroup].strip() if bounded else (
        subject[1].strip() if subject else LIBRARY_REFERENCE.sub(" ", question))
    latin = [word for token in re.findall(r"[A-Za-z][A-Za-z0-9+#._-]{1,24}", cleaned)
             if len(word := token.lower().rstrip("._-")) >= 2 and word not in _LATIN_STOP]
    if bounded is None:
        for word in sorted(_CJK_STOP, key=len, reverse=True):
            cleaned = cleaned.replace(word, " ")
    cjk = re.findall(r"[\u4e00-\u9fff]{2,6}", cleaned)
    return list(dict.fromkeys([*terms, *latin, *cjk]))[:8]


class LibraryQuestion(TypedDict):
    id: int
    title: str
    difficulty: int
    topic: str
    tags: list[str]


class LibraryInventory(TypedDict):
    total: int
    items: list[LibraryQuestion]
    language: Locale


class LibraryRead(TypedDict):
    sources: list[dict]
    inventory: LibraryInventory | None


_LIST_QUESTIONS = re.compile(
    r"(?:有哪些|有什么|都是什么|列出|列一下|列一列|\blist\b|\bshow\b|\b(?:what|which) (?:interview )?questions?\b)", re.I)
_BANK_LIBRARY = re.compile(r"资料库|题库|素材库|材料库|\b(?:question bank|my library|the library)\b", re.I)
_QUESTION_COLLECTION = re.compile(r"题库|面试题|题目|\b(?:question bank|questions?)\b", re.I)
_ADDITIONAL_TASK = re.compile(
    r"讲解|解释|说明|讲讲|\b(?:explain|describe|clarify|summari[sz]e)\b"
    r"|(?:^|[，。；,;\n]|并(?:且)?|然后|再|顺便|同时)"
    r"\s*(?:(?:请你|请|帮我|先|也|逐题|简单|详细)\s*)*(?:分析|给出|回答|比较|总结|推荐)"
    r"|(?:^|[.,;\n]|\b(?:and|then|also)\b)\s*(?:(?:please|first|briefly|also)\s+)*"
    r"(?:answer|compare|recommend)\b",
    re.I,
)
_MAX_INVENTORY_QUESTIONS = 100


def is_library_inventory(question: str) -> bool:
    subject = _single_inventory_subject(question)
    actions = question
    if subject:
        start, end = subject.span(subject.lastgroup)
        actions = question[:start] + " " + question[end:]
    return bool(_BANK_LIBRARY.search(question) and _QUESTION_COLLECTION.search(question)
                and (_LIST_QUESTIONS.search(question) or (subject and subject.lastgroup == "en"))
                and not _ADDITIONAL_TASK.search(actions))


def inventory_language(question: str) -> Locale:
    return "zh-CN" if re.search(r"[\u3400-\u9fff]", question) else "en"


def inventory_reply(inventory: LibraryInventory, language: Locale) -> str:
    total, shown = inventory["total"], len(inventory["items"])
    key = "study.library_inventory_empty" if total == 0 else (
        "study.library_inventory_partial" if shown < total else "study.library_inventory_full"
    )
    return localized_message(key, language).format(total=total, shown=shown)


def _question_match_filters(terms, skill_ids):
    match = []
    if terms:
        match.append(or_(*[filter for term in terms for filter in (
            Question.title.icontains(term, autoescape=True),
            Question.topic.icontains(term, autoescape=True),
            cast(Question.keywords, Text).icontains(term, autoescape=True),
            cast(Question.tags, Text).icontains(term, autoescape=True),
        )]))
    if skill_ids:
        match.append(Question.skill_id.in_(skill_ids))
    return or_(*match) if match else None


def _set_titles(entry) -> list[str]:
    questions = entry.get("questions") if isinstance(entry, dict) else None
    if not isinstance(questions, list):
        return []
    return [
        str(question.get("title") or "")
        for question in questions
        if isinstance(question, dict)
    ]


def _ilike_pattern(term: str) -> str:
    escaped = term.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
    return f"%{escaped}%"


_INTERVIEW_SET_SQL = text(
    """
    WITH entries AS (
        SELECT
            i.id AS session_id,
            s.ord AS entry_ord,
            s.entry AS entry
        FROM import_sessions i
        CROSS JOIN LATERAL jsonb_array_elements(
            CASE
                WHEN jsonb_typeof(i.meta -> 'interview_sets') = 'array'
                THEN i.meta -> 'interview_sets'
                ELSE '[]'::jsonb
            END
        ) WITH ORDINALITY AS s(entry, ord)
        WHERE i.workspace_id = :ws_id
          AND jsonb_typeof(s.entry) = 'object'
    ),
    matched AS (
        SELECT session_id, entry_ord, entry
        FROM entries
        WHERE (
            cardinality(CAST(:patterns AS text[])) = 0
            OR EXISTS (
                SELECT 1
                FROM unnest(CAST(:patterns AS text[])) AS pat
                WHERE COALESCE(entry ->> 'title', '') ILIKE pat ESCAPE '\\'
                   OR COALESCE(entry ->> 'project_name', '') ILIKE pat ESCAPE '\\'
                   OR EXISTS (
                       SELECT 1
                       FROM jsonb_array_elements(
                           CASE
                               WHEN jsonb_typeof(entry -> 'questions') = 'array'
                               THEN entry -> 'questions'
                               ELSE '[]'::jsonb
                           END
                       ) AS q
                       WHERE jsonb_typeof(q) = 'object'
                         AND COALESCE(q ->> 'title', '') ILIKE pat ESCAPE '\\'
                   )
            )
        )
    )
    SELECT entry, COUNT(*) OVER () AS total_hits
    FROM matched
    ORDER BY session_id DESC, entry_ord DESC
    LIMIT 6
    """
)


async def library_sources(session, workspace_id, question, *, inventory: bool = False,
                          response_language: Locale | None = None) -> LibraryRead:
    """Collect bounded model evidence or a displayable question-bank result."""
    if not LIBRARY_REFERENCE.search(question):
        return {"sources": [], "inventory": None}
    skill_rows = (await session.execute(select(Skill.id, Skill.key, Skill.name))).all()
    skill_ids = {row.id for row in skill_rows if row.name in question or re.search(
        r"(?<![a-z0-9])" + re.escape(row.key) + r"(?![a-z0-9])", question, re.I)}
    terms = library_terms(question, skill_rows, skill_ids)
    sources: list[dict] = []

    clause = bank_list_question_clause(workspace_id)
    if not inventory and isinstance(session, AsyncSession):
        from app.ai.rag import current_retrieval_mode, retrieve_library_hybrid

        if current_retrieval_mode() != "lexical":
            return await retrieve_library_hybrid(
                session,
                workspace_id,
                question,
                terms=terms,
                skill_ids=skill_ids,
            )

    bank_query = select(Question).where(clause)
    match = _question_match_filters(terms, skill_ids)
    if match is not None:
        bank_query = bank_query.where(match)
    order = Question.id if terms else Question.id.desc()
    limit = _MAX_INVENTORY_QUESTIONS if inventory else (12 if terms else 6)
    page = (await session.execute(bank_query.add_columns(func.count().over()).options(lazyload("*"))
                                  .order_by(order).limit(limit))).all()
    bank_total = page[0][1] if page else 0
    rows = [row for row, _ in page]
    if inventory:
        items: list[LibraryQuestion] = [
            {"id": row.id, "title": row.title, "topic": row.topic,
             "difficulty": row.difficulty, "tags": (row.tags or [])[:6]}
            for row in rows
        ]
        summary = excerpt("library_summary", 0, "资料库检索结果", {
            "检索词": terms, "题库命中": bank_total, "题库展示": len(items),
        }, "scope")
        return {"sources": [summary], "inventory": {
            "total": bank_total, "items": items, "language": response_language or inventory_language(question),
        }}
    for row in rows:
        sources.append(excerpt("library_question", row.id, "资料库题目", {
            "题目": row.title, "题型": row.qtype, "难度": row.difficulty, "公司": row.company,
            "主题": row.topic, "标签": (row.tags or [])[:6], "来源": row.source_type,
        }, "question_material"))

    patterns = [_ilike_pattern(term) for term in terms]
    set_page = (await session.execute(
        _INTERVIEW_SET_SQL, {"ws_id": workspace_id, "patterns": patterns},
    )).all()
    set_total = int(set_page[0][1]) if set_page else 0
    for entry, _ in set_page:
        titles = _set_titles(entry)
        matched = [title for title in titles
                   if not terms or any(term.casefold() in title.casefold() for term in terms)]
        sources.append(excerpt("library_interview_set", entry.get("id") or entry.get("import_id"),
                               f"面经套题 · {entry.get('title') or ''}", {
                                   "套题": entry.get("title"), "项目": entry.get("project_name"),
                                   "题目数": len(titles), "命中题目": (matched or titles)[:8],
                               }, "imported_interview_notes"))

    note_body_expr = func.coalesce(StudyNoteVersion.plain_text, StudyNoteVersion.body)
    note_query = (
        select(
            StudyNote.id,
            StudyNote.title,
            StudyNote.updated_at,
            func.left(note_body_expr, 240),
            func.count().over(),
        )
        .join(StudyNoteVersion, StudyNoteVersion.id == StudyNote.current_version_id)
        .where(StudyNote.workspace_id == workspace_id)
    )
    if terms:
        note_query = note_query.where(
            or_(*[
                or_(
                    StudyNote.title.icontains(term, autoescape=True),
                    note_body_expr.icontains(term, autoescape=True),
                )
                for term in terms
            ])
        )
    note_page = (
        await session.execute(note_query.order_by(StudyNote.updated_at.desc(), StudyNote.id.desc()).limit(3))
    ).all()
    note_total = int(note_page[0][4]) if note_page else 0
    for note_id, note_title, updated_at, snippet, _ in note_page:
        sources.append(excerpt("library_note", note_id, f"学习资料 · {note_title}", {
            "笔记": note_title, "摘录": snippet, "更新于": updated_at.isoformat(),
        }, "learning_record"))

    summary = {"检索词": terms, "题库命中": bank_total, "面经套题命中": set_total,
               "学习资料命中": note_total}
    if not rows and not set_total and not note_total:
        summary["提示"] = "资料库中未找到与检索词匹配的条目。可以导入面经，或在题库添加相关题目后再问。"
    sources.insert(0, excerpt("library_summary", 0, "资料库检索结果", summary, "scope"))
    return {"sources": sources, "inventory": None}


async def current_skill_sources(session, workspace_id, skill_ids):
    if not skill_ids:
        return []
    rows = (await session.scalars(select(SkillState).where(
        SkillState.workspace_id == workspace_id, SkillState.skill_id.in_(skill_ids))
        .order_by(SkillState.skill_id))).all()
    return [excerpt("skill_state", row.id, f"当前画像 · {row.skill.name}", {
        "知识点 ID": row.skill_id, "证据状态": row.status, "证据数": row.evidence_coverage,
        "最近评估": row.last_assessed_at.isoformat() if row.last_assessed_at else None,
        "读取的版本": row.updated_at.isoformat(),
    }, "learning_record") for row in rows]


def completed_questions(workspace_id):
    return select(ExamQuestion).join(Exam, Exam.id == ExamQuestion.exam_id).where(
        Exam.workspace_id == workspace_id, Exam.status == Exam.STATUS_COMPLETED)


def assessment_sources(item):
    sources = []
    answer = item.answer
    snapshot = item.frozen_snapshot or item.creation_snapshot or {}
    submitted = snapshot.get("submitted_answer") or {}
    text = submitted.get("text_answer") or submitted.get("transcript")
    choice = submitted.get("choice_index")
    if answer and not submitted:
        text = answer.text_answer or answer.transcript
        choice = answer.choice_index
    if type(choice) is int:
        options = snapshot.get("options") or []
        text = options[choice] if 0 <= choice < len(options) else f"选项索引 {choice}"
    if text:
        sources.append(excerpt("user_answer", item.id, "当时提交的原答", text, "user_statement"))
    if answer and (answer.feedback or answer.points is not None):
        sources.append(excerpt("assessment", item.id, "该次作答的评价", {
            "得分": answer.points, "满分": answer.max_points, "结论": answer.verdict,
            "反馈": answer.feedback, "评价版本": answer.judge_version,
        }, "assessment"))
    return sources


async def entry_context(session, ws, body):
    context = {"source_type": body.source_type, "source_id": body.source_id, "topic": body.topic or "",
               "skill_ids": [], "sources": [], "target_role": ws.target_role}
    sources = context["sources"]
    question = None
    exam_item = None
    if body.source_type == "free":
        if body.source_id is not None:
            raise HTTPException(422, localized_message("errors.a_free_form_session_has_no_source_id"))
        if body.skill_id is not None:
            skill = await session.get(Skill, body.skill_id)
            if skill is None:
                raise HTTPException(404, localized_message("errors.knowledge_point_not_found"))
            context["skill_ids"] = [skill.id]
        elif body.topic:
            context["skill_ids"] = await topic_skills(session, body.topic)
    elif body.source_type == "task":
        task = await session.scalar(select(LearningTask).where(
            LearningTask.id == body.source_id, LearningTask.workspace_id == ws.id))
        if task is None:
            raise HTTPException(404, localized_message("errors.learning_task_not_found"))
        context["topic"] = task.title
        context["skill_ids"] = [task.skill_id] if task.skill_id else []
        sources.append(excerpt("task", task.id, task.title, {
            "知识点": task.skill.name if task.skill else None, "学习原因": task.why,
            "目标": task.source_criterion, "验收标准": task.acceptance}, "learning_record"))
        goals = (await session.scalars(select(LearningGoal).where(
            LearningGoal.workspace_id == ws.id, LearningGoal.source_task_id == task.id
        ).order_by(LearningGoal.id).limit(3))).all()
        for goal in goals:
            sources.append(excerpt("goal", goal.id, "学习目标", {
                "目标": goal.target_behavior, "成功标准": goal.success_criteria,
                "当前证据状态": goal.evidence_status}, "learning_record"))
            context["skill_ids"] = list(dict.fromkeys([*context["skill_ids"], *goal.skill_ids]))
        if task.source_exam_question_id:
            exam_item = await session.scalar(completed_questions(ws.id).where(
                ExamQuestion.id == task.source_exam_question_id))
    elif body.source_type == "exam_question":
        exam_item = await session.scalar(completed_questions(ws.id).where(ExamQuestion.id == body.source_id))
        if exam_item is None:
            raise HTTPException(404, localized_message("errors.graded_exam_question_not_found"))
    elif body.source_type == "question":
        question = await visible_question(session, ws.id, body.source_id)
        if question is None:
            raise HTTPException(404, localized_message("errors.question_not_found_362"))
        exam_item = await session.scalar(completed_questions(ws.id).where(
            ExamQuestion.question_id == question.id).order_by(Exam.completed_at.desc(), ExamQuestion.id.desc()).limit(1))
    if exam_item and question is None:
        question = await visible_question(session, ws.id, exam_item.question_id)
        if question is None:
            raise HTTPException(404, localized_message("errors.question_not_found_362"))
    if question:
        frozen = (exam_item.frozen_snapshot or exam_item.creation_snapshot or {}) if exam_item else {}
        title = frozen.get("title") or question.title
        context["question_id"] = question.id
        skill_id = frozen.get("skill_id") or question.skill_id
        if not context["skill_ids"] and skill_id:
            context["skill_ids"] = [skill_id]
        if not context["topic"]:
            context["topic"] = title
        sources.append(excerpt("question", question.id, "原题", {
            "题目": title, "选项": frozen.get("options", question.options)}, "question_material"))
        if exam_item:
            sources.extend(assessment_sources(exam_item))
            context["exam_question_id"] = exam_item.id
            if any(item["kind"] == "assessment" for item in sources):
                await record_reference_exposure(session, ws, question, source="study_chat_feedback")
    return context


async def project_sources(session, workspace_id, skill_ids, project_id, *, query: str = ""):
    query_stmt = select(Project).options(lazyload("*")).where(
        Project.workspace_id == workspace_id, Project.archived_at.is_(None))
    if project_id is not None:
        query_stmt = query_stmt.where(Project.id == project_id)
    projects = (await session.scalars(query_stmt.order_by(Project.id.desc()).limit(2))).all()
    if project_id is not None and not projects:
        raise HTTPException(404, localized_message("errors.project_not_found"))
    if len(projects) != 1:
        return []
    project = projects[0]
    sources = []
    profile = project_profile(project)
    for key in ("role", "responsibilities", "stack", "decisions"):
        if profile[key]:
            sources.append(excerpt(f"project_{key}", project.id, f"{project.name} · {PROFILE_LABELS[key]}",
                                   profile[key], "user_statement"))
    proj_memories = await active_project_memories(session, workspace_id, project.id)
    if query.strip() and len(proj_memories) > 2:
        from app.ai.memory.long_term.ranking import rank_memories_hybrid

        selected_memories = [row for row, _ in rank_memories_hybrid(proj_memories, query.strip())[:2]]
    else:
        selected_memories = list(reversed(proj_memories[-2:]))
    for memory in selected_memories:
        fact = memory_fact(memory)
        sources.append(excerpt("project_memory", memory.id, project.name + " · 已确认的报告摘录", {
            "记录": fact["text"][:1300], "版本": fact["source_revision"],
            "材料": [{k: str(item.get(k) or "")[:650] for k in ("path", "start_line", "end_line", "excerpt")}
                   for item in fact["excerpts"][:2]],
        }, "user_statement" if fact["user_corrected"] else "project_report"))
    return sources
