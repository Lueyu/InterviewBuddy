"""Five scoped evidence populations. UNKNOWN is never a healthy measurement."""
import json
import os
import re
import time
from dataclasses import dataclass
from datetime import datetime, timedelta
from enum import StrEnum
from pathlib import Path

from sqlalchemy import Numeric, cast, func, select

from app.models import (
    AgentMetric,
    AnalysisStep,
    Exam,
    Project,
    ProjectAnalysis,
    ScoringRun,
    ScoringStep,
    WorkerHeartbeat,
)
from app.models.private_model import PrivateModelCall
from app.models.study_notes import StudyNoteJob
from app.ai.llm.billing import CHINA, NANO_CNY, money


class ObservationState(StrEnum):
    OK = 'OK'
    ALERT = 'ALERT'
    UNKNOWN = 'UNKNOWN'


@dataclass(frozen=True)
class Observation:
    monitor: str
    state: ObservationState
    observed_at: datetime
    reason: str
    facts: dict


def measured(key, at, unhealthy, reason, facts):
    return Observation(key, ObservationState.ALERT if unhealthy else ObservationState.OK, at, reason, facts)


def unknown(key, at, reason, facts=None):
    return Observation(key, ObservationState.UNKNOWN, at, reason, facts or {})


async def heartbeat(db, cfg, at):
    seen = await db.scalar(select(func.max(WorkerHeartbeat.last_seen_at)).where(
        WorkerHeartbeat.role == cfg.expected_role, WorkerHeartbeat.deployment == cfg.deployment))
    if seen is None:
        return unknown('heartbeat', at, 'heartbeat_missing')
    if seen > at:
        return unknown('heartbeat', at, 'heartbeat_future')
    age = int((at - seen).total_seconds())
    return measured('heartbeat', at, age >= cfg.heartbeat_max_seconds, 'heartbeat_age', {'age_seconds': age})


async def queue(db, cfg, at):
    active = ('QUEUED', 'RUNNING', 'RETRY_WAIT')
    waiting = ('QUEUED', 'RETRY_WAIT')
    queries = (
        select(func.count(), func.min(AnalysisStep.updated_at), func.max(AnalysisStep.updated_at)).select_from(AnalysisStep).join(
            ProjectAnalysis, AnalysisStep.run_id == ProjectAnalysis.id).join(Project, AnalysisStep.project_id == Project.id)
        .where(AnalysisStep.status.in_(waiting), ProjectAnalysis.status.in_(active), Project.archived_at.is_(None),
               ProjectAnalysis.generation == Project.generation),
        select(func.count(), func.min(ScoringStep.created_at), func.max(ScoringStep.created_at)).select_from(ScoringStep).join(ScoringRun).join(
            Exam, ScoringRun.exam_id == Exam.id).where(ScoringStep.status.in_(waiting), ScoringRun.status.in_(active),
            Exam.active_scoring_run_id == ScoringRun.id, Exam.scoring_generation == ScoringRun.generation,
            Exam.status.not_in(('ABORTED', 'COMPLETED'))),
        select(func.count(), func.min(StudyNoteJob.created_at), func.max(StudyNoteJob.created_at)).where(StudyNoteJob.status == 'QUEUED'),
    )
    populations = [tuple((await db.execute(query)).one()) for query in queries]
    count = sum(item[0] for item in populations)
    oldest = min((item[1] for item in populations if item[1] is not None), default=None)
    age = int((at - oldest).total_seconds()) if oldest else None
    facts = {'count': count, 'oldest_seconds': age,
             'project_steps': populations[0][0], 'scoring_steps': populations[1][0], 'note_jobs': populations[2][0]}
    if any(item[2] and item[2] > at for item in populations):
        return unknown('queue', at, 'queue_future', facts)
    return measured('queue', at, count >= cfg.queue_count or (age is not None and age >= cfg.queue_oldest_seconds),
                    'queue_backlog', facts)


def real_metrics():
    return AgentMetric.provider.is_distinct_from('fixture') | AgentMetric.billing_call_id.is_not(None)


async def daily_cost(db, cfg, at):
    today = at.astimezone(CHINA).date()
    yesterday = today - timedelta(days=1)
    days = {}
    for day in (yesterday, today):
        row = (await db.execute(select(
            func.count(),
            func.coalesce(func.sum(PrivateModelCall.actual_nano_cny).filter(PrivateModelCall.state == 'SETTLED'), 0),
            func.coalesce(func.sum(PrivateModelCall.charged_nano_cny).filter(PrivateModelCall.state == 'RESERVED'), 0),
            func.coalesce(func.sum(PrivateModelCall.charged_nano_cny).filter(PrivateModelCall.state == 'UNKNOWN'), 0),
            func.count().filter(PrivateModelCall.state != 'SETTLED'),
        ).where(PrivateModelCall.day == day, PrivateModelCall.is_eval.is_(False)))).one()
        start = datetime.combine(day, datetime.min.time(), CHINA)
        end = min(start + timedelta(days=1), at)
        estimate, unpriced, metrics, total_tokens, token_only_calls = (await db.execute(select(
            func.coalesce(func.sum(cast(AgentMetric.cost_cny, Numeric(30, 9)) * NANO_CNY).filter(
                AgentMetric.cost_basis == 'configured_price', AgentMetric.cost_cny >= 0), 0),
            func.count().filter(
                (AgentMetric.cost_basis.not_in(('configured_price', 'token_only', 'replay_frozen')))
                | ((AgentMetric.cost_basis == 'configured_price') & (AgentMetric.cost_cny.is_(None) | (AgentMetric.cost_cny < 0)))
            ),
            func.count(),
            func.coalesce(func.sum(AgentMetric.total_tokens), 0),
            func.count().filter(AgentMetric.cost_basis == 'token_only'),
        ).where(real_metrics(), AgentMetric.is_eval.is_(False), AgentMetric.billing_call_id.is_(None),
                AgentMetric.created_at >= start, AgentMetric.created_at < end))).one()
        all_tokens = int((await db.scalar(select(
            func.coalesce(func.sum(AgentMetric.total_tokens), 0)
        ).where(real_metrics(), AgentMetric.is_eval.is_(False),
                AgentMetric.created_at >= start, AgentMetric.created_at < end))) or 0)
        days[day] = {
            'known_nano_cny': int(row[1]), 'estimated_nano_cny': int(estimate),
            'reserved_nano_cny': int(row[2]), 'unknown_exposure_nano_cny': int(row[3]),
            'unsettled_calls': row[4], 'unpriced_calls': unpriced, 'calls': row[0] + metrics,
            'total_tokens': max(int(total_tokens or 0), all_tokens), 'token_only_calls': int(token_only_calls or 0),
        }
    current, prior = days[today], days[yesterday]
    exposure = sum(current[k] for k in ('known_nano_cny', 'estimated_nano_cny', 'reserved_nano_cny',
                                      'unknown_exposure_nano_cny'))
    denominator = prior['known_nano_cny'] + prior['estimated_nano_cny']
    has_token_only = any(d['token_only_calls'] > 0 for d in days.values())
    has_priced_mode = exposure > 0 or denominator > 0 or any(d['unsettled_calls'] for d in days.values()) or (not has_token_only and any(d['unpriced_calls'] for d in days.values()))
    if has_token_only and not has_priced_mode:
        # Zero-billing token_only mode: monitor daily token throughput & spike ratio instead of returning UNKNOWN
        cur_tok = current['total_tokens']
        prev_tok = prior['total_tokens']
        tok_ratio = (cur_tok * 100 // prev_tok) if prev_tok > 0 else None
        tok_cap = int(getattr(cfg, 'daily_token_cap', 10_000_000))
        facts = {
            'coverage': 'token_only_zero_billing',
            'today': current, 'previous_day': prior,
            'today_tokens': cur_tok, 'previous_day_tokens': prev_tok,
            'daily_token_cap': tok_cap, 'ratio_percent': tok_ratio, 'exposure_nano_cny': exposure,
            'current_day_partial': True, 'timezone_offset_hours': 8,
        }
        if cur_tok >= tok_cap or (tok_ratio is not None and prev_tok >= 50_000 and tok_ratio >= cfg.daily_ratio_percent):
            return measured('daily_cost', at, True, 'daily_tokens_threshold', facts)
        return measured('daily_cost', at, False, 'daily_tokens_below_threshold', facts)

    complete = not any(day['unsettled_calls'] or day['unpriced_calls'] for day in days.values())
    ratio = ((current['known_nano_cny'] + current['estimated_nano_cny']) * 100 // denominator
             if denominator > 0 and complete else None)
    facts = {'coverage': 'private_model_ledger_and_unlinked_adapter_estimates',
             'today': current, 'previous_day': prior, 'ratio_percent': ratio, 'exposure_nano_cny': exposure,
             'current_day_partial': True, 'timezone_offset_hours': 8}
    if exposure >= money(cfg.daily_cap_cny) or (ratio is not None and ratio >= cfg.daily_ratio_percent):
        return measured('daily_cost', at, True, 'daily_cost_threshold', facts)
    if ratio is None:
        return unknown('daily_cost', at, 'cost_ratio_na_or_usage_unknown', facts)
    return measured('daily_cost', at, False, 'daily_cost_below_threshold', facts)


async def model_errors(db, cfg, at):
    total, errors = (await db.execute(select(func.count(), func.count().filter(AgentMetric.ok.is_(False))).where(
        real_metrics(), AgentMetric.is_eval.is_(False),
        AgentMetric.created_at >= at - timedelta(seconds=cfg.error_window_seconds),
        AgentMetric.created_at <= at))).one()
    facts = {'coverage': 'persisted_adapter_outcomes_best_effort',
             'recorded_model_calls': total, 'failed_model_calls': errors, 'min_sample': cfg.error_min_sample,
             'window_seconds': cfg.error_window_seconds, 'rate_percent': errors * 100 / total if total else None}
    if total < cfg.error_min_sample:
        return unknown('model_errors', at, 'model_sample_insufficient', facts)
    return measured('model_errors', at, errors * 100 >= cfg.error_percent * total, 'model_error_rate', facts)


def _open_receipt(path, max_wait=.2):
    """Keep this snapshot readable while the publisher atomically replaces its path."""
    if os.name != 'nt':
        return path.open('rb')
    import ctypes
    import msvcrt
    from ctypes import wintypes

    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    create = kernel.CreateFileW
    create.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, wintypes.LPVOID,
                       wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
    create.restype = wintypes.HANDLE
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle.restype = wintypes.BOOL
    deadline = time.monotonic() + max_wait
    while True:
        handle = create(str(path), 0x80000000, 1 | 2 | 4, None, 3, 0x80, None)
        if handle != ctypes.c_void_p(-1).value:
            break
        error = ctypes.get_last_error()
        remaining = deadline - time.monotonic()
        if error not in (2, 5, 32, 33) or remaining <= 0:
            raise ctypes.WinError(error)
        time.sleep(min(.005, remaining))
    try:
        descriptor = msvcrt.open_osfhandle(handle, os.O_RDONLY | os.O_BINARY)
    except BaseException:
        kernel.CloseHandle(handle)
        raise
    try:
        return os.fdopen(descriptor, 'rb')
    except BaseException:
        os.close(descriptor)
        raise


def _read_json(path, max_wait=.2):
    with _open_receipt(path, max_wait) as file:
        raw = file.read(65537)
    if len(raw) > 65536:
        raise ValueError
    return json.loads(raw.decode('utf-8-sig'))


def backup_receipt(cfg, at):
    """Only the real F6 producer publishes a bound local-success receipt."""
    if not cfg.backup_receipt:
        return unknown('backup', at, 'backup_not_configured')
    try:
        manifest = _read_json(Path(cfg.backup_receipt), min(.2, cfg.collection_timeout_seconds / 2))
        if (manifest['owner'] not in ('interviewbuddy-encrypted-backup-v1', 'careerpilot-encrypted-backup-v1')
                or type(manifest['version']) is not int
                or manifest['version'] != 1 or manifest['owner_id'] != cfg.backup_owner_id
                or manifest['source_database'] != cfg.backup_database
                or manifest['status'] != 'ENCRYPTED_LOCAL_VERIFIED'
                or not re.fullmatch('[a-f0-9]{32}', manifest['backup_id'])
                or not re.fullmatch('[a-fA-F0-9]{64}', manifest['manifest_sha256'])):
            raise ValueError
        for name in ('database.dump.age', 'metadata.age'):
            member = manifest['files'][name]
            if (not re.fullmatch('[a-fA-F0-9]{64}', member['sha256']) or type(member['bytes']) is not int
                    or member['bytes'] <= 0):
                raise ValueError
        created = datetime.fromisoformat(manifest['created_at'].replace('Z', '+00:00'))
        completed = datetime.fromisoformat(manifest['completed_at'].replace('Z', '+00:00'))
        if created.tzinfo is None or completed.tzinfo is None or not created <= completed <= at:
            raise ValueError
        age = int((at - created).total_seconds())
        return measured('backup', at, age >= cfg.backup_max_seconds, 'backup_local_age',
                        {'age_seconds': age, 'coverage': 'local_encrypted_publication_receipt',
                         'offsite_status': 'NOT_OBSERVED', 'restore_verified': False})
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return unknown('backup', at, 'backup_receipt_invalid')


async def backup(db, cfg, at):
    return backup_receipt(cfg, at)


async def rsi_judge_fuse(db, cfg, at):
    """Alert observer for Online Judge runaway safety fuse (M2)."""
    try:
        from app.ai.rsi.online_judge import check_judge_safety_fuse

        status = await check_judge_safety_fuse(db, now=at)
        return measured(
            'rsi_judge_fuse',
            at,
            bool(status['tripped']),
            status['reason'] or 'online_judge_within_budget',
            status,
        )
    except Exception:
        return unknown('rsi_judge_fuse', at, 'rsi_judge_fuse_query_failed')


async def rsi_guardrail(db, cfg, at):
    """Alert observer evaluating active RSI canary/soak experiments (M3/M5)."""
    try:
        from app.ai.rsi.watchdog import collect_health_status, run_watchdog_once

        health_status = await collect_health_status(db)
        results = await run_watchdog_once(db, health_status=health_status, dry_run=False)
        rolled = [r for r in results if r.get('action') == 'auto_rollback']
        warnings = [w for r in results for w in ((r.get('verdict') or {}).get('warnings') or [])]
        return measured(
            'rsi_guardrail',
            at,
            bool(rolled),
            f'rsi_auto_rollback:{len(rolled)}' if rolled else 'rsi_experiments_healthy',
            {'checked': len(results), 'rolled_back': [r['slug'] for r in rolled], 'warnings': warnings[:10]},
        )
    except Exception:
        return unknown('rsi_guardrail', at, 'rsi_guardrail_eval_failed')


MONITORS = {'heartbeat': heartbeat, 'queue': queue, 'daily_cost': daily_cost,
            'model_errors': model_errors, 'backup': backup}
RSI_MONITORS = {'rsi_judge_fuse': rsi_judge_fuse, 'rsi_guardrail': rsi_guardrail}
ALL_MONITORS = {**MONITORS, **RSI_MONITORS}
