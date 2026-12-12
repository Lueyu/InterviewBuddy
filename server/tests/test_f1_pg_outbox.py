"""Wave 4 F1 tests: cross-node PostgreSQL assessment_step_outbox, ACK sweep, and real kill -9 recovery."""
from __future__ import annotations

import json
from copy import deepcopy
import os
import subprocess
import sys
import threading
import time
from datetime import timedelta
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from uuid import uuid4

import pytest
import pytest_asyncio
from sqlalchemy import select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.config import get_settings
from app.models import AssessmentStepOutbox, Exam, ExamAnswer, ExamQuestion, Question, ScoringRun, ScoringStep, Skill
from app.domains.assessment import jobs
from app.domains.assessment import worker
from app.ai.eval.rubric_contract import JUDGE_VERSION, AssessmentJudgeError
from app.domains.assessment.versions import question_snapshot
from app.platform.runtime.failure_signals import failure_snapshot
from app.domains.assessment.runtime_cfg import runtime_config
from app.domains.project.runtime_cfg import model_fingerprint


async def _prepare_fixture(session, workspace, cfg: dict):
    skill = Skill(key="f1-" + uuid4().hex[:12], name="F1 Outbox Skill")
    session.add(skill)
    await session.flush()
    exam = Exam(
        workspace_id=workspace.id,
        title="F1 Cross-Node Outbox Fixture",
        kind="diagnosis",
        status="ACTIVE",
        questions=[],
        duration_minutes=30,
    )
    session.add(exam)
    await session.flush()
    question = Question(
        short_code="F1-" + uuid4().hex[:12],
        workspace_id=workspace.id,
        title="Explain transactional outbox recovery",
        qtype="open",
        topic="distributed-systems",
        skill_id=skill.id,
        skill=skill,
        rubric={
            "max_points": 5,
            "points": [{"title": "Transactional outbox", "detail": "Persist result before ACK and fence stale workers."}],
        },
    )
    session.add(question)
    await session.flush()
    eq = ExamQuestion(
        exam_id=exam.id,
        question_id=question.id,
        question=question,
        order_no=1,
        creation_snapshot=question_snapshot(question),
        answer=ExamAnswer(text_answer="Persist paid LLM output in PostgreSQL outbox keyed by step_id and input_hash.", revision=0, max_points=5),
    )
    exam.questions.append(eq)
    await session.flush()

    orig_runtime = jobs.runtime_config

    async def fixture_runtime(*args, **kwargs):
        return dict(cfg), {}, {}

    jobs.runtime_config = fixture_runtime
    try:
        run = await jobs.enqueue(session, workspace, exam)
    finally:
        jobs.runtime_config = orig_runtime
    await session.commit()
    return exam, run


def _make_judge_payload(rubric: dict, text: str, question_id: int, answer_revision_id: int) -> dict:
    criteria = rubric["criteria"]
    return {
        "question_id": question_id,
        "answer_revision_id": answer_revision_id,
        "rubric_version": rubric["rubric_version"],
        "judge_version": JUDGE_VERSION,
        "criterion_scores": [
            {
                "criterion_id": c["criterion_id"],
                "score": 3,
                "max_score": 4,
                "answer_quotes": [text],
                "satisfied_anchors": [a["anchor_id"] for a in c["score_anchors"] if a["score"] == 3],
                "missing_points": ["Minor operational detail"],
                "reasoning_summary": "Solid outbox explanation",
                "why_not_higher": "Minor operational detail",
            }
            for c in criteria
        ],
        "critical_errors": [],
        "strengths": ["Accurate recovery model"],
        "improvements": ["Mention fencing monotonicity"],
    }


def _start_judge_server(rubric: dict, text: str, question_id: int, answer_revision_id: int):
    calls = {"count": 0}
    lock = threading.Lock()
    payload = _make_judge_payload(rubric, text, question_id, answer_revision_id)

    class _Handler(BaseHTTPRequestHandler):
        def do_POST(self):
            length = int(self.headers.get("Content-Length") or 0)
            _ = self.rfile.read(length) if length else b""
            with lock:
                calls["count"] += 1
            body = json.dumps(
                {
                    "id": "chatcmpl-f1-fixture",
                    "object": "chat.completion",
                    "model": "fixture-f1-model",
                    "choices": [
                        {
                            "index": 0,
                            "finish_reason": "stop",
                            "message": {"role": "assistant", "content": json.dumps(payload, ensure_ascii=False)},
                        }
                    ],
                    "usage": {"prompt_tokens": 120, "completion_tokens": 80, "total_tokens": 200},
                },
                ensure_ascii=False,
            ).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, format, *args):
            return

    server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    return server, calls


@pytest.mark.asyncio
async def test_f1_cross_node_pg_recovery_writes_zero_local_files(db_session, test_workspace, monkeypatch):
    from test_assessment_reliability import prepared, result_for

    monkeypatch.setattr(worker, "OUTBOX_ROOT", worker._DEFAULT_OUTBOX_ROOT)
    exam, run, config = await prepared(db_session, test_workspace, monkeypatch)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    calls = 0

    async def runtime(*args, **kwargs):
        return config, {}, {}

    async def fake_eval(claim, cfg, repair=None):
        nonlocal calls
        calls += 1
        return result_for(claim)

    monkeypatch.setattr(worker, "runtime_config", runtime)
    monkeypatch.setattr(worker, "evaluate", fake_eval)

    claim_a = await jobs.claim_step(db_session, "worker-node-a")
    assert claim_a is not None
    orig_complete = jobs.complete_step

    async def crash_after_outbox(*args, **kwargs):
        raise RuntimeError("synthetic node A network loss before step ACK")

    monkeypatch.setattr(jobs, "complete_step", crash_after_outbox)
    await worker.execute_claim(claim_a, "worker-node-a", factory)
    assert calls == 1

    local_folder = worker._DEFAULT_OUTBOX_ROOT / worker.digest(str(db_session.get_bind().url))[:24]
    assert not local_folder.exists()

    pg_row = await db_session.scalar(
        select(AssessmentStepOutbox).where(
            AssessmentStepOutbox.step_id == claim_a.step_id,
            AssessmentStepOutbox.input_hash == claim_a.input_hash,
        )
    )
    assert pg_row is not None
    assert pg_row.acknowledged_at is None
    assert pg_row.fencing_token == claim_a.fencing_token

    step = await db_session.get(ScoringStep, claim_a.step_id)
    assert step.status == "RUNNING"
    step.lease_expires_at = jobs.now() - timedelta(seconds=2)
    await db_session.commit()

    # Node B claims the expired step on a clean machine with zero local files.
    monkeypatch.setattr(jobs, "complete_step", orig_complete)
    claim_b = await jobs.claim_step(db_session, "worker-node-b")
    assert claim_b is not None and claim_b.fencing_token > claim_a.fencing_token
    await worker.execute_claim(claim_b, "worker-node-b", factory)

    assert calls == 1
    assert not local_folder.exists()
    await db_session.refresh(step)
    await db_session.refresh(pg_row)
    assert step.status == "SUCCEEDED"
    assert pg_row.acknowledged_at is not None
    assert step.attempts[-1]["request_meta"]["recovered_from_pg_outbox"] is True
    assert step.attempts[-1]["request_meta"]["request_started"] is False
    assert step.attempts[-1]["outbox_identity"]["storage"] == "postgresql"


@pytest.mark.asyncio
async def test_f1_ack_gated_ttl_sweep_and_tamper_guard(db_session, test_workspace, monkeypatch):
    from test_assessment_reliability import prepared, result_for

    monkeypatch.setattr(worker, "OUTBOX_ROOT", worker._DEFAULT_OUTBOX_ROOT)
    _, _, config = await prepared(db_session, test_workspace, monkeypatch)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    monkeypatch.setattr(worker, "runtime_config", lambda *a, **k: _async_tuple(config))
    claim = await jobs.claim_step(db_session, "worker-ack-test")
    await worker.save_pg_outbox(factory, claim, result_for(claim))

    # Idempotent duplicate save keeps first writer identity in same generation.
    first = await db_session.scalar(
        select(AssessmentStepOutbox).where(AssessmentStepOutbox.step_id == claim.step_id)
    )
    assert first is not None
    await worker.save_pg_outbox(factory, claim, result_for(claim))
    rows = list((await db_session.scalars(select(AssessmentStepOutbox).where(AssessmentStepOutbox.step_id == claim.step_id))).all())
    assert len(rows) == 1

    # Un-acknowledged PG outbox must NEVER be deleted even with ttl_seconds=0.
    removed = await worker.sweep_outbox(factory, str(db_session.get_bind().url), ttl_seconds=0)
    assert removed == 0

    # Tampered sha256 fails closed without calling LLM.
    orig_sha = first.result_sha256
    first.result_sha256 = "0" * 64
    await db_session.commit()
    before_invalid = failure_snapshot()["counts"].get("outbox_invalid", 0)
    pg_id, pg_res = await worker.recoverable_pg_outbox(factory, claim)
    assert pg_id is None and pg_res is None
    assert failure_snapshot()["counts"].get("outbox_invalid", 0) == before_invalid + 1

    # Restore valid sha256 -> ACK step -> sweep honors TTL.
    first.result_sha256 = orig_sha
    await db_session.commit()
    pg_id, pg_res = await worker.recoverable_pg_outbox(factory, claim)
    assert pg_id is not None and pg_res is not None
    async with factory() as session:
        applied = await jobs.complete_step(session, claim, pg_res, outbox_identity=pg_id)
    assert applied is True

    # Fresh ACK (within 60s TTL) is retained; once older than TTL, sweep deletes it.
    assert await worker.sweep_outbox(factory, str(db_session.get_bind().url), ttl_seconds=60) == 0
    await db_session.refresh(first)
    assert first.acknowledged_at is not None
    first.acknowledged_at = jobs.now() - timedelta(seconds=120)
    await db_session.commit()
    assert await worker.sweep_outbox(factory, str(db_session.get_bind().url), ttl_seconds=60) == 1


async def _async_tuple(config):
    return config, {}, {}


@pytest_asyncio.fixture
async def f1_owner_model(db_session, test_workspace, secrets_key, monkeypatch):
    """Real owner + encrypted synthetic platform model shared by both OS workers."""
    from app.models import AppSetting, User
    from app.models.auth import AuthAccount
    from app.ai.llm.model_registry import save_llm_registry
    from sqlalchemy import delete

    keys = ("llm", "llm_registry")
    previous = {}
    missing = object()
    for key in keys:
        row = await db_session.get(AppSetting, key)
        previous[key] = deepcopy(row.value) if row is not None else missing
    user = User(email="f1-" + uuid4().hex + "@fixture.invalid", display_name="F1 owner")
    db_session.add(user)
    await db_session.flush()
    account = AuthAccount(username="f1-" + uuid4().hex[:20], display_name="F1 owner", user_id=user.id,
                          password_hash="not-used", workspace_id=test_workspace.id, is_owner=True)
    db_session.add(account)
    await db_session.flush()
    test_workspace.owner_account_id = account.id
    await db_session.commit()
    account_id, user_id = account.id, user.id

    async def configure(base_url):
        await save_llm_registry({"providers": [{"id": "f1-fixture", "provider": "openai",
            "base_url": base_url, "api_key": "fixture-not-a-live-key",
            "models": [{"model": "fixture-f1-model", "enabled": True}]}],
            "default_model_id": "f1-fixture::fixture-f1-model"}, session=db_session)
        monkeypatch.setenv("PRIVATE_LLM_PRICES", json.dumps([{"provider": "openai", "base_url": base_url,
            "model": "fixture-f1-model", "input_cny_per_million": "2", "output_cny_per_million": "12"}]))
        get_settings.cache_clear()

    try:
        yield configure
    finally:
        await db_session.rollback()
        for key in keys:
            row = await db_session.get(AppSetting, key)
            if previous[key] is missing:
                await db_session.execute(delete(AppSetting).where(AppSetting.key == key))
            elif row is not None:
                row.value = previous[key]
            else:
                db_session.add(AppSetting(key=key, value=previous[key]))
        test_workspace.owner_account_id = None
        await db_session.flush()
        await db_session.execute(delete(AuthAccount).where(AuthAccount.id == account_id))
        await db_session.execute(delete(User).where(User.id == user_id))
        await db_session.commit()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_f1_real_subprocess_kill9_zero_double_pay(db_session, test_workspace, monkeypatch, f1_owner_model):
    """Real OS process kill (-9/SIGKILL) after PG outbox write, taken over by clean Node B process."""
    import asyncio
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
    from sqlalchemy.pool import NullPool

    workspace_id = test_workspace.id
    test_db_url = os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL") or os.environ["DATABASE_URL"]
    monkeypatch.setenv("LLM_PROVIDER", "openai")
    monkeypatch.setenv("LLM_MODEL", "fixture-f1-model")
    monkeypatch.setenv("LLM_API_KEY", "fixture-not-a-live-key")
    monkeypatch.setenv("LLM_BASE_URL", "http://127.0.0.1:1/v1")
    get_settings.cache_clear()

    await f1_owner_model("http://127.0.0.1:1/v1")
    cfg, _, _ = await runtime_config(db_session, test_workspace.id)
    assert cfg["source"] == "owner_default" and cfg["model"] == "fixture-f1-model"
    _, run = await _prepare_fixture(db_session, test_workspace, cfg)
    step = await db_session.scalar(select(ScoringStep).where(ScoringStep.run_id == run.id))
    step_id = step.id
    step_input = step.input_json

    server, calls = _start_judge_server(
        step_input["rubric"],
        step_input["submitted_answer"]["text_answer"],
        step_input["question_id"],
        step_input["answer_revision_id"],
    )
    origin = f"http://127.0.0.1:{server.server_address[1]}"
    base_url = f"{origin}/v1"

    try:
        monkeypatch.setenv("LLM_BASE_URL", base_url)
        monkeypatch.setenv("MODEL_LOCAL_ORIGINS", json.dumps([origin]))
        await f1_owner_model(base_url)
        cfg, _, _ = await runtime_config(db_session, test_workspace.id)
        run_row = await db_session.get(ScoringRun, run.id)
        run_row.model_fingerprint = model_fingerprint(cfg)
        await db_session.commit()

        child_env = {
            **os.environ,
            "DATABASE_URL": test_db_url,
            "INTERVIEWBUDDY_TEST_DATABASE_URL": test_db_url,
            "LLM_PROVIDER": "openai",
            "LLM_MODEL": "fixture-f1-model",
            "LLM_API_KEY": "fixture-not-a-live-key",
            "LLM_BASE_URL": base_url,
            "MODEL_LOCAL_ORIGINS": json.dumps([origin]),
            "PYTHONUNBUFFERED": "1",
        }
        server_root = str(Path(__file__).resolve().parents[1])

        worker_a_code = (
            "import asyncio, os\n"
            "from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine\n"
            "from sqlalchemy.pool import NullPool\n"
            "from app.config import get_settings\n"
            "get_settings.cache_clear()\n"
            "from app.domains.assessment import jobs, worker\n"
            "async def main():\n"
            "    eng = create_async_engine(os.environ['INTERVIEWBUDDY_TEST_DATABASE_URL'], poolclass=NullPool)\n"
            "    fac = async_sessionmaker(eng, expire_on_commit=False, autoflush=False)\n"
            "    try:\n"
            "        orig_complete = jobs.complete_step\n"
            "        async def stall_after_outbox(*args, **kwargs):\n"
            "            print('PG_OUTBOX_SAVED', flush=True)\n"
            "            await asyncio.sleep(30)\n"
            "            return await orig_complete(*args, **kwargs)\n"
            "        jobs.complete_step = stall_after_outbox\n"
            "        async with fac() as session:\n"
            "            claim = await jobs.claim_step(session, 'node-a-kill9')\n"
            "        assert claim is not None\n"
            "        await worker.execute_claim(claim, 'node-a-kill9', fac)\n"
            "    finally:\n"
            "        await eng.dispose()\n"
            "asyncio.run(main())\n"
        )
        proc_a = subprocess.Popen(
            [sys.executable, "-c", worker_a_code],
            cwd=server_root,
            env=child_env,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )
        deadline = time.monotonic() + 20.0
        saw_outbox = False
        while time.monotonic() < deadline:
            line = await asyncio.to_thread(proc_a.stdout.readline)
            if "PG_OUTBOX_SAVED" in line:
                saw_outbox = True
                break
            if proc_a.poll() is not None:
                break
        if not saw_outbox:
            err = proc_a.stderr.read()
            proc_a.kill()
            raise AssertionError(f"Worker A did not reach outbox write before exiting ({proc_a.returncode}): {err}")

        # Brutal uncatchable termination (Windows TerminateProcess / POSIX SIGKILL / kill -9).
        proc_a.kill()
        await asyncio.to_thread(proc_a.wait, 10)
        assert calls["count"] == 1

        eng = create_async_engine(test_db_url, poolclass=NullPool)
        fac = async_sessionmaker(eng, expire_on_commit=False, autoflush=False)
        try:
            async with fac() as session:
                step_mid = await session.get(ScoringStep, step_id)
                assert step_mid.status == "RUNNING"
                step_mid.lease_expires_at = jobs.now() - timedelta(seconds=5)
                await session.commit()
        finally:
            await eng.dispose()

        worker_b_code = (
            "import asyncio, os\n"
            "from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine\n"
            "from sqlalchemy.pool import NullPool\n"
            "from app.config import get_settings\n"
            "get_settings.cache_clear()\n"
            "from app.domains.assessment import jobs, worker\n"
            "async def main():\n"
            "    eng = create_async_engine(os.environ['INTERVIEWBUDDY_TEST_DATABASE_URL'], poolclass=NullPool)\n"
            "    fac = async_sessionmaker(eng, expire_on_commit=False, autoflush=False)\n"
            "    try:\n"
            "        async with fac() as session:\n"
            "            claim = await jobs.claim_step(session, 'node-b-takeover')\n"
            "        assert claim is not None\n"
            "        await worker.execute_claim(claim, 'node-b-takeover', fac)\n"
            "    finally:\n"
            "        await eng.dispose()\n"
            "asyncio.run(main())\n"
        )
        res_b = await asyncio.to_thread(
            subprocess.run,
            [sys.executable, "-c", worker_b_code],
            cwd=server_root,
            env=child_env,
            capture_output=True,
            text=True,
            timeout=25,
        )
        assert res_b.returncode == 0, res_b.stderr

        db_session.expire_all()
        step_final = await db_session.get(ScoringStep, step_id)
        outbox = await db_session.scalar(
            select(AssessmentStepOutbox).where(AssessmentStepOutbox.step_id == step_id)
        )
        assert step_final.status == "SUCCEEDED"
        assert outbox is not None and outbox.acknowledged_at is not None
        assert step_final.attempts[-1]["request_meta"]["recovered_from_pg_outbox"] is True
        assert step_final.attempts[-1]["outbox_identity"]["storage"] == "postgresql"
        assert calls["count"] == 1
        from app.models.private_model import PrivateModelCall
        charges = list((await db_session.scalars(select(PrivateModelCall).where(
            PrivateModelCall.workspace_id == workspace_id))).all())
        assert len(charges) == 1
        assert charges[0].billing_mode == "metered" and charges[0].state == "SETTLED"
        assert charges[0].charged_nano_cny == charges[0].actual_nano_cny > 0
        assert (charges[0].prompt_tokens, charges[0].completion_tokens) == (120, 80)
    finally:
        server.shutdown()
        server.server_close()
        get_settings.cache_clear()


@pytest.mark.asyncio
async def test_f1_same_generation_resume_overwrites_corrupt_outbox(db_session, test_workspace, monkeypatch):
    """jobs.resume() preserves run.generation while bumping fencing_token and must replace corrupt outbox."""
    from test_assessment_reliability import prepared, result_for

    monkeypatch.setattr(worker, "OUTBOX_ROOT", worker._DEFAULT_OUTBOX_ROOT)
    exam, run, config = await prepared(db_session, test_workspace, monkeypatch)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "runtime_config", lambda *a, **k: _async_tuple(config))

    async def forbidden_eval(*args, **kwargs):
        pytest.fail("Unknown corrupt outbox must not auto-call LLM before explicit resume")

    monkeypatch.setattr(worker, "evaluate", forbidden_eval)
    claim1 = await jobs.claim_step(db_session, "worker-corrupt-1")
    assert claim1 is not None
    await worker.save_pg_outbox(factory, claim1, result_for(claim1))

    # Corrupt stored outbox row and force step to look timed out so recovery hits OUTCOME_UNKNOWN.
    row = await db_session.scalar(select(AssessmentStepOutbox).where(AssessmentStepOutbox.step_id == claim1.step_id))
    row.result_sha256 = "f" * 64
    step = await db_session.get(ScoringStep, claim1.step_id)
    step.lease_expires_at = jobs.now() - timedelta(seconds=2)
    await db_session.commit()

    claim2 = await jobs.claim_step(db_session, "worker-corrupt-2")
    assert claim2 is not None and claim2.generation == claim1.generation and claim2.fencing_token > claim1.fencing_token
    await worker.execute_claim(claim2, "worker-corrupt-2", factory)
    await db_session.refresh(step)
    assert step.status == "FAILED" and step.error_category == "OUTCOME_UNKNOWN"

    # Explicit human/owner resume keeps same generation while advancing step fencing_token on next claim.
    await worker.reconcile(factory)
    await jobs.resume(db_session, test_workspace, exam)
    await db_session.commit()

    eval_calls = 0

    async def valid_eval(claim, cfg, repair=None):
        nonlocal eval_calls
        eval_calls += 1
        return result_for(claim)

    monkeypatch.setattr(worker, "evaluate", valid_eval)
    claim3 = await jobs.claim_step(db_session, "worker-resume-3")
    assert claim3 is not None and claim3.generation == claim1.generation and claim3.fencing_token > claim2.fencing_token
    await worker.execute_claim(claim3, "worker-resume-3", factory)

    await db_session.refresh(step)
    await db_session.refresh(row)
    assert eval_calls == 1
    assert step.status == "SUCCEEDED"
    assert row.fencing_token == claim3.fencing_token
    assert row.result_sha256 == worker.digest(row.result_json)
    assert row.acknowledged_at is not None


@pytest.mark.asyncio
async def test_f1_stale_fencing_token_rejected_on_save_and_recover(db_session, test_workspace, monkeypatch):
    from dataclasses import replace
    from test_assessment_reliability import prepared, result_for

    monkeypatch.setattr(worker, "OUTBOX_ROOT", worker._DEFAULT_OUTBOX_ROOT)
    _, _, config = await prepared(db_session, test_workspace, monkeypatch)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "runtime_config", lambda *a, **k: _async_tuple(config))

    claim1 = await jobs.claim_step(db_session, "stale-worker-1")
    step = await db_session.get(ScoringStep, claim1.step_id)
    step.lease_expires_at = jobs.now() - timedelta(seconds=2)
    await db_session.commit()

    claim2 = await jobs.claim_step(db_session, "fresh-worker-2")
    assert claim2 is not None and claim2.fencing_token > claim1.fencing_token

    # Stale claim1 must fail closed with LostLease on save_pg_outbox and never overwrite newer state.
    with pytest.raises(worker.LostLease):
        await worker.save_pg_outbox(factory, claim1, result_for(claim1))

    await worker.save_pg_outbox(factory, claim2, result_for(claim2))
    # Stale/out-of-range claim_zero with lower fencing_token than DB row must be rejected on read.
    lower_claim = replace(claim1, fencing_token=0)
    before_invalid = failure_snapshot()["counts"].get("outbox_invalid", 0)
    assert await worker.recoverable_pg_outbox(factory, lower_claim) == (None, None)
    assert failure_snapshot()["counts"].get("outbox_invalid", 0) == before_invalid + 1


@pytest.mark.asyncio
async def test_f1_non_dict_jsonb_and_quarantined_sweep_guards(db_session, test_workspace, monkeypatch):
    from test_assessment_reliability import prepared, result_for
    from app.platform.runtime.recovery_control import RecoveryBlocked

    monkeypatch.setattr(worker, "OUTBOX_ROOT", worker._DEFAULT_OUTBOX_ROOT)
    _, _, config = await prepared(db_session, test_workspace, monkeypatch)
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(worker, "runtime_config", lambda *a, **k: _async_tuple(config))

    claim = await jobs.claim_step(db_session, "worker-nondict")
    await worker.save_pg_outbox(factory, claim, result_for(claim))
    row = await db_session.scalar(select(AssessmentStepOutbox).where(AssessmentStepOutbox.step_id == claim.step_id))

    # Even with matching digest, non-dict JSONB must map to outbox_invalid + OUTCOME_UNKNOWN, never INTERNAL_ERROR.
    bad_list = ["not", "a", "dict"]
    row.result_json = bad_list
    row.result_sha256 = worker.digest(bad_list)
    row.acknowledged_at = jobs.now() - timedelta(hours=1)
    await db_session.commit()

    before_invalid = failure_snapshot()["counts"].get("outbox_invalid", 0)
    assert await worker.recoverable_pg_outbox(factory, claim) == (None, None)
    assert failure_snapshot()["counts"].get("outbox_invalid", 0) == before_invalid + 1

    # Sweep must refuse when step is not SUCCEEDED even if acknowledged_at is set and expired.
    assert await worker.sweep_pg_outbox(factory, ttl_seconds=0) == 0

    # Sweep must refuse when recovery_control reports QUARANTINED.
    async def quarantined(_session):
        raise RecoveryBlocked()

    monkeypatch.setattr("app.platform.runtime.recovery_control.require_normal", quarantined)
    assert await worker.sweep_pg_outbox(factory, ttl_seconds=0) == 0

