"""Tests for Task C2: Memory Export (profile/memory/*.md zip + AuthoredStore) & Import-Diff."""
from __future__ import annotations

import io
import zipfile
from pathlib import Path

import httpx
import pytest
from fastapi import FastAPI
from sqlalchemy import select

from app.api.deps import get_workspace
from app.api.v1 import memory as memory_api
from app.db import get_session
from app.domains.config_control.audit import undo_config_audit
from app.models import ConfigAuditLog, MemoryItem, ToolInvocation
from app.platform.workspace.authored_store import LocalFileStore

app = FastAPI()
app.include_router(memory_api.router, prefix="/api/v1")


@pytest.mark.asyncio
async def test_memory_export_zip_and_self_hosted_authored_store(db_session, test_workspace, tmp_path: Path, monkeypatch) -> None:
    m_core = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Identity",
        tier="core",
        content="5 years distributed backend & AI Agent engineer",
        source="USER",
        status="ACTIVE",
    )
    m_lt = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="CareerGoal",
        tier="long_term",
        content="Target ByteDance Agent P6",
        source="USER",
        status="ACTIVE",
    )
    m_secret_legacy = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        tier="long_term",
        content="Legacy key note sk-proj-TestLeakSecretKey1234567890",
        source="USER",
        status="ACTIVE",
    )
    db_session.add_all([m_core, m_lt, m_secret_legacy])
    await db_session.commit()

    # Self-hosted mode mirrors to LocalFileStore safely
    monkeypatch.setenv("DEPLOYMENT_PROFILE", "self_hosted")

    local_store = LocalFileStore(tmp_path)
    monkeypatch.setattr(memory_api, "get_authored_store", lambda _session=None: local_store, raising=False)

    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            resp = await client.get("/api/v1/memory/export")
            assert resp.status_code == 200
            assert "zip" in resp.headers.get("content-type", "").lower()

            with zipfile.ZipFile(io.BytesIO(resp.content), "r") as zf:
                names = set(zf.namelist())
                assert "profile/memory/core.md" in names
                assert "profile/memory/long_term.md" in names
                core_md = zf.read("profile/memory/core.md").decode("utf-8")
                lt_md = zf.read("profile/memory/long_term.md").decode("utf-8")

            assert f"memory_id: {m_core.id}" in core_md
            assert "memory_type: Identity" in core_md
            assert "source: USER" in core_md
            assert "created_at:" in core_md
            assert "sk-proj-TestLeakSecretKey1234567890" not in lt_md
            assert "[REDACTED_SECRET:" in lt_md

            # Self-hosted LocalFileStore received mirrored profile/memory/*.md
            on_disk = tmp_path / f"ws-{test_workspace.id}" / "profile" / "memory" / "core.md"
            assert on_disk.is_file()
            assert f"memory_id: {m_core.id}" in on_disk.read_text(encoding="utf-8")
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_memory_import_diff_approval_modes_secret_guard_and_protected_types(db_session, test_workspace) -> None:
    m_pref = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="Preference",
        tier="long_term",
        content="Prefer Python examples",
        source="USER",
        status="ACTIVE",
    )
    m_obs = MemoryItem(
        workspace_id=test_workspace.id,
        mtype="LearningObservation",
        tier="long_term",
        content="System measured RAG score",
        source="SYSTEM",
        status="ACTIVE",
    )
    db_session.add_all([m_pref, m_obs])
    test_workspace.preferences = {**(test_workspace.preferences or {}), "memory": {"edit_approval": "required"}}
    await db_session.commit()

    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Secret rejected with HTTP 400
            sec_resp = await client.post(
                "/api/v1/memory/import-diff",
                json={"tier": "long_term", "markdown": "## Preference\nMy token is sk-proj-SecretImportKey1234567890\n"},
            )
            assert sec_resp.status_code == 400

            # 2. Protected system type rejected
            prot_resp = await client.post(
                "/api/v1/memory/import-diff",
                json={
                    "tier": "long_term",
                    "markdown": f"## [id:{m_obs.id}] LearningObservation\n- memory_id: {m_obs.id}\n\nFake score 5.0\n",
                },
            )
            assert prot_resp.status_code in (400, 403)

            # 3. edit_approval == "required" -> creates ToolInvocation(PENDING_APPROVAL) diff card
            edited_md = (
                f"## [id:{m_pref.id}] Preference\n"
                f"- memory_id: {m_pref.id}\n"
                f"- memory_type: Preference\n\n"
                "Prefer Python and Go distributed systems examples\n\n"
                "## CareerGoal\n"
                "- memory_type: CareerGoal\n\n"
                "Target Shanghai AI Agent Senior role\n"
            )
            req_resp = await client.post(
                "/api/v1/memory/import-diff",
                json={"tier": "long_term", "markdown": edited_md},
            )
            assert req_resp.status_code == 200
            data = req_resp.json()
            assert data["status"] == "pending_approval"
            assert data["invocation_id"] > 0
            assert len(data["diff"]["modified"]) == 1
            assert len(data["diff"]["added"]) == 1
            inv = await db_session.get(ToolInvocation, data["invocation_id"])
            assert inv is not None and inv.status == ToolInvocation.STATUS_PENDING
            assert inv.tool_name == "propose_resource_change"
            assert inv.arguments_json.get("kind") == "memory" and inv.arguments_json.get("op") == "import_diff"
            assert len(inv.summary_json.get("diff_fields") or []) >= 2

            # 4. edit_approval == "auto" -> applies immediately & logs ConfigAuditLog with undo
            test_workspace.preferences = {**(test_workspace.preferences or {}), "memory": {"edit_approval": "auto"}}
            await db_session.commit()

            auto_md = (
                f"## [id:{m_pref.id}] Preference\n"
                f"- memory_id: {m_pref.id}\n"
                f"- memory_type: Preference\n\n"
                "Prefer concise Rust & Python examples\n"
            )
            auto_resp = await client.post(
                "/api/v1/memory/import-diff",
                json={"tier": "long_term", "markdown": auto_md},
            )
            assert auto_resp.status_code == 200
            auto_data = auto_resp.json()
            assert auto_data["applied"] is True
            assert auto_data["audit_id"] > 0

            await db_session.refresh(m_pref)
            assert m_pref.status == MemoryItem.STATUS_SUPERSEDED

            audit_row = await db_session.scalar(
                select(ConfigAuditLog).where(ConfigAuditLog.id == auto_data["audit_id"])
            )
            assert audit_row is not None and audit_row.undo_supported is True

            await undo_config_audit(db_session, test_workspace, audit_row.id)
            await db_session.refresh(m_pref)
            assert m_pref.status == MemoryItem.STATUS_ACTIVE
    finally:
        app.dependency_overrides.clear()


@pytest.mark.asyncio
async def test_markdown_round_trip_keeps_the_tail_and_rejects_ambiguous_removal(db_session, test_workspace):
    from fastapi import HTTPException
    from app.domains.learning.memory_export import build_memory_export_files, compute_memory_import_diff

    content = "一次检索的验证必须同时检查召回和归属。" * 43 + "末尾验证标记。"
    row = MemoryItem(workspace_id=test_workspace.id, mtype="Preference", tier="long_term",
                     content=content, source="USER", status="ACTIVE")
    db_session.add(row)
    await db_session.flush()
    doc = build_memory_export_files([row])["profile/memory/long_term.md"]

    async def changes(text):
        return await compute_memory_import_diff(db_session, test_workspace, docs_by_tier={"long_term": text})

    assert not (await changes(doc))["modified"]
    edited = await changes(doc.replace("末尾验证标记", "另一份验证标记"))
    assert edited["modified"][0]["after_content"].endswith("另一份验证标记。")
    for malformed in ("这是普通的学习笔记，并非记忆导出文件", doc + doc, doc + "非常详细。" * 500):
        with pytest.raises(HTTPException) as err:
            await changes(malformed)
        assert err.value.status_code in {400, 409, 422}
    assert row.status == "ACTIVE" and row.content == content


@pytest.mark.asyncio
async def test_markdown_same_item_never_becomes_a_new_record_in_undo(db_session, test_workspace):
    from app.domains.learning.memory_changes import apply_memory_import_diff

    old = MemoryItem(workspace_id=test_workspace.id, mtype="Preference", tier="long_term",
                     content="偏爱逐条验证每个指标。", source="USER", status="ACTIVE")
    db_session.add(old)
    await db_session.flush()
    change = {"added": [{"mtype": "Preference", "content": old.content, "tier": old.tier}]}
    before = (old.revision, old.mention_count)
    result = await apply_memory_import_diff(db_session, test_workspace.id, change)
    assert result["steps"] == []
    assert (old.revision, old.mention_count) == before and old.status == "ACTIVE"


@pytest.mark.asyncio
async def test_markdown_approval_revalidates_target_and_rolls_back_invalid_batch(db_session, test_workspace):
    from fastapi import HTTPException
    from app.domains.learning.memory_changes import apply_memory_import_diff

    old = MemoryItem(workspace_id=test_workspace.id, mtype="Preference", tier="long_term",
                     content="偏爱逐条验证每个指标。", source="USER", status="ACTIVE")
    db_session.add(old)
    await db_session.flush()
    change = {"modified": [{"memory_id": old.id, "mtype": old.mtype, "before_content": old.content,
                           "after_content": "偏爱图表和实证。", "before_tier": old.tier, "tier": old.tier}],
              "added": [{"mtype": "Preference", "content": "收到", "tier": old.tier}]}
    with pytest.raises((HTTPException, ValueError)):
        await apply_memory_import_diff(db_session, test_workspace.id, change)
    await db_session.refresh(old)
    assert old.status == "ACTIVE"
    change["modified"][0]["before_content"] = "过期内容"
    change["added"] = []
    with pytest.raises((HTTPException, ValueError)):
        await apply_memory_import_diff(db_session, test_workspace.id, change)
    await db_session.refresh(old)
    assert old.status == "ACTIVE"


@pytest.mark.asyncio
async def test_undo_import_cannot_discard_a_later_pin(db_session, test_workspace):
    from types import SimpleNamespace

    from fastapi import HTTPException
    from app.domains.learning.memory_changes import apply_memory_import_diff, undo_memory_import_diff

    diff = {"added": [{"mtype": "EpisodicNote", "content": "本周复盘混合检索的案例", "tier": "long_term"}]}
    result = await apply_memory_import_diff(db_session, test_workspace.id, diff)
    assert result["counts"] == {"added": 1, "modified": 0, "removed": 0}
    created_id = result["steps"][0]["before"]["created_id"]
    await memory_api.patch_memory(
        created_id, memory_api.PatchMemoryReq(tier="core"), ws=test_workspace, session=db_session,
    )
    with pytest.raises(HTTPException) as exc:
        await undo_memory_import_diff(db_session, SimpleNamespace(workspace_id=test_workspace.id), result)
    assert exc.value.status_code == 409
    saved = await db_session.get(MemoryItem, created_id)
    assert saved.status == "ACTIVE" and saved.tier == "core"
