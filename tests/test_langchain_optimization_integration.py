"""Cross-layer V2 acceptance. All model responses and gold are synthetic fixtures."""
import io,json,time,zipfile,sqlite3
import httpx
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,file,manual_package
from test_langchain_optimization import optimized_task,running
from app import db,tasks,provider,security,optimization,request_execution,task_scheduling
from app.task_transitions import ownership


def test_epoch_cannot_modify_scheduler_and_aging_does_not_starve_interactive(client,monkeypatch):
    pid=project(client);background=[optimized_task(pid,'quality_case') for _ in range(4)]
    foreground=[optimized_task(pid,'write') for _ in range(4)]
    for t in background:db.execute("UPDATE tasks SET created_at='2020-01-01T00:00:00+00:00' WHERE id=?",(t['id'],))
    monkeypatch.setattr(task_scheduling,'_BURST',0);chosen=[]
    with db.transaction() as c:
        for _ in range(6):
            row=task_scheduling.choose(c);chosen.append(row['task_class']);c.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(row['id'],))
    assert chosen==['interactive','background']*3
    current=running(foreground[-1]);db.execute('UPDATE ai_task_execution SET claimed_epoch=1 WHERE task_id=?',(current['id'],))
    task_scheduling.update(current,work_cursor_blob=db.dumps({'saved':True}))
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(current['id'],))
    with pytest.raises(InterruptedError):task_scheduling.update(current,work_cursor_blob='{}')
    assert db.loads(db.one('SELECT work_cursor_blob FROM ai_task_execution WHERE task_id=?',(current['id'],))['work_cursor_blob'])=={'saved':True}


def test_retry_after_yields_and_resumes_same_logical_request(client,monkeypatch):
    pid=project(client);security.save_key('synthetic-retry-key')
    db.set_setting('provider',{**provider.config(),'base_url':'https://fixture.invalid/v1','model':'fixture','max_output_tokens':512,'input_price':1.,'output_price':1.})
    calls=[]
    def handle(request):
        calls.append(time.time())
        if len(calls)==1:return httpx.Response(429,headers={'Retry-After':'30'},json={'error':'rate limit'})
        return httpx.Response(200,json={'id':'fixture','choices':[{'message':{'content':'{"ok":true}'},'finish_reason':'stop'}],'usage':{'prompt_tokens':5,'completion_tokens':3}})
    def connection(cfg):
        key=(provider._REQUEST.get() or {}).get('key')
        return httpx.Client(transport=httpx.MockTransport(handle),event_hooks={'request':[lambda r:request_execution.before_http(r,cfg,key)],'response':[request_execution.response_received]})
    monkeypatch.setattr(provider,'client',connection)
    monkeypatch.setattr(tasks,'dispatch',lambda task:tasks.model_call(task,'Return JSON.','input',{}))
    task=optimized_task(pid,'quality_case');assert tasks.run_one(task['id'])
    first=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert first['status']=='queued',first
    state=db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(task['id'],));assert state['next_eligible_at']>=calls[0]+29
    assert not tasks.run_one(task['id']) and len(calls)==1
    db.execute('UPDATE ai_task_execution SET next_eligible_at=0 WHERE task_id=?',(task['id'],))
    assert tasks.run_one(task['id'])
    final=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert final['status']=='succeeded',final
    assert len(calls)==2 and len(db.rows('SELECT * FROM request_intents WHERE task_id=?',(task['id'],)))==1
    assert len(db.rows('SELECT a.* FROM provider_attempts a JOIN request_intents i ON i.id=a.intent_id WHERE i.task_id=?',(task['id'],)))==2
    assert not db.loads(db.one('SELECT work_cursor_blob FROM ai_task_execution WHERE task_id=?',(task['id'],))['work_cursor_blob']).get('retry')


def test_watchdog_transport_activity_and_absolute_deadlines(client):
    from app.ai_contracts import canonical
    task=running(optimized_task(project(client)));execution=db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(task['id'],))
    prepared=security.put_blob(canonical({'stage_limits':{'timeout_seconds':3000}}).encode())
    now=time.time();transport={'state':'response_received','prepared_blob':prepared,'created_at':__import__('datetime').datetime.fromtimestamp(now-1000,__import__('datetime').timezone.utc).isoformat(),'last_transport_activity_at':now-1}
    assert task_scheduling.stop_reason(execution,transport,now) is None
    assert task_scheduling.stop_reason(execution,{**transport,'last_transport_activity_at':now-901},now)=='transport_idle'
    assert task_scheduling.stop_reason(execution,transport,now+2100)=='attempt_deadline'
    assert task_scheduling.stop_reason({**execution,'task_deadline_at':now},transport,now)=='task_deadline'
    task_scheduling.request_stop(task,'task_deadline')
    with pytest.raises(TimeoutError):__import__('app.task_transitions',fromlist=['assert_current']).assert_current(task)


def test_action_completed_result_survives_checkpoint_gap_without_second_send(client,monkeypatch):
    from app import assistant_actions
    pid=project(client);task=running(optimized_task(pid));security.save_key('synthetic-action-key')
    checkpoint={};saved=[];sent=[]
    def generate(*args,**kwargs):
        sent.append(1);return {'text':'{"text":"fixture","citations":[]}','usage':{},'cost':None,'remote_id':'fixture','request_hash':'fixture'}
    monkeypatch.setattr(provider,'generate',generate)
    with assistant_actions.response_scope(checkpoint,lambda:saved.append(1)):
        first=tasks.model_call(task,'s','u',{})
    # Simulate response persistence followed by loss of the action checkpoint.
    fresh={}
    with assistant_actions.response_scope(fresh,lambda:None):second=tasks.model_call(task,'s','u',{})
    assert first['run_id']==second['run_id'] and len(sent)==1
    assert len(db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],)))==1


def test_chat_recoverable_range_then_read_and_freeze_catalog(client,monkeypatch):
    from app import assistant_service as service,research_records as store,reading_context
    pid=project(client);source=file(client,pid,'背景说明。\n\n局限：仅在单用户条件下验证。')
    cid=store.save(pid,'conversation',{'title':'fixture'})['id'];db.set_setting('optimization_enabled',True)
    task=service.send_message(pid,cid,{'text':'请核对局限','file_ids':[source['id']],'use_knowledge':False})
    catalog=reading_context.catalog(task);uid=catalog[-1]['id'];sent=[]
    later=file(client,pid,'任务创建后加入的材料。')
    assert later['id'] not in {r['file_id'] for r in reading_context.catalog(task)}
    def call(task,operation,payload,*args,**kwargs):
        sent.append(payload)
        if len(sent)==1:return {'action':'tool','name':'read_material','arguments':{'unit_id':uid,'start_cp':0,'end_cp':999999}},'r1'
        if len(sent)==2:
            assert payload['tool_results'][-1]['outcome']=='recoverable_error'
            return {'action':'tool','name':'read_material','arguments':{'unit_id':uid}},'r2'
        return {'action':'final','reply':{'text':'仅适用于单用户，仍需核对其他条件。','citations':[uid],'gaps':['多人场景未验证']}},'r3'
    monkeypatch.setattr(service,'call',call)
    assert tasks.run_one(task['id']);row=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert row['status']=='succeeded',row
    reply=store.list_records(pid,'message',cid)[-1]['data']
    assert reply['additional_reading_receipts'] and reply['reading_scope']['semantic_support']=='unverified'
    assert reply['gaps']==['多人场景未验证'] and len(sent)==3


def test_v2_material_prepare_retains_ranked_reading_and_actual_input_receipt(client):
    from app import writing_retrieval,knowledge_units
    pid=project(client);sid=section(client,pid);manual_package(client,pid)
    f=file(client,pid,'验证维护边界。\n\n约束是仅适用于静态代码。');knowledge_units.build(pid,f['id'])
    task=running(optimized_task(pid))
    with ownership(task):bundle=writing_retrieval.prepare(pid,sid,'验证维护边界',channels=['literature','rules'])
    assert bundle['primary_evidence'] and bundle['constraints']
    assert bundle['retrieval_trace'][0]['ranking_trace_ref']
    assert any(r.get('reading_receipt_ref') for r in bundle['retrieval_trace'] if r['action']=='read')
    assert writing_retrieval.for_writing(bundle)['knowledge_units']


def test_quality_executes_both_arms_reports_null_without_gold_and_empty_scope(client):
    from app import quality_experiments as quality
    pid=project(client);sid=section(client,pid);manual_package(client,pid);file(client,pid,'检索目标：不应进入空范围。')
    spec={'cases':[{'case_id':'fixture','task_kind':'reading','section_id':sid,'question':'检索目标','source_refs':[],'answerability':'unlabelled'}],
        'axis':'retrieval','budget_limit':0.,'thresholds':{'minimum_cases':1,'citation_support_delta_floor':0.,'critical_omission_limit':0,'unsupported_claim_limit':0,'cost_ceiling':0.,'time_ceiling_seconds':60.}}
    experiment=quality.register(pid,spec);queued=quality.execute(pid,experiment['id'])
    for item in queued['items']:assert tasks.run_one(item['task_id'])
    report=quality.report(pid,experiment['id'],False)
    assert all(i['status']=='succeeded' for i in report['items']),report
    assert all(not i['result']['search']['items'] for i in report['items'])
    assert all(i['retrieval_metrics']['recall'] is None for i in report['items'])
    assert not report['quality_verified'] and 'human_gold_or_assessments_incomplete' in report['decision']['reasons']
    assert all('variant_id' not in i for i in quality.report(pid,experiment['id'],True)['items'])


def test_synthetic_registered_quality_thresholds_append_and_candidate_binding(client):
    from app import quality_experiments as quality,knowledge_units,resource_refs
    pid=project(client);sid=section(client,pid);manual_package(client,pid);f=file(client,pid,'原文说明：条件仅限单用户。')
    unit=__import__('app.content_view',fromlist=['file_units']).file_units(pid,f['id'])[2][0]
    ref=resource_refs.make(pid,'unit',unit['id'])
    spec={'cases':[{'case_id':'fixture','task_kind':'retrieval','section_id':sid,'question':'单用户','source_refs':[ref],'answerability':'answerable','gold':[{'source_ref':ref,'start_cp':0,'end_cp':len(unit['text'])}],'annotator':'synthetic_fixture'}],
        'axis':'retrieval','budget_limit':0.,'thresholds':{'minimum_cases':1,'citation_support_delta_floor':0.,'critical_omission_limit':0,'unsupported_claim_limit':0,'cost_ceiling':0.,'time_ceiling_seconds':60.}}
    registered=quality.register(pid,spec);quality.execute(pid,registered['id'])
    for item in quality.report(pid,registered['id'],False)['items']:assert tasks.run_one(item['task_id'])
    result=quality.report(pid,registered['id'],False)
    for item in result['items']:
        annotation={'checked_citations':1,'supported_citations':1,'critical_omissions':0,'unsupported_claims':0,'author_edit_characters':3,'reasons':[{'source_ref':ref,'start_cp':0,'end_cp':len(unit['text']),'reason':'合成测试标注，不是论文真实质量证据'}]}
        body={'item_id':item['id'],'candidate_hash':item['candidate_hash'],'reviewer':'synthetic_fixture','annotation':annotation}
        with pytest.raises(HTTPException):quality.assess(pid,registered['id'],{**body,'candidate_hash':'wrong'})
        prior=quality.assess(pid,registered['id'],body);quality.assess(pid,registered['id'],{**body,'supersedes_id':prior['id']})
    final=quality.report(pid,registered['id'],False)
    assert final['quality_verified'] and final['pairs'][0]['deltas_B_minus_A']['citation_support']==0
    assert len(db.rows('SELECT * FROM quality_assessments'))==4


def test_archive_restore_and_complete_bundle_preserve_receipts_and_blobs(client,monkeypatch):
    from app import context_receipts,context_maintenance,knowledge_transfer
    pid=project(client);task=running(optimized_task(pid));receipt=context_receipts.save(task,'test','scope',{'text':'原文范围'})
    db.execute("UPDATE tasks SET status='succeeded',created_at='2020-01-01T00:00:00+00:00' WHERE id=?",(task['id'],))
    archived=context_maintenance.archive(pid,{'keep_days':30});assert archived['archived_tasks']==1
    assert context_receipts.load(pid,receipt)[1]['text']=='原文范围'
    context_maintenance.restore(pid,archived['archive_id'])
    assert db.one('SELECT * FROM ai_trace_links WHERE task_id=?',(task['id'],))
    exported=knowledge_transfer.export(pid);raw=__import__('pathlib').Path(exported['path']).read_bytes()
    manifest,tables=knowledge_transfer.validate(raw)
    assert tables['ai_context_receipts'][0]['id']==receipt and tables['ai_task_execution']
    archive_entry=manifest['settings']['context_archives:'+pid][0]
    with zipfile.ZipFile(io.BytesIO(raw)) as bundle:assert 'objects/'+archive_entry['blob'] in bundle.namelist()
    with pytest.raises(HTTPException):knowledge_transfer.restore(raw,{'mode':'fork','expected_sha256':__import__('hashlib').sha256(raw).hexdigest()})


def test_optimization_api_v1_v2_and_atomic_validation(client):
    pid=project(client);before=client.get('/api/v1/ai-runtime/optimization');assert before.status_code==200
    result=client.put('/api/v1/ai-runtime/optimization',json={'enabled':True,'execution_policy':{'work_unit_seconds':True}})
    assert result.status_code==422
    assert client.get('/api/v1/ai-runtime/optimization').json()['enabled'] is False
    assert client.put('/api/v1/ai-runtime/optimization',json={'enabled':True}).status_code==200
    task=optimized_task(pid)
    assert client.get(f'/api/v1/ai-runtime/projects/{pid}/tasks/{task["id"]}/trace').status_code==200
    execution=client.get(f'/api/v1/ai-runtime/projects/{pid}/tasks/{task["id"]}/execution')
    assert execution.status_code==200 and execution.json()['policy']['version']=='task.deadline.v1'
    capabilities=client.get(f'/api/v1/ai-runtime/projects/{pid}/provider-capabilities')
    assert capabilities.status_code==200 and capabilities.json()['probe_performed'] is False
