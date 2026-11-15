"""Count production work and preserve fresh permission/version boundaries."""
from copy import deepcopy

import pytest
from fastapi import HTTPException

from test_workbench import client,project  # noqa: F401
from test_writing_continuity import chapter
from test_writing_flow_integration import writing_project,response  # noqa: F401
from test_writing_flow_safety import _running,_basis
from test_writing_validation_cache import manifest_fixture
from test_five_format_attempts import _semantic_setup
from app import db,security,documents,provider,paper_writing,writing_live,writing_flow,chapter_reading
from app import knowledge_units as units,writing_evidence_quality,writing_retrieval


def test_static_snapshot_check_does_not_build_discarded_material_inventories(client,monkeypatch):
    pid=project(client);chapter(client,pid,'背景','完整正文。')
    snapshot=paper_writing.frozen_state(pid)
    task={'project_id':pid,'payload':db.dumps({'snapshot':snapshot})}
    monkeypatch.setattr(writing_live,'versions',lambda *a,**k:pytest.fail('discarded inventory rebuilt'))
    original=db.rows
    def rows(sql,args=()):
        assert 'FROM facts ' not in sql and 'FROM bibliography ' not in sql
        return original(sql,args)
    monkeypatch.setattr(db,'rows',rows)
    paper_writing.validate_snapshot(task)
    db.execute('UPDATE projects SET title=? WHERE id=?',('修改后的论文',pid))
    with pytest.raises(HTTPException):paper_writing.validate_snapshot(task)


@pytest.mark.parametrize('operation',['sync','quality'])
def test_shared_original_is_hashed_once_per_local_pass_and_fresh_next_time(client,monkeypatch,operation):
    pid,original,manifest=manifest_fixture(client)
    readings=[units.read(pid,uid,before=0,after=0,remote=True) for uid in manifest['knowledge_unit_versions']]
    context={'knowledge_units':readings,'sources':[],'project_evidence':[],'facts':[],'document_readings':[]}
    paragraphs=[{'text':reading['text'],'knowledge_unit_ids':[reading['unit_id']]} for reading in readings]
    hashes=[];original_rows=db.rows
    def counted(sql,args=()):
        if sql.startswith('SELECT id,text,method,locator FROM sources WHERE file_id=?'):hashes.append(args[0])
        return original_rows(sql,args)
    monkeypatch.setattr(db,'rows',counted)
    def run():
        if operation=='sync':return writing_flow.sync_manifest(pid,context,{})
        return writing_evidence_quality.check_candidate(pid,paragraphs,context,{})
    run();assert hashes==[original['id']]
    run();assert hashes==[original['id']]*2
    assert units._INPUT_CACHE.get() is None
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(original['id'],))
    if operation=='sync':
        with pytest.raises(HTTPException):run()
    else:assert any(row['kind']=='claim_mapping_invalid' for row in run()['findings'])


def test_chapter_reader_deduplicates_overlapping_requests_without_expanding_read_scope(client,monkeypatch):
    from app.writing_continuity import collect
    pid=project(client);a=chapter(client,pid,'背景','第一段。\n第二段。\n第三段。');b=chapter(client,pid,'讨论','本章正文。')
    context,manifest,_=collect(pid,b,mode='hierarchical_v1')
    rev=documents.current(security.require_section(a));nodes=[row['attrs']['nodeId'] for row in db.loads(rev['document'])['content']]
    request={'section_id':a,'revision_id':rev['id'],'node_ids':nodes[:1],'reason':'核对第一段'}
    assert len(chapter_reading.expand(pid,context,manifest,[request,request]))==1
    assert chapter_reading.expand(pid,context,manifest,[request])==[]
    rows=chapter_reading.expand(pid,context,manifest,[{**request,'node_ids':nodes[:2]}])
    assert len(rows)==1 and [row['node_id'] for row in rows[0]['paragraphs']]==nodes[1:2]
    assert '第三段' not in db.dumps(context['chapter_readings'])
    assert len(manifest['chapter_readings'])==2
    plan=chapter_reading._planning_context(context,security.require_section(b),context['section_catalogue'])
    assert [node for row in plan['chapter_readings'] for node in row['node_ids']]==nodes[:2]
    assert all('text' not in row and 'paragraphs' not in row for row in plan['chapter_readings'])
    from app.writing_agent import provenance
    monkeypatch.setattr(provenance,'revision_permissions',lambda *a:(_ for _ in ()).throw(HTTPException(403,'撤权')))
    with pytest.raises(HTTPException):chapter_reading.expand(pid,context,manifest,[request])


def test_chapter_plan_omits_material_payload_and_stops_after_all_chapters_are_read(client,monkeypatch):
    from app.writing_continuity import collect
    pid=project(client);a=chapter(client,pid,'背景','实际完整原文。');b=chapter(client,pid,'讨论','本章正文。')
    context,manifest,_=collect(pid,b,mode='hierarchical_v1')
    context['knowledge_units']=[{'text':'不应重发的文献原文。'*10000}]
    context['project_evidence']=[{'payload':{'text':'不应重发的源码。'*10000}}]
    task=_running({'pid':pid,'sid':b});requests=[]
    def call(task,system,request,manifest,**kwargs):
        requests.append(deepcopy(request))
        assert 'knowledge_units' not in request and 'project_evidence' not in request
        return response({'chapter_read_requests':[{'section_id':a,'revision_id':security.require_section(a)['current_revision_id'],'reason':'核对背景'}]})
    monkeypatch.setattr(writing_flow,'_cached_call',call)
    monkeypatch.setattr(writing_flow,'_stage_budget',lambda *a:{'input_upper_bound':100,'reserved_output':100,'context_limit':10000})
    state={'context':context,'manifest':manifest,'system':'写作','format_repair_input_reserve':100}
    chapter_reading.prepare(task,security.require_section(b),state)
    chapter_reading.prepare(task,security.require_section(b),state)
    assert len(requests)==1 and len(context['chapter_readings'])==1
    assert context['chapter_readings'][0]['text']=='实际完整原文。'


def test_combined_chapter_plan_skips_a_redundant_empty_planning_call(client,monkeypatch):
    from app import tasks as task_service
    from app.writing_continuity import collect
    pid=project(client);chapter(client,pid,'背景','已保存背景。');current=chapter(client,pid,'讨论','当前正文。')
    context,manifest,_=collect(pid,current,mode='hierarchical_v1')
    task=_running({'pid':pid,'sid':current})
    monkeypatch.setattr(task_service,'_validate_model_source_inputs',lambda *args:None)
    monkeypatch.setattr(task_service,'_validate_model_presend',lambda *args:None)
    chapter_reading.apply_plan(task,security.require_section(current),context,manifest,[],
        run_id='understanding-run',planning_source='project_understanding')
    monkeypatch.setattr(writing_flow,'_cached_call',lambda *a,**k:pytest.fail('empty combined plan was requested again'))
    state={'context':context,'manifest':manifest,'system':'写作','format_repair_input_reserve':100}
    result=chapter_reading.prepare(task,security.require_section(current),state)
    assert result['manifest']['chapter_reading_trace'][0]['planning_source']=='project_understanding'
    assert result['manifest']['chapter_reading_trace'][0]['loaded_sections']==[]


def test_combined_chapter_plan_continues_at_the_second_round_only(client,monkeypatch):
    from app import tasks as task_service
    from app.writing_continuity import collect
    pid=project(client);first=chapter(client,pid,'背景','首章原文。');chapter(client,pid,'设计','另一章原文。')
    current=chapter(client,pid,'讨论','当前正文。')
    context,manifest,_=collect(pid,current,mode='hierarchical_v1')
    task=_running({'pid':pid,'sid':current})
    monkeypatch.setattr(task_service,'_validate_model_source_inputs',lambda *args:None)
    monkeypatch.setattr(task_service,'_validate_model_presend',lambda *args:None)
    request={'section_id':first,'revision_id':security.require_section(first)['current_revision_id'],'reason':'核对背景范围'}
    chapter_reading.apply_plan(task,security.require_section(current),context,manifest,[request],
        run_id='understanding-run',planning_source='project_understanding')
    calls=[]
    def followup(*args,**kwargs):
        calls.append(kwargs['index'])
        return {'text':db.dumps({'chapter_read_requests':[]})}
    monkeypatch.setattr(writing_flow,'_cached_call',followup)
    monkeypatch.setattr(writing_flow,'_stage_budget',lambda *a:{'input_upper_bound':100,'reserved_output':100,'context_limit':10000})
    state={'context':context,'manifest':manifest,'system':'写作','format_repair_input_reserve':100}
    result=chapter_reading.prepare(task,security.require_section(current),state)
    assert calls==[1]
    assert result['context']['chapter_readings'][0]['text']=='首章原文。'
    assert [row['round'] for row in result['manifest']['chapter_reading_trace']]==[0,1]


@pytest.mark.parametrize('review',['semantic','discourse'])
def test_each_fitting_review_batch_is_budgeted_once(writing_project,monkeypatch,review):
    task,section,context,manifest,paragraph,local=_semantic_setup(writing_project)
    fits=[]
    monkeypatch.setattr(writing_flow,'_stage_fits',lambda *args:fits.append(1) or True)
    if review=='semantic':
        result=writing_flow._semantic(task,section,[paragraph],context,manifest,local)
    else:result=writing_flow._discourse(task,section,[paragraph,deepcopy(paragraph)],context,manifest)
    assert result['coverage_complete'] and fits==[1]


@pytest.mark.parametrize('review_scope',['absent','remote','local'])
def test_cached_call_validates_supplied_bundle_once_before_dispatch_and_rejects_revocation(writing_project,monkeypatch,review_scope):
    from app import tasks
    from app.writing_agent.common import state
    env=writing_project;task=_running(env);context,manifest=_basis(env)
    manifest['evidence_bundle']=writing_retrieval.prepare(env['pid'],env['sid'],'模块职责')
    if review_scope!='absent':
        head=state(env['pid'])
        manifest['writing_state']={'section_id':env['sid'],'core_version_id':head['core_version_id'],
            'target_snapshot_id':head['target_snapshot_id'],'contract_version_id':head['contracts'].get(env['sid']),
            'rule_package_id':security.require_project(env['pid'])['rule_package_id'],'remote':review_scope=='remote'}
    validations=[];dispatched=[];original=writing_retrieval.validate
    def validate(*args,**kwargs):
        validations.append(1)
        return original(*args,**kwargs)
    monkeypatch.setattr(writing_retrieval,'validate',validate)
    monkeypatch.setattr(tasks,'model_call',lambda *a,**k:dispatched.append(1) or response({'ok':True}))
    writing_flow._cached_call(task,'写作',context,manifest,stage='dedup_probe')
    assert validations==[1]*(2 if review_scope=='local' else 1) and dispatched==[1]
    db.execute("UPDATE files SET egress='local_only' WHERE id=?",(env['file']['id'],))
    with pytest.raises(HTTPException):writing_flow._cached_call(task,'写作',context,manifest,stage='dedup_probe')
    assert dispatched==[1]


@pytest.mark.parametrize('change',[False,True])
def test_expression_revision_reuses_supplied_evidence_and_skips_unchanged_paid_regression(writing_project,monkeypatch,change):
    env=writing_project;writing_flow.save_settings(env['pid'],{'max_revision_rounds':2,'originality_check':False})
    task=_running(env);context,manifest=_basis(env);sid=context['sources'][0]['id']
    candidate={'paragraphs':[{'text':'模块职责清晰有助于维护。','source_ids':[sid]},
                             {'text':'职责划分为后续讨论提供组织依据。','source_ids':[sid]}]}
    from app import tasks
    candidate=tasks.candidate_from_text(db.dumps(candidate))[0]
    calls={'semantic':0,'discourse':0,'revision':0};syncs=[]
    original_sync=writing_flow.sync_manifest
    monkeypatch.setattr(writing_flow,'sync_manifest',lambda *a,**k:syncs.append(1) or original_sync(*a,**k))
    monkeypatch.setattr(writing_retrieval,'prepare',lambda *a,**k:pytest.fail('expression edit repeated retrieval'))
    def transport(system,user,images=None):
        request=db.loads(user)
        if request.get('operation')=='verify_claim_batch':
            calls['semantic']+=1
            return env['transport'](system,user,images)
        if request.get('operation')=='review_candidate_discourse':
            calls['discourse']+=1
            return response({'coverage_complete':True,'findings':[] if calls['discourse']>1 else [
                {'kind':'style','paragraph_index':0,'excerpt':candidate['paragraphs'][0]['text'],'message':'精简表达'}]})
        calls['revision']+=1;revised=deepcopy(candidate)
        if change:revised['paragraphs'][0]['text']='相关文献指出模块职责清晰有助于维护。'
        return response(revised)
    monkeypatch.setattr(provider,'generate',transport)
    current,_,_,report,_=writing_flow.finish(task,security.require_section(env['sid']),candidate,'按实际原文修订',context,manifest,tasks.candidate_from_text)
    assert syncs==[] and calls['revision']==1
    assert calls['semantic']==calls['discourse']==(2 if change else 1)
    if change:assert report['repair_rounds'][0]['accepted']
    else:
        assert current['paragraphs']==candidate['paragraphs']
        assert report['repair_rounds'][0]['errors'][0]['code']=='unchanged_candidate'
        assert any(row['kind']=='style' for row in report['findings'])
