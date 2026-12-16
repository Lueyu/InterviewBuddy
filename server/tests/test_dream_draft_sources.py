"""Draft source boundaries for manual memory maintenance. No model calls or personal data."""
from __future__ import annotations

from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.ai.memory.long_term.dream_induction import build_degraded_dream_drafts, synthesize_dream_drafts_default
from app.models import MemoryItem, Project, ProjectCard


def _adapter(ref):
    draft = SimpleNamespace(
        evidence_ref=ref, title="Factual question", target_skill="Retrieval",
        question_stem="Compare the two components", rubric_hint="Give a reason",
    )
    envelope = SimpleNamespace(
        dream_summary="Summary of the evidence", retest_drafts=[draft],
        podcast_script=SimpleNamespace(model_dump=lambda: {"script_text": "Script from the model"}),
    )
    return SimpleNamespace(active=True, complete_structured=AsyncMock(return_value=SimpleNamespace(
        ok=True, parsed=envelope, usage={"total_tokens": 123},
    )))


async def _project(session, ws, name, *, archived=False):
    project = Project(
        workspace_id=ws.id, name=name, repo_url=f"https://example.invalid/{name}", owner="demo", repo=name,
        status="SUCCESS", archived_at=datetime.now(timezone.utc) if archived else None, last_commit_sha="a" * 40,
    )
    session.add(project)
    await session.flush()
    card = ProjectCard(
        workspace_id=ws.id, project_id=project.id, card_id=name, commit_sha=project.last_commit_sha,
        repo_name=name, summary=f"{name} queue ownership", card_json={}, coverage_json={},
        redaction_report={}, authorship_json={},
    )
    session.add(card)
    await session.flush()
    return card


@pytest.mark.asyncio
async def test_goals_and_retired_projects_are_not_draft_sources(db_session, test_workspace):
    db_session.add(MemoryItem(workspace_id=test_workspace.id, mtype="CareerGoal", content="Private city",
                              status=MemoryItem.STATUS_ACTIVE, freshness="CURRENT"))
    await _project(db_session, test_workspace, "OldWorkspace", archived=True)
    adapter = _adapter("Memory:34")
    result = await synthesize_dream_drafts_default(db_session, test_workspace, llm_adapter=adapter)
    adapter.complete_structured.assert_not_awaited()
    assert result["retest_drafts"] == [] and result["podcast_script"] is None
    assert not result["used_llm"] and result["draft_status"] == "no_evidence"
    assert not build_degraded_dream_drafts([], "2026-12-15")["retest_drafts"]


@pytest.mark.asyncio
@pytest.mark.parametrize("valid", [False, True])
async def test_references_must_exactly_match_current_project_facts(db_session, test_workspace, valid):
    db_session.add(MemoryItem(workspace_id=test_workspace.id, mtype="LearningPreference", content="Private style",
                              status=MemoryItem.STATUS_ACTIVE, freshness="CURRENT"))
    await _project(db_session, test_workspace, "ArchivedRepo", archived=True)
    await _project(db_session, test_workspace, "LiveRepo")
    adapter = _adapter("ProjectCard:LiveRepo" if valid else "Memory:34")
    result = await synthesize_dream_drafts_default(db_session, test_workspace, llm_adapter=adapter)
    assert result["tokens_used"] == 123
    payload = str(adapter.complete_structured.await_args.args[0])
    assert "LiveRepo queue" in payload and "Private style" not in payload and "ArchivedRepo" not in payload
    if valid:
        assert result["retest_drafts"][0]["evidence_ref"] == "ProjectCard:LiveRepo"
        assert result["podcast_script"]["script_text"] == "Script from the model"
    else:
        assert not result["retest_drafts"] and result["podcast_script"] is None
        assert result["draft_status"] == "invalid_reference"


@pytest.mark.asyncio
async def test_assessment_only_prompt_uses_human_skill_labels_and_verified_refs(db_session, test_workspace):
    adapter = _adapter("exam:7:q2")
    spot = {"title": "Cache miss", "detail": "Eviction not addressed", "skill_id": 933777, "evidence_ref": "exam:7:q2"}
    result = await synthesize_dream_drafts_default(db_session, test_workspace, llm_adapter=adapter, weak_spots=[spot])
    payload = str(adapter.complete_structured.await_args.args[0])
    assert result["retest_drafts"][0]["evidence_ref"] == spot["evidence_ref"]
    assert "933777" not in payload and "Cache miss" in payload
    assert not build_degraded_dream_drafts([dict(spot, evidence_ref=None)], "today")["retest_drafts"]


@pytest.mark.asyncio
async def test_reloading_legacy_drafts_does_not_publish_or_mutate_unverified_claims(db_session, test_workspace):
    from app.domains.learning.dream_report import get_latest_dream_report

    old = {"status": "completed", "generation_mode": "llm", "degraded": False, "pregenerated_retest_drafts": [{"evidence_ref": "Memory:1"}],
           "pregenerated_podcast_script": {"title": "Personal preference as a project"}, "consolidated_count": 2}
    test_workspace.preferences = {"dreaming": {"latest_report": old}}
    result = await get_latest_dream_report(db_session, test_workspace)
    assert result["consolidated_count"] == 2 and result["draft_status"] == "invalid_reference"
    assert not result["pregenerated_retest_drafts"] and not result["pregenerated_podcast_script"]
    assert result["degraded"] is True and result["generation_mode"] == "degraded_no_llm"
    assert old["degraded"] is False
    assert old["pregenerated_retest_drafts"] == [{"evidence_ref": "Memory:1"}]
    assert old["pregenerated_podcast_script"]["title"] == "Personal preference as a project"


@pytest.mark.asyncio
@pytest.mark.parametrize(("outcome", "status", "reason", "expected_total"), [
    ("success", "grounded", None, 140),
    ("unsupported", "invalid_reference", "INVALID_DRAFT_REFERENCE", 140),
    ("no_usage", "usage_unavailable", "LLM_USAGE_UNAVAILABLE", 17),
    ("upstream", "unavailable", "LLM_UPSTREAM_UNAVAILABLE", 17),
])
async def test_final_drafts_are_attributed_to_synthesis_not_prior_spend(
    db_session, test_workspace, monkeypatch, outcome, status, reason, expected_total
):
    from app.ai.memory.long_term import dreaming
    from app.domains.learning.dream_report import get_latest_dream_report
    from test_dreaming import _self_hosted_defaults

    monkeypatch.setattr(dreaming, "get_profile_defaults", _self_hosted_defaults)
    await _project(db_session, test_workspace, "Service")
    adapter = _adapter("ProjectCard:Service" if outcome != "unsupported" else "Other:1")
    if outcome == "no_usage":
        adapter.complete_structured.return_value.usage = None
    if outcome == "upstream":
        adapter.complete_structured.side_effect = ConnectionError("no draft")
    adapter.complete = AsyncMock(return_value=SimpleNamespace(ok=True, usage={"total_tokens": 17}))

    async def consolidate(session, workspace, llm_adapter, **kwargs):
        await llm_adapter.complete([])
        return {"updated": False}

    hooks = dreaming.DreamingHooks(induce_agent_md=consolidate)
    result = await dreaming.run_workspace_dream(db_session, test_workspace, force=True, llm_adapter=adapter, hooks=hooks)
    adapter.complete_structured.assert_awaited_once()
    assert result["tokens_used"] == expected_total
    assert result["draft_status"] == status and result["degraded_reason"] == reason
    assert result["degraded"] is bool(reason)
    assert result["generation_mode"] == ("degraded_no_llm" if reason else "llm")
    assert bool(result["pregenerated_retest_drafts"]) is (reason is None)
    assert bool(result["pregenerated_podcast_script"]) is (reason is None)
    stored = await get_latest_dream_report(db_session, test_workspace)
    for field in ("degraded", "generation_mode", "degraded_reason", "tokens_used"):
        assert stored[field] == result[field]


@pytest.mark.asyncio
async def test_unmeasured_success_is_not_one_token_or_authority_for_more_calls():
    from app.ai.memory.long_term import dreaming

    usage = dreaming.DreamBudgetTracker()
    client = SimpleNamespace(active=True, complete=AsyncMock(return_value=SimpleNamespace(ok=True, usage={})))
    adapter = dreaming._BudgetCountingAdapter(client, usage)
    await adapter.complete([])
    assert usage.used == 0 and not usage.can_spend()
    with pytest.raises(dreaming._DreamBudgetExceeded):
        await adapter.complete([])
    client.complete.assert_awaited_once()


@pytest.mark.parametrize(("usage", "expected"), [
    (None, 0), ({}, 0), ({"total_tokens": True}, 0), ({"total_tokens": 0}, 0),
    ({"total_tokens": "3"}, 0), ({"total_tokens": float("inf")}, 0),
    ({"total_tokens": 0, "prompt_tokens": 8, "completion_tokens": 10}, 18),
    ({"total_tokens": 1, "prompt_tokens": 1}, 1),
])
def test_usage_counts_reported_tokens_without_inventing_a_minimum(usage, expected):
    from app.ai.llm.workspace_resolver import extract_usage_total_tokens
    assert extract_usage_total_tokens(usage) == expected
