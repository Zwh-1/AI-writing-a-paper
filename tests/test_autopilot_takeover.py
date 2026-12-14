import pytest
from test_workbench import client, project
from test_ai_autopilot import seed, fake_model
from app import db, tasks, security, provider, ai_autopilot as auto, rule_governance


def running(pid):
    task=tasks.enqueue(pid,auto.KIND,{'automatic':True,'budget_limit':5,'auto_publish':False,'requested_at':'original'})
    db.execute("UPDATE tasks SET status='running',attempt=1,result=? WHERE id=?",(db.dumps({'checkpoint':'retained','complete':False}),task['id']))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


@pytest.mark.parametrize('remote_status',['completed','completed_invalid','sent','pending','outcome_unknown'])
def test_interrupted_coordinator_requeues_checkpoint_without_raw_generation_result(client,remote_status):
    pid=project(client);task=running(pid)
    blob=security.put_blob(b'{"decisions":[]}')
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',
               ('saved',task['id'],pid,remote_status,'test','openai',db.dumps({'output_blob':blob}),db.now()))
    tasks._recover_owned_task(task)
    recovered=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert recovered['status']=='queued' and recovered['error'] is None
    assert db.loads(recovered['result'])=={'checkpoint':'retained','complete':False}
    assert db.one('SELECT status FROM generation_runs WHERE id=?',('saved',))['status']==('outcome_unknown' if remote_status in ('sent','pending') else remote_status)


def test_start_continues_existing_scope_and_refreshes_old_task_link(client,monkeypatch):
    pid=project(client);task=running(pid)
    db.execute("UPDATE tasks SET status='incomplete' WHERE id=?",(task['id'],))
    monkeypatch.setattr(security,'key_status',lambda:{'configured':True})
    new=auto.start(pid,{'budget_limit':4,'auto_publish':True,'follow_imports':False})
    payload=db.loads(new['payload'])
    assert payload['requested_at']=='original' and payload['resume_task_id']==task['id']
    assert payload['budget_limit']==4 and payload['auto_publish'] is True
    assert db.loads(new['result'])['checkpoint']=='retained'
    assert auto.start(pid,{'budget_limit':4})['id']==new['id']
    from app.autopilot_recovery import linked
    assert linked(task)['id']==new['id']
    assert auto.policy(pid)['enabled'] is False


def test_recovered_flow_reuses_completed_response_and_finishes_remaining_rules(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch);task=running(pid)
    job_id=__import__('app.rule_pipeline',fromlist=['ensure_job']).ensure_job(task,db.loads(task['payload']))
    item={'id':'F0','file_ids':[f['id']],'text':'saved input','pages':[{'page':1,'text':'saved input'}]}
    fingerprint=auto.digest([auto.VERSION,auto.digest(auto.SYSTEM),'materials',[item],0])
    blob=security.put_blob(db.dumps({'decisions':[{'id':'F0','saved':True}]}).encode())
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,cost,created_at) VALUES(?,?,?,?,?,?,?,?,?)',
               ('replay',task['id'],pid,'completed','test','openai',db.dumps({'autopilot_batch_key':fingerprint,'output_blob':blob}),0,db.now()))
    tasks._recover_owned_task(db.one('SELECT * FROM tasks WHERE id=?',(task['id'],)))
    calls=[]
    monkeypatch.setattr(tasks,'model_call',fake_model(calls))
    assert auto.request(task,job_id,'materials',[item])[0]['decisions'][0]['saved'] is True
    assert not calls
    assert tasks.run_one(task['id'])
    final=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    result=db.loads(final['result'])
    assert final['status']=='succeeded',final['error'] or result
    assert result['summary']['pending_rules']==0
    assert result['rules']['automatic_completed']==len(ids)
    assert any(call['stage']=='rules' for call in calls)


def test_local_preparation_publishes_counts_and_honors_cancel(client,monkeypatch):
    from app.ai_autopilot_progress import PreparationProgress
    import time
    pid=project(client);task=running(pid)
    clock=[0];monkeypatch.setattr(time,'monotonic',lambda:clock[0])
    progress=PreparationProgress(task,'准备原文',100,35)
    clock[0]=3;progress.update(20)
    assert '20/100' in db.one('SELECT phase FROM tasks WHERE id=?',(task['id'],))['phase']
    db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
    clock[0]=6
    with pytest.raises(InterruptedError):progress.update(40)


def test_batched_page_coverage_keeps_current_hash_and_rejects_gaps(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch)
    rule_governance.update_page_coverage(pid)
    page=db.one('SELECT * FROM pages WHERE file_id=?',(f['id'],))
    assert rule_governance.page_covered(page)
    db.execute('UPDATE rule_work_items SET part_start=1 WHERE project_id=?',(pid,))
    rule_governance.update_page_coverage(pid)
    assert not rule_governance.page_covered(page)


def test_terminal_summary_exposes_saved_counts_and_actionable_reasons():
    from app.ai_autopilot_outcome import summarize
    value=summarize({'materials':{'total':25,'automatic_completed':21},'rules':{'total':100,'automatic_completed':80},'exceptions':[{'reason':'原件禁止外发'}]*4})
    assert value['pending_materials']==4 and value['pending_rules']==20
    assert value['reasons']==[{'reason':'原件禁止外发','count':4}]
    assert '21/25' in value['message'] and '原件禁止外发' in value['message']


def test_status_reads_material_once_without_refresh_or_rebuilding(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch)
    from app import material_summary,knowledge_units
    original=material_summary.source;calls=[]
    def source(fid,**kwargs):
        calls.append((fid,kwargs));return original(fid,**kwargs)
    monkeypatch.setattr(material_summary,'source',source)
    monkeypatch.setattr(knowledge_units,'build',lambda *a,**k:pytest.fail('Status must never rebuild original parses'))
    report=auto.report(pid)
    assert calls==[(f['id'],{'refresh':False})]
    assert report['materials']['ai_covered']==1
    db.execute("UPDATE pages SET text=text||'新补充原文' WHERE file_id=?",(f['id'],))
    assert auto.report(pid)['materials']['ai_covered']==0


def test_runtime_version_gate_stops_round_after_first_unsent_failure(client,monkeypatch):
    pid,f,ids=seed(client,monkeypatch);task=running(pid);calls=[]
    def gated(*args,**kwargs):
        calls.append(True)
        error=provider.ProviderError('运行进程尚未加载当前修复')
        error.code='RUNTIME_BUILD_MISMATCH'
        raise error
    monkeypatch.setattr(tasks,'model_call',gated)
    result=auto.process(task,db.loads(task['payload']))
    assert calls==[True]
    assert result['pause_kind']=='runtime_update' and not result['complete']


@pytest.mark.parametrize('transport_state',['prepared','reserved','send_started','response_received','outcome_unknown'])
def test_interrupted_prepared_transport_requires_positive_unsent_proof(client,transport_state):
    from app import request_execution
    pid=project(client);task=running(pid);run=db.uid();stamp=db.now()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,reserved,created_at) VALUES(?,?,?,?,?,?,?,?,?)',(run,task['id'],pid,'sent','test','openai',db.dumps({'task_attempt':1}),.05,stamp))
    db.execute('INSERT INTO request_intents VALUES(?,?,?,?,?,?,?,?,?,?)',('intent',pid,task['id'],run,1,'rules','hash','prepared',stamp,stamp))
    db.execute('INSERT INTO request_intent_runs VALUES(?,?)',('intent',run))
    db.execute('INSERT INTO provider_attempts(id,intent_id,ordinal,state,created_at,updated_at) VALUES(?,?,?,?,?,?)',('attempt','intent',1,transport_state,stamp,stamp))
    db.execute('INSERT INTO request_execution_events(intent_id,event_type,detail,created_at) VALUES(?,?,?,?)',('intent','attempt_prepared','{}',stamp))
    assert not request_execution.recover_prepared_before_http(run)  # Still owned by a live executor.
    tasks._recover_owned_task(task)
    recovered=db.one('SELECT * FROM generation_runs WHERE id=?',(run,))
    if transport_state=='prepared':
        assert recovered['status']=='failed_before_send' and recovered['cost']==0
        assert db.loads(recovered['manifest'])['transport_failure']['http_request_sent'] is False
    else:assert recovered['status']=='outcome_unknown' and recovered['cost'] is None


def test_rule_diagnostics_keeps_visual_cache_during_unrelated_progress_writes(client,monkeypatch):
    from app import rule_workspace,material_visual_coverage
    pid,f,ids=seed(client,monkeypatch)
    task=running(pid)
    db.execute("UPDATE sources SET method='windows_ocr' WHERE file_id=?",(f['id'],))
    db.execute("UPDATE pages SET has_visual=1 WHERE file_id=?",(f['id'],))
    db.execute('INSERT INTO pages(id,file_id,page_number,title,text,notes,has_visual,review_state) VALUES(?,?,?,?,?,?,?,?)',(db.uid(),f['id'],2,'second','第二页的规范文本','',1,'unreviewed'))
    original_rows=db.rows;reads=[]
    def rows(sql,args=()):
        if "json_extract(locator,'$.transcription_scope') AS scope" in sql and 'FROM sources WHERE file_id=' in sql:reads.append(True)
        return original_rows(sql,args)
    monkeypatch.setattr(db,'rows',rows)
    original=rule_governance.page_covered;checks=[]
    def covered(page):
        value=original(page)
        if not checks:db.execute('UPDATE tasks SET phase=? WHERE id=?',('another progress commit',task['id']))
        checks.append(page['id'])
        return value
    monkeypatch.setattr(rule_governance,'page_covered',covered)
    rule_workspace.diagnostics(pid,items=[])
    assert len(checks)==2 and len(reads)==1
    assert db.one('SELECT phase FROM tasks WHERE id=?',(task['id'],))['phase']=='another progress commit'
    material_visual_coverage.unread_pages(f['id'])
    assert len(reads)==2  # A later report sees a fresh snapshot.
