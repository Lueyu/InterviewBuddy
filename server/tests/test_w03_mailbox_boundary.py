"""Mailbox admission and consumption must not bypass WSS disclosure policy."""
import json
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from uuid import uuid4
import httpx
import pytest
from fastapi import HTTPException
from app.domains.devices.service import enqueue_device_task, claim_next_task, complete_task, progress_task

@pytest.mark.asyncio
@pytest.mark.parametrize('kind,params', [('project.scan', {'repo':'demo'}), ('project.refresh_card', {'repo':'demo'}), ('project.deep_dive', {'repo':'demo', 'question':'where?'}), ('project.git_digest', {'repo':'demo','argv':['git','show','HEAD:a.py']}), ('knowledge.search', {'repo':'demo','query':'secret'}), ('profile.pull', {}), ('sandbox.run_repo_tests', {'repo':'demo','command_key':'unit'}), ('source.import_url', {'url':'https://github.com/example/demo'})])
async def test_cloud_mailbox_enqueue_rejects_host_work_before_db(monkeypatch, kind, params):
    monkeypatch.setenv('DEPLOYMENT_PROFILE','cloud')
    with pytest.raises(HTTPException) as error:
        await enqueue_device_task(None, workspace_id=1, account_id=None, kind=kind, params=params)
    assert error.value.detail['code'] in {'SOURCE_ANALYSIS_LOCAL_ONLY','WSS_IMPORT_REQUIRED','LOCAL_ACTION_REQUIRED'}

@pytest.mark.asyncio
@pytest.mark.parametrize('profile,code',[('cloud','SOURCE_ANALYSIS_LOCAL_ONLY'),('self_hosted','LOCAL_ACTION_REQUIRED')])
async def test_old_cloud_source_lease_cannot_upload_and_is_rejected_on_claim(monkeypatch, db_session, test_workspace,profile,code):
    from app.models.device import Device, DeviceTask
    monkeypatch.setenv('DEPLOYMENT_PROFILE',profile)
    now=datetime.now(timezone.utc)
    device=Device(workspace_id=test_workspace.id,name='isolated',token_prefix='test',token_hash=uuid4().hex*2,scopes_json=['tasks:poll'],capabilities_json=[],repos_json=[])
    db_session.add(device)
    await db_session.flush()
    task=DeviceTask(id='dt_'+uuid4().hex,workspace_id=test_workspace.id,device_id=device.id,kind='project.git_digest',params_json={'repo':'demo','argv':['git','show','HEAD:a.py']},status='leased',lease_token='old',fencing_token=1,lease_until=now+timedelta(minutes=5),expires_at=now+timedelta(hours=1))
    db_session.add(task)
    await db_session.commit()
    for fn,extra in [(complete_task,{'result':{'stdout':'RAW_SOURCE_CANARY'}}),(progress_task,{'progress':{'stdout':'RAW_SOURCE_CANARY'}})]:
        with pytest.raises(HTTPException) as error:
            await fn(db_session,device=device,task_id=task.id,lease_token='old',fencing_token=1,**extra)
        assert error.value.detail['code']==code
    assert task.result_json in (None,{}) and task.progress_json in (None,{})
    assert await claim_next_task(db_session,device) is None
    assert task.status=='rejected' and task.lease_token is None and task.fencing_token==2

@pytest.mark.parametrize('kind,params', [('project.git_digest',{'repo':'demo','argv':['git','show','HEAD:a.py']}),('knowledge.search',{'repo':'demo','op':'read_slices','slices':[{'path':'a.py'}]}),('sandbox.run_repo_tests',{'repo':'demo','command_key':'unit'})])
def test_consumer_reloads_local_grant_before_handler(monkeypatch,tmp_path,kind,params):
    from interviewbuddy_cli import device_agent
    from interviewbuddy_cli.local_policy import LocalPolicyDecision
    from interviewbuddy_cli.state_db import ensure_ib_layout,save_device_policy
    monkeypatch.chdir(tmp_path)
    home=ensure_ib_layout(tmp_path/'ib'); repo=tmp_path/'repo'; repo.mkdir()
    grant={'url':'https://example.invalid/demo','local_path':str(repo),'transfer_scope':'source','purpose':'source_analysis','server_url':'https://selfhost.example'}
    policy={'require_explicit_source_grant':True,'repos':{'demo':{'path':str(repo),'allow_excerpts':True,'test_commands':{'unit':['pytest','-q']}}},'approvals':{kind:'auto'},'repository_import_grants':[grant]}
    save_device_policy(home,{**policy,'repository_import_grants':[]})
    events=[]; called=[]
    def transport(request):
        events.append((request.url.path,json.loads(request.content or b'{}')))
        return httpx.Response(200,json={'ok':True})
    client=httpx.Client(base_url='https://selfhost.example',transport=httpx.MockTransport(transport))
    worker=device_agent.DeviceAgentWorker(ib_home=home,server_url='https://selfhost.example',device_token='synthetic',client=client)
    monkeypatch.setitem(device_agent._TASK_HANDLERS,kind,lambda *args: called.append(True) or {'stdout':'allowed source'})
    task={'id':'old','kind':kind,'params':params,'lease_token':'lt','fencing_token':1}
    if kind == 'sandbox.run_repo_tests':
        worker.state_db.record_approval('old', kind, 'repo_test:demo:unit', decision='approved')
    stale=LocalPolicyDecision(allowed=True,action='execute',reason_code='OK',message='cached',resolved_repo_path=repo)
    assert worker._execute_task(task,stale,policy)
    assert not called and events[-1][0].endswith('/reject')
    save_device_policy(home,policy)
    assert worker._execute_task(task,stale,{})
    assert called==[True] and events[-1][0].endswith('/complete')
    grant['server_url']='https://different.example'; save_device_policy(home,policy)
    assert worker._execute_task(task,stale,policy)
    assert called==[True] and events[-1][0].endswith('/reject')


def test_relative_source_path_is_bound_to_repo_not_codex_cwd(monkeypatch,tmp_path):
    from interviewbuddy_cli.local_policy import evaluate_edge_path_access
    root=tmp_path/'repo';root.mkdir();(root/'a.py').write_text('safe')
    cwd=tmp_path/'.codex';cwd.mkdir();monkeypatch.chdir(cwd)
    pol={'mode':'workspace','repos':{'demo':{'path':str(root)}}}
    assert evaluate_edge_path_access(pol,repo='demo',path='a.py').allowed
    assert not evaluate_edge_path_access(pol,repo='demo',path='.env').allowed
    assert not evaluate_edge_path_access(pol,repo='demo',path='../.ssh/id_rsa').allowed


def test_old_import_handler_rejects_missing_grant_before_fetch(monkeypatch,tmp_path):
    from interviewbuddy_cli import device_agent
    from interviewbuddy_cli.local_policy import LocalPolicyDecision
    clone=[]
    monkeypatch.setattr(device_agent,'hardened_git_clone',lambda *a,**k:clone.append(True))
    task={'id':'old','kind':'source.import_url','params':{'url':'https://github.com/example/demo'}}
    with pytest.raises(PermissionError,match='SOURCE_DISCLOSURE_NOT_AUTHORIZED'):
        device_agent._handle_source_import_url(task,LocalPolicyDecision(allowed=True,action='execute',reason_code='OK',message='old'),SimpleNamespace(ib_home=tmp_path,server_url='https://selfhost.example'))
    assert not clone


def test_revoke_during_handler_discards_result_before_upload(monkeypatch,tmp_path):
    from interviewbuddy_cli import device_agent
    from interviewbuddy_cli.local_policy import LocalPolicyDecision
    from interviewbuddy_cli.state_db import ensure_ib_layout,save_device_policy
    monkeypatch.chdir(tmp_path)
    home=ensure_ib_layout(tmp_path/'ib'); repo=tmp_path/'repo';repo.mkdir()
    grant={'url':'https://example.invalid/demo','local_path':str(repo),'transfer_scope':'source','purpose':'source_analysis','server_url':'https://selfhost.example'}
    policy={'require_explicit_source_grant':True,'repos':{'demo':{'path':str(repo)}},'repository_import_grants':[grant]}
    save_device_policy(home,policy)
    events=[]
    def transport(request):
        events.append((request.url.path,json.loads(request.content or b'{}')))
        return httpx.Response(200,json={'ok':True})
    def handler(*args):
        save_device_policy(home,{**policy,'repository_import_grants':[]})
        return {'stdout':'DO_NOT_TRANSMIT_SOURCE_CANARY'}
    monkeypatch.setitem(device_agent._TASK_HANDLERS,'project.git_digest',handler)
    worker=device_agent.DeviceAgentWorker(ib_home=home,server_url='https://selfhost.example',device_token='synthetic',client=httpx.Client(base_url='https://selfhost.example',transport=httpx.MockTransport(transport)))
    task={'id':'old','kind':'project.git_digest','params':{'repo':'demo'},'lease_token':'lt','fencing_token':1}
    worker._execute_task(task,LocalPolicyDecision(allowed=True,action='execute',reason_code='OK',message='old'),{})
    assert events[-1][0].endswith('/fail')
    assert 'DO_NOT_TRANSMIT_SOURCE_CANARY' not in json.dumps(events)
