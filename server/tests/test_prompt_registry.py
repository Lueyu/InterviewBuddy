"""Tests for Unified Prompt & Tool Schema Registry (D4)."""
from __future__ import annotations

import copy
import json
import re
from pathlib import Path

import httpx
import pytest
from pydantic import BaseModel
from sqlalchemy import delete, select
from sqlalchemy.ext.asyncio import async_sessionmaker

from model_transport_fixtures import install_model_transport

from app.api.v1.bank import BANK_IMPORT_EXTRACT_SYSTEM
from app.api.v1.exams import DEEP_DIAG_FIX, DEEP_DIAG_SYSTEM
from app.api.v1.memory import MEMORY_EXTRACT_SYSTEM
from app.config import get_settings
from app.platform.i18n.generation import generation_message, with_output_language
from app.models import PrivateModelCall
from app.models.metric import AgentMetric
from app.models.trace import Trace, TraceSpan
from app.ai.llm import adapter as llm
from app.ai.llm import billing as private_model_billing
from app.domains.bank.answer_gen import LLM_SYSTEM
from app.domains.assessment.worker import FILL_BLANK_SEMANTIC_SYSTEM
from app.domains.assessment.exams import LIVE_EXAM_SYSTEM_PROMPT
from app.domains.bank.rewrite import INTERVIEW_REWRITE_SYSTEM
from app.ai.llm.adapter import AgentAdapter, prompt_messages
from app.ai.eval.rubric_judge import JUDGE_SYSTEM, STRICT_JUDGE_SYSTEM
from app.domains.podcast.content import _LANGUAGE_INSTRUCTIONS, _PROMPT as PODCAST_PROMPT
from app.ai.llm.billing import BillingScope
from app.domains.project.prompts import system_prompt as autopilot_system_prompt
from app.ai.llm.prompts import PROMPT_REGISTRY, _cli, canonical_sha256, diff_manifests, messages_system_sha256, resolve_call_fingerprint, tools_schema_sha256
from app.domains.bank.question_generation import QUESTION_DRAFT_SYSTEM
from app.ai.harness.tools import get_study_chat_native_tools
from app.domains.study.blocks import block_prompt
from app.domains.study.interview_workflow import ROLE_INSTRUCTIONS
from app.domains.study.teaching_strategy import teaching_prompt
from app.domains.study.teaching_tools import TEACHING_VISUAL_TOOLS
from app.domains.study.seven_step_teaching import HELP_SYSTEM, TEACH_SYSTEM
from app.ai.telemetry.tracing import start_trace
from app.ai.harness.context.untrusted_envelope import SOURCE_AUTHORITY_CONTRACT

HEX64_RE = re.compile(r"^[0-9a-f]{64}$")
REPO_ROOT = Path(__file__).resolve().parents[2]
FROZEN_MANIFEST_PATH = REPO_ROOT / "docs" / "benchmarks" / "prompt-registry-manifest-20261201.json"

SYNTHETIC_CFG = {
    "provider": "fixture",
    "model": "fixture-d4-model",
    "base_url": "https://fixture.invalid/v1",
    "api_key": "SECRET_KEY",
}


def test_canonical_hashing_and_extractors():
    assert canonical_sha256({"b": 1, "a": [2, {"y": True, "x": "中文"}]}) == canonical_sha256(
        {"a": [2, {"x": "中文", "y": True}], "b": 1}
    )
    assert HEX64_RE.match(canonical_sha256("hello"))

    assert messages_system_sha256([]) is None
    assert messages_system_sha256([{"role": "user", "content": "hi"}]) is None
    h1 = messages_system_sha256([{"role": "system", "content": "sys"}, {"role": "user", "content": "hi"}])
    h2 = messages_system_sha256([{"role": "system", "content": "sys"}, {"role": "user", "content": "other"}])
    assert h1 == h2 == canonical_sha256(["sys"])
    h_multi = messages_system_sha256(
        [{"role": "system", "content": "s1"}, {"role": "user", "content": "u"}, {"role": "system", "content": "s2"}]
    )
    assert h_multi == canonical_sha256(["s1", "s2"])
    assert h_multi != canonical_sha256(["s2", "s1"])

    assert tools_schema_sha256(None) is None
    assert tools_schema_sha256([]) is None
    th = tools_schema_sha256(TEACHING_VISUAL_TOOLS)
    assert th is not None and HEX64_RE.match(th)


def test_all_bundles_resolve_and_match_frozen_manifest():
    live = PROMPT_REGISTRY.snapshot()
    assert live["schema_version"] == 1
    assert live["bundle_count"] == 24
    assert len(live["bundles"]) == 24
    assert HEX64_RE.match(live["manifest_sha256"])

    expected_ids = {
        "study_chat.system",
        "study_chat.visual_tools",
        "study_chat.agent_tools",
        "study_chat.intent_router",
        "study_chat.rolling_summary",
        "study_chat.mock_semantic_signal_v1",
        "study_chat.pinned_facts_extract",
        "judge.strict",
        "judge.open_legacy",
        "judge.fill_blank_semantic",
        "project.autopilot",
        "project.deep_analysis",
        "exam.live_generation",
        "exam.deep_diagnosis",
        "question.draft_generation",
        "answer.reference_gen",
        "podcast.episode",
        "teaching.coach",
        "study_notes.summarize",
        "interview.rewrite",
        "memory.extract",
        "memory.extract_v2",
        "memory.nli_v1",
        "bank.import_extract",
    }
    actual_ids = {b["bundle_id"] for b in live["bundles"]}
    assert actual_ids == expected_ids

    for bundle in live["bundles"]:
        assert HEX64_RE.match(bundle["bundle_sha256"])
        assert bundle["prompt_hashes"], f"{bundle['bundle_id']} has empty prompt_hashes"
        for key, digest in bundle["prompt_hashes"].items():
            assert HEX64_RE.match(digest), f"invalid sha256 for {bundle['bundle_id']}:{key}"
        if bundle["bundle_id"] == "study_chat.system":
            for role, text in ROLE_INSTRUCTIONS.items():
                assert bundle["prompt_hashes"][f"role:{role}"] == canonical_sha256(text)
        if bundle["bundle_id"] == "study_chat.visual_tools":
            assert bundle["tool_schema_sha256"] == tools_schema_sha256(TEACHING_VISUAL_TOOLS)
            assert HEX64_RE.match(bundle["tool_schema_sha256"])
        elif bundle["bundle_id"] == "study_chat.agent_tools":
            assert bundle["tool_schema_sha256"] == tools_schema_sha256(get_study_chat_native_tools())
            assert HEX64_RE.match(bundle["tool_schema_sha256"])
        else:
            assert bundle["tool_schema_sha256"] is None

    assert FROZEN_MANIFEST_PATH.is_file(), f"Missing frozen manifest at {FROZEN_MANIFEST_PATH}"
    frozen = json.loads(FROZEN_MANIFEST_PATH.read_text(encoding="utf-8"))
    diff = diff_manifests(frozen, live)
    assert diff["has_changes"] is False, f"Prompt registry drifted from frozen manifest: {diff}"
    assert live == frozen


def test_auto_recognition_across_production_bundles():
    # 1. STRICT_JUDGE_SYSTEM v3 (raw) & v4 (zh-CN / en)
    for sys_prompt in (
        STRICT_JUDGE_SYSTEM,
        with_output_language(STRICT_JUDGE_SYSTEM, "zh-CN"),
        with_output_language(STRICT_JUDGE_SYSTEM, "en"),
    ):
        fp = resolve_call_fingerprint(prompt_messages(sys_prompt, "payload"))
        assert fp.bundle_id == "judge.strict"
        assert fp.bundle_version == "judge-prompt-v4"
        assert fp.prompt_sha256 == canonical_sha256([sys_prompt])
        assert fp.tool_schema_sha256 is None

    # 2. JUDGE_SYSTEM & FILL_BLANK_SEMANTIC_SYSTEM
    fp_open = resolve_call_fingerprint(prompt_messages(with_output_language(JUDGE_SYSTEM, "zh-CN"), "u"))
    assert (fp_open.bundle_id, fp_open.bundle_version) == ("judge.open_legacy", "judge-open-v1")

    fp_blank = resolve_call_fingerprint(prompt_messages(FILL_BLANK_SEMANTIC_SYSTEM, "u"))
    assert (fp_blank.bundle_id, fp_blank.bundle_version) == ("judge.fill_blank_semantic", "judge-fill-blank-v2")

    # 3. TEACHING_VISUAL_TOOLS standalone / with custom system prompt
    fp_tools_only = resolve_call_fingerprint(
        [{"role": "user", "content": "explain RAG"}],
        tools=TEACHING_VISUAL_TOOLS,
    )
    assert fp_tools_only.bundle_id == "study_chat.visual_tools"
    assert fp_tools_only.bundle_version == "interviewbuddy-visual-tools-v5"
    assert fp_tools_only.prompt_sha256 is None
    assert fp_tools_only.tool_schema_sha256 == tools_schema_sha256(TEACHING_VISUAL_TOOLS)

    fp_tools_custom = resolve_call_fingerprint(
        prompt_messages("Ad-hoc custom tutor instruction", "explain RAG"),
        tools=TEACHING_VISUAL_TOOLS,
    )
    assert fp_tools_custom.bundle_id == "study_chat.visual_tools"
    assert fp_tools_custom.bundle_version == "interviewbuddy-visual-tools-v5"
    assert fp_tools_custom.tool_schema_sha256 == tools_schema_sha256(TEACHING_VISUAL_TOOLS)

    # 4. study_chat dynamic composite system prompt (zh-CN & en, with visual tools)
    for lang in ("zh-CN", "en"):
        composite_study_sys = (
            "\n".join(
                (
                    teaching_prompt("explain", lang),
                    generation_message("study_chat.context_contract", lang),
                    block_prompt("explain", "How does KV cache work?", [], language=lang),
                )
            )
            + "\n\n"
            + generation_message("study_chat.output_language", lang)
        )
        fp_study = resolve_call_fingerprint(
            prompt_messages(composite_study_sys, "How does KV cache work?"),
            tools=TEACHING_VISUAL_TOOLS,
        )
        assert fp_study.bundle_id == "study_chat.system"
        assert fp_study.bundle_version == "study-chat-prompts-v7"
        assert fp_study.tool_schema_sha256 == tools_schema_sha256(TEACHING_VISUAL_TOOLS)

    # 5. LIVE_EXAM_SYSTEM_PROMPT (exact + repair suffix)
    for sys_prompt in (
        LIVE_EXAM_SYSTEM_PROMPT,
        with_output_language(LIVE_EXAM_SYSTEM_PROMPT, "zh-CN"),
        with_output_language(LIVE_EXAM_SYSTEM_PROMPT + "\nIMPORTANT REPAIR INSTRUCTIONS: fix slots", "en"),
    ):
        fp_exam = resolve_call_fingerprint(prompt_messages(sys_prompt, "{}"))
        assert (fp_exam.bundle_id, fp_exam.bundle_version) == ("exam.live_generation", "live-exam-prompts-v5")

    # 6. DEEP_DIAG_SYSTEM & DEEP_DIAG_FIX
    for sys_prompt in (with_output_language(DEEP_DIAG_SYSTEM, "zh-CN"), with_output_language(DEEP_DIAG_FIX, "en")):
        fp_diag = resolve_call_fingerprint(prompt_messages(sys_prompt, "u"))
        assert (fp_diag.bundle_id, fp_diag.bundle_version) == ("exam.deep_diagnosis", "exam-deep-diag-v1")

    # 7. project.autopilot & project.deep_analysis
    fp_auto = resolve_call_fingerprint(prompt_messages(autopilot_system_prompt("analyze_module", "zh-CN"), "{}"))
    assert (fp_auto.bundle_id, fp_auto.bundle_version) == ("project.autopilot", "project-autopilot-prompts-v3")

    deep_sys = with_output_language(
        generation_message("project.deep.system", "en") + "\n" + generation_message("project.deep.final_report", "en"),
        "en",
    )
    fp_deep = resolve_call_fingerprint(prompt_messages(deep_sys, "{}"))
    assert (fp_deep.bundle_id, fp_deep.bundle_version) == ("project.deep_analysis", "project-deep-prompts-v2")

    # 8. Remaining production bundles
    fp_podcast = resolve_call_fingerprint(
        prompt_messages(PODCAST_PROMPT + "\n\n" + _LANGUAGE_INSTRUCTIONS["bilingual"], "{}")
    )
    assert (fp_podcast.bundle_id, fp_podcast.bundle_version) == ("podcast.episode", "podcast-prompts-v2")

    fp_draft = resolve_call_fingerprint(prompt_messages(QUESTION_DRAFT_SYSTEM, "draft"))
    assert (fp_draft.bundle_id, fp_draft.bundle_version) == ("question.draft_generation", "question-draft-prompts-v2")

    ans_sys = with_output_language(
        LLM_SYSTEM + "\n" + SOURCE_AUTHORITY_CONTRACT + "\n历次审核反馈是该能力域的偏好示例", "zh-CN"
    )
    fp_ans = resolve_call_fingerprint(prompt_messages(ans_sys, "q"))
    assert (fp_ans.bundle_id, fp_ans.bundle_version) == ("answer.reference_gen", "answer-gen-prompts-v2")

    for sys_prompt in (with_output_language(TEACH_SYSTEM, "zh-CN"), with_output_language(HELP_SYSTEM, "en")):
        fp_teach = resolve_call_fingerprint(prompt_messages(sys_prompt, "u"))
        assert (fp_teach.bundle_id, fp_teach.bundle_version) == ("teaching.coach", "teaching-prompts-v2")

    from app.domains.study.note_compiler import COMPILER_PROMPT_VERSION, build_compile_system_prompt

    note_sys = build_compile_system_prompt("session", "full", "zh-CN")
    fp_notes = resolve_call_fingerprint(prompt_messages(note_sys, "[]"))
    assert (fp_notes.bundle_id, fp_notes.bundle_version) == ("study_notes.summarize", COMPILER_PROMPT_VERSION)

    fp_rewrite = resolve_call_fingerprint(prompt_messages(with_output_language(INTERVIEW_REWRITE_SYSTEM, "zh-CN"), "{}"))
    assert (fp_rewrite.bundle_id, fp_rewrite.bundle_version) == ("interview.rewrite", "interview-rewrite-prompts-v2")

    fp_mem = resolve_call_fingerprint(prompt_messages(with_output_language(MEMORY_EXTRACT_SYSTEM, "zh-CN"), "{}"))
    assert (fp_mem.bundle_id, fp_mem.bundle_version) == ("memory.extract", "memory-extract-prompts-v2")

    fp_bank = resolve_call_fingerprint(prompt_messages(with_output_language(BANK_IMPORT_EXTRACT_SYSTEM, "zh-CN"), "{}"))
    assert (fp_bank.bundle_id, fp_bank.bundle_version) == ("bank.import_extract", "bank-import-extract-v2")

    # 9. Explicit override & unregistered fallback
    fp_explicit = resolve_call_fingerprint(prompt_messages("arbitrary", "u"), explicit_bundle="judge.strict")
    assert (fp_explicit.bundle_id, fp_explicit.bundle_version) == ("judge.strict", "judge-prompt-v4")

    fp_unreg = resolve_call_fingerprint(prompt_messages("completely unknown system prompt", "u"))
    assert fp_unreg.bundle_id == "unregistered"
    assert fp_unreg.bundle_version == "unregistered"
    assert fp_unreg.prompt_sha256 == canonical_sha256(["completely unknown system prompt"])
    assert fp_unreg.tool_schema_sha256 is None


def _wire_metered_db(monkeypatch, factory):
    import app.db

    monkeypatch.setattr(app.db, "SessionLocal", factory)
    monkeypatch.setattr(private_model_billing, "SessionLocal", factory)
    priced = get_settings().model_copy(
        update={
            "private_llm_daily_budget_cny": "5.0",
            "private_llm_prices": [
                {
                    "provider": SYNTHETIC_CFG["provider"],
                    "base_url": SYNTHETIC_CFG["base_url"],
                    "model": SYNTHETIC_CFG["model"],
                    "input_cny_per_million": "1",
                    "output_cny_per_million": "2",
                }
            ],
        }
    )
    monkeypatch.setattr(private_model_billing, "get_settings", lambda: priced)
    monkeypatch.setattr(llm, "get_settings", lambda: priced)


@pytest.mark.asyncio
async def test_agent_adapter_persists_prompt_lineage_to_metric_and_trace_span(db_session, test_workspace, monkeypatch):
    factory = async_sessionmaker(db_session.bind, expire_on_commit=False, autoflush=False)
    async with factory.begin() as clean_db:
        await clean_db.execute(delete(PrivateModelCall).where(PrivateModelCall.workspace_id == test_workspace.id))
        await clean_db.execute(delete(AgentMetric).where(AgentMetric.workspace_id == test_workspace.id))

    _wire_metered_db(monkeypatch, factory)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp-d4-test",
                "model": SYNTHETIC_CFG["model"],
                "choices": [{"finish_reason": "stop", "message": {"content": '{"answer":"ok"}'}}],
                "usage": {"prompt_tokens": 20, "completion_tokens": 10, "total_tokens": 30},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))

    trace = await start_trace(db_session, test_workspace.id, "d4_lineage", "D4 prompt lineage test")
    adapter = AgentAdapter()

    # Case A: Registered composite study_chat prompt + TEACHING_VISUAL_TOOLS
    study_sys = (
        teaching_prompt("explain", "zh-CN")
        + "\n"
        + generation_message("study_chat.context_contract", "zh-CN")
        + "\n"
        + generation_message("study_chat.output_language", "zh-CN")
    )
    res_study = await adapter.complete(
        prompt_messages(study_sys, "解释 RAG 召回与重排"),
        cfg=SYNTHETIC_CFG,
        tools=TEACHING_VISUAL_TOOLS,
        trace=trace,
        session=db_session,
        span_name="study_chat.d4",
        billing_scope=BillingScope(test_workspace.id, "d4:study"),
    )
    assert res_study.ok
    expected_study_sha = canonical_sha256([study_sys])
    expected_tool_sha = tools_schema_sha256(TEACHING_VISUAL_TOOLS)
    assert res_study.meta["prompt_bundle_version"] == "study-chat-prompts-v7"
    assert res_study.meta["prompt_sha256"] == expected_study_sha
    assert res_study.meta["tool_schema_sha256"] == expected_tool_sha

    # Case B: Unregistered fallback prompt without tools
    unreg_sys = "One-off diagnostic prompt not in registry"
    res_unreg = await adapter.complete(
        prompt_messages(unreg_sys, "ping"),
        cfg=SYNTHETIC_CFG,
        trace=trace,
        session=db_session,
        span_name="unreg.d4",
        billing_scope=BillingScope(test_workspace.id, "d4:unreg"),
    )
    assert res_unreg.ok
    expected_unreg_sha = canonical_sha256([unreg_sys])
    assert res_unreg.meta["prompt_bundle_version"] == "unregistered"
    assert res_unreg.meta["prompt_sha256"] == expected_unreg_sha
    assert "tool_schema_sha256" not in res_unreg.meta

    # Case C: complete_structured propagates explicit prompt_bundle
    class _AnswerOut(BaseModel):
        answer: str

    res_struct = await adapter.complete_structured(
        prompt_messages("Custom structured prompt", "ping"),
        _AnswerOut,
        cfg=SYNTHETIC_CFG,
        trace=trace,
        session=db_session,
        span_name="struct.d4",
        billing_scope=BillingScope(test_workspace.id, "d4:struct"),
        prompt_bundle="judge.strict",
    )
    assert res_struct.ok and res_struct.parsed is not None and res_struct.parsed.answer == "ok"
    assert res_struct.last_result.meta["prompt_bundle_version"] == "judge-prompt-v4"

    await db_session.commit()

    # Verify PostgreSQL AgentMetric rows
    metrics = (
        await db_session.scalars(
            select(AgentMetric).where(AgentMetric.workspace_id == test_workspace.id).order_by(AgentMetric.id)
        )
    ).all()
    by_kind = {m.kind: m for m in metrics}
    assert set(by_kind) >= {"study_chat.d4", "unreg.d4", "struct.d4"}

    assert by_kind["study_chat.d4"].prompt_bundle_version == "study-chat-prompts-v7"
    assert by_kind["study_chat.d4"].prompt_sha256 == expected_study_sha
    assert by_kind["study_chat.d4"].tool_schema_sha256 == expected_tool_sha

    assert by_kind["unreg.d4"].prompt_bundle_version == "unregistered"
    assert by_kind["unreg.d4"].prompt_sha256 == expected_unreg_sha
    assert by_kind["unreg.d4"].tool_schema_sha256 is None

    assert by_kind["struct.d4"].prompt_bundle_version == "judge-prompt-v4"
    assert by_kind["struct.d4"].prompt_sha256 == canonical_sha256(["Custom structured prompt"])
    assert by_kind["struct.d4"].tool_schema_sha256 is None

    # Verify PostgreSQL TraceSpan.detail rows
    spans = (await db_session.scalars(select(TraceSpan).where(TraceSpan.trace_id == trace.id))).all()
    spans_by_name = {s.name: s for s in spans}

    assert spans_by_name["study_chat.d4"].detail["prompt_bundle_version"] == "study-chat-prompts-v7"
    assert spans_by_name["study_chat.d4"].detail["prompt_sha256"] == expected_study_sha
    assert spans_by_name["study_chat.d4"].detail["tool_schema_sha256"] == expected_tool_sha

    assert spans_by_name["unreg.d4"].detail["prompt_bundle_version"] == "unregistered"
    assert spans_by_name["unreg.d4"].detail["prompt_sha256"] == expected_unreg_sha
    assert "tool_schema_sha256" not in spans_by_name["unreg.d4"].detail

    assert spans_by_name["struct.d4"].detail["prompt_bundle_version"] == "judge-prompt-v4"

    # Cleanup workspace metrics/trace rows
    await db_session.execute(delete(AgentMetric).where(AgentMetric.workspace_id == test_workspace.id))
    await db_session.execute(delete(PrivateModelCall).where(PrivateModelCall.workspace_id == test_workspace.id))
    await db_session.execute(delete(Trace).where(Trace.id == trace.id))
    await db_session.commit()


def test_diff_manifests_catches_prompt_and_tool_edits_and_eval_gates(tmp_path):
    base = PROMPT_REGISTRY.snapshot()
    assert diff_manifests(base, base)["has_changes"] is False

    # 1-char prompt edit in judge.strict -> surfaces D1 gate
    head_judge = copy.deepcopy(base)
    judge_bundle = next(b for b in head_judge["bundles"] if b["bundle_id"] == "judge.strict")
    judge_bundle["prompt_hashes"]["raw"] = canonical_sha256(STRICT_JUDGE_SYSTEM + " ")
    judge_bundle["bundle_sha256"] = canonical_sha256(
        {"prompt_hashes": judge_bundle["prompt_hashes"], "tool_schema_sha256": judge_bundle["tool_schema_sha256"]}
    )
    head_judge["manifest_sha256"] = canonical_sha256(head_judge["bundles"])

    d1 = diff_manifests(base, head_judge)
    assert d1["has_changes"] is True
    assert len(d1["changed"]) == 1
    assert d1["changed"][0]["bundle_id"] == "judge.strict"
    assert d1["changed"][0]["changed_prompts"] == ["raw"]
    assert d1["changed"][0]["tool_schema_changed"] is False
    assert d1["required_eval_gates"] == ["D1"]

    # Tool schema edit in study_chat.visual_tools + prompt edit in study_chat.system -> A4 + auto_quality + D1
    head_multi = copy.deepcopy(head_judge)
    tools_bundle = next(b for b in head_multi["bundles"] if b["bundle_id"] == "study_chat.visual_tools")
    mutated_tools = copy.deepcopy(list(TEACHING_VISUAL_TOOLS))
    mutated_tools[0]["function"]["description"] += "."
    tools_bundle["tool_schema_sha256"] = tools_schema_sha256(mutated_tools)
    tools_bundle["bundle_sha256"] = canonical_sha256(
        {"prompt_hashes": tools_bundle["prompt_hashes"], "tool_schema_sha256": tools_bundle["tool_schema_sha256"]}
    )

    chat_bundle = next(b for b in head_multi["bundles"] if b["bundle_id"] == "study_chat.system")
    first_key = sorted(chat_bundle["prompt_hashes"])[0]
    chat_bundle["prompt_hashes"][first_key] = canonical_sha256("1-char-edited-prompt")
    chat_bundle["bundle_sha256"] = canonical_sha256(
        {"prompt_hashes": chat_bundle["prompt_hashes"], "tool_schema_sha256": chat_bundle["tool_schema_sha256"]}
    )
    head_multi["manifest_sha256"] = canonical_sha256(head_multi["bundles"])

    d_multi = diff_manifests(base, head_multi)
    assert d_multi["has_changes"] is True
    changed_by_id = {c["bundle_id"]: c for c in d_multi["changed"]}
    assert set(changed_by_id) == {"judge.strict", "study_chat.system", "study_chat.visual_tools"}
    assert changed_by_id["study_chat.visual_tools"]["tool_schema_changed"] is True
    assert changed_by_id["study_chat.system"]["changed_prompts"] == [first_key]
    assert d_multi["required_eval_gates"] == ["A4", "D1", "auto_quality"]

    # Verify CLI snapshot + diff works end-to-end
    snap_path = tmp_path / "snap.json"
    assert _cli(["snapshot", "--out", str(snap_path)]) == 0
    assert json.loads(snap_path.read_text(encoding="utf-8")) == base
    assert _cli(["diff", "--base", str(snap_path)]) == 0


@pytest.mark.asyncio
async def test_agent_adapter_isolates_fingerprint_lookup_failure(monkeypatch, mock_private_billing):
    from app.ai.llm import prompts as prompt_registry

    def boom(*args, **kwargs):
        raise RuntimeError("boom")

    monkeypatch.setattr(prompt_registry, "resolve_call_fingerprint", boom)

    recorded: list[dict] = []

    async def fake_record(self, **kwargs):
        recorded.append(kwargs)

    monkeypatch.setattr(AgentAdapter, "_record_metric", fake_record)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "id": "resp-d4-fail-open",
                "model": SYNTHETIC_CFG["model"],
                "choices": [{"finish_reason": "stop", "message": {"content": "still ok"}}],
                "usage": {"prompt_tokens": 5, "completion_tokens": 3, "total_tokens": 8},
            },
        )

    install_model_transport(monkeypatch, httpx.MockTransport(handler))

    res = await AgentAdapter().complete(
        prompt_messages(STRICT_JUDGE_SYSTEM, "payload"),
        cfg=SYNTHETIC_CFG,
        tools=TEACHING_VISUAL_TOOLS,
    )
    assert res.ok and res.content == "still ok"
    assert res.meta["prompt_bundle_version"] == "unregistered"
    assert res.meta["prompt_sha256"] is None
    assert "tool_schema_sha256" not in res.meta
    assert recorded[-1]["prompt_bundle_version"] == "unregistered"
    assert recorded[-1]["prompt_sha256"] is None
    assert recorded[-1]["tool_schema_sha256"] is None
