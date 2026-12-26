"""Red->Green regression tests for POST /api/v1/study/curriculum/import DBAPIError (fp=94275e3fe9c1d28d)."""
from __future__ import annotations

from types import SimpleNamespace

import pytest
from pydantic import ValidationError

from app.domains.study.curriculum.importer import (
    CurriculumCardIn,
    CurriculumLessonIn,
    PersonalNotesPatchIn,
    _resolve_topic_id,
    import_curriculum_items,
    update_personal_notes,
)
from app.models.study_notes import StudyCard, StudyNote, StudyNoteVersion


class _RecordingFakeSession:
    """Minimal AsyncSession stub recording ORM instances added/flushed without requiring live PostgreSQL."""

    def __init__(
        self,
        *,
        existing_note: StudyNote | None = None,
        existing_ver: StudyNoteVersion | None = None,
        existing_cards: dict[str, StudyCard] | None = None,
    ) -> None:
        self.added: list[object] = []
        self._existing_note = existing_note
        self._existing_ver = existing_ver
        self._existing_cards = dict(existing_cards or {})
        self._next_id = 100
        self.committed = False

    def add(self, obj: object) -> None:
        self.added.append(obj)

    async def flush(self) -> None:
        for obj in self.added:
            if getattr(obj, "id", None) is None:
                self._next_id += 1
                obj.id = self._next_id

    async def scalar(self, stmt):
        sql = str(stmt)
        if "FROM study_notes" in sql:
            return self._existing_note
        if "FROM study_cards" in sql and self._existing_cards:
            params = stmt.compile().params
            for val in params.values():
                if isinstance(val, str) and val in self._existing_cards:
                    return self._existing_cards[val]
        return None

    async def get(self, model_cls, pk):
        if model_cls is StudyNoteVersion:
            return self._existing_ver
        return None

    async def commit(self) -> None:
        self.committed = True


def _assert_pg_safe_utf8(value: str | None) -> None:
    if value is None:
        return
    assert "\x00" not in value, f"NUL byte leaked into PostgreSQL field: {value!r}"
    value.encode("utf-8", errors="strict")


@pytest.mark.asyncio
async def test_curriculum_import_clamps_long_external_key_topic_id_and_sanitizes_pg_unicode(monkeypatch) -> None:
    """105-char external_key without topic_id must fit VARCHAR(80), and NUL/lone surrogates must be stripped."""
    monkeypatch.setattr("app.ai.rag.knowledge_indexer.schedule_study_note_index", lambda *_a, **_kw: None)
    long_key = "lesson_" + ("a" * 98)  # 105 chars: valid for external_key(120), overflows topic_id(80)
    assert 80 < len(long_key) <= 120
    topic_col_max = StudyNote.__table__.c.topic_id.type.length
    card_topic_max = StudyCard.__table__.c.topic_id.type.length
    assert topic_col_max == 80 and card_topic_max == 80

    lesson = CurriculumLessonIn(
        external_key=f"{long_key}\x00",
        title="第 1 讲\x00：RAG 架构\ud800精讲 😀",
        domain_id="d4_rag\x00",
        topic_id="\x00   \x00",  # blank/NUL-only topic_id must fall back to clamped external_key
        order_no=1,
        source_repo="InterviewBuddy\x00/repo\ud800",
        body_markdown="# 标题\x00\n\n## 1. 原理 {#sec1}\n\n带零字节\x00和孤立代理\udfff与表情😀的正文内容。",
        cards=[
            CurriculumCardIn(
                external_card_key="card_nul_1\x00\ud800",
                question="为什么 PG 会报\x00编码错误？\ud800",
                answer="PostgreSQL UTF-8 拒绝 NUL 字节\x00与孤立代理\udfff，保留😀。",
                knowledge_point="PG UTF-8\x00编码约束",
                card_kind="failure_mode",
                requires_dimensions=("mechanism\x00", "tradeoffs\ud800"),
            )
        ],
    )
    fake_db = _RecordingFakeSession()
    ws = SimpleNamespace(id=1, slug="personal", is_demo=False)

    res = await import_curriculum_items(fake_db, ws, [lesson])
    assert res["imported"] == 1
    assert fake_db.committed is True

    notes = [o for o in fake_db.added if isinstance(o, StudyNote)]
    vers = [o for o in fake_db.added if isinstance(o, StudyNoteVersion)]
    cards = [o for o in fake_db.added if isinstance(o, StudyCard)]
    assert len(notes) == 1 and len(vers) == 1 and len(cards) == 1

    note, ver, card = notes[0], vers[0], cards[0]
    assert note.topic_id is not None and len(note.topic_id) <= topic_col_max
    assert card.topic_id is not None and len(card.topic_id) <= card_topic_max
    assert note.topic_id == card.topic_id
    assert "😀" in note.title and "😀" in ver.body and "😀" in card.answer
    for txt in (
        note.external_key,
        note.domain_id,
        note.source_repo,
        note.title,
        note.topic_id,
        ver.title,
        ver.body,
        card.external_card_key,
        card.question,
        card.answer,
        card.knowledge_point,
        card.topic_id,
        *(card.requires_dimensions or ()),
    ):
        _assert_pg_safe_utf8(txt)


@pytest.mark.asyncio
async def test_curriculum_import_update_including_existing_card_and_personal_notes_sanitizes(monkeypatch) -> None:
    """Updating existing StudyNote + existing StudyCard + personal_notes_md must clamp topic_id<=80 and strip NUL/surrogates."""
    monkeypatch.setattr("app.ai.rag.knowledge_indexer.schedule_study_note_index", lambda *_a, **_kw: None)
    long_key = "课程更新_" + ("汉" * 90)  # 95 CJK chars > VARCHAR(80)
    existing_ver = StudyNoteVersion(
        id=50, note_id=10, title="Old", body="Old body", author="CURRICULUM_IMPORT",
        model="curriculum_import", sources=[], session_ids=[], coverage=[], conflict=False, cards_generated=False,
    )
    existing_note = StudyNote(
        id=10, workspace_id=1, title="Old", kind="curriculum", external_key=long_key,
        current_version_id=50, personal_notes_md="",
    )
    existing_card = StudyCard(
        id=77, workspace_id=1, note_id=10, external_card_key="card_existing_1",
        topic_id="old_topic", knowledge_point="old", question="old q", answer="old a",
        card_kind="concept", requires_dimensions=["old"],
    )
    fake_db = _RecordingFakeSession(
        existing_note=existing_note,
        existing_ver=existing_ver,
        existing_cards={"card_existing_1": existing_card},
    )
    ws = SimpleNamespace(id=1, slug="personal", is_demo=False)

    lesson = CurriculumLessonIn(
        external_key=long_key,
        title="新版精讲\x00",
        body_markdown="## 1. 新内容\ud800 {#s1}\n\n细节\x00说明",
        cards=[
            CurriculumCardIn(
                external_card_key="card_existing_1",
                question="更新问题\x00",
                answer="更新答案\ud800",
                knowledge_point="更新知识点\x00",
                requires_dimensions=("mechanism\x00", "verified_metrics_or_bounds\udfff"),
            )
        ],
    )
    res = await import_curriculum_items(fake_db, ws, [lesson])
    assert res["updated"] == 1
    assert res["items"][0]["cards_updated"] == 1
    assert existing_note.topic_id is not None and len(existing_note.topic_id) <= 80
    assert existing_card.topic_id == existing_note.topic_id and len(existing_card.topic_id) <= 80
    assert existing_card.requires_dimensions == ["mechanism", "verified_metrics_or_bounds"]
    for txt in (
        existing_note.title,
        existing_note.topic_id,
        existing_card.question,
        existing_card.answer,
        existing_card.knowledge_point,
        existing_card.topic_id,
    ):
        _assert_pg_safe_utf8(txt)

    patched = await update_personal_notes(
        fake_db, ws, 10, PersonalNotesPatchIn(personal_notes_md="我的笔记\x00含孤立代理\udfff")
    )
    _assert_pg_safe_utf8(patched["personal_notes_md"])
    assert "我的笔记" in patched["personal_notes_md"]


@pytest.mark.asyncio
async def test_curriculum_import_clamps_long_cjk_and_ascii_keys_without_tail_collision(monkeypatch) -> None:
    """Two >80-char external_keys (ASCII & CJK) sharing first 75 chars must fit VARCHAR(80) without colliding."""
    monkeypatch.setattr("app.ai.rag.knowledge_indexer.schedule_study_note_index", lambda *_a, **_kw: None)
    prefix = "系统设计深度精讲_" + ("中" * 70)
    k1 = f"{prefix}_第一讲"
    k2 = f"{prefix}_第二讲"
    assert len(k1) > 80 and len(k2) > 80

    fake_db = _RecordingFakeSession()
    ws = SimpleNamespace(id=1, slug="personal", is_demo=False)
    res = await import_curriculum_items(
        fake_db,
        ws,
        [
            CurriculumLessonIn(external_key=k1, title="L1\x00", body_markdown="# A\x00\n\nBody 1"),
            CurriculumLessonIn(external_key=k2, title="L2\x00", body_markdown="# B\x00\n\nBody 2"),
        ],
    )
    assert res["imported"] == 2
    notes = [o for o in fake_db.added if isinstance(o, StudyNote)]
    assert len(notes) == 2
    assert len(notes[0].topic_id) <= 80 and len(notes[1].topic_id) <= 80
    assert notes[0].topic_id != notes[1].topic_id
    for n in notes:
        _assert_pg_safe_utf8(n.title)
        _assert_pg_safe_utf8(n.topic_id)


def test_curriculum_schema_validation_rejects_explicit_overlong_topic_id_and_nul_only_required_fields() -> None:
    """Explicit topic_id > 80 and NUL-only required fields must fail Pydantic validation (HTTP 422), and helper self-sanitizes."""
    with pytest.raises(ValidationError):
        CurriculumLessonIn(
            external_key="valid_key",
            topic_id="t" * 81,
            title="标题",
            body_markdown="正文",
        )
    with pytest.raises(ValidationError):
        CurriculumLessonIn(
            external_key="\x00\x00",
            title="标题",
            body_markdown="正文",
        )
    with pytest.raises(ValidationError):
        CurriculumLessonIn(
            external_key="valid_key",
            title="\x00  \ud800",
            body_markdown="正文",
        )
    direct = _resolve_topic_id(None, "direct_\x00\ud800" + ("k" * 90))
    assert len(direct) <= 80
    _assert_pg_safe_utf8(direct)
