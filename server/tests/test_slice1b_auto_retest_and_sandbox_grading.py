"""Slice 1B tests: automatic LLM retest equivalence mapping & paired-device async code sandbox grading."""
from __future__ import annotations

import asyncio
from datetime import datetime, timedelta, timezone
import json
from types import SimpleNamespace
from uuid import uuid4

from pydantic import ValidationError
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.eval.rubric_contract import AssessmentJudgeError
from app.ai.eval.rubric_judge import judge_frozen_answer
from app.ai.llm.billing import BudgetPolicyError
from app.api.v1.exams import CreateExamReq, create_exam
from app.api.v1.learning import start_retest
from app.domains.assessment import worker as assessment_worker
from app.domains.assessment.grading.cache import build_grading_cache_key
from app.domains.assessment.grading.sandbox_runner import verify_claim_code_with_device
from app.domains.assessment.retest_auto_mapper import (
    AutoMappingProposal,
    ProposedCriterionMapping,
    RetestEquivalenceDecision,
    apply_auto_retest_mappings,
    propose_auto_retest_mappings,
)
from app.domains.assessment.versions import question_snapshot
from app.domains.devices.sandbox_dispatch import (
    dispatch_workspace_sandbox_verify,
    wake_connected_devices_for_queued_tasks,
)
from app.domains.devices.ws_hub import get_edge_ws_hub
from app.entrypoints.runtime_assembly import register_runtime_hooks
from app.models import Exam, Question, RetestCriterionMapping, Workspace
from app.models.device import Device, DeviceTask
from app.platform.runtime.recovery_control import RecoveryBlocked
from test_assessment_reliability import result_for
from test_reviewed_retest import (
    create_goal,
    finish_retest,
    question,
    retest_fixture,
    reviewed_mapping,
)


def _live_cfg() -> dict[str, str]:
    return {
        "provider": "deepseek",
        "model": "deepseek-chat",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-test-slice1b-live-key",
    }


def test_retest_equivalence_decision_rejects_equivalent_without_candidate_ids() -> None:
    with pytest.raises(ValidationError):
        RetestEquivalenceDecision(equivalent=True, candidate_question_id=None, candidate_criterion_id=None)
    with pytest.raises(ValidationError):
        RetestEquivalenceDecision(equivalent=True, candidate_question_id=42, candidate_criterion_id="")
    ok_false = RetestEquivalenceDecision(equivalent=False)
    assert ok_false.equivalent is False


@pytest.mark.asyncio
async def test_auto_retest_maps_differently_titled_equivalent_criterion_and_closes_mastery(
    db_session, test_workspace, monkeypatch
):
    from app.domains.assessment import retest_auto_mapper as mapper_mod

    skill, source_eq, parent, task = await retest_fixture(db_session, test_workspace, "Measure <system>recall</system>")
    goal = await create_goal(db_session, parent, source_eq, 0)
    target = await question(
        db_session, test_workspace, skill, "Transfer retrieval question", "Define top-k recall@k evaluation"
    )
    target_cid = question_snapshot(target)["rubric"]["criteria"][0]["criterion_id"]
    await db_session.commit()

    calls: list[dict] = []
    lock_check_passed = False
    second_factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    class _FakeAdapter:
        async def complete_structured(
            self,
            messages,
            schema_cls,
            *,
            cfg=None,
            timeout=45.0,
            billing_scope=None,
            inject_schema_hint=False,
            repair_shots=0,
        ):
            nonlocal lock_check_passed
            assert inject_schema_hint is True
            assert repair_shots >= 1
            assert "<system>" not in messages[1]["content"]
            assert "\\u003csystem\\u003e" in messages[1]["content"]
            # Verify workspaces FOR UPDATE is NOT held during LLM call (no self-deadlock with FK FOR KEY SHARE).
            async with second_factory() as other_sess:
                row_id = await other_sess.scalar(
                    text("SELECT id FROM workspaces WHERE id = :ws_id FOR KEY SHARE NOWAIT"),
                    {"ws_id": test_workspace.id},
                )
                assert row_id == test_workspace.id
                lock_check_passed = True
            calls.append({"messages": messages, "cfg": cfg})
            return SimpleNamespace(
                ok=True,
                calls=1,
                usage={"prompt_tokens": 180, "completion_tokens": 60, "total_tokens": 240},
                parsed=RetestEquivalenceDecision(
                    equivalent=True,
                    candidate_question_id=target.id,
                    candidate_criterion_id=target_cid,
                    behavior_key="retrieval-recall-at-k",
                    confidence=0.91,
                    rationale="Both criteria verify computing top-k retrieval recall with ground-truth relevance.",
                ),
            )

    async def _fake_runtime_cfg(_session, _ws_id):
        return _live_cfg(), {}, {}

    monkeypatch.setattr(mapper_mod, "runtime_config", _fake_runtime_cfg)
    monkeypatch.setattr(mapper_mod, "AgentAdapter", lambda: _FakeAdapter())

    check = await start_retest(task.id, ws=test_workspace, session=db_session)
    assert lock_check_passed is True
    assert len(calls) == 1

    exam = await db_session.get(Exam, check["exam_id"])
    assert exam is not None
    assert exam.questions[0].question_id == target.id
    bindings = exam.questions[0].creation_snapshot.get("retest_bindings") or []
    assert len(bindings) == 1
    assert bindings[0]["criterion_id"] == target_cid
    assert bindings[0]["behavior_key"].startswith("auto.retrieval-recall-at-k-")

    result = await finish_retest(db_session, exam, task, [4])
    assert result["source_criterion_covered"] is True
    assert result["source_criterion_passed"] is True
    assert result["independent_mastery"] is True
    assert result["goal_outcomes"][0]["status"] == "PASSED"
    await db_session.refresh(goal)
    assert goal.verification["transfer"] == "PASSED"

    rows = (
        await db_session.scalars(
            select(RetestCriterionMapping).where(RetestCriterionMapping.workspace_id == test_workspace.id)
        )
    ).all()
    assert len(rows) == 2
    assert {r.question_id for r in rows} == {source_eq.question_id, target.id}
    assert len({(r.behavior_key, r.behavior_version) for r in rows}) == 1


@pytest.mark.asyncio
async def test_apply_auto_retest_mappings_rolls_back_source_row_on_candidate_conflict(
    db_session, test_workspace
):
    skill, source_eq, _parent, _task = await retest_fixture(db_session, test_workspace, "Measure recall")
    target = await question(db_session, test_workspace, skill, "Conflicting candidate Q", "Top-k evaluation")
    src_rubric = source_eq.frozen_snapshot["rubric"]
    tgt_rubric = question_snapshot(target)["rubric"]
    # Candidate criterion already received a concurrent manual review during Phase A.
    await reviewed_mapping(db_session, test_workspace, target, 0, "concurrent-manual-key", version=1)
    await db_session.commit()

    proposal = AutoMappingProposal(
        status="mapped",
        mappings=[
            ProposedCriterionMapping(
                source_question_id=source_eq.question_id,
                source_rubric_version=src_rubric["rubric_version"],
                source_criterion_id=src_rubric["criteria"][0]["criterion_id"],
                candidate_question_id=target.id,
                candidate_rubric_version=tgt_rubric["rubric_version"],
                candidate_criterion_id=tgt_rubric["criteria"][0]["criterion_id"],
                behavior_key="auto.orphan-candidate-conflict",
                behavior_version=1,
                confidence=0.92,
                rationale="Should rollback cleanly without leaving an orphan source row.",
            )
        ],
        llm_calls=1,
        tokens_used=120,
    )
    applied = await apply_auto_retest_mappings(db_session, test_workspace.id, proposal)
    await db_session.commit()
    assert applied == 0

    src_rows = (
        await db_session.scalars(
            select(RetestCriterionMapping).where(
                RetestCriterionMapping.workspace_id == test_workspace.id,
                RetestCriterionMapping.question_id == source_eq.question_id,
            )
        )
    ).all()
    assert src_rows == []


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "decision_kwargs",
    [
        {"equivalent": False, "confidence": 0.95},
        {"equivalent": True, "confidence": 0.62},
    ],
)
async def test_auto_retest_counterfactual_non_equivalent_or_low_confidence_stays_unmapped(
    db_session, test_workspace, monkeypatch, decision_kwargs
):
    from app.domains.assessment import retest_auto_mapper as mapper_mod

    skill, _source_eq, _parent, task = await retest_fixture(db_session, test_workspace, "Measure recall")
    target = await question(db_session, test_workspace, skill, "Surface-similar question", "Measure recall")
    target_cid = question_snapshot(target)["rubric"]["criteria"][0]["criterion_id"]
    await db_session.commit()

    class _RejectingAdapter:
        async def complete_structured(self, messages, schema_cls, **kwargs):
            return SimpleNamespace(
                ok=True,
                calls=1,
                usage={"total_tokens": 110},
                parsed=RetestEquivalenceDecision(
                    candidate_question_id=target.id,
                    candidate_criterion_id=target_cid,
                    behavior_key="recall-surface",
                    rationale="Same surface title but different underlying diagnostic behavior.",
                    **decision_kwargs,
                ),
            )

    async def _fake_runtime_cfg(_session, _ws_id):
        return _live_cfg(), {}, {}

    monkeypatch.setattr(mapper_mod, "runtime_config", _fake_runtime_cfg)
    monkeypatch.setattr(mapper_mod, "AgentAdapter", lambda: _RejectingAdapter())

    detail = await create_exam(
        CreateExamReq(kind="focused", question_count=1, retest_task_id=task.id),
        test_workspace,
        db_session,
    )
    exam = await db_session.get(Exam, detail["id"])
    result = await finish_retest(db_session, exam, task, [4])
    assert result["source_criterion_covered"] is False
    assert result["goal_outcomes"][0]["status"] == "UNMAPPED"
    rows = (
        await db_session.scalars(
            select(RetestCriterionMapping).where(RetestCriterionMapping.workspace_id == test_workspace.id)
        )
    ).all()
    assert rows == []


@pytest.mark.asyncio
async def test_auto_retest_preserves_manual_reviews_and_reuses_source_behavior_key(
    db_session, test_workspace, monkeypatch
):
    from app.domains.assessment import retest_auto_mapper as mapper_mod

    skill, source_eq, _parent, task = await retest_fixture(db_session, test_workspace, "Measure recall")
    await reviewed_mapping(db_session, test_workspace, source_eq.question, 0, "manual-recall-at-k", version=2)
    already_mapped = await question(db_session, test_workspace, skill, "Manually distinct Q", "Measure recall")
    await reviewed_mapping(db_session, test_workspace, already_mapped, 0, "manual-other-behavior", version=1)
    unmapped_target = await question(db_session, test_workspace, skill, "Unmapped transfer Q", "Top-k evaluation")
    unmapped_cid = question_snapshot(unmapped_target)["rubric"]["criteria"][0]["criterion_id"]
    await db_session.commit()

    seen_candidate_qids: list[int] = []

    class _Adapter:
        async def complete_structured(self, messages, schema_cls, **kwargs):
            user_json = json.loads(messages[1]["content"])
            seen_candidate_qids.extend(c["question_id"] for c in user_json["candidates"])
            return SimpleNamespace(
                ok=True,
                calls=1,
                usage={"total_tokens": 150},
                parsed=RetestEquivalenceDecision(
                    equivalent=True,
                    candidate_question_id=unmapped_target.id,
                    candidate_criterion_id=unmapped_cid,
                    behavior_key="llm-suggested-ignored-because-source-mapped",
                    confidence=0.88,
                    rationale="Matches manual source behavior.",
                ),
            )

    async def _fake_runtime_cfg(_session, _ws_id):
        return _live_cfg(), {}, {}

    monkeypatch.setattr(mapper_mod, "runtime_config", _fake_runtime_cfg)
    monkeypatch.setattr(mapper_mod, "AgentAdapter", lambda: _Adapter())

    detail = await create_exam(
        CreateExamReq(kind="focused", question_count=1, retest_task_id=task.id),
        test_workspace,
        db_session,
    )
    assert already_mapped.id not in seen_candidate_qids
    assert unmapped_target.id in seen_candidate_qids

    exam = await db_session.get(Exam, detail["id"])
    assert exam.questions[0].question_id == unmapped_target.id
    binding = exam.questions[0].creation_snapshot["retest_bindings"][0]
    assert binding["behavior_key"] == "manual-recall-at-k"
    assert binding["behavior_version"] == 2

    still_manual = await db_session.scalar(
        select(RetestCriterionMapping).where(
            RetestCriterionMapping.workspace_id == test_workspace.id,
            RetestCriterionMapping.question_id == already_mapped.id,
        )
    )
    assert still_manual is not None
    assert still_manual.behavior_key == "manual-other-behavior"


@pytest.mark.asyncio
async def test_auto_retest_policy_and_recovery_quarantine_boundaries(db_session, test_workspace):
    skill, _source_eq, _parent, task = await retest_fixture(db_session, test_workspace, "Measure recall")
    await question(db_session, test_workspace, skill, "Candidate Q", "Top-k eval")
    await db_session.commit()

    class _BudgetFailingAdapter:
        async def complete_structured(self, *args, **kwargs):
            raise BudgetPolicyError("DAILY_BUDGET_EXCEEDED")

    with pytest.raises(BudgetPolicyError):
        await propose_auto_retest_mappings(
            db_session, test_workspace, task, adapter=_BudgetFailingAdapter(), llm_config=_live_cfg(), fail_open=False
        )

    degraded = await propose_auto_retest_mappings(
        db_session, test_workspace, task, adapter=_BudgetFailingAdapter(), llm_config=_live_cfg(), fail_open=True
    )
    assert degraded.status == "degraded_error"
    assert degraded.reason == "BUDGET_POLICY_BLOCKED"

    # RecoveryBlocked and RECOVERY_QUARANTINED MUST NEVER be swallowed even when fail_open=True.
    class _QuarantineBudgetAdapter:
        async def complete_structured(self, *args, **kwargs):
            raise BudgetPolicyError("RECOVERY_QUARANTINED", status=503)

    with pytest.raises(BudgetPolicyError):
        await propose_auto_retest_mappings(
            db_session, test_workspace, task, adapter=_QuarantineBudgetAdapter(), llm_config=_live_cfg(), fail_open=True
        )

    class _RecoveryAdapter:
        async def complete_structured(self, *args, **kwargs):
            raise RecoveryBlocked()

    with pytest.raises(RecoveryBlocked):
        await propose_auto_retest_mappings(
            db_session, test_workspace, task, adapter=_RecoveryAdapter(), llm_config=_live_cfg(), fail_open=True
        )


def _coding_claim(
    workspace_id: int,
    question_id: int,
    code: str,
    test_cases: list[dict],
    *,
    qtype: str = "code",
    answer_format_override: str | None = None,
):
    q = Question(
        id=question_id,
        short_code=f"CODE-{uuid4().hex[:8]}",
        workspace_id=workspace_id,
        title="Implement add(a, b)",
        qtype=qtype,
        topic="python",
        rubric={"max_points": 5, "points": [{"title": "Correct sum", "detail": "Returns a + b"}]},
        generation_meta={"code_language": "python", "test_cases": test_cases},
    )
    snap = question_snapshot(q)
    if answer_format_override is not None:
        snap["answer_format"] = answer_format_override
    payload = {
        **snap,
        "question_id": question_id,
        "answer_revision_id": 77,
        "submitted_answer": {"text_answer": code},
    }
    return SimpleNamespace(
        workspace_id=workspace_id,
        run_id=101,
        step_id=202,
        payload=payload,
    )


@pytest.mark.asyncio
async def test_async_code_grading_wss_paired_device_feeds_judge_and_keys_cache(
    db_session, test_workspace, monkeypatch
):
    register_runtime_hooks(force=True)
    hub = get_edge_ws_hub()
    hub.clear()
    sent_frames: list[dict] = []

    async def _send_json(frame: dict) -> None:
        sent_frames.append(frame)
        if frame.get("type") == "rpc_request":
            hub.handle_rpc_frame(
                501,
                {
                    "type": "rpc_result",
                    "request_id": frame["request_id"],
                    "connection_epoch": frame["connection_epoch"],
                    "result": {
                        "ok": False,
                        "status": "failed",
                        "exit_code": 1,
                        "stdout": "",
                        "stderr": "AssertionError: add(2, 3) == 6 != 5",
                        "duration_ms": 18.4,
                        "acquire_ms": 2.1,
                        "exec_mode": "warm_pool",
                        "passed_count": 0,
                        "total_count": 1,
                        "cleaned_up": True,
                        "test_results": [
                            {"name": "basic", "passed": False, "error": "AssertionError: 6 != 5"}
                        ],
                    },
                },
            )

    async def _close_ws(_code: int, _reason: str) -> None:
        return None

    try:
        await hub.register_connection(
            device_id=501,
            workspace_id=test_workspace.id,
            account_id=1,
            device_name="dev-laptop",
            capabilities=["docker", "codekit", "wss"],
            send_json=_send_json,
            close_ws=_close_ws,
        )
        # Also verify qtype="open" with answer_format="code" runs sandbox verification (P1-2).
        claim = _coding_claim(
            test_workspace.id,
            303,
            "def add(a, b):\n    return a + b + 1\n",
            [{"name": "basic", "assert_expr": "add(2, 3) == 5"}],
            qtype="open",
            answer_format_override="code",
        )
        captured_judge_kwargs: dict = {}

        async def _fake_judge(adapter, **kwargs):
            captured_judge_kwargs.update(kwargs)
            return result_for(claim, criterion_score=1)

        monkeypatch.setattr(assessment_worker, "judge_frozen_answer", _fake_judge)
        res = await assessment_worker.evaluate(claim, _live_cfg(), use_cache=False)

        assert any(f.get("method") == "sandbox_run" for f in sent_frames)
        sbx = res["request_meta"]["sandbox_verification"]
        assert sbx["executed"] is True
        assert sbx["server_exec"] is False
        assert sbx["transport"] == "wss"
        assert sbx["exec_mode"] == "warm_pool"
        assert sbx["passed_count"] == 0 and sbx["total_count"] == 1
        assert captured_judge_kwargs["sandbox_verification"]["executed"] is True

        # Verify judge_frozen_answer(use_cache=True) passes sandbox_evidence_hash to BOTH lookup & store hooks (P0-4).
        sent_to_llm: list[dict] = []
        cache_hook_calls: list[tuple[str, dict]] = []

        async def _fake_lookup(**kwargs):
            cache_hook_calls.append(("lookup", kwargs))
            return None

        async def _fake_store(**kwargs):
            cache_hook_calls.append(("store", kwargs))
            return True

        class _CaptureLlmAdapter:
            async def complete(self, messages, **kwargs):
                sent_to_llm.append(json.loads(messages[1]["content"]))
                rubric = claim.payload["rubric"]
                crit = rubric["criteria"][0]
                return SimpleNamespace(
                    ok=True,
                    content=json.dumps({
                        "question_id": 303,
                        "answer_revision_id": 77,
                        "rubric_version": rubric["rubric_version"],
                        "judge_version": "judge-v2",
                        "criterion_scores": [{
                            "criterion_id": crit["criterion_id"],
                            "score": 1,
                            "max_score": 4,
                            "answer_quotes": ["return a + b + 1"],
                            "satisfied_anchors": [next(a["anchor_id"] for a in crit["score_anchors"] if a["score"] == 1)],
                            "missing_points": ["Returns off-by-one value"],
                            "reasoning_summary": "Sandbox basic test failed with AssertionError: 6 != 5.",
                            "why_not_higher": "Incorrect arithmetic.",
                        }],
                        "critical_errors": [],
                        "strengths": ["Defined function add(a, b) signature cleanly."],
                        "improvements": ["Fix off-by-one arithmetic error exposed by sandbox basic test."],
                    }),
                    usage={"prompt_tokens": 100, "completion_tokens": 50, "total_tokens": 150},
                    meta={},
                    finish_reason="stop",
                )

        judged = await judge_frozen_answer(
            _CaptureLlmAdapter(),
            question_id=303,
            answer_revision_id=77,
            title=claim.payload["title"],
            skill_name="Python",
            rubric=claim.payload["rubric"],
            text=claim.payload["submitted_answer"]["text_answer"],
            llm_config=_live_cfg(),
            use_cache=True,
            cache_hooks=(_fake_lookup, _fake_store),
            sandbox_verification=sbx,
        )
        assert judged["request_meta"]["sandbox_executed"] is True
        assert sent_to_llm[0]["sandbox_verification"]["passed_count"] == 0
        assert len(cache_hook_calls) == 2
        assert cache_hook_calls[0][1].get("sandbox_evidence_hash")
        assert cache_hook_calls[0][1]["sandbox_evidence_hash"] == cache_hook_calls[1][1]["sandbox_evidence_hash"]

        # Cache key MUST differ between unexecuted and executed sandbox verification.
        key_no_sbx = build_grading_cache_key(
            workspace_id=test_workspace.id,
            question_id=303,
            title=claim.payload["title"],
            qtype="code",
            rubric=claim.payload["rubric"],
            answer_text=claim.payload["submitted_answer"]["text_answer"],
            cfg=_live_cfg(),
        )
        key_with_sbx = build_grading_cache_key(
            workspace_id=test_workspace.id,
            question_id=303,
            title=claim.payload["title"],
            qtype="code",
            rubric=claim.payload["rubric"],
            answer_text=claim.payload["submitted_answer"]["text_answer"],
            cfg=_live_cfg(),
            sandbox_evidence_hash=cache_hook_calls[0][1]["sandbox_evidence_hash"],
        )
        assert key_no_sbx["cache_key"] != key_with_sbx["cache_key"]
    finally:
        hub.clear()


@pytest.mark.asyncio
async def test_async_code_grading_not_executed_and_no_reexec_on_retry_or_repair(monkeypatch):
    claim = _coding_claim(
        9002,
        404,
        "def add(a, b):\n    return a + b\n",
        [{"name": "basic", "assert_expr": "add(2, 3) == 5"}],
    )
    attempts = 0

    async def _timeout_executor(_req_payload: dict) -> dict:
        nonlocal attempts
        attempts += 1
        return {
            "ok": False,
            "status": "unconfirmed",
            "error_code": "EXECUTION_UNCONFIRMED",
            "server_exec": False,
            "transport": "wss",
            "stderr": "RPC sandbox_run timed out",
        }

    # Attempt 1: Judge raises RATE_LIMITED -> exc.request_meta must retain EXECUTION_UNCONFIRMED.
    async def _failing_judge(adapter, **kwargs):
        raise AssessmentJudgeError("RATE_LIMITED", "429")

    monkeypatch.setattr(assessment_worker, "judge_frozen_answer", _failing_judge)
    with pytest.raises(AssessmentJudgeError) as exc_info:
        await assessment_worker.evaluate(claim, _live_cfg(), use_cache=False, sandbox_executor=_timeout_executor)
    assert attempts == 1
    prior_sbx = exc_info.value.request_meta["sandbox_verification"]
    assert prior_sbx["reason_code"] == "EXECUTION_UNCONFIRMED"

    # Attempt 2 (retry with prior_sandbox): MUST NOT re-execute candidate code on device!
    captured_kwargs: dict = {}

    async def _ok_judge(adapter, **kwargs):
        captured_kwargs.update(kwargs)
        return result_for(claim, criterion_score=3)

    monkeypatch.setattr(assessment_worker, "judge_frozen_answer", _ok_judge)
    res = await assessment_worker.evaluate(
        claim,
        _live_cfg(),
        use_cache=False,
        sandbox_executor=_timeout_executor,
        prior_sandbox=prior_sbx,
    )
    assert attempts == 1  # Strictly zero re-execution after EXECUTION_UNCONFIRMED
    assert "sandbox_verification" not in captured_kwargs
    sbx = res["request_meta"]["sandbox_verification"]
    assert sbx["executed"] is False
    assert sbx["status"] == "not_executed"
    assert sbx["reason_code"] == "EXECUTION_UNCONFIRMED"

    # Coding question without test_cases discloses NO_TEST_CASES immediately.
    no_cases = await verify_claim_code_with_device(
        {"test_cases": []},
        workspace_id=9002,
        code="def add(a, b): return a + b",
        executor=_timeout_executor,
    )
    assert no_cases["executed"] is False
    assert no_cases["reason_code"] == "NO_TEST_CASES"
    assert attempts == 1


@pytest.mark.asyncio
async def test_sandbox_dispatch_demo_block_ask_policy_and_mailbox_boundaries(db_session, test_workspace):
    hub = get_edge_ws_hub()
    hub.clear()
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    # 1. Demo workspace MUST fail closed even if a WSS device is connected (P0-5).
    demo_ws = Workspace(slug=f"demo-{uuid4().hex[:8]}", name="Demo WS", is_demo=True)
    db_session.add(demo_ws)
    await db_session.commit()

    async def _noop_send(_frame: dict) -> None:
        return None

    async def _noop_close(_c: int, _r: str) -> None:
        return None

    try:
        await hub.register_connection(
            device_id=701,
            workspace_id=demo_ws.id,
            account_id=None,
            device_name="demo-dev",
            capabilities=["docker", "wss"],
            send_json=_noop_send,
            close_ws=_noop_close,
        )
        res_demo = await dispatch_workspace_sandbox_verify(
            demo_ws.id,
            {"code": "print(1)", "test_cases": [{"name": "c1", "assert_expr": "True"}]},
            session_factory=factory,
        )
        assert res_demo["ok"] is False
        assert res_demo["error_code"] == "DEVICE_REQUIRED"

        # 2. Live WSS device in policy_mode="ask" fails fast with LOCAL_APPROVAL_REQUIRED (P1-5).
        conn_ask = await hub.register_connection(
            device_id=702,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name="ask-dev",
            capabilities=["docker", "wss"],
            send_json=_noop_send,
            close_ws=_noop_close,
        )
        conn_ask.policy_mode = "ask"
        res_ask = await dispatch_workspace_sandbox_verify(
            test_workspace.id,
            {"code": "print(1)", "test_cases": [{"name": "c1", "assert_expr": "True"}]},
            session_factory=factory,
        )
        assert res_ask["ok"] is False
        assert res_ask["status"] == "denied"
        assert res_ask["error_code"] == "LOCAL_APPROVAL_REQUIRED"
    finally:
        hub.clear()

    # 3. Device lacking `tasks:pull` scope is NOT chosen on the mailbox path (P0-5).
    ext_dev = Device(
        workspace_id=test_workspace.id,
        name="extension-only",
        token_hash=f"hash_{uuid4().hex}",
        token_prefix="ibd_ext",
        scopes_json=["capture:write"],
        capabilities_json=["docker"],
        last_seen_at=datetime.now(timezone.utc),
    )
    db_session.add(ext_dev)
    await db_session.commit()
    res_no_scope = await dispatch_workspace_sandbox_verify(
        test_workspace.id,
        {"code": "print(1)", "test_cases": [{"name": "c1", "assert_expr": "True"}]},
        session_factory=factory,
    )
    assert res_no_scope["ok"] is False
    assert res_no_scope["error_code"] == "DEVICE_OFFLINE"

    # 4. Cross-process mailbox completion + timeout cancel + CancelledError cleanup + wakeup debounce.
    dev = Device(
        workspace_id=test_workspace.id,
        name="worker-sandbox-mac",
        token_hash=f"hash_{uuid4().hex}",
        token_prefix="ibd_slice1b",
        scopes_json=["tasks:pull"],
        capabilities_json=["docker", "codekit", "wss"],
        last_seen_at=datetime.now(timezone.utc),
    )
    db_session.add(dev)
    await db_session.commit()

    async def _simulate_edge_worker() -> None:
        for _ in range(40):
            await asyncio.sleep(0.05)
            async with factory() as s:
                row = await s.scalar(
                    select(DeviceTask).where(
                        DeviceTask.workspace_id == test_workspace.id,
                        DeviceTask.device_id == dev.id,
                        DeviceTask.status == "queued",
                    )
                )
                if row is not None:
                    row.status = "done"
                    row.result_json = {
                        "ok": True,
                        "status": "passed",
                        "exit_code": 0,
                        "stdout": "1 passed",
                        "stderr": "",
                        "duration_ms": 11.0,
                        "acquire_ms": 1.5,
                        "exec_mode": "warm_pool",
                        "passed_count": 1,
                        "total_count": 1,
                        "cleaned_up": True,
                        "test_results": [{"name": "basic", "passed": True}],
                    }
                    await s.commit()
                    return

    worker_task = asyncio.create_task(_simulate_edge_worker())
    res_ok = await dispatch_workspace_sandbox_verify(
        test_workspace.id,
        {
            "purpose": "coding_question",
            "code": "def add(a, b): return a + b",
            "test_cases": [{"name": "basic", "assert_expr": "add(2, 3) == 5"}],
        },
        session_factory=factory,
        timeout_seconds=3.0,
        poll_interval_seconds=0.05,
    )
    await worker_task
    assert res_ok["ok"] is True, res_ok
    assert res_ok["transport"] == "device_mailbox"
    assert res_ok["exec_mode"] == "warm_pool"

    # Cancellation during mailbox wait cancels the unclaimed `queued` task cleanly.
    dispatch_task = asyncio.create_task(
        dispatch_workspace_sandbox_verify(
            test_workspace.id,
            {
                "code": "def add(a, b): return a + b",
                "test_cases": [{"name": "basic", "assert_expr": "add(2, 3) == 5"}],
            },
            session_factory=factory,
            timeout_seconds=5.0,
            poll_interval_seconds=0.05,
        )
    )
    await asyncio.sleep(0.2)
    dispatch_task.cancel()
    with pytest.raises(asyncio.CancelledError):
        await dispatch_task

    async with factory() as verify_sess:
        latest = await verify_sess.scalar(
            select(DeviceTask)
            .where(DeviceTask.workspace_id == test_workspace.id)
            .order_by(DeviceTask.created_at.desc())
            .limit(1)
        )
        assert latest is not None and latest.status == "rejected"

    # Wakeup relay sends `drain_tasks` once and debounces identical queued set (P1-8).
    queued_task = DeviceTask(
        id=f"dt_{uuid4().hex[:20]}",
        workspace_id=test_workspace.id,
        device_id=dev.id,
        kind="sandbox.verify_code",
        params_json={"purpose": "snippet_verify", "language": "python", "code": "print(1)", "test_cases": []},
        status="queued",
        expires_at=datetime.now(timezone.utc) + timedelta(hours=1),
    )
    db_session.add(queued_task)
    await db_session.commit()

    woken_frames: list[dict] = []

    async def _record_frame(frame: dict) -> None:
        woken_frames.append(frame)

    try:
        await hub.register_connection(
            device_id=dev.id,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name=dev.name,
            capabilities=["docker", "wss"],
            send_json=_record_frame,
            close_ws=_noop_close,
        )
        w1 = await wake_connected_devices_for_queued_tasks(session_factory=factory, debounce_seconds=30.0)
        w2 = await wake_connected_devices_for_queued_tasks(session_factory=factory, debounce_seconds=30.0)
        assert w1 == 1
        assert w2 == 0  # Debounced for unchanged queued task set
        assert woken_frames.count({"type": "drain_tasks"}) == 1
    finally:
        hub.clear()
