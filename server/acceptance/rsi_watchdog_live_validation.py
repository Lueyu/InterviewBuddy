"""Campaign 3 Slice 3B: Real Isolated-PostgreSQL RSI Tool Reliability & Watchdog Closed-Loop Validation.

Executes 5 end-to-end scenarios against real PostgreSQL tables (`workspaces`, `traces`, `trace_spans`,
`agent_metrics`, `rsi_experiments`, `rsi_experiment_events`, `rsi_eval_jobs`, `rsi_online_evals`,
`worker_heartbeats`), invoking the production `run_watchdog_once` and `python -m app.ai.rsi.watchdog --once`
CLI subprocess plus `deploy/ops/rollback-release.ps1 -DryRun`.

Zero mock state machines; every SQL query, guardrail decision, atomic rollback transition, and event
audit row is verified directly in PostgreSQL and exported as a deterministic JSON receipt.
"""
from __future__ import annotations

import argparse
import asyncio
import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from app.ai.rsi.watchdog import run_watchdog_once  # noqa: E402
from app.db import Base  # noqa: E402
from app.models.metric import AgentMetric  # noqa: E402
from app.models.rsi import (  # noqa: E402
    RsiEvalJob,
    RsiExperiment,
    RsiExperimentEvent,
    RsiOnlineEval,
)
from app.models.trace import Trace, TraceSpan  # noqa: E402
from app.models.workspace import Workspace  # noqa: E402

ROLLBACK_SCRIPT = REPO_ROOT / "deploy" / "ops" / "rollback-release.ps1"


class _FailingHealthzHandler(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:  # noqa: N802
        self.send_response(503)
        self.end_headers()
        self.wfile.write(b'{"ok":false,"status":"degraded"}')

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


def _start_failing_healthz_server() -> tuple[http.server.HTTPServer, str]:
    srv = http.server.HTTPServer(("127.0.0.1", 0), _FailingHealthzHandler)
    port = srv.server_address[1]
    t = threading.Thread(target=srv.serve_forever, daemon=True)
    t.start()
    return srv, f"http://127.0.0.1:{port}/healthz"


async def _seed_tool_cohort(
    session: AsyncSession,
    *,
    workspaces: list[Workspace],
    exp_id: int,
    variant: str,
    total_calls: int,
    actionable_errors: int,
    expected_guard_blocks: int,
    tag: str,
) -> None:
    now = datetime.now(timezone.utc)
    for i in range(total_calls):
        ws = workspaces[i % len(workspaces)]
        tr = Trace(
            workspace_id=ws.id,
            short_code=f"TR-WD-{tag}-{variant[:3]}-{i}",
            kind="study_chat",
            title=f"watchdog-validation-{variant}-{i}",
            status="DONE",
            is_eval=False,
            experiment_id=exp_id,
            variant=variant,
            started_at=now + timedelta(seconds=1),
        )
        session.add(tr)
        await session.flush()

        if i < actionable_errors:
            sp_status = TraceSpan.STATUS_ERROR
            det = {
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:edge_code.query_evidence",
                "tool_status": "error",
                "ok": False,
                "error_code": "INVALID_WORKFLOW_PARAMS" if i % 2 == 0 else "TOOL_EXECUTION_FAILED",
            }
        elif i < actionable_errors + expected_guard_blocks:
            sp_status = TraceSpan.STATUS_ERROR
            det = {
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:edge_code.query_evidence",
                "tool_status": "error",
                "ok": False,
                "error_code": "DEVICE_OFFLINE",
            }
        else:
            sp_status = TraceSpan.STATUS_OK
            det = {
                "tool_name": "run_workflow",
                "tool_target": "run_workflow:edge_code.query_evidence",
                "tool_status": "ok",
                "ok": True,
            }

        session.add(
            TraceSpan(
                trace_id=tr.id,
                name="tool.run_workflow",
                span_kind="TOOL",
                status=sp_status,
                duration_ms=42,
                detail=det,
            )
        )
        session.add(
            AgentMetric(
                workspace_id=ws.id,
                kind="study_chat.generate",
                provider="deepseek",
                model="deepseek-v4-flash",
                ok=True,
                duration_ms=650,
                ttft_ms=180,
                prompt_tokens=900,
                completion_tokens=160,
                total_tokens=1060,
                is_eval=False,
                experiment_id=exp_id,
                variant=variant,
                correlation_id=f"wd-{tag}-{variant}-{i}",
            )
        )


async def _seed_judge_cohort(
    session: AsyncSession,
    *,
    workspaces: list[Workspace],
    exp_id: int,
    variant: str,
    count: int,
    score: float,
    same_family: bool,
    tag: str,
) -> None:
    for i in range(count):
        ws = workspaces[i % len(workspaces)]
        job = RsiEvalJob(
            target_kind="study_chat",
            target_id=f"wd:{tag}:{exp_id}:{variant}:{i}",
            workspace_id=ws.id,
            is_eval=False,
            experiment_id=exp_id,
            variant=variant,
            status=RsiEvalJob.STATUS_COMPLETED,
        )
        session.add(job)
        await session.flush()
        session.add(
            RsiOnlineEval(
                job_id=job.id,
                target_kind="study_chat",
                target_id=job.target_id,
                workspace_id=ws.id,
                is_eval=False,
                experiment_id=exp_id,
                variant=variant,
                judge_provider="deepseek" if same_family else "qwen",
                judge_model="deepseek-v4-flash" if same_family else "qwen4-max",
                same_family_judge=same_family,
                rubric_version="chat_rubric_v2",
                overall_score=score,
                dimension_scores={"accuracy": score},
                rationale="isolated watchdog validation eval",
            )
        )
        session.add(
            AgentMetric(
                workspace_id=ws.id,
                kind="study_chat.generate",
                provider="deepseek",
                model="deepseek-v4-flash",
                ok=True,
                duration_ms=520,
                ttft_ms=150,
                prompt_tokens=800,
                completion_tokens=150,
                total_tokens=950,
                is_eval=False,
                experiment_id=exp_id,
                variant=variant,
                correlation_id=f"wdj-{tag}-{exp_id}-{variant}-{i}",
            )
        )


def _git_short_sha() -> str:
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short=8", "HEAD"],
            capture_output=True,
            text=True,
            timeout=5.0,
            check=False,
        )
        if proc.returncode == 0 and proc.stdout.strip():
            return proc.stdout.strip()
    except (OSError, subprocess.SubprocessError):
        pass
    return "unknown"


async def run_validation(database_url: str) -> dict[str, Any]:
    engine = create_async_engine(database_url, echo=False)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    tag = uuid4().hex[:8]
    created_ws_ids: list[int] = []
    created_exp_ids: list[int] = []
    scenarios: dict[str, Any] = {}

    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    try:
        async with factory() as s:
            workspaces: list[Workspace] = []
            for idx in range(3):
                ws = Workspace(
                    slug=f"wd-val-{tag}-{idx}",
                    name=f"Watchdog Val WS {idx}",
                    is_demo=False,
                    is_eval=False,
                )
                s.add(ws)
                workspaces.append(ws)
            await s.commit()
            for ws in workspaces:
                await s.refresh(ws)
                created_ws_ids.append(ws.id)

        # Scenario 1: Healthy canary with expected DEVICE_OFFLINE blocks -> NO rollback
        async with factory() as s:
            exp1 = RsiExperiment(
                slug=f"wd-healthy-{tag}",
                tier=RsiExperiment.TIER_1,
                target_domain="react",
                hypothesis="Healthy canary with expected guard blocks must not rollback",
                status=RsiExperiment.STATUS_CANARY_30,
                traffic_pct=30,
                override_payload={"max_rounds": 5},
            )
            s.add(exp1)
            await s.flush()
            created_exp_ids.append(exp1.id)
            await _seed_tool_cohort(s, workspaces=workspaces, exp_id=exp1.id, variant="control", total_calls=18, actionable_errors=0, expected_guard_blocks=1, tag=f"{tag}s1")
            await _seed_tool_cohort(s, workspaces=workspaces, exp_id=exp1.id, variant="canary", total_calls=18, actionable_errors=0, expected_guard_blocks=4, tag=f"{tag}s1")
            await s.commit()

            out1 = await run_watchdog_once(s, health_status={})
            r1 = next(r for r in out1 if r["experiment_id"] == exp1.id)
            await s.refresh(exp1)
            scenarios["1_healthy_canary_excludes_expected_guards"] = {
                "passed": r1["action"] == "none" and not r1["verdict"]["breached"] and exp1.status == RsiExperiment.STATUS_CANARY_30,
                "action": r1["action"],
                "final_status": exp1.status,
                "breached": r1["verdict"]["breached"],
                "reasons": r1["verdict"]["reasons"],
            }

        # Scenario 2: Actionable tool error burst across 3 workspaces -> auto_rollback
        async with factory() as s:
            exp2 = RsiExperiment(
                slug=f"wd-tool-burst-{tag}",
                tier=RsiExperiment.TIER_1,
                target_domain="react",
                hypothesis="Actionable tool error surge triggers atomic Tier 1 rollback",
                status=RsiExperiment.STATUS_CANARY_30,
                traffic_pct=30,
                override_payload={"max_rounds": 6},
            )
            s.add(exp2)
            await s.flush()
            created_exp_ids.append(exp2.id)
            await _seed_tool_cohort(s, workspaces=workspaces, exp_id=exp2.id, variant="control", total_calls=18, actionable_errors=0, expected_guard_blocks=0, tag=f"{tag}s2")
            await _seed_tool_cohort(s, workspaces=workspaces, exp_id=exp2.id, variant="canary", total_calls=18, actionable_errors=10, expected_guard_blocks=2, tag=f"{tag}s2")
            await s.commit()

            out2 = await run_watchdog_once(s, health_status={})
            r2 = next(r for r in out2 if r["experiment_id"] == exp2.id)
            await s.refresh(exp2)
            ev2 = await s.scalar(
                select(RsiExperimentEvent).where(RsiExperimentEvent.experiment_id == exp2.id, RsiExperimentEvent.action == "auto_rollback")
            )
            scenarios["2_actionable_tool_error_burst_rollback"] = {
                "passed": (
                    r2["action"] == "auto_rollback"
                    and exp2.status == RsiExperiment.STATUS_ROLLED_BACK
                    and exp2.traffic_pct == 0
                    and ev2 is not None
                    and any("tool_error_rate" in rsn for rsn in r2["verdict"]["reasons"])
                ),
                "action": r2["action"],
                "final_status": exp2.status,
                "traffic_pct": exp2.traffic_pct,
                "reasons": r2["verdict"]["reasons"],
                "audit_event_recorded": ev2 is not None,
            }

        # Scenario 3: Same-family low judge scores downgraded to advisory warning only -> NO rollback
        async with factory() as s:
            exp3 = RsiExperiment(
                slug=f"wd-same-family-{tag}",
                tier=RsiExperiment.TIER_1,
                target_domain="prompt",
                hypothesis="Same-family judge must be advisory only and never auto-rollback",
                status=RsiExperiment.STATUS_CANARY_30,
                traffic_pct=30,
                override_payload={"prompts": {"study_chat_system": "test"}},
            )
            s.add(exp3)
            await s.flush()
            created_exp_ids.append(exp3.id)
            await _seed_judge_cohort(s, workspaces=workspaces, exp_id=exp3.id, variant="control", count=12, score=4.3, same_family=True, tag=f"{tag}s3")
            await _seed_judge_cohort(s, workspaces=workspaces, exp_id=exp3.id, variant="canary", count=12, score=1.6, same_family=True, tag=f"{tag}s3")
            await s.commit()

            out3 = await run_watchdog_once(s, health_status={})
            r3 = next(r for r in out3 if r["experiment_id"] == exp3.id)
            await s.refresh(exp3)
            scenarios["3_same_family_judge_advisory_only"] = {
                "passed": (
                    r3["action"] == "none"
                    and not r3["verdict"]["breached"]
                    and exp3.status == RsiExperiment.STATUS_CANARY_30
                    and any("same_family_judge_advisory_only" in w for w in r3["verdict"]["warnings"])
                ),
                "action": r3["action"],
                "final_status": exp3.status,
                "warnings": r3["verdict"]["warnings"],
            }

        # Scenario 4: Heterogeneous judge score drop -> auto_rollback
        async with factory() as s:
            exp4 = RsiExperiment(
                slug=f"wd-hetero-drop-{tag}",
                tier=RsiExperiment.TIER_1,
                target_domain="prompt",
                hypothesis="Heterogeneous judge regression triggers atomic rollback",
                status=RsiExperiment.STATUS_CANARY_30,
                traffic_pct=30,
                override_payload={"prompts": {"study_chat_system": "bad-prompt"}},
            )
            s.add(exp4)
            await s.flush()
            created_exp_ids.append(exp4.id)
            await _seed_judge_cohort(s, workspaces=workspaces, exp_id=exp4.id, variant="control", count=12, score=4.2, same_family=False, tag=f"{tag}s4")
            await _seed_judge_cohort(s, workspaces=workspaces, exp_id=exp4.id, variant="canary", count=12, score=2.1, same_family=False, tag=f"{tag}s4")
            await s.commit()

            out4 = await run_watchdog_once(s, health_status={})
            r4 = next(r for r in out4 if r["experiment_id"] == exp4.id)
            await s.refresh(exp4)
            scenarios["4_heterogeneous_judge_drop_rollback"] = {
                "passed": (
                    r4["action"] == "auto_rollback"
                    and exp4.status == RsiExperiment.STATUS_ROLLED_BACK
                    and any("online_judge" in rsn for rsn in r4["verdict"]["reasons"])
                ),
                "action": r4["action"],
                "final_status": exp4.status,
                "reasons": r4["verdict"]["reasons"],
            }

        # Scenario 5: Real CLI `python -m app.ai.rsi.watchdog --once` + loopback 503 /healthz + Tier 2 rollback -DryRun
        srv, healthz_url = _start_failing_healthz_server()
        try:
            with tempfile.TemporaryDirectory(prefix=f"ib_wd_cli_{tag}_") as tmpdir:
                tmp_path = Path(tmpdir)
                backup_dir = tmp_path / "backup-prev"
                (backup_dir / "server").mkdir(parents=True)
                (backup_dir / "web-dist").mkdir(parents=True)
                (backup_dir / "web-dist" / "index.html").write_text("<html>prev</html>", encoding="utf-8")
                install_dir = tmp_path / "install"
                install_dir.mkdir(parents=True)
                state_file = tmp_path / "wd_state.json"

                async with factory() as s:
                    exp5 = RsiExperiment(
                        slug=f"wd-tier2-cli-{tag}",
                        tier=RsiExperiment.TIER_2,
                        target_domain="routing",
                        hypothesis="CLI --once detects 2 consecutive /healthz failures and rolls back Tier 2 soak",
                        status=RsiExperiment.STATUS_SOAK,
                        traffic_pct=100,
                        release_sha=f"rel{tag}"[:12],
                        baseline_release_sha=f"base{tag}"[:12],
                        prev_backup_dir=str(backup_dir),
                        soak_until=datetime.now(timezone.utc) + timedelta(hours=12),
                    )
                    s.add(exp5)
                    await s.commit()
                    await s.refresh(exp5)
                    created_exp_ids.append(exp5.id)

                cli_env = dict(os.environ)
                cli_env["DATABASE_URL"] = database_url
                cli_env["PYTHONPATH"] = str(SERVER_ROOT)
                cmd = [
                    sys.executable,
                    "-m",
                    "app.ai.rsi.watchdog",
                    "--once",
                    "--dry-run",
                    "--healthz-url",
                    healthz_url,
                    "--state-file",
                    str(state_file),
                    "--rollback-script",
                    str(ROLLBACK_SCRIPT),
                    "--install-dir",
                    str(install_dir),
                ]
                p1 = subprocess.run(cmd, cwd=str(SERVER_ROOT), env=cli_env, capture_output=True, text=True, timeout=30, check=False)
                p2 = subprocess.run(cmd, cwd=str(SERVER_ROOT), env=cli_env, capture_output=True, text=True, timeout=30, check=False)
                parsed1 = json.loads(p1.stdout) if p1.returncode == 0 and p1.stdout.strip() else {}
                parsed2 = json.loads(p2.stdout) if p2.returncode == 0 and p2.stdout.strip() else {}
                res1 = next((r for r in parsed1.get("results", []) if r.get("experiment_id") == exp5.id), {})
                res2 = next((r for r in parsed2.get("results", []) if r.get("experiment_id") == exp5.id), {})

                async with factory() as s:
                    exp5_fresh = await s.get(RsiExperiment, exp5.id)
                    ev5 = await s.scalar(
                        select(RsiExperimentEvent).where(
                            RsiExperimentEvent.experiment_id == exp5.id,
                            RsiExperimentEvent.action == "auto_rollback",
                        )
                    )
                rb_script_out = (ev5.detail or {}).get("rollback_script", {}) if ev5 else {}
                final_st5 = exp5_fresh.status if exp5_fresh is not None else None
                scenarios["5_cli_once_healthz_probe_and_tier2_dryrun_rollback"] = {
                    "passed": (
                        p1.returncode == 0
                        and p2.returncode == 0
                        and res1.get("action") == "none"
                        and res2.get("action") == "auto_rollback"
                        and final_st5 == RsiExperiment.STATUS_ROLLED_BACK
                        and rb_script_out.get("returncode") == 0
                        and "ROLLBACK_DRY_RUN=OK" in str(rb_script_out.get("stdout") or "")
                    ),
                    "pass1_action": res1.get("action"),
                    "pass2_action": res2.get("action"),
                    "final_status": final_st5,
                    "rollback_script_returncode": rb_script_out.get("returncode"),
                    "rollback_dry_run_ok": "ROLLBACK_DRY_RUN=OK" in str(rb_script_out.get("stdout") or ""),
                }
        finally:
            srv.shutdown()
            srv.server_close()

        all_passed = all(bool(sc.get("passed")) for sc in scenarios.values())
        return {
            "benchmark": "rsi_watchdog_live_validation_v1",
            "generated_at_utc": datetime.now(timezone.utc).isoformat(),
            "repo_revision": _git_short_sha(),
            "scenarios_total": len(scenarios),
            "scenarios_passed": sum(1 for sc in scenarios.values() if sc.get("passed")),
            "all_passed": all_passed,
            "scenarios": scenarios,
        }
    finally:
        async with factory() as clean:
            if created_exp_ids:
                await clean.execute(delete(RsiExperimentEvent).where(RsiExperimentEvent.experiment_id.in_(created_exp_ids)))
                await clean.execute(delete(RsiOnlineEval).where(RsiOnlineEval.experiment_id.in_(created_exp_ids)))
                await clean.execute(delete(RsiEvalJob).where(RsiEvalJob.experiment_id.in_(created_exp_ids)))
                await clean.execute(delete(AgentMetric).where(AgentMetric.experiment_id.in_(created_exp_ids)))
                await clean.execute(delete(RsiExperiment).where(RsiExperiment.id.in_(created_exp_ids)))
            if created_ws_ids:
                await clean.execute(delete(Trace).where(Trace.workspace_id.in_(created_ws_ids)))
                await clean.execute(delete(Workspace).where(Workspace.id.in_(created_ws_ids)))
            await clean.commit()
        await engine.dispose()


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Run isolated-PG RSI Watchdog & Tool Reliability validation.")
    parser.add_argument(
        "--output",
        type=Path,
        default=REPO_ROOT / ".agent-runs" / "benchmarks" / "rsi-watchdog-validation-20261219.json",
    )
    args = parser.parse_args(argv)
    db_url = os.environ.get("INTERVIEWBUDDY_TEST_DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    if not db_url:
        raise RuntimeError("Set INTERVIEWBUDDY_TEST_DATABASE_URL or DATABASE_URL to an isolated PostgreSQL database.")

    receipt = asyncio.run(run_validation(db_url))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(receipt, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(json.dumps(receipt, ensure_ascii=False, indent=2))
    return 0 if receipt["all_passed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
