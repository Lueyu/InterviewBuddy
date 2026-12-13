"""Wave 4 F4 tests: graceful worker drain, pre-RPC/mid-flight lease release, API lifespan shutdown, and deploy contracts."""
from __future__ import annotations

import asyncio
import os
import signal
import subprocess
import sys
import time
from pathlib import Path
from uuid import uuid4

import pytest
import yaml
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.entrypoints.workers import project_worker as worker
from app.models import (
    AnalysisStep,
    ImportSession,
    Project,
    ProjectAnalysis,
    QuestionGeneration,
    ScoringStep,
    StudyMessage,
    StudySession,
    Trace,
    WorkerHeartbeat,
)
from app.domains.assessment import jobs as assessment_jobs
from app.domains.assessment import worker as assessment_worker
from app.domains.project import jobs as project_jobs

REPO_ROOT = Path(__file__).resolve().parents[2]


async def _make_project_run(session, workspace_id: int, step_keys: list[str], *, uses_model: bool = False):
    project = Project(
        workspace_id=workspace_id,
        name=f"f4-proj-{uuid4().hex[:6]}",
        owner="owner",
        repo="repo",
        branch="main",
        repo_url="https://github.com/owner/repo",
    )
    session.add(project)
    await session.flush()
    run = ProjectAnalysis(
        project_id=project.id,
        workspace_id=workspace_id,
        request_key=f"f4-{uuid4().hex[:10]}",
        status="QUEUED",
        mode="full",
        generation=1,
        pipeline_version="v2",
        prompt_bundle_version=worker.analysis.PROMPT_BUNDLE_VERSION,
        model_config_fingerprint="",
        budget={"max_model_calls": 10},
        usage={"model_calls": 0},
        result_meta={},
    )
    session.add(run)
    await session.flush()
    steps: list[AnalysisStep] = []
    for idx, key in enumerate(step_keys):
        step = AnalysisStep(
            run_id=run.id,
            workspace_id=workspace_id,
            project_id=project.id,
            step_key=key,
            stage="map_module",
            input_hash=f"hash-{idx}-{uuid4().hex[:6]}",
            input_json={"module": key},
            requires=[],
            uses_model=uses_model,
            status="QUEUED",
        )
        session.add(step)
        steps.append(step)
    await session.commit()
    return project, run, steps


@pytest.mark.asyncio
async def test_f4_worker_drains_fast_inflight_scoring_step_and_skips_next(db_session, test_workspace, monkeypatch):
    from test_assessment_reliability import prepared

    _, run, config = await prepared(db_session, test_workspace, monkeypatch, count=2)
    steps = (
        await db_session.scalars(select(ScoringStep).where(ScoringStep.run_id == run.id).order_by(ScoringStep.id))
    ).all()
    step1_id, step2_id = steps[0].id, steps[1].id
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    entered = asyncio.Event()
    finish_gate = asyncio.Event()
    stop = asyncio.Event()

    async def fake_cfg(*_a, **_kw):
        return (dict(config), {}, {})

    async def fake_eval(claim, _cfg, _repair=None):
        entered.set()
        await finish_gate.wait()
        from app.domains.assessment.worker.evaluator import _format_rule_result

        return _format_rule_result(
            claim.payload,
            {"verdict": "PARTIAL", "points": 4.0, "hits": ["Mechanism"], "misses": []},
            reasoning="drained clean",
        )

    monkeypatch.setattr(assessment_worker, "runtime_config", fake_cfg)
    monkeypatch.setattr(assessment_worker, "evaluate", fake_eval)
    monkeypatch.setattr(assessment_worker, "reconcile", lambda *_a, **_kw: _async_val(None))
    monkeypatch.setattr(assessment_worker, "sweep_outbox", lambda *_a, **_kw: _async_val(0))
    from app.domains.study import notes as study_notes

    monkeypatch.setattr(study_notes, "process_next_note_job", lambda *_a, **_kw: _async_val(False))

    runner = asyncio.create_task(
        worker.serve(
            poll_seconds=0.1,
            lease_seconds=45,
            heartbeat_seconds=10,
            factory=factory,
            stop_event=stop,
            drain_timeout_seconds=5.0,
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=10)
    stop.set()
    await asyncio.sleep(0.08)
    finish_gate.set()
    await asyncio.wait_for(runner, timeout=10)

    db_session.expire_all()
    s1 = await db_session.get(ScoringStep, step1_id)
    s2 = await db_session.get(ScoringStep, step2_id)
    assert s1.status == "SUCCEEDED"
    assert s1.lease_owner is None
    assert s2.status == "QUEUED", "Second queued step must not be claimed after stop signal"
    assert s2.lease_owner is None
    hb = await db_session.scalar(select(WorkerHeartbeat).where(WorkerHeartbeat.current_step_id == step1_id))
    assert hb is None


async def _async_val(v):
    return v


@pytest.mark.asyncio
async def test_f4_worker_releases_slow_scoring_step_lease_immediately_on_drain_timeout(db_session, test_workspace, monkeypatch):
    from test_assessment_reliability import prepared

    _, run, config = await prepared(db_session, test_workspace, monkeypatch, count=1)
    step_id = (await db_session.scalar(select(ScoringStep.id).where(ScoringStep.run_id == run.id)))
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    entered = asyncio.Event()
    stop = asyncio.Event()

    async def fake_cfg(*_a, **_kw):
        return (dict(config), {}, {})

    async def slow_eval(*_a, **_kw):
        entered.set()
        await asyncio.sleep(60)
        return {}

    monkeypatch.setattr(assessment_worker, "runtime_config", fake_cfg)
    monkeypatch.setattr(assessment_worker, "evaluate", slow_eval)
    monkeypatch.setattr(assessment_worker, "reconcile", lambda *_a, **_kw: _async_val(None))
    monkeypatch.setattr(assessment_worker, "sweep_outbox", lambda *_a, **_kw: _async_val(0))
    from app.domains.study import notes as study_notes

    monkeypatch.setattr(study_notes, "process_next_note_job", lambda *_a, **_kw: _async_val(False))

    t0 = time.monotonic()
    runner = asyncio.create_task(
        worker.serve(
            poll_seconds=0.1,
            lease_seconds=180,
            heartbeat_seconds=10,
            factory=factory,
            stop_event=stop,
            drain_timeout_seconds=0.15,
        )
    )
    await asyncio.wait_for(entered.wait(), timeout=10)
    stop.set()
    await asyncio.wait_for(runner, timeout=5)
    elapsed = time.monotonic() - t0
    assert elapsed < 4.0, f"Worker took too long ({elapsed:.2f}s) instead of draining within budget"

    db_session.expire_all()
    step = await db_session.get(ScoringStep, step_id)
    assert step.lease_owner is None
    assert step.lease_expires_at is None
    assert step.status == "FAILED"
    assert step.error_category == "OUTCOME_UNKNOWN"


@pytest.mark.asyncio
async def test_f4_pre_rpc_stop_event_releases_scoring_and_project_step_to_queued(db_session, test_workspace, monkeypatch):
    from test_assessment_reliability import prepared

    workspace_id = test_workspace.id
    _, run, config = await prepared(db_session, test_workspace, monkeypatch)
    scoring_step = await db_session.scalar(select(ScoringStep).where(ScoringStep.run_id == run.id))
    assert scoring_step is not None
    scoring_step_id = scoring_step.id
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)

    stop = asyncio.Event()
    eval_calls = 0

    async def set_stop_before_dispatch(*_a, **_kw):
        stop.set()
        return config, {}, {}

    async def forbidden_eval(*_a, **_kw):
        nonlocal eval_calls
        eval_calls += 1
        raise AssertionError("evaluate() must not run after stop_event was triggered pre-RPC")

    monkeypatch.setattr(assessment_worker, "runtime_config", set_stop_before_dispatch)
    monkeypatch.setattr(assessment_worker, "evaluate", forbidden_eval)

    claim = await assessment_jobs.claim_step(db_session, "f4-pre-rpc-worker")
    assert claim is not None
    await assessment_worker.execute_claim(claim, "f4-pre-rpc-worker", factory, stop_event=stop)

    db_session.expire_all()
    refreshed = await db_session.get(ScoringStep, scoring_step_id)
    assert eval_calls == 0
    assert refreshed.status == "QUEUED"
    assert refreshed.lease_owner is None
    assert refreshed.lease_expires_at is None
    assert refreshed.attempt_count == 0

    # Also verify project_jobs.release_step restores QUEUED cleanly
    _, proj_run, proj_steps = await _make_project_run(db_session, workspace_id, ["map:pre-rpc"], uses_model=True)
    proj_run_id = proj_run.id
    proj_step_id = proj_steps[0].id
    p_claim = await project_jobs.claim_step(db_session, "f4-proj-pre-rpc")
    assert p_claim is not None
    assert await project_jobs.release_step(db_session, p_claim) is True
    db_session.expire_all()
    p_step = await db_session.get(AnalysisStep, proj_step_id)
    p_run_refreshed = await db_session.get(ProjectAnalysis, proj_run_id)
    assert p_step.status == "QUEUED"
    assert p_step.lease_owner is None
    assert p_step.attempt_count == 0
    assert p_run_refreshed.usage.get("model_calls") == 0


@pytest.mark.asyncio
async def test_f4_lifespan_shutdown_interrupts_study_chat_import_and_generation_tasks(
    db_session,
    test_workspace,
    monkeypatch,
):
    from app.api.v1 import bank, question_generation
    from app.domains.study import chat as study_chat

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    monkeypatch.setattr(study_chat, "SessionLocal", factory)
    monkeypatch.setattr(bank, "SessionLocal", factory)
    monkeypatch.setattr(question_generation, "SessionLocal", factory)

    sess = StudySession(workspace_id=test_workspace.id, title="F4 Drain Session", active_mode="free")
    db_session.add(sess)
    await db_session.flush()
    msg = StudyMessage(
        session_id=sess.id,
        request_id="f4-chat-drain-1",
        role="assistant",
        status="generating",
        action="ask",
        content="",
        attempt=1,
        coach={"trace": {"calls": []}, "response_language": "zh-CN"},
        expires_at=study_chat.lease_deadline(),
    )
    imp = ImportSession(
        short_code=f"IM-{uuid4().hex[:12]}",
        workspace_id=test_workspace.id,
        filename="f4.txt",
        status="PARSING",
        meta={"progress": {"step": 1, "total": 5}},
    )
    gen = QuestionGeneration(
        workspace_id=test_workspace.id,
        kind="supplement",
        mode="api",
        status="RUNNING",
        request_key=f"f4-gen-{uuid4().hex[:8]}",
        request_json={"count": 1},
        input_snapshot={"generation_language": "zh-CN"},
    )
    db_session.add_all([msg, imp, gen])
    await db_session.commit()
    imp_id = imp.id
    gen_id = gen.id

    chat_entered = asyncio.Event()
    import_entered = asyncio.Event()
    gen_entered = asyncio.Event()

    async def slow_execute_reply(*_a, **_kw):
        chat_entered.set()
        await asyncio.sleep(30)

    monkeypatch.setattr(study_chat, "_execute_reply", slow_execute_reply)

    async def slow_extract(*_a, **_kw):
        import_entered.set()
        await asyncio.sleep(30)
        return []

    monkeypatch.setattr(bank, "_extract_questions", slow_extract)

    async def slow_generate_response(*_a, **_kw):
        gen_entered.set()
        await asyncio.sleep(30)
        return {"text": "{}"}

    monkeypatch.setattr(question_generation.protocol, "generate_response", slow_generate_response)

    chat_task = asyncio.create_task(study_chat.generate_reply(msg.id, 1))
    imp_task = asyncio.create_task(bank._process_import(imp.id, test_workspace.id, raw_items=[], paste_text="Explain Redis cache", filename=None))
    bank._BG_IMPORT_TASKS.add(imp_task)
    imp_task.add_done_callback(bank._BG_IMPORT_TASKS.discard)
    gen_task = asyncio.create_task(question_generation._run(gen.id, test_workspace.id))
    question_generation._running.add(gen_task)
    gen_task.add_done_callback(question_generation._running.discard)

    await asyncio.wait_for(asyncio.gather(chat_entered.wait(), import_entered.wait(), gen_entered.wait()), timeout=10)

    await study_chat.shutdown_active_generations(grace_seconds=0.05)
    await bank.shutdown_import_tasks(grace_seconds=0.05)
    await question_generation.shutdown_generation_tasks(grace_seconds=0.05)

    assert chat_task.done()
    assert imp_task.done()
    assert gen_task.done()

    db_session.expire_all()
    refreshed_imp = await db_session.get(ImportSession, imp_id)
    refreshed_gen = await db_session.get(QuestionGeneration, gen_id)
    imp_trace = await db_session.scalar(select(Trace).where(Trace.short_code == f"TR-IMPORT-{imp_id}"))
    assert refreshed_imp.status == "FAILED"
    assert imp_trace is not None
    assert imp_trace.status == "FAILED"
    assert imp_trace.fail_reason == "shutdown_interrupted"
    assert refreshed_gen.status == "FAILED"
    assert refreshed_gen.error


@pytest.mark.asyncio
async def test_f4_subprocess_real_graceful_drain_and_lease_release(db_session, tmp_path):
    """Real worker subprocess catches shutdown signal/stop-file and exits cleanly."""
    test_db_url = os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL") or os.environ["DATABASE_URL"]
    ready_file = tmp_path / "worker.ready"
    stop_file = tmp_path / "worker.stop"
    server_root = REPO_ROOT / "server"
    env = {
        **os.environ,
        "DATABASE_URL": test_db_url,
        "INTERVIEWBUDDY_TEST_DATABASE_URL": test_db_url,
        "PYTHONUNBUFFERED": "1",
    }
    cmd = [
        sys.executable,
        "-m",
        "app.entrypoints.workers.project_worker",
        "--poll-seconds",
        "0.2",
        "--heartbeat-seconds",
        "5",
        "--drain-timeout",
        "2",
        "--ready-file",
        str(ready_file),
        "--stop-file",
        str(stop_file),
    ]
    proc = subprocess.Popen(cmd, cwd=str(server_root), env=env, stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
    try:
        deadline = time.monotonic() + 20.0
        while not ready_file.exists():
            if proc.poll() is not None:
                out, err = proc.communicate(timeout=5)
                raise AssertionError(f"Worker exited prematurely ({proc.returncode}): {out}\n{err}")
            if time.monotonic() > deadline:
                raise AssertionError("Worker did not become ready within 20s")
            await asyncio.sleep(0.1)

        t0 = time.monotonic()
        if os.name == "nt":
            stop_file.write_text("drain", encoding="utf-8")
        else:
            os.kill(proc.pid, signal.SIGTERM)
        rc = await asyncio.to_thread(proc.wait, 10)
        elapsed = time.monotonic() - t0
        assert rc == 0, proc.stderr.read()
        assert elapsed < 6.0
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=5)
        await db_session.execute(delete(WorkerHeartbeat).where(WorkerHeartbeat.pid == proc.pid))
        await db_session.commit()


def test_f4_deployment_configs_enforce_graceful_shutdown():
    dockerfile = (REPO_ROOT / "server/Dockerfile").read_text(encoding="utf-8")
    assert "--timeout-graceful-shutdown 30" in dockerfile

    personal_compose = yaml.safe_load((REPO_ROOT / "docker-compose.yml").read_text(encoding="utf-8"))
    assert personal_compose["services"]["server"]["stop_grace_period"] == "35s"
    assert personal_compose["services"]["worker"]["stop_grace_period"] == "35s"

    proc_ps1 = (REPO_ROOT / "deploy/personal-processes.ps1").read_text(encoding="utf-8")
    assert "--stop-file" in proc_ps1
    assert "--drain-timeout" in proc_ps1
    assert "GracefulSeconds" in proc_ps1
