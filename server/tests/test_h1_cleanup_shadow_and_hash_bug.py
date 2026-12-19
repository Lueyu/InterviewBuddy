"""Wave W-H1 regression tests: clustering registry hash path, shadow assembler removal, and unified router role."""
from __future__ import annotations

import importlib
import sys
from pathlib import Path
from types import SimpleNamespace

import pytest
from app.ai.harness.context import refresh_prompt_assembly_snapshot
from app.domains.study import routing_policy
from app.domains.study.chat.channels import _messages_tokens


def test_clustering_prompt_registry_sha256_covers_llm_prompts_registry(tmp_path: Path):
    repo_root = Path(__file__).resolve().parents[2]
    if str(repo_root) not in sys.path:
        sys.path.insert(0, str(repo_root))
    from scripts.eval.judging.clustering import _prompt_registry_sha256

    real_digest = _prompt_registry_sha256(repo_root)
    assert real_digest is not None and len(real_digest) == 64

    # Construct synthetic repo layout matching the real llm/prompts/registry.py path
    reg = tmp_path / "server" / "app" / "ai" / "llm" / "prompts" / "registry.py"
    comp = tmp_path / "server" / "app" / "ai" / "harness" / "context" / "assembler.py"
    reg.parent.mkdir(parents=True, exist_ok=True)
    comp.parent.mkdir(parents=True, exist_ok=True)
    reg.write_bytes(b"PROMPT_V1 = 'alpha'\n")
    comp.write_bytes(b"COMPOSER = 'same'\n")
    digest_before = _prompt_registry_sha256(tmp_path)

    reg.write_bytes(b"PROMPT_V1 = 'beta'\n")
    digest_after = _prompt_registry_sha256(tmp_path)

    assert digest_before is not None and digest_after is not None
    assert digest_before != digest_after, "_prompt_registry_sha256 must change when server/app/ai/llm/prompts/registry.py changes"


def test_shadow_progressive_assembler_is_removed():
    with pytest.raises(ModuleNotFoundError):
        importlib.import_module("app.ai.harness.context.progressive_assembler")
    ctx_pkg = importlib.import_module("app.ai.harness.context")
    assert not hasattr(ctx_pkg, "assemble_progressive_context")


def test_honest_prompt_assembly_snapshot_exact_wire_accounting():
    selected = SimpleNamespace(config={"provider": "openai", "model": "deepseek-v4-flash"})
    messages = [
        {"role": "system", "content": "Base contract.\n<session_memory>\n[Rule] Stay factual.\n</session_memory>"},
        {"role": "user", "content": "Explain write-ahead logging and crash recovery."},
    ]
    tools = [
        {
            "type": "function",
            "function": {
                "name": "code_search_text",
                "description": "Search indexed code.",
                "parameters": {"type": "object", "properties": {"query": {"type": "string"}}},
            },
        }
    ]
    trace: dict = {"agent_role": "coach"}
    snap = refresh_prompt_assembly_snapshot(
        trace,
        messages=messages,
        call_tools=tools,
        selected=selected,
        turn={"action": "explain", "coach": {}, "request_data": {}, "sources": []},
    )
    assert snap is not None
    expected_total = int(_messages_tokens(messages, tools=tools, provider="openai", model="deepseek-v4-flash"))
    assert snap["total_tokens"] == max(expected_total, snap["system_tokens"] + snap["tool_schemas_tokens"])
    assert snap["prefix_cache_tokens"] == snap["system_tokens"] + snap["tool_schemas_tokens"]
    assert snap["history_tokens"] == snap["total_tokens"] - snap["prefix_cache_tokens"]
    assert sum(b["tokens"] for b in snap["layer0_blocks"]) == snap["prefix_cache_tokens"]
    assert [b["kind"] for b in snap["layer0_blocks"]] == ["base_system_prompt", "core_identity_rules", "tool_schemas"]
    assert snap["active_tool_count"] == 1
    assert snap["layer2_available_tools"] == ["code_search_text"]


def test_routing_policy_has_no_duplicate_role_map_and_preserves_project_followup():
    assert not hasattr(routing_policy, "ROLE_BY_ACTION")

    # Canonical role flows through unchanged while tier decision stays deterministic
    intent = routing_policy.tutoring_intent(
        "project",
        "结合我的项目说说怎么实现。",
        None,
        [],
        None,
        False,
        project_id=7,
        canonical_role="resume",
    )
    assert intent.role == "resume"
    assert intent.project_turn is True
    assert intent.preferred_tier == "flash"

    # Followup inherits project_turn via both new project_turn flag and legacy role='project_coach'
    for prior_trace in ({"project_turn": True, "preferred_tier": "strong"}, {"role": "project_coach", "preferred_tier": "strong"}):
        prior = SimpleNamespace(status="completed", project_id=7, action="explain", coach={"trace": prior_trace})
        followup = routing_policy.tutoring_intent(
            "explain",
            "这一步为什么要这样设计？",
            prior,
            [{"provenance": "repository_observation", "path": "app/main.py", "text": "def run(): pass"}],
            None,
            False,
            project_id=7,
            canonical_role="coach",
        )
        assert followup.project_turn is True
        assert followup.role == "coach"
        assert followup.preferred_tier == "strong"
