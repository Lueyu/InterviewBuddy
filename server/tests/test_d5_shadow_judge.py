"""Wave 4 D5 Read-Only Shadow Judge tests & localized CONFIG_CHANGED / NON_OFFICIAL verification."""
from __future__ import annotations

import json
import secrets
from pathlib import Path

import httpx
import pytest
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.db import get_session
from app.platform.i18n.core import message as localized_message
from app.main import app
from app.models import (
    Evidence,
    Exam,
    ExamAnswer,
    ExamQuestion,
    Question,
    ScoringRun,
    Skill,
    SkillState,
)
from app.ai.eval.rubric_contract import JUDGE_VERSION, compile_rubric
from app.domains.assessment.versions import mcq_rubric
from app.domains.assessment.grading.shadow_service import main as shadow_cli_main
from app.domains.assessment.grading.shadow_service import run_shadow_exam_review
from credential_fixtures import enroll_token
from model_transport_fixtures import install_model_transport


def _mock_judge_response(prompt_payload: dict, *, score_value: int = 3) -> dict:
    quote = (prompt_payload.get("answer") or "default quote").strip()
    rubric = prompt_payload["rubric"]
    criteria = rubric.get("criteria") or [{"criterion_id": "c1", "title": "Core accuracy"}]
    rows = []
    for c in criteria:
        cid = c["criterion_id"]
        rows.append(
            {
                "criterion_id": cid,
                "score": score_value,
                "max_score": 4,
                "answer_quotes": [quote] if score_value > 0 else [],
                "satisfied_anchors": [f"{cid}:{score_value}"],
                "missing_points": [] if score_value == 4 else ["Missing edge detail"],
                "reasoning_summary": f"Shadow judge verified {cid} at level {score_value}.",
                "why_not_higher": "Acceptable reference baseline.",
            }
        )
    return {
        "question_id": prompt_payload["question_id"],
        "answer_revision_id": prompt_payload["answer_revision_id"],
        "rubric_version": prompt_payload["rubric_version"],
        "judge_version": prompt_payload["judge_version"],
        "criterion_scores": rows,
        "critical_errors": [],
        "strengths": ["Clear core workflow"],
        "improvements": [],
    }


async def _seed_exam(db_session, test_workspace, *, status: str = Exam.STATUS_COMPLETED, run_mode: str = "OFFICIAL", old_fingerprint: str | None = None, include_frozen: bool = True):
    skill = Skill(
        key=f"d5_skill_{secrets.token_hex(4)}",
        name="Durable Distributed Recovery",
    )
    db_session.add(skill)
    await db_session.flush()

    q1 = Question(
        workspace_id=test_workspace.id,
        short_code=f"D5Q-{secrets.token_hex(3)}",
        title="PG Outbox Replay Before Lease Renewal",
        qtype="open",
        topic="harness",
        skill_id=skill.id,
        difficulty=3,
        rubric={
            "max_points": 10.0,
            "points": [
                {
                    "title": "Transactional outbox durability",
                    "detail": "Outbox written atomically inside TX and prefetched before lease renewal.",
                }
            ],
        },
        answer_html="Write step_outbox before commit and prefetch uncommitted outbox before lease renewal.",
    )
    q2 = Question(
        workspace_id=test_workspace.id,
        short_code=f"D5MCQ-{secrets.token_hex(3)}",
        title="Idempotency Key Semantics",
        qtype="mcq",
        topic="sys",
        skill_id=skill.id,
        difficulty=2,
        options=["Ignore duplicates", "Unique constraint + replay prior result", "Retry blindly"],
        rubric={"answer_index": 1, "max_points": 5.0},
        answer_html="Unique constraint + replay prior result",
    )
    db_session.add_all([q1, q2])
    await db_session.flush()

    compiled_q1_rubric = compile_rubric(q1.rubric, question_id=q1.id, title=q1.title, skill_ids=[skill.id], reference_answer=q1.answer_html)
    compiled_q2_rubric = mcq_rubric(q2.rubric, q2.options)

    skill_state = SkillState(
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        estimated_level=3.0,
        confidence=0.8,
        evidence_coverage=2,
        status=SkillState.STATUS_MEETS_TARGET,
    )
    evidence = Evidence(
        short_code=f"EV-D5-{secrets.token_hex(3)}",
        workspace_id=test_workspace.id,
        skill_id=skill.id,
        kind="EXAM_ANSWER",
        title="Original Exam Evidence",
        grade="HIGH",
        support=0.6,
        source_ref=f"exam_q:{q1.id}",
    )
    exam = Exam(
        workspace_id=test_workspace.id,
        title="Wave 4 D5 Shadow Judge Test Exam",
        kind=Exam.KIND_DIAGNOSIS,
        status=status,
        score=60.0,
        total_points=15.0,
        gained_points=9.0,
        summary={"official_marker": "keep-intact"},
    )
    db_session.add_all([skill_state, evidence, exam])
    await db_session.flush()

    run = ScoringRun(
        exam_id=exam.id,
        workspace_id=test_workspace.id,
        generation=1,
        mode=run_mode,
        status="SUCCEEDED",
        model_fingerprint=old_fingerprint or "stale-fp-v0",
        judge_version="judge-legacy-v0" if old_fingerprint else JUDGE_VERSION,
        input_hash="bench-input-hash-d5",
    )
    db_session.add(run)
    await db_session.flush()
    exam.active_scoring_run_id = run.id

    ans1_text = "Write assessment_step_outbox atomically inside the TX and replay uncommitted outbox before lease renewal."
    eq1 = ExamQuestion(
        exam_id=exam.id,
        question_id=q1.id,
        order_no=1,
        frozen_snapshot={
            "question_id": q1.id,
            "short_code": q1.short_code,
            "title": q1.title,
            "qtype": q1.qtype,
            "rubric": compiled_q1_rubric,
            "skill_name": skill.name,
            "skill_key": skill.key,
            "submitted_answer": {"text_answer": ans1_text},
        }
        if include_frozen
        else None,
    )
    eq2 = ExamQuestion(
        exam_id=exam.id,
        question_id=q2.id,
        order_no=2,
        frozen_snapshot={
            "question_id": q2.id,
            "short_code": q2.short_code,
            "title": q2.title,
            "qtype": q2.qtype,
            "options": q2.options,
            "rubric": compiled_q2_rubric,
            "skill_name": skill.name,
            "skill_key": skill.key,
            "submitted_answer": {"choice_index": 1},
        }
        if include_frozen
        else None,
    )
    db_session.add_all([eq1, eq2])
    await db_session.flush()

    a1 = ExamAnswer(
        exam_question_id=eq1.id,
        text_answer=ans1_text,
        points=4.0,
        max_points=10.0,
        verdict="WRONG",
        judge_version="rule-v1",
        feedback={"judge_reasoning": "Historical lower score"},
    )
    a2 = ExamAnswer(
        exam_question_id=eq2.id,
        choice_index=1,
        points=5.0,
        max_points=5.0,
        verdict="CORRECT",
        judge_version="rule-v2",
        feedback={},
    )
    db_session.add_all([a1, a2])
    await db_session.commit()
    return exam, q1, eq1, a1, skill_state, evidence


@pytest.mark.asyncio
async def test_shadow_review_api_read_only_on_config_changed_exam(
    db_session,
    test_workspace,
    secrets_key,
    synthetic_model_dns,
    mock_private_billing,
    monkeypatch,
):
    from app.api import rate_limits as gate

    cfg_settings = get_settings()
    token = secrets.token_urlsafe(32)
    monkeypatch.setattr(cfg_settings, "api_token", token)
    await enroll_token(db_session, token, test_workspace.slug)

    exam, q1, _eq1, a1, skill_state, evidence = await _seed_exam(
        db_session,
        test_workspace,
        status=Exam.STATUS_COMPLETED,
        run_mode="OFFICIAL",
        old_fingerprint="legacy-old-model-fp",
    )

    monkeypatch.setattr(cfg_settings, "default_workspace_slug", test_workspace.slug)

    async def _fake_runtime(session, ws_id, *, require_consent=False):
        return (
            {
                "provider": "deepseek",
                "model": "deepseek-chat",
                "api_key": "sk-test-shadow-d5",
                "base_url": "https://api.deepseek.com/v1",
                "enabled": True,
                "consent": True,
            },
            "deepseek-chat",
            "deepseek",
        )

    monkeypatch.setattr("app.domains.assessment.runtime_cfg.runtime_config", _fake_runtime)

    judge_calls = 0

    def transport_handler(request: httpx.Request) -> httpx.Response:
        nonlocal judge_calls
        judge_calls += 1
        req_json = json.loads(request.content)
        prompt_payload = json.loads(req_json["messages"][-1]["content"])
        body = _mock_judge_response(prompt_payload, score_value=4)
        payload = {
            "id": "shadow-cmp-1",
            "model": "deepseek-chat",
            "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}}],
            "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
        }
        return httpx.Response(200, json=payload)

    install_model_transport(monkeypatch, httpx.MockTransport(transport_handler))

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(gate, "SessionLocal", factory)

    async def override_db():
        async with factory() as s:
            yield s

    monkeypatch.setitem(app.dependency_overrides, get_session, override_db)

    async with httpx.AsyncClient(
        transport=httpx.ASGITransport(app=app),
        base_url="http://test/api/v1",
        headers={"X-Api-Token": token, "X-Workspace": test_workspace.slug, "Accept-Language": "zh-CN"},
    ) as client:
        resp = await client.post(
            f"/exams/{exam.id}/shadow-review",
            json={"route": "default", "use_cache": False},
        )
        assert resp.status_code == 200, resp.text
        data = resp.json()
        assert data["mode"] == "READ_ONLY_SHADOW"
        assert data["official_unchanged"] is True
        assert data["config_changed_detected"] is True
        assert data["non_official_source"] is False
        assert data["metrics"]["question_count"] == 2
        assert data["metrics"]["shadow_total_points"] == 15.0
        assert data["metrics"]["official_total_points"] == 9.0
        assert data["questions"][0]["delta_points"] == 6.0
        assert data["questions"][0]["official_verdict"] == "WRONG"
        assert data["questions"][0]["shadow_verdict"] == "CORRECT"

        hist = await client.get(f"/exams/{exam.id}/shadow-reviews")
        assert hist.status_code == 200, hist.text
        hist_json = hist.json()
        assert hist_json["official_score"] == 60.0
        assert hist_json["official_unchanged"] is True
        assert len(hist_json["reviews"]) == 1
        assert hist_json["reviews"][0]["review_id"] == data["review_id"]

    # Official Exam, ExamAnswer, SkillState, and Evidence MUST remain 100% untouched.
    async with factory() as verify_db:
        fresh_exam = await verify_db.get(Exam, exam.id)
        fresh_a1 = await verify_db.get(ExamAnswer, a1.id)
        fresh_skill = await verify_db.get(SkillState, skill_state.id)
        fresh_ev = await verify_db.get(Evidence, evidence.id)
        ev_count = await verify_db.scalar(
            select(func.count()).select_from(Evidence).where(Evidence.workspace_id == test_workspace.id)
        )
        assert fresh_exam.score == 60.0
        assert fresh_exam.gained_points == 9.0
        assert fresh_exam.status == Exam.STATUS_COMPLETED
        assert fresh_exam.summary.get("official_marker") == "keep-intact"
        assert fresh_a1.points == 4.0
        assert fresh_a1.verdict == "WRONG"
        assert fresh_a1.judge_version == "rule-v1"
        assert fresh_skill.estimated_level == 3.0
        assert fresh_skill.evidence_coverage == 2
        assert fresh_ev.support == 0.6
        assert ev_count == 1


@pytest.mark.asyncio
async def test_shadow_review_legacy_missing_frozen_and_non_official_source(
    db_session,
    test_workspace,
    secrets_key,
    synthetic_model_dns,
    mock_private_billing,
    monkeypatch,
):
    exam, q1, _eq1, a1, _ss, _ev = await _seed_exam(
        db_session,
        test_workspace,
        status=Exam.STATUS_NEEDS_REVIEW,
        run_mode="CALIBRATION",
        include_frozen=False,
    )

    async def _fake_runtime(session, ws_id, *, require_consent=False):
        return (
            {
                "provider": "deepseek",
                "model": "deepseek-reasoner",
                "api_key": "sk-test-shadow-non-official",
                "base_url": "https://api.deepseek.com/v1",
                "enabled": True,
                "consent": True,
            },
            "deepseek-reasoner",
            "deepseek",
        )

    monkeypatch.setattr("app.domains.assessment.runtime_cfg.runtime_config", _fake_runtime)
    install_model_transport(
        monkeypatch,
        httpx.MockTransport(
            lambda req: httpx.Response(
                200,
                json={
                    "id": "shadow-cmp-2",
                    "model": "deepseek-reasoner",
                    "choices": [
                        {
                            "index": 0,
                            "message": {
                                "role": "assistant",
                                "content": json.dumps(
                                    _mock_judge_response(
                                        json.loads(json.loads(req.content)["messages"][-1]["content"]),
                                        score_value=3,
                                    ),
                                    ensure_ascii=False,
                                ),
                            },
                        }
                    ],
                    "usage": {"prompt_tokens": 90, "completion_tokens": 50, "total_tokens": 140},
                },
            )
        ),
    )

    from app.domains.study import routing_policy
    defaults = routing_policy.get_settings()
    monkeypatch.setattr(
        routing_policy, "get_settings",
        lambda: defaults.model_copy(update={"study_strong_model": "deepseek-reasoner"}),
    )
    res = await run_shadow_exam_review(
        db_session,
        test_workspace,
        exam.id,
        route="study_strong",
        language="en",
        use_cache=False,
    )
    assert res["non_official_source"] is True
    assert res["official_unchanged"] is True
    assert res["metrics"]["question_count"] == 2
    assert res["questions"][0]["shadow_points"] == 7.5
    assert res["questions"][0]["shadow_verdict"] == "PARTIAL"

    # Official NEEDS_REVIEW status and score must not be altered or published.
    await db_session.refresh(exam)
    assert exam.status == Exam.STATUS_NEEDS_REVIEW
    assert exam.score == 60.0


def test_config_changed_and_non_official_messages_are_localized():
    for lang in ("zh-CN", "en"):
        msg1 = localized_message("errors.scoring_config_changed_shadow_review", language=lang)
        msg2 = localized_message("errors.non_official_publication_no_auto_publish", language=lang)
        msg3 = localized_message("errors.the_scoring_version_for_this_older_submission_cannot_be", language=lang)
        for msg in (msg1, msg2, msg3):
            assert msg and "errors." not in msg
            assert "CONFIG_CHANGED" not in msg
            assert "NON_OFFICIAL_PUBLICATION" not in msg


def test_shadow_judge_cli_benchmark_golden(tmp_path: Path, monkeypatch):
    out = tmp_path / "cli_shadow.json"
    monkeypatch.setattr("sys.argv", ["shadow_judge.py", "--benchmark-golden", "--output", str(out)])
    rc = shadow_cli_main()
    assert rc == 0
    payload = json.loads(out.read_text(encoding="utf-8"))
    assert payload["mode"] == "READ_ONLY_SHADOW"
    assert payload["metrics"]["question_count"] == 36
    assert payload["metrics"]["compared_count"] == 36
    assert payload["metrics"]["verdict_agreement_rate"] == 1.0
    assert payload["metrics"]["mean_abs_error"] == 0.0
