from copy import deepcopy

from app import db, provider, tasks, writing_flow
from test_writing_flow_safety import client, writing_project, response, _unit_setup


def test_repair_feedback_names_each_missing_plan_source_without_mutating_input():
    rejected={'paragraphs':[{'text':'已有单元内容。','visual_plan_ids':['plan-a','plan-b'],
                             'evidence_ids':['source-a']} ]}
    context={'chapter_materials':{'visual_plans':[
        {'id':'plan-a','evidence_ids':['source-a','source-b']},
        {'id':'plan-b','evidence_ids':['source-c']} ]}}
    original=deepcopy(context);candidate=deepcopy(rejected)
    task={'payload':{'prompt_layout_version':'writing.prompt.layout.v2'}}
    from app import prompt_layout
    task['payload']['prompt_layout_version']=prompt_layout.VERSION
    _,request=writing_flow._unit_prompt(task,'system',context,1,3,1000,1,'映射失败',rejected=rejected)
    details=request[prompt_layout.PARAMETERS]['unit_repair_details']
    assert details['maximum_words']==1350
    assert details['paragraph_problems']==[{'paragraph_index':1,
        'separate_explanation_required_for':['plan-a','plan-b'],
        'missing_original_evidence_by_association':{'plan-a':['source-b'],'plan-b':['source-c']}}]
    assert request['invalid_unit_response']==rejected
    assert context==original and rejected==candidate


def test_native_unit_repair_receives_the_rejected_response_and_keeps_valid_units(writing_project,monkeypatch):
    from app import prompt_layout
    e=writing_project;task,section,context,manifest=_unit_setup(e)
    task['payload']={**db.loads(task['payload'],{}),'prompt_layout_version':prompt_layout.VERSION}
    calls=[]
    def transport(system,user,images=None):
        payload=db.loads(user)
        from app.writing_request import expand_model_context
        payload=expand_model_context(payload)
        index=payload['argument_unit']['index'];calls.append(index)
        if index==2 and calls.count(2)==1:
            return response({'paragraphs':[{'text':'过长的当前单元。'*400}]})
        if index==2:
            assert payload['invalid_unit_response']['paragraphs'][0]['text']=='过长的当前单元。'*400
            details=payload[prompt_layout.PARAMETERS]['unit_repair_details']
            assert details['actual_words']>details['maximum_words']
        return response({'paragraphs':[{'text':f'第{index}个有效论证单元。'}]})
    monkeypatch.setattr(provider,'generate',transport)
    result=writing_flow.generate(task,section,'synthetic',context,manifest,tasks.candidate_from_text)
    assert calls==[1,2,2,3]
    assert len(db.loads(result['text'])['paragraphs'])==3


def test_truncated_output_growth_is_scoped_priced_and_capped(monkeypatch):
    from app import paper_delivery_policy
    section={'id':'s1','kind':'design','target_words':3000}
    task={'id':'t1','project_id':'p1'};seen=[]
    def rows(query,args):
        seen.append((query,args))
        return [{'manifest':db.dumps({'section_id':'other','request_options':{'max_output_tokens':100000}})},
                {'manifest':db.dumps({'section_id':'s1','request_options':{'max_output_tokens':16384}})}]
    monkeypatch.setattr(paper_delivery_policy.db,'rows',rows)
    assert paper_delivery_policy.draft_output_limit(task,section,{'max_output_tokens':32768})==32768
    assert paper_delivery_policy.draft_output_limit(task,section,{'max_output_tokens':16384})==16384
    assert "status='completed_invalid'" in seen[0][0] and 'cost IS NOT NULL' in seen[0][0]
    assert seen[0][1][:2]==('t1','p1')


def test_supplied_domain_fact_is_accepted_only_with_its_read_source():
    from app.chapter_visual_plans import candidate_problem
    context={'chapter_materials':{'domain_facts':[{'id':'actual-circuit','evidence_ids':['actual-source']}],
                                 'visual_plans':[]}}
    paragraph={'text':'电路声明的输入与组件。','project_material_ids':['actual-circuit'],
               'evidence_ids':['actual-source']}
    assert not candidate_problem({'paragraphs':[paragraph]},context)
    assert candidate_problem({'paragraphs':[{**paragraph,'evidence_ids':[]}]},context)
    assert candidate_problem({'paragraphs':[{**paragraph,'project_material_ids':['invented']}]},context)


def test_feedback_identifies_duplicate_paragraphs_and_unknown_ids():
    context={'argument_unit':{'previous_actual_paragraphs':[{'visual_plan_ids':['prior']}]},
             'chapter_materials':{'visual_plans':[{'id':'prior','evidence_ids':[]},{'id':'table','evidence_ids':[]}],
                                  'domain_facts':[{'id':'circuit','evidence_ids':[]}]}}
    candidate={'paragraphs':[{'text':'首次解释。','visual_plan_ids':['table']},
                             {'text':'重复解释。','visual_plan_ids':['table','prior'],
                              'project_material_ids':['invented']} ]}
    feedback=writing_flow._unit_repair_details(candidate,context,1000)
    issue=feedback['paragraph_problems'][0]
    assert issue['paragraph_index']==2
    assert issue['repeated_visual_plans_first_explained_at']=={'table':1,'prior':'previous_unit'}
    assert issue['unprovided_association_ids']=={'project_material_ids':['invented']}
    assert feedback['available_visual_plan_ids']==['prior','table']
    assert feedback['available_project_material_ids']==['circuit']


def test_unit_checkpoint_survives_reassembly_timings_without_resending_valid_prefix(writing_project,monkeypatch):
    import pytest
    e=writing_project;task,section,context,manifest=_unit_setup(e)
    manifest.update(prompt_preparation_profile={'exact_compaction_ms':1},evidence_bundle_hash='first-derived-digest')
    calls=[];interrupted=False
    def transport(system,user,images=None):
        nonlocal interrupted
        index=db.loads(user)['argument_unit']['index'];calls.append(index)
        if index==2 and not interrupted:
            interrupted=True
            raise provider.ProviderError('synthetic confirmed rejection',unknown=False)
        return response({'paragraphs':[{'text':f'第{index}个已保存完整单元。'}]})
    monkeypatch.setattr(provider,'generate',transport)
    with pytest.raises(provider.ProviderError):
        writing_flow.generate(task,section,'same system',context,manifest,tasks.candidate_from_text)
    manifest.update(prompt_preparation_profile={'exact_compaction_ms':900},evidence_bundle_hash='second-derived-digest')
    result=writing_flow.generate(task,section,'same system',context,manifest,tasks.candidate_from_text)
    assert calls==[1,2,2,3]
    assert len(db.loads(result['text'])['paragraphs'])==3
    first=writing_flow._unit_scope_manifest({'evidence_bundle':{'primary_evidence':[{'id':'real','text':'原文'}]},'evidence_versions':{'real':'1'}})
    changed=writing_flow._unit_scope_manifest({'evidence_bundle':{'primary_evidence':[{'id':'real','text':'不同原文'}]},'evidence_versions':{'real':'2'}})
    assert first!=changed


def test_binding_repair_preserves_prose_claims_and_rejects_unknown_sources():
    import pytest
    candidate={'paragraphs':[{'text':'原句不能改写。','claim_spans':[{'local_id':'c1','text':'原句不能改写。','evidence_ids':['e1']}],
                             'visual_plan_ids':['plan','duplicate'],'evidence_ids':['e1']} ]}
    context={'chapter_materials':{'visual_plans':[{'id':'plan','evidence_ids':['e1','e2']}],
                                  'domain_facts':[{'id':'fact','evidence_ids':['e3']}]}}
    before=deepcopy(candidate)
    binding={'paragraph_bindings':[{'paragraph_index':1,'project_material_ids':['fact'],'visual_plan_ids':['plan']}]}
    repaired=writing_flow._apply_unit_bindings(candidate,binding,context)
    assert candidate==before
    assert repaired['paragraphs'][0]['text']==candidate['paragraphs'][0]['text']
    assert repaired['paragraphs'][0]['claim_spans']==candidate['paragraphs'][0]['claim_spans']
    assert repaired['paragraphs'][0]['evidence_ids']==['e1','e3','e2']
    from app.chapter_visual_plans import candidate_problem
    assert not candidate_problem(repaired,context)
    binding['paragraph_bindings'][0]['visual_plan_ids']=['invented']
    with pytest.raises(ValueError,match='未提供'):writing_flow._apply_unit_bindings(candidate,binding,context)
    binding['paragraph_bindings'][0]['text']='伪造改写'
    with pytest.raises(ValueError,match='只可返回'):writing_flow._apply_unit_bindings(candidate,binding,context)


def test_native_binding_pass_rechecks_duplicate_plans_and_never_changes_text(monkeypatch):
    candidate={'paragraphs':[{'text':'第一段。','visual_plan_ids':['plan']},{'text':'第二段。','visual_plan_ids':['plan']}]}
    context={'chapter_materials':{'visual_plans':[{'id':'plan','evidence_ids':['original']} ]}}
    def cached(task,system,request,manifest,**kwargs):
        assert kwargs=={'stage':'unit_binding_repair','index':1}
        assert request['association_repair']['candidate']==candidate
        return {'text':db.dumps({'paragraph_bindings':[
            {'paragraph_index':1,'project_material_ids':[],'visual_plan_ids':['plan']},
            {'paragraph_index':2,'project_material_ids':[],'visual_plan_ids':[]}]}),'run_id':'actual-native'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    repaired,receipt=writing_flow._repair_unit_bindings({},candidate,context,{},1,tasks.candidate_from_text,1000,[])
    assert [p['text'] for p in repaired['paragraphs']]==[p['text'] for p in candidate['paragraphs']]
    assert receipt['run_id']=='actual-native'


def test_binding_fallback_uses_a_length_valid_returned_candidate(writing_project,monkeypatch):
    e=writing_project;task,section,context,manifest=_unit_setup(e)
    context['chapter_materials']={'visual_plans':[{'id':'a','evidence_ids':[]},{'id':'b','evidence_ids':[]} ]}
    context['argument_plan']={'paragraph_cards':[{'id':'one'},{'id':'two','visual_plan_ids':['a','b']},{'id':'three'}]}
    from app import prompt_layout
    task['payload']={**db.loads(task['payload'],{}),'prompt_layout_version':prompt_layout.VERSION}
    def cached(task,system,request,manifest,**kwargs):
        stage=kwargs['stage'];index=kwargs['index']
        if stage=='unit_binding_repair':
            original=request['association_repair']['candidate']['paragraphs'][0]['text']
            assert original=='篇幅合格的已返回原句。'
            return {'text':db.dumps({'paragraph_bindings':[{'paragraph_index':1,'project_material_ids':[],'visual_plan_ids':['a']}]}),'run_id':'binding'}
        unit=request['argument_unit']['index']
        if unit==2:
            text='篇幅合格的已返回原句。' if stage=='argument_unit' else '篇幅过长的响应。'*400
            return {'text':db.dumps({'paragraphs':[{'text':text,'visual_plan_ids':['a','b']}]}),'run_id':'returned'}
        return {'text':db.dumps({'paragraphs':[{'text':f'第{unit}个独立单元。'}]}),'run_id':'other'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    result=writing_flow.generate(task,section,'system',context,manifest,tasks.candidate_from_text)
    assert db.loads(result['text'])['paragraphs'][1]['text']=='篇幅合格的已返回原句。'


def test_contract_repair_is_bounded_and_rejects_unprovided_source_ids(monkeypatch):
    context={'sources':[{'id':'actual-source'}],'project_evidence':[{'id':'actual-evidence'}],
             'knowledge_units':[],'references':[]}
    calls=[]
    def cached(task,system,request,manifest,**kwargs):
        calls.append(kwargs)
        assert request['unit_contract_repair']['allowed_ids']['source_ids']==['actual-source']
        assert '不写完整章节' in system
        if len(calls)==1:return {'text':db.dumps({'paragraphs':[{'text':'需要修复的正文。','source_ids':['invented']}]}),'run_id':'wrong'}
        return {'text':db.dumps({'paragraphs':[{'text':'仅依据实际原件形成的当前单元。','source_ids':['actual-source']}]}),'run_id':'native-valid'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    candidate,reply=writing_flow._repair_unit_contract({},'system',context,{},2,1000,[],
        lambda raw:tasks.candidate_for_context(raw,context),'invalid raw','unknown source')
    assert len(calls)==2 and calls[0]=={'stage':'unit_contract_repair','index':4}
    assert candidate['paragraphs'][0]['source_ids']==['actual-source']
    assert reply['run_id']=='native-valid'


def test_contract_repair_reduces_prose_budget_after_real_length_failure(monkeypatch):
    budgets=[]
    original='长'*1600
    def cached(task,system,request,manifest,**kwargs):
        budgets.append(request['repair_prose_budget']['target_words'])
        if len(budgets)==1:
            return {'text':db.dumps({'paragraphs':[{'text':original}]}),'run_id':'too-long'}
        assert '实测1600字' in system
        assert request['invalid_unit_response_text']==db.dumps({'paragraphs':[{'text':original}]})
        return {'text':db.dumps({'paragraphs':[{'text':'模型依据原件压缩后的新正文。'}]}),'run_id':'compact'}
    monkeypatch.setattr(writing_flow,'_cached_call',cached)
    result,reply=writing_flow._repair_unit_contract({},'system',{}, {},2,1000,[],
        lambda raw:tasks.candidate_for_context(raw,{}),'invalid','length')
    assert budgets[0]==650 and 100<=budgets[1]<budgets[0]
    assert reply['run_id']=='compact'
    assert result['paragraphs'][0]['text']=='模型依据原件压缩后的新正文。'


def test_known_paid_reasoning_exhaustion_grows_only_identical_slot():
    manifest={'section_id':'section','request_options':{'max_output_tokens':14548},
              'review_batch_plan_key':'frozen-batch','review_current_output_limit':14548}
    run={'id':'priced-empty','status':'completed_invalid','cost':.08,'error':'模型返回内容为空',
         'manifest':db.dumps(manifest),'usage':db.dumps({'output_tokens':14548,
             'raw':{'completion_tokens_details':{'reasoning_tokens':14550}}})}
    result=writing_flow._recover_exhausted_output(manifest,[run],{'max_output_tokens':32768})
    assert result['request_options']['max_output_tokens']==29096
    streamed=writing_flow._recover_exhausted_output(manifest,[{**run,'error':'模型未完整完成，已保存响应、终态和用量'}],{'max_output_tokens':32768})
    assert streamed['request_options']['max_output_tokens']==29096
    assert result['review_batch_plan_key']=='frozen-batch' and result['review_current_output_limit']==32768
    for change in ({'cost':None},{'status':'outcome_unknown'},
                   {'manifest':db.dumps({**manifest,'section_id':'other'})},{'usage':db.dumps({'output_tokens':42})}):
        assert writing_flow._recover_exhausted_output(manifest,[{**run,**change}],{'max_output_tokens':32768})==manifest
    assert writing_flow._recover_exhausted_output(manifest,[run],{'max_output_tokens':14548})==manifest
