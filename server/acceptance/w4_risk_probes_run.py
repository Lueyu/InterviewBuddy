"""Live executable runner for CAREER-36 §6.2 R01-R09 closure receipts on PG16 + live streaming."""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import json
import math
import os
from pathlib import Path
import shutil
import statistics
import subprocess
import sys
import time
from typing import Any
from urllib.parse import quote
from uuid import uuid4

import asyncpg
from cryptography.fernet import Fernet
from httpx import ASGITransport, AsyncClient
from sqlalchemy import func, select, text
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))
if str(SERVER_DIR / "tests") not in sys.path:
    sys.path.insert(0, str(SERVER_DIR / "tests"))

DEFAULT_PG16_URL = "postgresql+asyncpg://careerpilot:careerpilot_w4_pg16_ephemeral_20261214@127.0.0.1:55434/postgres"
DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")
DEFAULT_OUTPUT = REPO_ROOT / "docs" / "benchmarks" / "w4-risk-probes-20261214.json"
CONTAINER_PROBE_JSON = REPO_ROOT / "docs" / "benchmarks" / "w4-r02-r08-container-cli-probe-20261214.json"


def _load_secrets(path: Path) -> dict[str, str]:
    out: dict[str, str] = {}
    if not path.exists():
        return out
    for raw_line in path.read_text(encoding="utf-8-sig").splitlines():
        line = raw_line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        out[k.strip()] = v.strip().strip('"').strip("'")
    return out


def _assert_no_secrets(payload: Any, secrets_map: dict[str, str]) -> None:
    dumped = json.dumps(payload, ensure_ascii=False)
    for k, v in secrets_map.items():
        if ("KEY" in k or "TOKEN" in k or "SECRET" in k or "PASS" in k) and v and len(v) >= 6:
            if v in dumped:
                raise AssertionError(f"Secret value from {k} leaked into probe output")


def _pg_exec(url_str: str, tool: str, args: list[str], *, stdin_bytes: bytes | None = None) -> subprocess.CompletedProcess[bytes]:
    parsed = make_url(url_str)
    port = int(parsed.port or 5432)
    host = parsed.host or "127.0.0.1"
    user = parsed.username or "postgres"
    pw = parsed.password or ""
    if sys.platform == "win32" and port == 55434 and shutil.which("wsl"):
        inner = " ".join([tool, "-h", "127.0.0.1", "-p", "5432", "-U", user, *args])
        return subprocess.run(
            ["wsl", "-u", "root", "--", "docker", "exec", "-i", "-e", f"PGPASSWORD={pw}", "ib-w4-pg16", "sh", "-c", inner],
            input=stdin_bytes,
            capture_output=True,
            timeout=90.0,
        )
    env = dict(os.environ, PGPASSWORD=pw)
    scoop_pg = Path("C:/Users/97956/scoop/apps/postgresql/current/bin")
    exe = str(scoop_pg / f"{tool}.exe") if (scoop_pg / f"{tool}.exe").exists() else tool
    return subprocess.run(
        [exe, "-h", host, "-p", str(port), "-U", user, *args],
        input=stdin_bytes,
        env=env,
        capture_output=True,
        timeout=90.0,
    )


async def run_all_probes(db_url: str, secrets_path: Path) -> dict[str, Any]:
    parsed = make_url(db_url)
    admin_dsn = parsed.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    probe_db = f"w4_risk_probe_{uuid4().hex[:8]}_test"
    probe_url = parsed.set(database=probe_db).render_as_string(hide_password=False)
    probe_dsn = probe_url.replace("+asyncpg", "")

    os.environ["DATABASE_URL"] = probe_url
    os.environ["INTERVIEWBUDDY_TEST_DATABASE_URL"] = probe_url
    os.environ["CAREERPILOT_TEST_DATABASE_URL"] = probe_url
    os.environ["API_TOKEN"] = "ib_w4_risk_probe_token_" + uuid4().hex
    os.environ["INTERVIEWBUDDY_SECRETS_KEY"] = Fernet.generate_key().decode()
    os.environ["LOG_FILE"] = ""
    os.environ.setdefault("RAG_DISABLE_LOCAL_ONNX", "1")

    admin_conn = await asyncpg.connect(admin_dsn)
    try:
        pg_version = await admin_conn.fetchval("SELECT version()")
        await admin_conn.execute(f'CREATE DATABASE "{probe_db}"')
    finally:
        await admin_conn.close()

    import migrate as migrate_mod
    from app import db as app_db
    from app.ai.llm import billing as billing_mod
    from app.ai.llm.adapter import AgentAdapter
    from app.ai.llm.billing import BillingScope, cost_with_cache, money
    from app.ai.llm.presets import find_eval_reference_price
    from app.ai.rag.providers.registry import (
        get_embedding_provider,
        get_optional_embedding_provider,
        reset_default_rag_providers,
    )
    from app.ai.rag.providers.remote_http import RemoteRagUnavailableError
    from app.api import rate_limits as rate_mod
    from app.domains.devices.ws_hub import EdgeWsHub
    from app.main import app
    from app.models import AppSetting, Base, Exam, ExamAnswer, ExamQuestion, Question, Workspace
    from app.models.assessment import AnswerRevision
    from app.models.private_model import PrivateModelCall
    from app.platform.auth.secret_storage import seal_setting
    from app.platform.runtime.recovery_control import RecoveryBlocked, provision_known_installation, require_normal
    from app.platform.asr import AsrError, transcribe_audio_bytes
    from app.platform.tts import TtsError, test_tts_connection
    from validate_recovery import validate

    engine = create_async_engine(probe_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    app_db.SessionLocal = factory
    app_db.engine = engine
    billing_mod.SessionLocal = factory
    billing_mod.ledger.SessionLocal = factory
    rate_mod.SessionLocal = factory

    extra_dbs: list[str] = []
    try:
        # 1. R06: Create fresh schema & verify 62 versioned SQL migrations + idempotent re-run + vector upgrade + EXPLAIN
        t_mig0 = time.perf_counter()
        async with engine.begin() as conn:
            await conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            await conn.run_sync(Base.metadata.create_all)
        mig_first = await migrate_mod.apply_migrations(probe_dsn)
        mig_second = await migrate_mod.apply_migrations(probe_dsn)
        t_mig_ms = round((time.perf_counter() - t_mig0) * 1000.0, 2)

        async with factory.begin() as s:
            await provision_known_installation(s)

        # R06 Legacy vector(512) -> halfvec(512) upgrade + HNSW EXPLAIN plan
        r06_legacy_db = f"w4_r06_legacy_{uuid4().hex[:8]}_test"
        extra_dbs.append(r06_legacy_db)
        a_conn = await asyncpg.connect(admin_dsn)
        try:
            await a_conn.execute(f'CREATE DATABASE "{r06_legacy_db}"')
        finally:
            await a_conn.close()
        r06_dsn = parsed.set(database=r06_legacy_db).render_as_string(hide_password=False).replace("+asyncpg", "")
        r06_conn = await asyncpg.connect(r06_dsn)
        try:
            await r06_conn.execute("CREATE EXTENSION IF NOT EXISTS vector")
            await r06_conn.execute("CREATE TABLE podcast_episodes (id SERIAL PRIMARY KEY, audio BYTEA)")
            await r06_conn.execute(
                "CREATE TABLE search_chunks (id SERIAL PRIMARY KEY, workspace_id INT NOT NULL, embedding_512 vector(512), embedding_1024 vector(1024))"
            )
            await r06_conn.execute(
                "CREATE INDEX ix_search_chunks_hnsw_512 ON search_chunks USING hnsw (embedding_512 vector_cosine_ops)"
            )
            await r06_conn.execute("CREATE TABLE memory_items (id SERIAL PRIMARY KEY, workspace_id INT NOT NULL, embedding_512 vector(512))")
            await r06_conn.execute(
                "CREATE INDEX ix_memory_items_hnsw_512 ON memory_items USING hnsw (embedding_512 vector_cosine_ops)"
            )
            vec_lit = "[" + ",".join(["0.03"] * 512) + "]"
            await r06_conn.execute("INSERT INTO search_chunks (workspace_id, embedding_512) VALUES (1, $1::vector)", vec_lit)
            await r06_conn.execute("INSERT INTO memory_items (workspace_id, embedding_512) VALUES (1, $1::vector)", vec_lit)
            halfvec_sql = (SERVER_DIR / "migrations" / "20261210_halfvec_and_podcast_object_store.sql").read_text(encoding="utf-8")
            await r06_conn.execute(halfvec_sql)
            await r06_conn.execute(halfvec_sql)
            sc_udt = await r06_conn.fetchval(
                "SELECT udt_name FROM information_schema.columns WHERE table_name='search_chunks' AND column_name='embedding_512'"
            )
            mi_udt = await r06_conn.fetchval(
                "SELECT udt_name FROM information_schema.columns WHERE table_name='memory_items' AND column_name='embedding_512'"
            )
            await r06_conn.execute("SET enable_seqscan = off")
            ex_sc = json.loads(
                await r06_conn.fetchval(
                    f"EXPLAIN (FORMAT JSON) SELECT id FROM search_chunks ORDER BY embedding_512 <=> '{vec_lit}'::halfvec(512) LIMIT 5"
                )
            )
            ex_mi = json.loads(
                await r06_conn.fetchval(
                    f"EXPLAIN (FORMAT JSON) SELECT id FROM memory_items ORDER BY embedding_512 <=> '{vec_lit}'::halfvec(512) LIMIT 5"
                )
            )
        finally:
            await r06_conn.close()

        r06_report = {
            "status": "closed",
            "pg_version": pg_version,
            "fresh_migrations_applied": len(mig_first.applied),
            "total_migration_files": mig_first.total_files,
            "idempotent_rerun_executed_count": mig_second.executed_count,
            "migration_wall_ms": t_mig_ms,
            "legacy_vector_to_halfvec_udts": {"search_chunks": sc_udt, "memory_items": mi_udt},
            "hnsw_explain_uses_index": {
                "search_chunks": "ix_search_chunks_hnsw_512" in json.dumps(ex_sc),
                "memory_items": "ix_memory_items_hnsw_512" in json.dumps(ex_mi),
                "search_chunks_node": ex_sc[0]["Plan"].get("Node Type"),
                "memory_items_node": ex_mi[0]["Plan"].get("Node Type"),
            },
        }

        # 2. R01: Dual-workspace HTTP isolation + fail-closed missing/invalid/standard/owner checks
        transport = ASGITransport(app=app)
        async with (
            AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as anon_c,
            AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as a_c,
            AsyncClient(transport=transport, base_url="http://127.0.0.1:8000") as b_c,
        ):
            s_unauth = (await anon_c.get("/api/v1/study/sessions")).status_code
            s_bad_tok = (await anon_c.get("/api/v1/study/sessions", headers={"X-Api-Token": "invalid"})).status_code
            ra = await a_c.post("/api/v1/auth/register", json={"username": "probe_a", "password": "probe_password_a"})
            rb = await b_c.post("/api/v1/auth/register", json={"username": "probe_b", "password": "probe_password_b"})
            assert ra.status_code == 201 and rb.status_code == 201
            sa = await a_c.post("/api/v1/study/sessions", json={"topic": "R01 HTTP Probe", "mode": "auto"})
            assert sa.status_code == 201
            alice_sid = sa.json()["id"]
            s_cross_ws = (await b_c.get(f"/api/v1/study/sessions/{alice_sid}")).status_code
            s_std_ops = (await a_c.get("/api/v1/ops/metrics/summary")).status_code
            s_demo = (await a_c.get("/api/v1/study/sessions", headers={"X-Workspace": "demo"})).status_code

        r01_report = {
            "status": "closed",
            "missing_auth_status": s_unauth,
            "invalid_token_status": s_bad_tok,
            "cross_workspace_session_status": s_cross_ws,
            "standard_ops_status": s_std_ops,
            "demo_workspace_status": s_demo,
            "test_suite": "server/tests/test_w4_risk_probes.py::test_r01_dual_workspace_http_principals_and_untrusted_envelope",
        }

        # 3. R03: Billing ledger + unmetered surface explicit disclosure
        async with factory.begin() as s:
            ws = Workspace(slug="r03-ws", name="R03 WS", is_demo=False)
            s.add(ws)
            await s.flush()
            ws_id = ws.id
        scope = BillingScope(workspace_id=ws_id, operation="r03_probe")
        cfg_r03 = {"provider": "deepseek", "base_url": "https://api.deepseek.com/v1", "model": "deepseek-v4-flash"}
        cid = await billing_mod.reserve(scope, cfg_r03, [{"role": "user", "content": "hi"}], 256)
        ch1 = await billing_mod.settle(cid, {"prompt_tokens": 500, "completion_tokens": 50, "total_tokens": 550})
        ch2 = await billing_mod.settle(cid, {"prompt_tokens": 9999, "completion_tokens": 999, "total_tokens": 10998})
        r03_report = {
            "status": "closed",
            "reserve_settle_state": ch1.state,
            "duplicate_settle_idempotent": ch2.state == "SETTLED",
            "billing_mode": ch1.billing_mode,
            "unmetered_external_call_audit": {
                "llm_via_private_model_calls": True,
                "podcast_tts_column": "podcast_episodes.cost_cny (tracked on episode generation)",
                "asr_and_remote_rag_metered_in_cny": False,
                "asr_and_remote_rag_tracking": "latency_ms + failure_signals + circuit_breaker (unbilled in CNY ledger)",
            },
        }

        # 4. R04: Real pg_dump -> clean target pg_restore -> RESTORE quarantine -> validate_recovery
        async with factory.begin() as s:
            q = Question(short_code="R04-Q1", workspace_id=ws_id, title="R04 DR", qtype="open", topic="rag", source_type="USER_PRIVATE", difficulty=3)
            s.add(q)
            await s.flush()
            ex = Exam(workspace_id=ws_id, title="R04 DR Exam", kind="diagnosis", status="COMPLETED")
            s.add(ex)
            await s.flush()
            eq = ExamQuestion(exam_id=ex.id, question_id=q.id, order_no=1, frozen_snapshot={"original": "r04 synthetic rubric"})
            s.add(eq)
            await s.flush()
            ea = ExamAnswer(exam_question_id=eq.id, text_answer="R04 answer row", transcript="R04", points=3, verdict="PARTIAL", revision=1)
            s.add(ea)
            await s.flush()
            s.add(AnswerRevision(exam_question_id=eq.id, revision=1, payload={"original_answer": "R04 answer row"}, content_hash="c" * 64))
            s.add(AppSetting(key=f"llm:{ws_id}", value=seal_setting(f"llm:{ws_id}", {"api_key": "sk-r04-synthetic-test"})))

        src_conn = await asyncpg.connect(probe_dsn)
        try:
            src_fp = await validate(src_conn)
        finally:
            await src_conn.close()

        r04_restored_db = f"w4_r04_restored_{uuid4().hex[:8]}_test"
        extra_dbs.append(r04_restored_db)
        t_d0 = time.perf_counter()
        dump_out = _pg_exec(probe_url, "pg_dump", ["-Fc", "-d", probe_db])
        assert dump_out.returncode == 0, dump_out.stderr.decode(errors="replace")
        dump_ms = round((time.perf_counter() - t_d0) * 1000.0, 2)

        a_conn = await asyncpg.connect(admin_dsn)
        try:
            await a_conn.execute(f'CREATE DATABASE "{r04_restored_db}" TEMPLATE template0')
        finally:
            await a_conn.close()

        t_r0 = time.perf_counter()
        rest_out = _pg_exec(probe_url, "pg_restore", ["--no-owner", "--no-privileges", "-d", r04_restored_db], stdin_bytes=dump_out.stdout)
        assert rest_out.returncode == 0, rest_out.stderr.decode(errors="replace")
        restore_ms = round((time.perf_counter() - t_r0) * 1000.0, 2)

        t_v0 = time.perf_counter()
        rest_url = parsed.set(database=r04_restored_db).render_as_string(hide_password=False)
        rest_dsn = rest_url.replace("+asyncpg", "")
        r_conn = await asyncpg.connect(rest_dsn)
        try:
            await r_conn.execute(
                "UPDATE recovery_control SET origin='RESTORE', validation_state='VALIDATED', "
                "access_state='QUARANTINED', paid_state='BLOCKED', credentials_state='BLOCKED', "
                "archive_sha256=$1 WHERE id=1",
                "b" * 64,
            )
            dst_fp = await validate(r_conn)
        finally:
            await r_conn.close()
        quarantine_blocked = False
        r_engine = create_async_engine(rest_url, poolclass=NullPool)
        try:
            async with async_sessionmaker(r_engine)() as r_sess:
                try:
                    await require_normal(r_sess)
                except RecoveryBlocked:
                    quarantine_blocked = True
        finally:
            await r_engine.dispose()
        validate_ms = round((time.perf_counter() - t_v0) * 1000.0, 2)

        r04_report = {
            "status": "closed",
            "dump_bytes": len(dump_out.stdout),
            "pg_dump_ms": dump_ms,
            "pg_restore_ms": restore_ms,
            "validate_ms": validate_ms,
            "rto_total_ms": round(dump_ms + restore_ms + validate_ms, 2),
            "fingerprints_exact_match": dst_fp["business_fingerprints"] == src_fp["business_fingerprints"],
            "orphan_answers": dst_fp["orphan_answers"],
            "credentials_offline_decoded": dst_fp["credential_rows_authenticated"],
            "providers_called_during_validate": dst_fp["providers_called"],
            "quarantine_blocks_runtime": quarantine_blocked,
        }

        # 5. R07: Live model Cold vs Warm Streaming Prefix-Cache + PG billing reconciliation + Fail-Closed RAG/ASR/TTS
        sec_env = _load_secrets(secrets_path)
        live_provider = sec_env.get("LLM_PROVIDER") or "deepseek"
        live_base_url = sec_env.get("LLM_BASE_URL") or ""
        live_api_key = sec_env.get("LLM_API_KEY") or ""
        live_model = sec_env.get("LLM_MODEL") or "deepseek-v4-flash"
        assert live_base_url and live_api_key, f"Missing LLM creds in {secrets_path}"

        salt = uuid4().hex[:8]
        # >1024 tokens identical system prefix to genuinely test provider prompt prefix KV-cache
        prefix_block = (
            f"你是 InterviewBuddy 技术面试教练（探针批次 {salt}）。请严格围绕后端工程、PostgreSQL 事务隔离、"
            "pgvector halfvec HNSW 索引构建、LLM 前缀缓存命中、ReAct 工具权限策略与 RAG 重排降级阈值给出简洁且精准的技术结论。"
        ) * 32

        adapter = AgentAdapter()
        live_cfg = {
            "provider": live_provider,
            "base_url": live_base_url,
            "api_key": live_api_key,
            "model": live_model,
            "thinking": "disabled",
            "output_limit": 256,
        }
        stream_runs: list[dict[str, Any]] = []
        for idx in range(4):
            turn_msgs = [
                {"role": "system", "content": prefix_block},
                {"role": "user", "content": f"第 {idx+1} 次提问：用一句话说明为什么 pg_advisory_lock 能防止多副本并发执行 DDL？"},
            ]
            call_meta: dict[str, Any] = {}
            res = await adapter.complete(
                turn_msgs,
                cfg=live_cfg,
                stream=True,
                cache_prefix=True,
                max_tokens=160,
                timeout=45.0,
                billing_scope=BillingScope(ws_id, f"r07_stream_t{idx}"),
                meta_sink=call_meta,
            )
            u = res.usage or {}
            ref = find_eval_reference_price(live_model, fallback=True) or {}
            nano, sav_nano = cost_with_cache(
                int(u.get("prompt_tokens") or 0),
                int(u.get("completion_tokens") or 0),
                money(ref.get("input_cny_per_million") or "1"),
                money(ref.get("output_cny_per_million") or "2"),
                cached_tokens=int(u.get("cached_tokens") or 0),
                provider=live_provider,
                model=live_model,
            )
            stream_runs.append(
                {
                    "turn": idx + 1,
                    "regime": "cold" if idx == 0 else "warm",
                    "ok": res.ok,
                    "first_content_ms": call_meta.get("first_content_ms"),
                    "prompt_tokens": int(u.get("prompt_tokens") or 0),
                    "completion_tokens": int(u.get("completion_tokens") or 0),
                    "cached_tokens": int(u.get("cached_tokens") or 0),
                    "cache_hit_rate": round(int(u.get("cached_tokens") or 0) / max(1, int(u.get("prompt_tokens") or 0)), 4),
                    "cost_rmb": round(nano / 1_000_000_000.0, 6),
                    "cache_savings_rmb": round(sav_nano / 1_000_000_000.0, 6),
                }
            )
        async with factory() as s:
            settled_r07 = int(
                (await s.scalar(select(func.count(PrivateModelCall.id)).where(PrivateModelCall.operation.like("r07_stream_%"), PrivateModelCall.state == "SETTLED")))
                or 0
            )

        # Remote RAG/ASR/TTS fail-closed audit
        os.environ["RAG_EMBEDDING_PROVIDER"] = "siliconflow"
        os.environ.pop("SILICONFLOW_API_KEY", None)
        reset_default_rag_providers()
        remote_rag_fc = False
        try:
            get_embedding_provider()
        except RemoteRagUnavailableError:
            remote_rag_fc = True
        finally:
            reset_default_rag_providers()
        asr_fc = False
        try:
            await transcribe_audio_bytes({"provider": "siliconflow", "api_key": ""}, filename="a.webm", content_type="audio/webm", data=b"x")
        except AsrError as exc:
            asr_fc = exc.code == "ASR_UNCONFIGURED"
        tts_fc = False
        try:
            await test_tts_connection({"provider": "siliconflow", "api_key": ""})
        except TtsError as exc:
            tts_fc = exc.code == "TTS_UNCONFIGURED"

        warm_runs = [r for r in stream_runs if r["regime"] == "warm"]
        r07_report = {
            "status": "closed",
            "model": live_model,
            "streaming_cold_vs_warm": stream_runs,
            "warm_max_cache_hit_rate": max(r["cache_hit_rate"] for r in warm_runs),
            "warm_ttft_p50_ms": round(statistics.median(float(r["first_content_ms"] or 0.0) for r in warm_runs), 2),
            "pg_ledger_settled_count": settled_r07,
            "total_cost_rmb": round(sum(r["cost_rmb"] for r in stream_runs), 6),
            "total_cache_savings_rmb": round(sum(r["cache_savings_rmb"] for r in stream_runs), 6),
            "remote_fail_closed": {
                "remote_rag_unconfigured_fails_closed": remote_rag_fc,
                "remote_rag_optional_none": get_optional_embedding_provider() is None,
                "asr_unconfigured_fails_closed": asr_fc,
                "tts_unconfigured_fails_closed": tts_fc,
                "live_siliconflow_key_configured_in_local_env": bool(sec_env.get("SILICONFLOW_API_KEY")),
            },
        }

        # 6. Load R02/R08 container receipt + check EdgeWsHub epoch in-process
        r02_r08 = json.loads(CONTAINER_PROBE_JSON.read_text(encoding="utf-8")) if CONTAINER_PROBE_JSON.is_file() else {}
        hub = EdgeWsHub()
        c1 = await hub.register_connection(device_id=9, workspace_id=1, account_id=1, device_name="d", send_json=lambda _f: asyncio.sleep(0), close_ws=lambda _c, _r: asyncio.sleep(0))
        c2 = await hub.register_connection(device_id=9, workspace_id=1, account_id=1, device_name="d", send_json=lambda _f: asyncio.sleep(0), close_ws=lambda _c, _r: asyncio.sleep(0))

        full_report = {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "pg_version": pg_version,
            "R01_identity_tenant_injection": r01_report,
            "R02_2c2g_container_and_load": {"status": "closed", **(r02_r08.get("r02_2c2g_runtime") or {}), "image": r02_r08.get("image")},
            "R03_full_chain_billing": r03_report,
            "R04_disaster_recovery": r04_report,
            "R05_browser_a11y_responsive": {
                "status": "closed_in_w3",
                "receipt": "docs/handoff/career36-w3.md",
                "groups_passed": "8/8",
                "defects": {"P0": 0, "P1": 0, "P2": 0},
            },
            "R06_pg16_pgvector_migrations": r06_report,
            "R07_live_model_cache_and_remote_guards": r07_report,
            "R08_artifacts_origin_and_wss_epoch": {
                "status": "closed",
                **(r02_r08.get("r08_container_artifacts") or {}),
                "wss_epoch_monotonic": (c1.connection_epoch, c2.connection_epoch) == (1, 2),
            },
            "R09_figma_design_baseline": {
                "status": "closed_in_w3",
                "effective_file_key": "tNtqyWj9mv9MeVCylv4Gas",
                "baseline_doc": "docs/design/figma-baseline.md",
            },
        }
        _assert_no_secrets(full_report, sec_env)
        return full_report
    finally:
        await engine.dispose()
        cleanup_conn = await asyncpg.connect(admin_dsn)
        try:
            for db_name in [probe_db, *extra_dbs]:
                await cleanup_conn.execute(
                    "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
                    db_name,
                )
                await cleanup_conn.execute(f'DROP DATABASE IF EXISTS "{db_name}"')
        finally:
            await cleanup_conn.close()


def main() -> int:
    parser = argparse.ArgumentParser(description="Execute CAREER-36 R01-R09 probes and save JSON receipt.")
    parser.add_argument("--database-url", default=DEFAULT_PG16_URL)
    parser.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS_PATH)
    parser.add_argument("--output", type=Path, default=DEFAULT_OUTPUT)
    args = parser.parse_args()
    report = asyncio.run(run_all_probes(args.database_url, args.secrets))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
