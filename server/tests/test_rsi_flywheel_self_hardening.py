"""Red->Green regression tests for 2026-12-27 RSI flywheel self-hardening."""
from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

REPO_ROOT = Path(__file__).resolve().parents[2]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

from scripts.rsi.autopilot import render_daily_markdown  # noqa: E402
from scripts.rsi.classifiers import classify_ship_track, resolve_tool_error_family  # noqa: E402
from scripts.rsi.client import redact_obj  # noqa: E402
from scripts.rsi.triage import TriageEngine, triage_all, triage_pull_bundle  # noqa: E402

from app.ai.rsi import bad_cases, tool_reliability  # noqa: E402
from app.ai.rsi.judge_rubrics import _CHAT_JUDGE_SYSTEM  # noqa: E402
from app.ai.rsi.snapshots import build_study_chat_snapshot  # noqa: E402
from app.ai.rsi.tool_reliability import classify_tool_error_code  # noqa: E402
from app.ai.telemetry.diagnostics import redact_sensitive_payload  # noqa: E402


def test_study_chat_snapshot_includes_injected_context_and_truncation_flags() -> None:
    """Online Judge snapshot must include injected Twin/memory/dossier context and explicit reply truncation flags."""
    long_reply = "核心原理拆解：" + ("这是一段详细的工程原理解释，覆盖状态机、重试与可观测性。" * 140)
    assert len(long_reply) > 3200
    turn = {
        "row": SimpleNamespace(id=448, workspace_id=1, active_mode="free"),
        "pack_id": "ai-engineering",
        "action": "explain",
        "question": "你知道我是谁，我做了什么项目吗",
        "sources": [
            {"kind": "user_memory", "label": "已确认记忆 · ProjectDecision", "text": "用户名为 Lueyu"},
        ],
        "pinned_profile_card": (
            "目标岗位：上海 AI Agent P6；可答率 53%；核心项目 agent-interview 三段式短事务。"
            " 联系邮箱 leak@example.com 密钥 sk-secret1234567890abcdef"
        ),
        "auto_recall_text": "自动召回：语音模拟诊断 42/100，待补强可观测性与租约续期。",
        "core_memories": [
            {"type": "TargetGoal", "content": "2027-02-28 前拿到上海 AI Agent Offer", "provenance": "user_statement"},
        ],
        "project_dossier_summary": [
            {
                "project_id": 1,
                "name": "agent-interview",
                "summary": "模拟面试与学习测评平台，采用三段式短事务与 Edge WSS。",
                "findings": [{"title": "租约续期告警", "domain": "engineering", "level": "L4"}],
            }
        ],
        "curriculum_summary": {
            "total_lessons": 28,
            "mastered_lessons": 4,
            "due_cards": 12,
            "next_lesson_title": "第 5 讲：ReAct 循环与预算熔断",
        },
        "coach": {},
    }
    snap = build_study_chat_snapshot(turn=turn, trace={"calls": [], "agent_react": {}}, content=long_reply, message_id=2814)

    assert snap["reply_truncated"] is True
    assert snap["reply_total_chars"] >= 3200
    assert len(snap["reply"].encode("utf-8")) <= 8192  # Never silently chopped by enqueue_rsi_eval_job 8192B cap
    injected = snap.get("injected_context")
    assert isinstance(injected, dict)
    assert "可答率 53%" in injected["pinned_profile_card"]
    assert "sk-secret1234567890abcdef" not in injected["pinned_profile_card"]
    assert "leak@example.com" not in injected["pinned_profile_card"]
    assert "42/100" in injected["auto_recall"]
    assert injected["core_memories"] and "TargetGoal" in str(injected["core_memories"])
    assert injected["project_dossiers"] and injected["project_dossiers"][0]["name"] == "agent-interview"
    assert injected["curriculum_summary"]["total_lessons"] == 28

    # 2800-char Chinese reply (>8192 UTF-8 bytes) must be flagged reply_truncated=True AND fit inside 8192B after redact_sensitive_payload
    cjk_2800 = "中" * 2800
    cjk_snap = build_study_chat_snapshot(
        turn={
            "row": SimpleNamespace(id=2),
            "sources": [],
            "project_dossier_summary": [{"name": "malformed", "summary": "ok", "findings": {"bad": 1}}],
        },
        trace={},
        content=cjk_2800,
        message_id=2,
    )
    assert cjk_snap["reply_truncated"] is True
    assert len(cjk_snap["reply"].encode("utf-8")) <= 8192
    redacted_cjk = redact_sensitive_payload(cjk_snap, max_str_bytes=8192)
    assert "[TRUNCATED_AT_64KB]" not in redacted_cjk["reply"]

    short_snap = build_study_chat_snapshot(turn={"row": SimpleNamespace(id=1), "sources": []}, trace={}, content="简短回复", message_id=1)
    assert short_snap["reply_truncated"] is False
    assert short_snap["reply_total_chars"] == 4
    assert "injected_context" not in short_snap

    assert "injected_context" in _CHAT_JUDGE_SYSTEM
    assert "reply_truncated" in _CHAT_JUDGE_SYSTEM


def test_server_sha_prefix_match_and_tool_error_family_classification() -> None:
    """Server bad_cases & tool_reliability SHA matching must tolerate 7/8-char prefixes; real CLI tool errors must not be unknown."""
    matcher = getattr(bad_cases, "_release_sha_matches", None)
    assert callable(matcher), "_release_sha_matches missing from app.ai.rsi.bad_cases"
    assert matcher("635e891e", ["635e891"]) is True
    assert matcher("635e891", ["635e891e"]) is True
    assert matcher("635e891e", ["0c410c70"]) is False
    assert getattr(tool_reliability, "release_sha_matches", None) is matcher

    srv_redacted = redact_sensitive_payload({"session_id": None, "study_session_id": 42, "session_id_cookie": "raw"})
    assert srv_redacted["session_id"] is None
    assert srv_redacted["study_session_id"] == 42
    assert srv_redacted["session_id_cookie"] == "[REDACTED]"

    for code in ("EVIDENCE_FINALIZE_FAILED", "INVALID_DEEP_RESEARCH_JSON", "EDGE_RPC_TIMEOUT"):
        assert classify_tool_error_code(code) == "runtime_bug"
        assert resolve_tool_error_family({"error_code": code}) == "runtime_bug"
    assert classify_tool_error_code("SOURCE_ANALYSIS_LOCAL_ONLY") == "expected_guard"
    assert resolve_tool_error_family({"error_code": "SOURCE_ANALYSIS_LOCAL_ONLY"}) == "expected_guard"


def test_cli_redact_null_session_id_track_separation_and_triage_noise_isolation() -> None:
    """Fix redact_obj null session_id clobber, chat_dislike Track B routing, and triage infrastructure noise isolation."""
    cleaned = redact_obj({"session_id": None, "study_session_id": None, "session_id_cookie": "raw-cookie"})
    assert cleaned["session_id"] is None
    assert cleaned["study_session_id"] is None
    assert cleaned["session_id_cookie"] == "[REDACTED]"

    # Subjective chat_dislike (ux_and_agent) must NOT be Track A auto-merge; deterministic global bugfix stays Track A.
    ux_route = classify_ship_track(source="user_feedback", domain="feedback", suggested_track="ux_and_agent")
    assert ux_route["track"] == "track_b_ai_quality"
    assert ux_route["auto_merge_eligible"] is False
    assert ux_route["requires_human_signoff"] is True

    bug_route = classify_ship_track(source="user_feedback", domain="feedback", suggested_track="product_bug_or_ux")
    assert bug_route["track"] == "track_a_bugfix"
    assert bug_route["auto_merge_eligible"] is True

    # Legacy `triage` / `queue init` must exclude api_error/client_error/online_eval infrastructure diagnostics.
    bundle = {
        "current_release_sha": "635e891e",
        "bad_cases": [
            {"source": "system_diagnostic", "case_key": "diag:api_error:516", "category": "api_error", "outcome": "failed", "error_code": "AUTH_RATE_LIMITED"},
            {"source": "system_diagnostic", "case_key": "diag:online_eval:520", "category": "online_eval", "outcome": "failed", "error_code": "ONLINE_JUDGE_HALLUCINATION"},
            {"source": "system_diagnostic", "case_key": "diag:api_error:524", "category": "api_error", "outcome": "failed", "error_code": "ASR_UNCONFIGURED"},
            {"source": "online_judge", "case_key": "judge:study_chat:msg:2814", "target_kind": "study_chat", "overall_score": 2.4, "failure_tags": ["hallucination"]},
        ],
    }
    tri = triage_pull_bundle(bundle, top_k=5)
    sigs = [c["failure_signature"] for c in tri["top_candidates"]]
    assert "AUTH_RATE_LIMITED" not in sigs
    assert "ONLINE_JUDGE_HALLUCINATION" not in sigs
    assert "ASR_UNCONFIGURED" not in sigs
    assert sigs == ["hallucination"]


def test_recent_prior_release_bugs_and_tools_surfaced_without_breaking_stale_release() -> None:
    """Unfixed 500s / tool errors seen within 72h on a prior release must be surfaced even right after an unrelated deploy."""
    now = datetime.now(timezone.utc)
    recent_7h = (now - timedelta(hours=7)).isoformat()
    old_10d = (now - timedelta(days=10)).isoformat()
    bundle = {
        "pulled_at": now.isoformat(),
        "current_release_sha": "635e891e",
        "error_clusters": [
            {
                "fingerprint": "fp-recent-500",
                "category": "api_error",
                "error_code": "INTERNAL_ERROR",
                "severity": "error",
                "http_status": 500,
                "request_path": "/api/v1/study/curriculum/import",
                "occurrence_count": 1,
                "affected_workspace_count": 1,
                "release_shas": ["0c410c70"],
                "seen_on_current_release": False,
                "last_seen_at": recent_7h,
            },
            {
                "fingerprint": "fp-old-500",
                "category": "api_error",
                "error_code": "INTERNAL_ERROR",
                "severity": "error",
                "http_status": 500,
                "request_path": "/api/v1/old",
                "occurrence_count": 1,
                "affected_workspace_count": 1,
                "release_shas": ["94d6b2e"],
                "seen_on_current_release": False,
                "last_seen_at": old_10d,
            },
            {
                "fingerprint": "fp-recent-fixed",
                "category": "api_error",
                "error_code": "INTERNAL_ERROR",
                "severity": "error",
                "http_status": 500,
                "request_path": "/api/v1/fixed",
                "occurrence_count": 1,
                "affected_workspace_count": 1,
                "release_shas": ["0c410c70"],
                "seen_on_current_release": False,
                "last_seen_at": recent_7h,
            },
        ],
        "tool_call_clusters": [
            {
                "fingerprint": "tool:recentdiagram",
                "tool_name": "render_visual",
                "tool_target": "render_visual:diagram",
                "error_code": "INVALID_VISUAL_SCHEMA",
                "error_family": "contract_friction",
                "occurrence_count": 2,
                "affected_workspace_count": 1,
                "release_shas": ["e08877ee"],
                "seen_on_current_release": False,
                "last_seen_at": recent_7h,
            },
            {
                "fingerprint": "tool:recentguard",
                "tool_name": "run_workflow",
                "tool_target": "run_workflow",
                "error_code": "DEVICE_OFFLINE",
                "error_family": "expected_guard",
                "occurrence_count": 4,
                "affected_workspace_count": 1,
                "release_shas": ["e08877ee"],
                "seen_on_current_release": False,
                "last_seen_at": recent_7h,
            },
        ],
        "bad_cases": [],
        "user_feedback": [],
    }
    ledger = [
        {
            "run_id": "20261226-fix",
            "target_domain": "bugfix",
            "verdict": "KEEP",
            "error_fingerprint": "fp-recent-fixed",
            "ts": now.isoformat(),
        }
    ]
    engine = TriageEngine(ledger)
    err = engine.triage_errors(bundle, top_k=5)
    assert err["real_bug_count"] == 0  # STALE_RELEASE contract unchanged
    assert err["stale_release_count"] == 3
    assert [x["fingerprint"] for x in err["recent_prior_release"]] == ["fp-recent-500"]

    tool = engine.triage_tools(bundle, top_k=5)
    assert tool["actionable_count"] == 0
    assert [x["fingerprint"] for x in tool["recent_prior_release"]] == ["tool:recentdiagram"]

    unified = triage_all(bundle, ledger_entries=ledger, top_k=5)
    prior_ids = [x["candidate_id"] for x in unified["recent_prior_release"]]
    assert set(prior_ids) == {"err:fp-recent-500", "tool:recentdiagram"}

    md = render_daily_markdown({
        "status": "HEALTHY_NO_ACTION",
        "date_utc8": "2026-12-27",
        "current_release_sha": "635e891e",
        "mode": "daily",
        "triage": unified,
        "rollout": {"watchdog_status": "IDLE", "evaluations": []},
        "blind_holdout": {"verified": True, "status": "VERIFIED"},
        "ledger_summary": {"total_runs": 1, "by_verdict": {"KEEP": 1}},
    })
    assert "近期前版未修复告警" in md
    assert "fp-recent-500" in md
    assert "tool:recentdiagram" in md
