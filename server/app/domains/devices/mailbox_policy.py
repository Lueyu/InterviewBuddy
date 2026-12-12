"""Source disclosure admission for new and historical mailbox tasks."""
from fastapi import HTTPException
from sqlalchemy import select
from app.models.device import DeviceTask
from app.domains.devices.task_kinds import ACTIVE_TASK_STATUSES
from app.platform.runtime.source_policy import can_run_device_task

def require_mailbox_admission(kind, params, *, new=False, device=None):
    if new and kind == 'source.import_url':
        raise HTTPException(409, detail={'code': 'WSS_IMPORT_REQUIRED', 'message': 'Repository import requires online consent-aware WSS.'})
    if not can_run_device_task(kind, params):
        raise HTTPException(403, detail={'code': 'SOURCE_ANALYSIS_LOCAL_ONLY', 'message': 'Cloud mailbox cannot request host source or accept old source lease uploads.'})
    if device is not None and kind != 'sandbox.verify_code' and 'source_disclosure_v1' not in (device.capabilities_json or []):
        raise HTTPException(409, detail={'code': 'LOCAL_ACTION_REQUIRED', 'message': 'Update the local device manually before source tasks; old clients do not enforce disclosure grants.'})

async def reject_old_source_tasks(session, workspace_id, now, device):
    pending = (await session.scalars(select(DeviceTask).where(DeviceTask.workspace_id == workspace_id, DeviceTask.status.in_(ACTIVE_TASK_STATUSES)).with_for_update())).all()
    for task in pending:
        unsupported_reader = task.kind != 'sandbox.verify_code' and task.device_id in (None, device.id) and 'source_disclosure_v1' not in (device.capabilities_json or [])
        if not can_run_device_task(task.kind, task.params_json or {}) or unsupported_reader:
            task.status = 'rejected'
            task.error_message = 'LOCAL_ACTION_REQUIRED: old source mailbox reader or deployment is no longer permitted'
            task.fencing_token = int(task.fencing_token or 0) + 1
            task.lease_token = task.lease_until = None
            task.updated_at = now
    await session.flush()
