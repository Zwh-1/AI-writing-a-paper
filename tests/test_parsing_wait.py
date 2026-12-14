import time
import pytest
from test_workbench import client,project,file
from app import db,tasks,parsing_service,parsing_wait,material_summary
from app.ai_runtime import admission
from app.task_transitions import ownership
from app import task_scheduling


def running_parser(pid,fid):
    task=tasks.enqueue(pid,'parse',{'file_id':fid,'advanced_parsing':True})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def record(task,f):
    from app import research_records as store
    return store.save(task['project_id'],'parse_result',{'task_id':task['id'],'provider':'surya-local','phase':'processing','status':'processing','job_id':'same-remote-job','file_hash':f['sha256']},None,f['id'])


def test_remote_parser_yields_its_slot_but_keeps_remote_lease(client):
    pid=project(client);f=file(client,pid);task=running_parser(pid,f['id']);saved=record(task,f)
    auto=tasks.enqueue(pid,'materials_rules_autopilot',{})
    grant,_=admission._try(task,[('parse-job:synthetic',1)])
    with ownership(task):
        with pytest.raises(parsing_wait.ParserWait) as caught:
            with admission.holding(grant):parsing_wait.yield_to_autopilot(task,saved)
    assert caught.value.unknown
    assert db.one('SELECT state FROM runtime_resource_leases WHERE lease_id=?',(grant.identity,))['state']=='unknown'
    row=db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(task['id'],))
    assert db.loads(row['work_cursor_blob'])['job_id']=='same-remote-job'
    assert task_scheduling.fenced_yield(task,caught.value.not_before)
    with db.transaction() as connection:
        chosen=task_scheduling.choose(connection,task_class='background',project_exclusive=True)
    assert chosen['id']==auto['id']
    assert db.loads(db.one('SELECT data FROM studio_records WHERE id=?',(saved['id'],))['data'])['status']=='processing'


def test_native_checkpoint_reuses_source_rows_on_poll_retry(client,monkeypatch):
    pid=project(client);f=file(client,pid);task=running_parser(pid,f['id']);record(task,f)
    before=db.rows('SELECT * FROM sources WHERE file_id=?',(f['id'],))
    from app import parsers
    monkeypatch.setattr(parsers,'parse_file',lambda *a,**k:pytest.fail('Native input parsed twice'))
    monkeypatch.setattr(parsing_service,'parse',lambda *a,**k:{'id':'saved-result'})
    from app import ai_autopilot
    monkeypatch.setattr(ai_autopilot,'schedule',lambda *a,**k:None)
    value=tasks.dispatch(task)
    assert value['native_checkpoint_reused']
    assert db.rows('SELECT * FROM sources WHERE file_id=?',(f['id'],))==before


def test_selected_parse_does_not_mark_yielded_record_failed(client,monkeypatch):
    pid=project(client);f=file(client,pid);task=running_parser(pid,f['id']);saved=record(task,f)
    def pause(*a):raise parsing_wait.ParserWait(time.time()+30,True)
    monkeypatch.setattr(parsing_service,'_parse',pause)
    with pytest.raises(parsing_wait.ParserWait):parsing_service.selected_parse(task,{'file_id':f['id']})
    assert db.loads(db.one('SELECT data FROM studio_records WHERE id=?',(saved['id'],))['data'])['status']=='processing'


def test_autopilot_defers_parsing_file_without_issuing_model_request(client,monkeypatch):
    from app import ai_autopilot as auto
    from test_ai_autopilot import seed
    pid,f,ids=seed(client,monkeypatch)
    pending=tasks.enqueue(pid,'parse',{'file_id':f['id'],'advanced_parsing':True})
    task=tasks.enqueue(pid,'materials_rules_autopilot',{'budget_limit':5,'auto_publish':False})
    monkeypatch.setattr(material_summary,'generate',lambda *a,**k:pytest.fail('Pending original was summarized'))
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:pytest.fail('Pending original was sent'))
    value=auto.process(task,db.loads(task['payload']))
    assert value['deferred_files']==[f['id']]
    assert not value['complete'] and '高级解析' in value['pause_reason']
    assert auto.receipt(pid,'material',f['id'])['state']=='waiting_parse'


def test_nested_parser_does_not_unwind_other_task(client):
    pid=project(client);f=file(client,pid);task=running_parser(pid,f['id']);saved=record(task,f)
    auto=tasks.enqueue(pid,'materials_rules_autopilot',{})
    with ownership(auto):assert parsing_wait.yield_to_autopilot(task,saved) is None


def test_poll_resume_reads_saved_job_and_never_reposts(client,monkeypatch):
    from test_literature_parse_contracts import original
    from app import research_records as store
    pid=project(client);f=original(pid,1);task=running_parser(pid,f['id'])
    cfg={'provider':'surya-local','providers':{'surya-local':{'url':'http://127.0.0.1:8769','model':'vlm'}}}
    monkeypatch.setattr(parsing_service,'settings',lambda *a,**k:cfg)
    monkeypatch.setattr(parsing_service,'document_pdf',lambda *a:pytest.fail('Original was uploaded a second time'))
    saved=store.save(pid,'parse_result',{'task_id':task['id'],'provider':'surya-local','provider_fingerprint':store.digest(['surya-local','http://127.0.0.1:8769','vlm',f['sha256']]),'file_hash':f['sha256'],'phase':'processing','status':'processing','job_id':'same-job'},None,f['id'])
    auto=tasks.enqueue(pid,'materials_rules_autopilot',{})
    requests=[];state=['processing']
    class Response:
        def raise_for_status(self):pass
        def json(self):return {'job_id':'same-job','status':state[0],'result':{'blocks':[{'page':1,'type':'paragraph','text':'Complete original body'}]}}
    class Transport:
        def __enter__(self):return self
        def __exit__(self,*args):pass
        def post(self,*args,**kwargs):pytest.fail('Remote job was submitted twice')
        def get(self,url,**kwargs):requests.append(url);return Response()
    monkeypatch.setattr(parsing_service,'http_client',lambda *a,**k:Transport())
    with ownership(task),pytest.raises(parsing_wait.ParserWait):parsing_service.selected_parse(task,{'file_id':f['id']})
    before=store.unpack(db.one('SELECT * FROM studio_records WHERE id=?',(saved['id'],)))
    deadline=before['data']['poll_deadline_at'];assert deadline>time.time()
    # Waiting behind another task must not prevent retrieving a completed old job.
    before['data']['poll_deadline_at']=time.time()-1
    store.save(pid,'parse_result',before['data'],before['id'],f['id'],before['revision'])
    state[0]='completed'
    with ownership(task):value=parsing_service.selected_parse(task,{'file_id':f['id']})
    assert value['data']['status']=='completed'
    assert requests==['http://127.0.0.1:8769/jobs/same-job']*2
    assert db.one("SELECT COUNT(*) n FROM studio_records WHERE kind='parse_result' AND owner_id=?",(f['id'],))['n']==1


def test_real_queue_runner_checkpoints_parser_and_can_claim_autopilot(client,monkeypatch):
    pid=project(client);f=file(client,pid)
    task=tasks.enqueue(pid,'parse',{'file_id':f['id'],'advanced_parsing':True})
    saved=record(task,f);auto=tasks.enqueue(pid,'materials_rules_autopilot',{})
    monkeypatch.setattr(parsing_service,'_parse',lambda current,body:parsing_wait.yield_to_autopilot(current,saved))
    assert tasks.run_one(task['id'])
    parked=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert parked['status']=='queued' and not parked['cancel_requested'] and parked['error'] is None
    execution=db.one('SELECT * FROM ai_task_execution WHERE task_id=?',(task['id'],))
    assert execution['next_eligible_at']>time.time()
    with db.transaction() as connection:
        assert task_scheduling.choose(connection,task_class='background',project_exclusive=True)['id']==auto['id']
    assert db.loads(db.one('SELECT data FROM studio_records WHERE id=?',(saved['id'],))['data'])['job_id']=='same-remote-job'
