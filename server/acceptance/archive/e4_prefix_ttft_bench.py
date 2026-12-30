"""Paired A/B benchmark for Wave 4 C3 + E4 (Prefix Caching, Parallel Gather & RAG Hot-Path).

Runs against an ephemeral isolated PostgreSQL ``*_test`` database with deterministic local
``MockTransport`` responders (zero external API charges) and writes a structured receipt JSON
suitable for ``docs/benchmarks/``.

Usage from ``server/``:
    python -m acceptance.e4_prefix_ttft_bench --repeats 5 --output ../docs/benchmarks/e4-ttft-prefix-cache-20261203.json
"""
from __future__ import annotations

import argparse
import asyncio
from datetime import datetime, timezone
import hashlib
import json
import os
from pathlib import Path
import statistics
import sys
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import asyncpg
import httpx
from fastapi import BackgroundTasks
from sqlalchemy import delete
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

SERVER_ROOT = Path(__file__).resolve().parents[1]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.config import get_settings  # noqa: E402


class _SettingsProxy:
    def __init__(self, base: Any, **overrides: Any):
        self._base = base
        self._overrides = overrides

    def __getattr__(self, name: str) -> Any:
        if name in self._overrides:
            return self._overrides[name]
        return getattr(self._base, name)


def _stats(values: list[float]) -> dict[str, Any]:
    ordered = sorted(values)
    n = len(ordered)
    p50 = round(statistics.median(ordered), 2) if n else None
    p95_idx = min(n - 1, max(0, int((0.95 * n) - 1 + 0.9999))) if n else 0
    p95 = round(ordered[p95_idx], 2) if n else None
    mean = round(statistics.fmean(ordered), 2) if n else None
    return {
        "n": n,
        "min": round(ordered[0], 2) if n else None,
        "p50": p50,
        "mean": mean,
        "p95": p95,
        "max": round(ordered[-1], 2) if n else None,
    }


async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_e4bench_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_conn = await asyncpg.connect(source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", ""))
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_name}"')
    finally:
        await admin_conn.close()
    temp_url = source.set(database=temp_name).render_as_string(hide_password=False)
    return temp_name, temp_url


async def _drop_temp_db(base_db_url: str, temp_name: str) -> None:
    source = make_url(base_db_url)
    admin_conn = await asyncpg.connect(source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", ""))
    try:
        await admin_conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            temp_name,
        )
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_name}"')
    finally:
        await admin_conn.close()


async def _prepare_schema(db_url: str) -> None:
    from app.models import Base
    from app.platform.runtime.recovery_control import provision_known_installation

    if not urlparse(db_url).path.endswith("_test"):
        raise RuntimeError("Benchmark database URL must end with _test")
    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as sa_conn:
            await sa_conn.run_sync(Base.metadata.create_all)
        for path in sorted((SERVER_ROOT / "migrations").glob("*.sql")):
            await conn.execute(path.read_text(encoding="utf-8"))
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
    finally:
        await conn.close()
        await engine.dispose()


async def _bench_hybrid_rag_hot_path(factory: async_sessionmaker, workspace_id: int, repeats: int) -> dict[str, Any]:
    from app.models import ImportSession, Question, StudyNote, StudyNoteVersion, StudySession
    from app.ai import rag as hybrid_rag

    async with factory() as db:
        questions = [
            Question(
                short_code=f"E4BM-{i:03d}-{uuid4().hex[:6]}",
                workspace_id=workspace_id,
                title=f"Hybrid RAG Question #{i}: PGvector IVFFlat vs HNSW recall tradeoff",
                qtype="open",
                topic="rag",
            )
            for i in range(24)
        ]
        imports = [
            ImportSession(
                short_code=f"E4BI-{i:02d}-{uuid4().hex[:6]}",
                workspace_id=workspace_id,
                meta={"interview_sets": [{"id": f"set-{i}", "title": f"Set {i}", "questions": [{"title": f"ImpQ {i}.{j}"} for j in range(4)]}]},
            )
            for i in range(3)
        ]
        note_sessions = [
            StudySession(
                workspace_id=workspace_id,
                title=f"E4 Benchmark Notes Session #{idx}",
                status="active",
                context={"topic": "rag"},
            )
            for idx in range(4)
        ]
        db.add_all([*questions, *imports, *note_sessions])
        await db.flush()
        for idx, note_sess in enumerate(note_sessions):
            note = StudyNote(workspace_id=workspace_id, origin_session_id=note_sess.id, title=f"Study Note #{idx}")
            db.add(note)
            await db.flush()
            ver = StudyNoteVersion(
                note_id=note.id,
                title=f"Study Note #{idx}",
                body=f"Detailed architectural notes on pgvector indexing and lexical BM25 #{idx}.",
                author="assistant",
                sources=[],
                session_ids=[note_sess.id],
                coverage=[],
            )
            db.add(ver)
            await db.flush()
            note.current_version_id = ver.id
        await db.commit()

    cold_ms: list[float] = []
    warm_ms: list[float] = []
    async with factory() as db:
        hybrid_rag._SYNC_FINGERPRINT_CACHE.clear()
        await hybrid_rag.sync_workspace_library_chunks(db, workspace_id)
        await db.commit()

    for pair_idx in range(repeats):
        order = ("baseline", "candidate") if pair_idx % 2 == 0 else ("candidate", "baseline")
        for side in order:
            async with factory() as db:
                if side == "baseline":
                    hybrid_rag._SYNC_FINGERPRINT_CACHE.clear()
                started = time.perf_counter()
                res = await hybrid_rag.sync_workspace_library_chunks(db, workspace_id)
                elapsed = (time.perf_counter() - started) * 1000
                await db.commit()
                if side == "baseline":
                    assert res.get("fast_path") is None
                    cold_ms.append(elapsed)
                else:
                    assert res.get("fast_path") is True
                    warm_ms.append(elapsed)

    async with factory() as db:
        q0 = await db.get(Question, questions[0].id)
        assert q0 is not None
        q0.title = q0.title + " (Updated)"
        await db.commit()
    async with factory() as db:
        mutated_res = await hybrid_rag.sync_workspace_library_chunks(db, workspace_id)
        await db.commit()

    baseline_med = statistics.median(cold_ms)
    candidate_med = statistics.median(warm_ms)
    return {
        "corpus_size": {"questions": 24, "import_sessions": 3, "study_notes": 4},
        "repeats": repeats,
        "baseline_uncached_ms": _stats(cold_ms),
        "candidate_fast_path_ms": _stats(warm_ms),
        "p50_speedup": round(baseline_med / max(candidate_med, 0.01), 2),
        "mutation_invalidated": bool(mutated_res.get("fast_path") is None and mutated_res.get("synced", 0) >= 1),
    }


async def _bench_parallel_gather(factory: async_sessionmaker, workspace_id: int, repeats: int) -> dict[str, Any]:
    from app.models import JdSource, Project, StudySession
    from app.domains.study import chat as chat_worker
    from app.domains.study import project_evidence as study_project_evidence
    from app.ai.memory import long_term as memory_context

    async with factory() as db:
        proj = Project(
            workspace_id=workspace_id,
            name="E4 Bench Project",
            repo_url="https://example.invalid/e4-bench.git",
            owner="bench",
            repo="e4-bench",
        )
        jd = JdSource(workspace_id=workspace_id, title="Senior LLM Infra JD", raw_text="FastAPI, pgvector, OTel")
        sess = StudySession(
            workspace_id=workspace_id,
            title="E4 Gather Bench",
            status="active",
            context={"topic": "architecture", "skill_ids": [], "sources": []},
        )
        db.add_all([proj, jd, sess])
        await db.commit()
        proj_id, jd_id = proj.id, jd.id

    orig_collect = study_project_evidence.collect_project_evidence
    orig_memory = memory_context.build_memory_context

    async def delayed_collect(sub_session, ws_id, skill_ids, project_id, subject):
        await asyncio.sleep(0.18)
        return [{"kind": "project_code", "id": "p1", "label": "code", "text": "asyncpg outbox", "provenance": "project_code"}]

    async def delayed_memory(sub_session, ws_id, *, query, project_id=None, skill_ids=()):
        await asyncio.sleep(0.15)
        return [{"kind": "user_memory", "id": 1, "label": "mem", "text": "prefers architectural diagrams", "provenance": "memory"}]

    async def noop_save(stage: str, **kwargs: Any) -> None:
        return None

    study_project_evidence.collect_project_evidence = delayed_collect  # type: ignore[assignment]
    memory_context.build_memory_context = delayed_memory  # type: ignore[assignment]
    seq_ms: list[float] = []
    par_ms: list[float] = []
    try:
        for pair_idx in range(repeats):
            order = ("baseline", "candidate") if pair_idx % 2 == 0 else ("candidate", "baseline")
            for side in order:
                async with factory() as db:
                    if side == "baseline":
                        t0 = time.perf_counter()
                        await delayed_collect(db, workspace_id, [], proj_id, "architecture")
                        await delayed_memory(db, workspace_id, query="architecture", project_id=proj_id, skill_ids=[])
                        await db.get(JdSource, jd_id)
                        seq_ms.append((time.perf_counter() - t0) * 1000)
                    else:
                        turn = {
                            "question": "Explain project source code vs JD architecture",
                            "action": "jd",
                            "project_id": proj_id,
                            "row": sess,
                            "history": [],
                            "prior": None,
                            "sources": [],
                            "coach": {"trace": {"latency": {}}},
                        }
                        t0 = time.perf_counter()
                        await chat_worker._gather_sources(db, turn, 10.0, noop_save)
                        par_ms.append((time.perf_counter() - t0) * 1000)
                        assert turn["coach"]["trace"]["gather_mode"] == "parallel"
                        kinds = {s["kind"] for s in turn["sources"]}
                        assert {"project_code", "user_memory", "jd"}.issubset(kinds), kinds
    finally:
        study_project_evidence.collect_project_evidence = orig_collect  # type: ignore[assignment]
        memory_context.build_memory_context = orig_memory  # type: ignore[assignment]

    return {
        "repeats": repeats,
        "simulated_branch_io_ms": {"project_evidence": 180.0, "memory_context": 150.0, "jd_query": "live_pg"},
        "baseline_sequential_ms": _stats(seq_ms),
        "candidate_parallel_ms": _stats(par_ms),
        "p50_speedup": round(statistics.median(seq_ms) / max(statistics.median(par_ms), 0.01), 2),
    }


async def _bench_prefix_caching(factory: async_sessionmaker, workspace_id: int, turns_per_trial: int) -> dict[str, Any]:
    from app import db as app_db
    from app.api.v1 import study_chat as chat_api
    from app.models import StudyMessage, Workspace
    from app.domains.study import chat as chat_worker
    from app.ai.llm import adapter as llm_service
    from app.ai.llm import billing
    from app.platform.security import outbound as model_outbound

    orig_chat_factory = chat_worker.SessionLocal
    orig_billing_factory = billing.SessionLocal
    orig_db_factory = app_db.SessionLocal
    orig_chat_settings = chat_worker.get_settings
    orig_chat_cfg = chat_worker.get_llm_config
    orig_llm_settings = llm_service.get_settings
    orig_billing_settings = billing.get_settings
    orig_transport = model_outbound.PinnedModelTransport

    base_settings = get_settings()
    proxy = _SettingsProxy(
        base_settings,
        llm_provider="deepseek",
        llm_base_url="https://api.deepseek.com",
        llm_model="deepseek-chat",
        llm_api_key="sk-bench-synthetic",
        study_attempt_timeout_seconds=15,
        study_first_content_timeout_seconds=10,
        study_output_budget=1500,
        private_llm_prices=[
            {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "input_cny_per_million": "2", "output_cny_per_million": "8"}
        ],
        private_llm_daily_budget_cny="100",
        private_llm_billing_mode="metered",
    )

    async def _async_cfg() -> dict[str, str]:
        return {
            "provider": "deepseek",
            "base_url": "https://api.deepseek.com",
            "model": "deepseek-chat",
            "api_key": "sk-bench-synthetic",
            "source": "env",
        }

    captured_system_hashes: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        payload = json.loads(req.content)
        sys_text = next((m.get("content", "") for m in payload.get("messages", []) if m.get("role") == "system"), "")
        sys_hash = hashlib.sha256(sys_text.encode("utf-8")).hexdigest()
        captured_system_hashes.append(sys_hash)
        turn_no = len(captured_system_hashes)
        prompt_tokens = 2400 + (turn_no - 1) * 180
        cached_tokens = 2200 + (turn_no - 2) * 160 if turn_no >= 2 and sys_hash == captured_system_hashes[0] else 0
        sse = (
            f'data: {{"id":"bench-{turn_no}","model":"deepseek-chat","choices":[{{"index":0,"delta":{{"content":"Turn {turn_no} prefix-cached answer."}}}}]}}\n\n'
            f'data: {{"id":"bench-{turn_no}","model":"deepseek-chat","choices":[{{"index":0,"delta":{{}},"finish_reason":"stop"}}],'
            f'"usage":{{"prompt_tokens":{prompt_tokens},"completion_tokens":120,"total_tokens":{prompt_tokens + 120},"prompt_cache_hit_tokens":{cached_tokens}}}}}\n\n'
            "data: [DONE]\n\n"
        ).encode("utf-8")
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, content=sse)

    try:
        chat_worker.SessionLocal = factory  # type: ignore[assignment]
        billing.SessionLocal = factory  # type: ignore[assignment]
        app_db.SessionLocal = factory  # type: ignore[assignment]
        chat_worker.get_settings = lambda: proxy  # type: ignore[assignment]
        chat_worker.get_llm_config = _async_cfg  # type: ignore[assignment]
        llm_service.get_settings = lambda: proxy  # type: ignore[assignment]
        billing.get_settings = lambda: proxy  # type: ignore[assignment]
        model_outbound.PinnedModelTransport = lambda endpoint, policy: httpx.MockTransport(handler)  # type: ignore[assignment]

        async with factory() as db:
            ws = await db.get(Workspace, workspace_id)
            assert ws is not None
            sess = await chat_api.create(chat_api.StartSession(), db, ws)
        hit_rates: list[float] = []
        total_cached = 0
        total_savings = 0.0
        for idx in range(turns_per_trial):
            async with factory() as db:
                sent = await chat_api.send(
                    sess["id"],
                    chat_api.NewMessage(request_id=f"e4-pc-{idx}-{uuid4().hex[:6]}", content=f"Explain Prefix Cache step #{idx + 1} with KV reuse details."),
                    BackgroundTasks(),
                    db,
                    ws,
                )
            await chat_worker.generate_reply(sent["assistant_message_id"], 1)
            async with factory() as db:
                msg = await db.get(StudyMessage, sent["assistant_message_id"])
                assert msg is not None and msg.status == "completed"
                pc = (msg.coach or {}).get("trace", {}).get("prefix_cache") or {}
                if idx >= 1:
                    hit_rates.append(float(pc.get("cache_hit_rate") or 0.0))
                total_cached += int(pc.get("cached_tokens") or 0)
                total_savings += float(pc.get("cache_savings_cny") or 0.0)
    finally:
        chat_worker.SessionLocal = orig_chat_factory
        billing.SessionLocal = orig_billing_factory
        app_db.SessionLocal = orig_db_factory
        chat_worker.get_settings = orig_chat_settings
        chat_worker.get_llm_config = orig_chat_cfg
        llm_service.get_settings = orig_llm_settings
        billing.get_settings = orig_billing_settings
        model_outbound.PinnedModelTransport = orig_transport

    return {
        "turns": turns_per_trial,
        "unique_system_prompt_sha256_count": len(set(captured_system_hashes)),
        "system_prefix_byte_identical": len(set(captured_system_hashes)) == 1,
        "warm_turn_cache_hit_rate_mean": round(statistics.fmean(hit_rates), 4) if hit_rates else 0.0,
        "total_cached_tokens": total_cached,
        "total_cache_savings_cny": round(total_savings, 6),
        "baseline_without_prefix_cache": {"cached_tokens": 0, "cache_hit_rate": 0.0, "cache_savings_cny": 0.0},
    }


async def _bench_grading_cache(factory: async_sessionmaker, workspace_id: int, repeats: int) -> dict[str, Any]:
    from acceptance import judge_meta_eval as d1
    from app import db as app_db
    from app.models import AssessmentJudgeCache
    from app.ai.llm import adapter as llm_service
    from app.ai.llm import billing
    from app.platform.security import outbound as model_outbound
    from app.ai.llm.adapter import AgentAdapter
    from app.ai.eval.rubric_judge import judge_frozen_answer
    from app.ai.llm.billing import BillingScope

    golden = d1.load_golden_set()
    cases = golden["cases"][:5]
    case_by_qid = {c["question_id"]: c for c in cases}

    orig_billing_factory = billing.SessionLocal
    orig_db_factory = app_db.SessionLocal
    orig_llm_settings = llm_service.get_settings
    orig_billing_settings = billing.get_settings
    orig_transport = model_outbound.PinnedModelTransport

    proxy = _SettingsProxy(
        get_settings(),
        private_llm_prices=[
            {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "input_cny_per_million": "2", "output_cny_per_million": "8"}
        ],
        private_llm_daily_budget_cny="100",
        private_llm_billing_mode="metered",
    )
    cfg = {"provider": "deepseek", "base_url": "https://api.deepseek.com", "model": "deepseek-chat", "api_key": "sk-bench-synthetic", "output_limit": 1000}

    provider_calls = 0

    def judge_handler(req: httpx.Request) -> httpx.Response:
        nonlocal provider_calls
        provider_calls += 1
        payload = json.loads(req.content)
        user_obj = json.loads(payload["messages"][1]["content"])
        target_case = case_by_qid[user_obj["question_id"]]
        syn = d1.build_canonical_judgement({**target_case, "answer_revision_id": user_obj["answer_revision_id"]})
        return httpx.Response(
            200,
            json={
                "choices": [{"finish_reason": "stop", "message": {"content": json.dumps(syn, ensure_ascii=False)}}],
                "usage": {"prompt_tokens": 300, "completion_tokens": 120, "total_tokens": 420},
            },
        )

    try:
        billing.SessionLocal = factory  # type: ignore[assignment]
        app_db.SessionLocal = factory  # type: ignore[assignment]
        llm_service.get_settings = lambda: proxy  # type: ignore[assignment]
        billing.get_settings = lambda: proxy  # type: ignore[assignment]
        model_outbound.PinnedModelTransport = lambda endpoint, policy: httpx.MockTransport(judge_handler)  # type: ignore[assignment]

        async with factory() as db:
            await db.execute(delete(AssessmentJudgeCache))
            await db.commit()

        baseline_points: dict[int, float] = {}
        provider_calls = 0
        baseline_ms: list[float] = []
        for r in range(repeats):
            for c in cases:
                t0 = time.perf_counter()
                res = await judge_frozen_answer(
                    AgentAdapter(),
                    question_id=c["question_id"],
                    answer_revision_id=1000 + r,
                    title=c["title"],
                    skill_name=c["skill_name"],
                    rubric=c["rubric"],
                    text=c["answer_text"],
                    llm_config=cfg,
                    billing_scope=BillingScope(workspace_id, f"bench:un:{r}:{c['question_id']}"),
                    language="zh-CN",
                    use_cache=False,
                    cache_factory=factory,
                )
                baseline_ms.append((time.perf_counter() - t0) * 1000)
                baseline_points.setdefault(c["question_id"], float(res["points"]))
        baseline_calls = provider_calls

        provider_calls = 0
        candidate_ms: list[float] = []
        cache_hits = 0
        exact_score_matches = 0
        for r in range(repeats):
            for c in cases:
                t0 = time.perf_counter()
                res = await judge_frozen_answer(
                    AgentAdapter(),
                    question_id=c["question_id"],
                    answer_revision_id=2000 + r,
                    title=c["title"],
                    skill_name=c["skill_name"],
                    rubric=c["rubric"],
                    text=c["answer_text"],
                    llm_config=cfg,
                    billing_scope=BillingScope(workspace_id, f"bench:cached:{r}:{c['question_id']}"),
                    language="zh-CN",
                    use_cache=True,
                    cache_factory=factory,
                )
                candidate_ms.append((time.perf_counter() - t0) * 1000)
                if res["request_meta"].get("grading_cache_hit"):
                    cache_hits += 1
                if float(res["points"]) == baseline_points[c["question_id"]]:
                    exact_score_matches += 1
        candidate_calls = provider_calls
    finally:
        billing.SessionLocal = orig_billing_factory
        app_db.SessionLocal = orig_db_factory
        llm_service.get_settings = orig_llm_settings
        billing.get_settings = orig_billing_settings
        model_outbound.PinnedModelTransport = orig_transport

    total_evals = len(cases) * repeats
    return {
        "d1_sample_cases": len(cases),
        "repeats_per_case": repeats,
        "total_evaluations": total_evals,
        "baseline_provider_calls": baseline_calls,
        "candidate_provider_calls": candidate_calls,
        "cache_hits": cache_hits,
        "cache_hit_rate": round(cache_hits / max(total_evals, 1), 4),
        "zero_accuracy_drift_matches": f"{exact_score_matches}/{total_evals}",
        "baseline_latency_ms": _stats(baseline_ms),
        "candidate_latency_ms": _stats(candidate_ms),
    }


async def run_benchmark(repeats: int, output: Path | None) -> dict[str, Any]:
    base_url = os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL") or get_settings().database_url
    created_temp: str | None = None
    if os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL"):
        db_url = os.environ["INTERVIEWBUDDY_TEST_DATABASE_URL"]
    else:
        created_temp, db_url = await _provision_temp_db(base_url)

    os.environ["INTERVIEWBUDDY_TEST_DATABASE_URL"] = db_url
    os.environ["DATABASE_URL"] = db_url
    get_settings.cache_clear()
    await _prepare_schema(db_url)

    from app.models import Workspace

    engine = create_async_engine(db_url, pool_size=6, max_overflow=4)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    try:
        async with factory() as db:
            ws = Workspace(slug="bench-e4-" + uuid4().hex[:8], name="E4 Benchmark Workspace", is_demo=False)
            db.add(ws)
            await db.commit()
            ws_id = ws.id

        rag_res = await _bench_hybrid_rag_hot_path(factory, ws_id, repeats=max(repeats, 6))
        gather_res = await _bench_parallel_gather(factory, ws_id, repeats=repeats)
        prefix_res = await _bench_prefix_caching(factory, ws_id, turns_per_trial=6)
        grading_res = await _bench_grading_cache(factory, ws_id, repeats=repeats)

        report = {
            "benchmark": "wave4_c3_e4_prefix_cache_ttft",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "python_version": sys.version.split()[0],
            "synthetic_transport": True,
            "isolated_database": urlparse(db_url).path.lstrip("/"),
            "experiments": {
                "e4_hybrid_rag_hot_path": rag_res,
                "e4_parallel_gather_sources": gather_res,
                "c3_prefix_prompt_caching": prefix_res,
                "c3_deterministic_grading_cache": grading_res,
            },
        }
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        return report
    finally:
        await engine.dispose()
        if created_temp is not None:
            await _drop_temp_db(base_url, created_temp)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 4 C3 + E4 paired benchmark runner")
    parser.add_argument("--repeats", type=int, default=5)
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    report = asyncio.run(run_benchmark(args.repeats, args.output))
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
