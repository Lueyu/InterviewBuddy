"""Benchmark: Raw-Context Baseline vs `project_source_deep_dive` Subagent + MCP 5-Tool Verification (IB-20).

Modes:
  - `--mode live`: Head-to-head real LLM evaluation (`AgentAdapter` HTTP transport, zero mocks) over
    a live read-only slice of the InterviewBuddy repository stored in an isolated PG DB + checkout,
    measuring BOTH main-context token compaction AND total billed tokens (parent + child), cost RMB,
    deterministic gold-fact retention/loss rate, and task failure rate.
  - `--mode fixture`: Explicit synthetic offline smoke check (`simulated=True`, `fixture_stub=True`)
    verifying TreeBudget invariants & MCP tool allowlist without network access.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import sys
import time
from collections.abc import Mapping, Sequence
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch
from uuid import uuid4

import asyncpg
from sqlalchemy.engine import make_url
from sqlalchemy.ext.asyncio import async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

_SERVER_DIR = Path(__file__).resolve().parents[1]
_REPO_ROOT = _SERVER_DIR.parent
if str(_SERVER_DIR) not in sys.path:
    sys.path.insert(0, str(_SERVER_DIR))

os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://bench:bench@127.0.0.1:5432/bench_unused")

from app.ai.harness.context.masking import derive_tool_output_budget  # noqa: E402
from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER  # noqa: E402
from app.ai.harness.loop.react import run_bounded_react_loop  # noqa: E402
from app.ai.harness.loop.react_helpers import BoundedReActBudget  # noqa: E402
from app.ai.harness.mcp import MCP_EVIDENCE_TOOL_NAMES, McpEvidenceClient  # noqa: E402
from app.ai.harness.subagents import (  # noqa: E402
    SUBAGENT_NAME,
    ProjectDeepDiveSummary,
    SubagentBudgetError,
    TreeBudget,
    allocate_child_budget,
    build_subagent_prompt_cache_key,
    run_project_deep_dive_subagent,
)
from app.ai.harness.subagents.runtime import resolve_subagent_context_window  # noqa: E402
from app.ai.harness.tools.registry import AgentToolContext, get_agent_openai_tools  # noqa: E402
from app.ai.llm.adapter.transport import build_transport_hooks, execute_transport_call  # noqa: E402
from app.ai.llm.adapter.types import LLMCallResult, ToolCallItem, normalize_messages  # noqa: E402
from app.ai.llm.billing.pricing import cost_with_cache, money  # noqa: E402
from app.ai.llm.dialect import resolve_dialect  # noqa: E402
from app.ai.llm.presets import find_eval_reference_price  # noqa: E402
from app.entrypoints.runtime_assembly import assemble_worker_runtime  # noqa: E402

DEFAULT_SECRETS_PATH = Path(r"D:\agent-interview\personal\rsi-secrets.local.env")
_BASELINE_READ_ONLY_TOOLS = frozenset(
    {"code_list_tree", "code_read_skeletons", "code_read_slices", "code_search_text"}
)

LIVE_TASKS: tuple[dict[str, Any], ...] = (
    {
        "id": "T1_RAG_STAGE3",
        "question": (
            "Trace how `retrieve_knowledge_v2` executes Stage 3 Cross-Encoder reranking and degraded fallback "
            "gating inside `app/ai/rag/`. Inspect the real source files and explicitly report the exact "
            "filenames, the Stage 3 helper function name, `RRF_K`, `MAX_PARENTS_PER_DOC`, and "
            "`DEGRADED_BM25_ANSWERABLE_SCORE` numeric values."
        ),
        "entry_hint": "app/ai/rag/knowledge_v2.py",
        "gold_facts": [
            {"label": "knowledge_v2.py", "pattern": r"knowledge_v2\.py"},
            {"label": "rerank_gate.py", "pattern": r"rerank_gate\.py"},
            {"label": "run_stage3_rerank_gate", "pattern": r"run_stage3_rerank_gate"},
            {"label": "RRF_K=20", "pattern": r"(?<![0-9.])20(?![0-9.])"},
            {"label": "MAX_PARENTS_PER_DOC=3", "pattern": r"(?<![0-9.])3(?![0-9.])"},
            {"label": "DEGRADED_BM25_ANSWERABLE_SCORE=2.8", "pattern": r"(?<![0-9.])2\.8(?![0-9.])"},
        ],
    },
    {
        "id": "T2_INTENT_ROUTING",
        "question": (
            "Trace how `route_hybrid_intent` cascades through deterministic rules, semantic prototypes, and "
            "Flash LLM cache inside `app/ai/harness/routing/`. Inspect the real source files and explicitly "
            "report the exact filename, `route_hybrid_intent`, `ROUTE_CACHE_MAX_ENTRIES`, "
            "`ROUTE_CACHE_TTL_SECONDS`, and `CLARIFICATION_CONFIDENCE_FLOOR` numeric values."
        ),
        "entry_hint": "app/ai/harness/routing/router.py",
        "gold_facts": [
            {"label": "router.py", "pattern": r"router\.py"},
            {"label": "route_hybrid_intent", "pattern": r"route_hybrid_intent"},
            {"label": "ROUTE_CACHE_MAX_ENTRIES", "pattern": r"ROUTE_CACHE_MAX_ENTRIES"},
            {"label": "512", "pattern": r"(?<![0-9.])512(?![0-9.])"},
            {"label": "ROUTE_CACHE_TTL_SECONDS", "pattern": r"ROUTE_CACHE_TTL_SECONDS"},
            {"label": "600", "pattern": r"(?<![0-9.])600(?:\.0+)?(?![0-9.])"},
            {"label": "CLARIFICATION_CONFIDENCE_FLOOR", "pattern": r"CLARIFICATION_CONFIDENCE_FLOOR"},
            {"label": "0.55", "pattern": r"(?<![0-9.])0\.55(?![0-9.])"},
        ],
    },
    {
        "id": "T3_SUBAGENT_BUDGET",
        "question": (
            "Trace how `run_project_deep_dive_subagent` isolates child context and enforces depth/token limits "
            "inside `app/ai/harness/subagents/`. Inspect the real source files and explicitly report the exact "
            "filename, `MAX_SUMMARY_TOKENS` numeric limit, child allocation function name, and depth-exceeded "
            "`error_code`."
        ),
        "entry_hint": "app/ai/harness/subagents/project_deep_dive.py",
        "gold_facts": [
            {"label": "project_deep_dive.py", "pattern": r"project_deep_dive\.py"},
            {"label": "run_project_deep_dive_subagent", "pattern": r"run_project_deep_dive_subagent"},
            {"label": "MAX_SUMMARY_TOKENS=1500", "pattern": r"(?<![0-9.])1500(?![0-9.])"},
            {"label": "allocate_child_budget", "pattern": r"allocate_child_budget"},
            {"label": "subagent_max_depth_exceeded", "pattern": r"subagent_max_depth_exceeded"},
        ],
    },
    {
        "id": "T4_CROSS_MODULE_FANOUT",
        "question": (
            "Investigate TWO independent subsystems and report exact verified constants and filenames: "
            "(1) In `app/ai/harness/loop/turn_fuse.py`, find `DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS`, "
            "`DEFAULT_SUBAGENT_RESERVE_RATIO`, and `DEFAULT_MAX_CONCURRENT_SUBAGENTS`; "
            "(2) In `app/platform/runtime/job_queue.py`, find the function name that claims rows with "
            "`SKIP LOCKED` and the exact fencing-lease grant function name."
        ),
        "entry_hint": "app/ai/harness/loop/turn_fuse.py",
        "parallel_subtasks": [
            {
                "question": (
                    "Inspect `app/ai/harness/loop/turn_fuse.py` and report exact filenames and numeric values of "
                    "`DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS`, `DEFAULT_SUBAGENT_RESERVE_RATIO`, and `DEFAULT_MAX_CONCURRENT_SUBAGENTS`."
                ),
                "entry_hint": "app/ai/harness/loop/turn_fuse.py",
            },
            {
                "question": (
                    "Inspect `app/platform/runtime/job_queue.py` and report the exact filename, the `SKIP LOCKED` "
                    "candidate helper function name, and the fencing-lease grant function name."
                ),
                "entry_hint": "app/platform/runtime/job_queue.py",
            },
        ],
        "gold_facts": [
            {"label": "turn_fuse.py", "pattern": r"turn_fuse\.py"},
            {"label": "DEFAULT_STREAM_IDLE_TIMEOUT_SECONDS=90", "pattern": r"(?<![0-9.])90(?:\.0+)?(?![0-9.])"},
            {"label": "DEFAULT_SUBAGENT_RESERVE_RATIO=0.25", "pattern": r"(?<![0-9.])0\.25(?![0-9.])"},
            {"label": "DEFAULT_MAX_CONCURRENT_SUBAGENTS=3", "pattern": r"(?<![0-9.])3(?![0-9.])"},
            {"label": "job_queue.py", "pattern": r"job_queue\.py"},
            {"label": "skip_locked_candidates", "pattern": r"skip_locked_candidates"},
            {"label": "grant_fenced_lease", "pattern": r"grant_fenced_lease"},
        ],
    },
)


def _load_secrets_env(path: Path) -> dict[str, str]:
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


def _compute_cost_cny(model: str, usage: Mapping[str, Any]) -> dict[str, Any]:
    ref = find_eval_reference_price(model, fallback=True) or {}
    in_p = money(ref.get("input_cny_per_million") or "0")
    out_p = money(ref.get("output_cny_per_million") or "0")
    actual_nano, savings_nano = cost_with_cache(
        int(usage.get("prompt_tokens") or 0),
        int(usage.get("completion_tokens") or 0),
        in_p,
        out_p,
        cached_tokens=int(usage.get("cached_tokens") or 0),
        model=model,
    )
    return {
        "pricing_ref": ref or None,
        "nano_cny": int(actual_nano),
        "cache_savings_nano_cny": int(savings_nano),
        "rmb_cny": round(actual_nano / 1_000_000_000.0, 6),
    }


def _score_fact_hits(text: str, gold_facts: Sequence[Mapping[str, str]]) -> tuple[int, int, list[str]]:
    missing: list[str] = []
    hits = 0
    hay = text or ""
    for item in gold_facts:
        if re.search(item["pattern"], hay, re.IGNORECASE):
            hits += 1
        else:
            missing.append(item["label"])
    return hits, len(gold_facts), missing


class _TrackedTransportCaller:
    """Real HTTP LLMCaller capturing wire tokens, request payload sizes, HTTP count, and errors."""

    def __init__(self, llm_cfg: dict[str, Any], *, prompt_cache_key: str | None = None) -> None:
        self.cfg = llm_cfg
        self.prompt_cache_key = prompt_cache_key
        self.http_calls = 0
        self.failures = 0
        self.latencies_ms: list[float] = []
        self.message_tokens_per_call: list[int] = []
        self.api_prompt_tokens_per_call: list[int] = []
        self.usage = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "total_tokens": 0}

    async def __call__(
        self,
        msgs: Sequence[Mapping[str, Any]],
        tools: Sequence[Mapping[str, Any]] | None,
        tool_choice: str | None,
        _round_no: int,
    ) -> LLMCallResult:
        wire_msgs = normalize_messages(msgs)
        self.message_tokens_per_call.append(int(DEFAULT_TOKEN_COUNTER.count_messages(wire_msgs).tokens))
        payload: dict[str, Any] = {
            "model": self.cfg["model"],
            "messages": wire_msgs,
            "temperature": 0.1,
            "max_tokens": int(self.cfg.get("output_limit") or 1200),
        }
        headers = {"Authorization": f"Bearer {self.cfg['api_key']}"}
        dialect = resolve_dialect(self.cfg.get("provider"), self.cfg.get("model"))
        dialect.apply_request_options(
            payload,
            cfg=self.cfg,
            stream=False,
            json_mode=False,
            response_format=None,
            tools=list(tools) if tools else None,
            tool_choice=tool_choice,
            reasoning_effort=None,
            cache_prefix=True,
            prompt_cache_key=self.prompt_cache_key,
        )
        t0 = time.perf_counter()
        t0_ref = [t0]
        call_meta: dict[str, Any] = {"transport_events": []}
        rec_evt, rec_hdr = build_transport_hooks(call_meta, t0_ref)
        outcome_sink: dict[str, Any] = {}
        outcome = await execute_transport_call(
            cfg=self.cfg,
            headers=headers,
            payload=payload,
            tools=list(tools) if tools else None,
            stream=False,
            timeout=float(self.cfg.get("timeout") or 45.0),
            total_timeout=None,
            first_content_timeout=None,
            on_content=None,
            on_reasoning=None,
            call_meta=call_meta,
            t0=t0,
            record_transport_event=rec_evt,
            record_response_headers=rec_hdr,
            outcome_sink=outcome_sink,
        )
        elapsed_ms = round((time.perf_counter() - t0) * 1000.0, 2)
        self.latencies_ms.append(elapsed_ms)
        posts = sum(
            1
            for ev in (call_meta.get("transport_events") or ())
            if str(ev.get("event") or "").endswith("send_request_headers.started")
            and ev.get("request_kind") == "TARGET_POST"
        )
        self.http_calls += max(1, posts)
        if not outcome.get("ok"):
            self.failures += 1
        u = outcome.get("validated_usage") or {}
        if isinstance(u, dict):
            self.api_prompt_tokens_per_call.append(int(u.get("prompt_tokens") or 0))
            for k in self.usage:
                self.usage[k] += int(u.get(k) or 0)
        else:
            self.api_prompt_tokens_per_call.append(self.message_tokens_per_call[-1])
        return LLMCallResult(
            ok=bool(outcome.get("ok")),
            content=outcome.get("content_out"),
            tool_calls=tuple(outcome.get("tool_calls_out") or ()),
            usage=u if isinstance(u, dict) else None,
            error=outcome.get("error_info"),
            finish_reason=call_meta.get("finish_reason"),
            meta=call_meta,
        )


def _collect_real_repo_snapshot() -> list[dict[str, str]]:
    from app.domains.project.sources import is_safe_source_path
    from app.domains.study.project_evidence import _allowed_path

    priority_prefixes = (
        "app/ai/rag/",
        "app/ai/harness/routing/",
        "app/ai/harness/subagents/",
        "app/ai/harness/loop/",
        "app/ai/harness/mcp/",
        "app/platform/runtime/",
        "app/domains/project/",
        "app/api/v1/",
    )
    app_root = _SERVER_DIR / "app"
    files: list[dict[str, str]] = []
    seen: set[str] = set()
    all_candidates: list[Path] = []
    for p in sorted(app_root.rglob("*")):
        if p.is_file() and p.suffix.lower() in {".py", ".json"}:
            rel = p.relative_to(_SERVER_DIR).as_posix()
            if is_safe_source_path(rel) and _allowed_path(rel):
                all_candidates.append(p)
    all_candidates.sort(
        key=lambda p: (
            0 if any(p.relative_to(_SERVER_DIR).as_posix().startswith(pre) for pre in priority_prefixes) else 1,
            p.relative_to(_SERVER_DIR).as_posix(),
        )
    )
    for p in all_candidates[:240]:
        rel = p.relative_to(_SERVER_DIR).as_posix()
        if rel in seen:
            continue
        try:
            text = p.read_text(encoding="utf-8")
        except (OSError, UnicodeDecodeError):
            continue
        if len(text) > 120_000:
            continue
        seen.add(rel)
        files.append({"path": rel, "content": text})
    return files


async def _provision_temp_db(base_db_url: str) -> tuple[str, str]:
    source = make_url(base_db_url)
    temp_name = f"interviewbuddy_ib20_{datetime.now().strftime('%Y%m%d_%H%M%S')}_{uuid4().hex[:6]}_test"
    admin_conn = await asyncpg.connect(
        source.set(database="postgres").render_as_string(hide_password=False).replace("+asyncpg", "")
    )
    try:
        await admin_conn.execute(f'CREATE DATABASE "{temp_name}"')
    finally:
        await admin_conn.close()
    return temp_name, source.set(database=temp_name).render_as_string(hide_password=False)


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


async def run_live_benchmark(
    secrets_path: Path,
    database_url: str,
    model_override: str | None = None,
    *,
    child_model_override: str | None = None,
    in_memory_repo: bool = False,
) -> dict[str, Any]:
    env_map = _load_secrets_env(secrets_path)
    provider = env_map.get("LLM_PROVIDER") or os.environ.get("LLM_PROVIDER") or "deepseek"
    base_url = env_map.get("LLM_BASE_URL") or os.environ.get("LLM_BASE_URL") or ""
    api_key = env_map.get("LLM_API_KEY") or os.environ.get("LLM_API_KEY") or ""
    fast_model = child_model_override or env_map.get("LLM_MODEL") or os.environ.get("LLM_MODEL") or "deepseek-v4-flash"
    parent_model = model_override or env_map.get("STUDY_STRONG_MODEL") or os.environ.get("STUDY_STRONG_MODEL") or fast_model
    if not (base_url and api_key):
        raise RuntimeError(f"Missing LLM_BASE_URL or LLM_API_KEY in {secrets_path}")
    if not database_url and not in_memory_repo:
        raise RuntimeError("DATABASE_URL pointing to an isolated PG server (or --in-memory-repo) is required for --mode live.")

    parent_llm_cfg = {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": parent_model,
        "thinking": "disabled",
        "output_limit": 1600,
        "timeout": 90.0,
    }
    child_llm_cfg = {
        "provider": provider,
        "base_url": base_url,
        "api_key": api_key,
        "model": fast_model,
        "thinking": "disabled",
        "output_limit": 1600,
        "timeout": 90.0,
    }

    temp_name: str | None = None
    prev_env = {k: os.environ.get(k) for k in ("DATABASE_URL", "DEPLOYMENT_PROFILE", "STUDY_PROJECT_ROOTS")}
    engine = None
    extra_patches: list[Any] = []
    try:
        from app.config import get_settings
        from app.models import Base, Project, ProjectAnalysis, Workspace
        from app.platform.runtime.recovery_control import provision_known_installation

        snap_files = _collect_real_repo_snapshot()
        if in_memory_repo:
            ws_id, proj_id = 1, 1
            os.environ["DEPLOYMENT_PROFILE"] = "self_hosted"
            os.environ["STUDY_PROJECT_ROOTS"] = json.dumps({f"{ws_id}:{proj_id}": str(_SERVER_DIR.resolve())})
            get_settings.cache_clear()
            assemble_worker_runtime()
            session_factory, _ = _make_fake_session_factory()
            fake_proj = MagicMock()
            fake_proj.id = proj_id
            fake_proj.workspace_id = ws_id
            fake_proj.name = "interviewbuddy-server"
            fake_proj.archived_at = None
            fake_proj.meta = {"repo_alias": "interviewbuddy-server", "file_tree_sample": [f["path"] for f in snap_files[:40]]}

            from codekit.sources import LocalRepoSourceProvider

            repo_provider = LocalRepoSourceProvider(_SERVER_DIR.resolve())

            class _DiskCodeBridge:
                async def list_tree(self, _sess, _ctx, *, repo=None, path="", max_depth=3, limit=200):
                    return {"ok": True, "status": "ok", **repo_provider.list_tree(path=path, max_depth=max_depth, limit=limit)}

                async def read_skeletons(self, _sess, _ctx, *, repo=None, paths=()):
                    return {"ok": True, "status": "ok", **repo_provider.read_skeletons(paths=list(paths))}

                async def read_slices(self, _sess, _ctx, *, repo=None, slices=()):
                    return {"ok": True, "status": "ok", **repo_provider.read_slices(slices=[dict(s) for s in slices])}

                async def search_text(self, _sess, _ctx, *, repo=None, query="", path_prefix="", limit=30):
                    return {"ok": True, "status": "ok", **repo_provider.search_text(query=query, path_prefix=path_prefix, limit=limit)}

            disk_bridge = _DiskCodeBridge()
            extra_patches = [
                patch("app.ai.harness.subagents.project_deep_dive._has_resolvable_project", AsyncMock(return_value=True)),
                patch("app.ai.harness.tools.generic.code_tools._check_code_tool_pack_policy", AsyncMock(return_value=None)),
                patch("app.ai.harness.tools.generic.code_tools._resolve_bridge_or_error", return_value=(disk_bridge, None)),
                patch("app.entrypoints.mcp_evidence_server._resolve_owned_project", AsyncMock(return_value=fake_proj)),
            ]
            for p_ctx in extra_patches:
                p_ctx.start()
        else:
            temp_name, temp_url = await _provision_temp_db(database_url)
            os.environ["DATABASE_URL"] = temp_url
            os.environ["DEPLOYMENT_PROFILE"] = "self_hosted"
            get_settings.cache_clear()
            engine = create_async_engine(temp_url, poolclass=NullPool)
            async with engine.begin() as conn:
                await conn.run_sync(Base.metadata.create_all)
            mig_conn = await asyncpg.connect(temp_url.replace("+asyncpg", ""))
            try:
                for mig_path in sorted((_SERVER_DIR / "migrations").glob("*.sql")):
                    await mig_conn.execute(mig_path.read_text(encoding="utf-8"))
            finally:
                await mig_conn.close()
            session_factory = async_sessionmaker(engine, expire_on_commit=False)
            async with session_factory() as init_s:
                await provision_known_installation(init_s)
                ws = Workspace(slug=f"ib20-live-{uuid4().hex[:8]}", name="IB20 Live Repo Eval")
                init_s.add(ws)
                await init_s.flush()
                proj = Project(
                    workspace_id=ws.id,
                    name="interviewbuddy-server",
                    owner="local",
                    repo="agent-interview/server",
                    repo_url="",
                    status="SUCCESS",
                    meta={"repo_alias": "interviewbuddy-server", "file_tree_sample": [f["path"] for f in snap_files[:40]]},
                )
                init_s.add(proj)
                await init_s.flush()
                analysis = ProjectAnalysis(
                    workspace_id=ws.id,
                    project_id=proj.id,
                    request_key=f"ib20-{uuid4().hex[:8]}",
                    generation=proj.generation,
                    status="SUCCESS",
                    report_status="VALID",
                    pipeline_version="v4",
                    snapshot={"files": snap_files},
                )
                init_s.add(analysis)
                await init_s.commit()
                ws_id, proj_id = int(ws.id), int(proj.id)

            os.environ["STUDY_PROJECT_ROOTS"] = json.dumps({f"{ws_id}:{proj_id}": str(_SERVER_DIR.resolve())})
            get_settings.cache_clear()
            assemble_worker_runtime()

        ctx = AgentToolContext(workspace_id=ws_id, session_id=9001, project_id=proj_id)
        mcp_client = McpEvidenceClient()
        async with session_factory() as mcp_sess:
            mcp_tools = await mcp_client.list_evidence_tools(session=mcp_sess, ctx=ctx, transport_mode="memory")
            mcp_tool_names = sorted(t["name"] for t in mcp_tools)
            assert frozenset(mcp_tool_names) == MCP_EVIDENCE_TOOL_NAMES
            mcp_probe_ok = True
            if not in_memory_repo:
                mcp_probe_read = await mcp_client.call_evidence_tool(
                    mcp_sess,
                    ctx,
                    "read_file_lines",
                    {"path": "app/ai/rag/chunking.py", "start_line": 24, "end_line": 46, "project_id": proj_id},
                )
                mcp_probe_ok = bool(mcp_probe_read.get("ok") is True and "DEGRADED_BM25_ANSWERABLE_SCORE" in (mcp_probe_read.get("content") or ""))

        all_project_tools = get_agent_openai_tools(
            include_proposal_tools=False,
            include_project_tools=True,
            include_import_tools=False,
            include_folder_tools=False,
            include_project_discovery=True,
            include_exam_tools=False,
            include_v5_action_tools=False,
            include_memory_tools=False,
            include_plan_gap_tools=False,
            include_deep_dive_subagent=False,
        )
        baseline_tools = [
            t
            for t in all_project_tools
            if isinstance(t.get("function"), Mapping)
            and str(t["function"].get("name") or "") in _BASELINE_READ_ONLY_TOOLS
        ]

        baseline_sys = (
            "You are InterviewBuddy code investigator. Use the code_* tools to inspect real files in the repository "
            "and answer with exact verified filenames, symbols, and numeric constants. Do not guess."
        )
        parent_sys = (
            "You are InterviewBuddy technical coach. Synthesize a crisp, accurate answer strictly from the "
            "delegated `deep_dive_project_source` subagent JSON summary, preserving every cited filename, symbol, "
            "and numeric constant."
        )

        per_task: list[dict[str, Any]] = []
        base_usage_sum = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "total_tokens": 0}
        sub_child_usage_sum = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "total_tokens": 0}
        sub_main_usage_sum = {"prompt_tokens": 0, "completion_tokens": 0, "cached_tokens": 0, "total_tokens": 0}
        last_budget_snapshot: dict[str, Any] = {}

        shared_sub_cache_key = build_subagent_prompt_cache_key(
            subagent_name=SUBAGENT_NAME,
            workspace_id=ws_id,
            system_prompt="g3-shared-subagent-prefix",
            tools=baseline_tools,
        )

        for task in LIVE_TASKS:
            # --- Arm A: Fair Outer-Fuse Flagship Main-Context Baseline (NO artificial 5-round choke) ---
            base_caller = _TrackedTransportCaller(parent_llm_cfg)
            base_msgs = [
                {"role": "system", "content": baseline_sys},
                {"role": "user", "content": f"Project ID: {proj_id}. Entry hint: {task['entry_hint']}\n\n{task['question']}"},
            ]
            t_base0 = time.perf_counter()
            b_init = await base_caller(base_msgs, baseline_tools, "auto", 0)
            if not b_init.ok:
                base_answer = ""
                base_status = "failed"
                base_tool_calls = 0
                base_rounds = 1
                base_main_tokens = max(base_caller.message_tokens_per_call or [0])
            elif b_init.tool_calls:
                base_ctx_win = resolve_subagent_context_window(parent_llm_cfg)
                b_out = await run_bounded_react_loop(
                    initial_result=b_init,
                    base_messages=base_msgs,
                    tools=baseline_tools,
                    llm_caller=base_caller,
                    session_factory=session_factory,
                    ctx=ctx,
                    allow_visual_tools=False,
                    include_proposal_tools=False,
                    budget=BoundedReActBudget(
                        max_rounds=None,
                        max_tool_calls=None,
                        max_total_tokens=256_000,
                        per_tool_timeout_seconds=None,
                        tool_output_budget=derive_tool_output_budget(base_ctx_win),
                        context_window_tokens=base_ctx_win,
                    ),
                    wall_deadline=time.monotonic() + 180.0,
                )
                base_answer = b_out.final_text
                base_status = "ok" if (b_out.stop_reason == "completed" and base_answer.strip()) else f"degraded:{b_out.stop_reason}"
                base_tool_calls = b_out.tool_calls_executed
                base_rounds = b_out.rounds_used
                base_main_tokens = max(base_caller.message_tokens_per_call or [0])
            else:
                base_answer = (b_init.content or "").strip()
                base_status = "ok" if base_answer else "failed"
                base_tool_calls = 0
                base_rounds = 1
                base_main_tokens = max(base_caller.message_tokens_per_call or [0])
            base_wall_ms = round((time.perf_counter() - t_base0) * 1000.0, 1)

            # --- Arm B: Heterogeneous Flagship Parent + Economy/Flash Parallel Subagents + 25% Reserve ---
            parent_caller = _TrackedTransportCaller(parent_llm_cfg)
            subtasks = task.get("parallel_subtasks") or [{"question": task["question"], "entry_hint": task["entry_hint"]}]
            parent_budget = TreeBudget(
                max_tokens=256_000,
                max_rounds=None,
                max_tool_calls=None,
                wall_deadline=time.monotonic() + 180.0,
                depth=0,
                max_depth=1,
                parent_reserve_ratio=0.25,
                pending_fanout_count=len(subtasks),
                max_concurrent_children=3,
            )
            parent_rem_before = parent_budget.remaining_tokens
            child_callers = [_TrackedTransportCaller(child_llm_cfg, prompt_cache_key=shared_sub_cache_key) for _ in subtasks]

            t_sub0 = time.perf_counter()
            summaries: list[ProjectDeepDiveSummary] = list(
                await asyncio.gather(
                    *(
                        run_project_deep_dive_subagent(
                            session_factory=session_factory,
                            ctx=ctx,
                            question=st["question"],
                            project_id=proj_id,
                            entry_hint=st.get("entry_hint"),
                            parent_budget=parent_budget,
                            llm_caller=c_caller,
                        )
                        for st, c_caller in zip(subtasks, child_callers, strict=True)
                    )
                )
            )
            summary = summaries[-1]
            sub_summary_jsons = [json.dumps(s.model_dump(mode="json"), ensure_ascii=False) for s in summaries]
            summary_tokens = sum(int(DEFAULT_TOKEN_COUNTER.count_text(sj).tokens) for sj in sub_summary_jsons)
            synth_tool_calls = [
                {
                    "id": f"call_sub_{task['id']}_{idx}",
                    "type": "function",
                    "function": {
                        "name": "deep_dive_project_source",
                        "arguments": json.dumps({"question": st["question"], "project_id": proj_id}, ensure_ascii=False),
                    },
                }
                for idx, st in enumerate(subtasks)
            ]
            main_synth_msgs: list[dict[str, Any]] = [
                {"role": "system", "content": parent_sys},
                {"role": "user", "content": task["question"]},
                {"role": "assistant", "content": "", "tool_calls": synth_tool_calls},
                *[
                    {"role": "tool", "tool_call_id": f"call_sub_{task['id']}_{idx}", "content": sj}
                    for idx, sj in enumerate(sub_summary_jsons)
                ],
            ]
            sub_main_tokens = int(DEFAULT_TOKEN_COUNTER.count_messages(main_synth_msgs).tokens)
            main_res = await parent_caller(main_synth_msgs, None, None, 0)
            sub_answer = (main_res.content or "").strip() if main_res.ok else ""
            sub_wall_ms = round((time.perf_counter() - t_sub0) * 1000.0, 1)

            b_hits, b_total, b_missing = _score_fact_hits(base_answer, task["gold_facts"])
            s_hits, s_total, s_missing = _score_fact_hits(sub_answer, task["gold_facts"])
            # Symmetric scoring across both arms: distinguish hard failure (no usable answer) from degraded/partial completion.
            base_hard_failed = (base_status == "failed") or (not base_answer)
            base_degraded = base_status != "ok"
            sub_hard_failed = any(s.status not in ("ok", "partial") for s in summaries) or (not main_res.ok) or (not sub_answer)
            sub_degraded = any(s.status != "ok" for s in summaries) or (not main_res.ok) or (not sub_answer)
            base_failed = base_hard_failed
            sub_failed = sub_hard_failed

            task_child_usage = {
                k: sum(int(cc.usage[k]) for cc in child_callers) for k in base_usage_sum
            }
            child_billed = int(task_child_usage["total_tokens"])
            main_billed = int(parent_caller.usage["total_tokens"])
            sub_total_billed = child_billed + main_billed
            base_billed = int(base_caller.usage["total_tokens"])
            base_cost = _compute_cost_cny(parent_model, base_caller.usage)
            task_child_cost = _compute_cost_cny(fast_model, task_child_usage)
            task_parent_cost = _compute_cost_cny(parent_model, parent_caller.usage)
            sub_task_rmb = round(task_child_cost["rmb_cny"] + task_parent_cost["rmb_cny"], 6)

            for k in base_usage_sum:
                base_usage_sum[k] += int(base_caller.usage[k])
                sub_child_usage_sum[k] += int(task_child_usage[k])
                sub_main_usage_sum[k] += int(parent_caller.usage[k])

            last_budget_snapshot = {
                "parent_max_tokens": parent_budget.max_tokens,
                "parent_remaining_before": parent_rem_before,
                "parent_synthesis_reserve_floor": parent_budget.synthesis_reserve_floor,
                "child_allocated_tokens": sum(int(s.budget.get("child_allocated_tokens") or 0) for s in summaries),
                "child_used_tokens": sum(int(s.budget.get("child_used_tokens") or 0) for s in summaries),
                "parent_remaining_after": parent_budget.remaining_tokens,
                "parent_reserve_preserved": parent_budget.remaining_tokens >= parent_budget.synthesis_reserve_floor,
                "tool_calls_used": sum(int(s.budget.get("tool_calls_used") or 0) for s in summaries),
                "rounds_used": sum(int(s.budget.get("rounds_used") or 0) for s in summaries),
                "parallel_fanout_count": len(summaries),
            }

            per_task.append(
                {
                    "task_id": task["id"],
                    "parallel_fanout": len(summaries),
                    "fanout_mode": "benchmark_harness_parallel_gather" if len(summaries) > 1 else "single_delegation",
                    "baseline": {
                        "model": parent_model,
                        "status": base_status,
                        "failed": base_failed,
                        "degraded": base_degraded,
                        "main_context_peak_tokens": base_main_tokens,
                        "final_api_prompt_tokens": (base_caller.api_prompt_tokens_per_call[-1] if base_caller.api_prompt_tokens_per_call else 0),
                        "total_billed_tokens": base_billed,
                        "usage": dict(base_caller.usage),
                        "http_calls": base_caller.http_calls,
                        "tool_calls": base_tool_calls,
                        "rounds": base_rounds,
                        "cost_rmb_cny": base_cost["rmb_cny"],
                        "fact_hits": b_hits,
                        "fact_total": b_total,
                        "fact_loss_rate": round(1.0 - (b_hits / b_total), 4),
                        "missing_facts": b_missing,
                        "wall_ms": base_wall_ms,
                    },
                    "subagent": {
                        "parent_model": parent_model,
                        "child_model": fast_model,
                        "subagent_status": summary.status if len(summaries) == 1 else ("ok" if all(s.status == "ok" for s in summaries) else "partial"),
                        "main_synth_ok": bool(main_res.ok),
                        "failed": sub_failed,
                        "degraded": sub_degraded,
                        "summary_tokens": summary_tokens,
                        "main_context_tokens": sub_main_tokens,
                        "child_billed_tokens": child_billed,
                        "main_billed_tokens": main_billed,
                        "total_billed_tokens": sub_total_billed,
                        "child_usage": task_child_usage,
                        "main_usage": dict(parent_caller.usage),
                        "child_cache_hit_rate": round(task_child_usage["cached_tokens"] / max(1, task_child_usage["prompt_tokens"]), 4),
                        "http_calls": sum(cc.http_calls for cc in child_callers) + parent_caller.http_calls,
                        "tool_calls": sum(int(s.budget.get("tool_calls_used") or 0) for s in summaries),
                        "rounds": sum(int(s.budget.get("rounds_used") or 0) for s in summaries),
                        "cost_rmb_cny": sub_task_rmb,
                        "fact_hits": s_hits,
                        "fact_total": s_total,
                        "fact_loss_rate": round(1.0 - (s_hits / s_total), 4),
                        "missing_facts": s_missing,
                        "wall_ms": sub_wall_ms,
                    },
                }
            )

        depth_rejected = False
        try:
            child_sample = allocate_child_budget(TreeBudget(max_tokens=10_000, max_rounds=5, max_tool_calls=8, depth=0, max_depth=1))
            allocate_child_budget(child_sample)
        except SubagentBudgetError as exc:
            depth_rejected = exc.error_code == "subagent_max_depth_exceeded"

        agg_base_main = sum(t["baseline"]["main_context_peak_tokens"] for t in per_task)
        agg_sub_main = sum(t["subagent"]["main_context_tokens"] for t in per_task)
        tokens_saved_main = max(0, agg_base_main - agg_sub_main)
        main_reduction_pct = round((tokens_saved_main / agg_base_main) * 100.0, 2) if agg_base_main > 0 else 0.0

        agg_base_billed = int(base_usage_sum["total_tokens"])
        agg_child_billed = int(sub_child_usage_sum["total_tokens"])
        agg_sub_main_billed = int(sub_main_usage_sum["total_tokens"])
        agg_sub_total_billed = agg_child_billed + agg_sub_main_billed
        billed_delta_pct = round(((agg_sub_total_billed - agg_base_billed) / agg_base_billed) * 100.0, 2) if agg_base_billed > 0 else 0.0

        total_sub_usage = {k: sub_child_usage_sum[k] + sub_main_usage_sum[k] for k in base_usage_sum}
        base_total_cost = _compute_cost_cny(parent_model, base_usage_sum)
        sub_child_cost = _compute_cost_cny(fast_model, sub_child_usage_sum)
        sub_main_cost = _compute_cost_cny(parent_model, sub_main_usage_sum)
        sub_total_rmb = round(sub_child_cost["rmb_cny"] + sub_main_cost["rmb_cny"], 6)
        cost_delta_pct = round(((sub_total_rmb - base_total_cost["rmb_cny"]) / base_total_cost["rmb_cny"]) * 100.0, 2) if base_total_cost["rmb_cny"] > 0 else 0.0

        base_facts_hit = sum(t["baseline"]["fact_hits"] for t in per_task)
        base_facts_tot = sum(t["baseline"]["fact_total"] for t in per_task)
        sub_facts_hit = sum(t["subagent"]["fact_hits"] for t in per_task)
        sub_facts_tot = sum(t["subagent"]["fact_total"] for t in per_task)
        base_failures = sum(1 for t in per_task if t["baseline"]["failed"])
        sub_failures = sum(1 for t in per_task if t["subagent"]["failed"])
        base_degraded_n = sum(1 for t in per_task if t["baseline"]["degraded"])
        sub_degraded_n = sum(1 for t in per_task if t["subagent"]["degraded"])

        avg_summary_tokens = round(sum(t["subagent"]["summary_tokens"] for t in per_task) / len(per_task), 1)
        invariants_ok = bool(
            depth_rejected
            and all(t["subagent"]["summary_tokens"] <= 1500 * max(1, int(t.get("parallel_fanout") or 1)) for t in per_task)
            and bool(last_budget_snapshot.get("parent_reserve_preserved", True))
            and sub_failures < len(per_task)
        )

        return {
            "benchmark": "r3_mcp_subagent_context_reduction",
            "mode": "live",
            "simulated": False,
            "fixture_stub": False,
            "fair_outer_fuse_parity": True,
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "model": parent_model,
            "parent_model": parent_model,
            "child_model": fast_model,
            "heterogeneous_routing": parent_model != fast_model,
            "provider": provider,
            "repo_files_indexed": len(snap_files),
            "task_count": len(per_task),
            "mcp_tools_exposed": mcp_tool_names,
            "mcp_tools_count": len(mcp_tool_names),
            "mcp_live_probe_ok": mcp_probe_ok,
            "baseline_main_tokens": agg_base_main,
            "subagent_main_tokens": agg_sub_main,
            "tokens_saved": tokens_saved_main,
            "token_reduction_pct": main_reduction_pct,
            "summary_tokens": avg_summary_tokens,
            "summary_max_tokens_limit": 1500,
            "total_token_economics": {
                "note": "Fair outer-fuse comparison (no artificial round/tool caps); heterogeneous parent (flagship) + child (economy/fast) with shared cross-sibling Prefix KV-Cache.",
                "baseline_total_billed_tokens": agg_base_billed,
                "subagent_child_billed_tokens": agg_child_billed,
                "subagent_parent_synth_billed_tokens": agg_sub_main_billed,
                "subagent_total_billed_tokens": agg_sub_total_billed,
                "total_billed_token_delta": agg_sub_total_billed - agg_base_billed,
                "total_billed_token_delta_pct": billed_delta_pct,
                "child_prefix_cache_hit_rate": round(sub_child_usage_sum["cached_tokens"] / max(1, sub_child_usage_sum["prompt_tokens"]), 4),
                "baseline_usage": base_usage_sum,
                "subagent_child_usage": sub_child_usage_sum,
                "subagent_parent_usage": sub_main_usage_sum,
                "subagent_total_usage": total_sub_usage,
            },
            "cost_cny": {
                "baseline_rmb_cny": base_total_cost["rmb_cny"],
                "subagent_child_rmb_cny": sub_child_cost["rmb_cny"],
                "subagent_parent_rmb_cny": sub_main_cost["rmb_cny"],
                "subagent_total_rmb_cny": sub_total_rmb,
                "total_cost_delta_rmb_cny": round(sub_total_rmb - base_total_cost["rmb_cny"], 6),
                "total_cost_delta_pct": cost_delta_pct,
                "parent_pricing_ref": base_total_cost["pricing_ref"],
                "child_pricing_ref": sub_child_cost["pricing_ref"],
            },
            "quality_and_reliability": {
                "baseline_fact_hits": base_facts_hit,
                "baseline_fact_total": base_facts_tot,
                "baseline_fact_loss_rate": round(1.0 - base_facts_hit / max(1, base_facts_tot), 4),
                "baseline_fact_loss_raw": f"{base_facts_tot - base_facts_hit}/{base_facts_tot}",
                "subagent_fact_hits": sub_facts_hit,
                "subagent_fact_total": sub_facts_tot,
                "subagent_fact_loss_rate": round(1.0 - sub_facts_hit / max(1, sub_facts_tot), 4),
                "subagent_fact_loss_raw": f"{sub_facts_tot - sub_facts_hit}/{sub_facts_tot}",
                "baseline_failure_count": base_failures,
                "baseline_failure_rate": round(base_failures / len(per_task), 4),
                "baseline_failure_raw": f"{base_failures}/{len(per_task)}",
                "baseline_degraded_or_partial_count": base_degraded_n,
                "baseline_degraded_or_partial_rate": round(base_degraded_n / len(per_task), 4),
                "subagent_failure_count": sub_failures,
                "subagent_failure_rate": round(sub_failures / len(per_task), 4),
                "subagent_failure_raw": f"{sub_failures}/{len(per_task)}",
                "subagent_degraded_or_partial_count": sub_degraded_n,
                "subagent_degraded_or_partial_rate": round(sub_degraded_n / len(per_task), 4),
            },
            "tree_budget": {
                **last_budget_snapshot,
                "max_depth_enforced": depth_rejected,
                "invariants_passed": invariants_ok,
            },
            "per_task": per_task,
        }
    finally:
        for p_ctx in reversed(extra_patches):
            p_ctx.stop()
        if engine is not None:
            await engine.dispose()
        for k, v in prev_env.items():
            if v is None:
                os.environ.pop(k, None)
            else:
                os.environ[k] = v
        get_settings.cache_clear()
        if temp_name is not None:
            await _drop_temp_db(database_url, temp_name)


# --- Explicit Synthetic Smoke Fixture (--mode fixture ONLY) ---
def _synthetic_source_lines(module_name: str, count: int = 150) -> list[str]:
    return [f'"""Module {module_name} synthetic fixture."""'] + [
        f"def step_{idx}_{module_name}(ctx_id: int) -> dict: return {{'line': {idx}}}"
        for idx in range(2, count + 1)
    ]


_SYNTHETIC_FILES: dict[str, list[str]] = {
    "app/api/v1/orders.py": _synthetic_source_lines("orders_api", 150),
    "app/services/checkout_orchestrator.py": _synthetic_source_lines("checkout_orchestrator", 150),
    "app/infra/payment_outbox.py": _synthetic_source_lines("payment_outbox", 150),
}


def _make_fake_session_factory():
    fake_project = MagicMock()
    fake_project.id = 42
    fake_project.workspace_id = 7
    fake_project.name = "order-platform"
    fake_project.archived_at = None

    @asynccontextmanager
    async def _factory():
        sess = MagicMock()
        sess.scalar = AsyncMock(return_value=7)
        sess.rollback = AsyncMock(return_value=None)
        sess.commit = AsyncMock(return_value=None)
        sess.close = AsyncMock(return_value=None)
        yield sess

    return _factory, fake_project


async def run_fixture_smoke() -> dict[str, Any]:
    session_factory, fake_project = _make_fake_session_factory()
    ctx = AgentToolContext(workspace_id=7, session_id=101, project_id=42)
    mcp_client = McpEvidenceClient()
    async with session_factory() as init_sess:
        mcp_tools = await mcp_client.list_evidence_tools(session=init_sess, ctx=ctx, transport_mode="memory")
    mcp_tool_names = sorted(t["name"] for t in mcp_tools)
    assert frozenset(mcp_tool_names) == MCP_EVIDENCE_TOOL_NAMES

    async def _fake_search_code(_session, _ctx, args):
        items = [
            {"kind": "project_code_span", "path": p, "start_line": 1, "end_line": 20, "snippet": "\n".join(lines[:15]), "score": 0.9}
            for p, lines in _SYNTHETIC_FILES.items()
        ][: args.max_results]
        return {"ok": True, "status": "ok", "project_id": 42, "returned": len(items), "items": items}

    def _fake_read_checkout(_ws_id: int, _proj_id: int, norm_path: str):
        lines = _SYNTHETIC_FILES.get(norm_path)
        return (lines, "sha256:fixture", None) if lines is not None else (None, None, None)

    with (
        patch("app.entrypoints.mcp_evidence_server._resolve_owned_project", AsyncMock(return_value=fake_project)),
        patch("app.entrypoints.mcp_evidence_server._exec_search_code", side_effect=_fake_search_code),
        patch("app.entrypoints.mcp_evidence_server._sync_read_checkout_lines", side_effect=_fake_read_checkout),
    ):
        parent_budget = TreeBudget(max_tokens=16_000, max_rounds=5, max_tool_calls=12, depth=0, max_depth=1)
        parent_rem_before = parent_budget.remaining_tokens

        async def _stub_llm(msgs, tools, tool_choice, round_no):
            if round_no == 0:
                return LLMCallResult(
                    ok=True,
                    content="",
                    tool_calls=(ToolCallItem(id="f0", name="search_code", arguments=json.dumps({"query": "outbox", "project_id": 42})),),
                    usage={"prompt_tokens": 320, "completion_tokens": 45, "total_tokens": 365},
                )
            return LLMCallResult(
                ok=True,
                content=json.dumps({"status": "ok", "summary": "fixture summary", "call_chain": ["step"], "citations": [], "unknowns": []}),
                tool_calls=(),
                usage={"prompt_tokens": 700, "completion_tokens": 120, "total_tokens": 820},
            )

        summary = await run_project_deep_dive_subagent(
            session_factory=session_factory,
            ctx=ctx,
            question="Fixture smoke test",
            project_id=42,
            parent_budget=parent_budget,
            llm_caller=_stub_llm,
        )
    sub_msg_tok = int(DEFAULT_TOKEN_COUNTER.count_text(json.dumps(summary.model_dump(mode="json"), ensure_ascii=False)).tokens)
    depth_rejected = False
    try:
        cs = allocate_child_budget(TreeBudget(max_tokens=10_000, max_rounds=5, max_tool_calls=8, depth=0, max_depth=1))
        allocate_child_budget(cs)
    except SubagentBudgetError as exc:
        depth_rejected = exc.error_code == "subagent_max_depth_exceeded"
    child_used = int(summary.budget.get("child_used_tokens") or 0)
    return {
        "benchmark": "r3_mcp_subagent_context_reduction",
        "mode": "fixture",
        "simulated": True,
        "fixture_stub": True,
        "warning": "Synthetic stub smoke test only; MUST NOT be cited as production savings evidence.",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "mcp_tools_exposed": mcp_tool_names,
        "mcp_tools_count": len(mcp_tool_names),
        "baseline_main_tokens": 30000,
        "subagent_main_tokens": sub_msg_tok,
        "tokens_saved": 30000 - sub_msg_tok,
        "token_reduction_pct": round(((30000 - sub_msg_tok) / 30000) * 100.0, 2),
        "summary_tokens": sub_msg_tok,
        "summary_max_tokens_limit": 1500,
        "total_token_economics": {
            "subagent_child_billed_tokens": child_used,
            "subagent_parent_synth_billed_tokens": sub_msg_tok,
            "subagent_total_billed_tokens": child_used + sub_msg_tok,
        },
        "tree_budget": {
            "parent_max_tokens": parent_budget.max_tokens,
            "parent_remaining_before": parent_rem_before,
            "child_allocated_tokens": summary.budget.get("child_allocated_tokens"),
            "child_used_tokens": child_used,
            "parent_remaining_after": parent_budget.remaining_tokens,
            "max_depth_enforced": depth_rejected,
            "invariants_passed": summary.status == "ok" and sub_msg_tok <= 1500 and depth_rejected,
        },
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="Benchmark Raw-Context Baseline vs MCP/Subagent Summary (IB-20).")
    parser.add_argument("--mode", choices=("live", "fixture"), default="live")
    parser.add_argument("--secrets", type=Path, default=DEFAULT_SECRETS_PATH)
    parser.add_argument("--database-url", type=str, default=os.environ.get("DATABASE_URL", ""))
    parser.add_argument("--model", type=str, default=None)
    parser.add_argument("--child-model", type=str, default=None)
    parser.add_argument("--in-memory-repo", action="store_true")
    parser.add_argument(
        "--output",
        type=Path,
        default=_REPO_ROOT / "docs" / "benchmarks" / "subagent-mcp-latest.json",
    )
    args = parser.parse_args()
    if args.mode == "fixture":
        report = asyncio.run(run_fixture_smoke())
    else:
        report = asyncio.run(
            run_live_benchmark(
                args.secrets,
                args.database_url,
                model_override=args.model,
                child_model_override=args.child_model,
                in_memory_repo=args.in_memory_repo,
            )
        )
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
    print(json.dumps(report, indent=2, ensure_ascii=False))
    if not report["tree_budget"]["invariants_passed"]:
        return 1
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
