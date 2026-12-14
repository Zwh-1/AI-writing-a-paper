"""Behavioral coverage for bounded cooperation, replay, capacity and source protection."""
import threading,time
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import pytest
from test_workbench import client,project
from app import db,tasks,provider,security
from app.ai_runtime import policy,cooperation_policy as cp,work_plan,admission,fanout,parallel


def live(client,kind='provider_probe'):
    pid=project(client);task=tasks.enqueue(pid,kind,{})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_independent_units_overlap_and_replay_without_executing_again(client):
    task=live(client);barrier=threading.Barrier(2);seen=[]
    def calculate(n):
        barrier.wait(timeout=3);seen.append(n);return {'n':n}
    results=work_plan.run(task,'calculation','summary',{'a':lambda:calculate(1),'b':lambda:calculate(2)})
    assert list(results)==['a','b'] and sorted(seen)==[1,2]
    again=work_plan.run(task,'calculation','summary',{'a':lambda:pytest.fail('replayed a'),'b':lambda:pytest.fail('replayed b')})
    assert again==results
    assert work_plan.view(task)['counts']=={'succeeded':2}
    assert db.one('SELECT COUNT(*) AS n FROM unit_outputs')['n']==2


def test_healthy_sibling_is_saved_when_other_unit_fails(client):
    task=live(client);barrier=threading.Barrier(2)
    def bad():barrier.wait(timeout=3);time.sleep(.03);raise ValueError('known failure')
    def good():barrier.wait(timeout=3);return {'saved':True}
    with pytest.raises(ValueError,match='known failure'):
        work_plan.run(task,'partial','summary',{'bad':bad,'good':good})
    states={row['contract']['name']:row['status'] for row in work_plan.view(task)['units']}
    assert states=={'bad':'failed','good':'succeeded'}
    recovered=work_plan.run(task,'partial','summary',{'bad':lambda:{'recovered':True},'good':lambda:pytest.fail('healthy sibling replayed')})
    assert recovered['good']=={'saved':True}


def test_dependency_edges_and_original_change_fence(client):
    task=live(client);current=[True]
    def guard():
        if not current[0]:raise ValueError('source changed')
    first=work_plan.run(task,'first','summary',{'a':lambda:{'text':'A'}},guard=guard)
    second=work_plan.run(task,'second','summary',{'b':lambda:{'text':'B'}},dependencies={'b':list(first.unit_ids.values())},guard=guard)
    assert db.one('SELECT COUNT(*) AS n FROM work_edges WHERE producer_id=? AND consumer_id=?',(first.unit_ids['a'],second.unit_ids['b']))['n']==1
    current[0]=False
    with pytest.raises(ValueError,match='source changed'):work_plan.run(task,'first','summary',{'a':lambda:None},guard=guard)


def test_old_tasks_do_not_implicitly_enable_cooperation(client):
    task=live(client);saved=policy.frozen(task);saved.pop('cooperation')
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(saved),task['id']))
    assert cp.for_task(task)['enabled'] is False
    assert work_plan.run(task,'legacy','summary',{'a':lambda:1,'b':lambda:2})=={'a':1,'b':2}
    assert not work_plan.view(task)['units']


def test_new_policy_is_frozen_and_client_cannot_override_it(client):
    task=live(client);before=cp.for_task(task)
    cp.settings({'summary':1,'enabled':False})
    assert cp.for_task(task)==before
    with pytest.raises(Exception):policy.freeze('write',{'ai_runtime':{'cooperation':cp.settings()}},task['project_id'])


def test_atomic_admission_and_cancelled_waiter(client):
    task=live(client)
    with admission.slot(task,[('shared-account',1)]):
        with ThreadPoolExecutor(max_workers=1) as pool:
            future=pool.submit(admission.acquire,task,[('shared-account',1)],timeout=.05)
            with pytest.raises(TimeoutError):future.result()
        db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
        with pytest.raises(InterruptedError):admission.acquire(task,[('shared-account',1)],timeout=.1)
    assert db.one("SELECT COUNT(*) AS n FROM runtime_resource_leases WHERE state='active'")['n']==0


def test_shared_account_capacity_is_atomic_across_threads(client):
    task=live(client);counter=[0,0];lock=threading.Lock()
    def operation():
        with admission.slot(task,[('one-account',1)]):
            with lock:counter[0]+=1;counter[1]=max(counter[1],counter[0])
            time.sleep(.02)
            with lock:counter[0]-=1
    with ThreadPoolExecutor(max_workers=3) as pool:list(pool.map(lambda _:operation(),range(3)))
    assert counter==[0,1]


def test_wait_never_holds_parent_sql_transaction(client):
    task=live(client)
    with db.transaction():
        with pytest.raises(RuntimeError,match='SQLite'):admission.acquire(task,[('one',1)])


def test_rate_limit_counts_all_requests_even_when_capacity_is_borrowed(client):
    task=live(client)
    with admission.slot(task,[('account',2)]):
        first=admission.acquire(task,[('account',2)],rates=[('account',1,100)],tokens=40)
        assert first.borrowed
        with pytest.raises(TimeoutError):admission.acquire(task,[('account',2)],rates=[('account',1,100)],tokens=40,timeout=.05)
    with pytest.raises(ValueError,match='TPM'):admission.acquire(task,[],rates=[('account',0,30)],tokens=40)


def test_expired_sent_request_retains_capacity_until_settled(client):
    task=live(client);now=db.now();rid=db.uid();intent=db.uid();attempt=db.uid()
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',(rid,task['id'],task['project_id'],'outcome_unknown','model','openai','{}',now))
    db.execute('INSERT INTO request_intents VALUES(?,?,?,?,?,?,?,?,?,?)',(intent,task['project_id'],task['id'],rid,1,'test','hash','outcome_unknown',now,now))
    db.execute('INSERT INTO request_intent_runs VALUES(?,?)',(intent,rid))
    db.execute('INSERT INTO provider_attempts(id,intent_id,ordinal,state,created_at,updated_at) VALUES(?,?,?,?,?,?)',(attempt,intent,1,'send_started',now,now))
    grant=admission.acquire(task,[('remote',1)],attempt_id=attempt)
    db.execute('UPDATE runtime_resource_leases SET expires_at=0 WHERE lease_id=?',(grant.identity,))
    admission.reconcile()
    assert db.one('SELECT state FROM runtime_resource_leases WHERE lease_id=?',(grant.identity,))['state']=='unknown'
    with pytest.raises(TimeoutError):admission.acquire(task,[('remote',1)],timeout=.05)
    db.execute("UPDATE generation_runs SET status='manually_settled',cost=0 WHERE id=?",(rid,))
    admission.reconcile()
    assert db.one('SELECT state FROM runtime_resource_leases WHERE lease_id=?',(grant.identity,))['state']=='released'


def test_copied_model_snapshots_do_not_mutate_parent_or_sibling(client):
    task=live(client);barrier=threading.Barrier(2)
    def run(value):
        provider._REQUEST.get()['config']['model']=value;barrier.wait(timeout=3)
        return provider._REQUEST.get()['config']['model']
    with provider.request_scope({**provider.DEFAULT,'model':'parent'},'secret'):
        value=parallel.run(task,{'a':lambda:run('A'),'b':lambda:run('B')})
        assert value=={'a':'A','b':'B'}
        assert provider.config()['model']=='parent'


def test_singleflight_shares_only_inflight_computation_and_copies_results(client):
    project(client);calls=[];started=threading.Event();finish=threading.Event()
    def operation():calls.append(1);started.set();assert finish.wait(3);return {'items':[1]}
    with ThreadPoolExecutor(max_workers=2) as pool:
        first=pool.submit(fanout.singleflight,'same',operation);assert started.wait(3)
        second=pool.submit(fanout.singleflight,'same',operation);time.sleep(.03);finish.set();a=first.result();b=second.result()
    a['items'].append(2)
    assert b=={'items':[1]} and calls==[1]
    assert fanout.singleflight('same',lambda:{'new':True})=={'new':True}


def test_read_channels_overlap_preserve_order_and_isolate_connections(client):
    pid=project(client);barrier=threading.Barrier(2)
    def lookup(n):barrier.wait(timeout=3);return db.one('SELECT ? AS n',(n,))['n']
    with db.read_session():value=fanout.run(pid,{'first':lambda:lookup(1),'second':lambda:lookup(2)})
    assert list(value)==['first','second'] and value=={'first':1,'second':2}


def test_summary_chunks_overlap_then_merge_once(client,monkeypatch):
    import json
    from test_workbench import file
    from test_material_summary import configured,value
    from app import material_summary as summary
    configured(monkeypatch);pid=project(client);f=file(client,pid,'第一段说明检索策略，第二段要求核对原文。')
    task=tasks.enqueue(pid,'material_summary',{'file_id':f['id']});db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    barrier=threading.Barrier(2);calls=[]
    monkeypatch.setattr(summary,'bounded_page_chunks',lambda *a,**kw:[[{'page':1,'text':'第一段说明检索策略，'}],[{'page':1,'text':'第二段要求核对原文。','char_start':10}]])
    def model(task,system,user,manifest,*args,**kwargs):
        content=json.loads(user);calls.append(content)
        if 'material_pages' in content:barrier.wait(timeout=4)
        return {'text':json.dumps(value()),'provider_snapshot':{'model':'deepseek-test'}}
    monkeypatch.setattr(tasks,'model_call',model)
    result=summary.generate(task,{'file_id':f['id']})
    assert result['cached'] is False and len(calls)==3
    assert sum('partial_summaries' in content for content in calls)==1
    assert len(db.rows('SELECT * FROM material_summary_parts WHERE file_id=?',(f['id'],)))==3
    assert work_plan.view(task)['counts']=={'succeeded':3}
    assert summary.generate(task,{'file_id':f['id']})['cached'] is True and len(calls)==3


def test_ocr_batch_uses_two_pages_and_one_finalization(client,monkeypatch):
    from test_literature_parse_contracts import original
    from app import local_ocr
    pid=project(client);f=original(pid,2);task=tasks.enqueue(pid,'ocr_local_batch',{'file_id':f['id']})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    barrier=threading.Barrier(2);finalized=[]
    def recognize(identity,*a,**kw):barrier.wait(timeout=4);return {'page_id':identity,'diagnostic':{'ocr_state':'complete','errors':[]}}
    monkeypatch.setattr(local_ocr,'page_ocr',recognize);monkeypatch.setattr(local_ocr,'finalize_batch',lambda identity:finalized.append(identity))
    result=tasks._dispatch(task)
    assert len(result['results'])==2 and finalized==[f['id']]
    assert work_plan.view(task)['counts']=={'succeeded':2}


def test_capacity_mode_distributes_independent_model_calls(client,monkeypatch):
    import httpx
    from test_deepseek_pool import configure_pool,pool_endpoint,ok
    task_pid=project(client)
    configure_pool(client,task_pid,[pool_endpoint('a','A','https://one.example/v1',max_concurrency=1),pool_endpoint('b','B','https://two.example/v1',max_concurrency=1)],{'mode':'capacity'})
    task=tasks.enqueue(task_pid,'provider_probe',{});barrier=threading.Barrier(2);hosts=[]
    def transport(request):hosts.append(request.url.host);barrier.wait(timeout=6);return ok()
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(transport)))
    results=parallel.run(task,{'a':lambda:tasks.model_call(task,'return json','first',{'file_ids':[]}),'b':lambda:tasks.model_call(task,'return json','second',{'file_ids':[]})})
    assert sorted(hosts)==['one.example','two.example'] and len(results)==2
    assert not db.one("SELECT 1 FROM runtime_resource_leases WHERE state='active'")


def test_rule_batches_overlap_and_write_candidates_without_duplicates(client,monkeypatch):
    from test_workbench import file
    from test_rule_automation import response
    from app import rule_pipeline
    pid=project(client);f=file(client,pid,'摘要必须说明研究方法。',role='rules');source=db.one('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    for n in range(7):
        text=f'第{n}项：论文必须记录真实数据。'
        db.execute('INSERT INTO sources VALUES(?,?,?,?,?,?,?,?,?)',(db.uid(),f['id'],source['page_id'],'{}',text,text,'rule_candidate','native',0))
    task=tasks.enqueue(pid,'rules_ai',{'file_ids':[f['id']]});db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    barrier=threading.Barrier(2);seen=[]
    def model(task,system,user,manifest,**kw):seen.extend(db.loads(user)['sources']);barrier.wait(timeout=6);return response(user)
    monkeypatch.setattr(tasks,'model_call',model)
    result=rule_pipeline.extract_ai(task,{'file_ids':[f['id']]})
    assert result['processed_source_units']==8 and len(seen)==8
    assert len(db.rows('SELECT id FROM rules WHERE project_id=?',(pid,)))==8
    assert work_plan.view(task)['counts']=={'succeeded':2}


def test_advanced_parse_batches_overlap_and_remain_candidates(client,monkeypatch):
    from test_literature_parse_contracts import original
    from app import parsing_service
    pid=project(client);first=original(pid,1);second=original(pid,1)
    parsing_service.settings(pid,{'provider':'surya-local','routing':'capacity','providers':{'surya-local':{'url':'http://127.0.0.1:8769','max_concurrency':2}}})
    task=tasks.enqueue(pid,'studio',{'action':'parse','file_ids':[first['id'],second['id']]});db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    barrier=threading.Barrier(2)
    def parse(task,body):barrier.wait(timeout=6);return {'kind':'parse_result','file_id':body['file_id'],'requires_adoption':True}
    monkeypatch.setattr(parsing_service,'selected_parse',parse)
    result=parsing_service.parse(task,{'file_ids':[first['id'],second['id']]})
    assert result['files']==2 and result['requires_adoption'] is True
    assert work_plan.view(task)['counts']=={'succeeded':2}


def test_runtime_settings_and_metrics_are_available_with_validation(client):
    pid=project(client)
    before=client.get('/api/v1/runtime/cooperation');assert before.status_code==200
    assert client.put('/api/v1/runtime/cooperation',json={'ocr':0}).status_code==422
    assert client.put('/api/v1/runtime/cooperation',json={'ocr':1}).json()['ocr']==1
    assert client.get('/api/v1/projects/'+pid+'/cooperation-metrics').json()['stages']==[]
    assert client.post('/api/v1/projects/'+pid+'/studio/parsing-batch',json={'file_ids':[]}).status_code==422


def test_shared_aliases_use_strictest_frozen_account_capacity(client):
    from test_deepseek_pool import configure_pool,pool_endpoint
    pid=project(client)
    configure_pool(client,pid,[pool_endpoint('a','A','https://one.example/v1',resource_group='same-account',account_concurrency=1,rpm=20),pool_endpoint('b','B','https://two.example/v1',resource_group='same-account',account_concurrency=3,rpm=60)],{'mode':'capacity'})
    task=tasks.enqueue(pid,'provider_probe',{})
    cfg={**provider.DEFAULT,'base_url':'https://two.example/v1','resource_group':'same-account','account_concurrency':3,'rpm':60}
    resource=admission.account_key(cfg,'anything')
    assert dict(admission.model_resources(task,cfg,'anything'))[resource]==1
    with admission.task_scope(task):assert admission.model_rates(cfg,'anything')[0][1]==20


def test_actual_send_hook_reserves_and_retains_unknown_transport_capacity(client,monkeypatch):
    import httpx
    from app import request_execution,runtime_identity
    task=live(client);rid=db.uid();cfg={**provider.DEFAULT,'base_url':'https://endpoint.example/v1','model':'deepseek-test','max_concurrency':1,'rpm':10}
    db.execute('INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,?,?,?,?,?)',(rid,task['id'],task['project_id'],'sent',cfg['model'],'openai','{}',db.now()))
    monkeypatch.setattr(runtime_identity,'assert_loaded_current',lambda:None)
    monkeypatch.setattr(tasks,'_validate_model_presend',lambda *a:None)
    with pytest.raises(provider.ProviderError):
        with admission.task_scope(task),request_execution.scope(task,rid,{'file_ids':[]},cfg,'system','user'):
            with provider.attempt_budget(1),request_execution.attempt('endpoint'):
                request_execution.before_http(httpx.Request('POST','https://endpoint.example/v1/chat/completions',json={'model':cfg['model']}),cfg,'test-key')
                assert db.one("SELECT COUNT(*) AS n FROM runtime_resource_leases WHERE state='active'")['n']==4
                raise provider.ProviderError('connection lost after send',unknown=True)
    assert db.one("SELECT COUNT(*) AS n FROM runtime_resource_leases WHERE state='unknown'")['n']==4
    assert db.one('SELECT COUNT(*) AS n FROM runtime_rate_events')['n']==1


def test_implementation_catalog_is_configuration_only_and_never_exposes_keys(client):
    from app.ai_runtime.implementations import catalog
    pid=project(client);value=catalog(pid)
    assert any(row['capability']=='parsing' for row in value['implementations'])
    assert all(row['readiness']=='configuration_only_not_live_probe' for row in value['implementations'])
    assert 'api_key' not in db.dumps(value)


def test_multi_document_summary_shares_leaf_limit_and_updates_file_status(client,monkeypatch):
    import json
    from test_workbench import file
    from test_material_summary import configured,value
    from app import material_summary as summary
    configured(monkeypatch);pid=project(client);first=file(client,pid,'第一篇文献讨论证据检索。');second=file(client,pid,'第二篇文献讨论证据核对。')
    response=client.post('/api/v1/projects/'+pid+'/materials/summarize');assert response.status_code==200,response.text
    result=response.json();assert result['count']==2 and len(result['task_ids'])==1 and result['cooperative']
    task=db.one('SELECT * FROM tasks WHERE id=?',(result['task_ids'][0],));assert task['kind']=='material_summary_batch'
    assert summary.status(first['id'])['task']['id']==task['id']
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    monkeypatch.setattr(summary,'bounded_page_chunks',lambda *a,**kw:[[{'page':1,'text':'相同片段一'}],[{'page':1,'text':'相同片段二'}]])
    barrier=threading.Barrier(3);lock=threading.Lock();counts={'active':0,'peak':0,'chunks':0,'total':0}
    def model(task,system,user,manifest,**kwargs):
        content=json.loads(user)
        with lock:
            counts['active']+=1;counts['peak']=max(counts['peak'],counts['active']);counts['total']+=1
            if 'material_pages' in content:counts['chunks']+=1;ordinal=counts['chunks']
            else:ordinal=0
        try:
            if ordinal and ordinal<=3:barrier.wait(timeout=6)
            time.sleep(.02)
            return {'text':json.dumps(value()),'provider_snapshot':{'model':'deepseek-test'}}
        finally:
            with lock:counts['active']-=1
    monkeypatch.setattr(tasks,'model_call',model)
    result=tasks.dispatch(task)
    assert result['completed_files']==2 and counts['chunks']==4 and counts['total']==6 and counts['peak']==3
    assert len(db.rows('SELECT * FROM material_summaries'))==2
    assert all(row['state']=='completed' for row in summary.batch_status(pid)['files'])
    again=client.post('/api/v1/projects/'+pid+'/materials/summarize').json()
    assert again['cached']==2 and again['count']==0


@pytest.mark.parametrize('cancel',[False,True])
def test_capacity_wait_never_creates_false_unknown_charges(client,monkeypatch,cancel):
    import httpx
    from test_deepseek_pool import configure_pool,pool_endpoint,ok
    pid=project(client);cp.settings({'wait_seconds':1})
    endpoints=[pool_endpoint('a','A','https://one.example/v1',max_concurrency=1)]
    configure_pool(client,pid,endpoints,{'mode':'capacity'})
    task=tasks.enqueue(pid,'provider_probe',{});calls=[]
    from app import deepseek_pool
    cfg=deepseek_pool._endpoint_to_provider(deepseek_pool.config()['endpoints'][0])
    grant=admission.acquire(None,[(admission.endpoint_key(cfg),1)])
    monkeypatch.setattr(provider,'client',lambda cfg:httpx.Client(transport=httpx.MockTransport(lambda request:(calls.append(request),ok())[1])))
    cancel_thread=None
    if cancel:
        def stop():time.sleep(.2);db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
        cancel_thread=threading.Thread(target=stop);cancel_thread.start()
    try:
        with pytest.raises(InterruptedError if cancel else TimeoutError):tasks.model_call(task,'return json','capacity wait',{'file_ids':[]})
    finally:
        admission.release(grant)
        if cancel_thread:cancel_thread.join()
    assert not calls
    runs=db.rows('SELECT status FROM generation_runs WHERE task_id=?',(task['id'],))
    if runs:assert all(row['status'] in ('failed_before_send','rejected') for row in runs)
    assert not db.one("SELECT 1 FROM generation_runs WHERE task_id=? AND status='outcome_unknown'",(task['id'],))


def test_invalid_parser_capacity_does_not_replace_saved_credential(client):
    from app import parsing_service,research_records
    from fastapi import HTTPException
    pid=project(client);key='parse:'+pid+':surya-local'
    research_records.write_secret(key,'old-credential')
    with pytest.raises(HTTPException):parsing_service.settings(pid,{'provider':'surya-local','providers':{'surya-local':{'url':'http://127.0.0.1:8769','api_key':'new-credential','max_concurrency':0}}})
    assert research_records.read_secret(key)=='old-credential'


def test_ocr_identity_changes_when_actual_recognizer_changes(client,monkeypatch):
    from app import local_ocr
    def first(*args,**kwargs):return {'text':'first implementation'}
    def second(*args,**kwargs):return {'text':'second implementation'}
    monkeypatch.setattr(local_ocr,'_recognize_image_once',first);before=local_ocr.recognition_runtime('en-US')['fingerprint']
    monkeypatch.setattr(local_ocr,'_recognize_image_once',second);after=local_ocr.recognition_runtime('en-US')['fingerprint']
    assert before!=after


def test_unknown_parser_job_keeps_capacity_and_resumes_same_receipt(client,monkeypatch):
    from app import parsing_service as ps,research_records as store
    from test_literature_parse_contracts import original
    pid=project(client);file=original(pid,1)
    ps.settings(pid,{'provider':'surya-local','routing':'capacity','providers':{'surya-local':{'url':'http://127.0.0.1:8769','max_concurrency':1}}})
    task=tasks.enqueue(pid,'studio',{'action':'parse','file_id':file['id']});calls=[]
    def pending(task,body):
        calls.append(body['provider']);cfg=body['_configuration']['providers'][body['provider']]
        store.save(pid,'parse_result',{'task_id':task['id'],'provider':body['provider'],'provider_fingerprint':store.digest([body['provider'],cfg['url'],cfg.get('model'),file['sha256']]),'file_hash':file['sha256'],'job_id':'saved-job','status':'processing','phase':'processing'},None,file['id'])
        raise TimeoutError('polling interrupted')
    monkeypatch.setattr(ps,'selected_parse',pending)
    with pytest.raises(provider.ProviderError) as failure:ps.parse(task,{'file_id':file['id']})
    assert failure.value.unknown
    old=db.rows("SELECT * FROM runtime_resource_leases WHERE state='unknown'");assert len(old)>=3
    recovered=tasks.enqueue(pid,'studio',{'action':'parse','file_id':file['id'],'recovery_test':True})
    def complete(task,body):
        assert body['provider']=='surya-local' and body.get('_resume_record_id')
        row=db.one('SELECT * FROM studio_records WHERE id=?',(body['_resume_record_id'],));record=store.unpack(row)
        return store.save(pid,'parse_result',{**record['data'],'status':'completed','phase':'remote_completed'},record['id'],file['id'],record['revision'])
    monkeypatch.setattr(ps,'selected_parse',complete)
    result=ps.parse(recovered,{'file_id':file['id']})
    assert result['data']['job_id']=='saved-job' and calls==['surya-local']
    assert not db.one("SELECT 1 FROM runtime_resource_leases WHERE state IN ('active','unknown')")


def test_parser_connect_failure_can_use_another_configured_service(client,monkeypatch):
    import httpx
    from app import parsing_service as ps,research_records as store
    from test_literature_parse_contracts import original
    pid=project(client);file=original(pid,1)
    ps.settings(pid,{'provider':'surya-local','routing':'capacity','providers':{'surya-local':{'url':'http://127.0.0.1:8769'},'surya-modal':{'url':'https://modal.example','api_key':'synthetic-key'}}})
    task=tasks.enqueue(pid,'studio',{'action':'parse','file_id':file['id']});calls=[]
    def execute(task,body):
        calls.append(body['provider'])
        if body['provider']=='surya-local':
            cfg=body['_configuration']['providers']['surya-local']
            store.save(pid,'parse_result',{'task_id':task['id'],'provider':'surya-local','provider_fingerprint':store.digest(['surya-local',cfg['url'],cfg.get('model'),file['sha256']]),'file_hash':file['sha256'],'status':'processing','phase':'submission_unknown'},None,file['id'])
            raise httpx.ConnectError('connection never established')
        return {'kind':'parse_result','data':{'status':'completed'}}
    monkeypatch.setattr(ps,'selected_parse',execute)
    assert ps.parse(task,{'file_id':file['id']})['data']['status']=='completed'
    assert calls==['surya-local','surya-modal']
    assert not db.one("SELECT 1 FROM runtime_resource_leases WHERE state IN ('active','unknown')")


def test_terminal_parser_receipt_releases_unknown_occupancy(client,monkeypatch):
    from app import parsing_service as ps,research_records as store
    from test_literature_parse_contracts import original
    pid=project(client);file=original(pid,1)
    task=tasks.enqueue(pid,'studio',{'action':'parse','file_id':file['id']})
    def pending(task,body):
        cfg=body['_configuration']['providers'][body['provider']]
        store.save(pid,'parse_result',{'task_id':task['id'],'provider':body['provider'],'provider_fingerprint':store.digest([body['provider'],cfg['url'],cfg.get('model'),file['sha256']]),'file_hash':file['sha256'],'job_id':'terminal-job','status':'processing','phase':'processing'},None,file['id'])
        raise TimeoutError('waiting for remote outcome')
    monkeypatch.setattr(ps,'selected_parse',pending)
    with pytest.raises(provider.ProviderError):ps.parse(task,{'file_id':file['id']})
    assert db.one("SELECT 1 FROM runtime_resource_leases WHERE state='unknown'")
    record=store.list_records(pid,'parse_result',file['id'])[-1]
    ps.remote_phase(pid,record,'remote_completed');admission.reconcile()
    assert not db.one("SELECT 1 FROM runtime_resource_leases WHERE state='unknown'")


def test_parser_cancel_before_post_does_not_create_unknown_work(client,monkeypatch):
    import httpx
    from app import parsing_service as ps
    from test_literature_parse_contracts import original
    pid=project(client);file=original(pid,1);task=tasks.enqueue(pid,'studio',{'action':'parse','file_id':file['id']});calls=[]
    def check(task):
        if db.one("SELECT 1 FROM studio_records WHERE project_id=? AND kind='parse_result' AND json_extract(data,'$.phase')='submission_unknown'",(pid,)):raise InterruptedError('cancelled before HTTP')
    monkeypatch.setattr(ps,'check_cancel',check)
    monkeypatch.setattr(ps,'http_client',lambda *a,**k:httpx.Client(transport=httpx.MockTransport(lambda request:(calls.append(request),httpx.Response(500))[1])))
    with pytest.raises(InterruptedError):ps.parse(task,{'file_id':file['id']})
    assert not calls and not db.one("SELECT 1 FROM runtime_resource_leases WHERE state IN ('active','unknown')")
