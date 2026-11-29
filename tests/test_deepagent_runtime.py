"""Offline production worker tests. Synthetic models never contact a provider."""
import base64,json,sqlite3
from contextlib import closing
import pytest
from test_writing_agent import env
from test_writing_tool_runtime import running_task
from app import db,tasks
from app.deepagent_runtime import runner,policy,journal,checkpoints,model_bridge
from app.deepagent_runtime.contracts import ResearchStop,virtual_path

class Adapter:
    def __init__(self,e):
        self.profile=e['profile'];self.payload={'question':'离线合成来源探针，不是论文质量证据'};self.manifest={};self.reads=[]
        self.catalog=[{'type':'function','function':{'name':'search_fixture','description':'读取合成材料','parameters':{'type':'object','properties':{'query':{'type':'string'}},'required':['query']}}}]
    def validate(self):return []
    def invoke(self,name,args,cid):self.reads.append(cid);return {'data':{'evidence_id':'fixture'}}
    def provided_ids(self):return {'fixture'},set()

def scripted(calls):
    def generate(task,run,operation,payload,*args):
        calls.append((payload['role'],operation['id'],operation['resume_segment']))
        completed=[m.get('name') for m in payload['messages'] if m['role']=='tool']
        # Tool names are optional in the chat wire; identify the host IDs too.
        ids={m.get('tool_call_id') for m in payload['messages'] if m['role']=='tool'}
        def call(name,identity,args):return {'text':'','tool_calls':[{'id':identity,'name':name,'arguments':json.dumps(args)}],'message':{'role':'assistant','content':None,'tool_calls':[{'id':identity,'type':'function','function':{'name':name,'arguments':json.dumps(args)}}]}}
        if payload['role']!='coordinator':return {'text':'合成专家发现，非真实文献结果','message':{'role':'assistant','content':'合成专家发现，非真实文献结果'}}
        if 'plan' not in ids:return call('write_todos','plan',{'todos':[{'content':'核对合成材料','status':'in_progress'}]})
        if 'search' not in ids:return call('search_fixture','search',{'query':'fixture'})
        if 'file' not in ids:return call('write_file','file',{'file_path':'/research/plan.md','content':'合成研究计划'})
        if not any(str(identity).startswith('managed_') for identity in ids):
            if 'delegate1' not in ids:return call('task','delegate1',{'description':'核对合成证据1','subagent_type':'literature'})
            if 'delegate2' not in ids:return call('task','delegate2',{'description':'核对合成证据2','subagent_type':'literature'})
        value={'summary':'合成探针完成','questions':[{'id':'Q1','question':'fixture','coverage':'covered','evidence_ids':['fixture']}],'findings':[{'id':'F1','statement':'仅为合成断言','evidence_ids':['fixture'],'support':'supported'}]}
        return {'text':json.dumps(value,ensure_ascii=False),'message':{'role':'assistant','content':json.dumps(value,ensure_ascii=False)}}
    return generate

def setup(e,monkeypatch):
    policy.save(e['pid'],{'depth':'deep'});task=running_task(e);adapter=Adapter(e);calls=[]
    monkeypatch.setattr(runner,'DATA',e['path']);monkeypatch.setattr(model_bridge,'call_frame',scripted(calls))
    return task,adapter,calls

def test_worker_native_sdk_specialists_files_and_replay(env,monkeypatch):
    task,adapter,calls=setup(env,monkeypatch)
    result=runner.run(task,adapter)
    assert result['status']=='completed'
    assert len(adapter.reads)==1
    children=db.rows("SELECT execution_path FROM deepagent_executions WHERE run_id=? AND execution_path!='root'",(result['run_id'],))
    assert {r['execution_path'] for r in children}=={'root/task:managed_literature','root/task:managed_evidence_critic'}
    assert result['artifact_ids']
    count=len(calls);assert runner.run(task,adapter)==result;assert len(calls)==count
    row=db.one('SELECT * FROM deepagent_runs WHERE id=?',(result['run_id'],))
    checkpoints.validate_image(__import__('app.security',fromlist=['safe_object']).safe_object(row['checkpoint_blob']).read_bytes(),24*1024*1024)
    # Capacity is reported against the frozen limit so a nearly-full ancestor
    # closure can be warned about before it hits the hard rejection.
    metrics=db.loads(row['metrics_json'],{});limit=policy.selected(task)['checkpoint_snapshot_bytes']
    assert metrics['checkpoint_raw_bytes']>0 and limit==96*1024*1024
    assert 0<metrics['checkpoint_capacity_fraction']<=1
    assert metrics['checkpoint_capacity_warning']==(metrics['checkpoint_raw_bytes']>limit*.75)

def test_summary_maintenance_exhaustion_falls_back_instead_of_ending_the_run(env,monkeypatch):
    policy.save(env['pid'],{'depth':'deep','max_summary_calls':1})
    task=running_task(env);adapter=Adapter(env)
    monkeypatch.setattr(runner,'DATA',env['path'])
    monkeypatch.setattr(model_bridge,'call_frame',lambda *args,**kwargs:{'text':'合成会话摘要','run_id':None})
    frozen=policy.selected(task);run=runner.ensure_run(task,adapter,'chapter_research','summary-quota',frozen)

    def packet(index,path='root'):
        return {'type':'model.generate','rpc_version':'deepagent.rpc.v1','run_id':run['id'],
                'execution_path':path,'operation_index':index,'resume_segment':run['resume_segment'],
                'payload':{'purpose':'summary','role':'coordinator','messages':[{'role':'user','content':'压缩会话'}],'tools':[]}}

    first=runner.dispatch(task,run,adapter,packet(0),frozen)
    assert isinstance(first,dict) and '_maintenance_exhausted' not in first
    # A second summary reaches the configured ceiling. This must stay a
    # deterministic navigation fallback, not terminate the whole research.
    second=runner.dispatch(task,run,adapter,packet(1),frozen)
    assert second['_maintenance_exhausted'] is True and second['safe_before_send'] is True
    assert second['fallback']=='protected_original_anchors_and_history_index'
    # Only the fallback attempt is settled; the run itself is not stopped.
    assert db.one('SELECT status FROM deepagent_runs WHERE id=?',(run['id'],))['status'] not in ('cancelled','failed','limited','stale')


def test_worker_resume_from_host_snapshot_after_yield(env,monkeypatch):
    task,adapter,calls=setup(env,monkeypatch)
    from app import task_scheduling
    original=task_scheduling.boundary;stopped=[]
    def boundary(task,cursor):
        if adapter.reads and not stopped:stopped.append(True);raise task_scheduling.WorkUnitYield()
    monkeypatch.setattr(task_scheduling,'boundary',boundary)
    with pytest.raises(task_scheduling.WorkUnitYield):runner.run(task,adapter)
    before=len(calls);monkeypatch.setattr(task_scheduling,'boundary',original)
    result=runner.run(task,adapter)
    assert result['status']=='completed' and len(adapter.reads)==1
    assert len(calls)>before

def test_model_response_replay_before_checkpoint_commit(env,monkeypatch):
    task,adapter,calls=setup(env,monkeypatch);original=checkpoints.commit;stopped=[]
    def commit(task,run,payload,policy):
        if calls and not stopped:stopped.append(True);raise RuntimeError('synthetic crash before checkpoint commit')
        return original(task,run,payload,policy)
    monkeypatch.setattr(checkpoints,'commit',commit)
    with pytest.raises(RuntimeError):runner.run(task,adapter)
    assert len(calls)==1
    result=runner.run(task,adapter)
    assert result['status']=='completed'
    assert len({op for _,op,_ in calls})==len(calls)
    assert len(adapter.reads)==1

def test_operation_identity_unknown_barrier_and_fencing(env):
    policy.save(env['pid'],{'depth':'deep'});task=running_task(env);adapter=Adapter(env)
    run=runner.ensure_run(task,adapter,'chapter_research','identity',policy.selected(task));journal.set_status(task,run,'running')
    from app.deepagent_runtime import delegation
    for index,call_id in enumerate(('a','b')):
        payload={'name':'task','arguments':{'subagent_type':'literature'},'tool_call_id':call_id}
        op,_=journal.admit(task,run,{'execution_path':'root','operation_index':index,'resume_segment':0,'payload':payload},'harness_tool',{**policy.DEFAULTS,'max_concurrency':2})
        journal.delegate(task,run,op,payload,delegation.specialists(adapter));journal.mark(task,run,op,'running')
    def packet(path,args={}):return {'execution_path':path,'operation_index':0,'resume_segment':0,'payload':{'name':'fixture','arguments':args}}
    a,_=journal.admit(task,run,packet('root/task:a'),'business_tool',policy.DEFAULTS)
    b,_=journal.admit(task,run,packet('root/task:b'),'business_tool',policy.DEFAULTS)
    assert a['id']!=b['id']
    journal.finish(task,run,a,{'ok':True});assert journal.admit(task,run,packet('root/task:a'),'business_tool',policy.DEFAULTS)[1]=={'ok':True}
    with pytest.raises(ResearchStop,match='输入变化'):journal.admit(task,run,packet('root/task:a',{'changed':True}),'business_tool',policy.DEFAULTS)
    journal.mark(task,run,b,'outcome_unknown')
    with pytest.raises(ResearchStop,match='未知'):journal.admit(task,run,packet('root'),'model',policy.DEFAULTS)
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):journal.finish(task,run,a,{'late':True})

def test_policy_freezes_legacy_compatibility_and_api_scope(env):
    task=running_task(env);assert not policy.enabled(task)
    policy.save(env['pid'],{'depth':'deep'});assert not policy.enabled(task)
    assert policy.enabled(running_task(env))
    from app.ai_runtime.policy import validate
    validate({'version':'ai.runtime.v2','graph_version':'chapter.graph.v3','engine':'legacy','quality':'legacy','max_parallel_checks':1})
    client=env['client'];pid=env['pid']
    assert client.get(f'/api/v2/projects/{pid}/research/policy').status_code==200
    assert client.post(f'/api/v1/projects/{pid}/research-runs',json={'question':'范围为空'}).status_code==422
    assert client.get(f'/api/v1/projects/{pid}/research-runs/missing').status_code==404

def test_unread_citations_and_virtual_path_rejected(env):
    task=running_task(env);adapter=Adapter(env);run=runner.ensure_run(task,adapter,'chapter_research','citation',policy.selected(task))
    with pytest.raises(ValueError,match='未读取'):runner.result_value(task,run,adapter,{'summary':'x','findings':[{'id':'F1','statement':'x','evidence_ids':['fabricated']}]})
    for path in ('/research/../secret','C:/secret','/research/%2e%2e/secret','/research\\secret'):
        with pytest.raises(__import__('fastapi').HTTPException):virtual_path(path)

def test_host_commit_ack_loss_resumes_latest_segment(env,monkeypatch):
    task,adapter,calls=setup(env,monkeypatch);original=checkpoints.commit;stopped=[]
    def commit(task,run,payload,policy):
        result=original(task,run,payload,policy)
        if adapter.reads and not stopped:stopped.append(True);raise RuntimeError('synthetic lost checkpoint ACK')
        return result
    monkeypatch.setattr(checkpoints,'commit',commit)
    with pytest.raises(RuntimeError):runner.run(task,adapter)
    result=runner.run(task,adapter)
    assert result['status']=='completed' and len(adapter.reads)==1
    assert len({op for _,op,_ in calls})==len(calls)

def test_actual_writing_adapter_provider_ledger_and_native_envelope(env,monkeypatch):
    from app import provider,writing_tool_runtime
    from app.writing_agent import coordinator
    from test_writing_agent import start
    policy.save(env['pid'],{'depth':'deep'})
    session=start(env);step=db.one('SELECT * FROM writing_steps WHERE session_id=?',(session['id'],))
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(step['task_id'],))
    db.execute("UPDATE writing_steps SET state='running',lease_epoch=1 WHERE id=?",(step['id'],))
    task=db.one('SELECT * FROM tasks WHERE id=?',(step['task_id'],));sent=[]
    def generate(system,user,images=None):
        frame=json.loads(user);sent.append(frame)
        if not any(m['role']=='tool' for m in frame['messages']):
            calls=[{'id':'call_1','name':'get_evidence','arguments':json.dumps({'evidence_id':env['eid']})}]
            raw={'role':'assistant','content':None,'reasoning_content':'fixture reasoning protocol field','tool_calls':[{'id':'call_1','type':'function','function':{'name':'get_evidence','arguments':calls[0]['arguments']}}]}
            envelope={'text':'','message':raw,'tool_calls':calls}
        else:
            value={'summary':'核对冻结源码的授权条件；未声称实测','findings':[{'id':'F1','statement':'授权条件为合取','evidence_ids':[env['eid']],'support':'supported'}]}
            text=json.dumps(value,ensure_ascii=False);envelope={'text':text,'message':{'role':'assistant','content':text},'tool_calls':[]}
        return {'text':json.dumps(envelope,ensure_ascii=False),'usage':{'input_tokens':100,'output_tokens':30},'cost':0,'remote_id':'fixture-'+str(len(sent)),'request_hash':__import__('hashlib').sha256(user.encode()).hexdigest()}
    monkeypatch.setattr(provider,'generate',generate);monkeypatch.setattr(runner,'DATA',env['path'])
    result=coordinator.process_step(task,{'step_id':step['id']})
    assert result['evidence_ids']==[env['eid']]
    assert result['research_findings'][0]['evidence_ids']==[env['eid']]
    assert len(sent)==5
    assistant=next(m for frame in sent for m in frame['messages'] if m['role']=='assistant' and m.get('reasoning_content'))
    assert assistant['reasoning_content']=='fixture reasoning protocol field'
    runs=db.rows('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],))
    assert len(runs)==5
    scopes=[db.loads(r['manifest']) for r in runs]
    assert len({s['agent_slot_key'] for s in scopes})==5
    assert all(s['research_run_id']==result['research_run_id'] for s in scopes)
    assert len(db.rows('SELECT id FROM tool_observations WHERE step_id=?',(step['id'],)))==2

def test_model_limit_and_source_revocation_before_next_send(env,monkeypatch):
    task,adapter,calls=setup(env,monkeypatch)
    initial=adapter.validate
    def validate():
        if adapter.reads:raise __import__('fastapi').HTTPException(403,'synthetic revoked source')
        return initial()
    adapter.validate=validate
    with pytest.raises(__import__('fastapi').HTTPException):runner.run(task,adapter)
    assert len(adapter.reads)==1
    assert db.one('SELECT status FROM deepagent_runs WHERE task_id=?',(task['id'],))['status']=='stale'
    assert len(calls)==4


def evidence_script(e,calls):
    def generate(task,run,operation,payload,*args):
        calls.append(operation['id'])
        if not any(m['role']=='tool' for m in payload['messages']):
            return {'tool_calls':[{'id':'read-once','name':'get_evidence','arguments':json.dumps({'evidence_id':e['eid']})}]}
        value={'summary':'合成证据研究','questions':[{'id':'Q1','question':'授权条件','coverage':'covered','evidence_ids':[e['eid']]}],
            'findings':[{'id':'F1','statement':'静态授权条件是合取','evidence_ids':[e['eid']],'support':'supported'}]}
        return {'text':json.dumps(value,ensure_ascii=False)}
    return generate


def test_real_writing_scope_survives_new_task_attempt_and_rejects_catalog_citation(env,monkeypatch):
    from app import writing_tool_runtime,task_scheduling
    policy.save(env['pid'],{'depth':'deep'});task=running_task(env);calls=[]
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',evidence_script(env,calls))
    section=db.one('SELECT * FROM sections WHERE id=?',(env['sid'],));stopped=[]
    def boundary(task,cursor):
        if db.one('SELECT id FROM tool_observations') and not stopped:stopped.append(True);raise task_scheduling.WorkUnitYield()
    monkeypatch.setattr(task_scheduling,'boundary',boundary)
    with pytest.raises(task_scheduling.WorkUnitYield):writing_tool_runtime.collect(task,section,'核对授权条件')
    original=db.one('SELECT * FROM deepagent_runs WHERE task_id=?',(task['id'],))
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    result=writing_tool_runtime.collect(task,section,'核对授权条件')
    assert result['research_run_id']==original['id'] and result['evidence_ids']==[env['eid']]
    assert db.one('SELECT COUNT(*) n FROM tool_observations')['n']==2
    from app.deepagent_runtime.tool_bridge import WritingAdapter
    step=db.one('SELECT * FROM writing_steps WHERE id=?',(original['writing_step_id'],));session=db.one('SELECT * FROM writing_sessions WHERE id=?',(step['session_id'],))
    empty=WritingAdapter(task,{**step,'id':'no-observations'},session,env['profile'],{'evidence':[{'id':env['eid']}]},{'evidence_versions':{env['eid']:'version'}})
    assert env['eid'] not in empty.provided_ids()[0]


def test_standalone_actual_source_read_report_api_and_complete_bundle(env,monkeypatch):
    from pathlib import Path
    from app import resource_refs,knowledge_transfer,quality_experiments
    from app.deepagent_runtime import adapters,api
    ref=resource_refs.make(env['pid'],'evidence',env['eid']);calls=[]
    task=tasks.enqueue(env['pid'],'deep_research',{'research_depth':'deep'})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    def generate(task,run,operation,payload,*args):
        calls.append(operation['id'])
        assert 'SECRET=' not in db.dumps(payload)
        if not any(m['role']=='tool' for m in payload['messages']):
            assert 'read_research_product' in {t['function']['name'] for t in payload['tools']}
            return {'tool_calls':[{'id':'product-read','name':'read_research_product','arguments':json.dumps({'source_id':env['eid']})}]}
        return {'text':json.dumps({'summary':'合成静态证据核查','findings':[{'id':'F1','statement':'源码条件为合取，运行结果未知','evidence_ids':[env['eid']],'support':'supported'}]})}
    monkeypatch.setattr(model_bridge,'call_frame',generate);monkeypatch.setattr(runner,'DATA',env['path'])
    result=adapters.standalone(task,{'question':'核对授权条件','source_refs':[ref]})
    detail=api.get_run(env['pid'],result['run_id']);assert detail['source_refs']==[ref]
    assert quality_experiments.research_metrics(task)['runs'][0]['run_id']==result['run_id']
    db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
    exported=knowledge_transfer.export(env['pid']);raw=Path(exported['path']).read_bytes();manifest,tables=knowledge_transfer.validate(raw)
    assert tables['deepagent_runs'][0]['checkpoint_blob']
    with __import__('zipfile').ZipFile(__import__('io').BytesIO(raw)) as archive:
        assert 'objects/'+tables['deepagent_runs'][0]['checkpoint_blob'] in archive.namelist()
    assert 'fork' not in knowledge_transfer.preview(raw)['strategies']
    restored=knowledge_transfer.restore(raw,{'mode':'isolated','expected_sha256':__import__('hashlib').sha256(raw).hexdigest()})
    with closing(sqlite3.connect(Path(restored['restored_data_directory'])/'workbench.sqlite3')) as connection:
        assert connection.execute('SELECT id FROM deepagent_runs').fetchone()[0]==result['run_id']
        assert not connection.execute('PRAGMA foreign_key_check').fetchall()


def test_cross_chapter_reading_and_source_change_stops_original_run(env,monkeypatch):
    from app import documents,security
    from app.deepagent_runtime import adapters
    revision=documents.save(security.require_section(env['sid']),documents.text_document('合成正文，未提供运行测量。'),None)
    rid=db.one('SELECT current_revision_id FROM sections WHERE id=?',(env['sid'],))['current_revision_id']
    task=tasks.enqueue(env['pid'],'deep_research',{'research_depth':'deep'})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    def generate(task,run,operation,payload,*args):
        return {'text':json.dumps({'summary':'合成跨章核查','gaps':[{'id':'G1','reason':'运行结果未知'}]})}
    monkeypatch.setattr(model_bridge,'call_frame',generate);monkeypatch.setattr(runner,'DATA',env['path'])
    body={'question':'核对正文依据','mode':'cross_chapter_review','section_versions':{env['sid']:rid}}
    result=adapters.standalone(task,body)
    assert result['gaps'][0]['reason']=='运行结果未知'
    documents.save(security.require_section(env['sid']),documents.text_document('合成正文新版'),rid)
    with pytest.raises(__import__('fastapi').HTTPException) as stale:adapters.standalone(task,body)
    assert stale.value.status_code==409


def test_per_session_depth_override_freezes_for_following_steps(env):
    from app.writing_agent import coordinator
    from app.writing_agent.common import state
    session=coordinator.create(env['pid'],{'section_id':env['sid'],'expected_project_state_revision':state(env['pid'])['revision'],
        'contract_version_id':env['contract']['id'],'profile_id':env['profile']['id'],'policy':{'research_depth':'deep'}})
    first=db.one('SELECT t.* FROM tasks t JOIN writing_steps s ON s.task_id=t.id WHERE s.session_id=?',(session['id'],))
    assert policy.enabled(first)
    policy.save(env['pid'],{'depth':'standard'})
    next_step=coordinator.enqueue(session['id'],'judgment')
    assert policy.enabled(db.one('SELECT * FROM tasks WHERE id=?',(next_step['task_id'],)))


def test_assistant_deep_reply_uses_real_studio_task_without_writing_scope(env,monkeypatch):
    from app import assistant_service as service,research_records as store
    cid=store.save(env['pid'],'conversation',{'title':'合成无章节研究'})['id']
    task=service.send_message(env['pid'],cid,{'text':'请指出当前材料的缺口','file_ids':[],'use_knowledge':False,'research_mode':'deep'})
    assert policy.enabled(task)
    monkeypatch.setattr(runner,'DATA',env['path'])
    monkeypatch.setattr(model_bridge,'call_frame',lambda *args,**kwargs:{'text':json.dumps({'summary':'未提供原文，研究无法证实主张','gaps':[{'id':'G1','reason':'缺少原文'}]})})
    assert tasks.run_one(task['id'])
    saved=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert saved['status']=='succeeded',saved['error']
    reply=db.loads(saved['result'])['message']['data']
    assert reply['research_run_id'] and '缺少原文' in reply['gaps']
    assert '冻结的研究问题尚未形成完整回答' in reply['gaps']
    run=db.one('SELECT * FROM deepagent_runs WHERE id=?',(reply['research_run_id'],))
    assert run['conversation_id']==cid and run['writing_step_id'] is None
    assert not db.rows('SELECT * FROM writing_sessions')


def test_real_worker_process_kill_after_committed_snapshot_does_not_repeat_read(env,monkeypatch):
    task,adapter,calls=setup(env,monkeypatch);original=checkpoints.commit;spawn=runner.subprocess.Popen;children=[];killed=[]
    def popen(*args,**kwargs):
        child=spawn(*args,**kwargs);children.append(child);return child
    def commit(task,run,payload,policy):
        ack=original(task,run,payload,policy)
        if adapter.reads and not killed:
            killed.append(True);children[0].kill();children[0].wait(timeout=5)
        return ack
    monkeypatch.setattr(runner.subprocess,'Popen',popen);monkeypatch.setattr(checkpoints,'commit',commit)
    with pytest.raises((OSError,ResearchStop)):runner.run(task,adapter)
    before=len(calls);result=runner.run(task,adapter)
    assert result['status']=='completed' and len(adapter.reads)==1 and len(calls)>before
    assert len({op for _,op,_ in calls})==len(calls)


def test_response_ceiling_and_one_final_format_repair(env,monkeypatch):
    policy.save(env['pid'],{'depth':'deep','max_model_responses':1});task=running_task(env);adapter=Adapter(env);calls=[]
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',scripted(calls))
    result=runner.run(task,adapter);assert result['status']=='limited' and len(calls)==1
    policy.save(env['pid'],{'max_model_responses':18});task=running_task(env);adapter=Adapter(env);repairs=[]
    def generate(task,run,operation,payload,*args):
        repairs.append(payload['purpose'])
        if payload['role']!='coordinator':return {'text':'合成专家报告'}
        return {'text':json.dumps({'summary':'合成报告结构已纠正'}) if payload['purpose']=='final_repair' else 'not json'}
    monkeypatch.setattr(model_bridge,'call_frame',generate)
    result=runner.run(task,adapter);assert result['status']=='completed' and repairs==['research','research','research','final_repair']


def test_persisted_research_events_reconnect_by_cursor_and_project_scope(env):
    task=running_task(env);adapter=Adapter(env);run=runner.ensure_run(task,adapter,'chapter_research','events',policy.selected(task))
    tasks.event(task['id'],'研究动作一',20,{'research_run_id':run['id']});tasks.event(task['id'],'研究动作二',30,{'research_run_id':run['id']})
    db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],))
    first=env['client'].get('/api/v2/tasks/'+task['id']+'/events');assert first.status_code==200
    identities=[int(line[4:]) for line in first.text.splitlines() if line.startswith('id: ')]
    again=env['client'].get('/api/v2/tasks/'+task['id']+'/events?after='+str(identities[-2]))
    assert [int(line[4:]) for line in again.text.splitlines() if line.startswith('id: ')]==identities[-1:]
    other=env['client'].post('/api/v1/projects',json={'title':'另一隔离项目'}).json()['id']
    assert env['client'].get('/api/v1/projects/'+other+'/research-runs/'+run['id']).status_code==404
