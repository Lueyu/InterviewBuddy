"""Slice 3 unit tests: tech-tutor v3 explorable HTML quality gates & on-demand exam-gap patching."""
from __future__ import annotations

from types import SimpleNamespace
from typing import Any
import pytest
from fastapi import HTTPException

from codekit.curriculum_html_author import (
    HTML_EXPLORABLE_SYSTEM_PROMPT,
    build_html_task_pack_markdown,
)
from codekit.curriculum_html_shell import (
    assemble_explorable_html_from_spec,
    validate_explorable_lesson,
)
from app.domains.study.curriculum.patch_service import (
    build_exam_gap_patch_plan,
    create_exam_gap_patch_task,
)


def _base_valid_spec(*, extra_body: str = "") -> dict:
    return {
        "title": "05A Prefix KV-Cache 与 4-Zone 布局",
        "brand_mark": "05A · KV-CACHE",
        "kicker": "CONTEXT ENGINEERING",
        "lead": "用交互沙盒直观看到为什么一处前缀变动会让整条 KV-Cache 失效，并掌握 4 块面试答题骨架。",
        "hero_metrics": [
            {"value": "91.8%", "label": "[项目实证] Prefix KV-Cache 命中率", "tone": "good"},
        ],
        "sections": [
            {
                "id": "act-1",
                "nav_label": "01 底层直觉",
                "kicker": "ACT 01",
                "title": "为什么前缀改一个字就整段重算",
                "body_html": (
                    "<p>大模型推理引擎按块前缀哈希复用历史 KV 状态，只要靠前的块发生字节级漂移，其后全部块都无法命中缓存，只能重新执行 Prefill 计算，导致首字延迟和输入成本同步飙升。</p>"
                    "<div class='stage'><div class='controls'><button id='btn1' class='ctrl-btn'>切换漂移</button></div></div>"
                    + extra_body
                ),
            },
            {
                "id": "act-2",
                "nav_label": "02 排障与口述",
                "kicker": "ACT 02",
                "title": "分层排障与 30 秒四块口述骨架",
                "body_html": (
                    "<p>线上命中率下跌时先对齐近期变更时间线并回滚动态前缀注入，再沿工具定义稳定性、前缀哈希、多租户隔离与缓存 TTL 四层逐级定位，并用 CI 快照测试防止回归。</p>"
                    "<table class='kv-table'><tr><th>代价</th><th>为何划算</th><th>推翻条件</th></tr>"
                    "<tr><td>工具列表固定</td><td>锁死前缀保 90%+ 命中</td><td>工具超 50 个且冷启动占主导</td></tr></table>"
                ),
            },
        ],
        "source_anchors": ["上下文装配层：server/app/ai/harness/context/assembler.py"],
        "interactive_script": "(function(){ var b = document.getElementById('btn1'); if (b) { b.addEventListener('click', function(){ b.classList.toggle('active'); }); } })();",
        "cards": [
            {
                "external_card_key": "kv_prefix_invalidation",
                "question": "为什么把时间戳塞进系统提示词会导致多轮缓存崩盘？",
                "answer": "前缀哈希在首块分叉，后续全量重算；应将动态状态移至尾部动态注脚。",
                "knowledge_point": "Prefix KV-Cache 失效边界",
                "card_kind": "failure_mode",
                "requires_dimensions": ["mechanism", "tradeoffs_or_cost"],
            },
            {
                "external_card_key": "kv_4block_pitch",
                "question": "如何用四块骨架回答线上缓存命中率骤降？",
                "answer": "先止血对齐变更、四层归因、给隔离键与回本公式、补 hit_rate 埋点与 CI 门禁。",
                "knowledge_point": "分层排障与防复发",
                "card_kind": "tradeoff",
                "requires_dimensions": ["mechanism", "verified_metrics_or_bounds"],
            },
        ],
    }


def test_v3_explorable_validator_blocks_left_strip_and_decorative_emoji() -> None:
    clean_html = assemble_explorable_html_from_spec(_base_valid_spec())
    val_clean = validate_explorable_lesson({
        "body_html": clean_html,
        "cards": _base_valid_spec()["cards"],
    })
    assert val_clean["ok"] is True, val_clean["errors"]

    left_strip_html = assemble_explorable_html_from_spec(
        _base_valid_spec(extra_body="<div style='border-left: 3px solid #274C77; padding-left: 10px;'>note</div>")
    )
    val_left = validate_explorable_lesson({"body_html": left_strip_html, "cards": _base_valid_spec()["cards"]})
    assert val_left["ok"] is False
    assert any("HTML_FORBIDDEN_LEFT_STRIP" in e for e in val_left["errors"])

    inset_strip_html = assemble_explorable_html_from_spec(
        _base_valid_spec(extra_body="<div style='box-shadow: inset 4px 0 0 #274C77;'>note</div>")
    )
    val_inset = validate_explorable_lesson({"body_html": inset_strip_html, "cards": _base_valid_spec()["cards"]})
    assert val_inset["ok"] is False
    assert any("HTML_FORBIDDEN_LEFT_STRIP" in e for e in val_inset["errors"])

    trailing_inset_html = assemble_explorable_html_from_spec(
        _base_valid_spec(extra_body="<div style='box-shadow: 0.25rem 0px 0px #274C77 inset;'>note</div>")
    )
    val_trailing = validate_explorable_lesson({"body_html": trailing_inset_html, "cards": _base_valid_spec()["cards"]})
    assert val_trailing["ok"] is False
    assert any("HTML_FORBIDDEN_LEFT_STRIP" in e for e in val_trailing["errors"])

    leading_frac_inset_html = assemble_explorable_html_from_spec(
        _base_valid_spec(extra_body="<div style='box-shadow: inset 0.25rem 0 0 #274C77;'>note</div>")
    )
    val_frac = validate_explorable_lesson({"body_html": leading_frac_inset_html, "cards": _base_valid_spec()["cards"]})
    assert val_frac["ok"] is False
    assert any("HTML_FORBIDDEN_LEFT_STRIP" in e for e in val_frac["errors"])

    emoji_html = assemble_explorable_html_from_spec(
        _base_valid_spec(extra_body="<p>🔥 重点结论与排查清单</p>")
    )
    val_emoji = validate_explorable_lesson({"body_html": emoji_html, "cards": _base_valid_spec()["cards"]})
    assert val_emoji["ok"] is False
    assert any("HTML_FORBIDDEN_EMOJI" in e for e in val_emoji["errors"])


def test_v3_prompts_and_task_pack_include_five_acts_and_editorial_bans() -> None:
    assert "border-left" in HTML_EXPLORABLE_SYSTEM_PROMPT
    assert "Emoji" in HTML_EXPLORABLE_SYSTEM_PROMPT
    assert "30 秒四块口述骨架" in HTML_EXPLORABLE_SYSTEM_PROMPT
    assert "note_exam_gaps" in HTML_EXPLORABLE_SYSTEM_PROMPT

    pack_md = build_html_task_pack_markdown({
        "task_id": 9,
        "mode": "update",
        "topic": "05A Prefix KV-Cache",
        "external_key": "05a_kv",
    })
    assert "tech-tutor v3" in pack_md
    assert "border-left" in pack_md
    assert "Emoji" in pack_md


@pytest.mark.asyncio
async def test_build_exam_gap_patch_plan_selects_runner_and_rejects_zero_gaps(monkeypatch) -> None:
    concept_note = SimpleNamespace(
        id=7,
        workspace_id=1,
        kind="curriculum",
        title="05A Prefix KV-Cache",
        source_repo=None,
        current_version_id=70,
    )
    concept_ver = SimpleNamespace(id=70, content_format="html_explorable")

    class _FakeDb:
        def __init__(self, note, ver):
            self._note = note
            self._ver = ver

        async def scalar(self, _stmt):
            return self._note

        async def get(self, _cls, _pk):
            return self._ver

    class _FakeHub:
        def __init__(self, online: bool):
            self._online = online

        def get_workspace_live_telemetry(self, _ws_id: int):
            return {"online_wss": self._online}

    async def _summary_with_gaps(_db, _ws_id, _note_id):
        return {
            "latest_completed_exam": {"exam_id": 35, "phase": "post", "score": 52.0},
            "hake_gain": 0.4,
            "zero_rubric_holes": 1,
            "latest_gaps": [
                {
                    "exam_id": 35,
                    "phase": "post",
                    "order_no": 2,
                    "question_title": "Cache drop troubleshooting",
                    "verdict": "PARTIAL",
                    "points": 2.0,
                    "max_points": 5.0,
                    "missed_points": ["Missing rollback-first step"],
                    "zero_criteria": ["Observability & CI guard"],
                    "critical_errors": ["Timestamp inside system prompt"],
                    "advice": "Drill 4-block skeleton",
                }
            ],
        }

    monkeypatch.setattr("app.domains.study.curriculum.patch_service.build_note_mastery_loop_summary", _summary_with_gaps)
    monkeypatch.setattr("app.domains.study.curriculum.patch_service.get_edge_ws_hub", lambda: _FakeHub(online=False))

    plan = await build_exam_gap_patch_plan(_FakeDb(concept_note, concept_ver), 1, 7)  # type: ignore[arg-type]
    assert plan["recommended_runner_type"] == "cloud_concept"
    assert plan["content_format"] == "html_explorable"
    assert plan["gap_count"] == 1
    assert "0分漏块: Observability & CI guard" in plan["user_instructions"]
    assert "致命误区: Timestamp inside system prompt" in plan["user_instructions"]

    # Repo-backed note offline must fall back to task_pack (never cloud_concept)
    repo_note = SimpleNamespace(**{**concept_note.__dict__, "source_repo": "my-agent-repo"})
    plan_repo = await build_exam_gap_patch_plan(_FakeDb(repo_note, concept_ver), 1, 7)  # type: ignore[arg-type]
    assert plan_repo["recommended_runner_type"] == "task_pack"

    # Zero gaps MUST fail closed with 409 (never burn LLM tokens needlessly)
    async def _summary_no_gaps(_db, _ws_id, _note_id):
        return {
            "latest_completed_exam": {"exam_id": 36, "phase": "post", "score": 96.0},
            "hake_gain": 0.9,
            "zero_rubric_holes": 0,
            "latest_gaps": [],
        }

    monkeypatch.setattr("app.domains.study.curriculum.patch_service.build_note_mastery_loop_summary", _summary_no_gaps)
    with pytest.raises(HTTPException) as exc_info:
        await build_exam_gap_patch_plan(_FakeDb(concept_note, concept_ver), 1, 7)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_create_exam_gap_patch_task_delegates_to_update_author_task(monkeypatch) -> None:
    captured: dict = {}

    async def _fake_plan(_db, _ws_id, _note_id, **_kwargs):
        return {
            "note_id": 7,
            "content_format": "html_explorable",
            "recommended_runner_type": "cloud_concept",
            "exam_id": 35,
            "exam_phase": "post",
            "exam_score": 52.0,
            "zero_rubric_holes": 1,
            "gap_count": 2,
            "user_instructions": "Patch gaps from Exam #35",
        }

    async def _fake_create_author_task(_db, _ws, **kwargs):
        captured.update(kwargs)
        return {"ok": True, "task": {"task_id": 88, "mode": kwargs["mode"]}}

    monkeypatch.setattr("app.domains.study.curriculum.patch_service.build_exam_gap_patch_plan", _fake_plan)
    monkeypatch.setattr("app.domains.study.curriculum.patch_service.create_author_task", _fake_create_author_task)

    ws = SimpleNamespace(id=1, slug="personal", is_demo=False)
    out = await create_exam_gap_patch_task(None, ws, 7)  # type: ignore[arg-type]
    assert out["task"]["task"]["task_id"] == 88
    assert captured["mode"] == "update"
    assert captured["content_format"] == "html_explorable"
    assert captured["runner_type"] == "cloud_concept"
    assert captured["note_id"] == 7

    # Demo workspace MUST be rejected with 403 before touching patch plan / gaps
    demo_ws = SimpleNamespace(id=2, slug="demo", is_demo=True)
    with pytest.raises(HTTPException) as demo_exc:
        await create_exam_gap_patch_task(None, demo_ws, 99999)  # type: ignore[arg-type]
    assert demo_exc.value.status_code == 403


@pytest.mark.asyncio
async def test_build_patch_plan_explicit_unscored_exam_returns_409(monkeypatch) -> None:
    concept_note = SimpleNamespace(
        id=7,
        workspace_id=1,
        kind="curriculum",
        title="05A Prefix KV-Cache",
        source_repo=None,
        current_version_id=70,
    )
    concept_ver = SimpleNamespace(id=70, content_format="html_explorable")
    unscored_exam = SimpleNamespace(id=99, status="COMPLETED", score=None, exam_phase="post", questions=[])

    class _FakeDb:
        def __init__(self):
            self._calls = 0

        async def scalar(self, _stmt):
            self._calls += 1
            return concept_note if self._calls == 1 else unscored_exam

        async def get(self, _cls, _pk):
            return concept_ver

    async def _empty_summary(_db, _ws_id, _note_id):
        return {"latest_completed_exam": None, "hake_gain": None, "zero_rubric_holes": 0, "latest_gaps": []}

    monkeypatch.setattr("app.domains.study.curriculum.patch_service.build_note_mastery_loop_summary", _empty_summary)
    with pytest.raises(HTTPException) as exc_info:
        await build_exam_gap_patch_plan(_FakeDb(), 1, 7, exam_id=99)  # type: ignore[arg-type]
    assert exc_info.value.status_code == 409


@pytest.mark.asyncio
async def test_cloud_concept_create_author_task_ignores_dirty_source_repo(monkeypatch) -> None:
    from app.domains.study.curriculum.author_service import create_author_task

    added: list[Any] = []

    class _FakeDb:
        def add(self, obj):
            added.append(obj)

        async def commit(self):
            return None

        async def refresh(self, obj):
            obj.id = 123

    async def _fake_load(_db, _ws_id, **_kwargs):
        return (
            SimpleNamespace(
                id=7,
                external_key="05a_kv",
                title="05A Prefix KV-Cache",
                domain_id="d1",
                topic_id="05a_kv",
                order_no=1,
                source_repo=None,
            ),
            {"content_format": "html_explorable", "body_markdown": "old", "cards": []},
        )

    async def _fake_pers(*_args, **_kwargs):
        return {}

    monkeypatch.setattr("app.domains.study.curriculum.author_service._load_existing_lesson_dict", _fake_load)
    monkeypatch.setattr("app.domains.study.curriculum.author_service.build_learner_personalization_packet", _fake_pers)
    monkeypatch.setattr(
        "app.domains.study.curriculum.author_service.get_edge_ws_hub",
        lambda: SimpleNamespace(get_workspace_live_telemetry=lambda _ws: {"online_wss": True}),
    )
    monkeypatch.setattr(
        "app.domains.study.curriculum.author_service.schedule_cloud_concept_task",
        lambda *_args, **_kwargs: None,
    )
    monkeypatch.setattr(
        "app.domains.study.curriculum.author_service.serialize_author_task",
        lambda task: {"task_id": task.id, "source_repo": task.source_repo},
    )

    ws = SimpleNamespace(id=1, slug="personal", is_demo=False)
    res = await create_author_task(
        _FakeDb(),  # type: ignore[arg-type]
        ws,  # type: ignore[arg-type]
        mode="update",
        content_format="html_explorable",
        topic="05A Prefix KV-Cache",
        note_id=7,
        source_repo="dirty-local-repo",
        runner_type="cloud_concept",
        auto_dispatch=False,
    )
    assert res["ok"] is True
    assert added and added[0].source_repo is None


@pytest.mark.asyncio
async def test_html_explorable_update_mode_passes_existing_card_keys_to_llm() -> None:
    import json
    from codekit.curriculum_author_engine import AuthorLlmReply
    from codekit.curriculum_html_author import author_html_explorable_lesson

    captured_prompts: list[str] = []

    async def _fake_llm(msgs: list[dict], _max_tok: int) -> AuthorLlmReply:
        captured_prompts.append(str(msgs[-1].get("content") or ""))
        return AuthorLlmReply(ok=True, content=json.dumps(_base_valid_spec(), ensure_ascii=False), tokens_used=120)

    out = await author_html_explorable_lesson(
        llm_caller=_fake_llm,
        mode="update",
        topic="05A Prefix KV-Cache",
        external_key="05a_kv",
        existing_lesson={
            "title": "05A Prefix KV-Cache",
            "body_markdown": "Old summary",
            "cards": [{"external_card_key": "kv_prefix_invalidation"}, {"external_card_key": "kv_4block_pitch"}],
        },
        user_instructions="Patch exam gaps",
    )
    assert out["ok"] is True
    assert captured_prompts
    assert '"existing_card_keys"' in captured_prompts[0]
    assert "kv_prefix_invalidation" in captured_prompts[0]
