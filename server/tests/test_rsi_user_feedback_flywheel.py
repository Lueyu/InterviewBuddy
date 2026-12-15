"""Tests for built-in product feedback inbox, cookie auth for all users, and incremental RSI feedback flywheel."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import importlib.util
from pathlib import Path
from uuid import uuid4

import httpx
import pytest
import pytest_asyncio
from credential_fixtures import enroll_token
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.ai.rsi.bad_cases import build_rsi_pull_bundle
from app.db import get_session
from app.main import app as native_app
from app.models import EvalFeedbackSnapshot, MessageFeedback, StudyMessage, StudySession, Workspace
from app.models.auth import AuthAccount
from app.models.product_feedback import FeedbackAttempt, FeedbackSubmission
from app.models.system_diagnostic import SystemDiagnostic
from app.platform.security import feedback_delivery

pytestmark = pytest.mark.asyncio


def _load_rsi_cli():
    cli_path = Path(__file__).resolve().parents[2] / "scripts" / "rsi" / "rsi_cli.py"
    spec = importlib.util.spec_from_file_location("interviewbuddy_rsi_cli_fb_test", cli_path)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


@pytest_asyncio.fixture
async def feedback_env(db_session, monkeypatch):
    # Ensure SMTP is completely unconfigured so inbox fallback activates
    for env_key in feedback_delivery._SMTP_CONFIG_ENV:
        monkeypatch.delenv(env_key, raising=False)

    eval_ws = Workspace(slug=f"fb-eval-{uuid4().hex[:8]}", name="Eval WS", is_demo=False, is_eval=True)
    db_session.add(eval_ws)
    await db_session.commit()

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False)

    async def override_db():
        async with factory() as session:
            yield session

    monkeypatch.setitem(native_app.dependency_overrides, get_session, override_db)
    base_url = "http://127.0.0.1:8000"
    owner_username = f"own_{uuid4().hex[:8]}"
    user_username = f"usr_{uuid4().hex[:8]}"
    async with (
        httpx.AsyncClient(transport=httpx.ASGITransport(app=native_app), base_url=base_url) as anon_client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=native_app), base_url=base_url, headers={"Origin": base_url}) as owner_client,
        httpx.AsyncClient(transport=httpx.ASGITransport(app=native_app), base_url=base_url, headers={"Origin": base_url}) as user_client,
    ):
        r_own = await owner_client.post("/api/v1/auth/register", json={"username": owner_username, "password": "owner-passphrase-123"})
        assert r_own.status_code == 201, r_own.text
        r_usr = await user_client.post("/api/v1/auth/register", json={"username": user_username, "password": "user-passphrase-123"})
        assert r_usr.status_code == 201, r_usr.text

        owner_ws_id = r_own.json()["workspace"]["id"]
        user_ws_id = r_usr.json()["workspace"]["id"]
        owner_acct_id = r_own.json()["account"]["id"]
        async with factory() as s:
            acct = await s.get(AuthAccount, owner_acct_id)
            assert acct is not None
            acct.is_owner = True
            owner_ws = await s.get(Workspace, owner_ws_id)
            user_ws = await s.get(Workspace, user_ws_id)
            await s.commit()
            assert owner_ws is not None and user_ws is not None

        owner_token = "owner-pat-" + uuid4().hex
        await enroll_token(db_session, owner_token)

        try:
            yield {
                "anon_client": anon_client,
                "owner_client": owner_client,
                "user_client": user_client,
                "factory": factory,
                "owner_ws": owner_ws,
                "user_ws": user_ws,
                "eval_ws": eval_ws,
                "owner_token": owner_token,
            }
        finally:
            ws_ids = [owner_ws.id, user_ws.id, eval_ws.id]
            async with factory() as s:
                async with s.begin():
                    sess_ids = list(
                        (await s.scalars(select(StudySession.id).where(StudySession.workspace_id.in_(ws_ids)))).all()
                    )
                    await s.execute(delete(EvalFeedbackSnapshot).where(EvalFeedbackSnapshot.workspace_id.in_(ws_ids)))
                    await s.execute(delete(MessageFeedback).where(MessageFeedback.workspace_id.in_(ws_ids)))
                    await s.execute(delete(SystemDiagnostic).where(SystemDiagnostic.workspace_id.in_(ws_ids)))
                    await s.execute(delete(FeedbackSubmission).where(FeedbackSubmission.workspace_id.in_(ws_ids)))
                    await s.execute(delete(FeedbackAttempt).where(FeedbackAttempt.workspace_id.in_(ws_ids)))
                    if sess_ids:
                        await s.execute(delete(StudyMessage).where(StudyMessage.session_id.in_(sess_ids)))
                        await s.execute(delete(StudySession).where(StudySession.id.in_(sess_ids)))


async def test_all_cookie_users_can_submit_feedback_to_inbox_and_enrich_without_duplicates(feedback_env):
    anon_client = feedback_env["anon_client"]
    owner_client = feedback_env["owner_client"]
    user_client = feedback_env["user_client"]
    owner_ws = feedback_env["owner_ws"]
    user_ws = feedback_env["user_ws"]
    factory = feedback_env["factory"]

    # 1. Unauthenticated still fails with 401
    unauth = await anon_client.post(
        "/api/v1/product-feedback",
        json={"submission_id": str(uuid4()), "message": "unauth feedback"},
    )
    assert unauth.status_code == 401

    # 2. Explicit threat is STILL rejected (422) even when SMTP is unconfigured
    threat = await user_client.post(
        "/api/v1/product-feedback",
        headers={"X-Workspace": user_ws.slug},
        json={"submission_id": str(uuid4()), "message": "我要打死你！"},
    )
    assert threat.status_code == 422

    # 3. Cookie-authenticated OWNER succeeds and persists redacted inbox snapshot
    owner_sub_id = str(uuid4())
    owner_resp = await owner_client.post(
        "/api/v1/product-feedback",
        headers={
            "Referer": "http://127.0.0.1:8000/library/projects",
            "X-Workspace": owner_ws.slug,
        },
        json={
            "submission_id": owner_sub_id,
            "message": "GitHub 深度扫描静默失败，附带测试 key sk-secret1234567890abcd",
        },
    )
    assert owner_resp.status_code == 200
    owner_data = owner_resp.json()
    assert owner_data["status"] == "sent"
    assert owner_data["delivery"] == "inbox"
    snap_id = owner_data["snapshot_id"]
    assert isinstance(snap_id, int)

    # 4. Companion POST /api/v1/feedback/snapshot with same submission_id enriches in-place (no duplicate!)
    enrich_resp = await owner_client.post(
        "/api/v1/feedback/snapshot",
        headers={"X-Workspace": owner_ws.slug},
        json={
            "source_kind": "global_feedback",
            "route": "/library/projects?tab=repos",
            "viewport": "1440x900",
            "trace_id": "trace-proj-001",
            "note": "GitHub 深度扫描静默失败，附带测试 key sk-secret1234567890abcd",
            "context_summary": {"submission_id": owner_sub_id, "theme": "dark"},
        },
    )
    assert enrich_resp.status_code == 201
    assert enrich_resp.json()["id"] == snap_id

    # 5. Cookie-authenticated REGULAR USER also succeeds
    user_sub_id = str(uuid4())
    user_resp = await user_client.post(
        "/api/v1/product-feedback",
        headers={
            "Referer": "http://127.0.0.1:8000/chat/171",
            "X-Workspace": user_ws.slug,
        },
        json={"submission_id": user_sub_id, "message": "普通用户也能提意见：希望支持导出 Markdown"},
    )
    assert user_resp.status_code == 200
    assert user_resp.json()["delivery"] == "inbox"

    async with factory() as s:
        rows = (
            await s.scalars(
                select(EvalFeedbackSnapshot).where(
                    EvalFeedbackSnapshot.workspace_id.in_([owner_ws.id, user_ws.id])
                )
            )
        ).all()
        assert len(rows) == 2
        owner_row = next(r for r in rows if r.id == snap_id)
        assert owner_row.route == "/library/projects?tab=repos"
        assert owner_row.viewport == "1440x900"
        assert owner_row.trace_id == "trace-proj-001"
        assert owner_row.context_summary.get("theme") == "dark"
        assert "sk-secret1234567890abcd" not in (owner_row.note or "")


async def test_rsi_pull_and_incremental_feedback_triage_and_resolve(feedback_env, tmp_path: Path):
    anon_client = feedback_env["anon_client"]
    user_client = feedback_env["user_client"]
    owner_ws = feedback_env["owner_ws"]
    user_ws = feedback_env["user_ws"]
    eval_ws = feedback_env["eval_ws"]
    factory = feedback_env["factory"]
    rsi_cli = _load_rsi_cli()

    old_ts = datetime.now(timezone.utc) - timedelta(days=5)
    now_cursor = (datetime.now(timezone.utc) - timedelta(minutes=1)).isoformat()

    async with factory() as s:
        sess = StudySession(workspace_id=owner_ws.id, active_mode="free", title="Chat 171 Repro")
        s.add(sess)
        await s.flush()
        msg = StudyMessage(
            session_id=sess.id,
            request_id=uuid4().hex,
            role="assistant",
            content="verbose answer",
            status="completed",
            action="explain",
        )
        s.add(msg)
        await s.flush()

        # Old UNRESOLVED global_feedback (before cursor!) -> MUST STILL BE PULLED
        snap_open = EvalFeedbackSnapshot(
            workspace_id=user_ws.id,
            is_eval=False,
            source_kind="global_feedback",
            route="/library/projects",
            viewport="1440x900",
            note="GitHub 仓库添加后没有自动深度扫描",
            status="NEW",
            created_at=old_ts,
        )
        # Already DB-resolved global_feedback inside window -> should land in already_resolved
        snap_db_resolved = EvalFeedbackSnapshot(
            workspace_id=owner_ws.id,
            is_eval=False,
            source_kind="global_feedback",
            route="/settings",
            viewport="1440x900",
            note="上次修好的旧意见",
            status="RESOLVED",
            resolved_run_id="20261208-feedback-old",
            resolved_note="Fixed in prior cycle",
            resolved_at=datetime.now(timezone.utc),
        )
        # Duplicate chat_dislike snapshots for the same message (should deduplicate!)
        snap_chat_old = EvalFeedbackSnapshot(
            workspace_id=owner_ws.id,
            is_eval=False,
            source_kind="chat_dislike",
            session_id=sess.id,
            message_id=msg.id,
            route=f"/chat/{sess.id}",
            viewport="1440x900",
            note="旧版本意见",
            status="NEW",
            created_at=old_ts,
        )
        snap_chat_new = EvalFeedbackSnapshot(
            workspace_id=owner_ws.id,
            is_eval=False,
            source_kind="chat_dislike",
            session_id=sess.id,
            message_id=msg.id,
            route=f"/chat/{sess.id}",
            viewport="1440x900",
            note="太啰嗦+卡片截断+笔记卡住",
            status="NEW",
        )
        # Synthetic eval probe -> MUST BE EXCLUDED
        snap_eval = EvalFeedbackSnapshot(
            workspace_id=eval_ws.id,
            is_eval=True,
            source_kind="global_feedback",
            route="/chat",
            viewport="1440x900",
            reason_tag="eval_smoke_probe",
            note="Eval feedback snapshot smoke",
            status="NEW",
        )
        s.add_all([snap_open, snap_db_resolved, snap_chat_old, snap_chat_new, snap_eval])
        await s.commit()
        open_id = snap_open.id
        resolved_id = snap_db_resolved.id
        chat_msg_id = msg.id
        chat_snap_ids = {snap_chat_old.id, snap_chat_new.id}

    # 1. Pull bundle with recent cursor still includes old OPEN global_feedback, deduplicates chat_dislike, excludes eval
    async with factory() as s:
        bundle = await build_rsi_pull_bundle(s, ops_summary_data={}, since=now_cursor, days=14, limit=50)

    user_fb = bundle["user_feedback"]
    keys = {item["feedback_key"] for item in user_fb}
    assert f"fb:snap:{open_id}" in keys
    assert f"fb:snap:{resolved_id}" in keys
    assert f"fb:msg:{chat_msg_id}" in keys
    assert all(item.get("reason_tag") != "eval_smoke_probe" for item in user_fb)

    chat_entry = next(item for item in user_fb if item["feedback_key"] == f"fb:msg:{chat_msg_id}")
    assert set(chat_entry["all_snapshot_ids"]) == chat_snap_ids
    assert chat_entry["note"] == "太啰嗦+卡片截断+笔记卡住"

    # 2. Triage with empty ledger -> open global_feedback + chat_dislike pending, DB-resolved skipped
    tri1 = rsi_cli.triage_user_feedback(bundle, ledger_entries=[], top_k=10, include_resolved=True)
    pending_keys = [i["feedback_key"] for i in tri1["pending_feedback"] if i["feedback_key"] in {f"fb:snap:{open_id}", f"fb:msg:{chat_msg_id}"}]
    assert pending_keys == [f"fb:snap:{open_id}", f"fb:msg:{chat_msg_id}"]
    resolved_keys = [i["feedback_key"] for i in tri1["already_resolved"]]
    assert f"fb:snap:{resolved_id}" in resolved_keys

    # 3. Record ledger KEEP for open_id -> second triage skips it even before DB status updates!
    ledger_file = tmp_path / "ledger.jsonl"
    rsi_cli.append_ledger_entry(
        {
            "run_id": "20261209-feedback-github-scan",
            "tier": "tier2_feedback",
            "target_domain": "feedback",
            "hypothesis": "Trigger deep scan automatically on GitHub repo add",
            "branch": "rsi/20261209-feedback-github-scan",
            "verdict": "KEEP",
            "feedback_ids": [f"fb:snap:{open_id}"],
            "notes": "Auto deep scan fixed",
        },
        ledger_path=ledger_file,
    )
    ledger_entries = rsi_cli.load_ledger(ledger_file)
    tri2 = rsi_cli.triage_user_feedback(bundle, ledger_entries=ledger_entries, top_k=10, include_resolved=True)
    pending_keys2 = [i["feedback_key"] for i in tri2["pending_feedback"] if i["feedback_key"] in {f"fb:snap:{open_id}", f"fb:msg:{chat_msg_id}"}]
    assert pending_keys2 == [f"fb:msg:{chat_msg_id}"]
    ledger_resolved = next(i for i in tri2["already_resolved"] if i["feedback_key"] == f"fb:snap:{open_id}")
    assert ledger_resolved["resolved_source"] == "ledger"
    assert ledger_resolved["resolved_run_id"] == "20261209-feedback-github-scan"

    # 4. PATCH /api/v1/ops/eval/feedback-snapshots/{id} is owner-only and persists RESOLVED state
    forbidden = await user_client.patch(
        f"/api/v1/ops/eval/feedback-snapshots/{open_id}",
        headers={"X-Workspace": user_ws.slug},
        json={"status": "RESOLVED", "resolved_run_id": "unauthorized"},
    )
    assert forbidden.status_code == 403

    patched = await anon_client.patch(
        f"/api/v1/ops/eval/feedback-snapshots/{open_id}",
        headers={"X-Api-Token": feedback_env["owner_token"]},
        json={
            "status": "RESOLVED",
            "resolved_run_id": "20261209-feedback-github-scan",
            "resolved_branch": "rsi/20261209-feedback-github-scan",
            "resolved_note": "已自动触发深度扫描",
        },
    )
    assert patched.status_code == 200
    body = patched.json()
    assert body["status"] == "RESOLVED"
    assert body["resolved_run_id"] == "20261209-feedback-github-scan"
    assert body["resolved_at"] is not None

    # 5. Re-pull after DB mark -> resolved_source is now "both", never resurfaces as pending!
    async with factory() as s:
        bundle2 = await build_rsi_pull_bundle(s, ops_summary_data={}, since=now_cursor, days=14, limit=50)
    tri3 = rsi_cli.triage_user_feedback(bundle2, ledger_entries=ledger_entries, top_k=10, include_resolved=True)
    both_resolved = next(i for i in tri3["already_resolved"] if i["feedback_key"] == f"fb:snap:{open_id}")
    assert both_resolved["resolved_source"] == "both"
    assert all(i["feedback_key"] != f"fb:snap:{open_id}" for i in tri3["pending_feedback"])


async def test_feedback_binds_to_the_reply_and_retires_both_ratings_on_change_or_delete(feedback_env):
    client, ws, factory = (feedback_env[k] for k in ("user_client", "user_ws", "factory"))
    async with factory() as s:
        chat = StudySession(workspace_id=ws.id, title="Review a lesson")
        s.add(chat)
        await s.flush()
        reply = StudyMessage(session_id=chat.id, request_id=uuid4().hex, role="assistant", content="lesson",
                             status="completed", action="explain", coach={"trace": {"correlation_id": "this-turn"}})
        s.add(reply)
        await s.commit()
    path = f"/api/v1/study/sessions/{chat.id}/messages/{reply.id}/feedback"
    metadata = {"route": f"/chat/{chat.id}", "trace_id": "stale-turn", "context_summary": {"rating": "old"}}

    async def pending():
        async with factory() as s:
            return list(await s.scalars(select(EvalFeedbackSnapshot).where(
                EvalFeedbackSnapshot.workspace_id == ws.id, EvalFeedbackSnapshot.message_id == reply.id,
                EvalFeedbackSnapshot.status != "DISMISSED")))

    for rating, kind in (("up", "chat_like"), ("down", "chat_dislike"), ("up", "chat_like")):
        response = await client.post(path, json={**metadata, "rating": rating})
        assert response.status_code == 200
        current = await pending()
        assert [row.source_kind for row in current] == [kind]
        assert current[0].trace_id == "this-turn"
        assert current[0].context_summary["rating"] == rating
    assert (await client.delete(path)).status_code == 200
    assert await pending() == []
    async with factory() as s:
        assert await s.scalar(select(MessageFeedback).where(MessageFeedback.message_id == reply.id)) is None

    # Metadata alone must not create a link to another workspace's reply.
    other = feedback_env["owner_client"]
    denied = await other.post("/api/v1/feedback/snapshot", json={
        "source_kind": "chat_like", "message_id": reply.id, "session_id": chat.id,
        "route": "/chat", "trace_id": "stale-turn", "viewport": "390x844",
    })
    assert denied.status_code == 404


async def test_chat_dislike_retract_dismisses_snapshot_and_cli_triage_feedback_cooldown(feedback_env, tmp_path: Path, capsys):
    owner_client = feedback_env["owner_client"]
    owner_ws = feedback_env["owner_ws"]
    factory = feedback_env["factory"]
    rsi_cli = _load_rsi_cli()

    async with factory() as s:
        sess = StudySession(workspace_id=owner_ws.id, active_mode="free", title="Retract check")
        s.add(sess)
        await s.flush()
        msg = StudyMessage(
            session_id=sess.id,
            request_id=uuid4().hex,
            role="assistant",
            content="answer",
            status="completed",
            action="explain",
        )
        s.add(msg)
        await s.commit()
        sess_id, msg_id = sess.id, msg.id

    # 1. Submit dislike twice (simulating editing note) -> should keep ONE NEW snapshot row, updated in place
    r1 = await owner_client.post(
        f"/api/v1/study/sessions/{sess_id}/messages/{msg_id}/feedback",
        headers={"X-Workspace": owner_ws.slug},
        json={"rating": "down", "note": "初版吐槽", "route": f"/chat/{sess_id}", "viewport": "1440x900"},
    )
    assert r1.status_code == 200
    r2 = await owner_client.post(
        f"/api/v1/study/sessions/{sess_id}/messages/{msg_id}/feedback",
        headers={"X-Workspace": owner_ws.slug},
        json={"rating": "down", "note": "修改后的吐槽", "route": f"/chat/{sess_id}", "viewport": "1440x900"},
    )
    assert r2.status_code == 200

    async with factory() as s:
        down_snaps = (
            await s.scalars(
                select(EvalFeedbackSnapshot).where(
                    EvalFeedbackSnapshot.workspace_id == owner_ws.id,
                    EvalFeedbackSnapshot.source_kind == "chat_dislike",
                    EvalFeedbackSnapshot.message_id == msg_id,
                )
            )
        ).all()
        assert len(down_snaps) == 1
        assert down_snaps[0].note == "修改后的吐槽"
        assert down_snaps[0].status == "NEW"

    # 2. Switch to thumbs up -> previous NEW chat_dislike snapshot is automatically DISMISSED
    r3 = await owner_client.post(
        f"/api/v1/study/sessions/{sess_id}/messages/{msg_id}/feedback",
        headers={"X-Workspace": owner_ws.slug},
        json={"rating": "up", "note": "看懂了不错", "route": f"/chat/{sess_id}", "viewport": "1440x900"},
    )
    assert r3.status_code == 200

    async with factory() as s:
        refreshed = await s.scalar(
            select(EvalFeedbackSnapshot).where(
                EvalFeedbackSnapshot.workspace_id == owner_ws.id,
                EvalFeedbackSnapshot.source_kind == "chat_dislike",
                EvalFeedbackSnapshot.message_id == msg_id,
            )
        )
        assert refreshed is not None
        assert refreshed.status == "DISMISSED"

    # 3. CLI `ledger append --feedback-id` + `triage-feedback` cooldown & incremental skip
    bundle_file = tmp_path / "pull.json"
    ledger_file = tmp_path / "ledger.jsonl"
    import json

    bundle_file.write_text(
        json.dumps(
            {
                "pulled_at": datetime.now(timezone.utc).isoformat(),
                "bad_cases": [],
                "error_clusters": [],
                "user_feedback": [
                    {
                        "feedback_key": "fb:snap:101",
                        "snapshot_id": 101,
                        "all_snapshot_ids": [101],
                        "source_kind": "global_feedback",
                        "status": "NEW",
                        "route": "/library/projects",
                        "note": "需要深度扫描 GitHub 仓库",
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                    {
                        "feedback_key": "fb:snap:102",
                        "snapshot_id": 102,
                        "all_snapshot_ids": [102],
                        "source_kind": "global_feedback",
                        "status": "NEW",
                        "route": "/chat",
                        "note": "连续两次失败进入冷却的意见",
                        "created_at": datetime.now(timezone.utc).isoformat(),
                    },
                ],
                "positive_goldens": [],
            },
            ensure_ascii=False,
        ),
        encoding="utf-8",
    )

    assert rsi_cli.main([
        "--ledger", str(ledger_file),
        "ledger", "append",
        "--run-id", "run-disc-1",
        "--tier", "tier2_feedback",
        "--domain", "feedback",
        "--feedback-id", "fb:snap:102",
        "--hypothesis", "attempt 1",
        "--verdict", "DISCARDED",
    ]) == 0
    assert rsi_cli.main([
        "--ledger", str(ledger_file),
        "ledger", "append",
        "--run-id", "run-disc-2",
        "--tier", "tier2_feedback",
        "--domain", "feedback",
        "--feedback-id", "fb:snap:102",
        "--hypothesis", "attempt 2",
        "--verdict", "DISCARDED",
    ]) == 0
    capsys.readouterr()

    assert rsi_cli.main([
        "--ledger", str(ledger_file),
        "triage-feedback",
        "--input", str(bundle_file),
    ]) == 0
    cli_out = json.loads(capsys.readouterr().out)
    assert [i["feedback_key"] for i in cli_out["pending_feedback"]] == ["fb:snap:101"]
    assert [i["feedback_key"] for i in cli_out["skipped_cooldown"]] == ["fb:snap:102"]

