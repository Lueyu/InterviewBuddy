"""Contract for the offline candidate gate, independent of any model or database."""
from __future__ import annotations

from pathlib import Path

import pytest

from acceptance import auto_quality as quality


@pytest.mark.parametrize("line_end", [b"\n", b"\r\n"])
def test_frozen_router_captures_exact_source_and_rejects_reused_versions(line_end):
    path = Path(__file__).parents[1] / "app" / quality.ROUTER_PATH
    lf = path.read_bytes().replace(b"\r\n", b"\n")
    source = lf.replace(b"\n", line_end)
    digest = quality.digest(source)
    quality.check_frozen_router(digest, lf)
    previous = lf.replace(quality.GATE_VERSION.encode(), b"study-auto-v2.2")
    quality.check_frozen_router(digest, previous)
    with pytest.raises(ValueError, match="version"):
        quality.check_frozen_router(digest, lf + b"# changed with same version\n")
    with pytest.raises(ValueError, match="digest"):
        quality.check_frozen_router(quality.digest(source + b"\n"), previous)


@pytest.mark.parametrize(("suite", "count", "correct", "f1"), [
    ("primary", 44, 25, 0.5625327053898482),
    ("confirmation", 24, 18, 0.7333333333333334),
])
def test_offline_quality_gate_rejects_empty_partial_or_regressed_suites(suite, count, correct, f1):
    metrics = dict(count=count, correct=correct, macro_f1=f1, abstain_or_invalid=0, errors=0)
    quality.check_routing_floor(suite, metrics)
    for bad in [dict(count=0), dict(count=count-1), dict(correct=correct-1),
                dict(macro_f1=None), dict(macro_f1=f1-0.001), dict(errors=1), dict(abstain_or_invalid=1)]:
        with pytest.raises(ValueError, match="quality"):
            quality.check_routing_floor(suite, {**metrics, **bad})


@pytest.mark.asyncio
async def test_auto_fixture_admits_only_the_live_reply_and_attempt():
    from datetime import datetime, timedelta, timezone
    from types import SimpleNamespace

    from sqlalchemy import func, select

    from app.models.study_chat import StudyMessage

    now = datetime.now(timezone.utc)
    reply = SimpleNamespace(id=4, status="generating", attempt=2, expires_at=now + timedelta(minutes=1))
    rows = quality.binding.FixtureSession(reply=reply)

    def live_query(attempt):
        return select(StudyMessage, func.clock_timestamp()).where(
            StudyMessage.id == 4, StudyMessage.status == "generating", StudyMessage.attempt == attempt,
            StudyMessage.expires_at > func.clock_timestamp(),
        )

    assert (await rows.execute(live_query(1))).one_or_none() is None
    loaded, checked = (await rows.execute(live_query(2))).one()
    assert loaded is reply and now <= checked < reply.expires_at
    reread = live_query(2).with_only_columns(StudyMessage)
    assert await rows.scalar(reread) is reply
    reply.status = "interrupted"
    assert await rows.scalar(reread) is None
    assert (await rows.execute(live_query(2))).one_or_none() is None
    reply.status, reply.expires_at = "generating", now - timedelta(seconds=1)
    assert await rows.scalar(reread) is None
    assert (await rows.execute(live_query(2))).one_or_none() is None


@pytest.mark.asyncio
@pytest.mark.parametrize("project_id", [None, 17])
async def test_auto_fixture_returns_only_eligible_history_to_the_real_turn_loader(project_id):
    from types import SimpleNamespace

    from app.domains.study.chat.channels import branch_history

    def row(i, parent, session=1, project=project_id, status="completed"):
        return SimpleNamespace(id=i, session_id=session, project_id=project, status=status,
                               coach={"parent_message_id": parent})

    reply = row(4, 3, status="generating")
    rows = quality.binding.FixtureSession(reply=reply, messages=[row(2, 1), row(3, 2), row(1, None)])
    assert [r.id for r in await branch_history(rows, reply)] == [3, 2, 1]
    for unavailable in (row(2, 1, session=2), row(2, 1, project=33), row(2, 1, status="interrupted")):
        rows.messages[2] = unavailable
        assert [r.id for r in await branch_history(rows, reply)] == [3]
