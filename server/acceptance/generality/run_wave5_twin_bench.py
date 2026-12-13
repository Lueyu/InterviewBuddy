"""Live Real-LLM Digital Twin & Wave 5 Acceptance Probe (M1/M2/M3/H1/Dreaming).

Provisions an isolated `*_test` database, starts a live `uvicorn` backend with
real LLM credentials, seeds a grounded engineering project, and verifies:
1. 4-block ProfileCard token ceiling <= 1,200 tokens.
2. 1/3/10-min narratives + 30-Q follow-up bank answerability >= 0.90.
3. Multi-turn intra-session `messages[0]` + tool schema `prefix_sha256` invariance.
4. Fact correction superseding in `/twin/profile` and live next-session LLM replies.
5. Coach retake + session mute + VoiceMock director + Debrief + MCP Streamable HTTP + Dreaming budget.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import secrets
import subprocess
import sys
import tempfile
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

SERVER_ROOT = Path(__file__).resolve().parents[2]
if str(SERVER_ROOT) not in sys.path:
    sys.path.insert(0, str(SERVER_ROOT))

from acceptance.generality.run_generality_bench import (  # noqa: E402 - direct script startup sets SERVER_ROOT above
    DEFAULT_DOTENV_FILE,
    DEFAULT_ENV_FILE,
    _can_use_personal_startup,
    _drop_temp_db,
    _find_free_port,
    _load_env_file,
    _poll_reply,
    _prepare_schema,
    _provision_temp_db,
    _seed_global_catalog,
    _wait_healthz,
    sanitize_report,
)


async def _seed_twin_fixture(factory: async_sessionmaker[AsyncSession]) -> dict[str, Any]:
    """Seed Atlas-RAG project, 6-dimension evidence, delivery habit, and agent.md."""
    from app.models import (
        Exam,
        ExamQuestion,
        JdSource,
        MemoryItem,
        Project,
        ProjectCard,
        ProjectFinding,
        ProjectScan,
        Question,
        Skill,
        Workspace,
    )
    from app.platform.workspace.authored_store import get_authored_store

    now = datetime.now(timezone.utc)
    async with factory() as session:
        ws = await session.scalar(select(Workspace).where(Workspace.slug == "personal"))
        assert ws is not None
        proj = Project(
            workspace_id=ws.id,
            name="Atlas-RAG",
            repo_url="https://github.com/example/atlas-rag",
            owner="example",
            repo="atlas-rag",
            branch="main",
            status="SUCCESS",
            meta={"description": "高并发混合检索与多阶段重排系统，使用 iterative_scan 保障过滤召回。"},
        )
        session.add(proj)
        await session.flush()
        scan = ProjectScan(workspace_id=ws.id, project_id=proj.id, status="SUCCESS", commit_sha="a1b2c3d4", finished_at=now)
        session.add(scan)
        await session.flush()
        card = ProjectCard(
            workspace_id=ws.id,
            project_id=proj.id,
            card_id=f"pc-{uuid4().hex[:8]}",
            repo_name="Atlas-RAG",
            commit_sha="a1b2c3d4",
            summary="Hybrid RAG + HNSW iterative_scan 检索架构",
            card_json={
                "repo": {"name": "Atlas-RAG", "repo": "example/atlas-rag"},
                "modules": [
                    {"key": "hnsw_retriever", "name": "HNSW 混合检索引擎", "purpose": "BM25 + pgvector HNSW RRF 融合并启用 iterative_scan"},
                    {"key": "outbox_sync", "name": "Outbox 异步索引同步", "purpose": "幂等键防重入与失败退避重试"},
                ],
                "decisions": [
                    {"title": "RRF 融合与 iterative_scan", "summary": "放弃手写阈值截断，用 HNSW iterative_scan 将过滤召回从 42% 提至 96%"},
                    {"title": "异步 Outbox 解耦", "summary": "牺牲秒级强一致换取写入峰值稳定与可重放恢复"},
                ],
            },
            coverage_json={"architecture": 1, "scale_metrics": 1, "ownership": 1, "tradeoffs": 1},
            answerability_score=0.92,
            authorship_json={"author": "owner"},
            risks_json=[],
            redaction_report={"status": "clean"},
        )
        session.add(card)
        findings = [
            ProjectFinding(
                scan_id=scan.id, workspace_id=ws.id, project_id=proj.id, domain="rag", level="VERIFIED",
                title="线上压测峰值指标与失败边界",
                detail="峰值 QPS 2800，P99 延迟 42ms；HNSW OOM 时降级回退到 BM25+精确重排；已知短板：跨多租户大过滤集仍有尾部抖动。",
                file_path="server/rag/hnsw.py",
            ),
            ProjectFinding(
                scan_id=scan.id, workspace_id=ws.id, project_id=proj.id, domain="agent", level="VERIFIED",
                title="核心模块独立设计与 Review 拦截",
                detail="我独立设计并实现了 hnsw_retriever 与 outbox_sync 契约，在 Code Review 拦截过无界内存缓存 OOM 隐患。",
                file_path="server/rag/outbox.py",
            ),
        ]
        session.add_all(findings)
        fact_items = [
            MemoryItem(
                workspace_id=ws.id, mtype="ProjectDecision", tier="core", source="user_statement", status=MemoryItem.STATUS_ACTIVE,
                slot_key="twin:qps_fact", freshness="CURRENT", revision=1, meta={"project_id": proj.id, "provenance": "user_statement"},
                content="Atlas-RAG 线上压测峰值 QPS 2800，P99 延迟 42ms，由我独立负责检索与熔断降级设计。",
            ),
            MemoryItem(
                workspace_id=ws.id, mtype="ProjectDecision", tier="core", source="user_statement", status=MemoryItem.STATUS_ACTIVE,
                slot_key="twin:tradeoff_fact", freshness="CURRENT", revision=1, meta={"project_id": proj.id, "provenance": "user_statement"},
                content="RRF + iterative_scan 权衡延迟与召回，OOM 故障时通过 2 分钟内切流降级回 BM25 止血；短板是多租户分片上限。",
            ),
            MemoryItem(
                workspace_id=ws.id, mtype="Feedback", tier="core", source="system", status=MemoryItem.STATUS_ACTIVE,
                slot_key="delivery_habit:hedge_language", freshness="CURRENT", revision=1,
                meta={"category": "delivery_habit", "habit_id": "hedge_language", "label": "模糊口径", "status": "PinnedActive", "occurrence_count": 2, "opportunity_streak_clean": 1, "evidence_quotes": [{"quote": "大概有三千并发吧", "turn_id": 1}]},
                content="避免模糊数量词，改用真实压测口径（如 QPS / P99）",
            ),
        ]
        session.add_all(fact_items)
        session.add(JdSource(workspace_id=ws.id, title="AI Agent 架构师", company="ByteTech", role="AI Agent Engineer", raw_text="负责 Hybrid RAG、工具编排与高并发故障止血设计。", parsed={"requirements": ["Hybrid RAG", "Tool Calling"]}, status="APPLIED"))
        from app.domains.bank.taxonomy import ensure_workspace_skills
        await ensure_workspace_skills(session, ws)
        sk = await session.scalar(select(Skill).order_by(Skill.id.asc()).limit(1))
        q = Question(short_code=f"W5Q-{uuid4().hex[:6]}", workspace_id=ws.id, title="请阐述 Hybrid RAG 与 HNSW iterative_scan 权衡边界", qtype="open", topic="rag", skill_id=sk.id if sk else None, difficulty=3, rubric={"points": [{"title": "量化口径", "detail": "给出召回与P99实测"}]})
        q2 = Question(short_code=f"W5Q-{uuid4().hex[:6]}", workspace_id=ws.id, title="Bounded ReAct 循环的三重预算防线如何协同？", qtype="open", topic="agent", skill_id=sk.id if sk else None, difficulty=3, rubric={"points": [{"title": "三重边界", "detail": "轮次、Token、耗时防线"}]})
        session.add_all([q, q2])
        await session.flush()
        ex = Exam(workspace_id=ws.id, title="基线摸底测验", kind="diagnostic", status=Exam.STATUS_COMPLETED, duration_minutes=20, score=84.0, total_points=10.0, gained_points=8.4, completed_at=now)
        session.add(ex)
        await session.flush()
        session.add(ExamQuestion(exam_id=ex.id, question_id=q.id, order_no=1))
        await session.flush()
        await get_authored_store(session).put(ws.id, "agent.md", "## 对内讲解风格\n- 先给直觉比喻，再看源码边界\n\n## 对外考场标尺\n- 严格给出 P99、QPS 与故障止血证据\n")
        await session.commit()
        return {"ws_id": ws.id, "project_id": proj.id, "qps_fact_id": fact_items[0].id}


async def _chat_turn(client: httpx.AsyncClient, factory: async_sessionmaker[AsyncSession], sid: int, text: str) -> dict[str, Any]:
    resp = await client.post(f"/api/v1/study/sessions/{sid}/messages", json={"request_id": f"tw-{uuid4().hex[:8]}", "content": text, "action": "explain"})
    assert resp.status_code == 202, f"chat POST failed {resp.status_code}: {resp.text}"
    msg = await _poll_reply(factory, int(resp.json()["assistant_message_id"]))
    assert msg.get("status") == "completed", f"chat turn not completed: {msg.get('status')} {msg.get('error')}"
    snap = ((msg.get("coach") or {}).get("trace") or {}).get("prompt_assembly_snapshot") or {}
    return {"content": msg.get("content") or "", "prefix_sha256": snap.get("prefix_sha256"), "coach": msg.get("coach") or {}}


async def _probe_voice_practice(client: httpx.AsyncClient) -> dict[str, Any]:
    """Validate metered, grounded replies and practice-only receipts for the synthetic project."""
    async def post(path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = await client.post("/api/v1/voice-mock/" + path, json=body)
        response.raise_for_status()
        payload = response.json()
        if not payload.get("ok"):
            raise RuntimeError(f"Voice practice rejected: {payload.get('error_code', 'unknown')}")
        return payload

    start = await post("start", {"duration_minutes": 30, "pressure": "normal", "calibration_question_count": 1})
    sid = start["session_id"]
    hint = await post(f"{sid}/stuck", {"turn_id": uuid4().hex, "expected_version": start["state"]["version"]})
    answers = (
        "我在 Atlas-RAG 负责 iterative_scan，上线后效果不错。",
        "我的降级方案是切回 BM25，压测时没有明显卡顿。",
    )
    last = hint
    turns = []
    replayed = True
    for text in answers:
        request = {"turn_id": uuid4().hex, "expected_version": last["state"]["version"], "transcript": text}
        last = await post(f"{sid}/turn", request)
        replay = await post(f"{sid}/turn", request)
        replayed &= replay == last and last["state"]["version"] == request["expected_version"] + 1
        turns.append(last)

    finish = await post(f"{sid}/finish", {})
    confirmations = [
        {"order_no": item["order_no"], "transcript": item["transcript"]}
        for item in finish["calibration_questions"]
    ]
    confirmed = await post(f"{sid}/confirm-transcript", {"confirmations": confirmations})
    report = confirmed["battle_report"]
    retest = await client.post(f"/api/v1/voice-mock/{sid}/retest-batch", json={})
    live = all(
        item.get("generation_mode") == "llm" and (item.get("tokens_used") or 0) > 0
        for item in [hint, *turns]
    )
    grounded = all(
        turn.get("answer_quote") and turn["answer_quote"] in text and turn["answer_quote"] in turn["interviewer_text"]
        for turn, text in zip(turns, answers, strict=True)
    )
    return {
        "voice_mock_stuck_assisted": bool(hint.get("assisted") and hint.get("hint") and live),
        "voice_mock_live_llm": live,
        "voice_mock_modes": [item.get("generation_mode") for item in [hint, *turns]],
        "voice_mock_degraded_reasons": [item.get("degraded_reason") for item in [hint, *turns]],
        "voice_mock_tokens_used": [item.get("tokens_used") for item in [hint, *turns]],
        "voice_mock_distinct_probes": bool(
            live and grounded and all(t["action"] == "probe_deeper" for t in turns)
            and turns[0]["interviewer_text"] != turns[1]["interviewer_text"]
        ),
        "voice_mock_replay_ok": replayed and report["valid_answer_count"] == len(answers),
        "voice_mock_battle_report_ok": (
            report["assessment_mode"] == "PRACTICE" and report["score"] is None
            and report["jd_match"]["score_pct"] is None and report["independent_coverage"] == 0
            and all(row["score"] is None and row["independent"] is False for row in report["calibration_results"])
        ),
        "voice_mock_retest_blocked": retest.status_code == 409 and report["retest_batch_proposal"] is None,
    }


async def run_probe(*, output: Path | None) -> dict[str, Any]:
    dotenv_vars, secret_vars = _load_env_file(DEFAULT_DOTENV_FILE), _load_env_file(DEFAULT_ENV_FILE)
    base_db_url = dotenv_vars.get("DATABASE_URL") or os.environ.get("DATABASE_URL") or ""
    llm_vars = {k: (secret_vars.get(k) or os.environ.get(k) or "") for k in ("LLM_PROVIDER", "LLM_BASE_URL", "LLM_API_KEY", "LLM_MODEL", "STUDY_STRONG_MODEL", "RSI_JUDGE_PROVIDER", "RSI_JUDGE_BASE_URL", "RSI_JUDGE_API_KEY", "RSI_JUDGE_MODEL")}
    owner_token, api_token, auth_secret, fernet_key = secrets.token_urlsafe(36), secrets.token_urlsafe(36), secrets.token_urlsafe(36), Fernet.generate_key().decode("ascii")
    secret_values = [owner_token, api_token, auth_secret, fernet_key, *[v for k, v in llm_vars.items() if v and ("KEY" in k or "TOKEN" in k)]]

    temp_name, temp_url = await _provision_temp_db(base_db_url)
    os.environ.update({"DATABASE_URL": temp_url, "API_TOKEN": api_token, "AUTH_SESSION_SECRET": auth_secret, "INTERVIEWBUDDY_SECRETS_KEY": fernet_key})
    from app.config import get_settings
    get_settings.cache_clear()

    port = _find_free_port()
    engine = create_async_engine(temp_url, pool_size=6, max_overflow=4)
    factory = async_sessionmaker(engine, expire_on_commit=False, autoflush=False)
    proc: subprocess.Popen[Any] | None = None
    err_path: Path | None = None
    err_fp = None
    try:
        await _prepare_schema(temp_url)
        cat = await _seed_global_catalog(factory, owner_token=owner_token, llm_vars=llm_vars)
        fix = await _seed_twin_fixture(factory)

        srv_env = {**os.environ, "DATABASE_URL": temp_url, "API_TOKEN": api_token, "AUTH_SESSION_SECRET": auth_secret, "INTERVIEWBUDDY_SECRETS_KEY": fernet_key, "DEFAULT_WORKSPACE_SLUG": "personal", "EVAL_DAILY_BUDGET_CNY": "300", "PYTHONIOENCODING": "utf-8", "PYTHONDONTWRITEBYTECODE": "1", **{k: v for k, v in llm_vars.items() if v}}
        ep = "app.main:app" if _can_use_personal_startup(temp_url, api_token) else "acceptance.generality.run_generality_bench:create_test_harness_app"
        cmd = [sys.executable, "-m", "uvicorn", ep, *([] if ep == "app.main:app" else ["--factory"]), "--host", "127.0.0.1", "--port", str(port), "--no-access-log"]
        with tempfile.NamedTemporaryFile(mode="w+", encoding="utf-8", delete=False) as tf:
            err_path = Path(tf.name)
        err_fp = err_path.open("w", encoding="utf-8")
        proc = subprocess.Popen(cmd, cwd=str(SERVER_ROOT), env=srv_env, stdout=subprocess.DEVNULL, stderr=err_fp)
        _wait_healthz(port, proc, stderr_path=err_path, secret_values=secret_values)

        base_url = f"http://127.0.0.1:{port}"
        async with httpx.AsyncClient(base_url=base_url, headers={"X-Workspace": "personal", "X-Api-Token": owner_token}, timeout=90.0, trust_env=False) as client:
            assert (await client.post("/api/v1/auth/pat-login", json={"workspace": "personal", "token": owner_token})).status_code == 200
            prof = (await client.get("/api/v1/twin/profile")).json()
            narr = (await client.get(f"/api/v1/twin/projects/{fix['project_id']}/narratives")).json()
            s1 = int((await client.post("/api/v1/study/sessions", json={"title": "Wave5 Twin Probe S1"})).json()["id"])

            t1 = await _chat_turn(client, factory, s1, "请先用通俗比喻给我讲清楚什么是并发工具调用？我在 Atlas-RAG 项目里有没有相关的异步或并发边界要注意？")
            t2 = await _chat_turn(client, factory, s1, "如果面试官问我在 Atlas-RAG 里为什么选 HNSW iterative_scan 和 RRF，帮我给出可以直接复述的 90 秒专业口径。")
            prefix_invariant = bool(t1["prefix_sha256"] and t1["prefix_sha256"] == t2["prefix_sha256"])

            corr = await client.post("/api/v1/twin/facts/correct", json={"memory_id": fix["qps_fact_id"], "corrected_content": "Atlas-RAG 线上压测峰值 QPS 3200，P99 延迟 42ms，OOM 降级回 BM25。"})
            assert corr.status_code == 200
            prof_after = (await client.get("/api/v1/twin/profile")).json()
            s2 = int((await client.post("/api/v1/study/sessions", json={"title": "Wave5 Twin Probe S2"})).json()["id"])
            t3 = await _chat_turn(client, factory, s2, "我在 Atlas-RAG 项目的线上压测峰值 QPS 和 P99 延迟分别是多少？直接回答真实数字。")

            retake = (await client.post("/api/v1/twin/retake", json={"session_id": s1, "user_answer": "我们在 Atlas-RAG 实测峰值 QPS 3200，P99 42ms。", "covered_mode": True, "evidence_anchors": ["ProjectCard:Atlas-RAG"]})).json()
            mute = await client.patch(f"/api/v1/study/sessions/{s1}", json={"coach_feedback": "off"})

            voice = await _probe_voice_practice(client)

            deb_imp = (await client.post("/api/v1/debrief/import", json={"entry_type": "transcript", "transcript": "面试官: 请介绍你在 Atlas-RAG 项目的检索优化指标与核心取舍。\n我: 我们做了向量和关键词两路检索融合，通过队列同步写入数据，细节部分大致这样。\n面试官: 线下 HNSW OOM 后怎么防抖和止血？\n我: 当时这部分卡住了不太确定。", "company": "ByteTech", "round_label": "一面"})).json()
            deb_aud = (await client.post(f"/api/v1/debrief/{deb_imp['debrief_id']}/audit")).json()
            deb_com = (await client.post(f"/api/v1/debrief/{deb_imp['debrief_id']}/commit", json={"selected_item_ids": [deb_aud["audit_items"][0]["id"]]})).json()
            deb_app = await client.post(f"/api/v1/tool-invocations/{deb_com['invocation_id']}/approve", json={})

            mcp_tok = (await client.post("/api/v1/mcp/tokens", json={"scopes": ["mcp:read", "mcp:propose"], "label": "twin-bench", "ttl_days": 7})).json()["token"]
            secret_values.append(mcp_tok)
            mcp_h = {"Content-Type": "application/json", "Accept": "application/json, text/event-stream", "Authorization": f"Bearer {mcp_tok}"}
            mcp_init = await client.post("/mcp", headers=mcp_h, json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {"protocolVersion": "2024-11-05", "capabilities": {}, "clientInfo": {"name": "bench", "version": "1.0"}}})
            mcp_tools = await client.post("/mcp", headers=mcp_h, json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}})
            dream_res = (await client.post("/api/v1/memory/dream/run", json={"force": True})).json()

        bank30 = narr.get("followup_bank_30") or {}
        dream_cfg = dream_res.get("config") or {}
        dream_cap = int(dream_res.get("nightly_token_budget") or dream_cfg.get("nightly_token_budget") or 0)
        dream_used = int(dream_res.get("tokens_used") or 0)
        prof_after_text = json.dumps(prof_after, ensure_ascii=False)
        report = {
            "benchmark": "wave5_digital_twin_live_v1",
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model_id": cat["default_model"],
            "live_real_llm": bool(llm_vars.get("LLM_API_KEY") and voice["voice_mock_live_llm"]),
            "profile_card_tokens": prof["token_count"],
            "profile_card_within_1200_cap": int(prof["token_count"]) <= 1200,
            "profile_card_blocks_populated": 4 - int(prof["empty_block_count"]),
            "narratives_lengths_chars": {k: len(str((narr.get(k) or {}).get("script") or "")) for k in ("one_min", "three_min", "ten_min")},
            "followup_30q_count": bank30.get("question_count"),
            "followup_30q_answerability_rate": bank30.get("answerability_rate"),
            "followup_30q_passed_0_90": bool(bank30.get("passed")),
            "intra_session_messages0_prefix_sha256_constant": prefix_invariant,
            "turn1_prefix_sha256": t1["prefix_sha256"],
            "turn2_prefix_sha256": t2["prefix_sha256"],
            "turn1_concept_no_blind_retake": not any((b or {}).get("type") == "coach_retake_card" for b in (t1["coach"].get("blocks") or [])),
            "fact_correction_profile_updated": ("3200" in prof_after_text and "2800" not in prof_after["prompt_text"]),
            "fact_correction_next_session_live_llm_uses_new_fact": ("3200" in t3["content"] and "2800" not in t3["content"]),
            "retake_covered_ok": (retake.get("assistance") == "ASSISTED" and retake.get("skill_state_mutated") is False and bool(retake.get("card"))),
            "session_mute_ok": mute.status_code == 200,
            **voice,
            "debrief_missed_flex_detected": any(it.get("status") == "missed_flex" for it in (deb_aud.get("audit_items") or [])),
            "debrief_batch_commit_approved": deb_app.status_code == 200,
            "mcp_http_initialize_200": mcp_init.status_code == 200,
            "mcp_http_tools_list_200": mcp_tools.status_code == 200,
            "dreaming_default_disabled_byok_guard": (dream_cfg.get("enabled") is False and dream_cfg.get("requires_byok") is True),
            "dreaming_budget_ceiling": dream_cap,
            "dreaming_tokens_used": dream_used,
            "dreaming_within_1m_budget": (dream_cap == 1_000_000 and dream_used <= 1_000_000),
            "turn1_preview": t1["content"][:220],
            "turn2_preview": t2["content"][:220],
            "turn3_corrected_fact_preview": t3["content"][:220],
        }
        clean = sanitize_report(report, secret_values)
        if output is not None:
            output.parent.mkdir(parents=True, exist_ok=True)
            output.write_text(json.dumps(clean, ensure_ascii=False, indent=2) + "\n", encoding="utf-8", newline="\n")
        return clean
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try: proc.wait(timeout=8)
            except subprocess.TimeoutExpired: proc.kill()
        if err_fp is not None:
            err_fp.close()
        if err_path is not None and err_path.exists():
            err_path.unlink(missing_ok=True)
        await engine.dispose()
        if "app.db" in sys.modules:
            await sys.modules["app.db"].engine.dispose()
        await _drop_temp_db(base_db_url, temp_name)


def main() -> int:
    parser = argparse.ArgumentParser(description="Run live real-LLM Wave 5 Digital Twin probe")
    parser.add_argument("--output", type=Path, default=None)
    args = parser.parse_args()
    rep = asyncio.run(run_probe(output=args.output))
    print(json.dumps(rep, ensure_ascii=False, indent=2), flush=True)
    checks = ("profile_card_within_1200_cap", "followup_30q_passed_0_90", "intra_session_messages0_prefix_sha256_constant", "fact_correction_profile_updated", "fact_correction_next_session_live_llm_uses_new_fact", "retake_covered_ok", "session_mute_ok", "voice_mock_stuck_assisted", "voice_mock_battle_report_ok", "voice_mock_live_llm", "voice_mock_distinct_probes", "voice_mock_replay_ok", "voice_mock_retest_blocked", "debrief_missed_flex_detected", "debrief_batch_commit_approved", "mcp_http_initialize_200", "mcp_http_tools_list_200", "dreaming_default_disabled_byok_guard", "dreaming_within_1m_budget")
    return 0 if all(bool(rep.get(k)) for k in checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
