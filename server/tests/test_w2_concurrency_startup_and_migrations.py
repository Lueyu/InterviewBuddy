"""W2 Track B regression suite covering IB-15, IB-19, IB-24, IB-38, and IB-39 against real isolated PostgreSQL."""
from __future__ import annotations

import asyncio
from datetime import datetime, timezone
import logging
import os
from pathlib import Path
import subprocess
import sys
from typing import Any
from uuid import uuid4

import asyncpg
from fastapi import BackgroundTasks, HTTPException
import pytest
from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import async_sessionmaker

from app.api.v1 import study_chat as api
from app.domains.assessment import competency as comp_mod
from app.domains.assessment import exam_hooks
from app.domains.assessment import jobs as assessment_jobs
from app.domains.assessment import worker as assessment_worker
from app.domains.study.chat import service as chat_service
from app.ai.eval import rubric_judge
from app.ai.harness.contracts import CapabilityPlugin, SettingSpec
from app.ai.harness.registry import bootstrap as reg_bootstrap
from app.ai.harness.routing import router as intent_router
from app.ai.harness.tools import registry as tools_registry
from app.entrypoints.runtime_assembly import register_runtime_hooks
from app.models import Evidence, Exam, JobStandard, JobStandardTarget, ScoringStep, Skill, SkillState, StudyMessage

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent


# ---------------------------------------------------------------------------
# IB-15: Short acceptance transaction releasing DB row locks before slow waits
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib15_slow_material_fetch_releases_locks_allows_detail_nowait_other_session_and_idempotency(
    db_session, test_workspace, monkeypatch
):
    db, ws = db_session, test_workspace
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)

    sid_a = (await api.create(api.StartSession(topic="KV Cache"), db, ws))["id"]
    sid_b = (await api.create(api.StartSession(topic="RAG 召回"), db, ws))["id"]

    slow_entered = asyncio.Event()
    slow_release = asyncio.Event()
    library_calls: list[str] = []

    async def slow_library_sources(session, workspace_id, query, *, inventory=False, response_language=None):
        library_calls.append(query)
        if inventory:
            slow_entered.set()
            await slow_release.wait()
            return {
                "sources": [{"kind": "library_note", "label": "slow-note", "text": "slow-material-body"}],
                "inventory": None,
            }
        return {"sources": [], "inventory": None}

    async def noop_help(*_a, **_kw):
        return None

    monkeypatch.setattr(api, "library_sources", slow_library_sources)
    monkeypatch.setattr(api, "mark_help", noop_help)

    # Regular chat turns return 202 immediately without invoking synchronous library_sources.
    tasks_fast = BackgroundTasks()
    async with factory() as s_fast:
        ticket_fast = await asyncio.wait_for(
            api.send(sid_b, api.NewMessage(request_id="ib15-fast-b", content="资料库里普通快速问题"), tasks_fast, s_fast, ws),
            timeout=2.0,
        )
        assert ticket_fast["status"] == "generating"
        assert len(tasks_fast.tasks) == 1
    assert library_calls == [], "Regular chat send must not block on synchronous library_sources"

    # Inventory candidate releases DB row locks before awaiting library_sources.
    tasks_a = BackgroundTasks()
    body_a = api.NewMessage(
        request_id="ib15-slow-1",
        agent_role="collect",
        content="题库里有哪些关于KV Cache的题",
    )

    async def run_slow_send():
        async with factory() as s_a:
            return await api.send(sid_a, body_a, tasks_a, s_a, ws)

    slow_task = asyncio.create_task(run_slow_send())
    try:
        await asyncio.wait_for(slow_entered.wait(), timeout=5.0)

        # 1. Raw PostgreSQL FOR UPDATE NOWAIT on session A AND workspace row MUST succeed (no 55P03!)
        async with factory() as lock_probe:
            sess_locked = await lock_probe.scalar(
                text("SELECT id FROM study_sessions WHERE id = :sid FOR UPDATE NOWAIT"),
                {"sid": sid_a},
            )
            ws_locked = await lock_probe.scalar(
                text("SELECT id FROM workspaces WHERE id = :ws_id FOR NO KEY UPDATE NOWAIT"),
                {"ws_id": ws.id},
            )
            assert sess_locked == sid_a
            assert ws_locked == ws.id
            await lock_probe.rollback()

        # 2. Session A detail GET succeeds immediately while slow fetch is paused
        async with factory() as detail_sess:
            det = await asyncio.wait_for(api.detail(sid_a, detail_sess, ws), timeout=2.0)
            assert len(det["messages"]) == 2
            assert det["messages"][0]["role"] == "user"
            assert det["messages"][1]["role"] == "assistant"
            assert det["messages"][1]["status"] == "generating"
            accepted_reply_id = det["messages"][1]["id"]
            accepted_user_id = det["messages"][0]["id"]

        # 3. Idempotent retry with SAME request_id + SAME content returns original ticket & 0 tasks
        dup_tasks = BackgroundTasks()
        async with factory() as dup_sess:
            replay = await asyncio.wait_for(api.send(sid_a, body_a, dup_tasks, dup_sess, ws), timeout=2.0)
            assert replay == {
                "user_message_id": accepted_user_id,
                "assistant_message_id": accepted_reply_id,
                "status": "generating",
                "attempt": 1,
            }
            assert not dup_tasks.tasks

        # 4. Same request_id + DIFFERENT content is rejected with 409
        async with factory() as bad_sess:
            with pytest.raises(HTTPException) as conflict_exc:
                await api.send(
                    sid_a,
                    body_a.model_copy(update={"content": "不同的问题内容"}),
                    BackgroundTasks(),
                    bad_sess,
                    ws,
                )
            assert conflict_exc.value.status_code == 409

        # Release slow fetch -> completes cleanly and schedules generation fallback
        slow_release.set()
        ticket_a = await asyncio.wait_for(slow_task, timeout=5.0)
        assert ticket_a["assistant_message_id"] == accepted_reply_id
        assert ticket_a["status"] == "generating"
        assert len(tasks_a.tasks) == 1

        async with factory() as verify_sess:
            reply_row = await verify_sess.get(StudyMessage, accepted_reply_id)
            assert any(s.get("label") == "slow-note" for s in (reply_row.sources or []))
            assert (reply_row.coach or {}).get("trace", {}).get("stage") == "queued"
            assert (reply_row.coach or {}).get("accept_version") == 1
    finally:
        slow_release.set()
        if not slow_task.done():
            slow_task.cancel()
            await asyncio.gather(slow_task, return_exceptions=True)


@pytest.mark.asyncio
async def test_ib15_interrupt_and_newer_retry_fence_stale_slow_writeback(db_session, test_workspace, monkeypatch):
    db, ws = db_session, test_workspace
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)

    async def noop_help(*_a, **_kw):
        return None

    monkeypatch.setattr(api, "mark_help", noop_help)

    # Scenario A: Interrupt during slow inventory fetch blocks stale writeback & prevents task scheduling
    sid_cancel = (await api.create(api.StartSession(topic="Interrupt Fencing"), db, ws))["id"]
    entered_1, release_1 = asyncio.Event(), asyncio.Event()

    async def slow_sources_cancel(session, workspace_id, query, *, inventory=False, response_language=None):
        entered_1.set()
        await release_1.wait()
        return {"sources": [{"kind": "library_note", "label": "STALE_CANCELLED_SOURCE", "text": "stale"}], "inventory": None}

    monkeypatch.setattr(api, "library_sources", slow_sources_cancel)
    tasks_1 = BackgroundTasks()

    async def send_cancel():
        async with factory() as s:
            return await api.send(
                sid_cancel,
                api.NewMessage(request_id="ib15-cancel-1", agent_role="collect", content="题库里有哪些关于中断测试的题"),
                tasks_1,
                s,
                ws,
            )

    t1 = asyncio.create_task(send_cancel())
    try:
        await asyncio.wait_for(entered_1.wait(), timeout=5.0)
        async with factory() as peer:
            det = await api.detail(sid_cancel, peer, ws)
            rid = det["messages"][-1]["id"]
            interrupted = await api.interrupt(sid_cancel, rid, peer, ws, expected_attempt=1)
            assert interrupted["status"] == "interrupted"

        release_1.set()
        final_ticket = await asyncio.wait_for(t1, timeout=5.0)
        assert final_ticket["status"] == "interrupted"
        assert len(tasks_1.tasks) == 0, "Stale writeback after interrupt must not schedule generate_reply"

        async with factory() as check_sess:
            row = await check_sess.get(StudyMessage, rid)
            assert row.status == "interrupted"
            assert (row.coach or {}).get("cancelled") is True
            assert all(s.get("label") != "STALE_CANCELLED_SOURCE" for s in (row.sources or []))
    finally:
        release_1.set()
        if not t1.done():
            t1.cancel()
            await asyncio.gather(t1, return_exceptions=True)

    # Scenario B: Superseded by attempt=2 completed reply -> stale attempt=1 writeback cannot overwrite
    sid_retry = (await api.create(api.StartSession(topic="Retry Fencing"), db, ws))["id"]
    entered_2, release_2 = asyncio.Event(), asyncio.Event()

    async def slow_sources_retry(session, workspace_id, query, *, inventory=False, response_language=None):
        entered_2.set()
        await release_2.wait()
        return {"sources": [{"kind": "library_note", "label": "STALE_ATTEMPT_1_SOURCE", "text": "stale"}], "inventory": None}

    monkeypatch.setattr(api, "library_sources", slow_sources_retry)
    tasks_2 = BackgroundTasks()

    async def send_retry():
        async with factory() as s:
            return await api.send(
                sid_retry,
                api.NewMessage(request_id="ib15-retry-1", agent_role="collect", content="题库里有哪些关于重试覆盖的题"),
                tasks_2,
                s,
                ws,
            )

    t2 = asyncio.create_task(send_retry())
    try:
        await asyncio.wait_for(entered_2.wait(), timeout=5.0)
        async with factory() as peer:
            rid2 = (await api.detail(sid_retry, peer, ws))["messages"][-1]["id"]
            await api.interrupt(sid_retry, rid2, peer, ws, expected_attempt=1)
            retried = await api.retry(sid_retry, rid2, BackgroundTasks(), peer, ws)
            assert retried["attempt"] == 2
            # Complete attempt 2 with newer authoritative content
            msg = await peer.get(StudyMessage, rid2)
            msg.status = "completed"
            msg.content = "AUTHORITATIVE_ATTEMPT_2_ANSWER"
            msg.expires_at = None
            await peer.commit()

        release_2.set()
        late_ticket = await asyncio.wait_for(t2, timeout=5.0)
        assert late_ticket["attempt"] == 2
        assert late_ticket["status"] == "completed"
        assert len(tasks_2.tasks) == 0

        async with factory() as check_sess:
            row = await check_sess.get(StudyMessage, rid2)
            assert row.status == "completed"
            assert row.attempt == 2
            assert row.content == "AUTHORITATIVE_ATTEMPT_2_ANSWER"
            assert all(s.get("label") != "STALE_ATTEMPT_1_SOURCE" for s in (row.sources or []))
    finally:
        release_2.set()
        if not t2.done():
            t2.cancel()
            await asyncio.gather(t2, return_exceptions=True)


@pytest.mark.asyncio
async def test_ib15_prep_failure_cleans_up_accepted_ticket_without_wedging_session(db_session, test_workspace, monkeypatch):
    db, ws = db_session, test_workspace
    sid = (await api.create(api.StartSession(topic="Prep Failure"), db, ws))["id"]

    async def failing_sources(*_a, **_kw):
        raise RuntimeError("simulated_library_backend_down")

    async def noop_help(*_a, **_kw):
        return None

    monkeypatch.setattr(api, "library_sources", failing_sources)
    monkeypatch.setattr(api, "mark_help", noop_help)

    with pytest.raises(RuntimeError, match="simulated_library_backend_down"):
        await api.send(
            sid,
            api.NewMessage(request_id="ib15-fail-1", agent_role="collect", content="题库里有哪些关于失败测试的题"),
            BackgroundTasks(),
            db,
            ws,
        )

    await db.refresh(ws)
    det = await api.detail(sid, db, ws)
    assert det["messages"][-1]["status"] == "failed"


@pytest.mark.asyncio
async def test_ib15_inventory_fallback_admit_excludes_self_and_429_does_not_deadlock(db_session, test_workspace, monkeypatch):
    from app.domains.study.chat import capacity as cap_mod

    db, ws = db_session, test_workspace
    sid_a = (await api.create(api.StartSession(topic="Inv Fallback A"), db, ws))["id"]
    sid_b = (await api.create(api.StartSession(topic="Inv Fallback B"), db, ws))["id"]

    tight_settings = cap_mod.get_settings().model_copy(
        update={"study_generation_workspace_limit": 1, "study_generation_global_limit": 4}
    )
    monkeypatch.setattr(cap_mod, "get_settings", lambda: tight_settings)

    async def empty_inventory(*_a, **_kw):
        return {"sources": [], "inventory": None}

    async def noop_help(*_a, **_kw):
        return None

    monkeypatch.setattr(api, "library_sources", empty_inventory)
    monkeypatch.setattr(api, "mark_help", noop_help)

    # 1. With workspace_limit=1 and NO other generating turns, inventory->fallback excludes self and succeeds (202)
    tasks_a = BackgroundTasks()
    tkt_a = await asyncio.wait_for(
        api.send(
            sid_a,
            api.NewMessage(request_id="ib15-fb-1", agent_role="collect", content="题库里有哪些关于回退准入的题"),
            tasks_a,
            db,
            ws,
        ),
        timeout=5.0,
    )
    assert tkt_a["status"] == "generating" and len(tasks_a.tasks) == 1

    # 2. With sid_a occupying the sole workspace slot, sid_b inventory->fallback hits 429 cleanly (no self-deadlock!)
    with pytest.raises(HTTPException) as exc_429:
        await asyncio.wait_for(
            api.send(
                sid_b,
                api.NewMessage(request_id="ib15-fb-2", agent_role="collect", content="题库里有哪些关于满载429的题"),
                BackgroundTasks(),
                db,
                ws,
            ),
            timeout=5.0,
        )
    assert exc_429.value.status_code == 429
    factory = async_sessionmaker(db.bind, expire_on_commit=False, autoflush=False)
    async with factory() as check_s:
        await db.refresh(ws)
        det_b = await api.detail(sid_b, check_s, ws)
    assert det_b["messages"][-1]["status"] == "failed"


# ---------------------------------------------------------------------------
# IB-19: Clean cold-start assembly, atomic publication, single registration
# ---------------------------------------------------------------------------


def _clean_subproc_env() -> dict[str, str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = str(SERVER_ROOT)
    env["PYTHONUTF8"] = "1"
    return env


def test_ib19_cold_start_subprocesses_both_orders_and_single_registration_per_entrypoint():
    env = _clean_subproc_env()

    # Order 1: cold start without pre-importing app.ai.harness.tools
    r1 = subprocess.run(
        [sys.executable, "-m", "pytest", "--noconftest", "tests/test_registry_contracts.py", "-q", "--tb=short"],
        cwd=SERVER_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r1.returncode == 0, f"Order 1 failed:\n{r1.stdout}\n{r1.stderr}"

    # Order 2: cold start pre-importing app.ai.harness.tools first
    r2 = subprocess.run(
        [
            sys.executable,
            "-c",
            "import app.ai.harness.tools, pytest, sys; "
            "sys.exit(pytest.main(['--noconftest', 'tests/test_registry_contracts.py', '-q', '--tb=short']))",
        ],
        cwd=SERVER_ROOT,
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert r2.returncode == 0, f"Order 2 failed:\n{r2.stdout}\n{r2.stderr}"

    # Verify Web, Worker, and MCP entrypoints each register plugins & tools ONCE in fresh processes
    for entrypoint_fn in ("assemble_web_runtime", "assemble_worker_runtime", "assemble_mcp_runtime"):
        probe_script = f"""
import app.entrypoints.capability_plugins as cp
import app.entrypoints.agent_tools_catalog as atc
from app.entrypoints import runtime_assembly as ra
from app.ai.eval.rubric_judge import has_grading_cache_hooks
from app.domains.assessment.exam_hooks import has_exam_lifecycle_adapter

plugin_calls = 0
orig_bp = cp.bootstrap_all_plugins
def counted_bp(*a, **kw):
    global plugin_calls
    plugin_calls += 1
    return orig_bp(*a, **kw)
cp.bootstrap_all_plugins = counted_bp

tool_calls = 0
orig_rt = atc.register_default_agent_tools
def counted_rt():
    global tool_calls
    tool_calls += 1
    return orig_rt()
atc.register_default_agent_tools = counted_rt

fn = getattr(ra, {entrypoint_fn!r})
reg1 = fn()
reg2 = fn()
assert reg1 is reg2
assert len(reg1.list_plugins()) >= 9
assert plugin_calls == 1, f"expected 1 plugin bootstrap, got {{plugin_calls}}"
assert tool_calls == 1, f"expected 1 tools bootstrap, got {{tool_calls}}"
assert has_grading_cache_hooks() is True
assert has_exam_lifecycle_adapter() is True
print("OK", {entrypoint_fn!r}, plugin_calls, tool_calls, len(reg1.list_plugins()))
"""
        res = subprocess.run(
            [sys.executable, "-c", probe_script],
            cwd=SERVER_ROOT,
            env=env,
            capture_output=True,
            text=True,
            timeout=60,
        )
        assert res.returncode == 0, f"{entrypoint_fn} probe failed:\n{res.stdout}\n{res.stderr}"
        assert f"OK {entrypoint_fn}" in res.stdout


def test_ib19_failed_bootstrap_never_publishes_half_initialized_registry_and_inverted_hooks(caplog):
    async def _noop_get(_s, _c):
        return "v"

    async def _noop_set(_s, _c, _v):
        return {}

    good_plugin = CapabilityPlugin(
        id="staged_partial",
        settings=(
            SettingSpec(
                path="staged.partial_key",
                scope="workspace",
                value_model=str,
                description="Partial staged setting",
                risk="T1",
                getter=_noop_get,
                setter=_noop_set,
            ),
        ),
    )

    def failing_bootstrapper(reset=False, *, registry=None):
        assert registry is not None
        registry.register_plugin(good_plugin)
        raise RuntimeError("injected_mid_bootstrap_failure")

    try:
        reg_bootstrap.reset_plugin_bootstrap_state(clear_bootstrapper=True)
        with pytest.raises(RuntimeError, match="not registered"):
            reg_bootstrap.ensure_plugins_bootstrapped()

        reg_bootstrap.register_plugin_bootstrapper(failing_bootstrapper)
        with pytest.raises(RuntimeError, match="injected_mid_bootstrap_failure"):
            reg_bootstrap.ensure_plugins_bootstrapped(reset=True)

        # Published registry must remain completely untouched (zero half-initialized leak!)
        pub = reg_bootstrap.get_harness_registry()
        assert pub.list_plugins() == ()
        assert pub.settings.get("staged.partial_key") is None

        # Exam hooks fail closed when unregistered (zero reverse dynamic import)
        exam_hooks.clear_exam_lifecycle_adapter()
        with pytest.raises(RuntimeError, match="Exam lifecycle adapter is not registered"):
            exam_hooks.maybe_expire_exam(object())

        # Grading cache hooks fail open with structured warning when unregistered (zero reverse dynamic import)
        rubric_judge.clear_grading_cache_hooks()
        with caplog.at_level(logging.WARNING, logger="interviewbuddy.rubric_judge"):
            assert rubric_judge._get_grading_cache_hooks() is None
        assert any(
            _structured_log_fields(r).get("reason_code") == "GRADING_CACHE_HOOKS_UNREGISTERED"
            for r in caplog.records
        )
    finally:
        reg_bootstrap.reset_plugin_bootstrap_state(clear_bootstrapper=True)
        tools_registry.reset_tools_bootstrap_state(clear_bootstrapper=True)
        register_runtime_hooks(force=True)
        reg_bootstrap.ensure_plugins_bootstrapped(reset=True)


# ---------------------------------------------------------------------------
# IB-24: Versioned, checksummed, advisory-locked single-writer migrations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib24_versioned_checksummed_advisory_locked_migrations_lifecycle(tmp_path: Path):
    import migrate as migrate_mod

    base_url = os.environ["DATABASE_URL"].replace("postgresql+asyncpg://", "postgresql://", 1).split("?")[0]
    admin_dsn = base_url.rsplit("/", 1)[0] + "/postgres"
    temp_db = f"interviewbuddy_ib24_{uuid4().hex[:10]}_test"
    temp_dsn = base_url.rsplit("/", 1)[0] + f"/{temp_db}"

    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_db}"')
    finally:
        await admin_conn.close()

    mig_dir = tmp_path / "migrations"
    mig_dir.mkdir()
    (mig_dir / "001_init.sql").write_text(
        "CREATE TABLE ib24_items (id SERIAL PRIMARY KEY, name TEXT NOT NULL);\n",
        encoding="utf-8",
    )
    (mig_dir / "002_add_col.sql").write_text(
        "ALTER TABLE ib24_items ADD COLUMN note TEXT DEFAULT '';\n",
        encoding="utf-8",
    )
    (mig_dir / "003_seed_row.sql").write_text(
        "INSERT INTO ib24_items (name, note) VALUES ('v1', 'initial');\n",
        encoding="utf-8",
    )
    (mig_dir / "R__repair_view.sql").write_text(
        "CREATE OR REPLACE VIEW ib24_items_v AS SELECT id, name FROM ib24_items;\n",
        encoding="utf-8",
    )

    try:
        # 1. Empty DB migration applies all 4 files and records exact SHA-256 checksums
        s1 = await migrate_mod.apply_migrations(temp_dsn, migrations_dir=mig_dir, lock_key=2026121491)
        assert s1.applied == ("001_init.sql", "002_add_col.sql", "003_seed_row.sql", "R__repair_view.sql")
        assert s1.skipped == ()
        assert s1.executed_count == 4

        conn = await asyncpg.connect(temp_dsn)
        try:
            row_count = await conn.fetchval("SELECT COUNT(*) FROM ib24_items")
            assert row_count == 1
            mig_rows = await conn.fetch("SELECT filename, sha256, applied_at FROM schema_migrations ORDER BY filename")
            assert len(mig_rows) == 4
            assert all(r["applied_at"] is not None and len(r["sha256"]) == 64 for r in mig_rows)
        finally:
            await conn.close()

        # 2. Repeat run executes ZERO files (non-idempotent INSERT in 003 is NOT re-executed!)
        exec_calls: list[str] = []

        async def track_exec(p: Path) -> None:
            exec_calls.append(p.name)

        s2 = await migrate_mod.apply_migrations(
            temp_dsn, migrations_dir=mig_dir, lock_key=2026121491, on_before_execute=track_exec
        )
        assert s2.executed_count == 0
        assert len(s2.skipped) == 4
        assert exec_calls == []

        conn = await asyncpg.connect(temp_dsn)
        try:
            assert await conn.fetchval("SELECT COUNT(*) FROM ib24_items") == 1
        finally:
            await conn.close()

        # 3. Checksum mismatch on an already-applied versioned migration fails closed
        orig_002 = (mig_dir / "002_add_col.sql").read_text(encoding="utf-8")
        (mig_dir / "002_add_col.sql").write_text(orig_002 + "-- tampered\n", encoding="utf-8")
        with pytest.raises(migrate_mod.MigrationChecksumError) as cs_err:
            await migrate_mod.apply_migrations(temp_dsn, migrations_dir=mig_dir, lock_key=2026121491)
        assert cs_err.value.filename == "002_add_col.sql"
        (mig_dir / "002_add_col.sql").write_text(orig_002, encoding="utf-8")

        # 4. Repeatable R__* migration re-applies cleanly when checksum changes
        (mig_dir / "R__repair_view.sql").write_text(
            "CREATE OR REPLACE VIEW ib24_items_v AS SELECT id, name, note FROM ib24_items;\n",
            encoding="utf-8",
        )
        s4 = await migrate_mod.apply_migrations(temp_dsn, migrations_dir=mig_dir, lock_key=2026121491)
        assert s4.reapplied_repeatable == ("R__repair_view.sql",)
        assert s4.applied == ()
        assert len(s4.skipped) == 3

        # 5. Concurrent dual-runner migration serializes via pg_advisory_lock (total executions == 1)
        (mig_dir / "004_concurrent.sql").write_text(
            "INSERT INTO ib24_items (name, note) VALUES ('concurrent-once', 'serialized');\n",
            encoding="utf-8",
        )
        r1_entered = asyncio.Event()
        r1_release = asyncio.Event()
        concurrent_execs: list[str] = []

        async def runner1_hook(p: Path) -> None:
            concurrent_execs.append(f"r1:{p.name}")
            r1_entered.set()
            await r1_release.wait()

        async def runner2_hook(p: Path) -> None:
            concurrent_execs.append(f"r2:{p.name}")

        task_r1 = asyncio.create_task(
            migrate_mod.apply_migrations(
                temp_dsn, migrations_dir=mig_dir, lock_key=2026121491, on_before_execute=runner1_hook
            )
        )
        await asyncio.wait_for(r1_entered.wait(), timeout=5.0)
        task_r2 = asyncio.create_task(
            migrate_mod.apply_migrations(
                temp_dsn, migrations_dir=mig_dir, lock_key=2026121491, on_before_execute=runner2_hook
            )
        )
        await asyncio.sleep(0.15)
        assert not task_r2.done(), "Second runner must block on pg_advisory_lock until first commits"
        r1_release.set()
        res_r1, res_r2 = await asyncio.wait_for(asyncio.gather(task_r1, task_r2), timeout=10.0)
        assert res_r1.applied == ("004_concurrent.sql",)
        assert res_r2.applied == ()
        assert res_r2.executed_count == 0
        assert concurrent_execs == ["r1:004_concurrent.sql"]

        # 6. Mid-way failure rolls back failing file atomically while preserving prior files; recovery succeeds
        (mig_dir / "005_before_fail.sql").write_text(
            "CREATE TABLE ib24_step5 (id INT PRIMARY KEY);\n",
            encoding="utf-8",
        )
        (mig_dir / "006_broken.sql").write_text(
            "CREATE TABLE ib24_should_rollback (id INT PRIMARY KEY);\nSELECT * FROM nonexistent_table_xyz;\n",
            encoding="utf-8",
        )
        (mig_dir / "007_after_fail.sql").write_text(
            "CREATE TABLE ib24_step7 (id INT PRIMARY KEY);\n",
            encoding="utf-8",
        )
        with pytest.raises(migrate_mod.MigrationExecutionError) as exec_err:
            await migrate_mod.apply_migrations(temp_dsn, migrations_dir=mig_dir, lock_key=2026121491)
        assert exec_err.value.filename == "006_broken.sql"

        conn = await asyncpg.connect(temp_dsn)
        try:
            assert await conn.fetchval("SELECT to_regclass('public.ib24_step5')") is not None
            assert await conn.fetchval("SELECT to_regclass('public.ib24_should_rollback')") is None
            assert await conn.fetchval("SELECT to_regclass('public.ib24_step7')") is None
            recorded_names = {r["filename"] for r in await conn.fetch("SELECT filename FROM schema_migrations")}
            assert "005_before_fail.sql" in recorded_names
            assert "006_broken.sql" not in recorded_names
        finally:
            await conn.close()

        # Fix 006 and re-run -> 005 is skipped (0 re-execution), 006 & 007 succeed cleanly
        (mig_dir / "006_broken.sql").write_text(
            "CREATE TABLE ib24_should_rollback (id INT PRIMARY KEY);\n",
            encoding="utf-8",
        )
        s_recover = await migrate_mod.apply_migrations(temp_dsn, migrations_dir=mig_dir, lock_key=2026121491)
        assert s_recover.applied == ("006_broken.sql", "007_after_fail.sql")
        assert "005_before_fail.sql" in s_recover.skipped
    finally:
        admin_conn = await asyncpg.connect(admin_dsn)
        try:
            await admin_conn.execute(
                "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                temp_db,
            )
            await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_db}"')
        finally:
            await admin_conn.close()


# ---------------------------------------------------------------------------
# IB-38: Competency 0..3 families + duplicates (no dead <2 branch) & CI gate
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ib38_competency_0_to_3_distinct_families_and_duplicates(db_session, test_workspace):
    db, ws = db_session, test_workspace
    skill = Skill(key=f"ib38-{uuid4().hex[:8]}", name="IB-38 Competency Skill")
    std = JobStandard(role=f"IB38-Role-{uuid4().hex[:6]}", level="senior", is_seed=False)
    db.add_all([skill, std])
    await db.flush()
    db.add(JobStandardTarget(standard_id=std.id, skill_id=skill.id, weight_pct=100, target_level=3.0))
    await db.flush()

    def _make_ev(qid: int, canonical_qid: int, eq_id: int, score: float, occurred_sec: int) -> Evidence:
        return Evidence(
            workspace_id=ws.id,
            skill_id=skill.id,
            short_code=f"EV-{uuid4().hex[:10]}",
            kind="EXAM_ANSWER",
            title=f"Q{qid}",
            occurred_at=datetime(2026, 12, 14, 0, 0, occurred_sec, tzinfo=timezone.utc),
            meta={
                "assessed": True,
                "independent": True,
                "assessment_mode": "OFFICIAL",
                "question_id": qid,
                "canonical_question_id": canonical_qid,
                "exam_id": 100 + eq_id,
                "exam_question_id": eq_id,
                "judge_version": "judge-v2",
                "validation_status": "VALID",
                "score": score,
                "max_points": 5.0,
            },
        )

    async def _state_for_skill() -> SkillState:
        states = await comp_mod.recompute_skill_states(db, ws.id, standard=std)
        return next(s for s in states if s.skill_id == skill.id)

    # 0 distinct families -> UNKNOWN
    st0 = await _state_for_skill()
    assert (st0.status, st0.estimated_level, st0.evidence_coverage, st0.confidence) == (
        SkillState.STATUS_UNKNOWN, None, 0, 0.0
    )

    # 1 distinct family -> UNKNOWN
    db.add(_make_ev(1001, 1001, 1, 4.0, 1))
    await db.flush()
    st1 = await _state_for_skill()
    assert (st1.status, st1.estimated_level, st1.evidence_coverage, st1.confidence) == (
        SkillState.STATUS_UNKNOWN, None, 1, 0.15
    )

    # 2 distinct families + duplicate repeat & canonical merge alias (4 raw rows -> still 2 families!) -> UNKNOWN
    db.add_all([
        _make_ev(1002, 1002, 2, 4.0, 2),
        _make_ev(1001, 1001, 3, 5.0, 3),  # repeat same question
        _make_ev(2002, 1002, 4, 3.0, 4),  # canonical-merged alias of 1002
    ])
    await db.flush()
    st2 = await _state_for_skill()
    assert (st2.status, st2.estimated_level, st2.evidence_coverage, st2.confidence) == (
        SkillState.STATUS_UNKNOWN, None, 2, 0.3
    )

    # 3 distinct families (avg = (5 + 3 + 4)/3 = 4.0 > target 3.0 + 0.25 -> ABOVE_TARGET, never NEEDS_VALIDATION)
    ev3 = _make_ev(1003, 1003, 5, 4.0, 5)
    db.add(ev3)
    await db.flush()
    st3_above = await _state_for_skill()
    assert st3_above.status == SkillState.STATUS_ABOVE_TARGET
    assert st3_above.estimated_level == 4.0
    assert st3_above.evidence_coverage == 3
    assert st3_above.confidence == 0.45

    # Update latest scores on the 3 families to test MEETS_TARGET (3.0) and BELOW_TARGET (2.0)
    db.add_all([
        _make_ev(1001, 1001, 6, 3.0, 10),
        _make_ev(1002, 1002, 7, 3.0, 11),
        _make_ev(1003, 1003, 8, 3.0, 12),
    ])
    await db.flush()
    st3_meets = await _state_for_skill()
    assert st3_meets.status == SkillState.STATUS_MEETS_TARGET
    assert st3_meets.estimated_level == 3.0

    db.add_all([
        _make_ev(1001, 1001, 9, 2.0, 20),
        _make_ev(1002, 1002, 10, 2.0, 21),
        _make_ev(1003, 1003, 11, 2.0, 22),
    ])
    await db.flush()
    st3_below = await _state_for_skill()
    assert st3_below.status == SkillState.STATUS_BELOW_TARGET
    assert st3_below.estimated_level == 2.0
    assert st3_below.status != SkillState.STATUS_NEEDS_VALIDATION


def test_ib38_ci_gate_blocks_fatal_lint_regressions_and_contract_passes(tmp_path: Path):
    # 1. Verify intentionally failing isolated fixtures trigger non-zero exit under CI ruff rules
    bad_undef = tmp_path / "bad_undef.py"
    bad_undef.write_text("def broken():\n    return UNDEFINED_SYMBOL_XYZ\n", encoding="utf-8")
    r_undef = subprocess.run(
        [sys.executable, "-m", "ruff", "check", str(bad_undef), "--select", "E9,F63,F7,F82"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r_undef.returncode != 0
    assert "F821" in r_undef.stdout

    bad_syntax = tmp_path / "bad_syntax.py"
    bad_syntax.write_text("def broken(:\n    pass\n", encoding="utf-8")
    r_syn = subprocess.run(
        [sys.executable, "-m", "ruff", "check", str(bad_syntax), "--select", "E9,F63,F7,F822,F823"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r_syn.returncode != 0

    # 2. Verify CI workflow defines blocking static-gates job and test_ci_gate.py still passes
    ci_text = (REPO_ROOT / ".github" / "workflows" / "ci.yml").read_text(encoding="utf-8")
    assert "static-gates:" in ci_text
    static_section = ci_text.split("  static-gates:\n", 1)[1]
    assert "test_architecture_boundaries.py" in static_section
    assert "--select E9,F63,F7,F82" in static_section
    assert "exit 0" not in static_section
    assert "continue-on-error" not in static_section

    r_contract = subprocess.run(
        [sys.executable, str(REPO_ROOT / ".github" / "workflows" / "tests" / "test_ci_gate.py")],
        cwd=REPO_ROOT,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert r_contract.returncode == 0, f"CI gate contract failed:\n{r_contract.stdout}\n{r_contract.stderr}"


# ---------------------------------------------------------------------------
# IB-39: Structured degradation logs & shutdown vs user cancellation receipts
# ---------------------------------------------------------------------------


def _structured_log_fields(record: logging.LogRecord) -> dict[str, Any]:
    """Extract structured log fields regardless of whether structlog ProcessorFormatter is active."""
    if isinstance(record.msg, dict):
        return record.msg
    fields = getattr(record, "_structured_fields", None)
    if isinstance(fields, dict):
        return fields
    return {}


@pytest.fixture(scope="module", autouse=True)
def _ensure_stdlib_structlog_for_caplog():
    """Route structlog through stdlib logging even on a fresh xdist worker before app lifespan runs."""
    from app.ai.telemetry import http_middleware as obs

    root = logging.getLogger()
    handlers_before = list(root.handlers)
    configured_before = obs._configured
    structlog_mod = obs.structlog
    structlog_before = structlog_mod.get_config() if structlog_mod is not None else None
    obs.configure_logging(force=True, log_file="")
    try:
        yield
    finally:
        for handler in list(root.handlers):
            if handler not in handlers_before:
                root.removeHandler(handler)
                handler.close()
        obs._configured = configured_before
        if structlog_mod is not None and structlog_before is not None:
            structlog_mod.configure(**structlog_before)


@pytest.mark.asyncio
async def test_ib39_structured_degradation_logs_emit_stage_and_reason_without_secrets(caplog, monkeypatch):
    secret_sentinel = "sk-live-SUPER-SECRET-PROMPT-999999"

    async def boom_diag(**_kw):
        raise RuntimeError(f"db down with secret {secret_sentinel}")

    from app.ai.telemetry import diagnostics as diag_mod

    monkeypatch.setattr(diag_mod, "record_diagnostic", boom_diag)

    with caplog.at_level(logging.WARNING):
        await chat_service._maybe_record_study_chat_diagnostic(
            {"row": type("R", (), {"id": 1, "workspace_id": 1, "active_mode": "free"})(), "question": secret_sentinel},
            {"error_kind": "timeout", "calls": []},
            status="failed",
            message_id=42,
        )
        intent_router._log_router_degraded("flash_clarification_diagnostic", ValueError(secret_sentinel))

    structured = [_structured_log_fields(r) for r in caplog.records]
    assert any(f.get("stage") == "record_diagnostic" and f.get("reason_code") == "RuntimeError" for f in structured)
    assert any(
        f.get("stage") == "flash_clarification_diagnostic" and f.get("reason_code") == "ValueError"
        for f in structured
    )
    assert secret_sentinel not in caplog.text


@pytest.mark.asyncio
async def test_ib39_executor_shutdown_before_dispatch_in_flight_post_outbox_and_user_cancel(
    db_session, test_workspace, monkeypatch, caplog
):
    from test_assessment_reliability import prepared, result_for

    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    ws_id = test_workspace.id

    # --- Case 1: Before-dispatch cancellation -> CancelledError propagates, lease released to QUEUED, 0 unknown, restart calls 1x ---
    _, run1, cfg1 = await prepared(db_session, test_workspace, monkeypatch, count=1)
    run1_id = run1.id
    step1_id = await db_session.scalar(select(ScoringStep.id).where(ScoringStep.run_id == run1_id))
    entered_cfg = asyncio.Event()
    eval_calls_1 = 0

    async def slow_cfg(*_a, **_kw):
        entered_cfg.set()
        await asyncio.Event().wait()
        return cfg1, {}, {}

    async def counting_eval_1(claim, *_a, **_kw):
        nonlocal eval_calls_1
        eval_calls_1 += 1
        return result_for(claim)

    monkeypatch.setattr(assessment_worker, "runtime_config", slow_cfg)
    monkeypatch.setattr(assessment_worker, "evaluate", counting_eval_1)

    claim1 = await assessment_jobs.claim_step(db_session, "ib39-before-dispatch")
    stop1 = asyncio.Event()
    t_before = asyncio.create_task(
        assessment_worker.execute_claim(claim1, "ib39-before-dispatch", factory, stop_event=stop1)
    )
    await asyncio.wait_for(entered_cfg.wait(), timeout=5.0)
    stop1.set()
    t_before.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_before
    assert t_before.cancelled() is True

    db_session.expire_all()
    s1 = await db_session.get(ScoringStep, step1_id)
    assert s1.status == "QUEUED" and s1.lease_owner is None
    assert eval_calls_1 == 0
    assert sum(1 for a in (s1.attempts or []) if a.get("outcome") == "OUTCOME_UNKNOWN") == 0

    # Restart after before-dispatch shutdown runs provider exactly once and completes
    async def fast_cfg(*_a, **_kw):
        return cfg1, {}, {}

    monkeypatch.setattr(assessment_worker, "runtime_config", fast_cfg)
    claim1_restart = await assessment_jobs.claim_step(db_session, "ib39-restart-1", only_run_id=run1_id)
    assert claim1_restart is not None
    await assessment_worker.execute_claim(claim1_restart, "ib39-restart-1", factory)
    db_session.expire_all()
    s1 = await db_session.get(ScoringStep, step1_id)
    assert s1.status == "SUCCEEDED" and eval_calls_1 == 1

    # --- Case 2: In-flight shutdown cancellation -> CancelledError propagates, FAILED + OUTCOME_UNKNOWN + SHUTDOWN_CANCELLED, restart 0 calls ---
    ws_row = await db_session.get(type(test_workspace), ws_id)
    _, run2, cfg2 = await prepared(db_session, ws_row, monkeypatch, count=1)
    run2_id = run2.id
    step2_id = await db_session.scalar(select(ScoringStep.id).where(ScoringStep.run_id == run2_id))
    entered_eval_2 = asyncio.Event()
    eval_calls_2 = 0

    async def fast_cfg_2(*_a, **_kw):
        return cfg2, {}, {}

    async def slow_eval_2(*_a, **_kw):
        nonlocal eval_calls_2
        eval_calls_2 += 1
        entered_eval_2.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(assessment_worker, "runtime_config", fast_cfg_2)
    monkeypatch.setattr(assessment_worker, "evaluate", slow_eval_2)

    claim2 = await assessment_jobs.claim_step(db_session, "ib39-in-flight", only_run_id=run2_id)
    stop2 = asyncio.Event()
    t_inflight = asyncio.create_task(
        assessment_worker.execute_claim(claim2, "ib39-in-flight", factory, stop_event=stop2)
    )
    await asyncio.wait_for(entered_eval_2.wait(), timeout=5.0)
    stop2.set()
    t_inflight.cancel()
    with caplog.at_level(logging.WARNING, logger="interviewbuddy.assessment_worker"):
        with pytest.raises(asyncio.CancelledError):
            await t_inflight
    assert t_inflight.cancelled() is True

    db_session.expire_all()
    s2 = await db_session.get(ScoringStep, step2_id)
    assert s2.status == "FAILED"
    assert s2.error_category == "OUTCOME_UNKNOWN"
    assert s2.lease_owner is None
    assert s2.attempts[-1]["outcome"] == "OUTCOME_UNKNOWN"
    assert s2.attempts[-1]["request_meta"]["cancel_source"] == "SHUTDOWN_CANCELLED"
    assert any(
        _structured_log_fields(r).get("stage") == "in_flight"
        and _structured_log_fields(r).get("reason_code") == "SHUTDOWN_CANCELLED"
        for r in caplog.records
    )
    # Restart without explicit resume cannot claim or re-call provider
    assert await assessment_jobs.claim_step(db_session, "ib39-restart-2", only_run_id=run2_id) is None
    assert eval_calls_2 == 1

    # --- Case 3: In-flight USER_CANCELLED (exam/run cancelled by user) -> keeps CANCELLED & logs USER_CANCELLED ---
    ws_row = await db_session.get(type(test_workspace), ws_id)
    exam3, run3, cfg3 = await prepared(db_session, ws_row, monkeypatch, count=1)
    exam3_id, run3_id = exam3.id, run3.id
    step3_id = await db_session.scalar(select(ScoringStep.id).where(ScoringStep.run_id == run3_id))
    entered_eval_3 = asyncio.Event()

    async def fast_cfg_3(*_a, **_kw):
        return cfg3, {}, {}

    async def slow_eval_3(*_a, **_kw):
        entered_eval_3.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(assessment_worker, "runtime_config", fast_cfg_3)
    monkeypatch.setattr(assessment_worker, "evaluate", slow_eval_3)

    claim3 = await assessment_jobs.claim_step(db_session, "ib39-user-cancel", only_run_id=run3_id)
    t_user = asyncio.create_task(assessment_worker.execute_claim(claim3, "ib39-user-cancel", factory))
    await asyncio.wait_for(entered_eval_3.wait(), timeout=5.0)
    async with factory() as cancel_sess:
        exam3_row = await cancel_sess.get(Exam, exam3_id)
        ws3_row = await cancel_sess.get(type(test_workspace), ws_id)
        await assessment_jobs.cancel(cancel_sess, ws3_row, exam3_row)
        await cancel_sess.commit()
    caplog.clear()
    t_user.cancel("USER_CANCELLED")
    with caplog.at_level(logging.WARNING, logger="interviewbuddy.assessment_worker"):
        with pytest.raises(asyncio.CancelledError):
            await t_user
    assert t_user.cancelled() is True

    db_session.expire_all()
    s3 = await db_session.get(ScoringStep, step3_id)
    assert s3.status == "CANCELLED"
    assert any(
        _structured_log_fields(r).get("reason_code") == "USER_CANCELLED"
        for r in caplog.records
    )

    # --- Case 4: Post-outbox shutdown cancel -> CancelledError propagates, 0 OUTCOME_UNKNOWN, restart replays outbox with 0 provider calls ---
    ws_row = await db_session.get(type(test_workspace), ws_id)
    _, run4, cfg4 = await prepared(db_session, ws_row, monkeypatch, count=1)
    run4_id = run4.id
    step4_id = await db_session.scalar(select(ScoringStep.id).where(ScoringStep.run_id == run4_id))
    entered_complete = asyncio.Event()
    eval_calls_4 = 0
    orig_complete_step = assessment_jobs.complete_step

    async def fast_cfg_4(*_a, **_kw):
        return cfg4, {}, {}

    async def eval_4(claim, *_a, **_kw):
        nonlocal eval_calls_4
        eval_calls_4 += 1
        return result_for(claim)

    async def paused_complete_step(*args, **kwargs):
        entered_complete.set()
        await asyncio.Event().wait()

    monkeypatch.setattr(assessment_worker, "runtime_config", fast_cfg_4)
    monkeypatch.setattr(assessment_worker, "evaluate", eval_4)
    monkeypatch.setattr(assessment_jobs, "complete_step", paused_complete_step)

    claim4 = await assessment_jobs.claim_step(db_session, "ib39-post-outbox", only_run_id=run4_id)
    stop4 = asyncio.Event()
    t_post = asyncio.create_task(
        assessment_worker.execute_claim(claim4, "ib39-post-outbox", factory, stop_event=stop4)
    )
    await asyncio.wait_for(entered_complete.wait(), timeout=5.0)
    stop4.set()
    t_post.cancel()
    with pytest.raises(asyncio.CancelledError):
        await t_post
    assert t_post.cancelled() is True

    db_session.expire_all()
    s4 = await db_session.get(ScoringStep, step4_id)
    assert s4.status == "QUEUED" and s4.lease_owner is None
    assert sum(1 for a in (s4.attempts or []) if a.get("outcome") == "OUTCOME_UNKNOWN") == 0
    assert eval_calls_4 == 1

    # Restart restores complete_step and replays durable PG outbox with ZERO additional provider calls!
    monkeypatch.setattr(assessment_jobs, "complete_step", orig_complete_step)
    claim4_restart = await assessment_jobs.claim_step(db_session, "ib39-restart-4", only_run_id=run4_id)
    assert claim4_restart is not None
    await assessment_worker.execute_claim(claim4_restart, "ib39-restart-4", factory)
    db_session.expire_all()
    s4 = await db_session.get(ScoringStep, step4_id)
    assert s4.status == "SUCCEEDED"
    assert eval_calls_4 == 1, "Post-outbox restart must replay PG outbox without a second provider call"
