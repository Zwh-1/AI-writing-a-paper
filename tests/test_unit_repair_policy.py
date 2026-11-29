"""New-task selective repairs retain prose, strict validation and old protocols."""
from copy import deepcopy
import pytest
from fastapi import HTTPException
from test_workbench import client  # noqa: F401
from test_writing_flow_integration import writing_project, response  # noqa: F401
from test_writing_flow_safety import _unit_setup
from app import db,provider,tasks,writing_flow,unit_repair_policy
from app.ai_runtime import policy


def unit_case(env):
    task,section,context,manifest=_unit_setup(env)
    context['chapter_materials']={'visual_plans':[{'id':'a','evidence_ids':[]},{'id':'b','evidence_ids':[]}]}
    context['argument_plan']={'paragraph_cards':[{'id':'one'},{'id':'two','visual_plan_ids':['a','b']},{'id':'three'}]}
    return task,section,context,manifest


def test_new_tasks_freeze_selective_route_without_upgrading_inherited_task(writing_project):
    task,*_=unit_case(writing_project)
    assert unit_repair_policy.enabled(task) and writing_flow._unit_format_attempts(task)==2
    old=deepcopy(task);body=db.loads(old['payload']);body['ai_runtime'].pop('unit_repair_version')
    old['payload']=db.dumps(body);db.execute('UPDATE tasks SET payload=? WHERE id=?',(old['payload'],old['id']))
    assert not unit_repair_policy.enabled(old) and writing_flow._unit_format_attempts(old)==5
    with policy.inherit_protocol(old):
        inherited=policy.new_protocol(old['project_id'])
    assert 'unit_repair_version' not in inherited
    with pytest.raises(HTTPException):policy.freeze('write',{'ai_runtime':{'unit_repair_version':None}},old['project_id'])


def test_mapping_error_goes_directly_to_binding_without_rewriting_prose(writing_project,monkeypatch):
    task,section,context,manifest=unit_case(writing_project);calls=[]
    def cached(task,system,request,manifest,**kwargs):
        stage=kwargs['stage'];calls.append((stage,kwargs['index']))
        if stage=='unit_binding_repair':
            candidate=request['association_repair']['candidate']
            assert candidate['paragraphs'][0]['text']=='保留已生成的当前单元原句。'
            return {'text':db.dumps({'paragraph_bindings':[{'paragraph_index':1,'project_material_ids':[],'visual_plan_ids':['a']}]}),'run_id':'binding'}
        index=request['argument_unit']['index']
        paragraph={'text':'保留已生成的当前单元原句。' if index==2 else f'独立单元{index}。'}
        if index==2:paragraph['visual_plan_ids']=['a','b']
        return {'text':db.dumps({'paragraphs':[paragraph]}),'run_id':'draft'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    result=writing_flow.generate(task,section,'system',context,manifest,tasks.candidate_from_text)
    assert db.loads(result['text'])['paragraphs'][1]['text']=='保留已生成的当前单元原句。'
    assert [stage for stage,index in calls]==['argument_unit','argument_unit','unit_binding_repair','argument_unit']


def test_overlong_mapping_failure_requires_prose_repair_first(writing_project,monkeypatch):
    task,section,context,manifest=unit_case(writing_project);calls=[]
    def cached(task,system,request,manifest,**kwargs):
        stage=kwargs['stage'];calls.append(stage)
        assert stage!='unit_binding_repair'
        index=request['argument_unit']['index']
        paragraph={'text':f'合格独立单元{index}。'}
        if index==2 and stage=='argument_unit':paragraph={'text':'超长'*2000,'visual_plan_ids':['a','b']}
        return {'text':db.dumps({'paragraphs':[paragraph]}),'run_id':'draft'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    writing_flow.generate(task,section,'system',context,manifest,tasks.candidate_from_text)
    assert calls==['argument_unit','argument_unit','unit_format_repair','argument_unit']


def test_repeated_invalid_format_switches_to_bounded_contract_repair(writing_project,monkeypatch):
    task,section,context,manifest=unit_case(writing_project);calls=[]
    def cached(task,system,request,manifest,**kwargs):
        stage=kwargs['stage'];calls.append(stage)
        if stage in ('argument_unit','unit_format_repair') and request['argument_unit']['index']==1:
            return {'text':'invalid JSON','run_id':'invalid'}
        return {'text':db.dumps({'paragraphs':[{'text':'受限修复后的当前单元。' if stage=='unit_contract_repair' else '其余单元。'}]}),'run_id':'valid'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    writing_flow.generate(task,section,'system',context,manifest,tasks.candidate_from_text)
    assert calls==['argument_unit','unit_format_repair','unit_contract_repair','argument_unit','argument_unit']


def test_unknown_binding_request_is_not_retried_as_format_error(writing_project,monkeypatch):
    task,section,context,manifest=unit_case(writing_project);calls=[]
    def cached(task,system,request,manifest,**kwargs):
        stage=kwargs['stage'];calls.append(stage)
        if stage=='unit_binding_repair':raise provider.ProviderError('unknown mapping request',unknown=True)
        index=request['argument_unit']['index']
        paragraph={'text':f'独立单元{index}。'}
        if index==2:paragraph['visual_plan_ids']=['a','b']
        return {'text':db.dumps({'paragraphs':[paragraph]}),'run_id':'draft'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    with pytest.raises(provider.ProviderError,match='unknown mapping request'):
        writing_flow.generate(task,section,'system',context,manifest,tasks.candidate_from_text)
    assert calls==['argument_unit','argument_unit','unit_binding_repair']


def test_offline_legacy_and_selective_routes_measure_identical_mapping_failure(writing_project,monkeypatch):
    import os,json
    from pathlib import Path
    metrics={}
    for mode in ('legacy','selective'):
        task,section,context,manifest=unit_case(writing_project)
        if mode=='legacy':
            body=db.loads(task['payload']);body['ai_runtime'].pop('unit_repair_version')
            task['payload']=db.dumps(body);db.execute('UPDATE tasks SET payload=? WHERE id=?',(task['payload'],task['id']))
        calls=[]
        def cached(task,system,request,manifest,**kwargs):
            stage=kwargs['stage'];calls.append({'stage':stage,'request_utf8_bytes':len((system+db.dumps(request)).encode())})
            if stage=='unit_binding_repair':
                return {'text':db.dumps({'paragraph_bindings':[{'paragraph_index':1,'project_material_ids':[],'visual_plan_ids':['a']}]}),'run_id':'binding'}
            index=request['argument_unit']['index'];paragraph={'text':f'相同的当前单元{index}正文。'}
            if index==2:paragraph['visual_plan_ids']=['a','b']
            return {'text':db.dumps({'paragraphs':[paragraph]}),'run_id':'draft'}
        monkeypatch.setattr(writing_flow,'_cached_call',cached)
        result=writing_flow.generate(task,section,'same system',context,manifest,tasks.candidate_from_text)
        metrics[mode]={'requests':len(calls),'calls':calls,'output':db.loads(result['text'])}
    assert metrics['legacy']['requests']==8 and metrics['selective']['requests']==4
    assert metrics['legacy']['output']==metrics['selective']['output']
    target=os.environ.get('PAPER_SPEED_RECEIPT')
    if target:
        Path(target).write_text(json.dumps({'basis':'Offline isolated fixture with identical returned mapping errors; no HTTP calls or provider charges.',
            'same_output':True,'legacy':metrics['legacy'],'selective':metrics['selective']},ensure_ascii=False,indent=2),'utf-8')
