from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest
from sqlalchemy import func, select

from app.domains.study import voice_mock_workflow as vmw
from app.models import AnswerRevision, Evidence, Exam, ExamQuestion, Question, StudySession


@pytest.mark.asyncio
async def test_historical_report_does_not_republish_legacy_scores_or_guessed_costs():
    old = {'calibration_results': [{'order_no': 1, 'score': 5, 'max_points': 5, 'independent': True}],
           'valid_qa_count': 8, 'tts_chars': 0}
    report = await vmw.build_voice_mock_battle_report(
        None, None, SimpleNamespace(id=1, context={'voice_mock': old}), SimpleNamespace(id=2, score=87))
    assert report['score'] is None and report['jd_match']['score_pct'] is None
    assert report['calibration_results'][0]['score'] is None
    assert report['calibration_results'][0]['independent'] is False
    assert report['cost_summary']['total_cost_cny'] is None and report['scripts_90s'] == []
    assert old['calibration_results'][0]['score'] == 5  # Historical storage stays intact.


@pytest.mark.asyncio
@pytest.mark.parametrize('confirmed_text', ['编辑后的回答', ''])
async def test_confirmation_keeps_original_and_never_publishes(db_session, test_workspace, confirmed_text):
    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, pack_id='ai-engineering')
    started = await vmw.run_voice_mock_action('start', db_session, ctx, {'fast_8q': True})
    sess = await db_session.get(StudySession, started['session_id'])
    exam = await db_session.get(Exam, started['exam_id'])
    q = Question(short_code=f'VOICE-TEST-{test_workspace.id}', workspace_id=test_workspace.id,
                 title='合成练习题', qtype='open', topic='test', difficulty=1, answer_html='')
    db_session.add(q)
    await db_session.flush()
    eq = ExamQuestion(exam_id=exam.id, question_id=q.id, question=q, answer=None,
                      order_no=1, creation_snapshot={'title': '合成练习题'})
    db_session.add(eq)
    await db_session.flush()
    first = await vmw._save_eq_revision(db_session, eq, '首版回答')
    rev = await vmw._save_eq_revision(db_session, eq, '原始回答')
    assert isinstance(rev, AnswerRevision) and rev.id != first.id
    assert rev.revision == 2 and rev.payload['transcript'] == '原始回答'
    assert first.payload['transcript'] == '首版回答'
    await db_session.refresh(exam, ['questions'])
    vm = dict(sess.context['voice_mock'])
    vm['cal_answers'] = {'1': {'raw_transcript': '原始回答', 'transcript': '原始回答', 'answer_revision_id': rev.id}}
    sess.context = {**sess.context, 'voice_mock': vm}
    await db_session.flush()
    await vmw.run_voice_mock_action('finish', db_session, ctx, {'session_id': sess.id})
    for confirmations in ([], [{'order_no': 1}], [{'order_no': 1, 'transcript': ''}] * 2):
        with pytest.raises(ValueError):
            await vmw.run_voice_mock_action('confirm_transcript', db_session, ctx, {'session_id': sess.id, 'confirmations': confirmations})
    payload = {'session_id': sess.id, 'confirmations': [{'order_no': 1, 'transcript': confirmed_text}]}
    result = await vmw.run_voice_mock_action('confirm_transcript', db_session, ctx, payload)
    assert await vmw.run_voice_mock_action('confirm_transcript', db_session, ctx, payload) == result
    payload['confirmations'][0]['transcript'] = '重复确认试图替换原答'
    assert await vmw.run_voice_mock_action('confirm_transcript', db_session, ctx, payload) == result
    report = result['battle_report']
    assert report['assessment_mode'] == 'PRACTICE' and report['independent_coverage'] == 0
    assert report['score'] is None and report['scripts_90s'] == []
    confirmed = report['calibration_results'][0]
    assert confirmed['assisted'] and confirmed['answer_revision_id'] == rev.id
    assert confirmed['empty'] == (confirmed_text == '')
    assert eq.answer.text_answer == '原始回答' and eq.frozen_snapshot is None
    assert not await db_session.scalar(select(func.count(Evidence.id)).where(Evidence.workspace_id == test_workspace.id))
    with pytest.raises(ValueError):
        await vmw.run_voice_mock_action('finish', db_session, ctx, {'session_id': sess.id})


@pytest.mark.asyncio
async def test_generic_scoring_cannot_publish_voice_practice():
    from app.api.v1.exams import _finalize_exam
    from app.domains.assessment.jobs import enqueue, resume
    exam = SimpleNamespace(workspace_id=1, kind=Exam.KIND_VOICE_MOCK)
    with pytest.raises(ValueError, match='语音练习'):
        await enqueue(None, SimpleNamespace(id=1), exam)
    with pytest.raises(ValueError, match='语音练习'):
        await resume(None, SimpleNamespace(id=1), exam)
    with pytest.raises(ValueError, match='语音练习'):
        await _finalize_exam(None, None, exam, None, 0)


@pytest.mark.asyncio
async def test_queued_legacy_voice_scoring_is_stopped_before_publication(monkeypatch):
    from app.domains.assessment import jobs
    from app.domains.assessment.worker import executor

    run = SimpleNamespace(status='RUNNING', mode='OFFICIAL', trace_id=None,
                          meta={'publication': {'token': 'test-token', 'status': 'RUNNING',
                                'lease_expires_at': (jobs.now() + timedelta(minutes=1)).isoformat()}})
    exam = SimpleNamespace(kind=Exam.KIND_VOICE_MOCK)
    session = AsyncMock()
    session.__aenter__.return_value = session
    monkeypatch.setattr(jobs, 'lock_run', AsyncMock(return_value=(run, exam)))
    await executor._publish(lambda: session, 1, 'test-token')
    assert run.status == 'NEEDS_REVIEW'
    session.scalars.assert_not_called()  # No answer result, evidence, or skill publication is reached.
    session.commit.assert_awaited_once()


@pytest.mark.asyncio
async def test_expired_resume_requires_confirmation_and_no_fake_fast_score(db_session, test_workspace):
    ctx = SimpleNamespace(workspace_id=test_workspace.id, is_owner=True, is_demo=False, pack_id='ai-engineering')
    started = await vmw.run_voice_mock_action('start', db_session, ctx, {'fast_8q': True})
    sess = await db_session.get(StudySession, started['session_id'])
    vm = dict(sess.context['voice_mock'])
    vm.update(status='paused', paused_at=(datetime.now(timezone.utc)-timedelta(hours=25)).isoformat(), valid_qa_count=8)
    sess.context = {**sess.context, 'voice_mock': vm}
    await db_session.flush()
    result = await vmw.run_voice_mock_action('resume', db_session, ctx, {'session_id': sess.id})
    assert result['confirmation_required'] is True
    assert result['status'] == Exam.STATUS_SUBMITTED
    assert 'battle_report' not in result
    exam = await db_session.get(Exam, started['exam_id'])
    report = await vmw.build_voice_mock_battle_report(db_session, test_workspace, sess, exam)
    assert report['score'] is None and report['jd_match']['score_pct'] is None
    assert report['cost_summary']['llm_cost_cny'] is None
