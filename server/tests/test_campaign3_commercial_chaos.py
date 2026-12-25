"""Campaign 3 Slice 3B: 5-Item Commercial Chaos Fault-Injection & Config Drift Verification Suite.

Exercises real production state machines against isolated PostgreSQL (zero fake state-machine stubs):
1. Edge WSS mid-RPC disconnect fail-closed + offline mailbox `drain_tasks` recovery & fencing.
2. Grading worker crash + expired lease takeover + zombie fencing rejection + single-billing outbox idempotency.
3. 2C2G concurrency admission gate (E1) + tiered PostgreSQL token-bucket rate limit (E3) concurrent burst.
4. Upstream LLM 429 / ReadTimeout / truncated SSE stream honest root-cause error surfacing.
5. Production config drift read-only auditor (`check_prod_config_drift.py`) with zero secret echoing.
"""
from __future__ import annotations

import asyncio
import json
import subprocess
import sys
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from fastapi import HTTPException
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.eval.rubric_contract import JUDGE_VERSION, validate_judgement
from app.ai.llm.adapter import AgentAdapter
from app.ai.llm.adapter import client as adapter_client_mod
from app.ai.llm.adapter import transport as adapter_transport_mod
from app.ai.llm.billing import BillingScope
from app.config import ApiCategoryQuota, ApiRatePolicy, get_settings
from app.domains.assessment import jobs as assessment_jobs
from app.domains.assessment import worker as assessment_worker
from app.domains.assessment.versions import question_snapshot
from app.domains.assessment.worker.outbox import save_pg_outbox
from app.domains.devices.service import (
    claim_next_task,
    complete_task,
    enqueue_device_task,
)
from app.domains.devices.ws_hub import EdgeWsHub
from app.domains.study.chat.capacity import admit_generation
from app.models import (
    AgentMetric,
    ApiRateBucket,
    AssessmentStepOutbox,
    Device,
    DeviceTask,
    Exam,
    ExamAnswer,
    ExamQuestion,
    PrivateModelCall,
    Question,
    ScoringRun,
    ScoringStep,
    StudyMessage,
    StudySession,
)
from app.platform.runtime.rate_limits import admit as admit_rate_limit
from app.platform.runtime.source_policy import explicit_snippet_only
from scripts.check_prod_config_drift import audit_env_mapping

SERVER_ROOT = Path(__file__).resolve().parents[1]
DRIFT_SCRIPT = SERVER_ROOT / "scripts" / "check_prod_config_drift.py"


@pytest.mark.asyncio
async def test_chaos_1_edge_wss_mid_rpc_disconnect_and_offline_mailbox_drain_recovery(
    db_session, test_workspace
) -> None:
    """Chaos #1: WSS drop mid-RPC fails closed immediately; offline mailbox drains cleanly on reconnect."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    hub = EdgeWsHub()
    sent_frames_conn1: list[dict[str, Any]] = []
    sent_frames_conn2: list[dict[str, Any]] = []
    rpc_sent_ev = asyncio.Event()

    async def _send_1(frame: dict[str, Any]) -> None:
        sent_frames_conn1.append(frame)
        if frame.get("type") == "rpc_request":
            rpc_sent_ev.set()

    async def _send_2(frame: dict[str, Any]) -> None:
        sent_frames_conn2.append(frame)

    async def _noop_close(_code: int, _reason: str) -> None:
        return None

    dev_id: int | None = None
    task_id: str | None = None
    try:
        async with factory() as s:
            dev = Device(
                workspace_id=test_workspace.id,
                name=f"chaos-dev-{uuid4().hex[:6]}",
                token_hash=uuid4().hex + uuid4().hex,
                token_prefix="ib_dev_chaos",
                scopes_json=["tasks:read", "tasks:write"],
                capabilities_json=["docker", "source_disclosure_v1"],
                repos_json=[],
            )
            s.add(dev)
            await s.commit()
            dev_id = dev.id

        conn1 = await hub.register_connection(
            device_id=dev_id,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name="chaos-dev",
            capabilities=["docker", "source_disclosure_v1"],
            send_json=_send_1,
            close_ws=_noop_close,
        )
        await hub.handle_hello(
            dev_id,
            {
                "protocol_version": 2,
                "policy_mode": "workspace",
                "authorized_roots": ["D:/demo"],
                "rpc_methods": ["sandbox_run"],
                "capabilities": ["docker", "source_disclosure_v1"],
            },
        )

        # Fire an RPC and abruptly sever the socket mid-flight.
        rpc_coro = asyncio.create_task(
            hub.dispatch_rpc(
                workspace_id=test_workspace.id,
                device_id=dev_id,
                method="sandbox_run",
                params={"kind": "sandbox.verify_code", "purpose": "snippet_verify", "code": "print(1)", "language": "python"},
                timeout_ms=10_000,
            )
        )
        await asyncio.wait_for(rpc_sent_ev.wait(), timeout=2.0)
        assert hub.unregister_connection(dev_id, conn1.conn_token) is True

        rpc_result = await asyncio.wait_for(rpc_coro, timeout=2.0)
        assert rpc_result["ok"] is False
        assert rpc_result["error_code"] == "DEVICE_OFFLINE"

        # Enqueue an offline durable mailbox task while device is disconnected.
        async with factory() as s:
            task = await enqueue_device_task(
                s,
                workspace_id=test_workspace.id,
                account_id=None,
                kind="sandbox.verify_code",
                params={"code": "print(1 + 1)", "language": "python"},
                device_id=dev_id,
            )
            task_id = task.id
            await s.commit()
            assert task.status == "queued"

        # Device reconnects (epoch 2) -> hub pushes `drain_tasks` wake-up frame.
        conn2 = await hub.register_connection(
            device_id=dev_id,
            workspace_id=test_workspace.id,
            account_id=None,
            device_name="chaos-dev",
            capabilities=["docker", "source_disclosure_v1"],
            send_json=_send_2,
            close_ws=_noop_close,
        )
        assert conn2.connection_epoch == 2
        sent_n = await hub.notify_drain_tasks(test_workspace.id, device_id=dev_id)
        assert sent_n == 1
        assert {"type": "drain_tasks"} in sent_frames_conn2

        # Reconnected daemon claims, guards stale fencing token, completes, and sees empty queue.
        async with factory() as s:
            dev_row = await s.get(Device, dev_id)
            assert dev_row is not None
            claimed = await claim_next_task(s, dev_row)
            await s.commit()
            assert claimed is not None
            assert claimed["id"] == task_id
            assert claimed["fencing_token"] == 1
            lease_token = claimed["lease_token"]

            with pytest.raises(HTTPException) as stale_exc:
                await complete_task(
                    s,
                    device=dev_row,
                    task_id=task_id,
                    lease_token=lease_token,
                    fencing_token=0,
                    result={"ok": True, "exit_code": 0, "stdout": "2\n"},
                )
            assert stale_exc.value.status_code == 409

            done = await complete_task(
                s,
                device=dev_row,
                task_id=task_id,
                lease_token=lease_token,
                fencing_token=1,
                result={"ok": True, "exit_code": 0, "stdout": "2\n"},
            )
            await s.commit()
            assert done["status"] == "done"

            second_claim = await claim_next_task(s, dev_row)
            await s.commit()
            assert second_claim is None
    finally:
        hub.clear()
        async with factory() as clean:
            if task_id is not None:
                await clean.execute(delete(DeviceTask).where(DeviceTask.id == task_id))
            if dev_id is not None:
                await clean.execute(delete(Device).where(Device.id == dev_id))
            await clean.commit()


@pytest.mark.asyncio
async def test_chaos_2_grading_worker_crash_lease_takeover_fencing_and_single_billing(
    db_session, test_workspace, monkeypatch
) -> None:
    """Chaos #2: Worker crash mid-grading -> expired lease takeover -> stale zombie fenced -> LLM called ONCE."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    fake_cfg = {
        "provider": "deepseek",
        "model": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-chaos-fake-key-1234567890",
        "source": "byok",
    }

    async def _fake_runtime_cfg(_session, _ws_id):
        return fake_cfg, "byok", None

    monkeypatch.setattr(assessment_jobs, "runtime_config", _fake_runtime_cfg)
    monkeypatch.setattr(assessment_worker, "runtime_config", _fake_runtime_cfg)

    llm_calls = 0

    async def _counting_evaluate(claim, _cfg, _repair):
        nonlocal llm_calls
        llm_calls += 1
        rubric = claim.payload["rubric"]
        c_list = rubric["criteria"]
        answer_text = claim.payload["submitted_answer"]["text_answer"]
        raw_j = {
            "question_id": claim.payload["question_id"],
            "answer_revision_id": claim.payload["answer_revision_id"],
            "rubric_version": rubric["rubric_version"],
            "judge_version": JUDGE_VERSION,
            "criterion_scores": [
                {
                    "criterion_id": c_list[0]["criterion_id"],
                    "score": 3,
                    "max_score": 4,
                    "answer_quotes": ["increment fencing_token on lease takeover"],
                    "satisfied_anchors": [f"{c_list[0]['criterion_id']}:3"],
                    "missing_points": ["Mention clock skew"],
                    "reasoning_summary": "Explains fencing token increment on takeover.",
                    "why_not_higher": "Missing clock skew discussion.",
                },
                {
                    "criterion_id": c_list[1]["criterion_id"],
                    "score": 3,
                    "max_score": 4,
                    "answer_quotes": ["persist outbox before publish"],
                    "satisfied_anchors": [f"{c_list[1]['criterion_id']}:3"],
                    "missing_points": ["Mention sweep TTL"],
                    "reasoning_summary": "Explains persisting outbox before publishing.",
                    "why_not_higher": "Missing sweep TTL detail.",
                },
            ],
            "critical_errors": [],
            "strengths": ["Covers fencing takeover and transactional outbox persistence."],
            "improvements": ["Discuss outbox retention TTL."],
        }
        validated = validate_judgement(
            raw_j,
            rubric=rubric,
            text=answer_text,
            question_id=claim.payload["question_id"],
            answer_revision_id=claim.payload["answer_revision_id"],
        )
        return {
            **validated,
            "usage": {"known": True, "prompt_tokens": 120, "completion_tokens": 45},
            "request_meta": {"model": "deepseek-v4-flash"},
            "raw_response": json.dumps(raw_j, ensure_ascii=False),
        }

    monkeypatch.setattr(assessment_worker, "evaluate", _counting_evaluate)

    exam_id: int | None = None
    question_id: int | None = None
    run_id: int | None = None
    try:
        async with factory() as s:
            raw_rubric = {
                "max_points": 10.0,
                "points": [
                    {"title": "Locking", "detail": "Use fencing token"},
                    {"title": "Idempotency", "detail": "Persist outbox before publish"},
                ],
            }
            q = Question(
                workspace_id=test_workspace.id,
                short_code=f"CHQ-{uuid4().hex[:6]}",
                qtype="open",
                topic="harness",
                title="Chaos Grading Fencing",
                rubric=raw_rubric,
                difficulty=3,
            )
            s.add(q)
            await s.flush()
            await s.refresh(q, ["skill"])
            question_id = q.id

            exam = Exam(
                workspace_id=test_workspace.id,
                title="Chaos Grading Exam",
                kind="official",
                status="IN_PROGRESS",
            )
            s.add(exam)
            await s.flush()
            exam_id = exam.id

            eq = ExamQuestion(
                exam_id=exam.id,
                question_id=q.id,
                order_no=1,
                creation_snapshot=question_snapshot(q),
            )
            s.add(eq)
            await s.flush()

            ans = ExamAnswer(
                exam_question_id=eq.id,
                text_answer="We increment fencing_token on lease takeover and persist outbox before publish.",
            )
            s.add(ans)
            await s.commit()

        async with factory() as s:
            exam_loaded = await s.get(Exam, exam_id)
            await s.refresh(exam_loaded, ["questions"])
            for eq_row in exam_loaded.questions:
                await s.refresh(eq_row, ["question", "answer"])
            run = await assessment_jobs.enqueue(s, test_workspace, exam_loaded, mode="OFFICIAL")
            run_id = run.id
            await s.commit()

        # Worker 1 claims step (fencing_token=1), invokes LLM ONCE, writes PG outbox, then crashes!
        async with factory() as s:
            claim1 = await assessment_jobs.claim_step(s, "chaos-worker-1", lease_seconds=5, only_run_id=run_id)
        assert claim1 is not None
        assert claim1.fencing_token == 1

        first_result = await _counting_evaluate(claim1, fake_cfg, None)
        assert llm_calls == 1
        await save_pg_outbox(factory, claim1, first_result)
        # Worker 1 dies BEFORE calling complete_step; lease expires 60s later.

        expired_at = datetime.now(timezone.utc) + timedelta(seconds=60)
        async with factory() as s:
            claim2 = await assessment_jobs.claim_step(
                s, "chaos-worker-2", lease_seconds=45, at=expired_at, only_run_id=run_id
            )
        assert claim2 is not None
        assert claim2.fencing_token == 2

        # Stale zombie Worker 1 wakes up and tries to publish -> MUST be fenced out!
        async with factory() as s:
            zombie_applied = await assessment_jobs.complete_step(s, claim1, first_result)
        assert zombie_applied is False

        # Worker 2 runs execute_claim -> recovers directly from PG outbox with ZERO second LLM call!
        await assessment_worker.execute_claim(claim2, "chaos-worker-2", factory, lease_seconds=45, heartbeat_seconds=10)
        assert llm_calls == 1

        async with factory() as s:
            step_row = await s.get(ScoringStep, claim2.step_id)
            assert step_row is not None
            assert step_row.status == "SUCCEEDED"
            assert step_row.retry_count == 1
            assert any(a.get("outcome") == "OUTCOME_UNKNOWN" for a in (step_row.attempts or []))
            outbox_row = await s.scalar(
                select(AssessmentStepOutbox).where(AssessmentStepOutbox.step_id == claim2.step_id)
            )
            assert outbox_row is not None and outbox_row.acknowledged_at is not None
    finally:
        async with factory() as clean:
            if run_id is not None:
                await clean.execute(delete(AssessmentStepOutbox).where(AssessmentStepOutbox.run_id == run_id))
                await clean.execute(delete(ScoringStep).where(ScoringStep.run_id == run_id))
                await clean.execute(delete(ScoringRun).where(ScoringRun.id == run_id))
            if exam_id is not None:
                eq_ids = (await clean.scalars(select(ExamQuestion.id).where(ExamQuestion.exam_id == exam_id))).all()
                if eq_ids:
                    await clean.execute(delete(ExamAnswer).where(ExamAnswer.exam_question_id.in_(eq_ids)))
                await clean.execute(delete(ExamQuestion).where(ExamQuestion.exam_id == exam_id))
                await clean.execute(delete(Exam).where(Exam.id == exam_id))
            if question_id is not None:
                await clean.execute(delete(Question).where(Question.id == question_id))
            await clean.commit()


@pytest.mark.asyncio
async def test_chaos_3_2c2g_admission_gate_e1_and_tiered_rate_limit_e3_burst(
    db_session, test_workspace
) -> None:
    """Chaos #3: E1 PG advisory admission gate + E3 PG token-bucket rate limit survive concurrent burst with zero 500s."""
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    settings = get_settings()
    ws_limit = settings.study_generation_workspace_limit
    session_id: int | None = None
    subject = f"chaos-burst-{uuid4().hex[:10]}"

    try:
        # Part A: E1 concurrent study-chat generation admission gate
        async with factory() as s:
            st = StudySession(workspace_id=test_workspace.id, title="Chaos Burst Session")
            s.add(st)
            await s.flush()
            session_id = st.id
            future = datetime.now(timezone.utc) + timedelta(minutes=5)
            for idx in range(ws_limit):
                s.add(
                    StudyMessage(
                        session_id=st.id,
                        request_id=f"chaos-gen-{uuid4().hex[:8]}-{idx}",
                        role="assistant",
                        action="ask",
                        content=f"in-flight-{idx}",
                        status="generating",
                        expires_at=future,
                    )
                )
            await s.commit()

        async def _try_admit_gen() -> int:
            async with factory() as s:
                try:
                    await admit_generation(s, test_workspace.id, is_eval=False)
                    return 200
                except HTTPException as exc:
                    assert exc.status_code == 429
                    assert exc.headers and exc.headers.get("Retry-After") == "2"
                    return exc.status_code

        gen_codes = await asyncio.gather(*(_try_admit_gen() for _ in range(8)))
        assert gen_codes == [429] * 8

        # Part B: E3 concurrent PostgreSQL token-bucket burst admission (burst=3, 12 concurrent callers)
        tight_policy = ApiRatePolicy(
            read=ApiCategoryQuota(burst=10, per_minute=60, daily=100),
            write=ApiCategoryQuota(burst=10, per_minute=60, daily=100),
            llm=ApiCategoryQuota(burst=3, per_minute=6, daily=100),
        )

        async def _try_rate_limit() -> tuple[int, str | None]:
            async with factory() as s:
                try:
                    await admit_rate_limit(s, subject, ("write", "llm"), tight_policy)
                    return 200, None
                except HTTPException as exc:
                    assert exc.status_code == 429
                    assert isinstance(exc.detail, dict) and exc.detail.get("code") == "API_RATE_LIMITED"
                    assert int((exc.headers or {}).get("Retry-After") or 0) >= 1
                    return 429, exc.detail["code"]

        rl_outcomes = await asyncio.gather(*(_try_rate_limit() for _ in range(12)))
        admitted = sum(1 for code, _ in rl_outcomes if code == 200)
        throttled = sum(1 for code, _ in rl_outcomes if code == 429)
        assert admitted == 3
        assert throttled == 9
    finally:
        async with factory() as clean:
            if session_id is not None:
                await clean.execute(delete(StudyMessage).where(StudyMessage.session_id == session_id))
                await clean.execute(delete(StudySession).where(StudySession.id == session_id))
            await clean.execute(delete(ApiRateBucket).where(ApiRateBucket.subject == subject))
            await clean.commit()


@pytest.mark.asyncio
async def test_chaos_4_upstream_llm_faulty_stream_429_timeout_truncated_honest_surfacing(
    db_session, test_workspace, monkeypatch
) -> None:
    """Chaos #4: Upstream HTTP 429, ReadTimeout, and truncated SSE stream surface exact root-cause errors."""
    cfg = {
        "provider": "deepseek",
        "model": "deepseek-v4-flash",
        "base_url": "https://api.deepseek.com/v1",
        "api_key": "sk-chaos-fake-key-1234567890",
        "source": "byok",
    }
    msgs = [{"role": "user", "content": "Explain quorum intersection."}]
    scope = BillingScope(workspace_id=test_workspace.id, operation="chaos_stream_test")

    def _patch_client(handler):
        @asynccontextmanager
        async def _fake_model_client(_url: str, *, timeout: float = 60.0, event_hooks=None):
            transport = httpx.MockTransport(handler)
            async with httpx.AsyncClient(transport=transport, timeout=timeout, event_hooks=event_hooks) as client:
                yield client

        monkeypatch.setattr(adapter_client_mod, "model_client", _fake_model_client, raising=False)
        monkeypatch.setattr(adapter_transport_mod, "model_client", _fake_model_client, raising=False)
        # Also patch package module attribute read by `_pkg().model_client`
        import app.ai.llm.adapter as adapter_pkg

        monkeypatch.setattr(adapter_pkg, "model_client", _fake_model_client)

    adapter = AgentAdapter()
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    billing_call_ids: list[str] = []

    try:
        # 4a. HTTP 429 rate-limit with Retry-After header
        def _handler_429(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                429,
                headers={"Retry-After": "7", "content-type": "application/json"},
                json={"error": {"message": "Rate limit exceeded", "type": "rate_limit_error"}},
            )

        _patch_client(_handler_429)
        res_429 = await adapter.complete(msgs, cfg=cfg, stream=False, timeout=5.0, billing_scope=scope)
        if cid := res_429.meta.get("billing_call_id"):
            billing_call_ids.append(str(cid))
        assert res_429.ok is False
        assert res_429.error is not None
        assert res_429.error.get("kind") == "http"
        assert res_429.error.get("status") == 429 or res_429.meta.get("status") == 429
        assert res_429.meta.get("retry_after") == 7

        # 4b. Upstream ReadTimeout
        def _handler_timeout(_request: httpx.Request) -> httpx.Response:
            raise httpx.ReadTimeout("simulated upstream read timeout")

        _patch_client(_handler_timeout)
        res_to = await adapter.complete(msgs, cfg=cfg, stream=False, timeout=2.0, billing_scope=scope)
        if cid := res_to.meta.get("billing_call_id"):
            billing_call_ids.append(str(cid))
        assert res_to.ok is False
        assert res_to.error is not None
        assert res_to.error.get("kind") == "timeout"

        # 4c. Truncated / broken SSE stream mid-flight (no [DONE], abrupt RemoteProtocolError)
        class _BrokenSseStream(httpx.AsyncByteStream):
            async def __aiter__(self):
                yield b'data: {"choices":[{"index":0,"delta":{"content":"Partial answer"}}]}\n\n'
                raise httpx.RemoteProtocolError("peer closed connection without sending complete message body")

        def _handler_truncated(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(
                200,
                headers={"content-type": "text/event-stream"},
                stream=_BrokenSseStream(),
            )

        _patch_client(_handler_truncated)
        res_trunc = await adapter.complete(msgs, cfg=cfg, stream=True, timeout=5.0, billing_scope=scope)
        if cid := res_trunc.meta.get("billing_call_id"):
            billing_call_ids.append(str(cid))
        assert res_trunc.ok is False
        assert res_trunc.error is not None
        assert res_trunc.error.get("kind") != "invalid_json"
        assert res_trunc.error.get("kind") in {"network", "stream_incomplete", "upstream", "timeout", "provider_error", "protocol"}
    finally:
        async with factory() as clean:
            await clean.execute(delete(AgentMetric).where(AgentMetric.workspace_id == test_workspace.id))
            if billing_call_ids:
                await clean.execute(delete(PrivateModelCall).where(PrivateModelCall.id.in_(billing_call_ids)))
            await clean.execute(delete(PrivateModelCall).where(PrivateModelCall.workspace_id == test_workspace.id))
            await clean.commit()


def test_chaos_5_prod_config_drift_auditor_catches_drift_without_secret_echo(tmp_path: Path) -> None:
    """Chaos #5: Read-only config drift auditor catches legacy BGE/ONNX/weak secrets and NEVER echoes secrets."""
    strong_api = "A9k#mP2qR7vX4zB8nL1cW6yT3jF5hD0sQ2eU"
    strong_db_pw = "Xy7_Kp9-Vm2Qr5Tn8Wz4aBc9"
    strong_sess = "M3n$B8v#C5x@Z2l!K9j%H6g^F4d&S1a*P7oQ"
    sf_key = "sk-siliconflow-secret-do-not-echo-99887766"

    clean_env = {
        "API_TOKEN": strong_api,
        "DATABASE_URL": f"postgresql+asyncpg://ibuser:{strong_db_pw}@127.0.0.1:5432/interviewbuddy",
        "AUTH_SESSION_SECRET": strong_sess,
        "AUTH_ALLOW_REGISTRATION": "true",
        "DEBUG": "false",
        "SILICONFLOW_API_KEY": sf_key,
        "RAG_EMBEDDING_MODEL": "Qwen/Qwen3-Embedding-4B",
        "RAG_RERANK_MODEL": "Qwen/Qwen3-Reranker-4B",
        "RAG_EMBEDDING_DIM": "512",
        "MEMORY_RECALL_MIN_SCORE": "0.16",
    }
    ok_res = audit_env_mapping(clean_env, profile="cloud_2c2g")
    assert ok_res["ok"] is True
    assert ok_res["error_count"] == 0

    drifted_env = {
        "API_TOKEN": "ib-dev-token-placeholder",
        "DATABASE_URL": "postgresql+asyncpg://postgres:postgres@127.0.0.1:5432/interviewbuddy",
        "AUTH_SESSION_SECRET": "short",
        "DEBUG": "true",
        "RAG_EMBEDDING_PROVIDER": "onnx",
        "RAG_DISABLE_LOCAL_ONNX": "1",
        "SILICONFLOW_API_KEY": sf_key,
        "RAG_EMBEDDING_MODEL": "BAAI/bge-small-zh-v1.5",
        "RAG_RERANK_MODEL": "BAAI/bge-reranker-base",
        "RAG_EMBEDDING_DIM": "1024",
        "MEMORY_RECALL_MIN_SCORE": "0.95",
        "CAREERPILOT_ENV_FILE": ".env",
    }
    bad_res = audit_env_mapping(drifted_env, profile="cloud_2c2g")
    assert bad_res["ok"] is False
    codes = {e["code"] for e in bad_res["errors"]}
    assert {
        "LEGACY_BGE_EMBEDDING_PINNED",
        "LEGACY_BGE_RERANKER_PINNED",
        "RAG_EMBEDDING_DIM_MISMATCH",
        "RETIRED_LOCAL_ONNX_PROVIDER",
        "INVALID_MEMORY_RECALL_MIN_SCORE",
        "WEAK_OR_MISSING_API_TOKEN",
        "WEAK_DATABASE_PASSWORD",
        "DEBUG_ENABLED_IN_CLOUD",
        "WEAK_OR_MISSING_AUTH_SESSION_SECRET",
    } <= codes
    assert any(w["code"] == "DEPRECATED_ENV_PREFIX" and w["key"] == "CAREERPILOT_ENV_FILE" for w in bad_res["warnings"])
    assert any(w["code"] == "RETIRED_ENV_VAR" and w["key"] == "RAG_DISABLE_LOCAL_ONNX" for w in bad_res["warnings"])

    # CLI execution on dotenv file + strict zero-secret-echo check
    env_file = tmp_path / "prod.env"
    env_file.write_text("\n".join(f"{k}={v}" for k, v in clean_env.items()) + "\n", encoding="utf-8")
    proc = subprocess.run(
        [sys.executable, str(DRIFT_SCRIPT), "--env-file", str(env_file), "--profile", "cloud_2c2g", "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc.returncode == 0, proc.stderr
    parsed = json.loads(proc.stdout)
    assert parsed["ok"] is True
    for secret in (strong_api, strong_db_pw, strong_sess, sf_key):
        assert secret not in proc.stdout
        assert secret not in proc.stderr

    # Error-path CLI execution on drifted dotenv file + zero-secret-echo check
    drifted_file = tmp_path / "drifted.env"
    drifted_file.write_text("\n".join(f"{k}={v}" for k, v in drifted_env.items()) + "\n", encoding="utf-8")
    proc_bad = subprocess.run(
        [sys.executable, str(DRIFT_SCRIPT), "--env-file", str(drifted_file), "--profile", "cloud_2c2g", "--json"],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert proc_bad.returncode == 1
    parsed_bad = json.loads(proc_bad.stdout)
    assert parsed_bad["ok"] is False
    assert sf_key not in proc_bad.stdout and sf_key not in proc_bad.stderr
    assert "ib-dev-token-placeholder" not in proc_bad.stdout
    assert "postgresql+asyncpg://" not in proc_bad.stdout

    # Regression guard for source_policy.explicit_snippet_only: accept None optional keys, reject falsy non-None host keys
    base_snippet = {"task_kind": "sandbox.verify_code", "code": "print(1)", "language": "python", "purpose": "snippet_verify"}
    assert explicit_snippet_only({**base_snippet, "exam_id": None, "order_no": None}) is True
    for bad_extra in ({"repo": ""}, {"mounts": []}, {"command_key": ""}, {"exam_id": 1}, {"mode": None}):
        assert explicit_snippet_only({**base_snippet, **bad_extra}) is False
