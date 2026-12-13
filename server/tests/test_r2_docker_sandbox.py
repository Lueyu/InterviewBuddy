"""R2/W3-D 服务端沙箱边界测试：服务端永不探测或执行 Docker（403 DEVICE_REQUIRED）与 sandbox_runner fail-closed 校验。

低层 DockerSandbox / DockerWarmPool / /repo:ro 挂载测试已迁至 `packages/codekit/tests/test_sandbox_repo_mount.py`。
"""
from __future__ import annotations

import importlib.util
import secrets
import types
from uuid import uuid4

import httpx
import pytest

from app.domains.assessment.grading.sandbox_runner import (
    CodeTestCase,
    extract_question_test_cases,
    is_coding_question,
    run_code_for_claim,
    run_code_for_question,
)
from app.domains.assessment.versions import question_snapshot
from app.main import app
from app.models.exam import Exam, ExamQuestion
from app.models.question import Question
from app.models.workspace import Workspace
from app.platform.auth.local_credentials import enroll


def _uid(prefix: str) -> str:
    return f"{prefix}-{uuid4().hex[:8]}"


def test_server_platform_sandbox_module_deleted() -> None:
    assert importlib.util.find_spec("app.platform.sandbox") is None


@pytest.mark.asyncio
async def test_sandbox_runner_fail_closed_and_injected_executor() -> None:
    non_code_eq = types.SimpleNamespace(
        frozen_snapshot={"qtype": "short_answer"},
        creation_snapshot=None,
        question=None,
    )
    assert is_coding_question(non_code_eq) is False
    with pytest.raises(ValueError):
        await run_code_for_question(non_code_eq, code="print(1)")

    code_eq = types.SimpleNamespace(
        frozen_snapshot={
            "qtype": "code",
            "test_cases": [{"name": "basic", "assert_expr": "add(2, 3) == 5"}],
        },
        creation_snapshot=None,
        question=None,
    )
    assert is_coding_question(code_eq) is True
    cases = extract_question_test_cases(code_eq)
    assert len(cases) == 1
    assert isinstance(cases[0], CodeTestCase)

    # Without an injected device executor, server grading runner fails closed (unavailable / DEVICE_REQUIRED)
    res_unavail = await run_code_for_question(code_eq, code="def add(a, b): return a + b")
    assert res_unavail["ok"] is False
    assert res_unavail["status"] == "unavailable"
    assert res_unavail["sandbox_status"] == "unavailable"
    assert res_unavail["error_code"] == "DEVICE_REQUIRED"
    assert res_unavail["server_exec"] is False

    # Claim verification fails open (returns None) when no device executor is supplied
    claim_none = await run_code_for_claim(
        {"test_cases": [{"name": "basic", "assert_expr": "add(2, 3) == 5"}]},
        code="def add(a, b): return a + b",
    )
    assert claim_none is None

    # Optional injected executor fulfills execution cleanly (for device-task / unit tests)
    captured: list[dict] = []

    async def _fake_executor(req_payload: dict) -> dict:
        captured.append(req_payload)
        return {
            "ok": True,
            "status": "passed",
            "exit_code": 0,
            "stdout": "ok\n",
            "stderr": "",
            "duration_ms": 12.5,
            "acquire_ms": 1.0,
            "exec_mode": "device",
            "cleaned_up": True,
            "passed_count": 1,
            "total_count": 1,
            "test_results": [{"name": "basic", "passed": True}],
        }

    res_exec = await run_code_for_question(
        code_eq,
        code="def add(a, b): return a + b",
        executor=_fake_executor,
    )
    assert res_exec["ok"] is True
    assert res_exec["status"] == "passed"
    assert res_exec["passed_count"] == 1
    assert len(captured) == 1
    assert captured[0]["purpose"] == "coding_question"

    claim_ok = await run_code_for_claim(
        {"test_cases": [{"name": "basic", "assert_expr": "add(2, 3) == 5"}]},
        code="def add(a, b): return a + b",
        executor=_fake_executor,
    )
    assert claim_ok is not None
    assert claim_ok["ok"] is True
    assert claim_ok["passed_count"] == 1


@pytest.mark.asyncio
async def test_r2_coding_snapshot_and_sandbox_http_endpoints(db_session) -> None:
    ws = Workspace(slug=_uid("r2-ws"), name="R2 Sandbox Test WS")
    db_session.add(ws)
    await db_session.flush()

    q_code = Question(
        short_code=_uid("QCODE"),
        workspace_id=ws.id,
        title="Write a function add(a, b)",
        qtype="code",
        topic="algorithms",
        difficulty=2,
        rubric={"points": [{"title": "Correctness", "detail": "Returns a + b"}]},
        generation_meta={
            "code_language": "python",
            "test_cases": [
                {"name": "basic", "input_code": "assert add(2, 3) == 5"},
            ],
        },
    )
    q_open = Question(
        short_code=_uid("QOPEN"),
        workspace_id=ws.id,
        title="Explain CAP theorem",
        qtype="open",
        topic="system_design",
        difficulty=3,
        rubric={"points": [{"title": "CAP", "detail": "Consistency/Availability/Partition"}]},
    )
    db_session.add_all([q_code, q_open])
    await db_session.flush()

    snap = question_snapshot(q_code)
    assert len(snap.get("test_cases") or []) == 1

    exam = Exam(
        workspace_id=ws.id,
        title="R2 Code Exam",
        kind=Exam.KIND_FOCUSED,
        status=Exam.STATUS_ACTIVE,
    )
    db_session.add(exam)
    await db_session.flush()

    eq_code = ExamQuestion(
        exam_id=exam.id,
        question_id=q_code.id,
        order_no=1,
        creation_snapshot=snap,
    )
    eq_open = ExamQuestion(
        exam_id=exam.id,
        question_id=q_open.id,
        order_no=2,
        creation_snapshot=question_snapshot(q_open),
    )
    db_session.add_all([eq_code, eq_open])
    await db_session.commit()
    ws_token = "cp_r2ws_" + secrets.token_urlsafe(32)
    await enroll(db_session, ws_token, workspace=ws.slug)
    await db_session.commit()
    exam_id = exam.id
    headers = {"X-Api-Token": ws_token, "X-Workspace": ws.slug}

    async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://testserver") as client:
        r_status = await client.get("/api/v1/sandbox/status", headers=headers)
        assert r_status.status_code == 200
        status_body = r_status.json()
        assert status_body["server_exec"] is False
        assert status_body["device_required"] is True
        assert status_body["docker_available"] is False
        assert "security_flags" in status_body
        assert "--network=none" in " ".join(status_body["security_flags"])

        # Non-code question must be rejected with 400
        r_non_code = await client.post(
            f"/api/v1/exams/{exam_id}/questions/2/run-code",
            headers=headers,
            json={"code": "print(1)", "language": "python"},
        )
        assert r_non_code.status_code == 400

        # Path traversal on /sandbox/verify must be rejected
        r_bad_verify = await client.post(
            "/api/v1/sandbox/verify",
            headers=headers,
            json={
                "purpose": "readonly_unittest",
                "code": "print(1)",
                "read_only_files": {"../../secret.txt": "bad"},
            },
        )
        assert r_bad_verify.status_code in {400, 422}

        # Server never executes untrusted code -> 403 DEVICE_REQUIRED when no paired device
        r_code = await client.post(
            f"/api/v1/exams/{exam_id}/questions/1/run-code",
            headers=headers,
            json={"code": "def add(a, b):\n    return a + b\n", "language": "python"},
        )
        assert r_code.status_code == 403
        assert r_code.json()["code"] == "DEVICE_REQUIRED"

        r_verify = await client.post(
            "/api/v1/sandbox/verify",
            headers=headers,
            json={"purpose": "snippet_verify", "code": "print(1)"},
        )
        assert r_verify.status_code == 403
        assert r_verify.json()["code"] == "DEVICE_REQUIRED"


@pytest.mark.asyncio
async def test_sandbox_status_checks_only_online_device_docker_capability(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1 import sandbox as sandbox_api
    from app.platform.runtime.capabilities import RuntimeCapabilities

    caps = RuntimeCapabilities(
        paired_devices=("101", "102"),
        online_devices=("101",),
        device_capabilities=frozenset({"docker"}),
        devices=(
            {"id": 101, "name": "online-no-docker", "online": True, "capabilities": ["repo_read"]},
            {"id": 102, "name": "offline-with-docker", "online": False, "capabilities": ["docker"]},
        ),
    )

    async def _fake_caps(*_args, **_kwargs):
        return caps

    class _FakeHub:
        def is_connected(self, device_id: int) -> bool:
            return device_id == 101

    monkeypatch.setattr(sandbox_api, "resolve_runtime_capabilities", _fake_caps)
    monkeypatch.setattr(sandbox_api, "get_edge_ws_hub", lambda: _FakeHub())

    ws = types.SimpleNamespace(id=1, is_demo=False)
    principal = types.SimpleNamespace(account_id=1)
    status = await sandbox_api.get_sandbox_status(ws=ws, principal=principal, session=None)  # type: ignore[arg-type]
    assert status["online_devices"] == ["101"]
    assert status["docker_available"] is False


@pytest.mark.asyncio
async def test_sandbox_verify_preserves_readonly_unittest_purpose(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.api.v1 import sandbox as sandbox_api
    from app.platform.runtime.capabilities import RuntimeCapabilities

    caps = RuntimeCapabilities(
        paired_devices=("101",),
        online_devices=("101",),
        device_capabilities=frozenset({"docker"}),
        devices=({"id": 101, "name": "studio", "online": True, "capabilities": ["docker"]},),
    )
    captured: dict = {}

    async def _fake_caps(*_args, **_kwargs):
        return caps

    class _FakeHub:
        def is_connected(self, device_id: int) -> bool:
            return device_id == 101

        async def dispatch_rpc(self, **kwargs):
            captured.update(kwargs)
            return {
                "ok": True,
                "result": {
                    "ok": True,
                    "status": "no_test_cases",
                    "exit_code": 0,
                    "stdout": "ok",
                    "stderr": "",
                    "duration_ms": 12.0,
                    "passed_count": 0,
                    "total_count": 0,
                    "cleaned_up": True,
                    "test_results": [],
                },
            }

    monkeypatch.setattr(sandbox_api, "resolve_runtime_capabilities", _fake_caps)
    monkeypatch.setattr(sandbox_api, "get_edge_ws_hub", lambda: _FakeHub())

    ws = types.SimpleNamespace(id=1, is_demo=False)
    principal = types.SimpleNamespace(account_id=1)
    req = sandbox_api.SandboxVerifyReq(purpose="readonly_unittest", code="assert 1 == 1")
    resp = await sandbox_api.verify_code_sandbox(req=req, ws=ws, principal=principal, session=None)  # type: ignore[arg-type]
    assert resp.status_code == 200
    assert captured["params"]["purpose"] == "readonly_unittest"
