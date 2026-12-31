"""Regression tests verifying explicit prompt_bundle telemetry tags eliminate unregistered buckets."""
from __future__ import annotations

import ast
import base64
from pathlib import Path
from typing import Any

import pytest

from app.ai.harness.loop.turn_fuse import TurnFuse
from app.ai.harness.subagents.runtime import SubagentCallTelemetry, build_subagent_llm_caller
from app.ai.harness.tools.registry import AgentToolContext
from app.ai.llm.adapter import LLMCallResult, prompt_messages
from app.ai.llm.prompts import PROMPT_REGISTRY, resolve_call_fingerprint
from app.ai.rag.knowledge_indexer import vlm_extract
from app.api.v1.exams import DEEP_DIAG_FIX, DEEP_DIAG_SYSTEM
from app.domains.ingest import screenshot_extract
from app.domains.project import ephemeral_scanner, source_text
from app.domains.study import import_extract, mcp_coach
from app.domains.study.curriculum import author_cloud_runner
from app.domains.study.note_compiler.prompts import build_compile_system_prompt
from app.domains.study.seven_step_teaching import HELP_SYSTEM, TEACH_SYSTEM
from app.platform.i18n.generation import with_output_language

REPO_ROOT = Path(__file__).resolve().parents[2]
_DUMMY_CFG: dict[str, Any] = {
    "provider": "openai_compatible",
    "model": "fixture-telemetry",
    "base_url": "https://fixture.invalid/v1",
    "api_key": "fixture-key",
}
_TINY_PNG = base64.b64decode(
    "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mP8z8BQDwAEhQGAhKmMIQAAAABJRU5ErkJggg=="
)


def _assert_registered_tag(bundle: Any, messages: Any, tools: Any = None, expected: str | None = None) -> None:
    assert isinstance(bundle, str) and bundle.strip(), f"expected non-empty prompt_bundle, got {bundle!r}"
    if expected is not None:
        assert bundle == expected
    fp = PROMPT_REGISTRY.resolve_call_fingerprint(messages, tools=tools, explicit_bundle=bundle)
    assert fp.bundle_id != "unregistered"
    assert fp.bundle_version != "unregistered"
    assert len(fp.bundle_version) <= 80


class _RecordingAdapter:
    def __init__(self, responses: list[LLMCallResult] | None = None) -> None:
        self.calls: list[dict[str, Any]] = []
        self._responses = list(responses or [])

    async def complete(self, messages: Any, **kwargs: Any) -> LLMCallResult:
        self.calls.append({"messages": messages, "kwargs": dict(kwargs)})
        if self._responses:
            return self._responses.pop(0)
        return LLMCallResult(ok=True, content='{"ok": true}', finish_reason="stop", meta={"model": "fixture"})


@pytest.mark.asyncio
async def test_curriculum_author_cloud_runner_emits_prompt_bundle() -> None:
    adapter = _RecordingAdapter()
    fuse = TurnFuse.from_timeout(60.0)
    md_caller = author_cloud_runner._make_adapter_llm_caller(
        adapter,  # type: ignore[arg-type]
        _DUMMY_CFG,
        workspace_id=1,
        task_id=10,
        fuse=fuse,
        prompt_bundle="curriculum_author.markdown",
    )
    await md_caller(prompt_messages("concept markdown system", "write lesson"))
    html_caller = author_cloud_runner._make_adapter_llm_caller(
        adapter,  # type: ignore[arg-type]
        _DUMMY_CFG,
        workspace_id=1,
        task_id=11,
        fuse=fuse,
        allow_length_finish=True,
        prompt_bundle="curriculum_author.html",
    )
    await html_caller(prompt_messages("html explorable system", "write html"))
    assert len(adapter.calls) == 2
    _assert_registered_tag(
        adapter.calls[0]["kwargs"].get("prompt_bundle"),
        adapter.calls[0]["messages"],
        expected="curriculum_author.markdown",
    )
    _assert_registered_tag(
        adapter.calls[1]["kwargs"].get("prompt_bundle"),
        adapter.calls[1]["messages"],
        expected="curriculum_author.html",
    )


def test_curriculum_author_execute_wires_format_specific_bundle() -> None:
    src = (REPO_ROOT / "server/app/domains/study/curriculum/author_cloud_runner.py").read_text(encoding="utf-8")
    tree = ast.parse(src)
    found_bundle_kw = False
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and isinstance(node.func, ast.Name) and node.func.id == "_make_adapter_llm_caller":
            for kw in node.keywords:
                if kw.arg == "prompt_bundle":
                    found_bundle_kw = True
                    rendered = ast.unparse(kw.value)
                    assert "curriculum_author.html" in rendered
                    assert "curriculum_author.markdown" in rendered
    assert found_bundle_kw, "execute_cloud_concept_task must pass prompt_bundle to _make_adapter_llm_caller"


@pytest.mark.asyncio
async def test_subagent_runtime_emits_bounded_subagent_bundle(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ai.harness.subagents import runtime as sub_rt
    from app.ai.llm import adapter as llm_adapter_pkg

    rec = _RecordingAdapter()
    monkeypatch.setattr(llm_adapter_pkg, "AgentAdapter", lambda: rec)

    async def _fake_resolve(_ctx: Any) -> tuple[dict[str, Any], str]:
        return dict(_DUMMY_CFG), "fast"

    monkeypatch.setattr(sub_rt, "resolve_subagent_llm_config", _fake_resolve)
    ctx = AgentToolContext(workspace_id=1, session_id=9, is_owner=True)

    caller = build_subagent_llm_caller(
        ctx,
        lambda: None,
        subagent_name="code_explorer",
        system_prompt="You are a read-only subagent.",
        tools=[],
        telemetry=SubagentCallTelemetry(),
    )
    await caller(prompt_messages("You are a read-only subagent.", "inspect"), None, None, 1)
    _assert_registered_tag(
        rec.calls[0]["kwargs"].get("prompt_bundle"),
        rec.calls[0]["messages"],
        expected="subagent:code_explorer",
    )

    long_caller = build_subagent_llm_caller(
        ctx,
        lambda: None,
        subagent_name="x" * 100,
        system_prompt="You are a read-only subagent.",
        tools=[],
        telemetry=SubagentCallTelemetry(),
    )
    await long_caller(prompt_messages("You are a read-only subagent.", "inspect"), None, None, 1)
    _assert_registered_tag(
        rec.calls[1]["kwargs"].get("prompt_bundle"),
        rec.calls[1]["messages"],
        expected="subagent:" + ("x" * 60),
    )


@pytest.mark.asyncio
async def test_mcp_coach_emits_step_and_final_bundles(monkeypatch: pytest.MonkeyPatch) -> None:
    # Mirror dict-shaped tool_calls (matching test_mcp_policy.py); real ToolCallItem.get bug is tracked separately.
    tc_resp = LLMCallResult(
        ok=True,
        content="",
        tool_calls=(
            {"id": "c1", "type": "function", "function": {"name": "missing_tool", "arguments": "{}"}},
        ),  # type: ignore[arg-type]
        finish_reason="tool_calls",
    )
    final_resp = LLMCallResult(ok=True, content="Final answer", finish_reason="stop")
    rec = _RecordingAdapter([tc_resp, tc_resp, tc_resp, final_resp])
    monkeypatch.setattr(mcp_coach, "AgentAdapter", lambda: rec)
    monkeypatch.setattr(mcp_coach, "compose_mcp_tool_specs", lambda _ctx: [])
    monkeypatch.setattr(mcp_coach, "effective_mcp_scopes", lambda _ctx: set())

    ctx = AgentToolContext(workspace_id=1, session_id=5, is_owner=True, channel="mcp")
    text, _blocks, _props = await mcp_coach._run_llm_coach_loop(
        None,  # type: ignore[arg-type]
        ctx,
        system_prompt="You are InterviewBuddy Coach (channel=mcp).",
        user_message="explain RAG",
        ws=None,  # type: ignore[arg-type]
        cfg=_DUMMY_CFG,
    )
    assert text == "Final answer"
    assert len(rec.calls) == 4
    for call in rec.calls[:3]:
        _assert_registered_tag(call["kwargs"].get("prompt_bundle"), call["messages"], expected="mcp.ask_coach")
    _assert_registered_tag(
        rec.calls[3]["kwargs"].get("prompt_bundle"),
        rec.calls[3]["messages"],
        expected="mcp.ask_coach.final",
    )


@pytest.mark.asyncio
async def test_ingest_and_vlm_and_project_and_import_sites_emit_bundles(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.ai.llm import adapter as llm_adapter_pkg
    from app.ai.llm import model_registry

    rec_shot = _RecordingAdapter([LLMCallResult(ok=True, content='{"lines":["line1"]}', finish_reason="stop")])
    monkeypatch.setattr(screenshot_extract, "AgentAdapter", lambda: rec_shot)
    img = screenshot_extract.ValidatedImage(name="p1.png", raw_bytes=_TINY_PNG, mime="image/png", dimensions=(1, 1))
    await screenshot_extract._call_vision_llm_on_image(img, cfg=_DUMMY_CFG, workspace_id=None, index=0)
    _assert_registered_tag(
        rec_shot.calls[0]["kwargs"].get("prompt_bundle"),
        rec_shot.calls[0]["messages"],
        expected="ingest.screenshot_extract",
    )

    rec_vlm = _RecordingAdapter([LLMCallResult(ok=True, content="# Extracted", finish_reason="stop")])
    await vlm_extract._transcribe_single_image(
        rec_vlm,  # type: ignore[arg-type]
        cfg=_DUMMY_CFG,
        data_url="data:image/png;base64," + base64.b64encode(_TINY_PNG).decode("ascii"),
        prompt_text="transcribe",
        billing_scope=None,
    )
    _assert_registered_tag(
        rec_vlm.calls[0]["kwargs"].get("prompt_bundle"),
        rec_vlm.calls[0]["messages"],
        expected="kb.vlm_extract",
    )

    rec_proj = _RecordingAdapter(
        [
            LLMCallResult(ok=True, content='{"summary":"arch","stack":["Python"]}', finish_reason="stop"),
            LLMCallResult(ok=True, content='{"projects":[{"name":"P1","summary":"s"}]}', finish_reason="stop"),
        ]
    )

    async def _fake_cfg(_ws_id: Any, is_owner: bool = False) -> dict[str, Any]:
        del is_owner
        return dict(_DUMMY_CFG)

    monkeypatch.setattr(llm_adapter_pkg, "AgentAdapter", lambda: rec_proj)
    monkeypatch.setattr(model_registry, "resolve_effective_llm_config", _fake_cfg)
    sample_text = "项目 A：构建了高并发分布式检索与重排序服务，包含向量召回、缓存分层与熔断降级机制，延迟 P95 降至 45ms。" * 2
    await ephemeral_scanner.enrich_dossier_with_llm({"name": "ProjA"}, sample_text, workspace_id=None)
    await source_text.enrich_multi_projects_with_llm(sample_text, [], workspace_id=None, split_multiple=True)
    _assert_registered_tag(
        rec_proj.calls[0]["kwargs"].get("prompt_bundle"),
        rec_proj.calls[0]["messages"],
        expected="project.ephemeral_deep_synthesis",
    )
    _assert_registered_tag(
        rec_proj.calls[1]["kwargs"].get("prompt_bundle"),
        rec_proj.calls[1]["messages"],
        expected="project.multi_source_synthesis",
    )

    rec_imp = _RecordingAdapter(
        [
            LLMCallResult(ok=True, content='{"questions":[{"title":"Q1"}]}', finish_reason="stop"),
            LLMCallResult(ok=True, content='{"questions":[{"title":"Q2"}]}', finish_reason="stop"),
        ]
    )
    monkeypatch.setattr(import_extract, "AgentAdapter", lambda: rec_imp)
    await import_extract.extract_questions_via_vision([("img.png", _TINY_PNG)], cfg=_DUMMY_CFG)
    await import_extract.extract_questions_from_text("1. 解释 KV-Cache 的显存瓶颈和优化策略？", cfg=_DUMMY_CFG)
    _assert_registered_tag(
        rec_imp.calls[0]["kwargs"].get("prompt_bundle"),
        rec_imp.calls[0]["messages"],
        expected="study.import_extract.vision",
    )
    _assert_registered_tag(
        rec_imp.calls[1]["kwargs"].get("prompt_bundle"),
        rec_imp.calls[1]["messages"],
        expected="study.import_extract.text",
    )


def test_settings_probe_calls_emit_probe_bundle_tag() -> None:
    probe_files = (
        REPO_ROOT / "server/app/api/v1/settings_llm.py",
        REPO_ROOT / "server/app/api/v1/settings_local_byok.py",
        REPO_ROOT / "server/app/api/v1/settings_workspace_llm.py",
    )
    for path in probe_files:
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        complete_calls = [
            node
            for node in ast.walk(tree)
            if isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "complete"
        ]
        assert complete_calls, f"expected .complete() call in {path}"
        for call in complete_calls:
            has_direct = any(
                kw.arg == "prompt_bundle"
                and isinstance(kw.value, ast.Constant)
                and kw.value.value == "settings.llm_probe"
                for kw in call.keywords
            )
            has_dict_splat = False
            if not has_direct and any(kw.arg is None for kw in call.keywords):
                for node in ast.walk(tree):
                    if (
                        isinstance(node, ast.Dict)
                        and any(isinstance(k, ast.Constant) and k.value == "prompt_bundle" for k in node.keys)
                        and any(isinstance(v, ast.Constant) and v.value == "settings.llm_probe" for v in node.values)
                    ):
                        has_dict_splat = True
            assert has_direct or has_dict_splat, f"{path}:{call.lineno} missing settings.llm_probe tag"
    _assert_registered_tag("settings.llm_probe", prompt_messages("probe", "OK"), expected="settings.llm_probe")


def test_already_registered_sites_auto_resolve_without_override() -> None:
    for lang in ("zh-CN", "en"):
        assert resolve_call_fingerprint(prompt_messages(with_output_language(DEEP_DIAG_SYSTEM, lang), "u")).bundle_id == "exam.deep_diagnosis"
        assert resolve_call_fingerprint(prompt_messages(with_output_language(DEEP_DIAG_FIX, lang), "u")).bundle_id == "exam.deep_diagnosis"
        assert resolve_call_fingerprint(prompt_messages(with_output_language(TEACH_SYSTEM, lang), "u")).bundle_id == "teaching.coach"
        assert resolve_call_fingerprint(prompt_messages(with_output_language(HELP_SYSTEM, lang), "u")).bundle_id == "teaching.coach"
        for profile in ("session", "curriculum", "voice"):
            for mode in ("full", "incremental", "map", "reduce"):
                sys_p = build_compile_system_prompt(profile, mode, lang)
                assert resolve_call_fingerprint(prompt_messages(sys_p, "u")).bundle_id == "study_notes.summarize"
