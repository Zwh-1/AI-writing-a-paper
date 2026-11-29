"""Completion regressions: real isolated state transitions; synthetic semantic transport."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client,project,section,manual_package,file
from test_paper_plans import setup_plan,raw_plan,with_req,expect
from test_paper_plan_integration import configured
from app import db,documents,tasks,security,provider,paper_plans as plans,paper_plan_runtime as runtime
from app.writing_agent import evidence
from app.writing_agent.common import digest


def reviewed(pid,raw,**kwargs):
    plan=plans.create(pid,raw,**kwargs)
    return plans.record_review(pid,plan['id'],{'coverage_complete':True,'bindings':[
        {'requirement_id':r['id'],'status':'supports' if r['evidence_ids'] else 'insufficient','evidence_ids':r['evidence_ids'],'reason':'隔离夹具核对实际绑定范围'} for r in plan['content']['requirements']], 'findings':[],'summary':'合成语义判断，真实状态写入'})


def two_sections(client,kind='body'):
    pid=project(client);manual_package(client,pid);up=section(client,pid);down=section(client,pid)
    raw=raw_plan(up);raw['nodes'].append({**raw['nodes'][0],'id':'n2','section_id':down,'kind':kind,'task_ids':['t2']})
    raw['tasks'].append({**raw['tasks'][0],'id':'t2','node_id':'n2'})
    raw['edges']=[{'producer':'t1','consumer':'t2','relation':'follows_output','consumed_fields':['required_points']}]
    plan=reviewed(pid,raw);plans.accept(pid,plan['id'],None,'first')
    return pid,up,down,plans.get(pid,plan['id'])


@pytest.mark.parametrize('kind',['body','conclusion','abstract'])
def test_missing_upstream_is_blocked_in_shared_single_section_context(client,kind):
    pid,up,down,plan=two_sections(client,kind)
    state=runtime.readiness(pid,plan)
    assert not next(t for t in state['tasks'] if t['id']=='t2')['ready']
    task=tasks.enqueue(pid,'write',{'section_id':down})
    expect('PLAN_MATERIAL_MISSING',lambda:runtime.attach_context(task,security.require_section(down),{},{}))
    assert not db.rows('SELECT * FROM generation_runs')


def test_ready_task_can_be_written_without_blocked_sibling(client):
    def data(sid):
        raw=with_req(raw_plan(sid));raw['nodes'][0]['task_ids'].append('t2')
        raw['tasks'].append({**raw['tasks'][0],'id':'t2','evidence_requirement_ids':[]})
        return raw
    pid,sid,plan=setup_plan(client,data)
    task=tasks.enqueue(pid,'write',{'section_id':sid,'paper_plan_task_ids':['t2']})
    context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
    assert [t['id'] for t in context['paper_plan']['tasks']]==['t2']
    assert manifest['paper_plan']['partial']
    expect('PLAN_MATERIAL_MISSING',lambda:runtime.attach_context(task,security.require_section(sid),{}, {},task_ids=['t1']))
    expect('PLAN_TASK_SELECTION_INVALID',lambda:runtime.attach_context(task,security.require_section(sid),{}, {},task_ids=['other']))


def decision_plan(client):
    def data(sid):
        raw=raw_plan(sid);raw['preparations']=[{'id':'decision','kind':'decision','title':'确认范围','method':'作者核对范围','output':'作者裁决记录','completion_checks':['范围与研究问题对应'],'block_scope':'core'}]
        return raw
    return setup_plan(client,data,accept=False)


def test_author_decision_completion_unblocks_acceptance_without_claiming_execution(client):
    pid,sid,plan=decision_plan(client)
    expect('PLAN_CORE_UNRESOLVED',lambda:plans.accept(pid,plan['id'],None,'early'))
    url=f'/api/v1/projects/{pid}/paper-plans/{plan["id"]}/preparations/decision/complete'
    response=client.post(url,json={'confirmed':True,'output':'确认仅分析当前静态设计，实际运行结果另行取得。'})
    assert response.status_code==200,response.text
    assert response.json()['receipt']['origin']=='author_decision'
    assert plans.accept(pid,plan['id'],None,'complete')['revision_id']==plan['id']
    assert db.rows('SELECT * FROM generation_runs')==[]
    assert db.rows('SELECT * FROM facts')==[]


def test_author_checkbox_cannot_complete_real_experiment(client):
    def data(sid):
        raw=raw_plan(sid);raw['preparations']=[{'id':'run','kind':'experiment','title':'测试业务','method':'真实环境执行','output':'实际执行记录','completion_checks':['有版本和结果']}];return raw
    pid,sid,plan=setup_plan(client,data)
    response=client.post(f'/api/v1/projects/{pid}/paper-plans/{plan["id"]}/preparations/run/complete',json={'confirmed':True,'output':'我认为通过'})
    assert response.status_code==409
    assert db.one('SELECT * FROM paper_plan_preparation WHERE preparation_id=?',('run',)) is None


def test_unchanged_preparation_receipt_survives_edit_but_changed_condition_does_not(client):
    pid,sid,plan=decision_plan(client)
    from app.paper_plan_preparation_receipts import complete,ready
    complete(pid,plan['id'],'decision',{'confirmed':True,'output':'已确认静态范围'})
    raw=deepcopy(plan['content']);raw['tasks'][0]['question']='解释已经确认的模块分工'
    new=plans.change(pid,plan['id'],raw,plan['content_hash'])
    assert ready(pid,new,new['content']['preparations'][0])
    raw=deepcopy(new['content']);raw['preparations'][0]['completion_checks'].append('另需确认数据对象')
    changed=plans.change(pid,new['id'],raw,new['content_hash'])
    assert not ready(pid,changed,changed['content']['preparations'][0])


def test_parent_replanning_inherits_budget_through_manual_revision(client,monkeypatch):
    pid=project(client);manual_package(client,pid);sid=section(client,pid);configured(pid,monkeypatch)
    original=client.post(f'/api/v1/projects/{pid}/paper-plans',json={'budget_limit':2}).json()
    first_body=db.loads(original['payload'],{});db.execute("UPDATE tasks SET status='succeeded' WHERE id=?",(original['id'],))
    plan=reviewed(pid,raw_plan(sid),task_id=original['id'])
    manual=plans.change(pid,plan['id'],plan['content'],plan['content_hash'])
    response=client.post(f'/api/v1/projects/{pid}/paper-plans',json={'mode':'revision','parent':manual['id'],'instruction':'细化当前方案'})
    assert response.status_code==200,response.text
    body=db.loads(response.json()['payload'],{})
    assert body['planning_budget_scope_id']==first_body['planning_budget_scope_id']
    assert body['budget_limit']==2


def test_shared_clock_and_no_progress_are_not_reset_by_new_task_id(client):
    from app.paper_plan_timing import measure
    from app.paper_plan_governance import record_progress,check_progress
    pid,sid,plan=setup_plan(client)
    db.set_setting('paper_plan_elapsed:scope',65)
    task=tasks.enqueue(pid,'paper_plan',{'planning_budget_scope_id':'scope','plan_timeout_seconds':60})
    with pytest.raises(HTTPException) as error:
        with measure(task):pass
    assert error.value.detail['code']=='PLAN_ACTIVE_TIME_LIMIT'
    for index in range(4):record_progress(task,{**plan,'id':'version-'+str(index)})
    expect('PLAN_NO_PROGRESS',lambda:check_progress('scope'))
    assert db.setting('paper_plan_progress:scope')['stalled']==3


def coverage(pid,sid,plan,doc,monkeypatch,selected=None):
    task=tasks.enqueue(pid,'write',{'section_id':sid,**({'paper_plan_task_ids':selected} if selected else {})})
    context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
    selected=manifest['paper_plan']['task_ids'];nid=doc['content'][0]['attrs']['nodeId']
    from app import writing_flow
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:{'text':db.dumps({'coverage_complete':True,'items':[{'task_id':tid,'status':'covered','node_ids':[nid],'reason':'核对了当前具体正文'} for tid in selected],'summary':'合成语义判断'})})
    report=runtime.review_document(task,security.require_section(sid),doc,context,manifest)
    return task,context,manifest,report


def test_checked_upstream_span_reuses_after_unrelated_edit_but_not_content_change(client,monkeypatch):
    pid,up,down,plan=two_sections(client)
    doc=documents.normalize(documents.text_document('模块责任与限制。\n同一句说明。\n同一句说明。'))
    response=client.put(f'/api/v1/sections/{up}/content',json={'base_revision_id':None,'document':doc});assert response.status_code==200,response.text
    coverage(pid,up,plan,doc,monkeypatch)
    task=tasks.enqueue(pid,'write',{'section_id':down});context={};manifest={};runtime.attach_context(task,security.require_section(down),context,manifest)
    assert manifest['paper_plan']['upstream_inputs'][0]['scope']=='checked_tasks'
    old=documents.current(security.require_section(up));changed=deepcopy(doc);changed['content'][1],changed['content'][2]=changed['content'][2],changed['content'][1]
    changed['content'].append(documents.text_document('无关排版说明。')['content'][0])
    response=client.put(f'/api/v1/sections/{up}/content',json={'base_revision_id':old['id'],'document':changed});assert response.status_code==200,response.text
    runtime.validate_execution_inputs(pid,manifest)
    current=documents.current(security.require_section(up));changed['content'][0]['content'][0]['text']='关键设计已发生变化'
    assert client.put(f'/api/v1/sections/{up}/content',json={'base_revision_id':current['id'],'document':changed}).status_code==200
    expect('PLAN_UPSTREAM_CHANGED',lambda:runtime.validate_execution_inputs(pid,manifest))


def test_partial_checked_candidate_is_not_complete_for_formal_export(client,monkeypatch):
    def data(sid):
        raw=with_req(raw_plan(sid));raw['nodes'][0]['task_ids'].append('t2');raw['tasks'].append({**raw['tasks'][0],'id':'t2','evidence_requirement_ids':[]});return raw
    pid,sid,plan=setup_plan(client,data)
    doc=documents.normalize(documents.text_document('准备充分部分的模块说明。'))
    task,context,manifest,report=coverage(pid,sid,plan,doc,monkeypatch,['t2'])
    row=db.one('SELECT * FROM paper_plan_execution WHERE id=?',(manifest['paper_plan_coverage']['execution_id'],))
    assert row['state']=='partial_checked'
    assert manifest['paper_plan_coverage']['complete'] is False
    runtime.validate_coverage(pid,doc,manifest,strict=False)
    result=runtime.export_status(pid,{'sections':[security.require_section(sid)],'revisions':{sid:{'document':db.dumps(doc)}}})
    assert not result['complete']


def test_plan_estimate_and_change_actions_are_explicit(client):
    pid,sid,plan=setup_plan(client)
    response=client.get(f'/api/v1/projects/{pid}/paper-plans');assert response.status_code==200
    estimate=response.json()['estimate'];assert estimate['steps']['normal']>=5 and estimate['assumptions']
    raw=deepcopy(plan['content']);raw['tasks'][0]['required_points'].append('解释新增约束')
    changed=plans.change(pid,plan['id'],raw,plan['content_hash'])
    assert any(a['kind']=='rewrite' for a in changed['impact']['actions'])

def test_source_rebuild_does_not_send_revoked_parent_text(client,monkeypatch):
    pid=project(client);manual_package(client,pid);sid=section(client,pid);configured(pid,monkeypatch)
    old=file(client,pid,'已撤回原文的专有标记 OMIT_PARENT_SECRET_XYZ')
    new=file(client,pid,'当前许可的模块分工材料。')
    def observe(f):
        src=db.one('SELECT id FROM sources WHERE file_id=?',(f['id'],))
        return evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':src['id']})
    old_e=observe(old);new_e=observe(new)
    tainted=with_req(raw_plan(sid),source_types=['material'],evidence_ids=[old_e['id']]);tainted['nodes'][0]['purpose']='撤回来源派生说明 OMIT_DERIVED_PLAN_SECRET'
    original=reviewed(pid,tainted)
    plans.accept(pid,original['id'],None,'first');db.execute('UPDATE files SET active=0 WHERE id=?',(old['id'],))
    fresh=with_req(raw_plan(sid),source_types=['material'],evidence_ids=[new_e['id']]);structure={k:fresh[k] for k in ('research_question','work_scope','abstract_plan','nodes')}
    structure=deepcopy(structure);structure['nodes'][0]['task_ids']=[]
    calls=[]
    def generate(system,user,images=None):
        assert 'OMIT_PARENT_SECRET_XYZ' not in user
        assert 'OMIT_DERIVED_PLAN_SECRET' not in user
        request=db.loads(user,{});name=request.get('schema',{}).get('title');calls.append(name)
        if name=='Structure':answer=structure
        elif name=='Detail':answer={k:fresh[k] for k in ('tasks','requirements','visuals','preparations','edges')}
        elif name=='Calibration':answer={'edges':[],'explanation':'使用当前许可来源重新建立任务关系'}
        elif name=='SemanticReview':
            answer={'coverage_complete':True,'findings':[],'summary':'核对当前合法来源','bindings':[
                {'requirement_id':r['id'],'status':'supports','evidence_ids':r['evidence_ids'],'reason':'当前原文直接说明分工'} for r in request.get('requirements',[])]}
        else:raise AssertionError(name)
        return {'text':db.dumps(answer),'usage':{},'cost':.001,'remote_id':'synthetic','request_hash':'synthetic'}
    monkeypatch.setattr(provider,'generate',generate)
    response=client.post(f'/api/v1/projects/{pid}/paper-plans',json={'parent':original['id'],'mode':'revision','source_rebuild':True,'budget_limit':2})
    assert response.status_code==200,response.text
    task=response.json();assert tasks.run_one(task['id'])
    live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert live['status']=='succeeded',live['error']
    result=plans.get(pid,db.loads(live['result'],{})['plan_revision'])
    assert old_e['id'] not in result['lineage']['evidence_versions']
    assert new_e['id'] in result['lineage']['evidence_versions']
    assert result['parent_id']==original['id']
    assert plans.accept(pid,result['id'],original['id'],'rebuilt')['revision_id']==result['id']


def test_automatic_planning_refreshes_before_freezing_basis(client,monkeypatch,tmp_path):
    from app.writing_agent import repository
    pid=project(client);manual_package(client,pid);sid=section(client,pid);configured(pid,monkeypatch)
    root=tmp_path/'business';root.mkdir();code=root/'gate.py';code.write_text('def allowed():\n    return False\n',encoding='utf-8')
    binding=repository.bind(pid,{'root':str(root),'egress':'selected_content'});old=repository.capture(pid,binding['id'])
    code.write_text('def allowed():\n    return True\n',encoding='utf-8')
    raw=raw_plan(sid);structure={k:raw[k] for k in ('research_question','work_scope','abstract_plan','nodes')};structure=deepcopy(structure);structure['nodes'][0]['task_ids']=[]
    def generate(system,user,images=None):
        request=db.loads(user,{});name=request.get('schema',{}).get('title')
        if name=='Structure':answer=structure
        elif name=='Detail':answer={k:raw[k] for k in ('tasks','requirements','visuals','preparations','edges')}
        elif name=='Calibration':answer={'edges':[],'explanation':'没有额外依赖'}
        else:answer={'coverage_complete':True,'findings':[],'bindings':[],'summary':'核对已固定输入'}
        return {'text':db.dumps(answer),'usage':{},'cost':.001,'remote_id':'synthetic','request_hash':'synthetic'}
    monkeypatch.setattr(provider,'generate',generate)
    response=client.post(f'/api/v1/projects/{pid}/paper-plans',json={'budget_limit':2});assert response.status_code==200,response.text
    task=response.json();assert tasks.run_one(task['id']);live=db.one('SELECT * FROM tasks WHERE id=?',(task['id'],));assert live['status']=='succeeded',live['error']
    plan=plans.get(pid,db.loads(live['result'],{})['plan_revision'])
    assert plan['basis']['target_snapshot_id']!=old['id']
    plans.accept(pid,plan['id'],None,'first');assert plans.validate_current(pid)['id']==plan['id']


def test_oversize_atomic_cluster_is_blocked_before_any_request():
    context={'paper_plan':{'tasks':[{'id':'long','words_max':8000,'atomic_group':'one'}]}}
    expect('PLAN_CLUSTER_TOO_LARGE',lambda:runtime.task_groups(context))

def test_partial_plan_rebase_preserves_healthy_text_and_completes_remaining_task(client,monkeypatch):
    def data(sid):
        raw=with_req(raw_plan(sid));raw['nodes'][0]['task_ids'].append('t2');raw['tasks'].append({**raw['tasks'][0],'id':'t2','evidence_requirement_ids':[]});return raw
    pid,sid,plan=setup_plan(client,data)
    healthy=documents.normalize(documents.text_document('健康任务的原有说明与限制。'))
    _,_,old_manifest,_=coverage(pid,sid,plan,healthy,monkeypatch,['t2'])
    original_id=old_manifest['paper_plan_coverage']['execution_id']
    f=file(client,pid,'新增原始材料说明系统设计的职责与条件。');src=db.one('SELECT id FROM sources WHERE file_id=?',(f['id'],))
    observation=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':src['id']})
    raw=deepcopy(plan['content']);raw['requirements'][0].update(source_types=['material'],evidence_ids=[observation['id']])
    new=reviewed(pid,raw,parent=plan['id']);accepted=plans.accept(pid,new['id'],plan['id'],'next')
    receipt=db.one("SELECT * FROM paper_plan_execution WHERE plan_revision=? AND state='partial_checked'",(new['id'],))
    assert receipt,accepted
    task=tasks.enqueue(pid,'write',{'section_id':sid,'paper_plan_seed_execution':receipt['id'],'paper_plan_continue':True})
    context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
    assert manifest['paper_plan']['task_ids']==['t1']
    addition=documents.normalize(documents.text_document('新增材料支持的模块责任分析。'));nid=addition['content'][0]['attrs']['nodeId']
    merged=runtime.arrange_document(task,security.require_section(sid),addition,{'paragraphs':[{'text':'新增材料支持的模块责任分析。','plan_task_ids':['t1']}]},[nid],manifest,context)
    old_nid=healthy['content'][0]['attrs']['nodeId']
    assert any(n.get('attrs',{}).get('nodeId')==old_nid for n in merged['content'])
    assert documents.plain(merged).count('健康任务的原有说明与限制。')==1
    from app import writing_flow
    def review(*args,**kwargs):
        return {'text':db.dumps({'coverage_complete':True,'items':[{'task_id':tid,'status':'covered','node_ids':[nid if tid=='t1' else old_nid],'reason':'实际正文保留对应解释与限制'} for tid in ('t1','t2')],'findings':[],'summary':'合成核验合并后的真实文稿'})}
    monkeypatch.setattr(writing_flow,'_cached_call',review)
    runtime.review_document(task,security.require_section(sid),merged,context,manifest)
    final=db.one('SELECT state FROM paper_plan_execution WHERE id=?',(manifest['paper_plan_coverage']['execution_id'],))
    assert final['state']=='checked' and manifest['paper_plan_coverage']['complete'] is True
    assert db.one('SELECT plan_revision FROM paper_plan_execution WHERE id=?',(original_id,))['plan_revision']==plan['id']


def test_scoped_upstream_duplicate_sentences_follow_nodes_not_first_text_match(client,monkeypatch):
    pid,up,down,plan=two_sections(client)
    doc=documents.normalize(documents.text_document('相同的机制说明。\n相同的机制说明。'))
    assert client.put(f'/api/v1/sections/{up}/content',json={'base_revision_id':None,'document':doc}).status_code==200
    # Check the second occurrence specifically, not the first matching string.
    from app import writing_flow
    task=tasks.enqueue(pid,'write',{'section_id':up});context={};manifest={};runtime.attach_context(task,security.require_section(up),context,manifest)
    second=doc['content'][1]['attrs']['nodeId']
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:{'text':db.dumps({'coverage_complete':True,'items':[{'task_id':'t1','status':'covered','node_ids':[second],'reason':'只核对第二处实际节点'}],'findings':[],'summary':'第二处节点'})})
    runtime.review_document(task,security.require_section(up),doc,context,manifest)
    consumer=tasks.enqueue(pid,'write',{'section_id':down});consumer_manifest={};runtime.attach_context(consumer,security.require_section(down),{},consumer_manifest)
    assert consumer_manifest['paper_plan']['upstream_inputs'][0]['node_ids']==[second]
    revision=documents.current(security.require_section(up));changed=deepcopy(doc);changed['content'][0]['content'][0]['text']='修改未消费的第一处内容。';changed['content'].reverse()
    assert client.put(f'/api/v1/sections/{up}/content',json={'base_revision_id':revision['id'],'document':changed}).status_code==200
    runtime.validate_execution_inputs(pid,consumer_manifest)


@pytest.mark.parametrize('completed_order',[('a','b'),('b','a')])
def test_dispatch_reads_are_independent_of_unrelated_completion_order(client,monkeypatch,completed_order):
    from app.paper_generation_policy import draft_context
    from app import paper_writing as paper
    pid,sid,plan=setup_plan(client)
    task=tasks.enqueue(pid,'paper_plan',{'snapshot_hash':'fixed','paper_plan_revision':plan['id'],'paper_plan_compiler':'paper.plan.compiler.v1','instruction':'固定输入'})
    item=lambda identity:{'section_id':identity,'document':documents.text_document(identity),'text':identity,'manifest':{},'delivery_review':{'status':'reviewed'}}
    output={'paper_sections':[]};items={identity:item(identity) for identity in completed_order}
    monkeypatch.setattr(paper,'checkpoint',lambda *a:None)
    monkeypatch.setattr(paper,'validate_item',lambda *a:None)
    assert draft_context(task,output,sid,items,set())=={}
    assert draft_context(task,output,sid,items,set())=={}


def test_partial_global_plan_conflict_cannot_replace_active_head(client):
    pid,sid,plan=setup_plan(client)
    raw=deepcopy(plan['content']);raw['terminology']['凭证']='certificate';candidate=plans.change(pid,plan['id'],raw,plan['content_hash'])
    plans.record_review(pid,candidate['id'],{'coverage_complete':True,'bindings':[],'findings':[{'severity':'blocker','message':'保留章节与新章节对同一对象的范围定义冲突','task_ids':['t1']}],'summary':'全局冲突不能仅采用局部章节'})
    expect('PLAN_CORE_UNRESOLVED',lambda:plans.accept(pid,candidate['id'],plan['id'],'conflict'))
    assert plans.head(pid)['revision_id']==plan['id']

@pytest.mark.parametrize('unresolved',[[],['最终通过率尚未取得实际记录']])
def test_machine_abstract_placeholders_block_completion_without_keyword_false_positive(client,monkeypatch,unresolved):
    pid,sid,plan=setup_plan(client)
    task=tasks.enqueue(pid,'write',{'section_id':sid});context={};manifest={};runtime.attach_context(task,security.require_section(sid),context,manifest)
    doc=documents.normalize(documents.text_document('本文解释模块职责，未来工作仍有待研究。'));nid=doc['content'][0]['attrs']['nodeId']
    doc=runtime.arrange_document(task,security.require_section(sid),doc,{'paragraphs':[{'plan_task_ids':['t1']}],'unresolved_claims':unresolved},[nid],manifest,context)
    from app import writing_flow
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:{'text':db.dumps({'coverage_complete':True,'items':[{'task_id':'t1','status':'covered','node_ids':[nid],'reason':'正文确有模块职责解释'}],'findings':[],'summary':'核对正文'})})
    runtime.review_document(task,security.require_section(sid),doc,context,manifest)
    assert manifest['paper_plan_coverage']['complete']==(not unresolved)
    if unresolved:assert manifest['writing_quality_blockers']

def test_visual_receipt_is_explicit_and_invalidates_when_table_changes(client):
    def data(sid):
        raw=raw_plan(sid);raw['tasks'][0]['visual_ids']=['table'];raw['visuals']=[{'id':'table','anchor_task_id':'t1','title':'职责表','kind':'table','purpose':'对照模块责任','content':['模块','责任'],'completion_checks':['作者已渲染核对文字与正文关系'],'required':True}];return raw
    pid,sid,plan=setup_plan(client,data)
    doc=documents.normalize({'type':'doc','content':[{'type':'table','attrs':{'caption':'职责表'},'content':[{'type':'tableRow','content':[{'type':'tableCell','content':documents.text_document('请求模块')['content']}]}]}]})
    response=client.put(f'/api/v1/sections/{sid}/content',json={'base_revision_id':None,'document':doc});assert response.status_code==200,response.text
    nid=doc['content'][0]['attrs']['nodeId'];url=f'/api/v1/projects/{pid}/paper-plans/{plan["id"]}/visuals/table/check'
    assert client.post(url,json={'node_id':nid,'reviewed':False}).status_code==422
    response=client.post(url,json={'node_id':nid,'reviewed':True});assert response.status_code==200,response.text
    assert response.json()['review_origin']=='author_visual_review'
    from app.paper_plan_visuals import status
    assert status(pid,plan,plan['content']['visuals'][0],{'revisions':{sid:{'document':db.dumps(doc)}}}) is None
    changed=deepcopy(doc);changed['content'][0]['content'][0]['content'][0]['content'][0]['content'][0]['text']='错误模块'
    assert status(pid,plan,plan['content']['visuals'][0],{'revisions':{sid:{'document':db.dumps(changed)}}})['code']=='PLAN_VISUAL_CHANGED'

from test_paper_writing import manuscript


def test_legacy_full_paper_continues_partial_seed_without_dropping_healthy_task(manuscript,monkeypatch):
    from test_paper_writing import launch
    env=manuscript;pid=env['pid'];configured(pid,monkeypatch)
    raw=raw_plan(env['sections'][0]['id']);raw['nodes']=[];raw['tasks']=[]
    body_sid=next(s['id'] for s in env['sections'] if s['kind']=='introduction')
    for index,sec in enumerate(env['sections']):
        node_id='node'+str(index);tid='task'+str(index)
        raw['nodes'].append({'id':node_id,'section_id':sec['id'],'title':sec['title'],'kind':sec['kind'],'purpose':'说明研究范围与限定','task_ids':[tid]})
        raw['tasks'].append({'id':tid,'node_id':node_id,'question':'具体说明本节研究范围及限定','required_points':['解释实际范围与限制'],'acceptance':['范围解释完整'],'words_min':50,'words_max':150})
    owner=next(n for n in raw['nodes'] if n['section_id']==body_sid);owner['task_ids'].append('waiting')
    raw['tasks'].append({'id':'waiting','node_id':owner['id'],'question':'解释新增原文支持的机制条件','required_points':['说明原文中的机制和条件'],'evidence_requirement_ids':['later'],'acceptance':['有原文支持具体解释'],'words_min':50,'words_max':150})
    raw['requirements']=[{'id':'later','question':'补齐机制条件的原始材料','source_types':['material'],'required':True,'evidence_ids':[]}]
    plan=reviewed(pid,raw);plans.accept(pid,plan['id'],None,'first')
    original=env['generate']
    def generate(system,user,images=None):
        request=db.loads(user,{})
        if request.get('schema',{}).get('title')=='CoverageReview':
            ids=[n['attrs']['nodeId'] for n in documents.nodes(request['document']) if n['type']=='paragraph']
            return {'text':db.dumps({'coverage_complete':True,'findings':[],'items':[{'task_id':t['id'],'status':'covered','node_ids':ids,'reason':'合成核对实际文稿范围'} for t in request['tasks']],'summary':'合成覆盖检查'}),'cost':.001,'usage':{},'remote_id':'coverage','request_hash':'coverage'}
        return original(system,user,images)
    monkeypatch.setattr(provider,'generate',generate)
    first=launch(env);assert first.status_code==200,first.text;assert tasks.run_one(first.json()['id'])
    stopped=db.one('SELECT * FROM tasks WHERE id=?',(first.json()['id'],));assert stopped['status']=='failed',stopped['error']
    output=db.loads(stopped['result'],{});partial=next(s for s in output['paper_sections'] if s['section_id']==body_sid)
    assert partial['manifest']['paper_plan_coverage']['complete'] is False
    assert not output['complete']
    old_nodes={n['attrs']['nodeId'] for n in partial['document']['content'] if n['type']=='paragraph'}
    f=file(env['client'],pid,'新增原文明确说明机制适用条件。');source=db.one('SELECT id FROM sources WHERE file_id=?',(f['id'],))
    observed=evidence.create(pid,{'kind':'material_observation','origin_type':'source','origin_id':source['id']})
    changed=deepcopy(plan['content']);changed['requirements'][0]['evidence_ids']=[observed['id']]
    new=reviewed(pid,changed,parent=plan['id']);plans.accept(pid,new['id'],plan['id'],'new')
    second=launch(env);assert second.status_code==200,second.text;assert tasks.run_one(second.json()['id'])
    finished=db.one('SELECT * FROM tasks WHERE id=?',(second.json()['id'],));assert finished['status']=='succeeded',finished['error']
    final=db.loads(finished['result'],{});body=next(s for s in final['paper_sections'] if s['section_id']==body_sid)
    assert old_nodes<={n.get('attrs',{}).get('nodeId') for n in body['document']['content']}
    assert body['manifest']['paper_plan_coverage']['complete'] is True
    assert len({s['section_id'] for s in final['paper_sections']})==len(final['paper_sections'])

def test_two_real_concurrent_accepts_only_commit_one_plan_snapshot(client):
    from concurrent.futures import ThreadPoolExecutor
    from threading import Barrier
    pid,sid,plan=setup_plan(client)
    variants=[]
    for word in ('甲','乙'):
        raw=deepcopy(plan['content']);raw['nodes'][0]['purpose']='明确采用'+word+'方案的章节职责'
        variants.append(reviewed(pid,raw,parent=plan['id']))
    barrier=Barrier(2)
    def accept(candidate):
        barrier.wait(timeout=10)
        try:return ('accepted',plans.accept(pid,candidate['id'],plan['id'],candidate['id']))
        except HTTPException as error:return ('conflict',error.detail)
    with ThreadPoolExecutor(max_workers=2) as pool:results=list(pool.map(accept,variants))
    assert sorted(status for status,_ in results)==['accepted','conflict']
    assert next(value for status,value in results if status=='conflict')['code']=='PLAN_VERSION_CONFLICT'
    active=plans.validate_current(pid)
    assert security.require_section(sid)['goal']==active['content']['nodes'][0]['purpose']
    assert plans.head(pid)['generation']==2
