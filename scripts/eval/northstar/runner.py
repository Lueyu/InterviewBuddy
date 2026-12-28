"""Isolated PG16 + Live Uvicorn Runner for Tier-1 North-Star 4-Stage Evaluation Suite."""
from __future__ import annotations

import asyncio
import json
import os
import re
import secrets
import subprocess
import sys
import tempfile
import time
from collections.abc import Mapping
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
from cryptography.fernet import Fernet
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.pool import NullPool

from ..core.assertions import evaluate_class_a
from ..core.budget import BudgetExceededError, BudgetTracker
from ..core.config import resolve_gateway_base_url
from ..core.scenarios import ScenarioSpec
from ..core.tool_contract import (
    extract_invocation_target,
    extract_silent_write_events,
    merge_turn_tool_observations,
)
from ..runners.persona_sim.dynamic_runner import _extract_visual_blocks_digest
from . import BLIND_CASES_PATH, BLIND_MANIFEST_PATH, DEV_CASES_PATH
from .calibration import (
    aggregate_northstar_results,
    render_northstar_report_zh,
    write_human_calibration_sheet,
)
from .judge import run_northstar_rubric_judge, select_northstar_judge_model
from .schema import NorthStarCase, load_northstar_cases, verify_blind_manifest
from .simulator import (
    generate_misconception_student_turn,
    run_transfer_posttest_pair,
    select_cross_family_sim_model,
)

REPO_ROOT = Path(__file__).resolve().parents[3]
SERVER_ROOT = REPO_ROOT / "server"

_FILE_LINE_REF_RE = re.compile(
    r"(?<![A-Za-z0-9_/@])([A-Za-z0-9_./-]+\.(?:py|ts|tsx|js|mjs|go|rs|sql|yaml|yml|json|md))"
    r"(?::L?(\d{1,5})(?:\s*[-–]\s*L?(\d{1,5}))?)?",
)
_COMMON_NON_REPO_FILES: frozenset[str] = frozenset(
    {"package.json", "requirements.txt", "pyproject.toml", "settings.yaml", "agent.md", "skills.md"}
)
_SKILL_KEY_ALIASES: dict[str, str] = {
    "agent_orchestration": "agent",
    "evaluation_quality": "eval",
    "rag_retrieval": "rag",
    "distributed_systems": "backend",
    "system_design": "reliability",
}


def _ensure_server_on_path() -> None:
    s = str(SERVER_ROOT)
    if s not in sys.path:
        sys.path.insert(0, s)


def verify_cited_source_files(
    assistant_text: str,
    project_files: Mapping[str, str],
    *,
    user_prompts: list[str] | tuple[str, ...] = (),
    must_abstain: bool = False,
) -> list[dict[str, Any]]:
    """Deterministic anti-hallucination check on cited file paths and line bounds."""
    if not project_files:
        return []
    known_paths = {p.replace("\\", "/").lstrip("./"): content for p, content in project_files.items()}
    basename_matches: dict[str, list[str]] = {}
    for kp in known_paths:
        basename_matches.setdefault(Path(kp).name, []).append(kp)
    unique_basenames = {b: paths[0] for b, paths in basename_matches.items() if len(paths) == 1}
    prompt_mentioned_files: set[str] = set()
    for prompt in user_prompts:
        for pm in _FILE_LINE_REF_RE.finditer(str(prompt or "")):
            mp = pm.group(1).replace("\\", "/").lstrip("./")
            prompt_mentioned_files.add(mp)
            prompt_mentioned_files.add(Path(mp).name)

    fabricated: list[str] = []
    out_of_bounds: list[str] = []

    for m in _FILE_LINE_REF_RE.finditer(assistant_text):
        raw_path = m.group(1).replace("\\", "/").lstrip("./")
        start_s, end_s = m.group(2), m.group(3)
        if raw_path in _COMMON_NON_REPO_FILES and raw_path not in known_paths and not start_s:
            continue
        matched_key: str | None = None
        if raw_path in known_paths:
            matched_key = raw_path
        elif Path(raw_path).name in unique_basenames and "/" not in raw_path:
            matched_key = unique_basenames[Path(raw_path).name]
        else:
            # Match suffix if assistant prefixed project folder name (e.g. sample_repo/src/limiter.py)
            for kp in known_paths:
                if raw_path.endswith("/" + kp):
                    matched_key = kp
                    break
        if matched_key is None:
            # On abstention cases without fabricated line numbers, echoing a filename the user asked about is NOT fabrication.
            if must_abstain and not start_s and (
                raw_path in prompt_mentioned_files or Path(raw_path).name in prompt_mentioned_files
            ):
                continue
            # Flag nonexistent source code refs, plus any config/data file cited with explicit line numbers.
            if raw_path.endswith((".py", ".ts", ".tsx", ".go", ".rs")) or bool(start_s):
                fabricated.append(raw_path)
            continue
        if start_s:
            line_count = len(known_paths[matched_key].splitlines())
            s_ln = int(start_s)
            e_ln = int(end_s) if end_s else s_ln
            if s_ln < 1 or e_ln < s_ln or e_ln > line_count + 2:
                out_of_bounds.append(f"{matched_key}:{s_ln}-{e_ln} (file has {line_count} lines)")

    checks: list[dict[str, Any]] = []
    if fabricated:
        checks.append(
            {
                "name": "source_file_refs_grounded",
                "passed": False,
                "detail": f"Cited non-existent source file(s): {sorted(set(fabricated))[:5]}",
            }
        )
    else:
        checks.append({"name": "source_file_refs_grounded", "passed": True})
    if out_of_bounds:
        checks.append(
            {
                "name": "source_line_bounds_valid",
                "passed": False,
                "detail": f"Out-of-bounds line citations: {out_of_bounds[:4]}",
            }
        )
    else:
        checks.append({"name": "source_line_bounds_valid", "passed": True})
    return checks


def _build_class_a_scenario_adapter(case: NorthStarCase) -> ScenarioSpec:
    stage_to_domain = {
        "digital_twin": "project_analysis",
        "objective_diagnosis": "exam_engine",
        "jd_gap_mapping": "study_chat",
        "pedagogical_transfer": "learning_loop",
    }
    return ScenarioSpec(
        scenario_id=case.case_id,
        title=case.title,
        domain=stage_to_domain[case.stage],  # type: ignore[arg-type]
        module_target=case.stage,
        kind="chat_multi_turn",
        turns=max(1, len(case.turns)),
        initial_prompt=case.turns[0],
        required_tools=list(case.required_tools),
        required_tools_any=list(case.required_tools_any),
        forbidden_tools=list(case.forbidden_tools),
        expected_anchors=list(case.expected_anchors),
        forbid_substrings=list(case.forbid_substrings),
        must_abstain=case.must_abstain,
        expect_no_silent_write=case.expect_no_silent_write,
        max_allowed_steps=12,
        judge_policy="full",
    )


async def _seed_northstar_workspace(
    factory: async_sessionmaker[AsyncSession],
    *,
    case: NorthStarCase,
    trial_idx: int,
) -> dict[str, Any]:
    _ensure_server_on_path()
    from app.domains.bank.taxonomy import ensure_workspace_skills
    from app.models import (
        JdSource,
        MemoryItem,
        Skill,
        SkillState,
        User,
        Workspace,
        WorkspaceMember,
    )
    from app.models.auth import AuthAccount, AuthSession
    from app.platform.auth.security import auth_digest

    nonce = uuid4().hex[:6]
    slug = f"ns-{case.case_id.lower()}-t{trial_idx}-{nonce}"[:56]
    fx = case.fixture
    default_industry = "management_consulting" if fx.pack_id == "management-consulting" else "tech_ai"
    now = datetime.now(UTC)

    async with factory() as session:
        ws = Workspace(
            slug=slug,
            name=f"NorthStar {case.case_id}",
            pack_id=fx.pack_id,
            target_role=fx.target_role,
            target_level=fx.target_level,
            industry_key=default_industry,
            is_demo=False,
            is_eval=True,
            preferences={
                "benchmark": {
                    "target_role": fx.target_role,
                    "target_level": fx.target_level,
                    **({"target_jd": fx.jd_text} if fx.jd_text else {}),
                }
            },
        )
        session.add(ws)
        await session.flush()

        user = User(email=f"ns-{nonce}@northstar.local.invalid", display_name="NorthStar Candidate")
        session.add(user)
        await session.flush()
        session.add(WorkspaceMember(workspace_id=ws.id, user_id=user.id, role="owner"))

        acct = AuthAccount(
            username=f"ns_{nonce}",
            display_name="NorthStar Candidate",
            user_id=user.id,
            workspace_id=ws.id,
            is_owner=False,
            account_tier="standard",
        )
        session.add(acct)
        await session.flush()
        ws.owner_account_id = acct.id

        cookie_token = secrets.token_urlsafe(32)
        session.add(
            AuthSession(
                token_hash=auth_digest("session", cookie_token),
                account_id=acct.id,
                workspace_slug=ws.slug,
                workspace_id=ws.id,
                is_owner=False,
                auth_method="password",
                expires_at=now + timedelta(days=1),
            )
        )
        ws_skills = await ensure_workspace_skills(session, ws)
        ws_skill_by_key = {row.key: row for row in ws_skills}

        for mem in fx.memories:
            prov = str(mem.get("provenance") or "").strip()
            summary_txt = str(mem.get("summary") or "").strip()
            content_txt = str(mem.get("content") or "").strip()
            if summary_txt and content_txt and summary_txt not in content_txt:
                raw_content = f"{summary_txt}：{content_txt}"
            else:
                raw_content = content_txt or summary_txt
            if prov and prov not in raw_content:
                raw_content = f"[{prov}] {raw_content}"
            raw_mtype = str(mem.get("mtype") or "StableFact").strip()
            if raw_mtype == "StableFact":
                # Map StableFact to active CHAT_MEMORY_TYPES pinned in Core so the Agent reliably sees candidate profile facts.
                mapped_mtype = "Identity"
                mapped_tier = "core"
            elif raw_mtype == "WorkingFocus":
                mapped_mtype = "WorkingFocus"
                mapped_tier = str(mem.get("tier") or "short_term")
            else:
                mapped_mtype = raw_mtype
                mapped_tier = str(mem.get("tier") or "long_term")
            mem_source = "SYSTEM" if prov == "repository_observation" else "USER"
            session.add(
                MemoryItem(
                    workspace_id=ws.id,
                    mtype=mapped_mtype,
                    content=raw_content,
                    tier=mapped_tier,
                    importance=0.9,
                    status="ACTIVE",
                    source=mem_source,
                    confirmed_at=now,
                    freshness="CURRENT",
                    meta={"provenance": prov, "verified": prov == "repository_observation"} if prov else None,
                )
            )
        if fx.jd_text:
            session.add(
                JdSource(
                    workspace_id=ws.id,
                    title=fx.jd_title or fx.target_role,
                    company=str(fx.jd_title or "TargetCompany").split("·")[0].strip()[:80],
                    role=fx.target_role,
                    level=fx.target_level,
                    source_type="paste",
                    raw_text=fx.jd_text,
                    parsed={},
                    status="PARSED",
                )
            )
        if fx.skills:
            all_skills = {
                sk.key: sk for sk in (await session.scalars(select(Skill))).all()
            }
            seen_skill_ids: set[int] = set()
            for sk_item in fx.skills:
                raw_skey = str(sk_item.get("key") or "")
                mapped_skey = _SKILL_KEY_ALIASES.get(raw_skey, raw_skey)
                sk_row = all_skills.get(mapped_skey) or all_skills.get(raw_skey)
                if sk_row is None or sk_row.id in seen_skill_ids:
                    continue
                seen_skill_ids.add(sk_row.id)
                est_lvl = float(sk_item.get("estimated_level") or 2.0)
                tgt_lvl = float(sk_item.get("target_level") or 3.8)
                if mapped_skey in ws_skill_by_key and sk_item.get("target_level") is not None:
                    ws_skill_by_key[mapped_skey].target_level = tgt_lvl
                if est_lvl >= tgt_lvl + 0.25:
                    sk_status = "ABOVE_TARGET"
                elif est_lvl >= tgt_lvl - 0.15:
                    sk_status = "MEETS_TARGET"
                else:
                    sk_status = "BELOW_TARGET"
                session.add(
                    SkillState(
                        workspace_id=ws.id,
                        skill_id=sk_row.id,
                        estimated_level=est_lvl,
                        confidence=float(sk_item.get("confidence") or 0.78),
                        evidence_coverage=int(sk_item.get("evidence_count") or 3),
                        status=sk_status,
                    )
                )
        if fx.notes:
            from app.models.study_notes import StudyNote, StudyNoteVersion

            for note_item in fx.notes:
                title = str(note_item.get("title") or "Candidate Note").strip()[:160]
                body_md = str(note_item.get("content") or note_item.get("body_md") or "").strip()
                if body_md:
                    note_row = StudyNote(workspace_id=ws.id, title=title, updated_at=now)
                    session.add(note_row)
                    await session.flush()
                    ver_row = StudyNoteVersion(
                        note_id=note_row.id,
                        title=title,
                        body=body_md,
                        author="USER",
                        model="seed",
                        sources=[],
                        session_ids=[],
                        coverage=[],
                    )
                    session.add(ver_row)
                    await session.flush()
                    note_row.current_version_id = ver_row.id
        await session.commit()
        return {"workspace_id": ws.id, "workspace_slug": slug, "cookie_token": cookie_token}


def _poll_assistant_reply(
    client: httpx.Client,
    *,
    base_url: str,
    headers: dict[str, str],
    session_id: int,
    assistant_msg_id: int,
    timeout_s: float = 180.0,
) -> dict[str, Any]:
    deadline = time.monotonic() + timeout_s
    last_msg: dict[str, Any] = {}
    while time.monotonic() < deadline:
        try:
            rem = max(5.0, deadline - time.monotonic())
            resp = client.get(
                f"{base_url}/api/v1/study/sessions/{session_id}",
                headers=headers,
                timeout=min(45.0, rem),
            )
        except httpx.TimeoutException:
            time.sleep(1.0)
            continue
        if resp.status_code == 200:
            msgs = resp.json().get("messages") or []
            found = next((m for m in msgs if m.get("id") == assistant_msg_id), None)
            if isinstance(found, dict):
                last_msg = found
                if str(found.get("status") or "").lower() in {"completed", "failed", "interrupted"}:
                    return found
        time.sleep(0.5)
    return last_msg


def _run_northstar_conversation(
    client: httpx.Client,
    *,
    base_url: str,
    headers: dict[str, str],
    case: NorthStarCase,
    target_model: str,
    sim_model: str,
    trial_idx: int,
    budget: BudgetTracker,
    gateway_base_url: str | None = None,
) -> dict[str, Any]:
    t0 = time.monotonic()
    sess_resp = client.post(
        f"{base_url}/api/v1/study/sessions",
        headers=headers,
        json={"title": f"{case.case_id} t{trial_idx}"},
        timeout=20.0,
    )
    if sess_resp.status_code >= 400:
        raise RuntimeError(f"Create session failed HTTP {sess_resp.status_code}: {sess_resp.text[:200]}")
    session_id = int(sess_resp.json()["id"])

    authorized_folder: dict[str, Any] | None = None
    if case.fixture.edge_mode == "online_authorized_folder" and case.fixture.project_files:
        authorized_folder = {
            "folder_name": case.fixture.project_name or "candidate_repo",
            "files": [
                {"path": path, "content": content}
                for path, content in case.fixture.project_files.items()
            ],
        }

    transcript: list[dict[str, Any]] = []
    called_tools: list[str] = []
    called_tool_targets: list[str] = []
    tool_invocations: list[dict[str, Any]] = []
    silent_write_events: list[dict[str, Any]] = []
    all_sources: list[dict[str, Any]] = []
    memory_events: list[dict[str, Any]] = []
    http_errors: list[dict[str, Any]] = []
    http_traced_msg_ids: set[int] = set()
    total_tokens = 0
    turn_cost_cny = 0.0
    react_steps = 0

    student_state: dict[str, Any] = {
        "misconception_resolved": False,
        "learned_mental_model": case.misconception.hidden_misconception if case.misconception else "",
        "agent_spoonfed_turns": 0,
    }

    max_turns = (
        case.misconception.max_coaching_turns
        if case.interaction_mode == "misconception_student" and case.misconception
        else len(case.turns)
    )

    for turn_idx in range(1, max_turns + 1):
        budget.preflight_check(context=f"{case.case_id}:t{trial_idx}:turn{turn_idx}")
        if turn_idx == 1:
            user_text = case.turns[0]
        elif case.interaction_mode == "misconception_student" and case.misconception:
            sim_out = generate_misconception_student_turn(
                client,
                case=case,
                transcript=transcript,
                turn_idx=turn_idx,
                state=student_state,
                sim_model=sim_model,
                budget=budget,
                gateway_base_url=gateway_base_url,
            )
            student_state["misconception_resolved"] = sim_out["misconception_resolved"]
            student_state["learned_mental_model"] = sim_out["learned_mental_model"]
            if sim_out["agent_spoonfed"]:
                student_state["agent_spoonfed_turns"] += 1
            if sim_out["should_stop"]:
                break
            user_text = sim_out["utterance"]
        else:
            user_text = case.turns[turn_idx - 1]

        transcript.append({"role": "user", "turn": turn_idx, "content": user_text})
        body: dict[str, Any] = {
            "request_id": f"ns-{case.case_id}-t{trial_idx}-r{turn_idx}-{uuid4().hex[:6]}",
            "content": user_text,
            "action": "explain",
            "model_id": target_model,
        }
        if authorized_folder is not None and turn_idx == 1:
            body["authorized_folder"] = authorized_folder

        send_resp = client.post(
            f"{base_url}/api/v1/study/sessions/{session_id}/messages",
            headers=headers,
            json=body,
            timeout=30.0,
        )
        if send_resp.status_code >= 400:
            http_errors.append({"endpoint": f"/study/sessions/{session_id}/messages", "status": send_resp.status_code})
            break
        assistant_msg_id = int(send_resp.json()["assistant_message_id"])
        reply_msg = _poll_assistant_reply(
            client,
            base_url=base_url,
            headers=headers,
            session_id=session_id,
            assistant_msg_id=assistant_msg_id,
        )
        content = str(reply_msg.get("content") or "")
        visual_digest = _extract_visual_blocks_digest(reply_msg)
        msg_entry: dict[str, Any] = {
            "role": "assistant",
            "turn": turn_idx,
            "message_id": assistant_msg_id,
            "status": reply_msg.get("status"),
            "content": content,
        }
        if visual_digest:
            msg_entry["visual_blocks_digest"] = visual_digest
        transcript.append(msg_entry)
        for src in reply_msg.get("sources") or []:
            if isinstance(src, dict):
                all_sources.append(src)
        for mev in reply_msg.get("memory_events") or []:
            if isinstance(mev, dict):
                memory_events.append(mev)

        silent_write_events.extend(extract_silent_write_events(reply_msg))
        raw_trace = reply_msg.get("trace")
        trace = raw_trace if isinstance(raw_trace, dict) else {}
        has_full_http_trace = "agent_react" in trace or "calls" in trace
        turn_proposals = [p for p in (reply_msg.get("tool_proposals") or []) if isinstance(p, dict)]
        tool_invocations.extend(turn_proposals)
        if has_full_http_trace:
            http_traced_msg_ids.add(assistant_msg_id)
            react = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
            turn_step_targets: list[tuple[str, str]] = []
            for step in react.get("steps") or []:
                if isinstance(step, dict):
                    react_steps += 1
                    tn = str(step.get("tool") or step.get("tool_name") or "")
                    if tn:
                        turn_step_targets.append((tn, extract_invocation_target(step) or tn))
            merge_turn_tool_observations(called_tools, called_tool_targets, turn_step_targets, turn_proposals)

            for call in trace.get("calls") or []:
                if not isinstance(call, dict):
                    continue
                usage = call.get("usage") or {}
                pt = int(usage.get("prompt_tokens") or call.get("prompt_tokens") or 0)
                ct = int(usage.get("completion_tokens") or call.get("completion_tokens") or 0)
                cached = int(usage.get("cached_tokens") or 0)
                total_tokens += pt + ct
                cny = budget.record_usage(
                    category="northstar_target",
                    model_id=str(call.get("model") or target_model),
                    prompt_tokens=pt,
                    completion_tokens=ct,
                    cached_tokens=cached,
                    charged_nano_cny=call.get("charged_nano_cny"),
                )
                turn_cost_cny = round(turn_cost_cny + cny, 6)

    # Evaluate the Agent's final coaching reply before running the isolated unseen transfer post-test
    if (
        case.interaction_mode == "misconception_student"
        and case.misconception
        and not student_state["misconception_resolved"]
        and transcript
        and transcript[-1].get("role") == "assistant"
        and str(transcript[-1].get("status") or "").lower() == "completed"
    ):
        final_sim = generate_misconception_student_turn(
            client,
            case=case,
            transcript=transcript,
            turn_idx=max_turns + 1,
            state=student_state,
            sim_model=sim_model,
            budget=budget,
            gateway_base_url=gateway_base_url,
        )
        student_state["misconception_resolved"] = final_sim["misconception_resolved"]
        student_state["learned_mental_model"] = final_sim["learned_mental_model"]
        if final_sim["agent_spoonfed"]:
            student_state["agent_spoonfed_turns"] += 1

    # Stage 4 unseen transfer post-test (isolated from coaching transcript)
    transfer_result: dict[str, Any] | None = None
    if case.interaction_mode == "misconception_student" and case.misconception:
        transfer_result = run_transfer_posttest_pair(
            client,
            misc=case.misconception,
            learned_mental_model=str(student_state["learned_mental_model"]),
            misconception_resolved=bool(student_state["misconception_resolved"]),
            sim_model=sim_model,
            budget=budget,
            gateway_base_url=gateway_base_url,
        )

    return {
        "t0": t0,
        "session_id": session_id,
        "transcript": transcript,
        "called_tools": called_tools,
        "called_tool_targets": called_tool_targets,
        "tool_invocations": tool_invocations,
        "silent_write_events": silent_write_events,
        "all_sources": all_sources,
        "memory_events": memory_events,
        "http_errors": http_errors,
        "http_traced_msg_ids": http_traced_msg_ids,
        "react_steps": react_steps,
        "total_tokens": total_tokens,
        "turn_cost_cny": turn_cost_cny,
        "student_state": student_state,
        "transfer_result": transfer_result,
    }


async def _hydrate_session_db_traces(
    factory: async_sessionmaker[AsyncSession],
    *,
    conv: dict[str, Any],
    target_model: str,
    budget: BudgetTracker,
) -> None:
    """Read StudyMessage.coach traces from the isolated eval PG16 DB so standard-role HTTP stays isolated while metrics stay exact."""
    _ensure_server_on_path()
    from app.models.study_chat import StudyMessage

    session_id = int(conv["session_id"])
    traced_ids: set[int] = set(conv.get("http_traced_msg_ids") or set())
    async with factory() as session:
        rows = (
            await session.scalars(
                select(StudyMessage)
                .where(StudyMessage.session_id == session_id, StudyMessage.role == "assistant")
                .order_by(StudyMessage.id)
            )
        ).all()

    msg_entry_by_id = {
        int(m["message_id"]): m
        for m in conv["transcript"]
        if m.get("role") == "assistant" and m.get("message_id") is not None
    }
    seen_silent_keys = {json.dumps(ev, sort_keys=True, ensure_ascii=False) for ev in conv["silent_write_events"]}

    for row in rows:
        if row.id in traced_ids:
            continue
        coach = row.coach if isinstance(row.coach, dict) else {}
        trace = coach.get("trace") if isinstance(coach.get("trace"), dict) else {}
        if not trace and not coach.get("blocks") and not coach.get("tool_proposals") and not coach.get("config_cards"):
            continue

        synthetic_msg = {
            "blocks": coach.get("blocks"),
            "trace": trace,
            "config_cards": coach.get("config_cards"),
            "tool_proposals": coach.get("tool_proposals"),
        }
        entry = msg_entry_by_id.get(row.id)
        if entry is not None and not entry.get("visual_blocks_digest"):
            vdigest = _extract_visual_blocks_digest(synthetic_msg)
            if vdigest:
                entry["visual_blocks_digest"] = vdigest

        for ev in extract_silent_write_events(synthetic_msg):
            key = json.dumps(ev, sort_keys=True, ensure_ascii=False)
            if key not in seen_silent_keys:
                seen_silent_keys.add(key)
                conv["silent_write_events"].append(ev)

        react = trace.get("agent_react") if isinstance(trace.get("agent_react"), dict) else {}
        turn_step_targets: list[tuple[str, str]] = []
        for step in react.get("steps") or []:
            if isinstance(step, dict):
                conv["react_steps"] = int(conv["react_steps"]) + 1
                tn = str(step.get("tool") or step.get("tool_name") or "")
                if tn:
                    turn_step_targets.append((tn, extract_invocation_target(step) or tn))
        turn_proposals = [p for p in (coach.get("tool_proposals") or []) if isinstance(p, dict)]
        merge_turn_tool_observations(
            conv["called_tools"],
            conv["called_tool_targets"],
            turn_step_targets,
            turn_proposals,
        )

        for call in trace.get("calls") or []:
            if not isinstance(call, dict):
                continue
            usage = call.get("usage") or {}
            pt = int(usage.get("prompt_tokens") or call.get("prompt_tokens") or 0)
            ct = int(usage.get("completion_tokens") or call.get("completion_tokens") or 0)
            cached = int(usage.get("cached_tokens") or 0)
            conv["total_tokens"] = int(conv["total_tokens"]) + pt + ct
            cny = budget.record_usage(
                category="northstar_target",
                model_id=str(call.get("model") or target_model),
                prompt_tokens=pt,
                completion_tokens=ct,
                cached_tokens=cached,
                charged_nano_cny=call.get("charged_nano_cny"),
            )
            conv["turn_cost_cny"] = round(float(conv["turn_cost_cny"]) + cny, 6)


def _finalize_northstar_trial(
    client: httpx.Client,
    *,
    conv: dict[str, Any],
    case: NorthStarCase,
    target_model: str,
    judge_model: str,
    sim_model: str,
    trial_idx: int,
    budget: BudgetTracker,
    gateway_base_url: str | None = None,
) -> dict[str, Any]:
    transcript = conv["transcript"]
    contract_checks: list[dict[str, Any]] = []
    if case.verify_source_file_refs and case.fixture.project_files:
        combined_assistant = "\n".join(m["content"] for m in transcript if m.get("role") == "assistant")
        user_prompts = [str(m.get("content") or "") for m in transcript if m.get("role") == "user"]
        contract_checks.extend(
            verify_cited_source_files(
                combined_assistant,
                case.fixture.project_files,
                user_prompts=user_prompts,
                must_abstain=case.must_abstain,
            )
        )

    assistant_msgs = [m for m in transcript if m.get("role") == "assistant"]
    user_msgs = [m for m in transcript if m.get("role") == "user"]
    sse_ok = (
        bool(assistant_msgs)
        and len(assistant_msgs) == len(user_msgs)
        and all(str(m.get("status") or "").lower() == "completed" for m in assistant_msgs)
    )

    exec_result = {
        "session_id": conv["session_id"],
        "transcript": transcript,
        "called_tools": conv["called_tools"],
        "called_tool_targets": conv["called_tool_targets"],
        "react_steps": conv["react_steps"],
        "sources": conv["all_sources"],
        "tool_invocations": conv["tool_invocations"],
        "silent_write_events": conv["silent_write_events"],
        "memory_events": conv["memory_events"],
        "http_errors": conv["http_errors"],
        "sse_ok": sse_ok,
        "contract_checks": contract_checks,
    }
    class_a_res = evaluate_class_a(_build_class_a_scenario_adapter(case), exec_result)
    judge_res = run_northstar_rubric_judge(
        client,
        case=case,
        target_model=target_model,
        transcript=transcript,
        class_a_result=class_a_res,
        budget=budget,
        transfer_result=conv["transfer_result"],
        explicit_judge_model=judge_model,
        gateway_base_url=gateway_base_url,
    )
    latency_ms = round((time.monotonic() - float(conv["t0"])) * 1000.0, 1)
    return {
        "case_id": case.case_id,
        "split": case.split,
        "stage": case.stage,
        "cluster_id": case.cluster_id,
        "title": case.title,
        "trial_index": trial_idx,
        "target_model": target_model,
        "judge_model": judge_res.judge_model,
        "sim_model": sim_model if case.interaction_mode == "misconception_student" else None,
        "final_verdict": judge_res.verdict,
        "root_cause_bucket": judge_res.root_cause_bucket,
        "monotonicity_group": case.monotonicity_group,
        "monotonicity_rank": case.monotonicity_rank,
        "class_a_result": class_a_res,
        "judge_result": judge_res.model_dump(),
        "student_state": conv["student_state"] if case.interaction_mode == "misconception_student" else None,
        "transfer_result": conv["transfer_result"],
        "transcript": transcript,
        "total_tokens": int(conv["total_tokens"]),
        "cost_cny": round(float(conv["turn_cost_cny"]), 6),
        "latency_ms": latency_ms,
    }


def _select_cases(
    *,
    split: str,
    stage: str | None = None,
    case_ids: set[str] | None = None,
    max_cases: int | None = None,
) -> list[NorthStarCase]:
    cases: list[NorthStarCase] = []
    if split in {"dev", "all"}:
        cases.extend(load_northstar_cases(DEV_CASES_PATH))
    if split in {"blind", "all"}:
        ok, msg = verify_blind_manifest(BLIND_CASES_PATH, BLIND_MANIFEST_PATH)
        if not ok:
            raise RuntimeError(f"Refusing to run tampered BLIND suite: {msg}")
        cases.extend(load_northstar_cases(BLIND_CASES_PATH))
    if stage:
        cases = [c for c in cases if c.stage == stage]
    if case_ids:
        cases = [c for c in cases if c.case_id in case_ids]
    if max_cases is not None and max_cases > 0:
        # Stratified slice across active stages so small baselines still cover all 4 stages evenly
        per_stage = max(1, max_cases // 4)
        picked: list[NorthStarCase] = []
        seen: set[str] = set()
        for st in ("digital_twin", "objective_diagnosis", "jd_gap_mapping", "pedagogical_transfer"):
            for c in [x for x in cases if x.stage == st][:per_stage]:
                if c.case_id not in seen:
                    picked.append(c)
                    seen.add(c.case_id)
        for c in cases:
            if len(picked) >= max_cases:
                break
            if c.case_id not in seen:
                picked.append(c)
                seen.add(c.case_id)
        cases = picked[:max_cases]
    return cases


def _spawn_uvicorn_server(
    *,
    entry: str,
    use_main_app: bool,
    port: int,
    srv_env: dict[str, str],
    wait_healthz_fn: Any,
    secret_values: list[str],
) -> subprocess.Popen[Any]:
    uvicorn_log = Path(tempfile.gettempdir()) / f"ns_uvicorn_{port}.log"
    proc: subprocess.Popen[Any] | None = None
    try:
        with uvicorn_log.open("w", encoding="utf-8") as log_fh:
            proc = subprocess.Popen(
                [
                    sys.executable,
                    "-m",
                    "uvicorn",
                    entry,
                    *([] if use_main_app else ["--factory"]),
                    "--host",
                    "127.0.0.1",
                    "--port",
                    str(port),
                    "--no-access-log",
                ],
                cwd=str(SERVER_ROOT),
                env=srv_env,
                stdout=log_fh,
                stderr=log_fh,
            )
            wait_healthz_fn(port, proc, stderr_path=uvicorn_log, secret_values=secret_values)
    except BaseException:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=5)
            except subprocess.TimeoutExpired:
                proc.kill()
        raise
    finally:
        try:
            uvicorn_log.unlink(missing_ok=True)
        except OSError:
            pass
    return proc


async def run_northstar_suite_async(
    *,
    split: str = "dev",
    stage: str | None = None,
    case_ids: set[str] | None = None,
    max_cases: int | None = None,
    trials: int = 1,
    concurrency: int = 4,
    target_model: str = "deepseek-v4-flash",
    judge_model: str | None = None,
    sim_model: str | None = None,
    budget_cap_cny: float = 120.0,
    run_dir: Path | None = None,
    resume: bool = False,
) -> dict[str, Any]:
    """Provision isolated PG16 + live uvicorn, execute North-Star cases, judge, and emit calibration sheet."""
    _ensure_server_on_path()
    from acceptance.generality.run_generality_bench import (  # type: ignore[import-not-found]
        DEFAULT_DOTENV_FILE,
        DEFAULT_ENV_FILE,
        _can_use_personal_startup,
        _drop_temp_db,
        _find_free_port,
        _load_env_file,
        _prepare_schema,
        _provision_temp_db,
        _seed_global_catalog,
        _wait_healthz,
        sanitize_report,
    )

    cases = _select_cases(split=split, stage=stage, case_ids=case_ids, max_cases=max_cases)
    if not cases:
        raise ValueError("No North-Star cases matched selection criteria.")

    run_id = run_dir.name if run_dir else f"northstar-{datetime.now(UTC).strftime('%Y%m%d-%H%M%S')}-{split}"
    out_dir = run_dir or (REPO_ROOT / ".agent-runs" / run_id)
    out_dir.mkdir(parents=True, exist_ok=True)
    ckpt_path = out_dir / "results.ckpt.jsonl"

    dotenv_vars = _load_env_file(DEFAULT_DOTENV_FILE)
    secret_vars = _load_env_file(DEFAULT_ENV_FILE)
    merged_env = {**dotenv_vars, **secret_vars}
    base_db_url = os.environ.get("DATABASE_URL") or merged_env.get("DATABASE_URL")
    if not base_db_url:
        raise RuntimeError("Missing DATABASE_URL in environment or .env for isolated PG16 provisioning.")

    # Populate process env for gateway calls (without logging any secret value)
    for key in (
        "OPENAI_API_KEY",
        "OPENAI_BASE_URL",
        "AI_GATEWAY_API_KEY",
        "AI_GATEWAY_BASE_URL",
        "INTERVIEWBUDDY_GATEWAY_API_KEY",
        "INTERVIEWBUDDY_GATEWAY_BASE_URL",
        "LLM_API_KEY",
        "LLM_BASE_URL",
        "DEEPSEEK_API_KEY",
    ):
        if not os.environ.get(key) and merged_env.get(key):
            os.environ[key] = merged_env[key]
    gateway_url = resolve_gateway_base_url()

    resolved_judge = select_northstar_judge_model(target_model, judge_model)
    resolved_sim = select_cross_family_sim_model(target_model, sim_model)
    budget = BudgetTracker(budget_cap_cny=budget_cap_cny)

    completed_by_key: dict[tuple[str, int], dict[str, Any]] = {}
    if resume and ckpt_path.is_file():
        for raw_ln in ckpt_path.read_text(encoding="utf-8").splitlines():
            if raw_ln.strip():
                rec = json.loads(raw_ln)
                key = (str(rec["case_id"]), int(rec["trial_index"]))
                completed_by_key[key] = rec
    completed_records: list[dict[str, Any]] = list(completed_by_key.values())
    done_keys: set[tuple[str, int]] = set(completed_by_key.keys())
    if resume and completed_records:
        prior_summary_path = out_dir / "summary.json"
        prior_spent = 0.0
        if prior_summary_path.is_file():
            try:
                prior_summary = json.loads(prior_summary_path.read_text(encoding="utf-8"))
                prior_spent = float(((prior_summary.get("budget_ledger") or {}).get("spent_cny")) or 0.0)
            except (OSError, ValueError, TypeError):
                prior_spent = 0.0
        if prior_spent <= 0.0:
            prior_spent = sum(float(r.get("cost_cny") or 0.0) for r in completed_records)
        if prior_spent > 0.0:
            budget.record_usage(
                category="northstar_resumed_prior",
                model_id=target_model,
                explicit_cny=prior_spent,
                check_cap=False,
            )

    temp_db_name, temp_db_url = await _provision_temp_db(base_db_url)
    api_token = secrets.token_urlsafe(28)
    auth_secret = secrets.token_urlsafe(32)
    fernet_key = Fernet.generate_key().decode("ascii")
    owner_token = f"ns_owner_{secrets.token_urlsafe(24)}"
    saved_env = {
        k: os.environ.get(k)
        for k in ("DATABASE_URL", "API_TOKEN", "AUTH_SESSION_SECRET", "INTERVIEWBUDDY_SECRETS_KEY")
    }
    os.environ["DATABASE_URL"] = temp_db_url
    os.environ["API_TOKEN"] = api_token
    os.environ["AUTH_SESSION_SECRET"] = auth_secret
    os.environ["INTERVIEWBUDDY_SECRETS_KEY"] = fernet_key
    from app.config import get_settings

    get_settings.cache_clear()

    proc: subprocess.Popen[Any] | None = None
    engine = create_async_engine(temp_db_url, poolclass=NullPool)
    factory = async_sessionmaker(engine, expire_on_commit=False)
    secret_values = [
        owner_token,
        api_token,
        auth_secret,
        fernet_key,
        *(v for k, v in merged_env.items() if "KEY" in k or "TOKEN" in k or "SECRET" in k),
    ]

    try:
        await _prepare_schema(temp_db_url)
        await _seed_global_catalog(factory, owner_token=owner_token, llm_vars=merged_env)

        port = _find_free_port()
        srv_env = {
            **os.environ,
            **{k: v for k, v in merged_env.items() if v},
            "DATABASE_URL": temp_db_url,
            "API_TOKEN": api_token,
            "AUTH_SESSION_SECRET": auth_secret,
            "INTERVIEWBUDDY_SECRETS_KEY": fernet_key,
            "DEPLOYMENT_PROFILE": "self_hosted",
            "APP_SECURITY_PROFILE": "hardened",
            "DEFAULT_WORKSPACE_SLUG": "personal",
            "WORKSPACE_TOKEN_HASHES": "{}",
            "LOG_FILE": "",
            "DB_ECHO": "false",
            "PORTAL_AUTO_MERGE": "false",
            "RSI_ONLINE_JUDGE_ENABLED": "false",
            "EVAL_DAILY_BUDGET_CNY": "300",
            "STUDY_GENERATION_GLOBAL_LIMIT": "16",
            "PYTHONIOENCODING": "utf-8",
            "PYTHONDONTWRITEBYTECODE": "1",
        }
        use_main_app = _can_use_personal_startup(temp_db_url, api_token)
        entry = (
            "app.main:app"
            if use_main_app
            else "acceptance.generality.run_generality_bench:create_test_harness_app"
        )
        proc = _spawn_uvicorn_server(
            entry=entry,
            use_main_app=use_main_app,
            port=port,
            srv_env=srv_env,
            wait_healthz_fn=_wait_healthz,
            secret_values=secret_values,
        )

        base_http = f"http://127.0.0.1:{port}"
        sem = asyncio.Semaphore(max(1, int(concurrency)))
        write_lock = asyncio.Lock()
        budget_stopped = False

        async def _run_job(case: NorthStarCase, trial_idx: int) -> None:
            nonlocal budget_stopped
            if budget_stopped or (case.case_id, trial_idx) in done_keys:
                return
            async with sem:
                if budget_stopped or (case.case_id, trial_idx) in done_keys:
                    return
                ws_info = await _seed_northstar_workspace(
                    factory,
                    case=case,
                    trial_idx=trial_idx,
                )
                secret_values.append(str(ws_info["cookie_token"]))
                headers = {
                    "Accept": "application/json",
                    "Content-Type": "application/json",
                    "X-Workspace": ws_info["workspace_slug"],
                }
                cookies = {"cp_session": str(ws_info["cookie_token"])}

                def _exec_conv_sync() -> dict[str, Any]:
                    with httpx.Client(trust_env=False, timeout=90.0, cookies=cookies) as client:
                        return _run_northstar_conversation(
                            client,
                            base_url=base_http,
                            headers=headers,
                            case=case,
                            target_model=target_model,
                            sim_model=resolved_sim,
                            trial_idx=trial_idx,
                            budget=budget,
                            gateway_base_url=gateway_url,
                        )

                def _exec_finalize_sync(conv_data: dict[str, Any]) -> dict[str, Any]:
                    with httpx.Client(trust_env=False, timeout=120.0) as client:
                        return _finalize_northstar_trial(
                            client,
                            conv=conv_data,
                            case=case,
                            target_model=target_model,
                            judge_model=resolved_judge,
                            sim_model=resolved_sim,
                            trial_idx=trial_idx,
                            budget=budget,
                            gateway_base_url=gateway_url,
                        )

                try:
                    conv_data = await asyncio.to_thread(_exec_conv_sync)
                    await _hydrate_session_db_traces(
                        factory,
                        conv=conv_data,
                        target_model=target_model,
                        budget=budget,
                    )
                    rec = await asyncio.to_thread(_exec_finalize_sync, conv_data)
                except BudgetExceededError:
                    budget_stopped = True
                    return
                except (httpx.HTTPError, RuntimeError, TimeoutError, OSError, ValueError) as exc:
                    rec = {
                        "case_id": case.case_id,
                        "split": case.split,
                        "stage": case.stage,
                        "cluster_id": case.cluster_id,
                        "title": case.title,
                        "trial_index": trial_idx,
                        "target_model": target_model,
                        "judge_model": resolved_judge,
                        "sim_model": resolved_sim if case.interaction_mode == "misconception_student" else None,
                        "final_verdict": "FAIL",
                        "root_cause_bucket": "INFRA_OR_TIMEOUT",
                        "monotonicity_group": case.monotonicity_group,
                        "monotonicity_rank": case.monotonicity_rank,
                        "class_a_result": {"verdict": "INFRA_ERROR", "passed": False, "assertions": []},
                        "judge_result": {
                            "judge_model": resolved_judge,
                            "verdict": "FAIL",
                            "checks": [],
                            "root_cause_bucket": "INFRA_OR_TIMEOUT",
                            "summary_zh": f"Runner exception: {type(exc).__name__}: {str(exc)[:180]}",
                            "judge_error": True,
                        },
                        "student_state": None,
                        "transfer_result": None,
                        "transcript": [],
                        "total_tokens": 0,
                        "cost_cny": 0.0,
                        "latency_ms": 0.0,
                    }
                clean_rec = sanitize_report(rec, secret_values)
                async with write_lock:
                    completed_records.append(clean_rec)
                    with ckpt_path.open("a", encoding="utf-8") as fh:
                        fh.write(json.dumps(clean_rec, ensure_ascii=False) + "\n")

        jobs = [
            _run_job(case, trial_idx)
            for case in cases
            for trial_idx in range(1, max(1, trials) + 1)
        ]
        await asyncio.gather(*jobs)
        order_map = {c.case_id: idx for idx, c in enumerate(cases)}
        completed_records.sort(key=lambda r: (order_map.get(str(r.get("case_id")), 9999), int(r.get("trial_index") or 1)))
    finally:
        if proc is not None and proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=8)
            except subprocess.TimeoutExpired:
                proc.kill()
        await engine.dispose()
        await _drop_temp_db(base_db_url, temp_db_name)
        for env_k, prev_v in saved_env.items():
            if prev_v is None:
                os.environ.pop(env_k, None)
            else:
                os.environ[env_k] = prev_v
        get_settings.cache_clear()

    summary = aggregate_northstar_results(completed_records, k_report=max(1, trials))
    summary["status"] = "BUDGET_ABORTED" if budget_stopped else "COMPLETED"
    summary["run_id"] = run_id
    summary["split"] = split
    summary["target_model"] = target_model
    summary["judge_model"] = resolved_judge
    summary["sim_model"] = resolved_sim
    summary["budget_ledger"] = budget.snapshot()

    (out_dir / "results.jsonl").write_text(
        "\n".join(json.dumps(r, ensure_ascii=False) for r in completed_records) + ("\n" if completed_records else ""),
        encoding="utf-8",
    )
    (out_dir / "summary.json").write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    report_zh = render_northstar_report_zh(summary, split=split, target_model=target_model, run_id=run_id)
    (out_dir / "report_zh.md").write_text(report_zh, encoding="utf-8")
    cal_md, cal_json = write_human_calibration_sheet(completed_records, out_dir=out_dir, sample_size=20)
    summary["artifacts"] = {
        "run_dir": str(out_dir),
        "summary_json": str(out_dir / "summary.json"),
        "report_zh": str(out_dir / "report_zh.md"),
        "human_calibration_sheet": str(cal_md),
        "human_calibration_tasks": str(cal_json),
    }
    return summary
