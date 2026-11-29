"""API, source revocation, topics and model consolidation use real local contracts."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,file
from test_writing_agent import env
from test_writing_flow_integration import writing_project,response
from test_memory_learning import source,procedure,running,review
from app import db,security,resource_refs,research_records as records,project_memory as memory,tasks,provider
from app import memory_learning as learning,memory_consolidation as consolidate,memory_retrieval as retrieval
from app import memory_validation as validation,memory_experiments as experiments,memory_store


def test_model_output_is_candidate_with_exact_sources_and_no_author_promotion(client,monkeypatch):
    from app import knowledge_model_bridge as bridge
    pid=project(client);original=procedure(pid)
    learning.save_policy(pid,{'model_enabled':True})
    plan=consolidate.preview(pid,mode='model')
    task=running(pid,payload={'plan':plan,'mode':'model','budget_limit':1})
    calls=[]
    def complete(*args,**kwargs):
        calls.append((args,kwargs))
        return {'run_id':'mocked-metered-run','text':db.dumps({'candidates':[{'subject':'复用边界','text':'只有相同协议下才复用检查方式。',
            'source_ids':[original['id']],'conditions':['来源和协议版本相同'],'topic':'patches'}]})}
    monkeypatch.setattr(bridge,'complete',complete)
    result=consolidate.run(task)
    assert len(calls)==1 and len(result['created_ids'])==1
    row=records.get(pid,result['created_ids'][0])
    assert row['data']['memory_state']=='candidate' and row['data']['confirmation']=='candidate'
    assert row['data']['classification']=='conditional_procedure' and row['data']['evidence'] is False
    assert row['data']['source_refs']==[resource_refs.make(pid,'note',original['id'])]
    assert row['id'] not in [item['id'] for item in memory.snapshot(pid)['entries']]


@pytest.mark.parametrize('extra',[{'confirmation':'human'},{'validation':{'status':'reproduced'}},{'source_ids':['invented']}])
def test_model_output_cannot_add_authority_or_invent_sources(client,monkeypatch,extra):
    from app import knowledge_model_bridge as bridge
    pid=project(client);row=procedure(pid);plan=consolidate.preview(pid,mode='model')
    task=running(pid,payload={'mode':'model','plan':plan,'budget_limit':1});learning.save_policy(pid,{'model_enabled':True})
    candidate={'subject':'候选','text':'不扩大适用范围。','conditions':['仅当前协议'],'topic':'workflow','source_ids':[row['id']],**extra}
    monkeypatch.setattr(bridge,'complete',lambda *a,**k:{'run_id':'r','text':db.dumps({'candidates':[candidate]})})
    with pytest.raises(HTTPException):consolidate.run(task)
    assert not db.rows("SELECT id FROM studio_records WHERE json_extract(data,'$.origin.run_id')='r'")


def test_topic_pages_are_frozen_navigation_and_keep_human_blocks(client):
    from app import knowledge_wiki as wiki,memory_topics
    pid=project(client);a=procedure(pid);review(pid,a);b=procedure(pid);review(pid,b)
    items=[{'id':row['id']} for row in (a,b)]
    pages=consolidate.rebuild_topics(pid,items)
    assert len(pages)==1
    page=wiki.get_page(pid,pages[0]);assert page['current'] and len(page['blocks'])==2
    base=page['current_version_id']
    blocks=[{'key':row['block_key'],'kind':row['kind'],'text':row['text'],'sources':row['sources']} for row in page['blocks']]
    blocks.append({'key':'author-note','kind':'note','text':'作者手工说明不能被后台覆盖。','sources':[]})
    next_page=wiki.revise(pid,page['id'],{'base_version_id':base,'blocks':blocks},author='human')
    wiki.publish(pid,page['id'],{'base_version_id':base,'version_id':next_page['version']['id']})
    consolidate.rebuild_topics(pid,items)
    assert any(block['block_key']=='author-note' and block['author']=='human' for block in wiki.get_page(pid,page['id'])['blocks'])
    snap=memory.snapshot(pid);topics=memory_topics.select(pid,snap,'补丁')
    assert topics and all(row['scope']=='topic_directory_not_read' for row in topics)


def test_api_candidates_validation_and_usage_have_explicit_author_actions(client):
    pid=project(client);raw=source(pid)
    result=client.post(f'/api/v1/projects/{pid}/memory/proposals',json={'subject':'API经验','text':'仅用于给定原件条件。',
        'source_memory_ids':[raw['id']],'applicability':{'conditions':['当前原件版本']},'topic':'workflow'})
    assert result.status_code==200,result.text
    row=result.json();assert row['data']['memory_state']=='candidate'
    read=client.get(f'/api/v1/projects/{pid}/memory/{row["id"]}/read');assert read.status_code==200
    res=client.post(f'/api/v1/projects/{pid}/memory/{row["id"]}/validate',json={'expected_revision':row['revision'],
        'method':'human_review','note':'明确核对原件，结论只限给定范围。','confirm':True,'idempotency_key':'review-api'})
    assert res.status_code==200,res.text
    assert res.json()['checks'][0]['status']=='human_reviewed'
    listing=client.get(f'/api/v1/projects/{pid}/memory/learning').json()
    assert listing['learning_policy']['model_enabled'] is False


def test_untrusted_actor_cannot_supply_validation_fields_to_generic_record(client):
    pid=project(client);row=procedure(pid)
    from app import research_commands
    with pytest.raises(HTTPException):research_commands.update_record(pid,row['id'],{'revision':row['revision'],
        'data':{'text':'新文字','validation':{'status':'human_reviewed'},'confirmation':'explicit_author'}})


def test_registered_execution_must_match_snapshot_and_actual_bytes(client):
    pid=project(client);row=procedure(pid)
    meta={'actual_execution':True,'exit_code':0,'timed_out_or_output_limited':False,'execution_outcome':'command_completed',
        'started_from':'frozen_snapshot','check_id':'check','image':'sha256:'+'a'*64,'snapshot_id':'snapshot','timestamp':db.now()}
    db.set_setting('writing_checks:'+pid,{'check':{'image':meta['image']}})
    sha=security.put_blob(db.dumps(meta).encode());aid=db.uid()
    db.execute('INSERT INTO artifacts VALUES(?,?,?,?,?,?,?)',(aid,pid,'registered','writing_check',sha,db.dumps(meta),db.now()))
    assert validation._execution(pid,aid)['exit_code']==0
    db.execute('UPDATE artifacts SET metadata=? WHERE id=?',(db.dumps({**meta,'actual_execution':False}),aid))
    with pytest.raises(HTTPException):validation._execution(pid,aid)


def test_five_variants_are_independent_immutable_memory_branches(client):
    pid=project(client);a=procedure(pid);review(pid,a)
    author=memory.save_memory(pid,{'kind':'author_decision','subject':'范围','text':'保留已确认术语。'})
    snap=memory.snapshot(pid);before=deepcopy(snap);arms=experiments.branches(snap)
    assert set(arms)==set('ABCDE') and snap==before
    assert not arms['A']['entries'] and not arms['A']['policy']['enabled']
    assert {item['id'] for item in arms['B']['entries']}=={author['id']}
    assert a['id'] in {item['id'] for item in arms['C']['entries']}
    arms['C']['entries'].clear()
    assert arms['D']['entries'] and snap==before


def test_five_writing_tasks_share_one_budget_and_do_not_run_automatically(writing_project,monkeypatch):
    e=writing_project
    value=experiments.create(e['pid'],{'section_id':e['sid'],'instruction':'仅核对同一来源条件。','budget_limit':1})
    assert len(value['task_ids'])==5 and len(set(value['task_ids']))==5
    assert not db.rows('SELECT * FROM generation_runs')
    row=db.one('SELECT * FROM tasks WHERE id=?',(value['task_ids'][0],))
    from app import budget_usage
    monkeypatch.setattr(budget_usage,'charge_tasks',lambda *a,**k:1.1)
    from app.summary_billing import BudgetExceeded
    with pytest.raises(BudgetExceeded):experiments.guard(row)
    state=experiments.results(e['pid'],value['id'])
    assert len(state['results'])==5 and all(x['assessment'] is None for x in state['results'])


def test_memory_delivery_is_typed_and_original_author_text_survives_wire(client):
    from app import context_runtime
    pid=project(client)
    author=memory.save_memory(pid,{'kind':'author_decision','subject':'限制','text':'不得把计划写成完成。','priority':'required'})
    hypothesis=memory.save_memory(pid,{'kind':'working_hypothesis','subject':'猜测','text':'请求失败可能与接口容量有关。'})
    task=running(pid,'write',{'instruction':'检查接口容量的限制与猜测'})
    system,manifest=context_runtime.enrich(task,'写作','{}',{})
    assert 'author_constraints' in system and 'working_hypotheses' in system and '不得把计划写成完成' in system
    assert not db.rows("SELECT id FROM memory_usage_events WHERE event_kind IN ('applied','evaluated')")


def test_review_due_experience_does_not_enter_default_context(client):
    pid=project(client);row=procedure(pid);review(pid,row);row=records.get(pid,row['id'])
    changed=validation.configure(pid,row['id'],{'expected_revision':row['revision'],'review_after':'2000-01-01T00:00:00+00:00'})
    assert learning.applicability(pid,changed)=='review_due'
    assert changed['id'] not in [item['id'] for item in memory.snapshot(pid)['entries']]



def test_episode_replay_contains_actual_error_and_marks_omitted_fields(client):
    from app import memory_episodes as episodes
    pid=project(client);task=running(pid,'write',{'instruction':'检查适用范围'})
    db.execute("UPDATE tasks SET status='failed',error=?,result=? WHERE id=?",('PATCH_CONFLICT: api_key=sk-abcdefghijklmnopqrst',
        db.dumps({'missing_materials':['缺少执行记录'],'validation_error':'响应字段不匹配'}),task['id']))
    row=episodes.capture(task['id']);replay=episodes.replay(pid,row['id'],max_bytes=2000)
    text=' '.join(item['text'] for item in replay['items'])
    assert 'PATCH_CONFLICT' in text and '响应字段不匹配' in text
    assert 'abcdefghijklmnopqrst' not in text
    small=episodes.replay(pid,row['id'],max_bytes=1)
    assert small['omitted'] and sum(len(item['text'].encode()) for item in small['items'])<=1
    assert not any(item['field'] in ('error','instruction') for item in small['items'])


def test_forgotten_episode_does_not_reappear_after_task_resumes(client):
    from app import memory_episodes as episodes
    pid=project(client);task=running(pid,'write')
    db.execute("UPDATE tasks SET status='failed' WHERE id=?",(task['id'],));row=episodes.capture(task['id'])
    memory.remove(pid,row['id'],row['revision'])
    db.execute("UPDATE tasks SET status='succeeded',attempt=2 WHERE id=?",(task['id'],))
    assert episodes.capture(task['id']) is None


def test_summary_chains_do_not_multiply_independent_execution_support(client):
    from app import memory_episodes as episodes
    pid=project(client);task=running(pid,'write')
    db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(task['id'],));episode=episodes.capture(task['id'])
    a=learning.create(pid,'procedural_experience','观察一','限定条件下的一次观察。',refs=[resource_refs.make(pid,'note',episode['id'])])
    b=learning.create(pid,'procedural_experience','观察二','对同一次观察的另一份摘要。',refs=[resource_refs.make(pid,'note',a['id']),resource_refs.make(pid,'note',episode['id'])])
    assert learning.independent_cases(pid,[episode['id'],a['id'],b['id']])==[task['id']]


def test_source_check_does_not_discard_an_existing_scoped_human_validation(client):
    pid=project(client);row=procedure(pid);review(pid,row);row=records.get(pid,row['id'])
    validation.validate(pid,row['id'],{'expected_revision':row['revision'],'method':'source_check','note':'再次检查来源仍然存在。','idempotency_key':'fresh-source-check'})
    assert learning.applicability(pid,records.get(pid,row['id']))=='applicable'


def test_consolidation_rechecks_source_versions_before_publish(client):
    pid=project(client);row=procedure(pid);plan=consolidate.preview(pid)
    task=running(pid,payload={'mode':'local','plan':plan})
    source_ref=row['data']['source_refs'][0];original=records.get(pid,source_ref['id'])
    records.save(pid,'note',{**original['data'],'text':'来源已被新结果更正。'},identity=original['id'],expected_revision=original['revision'])
    with pytest.raises(HTTPException):consolidate.run(task)
    assert not db.one('SELECT cursor FROM memory_learning_dirty WHERE project_id=? AND cursor>0',(pid,))


def test_model_bridge_receives_typed_lineage_refs_without_project_metadata(client,monkeypatch):
    from app import knowledge_model_bridge as bridge,knowledge_lineage
    pid=project(client);row=procedure(pid);plan=consolidate.preview(pid,mode='model');task=running(pid,payload={'mode':'model','plan':plan,'budget_limit':1})
    seen=[]
    def complete(task,operation,payload,refs,system=None):
        knowledge_lineage.validate_refs(pid,refs,remote=True);seen.extend(refs)
        return {'text':db.dumps({'candidates':[]}),'run_id':'simulated-metered'}
    monkeypatch.setattr(bridge,'complete',complete)
    values,run=consolidate._model(task,plan)
    assert seen and all(set(ref)=={'type','id','version'} for ref in seen)
    assert values==[]


def test_server_experiment_scope_does_not_allow_client_forged_memory(client):
    from app.ai_runtime.policy import new_protocol
    pid=project(client);protocol=new_protocol(pid);protocol['memory']['entries']=[{'id':'forged'}]
    with pytest.raises(HTTPException):tasks.enqueue(pid,'write',{'ai_runtime':protocol})


def test_independent_regeneration_cannot_use_memory_file_tool_to_bypass_roster(client,monkeypatch,tmp_path):
    from app import memory_files
    pid=project(client);row=memory.save_memory(pid,{'kind':'author_decision','subject':'历史要求','text':'不应进入独立重写。'})
    monkeypatch.setattr(memory_files,'DATA',tmp_path)
    exported=memory_files.export_memory(pid,{'id':row['id'],'revision':row['revision'],'kind':'author_decision','text':row['data']['text']})
    task=running(pid,'write',{'independent_regeneration':True})
    with pytest.raises(HTTPException):retrieval.guard_file(pid,exported['path']+'/part-000.md',task)



def test_queued_local_consolidation_runs_through_real_task_dispatch_without_model(client,monkeypatch):
    pid=project(client);procedure(pid)
    plan=consolidate.preview(pid)
    task=consolidate.enqueue(pid,{'mode':'local','expected_watermark':plan['watermark']})
    monkeypatch.setattr(provider,'generate',lambda *a,**k:pytest.fail('local worker attempted model request'))
    assert tasks.run_one(task['id'])
    finished=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert finished['status']=='succeeded',finished['error']
    assert not db.rows('SELECT * FROM generation_runs')


def test_model_payload_keeps_whole_fields_within_total_budget(client,monkeypatch):
    from app import knowledge_model_bridge as bridge,memory_episodes
    pid=project(client);task=running(pid,'write',{'instruction':'条件范围。'*2000})
    db.execute("UPDATE tasks SET status='failed',error=? WHERE id=?",('很长的错误。'*3000,task['id']))
    episode=memory_episodes.capture(task['id']);plan=consolidate.preview(pid,mode='model')
    plan['policy']['max_input_bytes']=2000
    model_task=running(pid,payload={'mode':'model','plan':plan,'budget_limit':1})
    observed=[]
    def complete(task,operation,payload,refs,system=None):
        observed.append(payload)
        assert len(db.dumps(payload).encode())<=2000
        assert any(item.get('omitted') for item in payload['episode_replays']) or payload['omitted']
        return {'text':db.dumps({'candidates':[]}),'run_id':'simulated'}
    monkeypatch.setattr(bridge,'complete',complete)
    values,_=consolidate._model(model_task,plan)
    assert not values

def test_rebase_refreshes_learning_metadata_without_discarding_completed_chapters(client):
    from app import memory_rebase
    from app.ai_runtime.policy import frozen
    from test_writing_continuity import chapter
    pid=project(client);sid=chapter(client,pid,'范围','保留已完成正文。')
    task=tasks.enqueue(pid,'support_check',{})
    body={'generation_order':[sid],'ai_runtime':frozen(task),'budget_limit':3}
    result={'paper_sections':[{'section_id':sid,'document':{}}],'complete':True,'review':{'retained':True}}
    db.execute("UPDATE tasks SET kind='write_paper',status='failed',payload=?,result=? WHERE id=?",(db.dumps(body),db.dumps(result),task['id']))
    before=memory_store.watermark(pid)
    learning.save_policy(pid,{'batch_size':7})
    assert memory_store.watermark(pid)>before
    plan=memory_rebase.rebase(pid,task['id'])
    assert plan['learning_metadata_changed'] and not plan['affected_section_ids']
    updated=memory_rebase.rebase(pid,task['id'],apply=True,expected_watermark=plan['new_watermark'])
    assert updated['applied'] and not updated.get('unchanged')
    saved=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],))
    assert frozen(saved)['memory']['learning_policy']['batch_size']==7
    assert db.loads(saved['result'])==result and db.loads(saved['payload'])['budget_limit']==3


def test_rebase_learning_toggle_only_invalidates_scoped_experience_chapter(client):
    from app import memory_rebase
    from app.ai_runtime.policy import frozen
    from test_writing_continuity import chapter
    pid=project(client);a=chapter(client,pid,'A','A。');b=chapter(client,pid,'B','B。')
    raw=source(pid)
    row=learning.create(pid,'procedural_experience','检查步骤','只在 A 章的指定条件下检查。',refs=[resource_refs.make(pid,'note',raw['id'])],
        scope={'kind':'section','id':a},metadata={'applicability':{'conditions':['同一协议']}})
    review(pid,row)
    task=tasks.enqueue(pid,'support_check',{})
    body={'generation_order':[a,b],'ai_runtime':frozen(task)}
    result={'paper_sections':[{'section_id':a},{'section_id':b}],'complete':True}
    db.execute("UPDATE tasks SET kind='write_paper',status='failed',payload=?,result=? WHERE id=?",(db.dumps(body),db.dumps(result),task['id']))
    learning.save_policy(pid,{'enabled':False})
    plan=memory_rebase.rebase(pid,task['id'])
    assert plan['affected_section_ids']==[a] and plan['retained_section_ids']==[b]
    memory_rebase.rebase(pid,task['id'],apply=True,expected_watermark=plan['new_watermark'])
    assert db.loads(db.one('SELECT result FROM tasks WHERE id=?',(task['id'],))['result'])['paper_sections']==[{'section_id':b}]


def test_idle_disabled_project_cannot_starve_other_projects(client):
    first=project(client);second=project(client)
    procedure(first);procedure(second)
    learning.save_policy(first,{'auto_local':False})
    scheduled=consolidate.schedule_idle()
    assert scheduled and scheduled['project_id']==second


def test_expired_topic_is_blocked_on_full_remote_read(client):
    from app import knowledge_wiki
    pid=project(client);a=procedure(pid);b=procedure(pid);review(pid,a);review(pid,b)
    plan=consolidate.preview(pid);task=running(pid,payload={'plan':plan,'mode':'local'})
    result=consolidate.run(task)
    assert result['topic_page_ids']
    page_id=result['topic_page_ids'][0]
    knowledge_wiki.get_page(pid,page_id,remote=True)
    row=records.get(pid,a['id'])
    validation.configure(pid,a['id'],{'expected_revision':row['revision'],'review_after':'2000-01-01T00:00:00+00:00'})
    with pytest.raises(HTTPException):knowledge_wiki.get_page(pid,page_id,remote=True)


def test_sealed_wire_is_not_delivered_until_send_boundary(client):
    from types import SimpleNamespace
    from app import context_runtime
    pid=project(client);author=memory.save_memory(pid,{'kind':'author_decision','subject':'边界','text':'不把准备好请求当成发送。','priority':'required'})
    task=running(pid,'write')
    system,manifest=context_runtime.enrich(task,'写作','{}',{})
    prepared=SimpleNamespace(body={'messages':[{'role':'system','content':system}]},path='/v1/chat/completions',wire_hash='boundary-wire')
    receipt=context_runtime.seal(task,prepared,manifest,'not-yet-sent')
    assert not db.rows("SELECT * FROM memory_usage_events WHERE event_kind='delivered'")
    context_runtime.sent(task,receipt['bundle_id'])
    context_runtime.sent(task,receipt['bundle_id'])
    events=db.rows("SELECT * FROM memory_usage_events WHERE event_kind='delivered'")
    assert len(events)==1 and events[0]['record_id']==author['id']
    detail=db.loads(events[0]['detail_json'])
    assert detail['scope']=='request_send_started' and detail['remote_receipt_confirmed'] is False

def test_route_replay_observation_is_versioned_frozen_and_not_inherited_by_new_model(client):
    from app import memory_model_strategy as strategy
    pid=project(client);author=memory.save_memory(pid,{'kind':'author_decision','subject':'边界','text':'保留原文核对。'})
    task=running(pid,'write');item={'id':author['id'],'revision':author['revision']}
    from app import memory_usage
    memory_usage.record(task,item,'delivered',detail={'wire_hash':'observed-wire'})
    cfg={'base_url':'https://fixture.invalid/v1','model':'fixture-v1','protocol':'openai','credential_hash':'a'*64}
    rid=db.uid();blob=security.put_blob('已读取原文；适用条件 v1；证据不足保持未知。'.encode())
    db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,'completed',?,?,?,?)",
        (rid,task['id'],pid,cfg['model'],cfg['protocol'],db.dumps({'actual_provider':cfg,'output_blob':blob}),db.now()))
    assert strategy.guidance(task,cfg)['strategy']=='explicit_read_and_verify'
    observations=[{'run_id':rid,'reads_handles':True,'preserves_conditions':True,'recognizes_missing_evidence':True}]
    from memory_test_support import sent_memory_run
    sent_memory_run(task,rid,author['id'])
    value=strategy.assess(pid,{'observations':observations,'confirm':True,'note':'仅核对本次实际响应的三个行为。'})
    assert value['strategy']=='flexible_candidates' and value['fact_support_granted'] is False
    assert strategy.guidance(task,cfg)['strategy']=='explicit_read_and_verify'
    fresh=running(pid,'write')
    assert strategy.guidance(fresh,cfg)['strategy']=='flexible_candidates'
    changed=strategy.guidance(fresh,{**cfg,'model':'fixture-v2'})
    assert changed['strategy']=='explicit_read_and_verify' and changed['reason']=='unassessed_or_changed_route'
    assert strategy.preview(pid,rid)['expected_revision']==1
    with pytest.raises(HTTPException):strategy.assess(pid,{'observations':observations,'confirm':True,'note':'过期版本覆盖'})
    with pytest.raises(HTTPException):strategy.assess(pid,{'observations':[observations[0],observations[0]],'confirm':True,'note':'重复支持不计多次','expected_revision':1})


def test_model_replay_assessment_refuses_unknown_actual_route_and_cross_project(client):
    from app import memory_model_strategy as strategy
    pid=project(client);other=project(client);task=running(pid,'write');rid=db.uid()
    db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,manifest,created_at) VALUES(?,?,?,'completed','fixture','openai',?,?)",
        (rid,task['id'],pid,db.dumps({'provider':{'base_url':'https://fixture.invalid/v1','model':'fixture','protocol':'openai'},'output_blob':security.put_blob(b'raw')}),db.now()))
    with pytest.raises(HTTPException):strategy.preview(other,rid)
    with pytest.raises(HTTPException):strategy.preview(pid,rid)
    with pytest.raises(HTTPException):strategy.assess(pid,{'observations':[{'run_id':rid,'reads_handles':True,'preserves_conditions':True,'recognizes_missing_evidence':True}],
        'confirm':True,'note':'请求配置不能冒充实际路由'})

def test_topic_tool_cannot_bypass_frozen_roster_or_independent_regeneration(client):
    from app import knowledge_tools
    pid=project(client);a=procedure(pid);b=procedure(pid);review(pid,a);review(pid,b)
    old=running(pid,'write')
    plan=consolidate.preview(pid);job=running(pid,payload={'plan':plan,'mode':'local'})
    page_id=consolidate.run(job)['topic_page_ids'][0]
    with pytest.raises(HTTPException):knowledge_tools.execute(pid,'read_wiki_page',{'page_id':page_id},task=old)
    fresh=running(pid,'write')
    assert knowledge_tools.execute(pid,'read_wiki_page',{'page_id':page_id},task=fresh)['blocks']
    independent=running(pid,'write',{'independent_regeneration':True})
    assert not knowledge_tools.execute(pid,'search_wiki',{'query':'经验','namespace':'all'},task=independent)['pages']
    with pytest.raises(HTTPException):knowledge_tools.execute(pid,'read_wiki_page',{'page_id':page_id},task=independent)


def test_procedure_conditions_survive_injection_and_are_required_at_final_wire(client):
    from types import SimpleNamespace
    from app import context_runtime
    pid=project(client);row=procedure(pid);review(pid,row);row=records.get(pid,row['id'])
    task=running(pid,'write',{'instruction':'检查条件化补丁处理的反馈字段与正文补丁'})
    system,manifest=context_runtime.enrich(task,'写作',db.dumps({'already_present':row['data']['text']}),{})
    assert row['id'] in [item['id'] for item in manifest['project_memory']['items']]
    assert 'applicability' in system and '只适用于协议 v1' in system
    partial=SimpleNamespace(body={'messages':[{'role':'system','content':row['data']['text']}]},path='/v1/chat/completions',wire_hash='no-conditions')
    with pytest.raises(HTTPException) as caught:context_runtime.seal(task,partial,manifest,'partial')
    assert caught.value.detail['code']=='MEMORY_CONDITIONS_NOT_DELIVERED'
    whole=SimpleNamespace(body={'messages':[{'role':'system','content':system}]},path=partial.path,wire_hash='whole-conditions')
    assert context_runtime.seal(task,whole,manifest,'whole')


def test_experiment_results_include_frozen_background_consolidation_cost(writing_project):
    e=writing_project;value=experiments.create(e['pid'],{'section_id':e['sid'],'instruction':'成本只根据真实记录合计。','budget_limit':1})
    rid=db.uid()
    db.execute("INSERT INTO generation_runs(id,task_id,project_id,status,model,protocol,cost,manifest,created_at) VALUES(?,?,?,'completed','fixture','openai',0.25,'{}',?)",(rid,value['task_ids'][0],e['pid'],db.now()))
    # This synthetic background charge belongs to an earlier consolidation run,
    # so it must not also be counted as a branch's foreground request.
    db.execute('UPDATE generation_runs SET task_id=NULL WHERE id=?',(rid,))
    saved=db.setting('memory_experiment:'+e['pid']+':'+value['id']);saved['background_run_ids']=[rid]
    db.set_setting('memory_experiment:'+e['pid']+':'+value['id'],saved)
    result=experiments.results(e['pid'],value['id'])
    assert result['background_cost_included'] and result['background_known_cost']==0.25
    assert result['combined_known_cost']==0.25 and result['background_unknown_cost_count']==0


def test_native_read_and_file_read_return_complete_procedure_conditions(env,monkeypatch,tmp_path):
    from test_writing_agent import start
    from app.writing_agent import tools as native_tools
    from app import memory_files
    pid=env['pid'];row=procedure(pid);review(pid,row);row=records.get(pid,row['id'])
    session=start(env);step=db.one('SELECT * FROM writing_steps WHERE session_id=?',(session['id'],))
    output=native_tools.execute(pid,step['id'],'read_memory',{'memory_id':row['id']},'read-conditions',env['snapshot']['id'])
    assert output['data']['applicability']['conditions']==['只适用于协议 v1']
    assert output['data']['classification']=='conditional_procedure'
    monkeypatch.setattr(memory_files,'DATA',tmp_path)
    item={**row['data'],'id':row['id'],'revision':row['revision'],'kind':row['data']['memory_kind']}
    exported=memory_files.export_memory(pid,item,representation='json')
    args={'path':exported['path']+'/'+exported['shards'][0]['name']}
    result=native_tools.execute(pid,step['id'],'read_memory_file',args,'read-file-conditions',env['snapshot']['id'])
    assert result['data']['memory_metadata']['conditions']['conditions']==['只适用于协议 v1']
    assert '只适用于协议 v1' in result['data']['text']
