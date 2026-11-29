"""Managed specialists, automatic business routing and durable lifecycle checks.

All model responses are synthetic; these tests make no provider requests.
"""
import json
from pathlib import Path
import pytest
from fastapi import HTTPException
from test_writing_agent import env
from test_writing_tool_runtime import running_task
from test_deepagent_runtime import Adapter, evidence_script
from test_workbench import client, file
from test_paper_writing import manuscript, launch
from app import db, tasks, provider, assistant_service, research_records
from app.deepagent_runtime import policy, runner, journal, model_bridge, delegation, api, health
from app.deepagent_runtime.contracts import ResearchStop


def frame(run, kind, index=0, path='root', **payload):
    return {'rpc_version':'deepagent.rpc.v1','run_id':run['id'],'type':kind,
            'execution_path':path,'resume_segment':run['resume_segment'],
            'operation_index':index,'payload':payload}


def prepared(e):
    policy.save(e['pid'],{'depth':'deep'})
    task=running_task(e);adapter=Adapter(e)
    run=runner.ensure_run(task,adapter,'chapter_research','management',policy.selected(task))
    journal.set_status(task,run,'running')
    return task,adapter,run


def report(calls):
    def generate(task,run,operation,payload,*args):
        calls.append((payload['role'],operation['id']))
        return {'text':json.dumps({'summary':'合成专家核查，仅描述冻结范围'})}
    return generate


def test_new_project_defaults_to_standard_and_explicit_auto_is_frozen(env):
    pid=env['client'].post('/api/v1/projects',json={'title':'自动研究默认策略'}).json()['id']
    assert policy.settings(pid)['depth']=='standard'
    assert not policy.enabled(tasks.enqueue(pid,'write_paper',{}))
    policy.save(pid,{'depth':'auto'})
    task=tasks.enqueue(pid,'write_paper',{'requirements':'显式自动研究的新任务'})
    assert policy.enabled(task)
    policy.save(pid,{'depth':'standard'})
    assert policy.enabled(task)  # The submitted policy remains frozen.
    assert not policy.enabled(tasks.enqueue(pid,'write_paper',{'requirements':'另一项新任务'}))


@pytest.mark.parametrize('operation,expected',[
    ('generate',True),('revise',True),('expand',True),
    ('polish',False),('translate',False),('compress',False),
])
def test_auto_writing_uses_material_scope_without_intercepting_focused_edits(env,operation,expected):
    policy.save(env['pid'],{'depth':'auto'})
    file(env['client'],env['pid'],'研究材料：合取条件须同时满足，不代表实测通过。')
    task=running_task(env,operation=operation,instruction='合取条件')
    assert policy.enabled(task) is expected


def test_auto_plain_chat_and_unavailable_protocol_keep_direct_path(env,monkeypatch):
    policy.save(env['pid'],{'depth':'auto'})
    plain=tasks.enqueue(env['pid'],'studio',{'action':'chat','agent_snapshot':{'capabilities':[]},'use_knowledge':False})
    assert policy.decision(plain)['reason']=='no_research_scope'
    paper=tasks.enqueue(env['pid'],'write_paper',{})
    monkeypatch.setattr(provider,'config',lambda:{'protocol':'responses'})
    assert policy.decision(paper)=={'enabled':False,'reason':'protocol_requires_direct_path'}
    monkeypatch.setattr(health,'status',lambda:{'installed':False,'dependency_integrity_verified':False})
    assert policy.decision(paper)['reason']=='research_runtime_unavailable'


def test_existing_auto_run_never_falls_back_to_another_execution_path(env,monkeypatch):
    policy.save(env['pid'],{'depth':'auto'});task=running_task(env);adapter=Adapter(env)
    assert not policy.enabled(task)
    runner.ensure_run(task,adapter,'chapter_research','prepared-context',policy.selected(task))
    monkeypatch.setattr(health,'status',lambda:{'installed':False,'dependency_integrity_verified':False})
    assert policy.enabled(task)


def test_managed_worker_calls_specialists_when_model_never_delegates(env,monkeypatch):
    task,adapter,_=prepared(env);calls=[]
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',report(calls))
    result=runner.run(task,adapter,episode_key='management')
    assert [role for role,_ in calls]==['literature','evidence_critic','coordinator']
    detail=api.get_run(env['pid'],result['run_id'])
    assert detail['orchestration']=='managed'
    children=[e for e in detail['executions'] if e['execution_path']!='root']
    assert {e['role'] for e in children}=={'literature','evidence_critic'}
    assert all(e['status']=='completed' and e['counts']['model']==1 for e in children)
    assert all(e['report'] for e in children)
    before=len(calls);assert runner.run(task,adapter,episode_key='management')==result;assert len(calls)==before


def test_legacy_frozen_protocol_keeps_model_directed_scheduling(env,monkeypatch):
    legacy={**policy.DEFAULTS,'version':'research.policy.v1','depth':'deep'}
    db.set_setting('research_policy:'+env['pid'],legacy)
    task=running_task(env)
    body=db.loads(task['payload']);body['ai_runtime']['deepagents']=legacy
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(db.dumps(body),task['id']))
    task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));calls=[]
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',report(calls))
    result=runner.run(task,Adapter(env))
    assert result['status']=='completed' and [role for role,_ in calls]==['coordinator']


def test_child_role_scope_and_parent_completion_are_enforced(env):
    task,adapter,run=prepared(env)
    adapter.catalog.append({'type':'function','function':{'name':'read_code','parameters':{'type':'object','properties':{}}}})
    with pytest.raises(ResearchStop,match='未经过委派'):
        runner.dispatch(task,run,adapter,frame(run,'model.generate',path='root/task:forged',role='literature'),policy.selected(task))
    admitted=runner.dispatch(task,run,adapter,frame(run,'tool.admit',name='task',arguments={'subagent_type':'literature','description':'核对材料'},tool_call_id='owned'),policy.selected(task))
    child=db.one("SELECT * FROM deepagent_executions WHERE execution_path='root/task:owned'")
    assert child['role']=='literature' and child['status']=='queued'
    for packet in [frame(run,'model.generate',path='root/task:owned',role='project'),
                   frame(run,'tool.invoke',path='root/task:owned',name='read_code',arguments={},tool_call_id='forbidden')]:
        with pytest.raises(ResearchStop,match='角色'):runner.dispatch(task,run,adapter,packet,policy.selected(task))
    with pytest.raises(ResearchStop,match='身份不匹配'):
        runner.dispatch(task,run,adapter,frame(run,'tool.complete',path='root/task:owned',operation_id=admitted['operation_id']),policy.selected(task))
    with pytest.raises(ResearchStop,match='未完成'):
        runner.dispatch(task,run,adapter,frame(run,'complete',text='{"summary":"提前结束"}'),policy.selected(task))


def test_limits_role_reuse_and_concurrency_are_host_enforced(env):
    task,adapter,run=prepared(env);selected=policy.selected(task)
    first=frame(run,'tool.admit',name='task',arguments={'subagent_type':'literature'},tool_call_id='same')
    admitted=runner.dispatch(task,run,adapter,first,selected)
    second=frame(run,'tool.admit',1,name='task',arguments={'subagent_type':'literature'},tool_call_id='second')
    with pytest.raises(ResearchStop,match='并发'):runner.dispatch(task,run,adapter,second,selected)
    runner.dispatch(task,run,adapter,frame(run,'tool.complete',operation_id=admitted['operation_id']),selected)
    repeated=frame(run,'tool.admit',1,name='task',arguments={'subagent_type':'literature'},tool_call_id='same')
    with pytest.raises(ResearchStop,match='其他操作'):runner.dispatch(task,run,adapter,repeated,selected)
    for path in ('rooted','root/task:one/task:two','root/task:../outside'):
        with pytest.raises(ResearchStop):journal.execution(run,path)


@pytest.mark.parametrize('failure,status',[(RuntimeError('synthetic failure'),'failed'),
    (ResearchStop('awaiting_input','等待工具输入'),'awaiting_input'),
    (provider.ProviderError('synthetic unknown',unknown=True),'outcome_unknown')])
def test_failure_keeps_successful_sibling_and_closes_active_child(env,monkeypatch,failure,status):
    policy.save(env['pid'],{'depth':'deep'});task=running_task(env);adapter=Adapter(env)
    def generate(task,run,operation,payload,*args):
        if payload['role']=='evidence_critic':raise failure
        return {'text':'合成研究报告'}
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',generate)
    with pytest.raises(type(failure)):runner.run(task,adapter)
    children={e['role']:e['status'] for e in db.rows("SELECT role,status FROM deepagent_executions WHERE execution_path!='root'")}
    assert children=={'literature':'completed','evidence_critic':status}
    assert db.one('SELECT status FROM deepagent_runs')['status']==status


def test_cancellation_closes_children_and_stale_owner_cannot_change_them(env,monkeypatch):
    policy.save(env['pid'],{'depth':'deep'});task=running_task(env);adapter=Adapter(env)
    def generate(task,run,operation,payload,*args):
        db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
        return {'text':'中途取消'}
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',generate)
    with pytest.raises(InterruptedError):runner.run(task,adapter)
    run=db.one('SELECT * FROM deepagent_runs')
    assert run['status']=='cancelled'
    assert {e['status'] for e in db.rows('SELECT status FROM deepagent_executions')}=={'cancelled'}
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    journal.stop(task,run,'failed','late owner')
    assert db.one('SELECT status FROM deepagent_runs')['status']=='cancelled'


def test_task_center_cancellation_closes_queued_research_children(env):
    from app.main import cancel
    task,adapter,run=prepared(env)
    runner.dispatch(task,run,adapter,frame(run,'tool.admit',name='task',arguments={'subagent_type':'literature'},tool_call_id='pending'),policy.selected(task))
    db.execute("UPDATE tasks SET status='queued' WHERE id=?",(task['id'],))
    db.execute("UPDATE deepagent_runs SET status='queued' WHERE id=?",(run['id'],))
    assert cancel(task['id'])['status']=='cancelled'
    assert db.one('SELECT status FROM deepagent_runs WHERE id=?',(run['id'],))['status']=='cancelled'
    assert {e['status'] for e in db.rows('SELECT status FROM deepagent_executions')}=={'cancelled'}


def test_preflight_failure_is_visible_in_run_state(env,monkeypatch):
    task,adapter,run=prepared(env)
    monkeypatch.setattr(health,'status',lambda:{'installed':False,'dependency_integrity_verified':False})
    with pytest.raises(HTTPException):runner.run(task,adapter,episode_key='management')
    assert db.one('SELECT status FROM deepagent_runs WHERE id=?',(run['id'],))['status']=='failed'


def test_auto_research_and_evidence_repair_use_separate_managed_episodes(env,monkeypatch):
    from app import writing_tool_runtime
    policy.save(env['pid'],{'depth':'auto'})
    file(env['client'],env['pid'],'研究材料：两个条件必须同时满足。')
    task=running_task(env,operation='generate');calls=[]
    section=db.one('SELECT * FROM sections WHERE id=?',(env['sid'],))
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',evidence_script(env,calls))
    first=writing_tool_runtime.collect(task,section,'核实条件')
    repair=writing_tool_runtime.collect(task,section,'补证条件',operation='evidence_repair',initial_context={'requests':['条件范围'],'candidate_hash':'synthetic-candidate','repair_iteration':1})
    assert first['research_run_id']!=repair['research_run_id']
    assert {r['mode'] for r in db.rows('SELECT mode FROM deepagent_runs')}=={'chapter_research','evidence_repair'}
    assert all(r['status']=='completed' for r in db.rows('SELECT status FROM deepagent_executions'))


def test_auto_assistant_dispatch_uses_its_real_task_and_specialists(env,monkeypatch):
    policy.save(env['pid'],{'depth':'auto'});calls=[]
    original=file(env['client'],env['pid'],'研究材料的适用范围仅为项目成员。')
    conversation=research_records.save(env['pid'],'conversation',{'title':'自动研究测试','agent_id':'academic'})
    task=assistant_service.send_message(env['pid'],conversation['id'],{'text':'核实适用范围','file_ids':[original['id']],'use_knowledge':False})
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],));task=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',report(calls))
    result=tasks.dispatch(task)
    assert result
    run=db.one('SELECT * FROM deepagent_runs WHERE task_id=?',(task['id'],))
    assert run['mode']=='assistant_research' and run['conversation_id']==conversation['id']
    assert [role for role,_ in calls]==['literature','evidence_critic','coordinator']


def test_auto_full_paper_dispatch_runs_chapter_specialists_and_cross_chapter_review(manuscript,monkeypatch):
    e=manuscript;policy.save(e['pid'],{'depth':'auto'});calls=[]
    monkeypatch.setattr(runner,'DATA',Path(db.DB_PATH).parent)
    monkeypatch.setattr(model_bridge,'call_frame',report(calls))
    task=launch(e).json();assert tasks.run_one()
    saved=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert saved['status']=='succeeded',saved['error']
    runs=db.rows('SELECT mode,status FROM deepagent_runs WHERE task_id=?',(task['id'],))
    modes={r['mode'] for r in runs}
    assert {'chapter_research','cross_chapter_review'} <= modes <= {'chapter_research','cross_chapter_review','evidence_repair'}
    assert all(r['status']=='completed' for r in runs)
    assert sum(role=='coordinator' for role,_ in calls)==len(runs)
    assert sum(role=='evidence_critic' for role,_ in calls)==len(runs)