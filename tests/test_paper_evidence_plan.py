"""Cross-chapter observations remain bound to actual originals and permissions."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client, project
from app import db, tasks, paper_evidence_plan as plan
from app.writing_agent import evidence


def setup(client):
    pid=project(client)
    task=tasks.enqueue(pid,'write_paper',{'delivery_mode':'one_day','budget_limit':10,
        'instruction':'限定真实源码范围','snapshot':{'rule_package_id':'rules'}})
    context={'project':{'title':'相同项目'},'thesis_core':{'question':'具体机制'}}
    grounding={'snapshot_id':'snapshot','questions':[{'id':'mechanism','question':'机制如何实现？'}]}
    originals=[{'id':'e','payload':{'text':'源码只说明静态分支。','version':1}}]
    # This fixture answers its static mechanism question completely. Lack of
    # runtime acceptance is a limitation, not an unanswered source question.
    understanding={'observations':[{'question_id':'mechanism','status':'observed',
        'summary':'仅静态实现','evidence_ids':['e'],'limitations':['未验证运行效果']}],
        'workflows':[{'name':'流程','steps':[{'description':'静态分支','evidence_ids':['e']}]}],
        'run_ids':['old-run'],'identity_gaps':['尚缺运行记录']}
    return task,context,grounding,originals,understanding


def test_same_question_and_original_reused_across_sections_with_revalidation(client,monkeypatch):
    task,context,grounding,originals,understanding=setup(client)
    observed=[]
    monkeypatch.setattr(evidence,'get',lambda pid,eid,remote:observed.append((pid,eid,remote)))
    plan.save(task,context,grounding,originals,understanding)
    other={**context,'section':{'id':'another-chapter','kind':'implementation'}}
    restored=plan.restore(task,other,grounding,originals)
    assert restored['understanding']['observations']==understanding['observations']
    assert restored['understanding']['identity_gaps']==understanding['identity_gaps']
    assert restored['understanding']['shared_mechanism_cache_hit'] is True
    assert observed==[(task['project_id'],'e',True)]


@pytest.mark.parametrize('change',['text','version','snapshot','question','scope'])
def test_changed_evidence_or_research_scope_is_not_reused(client,monkeypatch,change):
    task,context,grounding,originals,understanding=setup(client)
    monkeypatch.setattr(evidence,'get',lambda *args,**kwargs:None)
    plan.save(task,context,grounding,originals,understanding)
    if change=='text':originals[0]['payload']['text']='来源修改'
    elif change=='version':originals[0]['payload']['version']=2
    elif change=='snapshot':grounding['snapshot_id']='new'
    elif change=='question':grounding['questions'][0]['question']='其他问题'
    else:context['thesis_core']['question']='新的研究定位'
    assert plan.restore(task,context,grounding,originals) is None


def test_revoked_permission_raises_instead_of_treating_cache_as_evidence(client,monkeypatch):
    task,context,grounding,originals,understanding=setup(client)
    plan.save(task,context,grounding,originals,understanding)
    def revoked(*args,**kwargs):raise HTTPException(403,'来源撤权')
    monkeypatch.setattr(evidence,'get',revoked)
    with pytest.raises(HTTPException):plan.restore(task,context,grounding,originals)


def test_changed_workflow_invalidates_only_flow_and_retains_direct_observation(client,monkeypatch):
    task,context,grounding,originals,understanding=setup(client)
    originals.append({'id':'flow-evidence','payload':{'text':'原流程前提'}})
    understanding['workflows'][0]['steps'][0]['evidence_ids']=['flow-evidence']
    plan.save(task,context,grounding,originals,understanding)
    originals[1]['payload']['text']='新的流程前提'
    monkeypatch.setattr(evidence,'get',lambda *args,**kwargs:None)
    restored=plan.restore(task,context,grounding,originals)
    assert restored['understanding']['observations']==understanding['observations']
    assert restored['understanding']['workflows']==[]


def test_partial_hit_returns_only_missing_questions_and_reuses_fact_across_wording_instruction(client,monkeypatch):
    task,context,grounding,originals,understanding=setup(client)
    monkeypatch.setattr(evidence,'get',lambda *args,**kwargs:None)
    plan.save(task,context,grounding,originals,understanding)
    grounding['questions'].append({'id':'new-question','question':'尚未读到的其他机制？'})
    body=db.loads(task['payload']);body['revision_instruction']='只改行文风格'
    task['payload']=db.dumps(body)
    restored=plan.restore(task,context,grounding,originals)
    assert restored['packet']['status']=='partial'
    assert restored['missing_question_ids']==['new-question']
    assert [row['question_id'] for row in restored['understanding']['observations']]==['mechanism']


def test_historical_cache_keeps_full_dependency_invalidation(client,monkeypatch):
    task,context,grounding,originals,understanding=setup(client)
    body=db.loads(task['payload']);body['delivery_policy'].pop('acceleration_version')
    task['payload']=db.dumps(body)
    originals.append({'id':'flow-evidence','payload':{'text':'原流程前提'}})
    understanding['workflows'][0]['steps'][0]['evidence_ids']=['flow-evidence']
    plan.save(task,context,grounding,originals,understanding)
    originals[1]['payload']['text']='新的流程前提'
    monkeypatch.setattr(evidence,'get',lambda *args,**kwargs:None)
    assert plan.restore(task,context,grounding,originals) is None


def test_understanding_requests_only_missing_questions_then_merges_actual_observations(client,monkeypatch):
    from app import project_understanding as reading,writing_flow,paper_writing
    task,context,grounding,originals,understanding=setup(client)
    monkeypatch.setattr(evidence,'get',lambda *args,**kwargs:None)
    plan.save(task,context,grounding,originals,understanding)
    grounding.update(coverage={},readings=[{'evidence_id':'e','path':'actual.py'}])
    grounding['questions'].append({'id':'missing','question':'其他实际机制？'})
    context.update(project_grounding=grounding,project_evidence=originals)
    calls=[]
    def model(task,system,request,manifest,**kwargs):
        calls.append(request)
        return {'text':db.dumps({'observations':[{'question_id':'missing','status':'partial',
            'summary':'只读到静态分支','evidence_ids':['e'],'limitations':['未实测']}],
            'workflows':[],'identity_gaps':[]})}
    monkeypatch.setattr(writing_flow,'_cached_call',model)
    monkeypatch.setattr(writing_flow,'_stage_fits',lambda *args:True)
    monkeypatch.setattr(paper_writing,'assert_preparation_deadline',lambda *args:None)
    packets=[]
    monkeypatch.setattr(reading,'_save_persistent_cache',lambda pid,packet:packets.append(packet))
    reading.prepare(task,{'id':'section'},context,{},'writer')
    assert [[q['id'] for q in request['question_map']] for request in calls]==[['missing']]
    assert {row['question_id'] for row in context['project_understanding']['observations']}=={'mechanism','missing'}
    assert packets[0]['status']=='complete'


def test_code_preparation_is_checkpointed_once_and_permissions_rechecked(client,monkeypatch):
    from app import writing_live,paper_writing
    task,context,grounding,originals,understanding=setup(client)
    body=db.loads(task['payload'])
    section={'id':'section','title':'机制','kind':'implementation','goal':'依据代码解释'}
    body.update(snapshot_hash='frozen',snapshot={'sections':[section]})
    task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    collected=[];validated=[]
    def prepare(*args):
        collected.append(args)
        return {'project_evidence':deepcopy(originals)},{'evidence_versions':{'e':'v'}},deepcopy(originals)
    monkeypatch.setattr(writing_live,'prepare',prepare)
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',lambda *args:validated.append('sources'))
    monkeypatch.setattr(tasks,'_validate_model_presend',lambda *args:validated.append('presend'))
    output={'paper_sections':[]}
    plan.prepare_paper(task,output);plan.prepare_paper(task,output)
    assert len(collected)==1
    restored=plan.prepared(task,section,plan.query(task,section,body['instruction']))
    assert restored[2]==originals and validated==['sources','presend','sources','presend']
    assert output['delivery_evidence_plan']['model_requests']==0
    def revoked(*args):raise HTTPException(403,'permission revoked')
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',revoked)
    with pytest.raises(HTTPException):plan.prepared(task,section,plan.query(task,section,body['instruction']))


def test_reused_code_packet_refreshes_only_new_input_envelope_after_validation(client,monkeypatch):
    from app import writing_live,resource_refs
    from app.writing_agent.common import blob
    task,context,grounding,originals,understanding=setup(client)
    section={'id':'section','title':'机制','kind':'implementation','goal':'依据代码解释'}
    body=db.loads(task['payload']);body.update(snapshot_hash='frozen')
    task['payload']=db.dumps(body)
    question=plan.query(task,section,body['instruction']);key=plan._plan_key(task,section,question)
    old={'files':[], 'knowledge_heads':[{'file_id':'new-literature','parse_id':'old'}]}
    manifest={'live_input_versions':old,'evidence_versions':{'e':'v'}}
    packet={'key':key,'section_id':section['id'],'project_id':task['project_id'],
            'task_id':task['id'],'context':context,'manifest':manifest,'originals':[]}
    sha=blob(packet)
    output={'paper_sections':[],'delivery_evidence_plan':{'sections':{section['id']:{'key':key,'blob':sha}}}}
    db.execute('UPDATE tasks SET payload=?,result=? WHERE id=?',(task['payload'],db.dumps(output),task['id']))
    observed={'files':[],'knowledge_heads':[{'file_id':'new-literature','parse_id':'new'}]}
    checks=[]
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',lambda pid,m:checks.append(('sources',deepcopy(m))))
    monkeypatch.setattr(tasks,'_validate_model_presend',lambda t,m:checks.append(('presend',deepcopy(m))))
    monkeypatch.setattr(writing_live,'versions',lambda *args:deepcopy(observed))
    monkeypatch.setattr(writing_live,'validate',lambda pid,m,*args:checks.append(('live',deepcopy(m))))
    value=plan.prepared(task,section,question)
    assert [name for name,m in checks]==['sources','presend','live']
    assert all(m['live_input_versions']==old for name,m in checks)
    assert value[1]['live_input_versions']==observed
    from app.writing_agent.common import unblob
    assert unblob(sha)['manifest']==manifest
    def denied(*args):raise HTTPException(403,'cached source permission revoked')
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',denied)
    with pytest.raises(HTTPException):plan.prepared(task,section,question)


def test_cached_original_file_head_remains_pinned_before_refresh(client,monkeypatch):
    from app import writing_live,resource_refs
    from app.writing_agent.common import blob
    task,context,grounding,originals,understanding=setup(client)
    section={'id':'section','title':'机制','kind':'implementation','goal':'依据代码解释'}
    body=db.loads(task['payload']);body.update(snapshot_hash='frozen');task['payload']=db.dumps(body)
    question=plan.query(task,section,body['instruction']);key=plan._plan_key(task,section,question)
    packet={'key':key,'section_id':section['id'],'project_id':task['project_id'],'task_id':task['id'],
            'context':context,'manifest':{'live_input_versions':{},'file_ids':['previous']},'originals':[]}
    sha=blob(packet)
    db.execute('UPDATE tasks SET payload=?,result=? WHERE id=?',(task['payload'],db.dumps({'delivery_evidence_plan':{'sections':{section['id']:{'key':key,'blob':sha}}}}),task['id']))
    monkeypatch.setattr(resource_refs,'source_files',lambda *args:{'cached-original'})
    monkeypatch.setattr(tasks,'_validate_model_source_inputs',lambda *args:None)
    def reject(t,m):
        assert m['file_ids']==['cached-original','previous']
        raise HTTPException(409,'original head changed')
    monkeypatch.setattr(tasks,'_validate_model_presend',reject)
    monkeypatch.setattr(writing_live,'versions',lambda *args:pytest.fail('must not refresh changed original'))
    with pytest.raises(HTTPException):plan.prepared(task,section,question)


def test_expired_local_code_packet_is_reread_and_old_blob_is_retained(client,monkeypatch):
    from app import writing_live
    task,context,grounding,originals,understanding=setup(client)
    section={'id':'section','title':'机制','kind':'implementation','goal':'依据代码解释'}
    body=db.loads(task['payload']);body.update(snapshot_hash='frozen',snapshot={'sections':[section]});task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    key=plan._plan_key(task,section,plan.query(task,section,body['instruction']))
    output={'paper_sections':[],'delivery_evidence_plan':{'sections':{'section':{'key':key,'blob':'old-immutable-packet','evidence_count':1}}}}
    def outdated(*args):raise HTTPException(409,{'code':'WRITING_INPUT_CHANGED','message':'old parser snapshot'})
    monkeypatch.setattr(plan,'prepared',outdated)
    reads=[]
    def read(*args):reads.append(1);return context,{'evidence_versions':{}},originals
    monkeypatch.setattr(writing_live,'prepare',read)
    plan.prepare_paper(task,output)
    saved=output['delivery_evidence_plan']
    assert reads==[1]
    assert saved['sections']['section']['blob']!='old-immutable-packet'
    assert saved['superseded_sections'][0]['blob']=='old-immutable-packet'
    assert saved['superseded_sections'][0]['reason']=='WRITING_INPUT_CHANGED'
    assert not db.rows('SELECT * FROM generation_runs')


def test_revoked_local_packet_is_never_silently_rebuilt(client,monkeypatch):
    from app import writing_live
    task,context,grounding,originals,understanding=setup(client)
    section={'id':'section','title':'机制','kind':'implementation','goal':'依据代码解释'}
    body=db.loads(task['payload']);body.update(snapshot_hash='frozen',snapshot={'sections':[section]});task['payload']=db.dumps(body)
    db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
    key=plan._plan_key(task,section,plan.query(task,section,body['instruction']))
    output={'paper_sections':[],'delivery_evidence_plan':{'sections':{'section':{'key':key,'blob':'original'}}}}
    def denied(*args):raise HTTPException(403,{'code':'SOURCE_ACCESS_REVOKED','message':'original not authorized'})
    monkeypatch.setattr(plan,'prepared',denied)
    monkeypatch.setattr(writing_live,'prepare',lambda *args:pytest.fail('revoked original must not be replaced'))
    with pytest.raises(HTTPException) as error:plan.prepare_paper(task,output)
    assert error.value.status_code==403
    assert output['delivery_evidence_plan']['sections']['section']['blob']=='original'
