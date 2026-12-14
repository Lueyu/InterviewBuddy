from datetime import date, datetime, timedelta, timezone
import re
from typing import Any, Literal

from fastapi import APIRouter, Depends, HTTPException, Query
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.platform.i18n.core import message as localized_message
from app.api.deps import get_workspace
from app.db import get_session
from app.models import LearningTask, MemoryItem, Skill, Workspace
from app.models.learning_feedback import LearningGoal
from app.domains.bank.benchmark_jd import SKILL_KEYWORDS
from app.domains.learning.daily_plan import AGENT_INTERVIEW_SPRINT, DEFAULT_CAPACITY, MAX_DAYS, PREFERENCE_KEY, PlanItem, next_workday, pace_baseline
from app.domains.learning.personal_daily_plan import DEFAULT_DEADLINE, build_plan
from app.domains.learning.task_memory import record_daily_plan_evidence
from app.domains.learning.twin_dashboard import build_due_retests, build_sprint_timeline

router = APIRouter(prefix='/learning/daily-plan', tags=['daily-learning-plan'])
LOCAL_TIME = timezone(timedelta(hours=8))


class PlanSettings(BaseModel):
    deadline: date
    daily_minutes: int = Field(ge=35, le=480)
    confirm_baseline: bool = False
    schedule_profile: Literal['agent_interview_sprint'] | None = None


class EvidenceIn(BaseModel):
    item_key: str = Field(min_length=1, max_length=100)
    note: str = Field(min_length=8, max_length=4000)


async def _workspace(session: AsyncSession, ws: Workspace) -> Workspace:
    return (await session.execute(select(Workspace).where(Workspace.id == ws.id)
            .with_for_update().execution_options(populate_existing=True))).scalar_one()


def _load(ws: Workspace, today: date) -> dict:
    saved = (ws.preferences or {}).get(PREFERENCE_KEY)
    return dict(saved) if saved else {
        'start_date': today.isoformat(), 'deadline': max(today, DEFAULT_DEADLINE).isoformat(),
        'daily_minutes': DEFAULT_CAPACITY,
    }


def _is_new_plan(ws: Workspace) -> bool:
    return PREFERENCE_KEY not in (ws.preferences or {})


async def _items(session: AsyncSession, workspace_id: int) -> list[PlanItem]:
    goals = (await session.scalars(select(LearningGoal).where(LearningGoal.workspace_id == workspace_id)
                                    .order_by(LearningGoal.id))).all()
    by_task = {goal.source_task_id: goal for goal in goals if goal.source_task_id is not None}
    tasks = (await session.scalars(select(LearningTask).where(LearningTask.workspace_id == workspace_id)
                                    .order_by(LearningTask.id))).all()
    items = []
    for task in tasks:
        goal = by_task.get(task.id)
        completed_on = task.completed_at.astimezone(LOCAL_TIME).date().isoformat() if (
            task.status == LearningTask.STATUS_DONE and task.completed_at) else None
        if not completed_on and (task.status == LearningTask.STATUS_DONE or
                                goal and goal.status in {'PAUSED', 'WITHDRAWN', 'NEEDS_REVIEW'}):
            continue
        items.append(PlanItem(
            f'task:{task.id}', task.title, '当前学习目标' if task.kind != 'RETEST' else '延迟复测',
            'retest' if task.kind == 'RETEST' else 'goal' if goal else 'task', task.est_minutes or 25,
            task.acceptance or (goal.target_behavior if goal else '完成任务中的要求，并在任务页保存结果。'),
            task_id=task.id, goal_id=goal.id if goal else None,
            due=task.due_date.isoformat() if task.due_date else None, completed_on=completed_on,
            verification=goal.verification if goal else None,
        ))
    for goal in goals:
        if goal.source_task_id is None and goal.status == 'ACTIVE':
            items.append(PlanItem(f'goal:{goal.id}', goal.target_behavior, '当前学习目标', 'goal', 25,
                                  goal.target_behavior, goal_id=goal.id, verification=goal.verification,
                                  study_session_id=(goal.origin_refs or {}).get('study_session_id')))
    return items


async def _render(session: AsyncSession, ws: Workspace, today: date, state: dict, *, reschedule=False,
                  reset_baseline=False):
    items = await _items(session, ws.id)
    capture_baseline = reset_baseline or (_is_new_plan(ws) and pace_baseline(state) is None)
    plan = build_plan(state, today, items,
                      reschedule=reschedule or capture_baseline or state.get('planned_on') != today.isoformat(),
                      capture_baseline=capture_baseline)
    assignments = plan.pop('assignments')
    baseline = plan.pop('pace_baseline')
    next_state = {**state, 'assignments': assignments, 'planned_on': today.isoformat()}
    if baseline is not None:
        next_state['pace_baseline'] = baseline
    if next_state != (ws.preferences or {}).get(PREFERENCE_KEY):
        ws.preferences = {**(ws.preferences or {}), PREFERENCE_KEY: next_state}
    await session.commit()
    due_retests = await build_due_retests(session, ws.id, today=today)
    plan['due_retests'] = due_retests
    plan['sprint_timeline'] = build_sprint_timeline(ws, today=today, plan=plan, due_retests=due_retests)
    return plan


@router.get('')
async def get_plan(ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    today = datetime.now(LOCAL_TIME).date()
    ws = await _workspace(session, ws)
    return await _render(session, ws, today, _load(ws, today))


@router.put('')
async def update_plan(body: PlanSettings, ws: Workspace = Depends(get_workspace),
                      session: AsyncSession = Depends(get_session)):
    today = datetime.now(LOCAL_TIME).date()
    ws = await _workspace(session, ws)
    state = _load(ws, today)
    deadline = body.deadline.isoformat()
    changed = state['deadline'] != deadline or state['daily_minutes'] != body.daily_minutes
    if 'schedule_profile' in body.model_fields_set and body.schedule_profile != state.get('schedule_profile'):
        changed = True
        state['schedule_profile'] = body.schedule_profile
        if body.schedule_profile == AGENT_INTERVIEW_SPRINT:
            state['sprint_start_date'] = next_workday(today).isoformat()
    reset_baseline = changed or (body.confirm_baseline and pace_baseline(state) is None)
    if reset_baseline and not today <= body.deadline <= today + timedelta(days=MAX_DAYS):
        raise HTTPException(422, localized_message("errors.choose_a_target_date_within_the_next_180_days"))
    state.update(deadline=deadline, daily_minutes=body.daily_minutes)
    return await _render(session, ws, today, state, reset_baseline=reset_baseline)


@router.post('/reschedule')
async def reschedule(ws: Workspace = Depends(get_workspace), session: AsyncSession = Depends(get_session)):
    today = datetime.now(LOCAL_TIME).date()
    ws = await _workspace(session, ws)
    return await _render(session, ws, today, _load(ws, today), reschedule=True)


@router.post('/evidence')
async def record_evidence(body: EvidenceIn, ws: Workspace = Depends(get_workspace),
                          session: AsyncSession = Depends(get_session)):
    now = datetime.now(LOCAL_TIME)
    today = now.date()
    ws = await _workspace(session, ws)
    state = _load(ws, today)
    roll_sprint = (state.get('schedule_profile') == AGENT_INTERVIEW_SPRINT
                   and state.get('planned_on') != today.isoformat())
    plan = build_plan(state, today, await _items(session, ws.id), reschedule=roll_sprint,
                      capture_baseline=_is_new_plan(ws))
    eligible = next((item for day in plan['days'] if day['date'] <= today.isoformat()
                     for item in day['items'] if item['key'] == body.item_key and
                     item['task_id'] is None and item['status'] != 'completed'), None)
    note = body.note.strip()
    if (state.get('evidence') or {}).get(body.item_key, {}).get('note') == note:
        return await _render(session, ws, today, state)
    if eligible and not eligible.get('prerequisite_complete', True):
        raise HTTPException(422, localized_message("errors.submit_completion_evidence_for_the_previous_mock_interview_first"))
    if not eligible or len(note) < 8:
        raise HTTPException(422, localized_message("errors.describe_how_you_completed_an_open_exercise_due_today"))
    state['evidence'] = {**(state.get('evidence') or {}), body.item_key: {'date': today.isoformat(), 'note': note}}
    state['assignments'] = plan['assignments']
    if plan['pace_baseline'] is not None:
        state['pace_baseline'] = plan['pace_baseline']
    await record_daily_plan_evidence(session, workspace_id=ws.id, item_key=body.item_key,
                                     title=eligible['title'], completed_at=now, note=note)
    return await _render(session, ws, today, state)


_WEEKDAY_ZH = ('周一', '周二', '周三', '周四', '周五', '周六', '周日')
_CN_NUM = {'一': 1, '二': 2, '两': 2, '三': 3, '四': 4, '五': 5, '六': 6, '七': 7, '八': 8, '九': 9, '十': 10}


class NaturalPlanIn(BaseModel):
    instruction: str | None = Field(default=None, max_length=2000)
    deadline: date | None = None
    daily_minutes: int | None = Field(default=None, ge=35, le=480)
    focus_domains: list[str] | None = Field(default=None, max_length=8)


def _normalize_item_kind(item: dict[str, Any]) -> str:
    source = str(item.get('source') or '')
    key = str(item.get('key') or '')
    title = str(item.get('title') or '')
    if source == 'retest':
        return 'retest'
    if source == 'sprint' or '模拟面试' in title:
        return 'mock'
    if key.endswith(':practice'):
        return 'practice'
    if key.endswith(':review'):
        return 'review'
    if key.endswith(':explain'):
        return 'understand'
    return source or 'task'


def _action_url_for_item(item: dict[str, Any]) -> str:
    kind = _normalize_item_kind(item)
    key = str(item.get('key') or '')
    task_id = item.get('task_id')
    if kind == 'retest':
        return f'/chat?skill=exam&retest_task_id={task_id}' if task_id else '/chat?skill=exam'
    if kind == 'mock':
        return f'/chat?skill=mock&item={key}'
    if kind == 'review':
        return f'/chat?skill=feynman&item={key}'
    return f'/chat?skill=drill&item={key}'


def _build_calendar_payload(
    plan: dict[str, Any],
    state: dict[str, Any],
    today: date,
    *,
    days_window: int = 35,
) -> dict[str, Any]:
    today_iso = today.isoformat()
    deadline_iso = str(plan['deadline'])
    deadline_dt = date.fromisoformat(deadline_iso)
    days_remaining = max(0, (deadline_dt - today).days)

    week_start = today - timedelta(days=today.weekday())
    week_end = week_start + timedelta(days=6)
    week_start_iso, week_end_iso = week_start.isoformat(), week_end.isoformat()

    weekly_items = [
        item
        for d in plan['days']
        if week_start_iso <= d['date'] <= week_end_iso
        for item in d['items']
    ]
    weekly_completed = sum(1 for item in weekly_items if item['status'] == 'completed')
    weekly_attainment_pct = round(100 * weekly_completed / len(weekly_items)) if weekly_items else 0

    progress = plan.get('progress') or {}
    total_count = int(progress.get('total') or sum(len(d['items']) for d in plan['days']))
    completed_count = int(progress.get('completed') or plan.get('completed_count') or 0)

    window_start_iso = week_start_iso
    window_end_iso = (today + timedelta(days=days_window)).isoformat()
    cal_days: list[dict[str, Any]] = []
    for d in plan['days']:
        d_iso = d['date']
        if d_iso < window_start_iso or d_iso > window_end_iso:
            continue
        d_dt = date.fromisoformat(d_iso)
        cal_days.append({
            'date': d_iso,
            'weekday': d_dt.weekday(),
            'weekday_label': _WEEKDAY_ZH[d_dt.weekday()],
            'is_today': d_iso == today_iso,
            'minutes': int(d.get('minutes') or 0),
            'capacity_minutes': int(d.get('capacity_minutes') or state.get('daily_minutes') or DEFAULT_CAPACITY),
            'items': [
                {
                    'item_key': item['key'],
                    'title': item['title'],
                    'kind': _normalize_item_kind(item),
                    'est_minutes': int(item.get('minutes') or 25),
                    'status': item['status'],
                    'action_url': _action_url_for_item(item),
                    'completed_on': item.get('completed_on'),
                    'stage': item.get('stage') or '',
                    'criteria': item.get('criteria') or '',
                    'task_id': item.get('task_id'),
                }
                for item in d['items']
            ],
        })

    return {
        'deadline': deadline_iso,
        'days_remaining': days_remaining,
        'weekly_attainment_pct': weekly_attainment_pct,
        'weekly_completed_count': weekly_completed,
        'weekly_total_count': len(weekly_items),
        'completed_count': completed_count,
        'total_count': total_count,
        'today_iso': today_iso,
        'daily_minutes': int(plan.get('daily_minutes') or state.get('daily_minutes') or DEFAULT_CAPACITY),
        'overdue_count': int(plan.get('overdue_count') or 0),
        'focus_domains': list(state.get('focus_domains') or []),
        'days': cal_days,
    }


def _parse_natural_instruction(instruction: str, today: date) -> tuple[date | None, int | None, list[str]]:
    text = (instruction or '').strip()
    if not text:
        return None, None, []

    parsed_deadline: date | None = None
    iso_m = re.search(r'(20\d{2})[-/.](\d{1,2})[-/.](\d{1,2})', text)
    if iso_m:
        try:
            parsed_deadline = date(int(iso_m.group(1)), int(iso_m.group(2)), int(iso_m.group(3)))
        except ValueError:
            parsed_deadline = None
    if parsed_deadline is None:
        cn_date_m = re.search(r'(\d{1,2})\s*月\s*(\d{1,2})\s*[日号]', text)
        if cn_date_m:
            try:
                cand = date(today.year, int(cn_date_m.group(1)), int(cn_date_m.group(2)))
                if cand < today:
                    cand = date(today.year + 1, cand.month, cand.day)
                parsed_deadline = cand
            except ValueError:
                parsed_deadline = None
    if parsed_deadline is None:
        rel_m = re.search(r'(\d+|[一二两三四五六七八九十])\s*(天|日|周|星期|个月|month|months|week|weeks|day|days)', text, re.I)
        if rel_m:
            raw_n = rel_m.group(1)
            n = int(raw_n) if raw_n.isdigit() else _CN_NUM.get(raw_n, 2)
            unit = rel_m.group(2).lower()
            delta_days = n * 30 if ('月' in unit or 'month' in unit) else (n * 7 if ('周' in unit or '星期' in unit or 'week' in unit) else n)
            parsed_deadline = today + timedelta(days=min(MAX_DAYS, max(1, delta_days)))

    parsed_minutes: int | None = None
    min_m = re.search(r'(?:每天|每日|日均|daily)?\s*(\d{2,3})\s*(?:分钟|分|min|mins|minutes)', text, re.I)
    if min_m:
        parsed_minutes = max(35, min(480, int(min_m.group(1))))
    else:
        hr_m = re.search(r'(?:每天|每日|日均|daily)?\s*(\d+(?:\.\d+)?)\s*(?:小时|钟头|h|hr|hours)', text, re.I)
        if hr_m:
            parsed_minutes = max(35, min(480, int(round(float(hr_m.group(1)) * 60))))

    low = text.lower()
    domains: list[str] = []
    for key, terms in SKILL_KEYWORDS.items():
        if key in low or any(t.lower() in low for t in terms):
            domains.append(key)
    return parsed_deadline, parsed_minutes, domains[:6]


@router.get('/calendar')
async def get_plan_calendar(
    days_window: int = Query(default=35, ge=7, le=180),
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    today = datetime.now(LOCAL_TIME).date()
    ws = await _workspace(session, ws)
    state = _load(ws, today)
    plan = await _render(session, ws, today, state)
    fresh_state = _load(ws, today)
    return _build_calendar_payload(plan, fresh_state, today, days_window=days_window)


@router.post('/natural')
async def update_plan_natural(
    body: NaturalPlanIn,
    ws: Workspace = Depends(get_workspace),
    session: AsyncSession = Depends(get_session),
):
    today = datetime.now(LOCAL_TIME).date()
    ws = await _workspace(session, ws)
    state = _load(ws, today)

    parsed_deadline, parsed_minutes, parsed_domains = _parse_natural_instruction(body.instruction or '', today)
    next_deadline = body.deadline or parsed_deadline or date.fromisoformat(state['deadline'])
    if not (today <= next_deadline <= today + timedelta(days=MAX_DAYS)):
        if body.deadline is not None:
            raise HTTPException(422, localized_message("errors.choose_a_target_date_within_the_next_180_days"))
        next_deadline = min(today + timedelta(days=MAX_DAYS), max(today, next_deadline))

    next_minutes = body.daily_minutes or parsed_minutes or int(state.get('daily_minutes') or DEFAULT_CAPACITY)
    next_domains = [d.strip() for d in (body.focus_domains if body.focus_domains is not None else parsed_domains) if d and d.strip()]

    state['deadline'] = next_deadline.isoformat()
    state['daily_minutes'] = next_minutes
    if next_domains:
        state['focus_domains'] = next_domains
        existing_tasks = (
            await session.scalars(
                select(LearningTask).where(
                    LearningTask.workspace_id == ws.id,
                    LearningTask.status != LearningTask.STATUS_DONE,
                )
            )
        ).all()
        existing_titles = {t.title.lower() for t in existing_tasks}
        skills_by_key = {s.key.lower(): s for s in (await session.scalars(select(Skill))).all()}
        for idx, dom in enumerate(next_domains[:4]):
            title = f'专项突破：{dom}'
            if any(dom.lower() in et for et in existing_titles):
                continue
            sk = skills_by_key.get(dom.lower())
            session.add(
                LearningTask(
                    workspace_id=ws.id,
                    skill_id=sk.id if sk else None,
                    title=title,
                    kind=LearningTask.KIND_PRACTICE,
                    why=f'来自备战计划聚焦能力域「{dom}」',
                    est_minutes=min(45, max(20, next_minutes // 2)),
                    acceptance=f'完成 1 次「{dom}」专项演练或评测并记录复盘结论。',
                    due_date=min(next_deadline, today + timedelta(days=idx)),
                    status=LearningTask.STATUS_PENDING,
                )
            )
        await session.flush()

    if body.instruction:
        state['last_instruction'] = body.instruction.strip()[:400]

    plan = await _render(session, ws, today, state, reschedule=True, reset_baseline=True)
    fresh_state = _load(ws, today)
    calendar = _build_calendar_payload(plan, fresh_state, today)
    return {
        **calendar,
        'applied': {
            'deadline': state['deadline'],
            'daily_minutes': state['daily_minutes'],
            'focus_domains': list(state.get('focus_domains') or []),
            'instruction': body.instruction,
        },
    }


async def auto_complete_plan_item_for_activity(
    session: AsyncSession,
    ws: Workspace,
    *,
    domain_key: str | None = None,
    task_id: int | None = None,
    kind: str | None = None,
    commit: bool = True,
) -> dict[str, Any]:
    """Automatically check off a matching study-plan calendar item when an exam/practice/retest completes."""
    now = datetime.now(LOCAL_TIME)
    today = now.date()
    today_iso = today.isoformat()
    ws = await _workspace(session, ws)
    state = _load(ws, today)

    matched_key: str | None = None
    matched_title: str | None = None
    matched_task_id: int | None = None

    if task_id is not None:
        task = await session.scalar(
            select(LearningTask).where(LearningTask.id == task_id, LearningTask.workspace_id == ws.id)
        )
        if task is not None:
            if task.status != LearningTask.STATUS_DONE:
                task.status = LearningTask.STATUS_DONE
                task.completed_at = now
            matched_key = f'task:{task.id}'
            matched_title = task.title
            matched_task_id = task.id
    else:
        plan = build_plan(state, today, await _items(session, ws.id), capture_baseline=_is_new_plan(ws))
        open_items = [
            (d['date'], item)
            for d in plan['days']
            for item in d['items']
            if item['status'] != 'completed'
        ]
        dom = (domain_key or '').strip().lower()
        k_norm = (kind or '').strip().lower()

        def _score(entry: tuple[str, dict[str, Any]]) -> tuple[int, int, str]:
            d_iso, it = entry
            score = 0
            key_low = str(it.get('key') or '').lower()
            title_low = str(it.get('title') or '').lower()
            src = str(it.get('source') or '').lower()
            if dom and (key_low.startswith(f'{dom}:') or dom in title_low or dom in key_low):
                score += 4
            if k_norm:
                if k_norm == 'retest' and src == 'retest':
                    score += 3
                elif k_norm in ('mock', 'interview') and (src == 'sprint' or '模拟面试' in title_low):
                    score += 3
                elif k_norm in ('exam', 'practice', 'drill') and (src in ('task', 'goal') or ':practice' in key_low):
                    score += 2
            due_priority = 0 if d_iso <= today_iso else 1
            return (-score, due_priority, d_iso)

        if open_items:
            open_items.sort(key=_score)
            _, chosen = open_items[0]
            matched_key = chosen['key']
            matched_title = chosen['title']
            matched_task_id = chosen.get('task_id')
            if matched_task_id is not None:
                task = await session.scalar(
                    select(LearningTask).where(LearningTask.id == matched_task_id, LearningTask.workspace_id == ws.id)
                )
                if task is not None and task.status != LearningTask.STATUS_DONE:
                    task.status = LearningTask.STATUS_DONE
                    task.completed_at = now
            else:
                evidence = dict(state.get('evidence') or {})
                evidence[matched_key] = {
                    'date': today_iso,
                    'note': f'自动打卡：{kind or "学习活动"}已完成',
                    'auto': True,
                }
                state['evidence'] = evidence
                state['assignments'] = plan['assignments']
                if plan.get('pace_baseline') is not None:
                    state['pace_baseline'] = plan['pace_baseline']
                ws.preferences = {**(ws.preferences or {}), PREFERENCE_KEY: state}

    if matched_key and matched_title:
        session.add(
            MemoryItem(
                workspace_id=ws.id,
                mtype='WorkingFocus',
                tier=MemoryItem.TIER_SHORT_TERM,
                slot_key=f'plan_checkoff:{matched_key}'[:64],
                importance=0.72,
                expires_at=now + timedelta(days=14),
                content=f'学习计划自动打卡完成：{matched_title}（{today_iso}）',
                source='SYSTEM',
                source_ref=f'daily_plan_auto:{matched_key}',
                status=MemoryItem.STATUS_ACTIVE,
                confirmed_at=now,
                freshness='CURRENT',
                meta={'item_key': matched_key, 'domain_key': domain_key, 'kind': kind, 'auto_checkoff': True},
            )
        )
        await session.flush()
        if commit:
            await session.commit()

    return {
        'checked_off': bool(matched_key),
        'item_key': matched_key,
        'title': matched_title,
        'task_id': matched_task_id,
        'completed_on': today_iso if matched_key else None,
    }
