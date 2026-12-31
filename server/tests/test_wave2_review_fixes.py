"""Regression & TDD test suite for the 5 Wave 2 review findings (P0/P1/P2)."""
from __future__ import annotations

import ast
import io
import re
import struct
import zipfile
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx
import pytest
from app.ai.harness.contracts import (
    OpSpec,
    PackContract,
    PolicyPrincipal,
    SettingSpec,
    SkillIndexEntry,
    WorkflowSpec,
)
from app.ai.harness.loop import react_helpers
from app.ai.harness.registry import ensure_plugins_bootstrapped, get_harness_registry
from app.ai.harness.tools import AgentToolContext, approve_tool_invocation
from app.ai.harness.tools.generic.resource_tools import (
    ProposeResourceChangeArgs,
    propose_resource_change_tool,
)
from app.ai.harness.tools.generic.workflow_tool import RunWorkflowArgs, run_workflow_tool
from app.ai.harness.tools.hitl import _HITL_COMMITTERS
from app.api.deps import get_workspace
from app.api.v1 import memory as memory_api
from app.db import get_session
from app.domains.config_control.audit import record_config_audit, undo_config_audit
from app.domains.config_control.plugin import delete_workspace_op
from app.domains.learning.memory_export import execute_memory_import_diff
from app.domains.study import builtin_skills
from app.domains.study.chat import ports as chat_ports
from app.entrypoints import capability_plugins
from app.models import (
    AuthAccount,
    ConfigAuditLog,
    MemoryItem,
    StudySession,
    ToolInvocation,
    User,
    Workspace,
)
from fastapi import FastAPI, HTTPException
from pydantic import BaseModel, ConfigDict
from sqlalchemy import delete, select

SERVER_ROOT = Path(__file__).resolve().parent.parent


def _patch_zip_declared_uncompressed_sizes(raw_zip: bytes, fake_size: int) -> bytes:
    """Forge both local-file and central-directory uncompressed_size headers to simulate a lying Zip bomb."""
    buf = bytearray(raw_zip)
    fake_le = struct.pack("<I", fake_size)
    idx = 0
    while True:
        pos = buf.find(b"PK\x03\x04", idx)
        if pos < 0:
            break
        # Local file header: uncompressed size is 4 bytes at offset +22
        buf[pos + 22 : pos + 26] = fake_le
        idx = pos + 4
    idx = 0
    while True:
        pos = buf.find(b"PK\x01\x02", idx)
        if pos < 0:
            break
        # Central directory header: uncompressed size is 4 bytes at offset +24
        buf[pos + 24 : pos + 28] = fake_le
        idx = pos + 4
    return bytes(buf)


@pytest.mark.asyncio
async def test_f1_workspace_delete_blocks_cross_workspace_cross_tenant_and_slug_mismatch(
    db_session, test_workspace
) -> None:
    capability_plugins.bootstrap_all_plugins(reset=True)

    u_a = User(email=f"ten-a-{uuid4().hex[:6]}@example.com", display_name="TenantA")
    u_b = User(email=f"ten-b-{uuid4().hex[:6]}@example.com", display_name="TenantB")
    db_session.add_all([u_a, u_b])
    await db_session.flush()

    ws_a_primary = Workspace(slug=f"ws-a1-{uuid4().hex[:6]}", name="A1", is_demo=False)
    ws_b_primary = Workspace(slug=f"ws-b1-{uuid4().hex[:6]}", name="B1", is_demo=False)
    db_session.add_all([ws_a_primary, ws_b_primary])
    await db_session.flush()

    acct_a = AuthAccount(
        username=f"ta_{uuid4().hex[:6]}",
        display_name="TenantA",
        user_id=u_a.id,
        workspace_id=ws_a_primary.id,
        is_owner=False,
    )
    acct_b = AuthAccount(
        username=f"tb_{uuid4().hex[:6]}",
        display_name="TenantB",
        user_id=u_b.id,
        workspace_id=ws_b_primary.id,
        is_owner=False,
    )
    db_session.add_all([acct_a, acct_b])
    await db_session.flush()

    ws_a_primary.owner_account_id = acct_a.id
    ws_b_primary.owner_account_id = acct_b.id

    ws_b_secondary = Workspace(
        slug=f"ws-b2-{uuid4().hex[:6]}",
        name="B2 Secondary",
        owner_account_id=acct_b.id,
        is_demo=False,
    )
    db_session.add(ws_b_secondary)
    await db_session.commit()

    ws_a1_id, ws_b1_id, ws_b2_id = ws_a_primary.id, ws_b_primary.id, ws_b_secondary.id
    acct_a_id, acct_b_id = acct_a.id, acct_b.id
    u_a_id, u_b_id = u_a.id, u_b.id
    try:
        # Single-workspace policy: workspace deletion is disabled in both direct handler & resource proposal
        ctx_a = AgentToolContext(workspace_id=ws_a1_id, is_owner=False, account_id=acct_a_id, channel="web")
        with pytest.raises(ValueError):
            await delete_workspace_op(db_session, ctx_a, {"workspace_id": ws_b2_id, "slug": ws_b_secondary.slug})
        assert await db_session.get(Workspace, ws_b2_id) is not None

        ctx_b_on_b2 = AgentToolContext(workspace_id=ws_b2_id, is_owner=False, account_id=acct_b_id, channel="web")
        with pytest.raises(ValueError):
            await delete_workspace_op(db_session, ctx_b_on_b2, {"slug": ws_b_secondary.slug})
        assert await db_session.get(Workspace, ws_b2_id) is not None

        prop = await propose_resource_change_tool(
            db_session,
            ctx_b_on_b2,
            ProposeResourceChangeArgs(kind="workspace", op="delete", params={"slug": ws_b_secondary.slug}),
        )
        assert prop.get("ok") is False or prop.get("status") != "pending_approval"
        assert await db_session.get(Workspace, ws_b2_id) is not None
    finally:
        await db_session.rollback()
        await db_session.execute(delete(AuthAccount).where(AuthAccount.id.in_([acct_a_id, acct_b_id])))
        await db_session.execute(delete(Workspace).where(Workspace.id.in_([ws_a1_id, ws_b1_id, ws_b2_id])))
        await db_session.execute(delete(User).where(User.id.in_([u_a_id, u_b_id])))
        await db_session.commit()


class _WfStepArgs(BaseModel):
    model_config = ConfigDict(extra="forbid")
    topic: str = "rag"


@pytest.mark.asyncio
async def test_f2ab_workflow_op_undo_and_policy_engine_enforcement_on_undo(db_session, test_workspace) -> None:
    reg = get_harness_registry()
    reg.clear()
    try:
        wf_state: dict[str, Any] = {"active_topic": None, "undone_payloads": []}

        async def _wf_start(_session: Any, _ctx: Any, args: _WfStepArgs) -> dict[str, Any]:
            prev = wf_state["active_topic"]
            wf_state["active_topic"] = args.topic
            return {
                "ok": True,
                "summary": f"Started {args.topic}",
                "before": {"prev_topic": prev},
                "after": {"active_topic": args.topic},
            }

        async def _wf_undo(_session: Any, ctx: Any, payload: dict[str, Any]) -> dict[str, Any]:
            wf_state["active_topic"] = payload.get("prev_topic")
            wf_state["undone_payloads"].append((ctx.workspace_id, payload))
            return {"ok": True, "client_effects": [{"type": "workflow_reverted"}]}

        reg.workflows.register(
            WorkflowSpec(
                name="custom_drill",
                description="Undoable workflow test",
                required_pack_capability="cap.drill",
                actions={
                    "start": OpSpec(
                        name="start",
                        args_model=_WfStepArgs,
                        risk="T1",
                        handler=_wf_start,
                        undo=_wf_undo,
                        quota_gated=True,
                    )
                },
            )
        )
        assert reg.workflows.get_op("custom_drill", "start") is not None

        full_pack = PackContract(id="pro_pack", capabilities=frozenset({"cap.drill"}))
        empty_pack = PackContract(id="basic_pack", capabilities=frozenset())
        ctx = AgentToolContext(
            workspace_id=test_workspace.id,
            is_owner=False,
            channel="web",
            pack_contract=full_pack,
        )
        out = await run_workflow_tool(
            db_session,
            ctx,
            RunWorkflowArgs(workflow="custom_drill", action="start", params={"topic": "hnsw"}),
        )
        assert out["ok"] is True and out.get("audit_id")
        await db_session.commit()

        audit_row = await db_session.get(ConfigAuditLog, out["audit_id"])
        assert audit_row is not None
        assert audit_row.before_json.get("_undo_kind") == "workflow_op"
        assert audit_row.before_json.get("_workflow") == "custom_drill"
        assert audit_row.before_json.get("_action") == "start"

        # 1. Quota / spend_fuse_tripped blocks undo of quota_gated workflow via PolicyEngine
        with pytest.raises(HTTPException) as exc_quota:
            await undo_config_audit(
                db_session,
                test_workspace,
                audit_row.id,
                spend_fuse_tripped=True,
                pack=full_pack,
            )
        assert exc_quota.value.status_code == 403

        # 2. Missing required_pack_capability blocks undo via PolicyEngine
        with pytest.raises(HTTPException) as exc_pack:
            await undo_config_audit(
                db_session,
                test_workspace,
                audit_row.id,
                pack=empty_pack,
            )
        assert exc_pack.value.status_code == 403

        # 3. Session readonly write_mode blocks undo via PolicyEngine
        ro_sess = StudySession(
            workspace_id=test_workspace.id,
            title="Readonly Session",
            context={"write_mode": "readonly"},
        )
        db_session.add(ro_sess)
        await db_session.flush()
        audit_row.session_id = ro_sess.id
        await db_session.commit()

        with pytest.raises(HTTPException) as exc_ro_sess:
            await undo_config_audit(db_session, test_workspace, audit_row.id, pack=full_pack)
        assert exc_ro_sess.value.status_code == 403

        # Restore normal session write_mode -> workflow_op undo succeeds!
        ro_sess.context = {"write_mode": "normal"}
        await db_session.commit()

        undone = await undo_config_audit(db_session, test_workspace, audit_row.id, pack=full_pack)
        assert undone["ok"] is True and undone["already_undone"] is False
        assert wf_state["active_topic"] is None
        assert {"type": "workflow_reverted"} in undone["client_effects"]

        # 4. Readonly SettingSpec cannot be undone (PolicyEngine READONLY_FIELD -> 403)
        async def _get_ro(_s: Any, _c: Any) -> float:
            return 3.5

        reg.settings.register(
            SettingSpec(
                path="competency.ro_score",
                scope="workspace",
                value_model=float,
                description="Readonly score",
                risk="T0",
                getter=_get_ro,
                readonly=True,
            )
        )
        ro_audit = await record_config_audit(
            db_session,
            workspace_id=test_workspace.id,
            domain="study",
            action="setting.set:competency.ro_score",
            summary="Fake ro audit",
            before={"_undo_kind": "setting", "path": "competency.ro_score", "value": 2.0},
            after={"path": "competency.ro_score", "value": 3.5},
            undo_supported=True,
        )
        await db_session.commit()
        with pytest.raises(HTTPException) as exc_ro_field:
            await undo_config_audit(db_session, test_workspace, ro_audit.id, is_owner=True)
        assert exc_ro_field.value.status_code == 403
    finally:
        reg.clear()
        capability_plugins.bootstrap_all_plugins(reset=True)


@pytest.mark.asyncio
async def test_f2c_memory_import_diff_routes_through_policy_engine_and_generic_hitl(
    db_session, test_workspace
) -> None:
    capability_plugins.bootstrap_all_plugins(reset=True)
    assert "memory.import_diff" not in _HITL_COMMITTERS

    # 1. Demo workspace is rejected by PolicyEngine (403 DEMO_READ_ONLY)
    demo_p = PolicyPrincipal(is_owner=False, is_demo=True, channel="web", workspace_id=test_workspace.id)
    with pytest.raises(HTTPException) as exc_demo:
        await execute_memory_import_diff(
            db_session,
            test_workspace,
            docs_by_tier={"long_term": "## CareerGoal\n- memory_type: CareerGoal\n\nTarget AI Agent Role\n"},
            principal=demo_p,
        )
    assert exc_demo.value.status_code == 403

    # 2. edit_approval == "required" persists generic propose_resource_change ToolInvocation
    test_workspace.preferences = {**(test_workspace.preferences or {}), "memory": {"edit_approval": "required"}}
    await db_session.commit()

    res = await execute_memory_import_diff(
        db_session,
        test_workspace,
        docs_by_tier={"long_term": "## CareerGoal\n- memory_type: CareerGoal\n\nTarget AI Agent Architect\n"},
    )
    assert res["status"] == "pending_approval"
    inv = await db_session.get(ToolInvocation, res["invocation_id"])
    assert inv is not None
    assert inv.tool_name == "propose_resource_change"
    assert inv.arguments_json["kind"] == "memory"
    assert inv.arguments_json["op"] == "import_diff"
    assert "diff" in inv.arguments_json["params"]

    # PolicyEngine re-evaluates at approval time (readonly session denied!)
    with pytest.raises(HTTPException) as exc_ro_approve:
        await approve_tool_invocation(
            db_session,
            test_workspace.id,
            inv.id,
            channel="web",
            session_write_mode="readonly",
        )
    assert exc_ro_approve.value.status_code == 403

    # Normal Web approval commits via LEARNING_PLUGIN memory.import_diff and writes undoable ConfigAuditLog
    approved = await approve_tool_invocation(db_session, test_workspace.id, inv.id, channel="web")
    assert approved["status"] == ToolInvocation.STATUS_EXECUTED
    audit_id = (approved.get("result") or approved.get("result_json") or {}).get("audit_id") or inv.result_json.get("audit_id")
    assert audit_id is not None

    created_mem = await db_session.scalar(
        select(MemoryItem).where(
            MemoryItem.workspace_id == test_workspace.id,
            MemoryItem.content == "Target AI Agent Architect",
            MemoryItem.status == MemoryItem.STATUS_ACTIVE,
        )
    )
    assert created_mem is not None

    # Undo rolls back the imported memory item
    await undo_config_audit(db_session, test_workspace, int(audit_id), is_owner=True)
    await db_session.refresh(created_mem)
    assert created_mem.status != MemoryItem.STATUS_ACTIVE


@pytest.mark.asyncio
async def test_f3_interface_mismatches_pack_id_skill_index_and_react_outcome(
    db_session, test_workspace, tmp_path: Path, monkeypatch
) -> None:
    capability_plugins.bootstrap_all_plugins(reset=True)

    # 3a. approve_tool_invocation with pack_id when HarnessRegistry has no .packs registry must not raise AttributeError
    test_workspace.preferences = {**(test_workspace.preferences or {}), "memory": {"edit_approval": "required"}}
    await db_session.commit()
    prop = await execute_memory_import_diff(
        db_session,
        test_workspace,
        docs_by_tier={"short_term": "## WorkingFocus\n- memory_type: WorkingFocus\n\nMaster Raft leader lease\n"},
    )
    approved = await approve_tool_invocation(
        db_session,
        test_workspace.id,
        prop["invocation_id"],
        channel="web",
        pack_id="nonexistent_pack_v1",
    )
    assert approved["status"] == ToolInvocation.STATUS_EXECUTED

    # 3b. _compact_skill_index_prompt uses get_harness_registry().skills.all() and does NOT swallow AttributeError
    reg = get_harness_registry()
    custom_md = tmp_path / "custom_probe.md"
    custom_md.write_text("# /custom_probe\nProbe distributed consensus invariants.\n", encoding="utf-8")
    reg.skills.register_entry(
        SkillIndexEntry(
            name="custom_probe",
            title="Custom Consensus Probe",
            description="Probe distributed consensus invariants.",
            plugin_id="test_plugin",
            path=custom_md,
            command="/custom_probe",
        )
    )
    try:
        idx_text = chat_ports._compact_skill_index_prompt("en")
        assert "/custom_probe: Probe distributed consensus invariants." in idx_text
    finally:
        capability_plugins.bootstrap_all_plugins(reset=True)

    class _BrokenSkills:
        def all(self):
            raise AttributeError("broken skills registry")

    monkeypatch.setattr(reg, "skills", _BrokenSkills())
    with pytest.raises(AttributeError):
        chat_ports._compact_skill_index_prompt("zh-CN")

    # 3c. BoundedReActOutcome has no duplicate visual_blocks declaration
    src = Path(react_helpers.__file__).read_text(encoding="utf-8")
    tree = ast.parse(src)
    outcome_cls = next(
        node for node in tree.body if isinstance(node, ast.ClassDef) and node.name == "BoundedReActOutcome"
    )
    field_names = [
        stmt.target.id
        for stmt in outcome_cls.body
        if isinstance(stmt, ast.AnnAssign) and isinstance(stmt.target, ast.Name)
    ]
    assert field_names.count("visual_blocks") == 1


def test_f4_skill_directives_and_prompts_align_with_harness_registry() -> None:
    capability_plugins.bootstrap_all_plugins(reset=True)
    builtin_skills._EVOLVED_DIRECTIVE_CACHE.clear()
    ensure_plugins_bootstrapped()
    reg = get_harness_registry()

    directives_dir = SERVER_ROOT / "app" / "domains" / "study" / "skill_directives"
    md_files = sorted(directives_dir.glob("*.md"))
    assert [p.stem for p in md_files] == [
        "exam",
        "grill",
        "learn",
        "mianjing",
        "pack",
        "plan",
        "review",
        "writing-skills",
    ]

    scan_targets = [
        *md_files,
        SERVER_ROOT / "app" / "ai" / "harness" / "context" / "assembler.py",
        SERVER_ROOT / "app" / "domains" / "study" / "grill_engine.py",
        SERVER_ROOT / "app" / "domains" / "study" / "builtin_skills.py",
    ]

    kw_pat = re.compile(r"""\b(kind|workflow|path)\s*=\s*['"]([^'"]+)['"]""")
    paths_list_pat = re.compile(r"""\bpaths\s*=\s*\[([^\]]+)\]""")
    res_op_pat = re.compile(
        r"""propose_resource_change\(\s*kind\s*=\s*['"]([^'"]+)['"]\s*,\s*op\s*=\s*['"]([^'"]+)['"]"""
    )
    wf_act_pat = re.compile(
        r"""run_workflow\(\s*workflow\s*=\s*['"]([^'"]+)['"]\s*,\s*action\s*=\s*['"]([^'"]+)['"]"""
    )

    errors: list[str] = []
    for fpath in scan_targets:
        txt = fpath.read_text(encoding="utf-8")
        rel = fpath.relative_to(SERVER_ROOT)
        for key, val in kw_pat.findall(txt):
            if key == "workflow":
                if reg.workflows.get(val) is None:
                    errors.append(f"{rel}: unregistered workflow={val!r}")
            elif key == "path":
                if reg.settings.get(val) is None:
                    errors.append(f"{rel}: unregistered setting path={val!r}")
            elif key == "kind":
                if reg.resources.get(val) is None and reg.visuals.resolve(val) is None:
                    errors.append(f"{rel}: unregistered resource/visual kind={val!r}")

        for list_body in paths_list_pat.findall(txt):
            for p_val in re.findall(r"""['"]([^'"]+)['"]""", list_body):
                if reg.settings.get(p_val) is None:
                    errors.append(f"{rel}: unregistered setting in paths=[...]: {p_val!r}")

        for r_kind, op_name in res_op_pat.findall(txt):
            if reg.resources.get_op(r_kind, op_name) is None:
                errors.append(f"{rel}: unregistered resource op {r_kind!r}.{op_name!r}")

        for wf_name, act_name in wf_act_pat.findall(txt):
            if reg.workflows.get_action(wf_name, act_name) is None:
                errors.append(f"{rel}: unregistered workflow action {wf_name!r}.{act_name!r}")

    assert not errors, "Stale registry identifiers found:\n" + "\n".join(errors)


@pytest.mark.asyncio
async def test_f5_memory_import_diff_zip_bomb_and_upload_bounds(
    db_session, test_workspace, monkeypatch
) -> None:
    app = FastAPI()
    app.include_router(memory_api.router, prefix="/api/v1")
    app.dependency_overrides[get_session] = lambda: db_session
    app.dependency_overrides[get_workspace] = lambda: test_workspace
    try:
        async with httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test") as client:
            # 1. Raw upload > 2 MiB -> 413
            oversized_md = b"# Header\n" + (b"a" * (2 * 1024 * 1024 + 64))
            r_big = await client.post(
                "/api/v1/memory/import-diff",
                files={"file": ("core.md", oversized_md, "text/markdown")},
            )
            assert r_big.status_code == 413

            # 2. Zip with > 16 entries -> 413
            many_buf = io.BytesIO()
            with zipfile.ZipFile(many_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                for idx in range(17):
                    zf.writestr(f"note_{idx}.md", "## Preference\nShort\n")
            r_many = await client.post(
                "/api/v1/memory/import-diff",
                files={"file": ("bundle.zip", many_buf.getvalue(), "application/zip")},
            )
            assert r_many.status_code == 413

            # 3. Zip bomb (> 4 MiB uncompressed, tiny compressed upload) -> 413
            bomb_buf = io.BytesIO()
            with zipfile.ZipFile(bomb_buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
                zf.writestr("long_term.md", "## Preference\n" + ("A" * (4 * 1024 * 1024 + 4096)))
            compressed_bomb = bomb_buf.getvalue()
            assert len(compressed_bomb) < 100_000  # tiny upload (<100KB), expands >4MB
            r_bomb = await client.post(
                "/api/v1/memory/import-diff",
                files={"file": ("bomb.zip", compressed_bomb, "application/zip")},
            )
            assert r_bomb.status_code == 413

            # 4a. Binary forged Zip header (ZipInfo.file_size forged to 64 bytes with mismatched CRC) -> rejected cleanly (400/413, never 200/500)
            lying_zip = _patch_zip_declared_uncompressed_sizes(compressed_bomb, fake_size=64)
            with zipfile.ZipFile(io.BytesIO(lying_zip), "r") as check_zf:
                assert check_zf.getinfo("long_term.md").file_size == 64
            r_forged = await client.post(
                "/api/v1/memory/import-diff",
                files={"file": ("forged.zip", lying_zip, "application/zip")},
            )
            assert r_forged.status_code in (400, 413)

            # 4b. Streamed decompression lying ZipInfo.file_size (header claims 64B, stream actually yields > 4 MiB) -> 413
            real_zipfile_cls = zipfile.ZipFile

            class _LyingHeaderZipFile(real_zipfile_cls):
                def infolist(self):
                    infos = super().infolist()
                    for inf in infos:
                        inf.file_size = 64
                    return infos

                def open(self, name, mode="r", pwd=None, *, force_zip64=False):
                    if isinstance(name, zipfile.ZipInfo):
                        true_info = real_zipfile_cls.getinfo(self, name.filename)
                        true_info.file_size = 5 * 1024 * 1024
                        return super().open(true_info, mode=mode, pwd=pwd, force_zip64=force_zip64)
                    return super().open(name, mode=mode, pwd=pwd, force_zip64=force_zip64)

            monkeypatch.setattr(memory_api.zipfile, "ZipFile", _LyingHeaderZipFile)
            r_lying_stream = await client.post(
                "/api/v1/memory/import-diff",
                files={"file": ("lying_stream.zip", compressed_bomb, "application/zip")},
            )
            assert r_lying_stream.status_code == 413
    finally:
        app.dependency_overrides.clear()
