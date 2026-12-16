from types import SimpleNamespace
import pytest
from app.domains.project import debrief_audit as audit

QA = [{"id": "qa1", "question": "如何实现？", "answer": "我不知道"}]
SN = [{"ref": "memory:1", "base_ref": "memory:1", "kind": "memory", "id": 1, "title": "口述", "excerpt": "使用队列", "keywords": []}]

@pytest.mark.asyncio
async def test_keyless_debrief_is_unassessed(monkeypatch):
    async def resolve(*args, **kwargs):
        return SimpleNamespace(active=False, adapter=None, degraded_reason="NO_ACTIVE_LLM_CREDENTIALS", model_id=None)
    monkeypatch.setattr(audit, "resolve_workspace_llm_adapter", resolve)
    items, prov = await audit.execute_debrief_audit(None, 1, qa_items=QA, snippets=SN)
    assert prov["generation_mode"] == "degraded_no_llm"
    assert items[0]["color"] is None
    assert items[0]["script_90s"] == ""
    assert items[0]["evidence_links"] == []

@pytest.mark.asyncio
@pytest.mark.parametrize("drafts", [
    [{"qa_id": "第1题", "color": "red", "reason": "缺少机制说明", "cited_refs": ["材料2"]}],
    [{"qa_id": "第1题", "color": "red", "reason": "缺少机制说明", "cited_refs": ["memory:1"]}],
    [{"qa_id": "第1题", "color": "yellow", "reason": "缺少机制说明", "cited_refs": []}],
    [{"qa_id": "wrong", "color": "red", "reason": "缺少机制说明", "cited_refs": []}],
    [{"qa_id": "第1题", "color": "red", "reason": "缺少机制说明", "cited_refs": ["memory:999"]}],
    [{"qa_id": "第1题", "color": "red", "reason": "缺少机制说明", "cited_refs": []}]*2,
])
async def test_invalid_ids_or_refs_are_not_repaired(monkeypatch, drafts):
    async def complete(*args, **kwargs):
        return SimpleNamespace(ok=True, parsed=audit._DebriefAuditEnvelope(items=drafts), usage={})
    async def resolve(*args, **kwargs):
        return SimpleNamespace(active=True, adapter=SimpleNamespace(complete_structured=complete), model_id="fixture")
    monkeypatch.setattr(audit, "resolve_workspace_llm_adapter", resolve)
    items, prov = await audit.execute_debrief_audit(None, 1, qa_items=QA, snippets=SN)
    assert items[0]["color"] is None
    assert items[0]["evidence_links"] == []
    assert items[0]["script_90s"] == ""
    assert prov["degraded"] is True

@pytest.mark.asyncio
async def test_valid_llm_retains_exact_refs_and_unknown_usage(monkeypatch):
    seen = []
    async def complete(messages, *args, **kwargs):
        seen.extend(m["content"] for m in messages)
        return SimpleNamespace(ok=True, parsed=audit._DebriefAuditEnvelope(items=[
            {"qa_id": "第1题", "color": "red", "reason": "需补充队列机制", "cited_refs": ["材料1"], "script_90s": ""}
        ]), usage={})
    async def resolve(*args, **kwargs):
        return SimpleNamespace(active=True, adapter=SimpleNamespace(complete_structured=complete), model_id="fixture")
    monkeypatch.setattr(audit, "resolve_workspace_llm_adapter", resolve)
    items, prov = await audit.execute_debrief_audit(None, 1, qa_items=QA, snippets=SN)
    assert "第1题" in seen[-1] and "材料1" in seen[-1]
    assert all(token not in "".join(seen) for token in ("memory:1", "qa1", "missed_flex", "blindspot_or_risk", "solid"))
    assert items[0]["id"] == "qa1"
    assert items[0]["evidence_links"][0]["ref"] == "memory:1"
    assert items[0]["script_90s"] == ""
    assert prov["generation_mode"] == "llm"
    assert prov["tokens_used"] is None
    assert prov["usage_status"] == "unknown"


@pytest.mark.asyncio
async def test_adapter_exception_does_not_create_rule_audit(monkeypatch):
    async def complete(*args, **kwargs):
        raise TimeoutError("controlled transport timeout")
    async def resolve(*args, **kwargs):
        return SimpleNamespace(active=True, adapter=SimpleNamespace(complete_structured=complete), model_id="fixture")
    monkeypatch.setattr(audit, "resolve_workspace_llm_adapter", resolve)
    items, prov = await audit.execute_debrief_audit(None, 1, qa_items=QA, snippets=SN)
    assert items[0]["answer"] == QA[0]["answer"]
    assert items[0]["color"] is None
    assert prov["degraded_reason"] == "LLM_UPSTREAM_UNAVAILABLE"

@pytest.mark.asyncio
async def test_no_key_commit_and_legacy_pending_approval_are_blocked(db_session, test_workspace):
    from app.domains.project import debrief_workflow as dw
    from datetime import datetime, timezone
    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, channel="web")
    imported = await dw.run_debrief_action("import_transcript", db_session, ctx,
        {"transcript": "面试官：如何实现？\n我：我不知道"})
    result = await dw.run_debrief_action("commit", db_session, ctx, {"debrief_id": imported["debrief_id"]})
    assert result["ok"] is False
    feedback = await dw.run_debrief_action("feedback", db_session, ctx,
        {"debrief_id": imported["debrief_id"], "item_id": "legacy", "rating": "accurate"})
    assert feedback["ok"] is False
    with pytest.raises(ValueError, match="历史复盘审批"):
        await dw._commit_debrief_batch(db_session, SimpleNamespace(workspace_id=test_workspace.id,
            arguments_json={"debrief_id": imported["debrief_id"], "selected_items": []}), datetime.now(timezone.utc))


def test_twin_degraded_generation_has_no_template_metrics_or_inferred_anchors():
    from app.domains.project import narratives as n
    dims = {d: [{"ref": "memory:1", "text": "使用队列"}] for d in n.CORE_DIMENSIONS}
    prov = {"generation_mode": "degraded_no_llm", "degraded": True}
    proj = SimpleNamespace(id=1, name="fixture")
    scripts = n._build_degraded_narratives(proj, dims, ["memory:1"], {}, [], prov)
    bank = n._build_degraded_bank_30(proj, dims, {"memory:1"}, prov)
    assert scripts["one_min"]["script"] == ""
    assert scripts["ten_min"]["evidence_refs"] == []
    assert bank["questions"] == []
    assert bank["answerability_rate"] is None
    assert n._ground_refs(["invented"], {"memory:1"}, ["memory:1"], cap=3) == []
