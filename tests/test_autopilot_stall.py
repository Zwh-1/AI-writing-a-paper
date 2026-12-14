import time
import pytest
from test_workbench import client,project
from test_cooperative_execution import live
from app import db,tasks,provider,expense_ledger_read,provider_identity,summary_billing
from app.ai_runtime import admission,work_plan


def test_unknown_local_work_lease_is_released_without_releasing_remote_account(client):
    task=live(client);pid=task['project_id']
    local=admission.acquire(task,[('global:work',3),('project:'+pid+':work',3)])
    remote=admission.acquire(task,[('account:test',1)])
    admission.release(local,unknown=True);admission.release(remote,unknown=True)
    assert {r['state'] for r in db.rows('SELECT state FROM runtime_resource_leases WHERE lease_id=?',(local.identity,))}=={'released'}
    assert db.one('SELECT state FROM runtime_resource_leases WHERE lease_id=?',(remote.identity,))['state']=='unknown'


def test_legacy_unknown_coordinator_slots_no_longer_exhaust_project_capacity(client):
    task=live(client);resources=[('global:work',8),('project:'+task['project_id']+':work',3)]
    for _ in range(3):
        grant=admission.acquire(task,resources)
        db.execute("UPDATE runtime_resource_leases SET state='unknown',expires_at=0 WHERE lease_id=?",(grant.identity,))
    admission.reconcile()
    acquired=admission.acquire(task,resources,timeout=.1)
    assert acquired and db.one("SELECT COUNT(*) n FROM runtime_resource_leases WHERE state='unknown'")['n']==0
    admission.release(acquired)


def test_releasing_coordinator_keeps_unit_unknown_and_does_not_replay_it(client):
    task=live(client)
    with pytest.raises(provider.ProviderError):
        work_plan.run(task,'original','summary',{'one':lambda:(_ for _ in ()).throw(provider.ProviderError('response unknown',unknown=True))})
    unit=work_plan.view(task)['units'][0]
    assert unit['status']=='outcome_unknown'
    admission.reconcile()
    assert db.one('SELECT status FROM work_units WHERE id=?',(unit['id'],))['status']=='outcome_unknown'
    assert not db.rows("SELECT lease_id FROM runtime_resource_leases WHERE state='unknown' AND resource_key='global:work'")


def test_billing_projection_retains_cross_project_and_null_actual_identity_without_bodies(client):
    ids=[]
    for index in range(2):
        pid=project(client);task=tasks.enqueue(pid,'provider_probe',{})
        meta={'provider':{'base_url':'https://example.invalid','model':'asked','protocol':'openai','currency':'USD'},'credential_hash':'credential','unused_prompt':'x'*500000}
        if index:meta['actual_provider']=None
        rid=db.uid();ids.append(rid)
        db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',(rid,task['id'],pid,'completed','asked','openai',db.dumps(meta),db.now()))
    rows={r['id']:r for r in expense_ledger_read.account_runs()}
    assert set(rows)==set(ids)
    assert provider_identity.effective(rows[ids[0]])['source']=='legacy_requested'
    assert provider_identity.effective(rows[ids[1]])['source']=='actual' and not provider_identity.effective(rows[ids[1]])['actual_known']
    assert all('unused_prompt' not in r['manifest'] and len(db.dumps(r['manifest']))<1000 for r in rows.values())


def test_background_billing_wake_does_not_interrupt_active_project(client,monkeypatch):
    task=live(client,'materials_rules_autopilot');pid=task['project_id']
    pending=tasks.enqueue(pid,'rules_ai',{'automatic':True,'budget_limit':5})
    db.execute("UPDATE tasks SET status='budget_blocked' WHERE id=?",(pending['id'],))
    monkeypatch.setattr(summary_billing,'reconcile',lambda *a,**k:pytest.fail('Background account scan during active workflow'))
    tasks.wake_rule_jobs()
    assert db.one('SELECT status FROM tasks WHERE id=?',(pending['id'],))['status']=='budget_blocked'


def test_budget_wake_does_not_requeue_work_blocked_by_unknown_expense(client,monkeypatch):
    from app import rule_pipeline,model_routing
    pid=project(client);task=tasks.enqueue(pid,'rules_ai',{'automatic':True,'budget_limit':5,'provider_profile':'primary'})
    rule_pipeline.ensure_job(task,db.loads(task['payload']))
    db.execute("UPDATE tasks SET status='budget_blocked',result=? WHERE id=?",(db.dumps({'budget':{'reservation':.05}}),task['id']))
    db.set_setting('expense_policy:'+pid,{'block_on_unresolved':True})
    rid=db.uid();db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(rid,task['id'],pid,'outcome_unknown','test','openai','{}',.1,db.now()))
    monkeypatch.setattr(summary_billing,'reconcile',lambda *a,**k:{'reconciled':False,'reason':'Unmatched bill'})
    monkeypatch.setattr(model_routing,'ready',lambda:False)
    tasks.wake_rule_jobs()
    assert db.one('SELECT status FROM tasks WHERE id=?',(task['id'],))['status']=='budget_blocked'
    db.execute("UPDATE generation_runs SET status='manually_settled',cost=.1 WHERE id=?",(rid,))
    tasks.wake_rule_jobs()
    assert db.one('SELECT status FROM tasks WHERE id=?',(task['id'],))['status']=='queued'
