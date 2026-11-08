"""Long workflow delegation, fencing and source integrity; synthetic models only."""
from contextvars import ContextVar
import json
import httpx
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_material_summary import configured, transport, value
from app import db, tasks, provider, security, task_agents as agents
from app.ai_runtime import policy, gateway


def live(pid, kind='material_summary', **body):
    task=tasks.enqueue(pid,kind,body)
    db.execute("UPDATE tasks SET status='running',attempt=1 WHERE id=?",(task['id'],))
    return db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))


def test_all_long_domains_delegate_even_with_standard_research_and_missing_sdk(client,monkeypatch):
    from app.deepagent_runtime import health
    monkeypatch.setattr(health,'status',lambda:{'installed':False})
    pid=project(client)
    from app.task_agent_registry import WORKFLOWS
    for kind in sorted(set(WORKFLOWS)-{'write','studio'}):
        task=tasks.enqueue(pid,kind,{})
        assert agents.assignment(task)['required'],kind
        assert policy.frozen(task)['task_agents']==agents.POLICY
    for kind in agents.QUICK_KINDS:
        assert not agents.assignment(tasks.enqueue(pid,kind,{}))['required']


def test_large_edits_and_assistant_workflows_delegate_while_small_edits_stay_direct(client):
    pid=project(client)
    for operation in ('polish','translate','compress'):
        assert not agents.assignment(tasks.enqueue(pid,'write',{'operation':operation}))['required']
        assert agents.assignment(tasks.enqueue(pid,'write',{'operation':operation,'instruction':'原'*13000}))['required']
    assert agents.assignment(tasks.enqueue(pid,'studio',{'action':'chat','use_knowledge':True}))['required']
    assert not agents.assignment(tasks.enqueue(pid,'studio',{'action':'chat'}))['required']


def test_policy_is_server_frozen_and_old_children_do_not_silently_upgrade(client):
    pid=project(client);task=live(pid)
    with pytest.raises(HTTPException):policy.freeze('write',{'ai_runtime':{'task_agents':{**agents.POLICY,'max_depth':99}}},pid)
    # Choosing a legacy model engine for a new task does not disable delegation.
    legacy=policy.freeze('write',{'ai_runtime':{'version':'ai.runtime.v1','engine':'legacy'}},pid)
    assert legacy['ai_runtime']['task_agents']==agents.POLICY
    old=policy.frozen(task);old.pop('task_agents')
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(old),task['id']))
    assert agents.assignment(task)=={'required':False,'reason':'historical_protocol'}
    with policy.inherit_protocol(task):
        child=tasks.enqueue(pid,'material_summary',{'parent_task_id':task['id']})
    assert 'task_agents' not in policy.frozen(child)


def test_domain_executes_with_private_context_read_session_and_shared_budget(client):
    task=live(project(client));marker=ContextVar('private_agent_marker',default='parent')
    with db.read_session(),provider.attempt_budget(2):
        parent_connection=db._READ_SESSION.get()[1];budget=provider._ATTEMPT_BUDGET.get()
        def execute(local):
            assert local is not task and agents.CURRENT.get()['role']=='document_agent'
            assert db._READ_SESSION.get() is None
            with db.read_session():assert db._READ_SESSION.get()[1] is not parent_connection
            assert provider._ATTEMPT_BUDGET.get() is budget
            marker.set('child');local['phase']='private mutation'
            return {'ok':True}
        assert agents.dispatch(task,execute)=={'ok':True}
        assert marker.get()=='parent' and db._READ_SESSION.get()[1] is parent_connection
    assert task['phase']!='private mutation' and agents.CURRENT.get() is None
    assert {row['status'] for row in agents.view(task)['executions']}=={'completed'}


def test_delegation_requires_a_live_parent_and_matching_project_before_side_effects(client):
    pid=project(client);queued=tasks.enqueue(pid,'backup',{})
    with pytest.raises(InterruptedError):agents.dispatch(queued,lambda _:pytest.fail('queued work executed'))
    assert not agents.view(queued)['executions']
    task=live(pid,'backup',scope='second')
    forged={**task,'project_id':project(client)}
    with pytest.raises(InterruptedError):agents.dispatch(forged,lambda _:pytest.fail('cross-project work executed'))
    assert not agents.view(task)['executions']


def test_gateway_binds_distinct_requests_without_extra_calls_or_prompt_changes(client):
    task=live(project(client),'rules_ai');seen=[]
    def model(**arguments):
        seen.append(arguments)
        return {'text':'synthetic'}
    def execute(local):
        for text in ('范围甲','范围乙'):
            gateway.invoke(local,'原系统提示',text,{'stage':'extract'},None,model)
        return {'complete':True}
    agents.dispatch(task,execute)
    assert len(seen)==2 and all(s['system']=='原系统提示' for s in seen)
    assert {s['user'] for s in seen}=={'范围甲','范围乙'}
    assert len({s['manifest']['task_subagent_id'] for s in seen})==2
    assert {s['manifest']['task_subagent_role'] for s in seen}=={'rule_agent'}
    assert all(s['manifest']['task_subagent_parent_id'] for s in seen)
    assert '原系统提示' not in db.dumps(agents.view(task))


def test_cancel_preserves_completed_sibling_and_closes_active_agents(client):
    task=live(project(client))
    def execute(local):
        agents.call(local,'first','第一份资料',lambda:{'complete':True})
        def cancel():
            db.execute('UPDATE tasks SET cancel_requested=1 WHERE id=?',(task['id'],))
        agents.call(local,'second','第二份资料',cancel)
    with pytest.raises(InterruptedError):agents.dispatch(task,execute)
    states={item['label']:item['status'] for item in agents.view(task)['executions']}
    assert states['第一份资料']=='completed'
    assert states['第二份资料']==states['长任务协调']=='cancelled'


def test_yield_retains_success_and_resumes_with_stable_ids(client):
    from app.task_scheduling import WorkUnitYield
    task=live(project(client));first=[]
    def execute(local):
        agents.call(local,'finished','已保存片段',lambda:first.append(agents.CURRENT.get()['id']))
        if local['attempt']==1:raise WorkUnitYield()
        return {'complete':True}
    with pytest.raises(WorkUnitYield):agents.dispatch(task,execute)
    states={a['label']:a['status'] for a in agents.view(task)['executions']}
    assert states['已保存片段']=='completed' and states['长任务协调']=='paused'
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    agents.dispatch(db.one('SELECT * FROM tasks WHERE id=?',(task['id'],)),execute)
    assert first[0]==first[1]
    assert all(a['status']=='completed' for a in agents.view(task)['executions'])


def test_unknown_remote_result_closes_tree_without_retry(client):
    task=live(project(client));seen=[]
    def sent(**arguments):
        seen.append(1)
        raise provider.ProviderError('合成远端未知',unknown=True)
    with pytest.raises(provider.ProviderError):
        agents.dispatch(task,lambda local:gateway.invoke(local,'s','u',{},None,sent))
    assert len(seen)==1
    assert {a['status'] for a in agents.view(task)['executions']}=={'outcome_unknown'}


def test_old_epoch_cannot_overwrite_successor_or_start_new_work(client):
    task=live(project(client))
    def replaced(local):
        db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
        successor=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
        agents.dispatch(successor,lambda _: {'complete':True})
    with pytest.raises(InterruptedError):agents.dispatch(task,replaced)
    assert all(a['status']=='completed' and a['attempt']==2 for a in agents.view(task)['executions'])
    with pytest.raises(InterruptedError):agents.dispatch(task,lambda _:pytest.fail('stale worker executed'))


def test_recovery_and_queued_cancel_close_abandoned_units(client):
    from app.main import cancel
    task=live(project(client),'backup')
    agents.dispatch(task,lambda _: {'complete':True})
    db.execute("UPDATE task_events SET payload=json_set(payload,'$.status','running') WHERE task_id=? AND event_type='subagent'",(task['id'],))
    db.execute('UPDATE tasks SET lease_until=0 WHERE id=?',(task['id'],))
    tasks.recover()
    assert {a['status'] for a in agents.view(task)['executions']}=={'paused'}
    cancel(task['id'])
    assert {a['status'] for a in agents.view(task)['executions']}=={'cancelled'}


def test_local_parse_runs_as_worker_without_a_model(client,monkeypatch):
    pid=project(client);original=file(client,pid,'本地解析的原文，不得创建模型请求。')
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('local task invoked a model'))
    task=tasks.enqueue(pid,'parse',{'file_id':original['id'],'skip_ai_autopilot':True})
    tasks.run_one(task['id'])
    current=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert current['status']=='succeeded',current
    workers=[a for a in agents.view(current)['executions'] if a['execution']=='local_worker']
    assert workers and all(a['status']=='completed' for a in workers)
    assert not db.rows('SELECT * FROM generation_runs')


@pytest.mark.parametrize('shared_budget',[False,True])
def test_literature_workers_keep_parent_context_in_threads_and_separate_file_units(client,monkeypatch,shared_budget):
    from contextlib import nullcontext
    from threading import get_ident
    from app import literature_refresh,material_summary
    from test_literature_refresh import fake_model
    pid=project(client);files=[file(client,pid,'文献'+str(i)+'：适用范围仅为单用户。') for i in range(3)]
    security.save_key('synthetic-summary-key',material_summary.PROFILE)
    db.set_setting('material_summary_provider',{**material_summary.DEFAULT,'model':'deepseek-test','input_price':0,'output_price':0})
    seen=[]
    thread_ids=[];budgets=[]
    def observe():
        seen.append(agents.CURRENT.get());thread_ids.append(get_ident());budgets.append(provider._ATTEMPT_BUDGET.get())
    fake_model(monkeypatch,observe)
    task=tasks.enqueue(pid,'literature_refresh',{'generation_id':db.uid(),'root_task_id':None,
        'file_ids':[f['id'] for f in files],'budget_limit':3})
    caller=get_ident()
    with provider.attempt_budget(2) if shared_budget else nullcontext(None) as budget:
        tasks.run_one(task['id'])
    current=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert current['status']=='succeeded',current['error']
    assert len(seen)==3 and len({a['id'] for a in seen})==3
    assert all(a['role']=='document_agent' and a['task_id']==task['id'] for a in seen)
    if shared_budget:assert set(thread_ids)=={caller} and all(b is budget for b in budgets)
    else:assert caller not in thread_ids
    assert len([a for a in agents.view(current)['executions'] if a['depth']==2])==3


def test_literal_knowledge_delegates_each_file_and_retains_source_validation(client,monkeypatch):
    from app import knowledge_builds,knowledge_units
    pid=project(client);original=file(client,pid,'文献索引只保留原文，不声明语义已经核验。')
    knowledge_units.build(pid,original['id'])
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('literal build invoked a model'))
    task=knowledge_builds.start(pid,{'mode':'literal','namespace':'literature','file_ids':[original['id']]})
    tasks.run_one(task['id'])
    current=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert current['status']=='succeeded',current['error']
    units=[a for a in agents.view(current)['executions'] if a['depth']==2]
    assert len(units)==1 and units[0]['execution']=='local_worker' and units[0]['status']=='completed'
    db.execute("UPDATE pages SET text=text||'新来源条件' WHERE file_id=?",(original['id'],))
    stale=live(pid,'graph_wiki_build',**db.loads(task['payload']))
    result=tasks.dispatch(stale)
    assert not result['complete'] and result['failures'][0]['code']=='SOURCE_CHANGED'
    assert agents.view(stale)['executions'][0]['status']=='limited'


def test_real_summary_transport_uses_delegation_and_rechecks_source(client,monkeypatch):
    configured(monkeypatch);pid=project(client);original=file(client,pid,'研究方法只在单用户范围验证。');requests=[]
    def handle(request):
        requests.append(json.loads(request.content))
        return httpx.Response(200,json={'choices':[{'message':{'content':db.dumps(value())},'finish_reason':'stop'}],
            'usage':{'prompt_tokens':10,'completion_tokens':10}})
    transport(monkeypatch,handle)
    task=client.post('/api/v1/files/'+original['id']+'/summary').json()['task']
    tasks.run_one(task['id'])
    run=db.one('SELECT * FROM generation_runs WHERE task_id=?',(task['id'],));manifest=db.loads(run['manifest'])
    assert manifest['task_subagent_role']=='document_agent' and len(requests)==1
    detail=client.get('/api/v1/tasks/'+task['id']).json()
    assert detail['status']=='succeeded' and len(detail['subagents']['executions'])>=4
    endpoint=f'/api/v1/ai-runtime/projects/{pid}/tasks/{task["id"]}/execution'
    assert client.get(endpoint).json()['subagents']==detail['subagents']
    other=project(client)
    assert client.get(endpoint.replace(pid,other)).status_code==404
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    db.execute('DELETE FROM material_summaries WHERE file_id=?',(original['id'],))
    assert client.post('/api/v1/files/'+original['id']+'/summary').status_code==422
    assert len(requests)==1
