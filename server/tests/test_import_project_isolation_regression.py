"""Red->Green regression tests for user feedback fb:msg:1986 (snapshot_id=11):
Do not leak unrelated old-project dossiers, citations, memories (incl. ProjectDecision), or auto_recall links
into a pure new-project import turn, while preserving /repo deep dives, explicit comparisons, normal QA, and Prefix KV-Cache.
"""
from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.harness.context.assembler import compose_context_request
from app.ai.harness.context.auto_recall import build_turn_auto_recall
from app.ai.memory.long_term import budget_assembler, ranking
from app.ai.memory.long_term.taxonomy import CHAT_MEMORY_TYPES
from app.domains.project import plugin as project_plugin
from app.domains.study.chat import turn_memory, turn_sources


class _FakeScalarResult:
    def __init__(self, items: list[object]) -> None:
        self._items = items

    def all(self) -> list[object]:
        return list(self._items)


class _FakeMemoryFilterSession(AsyncSession):
    """In-memory AsyncSession subclass returning controlled MemoryItem & Project rows to exercise REAL ranking/budget filters."""

    def __init__(self, memory_rows: list[object], active_projects: list[tuple[int, str]]) -> None:
        self._memory_rows = memory_rows
        self._active_projects = active_projects

    async def execute(self, stmt, *args, **kwargs):
        sql = str(stmt)
        if "FROM projects" in sql:
            return _FakeScalarResult([(pid, name, None) for pid, name in self._active_projects])
        return _FakeScalarResult([])

    async def scalars(self, stmt, *args, **kwargs):
        sql = str(stmt)
        if "FROM memory_items" in sql:
            return _FakeScalarResult(self._memory_rows)
        return _FakeScalarResult([])


def _make_memory_row(mid: int, mtype: str, content: str, project_id: int | None = None) -> SimpleNamespace:
    now = datetime.now(timezone.utc)
    return SimpleNamespace(
        id=mid,
        workspace_id=1,
        mtype=mtype,
        content=content,
        meta={"project_id": project_id} if project_id is not None else {},
        status="ACTIVE",
        freshness="CURRENT",
        tier="LONG_TERM",
        importance=0.8,
        source="USER",
        expires_at=None,
        confirmed_at=now,
        created_at=now,
        updated_at=now,
        embedding=None,
        slot_key=None,
        supersedes_id=None,
    )


@pytest.mark.asyncio
async def test_real_memory_filters_exclude_project_types_and_project_decision_even_when_project_id_is_set(monkeypatch) -> None:
    """P0-1 & P0-2: both ranking.py and budget_assembler.py must drop ProjectUnderstanding, ProjectIssue, AND ProjectDecision when include_project_memories=False, even if project_id=1."""
    async def _noop_embed(*_a, **_kw):
        return None

    monkeypatch.setattr(ranking, "ensure_memory_embeddings", _noop_embed)

    rows = [
        _make_memory_row(1, "ProjectUnderstanding", "CareerPilot 架构拆解", project_id=1),
        _make_memory_row(2, "ProjectIssue", "CareerPilot 慢查询缺陷", project_id=1),
        _make_memory_row(3, "ProjectDecision", "CareerPilot 选用 HNSW 索引", project_id=1),
        _make_memory_row(4, "ProjectDecision", "未绑定项目的历史项目决策", project_id=None),
        _make_memory_row(5, "ConceptGap", "用户在 RRF 权重调优处有盲区", project_id=None),
    ]
    fake_db = _FakeMemoryFilterSession(rows, active_projects=[(1, "CareerPilot")])

    # 1) pgvector path (ranking.query_workspace_memories_pgvector)
    ranked_isolated = await ranking.query_workspace_memories_pgvector(
        fake_db,
        workspace_id=1,
        query="帮我导入我的新项目",
        mtypes=CHAT_MEMORY_TYPES,
        project_id=1,
        include_project_memories=False,
        limit=10,
    )
    assert [r.id for r in ranked_isolated] == [5], f"Expected only ConceptGap(5), got {[(r.id, r.mtype) for r in ranked_isolated]}"

    # 2) fallback path (budget_assembler.load_eligible_active_memories with empty query)
    fallback_isolated = await budget_assembler.load_eligible_active_memories(
        fake_db,
        workspace_id=1,
        project_id=1,
        query="",
        include_project_memories=False,
    )
    assert [r.id for r in fallback_isolated] == [5], f"Fallback leaked project memories: {[(r.id, r.mtype) for r in fallback_isolated]}"

    # 3) Control: normal turn with project_id=1 & include_project_memories=True retains project memories
    ranked_normal = await ranking.query_workspace_memories_pgvector(
        fake_db,
        workspace_id=1,
        query="CareerPilot 的架构和决策是什么",
        mtypes=CHAT_MEMORY_TYPES,
        project_id=1,
        include_project_memories=True,
        limit=10,
    )
    assert {r.id for r in ranked_normal} >= {1, 2, 3, 5}


@pytest.mark.asyncio
async def test_auto_recall_excludes_project_mid_session_updates_and_one_hop_project_links_when_isolated() -> None:
    """P1-2: exclude_project_context=True must strip old project mid-session deltas and 1-hop project/project_card links."""
    now = datetime.now(timezone.utc)
    sess_start = now - timedelta(minutes=10)

    class _FakeAutoRecallStore:
        async def load_mid_session_memory_updates(self, workspace_id: int, *, since: datetime, limit: int = 32):
            return [
                {
                    "id": 101,
                    "mtype": "ProjectDecision",
                    "content": "CareerPilot 采用 Edge WSS 通道",
                    "source": "user_statement",
                    "tier": "LONG_TERM",
                    "meta": {"project_id": 1},
                    "supersedes_id": None,
                    "updated_at": now,
                    "created_at": now,
                },
                {
                    "id": 102,
                    "mtype": "Preference",
                    "content": "回答请使用简洁中文",
                    "source": "user_statement",
                    "tier": "CORE",
                    "meta": {},
                    "supersedes_id": None,
                    "updated_at": now,
                    "created_at": now,
                },
            ]

        async def expand_one_hop_links(self, workspace_id: int, memory_ids: list[int], *, limit: int = 4):
            return [
                {"entity_kind": "project", "entity_id": "1", "relation": "mentions", "provenance": "knowledge_link", "summary": "CareerPilot"},
                {"entity_kind": "project_card", "entity_id": "9", "relation": "backed_by", "provenance": "knowledge_link", "summary": "CareerPilot: WSS"},
                {"entity_kind": "study_note", "entity_id": "20", "relation": "related", "provenance": "knowledge_link", "summary": "RAG 笔记"},
            ]

        async def load_recent_exam_misses(self, workspace_id: int, *, since: datetime, limit: int = 3):
            return []

    isolated = await build_turn_auto_recall(
        _FakeAutoRecallStore(),
        workspace_id=1,
        query="帮我导入新项目",
        session_created_at=sess_start,
        preloaded_memory_ids=[102],
        exclude_project_context=True,
    )
    assert [u["id"] for u in isolated.mid_session_updates] == [102]
    assert [it["entity_kind"] for it in isolated.linked_items] == ["study_note"]
    assert "CareerPilot" not in isolated.rendered_text

    normal = await build_turn_auto_recall(
        _FakeAutoRecallStore(),
        workspace_id=1,
        query="CareerPilot 下一步怎么改",
        session_created_at=sess_start,
        preloaded_memory_ids=[102],
        exclude_project_context=False,
    )
    assert {u["id"] for u in normal.mid_session_updates} == {101, 102}
    assert any(it["entity_kind"] == "project" for it in normal.linked_items)


async def _async_none(*_a, **_kw):
    return None


@pytest.mark.asyncio
async def test_gather_sources_isolates_pure_new_import_but_preserves_normal_qa_and_repo_deep_dive(monkeypatch) -> None:
    """Verify full _gather_sources contract across (1) pure new-project import, (2) normal QA, and (3) /repo deep dive."""
    captured: list[dict] = []

    @asynccontextmanager
    async def _fake_sub_session(session, *, force_independent: bool = False):
        yield session

    async def _fake_build_layered(sub, workspace_id, **kwargs):
        captured.append({"fn": "memory", "project_id": kwargs.get("project_id"), "include_project_memories": kwargs.get("include_project_memories")})
        return {
            "core_memories": [],
            "recalled_excerpts": [],
            "core_ids": [],
            "recalled_ids": [],
            "all_memory_ids": [],
            "retrieval_meta": {},
        }

    async def _fake_load_dossier(sub, workspace_id, *, project_id=None):
        captured.append({"fn": "dossier", "project_id": project_id})
        return "【项目档案】CareerPilot：旧项目摘要"

    async def _fake_load_voice_cards(sub, workspace_id, *, project_id=None):
        captured.append({"fn": "voice_cards", "project_id": project_id})
        return [{"title": "CareerPilot card"}]

    async def _fake_load_tail(sub, row, question, *, preloaded_memory_ids=None, exclude_project_context=False):
        captured.append({"fn": "tail", "exclude_project_context": exclude_project_context})
        return {"auto_recall_text": "", "auto_recall_updates": [], "retired_habit_notices": []}

    async def _fake_collect_project(sub, workspace_id, skill_ids, project_id, subject, **kwargs):
        captured.append({"fn": "project_evidence", "project_id": project_id})
        return [{"kind": "project_file", "id": 7, "label": "app.py", "text": "code", "provenance": "project"}]

    async def _noop_save(_stage: str) -> None:
        return None

    monkeypatch.setattr(turn_sources, "_readonly_gather_session", _fake_sub_session)
    monkeypatch.setattr(turn_memory, "_readonly_gather_session", _fake_sub_session)
    monkeypatch.setattr(turn_sources, "_load_project_dossier_summary", _fake_load_dossier)
    monkeypatch.setattr("app.domains.study.project_evidence.collect_project_evidence", _fake_collect_project)
    monkeypatch.setattr("app.ai.memory.long_term.build_layered_memory_context", _fake_build_layered)
    monkeypatch.setattr("app.domains.study.coach_contract.load_twin_turn_tail_context", _fake_load_tail)
    monkeypatch.setattr("app.domains.study.voice_companion.load_voice_companion_project_cards", _fake_load_voice_cards)
    monkeypatch.setattr("app.domains.study.voice_companion.load_active_workspace_jd", _async_none)

    row = SimpleNamespace(id=10, workspace_id=1, context={"skill_ids": [], "project_id": 1}, created_at=datetime.now(timezone.utc))
    prior = SimpleNamespace(
        sources=[{"kind": "project_memory", "id": 99, "label": "CareerPilot 旧项目", "text": "旧项目细节", "provenance": "project"}]
    )

    # Case 1: Pure new-project import turn (even with voice_companion=True & stale project_id=1) -> FULLY ISOLATED
    captured.clear()
    import_turn = {
        "row": row,
        "question": "帮我导入我的新项目",
        "action": "explain",
        "project_id": 1,
        "history": [],
        "prior": prior,
        "sources": [],
        "coach": {},
        "is_project_import_turn": True,
        "isolate_new_project_import": True,
        "is_voice_companion": True,
        "project_relevant": True,
        "has_bound_project": True,
        "has_unarchived_projects": True,
        "nl_ambiguous_projects": [],
        "is_owner_ws": False,
        "message_id": 1986,
        "attempt": 1,
    }
    await turn_sources._gather_sources(object(), import_turn, save=_noop_save, timeout=15.0)
    assert not any(c["fn"] in ("dossier", "voice_cards", "project_evidence") for c in captured)
    assert any(c == {"fn": "memory", "project_id": None, "include_project_memories": False} for c in captured)
    assert any(c == {"fn": "tail", "exclude_project_context": True} for c in captured)
    assert not any(s.get("kind", "").startswith("project_") for s in import_turn["sources"])
    assert "project_dossier_summary" not in import_turn

    # Case 2: Normal QA turn -> retains project memories, dossier, prior project citations, and exclude_project_context=False
    captured.clear()
    normal_turn = {
        **import_turn,
        "question": "解释一下这个架构怎么优化",
        "is_project_import_turn": False,
        "isolate_new_project_import": False,
        "is_voice_companion": False,
        "sources": [],
    }
    await turn_sources._gather_sources(object(), normal_turn, save=_noop_save, timeout=15.0)
    assert any(c == {"fn": "dossier", "project_id": 1} for c in captured)
    assert any(c == {"fn": "memory", "project_id": 1, "include_project_memories": True} for c in captured)
    assert any(c == {"fn": "tail", "exclude_project_context": False} for c in captured)
    assert any(s.get("kind") == "project_memory" for s in normal_turn["sources"])
    assert "CareerPilot" in normal_turn.get("project_dossier_summary", "")

    # Case 3: /repo deep dive on existing bound project (is_project_import_turn=True, isolate_new_project_import=False)
    captured.clear()
    repo_deep_dive = {
        **normal_turn,
        "question": "/repo 评估这个项目的 11 维覆盖度",
        "active_skills": ["repo"],
        "is_project_import_turn": True,
        "isolate_new_project_import": False,
        "sources": [],
    }
    await turn_sources._gather_sources(object(), repo_deep_dive, save=_noop_save, timeout=15.0)
    assert any(c["fn"] == "project_evidence" and c["project_id"] == 1 for c in captured)
    assert any(c == {"fn": "dossier", "project_id": 1} for c in captured)
    assert any(c == {"fn": "memory", "project_id": 1, "include_project_memories": True} for c in captured)


def test_assembler_hides_stale_dossier_adds_tail_isolation_note_and_preserves_prefix_kv_cache() -> None:
    """Verify assembler strips stale session dossier on isolated import while keeping system prefix byte-identical."""
    base_row = SimpleNamespace(
        id=10,
        workspace_id=1,
        context={
            "project_dossier_summary": "【项目档案】CareerPilot：旧项目档案",
            "pinned_profile_card": "<profile_card>CareerPilot</profile_card>",
        },
        coach_mode="coach",
    )

    def _compose(isolate: bool, is_import: bool):
        turn = {
            "row": base_row,
            "question": "帮我导入我的项目" if is_import else "继续聊当前项目",
            "action": "explain",
            "project_id": None if isolate else 1,
            "history": [],
            "prior": None,
            "sources": [],
            "coach": {"mode": "auto", "agent_role": "coach"},
            "is_project_import_turn": is_import,
            "isolate_new_project_import": isolate,
            "project_relevant": True,
            "project_dossier_summary": "【项目档案】CareerPilot：旧项目档案",
            "pack_id": "ai-engineering",
            "active_skills": [],
            "pinned_profile_card": "<profile_card>CareerPilot</profile_card>",
        }
        trace: dict = {}
        compose_context_request(turn, trace, "zh-CN")
        return turn

    isolated_turn = _compose(isolate=True, is_import=True)
    normal_turn = _compose(isolate=False, is_import=False)

    assert "project_dossier_summary" not in isolated_turn["request_data"]
    assert "Ignore unrelated existing projects" in isolated_turn["request_data"]["turn_directives"]["project_import_mode"]
    assert "project_dossier_summary" in normal_turn["request_data"]
    # Prefix KV-Cache stability: system messages[0] must remain byte-for-byte identical
    assert isolated_turn["instruction"] == normal_turn["instruction"]


@pytest.mark.asyncio
async def test_import_text_op_updates_study_session_context_project_id(monkeypatch) -> None:
    """P1-3: Non-code text import must switch StudySession.context['project_id'] to the newly imported project."""
    fake_ws = SimpleNamespace(id=1, target_role="AI Agent 工程师")
    fake_sess = SimpleNamespace(id=42, workspace_id=1, context={"project_id": 1})
    new_proj = SimpleNamespace(
        id=88, name="新文本项目", repo_url="", status="READY", summary="摘要",
        profile={}, tech_stack=[], created_at=datetime.now(timezone.utc), updated_at=datetime.now(timezone.utc),
    )

    class _FakeDb:
        async def get(self, cls, pk):
            if cls.__name__ == "Workspace":
                return fake_ws
            if cls.__name__ == "StudySession" and pk == 42:
                return fake_sess
            return None

        async def flush(self):
            return None

    async def _fake_upsert(session, ws, d, **kwargs):
        kwargs["created_ids"].append(88)
        return new_proj, []

    monkeypatch.setattr(project_plugin, "extract_projects_from_text", lambda *_a, **_kw: [{"name": "新文本项目", "provider": "resume"}])
    monkeypatch.setattr(project_plugin, "upsert_scanned_project_and_memories", _fake_upsert)
    monkeypatch.setattr(project_plugin, "_serialize_project", lambda p: {"id": p.id, "name": p.name})

    ctx = SimpleNamespace(workspace_id=1, session_id=42)
    res = await project_plugin.import_text_op(
        _FakeDb(),
        ctx,
        project_plugin.ProjectImportTextArgs(pasted_text="我主导了分布式向量检索系统，QPS 5000，P99 35ms。"),
    )
    assert res["ok"] is True
    assert res["project_id"] == 88
    assert fake_sess.context["project_id"] == 88
    assert fake_sess.context["last_imported_project_id"] == 88


def test_new_project_import_verb_re_distinguishes_import_from_repo_deep_dive() -> None:
    """Shared NEW_PROJECT_IMPORT_VERB_RE must match new-project imports without matching existing-repo deep dives."""
    from app.domains.study.chat.nl_context_resolver import NEW_PROJECT_IMPORT_VERB_RE

    assert NEW_PROJECT_IMPORT_VERB_RE.search("帮我导入我的项目")
    assert NEW_PROJECT_IMPORT_VERB_RE.search("我想添加一个新的仓库")
    assert NEW_PROJECT_IMPORT_VERB_RE.search("请把这段经历入库")
    assert not NEW_PROJECT_IMPORT_VERB_RE.search("/repo 评估这个项目的 11 维覆盖度")
    assert not NEW_PROJECT_IMPORT_VERB_RE.search("重新扫描我的仓库")
    assert not NEW_PROJECT_IMPORT_VERB_RE.search("同步这个项目的最新代码")
