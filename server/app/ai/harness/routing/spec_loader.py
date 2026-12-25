"""前后端共享意图路由契约（`intent_routing_v1.json`）加载器与第一层正则规则匹配（B2/B10）。"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass
from functools import lru_cache
import json
from pathlib import Path
import re
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field

SHARED_SPEC_PATH = Path(__file__).resolve().with_name("intent_routing_v1.json")
INTENT_ROUTER_VERSION = "interviewbuddy-intent-router-v2.0"
CLARIFICATION_CONFIDENCE_FLOOR = 0.55

RouteMode = Literal[
    "deterministic",
    "live_llm",
    "live_llm_cache",
    "http_prototype_match",
    "http_prototype_fallback",
    "deterministic_fallback",
    "clarification",
]
RouteTier = Literal[
    "deterministic_rule",
    "flash_llm",
    "flash_llm_cache",
    "http_prototype_match",
    "http_prototype_fallback",
    "rule_default_fallback",
    "clarification_gate",
]

AllowedRole = Literal["interviewer", "exam", "coach", "analyst", "resume", "collect"]
AllowedAction = Literal[
    "explain",
    "why",
    "mechanism",
    "diagram",
    "demo",
    "project",
    "improve",
    "interview",
    "critique",
    "jd",
    "simplify",
]
AllowedPanelIntent = Literal[
    "exam",
    "plan",
    "practice",
    "quiz",
    "benchmark",
    "jd",
    "import",
    "questions",
    "flashcard",
    "history",
]

FLASH_INTENT_ROUTER_SYSTEM = """You are InterviewBuddy's fast cross-industry intent router for career & interview preparation (Algorithms/ML, Backend, Frontend, Product Management, Finance/Risk, Operations/Legal, etc.).
Classify the user's message into ONE primary agent `role`, backend `action`, optional `panel_intent`, and calibrated `confidence` in [0.0, 1.0].

Role / Action / Panel Intent Matrix:
- `exam`, action=`explain`, panel_intent=`exam`: formal timed closed-book diagnostic test / full mock exam paper to score readiness.
- `interviewer`, action=`interview`, panel_intent=`null`: interactive live mock interview, pressure grilling, or multi-turn follow-up probing on a topic.
- `resume`, action=`jd`, panel_intent=`jd`: pasting, parsing, or matching against a job posting / role requirements / JD.
- `resume`, action=`project`, panel_intent=`null`: polishing, structuring, or articulating past project work, business impact, or engineering highlights for interviews (use action=`improve` only if explicitly asking to strengthen/upgrade the project itself).
- `analyst`, action=`explain`, panel_intent=`benchmark`: assessing skill gaps, competency shortfalls, or readiness gaps against a target role/level.
- `analyst`, action=`explain`, panel_intent=`history`: reviewing past assessment/exam score history, progression, or trends over time.
- `collect`, action=`explain`, panel_intent=`import`: archiving/saving newly asked real interview questions or raw interview notes into the personal library.
- `collect`, action=`explain`, panel_intent=`questions`: searching or browsing existing questions in the question bank.
- `coach`, action=`simplify`, panel_intent=`null`: user says an explanation/proof/concept is too dense/confusing and asks for an intuitive everyday analogy or beginner-friendly breakdown.
- `coach`, action=`critique`, panel_intent=`null`: user shares or mentions their draft/spoken answer and asks to poke holes, find logical flaws, or check missing rubric points.
- `coach`, action=`explain`, panel_intent=`plan`: planning a prioritized study roadmap, review sequence, or weekly prep schedule.
- `coach`, action=`explain`, panel_intent=`practice` | `quiz` | `flashcard`: targeted practice drills, quick short quiz, or flashcards.
- `coach`, action=`why` | `mechanism` | `diagram` | `demo` | `explain`, panel_intent=`null`: direct domain, technical, business, legal, or financial knowledge questions (including tradeoff questions like "which approach is safer: X or Y?").

Ambiguity Rule:
- Set `is_ambiguous=true` ONLY when:
  1. The utterance is pronoun-only / targetless with no concrete topic or workflow (e.g., "帮我处理下这个", "handle that one"), OR
  2. The user explicitly hesitates between TWO distinct InterviewBuddy workflows (e.g., running an exam vs importing notes vs mock interview).
- NEVER set `is_ambiguous=true` for a concrete domain/technical/business tradeoff question — classify those as `coach` (`explain` or `why`, `panel_intent=null`).

Output Format:
Return ONLY one valid JSON object matching this exact schema:
{"role": "...", "action": "...", "panel_intent": "..." or null, "confidence": 0.0-1.0, "is_ambiguous": false, "rationale": "brief <=15-word reason"}"""


class FlashIntentClassification(BaseModel):
    model_config = ConfigDict(extra="forbid")

    role: AllowedRole
    action: AllowedAction
    panel_intent: AllowedPanelIntent | None = None
    confidence: float = Field(ge=0.0, le=1.0)
    is_ambiguous: bool = False
    rationale: str = Field(default="Classified by lightweight Flash intent router.", max_length=200)


@dataclass(frozen=True)
class HybridRouteDecision:
    role: str
    action: str
    panel_intent: str | None
    tier_used: RouteTier
    confidence: float
    needs_clarification: bool
    clarification_options: tuple[str, ...]
    matched_rule_id: str | None
    rationale: str
    alternatives: tuple[dict[str, str], ...]
    route_mode: RouteMode = "deterministic"
    cache_hit: bool = False


@lru_cache(maxsize=1)
def load_shared_intent_spec() -> tuple[dict[str, Any], str]:
    raw = SHARED_SPEC_PATH.read_bytes().replace(b"\r\n", b"\n")
    sha = hashlib.sha256(raw).hexdigest()
    spec = json.loads(raw.decode("utf-8"))
    return spec, sha


@lru_cache(maxsize=1)
def _compiled_rules() -> dict[str, Any]:
    spec, _ = load_shared_intent_spec()
    return {
        "intent_rules": [
            (
                r["id"],
                r["panel_intent"],
                r["role"],
                r["backend_action"],
                re.compile(r["pattern"], re.I),
            )
            for r in spec["intent_rules"]
        ],
        "role_rules": [
            (r["id"], r["role"], r["backend_action"], re.compile(r["pattern"], re.I))
            for r in spec["role_rules"]
        ],
        "teaching_action_rules": [
            (r["action"], re.compile(r["pattern"], re.I))
            for r in spec["teaching_action_rules"]
        ],
    }


def teaching_action_shared(explicit_action: str, question: str) -> str:
    """Deterministic action resolver powered by shared `intent_routing_v1.json`."""
    if explicit_action != "explain":
        return explicit_action
    compiled = _compiled_rules()["teaching_action_rules"]
    for selected_action, pattern in compiled:
        if pattern.search(question or ""):
            return selected_action
    return explicit_action


def parse_prompt_shared(raw: str, selected_role: str | None = None) -> dict[str, Any]:
    """Python mirror of frontend `parsePrompt(raw, selected)` for 100% parity verification."""
    trimmed = (raw or "").strip()
    cmd_match = re.match(r"^/([a-z]+)(?:\s+|$)", trimmed, re.I)
    valid_roles = {"interviewer", "exam", "coach", "analyst", "resume", "collect"}
    manual = cmd_match.group(1).lower() if cmd_match and cmd_match.group(1).lower() in valid_roles else None
    content = (trimmed[len(cmd_match.group(0)) :] if (manual and cmd_match) else trimmed).strip()
    if not content and manual:
        return {"kind": "select", "role": manual, "intent": "exam" if manual == "exam" else None, "manual_role": manual}

    compiled = _compiled_rules()
    matched_intent = None
    matched_role_from_intent = None
    matched_rule_id = None
    for rule_id, p_intent, r_role, _b_action, pat in compiled["intent_rules"]:
        if pat.search(content):
            matched_intent = p_intent
            matched_role_from_intent = r_role
            matched_rule_id = rule_id
            break

    role_from_role_rule = None
    if not manual and not selected_role and not matched_role_from_intent:
        for r_id, r_role, _b_act, pat in compiled["role_rules"]:
            if pat.search(content):
                role_from_role_rule = r_role
                matched_rule_id = r_id
                break

    final_role = manual or selected_role or matched_role_from_intent or role_from_role_rule or "coach"
    action = teaching_action_shared("explain", content)
    return {
        "kind": "message",
        "content": content,
        "role": final_role,
        "intent": matched_intent,
        "action": action,
        "rule_id": matched_rule_id,
        "manual_role": manual,
    }

