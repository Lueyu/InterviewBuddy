"""Wave 4 D5 benchmark harness: D1 36-case golden drift + isolated PG shadow review benchmark.

Outputs `docs/benchmarks/d5-shadow-judge-20261203.json`.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import sys
from datetime import datetime, timezone
from pathlib import Path
from unittest.mock import patch
from uuid import uuid4

import asyncpg
import httpx
from sqlalchemy.engine import make_url
from sqlalchemy.pool import NullPool

SERVER_DIR = Path(__file__).resolve().parents[1]
REPO_DIR = SERVER_DIR.parent
if str(SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(SERVER_DIR))

from acceptance import judge_meta_eval as d1  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.ai.eval.rubric_contract import compile_rubric  # noqa: E402
from app.ai.eval.shadow_metrics import summarize_shadow_deltas  # noqa: E402

async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_d5bench_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_conn = await asyncpg.connect(
        source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    )
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_name}"')
    finally:
        await admin_conn.close()
    temp_url = source.set(database=temp_name).render_as_string(hide_password=False)
    return temp_name, temp_url


async def _drop_temp_db(base_db_url: str, temp_name: str) -> None:
    source = make_url(base_db_url)
    admin_conn = await asyncpg.connect(
        source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    )
    try:
        await admin_conn.execute(
            "SELECT pg_terminate_backend(pid) FROM pg_stat_activity WHERE datname = $1 AND pid <> pg_backend_pid()",
            temp_name,
        )
        await admin_conn.execute(f'DROP DATABASE IF EXISTS "{temp_name}"')
    finally:
        await admin_conn.close()


async def _prepare_schema(db_url: str) -> None:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    from app.models import Base
    from app.platform.runtime.recovery_control import provision_known_installation

    if not os.path.basename(db_url.split("?")[0]).endswith("_test"):
        raise RuntimeError("Benchmark database URL must end with _test")
    conn = await asyncpg.connect(db_url.replace("+asyncpg", ""))
    engine = create_async_engine(db_url, poolclass=NullPool)
    try:
        async with engine.begin() as sa_conn:
            await sa_conn.run_sync(Base.metadata.create_all)
        for path in sorted((SERVER_DIR / "migrations").glob("*.sql")):
            await conn.execute(path.read_text(encoding="utf-8"))
        async with async_sessionmaker(engine).begin() as session:
            await provision_known_installation(session)
    finally:
        await conn.close()
        await engine.dispose()


async def _run_workspace_shadow_benchmark() -> dict:
    from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine

    explicit_url = os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL")
    base_url = explicit_url or get_settings().database_url
    created_temp: str | None = None
    if os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL"):
        db_url = os.environ["INTERVIEWBUDDY_TEST_DATABASE_URL"]
    else:
        created_temp, db_url = await _provision_temp_db(base_url)

    os.environ["INTERVIEWBUDDY_TEST_DATABASE_URL"] = db_url
    os.environ["DATABASE_URL"] = db_url
    get_settings.cache_clear()
    await _prepare_schema(db_url)

    from app.models import Evidence, Exam, ExamAnswer, ExamQuestion, Question, ScoringRun, Skill, SkillState, Workspace
    from app.platform.security import outbound as model_outbound
    from app.domains.assessment.grading.shadow_service import run_shadow_exam_review

    engine = create_async_engine(db_url, echo=False, poolclass=NullPool)
    try:
        pass

        factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
        async with factory() as session:
            ws = Workspace(name="D5 Bench Workspace", slug=f"bench-d5-{int(datetime.now().timestamp())}", target_role="AI Agent Engineer", target_level="L4")
            session.add(ws)
            await session.flush()

            skill = Skill(key="d5_bench_skill", name="Distributed State & Observability")
            session.add(skill)
            await session.flush()

            legacy_rubric = {
                "max_points": 10.0,
                "points": [
                    {
                        "title": "Outbox & Lease Ordering",
                        "detail": "Write outbox inside local TX and prefetch before lease renewal.",
                    }
                ],
            }
            q1 = Question(
                workspace_id=ws.id,
                short_code="BENCH-D5-1",
                title="Zero-Double-Pay Outbox Replay",
                qtype="open",
                topic="harness",
                skill_id=skill.id,
                difficulty=4,
                rubric=legacy_rubric,
                answer_html="Write outbox before RPC and replay uncommitted outbox before lease renewal.",
            )
            q2 = Question(
                workspace_id=ws.id,
                short_code="BENCH-D5-2",
                title="Context Overflow B8 Isolation",
                qtype="open",
                topic="ctx",
                skill_id=skill.id,
                difficulty=3,
                rubric=legacy_rubric,
                answer_html="Exclude LLM_CONTEXT_TOO_LONG from schema_rejected B8 cache poisoning.",
            )
            session.add_all([q1, q2])
            await session.flush()

            v2_rubric_1 = compile_rubric(legacy_rubric, question_id=q1.id, title=q1.title, skill_ids=[skill.id], reference_answer=q1.answer_html)
            v2_rubric_2 = compile_rubric(legacy_rubric, question_id=q2.id, title=q2.title, skill_ids=[skill.id], reference_answer=q2.answer_html)

            exam = Exam(
                workspace_id=ws.id,
                title="D5 Benchmark Config-Changed Exam",
                kind=Exam.KIND_DIAGNOSIS,
                status=Exam.STATUS_COMPLETED,
                score=65.0,
                total_points=20.0,
                gained_points=13.0,
                summary={"official_marker": "bench-locked"},
            )
            skill_state = SkillState(workspace_id=ws.id, skill_id=skill.id, estimated_level=3.1, confidence=0.75, evidence_coverage=2, status="MEETS_TARGET")
            evidence = Evidence(short_code=f"EV-BD5-{ws.id}", workspace_id=ws.id, skill_id=skill.id, kind="EXAM_ANSWER", title="Official Bench Evidence", grade="HIGH", support=0.5)
            session.add_all([exam, skill_state, evidence])
            await session.flush()

            run = ScoringRun(
                exam_id=exam.id,
                workspace_id=ws.id,
                generation=1,
                mode="OFFICIAL",
                status="SUCCEEDED",
                model_fingerprint="legacy-v1-fp",
                judge_version="judge-v0",
                input_hash="bench-d5-hash-1",
            )
            session.add(run)
            await session.flush()
            exam.active_scoring_run_id = run.id

            a1_text = "Persist outbox atomically inside the DB transaction and prefetch uncommitted outbox prior to lease renewal."
            a2_text = "Decode HTTP 413/400 bodies on context overflow so B8 schema cache is never poisoned."
            eq1 = ExamQuestion(
                exam_id=exam.id,
                question_id=q1.id,
                order_no=1,
                frozen_snapshot={"question_id": q1.id, "short_code": q1.short_code, "title": q1.title, "qtype": "open", "rubric": v2_rubric_1, "skill_name": skill.name, "skill_key": skill.key, "submitted_answer": {"text_answer": a1_text}},
            )
            eq2 = ExamQuestion(
                exam_id=exam.id,
                question_id=q2.id,
                order_no=2,
                frozen_snapshot={"question_id": q2.id, "short_code": q2.short_code, "title": q2.title, "qtype": "open", "rubric": v2_rubric_2, "skill_name": skill.name, "skill_key": skill.key, "submitted_answer": {"text_answer": a2_text}},
            )
            session.add_all([eq1, eq2])
            await session.flush()

            ans1 = ExamAnswer(exam_question_id=eq1.id, text_answer=a1_text, points=7.5, max_points=10.0, verdict="PARTIAL", judge_version="judge-v0")
            ans2 = ExamAnswer(exam_question_id=eq2.id, text_answer=a2_text, points=5.5, max_points=10.0, verdict="PARTIAL", judge_version="judge-v0")
            session.add_all([ans1, ans2])
            await session.commit()

            call_no = 0

            def mock_judge(request: httpx.Request) -> httpx.Response:
                nonlocal call_no
                call_no += 1
                req_json = json.loads(request.content)
                prompt_payload = json.loads(req_json["messages"][-1]["content"])
                crit = prompt_payload["rubric"]["criteria"][0]
                cid = crit["criterion_id"]
                score_val = 4 if call_no == 1 else 3
                body = {
                    "question_id": prompt_payload["question_id"],
                    "answer_revision_id": prompt_payload["answer_revision_id"],
                    "rubric_version": prompt_payload["rubric_version"],
                    "judge_version": prompt_payload["judge_version"],
                    "criterion_scores": [
                        {
                            "criterion_id": cid,
                            "score": score_val,
                            "max_score": 4,
                            "answer_quotes": [prompt_payload["answer"]],
                            "satisfied_anchors": [f"{cid}:{score_val}"],
                            "missing_points": [] if score_val == 4 else ["Missing fallback timer details"],
                            "reasoning_summary": f"Shadow score {cid}={score_val}",
                            "why_not_higher": "Top anchor criteria.",
                        }
                    ],
                    "critical_errors": [],
                    "strengths": ["Accurate"],
                    "improvements": [],
                }
                return httpx.Response(
                    200,
                    json={
                        "id": f"bench-d5-{call_no}",
                        "model": "deepseek-reasoner",
                        "choices": [{"index": 0, "message": {"role": "assistant", "content": json.dumps(body, ensure_ascii=False)}}],
                        "usage": {"prompt_tokens": 110, "completion_tokens": 70, "total_tokens": 180},
                    },
                )

            async def fake_cfg(*_args, **_kwargs):
                return ({"provider": "deepseek", "model": "deepseek-reasoner", "api_key": "sk-bench", "base_url": "https://api.deepseek.com/v1", "enabled": True, "consent": True}, "deepseek-reasoner", "deepseek")

            with (
                patch.object(model_outbound, "PinnedModelTransport", lambda endpoint, policy: httpx.MockTransport(mock_judge)),
                patch("app.domains.project.runtime_cfg.runtime_config", fake_cfg),
                patch("socket.getaddrinfo", return_value=[(2, 1, 6, "", ("93.184.216.34", 443))]),
            ):
                review = await run_shadow_exam_review(
                    session,
                    ws,
                    exam.id,
                    route="study_strong",
                    language="zh-CN",
                    use_cache=False,
                )
                await session.commit()

            await session.refresh(exam)
            await session.refresh(ans1)
            await session.refresh(skill_state)
            await session.refresh(evidence)
            immutable_ok = (
                exam.score == 65.0
                and exam.status == Exam.STATUS_COMPLETED
                and ans1.points == 7.5
                and skill_state.estimated_level == 3.1
                and evidence.support == 0.5
            )
            assert immutable_ok, "Official records mutated during shadow review!"

        return {
            "exam_id": review["exam_id"],
            "mode": review["mode"],
            "config_changed_detected": review["config_changed_detected"],
            "official_immutable_verified": immutable_ok,
            "metrics": review["metrics"],
            "questions": [
                {
                    "order_no": q["order_no"],
                    "official_points": q["official_points"],
                    "shadow_points": q["shadow_points"],
                    "delta_points": q["delta_points"],
                    "official_verdict": q["official_verdict"],
                    "shadow_verdict": q["shadow_verdict"],
                }
                for q in review["questions"]
            ],
        }
    finally:
        await engine.dispose()
        if created_temp is not None:
            await _drop_temp_db(base_url, created_temp)


def main() -> int:
    parser = argparse.ArgumentParser(description="Wave 4 D5 Shadow Judge benchmark")
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_DIR / "docs" / "benchmarks" / "d5-shadow-judge-20261203.json",
    )
    args = parser.parse_args()
    golden = d1.load_golden_set()
    cases = golden["cases"]
    baseline_id = f"{golden['dataset_id']}:{golden['_sha256'][:12]}"

    canonical_rows = []
    lenient_drift_rows = []
    for c in cases:
        gt = c["human_ground_truth"]
        raw_oracle = d1.build_canonical_judgement(c)
        val_oracle = d1.validate_judgement(
            raw_oracle,
            rubric=c["rubric"],
            text=c["answer_text"],
            question_id=c["question_id"],
            answer_revision_id=c["answer_revision_id"],
            calibration_baseline=baseline_id,
        )
        canonical_rows.append({
            "question_id": c["question_id"],
            "max_points": 100.0,
            "official_points": float(gt["overall_score"]),
            "shadow_points": float(val_oracle["overall_score"]),
            "official_verdict": gt["verdict"],
            "shadow_verdict": val_oracle["verdict"],
        })

        lenient_scores = {k: min(4, int(v) + 1) for k, v in gt["criterion_scores"].items()}
        raw_lenient = d1.build_canonical_judgement(c, criterion_scores=lenient_scores, critical_errors=[])
        val_lenient = d1.validate_judgement(
            raw_lenient,
            rubric=c["rubric"],
            text=c["answer_text"],
            question_id=c["question_id"],
            answer_revision_id=c["answer_revision_id"],
            calibration_baseline=baseline_id,
        )
        lenient_drift_rows.append({
            "question_id": c["question_id"],
            "max_points": 100.0,
            "official_points": float(gt["overall_score"]),
            "shadow_points": float(val_lenient["overall_score"]),
            "official_verdict": gt["verdict"],
            "shadow_verdict": val_lenient["verdict"],
        })

    workspace_bench = asyncio.run(_run_workspace_shadow_benchmark())

    report = {
        "benchmark": "wave4_d5_shadow_judge",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "golden_dataset_id": golden["dataset_id"],
        "golden_sha256": golden["_sha256"],
        "golden_case_count": len(cases),
        "canonical_baseline": summarize_shadow_deltas(canonical_rows),
        "lenient_plus1_drift_simulation": summarize_shadow_deltas(lenient_drift_rows),
        "workspace_config_changed_shadow_run": workspace_bench,
    }
    out_path = args.output
    out_path.parent.mkdir(parents=True, exist_ok=True)
    out_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
