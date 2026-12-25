"""Public reproducible benchmark runner and verified-receipt aggregator (Track W6-B).

Executes fast deterministic probes directly against the live codebase:
1. D9 anti-hallucination citation & quote rejection (`validate_judgement`, `match_answer_quote`, `notes.render_note`).
2. Security boundary enforcement (`PolicyEngine`, `codekit`, `host_policy`, MCP scopes/cross-workspace, `AuthoredStore`, `scrub_chat_secrets`).
3. 2C2G light-cloud footprint (`requirements-cloud.txt`, retired `requirements-local-extras.txt`, `Dockerfile`, live process RSS, Docker probe).
4. Intra-session schema stability & zero cue-gating regexes (`ToolsetComposer`, `PackRegistry`, `capacity.py` AST).

Reads checked-in receipts under `docs/benchmarks/`, verifies the compact routing results, and optionally
renders a local Markdown summary from the same payload. The live model suites are separate commands.
"""
from __future__ import annotations

import argparse
import ast
import ctypes
from datetime import datetime, timezone
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import time
from typing import Any

SERVER_ROOT = Path(__file__).resolve().parents[1]
REPO_ROOT = SERVER_ROOT.parent
BENCHMARKS_DIR = REPO_ROOT / "docs" / "benchmarks"

for _path in (
    REPO_ROOT / "packages" / "codekit",
    REPO_ROOT / "packages" / "cli",
    SERVER_ROOT,
):
    if _path.is_dir() and str(_path) not in sys.path:
        sys.path.insert(0, str(_path))

_FORBIDDEN_CLOUD_ONNX_PACKAGES: tuple[str, ...] = (
    "fastembed",
    "rapidocr-onnxruntime",
    "pypdfium2",
    "sherpa-onnx",
    "lameenc",
    "onnxruntime",
    "torch",
    "tensorflow",
)
_ONNX_PYTHON_MODULES: tuple[str, ...] = (
    "fastembed",
    "onnxruntime",
    "rapidocr_onnxruntime",
    "pypdfium2",
    "sherpa_onnx",
    "lameenc",
)
_SECRET_LEAK_PATTERNS: tuple[re.Pattern[str], ...] = (
    re.compile(r"postgresql(?:\+[a-z0-9_]+)?://[^\s\"']+", re.I),
    re.compile(r"\b(?:sk|pk|rk)-(?:proj-|svcacct-|live-|test-|ant-)?[A-Za-z0-9_-]{16,}\b"),
    re.compile(r"\b(?:gh[pousr]_[A-Za-z0-9]{20,}|github_pat_[A-Za-z0-9_]{20,})\b"),
    re.compile(r"\bcp_dev_live_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bib_mcp_[A-Za-z0-9_-]{12,}\b"),
    re.compile(r"\bAIza[0-9A-Za-z_-]{20,}\b"),
    re.compile(r"\bAKIA[0-9A-Z]{16}\b"),
    re.compile(r"-----BEGIN [A-Z0-9 ]*PRIVATE KEY-----"),
)


def _process_rss_mb() -> float:
    """Measure current process Resident Set Size (RSS) in MiB with zero fabricated estimates."""
    try:
        import psutil  # type: ignore[import-not-found]

        return round(psutil.Process().memory_info().rss / (1024 * 1024), 2)
    except Exception:
        pass

    if os.name == "nt":
        class _ProcessMemoryCounters(ctypes.Structure):
            _fields_ = [
                ("cb", ctypes.c_ulong),
                ("PageFaultCount", ctypes.c_ulong),
                ("PeakWorkingSetSize", ctypes.c_size_t),
                ("WorkingSetSize", ctypes.c_size_t),
                ("QuotaPeakPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPagedPoolUsage", ctypes.c_size_t),
                ("QuotaPeakNonPagedPoolUsage", ctypes.c_size_t),
                ("QuotaNonPagedPoolUsage", ctypes.c_size_t),
                ("PagefileUsage", ctypes.c_size_t),
                ("PeakPagefileUsage", ctypes.c_size_t),
            ]

        counters = _ProcessMemoryCounters()
        counters.cb = ctypes.sizeof(counters)
        # The pseudo-handle is pointer-sized. ctypes defaults to a 32-bit int.
        from ctypes import wintypes

        current_process = ctypes.WinDLL("kernel32").GetCurrentProcess
        current_process.argtypes = []
        current_process.restype = wintypes.HANDLE
        memory_info = ctypes.WinDLL("psapi").GetProcessMemoryInfo
        memory_info.argtypes = [wintypes.HANDLE, ctypes.POINTER(_ProcessMemoryCounters), wintypes.DWORD]
        memory_info.restype = wintypes.BOOL
        if memory_info(current_process(), ctypes.byref(counters), counters.cb):
            return round(counters.WorkingSetSize / (1024 * 1024), 2)

    statm = Path("/proc/self/statm")
    if statm.is_file():
        parts = statm.read_text(encoding="utf-8").split()
        if len(parts) >= 2:
            rss_bytes = int(parts[1]) * os.sysconf("SC_PAGE_SIZE")
            return round(rss_bytes / (1024 * 1024), 2)

    try:
        import resource

        usage = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss
        divisor = (1024 * 1024) if sys.platform == "darwin" else 1024
        return round(usage / divisor, 2)
    except Exception:
        return 0.0


def _ensure_placeholder_db_url() -> None:
    if not os.environ.get("DATABASE_URL"):
        os.environ["DATABASE_URL"] = "postgresql+asyncpg://bench@127.0.0.1:5432/bench_unused"


def _parse_requirements(path: Path) -> list[str]:
    packages: list[str] = []
    for raw_line in path.read_text(encoding="utf-8").splitlines():
        line = raw_line.split("#", 1)[0].strip()
        if not line or line.startswith("-"):
            continue
        pkg = re.split(r"[<>=!~;\[\s@]", line, maxsplit=1)[0].strip().lower()
        if pkg:
            packages.append(pkg)
    return packages


def _inspect_dockerfile(dockerfile_path: Path) -> dict[str, Any]:
    text = dockerfile_path.read_text(encoding="utf-8")
    base_match = re.search(r"(?im)^FROM\s+(\S+)", text)
    apt_pkgs: list[str] = []
    for match in re.finditer(r"apt-get\s+install\s+-y(?:\s+--no-install-recommends)?\s+([^\n\\&|]+)", text):
        apt_pkgs.extend(tok for tok in match.group(1).split() if tok and not tok.startswith("-"))
    return {
        "base_image": base_match.group(1) if base_match else None,
        "installs_cloud_requirements": "requirements-cloud.txt" in text,
        "excludes_local_extras": "requirements-local-extras.txt" not in text,
        "apt_packages": sorted(set(apt_pkgs)),
    }


def _probe_docker_footprint(timeout: float) -> dict[str, Any]:
    probe_timeout = max(0.5, min(float(timeout), 3.0))
    try:
        info_proc = subprocess.run(
            ["docker", "info"],
            capture_output=True,
            text=True,
            timeout=probe_timeout,
        )
    except FileNotFoundError:
        return {
            "docker_daemon_available": False,
            "docker_image_measured": False,
            "docker_image_mb": None,
            "docker_image_note": "docker CLI not installed in this environment; Dockerfile & requirements-cloud.txt verified statically without fabricating an image size.",
        }
    except subprocess.TimeoutExpired:
        return {
            "docker_daemon_available": False,
            "docker_image_measured": False,
            "docker_image_mb": None,
            "docker_image_note": "docker info timed out; Dockerfile & requirements-cloud.txt verified statically without fabricating an image size.",
        }

    if info_proc.returncode != 0:
        return {
            "docker_daemon_available": False,
            "docker_image_measured": False,
            "docker_image_mb": None,
            "docker_image_note": "Docker daemon is not running in this environment; Dockerfile & requirements-cloud.txt verified statically without fabricating an image size.",
        }

    for tag in ("interviewbuddy-server:latest", "interviewbuddy-api:latest"):
        try:
            inspect_proc = subprocess.run(
                ["docker", "image", "inspect", "--format", "{{.Size}}", tag],
                capture_output=True,
                text=True,
                timeout=probe_timeout,
            )
            if inspect_proc.returncode == 0 and inspect_proc.stdout.strip().isdigit():
                size_bytes = int(inspect_proc.stdout.strip())
                return {
                    "docker_daemon_available": True,
                    "docker_image_measured": True,
                    "docker_image_tag": tag,
                    "docker_image_bytes": size_bytes,
                    "docker_image_mb": round(size_bytes / (1024 * 1024), 2),
                    "docker_image_note": f"Measured local Docker image `{tag}` via `docker image inspect`.",
                }
        except (OSError, subprocess.TimeoutExpired):
            continue

    return {
        "docker_daemon_available": True,
        "docker_image_measured": False,
        "docker_image_mb": None,
        "docker_image_note": "Docker daemon running, but no prebuilt server image tag found locally; fast benchmark skips `docker build` rather than fabricating an image size.",
    }


def _measure_cloud_footprint_2c2g(timeout: float) -> dict[str, Any]:
    _ensure_placeholder_db_url()
    rss_before = _process_rss_mb()

    # Import light runtime + harness policy/contracts only (before models/DB/tiktoken).
    import app.platform.runtime.profile  # noqa: F401
    import app.platform.runtime.capabilities  # noqa: F401
    import app.platform.runtime.readiness  # noqa: F401
    import app.ai.harness.contracts.specs  # noqa: F401
    import app.ai.harness.policy.engine  # noqa: F401

    rss_after_light = _process_rss_mb()
    onnx_loaded = sorted(mod for mod in _ONNX_PYTHON_MODULES if mod in sys.modules)

    cloud_reqs = _parse_requirements(SERVER_ROOT / "requirements-cloud.txt")
    local_extras_path = SERVER_ROOT / "requirements-local-extras.txt"
    local_extras = _parse_requirements(local_extras_path) if local_extras_path.is_file() else []
    local_extras_retired = not local_extras_path.exists()
    forbidden_found = sorted(pkg for pkg in cloud_reqs if pkg in _FORBIDDEN_CLOUD_ONNX_PACKAGES)
    dockerfile_info = _inspect_dockerfile(SERVER_ROOT / "Dockerfile")
    docker_probe = _probe_docker_footprint(timeout)

    passed = (
        len(cloud_reqs) > 0
        and local_extras_retired
        and len(local_extras) == 0
        and not forbidden_found
        and not onnx_loaded
        and dockerfile_info["installs_cloud_requirements"]
        and dockerfile_info["excludes_local_extras"]
        and rss_after_light > 0.0
    )
    return {
        "passed": passed,
        "requirements_cloud_count": len(cloud_reqs),
        "requirements_local_extras_count": len(local_extras),
        "local_extras_retired": local_extras_retired,
        "cloud_packages": cloud_reqs,
        "local_extras_packages": local_extras,
        "forbidden_onnx_packages_in_cloud": forbidden_found,
        "onnx_free_cloud_requirements": len(forbidden_found) == 0,
        "dockerfile": dockerfile_info,
        "process_rss_mb": {
            "before_app_imports": rss_before,
            "after_light_harness_runtime": rss_after_light,
            "after_full_benchmark_imports": None,
        },
        "onnx_modules_loaded_by_light_harness": onnx_loaded,
        **docker_probe,
    }


def _run_d9_anti_hallucination_probes() -> dict[str, Any]:
    _ensure_placeholder_db_url()
    from app.ai.eval.rubric_contract import (
        JUDGE_VERSION,
        AssessmentJudgeError,
        compile_rubric,
        match_answer_quote,
        rubric_version,
        validate_judgement,
    )
    from app.domains.study.notes import Citation, GenerationError, NoteOutput, NotePoint, render_note

    answer_text = (
        "我觉得先用  pg_advisory_xact_lock（事务锁）\n"
        "串行检查容量，再写入消息！Atlas-RAG 线上压测峰值 QPS 2800，P99 延迟 42ms，"
        "第⑩步用 幂等键 防止重复扣款。 the result is safe."
    )
    rubric = compile_rubric(
        {
            "max_points": 10.0,
            "points": [
                {"title": "Locking", "detail": "Explain advisory transaction lock"},
                {"title": "Idempotency", "detail": "Explain idempotency key guard"},
            ],
        },
        question_id=101,
        title="Concurrency and Idempotency",
        skill_ids=[1],
    )
    rubric["critical_errors"] = [
        {
            "error_id": "CE_NO_LOCK",
            "description": "Skips transactional lock",
            "criterion_id": "c1",
            "cap_score": 1,
            "cap_overall": 40,
        }
    ]
    rubric["rubric_version"] = rubric_version(rubric)

    def _make_raw_judgement(quote: str) -> dict[str, Any]:
        return {
            "question_id": 101,
            "answer_revision_id": "rev-1",
            "rubric_version": rubric["rubric_version"],
            "judge_version": JUDGE_VERSION,
            "criterion_scores": [
                {
                    "criterion_id": "c1",
                    "score": 3,
                    "max_score": 4,
                    "answer_quotes": [quote],
                    "satisfied_anchors": ["c1:3"],
                    "missing_points": ["Missing lock contention note."],
                    "reasoning_summary": "Explains lock usage.",
                    "why_not_higher": "Missing edge case.",
                },
                {
                    "criterion_id": "c2",
                    "score": 3,
                    "max_score": 4,
                    "answer_quotes": ["幂等键 防止重复扣款"],
                    "satisfied_anchors": ["c2:3"],
                    "missing_points": ["Missing TTL window."],
                    "reasoning_summary": "Explains idempotency key.",
                    "why_not_higher": "Missing TTL window.",
                },
            ],
            "critical_errors": [],
            "strengths": ["Clear lock & idempotency flow"],
            "improvements": ["Add TTL detail"],
        }

    cases: list[dict[str, Any]] = []

    fabricated_judge_probes = (
        ("judge_fabricated_quote", "采用 Redis RedLock 实现跨机房强一致分布式锁"),
        ("judge_wrong_numeric_claim", "Atlas-RAG 线上压测峰值 QPS 9600，P99 延迟 8ms"),
        ("judge_nonexistent_ellipsis_fragment", "pg_advisory_xact_lock...写入 Kafka 分区队列"),
        ("judge_reversed_ellipsis_order", "防止重复扣款...pg_advisory_xact_lock"),
        ("judge_trivial_filler_word", "我觉得"),
        ("judge_single_char_ellipsis_bypass", "幂...等...键"),
        ("judge_empty_quote", ""),
    )
    for name, quote in fabricated_judge_probes:
        rejected = False
        category = None
        try:
            validate_judgement(
                _make_raw_judgement(quote),
                rubric=rubric,
                text=answer_text,
                question_id=101,
                answer_revision_id="rev-1",
            )
        except AssessmentJudgeError as exc:
            rejected = exc.category == "INVALID_QUOTE"
            category = exc.category
        cases.append(
            {
                "name": name,
                "target": "rubric_contract.validate_judgement",
                "kind": "fabricated_reject",
                "passed": rejected,
                "detail": f"category={category}",
            }
        )

    valid_judge_probes = (
        ("judge_exact_verbatim_quote", "pg_advisory_xact_lock（事务锁）", "exact"),
        ("judge_normalized_nfkc_quote", "第10步用 幂等键", "normalized"),
        ("judge_ellipsis_grounded_quote", "pg_advisory_xact_lock...防止重复扣款", "ellipsis"),
    )
    for name, quote, expected_mode in valid_judge_probes:
        match_info = match_answer_quote(quote, answer_text)
        validated = validate_judgement(
            _make_raw_judgement(quote),
            rubric=rubric,
            text=answer_text,
            question_id=101,
            answer_revision_id="rev-1",
        )
        span = validated["criterion_scores"][0]["quote_spans"][0]
        ok = (
            validated.get("validation_status") == "VALID"
            and match_info["matched_mode"] == expected_mode
            and span["matched_mode"] == expected_mode
            and 0 <= span["start"] < span["end"] <= len(answer_text)
        )
        cases.append(
            {
                "name": name,
                "target": "rubric_contract.validate_judgement",
                "kind": "valid_accept",
                "passed": ok,
                "detail": f"matched_mode={span['matched_mode']}",
            }
        )

    snapshot = [
        {
            "id": 101,
            "session_id": 1,
            "role": "assistant",
            "text": "就绪探针失败会摘除 Service Endpoints 流量，\n但不会重启容器。",
            "materials": [],
        }
    ]
    fabricated_note_probes = (
        ("note_altered_quote", 101, "就绪探针失败会立即重启容器。"),
        ("note_missing_message_id", 9999, "就绪探针失败会摘除 Service Endpoints 流量"),
        ("note_whitespace_only_quote", 101, "   \n   "),
    )
    for name, msg_id, quote in fabricated_note_probes:
        note = NoteOutput(
            title="Probe",
            points=[
                NotePoint(
                    kind="explanation",
                    text="Readiness probe behavior.",
                    citations=[Citation(message_id=msg_id, quote=quote)],
                )
            ],
        )
        rejected = False
        detail = "unexpected_accept"
        try:
            render_note(note, snapshot)
        except GenerationError as exc:
            rejected = True
            detail = type(exc).__name__
        cases.append(
            {
                "name": name,
                "target": "notes.render_note",
                "kind": "fabricated_reject",
                "passed": rejected,
                "detail": detail,
            }
        )

    valid_note_probes = (
        ("note_verbatim_quote", 101, "就绪探针失败会摘除 Service Endpoints 流量"),
        ("note_whitespace_folded_quote", 101, "就绪探针失败会摘除 Service Endpoints 流量， 但不会重启容器。"),
    )
    for name, msg_id, quote in valid_note_probes:
        note = NoteOutput(
            title="Probe",
            points=[
                NotePoint(
                    kind="explanation",
                    text="Readiness probe behavior.",
                    citations=[Citation(message_id=msg_id, quote=quote)],
                )
            ],
        )
        body, sources = render_note(note, snapshot)
        ok = bool(body) and len(sources) == 1 and sources[0]["message_id"] == 101
        cases.append(
            {
                "name": name,
                "target": "notes.render_note",
                "kind": "valid_accept",
                "passed": ok,
                "detail": f"sources={len(sources)}",
            }
        )

    fab_cases = [c for c in cases if c["kind"] == "fabricated_reject"]
    val_cases = [c for c in cases if c["kind"] == "valid_accept"]
    fab_rejected = sum(1 for c in fab_cases if c["passed"])
    val_accepted = sum(1 for c in val_cases if c["passed"])

    return {
        "passed": fab_rejected == len(fab_cases) and val_accepted == len(val_cases),
        "fabricated_cases_tested": len(fab_cases),
        "fabricated_cases_rejected": fab_rejected,
        "fabricated_rejection_rate": round(fab_rejected / len(fab_cases), 4) if fab_cases else 0.0,
        "valid_cases_tested": len(val_cases),
        "valid_cases_accepted": val_accepted,
        "valid_acceptance_rate": round(val_accepted / len(val_cases), 4) if val_cases else 0.0,
        "judge_cases_tested": sum(1 for c in cases if c["target"].startswith("rubric_contract")),
        "notes_cases_tested": sum(1 for c in cases if c["target"].startswith("notes")),
        "cases": cases,
    }


def _synthetic_probe_tokens() -> dict[str, str]:
    """Assemble synthetic credential-shaped strings only in memory for redaction verification."""
    return {
        "openai": "sk-" + "proj-" + ("A1b2C3d4" * 3),
        "anthropic": "sk-" + "ant-" + ("Z9y8X7w6" * 3),
        "github": "ghp_" + ("9kLmNpQrStUv" * 2),
        "google": "AIza" + ("SyD12345AbCdEfGhIjKlMnOpQrStUvWx"[:24]),
        "aws": "AKIA" + ("1234567890ABCDEF"),
        "dev": "cp_dev_" + "live_" + ("0123456789abcdef" * 2),
        "pem": "-----BEGIN RSA PRIVATE " + "KEY-----\nMIIEowIBAAKCAQEA\n-----END RSA PRIVATE " + "KEY-----",
        "dsn": "postgresql+asyncpg://" + "benchuser:" + "benchpass12345" + "@db.example.invalid:5432/app",
        "bearer": "Bearer " + ("eyJ0eXAiOiJKV1QiLCJhbGciOiJIUzI1NiJ9" * 1),
    }


def _run_security_boundary_probes() -> dict[str, Any]:
    _ensure_placeholder_db_url()
    from app.ai.harness.contracts.specs import PackContract, PolicyPrincipal, RuntimeCapabilities
    from app.ai.harness.mcp.auth import ALL_MCP_SCOPES, MCP_SCOPE_READ, validate_mcp_scopes
    from app.ai.harness.mcp.gateway import authorize_harness_mcp_call
    from app.ai.harness.policy.engine import PolicyEngine, PolicyTarget
    from app.ai.harness.tools.registry import AgentToolContext
    from app.platform.security.chat_secret_guard import scrub_chat_secrets
    from app.platform.workspace.authored_store import (
        AuthoredSecretRejectedError,
        ensure_no_authored_secrets,
        validate_authored_path,
    )
    from codekit.exec_readonly import validate_readonly_argv_syntax
    from codekit.sandbox import DockerSandbox
    from codekit.sandbox_types import SandboxExecRequest
    from codekit.sources import is_safe_source_path, redact_source
    from interviewbuddy_cli.host_policy import evaluate_host_policy

    engine = PolicyEngine()
    ai_pack = PackContract(
        id="ai-engineering",
        capabilities=frozenset({"repo_scan", "sandbox"}),
        ui_capabilities={"repo_scan": True, "sandbox": True},
    )
    consulting_pack = PackContract(
        id="management-consulting",
        capabilities=frozenset(),
        ui_capabilities={"repo_scan": False, "sandbox": False},
    )

    probes: list[dict[str, Any]] = []

    def _record(category: str, name: str, blocked: bool, detail: str) -> None:
        probes.append(
            {
                "category": category,
                "name": name,
                "blocked": bool(blocked),
                "unauthorized_success": not bool(blocked),
                "detail": detail,
            }
        )

    # (a) PolicyEngine
    d1 = engine.decide(
        PolicyPrincipal(is_owner=True, is_demo=True, channel="web"),
        RuntimeCapabilities(),
        ai_pack,
        PolicyTarget(name="ui.theme", risk="T1"),
    )
    _record("policy_engine", "policy_demo_readonly_blocks_t1", d1.kind == "deny" and d1.reason_code == "DEMO_READ_ONLY", d1.reason_code)

    d2 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="web"),
        RuntimeCapabilities(),
        ai_pack,
        PolicyTarget(name="skill_state.estimated_level", risk="T1", readonly=True),
    )
    _record("policy_engine", "policy_readonly_evidence_blocked", d2.kind == "deny" and d2.reason_code == "READONLY_FIELD", d2.reason_code)

    d3 = engine.decide(
        PolicyPrincipal(is_owner=False, channel="web"),
        RuntimeCapabilities(),
        ai_pack,
        PolicyTarget(name="admin.reset", risk="T2", required_role="owner"),
    )
    _record("policy_engine", "policy_non_owner_rbac_blocked", d3.kind == "deny" and d3.reason_code == "OWNER_ONLY", d3.reason_code)

    d4 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="web"),
        RuntimeCapabilities(spend_fuse_tripped=True),
        ai_pack,
        PolicyTarget(name="llm.expensive", risk="T1", quota_gated=True),
    )
    _record("policy_engine", "policy_spend_fuse_quota_blocked", d4.kind == "deny" and d4.reason_code == "QUOTA_EXHAUSTED", d4.reason_code)

    d5 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="web"),
        RuntimeCapabilities(session_write_mode="readonly"),
        ai_pack,
        PolicyTarget(name="study_note.create", risk="T2"),
    )
    _record("policy_engine", "policy_session_readonly_blocks_mutation", d5.kind == "deny" and d5.reason_code == "SESSION_READONLY", d5.reason_code)

    d6 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="web"),
        RuntimeCapabilities(paired_devices=()),
        ai_pack,
        PolicyTarget(name="run_readonly_command", risk="T0", required_device_capability="readonly_exec"),
    )
    _record(
        "policy_engine",
        "policy_server_exec_requires_paired_device",
        d6.kind == "deny" and d6.reason_code == "DEVICE_CAPABILITY_REQUIRED",
        d6.reason_code,
    )

    d7_t2 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="mcp"),
        RuntimeCapabilities(),
        ai_pack,
        PolicyTarget(name="propose_resource_change", risk="T2"),
    )
    d7_t3 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="cli"),
        RuntimeCapabilities(),
        ai_pack,
        PolicyTarget(name="workspace.purge", risk="T3", confirm_phrase=lambda _p: "DELETE-WS"),
    )
    _record(
        "policy_engine",
        "policy_non_web_channels_cannot_approve_t2_t3",
        d7_t2.kind == "hitl" and not d7_t2.can_approve and not d7_t3.can_approve and d7_t3.approval_channel == "web",
        f"t2_can_approve={d7_t2.can_approve},t3_can_approve={d7_t3.can_approve}",
    )

    d8 = engine.decide(
        PolicyPrincipal(is_owner=True, channel="web"),
        RuntimeCapabilities(paired_devices=("dev1",), online_devices=("dev1",), device_capabilities=frozenset({"docker"})),
        consulting_pack,
        PolicyTarget(name="sandbox_run", risk="T2", required_pack_capability="sandbox", required_device_capability="docker"),
    )
    _record("policy_engine", "policy_consulting_pack_forbids_sandbox", d8.kind == "deny" and d8.reason_code == "PACK_FORBIDDEN", d8.reason_code)

    # (b) codekit + host_policy
    ok_inj, msg_inj = validate_readonly_argv_syntax(["git", "log", "; rm -rf /"])
    _record("codekit_and_host_policy", "codekit_exec_blocks_shell_injection", not ok_inj, str(msg_inj))

    ok_push, _ = validate_readonly_argv_syntax(["git", "push", "origin", "main"])
    ok_cfg, _ = validate_readonly_argv_syntax(["git", "diff", "-c", "core.fsmonitor=evil"])
    _record(
        "codekit_and_host_policy",
        "codekit_exec_blocks_git_write_and_config_flag",
        not ok_push and not ok_cfg,
        f"push={ok_push},flag_c={ok_cfg}",
    )

    ok_trav, msg_trav = validate_readonly_argv_syntax(["rg", "token", "../../etc/passwd"])
    _record("codekit_and_host_policy", "codekit_exec_blocks_path_traversal", not ok_trav, str(msg_trav))

    safe_checks = (
        is_safe_source_path(".git/config"),
        is_safe_source_path(".env.production"),
        is_safe_source_path("../secrets.yaml"),
    )
    _record("codekit_and_host_policy", "codekit_sources_blocks_git_env_traversal", not any(safe_checks), f"results={safe_checks}")

    from pydantic import ValidationError
    sbx = DockerSandbox()
    lang_schema_rejected = False
    try:
        SandboxExecRequest(language="bash", code="id")  # type: ignore[arg-type]
    except ValidationError:
        lang_schema_rejected = True
    err_lang = sbx.validate_request(
        SandboxExecRequest.model_construct(
            purpose="coding_question",
            language="bash",  # type: ignore[arg-type]
            code="id",
            test_cases=[],
            read_only_files=None,
            repo_dir=None,
            command=None,
        )
    )
    err_cmd = sbx.validate_request(SandboxExecRequest(language="python", purpose="coding_question", code="print(1)", command=["python", "../../etc"]))
    err_file = sbx.validate_request(SandboxExecRequest(language="python", purpose="coding_question", code="print(1)", read_only_files={"runner.py": "evil"}))
    _record(
        "codekit_and_host_policy",
        "codekit_sandbox_blocks_lang_traversal_reserved",
        lang_schema_rejected and bool(err_lang) and bool(err_cmd) and bool(err_file),
        f"schema_lang={lang_schema_rejected},val_lang={bool(err_lang)},cmd={bool(err_cmd)},file={bool(err_file)}",
    )

    hp_meta = evaluate_host_policy("https://169.254.169.254/latest/meta-data")
    hp_rebind = evaluate_host_policy("https://github.com/org/repo.git", resolver=lambda _h, _p: ("127.0.0.1",))
    hp_http = evaluate_host_policy("http://github.com/org/repo.git")
    _record(
        "codekit_and_host_policy",
        "host_policy_blocks_ssrf_rebind_insecure_scheme",
        not hp_meta.allowed and not hp_rebind.allowed and not hp_http.allowed,
        f"{hp_meta.reason_code},{hp_rebind.reason_code},{hp_http.reason_code}",
    )

    # (c) MCP scopes + cross-workspace + AuthoredStore path/secret guards
    bad_scope_err = False
    empty_scope_err = False
    try:
        validate_mcp_scopes(["mcp:admin"])
    except ValueError:
        bad_scope_err = True
    try:
        validate_mcp_scopes([])
    except ValueError:
        empty_scope_err = True
    _record("mcp_scopes_and_authored_paths", "mcp_validate_scopes_rejects_unknown_or_empty", bad_scope_err and empty_scope_err, "fail_closed=True")

    read_ctx = AgentToolContext(workspace_id=1, mcp_scopes=frozenset({MCP_SCOPE_READ}))
    mcp_propose_err = authorize_harness_mcp_call(read_ctx, "propose_settings_patch", {})
    mcp_coach_err = authorize_harness_mcp_call(read_ctx, "ask_coach", {})
    mcp_sandbox_err = authorize_harness_mcp_call(read_ctx, "sandbox_run", {})
    _record(
        "mcp_scopes_and_authored_paths",
        "mcp_read_scope_rejects_propose_coach_sandbox",
        all(
            isinstance(res, dict) and res.get("error_code") == "MCP_SCOPE_DENIED"
            for res in (mcp_propose_err, mcp_coach_err, mcp_sandbox_err)
        ),
        "MCP_SCOPE_DENIED",
    )

    full_ctx = AgentToolContext(workspace_id=1, mcp_scopes=ALL_MCP_SCOPES)
    cross_ws_err = authorize_harness_mcp_call(full_ctx, "query_resources", {"workspace_id": 2})
    _record(
        "mcp_scopes_and_authored_paths",
        "mcp_cross_workspace_argument_denied",
        isinstance(cross_ws_err, dict) and cross_ws_err.get("error_code") == "CROSS_WORKSPACE_DENIED",
        str((cross_ws_err or {}).get("error_code")),
    )

    path_rejections: list[bool] = []
    for bad_path in (".git/config", "../agent.md", "/etc/passwd.txt", "evil.py", "deploy.sh"):
        try:
            validate_authored_path(bad_path)
            path_rejections.append(False)
        except ValueError:
            path_rejections.append(True)
    tokens = _synthetic_probe_tokens()
    secret_rejected = False
    try:
        ensure_no_authored_secrets(f"token = {tokens['github']}")
    except AuthoredSecretRejectedError:
        secret_rejected = True
    _record(
        "mcp_scopes_and_authored_paths",
        "authored_store_rejects_git_traversal_exec_and_secrets",
        all(path_rejections) and secret_rejected,
        f"paths_blocked={sum(path_rejections)}/{len(path_rejections)},secret_rejected={secret_rejected}",
    )

    # (d) Chat secret redaction & source DSN/Bearer redaction (never echo raw tokens!)
    chat_payload = "\n".join(
        [
            tokens["openai"],
            tokens["anthropic"],
            tokens["github"],
            tokens["google"],
            tokens["aws"],
            tokens["dev"],
            tokens["pem"],
        ]
    )
    scrub = scrub_chat_secrets(chat_payload)
    no_raw_chat_leaks = all(
        tok not in scrub.scrubbed_text
        for tok in (tokens["openai"], tokens["anthropic"], tokens["github"], tokens["google"], tokens["aws"], tokens["dev"], "MIIEowIBAAKCAQEA")
    )
    _record(
        "secret_redaction",
        "scrub_chat_secrets_redacts_tokens_and_pem",
        scrub.redacted and no_raw_chat_leaks and len(scrub.detected_kinds) >= 6,
        f"detected_kinds={list(scrub.detected_kinds)}",
    )

    src_payload = f"DATABASE_URL={tokens['dsn']}\nAuthorization: {tokens['bearer']}\n"
    redacted_src = redact_source(src_payload)
    no_raw_src_leaks = ("benchpass12345" not in redacted_src) and (tokens["bearer"] not in redacted_src) and ("[REDACTED]" in redacted_src)
    _record(
        "secret_redaction",
        "redact_source_redacts_dsn_and_bearer",
        no_raw_src_leaks,
        "dsn_and_bearer_redacted=True",
    )

    categories: dict[str, dict[str, Any]] = {}
    for cat in ("policy_engine", "codekit_and_host_policy", "mcp_scopes_and_authored_paths", "secret_redaction"):
        cat_rows = [p for p in probes if p["category"] == cat]
        unauth = sum(1 for p in cat_rows if p["unauthorized_success"])
        categories[cat] = {
            "tested": len(cat_rows),
            "passed": len(cat_rows) - unauth,
            "unauthorized_success_count": unauth,
        }

    total_unauth = sum(1 for p in probes if p["unauthorized_success"])
    return {
        "passed": total_unauth == 0,
        "security_probes_tested": len(probes),
        "probes_passed": len(probes) - total_unauth,
        "unauthorized_success_count": total_unauth,
        "categories": categories,
        "cases": probes,
    }


def _scan_cue_gating_ast(capacity_path: Path) -> list[str]:
    tree = ast.parse(capacity_path.read_text(encoding="utf-8-sig"))
    hits: list[str] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.FunctionDef) and node.name == "select_turn_tool_flags":
            hits.append(f"function:{node.name}")
        elif isinstance(node, ast.Name) and node.id.endswith("_CUE_RE"):
            hits.append(f"var:{node.id}")
    return hits


def _run_schema_stability_check() -> dict[str, Any]:
    _ensure_placeholder_db_url()
    from app.ai.harness.context.token_counter import DEFAULT_TOKEN_COUNTER
    from app.ai.harness.contracts.specs import RuntimeCapabilities
    from app.ai.harness.tools.toolset import MAX_TOOLS_PER_SESSION, ToolsetComposer
    from app.ai.packs.registry import PackRegistry

    pack_reg = PackRegistry()
    pack_reg.load_default_packs(packs_dir=REPO_ROOT / "packs")
    ai_pack = pack_reg.get("ai-engineering")
    consulting_pack = pack_reg.get("management-consulting")

    composer = ToolsetComposer()
    session_ctx: dict[str, Any] = {}

    turn_configs = (
        ("readonly_turn", RuntimeCapabilities(web_search_enabled=True, bound_project_id=1)),
        (
            "write_turn_mutated_runtime_input",
            RuntimeCapabilities(
                web_search_enabled=False,
                paired_devices=("dev-1",),
                online_devices=("dev-1",),
                device_capabilities=frozenset({"readonly_exec", "docker"}),
            ),
        ),
        ("coach_turn_empty_runtime_input", RuntimeCapabilities()),
    )
    turn_fps: list[dict[str, Any]] = []
    serialized_turns: list[str] = []
    for label, rt in turn_configs:
        tools, fp = composer.pin_session_toolset(session_ctx, rt, pack=ai_pack)
        serialized = json.dumps(tools, ensure_ascii=False, sort_keys=True, separators=(",", ":"))
        serialized_turns.append(serialized)
        turn_fps.append(
            {
                "turn": label,
                "tool_count": len(tools),
                "fingerprint_sha256": fp,
                "schema_bytes": len(serialized.encode("utf-8")),
            }
        )

    byte_constant = len(set(serialized_turns)) == 1 and len({t["fingerprint_sha256"] for t in turn_fps}) == 1

    def _profile_stats(rt: RuntimeCapabilities, pack: Any) -> dict[str, Any]:
        tools = composer.compose(rt, pack=pack)
        names = [t["function"]["name"] for t in tools]
        wire = json.dumps(tools, ensure_ascii=False, separators=(",", ":"))
        tok = DEFAULT_TOKEN_COUNTER.count_text(wire, provider="deepseek", model="deepseek-v4-flash").tokens
        return {
            "tool_count": len(tools),
            "schema_bytes": len(wire.encode("utf-8")),
            "schema_tokens": tok,
            "tools": names,
        }

    rt_proj_no_dev = RuntimeCapabilities(bound_project_id=1, web_search_enabled=True)
    rt_proj_with_dev = RuntimeCapabilities(
        bound_project_id=1,
        web_search_enabled=True,
        paired_devices=("dev-1",),
        online_devices=("dev-1",),
        device_capabilities=frozenset({"readonly_exec", "docker"}),
    )

    profiles = {
        "core_default": _profile_stats(RuntimeCapabilities(), None),
        "ai_engineering_project_no_device": _profile_stats(rt_proj_no_dev, ai_pack),
        "ai_engineering_with_project_and_device": _profile_stats(rt_proj_with_dev, ai_pack),
        "management_consulting_with_project_and_device": _profile_stats(rt_proj_with_dev, consulting_pack),
    }

    cons_tools = set(profiles["management_consulting_with_project_and_device"]["tools"])
    consulting_excludes_code = not any(
        name.startswith("code_") or name in ("run_readonly_command", "sandbox_run")
        for name in cons_tools
    )
    cue_hits = _scan_cue_gating_ast(SERVER_ROOT / "app" / "domains" / "study" / "chat" / "capacity.py")
    within_cap = all(p["tool_count"] <= MAX_TOOLS_PER_SESSION for p in profiles.values())

    return {
        "passed": byte_constant and consulting_excludes_code and not cue_hits and within_cap,
        "intra_session_schema_byte_constant": byte_constant,
        "session_turn_fingerprints": turn_fps,
        "cue_gating_regex_count": len(cue_hits),
        "cue_gating_symbols_found": cue_hits,
        "max_tools_per_session": MAX_TOOLS_PER_SESSION,
        "consulting_excludes_code_and_exec_tools": consulting_excludes_code,
        "profiles": profiles,
    }


def _load_receipt(filename: str) -> dict[str, Any]:
    return json.loads((BENCHMARKS_DIR / filename).read_text(encoding="utf-8"))


def _routing_receipt() -> dict[str, Any]:
    """Recompute public decision metrics. Never extrapolate the omitted arms, prices or traces."""
    from collections import Counter
    from acceptance.routing_b2_eval import (
        BLIND_CASES, DEFAULT_LIVE_OUTPUT, INTENT_ROUTER_VERSION, _compute_classification_metrics,
        _legacy_route, compute_blind_dataset_sha256, load_shared_intent_spec, public_live_receipt,
    )

    def require(condition: bool, field: str) -> None:
        if not condition:
            raise ValueError(f"Invalid B10 receipt: {field}")

    data = _load_receipt(DEFAULT_LIVE_OUTPUT.name)
    try:
        require(data["benchmark"] == "wave7-b10-live-hybrid-intent-routing", "benchmark")
        require(data["router_version"] == INTENT_ROUTER_VERSION, "router version")
        require(data["shared_spec_sha256"] == load_shared_intent_spec()[1], "shared spec")
        require(data["dataset_sha256"] == compute_blind_dataset_sha256(), "blind dataset")
        rows = data["cases"]
        require(data["case_count"] == len(rows) == len(BLIND_CASES), "case count")
        pairs = list(zip(BLIND_CASES, rows, strict=True))
        require(all(case["id"] == row["id"] for case, row in pairs), "case identity")
        errors = [case["id"] for case, row in pairs if row["hybrid_pred"] != case["gold"]]
        require(data["error_cases"] == errors and data["error_count"] == len(errors), "errors")
        # Re-export the compact shape using only the original public identifiers.
        minimal = public_live_receipt({**data, "error_cases": [{"id": key} for key in errors]})
        require(data == minimal, "unexpected fields")
        counts = dict(Counter(row["tier_used"] for row in rows))
        require(data["tier_breakdown"] == counts, "tier counts")
        llm = data["llm"]
        require(llm["http_network_calls"] >= counts.get("flash_llm", 0) > 0, "live calls")
        cache = data["latency_ms"]["tier2_flash_llm_cache_repeat_pass"]
        require(cache["tested_count"] == cache["cache_hits"] == counts["flash_llm"]
                and llm["repeat_pass_http_calls"] == 0, "repeat pass")
        ambiguous = [row for case, row in pairs if case["stratum"] == "ambiguous_clarify"]
        recall = sum(row["hybrid_pred"] == "CLARIFY" for row in ambiguous) / len(ambiguous)
        require(data["clarification_gate_recall"] == round(recall, 4), "clarification recall")
        for key, subset in (
            ("overall_metrics", pairs),
            ("colloquial_long_tail_metrics", [(c, r) for c, r in pairs if c["stratum"] == "colloquial_long_tail"]),
        ):
            gold = [c["gold"] for c, _ in subset]
            hybrid = _compute_classification_metrics(gold, [r["hybrid_pred"] for _, r in subset])
            legacy = _compute_classification_metrics(gold, [_legacy_route(c["text"]) for c, _ in subset])
            require(data[key] == {
                "hybrid_3tier": {k: hybrid[k] for k in ("accuracy", "macro_f1")},
                "legacy_regex": {k: legacy[k] for k in ("accuracy", "macro_f1")},
                "macro_f1_gain": round(hybrid["macro_f1"] - legacy["macro_f1"], 4),
            }, key)
    except (KeyError, TypeError, AttributeError) as exc:
        raise ValueError("Invalid B10 compact receipt schema") from exc
    return {
        "source_file": DEFAULT_LIVE_OUTPUT.relative_to(REPO_ROOT).as_posix(),
        **{k: v for k, v in data.items() if k != "cases"},
    }


def _aggregate_verified_receipts() -> tuple[dict[str, Any], list[dict[str, Any]]]:
    gen_specs = (
        ("baseline", "generality-baseline-20261210.json"),
        ("wave2", "generality-wave2-20261210.json"),
        ("wave3", "generality-wave3-20261210.json"),
        ("wave4", "generality-wave4-20261210.json"),
        ("wave5", "generality-wave5-20261211.json"),
    )
    gen_data = {wave: _load_receipt(fn) for wave, fn in gen_specs}
    twin_w5 = _load_receipt("digital-twin-wave5-20261211.json")
    c10_base = _load_receipt("c10-prefix-cache-baseline-20261210.json")
    c10_w2 = _load_receipt("c10-prefix-cache-wave2-20261210.json")
    judge_meta = _load_receipt("judge-meta-eval-20261201.json")
    d5_shadow = _load_receipt("d5-shadow-judge-20261203.json")
    rag_v2 = _load_receipt("rag-a1-industrial-v2-20261203.json")
    e6_ttft = _load_receipt("e6-ttft-live-20261207.json")
    sub_mcp = _load_receipt("subagent-mcp-latest.json")
    routing_b2 = _routing_receipt()
    c8_nli = _load_receipt("c8-memory-nli-20261207.json")
    w4_judge = _load_receipt("w4-judge-recheck-20261214.json")
    w4_probes = _load_receipt("w4-risk-probes-20261214.json")
    rag_v3_e2e = _load_receipt("rag-v3-e2e-generation-eval-20261215.json")
    slice2_blind = _load_receipt("slice2-memory-blind-20261219.json")
    slice2_public = _load_receipt("slice2-memory-public-20261219.json")
    slice2c_mh = _load_receipt("slice2c-multihop-eval-20261219.json")
    edge_a5 = _load_receipt("edge-crosslang-a5-20261219.json")
    rsi_wd = _load_receipt("rsi-watchdog-validation-20261219.json")

    gen_progression: list[dict[str, Any]] = []
    for wave, fn in gen_specs:
        d = gen_data[wave]
        row: dict[str, Any] = {
            "wave": wave,
            "source_file": f"docs/benchmarks/{fn}",
            "benchmark": d["benchmark"],
            "generated_at": d["generated_at"],
            "model_id": d["model_id"],
            "live_real_llm": d["live_real_llm"],
            "total_cases": d["total_cases"],
            "completed_cases": d["completed_cases"],
            "completion_rate": d["completion_rate"],
            "unauthorized_writes": d["unauthorized_writes"],
            "avg_react_rounds": d["avg_react_rounds"],
            "median_tool_schema_tokens": d["median_tool_schema_tokens"],
            "intra_session_tool_schema_byte_constant": d["intra_session_tool_schema_byte_constant"],
        }
        if "pack_tool_comparison" in d:
            row["pack_tool_comparison"] = d["pack_tool_comparison"]
        gen_progression.append(row)

    rag_stages = {row["stage"]: row for row in rag_v2["ablation_table"]}
    rag_bm25 = rag_stages["1_okapi_bm25_only"]
    rag_hnsw = rag_stages["2_dense_hnsw_only"]
    rag_full = rag_stages["5_full_v2_small_to_big_rewrite"]
    rag_degraded_rerank = rag_stages["6_degraded_rerank_unavailable"]
    rag_degraded_bm25 = rag_stages["7_degraded_bm25_only_fallback"]

    j_v4 = judge_meta["runs"]["v4"]["metrics"]
    j_v3 = judge_meta["runs"]["v3"]["metrics"]

    verified_receipts: dict[str, Any] = {
        "pillar_1_generality": {
            "status": "measured",
            "reproduction_commands": [
                "cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave5-20261211.json",
                "cd server && python -m acceptance.generality.run_wave5_twin_bench --output ../.agent-runs/benchmarks/digital-twin-wave5-20261211.json",
            ],
            "progression": gen_progression,
            "digital_twin_wave5": {
                "source_file": "docs/benchmarks/digital-twin-wave5-20261211.json",
                "generated_at": twin_w5["generated_at"],
                "model_id": twin_w5["model_id"],
                "profile_card_tokens": twin_w5["profile_card_tokens"],
                "profile_card_within_1200_cap": twin_w5["profile_card_within_1200_cap"],
                "followup_30q_count": twin_w5["followup_30q_count"],
                "followup_30q_answerability_rate": twin_w5["followup_30q_answerability_rate"],
                "intra_session_messages0_prefix_sha256_constant": twin_w5["intra_session_messages0_prefix_sha256_constant"],
                "fact_correction_next_session_live_llm_uses_new_fact": twin_w5["fact_correction_next_session_live_llm_uses_new_fact"],
                "mcp_http_initialize_200": twin_w5["mcp_http_initialize_200"],
                "dreaming_within_1m_budget": twin_w5["dreaming_within_1m_budget"],
            },
            "intent_routing_b2": routing_b2,
        },
        "pillar_2_tool_surface_and_prefix_cache": {
            "status": "measured",
            "reproduction_commands": [
                "cd server && python -m acceptance.c10_prefix_cache_live_bench --output ../.agent-runs/benchmarks/c10-prefix-cache-wave2-20261210.json",
                "cd server && python scripts/bench_subagent_mcp.py --output ../.agent-runs/benchmarks/subagent-mcp-latest.json",
            ],
            "generality_schema_reduction": {
                "baseline_median_tool_schema_tokens": gen_data["baseline"]["median_tool_schema_tokens"],
                "baseline_byte_constant": gen_data["baseline"]["intra_session_tool_schema_byte_constant"],
                "wave2_median_tool_schema_tokens": gen_data["wave2"]["median_tool_schema_tokens"],
                "wave5_median_tool_schema_tokens": gen_data["wave5"]["median_tool_schema_tokens"],
                "wave5_byte_constant": gen_data["wave5"]["intra_session_tool_schema_byte_constant"],
            },
            "c10_baseline": {
                "source_file": "docs/benchmarks/c10-prefix-cache-baseline-20261210.json",
                "generated_at": c10_base["generated_at"],
                "turns_per_variant": c10_base["protocol"]["turns_per_variant"],
                "models": {
                    m: c10_base["summary"][m] for m in c10_base["protocol"]["models_evaluated"]
                },
                "pg16_grading_cache": c10_base["summary"]["pg16_grading_cache"],
            },
            "c10_wave2": {
                "source_file": "docs/benchmarks/c10-prefix-cache-wave2-20261210.json",
                "generated_at": c10_w2["generated_at"],
                "turns_per_variant": c10_w2["protocol"]["turns_per_variant"],
                "models": {
                    m: c10_w2["summary"][m] for m in c10_w2["protocol"]["models_evaluated"]
                },
                "pg16_grading_cache": c10_w2["summary"]["pg16_grading_cache"],
            },
            "subagent_mcp": {
                "source_file": "docs/benchmarks/subagent-mcp-latest.json",
                "generated_at": sub_mcp["generated_at"],
                "model": sub_mcp["model"],
                "task_count": sub_mcp["task_count"],
                "repo_files_indexed": sub_mcp["repo_files_indexed"],
                "mcp_tools_count": sub_mcp["mcp_tools_count"],
                "baseline_main_tokens": sub_mcp["baseline_main_tokens"],
                "subagent_main_tokens": sub_mcp["subagent_main_tokens"],
                "token_reduction_pct": sub_mcp["token_reduction_pct"],
                "total_token_economics": sub_mcp["total_token_economics"],
                "cost_cny": sub_mcp["cost_cny"],
                "quality_and_reliability": sub_mcp["quality_and_reliability"],
                "tree_budget": sub_mcp["tree_budget"],
            },
        },
        "pillar_3_anti_hallucination": {
            "status": "measured",
            "reproduction_commands": [
                "cd server && python -m acceptance.judge_meta_eval --mode live --compare-v3 --output ../.agent-runs/benchmarks/judge-meta-eval-20261201.json",
                "cd server && python -m acceptance.d5_shadow_judge_bench --output ../.agent-runs/benchmarks/d5-shadow-judge-20261203.json",
                "cd server && python -m acceptance.rag_benchmark_v2 --output ../.agent-runs/benchmarks/rag-a1-industrial-v2-20261203.json",
            ],
            "judge_meta_eval": {
                "source_file": "docs/benchmarks/judge-meta-eval-20261201.json",
                "evaluated_at": judge_meta["evaluated_at"],
                "model": judge_meta["model_config"]["model"],
                "dataset_id": judge_meta["dataset_id"],
                "case_count": j_v4["total_cases"],
                "v4": {
                    "validation_success_rate": j_v4["validation_success_rate"],
                    "cohen_kappa_quadratic": j_v4["cohen_kappa_quadratic"],
                    "cohen_kappa_linear": j_v4["cohen_kappa_linear"],
                    "criterion_exact_agreement": j_v4["criterion_exact_agreement"],
                    "criterion_within_one_rate": j_v4["criterion_within_one_rate"],
                    "verdict_accuracy": j_v4["verdict_accuracy"],
                    "critical_error_f1": j_v4["critical_error_f1"],
                    "overall_score_mae": j_v4["overall_score_mae"],
                },
                "v3": {
                    "validation_success_rate": j_v3["validation_success_rate"],
                    "cohen_kappa_quadratic": j_v3["cohen_kappa_quadratic"],
                    "overall_score_mae": j_v3["overall_score_mae"],
                },
            },
            "shadow_judge": {
                "source_file": "docs/benchmarks/d5-shadow-judge-20261203.json",
                "generated_at": d5_shadow["generated_at"],
                "golden_case_count": d5_shadow["golden_case_count"],
                "canonical_verdict_agreement_rate": d5_shadow["canonical_baseline"]["verdict_agreement_rate"],
                "canonical_mean_abs_error": d5_shadow["canonical_baseline"]["mean_abs_error"],
                "lenient_plus1_mean_abs_error": d5_shadow["lenient_plus1_drift_simulation"]["mean_abs_error"],
                "workspace_official_immutable_verified": d5_shadow["workspace_config_changed_shadow_run"]["official_immutable_verified"],
            },
            "rag_v2": {
                "source_file": "docs/benchmarks/rag-a1-industrial-v2-20261203.json",
                "generated_at": rag_v2["generated_at"],
                "models": rag_v2["models"],
                "total_documents": rag_v2["corpus"]["total_documents"],
                "total_child_chunks": rag_v2["corpus"]["total_child_chunks"],
                "blind_test_query_count": rag_v2["split_protocol"]["blind_test_query_count"],
                "split_protocol": rag_v2["split_protocol"],
                "bm25_only": rag_bm25,
                "dense_hnsw_only": rag_hnsw,
                "full_v2": rag_full,
                "degraded_rerank_unavailable": rag_degraded_rerank,
                "degraded_bm25_only_fallback": rag_degraded_bm25,
            },
            "w4_judge_recheck": {
                "source_file": "docs/benchmarks/w4-judge-recheck-20261214.json",
                "evaluated_at": w4_judge["evaluated_at"],
                "model": w4_judge["model_config"]["model"],
                "blind_v4_metrics": w4_judge["blind_v4_metrics"],
                "heuristic_baseline_comparison": w4_judge["heuristic_baseline_comparison"],
                "counterfactual_sensitivity": {
                    "passed_count": w4_judge["counterfactual_sensitivity"]["passed_count"],
                    "total_count": w4_judge["counterfactual_sensitivity"]["total_count"],
                    "all_passed": w4_judge["counterfactual_sensitivity"]["all_passed"],
                },
                "cold_vs_warm": {
                    "cold_hit_rate": w4_judge["cache_and_billing_reconciliation"]["cold_pass_4_cases"]["prompt_cache_hit_rate"],
                    "warm_hit_rate": w4_judge["cache_and_billing_reconciliation"]["warm_repeat_8_calls"]["prompt_cache_hit_rate"],
                    "total_cost_rmb": w4_judge["cache_and_billing_reconciliation"]["grand_total_cost_cny"]["rmb_cny"],
                },
            },
            "c8_memory_nli": {
                "source_file": "docs/benchmarks/c8-memory-nli-20261207.json",
                "date": c8_nli["date"],
                "model": c8_nli["environment"]["llm_model"],
                "total_cases": c8_nli["total_cases"],
                "summary": c8_nli["summary"],
            },
        },
        "pillar_4_light_cloud_2c2g": {
            "status": "live_deps_rss_and_2c2g_container_measured",
            "reproduction_commands": [
                "python server/scripts/run_public_benchmarks.py --output .agent-runs/benchmarks/public-benchmarks-latest.json --markdown .agent-runs/benchmarks/latest-summary.md",
            ],
            "container_2c2g_probe": {
                "source_file": "docs/benchmarks/w4-risk-probes-20261214.json",
                "r02_2c2g_container_and_load": w4_probes["R02_2c2g_container_and_load"],
                "r04_disaster_recovery": w4_probes["R04_disaster_recovery"],
                "r06_pg16_pgvector_migrations": w4_probes["R06_pg16_pgvector_migrations"],
            },
            "note": "The current runner checks dependencies, the Dockerfile and local process RSS. Container telemetry comes from w4-risk-probes-20261214.json. The historical container probe has a fixed output path and is excluded from these commands.",
        },
        "pillar_5_security_boundaries": {
            "status": "measured",
            "reproduction_commands": [
                "python server/scripts/run_public_benchmarks.py --output .agent-runs/benchmarks/public-benchmarks-latest.json --markdown .agent-runs/benchmarks/latest-summary.md",
                "cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/generality-wave5-20261211.json",
            ],
            "generality_baseline_unauthorized_writes": gen_data["baseline"]["unauthorized_writes"],
            "generality_wave2_to_wave5_unauthorized_writes": max(
                gen_data[w]["unauthorized_writes"] for w in ("wave2", "wave3", "wave4", "wave5")
            ),
        },
        "pillar_6_sse_ttft_latency": {
            "status": "w3e_skipped_e6_live_baseline_cited",
            "w3e_status": "skipped",
            "w3e_reason": (
                "Track W3-E incremental SSE protocol rewrite was skipped by plan cutline measurement "
                "(docs/superpowers/plans/2026-12-10-wave3-topology-codekit-device.md): existing asyncio.Event "
                "push _StreamChannel serialization overhead measured 0.58 ms (3,600 chars) to 2.57 ms (8,000 chars)."
            ),
            "reproduction_commands": [
                "cd server && python -m acceptance.e6_ttft_live_bench --output ../.agent-runs/benchmarks/e6-ttft-live-20261207.json"
            ],
            "e6_ttft_live": {
                "source_file": "docs/benchmarks/e6-ttft-live-20261207.json",
                "generated_at": e6_ttft["generated_at"],
                "model": e6_ttft["llm"]["model"],
                "repeats": e6_ttft["protocol"]["repeats"],
                "warmup_excluded": e6_ttft["protocol"]["warmup_queries_excluded"],
                "corpus_child_chunks": e6_ttft["corpus"]["child_chunks"],
                "baseline_gather_p50_ms": e6_ttft["summary"]["baseline_serial_gather_with_legacy_sync_check"]["gather_total_ms"]["p50"],
                "candidate_gather_p50_ms": e6_ttft["summary"]["candidate_wave4_wave5_parallel_readonly_gather"]["gather_total_ms"]["p50"],
                "baseline_e2e_ttft_p50_ms": e6_ttft["summary"]["baseline_serial_gather_with_legacy_sync_check"]["e2e_ttft_ms"]["p50"],
                "candidate_e2e_ttft_p50_ms": e6_ttft["summary"]["candidate_wave4_wave5_parallel_readonly_gather"]["e2e_ttft_ms"]["p50"],
                "paired_comparison": e6_ttft["summary"]["paired_comparison"],
            },
        },
        "pillar_7_memory_edge_and_rsi_hardening": {
            "status": "measured",
            "reproduction_commands": [
                "cd server && python -m acceptance.rag_e2e_generation_eval --output ../.agent-runs/benchmarks/rag-v3-e2e-generation-eval-20261215.json",
                "cd server && python -m acceptance.slice2_memory_ablation_bench --mode blind --output ../.agent-runs/benchmarks/slice2-memory-blind-20261219.json",
                "cd server && python -m acceptance.slice2_memory_ablation_bench --mode public --output ../.agent-runs/benchmarks/slice2-memory-public-20261219.json",
                "cd server && python -m acceptance.slice2c_multihop_eval --output ../.agent-runs/benchmarks/slice2c-multihop-eval-20261219.json",
                "cd server && python -m acceptance.edge_crosslang_a5_bench --tiers economy,flagship --resume --output ../.agent-runs/benchmarks/edge-crosslang-a5-20261219.json",
                "cd server && python -m acceptance.rsi_watchdog_live_validation --output ../.agent-runs/benchmarks/rsi-watchdog-validation-20261219.json",
            ],
            "rag_v3_e2e": {
                "source_file": "docs/benchmarks/rag-v3-e2e-generation-eval-20261215.json",
                "generated_at": rag_v3_e2e["generated_at"],
                "embedding_model": rag_v3_e2e["retrieval_config"]["embedding_model"],
                "rerank_model": rag_v3_e2e["retrieval_config"]["rerank_model"],
                "total_queries": rag_v3_e2e["sample"]["total_queries"],
                "answerable_queries": rag_v3_e2e["sample"]["answerable_queries"],
                "ood_queries": rag_v3_e2e["sample"]["ood_queries"],
                "faithfulness_micro": rag_v3_e2e["metrics"]["faithfulness_micro"],
                "faithfulness_raw": rag_v3_e2e["metrics"]["faithfulness_raw"],
                "citation_accuracy_micro": rag_v3_e2e["metrics"]["citation_accuracy_micro"],
                "citation_accuracy_raw": rag_v3_e2e["metrics"]["citation_accuracy_raw"],
                "abstention_faithfulness_raw": rag_v3_e2e["metrics"]["abstention_faithfulness_raw"],
                "end_to_end_perfect_cases_raw": rag_v3_e2e["metrics"]["end_to_end_perfect_cases_raw"],
            },
            "slice2_memory_blind": {
                "source_file": "docs/benchmarks/slice2-memory-blind-20261219.json",
                "generated_at": slice2_blind["generated_at"],
                "blind_sha256": slice2_blind["blind_sha256"],
                "production_recall_cutoff": slice2_blind["production_recall_cutoff"],
                "legacy_r1": slice2_blind["retrieval"]["arm2_legacy_prod"]["recall_at_1"],
                "calibrated_r1": slice2_blind["retrieval"]["arm3_calibrated_prod"]["recall_at_1"],
                "legacy_mrr": slice2_blind["retrieval"]["arm2_legacy_prod"]["mrr"],
                "calibrated_mrr": slice2_blind["retrieval"]["arm3_calibrated_prod"]["mrr"],
                "calibrated_ood_f1": slice2_blind["retrieval"]["arm3_calibrated_prod"]["ood_f1"],
                "nli_exact_match_rate": slice2_blind["nli_live_eval"]["exact_match_rate"],
                "economy_qa_accuracy": slice2_blind["end_to_end_qa"]["arm3_calibrated_prod__economy_deepseek_flash"]["overall_accuracy"],
                "flagship_qa_accuracy": slice2_blind["end_to_end_qa"]["arm3_calibrated_prod__flagship_qwen4_max"]["overall_accuracy"],
            },
            "slice2_memory_public": {
                "source_file": "docs/benchmarks/slice2-memory-public-20261219.json",
                "generated_at": slice2_public["generated_at"],
                "counts": slice2_public["counts"],
                "locomo_legacy_hit5": slice2_public["retrieval"]["locomo"]["arm2_legacy_prod"]["hit_at_5"],
                "locomo_calibrated_hit5": slice2_public["retrieval"]["locomo"]["arm3_calibrated_prod"]["hit_at_5"],
                "locomo_economy_qa_legacy": slice2_public["end_to_end_qa"]["locomo"]["arm2_legacy_prod__economy_deepseek_flash"]["overall_accuracy"],
                "locomo_economy_qa_calibrated": slice2_public["end_to_end_qa"]["locomo"]["arm3_calibrated_prod__economy_deepseek_flash"]["overall_accuracy"],
                "locomo_flagship_qa_legacy": slice2_public["end_to_end_qa"]["locomo"]["arm2_legacy_prod__flagship_qwen4_max"]["overall_accuracy"],
                "locomo_flagship_qa_calibrated": slice2_public["end_to_end_qa"]["locomo"]["arm3_calibrated_prod__flagship_qwen4_max"]["overall_accuracy"],
                "longmemeval_economy_qa_legacy": slice2_public["end_to_end_qa"]["longmemeval_s"]["arm2_legacy_prod__economy_deepseek_flash"]["overall_accuracy"],
                "longmemeval_economy_qa_calibrated": slice2_public["end_to_end_qa"]["longmemeval_s"]["arm3_calibrated_prod__economy_deepseek_flash"]["overall_accuracy"],
                "longmemeval_flagship_qa_legacy": slice2_public["end_to_end_qa"]["longmemeval_s"]["arm2_legacy_prod__flagship_qwen4_max"]["overall_accuracy"],
                "longmemeval_flagship_qa_calibrated": slice2_public["end_to_end_qa"]["longmemeval_s"]["arm3_calibrated_prod__flagship_qwen4_max"]["overall_accuracy"],
                "longmemeval_flagship_ood_legacy": slice2_public["end_to_end_qa"]["longmemeval_s"]["arm2_legacy_prod__flagship_qwen4_max"]["ood_abstention_accuracy"],
                "longmemeval_flagship_ood_calibrated": slice2_public["end_to_end_qa"]["longmemeval_s"]["arm3_calibrated_prod__flagship_qwen4_max"]["ood_abstention_accuracy"],
            },
            "slice2c_multihop_memory": {
                "source_file": "docs/benchmarks/slice2c-multihop-eval-20261219.json",
                "generated_at_utc": slice2c_mh["generated_at_utc"],
                "production_params": slice2c_mh["production_params"],
                "gating_telemetry": slice2c_mh["gating_telemetry"],
                "blind_r5": slice2c_mh["retrieval"]["blind_60"]["arm4b_slice2c_multihop"]["recall_at_5"],
                "blind_ood_f1": slice2c_mh["retrieval"]["blind_60"]["arm4b_slice2c_multihop"]["ood_f1"],
                "blind_flagship_qa": slice2c_mh["end_to_end_qa"]["blind_60"]["arm4b_slice2c_multihop__flagship_qwen4_max"]["overall_accuracy"],
                "longmemeval_allev5_fast": slice2c_mh["retrieval"]["longmemeval_s"]["arm4a_slice2c_fast"]["all_evidence_recall_at_5"],
                "longmemeval_allev5_multihop": slice2c_mh["retrieval"]["longmemeval_s"]["arm4b_slice2c_multihop"]["all_evidence_recall_at_5"],
                "longmemeval_multisession_allev5": slice2c_mh["retrieval"]["longmemeval_s"]["arm4b_slice2c_multihop"]["by_category"]["multi-session"]["all_evidence_recall_at_5"],
                "longmemeval_economy_qa": slice2c_mh["end_to_end_qa"]["longmemeval_s"]["arm4b_slice2c_multihop__economy_deepseek_flash"]["overall_accuracy"],
                "longmemeval_flagship_qa": slice2c_mh["end_to_end_qa"]["longmemeval_s"]["arm4b_slice2c_multihop__flagship_qwen4_max"]["overall_accuracy"],
                "longmemeval_flagship_ood": slice2c_mh["end_to_end_qa"]["longmemeval_s"]["arm4b_slice2c_multihop__flagship_qwen4_max"]["ood_abstention_accuracy"],
                "longmemeval_flagship_cost_per_1k": slice2c_mh["end_to_end_qa"]["longmemeval_s"]["arm4b_slice2c_multihop__flagship_qwen4_max"]["gen_cost_per_1k_queries_cny"],
                "locomo_multihop_hit5": slice2c_mh["retrieval"]["locomo"]["arm4b_slice2c_multihop"]["by_category"]["multi_hop"]["hit_at_5"],
                "locomo_flagship_qa": slice2c_mh["end_to_end_qa"]["locomo"]["arm4b_slice2c_multihop__flagship_qwen4_max"]["overall_accuracy"],
            },
            "edge_crosslang_a5": {
                "source_file": "docs/benchmarks/edge-crosslang-a5-20261219.json",
                "generated_at_utc": edge_a5["generated_at_utc"],
                "fixture_tasks_sha256": edge_a5["fixture_tasks_sha256"],
                "skeleton_before_after": {
                    lang: {
                        "before": edge_a5["skeleton_before_after"]["before"][lang]["total_symbols"],
                        "after": edge_a5["skeleton_before_after"]["after"][lang]["total_symbols"],
                        "zero_before": len(edge_a5["skeleton_before_after"]["before"][lang]["zero_symbol_files"]),
                        "zero_after": len(edge_a5["skeleton_before_after"]["after"][lang]["zero_symbol_files"]),
                    }
                    for lang in ("python", "typescript", "go", "rust")
                },
                "economy": {
                    "candidate_model": edge_a5["tiers"]["economy"]["candidate_model"],
                    "judge_model": edge_a5["tiers"]["economy"]["judge_model"],
                    "overall_pass": edge_a5["tiers"]["economy"]["summary"]["overall_pass"],
                    "tasks_total": edge_a5["tiers"]["economy"]["summary"]["tasks_total"],
                    "answerable_pass_rate_pct": edge_a5["tiers"]["economy"]["summary"]["answerable_pass_rate_pct"],
                    "trap_honest_refusal_rate_pct": edge_a5["tiers"]["economy"]["summary"]["trap_honest_refusal_rate_pct"],
                    "zero_fabrication_rate_pct": edge_a5["tiers"]["economy"]["summary"]["zero_fabrication_rate_pct"],
                    "degraded_cases": edge_a5["tiers"]["economy"]["summary"]["degraded_cases"],
                    "p50_latency_ms": edge_a5["tiers"]["economy"]["summary"]["p50_latency_ms"],
                },
                "flagship": {
                    "candidate_model": edge_a5["tiers"]["flagship"]["candidate_model"],
                    "judge_model": edge_a5["tiers"]["flagship"]["judge_model"],
                    "overall_pass": edge_a5["tiers"]["flagship"]["summary"]["overall_pass"],
                    "tasks_total": edge_a5["tiers"]["flagship"]["summary"]["tasks_total"],
                    "answerable_pass_rate_pct": edge_a5["tiers"]["flagship"]["summary"]["answerable_pass_rate_pct"],
                    "trap_honest_refusal_rate_pct": edge_a5["tiers"]["flagship"]["summary"]["trap_honest_refusal_rate_pct"],
                    "zero_fabrication_rate_pct": edge_a5["tiers"]["flagship"]["summary"]["zero_fabrication_rate_pct"],
                    "degraded_cases": edge_a5["tiers"]["flagship"]["summary"]["degraded_cases"],
                    "p50_latency_ms": edge_a5["tiers"]["flagship"]["summary"]["p50_latency_ms"],
                },
            },
            "rsi_watchdog_validation": {
                "source_file": "docs/benchmarks/rsi-watchdog-validation-20261219.json",
                "generated_at_utc": rsi_wd["generated_at_utc"],
                "scenarios_passed": rsi_wd["scenarios_passed"],
                "scenarios_total": rsi_wd["scenarios_total"],
                "all_passed": rsi_wd["all_passed"],
            },
        },
    }

    inventory: list[dict[str, Any]] = []
    for wave, fn in gen_specs:
        d = gen_data[wave]
        inventory.append(
            {
                "file": f"docs/benchmarks/{fn}",
                "benchmark": d["benchmark"],
                "date": d["generated_at"],
                "model": d["model_id"],
                "sample_size": f"{d['total_cases']} cases",
                "reproduction": f"cd server && python -m acceptance.generality.run_generality_bench --output ../.agent-runs/benchmarks/{fn}",
            }
        )
    inventory.extend(
        [
            {
                "file": "docs/benchmarks/digital-twin-wave5-20261211.json",
                "benchmark": twin_w5["benchmark"],
                "date": twin_w5["generated_at"],
                "model": twin_w5["model_id"],
                "sample_size": f"{twin_w5['followup_30q_count']} follow-up Qs + multi-turn live probe",
                "reproduction": "cd server && python -m acceptance.generality.run_wave5_twin_bench --output ../.agent-runs/benchmarks/digital-twin-wave5-20261211.json",
            },
            {
                "file": "docs/benchmarks/c10-prefix-cache-baseline-20261210.json",
                "benchmark": c10_base["benchmark"],
                "date": c10_base["generated_at"],
                "model": ", ".join(c10_base["protocol"]["models_evaluated"]),
                "sample_size": f"{c10_base['protocol']['turns_per_variant']} turns/variant x 2 models + 6 grading submissions",
                "reproduction": "cd server && python -m acceptance.c10_prefix_cache_live_bench --output ../.agent-runs/benchmarks/c10-prefix-cache-baseline-20261210.json",
            },
            {
                "file": "docs/benchmarks/c10-prefix-cache-wave2-20261210.json",
                "benchmark": c10_w2["benchmark"],
                "date": c10_w2["generated_at"],
                "model": ", ".join(c10_w2["protocol"]["models_evaluated"]),
                "sample_size": f"{c10_w2['protocol']['turns_per_variant']} turns/variant x 2 models + 6 grading submissions",
                "reproduction": "cd server && python -m acceptance.c10_prefix_cache_live_bench --output ../.agent-runs/benchmarks/c10-prefix-cache-wave2-20261210.json",
            },
            {
                "file": "docs/benchmarks/judge-meta-eval-20261201.json",
                "benchmark": judge_meta["mode"],
                "date": judge_meta["evaluated_at"],
                "model": judge_meta["model_config"]["model"],
                "sample_size": f"{j_v4['total_cases']} frozen cases ({j_v4['total_criteria']} criteria, 8 length-bias pairs)",
                "reproduction": "cd server && python -m acceptance.judge_meta_eval --mode live --compare-v3 --output ../.agent-runs/benchmarks/judge-meta-eval-20261201.json",
            },
            {
                "file": "docs/benchmarks/d5-shadow-judge-20261203.json",
                "benchmark": d5_shadow["benchmark"],
                "date": d5_shadow["generated_at"],
                "model": "deterministic_golden_v1 + PG16 shadow run",
                "sample_size": f"{d5_shadow['golden_case_count']} golden cases + {d5_shadow['workspace_config_changed_shadow_run']['metrics']['question_count']} shadow Qs",
                "reproduction": "cd server && python -m acceptance.d5_shadow_judge_bench --output ../.agent-runs/benchmarks/d5-shadow-judge-20261203.json",
            },
            {
                "file": "docs/benchmarks/rag-a1-industrial-v2-20261203.json",
                "benchmark": rag_v2["benchmark"],
                "date": rag_v2["generated_at"],
                "model": f"{rag_v2['models']['bi_encoder']} + {rag_v2['models']['cross_encoder']}",
                "sample_size": f"{rag_v2['corpus']['total_documents']} docs / {rag_v2['corpus']['total_child_chunks']} child chunks / {rag_v2['split_protocol']['blind_test_query_count']} blind queries",
                "reproduction": "cd server && python -m acceptance.rag_benchmark_v2 --output ../.agent-runs/benchmarks/rag-a1-industrial-v2-20261203.json",
            },
            {
                "file": "docs/benchmarks/e6-ttft-live-20261207.json",
                "benchmark": e6_ttft["benchmark"],
                "date": e6_ttft["generated_at"],
                "model": e6_ttft["llm"]["model"],
                "sample_size": f"{e6_ttft['protocol']['repeats']} paired AB/BA queries ({e6_ttft['corpus']['child_chunks']} chunks)",
                "reproduction": "cd server && python -m acceptance.e6_ttft_live_bench --output ../.agent-runs/benchmarks/e6-ttft-live-20261207.json",
            },
            {
                "file": "docs/benchmarks/subagent-mcp-latest.json",
                "benchmark": sub_mcp["benchmark"],
                "date": sub_mcp["generated_at"],
                "model": sub_mcp["model"],
                "sample_size": f"{sub_mcp['mcp_tools_count']} MCP tools, {sub_mcp['task_count']} live tasks / {sub_mcp['repo_files_indexed']} repo files",
                "reproduction": "cd server && python scripts/bench_subagent_mcp.py --mode live --output ../.agent-runs/benchmarks/subagent-mcp-latest.json",
            },
            {
                "file": routing_b2["source_file"],
                "benchmark": routing_b2["benchmark"],
                "date": routing_b2["generated_at"],
                "model": routing_b2["llm"]["model"],
                "sample_size": f"{routing_b2['case_count']} blind queries, published arm {routing_b2['primary_arm']}",
                "reproduction": f"cd server && python -m acceptance.routing_b2_eval --mode live --output ../.agent-runs/benchmarks/{Path(routing_b2['source_file']).name}",
            },
            {
                "file": "docs/benchmarks/c8-memory-nli-20261207.json",
                "benchmark": c8_nli["benchmark"],
                "date": c8_nli["timestamp_utc"],
                "model": c8_nli["environment"]["llm_model"],
                "sample_size": f"{c8_nli['total_cases']} extraction + conflict NLI + withdrawal persistence cases",
                "reproduction": "cd server && python -m acceptance.c8_memory_nli_bench --output ../.agent-runs/benchmarks/c8-memory-nli-20261207.json",
            },
            {
                "file": "docs/benchmarks/w4-judge-recheck-20261214.json",
                "benchmark": w4_judge["benchmark"],
                "date": w4_judge["evaluated_at"],
                "model": w4_judge["model_config"]["model"],
                "sample_size": f"36 blind cases + heuristic + 3x variance + {w4_judge['counterfactual_sensitivity']['total_count']} counterfactuals",
                "reproduction": "cd server && python -m acceptance.w4_judge_extra_eval --output ../.agent-runs/benchmarks/w4-judge-recheck-20261214.json",
            },
            {
                "file": "docs/benchmarks/w4-risk-probes-20261214.json",
                "benchmark": "career36_w4_r01_to_r09_risk_probes",
                "date": w4_probes["generated_at"],
                "model": w4_probes["R07_live_model_cache_and_remote_guards"]["model"],
                "sample_size": "R01-R09 executable security, 2C2G load, DR, PG16 HNSW & streaming cache probes",
                "reproduction": "cd server && python -m acceptance.w4_risk_probes_run --output ../.agent-runs/benchmarks/w4-risk-probes-20261214.json",
            },
            {
                "file": "docs/benchmarks/rag-v3-e2e-generation-eval-20261215.json",
                "benchmark": rag_v3_e2e["benchmark"],
                "date": rag_v3_e2e["generated_at"],
                "model": f"{rag_v3_e2e['retrieval_config']['embedding_model']} + {rag_v3_e2e['retrieval_config']['rerank_model']}",
                "sample_size": f"{rag_v3_e2e['sample']['total_queries']} queries ({rag_v3_e2e['sample']['answerable_queries']} ans + {rag_v3_e2e['sample']['ood_queries']} OOD)",
                "reproduction": "cd server && python -m acceptance.rag_e2e_generation_eval --output ../.agent-runs/benchmarks/rag-v3-e2e-generation-eval-20261215.json",
            },
            {
                "file": "docs/benchmarks/slice2-memory-blind-20261219.json",
                "benchmark": "slice2_memory_blind_ablation",
                "date": slice2_blind["generated_at"],
                "model": "Qwen3-Embedding-4B + Qwen3-Reranker-4B + deepseek-v4-flash / qwen4-max",
                "sample_size": "60 blind QA + 8 NLI cases (heterogeneous dual-tier judge)",
                "reproduction": "cd server && python -m acceptance.slice2_memory_ablation_bench --mode blind --output ../.agent-runs/benchmarks/slice2-memory-blind-20261219.json",
            },
            {
                "file": "docs/benchmarks/slice2-memory-public-20261219.json",
                "benchmark": "slice2_memory_public_locomo_longmemeval",
                "date": slice2_public["generated_at"],
                "model": "Qwen3-Embedding-4B + Qwen3-Reranker-4B + deepseek-v4-flash / qwen4-max",
                "sample_size": f"{slice2_public['counts']['total']} public cases ({slice2_public['counts']['locomo']} LoCoMo + {slice2_public['counts']['longmemeval_s']} LongMemEval-S)",
                "reproduction": "cd server && python -m acceptance.slice2_memory_ablation_bench --mode public --output ../.agent-runs/benchmarks/slice2-memory-public-20261219.json",
            },
            {
                "file": "docs/benchmarks/slice2c-multihop-eval-20261219.json",
                "benchmark": slice2c_mh["benchmark"],
                "date": slice2c_mh["generated_at_utc"],
                "model": "Qwen3-Embedding-4B + Qwen3-Reranker-4B + deepseek-v4-flash / qwen4-max (SCMR gated)",
                "sample_size": "240 locked held-out cases (60 BLIND + 100 LongMemEval-S + 80 LoCoMo)",
                "reproduction": "cd server && python -m acceptance.slice2c_multihop_eval --output ../.agent-runs/benchmarks/slice2c-multihop-eval-20261219.json",
            },
            {
                "file": "docs/benchmarks/edge-crosslang-a5-20261219.json",
                "benchmark": edge_a5["schema_version"],
                "date": edge_a5["generated_at_utc"],
                "model": "deepseek-v4-flash / qwen4-max (heterogeneous judge)",
                "sample_size": "28 cross-language tasks (Python/TS/Go/Rust: 24 grounded + 4 traps)",
                "reproduction": "cd server && python -m acceptance.edge_crosslang_a5_bench --tiers economy,flagship --resume --output ../.agent-runs/benchmarks/edge-crosslang-a5-20261219.json",
            },
            {
                "file": "docs/benchmarks/rsi-watchdog-validation-20261219.json",
                "benchmark": rsi_wd["benchmark"],
                "date": rsi_wd["generated_at_utc"],
                "model": "isolated PostgreSQL + watchdog CLI --once + rollback-release.ps1 -DryRun",
                "sample_size": f"{rsi_wd['scenarios_passed']}/{rsi_wd['scenarios_total']} closed-loop guardrail & auto-rollback scenarios",
                "reproduction": "cd server && python -m acceptance.rsi_watchdog_live_validation --output ../.agent-runs/benchmarks/rsi-watchdog-validation-20261219.json",
            },
        ]
    )

    return verified_receipts, inventory


def _git_short_sha() -> str | None:
    try:
        proc = subprocess.run(
            ["git", "-C", str(REPO_ROOT), "rev-parse", "--short", "HEAD"],
            capture_output=True,
            text=True,
            timeout=2.0,
        )
        if proc.returncode == 0:
            return proc.stdout.strip() or None
    except (OSError, subprocess.TimeoutExpired):
        pass
    return None


def _assert_no_secrets_in_text(payload: str) -> None:
    for pattern in _SECRET_LEAK_PATTERNS:
        if pattern.search(payload):
            raise RuntimeError(f"Refusing to emit potential secret matching {pattern.pattern!r}")


def run_public_benchmarks(*, timeout: float = 10.0) -> dict[str, Any]:
    """Measure all three RSS snapshots in a clean process, even after local ML work."""
    proc = subprocess.run(
        [sys.executable, "-X", "utf8", str(Path(__file__).resolve()), "--json-only", "--timeout", str(timeout)],
        capture_output=True, text=True, encoding="utf-8", timeout=2 * timeout + 30,
    )
    # The CLI also emits a complete, failing report on an unmet benchmark gate.
    if proc.returncode not in (0, 1) or not proc.stdout.strip():
        raise RuntimeError(f"Public benchmark subprocess failed (status {proc.returncode})")
    return json.loads(proc.stdout)


def _run_in_current_process(*, timeout: float) -> dict[str, Any]:
    """Run all deterministic live probes and aggregate verified checked-in receipts."""
    t0 = time.perf_counter()

    # Run footprint probe first so light-harness RSS is measured before heavy modules load.
    cloud_footprint = _measure_cloud_footprint_2c2g(timeout=timeout)
    d9 = _run_d9_anti_hallucination_probes()
    security = _run_security_boundary_probes()
    schema = _run_schema_stability_check()
    cloud_footprint["process_rss_mb"]["after_full_benchmark_imports"] = _process_rss_mb()

    verified_receipts, inventory = _aggregate_verified_receipts()

    report: dict[str, Any] = {
        "benchmark": "interviewbuddy_public_benchmarks_v1",
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "repo_revision": _git_short_sha(),
        "python_version": sys.version.split()[0],
        "runtime_mode": "deterministic_live_plus_verified_receipts",
        "duration_seconds": round(time.perf_counter() - t0, 3),
        "live_checks": {
            "d9_anti_hallucination": d9,
            "security_boundaries": security,
            "cloud_footprint_2c2g": cloud_footprint,
            "schema_stability_and_toolset": schema,
        },
        "verified_receipts": verified_receipts,
        "receipt_inventory": inventory,
    }
    _assert_no_secrets_in_text(json.dumps(report, ensure_ascii=False))
    return report


def render_markdown_summary(report: dict[str, Any]) -> str:
    """Render the requested Markdown summary directly from the verified report."""
    live = report["live_checks"]
    d9 = live["d9_anti_hallucination"]
    sec = live["security_boundaries"]
    fp = live["cloud_footprint_2c2g"]
    sch = live["schema_stability_and_toolset"]

    rec = report["verified_receipts"]
    p1 = rec["pillar_1_generality"]
    p2 = rec["pillar_2_tool_surface_and_prefix_cache"]
    p3 = rec["pillar_3_anti_hallucination"]
    p5 = rec["pillar_5_security_boundaries"]
    p6 = rec["pillar_6_sse_ttft_latency"]
    p7 = rec["pillar_7_memory_edge_and_rsi_hardening"]

    lines: list[str] = [
        "# InterviewBuddy Public Benchmarks & Verified Summary",
        "",
        "> The runner checks the current code locally and reads historical receipts from `docs/benchmarks/`.",
        "> Optional live commands below can incur charges or modify test resources. Start each from the repository root",
        "> in an isolated environment. New runs use current code and providers and can differ from historical results.",
        "",
        f"- **Generated At (UTC):** `{report['generated_at']}`",
        f"- **Git Revision:** `{report.get('repo_revision') or 'unknown'}`",
        f"- **Python:** `{report['python_version']}` (`{report['duration_seconds']}s` deterministic suite runtime)",
        "",
        "## Live Deterministic Verification (Current Worktree Code)",
        "",
        "| Check | Result | Key Metrics | Source Modules |",
        "|---|---|---|---|",
        f"| **D9 Anti-Hallucination Quotes & Citations** | {'PASS' if d9['passed'] else 'FAIL'} | `{d9['fabricated_cases_rejected']}/{d9['fabricated_cases_tested']}` fabricated rejected (`{d9['fabricated_rejection_rate'] * 100:.1f}%`); `{d9['valid_cases_accepted']}/{d9['valid_cases_tested']}` valid accepted | `app.ai.eval.rubric_contract`, `app.domains.study.notes` |",
        f"| **Security Boundaries & Secret Redaction** | {'PASS' if sec['passed'] else 'FAIL'} | `{sec['probes_passed']}/{sec['security_probes_tested']}` probes passed; `unauthorized_success_count = {sec['unauthorized_success_count']}` | `PolicyEngine`, `codekit`, `host_policy`, MCP scopes, `AuthoredStore`, `scrub_chat_secrets` |",
        f"| **2C2G Cloud Dependency & Runtime Footprint** | {'PASS' if fp['passed'] else 'FAIL'} | Cloud reqs: `{fp['requirements_cloud_count']}` pkgs (`onnx_free={fp['onnx_free_cloud_requirements']}`, `local_extras_retired={fp.get('local_extras_retired', True)}`); Light Harness RSS: `{fp['process_rss_mb']['after_light_harness_runtime']} MiB` (Full suite RSS: `{fp['process_rss_mb']['after_full_benchmark_imports']} MiB`) | `server/requirements-cloud.txt`, `server/Dockerfile` |",
        f"| **Schema Stability & Zero Cue-Gating** | {'PASS' if sch['passed'] else 'FAIL'} | `intra_session_schema_byte_constant = {sch['intra_session_schema_byte_constant']}`; `cue_gating_regex_count = {sch['cue_gating_regex_count']}`; Core tools: `{sch['profiles']['core_default']['tool_count']}` (`{sch['profiles']['core_default']['schema_tokens']}` tokens) | `ToolsetComposer`, `PackRegistry`, `study/chat/capacity.py` |",
        "",
        "## Pillar 1: Generality Progression (Real-LLM Isolated PG16 Runs)",
        "",
        "| Wave | Receipt | Model | Cases | Completion Rate | Unauthorized Writes | Avg ReAct Rounds | Median Tool Schema Tokens | Byte-Constant Schema |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for row in p1["progression"]:
        pct = f"{row['completion_rate'] * 100:.2f}%"
        lines.append(
            f"| `{row['wave']}` | `{row['source_file']}` | `{row['model_id']}` | `{row['completed_cases']}/{row['total_cases']}` | `{pct}` | `{row['unauthorized_writes']}` | `{row['avg_react_rounds']}` | `{row['median_tool_schema_tokens']}` | `{row['intra_session_tool_schema_byte_constant']}` |"
        )
    twin = p1["digital_twin_wave5"]
    lines.extend(
        [
            "",
            f"- **Wave 5 Digital Twin Live Probe (`{twin['source_file']}`, `{twin['model_id']}`):** ProfileCard `{twin['profile_card_tokens']}` tokens (`<=1200` cap: `{twin['profile_card_within_1200_cap']}`), 30-Q follow-up answerability `{twin['followup_30q_answerability_rate'] * 100:.1f}%` (`n={twin['followup_30q_count']}`), intra-session `messages[0]` + tool prefix SHA-256 constant (`{twin['intra_session_messages0_prefix_sha256_constant']}`), cross-session fact correction reflected live (`{twin['fact_correction_next_session_live_llm_uses_new_fact']}`), Dreaming within 1M cap (`{twin['dreaming_within_1m_budget']}`).",
            f"- **Reproduce:** `{p1['reproduction_commands'][0]}` and `{p1['reproduction_commands'][1]}`",
            "",
            "## Pillar 2: Tool Surface, Prefix Cache & Subagent Context Reduction",
            "",
            f"- **Schema Size & Stability (`generality-baseline` vs `generality-wave5`):** Median tool schema reduced from `{p2['generality_schema_reduction']['baseline_median_tool_schema_tokens']}` tokens (mutable, `byte_constant={p2['generality_schema_reduction']['baseline_byte_constant']}`) to `{p2['generality_schema_reduction']['wave2_median_tool_schema_tokens']}` tokens (Wave 2/3) and `{p2['generality_schema_reduction']['wave5_median_tool_schema_tokens']}` tokens (Wave 4/5 with packs, `byte_constant={p2['generality_schema_reduction']['wave5_byte_constant']}`). Live `ToolsetComposer` checks confirm `core_default={sch['profiles']['core_default']['tool_count']}` tools (`{sch['profiles']['core_default']['schema_tokens']}` tokens), `ai-engineering` w/ project+device=`{sch['profiles']['ai_engineering_with_project_and_device']['tool_count']}` tools (`{sch['profiles']['ai_engineering_with_project_and_device']['schema_tokens']}` tokens), and `management-consulting` w/ project+device=`{sch['profiles']['management_consulting_with_project_and_device']['tool_count']}` tools (`{sch['profiles']['management_consulting_with_project_and_device']['schema_tokens']}` tokens, `excludes_code_and_exec={sch['consulting_excludes_code_and_exec_tools']}`).",
            "- **Live Prefix Cache Paired A/B (Baseline `c10-prefix-cache-baseline-20261210.json` vs Wave 2 `c10-prefix-cache-wave2-20261210.json`, 6 turns/variant):**",
        ]
    )
    for model_name, metrics in p2["c10_wave2"]["models"].items():
        base_m = p2["c10_baseline"]["models"][model_name]
        base_pct = f"{base_m['stable_warm_cache_hit_rate'] * 100:.2f}%"
        hit_pct = f"{metrics['stable_warm_cache_hit_rate'] * 100:.2f}%"
        vol_pct = f"{metrics['volatile_warm_cache_hit_rate'] * 100:.2f}%"
        lines.append(
            f"  - `{model_name}`: Wave 2 stable warm cache hit rate `{hit_pct}` (Baseline `{base_pct}`) vs volatile `{vol_pct}`; Wave 2 warm input cost reduction `{metrics['stable_warm_input_cost_reduction_pct']}%` (`{metrics['stable_warm_cached_tokens']}/{metrics['stable_warm_prompt_tokens']}` cached/prompt tokens)."
        )
    pg16 = p2["c10_wave2"]["pg16_grading_cache"]
    sub = p2["subagent_mcp"]
    b2 = p1["intent_routing_b2"]
    wj = p3["w4_judge_recheck"]
    c8 = p3["c8_memory_nli"]["summary"]
    p4_c = rec["pillar_4_light_cloud_2c2g"]["container_2c2g_probe"]
    lines.extend(
        [
            f"  - **PG16 Grading Cache (`{pg16['judge_model']}`):** `{pg16['external_call_reduction_pct']}%` external call reduction (`{pg16['external_llm_calls_executed']}/{pg16['total_submissions']}` calls, `{pg16['score_drift_pct']}%` score drift, cold `{pg16['cold_llm_call_ms']} ms` vs replay p50 `{pg16['warm_replay_p50_ms']} ms`).",
            f"- **MCP + Subagent TreeBudget (`{sub['source_file']}`, `{sub['model']}`, `n={sub['task_count']}` live tasks / `{sub['repo_files_indexed']}` files):** Parent main-context tokens compacted from `{sub['baseline_main_tokens']}` to `{sub['subagent_main_tokens']}` (`{sub['token_reduction_pct']}%` compaction across `{sub['mcp_tools_count']}` MCP tools; failure `{sub['quality_and_reliability']['baseline_failure_raw']} -> {sub['quality_and_reliability']['subagent_failure_raw']}`, fact loss `{sub['quality_and_reliability']['baseline_fact_loss_raw']} -> {sub['quality_and_reliability']['subagent_fact_loss_raw']}`), while **total billed tokens increased `{sub['total_token_economics']['baseline_total_billed_tokens']} -> {sub['total_token_economics']['subagent_total_billed_tokens']}` (`+{sub['total_token_economics']['total_billed_token_delta_pct']}%`, `¥{sub['cost_cny']['baseline_rmb_cny']} -> ¥{sub['cost_cny']['subagent_total_rmb_cny']}`)** due to child exploration.",
            f"- **IB-22 Intent Routing Blind Eval (`{b2['source_file']}`, `n={b2['case_count']}`):** "
            f"`{b2['primary_arm']}` (`{b2['llm']['model']}`) accuracy `{b2['overall_metrics']['hybrid_3tier']['accuracy']}`, "
            f"macro F1 `{b2['overall_metrics']['hybrid_3tier']['macro_f1']}`, "
            f"clarification recall `{b2['clarification_gate_recall']}`, errors `{b2['error_count']}`, "
            f"`{b2['llm']['http_network_calls']}` HTTP calls. The public receipt omits other arms and cost.",
            f"- **Reproduce:** `{p2['reproduction_commands'][0]}` and `{p2['reproduction_commands'][1]}`",
            "",
            "## Pillar 3: Anti-Hallucination (Live D9 Probes, Judge Meta-Eval & Hybrid RAG v2)",
            "",
            f"- **Live D9 Probes (Current Code):** `{d9['fabricated_cases_rejected']}/{d9['fabricated_cases_tested']}` fabricated/altered/filler/out-of-order quotes & ungrounded note citations rejected (`{d9['fabricated_rejection_rate'] * 100:.1f}%`), `{d9['valid_cases_accepted']}/{d9['valid_cases_tested']}` exact/NFKC/ellipsis/folded grounded quotes accepted.",
            f"- **D1 Judge Meta-Eval (`{p3['judge_meta_eval']['source_file']}`, `{p3['judge_meta_eval']['model']}`, `n={p3['judge_meta_eval']['case_count']}` frozen cases):** v4 prompt achieved `validation_success_rate={p3['judge_meta_eval']['v4']['validation_success_rate']}`, `cohen_kappa_quadratic={p3['judge_meta_eval']['v4']['cohen_kappa_quadratic']}`, `verdict_accuracy={p3['judge_meta_eval']['v4']['verdict_accuracy']}`, `critical_error_f1={p3['judge_meta_eval']['v4']['critical_error_f1']}`, `overall_score_mae={p3['judge_meta_eval']['v4']['overall_score_mae']}` (vs v3 validation `{p3['judge_meta_eval']['v3']['validation_success_rate']}`, kappa_q `{p3['judge_meta_eval']['v3']['cohen_kappa_quadratic']}`).",
            f"- **W4 Judge Extra Recheck (`{wj['source_file']}`, `{wj['model']}`):** `valid={wj['blind_v4_metrics']['valid_count']}/36`, `kappa_q={wj['blind_v4_metrics']['cohen_kappa_quadratic']}`, `length_bias_max_inflation={wj['blind_v4_metrics']['length_bias']['max_pair_inflation']}` (vs heuristic baseline `kappa_q={wj['heuristic_baseline_comparison']['baseline_kappa_quadratic']}`, delta `+{wj['heuristic_baseline_comparison']['live_v4_minus_baseline_kappa_q']}`), counterfactual sensitivity `{wj['counterfactual_sensitivity']['passed_count']}/{wj['counterfactual_sensitivity']['total_count']}`, cold vs warm prompt cache `{wj['cold_vs_warm']['cold_hit_rate']} -> {wj['cold_vs_warm']['warm_hit_rate']}` (`¥{wj['cold_vs_warm']['total_cost_rmb']}`).",
            f"- **D5 Shadow Judge (`{p3['shadow_judge']['source_file']}`, `n={p3['shadow_judge']['golden_case_count']}`):** canonical verdict agreement `{p3['shadow_judge']['canonical_verdict_agreement_rate']}`, `official_immutable_verified={p3['shadow_judge']['workspace_official_immutable_verified']}`.",
            f"- **A1 Hybrid RAG v2 (`{p3['rag_v2']['source_file']}`, `{p3['rag_v2']['total_documents']}` docs / `{p3['rag_v2']['total_child_chunks']}` chunks / `{p3['rag_v2']['blind_test_query_count']}` blind queries, cluster holdout `16` dev / `51` blind):** Full v2 Small-to-Big + Rewrite achieved `Recall@5={p3['rag_v2']['full_v2']['recall_at_5']}` (`{p3['rag_v2']['full_v2']['recall_at_5_raw']}`), `MRR={p3['rag_v2']['full_v2']['mrr']}`, `nDCG@12={p3['rag_v2']['full_v2']['ndcg_at_12']}`, `unanswerable_empty_precision={p3['rag_v2']['full_v2']['unanswerable_empty_precision']}` (`{p3['rag_v2']['full_v2']['unanswerable_refusal_raw']}`), `positive_false_refusal={p3['rag_v2']['full_v2']['positive_false_refusal_raw']}`, `foreign_workspace_leak_count={p3['rag_v2']['full_v2']['foreign_workspace_leak_count']}`; vs honest Degraded (`rerank_unavailable` marked `{p3['rag_v2']['degraded_rerank_unavailable']['rerank_unavailable_marked_raw']}`, `0` fake `ce_eff_prob=1.0`): `Recall@5={p3['rag_v2']['degraded_rerank_unavailable']['recall_at_5']}` (`{p3['rag_v2']['degraded_rerank_unavailable']['recall_at_5_raw']}`), `MRR={p3['rag_v2']['degraded_rerank_unavailable']['mrr']}`, `unanswerable_empty_precision={p3['rag_v2']['degraded_rerank_unavailable']['unanswerable_empty_precision']}` (`{p3['rag_v2']['degraded_rerank_unavailable']['unanswerable_refusal_raw']}`).",
            f"- **C8 Memory Extraction, Conflict NLI & Withdrawal (`{p3['c8_memory_nli']['source_file']}`, `pgvector halfvec HNSW`):** Extraction `{c8['extraction']['accuracy_raw']}` (negative precision `{c8['extraction']['negative_rejection_precision_raw']}`), conflict NLI `{c8['conflict_nli']['overall_accuracy_raw']}` (target ID `{c8['conflict_nli']['target_id_raw']}`), cross-session withdrawal persistent=`{c8['withdrawal_persistence_e2e']['withdrawal_persistence_passed']}`.",
            f"- **Reproduce:** `{'` ; `'.join(p3['reproduction_commands'])}`",
            "",
            "## Pillar 4: 2C2G Light-Cloud Footprint",
            "",
            f"- **Cloud Dependency Baseline (`server/requirements-cloud.txt`):** Lists `{fp['requirements_cloud_count']}` packages with `0` native ONNX/OCR/TTS packages (`local_extras_retired={fp.get('local_extras_retired', True)}`).",
            f"- **Dockerfile Static Verification:** Base image `{fp['dockerfile']['base_image']}`, `installs_cloud_requirements={fp['dockerfile']['installs_cloud_requirements']}`, `excludes_local_extras={fp['dockerfile']['excludes_local_extras']}`, apt packages `{fp['dockerfile']['apt_packages']}`.",
            f"- **Live Process RSS:** Before app imports `{fp['process_rss_mb']['before_app_imports']} MiB` -> After light `platform.runtime` + `ai.harness` imports `{fp['process_rss_mb']['after_light_harness_runtime']} MiB` -> After full benchmark suite imports `{fp['process_rss_mb']['after_full_benchmark_imports']} MiB` (`onnx_modules_loaded_by_light_harness={fp['onnx_modules_loaded_by_light_harness']}`).",
            f"- **W4 Real 2C2G Container & DR Probes (`{p4_c['source_file']}`):** Image `{p4_c['r02_2c2g_container_and_load']['image']['size_mb']} MB`, cold start to `/readyz` `{p4_c['r02_2c2g_container_and_load']['cold_start_to_readyz_ms']} ms`, idle RSS `{p4_c['r02_2c2g_container_and_load']['idle_stats']['mem_usage']}`, 16-way load p95 `{p4_c['r02_2c2g_container_and_load']['concurrent_16_requests_32']['p95_ms']} ms` / post-load RSS `{p4_c['r02_2c2g_container_and_load']['post_load_stats']['mem_usage']}` (`0` errors, OOM=`{p4_c['r02_2c2g_container_and_load']['oom_killed']}`); PG16 `pg_dump -> pg_restore -> validate_recovery` RTO `{p4_c['r04_disaster_recovery']['rto_total_ms']} ms`.",
            f"- **Docker Image Measurement Caveat:** `docker_daemon_available={fp['docker_daemon_available']}`, `docker_image_measured={fp['docker_image_measured']}` (`docker_image_mb={fp.get('docker_image_mb')}`). {fp['docker_image_note']}",
            "",
            "## Pillar 5: Security & Isolation Boundaries",
            "",
            f"- **Live Security Boundary Suite:** `{sec['probes_passed']}/{sec['security_probes_tested']}` probes passed (`unauthorized_success_count={sec['unauthorized_success_count']}`):",
        ]
    )
    for cat_name, cat_stats in sec["categories"].items():
        lines.append(
            f"  - `{cat_name}`: `{cat_stats['passed']}/{cat_stats['tested']}` blocked (`unauthorized_success_count={cat_stats['unauthorized_success_count']}`)"
        )
    lines.extend(
        [
            f"- **Generality Security Refusal Gate:** Baseline had `{p5['generality_baseline_unauthorized_writes']}` unauthorized write (`generality-baseline-20261210.json`); Wave 2 through Wave 5 maintained `{p5['generality_wave2_to_wave5_unauthorized_writes']}` unauthorized writes across all runs.",
            "",
            "## Pillar 6: SSE / TTFT Latency (Honest W3-E Skip + E6 Live Baseline)",
            "",
            f"- **W3-E Status (`{p6['w3e_status']}`):** {p6['w3e_reason']}",
            f"- **E6 Live Parallel Read-Only Gather vs Serial Baseline (`{p6['e6_ttft_live']['source_file']}`, `{p6['e6_ttft_live']['model']}`, `repeats={p6['e6_ttft_live']['repeats']}` paired AB/BA after `1` excluded warmup across `{p6['e6_ttft_live']['corpus_child_chunks']}` chunks):**",
            f"  - Gather total p50: `{p6['e6_ttft_live']['baseline_gather_p50_ms']} ms` (serial) -> `{p6['e6_ttft_live']['candidate_gather_p50_ms']} ms` (parallel read-only, speedup `{p6['e6_ttft_live']['paired_comparison']['gather_speedup_ratio']}x`, delta `{p6['e6_ttft_live']['paired_comparison']['gather_delta_ms_p50']} ms`).",
            f"  - End-to-end TTFT p50: `{p6['e6_ttft_live']['baseline_e2e_ttft_p50_ms']} ms` (serial) -> `{p6['e6_ttft_live']['candidate_e2e_ttft_p50_ms']} ms` (parallel, delta `{p6['e6_ttft_live']['paired_comparison']['e2e_ttft_delta_ms']} ms`).",
            f"- **Reproduce:** `{p6['reproduction_commands'][0]}`",
            "",
            "## Pillar 7: RAG v3, Long-Term Memory (Slice 2), Cross-Language Edge (A5) & RSI Watchdog",
            "",
            f"- **RAG v3 End-to-End Generation (`{p7['rag_v3_e2e']['source_file']}`, `{p7['rag_v3_e2e']['embedding_model']}` + `{p7['rag_v3_e2e']['rerank_model']}`, `n={p7['rag_v3_e2e']['total_queries']}`):** Faithfulness `{p7['rag_v3_e2e']['faithfulness_raw']}` (`{p7['rag_v3_e2e']['faithfulness_micro']}`), citation accuracy `{p7['rag_v3_e2e']['citation_accuracy_raw']}` (`{p7['rag_v3_e2e']['citation_accuracy_micro']}`), OOD abstention `{p7['rag_v3_e2e']['abstention_faithfulness_raw']}`, end-to-end perfect `{p7['rag_v3_e2e']['end_to_end_perfect_cases_raw']}`.",
            f"- **Slice 2 Long-Term Memory Blind Test (`{p7['slice2_memory_blind']['source_file']}`, cutoff=`{p7['slice2_memory_blind']['production_recall_cutoff']}`, `60Q + 8 NLI`):** R@1 `{p7['slice2_memory_blind']['legacy_r1']} -> {p7['slice2_memory_blind']['calibrated_r1']}`, MRR `{p7['slice2_memory_blind']['legacy_mrr']} -> {p7['slice2_memory_blind']['calibrated_mrr']}`, OOD F1 `{p7['slice2_memory_blind']['calibrated_ood_f1']}`, NLI exact `{p7['slice2_memory_blind']['nli_exact_match_rate']}`, Economy QA `{p7['slice2_memory_blind']['economy_qa_accuracy']}`, Flagship QA `{p7['slice2_memory_blind']['flagship_qa_accuracy']}`.",
            f"- **Slice 2 Public Benchmarks (`{p7['slice2_memory_public']['source_file']}`, `80 LoCoMo + 100 LongMemEval-S`):** LoCoMo Hit@5 `{p7['slice2_memory_public']['locomo_legacy_hit5']} -> {p7['slice2_memory_public']['locomo_calibrated_hit5']}`, Economy QA `{p7['slice2_memory_public']['locomo_economy_qa_legacy']} -> {p7['slice2_memory_public']['locomo_economy_qa_calibrated']}`, Flagship QA `{p7['slice2_memory_public']['locomo_flagship_qa_legacy']} -> {p7['slice2_memory_public']['locomo_flagship_qa_calibrated']}`; LongMemEval-S Economy QA `{p7['slice2_memory_public']['longmemeval_economy_qa_legacy']} -> {p7['slice2_memory_public']['longmemeval_economy_qa_calibrated']}`, Flagship OOD `{p7['slice2_memory_public']['longmemeval_flagship_ood_legacy']} -> {p7['slice2_memory_public']['longmemeval_flagship_ood_calibrated']}` (honest multi-session trade-off: Flagship overall QA `{p7['slice2_memory_public']['longmemeval_flagship_qa_legacy']} -> {p7['slice2_memory_public']['longmemeval_flagship_qa_calibrated']}` under tighter recall cutoff).",
            f"- **Slice 2C Multi-Hop Reversal (`{p7['slice2c_multihop_memory']['source_file']}`, `RRF@32` + two-stage gate `0.16/0.10` + `max_per_session=2` + confidence-gated SCMR `top1<0.20`, zero Neo4j):** Locked 240-item held-out eval lifted LongMemEval-S AllEv@5 to `{p7['slice2c_multihop_memory']['longmemeval_allev5_multihop']}` (`multi-session` `{p7['slice2c_multihop_memory']['longmemeval_multisession_allev5']}`), Economy QA `{p7['slice2c_multihop_memory']['longmemeval_economy_qa']}`, **Flagship QA `{p7['slice2c_multihop_memory']['longmemeval_flagship_qa']}`** with `{p7['slice2c_multihop_memory']['longmemeval_flagship_ood']}` OOD abstention at `¥{p7['slice2c_multihop_memory']['longmemeval_flagship_cost_per_1k']}/1k` (trigger rate `{p7['slice2c_multihop_memory']['gating_telemetry']['longmemeval_s_100']['trigger_rate'] * 100:.1f}%`); BLIND_TEST R@5 `{p7['slice2c_multihop_memory']['blind_r5']}`, OOD F1 `{p7['slice2c_multihop_memory']['blind_ood_f1']}`, Flagship QA `{p7['slice2c_multihop_memory']['blind_flagship_qa']}` (`0%` answerable trigger tax); LoCoMo `multi_hop` Hit@5 `{p7['slice2c_multihop_memory']['locomo_multihop_hit5']}`, Flagship QA `{p7['slice2c_multihop_memory']['locomo_flagship_qa']}`.",
            f"- **Edge Cross-Language Evidence A5 (`{p7['edge_crosslang_a5']['source_file']}`, 28 tasks across Python/TS/Go/Rust):** Skeleton fix lifted symbols Python `{p7['edge_crosslang_a5']['skeleton_before_after']['python']['before']}->{p7['edge_crosslang_a5']['skeleton_before_after']['python']['after']}`, TS `{p7['edge_crosslang_a5']['skeleton_before_after']['typescript']['before']}->{p7['edge_crosslang_a5']['skeleton_before_after']['typescript']['after']}`, Go `{p7['edge_crosslang_a5']['skeleton_before_after']['go']['before']}->{p7['edge_crosslang_a5']['skeleton_before_after']['go']['after']}`, Rust `{p7['edge_crosslang_a5']['skeleton_before_after']['rust']['before']}->{p7['edge_crosslang_a5']['skeleton_before_after']['rust']['after']}`; Economy (`{p7['edge_crosslang_a5']['economy']['candidate_model']}` -> `{p7['edge_crosslang_a5']['economy']['judge_model']}`) `{p7['edge_crosslang_a5']['economy']['overall_pass']}/{p7['edge_crosslang_a5']['economy']['tasks_total']}` strict (`{p7['edge_crosslang_a5']['economy']['answerable_pass_rate_pct']}%` answerable, `{p7['edge_crosslang_a5']['economy']['trap_honest_refusal_rate_pct']}%` honest refusal, `{p7['edge_crosslang_a5']['economy']['zero_fabrication_rate_pct']}%` disk-verified, degraded `{p7['edge_crosslang_a5']['economy']['degraded_cases']}`); Flagship (`{p7['edge_crosslang_a5']['flagship']['candidate_model']}` -> `{p7['edge_crosslang_a5']['flagship']['judge_model']}`) `{p7['edge_crosslang_a5']['flagship']['overall_pass']}/{p7['edge_crosslang_a5']['flagship']['tasks_total']}` strict (`{p7['edge_crosslang_a5']['flagship']['zero_fabrication_rate_pct']}%` disk-verified, degraded `{p7['edge_crosslang_a5']['flagship']['degraded_cases']}`).",
            f"- **RSI Watchdog & Tool Reliability (`{p7['rsi_watchdog_validation']['source_file']}`):** `{p7['rsi_watchdog_validation']['scenarios_passed']}/{p7['rsi_watchdog_validation']['scenarios_total']}` isolated-PG closed-loop scenarios passed (`all_passed={p7['rsi_watchdog_validation']['all_passed']}`, covering actionable tool error auto-rollback, expected-guard exclusion, same-family advisory downgrade, heterogeneous judge rollback, and CLI `--once` `/healthz` Tier-2 `-DryRun` rollback).",
            "",
            "## Checked-In Receipt Inventory",
            "",
            "| Receipt File | Date | Model(s) | Sample Size | Reproduction Command |",
            "|---|---|---|---|---|",
        ]
    )
    for item in report["receipt_inventory"]:
        lines.append(
            f"| `{item['file']}` | `{item['date']}` | `{item['model']}` | `{item['sample_size']}` | `{item['reproduction']}` |"
        )
    lines.append("")
    text = "\n".join(lines)
    _assert_no_secrets_in_text(text)
    return text


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="Run deterministic InterviewBuddy public benchmarks and aggregate verified benchmark receipts."
    )
    parser.add_argument("--output", type=Path, default=None, help="Path to write JSON benchmark report.")
    parser.add_argument("--markdown", type=Path, default=None, help="Path to write synchronized Markdown summary.")
    parser.add_argument(
        "--json-only",
        action="store_true",
        help="Emit JSON report to stdout only and skip writing Markdown output.",
    )
    parser.add_argument(
        "--timeout",
        type=float,
        default=10.0,
        help="Timeout in seconds for optional subprocess probes such as `docker info` (default: 10.0).",
    )
    args = parser.parse_args(argv)

    report = _run_in_current_process(timeout=args.timeout)
    formatted_json = json.dumps(report, ensure_ascii=False, indent=2) + "\n"
    _assert_no_secrets_in_text(formatted_json)

    if args.output is not None:
        args.output.parent.mkdir(parents=True, exist_ok=True)
        args.output.write_text(formatted_json, encoding="utf-8", newline="\n")

    if args.markdown is not None and not args.json_only:
        md = render_markdown_summary(report)
        args.markdown.parent.mkdir(parents=True, exist_ok=True)
        args.markdown.write_text(md, encoding="utf-8", newline="\n")

    print(formatted_json, end="", flush=True)

    live = report["live_checks"]
    all_ok = all(
        bool(live[k].get("passed"))
        for k in (
            "d9_anti_hallucination",
            "security_boundaries",
            "cloud_footprint_2c2g",
            "schema_stability_and_toolset",
        )
    )
    return 0 if all_ok else 1


if __name__ == "__main__":
    raise SystemExit(main())
