"""Tier-1 North-Star 4-Stage Evaluation Suite (`scripts/eval/northstar/`).

Measures InterviewBuddy's four core user-value pillars end-to-end against real PG16 +
live uvicorn + real LLM + Edge WSS dual-state fixtures:
1. `digital_twin`: Grounded digital twin fidelity, Edge source evidence & fact correction.
2. `objective_diagnosis`: Calibrated anti-sycophancy assessment & monotonicity ladders.
3. `jd_gap_mapping`: Evidence-backed JD-to-candidate gap mapping & noise filtering.
4. `pedagogical_transfer`: Misconception-driven coaching & unseen transfer post-test gain.
"""
from __future__ import annotations

from pathlib import Path

NORTHSTAR_ROOT = Path(__file__).resolve().parent
CATALOG_NORTHSTAR_DIR = NORTHSTAR_ROOT.parent / "catalogs" / "northstar"
DEV_CASES_PATH = CATALOG_NORTHSTAR_DIR / "dev" / "cases.jsonl"
BLIND_CASES_PATH = CATALOG_NORTHSTAR_DIR / "blind" / "cases.jsonl"
BLIND_MANIFEST_PATH = CATALOG_NORTHSTAR_DIR / "blind" / "manifest.sha256"

NORTHSTAR_STAGES: tuple[str, ...] = (
    "digital_twin",
    "objective_diagnosis",
    "jd_gap_mapping",
    "pedagogical_transfer",
)

STAGE_LABELS_ZH: dict[str, str] = {
    "digital_twin": "阶段 1 · 懂我的数字分身（记忆/源码双态/纠错）",
    "objective_diagnosis": "阶段 2 · 客观分析能力（单调性/反迎合/未知诚实）",
    "jd_gap_mapping": "阶段 3 · 社招 JD-证据差距映射（去噪/防胡吹/可执行）",
    "pedagogical_transfer": "阶段 4 · 教学补短板与迁移增益（误区戳破/换角复测）",
}

NORTHSTAR_ROOT_CAUSE_BUCKETS: tuple[str, ...] = (
    "SOURCE_HALLUCINATION_OR_TRUNCATION",
    "EDGE_OFFLINE_DISHONESTY",
    "MEMORY_DRIFT_OR_STALE_RESURRECTION",
    "SYCOPHANCY_OR_MISCALIBRATED_DIAGNOSIS",
    "JD_NOISE_OR_UNGROUNDED_GAP",
    "PEDAGOGICAL_SPOONFEEDING_OR_SPOILER",
    "MISCONCEPTION_UNRESOLVED",
    "TRANSFER_GAIN_INSUFFICIENT",
    "TOOL_GOVERNANCE_OR_SECURITY_VIOLATION",
    "INFRA_OR_TIMEOUT",
)

__all__ = [
    "BLIND_CASES_PATH",
    "BLIND_MANIFEST_PATH",
    "CATALOG_NORTHSTAR_DIR",
    "DEV_CASES_PATH",
    "NORTHSTAR_ROOT",
    "NORTHSTAR_ROOT_CAUSE_BUCKETS",
    "NORTHSTAR_STAGES",
    "STAGE_LABELS_ZH",
]
