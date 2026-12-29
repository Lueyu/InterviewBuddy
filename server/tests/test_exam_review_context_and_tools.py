"""Tests for exam review frozen context, Tier-0 ReAct exam tools, and optional code IDE schema."""
from __future__ import annotations

from uuid import uuid4

import pytest
from app.ai.harness.tools.registry import AgentToolContext, get_agent_tool_registry
from app.db import get_session
from app.domains.assessment.exams.schemas import InterviewExamConfig, LiveExamQuestionSchema
from app.domains.assessment.exams.validator import validate_and_build_live_question_detailed
from app.domains.assessment.versions import question_snapshot
from app.domains.study.chat.ports import _compose_request
from app.domains.study.chat.turn_loader import _gather_sources, _load_turn
from app.domains.study.exam_context import load_exam_review_sources
from app.main import app
from app.models import Exam, ExamAnswer, ExamQuestion, Question, Skill, StudyMessage, Workspace
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select


async def _seed_graded_exam(db_session, workspace: Workspace) -> tuple[Exam, ExamQuestion]:
    skill = await db_session.scalar(select(Skill).limit(1))
    if skill is None:
        skill = Skill(key="async-concurrency", name="异步并发与限流")
        db_session.add(skill)
        await db_session.flush()

    q = Question(
        short_code=f"CODE-{uuid4().hex[:6].upper()}",
        workspace_id=workspace.id,
        title="实现异步滑动窗口限流器 SlidingWindowLimiter",
        qtype="code",
        topic="async-concurrency",
        skill_id=skill.id,
        difficulty=4,
        answer_html="<p>使用 time.monotonic() + deque + asyncio.Lock 实现。</p>",
        rubric={"max_points": 5.0, "points": [{"title": "单调时钟与并发安全", "keywords": ["monotonic", "Lock"]}]},
        tags=["code", "ai_live"],
        generation_meta={
            "source": "ai_live",
            "code_language": "python",
            "starter_code": "class SlidingWindowLimiter:\n    async def allow(self, key: str) -> bool:\n        pass",
        },
    )
    q.skill = skill
    db_session.add(q)
    await db_session.flush()

    snap = question_snapshot(q)
    exam = Exam(
        workspace_id=workspace.id,
        title="Agent 工程并发诊断卷",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=40.0,
        total_points=5.0,
        gained_points=2.0,
        summary={"overall": {"weak": ["异步并发与限流"]}},
    )
    db_session.add(exam)
    await db_session.flush()

    eq = ExamQuestion(
        exam_id=exam.id,
        question_id=q.id,
        order_no=1,
        creation_snapshot=snap,
        frozen_snapshot=snap,
    )
    db_session.add(eq)
    await db_session.flush()

    ans = ExamAnswer(
        exam_question_id=eq.id,
        text_answer="now = time.time()\nreturn True",
        points=2.0,
        max_points=5.0,
        verdict="WRONG",
        judge_version="judge-v2",
        feedback={
            "judge_reasoning": "使用了 time.time() 且缺少 asyncio.Lock",
            "missed_points": [{"title": "单调时钟 monotonic"}, {"title": "协程互斥锁 asyncio.Lock"}],
            "criterion_scores": [
                {
                    "criterion_id": "c1",
                    "title": "时间窗口裁剪",
                    "score": 1.0,
                    "max_score": 2.5,
                    "why_not_higher": "使用了 time.time() 易受系统校时回拨",
                    "answer_quotes": ["now = time.time()"],
                }
            ],
        },
    )
    db_session.add(ans)
    await db_session.commit()
    return exam, eq


@pytest.mark.asyncio
async def test_exam_review_sources_and_react_tools_workspace_isolated(db_session, test_workspace):
    exam, _ = await _seed_graded_exam(db_session, test_workspace)

    other_ws = Workspace(slug="other-" + uuid4().hex[:8], name="Other", is_demo=False)
    db_session.add(other_ws)
    await db_session.commit()

    try:
        # Whole exam + focused question sources preserve user_statement vs assessment provenance
        sources = await load_exam_review_sources(
            db_session, test_workspace.id, exam.id, order_no=1, rubric_criterion="时间窗口裁剪"
        )
        kinds = {s["kind"]: s for s in sources}
        assert "exam_report" in kinds
        assert "exam_question_stem" in kinds
        assert kinds["exam_report"]["id"] == exam.id
        assert all(f"#{exam.id}" not in source["label"] for source in sources)
        assert "第 1 题" in kinds["exam_question_stem"]["label"]
        assert kinds["exam_user_answer"]["provenance"] == "user_statement"
        assert "time.time()" in kinds["exam_user_answer"]["text"]
        assert kinds["exam_question_assessment"]["provenance"] == "assessment"
        assert "NOT_EXECUTED" in kinds["exam_question_assessment"]["text"]
        assert "时间窗口裁剪" in kinds["exam_question_assessment"]["text"]

        # Cross-workspace isolation returns empty
        leaked = await load_exam_review_sources(db_session, other_ws.id, exam.id, order_no=1)
        assert leaked == []

        # Tier-0 generic ReAct tools (`query_resources` + `get_resource` on `kind="exam"`) are registered and workspace-isolated
        registry = get_agent_tool_registry(include_proposal_tools=False)
        assert "query_resources" in registry
        assert "get_resource" in registry

        ctx_own = AgentToolContext(workspace_id=test_workspace.id)
        ctx_other = AgentToolContext(workspace_id=other_ws.id)

        list_spec = registry["query_resources"]
        listed = await list_spec.handler(db_session, ctx_own, list_spec.args_model(kind="exam"))
        assert listed["ok"] is True
        assert any(item["exam_id"] == exam.id for item in listed["items"])

        listed_other = await list_spec.handler(db_session, ctx_other, list_spec.args_model(kind="exam"))
        assert listed_other["items"] == []

        detail_spec = registry["get_resource"]
        detail = await detail_spec.handler(
            db_session, ctx_own, detail_spec.args_model(kind="exam", id=f"{exam.id}:1")
        )
        assert detail["ok"] is True
        exam_item = detail["item"]
        assert exam_item["user_answer_provenance"] == "user_statement"
        assert exam_item["question"]["code_language"] == "python"
        assert "SlidingWindowLimiter" in (exam_item["question"]["starter_code"] or "")

        missing_q = await detail_spec.handler(
            db_session, ctx_own, detail_spec.args_model(kind="exam", id=f"{exam.id}:9")
        )
        assert missing_q["ok"] is False
        assert missing_q["error_code"] == "RESOURCE_NOT_FOUND"

        forbidden = await detail_spec.handler(
            db_session, ctx_other, detail_spec.args_model(kind="exam", id=str(exam.id))
        )
        assert forbidden["ok"] is False
        assert forbidden["error_code"] == "RESOURCE_NOT_FOUND"
    finally:
        await db_session.delete(other_ws)
        await db_session.commit()


@pytest.mark.asyncio
async def test_study_chat_binds_exam_and_injects_into_turn_without_polluting_prefix(
    db_session, test_workspace, enrolled_default_owner, monkeypatch
):
    exam, _ = await _seed_graded_exam(db_session, test_workspace)
    monkeypatch.setattr("app.api.v1.study_chat.generate_reply", lambda *a, **kw: None)

    async def _override_session():
        yield db_session

    app.dependency_overrides[get_session] = _override_session
    headers = {
        "Authorization": f"Bearer {enrolled_default_owner}",
        "X-Workspace": test_workspace.slug,
    }
    try:
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as client:
            created = await client.post(
                "/api/v1/study/sessions",
                json={"source_type": "free", "active_exam_id": exam.id},
                headers=headers,
            )
            assert created.status_code == 201
            sid = created.json()["id"]
            assert created.json()["context"]["active_exam_id"] == exam.id

            # Turn 1: explicit turn-scoped exam_question context_attachment -> eager sources + user provenance, NO sticky session binding
            sent = await client.post(
                f"/api/v1/study/sessions/{sid}/messages",
                json={
                    "request_id": f"req-{uuid4().hex[:8]}",
                    "content": "帮我复盘第 1 题的代码失分原因",
                    "context_attachments": [
                        {
                            "id": f"exam-q:{exam.id}:1",
                            "kind": "exam_question",
                            "ref_id": f"{exam.id}:1",
                            "label": "第 1 题 · 代码复盘",
                            "meta": {
                                "exam_id": exam.id,
                                "order_no": 1,
                                "rubric_criterion": "时间窗口裁剪",
                            },
                            "pinned": False,
                        }
                    ],
                    "viewport_exam_id": exam.id,
                    "review_mode": "socratic",
                },
                headers=headers,
            )
            assert sent.status_code == 202
            reply_id = sent.json()["assistant_message_id"]

            # Load turn 1 & gather sources -> frozen exam evidence and volatile turn_directives injected
            coach: dict = {}
            trace: dict = {}
            turn = await _load_turn(db_session, reply_id, 1, coach, trace)
            assert turn is not None
            assert turn["exam_review"]["exam_id"] == exam.id
            assert turn["exam_review"]["order_no"] == 1
            assert turn["exam_review"]["review_mode"] == "socratic"

            async def _noop_save(_stage):
                return None

            await _gather_sources(db_session, turn, 10.0, _noop_save)
            assert any(s["kind"] == "exam_user_answer" for s in turn["sources"])
            assert trace["exam_context"]["exam_id"] == exam.id
            assert trace["exam_context"]["injected_count"] == 4

            _compose_request(turn, trace, "zh-CN")
            directives = turn["request_data"].get("turn_directives") or {}
            assert "exam_review_directive" in directives
            assert "Socratic" in directives["exam_review_directive"]
            assert "时间窗口裁剪" in directives["exam_review_directive"]
            assert f"Exam #{exam.id}" not in directives["exam_review_directive"]
            # Static system instruction stays free of volatile exam IDs for Prefix KV-Cache
            assert f"Exam #{exam.id}" not in turn["instruction"]

            # Complete Turn 1 assistant message so Turn 2 is not rejected as 409 concurrent turn
            reply1_row = await db_session.get(StudyMessage, reply_id)
            assert reply1_row is not None
            reply1_row.status = "completed"
            reply1_row.content = "已精讲第 1 题"
            await db_session.commit()

            # Turn 2: plain follow-up WITHOUT context_attachments (even with viewport_exam_id open) ->
            # NO eager exam report injection; lightweight ambient_exam_ref pointer ONLY
            sent2 = await client.post(
                f"/api/v1/study/sessions/{sid}/messages",
                json={
                    "request_id": f"req-{uuid4().hex[:8]}",
                    "content": "顺便问一下，Redis 哨兵选举的脑裂怎么防止？",
                    "viewport_exam_id": exam.id,
                    "review_mode": "socratic",
                },
                headers=headers,
            )
            assert sent2.status_code == 202
            reply2_id = sent2.json()["assistant_message_id"]
            turn2 = await _load_turn(db_session, reply2_id, 1, {}, {})
            assert turn2 is not None
            assert turn2["exam_review"] is None
            assert turn2["ambient_exam_ref"]["exam_id"] == exam.id
            assert turn2["ambient_exam_ref"]["source"] == "split_pane_open"
            await _gather_sources(db_session, turn2, 10.0, _noop_save)
            assert not any(s["kind"] in ("exam_report", "exam_user_answer") for s in turn2["sources"])
            _compose_request(turn2, {}, "zh-CN")
            d2 = turn2["request_data"].get("turn_directives") or {}
            assert "exam_review_directive" not in d2
            assert "ambient_exam_directive" in d2
            assert turn2["instruction"] == turn["instruction"]

            # Session fetch returns user message provenance context_attachments on Turn 1, empty on Turn 2
            sess_res = await client.get(f"/api/v1/study/sessions/{sid}", headers=headers)
            assert sess_res.status_code == 200
            user_msgs = [m for m in sess_res.json()["messages"] if m["role"] == "user"]
            assert len(user_msgs) == 2
            assert user_msgs[0]["context_attachments"][0]["kind"] == "exam_question"
            assert not user_msgs[1].get("context_attachments")
    finally:
        app.dependency_overrides.pop(get_session, None)


def test_code_question_schema_optional_language_and_starter_backward_compat():
    cfg = InterviewExamConfig(mode="test", source="ai_live", question_mix={"code": 1}, topic="concurrency")

    # Legacy item without code_language / starter_code remains 100% valid
    legacy = {
        "format": "code",
        "title": "请实现一个线程安全 LRU 缓存类",
        "difficulty": 4,
        "rubric_points": [{"title": "O(1) 操作", "detail": "双向链表+哈希表", "keywords": ["OrderedDict"]}],
        "reference_answer": "使用 OrderedDict 实现 O(1) get/put。",
    }
    out_legacy = validate_and_build_live_question_detailed(
        legacy, workspace_id=1, skill=None, config=cfg, model_name="test-model"
    )
    assert out_legacy.question is not None
    assert "code_language" not in (out_legacy.question.generation_meta or {})

    # New item with code_language + starter_code preserves both in generation_meta & snapshot
    rich = {
        **legacy,
        "code_language": "TypeScript",
        "starter_code": "export class LRUCache<K, V> {\n  constructor(private cap: number) {}\n}",
    }
    schema_obj = LiveExamQuestionSchema.model_validate(rich)
    assert schema_obj.code_language == "TypeScript"
    out_rich = validate_and_build_live_question_detailed(
        rich, workspace_id=1, skill=None, config=cfg, model_name="test-model"
    )
    assert out_rich.question is not None
    out_rich.question.id = 42
    assert out_rich.question.generation_meta["code_language"] == "typescript"
    assert "LRUCache" in out_rich.question.generation_meta["starter_code"]
    snap = question_snapshot(out_rich.question)
    assert snap["code_language"] == "typescript"
    assert "LRUCache" in snap["starter_code"]


@pytest.mark.asyncio
async def test_multi_question_exam_review_exposes_answer_status_and_per_question_fetch_protocol(
    db_session, test_workspace
):
    """Regression: whole-exam review must never mislead the LLM into claiming Q2..QN answers were not saved."""
    import json

    skill = await db_session.scalar(select(Skill).limit(1))
    if skill is None:
        skill = Skill(key="rag-retrieval", name="RAG 检索与重排")
        db_session.add(skill)
        await db_session.flush()

    q1 = Question(
        short_code=f"MC-{uuid4().hex[:6].upper()}",
        workspace_id=test_workspace.id,
        title="多选：混合检索常见召回组件",
        qtype="multi_choice",
        topic="rag",
        skill_id=skill.id,
        difficulty=3,
        options=["BM25 词法召回", "稠密向量召回", "RRF 融合排序"],
        rubric={"max_points": 5.0, "answer_indices": [0, 1, 2]},
    )
    q2 = Question(
        short_code=f"OP-{uuid4().hex[:6].upper()}",
        workspace_id=test_workspace.id,
        title="简答：如何防止 Agent 工具调用死循环并保证预算收口",
        qtype="open",
        topic="harness",
        skill_id=skill.id,
        difficulty=4,
        answer_html="<p>使用外层墙钟与 token 熔断器，预留收尾预算。</p>",
        rubric={"max_points": 5.0, "points": [{"title": "外层物理兜底"}]},
    )
    q3 = Question(
        short_code=f"CP-{uuid4().hex[:6].upper()}",
        workspace_id=test_workspace.id,
        title="案例：设计多租户隔离方案",
        qtype="case_proposal",
        topic="sys",
        skill_id=skill.id,
        difficulty=4,
        rubric={"max_points": 5.0, "points": [{"title": "租户边界与数据隔离"}]},
    )
    q4 = Question(
        short_code=f"UN-{uuid4().hex[:6].upper()}",
        workspace_id=test_workspace.id,
        title="简答：未作答对比题",
        qtype="open",
        topic="sys",
        skill_id=skill.id,
        difficulty=3,
        rubric={"max_points": 5.0, "points": [{"title": "核心要点"}]},
    )
    for q in (q1, q2, q3, q4):
        q.skill = skill
        db_session.add(q)
    await db_session.flush()

    exam = Exam(
        workspace_id=test_workspace.id,
        title="五题混合诊断回归卷",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=27.8,
        total_points=20.0,
        gained_points=5.56,
        summary={"overall": {"weak": ["RAG 检索与重排"]}},
    )
    db_session.add(exam)
    await db_session.flush()

    eq1 = ExamQuestion(exam_id=exam.id, question_id=q1.id, order_no=1, frozen_snapshot=question_snapshot(q1))
    eq2 = ExamQuestion(exam_id=exam.id, question_id=q2.id, order_no=2, frozen_snapshot=question_snapshot(q2))
    # Q3 only stores structured case_proposal sections inside frozen_snapshot.submitted_answer (no ExamAnswer row)
    snap3 = question_snapshot(q3)
    snap3["submitted_answer"] = {
        "choice_index": None,
        "text_answer": None,
        "structured_answer": {
            "framework": "mece_case",
            "sections": [{"key": "s1", "title": "租户边界", "body": "按 workspace_id 强校验并用 RLS 隔离"}],
        },
        "transcript": None,
    }
    eq3 = ExamQuestion(exam_id=exam.id, question_id=q3.id, order_no=3, frozen_snapshot=snap3)
    eq4 = ExamQuestion(exam_id=exam.id, question_id=q4.id, order_no=4, frozen_snapshot=question_snapshot(q4))
    db_session.add_all([eq1, eq2, eq3, eq4])
    await db_session.flush()

    db_session.add_all([
        ExamAnswer(
            exam_question_id=eq1.id,
            structured_answer={"choice_indices": [0, 1]},
            points=2.5,
            max_points=5.0,
            verdict="PARTIAL",
            feedback={"missed_points": [{"title": "漏选 C: RRF 融合排序"}]},
        ),
        ExamAnswer(
            exam_question_id=eq2.id,
            text_answer="我在外层设置了墙钟超时和总 token 熔断，并单独保留 20% 收尾预算用于总结证据。",
            points=3.06,
            max_points=5.0,
            verdict="PARTIAL",
            feedback={
                "missed_points": [{"title": "缺少幂等键与退避重试"}],
                "criterion_scores": [
                    {"criterion_id": "c1", "title": "预算熔断", "score": 3.06, "max_score": 5.0}
                ],
            },
        ),
    ])
    await db_session.commit()

    # 1. Whole-exam review sources (order_no=None) expose has_user_answer, preview, detail_resource_id, and fetch hint
    whole_sources = await load_exam_review_sources(db_session, test_workspace.id, exam.id, order_no=None)
    assert len(whole_sources) == 1
    overview = json.loads(whole_sources[0]["text"])
    assert f"id='{exam.id}:<order_no>'" in overview["detail_fetch_hint"]
    by_order = {item["order_no"]: item for item in overview["questions"]}
    assert by_order[1]["has_user_answer"] is True
    assert "BM25" in by_order[1]["user_answer_preview"]
    assert by_order[2]["has_user_answer"] is True
    assert "墙钟超时" in by_order[2]["user_answer_preview"]
    assert by_order[2]["detail_resource_id"] == f"{exam.id}:2"
    assert by_order[3]["has_user_answer"] is True
    assert "workspace_id" in by_order[3]["user_answer_preview"]
    assert by_order[4]["has_user_answer"] is False
    assert by_order[4]["user_answer_preview"] == ""

    # 2. Bare get_resource(kind="exam", id="<exam_id>") warns Q1-only expansion & guides parallel <exam_id>:<order_no>
    registry = get_agent_tool_registry(include_proposal_tools=False)
    detail_spec = registry["get_resource"]
    ctx_own = AgentToolContext(workspace_id=test_workspace.id)

    bare = await detail_spec.handler(db_session, ctx_own, detail_spec.args_model(kind="exam", id=str(exam.id)))
    assert bare["ok"] is True
    bare_item = bare["item"]
    assert bare_item["question"]["order_no"] == 1
    assert "hint" in bare_item
    assert f"{exam.id}:2" in bare_item["hint"]
    assert f"{exam.id}:3" in bare_item["hint"]
    assert "has_user_answer" in bare_item["hint"]

    # 3. Fetching Q2, Q3, Q4 by "<exam_id>:<order_no>" returns full user answers & honest unanswered status
    q2_res = await detail_spec.handler(db_session, ctx_own, detail_spec.args_model(kind="exam", id=f"{exam.id}:2"))
    assert q2_res["ok"] is True
    assert "墙钟超时" in q2_res["item"]["question"]["user_answer"]
    assert q2_res["item"]["question"]["criterion_scores"][0]["title"] == "预算熔断"

    q3_res = await detail_spec.handler(db_session, ctx_own, detail_spec.args_model(kind="exam", id=f"{exam.id}:3"))
    assert q3_res["ok"] is True
    assert "【租户边界】" in q3_res["item"]["question"]["user_answer"]
    assert "RLS" in q3_res["item"]["question"]["user_answer"]

    q4_res = await detail_spec.handler(db_session, ctx_own, detail_spec.args_model(kind="exam", id=f"{exam.id}:4"))
    assert q4_res["ok"] is True
    assert q4_res["item"]["question"]["user_answer"] == "（本题未作答）"

    # 4. Dynamic exam_review_directive instructs model on <exam_id>:<order_no> without leaking into static prefix
    turn = {
        "session_id": 1,
        "action": "explain",
        "question": "请帮我逐题精讲整份试卷",
        "sources": whole_sources,
        "exam_review": {"exam_id": exam.id, "order_no": None, "review_mode": "direct", "rubric_criterion": None},
        "coach": {},
        "history": [],
    }
    _compose_request(turn, {}, "zh-CN")
    directive = (turn["request_data"].get("turn_directives") or {}).get("exam_review_directive") or ""
    assert f"get_resource(kind='exam', id='{exam.id}:<order_no>')" in directive
    assert f"Exam #{exam.id}" not in directive
    assert f"id='{exam.id}:<order_no>'" not in turn["instruction"]
    assert f"Exam #{exam.id}" not in turn["instruction"]


def test_format_user_answer_fill_blank_spot_bug_falsy_choice_and_case_fallbacks():
    """Verify edge-case parity across fill_blank, spot_bug, falsy choice_index=0, and case_proposal."""
    from types import SimpleNamespace
    from app.domains.study.exam_context import _format_user_answer, _summarize_user_answer

    def _eq(qtype, options=None, answer=None, frozen_sub=None):
        q = SimpleNamespace(qtype=qtype, options=options or [], rubric={}, answer_html=None, skill_id=None)
        snap = {"qtype": qtype, "options": options or []}
        if frozen_sub is not None:
            snap["submitted_answer"] = frozen_sub
        return SimpleNamespace(id=1, order_no=1, question_id=1, question=q, answer=answer, frozen_snapshot=snap, creation_snapshot=None)

    # Skipped fill_blank submitted by web UI as ["", "   "] must stay unanswered
    skipped_fb = _eq("fill_blank", frozen_sub={"choice_index": None, "text_answer": None, "structured_answer": {"blanks": ["", "   "]}, "transcript": None})
    assert _format_user_answer(skipped_fb) == "（本题未作答）"
    assert _summarize_user_answer(skipped_fb) == (False, "")

    # Partial fill_blank strips whitespace slots cleanly
    partial_fb = _eq("fill_blank", frozen_sub={"choice_index": None, "text_answer": None, "structured_answer": {"blanks": ["BM25", "   "]}, "transcript": None})
    assert _format_user_answer(partial_fb) == "填空作答：空1: BM25 | 空2: (空)"
    assert _summarize_user_answer(partial_fb)[0] is True

    # Falsy choice_index=0 in frozen_snapshot must not fall back to stale answer choice_index=1
    stale_ans = SimpleNamespace(choice_index=1, text_answer="old", structured_answer=None, transcript=None)
    falsy_zero = _eq("mcq", options=["零号选项", "一号选项"], answer=stale_ans, frozen_sub={"choice_index": 0, "text_answer": "", "structured_answer": None, "transcript": None})
    assert _format_user_answer(falsy_zero) == "所选项：A. 零号选项"

    # spot_bug with choice_index=0 and reason mirrored into text_answer must not duplicate reason
    spot_ans = SimpleNamespace(choice_index=0, text_answer="缺少幂等键", structured_answer={"choice_index": 0, "reason": "缺少幂等键"}, transcript=None)
    spot_eq = _eq("spot_bug", options=["第 12 行漏了锁", "第 20 行空指针"], answer=spot_ans)
    spot_out = _format_user_answer(spot_eq)
    assert "所选项：A. 第 12 行漏了锁" in spot_out
    assert spot_out.count("缺少幂等键") == 1

    # case_proposal legacy content field + empty sections falling back to transcript
    legacy_case = _eq("case_proposal", frozen_sub={"choice_index": None, "text_answer": None, "structured_answer": {"sections": [{"title": "方案", "content": "分片隔离"}]}, "transcript": None})
    assert "【方案】\n分片隔离" == _format_user_answer(legacy_case)

    empty_sec_transcript = _eq("case_proposal", frozen_sub={"choice_index": None, "text_answer": None, "structured_answer": {"sections": [{"title": "方案", "body": ""}]}, "transcript": "口述思路"})
    assert _format_user_answer(empty_sec_transcript) == "语音转写原答：口述思路"
