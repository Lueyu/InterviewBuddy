"""M2 verification tests: 100% async Online Judge queue, single-call structured rubrics, heterogeneous judge & safety fuse."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from uuid import uuid4

import pytest
from sqlalchemy import select

from app.ai.rsi.context import bind_rsi_attribution
from app.ai.rsi.online_judge import (
    ExamGenJudgeResult,
    ExamScoringJudgeResult,
    RUBRIC_VERSION_CHAT,
    RUBRIC_VERSION_EXAM_GEN,
    RUBRIC_VERSION_EXAM_SCORING,
    StudyChatJudgeResult,
    check_judge_safety_fuse,
    claim_next_rsi_eval_job,
    enqueue_rsi_eval_job,
    evaluate_rsi_job,
    resolve_judge_llm_config,
)
from app.config import get_settings
from app.models.rsi import RsiEvalJob, RsiOnlineEval
from app.models.system_diagnostic import SystemDiagnostic


class _FakeJudgeAdapter:
    def __init__(self, parsed_obj, *, cost_cny: float = 0.002):
        self.parsed_obj = parsed_obj
        self.cost_cny = cost_cny
        self.calls: list[dict] = []

    async def complete_structured(self, messages, schema_cls, **kwargs):
        self.calls.append({"messages": messages, "schema": schema_cls.__name__, **kwargs})
        return SimpleNamespace(ok=True, parsed=self.parsed_obj, cost_cny=self.cost_cny, error_kind=None)


@pytest.mark.asyncio
async def test_m2_enqueue_is_idempotent_redacted_and_evaluates_all_three_surfaces(db_session, test_workspace, monkeypatch):
    from sqlalchemy import delete
    from sqlalchemy.ext.asyncio import async_sessionmaker
    import app.db as app_db

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(app_db, "SessionLocal", factory)
    await db_session.execute(delete(RsiEvalJob).where(RsiEvalJob.status == RsiEvalJob.STATUS_QUEUED))
    await db_session.commit()
    uid = uuid4().hex[:8]
    with bind_rsi_attribution(release_sha="m2sha111", experiment_id=7, variant="canary"):
        job_id = await enqueue_rsi_eval_job(
            target_kind="study_chat",
            target_id=f"msg:{uid}",
            workspace_id=test_workspace.id,
            payload_snapshot={"question": "RAG原理", "reply": "api_key=sk-supersecret123456", "model": "deepseek-chat"},
            session=db_session,
        )
        dup_id = await enqueue_rsi_eval_job(
            target_kind="study_chat",
            target_id=f"msg:{uid}",
            workspace_id=test_workspace.id,
            payload_snapshot={"question": "duplicate"},
            session=db_session,
        )
        assert job_id is not None
        assert dup_id is None

        gen_job_id = await enqueue_rsi_eval_job(
            target_kind="exam_generation",
            target_id=f"exam:{uid}",
            workspace_id=test_workspace.id,
            payload_snapshot={"exam_id": 77, "model": "deepseek-chat"},
            session=db_session,
        )
        score_job_id = await enqueue_rsi_eval_job(
            target_kind="exam_scoring",
            target_id=f"scoring_run:{uid}",
            workspace_id=test_workspace.id,
            payload_snapshot={"run_id": uid, "score": 82.0},
            session=db_session,
        )
        await db_session.commit()

    # 1. study_chat low score -> mirrors to SystemDiagnostic(CATEGORY_ONLINE_EVAL)
    job1 = await claim_next_rsi_eval_job(db_session, "worker-m2-test")
    assert job1 is not None and job1.id == job_id
    assert "sk-supersecret123456" not in str(job1.payload_snapshot)
    chat_adapter = _FakeJudgeAdapter(
        StudyChatJudgeResult(
            groundedness=2,
            tool_efficiency=2,
            instruction_following=3,
            helpfulness=2,
            failure_tags=["redundant_tools", "ignored_sources"],
            rationale="Repeatedly called search_bank without citing retrieved facts.",
        ),
        cost_cny=0.004,
    )
    ev1 = await evaluate_rsi_job(
        db_session,
        job1,
        adapter=chat_adapter,
        cfg_override={"provider": "openai", "model": "gpt-4o-mini", "base_url": "https://api.openai.com/v1", "api_key": "k"},
        same_family_override=False,
    )
    assert ev1 is not None
    assert len(chat_adapter.calls) == 1  # single merged structured call
    assert ev1.rubric_version == RUBRIC_VERSION_CHAT
    assert ev1.overall_score == 2.2
    assert ev1.same_family_judge is False
    assert ev1.release_sha == "m2sha111"
    assert ev1.experiment_id == 7
    assert ev1.variant == "canary"

    async with factory() as check_db:
        mirrored = await check_db.scalar(
            select(SystemDiagnostic).where(
                SystemDiagnostic.category == SystemDiagnostic.CATEGORY_ONLINE_EVAL,
                SystemDiagnostic.source_task_id == f"rsi_eval:{job1.id}",
            )
        )
        assert mirrored is not None
        assert mirrored.error_code == "ONLINE_JUDGE_REDUNDANT_TOOLS"

    # 2. exam_generation
    job2 = await claim_next_rsi_eval_job(db_session, "worker-m2-test")
    assert job2 is not None and job2.id == gen_job_id
    gen_adapter = _FakeJudgeAdapter(
        ExamGenJudgeResult(clarity=5, depth=4, rubric_rigor=5, failure_tags=[], rationale="Clean questions and strict rubrics.")
    )
    ev2 = await evaluate_rsi_job(
        db_session,
        job2,
        adapter=gen_adapter,
        cfg_override={"provider": "anthropic", "model": "claude-3-5-sonnet", "base_url": "https://api.anthropic.com", "api_key": "k"},
        same_family_override=False,
    )
    assert ev2 is not None and ev2.rubric_version == RUBRIC_VERSION_EXAM_GEN
    assert ev2.overall_score == 4.67

    # 3. exam_scoring
    job3 = await claim_next_rsi_eval_job(db_session, "worker-m2-test")
    assert job3 is not None and job3.id == score_job_id
    score_adapter = _FakeJudgeAdapter(
        ExamScoringJudgeResult(evidence_alignment=4, calibration_consistency=5, failure_tags=[], rationale="Well calibrated.")
    )
    ev3 = await evaluate_rsi_job(
        db_session,
        job3,
        adapter=score_adapter,
        cfg_override={"provider": "openai", "model": "gpt-4o", "base_url": "https://api.openai.com/v1", "api_key": "k"},
        same_family_override=False,
    )
    assert ev3 is not None and ev3.rubric_version == RUBRIC_VERSION_EXAM_SCORING
    assert ev3.overall_score == 4.5


@pytest.mark.asyncio
async def test_m2_runaway_safety_fuse_trips_and_skips_job(db_session, test_workspace, monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "rsi_judge_hourly_max_calls", 1)
    monkeypatch.setattr(cfg, "rsi_judge_daily_max_cny", 30.0)

    uid = uuid4().hex[:8]
    # Seed one completed eval in the last hour to hit cap=1
    seed_job = RsiEvalJob(
        target_kind="study_chat",
        target_id=f"msg:fuse-seed-{uid}",
        workspace_id=test_workspace.id,
        status=RsiEvalJob.STATUS_COMPLETED,
    )
    db_session.add(seed_job)
    await db_session.flush()
    db_session.add(
        RsiOnlineEval(
            job_id=seed_job.id,
            target_kind="study_chat",
            target_id=f"msg:fuse-seed-{uid}",
            workspace_id=test_workspace.id,
            rubric_version=RUBRIC_VERSION_CHAT,
            overall_score=4.5,
            cost_cny=0.01,
            created_at=datetime.now(timezone.utc),
        )
    )
    next_job = RsiEvalJob(
        target_kind="study_chat",
        target_id=f"msg:fuse-target-{uid}",
        workspace_id=test_workspace.id,
        status=RsiEvalJob.STATUS_RUNNING,
        attempts=1,
    )
    db_session.add(next_job)
    await db_session.commit()

    fuse = await check_judge_safety_fuse(db_session)
    assert fuse["tripped"] is True
    assert "hourly_calls_cap_reached" in (fuse["reason"] or "")

    fake = _FakeJudgeAdapter(
        StudyChatJudgeResult(groundedness=5, tool_efficiency=5, instruction_following=5, helpfulness=5, rationale="unused")
    )
    res = await evaluate_rsi_job(
        db_session,
        next_job,
        adapter=fake,
        cfg_override={"provider": "openai", "model": "gpt-4o-mini", "base_url": "https://api.openai.com/v1", "api_key": "k"},
    )
    assert res is None
    assert len(fake.calls) == 0
    await db_session.refresh(next_job)
    assert next_job.status == RsiEvalJob.STATUS_SKIPPED_FUSE


@pytest.mark.asyncio
async def test_m2_heterogeneous_judge_config_resolution(monkeypatch):
    cfg = get_settings()
    monkeypatch.setattr(cfg, "rsi_judge_provider", "gemini")
    monkeypatch.setattr(cfg, "rsi_judge_model", "gemini-2.5-flash")
    monkeypatch.setattr(cfg, "rsi_judge_base_url", "https://generativelanguage.googleapis.com/v1beta/openai")
    monkeypatch.setattr(cfg, "rsi_judge_api_key", "judge-secret-token")

    resolved, same_family = await resolve_judge_llm_config(target_model="deepseek-chat")
    assert resolved is not None
    assert resolved["model"] == "gemini-2.5-flash"
    assert resolved["output_limit"] >= 2048
    assert same_family is False

    _, same_family_2 = await resolve_judge_llm_config(target_model="gemini-2.5-flash")
    assert same_family_2 is True

    # Cross-variant same-family detection (strip vendor prefixes)
    from app.ai.rsi.online_judge import infer_model_family, is_same_model_family

    assert infer_model_family("volcengine/deepseek-v4.1-flash") == "deepseek"
    assert infer_model_family("qwen4-max") == "qwen"
    assert infer_model_family("moonshot/kimi-k3.1-pro") == "kimi"
    assert is_same_model_family("deepseek-v4-pro", "deepseek-v4-flash") is True
    assert is_same_model_family("qwen4-max", "deepseek-v4-flash") is False


@pytest.mark.asyncio
async def test_m5_token_fuse_and_structured_cost_accumulation(db_session, test_workspace, monkeypatch):
    """Verify StructuredCallResult accumulates cost_cny across repairs and token fuse trips cleanly."""
    from app.ai.llm.adapter.types import LLMCallResult
    from app.ai.llm.structured_output import run_structured_completion

    class _RepairAdapter:
        def __init__(self):
            self.n = 0

        async def _effective(self):
            return {"provider": "gateway", "model": "qwen4-max", "base_url": "https://example.invalid/v1", "api_key": "k"}

        async def complete(self, messages, **kwargs):
            self.n += 1
            if self.n == 1:
                return LLMCallResult(
                    ok=True,
                    content='{"groundedness": 99}',  # fails Pydantic le=5 -> triggers repair
                    usage={"prompt_tokens": 200, "completion_tokens": 50, "total_tokens": 250},
                    meta={"cost_cny": 0.0015},
                )
            return LLMCallResult(
                ok=True,
                content='{"groundedness": 5, "tool_efficiency": 5, "instruction_following": 5, "helpfulness": 4, "failure_tags": [], "rationale": "Solid reply."}',
                usage={"prompt_tokens": 300, "completion_tokens": 80, "total_tokens": 380},
                meta={"cost_cny": 0.0025},
            )

    res = await run_structured_completion(
        _RepairAdapter(),
        [{"role": "user", "content": "hi"}],
        StudyChatJudgeResult,
        repair_shots=1,
    )
    assert res.ok is True
    assert res.repair_used is True
    assert res.cost_cny == pytest.approx(0.004)
    assert res.usage is not None and res.usage["total_tokens"] == 630

    # Token-budget safety fuse trips even when cost_cny is 0 (unpriced relay)
    cfg = get_settings()
    monkeypatch.setattr(cfg, "rsi_judge_hourly_max_calls", 9999)
    monkeypatch.setattr(cfg, "rsi_judge_daily_max_cny", 9999.0)
    monkeypatch.setattr(cfg, "rsi_judge_daily_max_tokens", 10_000)

    uid = uuid4().hex[:8]
    tok_job = RsiEvalJob(
        target_kind="study_chat",
        target_id=f"msg:tok-fuse-{uid}",
        workspace_id=test_workspace.id,
        status=RsiEvalJob.STATUS_COMPLETED,
    )
    db_session.add(tok_job)
    await db_session.flush()
    db_session.add(
        RsiOnlineEval(
            job_id=tok_job.id,
            target_kind="study_chat",
            target_id=f"msg:tok-fuse-{uid}",
            workspace_id=test_workspace.id,
            rubric_version=RUBRIC_VERSION_CHAT,
            overall_score=4.2,
            cost_cny=0.0,
            total_tokens=12_000,
            created_at=datetime.now(timezone.utc),
        )
    )
    await db_session.commit()

    fuse = await check_judge_safety_fuse(db_session)
    assert fuse["tripped"] is True
    assert "daily_tokens_cap_reached" in (fuse["reason"] or "")


@pytest.mark.asyncio
async def test_m2_default_adapter_and_fallback_config_imports_succeed(db_session, test_workspace, monkeypatch):
    """Ensure production default path (adapter=None & fallback get_llm_config) never raises ImportError."""
    from app.ai.llm import adapter as llm_adapter_mod

    cfg = get_settings()
    monkeypatch.setattr(cfg, "rsi_judge_model", "")
    monkeypatch.setattr(cfg, "rsi_judge_api_key", "")
    monkeypatch.setattr(cfg, "rsi_judge_base_url", "")

    async def _fake_get_llm_config():
        return {
            "provider": "gateway",
            "model": "deepseek-v4-flash",
            "base_url": "https://example.invalid/v1",
            "api_key": "k",
        }

    monkeypatch.setattr(llm_adapter_mod, "get_llm_config", _fake_get_llm_config)
    fallback_cfg, same_family = await resolve_judge_llm_config(target_model="deepseek-v4-flash")
    assert fallback_cfg is not None and fallback_cfg["model"] == "deepseek-v4-flash"
    assert same_family is True

    async def _fake_complete_structured(self, messages, schema_cls, **kwargs):
        return SimpleNamespace(
            ok=True,
            parsed=StudyChatJudgeResult(
                groundedness=4,
                tool_efficiency=4,
                instruction_following=5,
                helpfulness=4,
                failure_tags=[],
                rationale="Verified default adapter import path.",
            ),
            cost_cny=0.001,
            usage={"prompt_tokens": 100, "completion_tokens": 40, "total_tokens": 140},
            error_kind=None,
        )

    monkeypatch.setattr(llm_adapter_mod.AgentAdapter, "complete_structured", _fake_complete_structured)

    uid = uuid4().hex[:8]
    job = RsiEvalJob(
        target_kind="study_chat",
        target_id=f"msg:default-import-{uid}",
        workspace_id=test_workspace.id,
        status=RsiEvalJob.STATUS_RUNNING,
        attempts=1,
        payload_snapshot={"question": "q", "reply": "a", "model": "deepseek-v4-flash"},
    )
    db_session.add(job)
    await db_session.commit()

    ev = await evaluate_rsi_job(
        db_session,
        job,
        cfg_override={"provider": "gateway", "model": "qwen4-max", "base_url": "https://example.invalid/v1", "api_key": "k"},
        same_family_override=False,
    )
    assert ev is not None
    assert ev.overall_score == 4.2
    await db_session.refresh(job)
    assert job.status == RsiEvalJob.STATUS_COMPLETED
