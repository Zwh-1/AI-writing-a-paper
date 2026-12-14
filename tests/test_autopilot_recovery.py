from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
import pytest
from test_workbench import client,project
from app import db,tasks


def stopped(pid,kind='materials_rules_autopilot',payload=None):
    task=tasks.enqueue(pid,kind,payload or {'automatic':True,'budget_limit':5,'auto_publish':False,'requested_at':'original'})
    result={'materials':{'total':25,'automatic_completed':11},'rules':{'total':137,'automatic_completed':0},'complete':False,'checkpoint':'saved'}
    db.execute("UPDATE tasks SET status='outcome_unknown',result=?,error='远端未知',attempt=3 WHERE id=?",(db.dumps(result),task['id']))
    return task,result


def test_retry_reuses_active_recovery_and_leaves_original_checkpoint(client):
    pid=project(client);original,result=stopped(pid)
    responses=[client.post('/api/v1/tasks/'+original['id']+'/retry',json={}) for _ in range(3)]
    assert all(r.status_code==200 for r in responses),[r.text for r in responses]
    ids={r.json()['id'] for r in responses};assert len(ids)==1 and original['id'] not in ids
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE kind='materials_rules_autopilot' AND status='queued'")['n']==1
    saved=db.one('SELECT * FROM tasks WHERE id=?',(original['id'],))
    assert saved['status']=='outcome_unknown' and db.loads(saved['result'])==result
    next_task=responses[0].json();assert next_task['payload']['resume_task_id']==original['id']
    assert next_task['result']['checkpoint']=='saved' and next_task['result']['materials']==result['materials']
    assert next_task['payload']['auto_publish'] is False and next_task['payload']['budget_limit']==5
    assert not next_task['payload'].get('retry_unknown') and not next_task['payload'].get('acknowledge_possible_duplicate_charge')
    view=client.get('/api/v1/tasks/'+original['id']).json()
    assert view['recovery']['task']['id']==next_task['id'] and view['recovery']['task']['status']=='queued'


def test_legacy_queued_retry_is_reused_instead_of_creating_another(client):
    pid=project(client);original,_=stopped(pid)
    legacy=tasks.enqueue(pid,original['kind'],db.loads(original['payload']))
    response=client.post('/api/v1/tasks/'+original['id']+'/retry',json={'acknowledge_possible_duplicate_charge':True})
    assert response.status_code==200 and response.json()['id']==legacy['id']
    assert client.get('/api/v1/tasks/'+original['id']).json()['recovery']['task']['id']==legacy['id']


def test_expense_blocked_recovery_reports_live_reason_without_requeue_or_resend(client,monkeypatch):
    from app import expense_evidence
    pid=project(client);original,result=stopped(pid)
    db.set_setting('expense_policy:'+pid,{'block_on_unresolved':True})
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
               ('unknown-run',original['id'],pid,'outcome_unknown','test','openai','{}',.12,db.now()))
    responses=[client.post('/api/v1/tasks/'+original['id']+'/retry',json={}) for _ in range(2)]
    assert all(r.status_code==200 for r in responses),[r.text for r in responses]
    assert len({r.json()['id'] for r in responses})==1
    value=responses[0].json();assert value['status']=='budget_blocked'
    rechecked=client.post('/api/v1/tasks/'+value['id']+'/retry',json={})
    assert rechecked.status_code==200 and rechecked.json()['id']==value['id']
    assert value['result']['checkpoint']=='saved' and value['result']['pause_kind']=='expense_evidence'
    assert value['recovery']['blockers'][0]['request_count']==1 and value['recovery']['blockers'][0]['reserved']==.12
    assert db.one("SELECT COUNT(*) n FROM tasks WHERE status='queued'")['n']==0
    assert db.one("SELECT status,reserved FROM generation_runs WHERE id='unknown-run'")=={'status':'outcome_unknown','reserved':.12}
    db.execute("UPDATE generation_runs SET status='rejected' WHERE id='unknown-run'")
    resumed=client.post('/api/v1/tasks/'+original['id']+'/retry',json={}).json()
    assert resumed['status']=='queued' and resumed['id']!=value['id']


def test_exception_recovery_does_not_reuse_a_different_frozen_scope(client):
    pid=project(client)
    first,_=stopped(pid,'autopilot_exception_repair',{'budget_limit':5,'rule_ids':['a']})
    other=tasks.enqueue(pid,'autopilot_exception_repair',{'budget_limit':5,'rule_ids':['b']})
    response=client.post('/api/v1/tasks/'+first['id']+'/retry',json={})
    assert response.status_code==200 and response.json()['id']!=other['id']
    assert response.json()['payload']['rule_ids']==['a']


def test_enqueue_same_autopilot_scope_is_idempotent_under_concurrent_clicks(client):
    pid=project(client);barrier=Barrier(4)
    def create(_):
        barrier.wait();return tasks.enqueue(pid,'materials_rules_autopilot',{'budget_limit':5,'requested_at':'same'})['id']
    with ThreadPoolExecutor(4) as pool:ids=list(pool.map(create,range(4)))
    assert len(set(ids))==1


def unknown_for(pid,task,rid='unknown-billing'):
    db.set_setting('expense_policy:'+pid,{'block_on_unresolved':True})
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
               (rid,task['id'],pid,'outcome_unknown','test','openai',db.dumps({'purpose':'material_summary','material_file_name':'需核实资料.pdf','stage':'读取第一段'}),.12,db.now()))
    return rid


def test_billing_recovery_actually_queries_and_preserves_unknown_when_no_receipt(client,monkeypatch):
    from app import autopilot_recovery as recovery,request_receipts,summary_billing
    pid=project(client);original,_=stopped(pid);rid=unknown_for(pid,original);calls=[]
    def lookup(identity):
        assert db.active_transaction() is None
        calls.append(('receipt',identity));return {'recovered':False,'reason':'接口没有逐请求查询能力'}
    def reconcile(project,profile):
        assert db.active_transaction() is None
        calls.append(('bill',profile));return {'reconciled':False,'reason':'汇总范围不匹配'}
    monkeypatch.setattr(request_receipts,'lookup',lookup)
    monkeypatch.setattr(recovery,'billing_profile',lambda r:'material-summary')
    monkeypatch.setattr(summary_billing,'reconcile',reconcile)
    response=client.post('/api/v1/tasks/'+original['id']+'/retry',json={'reconcile_billing':True})
    assert response.status_code==200,response.text
    value=response.json();check=value['recovery']['billing_check']
    assert value['status']=='budget_blocked' and check['remaining_requests']==1
    assert [a['reason'] for a in check['attempts']]==['接口没有逐请求查询能力','汇总范围不匹配']
    assert check['new_generation_requests']==0 and not check['manually_closed']
    assert value['recovery']['requests'][0]['id']==rid and value['recovery']['requests'][0]['material_name']=='需核实资料.pdf'
    assert value['recovery']['budget']['unknown_reserved']==.12
    repeated=client.post('/api/v1/tasks/'+value['id']+'/retry',json={'reconcile_billing':True})
    assert repeated.status_code==200 and repeated.json()['id']==value['id'] and len(calls)==2
    saved=db.one('SELECT status,cost,reserved FROM generation_runs WHERE id=?',(rid,))
    assert saved=={'status':'outcome_unknown','cost':None,'reserved':.12}
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n']==1


def test_matching_bill_unblocks_and_resumes_only_after_rechecking_policy(client,monkeypatch):
    from app import autopilot_recovery as recovery,request_receipts,summary_billing
    pid=project(client);original,result=stopped(pid);rid=unknown_for(pid,original)
    monkeypatch.setattr(request_receipts,'lookup',lambda r:{'recovered':False,'reason':'无远端编号'})
    monkeypatch.setattr(recovery,'billing_profile',lambda r:'material-summary')
    def reconciled(project,profile):
        # Synthetic verified receipt: the real adapter owns matching and settlement.
        assert db.active_transaction() is None
        db.execute("UPDATE generation_runs SET status='completed',cost=.08 WHERE id=?",(rid,))
        return {'reconciled':True,'amount':.08}
    monkeypatch.setattr(summary_billing,'reconcile',reconciled)
    value=client.post('/api/v1/tasks/'+original['id']+'/retry',json={'reconcile_billing':True}).json()
    assert value['status']=='queued' and value['result']['checkpoint']==result['checkpoint']
    assert not value['recovery']['blockers'] and value['recovery']['billing_check']['remaining_requests']==0
    assert db.one('SELECT COUNT(*) n FROM generation_runs')['n']==1


def test_historical_account_missing_does_not_query_another_account(client,monkeypatch):
    from app import autopilot_recovery as recovery,request_receipts,summary_billing
    pid=project(client);original,_=stopped(pid);unknown_for(pid,original)
    monkeypatch.setattr(request_receipts,'lookup',lambda r:{'recovered':False,'reason':'无远端编号'})
    monkeypatch.setattr(recovery,'billing_profile',lambda r:None)
    monkeypatch.setattr(summary_billing,'reconcile',lambda *a:pytest.fail('Must not query unrelated current account'))
    value=client.post('/api/v1/tasks/'+original['id']+'/retry',json={'reconcile_billing':True}).json()
    assert value['status']=='budget_blocked'
    assert '历史请求匹配' in value['recovery']['billing_check']['attempts'][-1]['reason']


def test_reconcile_with_no_blockers_sends_no_remote_queries(client,monkeypatch):
    from app import request_receipts,summary_billing
    pid=project(client);original,_=stopped(pid)
    monkeypatch.setattr(request_receipts,'lookup',lambda *a:pytest.fail('No receipt needed'))
    monkeypatch.setattr(summary_billing,'reconcile',lambda *a:pytest.fail('No billing needed'))
    assert client.post('/api/v1/tasks/'+original['id']+'/retry',json={'reconcile_billing':True}).json()['status']=='queued'


def test_recovery_distinguishes_saved_history_from_current_validation(client):
    from test_workbench import file
    pid=project(client);original,_=stopped(pid);f=file(client,pid,'当前原文包含完整要求。',role='rules')
    db.execute('INSERT INTO material_summaries VALUES(?,?,?,?,?,?,?)',(f['id'],'old-hash','old-provider','{}','old-model',original['id'],db.now()))
    db.execute('INSERT INTO material_summary_parts VALUES(?,?,?,?)',(f['id'],'old-part','{}',db.now()))
    view=client.get('/api/v1/tasks/'+original['id']).json()
    assert view['recovery']['preserved_results']['saved_summaries']==1
    assert view['recovery']['preserved_results']['saved_part_files']==1
    assert not view['result']['complete']


def test_old_recovery_url_resolves_latest_paused_attempt_after_multiple_resumes(client):
    pid=project(client);original,_=stopped(pid)
    one=client.post('/api/v1/tasks/'+original['id']+'/retry',json={}).json()
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(one['id'],))
    two=client.post('/api/v1/tasks/'+one['id']+'/retry',json={}).json()
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(two['id'],))
    three=client.post('/api/v1/tasks/'+two['id']+'/retry',json={}).json()
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(three['id'],))
    for tid in (original['id'],one['id'],two['id']):
        view=client.get('/api/v1/tasks/'+tid).json()
        assert view['recovery']['task']['id']==three['id']


def test_active_own_request_is_pending_capacity_not_manual_recovery_blocker(client):
    from app import autopilot_recovery as recovery
    pid=project(client);t=tasks.enqueue(pid,'materials_rules_autopilot',{'budget_limit':5})
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(t['id'],))
    rid=unknown_for(pid,t);db.execute("UPDATE generation_runs SET status='sent' WHERE id=?",(rid,))
    value=client.get('/api/v1/tasks/'+t['id']).json()
    assert value['recovery']['blockers']==[] and value['recovery']['requests']==[]
    assert recovery.blockers(pid)[0]['request_count']==1  # Financial policy remains strict.
    db.execute("UPDATE generation_runs SET status='outcome_unknown' WHERE id=?",(rid,))
    assert client.get('/api/v1/tasks/'+t['id']).json()['recovery']['blockers'][0]['request_count']==1


def test_historical_view_does_not_mislabel_current_child_request_as_unknown(client):
    pid=project(client);old,_=stopped(pid);new=client.post('/api/v1/tasks/'+old['id']+'/retry',json={}).json()
    db.execute("UPDATE tasks SET status='running' WHERE id=?",(new['id'],))
    child=tasks.enqueue(pid,'provider_probe',{'parent_task_id':new['id']})
    rid=unknown_for(pid,child);db.execute("UPDATE generation_runs SET status='sent' WHERE id=?",(rid,))
    view=client.get('/api/v1/tasks/'+old['id']).json()
    assert view['recovery']['task']['id']==new['id'] and not view['recovery']['blockers']
