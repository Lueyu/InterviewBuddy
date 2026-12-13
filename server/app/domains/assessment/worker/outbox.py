"""测评计分结果 PG Outbox 与本地文件 Outbox 幂等持久化、恢复与过期清扫（F1/F8）。"""
from __future__ import annotations

import sys
import asyncio
from contextvars import ContextVar
import json
import logging
import os
import time
from copy import deepcopy
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from uuid import uuid4

from sqlalchemy import delete, select
from sqlalchemy.dialects.postgresql import insert as pg_insert

from app.platform.i18n.generation import generation_message, saved_language
from app.platform.i18n.core import message as localized_message
from app.models import AssessmentStepOutbox, CompetencySnapshot, ScoringRun, ScoringStep, SkillState, Trace, Workspace
from app.ai.telemetry.http_middleware import bind_correlation_context, current_correlation_id, current_trace_id, get_logger
from app.domains.assessment import jobs
from app.ai.eval.rubric_contract import JUDGE_VERSION, AssessmentJudgeError, Judgement, validate_judgement
from app.domains.assessment.versions import digest
from app.domains.bank.practice import is_bank_practice_snapshot
from app.platform.runtime.failure_signals import FailureCode, record_failure
from app.platform.runtime.lease_execution import ConfirmedLease, LostLease, run_with_lease
from app.ai.llm.adapter import AgentAdapter
from app.ai.eval.rubric_judge import judge_frozen_answer
from app.ai.llm.billing import BillingScope
from app.domains.project.runtime_cfg import model_fingerprint


def _pkg():
    return sys.modules[__package__]

log=logging.getLogger('interviewbuddy.assessment_worker')
_DEFAULT_OUTBOX_ROOT=Path(__file__).resolve().parents[5] / 'personal' / 'assessment-outbox'
OUTBOX_ROOT=_DEFAULT_OUTBOX_ROOT
OUTBOX_TTL_SECONDS=7*24*3600
OUTBOX_SWEEP_LIMIT=50
_outbox_scan=None
_outbox_scan_folder=None


def pg_outbox_identity(row: AssessmentStepOutbox) -> dict:
    return {
        'storage': 'postgresql',
        'run_id': int(row.run_id),
        'step_id': int(row.step_id),
        'input_hash': str(row.input_hash),
        'generation': int(row.generation),
        'fencing_token': int(row.fencing_token),
        'sha256': str(row.result_sha256),
    }


async def save_pg_outbox(factory, claim, result: dict) -> dict:
    """Persist validated paid grading result into PostgreSQL `assessment_step_outbox` idempotently."""
    result_sha = digest(result)
    workspace_id = getattr(claim, 'workspace_id', None)
    async with factory() as session:
        # Match global Exam -> ScoringRun -> ScoringStep -> AssessmentStepOutbox lock order
        # and verify DB fencing/ownership before writing so stale workers never overwrite newer steps.
        step, run = await jobs.owned(session, claim)
        if not step or not run:
            await session.commit()
            raise LostLease
        if workspace_id is None:
            workspace_id = run.workspace_id
        if workspace_id is None:
            raise ValueError('missing workspace_id for outbox')
        stmt = (
            pg_insert(AssessmentStepOutbox)
            .values(
                step_id=claim.step_id,
                run_id=claim.run_id,
                workspace_id=workspace_id,
                input_hash=claim.input_hash,
                generation=claim.generation,
                fencing_token=claim.fencing_token,
                result_sha256=result_sha,
                result_json=result,
            )
            .on_conflict_do_update(
                index_elements=['step_id', 'input_hash'],
                set_={
                    'run_id': claim.run_id,
                    'workspace_id': workspace_id,
                    'generation': claim.generation,
                    'fencing_token': claim.fencing_token,
                    'result_sha256': result_sha,
                    'result_json': result,
                    'acknowledged_at': None,
                },
                where=(
                    (AssessmentStepOutbox.generation < claim.generation)
                    | (
                        (AssessmentStepOutbox.generation == claim.generation)
                        & (AssessmentStepOutbox.fencing_token < claim.fencing_token)
                    )
                ),
            )
            .returning(AssessmentStepOutbox)
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is not None:
            identity = pg_outbox_identity(row)
            await session.commit()
            return identity
        await session.commit()
        row = await session.scalar(
            select(AssessmentStepOutbox).where(
                AssessmentStepOutbox.step_id == claim.step_id,
                AssessmentStepOutbox.input_hash == claim.input_hash,
            )
        )
        if (
            row is None
            or row.generation != claim.generation
            or row.fencing_token != claim.fencing_token
            or row.result_sha256 != result_sha
            or row.result_sha256 != digest(row.result_json)
        ):
            raise ValueError('pg outbox collision or corrupt digest')
        return pg_outbox_identity(row)


async def recoverable_pg_outbox_in_session(session, claim) -> tuple[dict | None, dict | None]:
    """Load and strictly revalidate a cross-node PG outbox result using an existing session."""
    try:
        row = await session.scalar(
            select(AssessmentStepOutbox).where(
                AssessmentStepOutbox.step_id == claim.step_id,
                AssessmentStepOutbox.input_hash == claim.input_hash,
                AssessmentStepOutbox.generation == claim.generation,
            )
        )
        if row is None:
            return None, None
        claim_ws = getattr(claim, 'workspace_id', None)
        if (
            not isinstance(row.result_json, dict)
            or row.run_id != claim.run_id
            or (claim_ws is not None and row.workspace_id != claim_ws)
            or not (1 <= int(row.fencing_token) <= int(claim.fencing_token))
            or row.result_sha256 != digest(row.result_json)
        ):
            record_failure(FailureCode.OUTBOX_INVALID)
            return None, None
        identity = pg_outbox_identity(row)
        saved_result = row.result_json
        validated = _lazy_validate_outbox(saved_result, claim, source_flag='recovered_from_pg_outbox')
        return identity, validated
    except (OSError, ValueError, TypeError, KeyError, RecursionError, AssessmentJudgeError):
        record_failure(FailureCode.OUTBOX_INVALID)
        return None, None


async def recoverable_pg_outbox(factory, claim) -> tuple[dict | None, dict | None]:
    """Load and strictly revalidate a cross-node PG outbox result for `(step_id, input_hash)`."""
    try:
        async with factory() as session:
            return await recoverable_pg_outbox_in_session(session, claim)
    except (OSError, ValueError, TypeError, KeyError, RecursionError, AssessmentJudgeError):
        record_failure(FailureCode.OUTBOX_INVALID)
        return None, None


async def sweep_pg_outbox(factory, *, ttl_seconds=OUTBOX_TTL_SECONDS, limit=OUTBOX_SWEEP_LIMIT) -> int:
    """Delete only acknowledged PG outbox rows past TTL whose step is durably SUCCEEDED."""
    try:
        async with factory() as session:
            from app.platform.runtime.recovery_control import require_normal

            await require_normal(session)
            q = (
                select(AssessmentStepOutbox.id)
                .join(ScoringStep, ScoringStep.id == AssessmentStepOutbox.step_id)
                .join(ScoringRun, ScoringRun.id == AssessmentStepOutbox.run_id)
                .where(
                    AssessmentStepOutbox.acknowledged_at.is_not(None),
                    ScoringStep.status == 'SUCCEEDED',
                    ScoringStep.input_hash == AssessmentStepOutbox.input_hash,
                    ScoringRun.generation == AssessmentStepOutbox.generation,
                )
            )
            if ttl_seconds > 0:
                cutoff = jobs.now() - timedelta(seconds=ttl_seconds)
                q = q.where(AssessmentStepOutbox.acknowledged_at <= cutoff)
            ids = list((await session.scalars(q.order_by(AssessmentStepOutbox.id).limit(max(0, min(limit, OUTBOX_SWEEP_LIMIT))))).all())
            if not ids:
                return 0
            res = await session.execute(delete(AssessmentStepOutbox).where(AssessmentStepOutbox.id.in_(ids)))
            await session.commit()
            return int(res.rowcount or 0)
    except Exception:
        record_failure(FailureCode.OUTBOX_CLEANUP)
        return 0


def outbox_identity(path):
    if path.is_symlink() or path.stat().st_size > 2_000_000:
        raise ValueError('invalid outbox record')
    saved=json.loads(path.read_text(encoding='utf-8'))
    if not isinstance(saved,dict) or not isinstance(saved.get('result'),dict):
        raise ValueError('invalid outbox record')
    if saved.get('schema')!=2:return None  # Legacy records may replay, but never sweep.
    for key in ('run_id','step_id','generation','fencing_token'):
        if type(saved.get(key)) is not int or saved[key]<1:raise ValueError('invalid outbox identity')
    if not isinstance(saved.get('input_hash'),str):raise ValueError('invalid outbox identity')
    identity={key:saved[key] for key in ('database_scope','run_id','step_id','generation','input_hash','fencing_token','sha256')}
    if identity['sha256']!=digest(saved['result']) or identity['database_scope']!=path.parent.name:
        raise ValueError('invalid outbox digest or scope')
    if path.name!=_record_name(identity):raise ValueError('invalid outbox filename')
    return identity


def _record_name(identity):
    return (f"{identity['run_id']}-{identity['step_id']}-{identity['input_hash']}"
            f"-g{identity['generation']}-f{identity['fencing_token']}-{identity['sha256']}.json")


async def acknowledged_outbox(factory,identity):
    if identity is None:return False
    async with factory() as session:
        from app.platform.runtime.recovery_control import require_normal
        await require_normal(session)
        row=(await session.execute(select(ScoringStep,ScoringRun).join(ScoringRun)
            .where(ScoringStep.id==identity['step_id'],ScoringRun.id==identity['run_id']))).first()
        if not row:return False
        step,run=row
        return (step.status=='SUCCEEDED' and step.input_hash==identity['input_hash']
            and run.generation==identity['generation']
            and any(attempt.get('outbox_identity')==identity and attempt.get('outcome')=='SUCCEEDED'
                    for attempt in step.attempts))


async def remove_acknowledged_outbox(factory,path,identity):
    # Result paths are immutable and include producer fence and result digest.
    # Writers use exclusive hard-link installation, never replacement of this path.
    try:
        if identity is None or outbox_identity(path)!=identity:return False
        if not await acknowledged_outbox(factory,identity):return False
        path.unlink()
        return True
    except (OSError,ValueError,TypeError,KeyError):
        record_failure(FailureCode.OUTBOX_CLEANUP)
        return False


async def sweep_outbox(factory,database_identity,*,ttl_seconds=OUTBOX_TTL_SECONDS,limit=OUTBOX_SWEEP_LIMIT):
    """Scan PG outbox (default) or legacy database folder; age never substitutes for application ACK."""
    global _outbox_scan,_outbox_scan_folder
    if _pkg().OUTBOX_ROOT==_DEFAULT_OUTBOX_ROOT:
        return await sweep_pg_outbox(factory,ttl_seconds=ttl_seconds,limit=limit)
    folder=_pkg().OUTBOX_ROOT/digest(database_identity)[:24]
    if folder.is_symlink() or not folder.is_dir():return 0
    removed=0
    try:
        async with factory() as session:
            from app.platform.runtime.recovery_control import require_normal
            await require_normal(session)
        if _outbox_scan_folder!=folder or _outbox_scan is None:
            if _outbox_scan is not None:_outbox_scan.close()
            _outbox_scan=os.scandir(folder)
            _outbox_scan_folder=folder
        for _ in range(max(0,min(limit,OUTBOX_SWEEP_LIMIT))):
            entry=next(_outbox_scan,None)
            if entry is None:
                _outbox_scan.close();_outbox_scan=None
                break
            if entry.is_symlink() or not entry.name.endswith('.json'):continue
            path=Path(entry.path)
            if time.time()-entry.stat().st_mtime<ttl_seconds:continue
            try:identity=outbox_identity(path)
            except (OSError,ValueError,TypeError,KeyError):
                record_failure(FailureCode.OUTBOX_INVALID)
                continue
            removed+=bool(await remove_acknowledged_outbox(factory,path,identity))
    except Exception:
        record_failure(FailureCode.OUTBOX_CLEANUP)
    return removed


def recoverable_outbox(base,claim):
    paths=[]
    if base.exists():paths.append(base)
    if base.parent.is_symlink():raise ValueError('invalid outbox scope')
    if base.parent.exists():
        with os.scandir(base.parent) as entries:
            for entry in entries:
                if entry.name.startswith(base.stem+f'-g{claim.generation}-') and entry.name.endswith('.json'):
                    paths.append(Path(entry.path))
                    if len(paths)>OUTBOX_SWEEP_LIMIT:raise ValueError('outbox recovery limit')
    for path in sorted(paths):
        try:
            outbox_identity(path)
            result=_pkg().cached_result(path,claim)
        except (OSError,ValueError,TypeError,KeyError,RecursionError,AssessmentJudgeError):
            record_failure(FailureCode.OUTBOX_INVALID)
            continue
        if result is not None:return path,result
    return None,None


def outbox_path(database_identity,claim):
    folder=_pkg().OUTBOX_ROOT/digest(database_identity)[:24]
    path=folder/f'{claim.run_id}-{claim.step_id}-{claim.input_hash}.json'
    if not path.resolve().is_relative_to(_pkg().OUTBOX_ROOT.resolve()):raise ValueError('invalid outbox scope')
    return path


def save_outbox(path,claim,result):
    path.parent.mkdir(parents=True,exist_ok=True)
    identity={'database_scope':path.parent.name,'run_id':claim.run_id,'step_id':claim.step_id,
        'input_hash':claim.input_hash,'generation':claim.generation,'fencing_token':claim.fencing_token,
        'sha256':digest(result)}
    payload={**identity,'schema':2,'completed_at':jobs.now().isoformat(),'result':result}
    target=path.parent/_record_name(identity)
    temp=path.with_suffix(f'.{uuid4().hex}.partial')
    try:
        with temp.open('x',encoding='utf-8') as stream:
            json.dump(payload,stream,ensure_ascii=False,allow_nan=False);stream.flush();os.fsync(stream.fileno())
        try:os.link(temp,target)  # Atomic exclusive install; no worker can replace a result.
        except FileExistsError:
            if outbox_identity(target)!=identity:raise ValueError('outbox collision')
    finally:
        temp.unlink(missing_ok=True)
    return target


def _lazy_validate_outbox(result: dict, claim, *, source_flag: str = 'recovered_from_local_outbox') -> dict:
    from app.domains.assessment.worker.evaluator import _validate_outbox_result
    return _validate_outbox_result(result, claim, source_flag=source_flag)
