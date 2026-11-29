"""Real SDK coordination with synthetic responses and disposable databases."""
import json
from concurrent.futures import ThreadPoolExecutor
from contextvars import copy_context
import pytest
from fastapi import HTTPException
from test_workbench import client, project, file
from test_writing_agent import env
from test_long_task_agents import live
from test_subagent_management import prepared, frame
from app import db, task_agents, agent_collaboration as shared, resource_refs, provider
from app.ai_runtime import gateway, policy as ai_policy
from app.deepagent_runtime import runner, policy, journal, collaboration, model_bridge


def tool(task,adapter,run,index,path,name,**args):
    return runner.dispatch(task,run,adapter,frame(run,'tool.invoke',index,path,name=name,arguments=args,tool_call_id='tool'+str(index),execution_path=path),policy.selected(task))


def child(task,adapter,run,role='literature',index=0):
    identity='test_'+role
    admission=runner.dispatch(task,run,adapter,frame(run,'tool.admit',index,name='task',arguments={'subagent_type':role},tool_call_id=identity),policy.selected(task))
    return 'root/task:'+identity,admission


def test_sdk_report_handoff_question_answer_and_single_targeted_followup(env,monkeypatch):
    task,adapter,_=prepared(env);calls=[]
    def generate(task,run,operation,payload,*args):
        role=payload['role'];wire=db.dumps(payload['messages']);calls.append((role,wire))
        messages=shared.items(task,collaboration.scope(run))
        def invoke(identity,args):return {'tool_calls':[{'id':identity,'name':collaboration.SEND,'arguments':db.dumps(args)}]}
        if role=='evidence_critic':
            assert 'literature-result' in wire  # Automatic report delivery.
            if not any(m['kind']=='question' for m in messages):return invoke('ask',{'kind':'question','recipient':'literature','body':'请核对适用条件'})
        if role=='literature' and 'managed_followup_' in db.one('SELECT execution_path FROM deepagent_executions WHERE id=?',(operation['execution_id'],))['execution_path']:
            question=next(m for m in messages if m['kind']=='question')
            assert question['body'] in wire
            if not any(m['kind']=='answer' for m in messages):return invoke('reply',{'kind':'answer','recipient':'evidence_critic','body':'条件尚不能证实，保留限制','reply_to':question['id']})
        if role=='coordinator':
            assert 'evidence_critic-result' in wire and '条件尚不能证实' in wire
        return {'text':db.dumps({'summary':role+'-result','findings':[]})}
    monkeypatch.setattr(runner,'DATA',env['path']);monkeypatch.setattr(model_bridge,'call_frame',generate)
    result=runner.run(task,adapter,episode_key='management')
    assert [role for role,_ in calls]==['literature','evidence_critic','evidence_critic','literature','literature','coordinator']
    messages=[m for m in result['collaboration']['messages'] if m['kind']!='report']
    assert [m['kind'] for m in messages]==['question','answer'] and messages[1]['reply_to']==messages[0]['id']
    assert not result['collaboration']['unresolved_ids']
    assert any(m['kind']=='report' and 'literature-result' in m['body'] for m in result['collaboration']['messages'])
    assert db.one("SELECT COUNT(*) n FROM deepagent_operations WHERE purpose='task'")['n']==3
    count=len(calls);assert runner.run(task,adapter,episode_key='management')==result;assert len(calls)==count


def test_mailbox_recipients_reply_causality_and_sender_are_host_owned(env):
    task,adapter,run=prepared(env)
    path,admission=child(task,adapter,run)
    question=tool(task,adapter,run,0,path,collaboration.SEND,kind='question',recipient='coordinator',body='范围是否足够？')['data']
    assert question['sender']['role']=='literature'
    runner.dispatch(task,run,adapter,frame(run,'tool.complete',operation_id=admission['operation_id']),policy.selected(task))
    critic,_=child(task,adapter,run,'evidence_critic',1)
    assert not tool(task,adapter,run,0,critic,collaboration.READ)['data']['messages']
    bad=tool(task,adapter,run,1,critic,collaboration.SEND,kind='answer',recipient='literature',body='冒名回复',reply_to=question['id'])
    assert bad['outcome']=='recoverable_error'
    root=tool(task,adapter,run,2,'root',collaboration.READ)['data']
    assert root['messages'][0]['id']==question['id']
    answer=tool(task,adapter,run,3,'root',collaboration.SEND,kind='answer',recipient='literature',body='保留来源不足的限制',reply_to=question['id'])
    assert answer['data']['sender']['role']=='coordinator'
    assert not shared.pending(shared.items(task,collaboration.scope(run)))
    with pytest.raises(ResearchStop):
        runner.dispatch(task,run,adapter,frame(run,'tool.invoke',path='root/task:forged',name=collaboration.READ,arguments={},tool_call_id='forged'),policy.selected(task))


from app.deepagent_runtime.contracts import ResearchStop


def test_conflict_remains_in_final_report_without_room_for_followup(env):
    task,adapter,run=prepared(env);path,_=child(task,adapter,run)
    message=tool(task,adapter,run,0,path,collaboration.SEND,kind='conflict',recipient='coordinator',body='两个条件互相矛盾')['data']
    result=runner.result_value(task,run,adapter,{'summary':'模型遗漏了冲突'})
    assert any(g['id']=='coordination:'+message['id'] and g['blocking'] for g in result['gaps'])
    assert result['collaboration']['unresolved_ids']==[message['id']]


def test_coordinator_resolution_closes_conflict_but_keeps_thread(env):
    task,adapter,run=prepared(env);path,_=child(task,adapter,run)
    conflict=tool(task,adapter,run,0,path,collaboration.SEND,kind='conflict',recipient='all',body='请协调条件差异')['data']
    tool(task,adapter,run,1,'root',collaboration.SEND,kind='resolution',recipient='literature',body='两项条件分别适用，保留差异',reply_to=conflict['id'])
    assert not collaboration.gaps(task,run) and len(collaboration.view(task,run)['messages'])==2


def test_domain_actual_handoffs_reach_next_model_and_retry_snapshot_is_frozen(client):
    task=live(project(client));seen=[]
    def generate(**args):seen.append(args);return {'text':'synthetic'}
    def workflow(local):
        task_agents.call(local,'read','核查资料',lambda:{'findings':[{'statement':'private original'}],'gaps':[{}],'complete':False})
        request=lambda:gateway.invoke(local,'system','question',{'stage':'verify'},None,generate)
        request()
        task_agents.call(local,'later','后续补充',lambda:{'findings':[{},{}]})
        request()
    task_agents.dispatch(task,workflow)
    assert len(seen)==2 and '核查资料' in seen[0]['system']
    assert seen[0]['system']==seen[1]['system'] and '后续补充' not in seen[1]['system']
    assert 'private original' not in db.dumps(shared.view(task,'task'))
    assert seen[0]['manifest']['agent_collaboration_receipt_id']==seen[1]['manifest']['agent_collaboration_receipt_id']


def test_preplanned_shared_context_remains_identical_after_sibling_handoff(client):
    task=live(project(client));seen=[]
    def workflow(local):
        task_agents.call(local,'before','预算前分析',lambda:{'findings':[{}]})
        metadata=task_agents.freeze_shared_context(local,'paper-hash')
        assert metadata.get('prepared_collaboration_receipt_id')
        planned=shared.deliver_snapshot(local,'system',metadata['prepared_collaboration_receipt_id'])
        task_agents.call(local,'after','预算后补充',lambda:{'findings':[{},{}]})
        gateway.invoke(local,'system','question',metadata,None,lambda **args:seen.append(args))
        assert seen[-1]['system']==planned
        assert '预算前分析' in planned and '预算后补充' not in planned
        assert shared.deliver_snapshot(local,planned,metadata['prepared_collaboration_receipt_id'])==planned
        with pytest.raises(HTTPException):
            shared.deliver_snapshot({**local,'id':'different-task'},'system',metadata['prepared_collaboration_receipt_id'])
    task_agents.dispatch(task,workflow)


def test_scopes_versions_cancellation_and_source_revocation(client):
    pid=project(client);task=live(pid);sender={'id':'host','role':'literature'}
    original=file(client,pid,'只能按授权范围讨论的原文')
    source=db.one('SELECT id FROM sources WHERE file_id=?',(original['id'],))
    ref=resource_refs.make(pid,'source',source['id'])
    shared.publish(task,'task',sender,'first',kind='report',body='有来源的分析',source_refs=[ref])
    snapshot,receipt=shared.snapshot(task,'task','consumer','request',lambda:shared.context(task,'task','coordinator'))
    assert snapshot['messages'] and receipt
    with pytest.raises(HTTPException):shared.items({**task,'project_id':project(client)},'task')
    with pytest.raises(HTTPException):shared.items(task,'research:foreign')
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    with pytest.raises(HTTPException):shared.snapshot(task,'task','consumer','request',lambda:pytest.fail('snapshot rebuilt'))
    with pytest.raises(HTTPException):shared.deliver_snapshot(task,'system',receipt)
    db.execute('UPDATE tasks SET attempt=2 WHERE id=?',(task['id'],))
    with pytest.raises(InterruptedError):shared.publish(task,'task',sender,'late',kind='report',body='late')
    assert len(shared.items(task,'task'))==1


def test_parallel_handoffs_use_isolated_sql_contexts_and_do_not_duplicate(client):
    task=live(project(client));sender={'id':'host','role':'document_agent'}
    def post(index):
        for _ in range(2):shared.publish(task,'task',sender,str(index),kind='report',body='报告'+str(index))
    with db.read_session(),ThreadPoolExecutor(max_workers=3) as pool:
        futures=[pool.submit(copy_context().run,post,i) for i in range(3)]
        for f in futures:f.result()
    assert len(shared.items(task,'task'))==3


def test_legacy_policy_keeps_old_prompt_and_sdk_catalog(env):
    task,adapter,run=prepared(env)
    frozen=ai_policy.frozen(task);frozen['task_agents']=task_agents.LEGACY_POLICY
    db.execute('UPDATE ai_task_protocols SET protocol=? WHERE task_id=?',(db.dumps(frozen),task['id']))
    body=db.loads(task['payload']);body['ai_runtime']=frozen
    task={**task,'payload':db.dumps(body)}
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    assert not task_agents.collaborative(task)
    from test_deepagent_runtime import Adapter
    legacy=Adapter(env);runner.ensure_run(task,legacy,'chapter_research','legacy',policy.selected(task))
    assert collaboration.SEND not in {t['function']['name'] for t in legacy.catalog}
    seen=[]
    task_agents.dispatch(task,lambda local:gateway.invoke(local,'original','original',{},None,lambda **a:seen.append(a)))
    assert seen[0]['system']=='original' and not shared.items(task,'task')


def test_collaboration_reaches_metered_provider_wire_and_replay_is_free(env,monkeypatch):
    task,adapter,run=prepared(env);sent=[]
    def generate(system,user,images=None):
        sent.append((system,user))
        envelope={'text':'真实传输链中的合成报告','message':{'role':'assistant','content':'真实传输链中的合成报告'},'tool_calls':[]}
        return {'text':db.dumps(envelope),'usage':{'input_tokens':10,'output_tokens':10},'cost':0,'remote_id':'synthetic','request_hash':'synthetic'}
    monkeypatch.setattr(provider,'generate',generate)
    path,admission=child(task,adapter,run)
    packet=frame(run,'model.generate',path=path,role='literature',messages=[{'role':'user','content':'读取已授权范围'}])
    runner.dispatch(task,run,adapter,packet,policy.selected(task))
    runner.dispatch(task,run,adapter,frame(run,'tool.complete',operation_id=admission['operation_id']),policy.selected(task))
    critic,_=child(task,adapter,run,'evidence_critic',1)
    next_packet=frame(run,'model.generate',path=critic,role='evidence_critic',messages=[{'role':'user','content':'反查'}])
    result=runner.dispatch(task,run,adapter,next_packet,policy.selected(task))
    assert 'agent_collaboration' in sent[1][1] and '真实传输链中的合成报告' in sent[1][1]
    assert runner.dispatch(task,run,adapter,next_packet,policy.selected(task))==result and len(sent)==2


def test_message_replay_after_journal_finish_crash_does_not_duplicate(env,monkeypatch):
    task,adapter,run=prepared(env);path,_=child(task,adapter,run);finish=journal.finish;crashed=[]
    def fail_once(task,run,op,*args,**kwargs):
        if op['purpose']==collaboration.SEND and not crashed:crashed.append(True);raise RuntimeError('crash after message persistence')
        return finish(task,run,op,*args,**kwargs)
    monkeypatch.setattr(journal,'finish',fail_once)
    with pytest.raises(RuntimeError):tool(task,adapter,run,0,path,collaboration.SEND,kind='question',recipient='coordinator',body='可恢复提问')
    result=tool(task,adapter,run,0,path,collaboration.SEND,kind='question',recipient='coordinator',body='可恢复提问')
    assert result['data']['body']=='可恢复提问' and len(shared.items(task,collaboration.scope(run)))==1


def test_message_context_and_count_limits_are_enforced(client,monkeypatch):
    task=live(project(client));sender={'id':'host','role':'literature'}
    for i in range(5):shared.publish(task,'task',sender,str(i),kind='question',recipient='coordinator',body=str(i)+'长'*3900)
    context=shared.context(task,'task','coordinator')
    assert len(db.dumps(shared.prompt_value(context)))<=shared.LIMITS['context_characters'] and context['omitted']>0
    monkeypatch.setitem(shared.LIMITS,'max_messages',5)
    with pytest.raises(ValueError,match='上限'):shared.publish(task,'task',sender,'extra',kind='report',body='extra')
    with pytest.raises(ValueError,match='长度'):shared.publish(task,'task',sender,'long',kind='report',body='长'*4001)


def test_local_worker_results_are_not_sent_to_models(client):
    task=live(project(client));seen=[]
    def workflow(local):
        task_agents.call(local,'local','本地原文解析',lambda:{'summary':'私有原文','items':[1]},execution='local_worker')
        gateway.invoke(local,'original','question',{},None,lambda **a:seen.append(a))
    task_agents.dispatch(task,workflow)
    assert seen[0]['system']=='original'
    assert shared.items(task,'task')[0]['remote'] is False


def test_research_cannot_be_driven_by_another_task_in_same_project(env):
    task,adapter,run=prepared(env)
    from test_writing_tool_runtime import running_task
    other=running_task(env)
    with pytest.raises(InterruptedError):runner.dispatch(other,run,adapter,frame(run,'report.catalog'),policy.selected(other))


def test_followup_cannot_exceed_original_delegation_allowance(env):
    task,adapter,run=prepared(env);path,admission=child(task,adapter,run)
    tool(task,adapter,run,0,'root',collaboration.SEND,kind='question',recipient='literature',body='需要补核')
    runner.dispatch(task,run,adapter,frame(run,'tool.complete',operation_id=admission['operation_id']),policy.selected(task))
    assert collaboration.next_followup(task,run,adapter,policy.selected(task))['role']=='literature'
    assert collaboration.next_followup(task,run,adapter,{**policy.selected(task),'max_delegations':1}) is None
    assert collaboration.next_followup(task,run,adapter,{**policy.selected(task),'max_model_responses':0}) is None
    assert collaboration.next_followup(task,run,adapter,{**policy.selected(task),'max_model_responses':2}) is None
    assert collaboration.next_followup(task,run,adapter,{**policy.selected(task),'budget_limit':0}) is None
    assert collaboration.gaps(task,run)


def test_invalid_expert_claim_is_not_published_as_structured_handoff(env):
    from app.deepagent_runtime import reports
    task,adapter,run=prepared(env);path,_=child(task,adapter,run)
    op,_=journal.admit(task,run,frame(run,'model.generate',path=path,role='literature'),'model',policy.selected(task))
    reports.record_model(task,run,op,{'text':db.dumps({'summary':'无依据断言','findings':[{'id':'F1','statement':'已通过','support':'supported'}]})},adapter)
    assert not shared.items(task,collaboration.scope(run))


def test_frozen_collaboration_policy_retains_v2_assignment_while_sharing(env):
    task,adapter,_=prepared(env)
    frozen=ai_policy.frozen(task)
    collaboration_policy=getattr(task_agents,'COLLABORATION_POLICY',task_agents.POLICY)
    assert collaboration_policy['version']=='task.agents.v2'
    frozen['task_agents']=collaboration_policy
    body=db.loads(task['payload']);body['ai_runtime']=frozen
    task={**task,'payload':db.dumps(body)}
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    assert task_agents.collaborative(task)
    seen=[]
    task_agents.dispatch(task,lambda local:task_agents.call(local,'first','冻结协作阶段',lambda:seen.append(task_agents.CURRENT.get()['version'])))
    assert seen==['task.agents.v2'] and shared.items(task,'task')
