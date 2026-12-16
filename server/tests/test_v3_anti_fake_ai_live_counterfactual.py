"""Wave 3 Anti-Fake-AI ("反壳通脑假") Live-LLM Counterfactual, Grounding, Podcast NL & Grading Isolation Gate.

Targets real OpenAI-compatible `/v1/chat/completions` (`deepseek-v4-flash`) reading `AI_GATEWAY_API_KEY`
dynamically from `~/.codex/.env` at runtime (never echoed, logged, or hardcoded).
"""
from __future__ import annotations

from datetime import datetime, timedelta, timezone
import os
from pathlib import Path
import re
from types import SimpleNamespace
from typing import Any
from uuid import uuid4

from dotenv import dotenv_values
import pytest
from sqlalchemy import select

from app.ai.llm.model_registry import save_llm_registry
from app.ai.memory.long_term.dreaming import run_workspace_dream
from app.domains.assessment.competency import recompute_skill_states
from app.domains.learning.dream_report import run_dream_for_workspace
from app.domains.project.card_import import import_project_card
from app.domains.project.debrief_audit import collect_evidence_snippets
from app.domains.project.debrief_workflow import run_debrief_action
from app.domains.project.intake_workflow import IntakeStartArgs, intake_start_handler, run_cold_start_flow
from app.domains.project.narratives import (
    collect_project_evidence_bundle,
    generate_followup_bank_30,
    generate_project_narratives,
)
from app.domains.study.coach_contract import build_jd_battleground_card
from app.entrypoints.capability_plugins import bootstrap_all_plugins
from app.models import (
    Evidence,
    Exam,
    ExamQuestion,
    JdSource,
    MemoryItem,
    ProjectCard,
    ProjectFinding,
    ProjectScan,
    Question,
    Skill,
    SkillState,
    StudyMessage,
    StudySession,
    Workspace,
    WorkspaceSkill,
)
from app.platform.runtime.profile import ProfileDefaults

LIVE_GATEWAY_BASE_URL = "https://st8tp3ajl0df3n8b8l8qu.apigateway-cn-beijing.volceapi.com/v1"
LIVE_GATEWAY_MODEL = "deepseek-v4-flash"


def _try_load_live_gateway_api_key() -> str | None:
    env_override = str(os.environ.get("AI_GATEWAY_API_KEY") or "").strip()
    if len(env_override) >= 12:
        return env_override
    # Ordinary local test runs must not discover a paid gateway implicitly.
    if os.getenv("IB_LIVE_GATEWAY_FROM_CODEX_ENV") != "1":
        return None
    env_path = Path.home() / ".codex" / ".env"
    if not env_path.is_file():
        return None
    parsed = dotenv_values(env_path)
    key = str(parsed.get("AI_GATEWAY_API_KEY") or "").strip()
    return key if len(key) >= 12 else None


def test_live_gateway_key_is_never_discovered_without_opt_in(monkeypatch, tmp_path):
    monkeypatch.delenv("AI_GATEWAY_API_KEY", raising=False)
    monkeypatch.delenv("IB_LIVE_GATEWAY_FROM_CODEX_ENV", raising=False)
    monkeypatch.setattr(Path, "home", lambda: tmp_path)
    (tmp_path / ".codex").mkdir()
    (tmp_path / ".codex" / ".env").write_text("AI_GATEWAY_API_KEY=synthetic-test-only", encoding="utf-8")
    assert _try_load_live_gateway_api_key() is None
    monkeypatch.setenv("IB_LIVE_GATEWAY_FROM_CODEX_ENV", "1")
    assert _try_load_live_gateway_api_key() == "synthetic-test-only"
    monkeypatch.setenv("AI_GATEWAY_API_KEY", "explicit-fixture")
    assert _try_load_live_gateway_api_key() == "explicit-fixture"


def _load_live_gateway_api_key() -> str:
    key = _try_load_live_gateway_api_key()
    if not key:
        pytest.skip("Set AI_GATEWAY_API_KEY or explicitly opt in with IB_LIVE_GATEWAY_FROM_CODEX_ENV=1 for this live test")
    return key


def _self_hosted_defaults() -> ProfileDefaults:
    return ProfileDefaults(
        topology="self_hosted",
        storage_quota_bytes=None,
        object_store_backend="local_disk",
        security_tier="oss_local",
        daily_spend_fuse_cny=None,
        require_account=False,
        invite_code_optional=True,
        demo_readonly=True,
        dreaming_default_enabled=True,
        dreaming_requires_byok=False,
        device_relay_repo_daily_limit=None,
    )


def _strip_names_and_bigrams(text: str, project_names: tuple[str, ...]) -> set[str]:
    cleaned = str(text or "")
    for name in project_names:
        cleaned = re.sub(re.escape(name), " ", cleaned, flags=re.IGNORECASE)
    tokens: set[str] = set()
    for word in re.findall(r"[A-Za-z][A-Za-z0-9_.-]{2,32}", cleaned.lower()):
        tokens.add(f"w:{word}")
    han_only = "".join(re.findall(r"[\u4e00-\u9fff]+", cleaned))
    for i in range(max(0, len(han_only) - 1)):
        bg = han_only[i : i + 2]
        if bg not in {"项目", "系统", "我们", "什么", "如何", "怎么", "为什么", "当前", "这个", "如果", "没有", "需要"}:
            tokens.add(f"c2:{bg}")
    return tokens


def _jaccard_overlap(text_a: str, text_b: str, project_names: tuple[str, ...] = ("EdgeWssAgentHarness", "HighQpsClearingLedger")) -> float:
    set_a = _strip_names_and_bigrams(text_a, project_names)
    set_b = _strip_names_and_bigrams(text_b, project_names)
    union = set_a | set_b
    if not union:
        return 0.0
    return round(len(set_a & set_b) / len(union), 4)


def _assert_live_provenance(payload: dict[str, Any], label: str) -> None:
    assert payload.get("generation_mode") == "llm", f"{label} did not run in llm mode: {payload.get('degraded_reason')}"
    assert payload.get("degraded") is False, f"{label} marked degraded=True"
    assert payload.get("degraded_reason") is None, f"{label} unexpected degraded_reason"
    assert int(payload.get("tokens_used") or 0) > 0, f"{label} reported tokens_used <= 0"
    assert payload.get("model_id") == LIVE_GATEWAY_MODEL, f"{label} unexpected model_id={payload.get('model_id')}"


def _assert_degraded_provenance(payload: dict[str, Any], label: str) -> None:
    assert payload.get("generation_mode") == "degraded_no_llm", f"{label} missing degraded_no_llm"
    assert payload.get("degraded") is True, f"{label} missing degraded=True"
    assert payload.get("degraded_reason") == "NO_ACTIVE_LLM_CREDENTIALS", f"{label} wrong degraded_reason"
    assert int(payload.get("tokens_used") or 0) == 0, f"{label} expected tokens_used == 0"


async def _bind_workspace_live_byok(session, workspace_id: int, api_key: str) -> None:
    await save_llm_registry(
        {
            "version": 2,
            "providers": [
                {
                    "id": "volce-gateway",
                    "provider": "openai_compatible",
                    "name": "Volcengine OpenAI Gateway",
                    "base_url": LIVE_GATEWAY_BASE_URL,
                    "api_key": api_key,
                    "models": [{"model": LIVE_GATEWAY_MODEL, "enabled": True}],
                }
            ],
        },
        workspace_id=workspace_id,
        session=session,
        commit=False,
    )


async def _seed_project_a_edge_wss(session) -> tuple[Workspace, int, int]:
    ws = Workspace(
        slug=f"ws-edge-wss-{uuid4().hex[:8]}",
        name="EdgeWssWorkspace",
        is_demo=False,
        is_eval=True,
        target_role="AI Agent Runtime Architect",
        target_level="P7",
        preferences={"memory": {"edit_approval": "auto"}, "dreaming": {"enabled": True, "nightly_token_budget": 500_000}},
    )
    session.add(ws)
    await session.flush()

    card_payload = {
        "card_id": f"pc-edge-wss-{uuid4().hex[:6]}",
        "schema_version": "project-card.v1",
        "phase": "deep",
        "generated_at": "2026-12-11T00:00:00Z",
        "repo": {
            "name": "EdgeWssAgentHarness",
            "commit_sha": "a11ce001",
            "branch": "main",
            "languages": ["Python", "TypeScript"],
            "file_count": 68,
            "symbol_count": 410,
        },
        "summary": "Outbound WebSocket reverse-tunnel Agent harness keeping messages[0] and single generic tool call_local_plugin byte-constant for 94.2% Prefix KV Cache hit rate, paired with Tree-sitter AST symbol graph local retrieval.",
        "modules": [
            {
                "key": "wss_multiplexer",
                "name": "Outbound WSS RPC Multiplexer",
                "purpose": "Maintains outbound TLS WebSocket tunnel (/api/v1/devices/ws) with 18ms RTT heartbeat and zero inbound firewall exposure.",
                "paths": ["app/devices/ws_hub.py"],
                "dependencies": ["fastapi", "websockets"],
            },
            {
                "key": "prefix_kv_guard",
                "name": "Byte-Constant Toolset & Prefix KV Guard",
                "purpose": "Freezes top-level call_local_plugin tool schema while dynamically disclosing Tier-C local plugin schemas via describe_capabilities.",
                "paths": ["app/harness/local_plugin_tool.py"],
                "dependencies": ["pydantic"],
            },
            {
                "key": "treesitter_ast_index",
                "name": "Tree-sitter AST Symbol Subgraph Indexer",
                "purpose": "Extracts Python/TS symbol skeletons and Personalized PageRank slices locally in <=190ms without uploading raw repositories.",
                "paths": ["codekit/ast_graph.py"],
                "dependencies": ["tree_sitter", "sqlite_fts5"],
            },
        ],
        "decisions": [
            {
                "title": "Single constant call_local_plugin over dynamic per-plugin tool injection",
                "rationale": "Dynamic MCP tool lists mutate the OpenAI tools array mid-session and invalidate all upstream Prefix KV Cache blocks.",
                "tradeoff": "Requires one lazy describe_capabilities lookup turn before the first Tier-C plugin invocation.",
                "citations": [{"path": "app/harness/local_plugin_tool.py", "line_start": 18, "line_end": 64, "excerpt": "CONSTANT_LOCAL_PLUGIN_SCHEMA"}],
                "provenance": "repository_observation",
            }
        ],
        "weak_points": [
            {
                "claim": "In-process EdgeWsHub connection map requires sticky worker routing before multi-node horizontal scale-out",
                "kind": "CODE_OBSERVED",
                "followups": ["多实例网关如何路由设备连接？"],
                "evidence": [],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [
                {"dimension": "architecture", "status": "code_evidenced", "evidence_count": 3, "notes": ""},
                {"dimension": "scale_metrics", "status": "user_stated", "evidence_count": 1, "notes": ""},
            ],
            "score": 0.72,
            "gaps": [],
        },
        "answerability": {
            "question_count": 30,
            "answerable_count": 24,
            "rate": 0.80,
            "target_rate": 0.90,
            "passed": False,
            "gaps": [],
        },
        "authorship": {
            "available": True,
            "author_filter": "lead",
            "total_commits": 92,
            "matching_commits": 84,
            "commit_share": 0.91,
            "blame_lines_total": 2400,
            "blame_lines_authored": 2180,
            "blame_share": 0.91,
            "primary_paths": ["app/devices/ws_hub.py", "codekit/ast_graph.py"],
            "contributors": [{"author": "lead", "commits": 84}],
            "provenance": "repository_observation",
        },
        "risks": [
            {
                "kind": "reliability",
                "severity": "medium",
                "summary": "Laptop sleep disconnects outbound WSS mid-RPC, mitigated by short-transaction state commit and thick evidence pack fallback.",
                "provenance": "repository_observation",
            }
        ],
        "redaction_report": {"secrets_redacted_count": 0, "patterns_matched": [], "excerpts_included": 1, "max_excerpt_lines": 12, "byte_size": 1800},
        "provenance": "repository_observation",
    }
    imported = await import_project_card(session, ws, card_payload)
    proj_id = imported["project_id"]

    scan = ProjectScan(workspace_id=ws.id, project_id=proj_id, status="completed", commit_sha="a11ce001")
    session.add(scan)
    await session.flush()
    session.add(
        ProjectFinding(
            scan_id=scan.id,
            project_id=proj_id,
            workspace_id=ws.id,
            domain="architecture",
            level="core",
            title="Tree-sitter AST bounded slice extractor",
            detail="Parses function/class AST byte spans locally and scrubs .env/PEM patterns prior to WSS egress.",
            file_path="codekit/ast_graph.py",
            evidence_ref="ast_graph.py:L44-109",
        )
    )
    # Leave `scale_metrics` intentionally sparse via memory on latency/KV cache while keeping ownership/architecture rich
    session.add(
        MemoryItem(
            workspace_id=ws.id,
            mtype="ProjectDecision",
            content="我在 EdgeWssAgentHarness 实测 12 轮 ReAct 工具循环下 Prefix KV Cache 命中率达 94.2%，本地符号切片端到端 RTT P95 185ms。",
            tier=MemoryItem.TIER_LONG_TERM,
            source="user_statement",
            status=MemoryItem.STATUS_ACTIVE,
            meta={"project_id": proj_id, "dimension": "scale_metrics", "provenance": "user_statement"},
        )
    )
    jd = JdSource(
        workspace_id=ws.id,
        title="资深 AI Agent 基础设施架构师",
        company="字节跳动 Seed Infra",
        status="active",
        raw_text="",
        parsed={
            "requirements": [
                {"text": "精通长会话 Agent ReAct 工具编排与 Prefix KV Cache 命中率优化", "topic": "agent_kv_cache"},
                {"text": "具备边缘端到本地代码 AST 符号图检索与跨端安全隧道架构经验", "topic": "edge_ast_wss"},
                {"text": "大规模 Kubernetes GPU 推理集群 Triton 算子内核调优经验", "topic": "cuda_kernel"},
            ]
        },
    )
    session.add(jd)
    await session.flush()

    ctx = SimpleNamespace(workspace_id=ws.id, is_owner=True, is_demo=False, channel="web")
    deb = await run_debrief_action(
        "import_transcript",
        session,
        ctx,
        {
            "entry_type": "transcript",
            "company": "字节跳动",
            "role": "AI Agent 架构师",
            "round_label": "架构二面",
            "transcript": (
                "面试官：你们的本地插件接入是怎么避免破坏大模型长上下文缓存的？\n"
                "我：我们就是把本地工具统一收口到一个入口转发，具体缓存命中率和延迟数字我当时没展开讲。\n"
                "面试官：如果多台 API 实例部署，设备长连接落在不同进程怎么转发 RPC？\n"
                "我：这块我当时卡住了，不太清楚跨进程路由怎么优雅处理。"
            ),
        },
    )
    await session.flush()
    return ws, proj_id, int(deb["debrief_id"])


async def _seed_project_b_clearing_ledger(session) -> tuple[Workspace, int, int]:
    ws = Workspace(
        slug=f"ws-clearing-ledger-{uuid4().hex[:8]}",
        name="ClearingLedgerWorkspace",
        is_demo=False,
        is_eval=True,
        target_role="核心清结算分布式系统架构师",
        target_level="P7",
        preferences={"memory": {"edit_approval": "auto"}, "dreaming": {"enabled": True, "nightly_token_budget": 500_000}},
    )
    session.add(ws)
    await session.flush()

    card_payload = {
        "card_id": f"pc-clearing-{uuid4().hex[:6]}",
        "schema_version": "project-card.v1",
        "phase": "deep",
        "generated_at": "2026-12-11T00:00:00Z",
        "repo": {
            "name": "HighQpsClearingLedger",
            "commit_sha": "b22df999",
            "branch": "main",
            "languages": ["Go", "SQL", "Lua"],
            "file_count": 95,
            "symbol_count": 620,
        },
        "summary": "High-throughput double-entry payment clearing ledger using two-phase TCC transactional outbox, 64-bit Snowflake idempotency keys, 16-way hot-merchant sub-ledger shard splitting, and Redis Lua token-bucket channel rate limiting.",
        "modules": [
            {
                "key": "tcc_outbox",
                "name": "Two-Phase TCC Payment Outbox Coordinator",
                "purpose": "Coordinates Try freeze, Confirm debit/credit ledger posting, and Cancel reversal via SKIP LOCKED compensation workers.",
                "paths": ["pkg/tcc/coordinator.go"],
                "dependencies": ["postgresql", "pgx"],
            },
            {
                "key": "hot_shard_splitter",
                "name": "Hot-Merchant Sub-Account Shard Splitter",
                "purpose": "Splits topflash-sale merchant balance rows across 16 virtual sub-shards to eliminate row-lock contention, merging T+0 reconciliation.",
                "paths": ["pkg/ledger/hot_shard.go"],
                "dependencies": ["postgresql"],
            },
            {
                "key": "redis_lua_limiter",
                "name": "Redis Lua Atomic Bank-Channel Rate Limiter",
                "purpose": "Executes single-roundtrip Lua sliding token bucket per acquiring bank channel to prevent upstream gateway blacklisting.",
                "paths": ["pkg/ratelimit/channel_bucket.lua"],
                "dependencies": ["redis_cluster"],
            },
        ],
        "decisions": [
            {
                "title": "16-way virtual sub-ledger sharding for hot merchant accounts",
                "rationale": "Single merchant row UPDATE serialized above 3,200 TPS under flash-sale traffic; sharding pushed clearing throughput to 48,000 TPS.",
                "tradeoff": "Real-time exact merchant balance query requires summing 16 sub-ledger rows and handling sub-shard overdraft borrowing.",
                "citations": [{"path": "pkg/ledger/hot_shard.go", "line_start": 30, "line_end": 98, "excerpt": "shardSlot := snowflakeID & 0x0F"}],
                "provenance": "repository_observation",
            }
        ],
        "weak_points": [
            {
                "claim": "Cross-currency FX netting batch still relies on single-region primary DB cut-off window at 00:05 UTC+8",
                "kind": "CODE_OBSERVED",
                "followups": ["跨币种日切窗口如何零停机？"],
                "evidence": [],
                "provenance": "repository_observation",
            }
        ],
        "coverage": {
            "dimensions": [
                {"dimension": "architecture", "status": "code_evidenced", "evidence_count": 3, "notes": ""},
                {"dimension": "scale_metrics", "status": "user_stated", "evidence_count": 1, "notes": ""},
            ],
            "score": 0.75,
            "gaps": [],
        },
        "answerability": {
            "question_count": 30,
            "answerable_count": 25,
            "rate": 0.83,
            "target_rate": 0.90,
            "passed": False,
            "gaps": [],
        },
        "authorship": {
            "available": True,
            "author_filter": "lead",
            "total_commits": 140,
            "matching_commits": 122,
            "commit_share": 0.87,
            "blame_lines_total": 4200,
            "blame_lines_authored": 3650,
            "blame_share": 0.87,
            "primary_paths": ["pkg/tcc/coordinator.go", "pkg/ledger/hot_shard.go"],
            "contributors": [{"author": "lead", "commits": 122}],
            "provenance": "repository_observation",
        },
        "risks": [
            {
                "kind": "consistency",
                "severity": "high",
                "summary": "Clock drift >5ms across clearing nodes triggers Snowflake sequence spin-wait and strict merchant_id+biz_seq unique fallback.",
                "provenance": "repository_observation",
            }
        ],
        "redaction_report": {"secrets_redacted_count": 0, "patterns_matched": [], "excerpts_included": 1, "max_excerpt_lines": 12, "byte_size": 1950},
        "provenance": "repository_observation",
    }
    imported = await import_project_card(session, ws, card_payload)
    proj_id = imported["project_id"]

    scan = ProjectScan(workspace_id=ws.id, project_id=proj_id, status="completed", commit_sha="b22df999")
    session.add(scan)
    await session.flush()
    session.add(
        ProjectFinding(
            scan_id=scan.id,
            project_id=proj_id,
            workspace_id=ws.id,
            domain="architecture",
            level="core",
            title="TCC悬挂与空回滚防御状态表",
            detail="Inserts CANCEL_TOMBSTONE record on empty Cancel to reject late-arriving Try RPC packets deterministically.",
            file_path="pkg/tcc/coordinator.go",
            evidence_ref="coordinator.go:L112-176",
        )
    )
    session.add(
        MemoryItem(
            workspace_id=ws.id,
            mtype="ProjectDecision",
            content="我在 HighQpsClearingLedger 大促压测实测热点商户拆分为 16 个虚拟子户后，清结算峰值达到 48,000 TPS，入账 P99 延迟从 210ms 降至 14ms，全年零资损。",
            tier=MemoryItem.TIER_LONG_TERM,
            source="user_statement",
            status=MemoryItem.STATUS_ACTIVE,
            meta={"project_id": proj_id, "dimension": "scale_metrics", "provenance": "user_statement"},
        )
    )
    jd = JdSource(
        workspace_id=ws.id,
        title="核心支付清结算分布式架构师",
        company="蚂蚁国际 Payment Core",
        status="active",
        raw_text="",
        parsed={
            "requirements": [
                {"text": "精通高并发复式记账账本、热点账户拆分子户与无资损 TCC 分布式事务设计", "topic": "tcc_hot_account"},
                {"text": "熟悉分布式唯一幂等号生成（Snowflake）与银行渠道 Redis Lua 原子限流保护", "topic": "idempotency_lua"},
                {"text": "具备跨境多币种 SWIFT 实时外汇做市定价算法研发经验", "topic": "fx_market_making"},
            ]
        },
    )
    session.add(jd)
    await session.flush()

    ctx = SimpleNamespace(workspace_id=ws.id, is_owner=True, is_demo=False, channel="web")
    deb = await run_debrief_action(
        "import_transcript",
        session,
        ctx,
        {
            "entry_type": "transcript",
            "company": "蚂蚁国际",
            "role": "清结算架构师",
            "round_label": "技术终面",
            "transcript": (
                "面试官：秒杀大促时头部大商户单账户行锁冲突打满数据库，你们怎么解决的？\n"
                "我：我们做了账户拆分来缓解锁竞争，但具体拆了几个子户、TPS 提升多少和跨子户扣款细节我忘了提。\n"
                "面试官：如果跨币种汇兑日切时出现跨洋主备复制延迟，怎么保证零停机轧差？\n"
                "我：这题我当时卡壳了，不知道怎么在不停写的情况下做跨区多币种轧差。"
            ),
        },
    )
    await session.flush()
    return ws, proj_id, int(deb["debrief_id"])


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_all_6_modules_live_llm_grounding_and_counterfactual_sensitivity(db_session, secrets_key, monkeypatch) -> None:
    """Execute all 6 rewritten modules against live `deepseek-v4-flash` across Project A vs Project B."""
    from app.ai.memory.long_term import dreaming
    from app.domains.learning import dream_report

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    monkeypatch.setattr(dream_report, "get_profile_defaults", _self_hosted_defaults)

    live_api_key = _load_live_gateway_api_key()
    ws_a, proj_a_id, deb_a_id = await _seed_project_a_edge_wss(db_session)
    ws_b, proj_b_id, deb_b_id = await _seed_project_b_clearing_ledger(db_session)

    # Bind BYOK inside uncommitted transaction to verify transaction-safe workspace LLM resolution!
    await _bind_workspace_live_byok(db_session, ws_a.id, live_api_key)
    await _bind_workspace_live_byok(db_session, ws_b.id, live_api_key)
    await db_session.flush()

    bundle_a = await collect_project_evidence_bundle(db_session, ws_a.id, proj_a_id)
    bundle_b = await collect_project_evidence_bundle(db_session, ws_b.id, proj_b_id)
    valid_refs_a = set(bundle_a["evidence_refs"])
    valid_refs_b = set(bundle_b["evidence_refs"])

    # 1. Module 1: generate_project_narratives
    narr_a = await generate_project_narratives(db_session, ws_a.id, proj_a_id)
    narr_b = await generate_project_narratives(db_session, ws_b.id, proj_b_id)
    _assert_live_provenance(narr_a, "narratives_A")
    _assert_live_provenance(narr_b, "narratives_B")
    for tier in ("one_min", "three_min", "ten_min"):
        assert set(narr_a[tier]["evidence_refs"]) <= valid_refs_a and len(narr_a[tier]["evidence_refs"]) >= 1
        assert set(narr_b[tier]["evidence_refs"]) <= valid_refs_b and len(narr_b[tier]["evidence_refs"]) >= 1
    narr_text_a = " ".join(narr_a[t]["script"] for t in ("one_min", "three_min", "ten_min"))
    narr_text_b = " ".join(narr_b[t]["script"] for t in ("one_min", "three_min", "ten_min"))
    j_narr = _jaccard_overlap(narr_text_a, narr_text_b)
    assert j_narr < 0.25, f"Narratives counterfactual Jaccard too high: {j_narr}"

    # 2. Module 2: generate_followup_bank_30
    bank_a = await generate_followup_bank_30(db_session, ws_a.id, proj_a_id)
    bank_b = await generate_followup_bank_30(db_session, ws_b.id, proj_b_id)
    _assert_live_provenance(bank_a, "bank30_A")
    _assert_live_provenance(bank_b, "bank30_B")
    assert len(bank_a["questions"]) == 30 and len(bank_b["questions"]) == 30
    for q in bank_a["questions"]:
        assert set(q["evidence_anchors"]) <= valid_refs_a
    for q in bank_b["questions"]:
        assert set(q["evidence_anchors"]) <= valid_refs_b
    bank_text_a = " ".join(q["question"] for q in bank_a["questions"])
    bank_text_b = " ".join(q["question"] for q in bank_b["questions"])
    j_bank = _jaccard_overlap(bank_text_a, bank_text_b)
    assert j_bank < 0.25, f"30-Q follow-up bank counterfactual Jaccard too high: {j_bank}"

    # 3. Module 3: intake_start_handler & run_cold_start_flow
    ctx_a = SimpleNamespace(workspace_id=ws_a.id, project_id=proj_a_id, is_owner=True, is_demo=False, channel="web")
    ctx_b = SimpleNamespace(workspace_id=ws_b.id, project_id=proj_b_id, is_owner=True, is_demo=False, channel="web")
    intake_a = await intake_start_handler(db_session, ctx_a, IntakeStartArgs(project_id=proj_a_id))
    intake_b = await intake_start_handler(db_session, ctx_b, IntakeStartArgs(project_id=proj_b_id))
    _assert_live_provenance(intake_a, "intake_start_A")
    _assert_live_provenance(intake_b, "intake_start_B")
    assert 1 <= len(intake_a["questions"]) <= 5 and 1 <= len(intake_b["questions"]) <= 5

    cold_a = await run_cold_start_flow(db_session, ws_a.id, project_id=proj_a_id)
    cold_b = await run_cold_start_flow(db_session, ws_b.id, project_id=proj_b_id)
    _assert_live_provenance(cold_a, "cold_start_A")
    _assert_live_provenance(cold_b, "cold_start_B")
    assert len(cold_a["quick_mock_questions"]) == 8 and len(cold_b["quick_mock_questions"]) == 8
    jd_a = await db_session.scalar(select(JdSource).where(JdSource.workspace_id == ws_a.id))
    jd_b = await db_session.scalar(select(JdSource).where(JdSource.workspace_id == ws_b.id))
    allowed_cold_a = valid_refs_a | {f"JdSource:{jd_a.id}"}
    allowed_cold_b = valid_refs_b | {f"JdSource:{jd_b.id}"}
    for q in cold_a["quick_mock_questions"]:
        assert set(q.get("evidence_anchors") or ()) <= allowed_cold_a
    for q in cold_b["quick_mock_questions"]:
        assert set(q.get("evidence_anchors") or ()) <= allowed_cold_b
    intake_text_a = " ".join(q["question"] for q in intake_a["questions"]) + " " + " ".join(
        q["question"] for q in cold_a["quick_mock_questions"]
    )
    intake_text_b = " ".join(q["question"] for q in intake_b["questions"]) + " " + " ".join(
        q["question"] for q in cold_b["quick_mock_questions"]
    )
    j_intake = _jaccard_overlap(intake_text_a, intake_text_b)
    assert j_intake < 0.25, f"Intake reverse-interview counterfactual Jaccard too high: {j_intake}"

    # 4. Module 4: run_debrief_action("audit")
    cards_a = list((await db_session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == ws_a.id))).all())
    mems_a = list((await db_session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == ws_a.id, MemoryItem.status == MemoryItem.STATUS_ACTIVE))).all())
    snip_refs_a = {s["ref"] for s in collect_evidence_snippets(cards_a, mems_a)}

    cards_b = list((await db_session.scalars(select(ProjectCard).where(ProjectCard.workspace_id == ws_b.id))).all())
    mems_b = list((await db_session.scalars(select(MemoryItem).where(MemoryItem.workspace_id == ws_b.id, MemoryItem.status == MemoryItem.STATUS_ACTIVE))).all())
    snip_refs_b = {s["ref"] for s in collect_evidence_snippets(cards_b, mems_b)}

    deb_audit_a = await run_debrief_action("audit", db_session, ctx_a, {"debrief_id": deb_a_id})
    deb_audit_b = await run_debrief_action("audit", db_session, ctx_b, {"debrief_id": deb_b_id})
    _assert_live_provenance(deb_audit_a, "debrief_audit_A")
    _assert_live_provenance(deb_audit_b, "debrief_audit_B")
    for it in deb_audit_a["audit_items"]:
        assert {lnk["ref"] for lnk in it["evidence_links"]} <= snip_refs_a
        if it["color"] in ("yellow", "red"):
            assert len(it["script_90s"].strip()) >= 30
    for it in deb_audit_b["audit_items"]:
        assert {lnk["ref"] for lnk in it["evidence_links"]} <= snip_refs_b
        if it["color"] in ("yellow", "red"):
            assert len(it["script_90s"].strip()) >= 30
    deb_text_a = " ".join(f"{it['reason']} {it['script_90s']}" for it in deb_audit_a["audit_items"])
    deb_text_b = " ".join(f"{it['reason']} {it['script_90s']}" for it in deb_audit_b["audit_items"])
    j_debrief = _jaccard_overlap(deb_text_a, deb_text_b)
    assert j_debrief < 0.25, f"Debrief 90s rewrites counterfactual Jaccard too high: {j_debrief}"

    # 5. Module 5: build_jd_battleground_card
    jd_card_a = await build_jd_battleground_card(db_session, ws_a.id)
    jd_card_b = await build_jd_battleground_card(db_session, ws_b.id)
    _assert_live_provenance(jd_card_a, "jd_battleground_A")
    _assert_live_provenance(jd_card_b, "jd_battleground_B")
    allowed_jd_a = set(jd_card_a["allowed_evidence_refs"])
    allowed_jd_b = set(jd_card_b["allowed_evidence_refs"])
    for zone_key in ("green_home", "yellow_defense", "red_danger"):
        for item in jd_card_a[zone_key]:
            assert set(item.get("evidence_refs") or ()) <= allowed_jd_a
        for item in jd_card_b[zone_key]:
            assert set(item.get("evidence_refs") or ()) <= allowed_jd_b
    jd_reasons_a = " ".join(
        it["reason"] for z in ("green_home", "yellow_defense", "red_danger") for it in jd_card_a[z]
    )
    jd_reasons_b = " ".join(
        it["reason"] for z in ("green_home", "yellow_defense", "red_danger") for it in jd_card_b[z]
    )
    j_battleground = _jaccard_overlap(jd_reasons_a, jd_reasons_b)
    assert j_battleground < 0.25, f"JD battleground reasons counterfactual Jaccard too high: {j_battleground}"

    # 6. Module 6: run_dream_for_workspace / run_workspace_dream
    dream_a = await run_dream_for_workspace(db_session, ws_a, force=True)
    dream_b = await run_dream_for_workspace(db_session, ws_b, force=True)
    _assert_live_provenance(dream_a, "dreaming_A")
    _assert_live_provenance(dream_b, "dreaming_B")
    assert dream_a["requires_user_confirmation"] is False and dream_a["tool_invocation_id"] is None
    assert dream_b["requires_user_confirmation"] is False and dream_b["tool_invocation_id"] is None
    dream_valid_a = {f"ProjectCard:{c.card_id}" for c in cards_a} | {f"Memory:{m.id}" for m in mems_a}
    dream_valid_b = {f"ProjectCard:{c.card_id}" for c in cards_b} | {f"Memory:{m.id}" for m in mems_b}
    for d in dream_a["pregenerated_retest_drafts"]:
        assert d["evidence_ref"] in dream_valid_a
    for d in dream_b["pregenerated_retest_drafts"]:
        assert d["evidence_ref"] in dream_valid_b
    dream_text_a = (
        dream_a["dream_summary"]
        + " "
        + " ".join(d["question_stem"] for d in dream_a["pregenerated_retest_drafts"])
        + " "
        + str((dream_a["pregenerated_podcast_script"] or {}).get("script_text") or "")
    )
    dream_text_b = (
        dream_b["dream_summary"]
        + " "
        + " ".join(d["question_stem"] for d in dream_b["pregenerated_retest_drafts"])
        + " "
        + str((dream_b["pregenerated_podcast_script"] or {}).get("script_text") or "")
    )
    j_dream = _jaccard_overlap(dream_text_a, dream_text_b)
    assert j_dream < 0.25, f"Dreaming synthesis counterfactual Jaccard too high: {j_dream}"

    print(
        f"\n[WAVE3_LIVE_METRICS] jaccard={{narratives:{j_narr}, bank30:{j_bank}, intake:{j_intake}, "
        f"debrief:{j_debrief}, jd_battleground:{j_battleground}, dreaming:{j_dream}}} "
        f"tokens_A={{narr:{narr_a['tokens_used']}, bank30:{bank_a['tokens_used']}, intake:{intake_a['tokens_used']}, "
        f"debrief:{deb_audit_a['tokens_used']}, jd:{jd_card_a['tokens_used']}, dream:{dream_a['tokens_used']}}}",
        flush=True,
    )


@pytest.mark.asyncio
@pytest.mark.usefixtures("self_hosted_source_runtime")
async def test_keyless_no_silent_fallback_silent_dreaming_conflict_and_podcast_nl_workflow(
    db_session, secrets_key, monkeypatch
) -> None:
    """Verify explicit `degraded_no_llm` across all 6 modules when keyless, silent dreaming gates, and Podcast NL plugin."""
    from app.ai.memory.long_term import dreaming
    from app.domains.learning import dream_report

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    monkeypatch.setattr(dream_report, "get_profile_defaults", _self_hosted_defaults)

    ws_keyless, proj_id, deb_id = await _seed_project_a_edge_wss(db_session)
    ctx = SimpleNamespace(workspace_id=ws_keyless.id, project_id=proj_id, is_owner=True, is_demo=False, channel="web")

    # 1. All 6 modules in keyless workspace MUST explicitly report generation_mode="degraded_no_llm" & degraded=True
    narr = await generate_project_narratives(db_session, ws_keyless.id, proj_id)
    bank = await generate_followup_bank_30(db_session, ws_keyless.id, proj_id)
    intake = await intake_start_handler(db_session, ctx, IntakeStartArgs(project_id=proj_id))
    cold = await run_cold_start_flow(db_session, ws_keyless.id, project_id=proj_id)
    deb_audit = await run_debrief_action("audit", db_session, ctx, {"debrief_id": deb_id})
    jd_card = await build_jd_battleground_card(db_session, ws_keyless.id)
    dream_routine = await run_workspace_dream(db_session, ws_keyless, force=True)

    for label, res in (
        ("narratives", narr),
        ("bank30", bank),
        ("intake", intake),
        ("cold_start", cold),
        ("debrief", deb_audit),
        ("jd_battleground", jd_card),
        ("dreaming", dream_routine),
    ):
        _assert_degraded_provenance(res, label)

    # Routine auto dreaming has requires_user_confirmation == False
    assert dream_routine["requires_user_confirmation"] is False
    assert dream_routine["tool_invocation_id"] is None

    # Major factual conflict (`requires_disambiguation=True`) triggers confirmation proposal even in auto mode!
    now = datetime.now(timezone.utc)
    db_session.add_all(
        [
            MemoryItem(
                workspace_id=ws_keyless.id,
                mtype="ProjectDecision",
                content="清结算主库采用 PostgreSQL 同步流复制。",
                slot_key="core_db_arch",
                status=MemoryItem.STATUS_ACTIVE,
                freshness="CURRENT",
                confirmed_at=now - timedelta(days=3),
            ),
            MemoryItem(
                workspace_id=ws_keyless.id,
                mtype="ProjectDecision",
                content="清结算主库采用 TiDB 跨机房 Raft 分布式存储。",
                slot_key="core_db_arch",
                status=MemoryItem.STATUS_ACTIVE,
                freshness="CURRENT",
                confirmed_at=now - timedelta(hours=1),
                meta={"requires_disambiguation": True},
            ),
        ]
    )
    await db_session.flush()
    dream_conflict = await run_workspace_dream(db_session, ws_keyless, force=True)
    assert dream_conflict["requires_user_confirmation"] is True
    assert "major_factual_conflict" in dream_conflict["confirmation_reasons"]
    assert dream_conflict["tool_invocation_id"] is not None

    # 2. Podcast NL Workflow (`commute_podcast` in HarnessRegistry) — both keyless & live-LLM dual-host
    reg = bootstrap_all_plugins(reset=True)
    assert reg.has_plugin("podcast")
    wf = reg.workflows.get("commute_podcast")
    assert wf is not None and {"synthesize", "list"} <= set(wf.actions.keys())

    synth_op = wf.actions["synthesize"]
    pod_preview = await synth_op.handler(
        db_session,
        ctx,
        synth_op.args_model(topic="Outbound WSS 断线重连与 KV Cache 保活", host_mode="dual", language="zh"),
    )
    assert pod_preview["ok"] is False and not pod_preview.get("draft_receipt")
    assert pod_preview["saved_to_bank"] is False
    assert pod_preview["requires_bank_confirmation"] is False
    assert pod_preview["client_effects"] == []
    _assert_degraded_provenance(pod_preview, "podcast_degraded_preview")

    pod_degraded = await synth_op.handler(
        db_session,
        ctx,
        synth_op.args_model(
            topic="Outbound WSS 断线重连与 KV Cache 保活",
            host_mode="dual",
            language="zh",
            confirm_save_question=True,
        ),
    )
    assert pod_degraded["ok"] is False and not pod_degraded.get("draft_receipt")
    assert pod_degraded["saved_to_bank"] is False and pod_degraded["episode_id"] is None
    _assert_degraded_provenance(pod_degraded, "podcast_degraded")
    assert pod_degraded["client_effects"] == []

    # Live-LLM dual-host commute podcast synthesis (runs whenever live gateway credential is available)
    live_api_key = _try_load_live_gateway_api_key()
    if live_api_key:
        await _bind_workspace_live_byok(db_session, ws_keyless.id, live_api_key)
        await db_session.flush()
        pod_live = await synth_op.handler(
            db_session,
            ctx,
            synth_op.args_model(
                topic="Tree-sitter 符号切片与单工具前缀缓存命中率",
                host_mode="dual",
                language="zh",
                confirm_save_question=True,
            ),
        )
        assert pod_live["ok"] is True
        _assert_live_provenance(pod_live, "podcast_live")
        assert pod_live["host_mode"] == "dual"
        assert pod_live["client_effects"] == [{"type": "refresh_podcasts"}]
        assert len(pod_live["script"]) >= 80

        list_op = wf.actions["list"]
        listed = await list_op.handler(db_session, ctx, list_op.args_model(limit=10))
        assert listed["ok"] is True and listed["total_count"] == 1
        assert any(it["id"] == pod_live["episode_id"] and it["host_mode"] == "dual" for it in listed["items"])
    else:
        list_op = wf.actions["list"]
        listed = await list_op.handler(db_session, ctx, list_op.args_model(limit=10))
        assert listed["ok"] is True and listed["total_count"] == 0


@pytest.mark.asyncio
async def test_feynman_chat_and_retake_never_elevate_skill_state_mastery(db_session) -> None:
    """Lock strict grading isolation: daily Feynman companion turns NEVER elevate SkillState mastery."""
    from app.api.v1.twin import RetakeBody, post_coach_retake

    ws = Workspace(slug=f"ws-grading-iso-{uuid4().hex[:8]}", name="GradingIsolationWS", is_demo=False)
    db_session.add(ws)
    await db_session.flush()

    skill = Skill(key=f"agent-harness-{uuid4().hex[:6]}", name="Agent Harness Architecture")
    db_session.add(skill)
    await db_session.flush()
    db_session.add(
        WorkspaceSkill(
            workspace_id=ws.id,
            skill_id=skill.id,
            key=skill.key,
            name=skill.name,
            target_level=3.0,
        )
    )
    ss = SkillState(
        workspace_id=ws.id,
        skill_id=skill.id,
        estimated_level=1.6,
        confidence=0.3,
        evidence_coverage=1,
        status=SkillState.STATUS_BELOW_TARGET,
    )
    db_session.add(ss)

    sess = StudySession(workspace_id=ws.id, title="Feynman Companion Study", status="active", active_mode="free")
    db_session.add(sess)
    await db_session.flush()

    # 1. Companion study chat messages + retake practice + non-official / assisted evidence
    db_session.add_all(
        [
            StudyMessage(
                session_id=sess.id,
                request_id=f"req-u-{uuid4().hex[:8]}",
                role="user",
                content="我已经彻底搞懂 Prefix KV Cache 和 Outbox fencing token 的全部细节了！",
                status="completed",
                action="chat",
            ),
            StudyMessage(
                session_id=sess.id,
                request_id=f"req-a-{uuid4().hex[:8]}",
                role="assistant",
                content="讲得非常清晰！你的类比和边界分析完全正确。",
                status="completed",
                action="chat",
            ),
            Evidence(
                short_code=f"EV-CHAT-{uuid4().hex[:6]}",
                workspace_id=ws.id,
                skill_id=skill.id,
                kind="STUDY_CHAT",
                title="Feynman companion praise",
                detail="High quality explanation in companion chat",
                grade="VERIFIED",
                support=0.95,
                meta={"assessed": True, "score": 5.0, "max_points": 5.0},
            ),
            Evidence(
                short_code=f"EV-PRAC-{uuid4().hex[:6]}",
                workspace_id=ws.id,
                skill_id=skill.id,
                kind="EXAM_ANSWER",
                title="Practice assisted answer",
                detail="5/5 with hint",
                grade="VERIFIED",
                support=0.9,
                meta={
                    "assessed": True,
                    "assessment_mode": "PRACTICE",
                    "independent": False,
                    "assistance": {"hint_used": True},
                    "question_id": 1,
                    "canonical_question_id": 1,
                    "exam_id": 1,
                    "exam_question_id": 1,
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "score": 5.0,
                    "max_points": 5.0,
                },
            ),
        ]
    )
    await db_session.flush()

    retake_res = await post_coach_retake(
        RetakeBody(
            session_id=sess.id,
            question="Explain Prefix KV Cache invariance",
            user_answer="保持 messages[0] 与顶层工具列表字节恒定，动态协议走延迟加载。",
            covered_mode=False,
            content_points=["字节恒定前缀", "延迟披露工具 Schema"],
            evidence_anchors=["ProjectCard:edge#summary"],
        ),
        session=db_session,
        ws=ws,
    )
    assert retake_res["skill_state_mutated"] is False

    states_after_chat = await recompute_skill_states(db_session, ws.id)
    target_state = next(s for s in states_after_chat if s.skill_id == skill.id)
    assert target_state.status not in (SkillState.STATUS_MEETS_TARGET, SkillState.STATUS_ABOVE_TARGET)
    assert target_state.status == SkillState.STATUS_UNKNOWN

    # 2. Only >= 3 independent unassisted official EXAM_ANSWER observations can promote SkillState mastery!
    exam = Exam(
        workspace_id=ws.id,
        title="Official Unassisted Retest",
        kind=Exam.KIND_DIAGNOSIS,
        status=Exam.STATUS_COMPLETED,
        score=92.0,
        total_points=15.0,
        gained_points=14.0,
    )
    db_session.add(exam)
    await db_session.flush()

    now = datetime.now(timezone.utc)
    for idx in range(1, 4):
        q = Question(
            workspace_id=ws.id,
            short_code=f"Q-ISO-{idx}-{uuid4().hex[:4]}",
            title=f"Independent Assessment Q{idx}",
            qtype="open",
            topic="agent_harness",
            skill_id=skill.id,
            answer_html="<p>Reference</p>",
        )
        db_session.add(q)
        await db_session.flush()
        eq = ExamQuestion(exam_id=exam.id, question_id=q.id, order_no=idx)
        db_session.add(eq)
        await db_session.flush()
        db_session.add(
            Evidence(
                short_code=f"EV-OFF-{exam.id}-{idx}",
                workspace_id=ws.id,
                skill_id=skill.id,
                kind="EXAM_ANSWER",
                title=f"Official Q{idx}",
                detail="4.8/5.0 unassisted",
                grade="VERIFIED",
                support=0.7,
                occurred_at=now,
                meta={
                    "assessed": True,
                    "assessment_mode": "OFFICIAL",
                    "independent": True,
                    "assistance": {},
                    "question_id": q.id,
                    "canonical_question_id": q.id,
                    "exam_id": exam.id,
                    "exam_question_id": eq.id,
                    "judge_version": "judge-v2",
                    "validation_status": "VALID",
                    "calibration_status": "CALIBRATED",
                    "qtype": "open",
                    "score": 4.8,
                    "max_points": 5.0,
                },
            )
        )
    await db_session.flush()

    states_after_official = await recompute_skill_states(db_session, ws.id)
    promoted = next(s for s in states_after_official if s.skill_id == skill.id)
    assert promoted.status in (SkillState.STATUS_MEETS_TARGET, SkillState.STATUS_ABOVE_TARGET)
    assert promoted.estimated_level is not None and promoted.estimated_level >= 4.0
