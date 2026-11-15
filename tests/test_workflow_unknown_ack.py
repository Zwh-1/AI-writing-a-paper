import pytest
from test_workbench import client, project
from app import db, provider
from app.ai_runtime import receipts, parallel


def setup_task(client,status='outcome_unknown',acknowledge=False):
    pid=project(client);tid=db.uid();rid=db.uid();stamp=db.now()
    payload={'acknowledged_run_ids':[rid]} if acknowledge else {}
    db.execute('INSERT INTO tasks(id,project_id,kind,payload,status,attempt,created_at,updated_at) VALUES(?,?,?,?,?,?,?,?)',
        (tid,pid,'write_paper',db.dumps(payload),'running',1,stamp,stamp))
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
        (rid,tid,pid,status,'test-model','openai','{}',stamp))
    return {'id':tid,'project_id':pid,'attempt':1,'payload':db.dumps(payload)},rid


def test_unacknowledged_unknown_is_still_blocked(client):
    task,rid=setup_task(client)
    with pytest.raises(provider.ProviderError):receipts.unresolved(task)


def test_persisted_author_ack_allows_only_own_unknown_without_settling_it(client):
    task,rid=setup_task(client,acknowledge=True)
    receipts.unresolved({**task,'payload':'{}'})
    assert db.one('SELECT status FROM generation_runs WHERE id=?',(rid,))['status']=='outcome_unknown'


@pytest.mark.parametrize('status',['pending','sent'])
def test_ack_cannot_admit_an_unscoped_request_still_in_flight(client,status):
    task,rid=setup_task(client,status,True)
    with pytest.raises(provider.ProviderError):receipts.unresolved(task)


def test_transient_task_payload_cannot_forge_an_acknowledgement(client):
    task,rid=setup_task(client)
    with pytest.raises(provider.ProviderError):
        receipts.unresolved({**task,'payload':db.dumps({'acknowledged_run_ids':[rid]})})


def test_current_parallel_execution_remains_allowed(client,monkeypatch):
    task,rid=setup_task(client,'sent')
    monkeypatch.setattr(parallel,'active_run_ids',lambda _: {rid})
    receipts.unresolved(task)


@pytest.mark.parametrize('status,acknowledge,expected',[
    ('outcome_unknown',True,ValueError),
    ('outcome_unknown',False,provider.ProviderError),
    ('sent',True,provider.ProviderError),
    ('pending',True,provider.ProviderError),
])
def test_parallel_gate_does_not_mask_schema_errors_behind_an_acknowledged_old_request(client,status,acknowledge,expected):
    task,rid=setup_task(client,status,acknowledge)
    def invalid():raise ValueError('actual schema problem')
    with pytest.raises(expected) as error:
        parallel._execute(task,{'schema':invalid},1,lambda fn:fn())
    if expected is ValueError:assert str(error.value)=='actual schema problem'
    assert db.one('SELECT status FROM generation_runs WHERE id=?',(rid,))['status']==status
