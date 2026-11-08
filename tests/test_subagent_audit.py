"""Regression probes for registration, lifecycle and real business transports."""
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
from threading import Event
import ast
from pathlib import Path
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_writing_agent import env
from test_long_task_agents import live
from test_subagent_management import prepared, frame
from test_image_generation import configured, enqueue as image_task
from app import db, tasks, task_agents as agents, task_agent_registry as registry, provider
from app.ai_runtime import policy as ai_policy
from app.deepagent_runtime import runner, journal, policy, model_bridge
from app.deepagent_runtime.contracts import ResearchStop
from app.task_scheduling import WorkUnitYield


def test_explicit_registry_covers_real_dispatch_branches_without_a_wildcard():
    tree=ast.parse((Path(__file__).resolve().parents[1]/'backend/app/tasks.py').read_text(encoding='utf-8'))
    dispatch=next(n for n in tree.body if isinstance(n,ast.FunctionDef) and n.name=='_dispatch')
    kinds=set()
    for node in ast.walk(dispatch):
        if isinstance(node,ast.Compare) and ast.unparse(node.left) in ("task['kind']",'kind'):
            for part in ast.walk(node.comparators[0]):
                if isinstance(part,ast.Constant) and isinstance(part.value,str):kinds.add(part.value)
    assert kinds <= set(registry.WORKFLOWS)|registry.DIRECT


@pytest.mark.parametrize('kind',['advanced_analysis','unknown_workflow','writing_numeric_benchmark'])
def test_unknown_and_dead_workflows_do_not_create_research_agents(client,kind):
    task=live(project(client),kind)
    assert agents.assignment(task)=={'required':False,'reason':'unregistered_workflow'}
    with pytest.raises(ValueError):tasks.dispatch(task)
    assert not agents.view(task)['executions']


@pytest.mark.parametrize('action,role', [('latex','local_worker'),('execute','local_worker'),
    ('parse','tool_agent'),('zotero','tool_agent'),('guide','document_agent'),('translate','document_agent')])
def test_studio_uses_the_registered_business_role(client,action,role):
    task=tasks.enqueue(project(client),'studio',{'action':action})
    assert agents.assignment(task)['role']==role


def test_plain_custom_assistant_and_frozen_metadata_are_not_input_scope(client):
    pid=project(client)
    task=tasks.enqueue(pid,'studio',{'action':'chat','agent_snapshot':{'capabilities':['document'],'prompt':'配'*16000},
        'use_knowledge':True,'instruction':'你好'})
    assert not agents.assignment(task)['required']
    original=file(client,pid,'研究原文的适用条件。')
    scoped=tasks.enqueue(pid,'studio',{'action':'chat','file_ids':[original['id']],
        'agent_snapshot':{'capabilities':['document']},'use_knowledge':False})
    assert agents.assignment(scoped)['required']
    assert agents.assignment(scoped)['role']=='research_agent'


def test_abstract_uses_actual_bibliography_input_size(client):
    pid=project(client);identity=db.uid()
    db.execute('INSERT INTO bibliography(id,project_id,metadata,created_at) VALUES(?,?,?,?)',
        (identity,pid,db.dumps({'abstract':'短摘要'}),db.now()))
    task=tasks.enqueue(pid,'studio',{'action':'abstract','reference_id':identity})
    assert not agents.assignment(task)['required']
    db.execute('UPDATE bibliography SET metadata=? WHERE id=?',(db.dumps({'abstract':'长'*13000}),identity))
    assert agents.assignment(task)['required']


@pytest.mark.parametrize('old_policy',[agents.LEGACY_POLICY,agents.COLLABORATION_POLICY])
def test_old_frozen_policy_keeps_identity_selection_and_collaboration(client,old_policy):
    task=live(project(client),'advanced_analysis')
    protocol=ai_policy.frozen(task);protocol['task_agents']=old_policy
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(protocol),task['id']))
    assert agents.assignment(task)['required']
    agents.dispatch(task,lambda _: {'complete':True})
    assert {a['version'] for a in agents.view(task)['executions']}=={old_policy['version']}
    assert agents.collaborative(task)==('collaboration' in old_policy)


def test_same_unit_cannot_execute_concurrently_but_distinct_units_can(client):
    task=live(project(client));entered=Event();release=Event();effects=[]
    def blocked():
        entered.set()
        assert release.wait(5)
        effects.append('first')
    def workflow(local):
        with ThreadPoolExecutor(max_workers=2) as pool:
            first=pool.submit(copy_context().run,agents.call,local,'same','first',blocked)
            assert entered.wait(5)
            try:
                with pytest.raises(HTTPException) as rejected:
                    agents.call(local,'same','duplicate',lambda:effects.append('duplicate'))
                assert rejected.value.detail['code']=='SUBAGENT_IN_PROGRESS'
                agents.call(local,'different','independent',lambda:effects.append('different'))
            finally:release.set()
            first.result()
    agents.dispatch(task,workflow)
    assert effects==['different','first']
    assert all(a['status']=='completed' for a in agents.view(task)['executions'])


def test_stale_context_and_forged_project_never_reach_an_operation(client):
    task=live(project(client));other=project(client)
    def workflow(local):
        for forged in ({**local,'attempt':2},{**local,'project_id':other}):
            with pytest.raises(InterruptedError):
                agents.call(forged,'bad','bad',lambda:pytest.fail('unowned operation executed'))
        with pytest.raises(ValueError):
            agents.call(local,'bad-role','bad',lambda:pytest.fail('unknown role executed'),agent_role='unregistered')
    agents.dispatch(task,workflow)
    with pytest.raises(HTTPException):agents.view({**task,'project_id':other})


@pytest.mark.parametrize('result,status',[({'status':'limited'},'limited'),
    ({'state':'awaiting_input'},'awaiting_input'),({'state':'outcome_unknown'},'outcome_unknown'),
    ({'state':'budget_blocked'},'budget_blocked'),({'state':'needs_review'},'limited')])
def test_result_protocols_do_not_falsely_complete_agents(client,result,status):
    task=live(project(client))
    assert agents.dispatch(task,lambda _:result)==result
    assert {a['status'] for a in agents.view(task)['executions']}=={status}
    db.execute("UPDATE tasks SET status='cancelled',cancel_requested=1 WHERE id=?",(task['id'],))
    agents.close_cancelled(task)
    if status=='outcome_unknown':assert {a['status'] for a in agents.view(task)['executions']}=={status}


def test_images_transport_keeps_one_call_and_records_visual_model_agent(client,configured):
    calls,_=configured;task=image_task(client,project(client))
    assert tasks.run_one(task['id'])
    saved=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert saved['status']=='succeeded',saved['error']
    manifest=db.loads(db.one('SELECT manifest FROM generation_runs WHERE task_id=?',(task['id'],))['manifest'])
    model=next(a for a in agents.view(saved)['executions'] if a['execution']=='model_stage')
    assert len(calls)==1 and model['role']=='visual_agent' and model['status']=='completed'
    assert manifest['task_subagent_id']==model['id'] and manifest['task_subagent_role']=='visual_agent'
    assert manifest['provider_profile']=='image-generation'


def admit(e):
    task,adapter,run=prepared(e);p=policy.selected(task)
    operation=runner.dispatch(task,run,adapter,frame(run,'tool.admit',name='task',
        arguments={'subagent_type':'literature'},tool_call_id='audit-child'),p)
    return task,adapter,run,p,operation,'root/task:audit-child'


@pytest.mark.parametrize('kind,payload', [('complete',{'text':'{"summary":"forged"}'}),
    ('artifact.publish',{'path':'/research/forged.txt','content':'forged'}),
    ('checkpoint.commit',{}),('hello',{}),('progress',{})])
def test_children_cannot_submit_parent_lifecycle_callbacks(env,kind,payload):
    task,adapter,run,p,_,path=admit(env)
    with pytest.raises(ResearchStop,match='协调者'):
        packet=frame(run,kind,path=path);packet['payload']=payload
        runner.dispatch(task,run,adapter,packet,p)


def test_closed_child_replays_only_committed_result_without_new_model_send(env,monkeypatch):
    task,adapter,run,p,admission,path=admit(env);calls=[]
    def generate(*a):calls.append(1);return {'text':'{"summary":"synthetic"}'}
    monkeypatch.setattr(model_bridge,'call_frame',generate)
    request=frame(run,'model.generate',path=path,role='literature',messages=[])
    result=runner.dispatch(task,run,adapter,request,p)
    completed=frame(run,'tool.complete',operation_id=admission['operation_id'])
    runner.dispatch(task,run,adapter,completed,p)
    runner.dispatch(task,run,adapter,completed,p)  # ACK loss is idempotent.
    assert runner.dispatch(task,run,adapter,request,p)==result and calls==[1]
    with pytest.raises(ResearchStop,match='委派已结束'):
        runner.dispatch(task,run,adapter,frame(run,'model.generate',1,path=path,role='literature',messages=[]),p)
    assert calls==[1]


def test_old_segment_and_failed_tool_cannot_publish_completion(env):
    task,adapter,run,p,admission,_=admit(env)
    operation=db.one('SELECT * FROM deepagent_operations WHERE id=?',(admission['operation_id'],))
    journal.mark(task,run,operation,'failed_before_send')
    with pytest.raises(ResearchStop,match='不能完成'):
        runner.dispatch(task,run,adapter,frame(run,'tool.complete',operation_id=operation['id']),p)
    db.execute('UPDATE deepagent_runs SET resume_segment=resume_segment+1 WHERE id=?',(run['id'],))
    with pytest.raises(ResearchStop,match='检查点段'):
        runner.dispatch(task,run,adapter,frame(run,'progress'),p)


def test_delegation_cannot_complete_while_child_operation_is_unresolved(env):
    task,adapter,run,p,admission,path=admit(env)
    packet=frame(run,'model.generate',path=path,role='literature')
    operation,_=journal.admit(task,run,packet,'model',p)
    journal.mark(task,run,operation,'outcome_unknown')
    with pytest.raises(ResearchStop,match='未完成或结果未知'):
        runner.dispatch(task,run,adapter,frame(run,'tool.complete',operation_id=admission['operation_id']),p)
    assert db.one('SELECT status FROM deepagent_executions WHERE execution_path=?',(path,))['status']!='completed'


def test_research_worker_has_exclusive_lifetime_and_releases_lock(client,monkeypatch):
    task=live(project(client));entered=Event();release=Event();seen=[]
    def work(*args,**kwargs):
        seen.append(1);entered.set();assert release.wait(5);return {'complete':True}
    monkeypatch.setattr(runner,'_run',work)
    with ThreadPoolExecutor(max_workers=1) as pool:
        first=pool.submit(runner.run,task,None)
        assert entered.wait(5)
        try:
            with pytest.raises(HTTPException) as rejected:runner.run(task,None)
            assert rejected.value.detail['code']=='RESEARCH_IN_PROGRESS'
        finally:release.set()
        assert first.result()=={'complete':True}
    assert seen==[1]
    assert runner.run(task,None)=={'complete':True}  # A later resume can acquire it.


def test_research_creation_rejects_forged_project_before_registering_run(env):
    task,adapter,_=prepared(env)
    forged={**task,'project_id':project(env['client'])}
    with pytest.raises(InterruptedError,match='项目身份'):
        runner.ensure_run(forged,adapter,'chapter_research','forged',policy.selected(task))
    assert not db.one("SELECT id FROM deepagent_runs WHERE episode_key='forged'")


@pytest.mark.parametrize('failure', [InterruptedError('cancelled'),TimeoutError('deadline'),
    provider.ProviderError('unknown',unknown=True),WorkUnitYield()])
def test_literature_loop_propagates_control_errors_before_next_document(client,monkeypatch,failure):
    from app import literature_refresh,material_summary,security
    pid=project(client);originals=[file(client,pid,'研究材料'+str(i)) for i in range(2)]
    security.save_key('synthetic-key',material_summary.PROFILE)
    db.set_setting('material_summary_provider',{**material_summary.DEFAULT,'model':'deepseek-test','input_price':0,'output_price':0})
    seen=[]
    def regenerate(*args):seen.append(1);raise failure
    monkeypatch.setattr(literature_refresh,'regenerate_file',regenerate)
    task=live(pid,'literature_refresh',generation_id=db.uid(),root_task_id=None,budget_limit=3,file_ids=[f['id'] for f in originals])
    with provider.attempt_budget(2),pytest.raises(type(failure)):
        agents.dispatch(task,lambda local:literature_refresh.process(local,db.loads(local['payload'])))
    assert seen==[1]
